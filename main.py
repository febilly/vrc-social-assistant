"""VRC 社交助手（VRC Social Assistant）—— 入口。

用法:
  python main.py                  # 悬浮窗 + 主面板
  python main.py --console        # 无界面，结果打印到控制台
  python main.py --demo           # 演示模式：假数据跑完整流程（可不填 Cookie）
  python main.py --demo --console # 演示模式 + 控制台输出
  python main.py --check          # 运行自检测试
  python main.py --clear-llm-cache / --clear-profile-cache
"""
import argparse
import shutil
import sys
import tempfile
import time

import config as config_mod
import i18n
from i18n import t
from version import __version__
from cache_store import CacheStore
from matcher import Matcher
from presence_engine import PresenceEngine
from presence_osc import PresenceOSC
from vrchat_api import VRChatAPI
from vrchat_log import LogTailer


def build_api(cfg):
    return VRChatAPI(
        cfg.auth_cookie,
        cfg.two_factor_cookie,
        requests_per_second=cfg.get("api", "requests_per_second", default=8.0) or 8.0,
    )


def run_console(matcher, presence_engine=None, osc=None):
    last = {}
    last_pres = {"key": None}

    def sink(event):
        etype = event.get("type")
        if etype == "status":
            text = event.get("text") or ""
            if text:
                print(t("console.status", text=text))
        elif etype == "matches":
            current = {}
            for match in event.get("matches", []):
                key = tuple((r["id"], r.get("reason", "")) for r in match.get("rules", []))
                current[match["user_id"]] = (match.get("name", ""), key)
            for uid, (name, _key) in current.items():
                if last.get(uid) != (name, _key):
                    rules = i18n.list_sep().join(
                        "%s(%s)" % (r["name"], r.get("reason", ""))
                        for m in event.get("matches", []) if m["user_id"] == uid
                        for r in m.get("rules", [])
                    )
                    print(t("console.match", name="%-20s" % name, rules=rules))
            for uid, (name, _key) in last.items():
                if uid not in current:
                    print(t("console.leave", name=name))
            last.clear()
            last.update(current)
        elif etype == "presence_state":
            p_key = (event.get("active_rule_id"), event.get("effective_status"), event.get("effective_overlay_text"))
            if p_key != last_pres["key"]:
                last_pres["key"] = p_key
                print(t(
                    "console.presence",
                    rule=event.get("active_rule_name") or "-",
                    status=event.get("effective_status_label") or "-",
                    text=event.get("effective_overlay_text") or "",
                ))
        elif etype == "presence_reminder":
            print(t("console.reminder", text=event.get("text") or event.get("rule_name") or ""))

    matcher.sinks.append(sink)
    db_lock_state = {"warned_at": 0.0, "was_locked": False}

    def on_db_lock(ev):
        path = ev.get("path") or ""
        if ev.get("locked"):
            now = time.monotonic()
            if not db_lock_state["was_locked"] or now - db_lock_state["warned_at"] >= 30.0:
                db_lock_state["was_locked"] = True
                db_lock_state["warned_at"] = now
                print(t("db_lock.console_warn", path=path), flush=True)
        elif db_lock_state["was_locked"]:
            db_lock_state["was_locked"] = False
            print(t("db_lock.console_recovered", path=path), flush=True)

    cache_obj = getattr(matcher, "cache", None)
    if cache_obj is not None and hasattr(cache_obj, "add_lock_listener"):
        cache_obj.add_lock_listener(on_db_lock)
        if getattr(cache_obj, "is_locked", False):
            on_db_lock(cache_obj.get_lock_status())

    if presence_engine is not None:
        presence_engine.sinks.append(sink)
        presence_engine.start()
    matcher.start()
    print(t("console.running"))
    try:
        while True:
            time.sleep(0.5)
    except KeyboardInterrupt:
        matcher.stop()
        if presence_engine is not None:
            presence_engine.stop()
        if osc is not None:
            osc.stop()
        if cache_obj is not None and hasattr(cache_obj, "close"):
            cache_obj.close()
        print(t("console.exited"))


def run_gui(cfg, cache, matcher, demo, presence_engine=None, osc=None):
    import tkinter as tk
    import theme
    from overlay import Overlay
    from main_window import MainWindow

    if not demo and cfg.get("startup", "steamvr_autolaunch", default=False):
        try:
            import steamvr_autolaunch
            steamvr_autolaunch.set_steamvr_autolaunch(True, cfg.data_dir)
        except Exception:
            pass

    theme.enable_high_dpi()          # 必须在创建任何窗口之前
    root = tk.Tk()
    root.withdraw()
    root._demo = demo
    theme.init_scaling(root)
    theme.apply_dark_style(root)

    def rebuild_api():
        if demo:
            return
        new_api = build_api(cfg)
        matcher.set_api(new_api)
        if presence_engine is not None:
            presence_engine.set_api(new_api)

    def quit_app():
        root.destroy()               # 悬浮窗/主面板都是它的子窗口，一并关闭

    overlay = Overlay(
        root, cfg, matcher,
        open_main=lambda tab=None: window.show(tab=tab),
        on_quit=quit_app,
        presence_engine=presence_engine,
    )
    hooks = [
        rebuild_api,
        matcher.reload_settings,
    ]
    if presence_engine is not None:
        hooks.append(presence_engine.reload_settings)
    hooks.append(overlay.apply_settings)

    window = MainWindow(
        root, cfg, matcher,
        apply_hooks=hooks,
        overlay=overlay,
        on_quit=quit_app,
        presence_engine=presence_engine,
    )
    matcher.start()
    if presence_engine is not None:
        presence_engine.start()
    try:
        root.mainloop()
    finally:
        matcher.stop()
        if presence_engine is not None:
            presence_engine.stop()
        if osc is not None:
            osc.stop()
        if cache is not None and hasattr(cache, "close"):
            cache.close()


def main():
    i18n.set_language(i18n.detect_system_language())
    parser = argparse.ArgumentParser(description=t("cli.desc"))
    parser.add_argument("--version", action="version", version="VRC Social Assistant %s" % __version__)
    parser.add_argument("--demo", action="store_true", help=t("cli.help.demo"))
    parser.add_argument("--console", action="store_true", help=t("cli.help.console"))
    parser.add_argument("--check", action="store_true", help=t("cli.help.check"))
    parser.add_argument("--config", help=t("cli.help.config"))
    parser.add_argument("--log-dir", help=t("cli.help.log_dir"))
    parser.add_argument("--clear-llm-cache", action="store_true")
    parser.add_argument("--clear-profile-cache", action="store_true")
    args = parser.parse_args()

    if args.check:
        import selfcheck
        sys.exit(0 if selfcheck.run() else 1)

    demo_tmp_dir = None
    if args.demo and not args.config:
        import demo
        demo_tmp_dir = tempfile.mkdtemp(prefix="vrc_social_demo_")
        cfg = demo.create_showcase_config(demo_tmp_dir)
    else:
        try:
            cfg = config_mod.Config(args.config)
        except config_mod.DataMigrationError as exc:
            print(t("console.error", err=exc), file=sys.stderr)
            if not args.console:
                try:
                    import tkinter as tk
                    from tkinter import messagebox
                    err_root = tk.Tk()
                    err_root.withdraw()
                    messagebox.showerror(t("app.migration_error_title"), str(exc))
                    err_root.destroy()
                except Exception:
                    pass
            sys.exit(1)

    try:
        cache = CacheStore(cfg.cache_path)
        if args.clear_llm_cache:
            cache.clear_llm()
            print(t("console.llm_cleared"))
        if args.clear_profile_cache:
            cache.clear_profiles()
            print(t("console.profiles_cleared"))

        api = build_api(cfg)
        matcher = Matcher(cfg, cache, api=api)
        voice_th = cfg.get("presence", "voice_threshold", default=0.05) or 0.05
        osc = PresenceOSC(voice_threshold=voice_th)
        presence_engine = PresenceEngine(cfg, osc, matcher=matcher, api=api, demo_mode=args.demo)

        if args.demo:
            import demo
            demo.setup_showcase(matcher, cfg, console=args.console)
            demo.setup_showcase_presence(presence_engine, osc, config=cfg, matcher=matcher, console=args.console)
        else:
            # log_dir 留空 = 自动搜索新版/旧版两个日志位置
            log_dir = args.log_dir or cfg.get("log_dir", default="") or None
            tailer = LogTailer(matcher.handle_log_event, log_dir=log_dir)
            tailer.start()
            osc.start()
            if not args.console:
                print(t("console.log_auto"))

        if args.console:
            run_console(matcher, presence_engine=presence_engine, osc=osc)
            return

        try:
            import tkinter  # noqa: F401
        except ImportError:
            print(t("console.no_tk"))
            run_console(matcher, presence_engine=presence_engine, osc=osc)
            return

        run_gui(cfg, cache, matcher, demo=args.demo, presence_engine=presence_engine, osc=osc)
    finally:
        if demo_tmp_dir:
            shutil.rmtree(demo_tmp_dir, ignore_errors=True)


if __name__ == "__main__":
    main()
