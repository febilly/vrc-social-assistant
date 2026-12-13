"""主面板：雷达 / 状态切换 / 提醒 / 配置文件 / 通用设置 五大顶层选项卡。

所有更改即时生效并自动保存（内存立即更新、写盘防抖合并、副作用去抖应用），无保存按钮。
与悬浮窗分离：悬浮窗只负责游戏内显示匹配结果与底部状态栏；主面板负责配置，关掉即退出。
"""
import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
import webbrowser

import theme
import i18n
from i18n import t
from version import GITHUB_REPO_URL, __version__
import steamvr_autolaunch
import update_checker
import usage_tracker
from theme import BG, BG_INPUT, BORDER, FG, FG_DIM, OK, ERR, WARN
from languages import (
    fetch_spoken_languages,
    get_spoken_languages,
    is_synced_from_api,
    language_display_name,
    language_picker_label,
    language_search_text,
    normalize_language_code,
)
from rules import (ALL_FIELDS, KEYWORD, REGEX, LLM, EXCLUDE, MUTUAL, LANGUAGE, Rule,
                   OPERATOR_DISPLAY, load_rules_payload, rule_signature, rules_payload,
                   DISPLAY_NAME, DISPLAY_HITS, DISPLAY_NAME_HITS, DISPLAY_MODES, DISPLAY_TYPES,
                   chip_label, display_hits)
from llm_matcher import (
    API_OPENAI_CHAT, API_OPENAI_DECISIONS, API_TYPESAFE_SYSTEMONE,
    API_DEFAULTS, DECISION_API_TYPES, normalize_api_type,
)
from overlay import (short_text, chip_text, chip_lines_setting,
                     CHIPS_PER_LINE, MAX_CHIP_LINES)

TYPE_LABEL = {KEYWORD: "关键词", REGEX: "正则", LLM: "AI判断",
              EXCLUDE: "排除", MUTUAL: "共同好友", LANGUAGE: "语言"}
TYPE_LABEL_KEYS = {
    KEYWORD: "rule_type.keyword",
    REGEX: "rule_type.regex",
    LLM: "rule_type.llm",
    EXCLUDE: "rule_type.exclude",
    MUTUAL: "rule_type.mutual_friends",
    LANGUAGE: "rule_type.language",
}
FIELD_LABEL_KEYS = {
    "bio": "field.bio",
    "bioLinks": "field.bioLinks",
    "displayName": "field.displayName",
    "pronouns": "field.pronouns",
    "statusDescription": "field.statusDescription",
    "tags": "field.tags",
}
SEG_ON_BG = "#34435c"   # 分段按钮选中底色（与列表选中色一致）


def type_label(rtype):
    key = TYPE_LABEL_KEYS.get(rtype)
    return t(key) if key else ""


def field_label(field_name):
    key = FIELD_LABEL_KEYS.get(field_name)
    return t(key) if key else str(field_name)


def display_options(rtype):
    if rtype == KEYWORD:
        return (
            (t("rule_editor.display.name"), DISPLAY_NAME),
            (t("rule_editor.display.hits_keyword"), DISPLAY_HITS),
            (t("rule_editor.display.name_hits_keyword"), DISPLAY_NAME_HITS),
        )
    if rtype == REGEX:
        return (
            (t("rule_editor.display.name"), DISPLAY_NAME),
            (t("rule_editor.display.hits_regex"), DISPLAY_HITS),
            (t("rule_editor.display.name_hits_regex"), DISPLAY_NAME_HITS),
        )
    if rtype == LLM:
        return (
            (t("rule_editor.display.name"), DISPLAY_NAME),
            (t("rule_editor.display.hits_llm"), DISPLAY_HITS),
            (t("rule_editor.display.name_hits_llm"), DISPLAY_NAME_HITS),
        )
    return (
        (t("rule_editor.display.name"), DISPLAY_NAME),
        (t("rule_editor.display.hits_language"), DISPLAY_HITS),
        (t("rule_editor.display.name_hits_language"), DISPLAY_NAME_HITS),
    )


def display_placeholder(rtype):
    keys = {
        KEYWORD: "rule_editor.placeholder.keyword",
        REGEX: "rule_editor.placeholder.regex",
        LLM: "rule_editor.placeholder.llm",
        LANGUAGE: "rule_editor.placeholder.language",
    }
    key = keys.get(rtype)
    return t(key) if key else ""


def display_hint(mode, rtype):
    if mode == DISPLAY_NAME:
        return t("rule_editor.hint.display_name")
    if mode == DISPLAY_NAME_HITS:
        return t("rule_editor.hint.display_name_hits")
    keys = {
        KEYWORD: "rule_editor.hint.display_hits_keyword",
        REGEX: "rule_editor.hint.display_hits_regex",
        LLM: "rule_editor.hint.display_hits_llm",
        LANGUAGE: "rule_editor.hint.display_hits_language",
    }
    return t(keys.get(rtype, "rule_editor.hint.display_name"))

# 共同好友规则：界面显示符号 <-> 配置存储的运算符
OP_DISPLAY_LIST = ["≥", ">", "=", "≤", "<"]
OP_FROM_DISPLAY = {"≥": ">=", ">": ">", "=": "=", "≤": "<=", "<": "<"}
OP_TO_DISPLAY = {v: k for k, v in OP_FROM_DISPLAY.items()}

INT_KEYS = {("llm", "batch_size"), ("llm", "concurrency"), ("llm", "result_cache_max")}
FLOAT_KEYS = {
    ("api", "requests_per_second"),
    ("scan", "debounce_seconds"),
    ("api", "profile_cache_hours"),
    ("presence", "voice_threshold"),
    ("llm", "decision_threshold"),
}
APPLY_DEBOUNCE_MS = 500
WRITEBACK_DEBOUNCE_MS = 300


btn = theme.btn
_FlowFrame = theme.FlowFrame


def segmented(parent, options, var, on_change=None):
    """分段按钮（多选一）：比 ttk 单选框的选中态更醒目，支持 Tab 聚焦与方向键/空格切换。"""
    seg = tk.Frame(
        parent,
        bg=BORDER,
        padx=1,
        pady=1,
        takefocus=1,
        highlightthickness=1,
        highlightbackground=BG,
        highlightcolor=theme.ACCENT,
    )
    buttons = []
    values = [value for _, value in options]

    def paint():
        for b, value in buttons:
            on = var.get() == value
            b.config(bg=SEG_ON_BG if on else BG_INPUT, fg=FG if on else FG_DIM)

    def choose(value):
        if var.get() == value:
            return
        var.set(value)
        paint()
        if on_change:
            on_change()

    def step(delta):
        if not values:
            return "break"
        cur = var.get()
        try:
            idx = values.index(cur)
        except ValueError:
            idx = 0
        choose(values[(idx + delta) % len(values)])
        return "break"

    def choose_index(idx):
        if values and 0 <= idx < len(values):
            choose(values[idx])
        return "break"

    for i, (text, value) in enumerate(options):
        b = tk.Label(seg, text=text, font=(theme.FONT, 9), cursor="hand2",
                     padx=theme.px(12), pady=theme.px(3))
        b.pack(side="left", padx=(0 if i == 0 else 1, 0))
        b.bind("<Button-1>", lambda e, v=value: (seg.focus_set(), choose(v)))
        b.bind("<Enter>", lambda e, w=b, v=value: var.get() != v and w.config(fg=FG))
        b.bind("<Leave>", lambda e: paint())
        buttons.append((b, value))

    seg.bind("<Left>", lambda _e: step(-1))
    seg.bind("<Up>", lambda _e: step(-1))
    seg.bind("<Right>", lambda _e: step(1))
    seg.bind("<Down>", lambda _e: step(1))
    seg.bind("<Home>", lambda _e: choose_index(0))
    seg.bind("<End>", lambda _e: choose_index(len(values) - 1))
    seg.bind("<space>", lambda _e: step(1))
    seg.bind("<Return>", lambda _e: step(1))
    seg.bind("<KP_Enter>", lambda _e: step(1))

    paint()
    seg.repaint = paint
    return seg


def _single_line(text):
    return re.sub(r"\s+", " ", str(text or "")).strip()


def rule_summary(rule):
    rtype = rule.get("type")
    sep = i18n.list_sep()
    if rtype == KEYWORD:
        return _single_line(sep.join(rule.get("keywords") or []))
    if rtype == REGEX:
        return _single_line(rule.get("pattern") or "")
    if rtype == LLM:
        prompt_txt = _single_line(rule.get("prompt") or "")
        try:
            min_len = max(0, int(rule.get("min_bio_length", 0) or 0))
        except (TypeError, ValueError):
            min_len = 0
        if min_len > 0:
            prefix = t("rule_editor.summary.llm_min_len", n=min_len)
            return "%s %s" % (prefix, prompt_txt) if prompt_txt else prefix
        return prompt_txt
    if rtype == EXCLUDE:
        parts = []
        if rule.get("exclude_self"):
            parts.append(t("rule_editor.summary.exclude_self"))
        if rule.get("exclude_friends"):
            parts.append(t("rule_editor.summary.exclude_friends"))
        users = rule.get("users") or []
        if users:
            parts.append(t("rule_editor.summary.exclude_users", count=len(users)))
        items_str = sep.join(parts) if parts else t("rule_editor.summary.exclude_none")
        return t("rule_editor.summary.exclude_prefix", items=items_str)
    if rtype == MUTUAL:
        op_str = OPERATOR_DISPLAY.get(rule.get("operator", ">="), "≥")
        cnt = rule.get("count", 5)
        if rule.get("limit_users"):
            u_len = len(rule.get("users") or [])
            return t("rule_editor.summary.mutual_limited", op=op_str, count=cnt, total=u_len)
        return t("rule_editor.summary.mutual_all", op=op_str, count=cnt)
    if rtype == LANGUAGE:
        langs = [language_display_name(c) for c in (rule.get("languages") or []) if c]
        if not langs:
            return t("rule_editor.summary.lang_none")
        prefix = t("rule_editor.summary.lang_all_prefix") if rule.get("mode") == "all" else ""
        return _single_line(prefix + sep.join(langs))
    for k in ("server_domain", "admin_url_template", "pattern", "description"):
        v = rule.get(k)
        if v:
            return _single_line(v)
    return t("rule_type.plugin")


def tree_values(rule, matcher=None):
    rtype = rule.get("type")
    type_name = type_label(rtype)
    if not type_name and matcher and getattr(matcher, "plugin_manager", None):
        rt_def = matcher.plugin_manager.get_rule_type(rtype)
        if rt_def:
            type_name = rt_def.get("name")
    if not type_name:
        type_name = rtype
    return ("✓" if rule.get("enabled", True) else "×",
            _single_line(rule.get("name", "")),
            type_name,
            rule_summary(rule))


def _reveal_file_in_explorer(path):
    """在系统文件管理器中定位数据库文件（失败时回退打开所在目录）。"""
    if not path or path == ":memory:":
        return
    norm = os.path.normpath(os.path.abspath(path))
    folder = os.path.dirname(norm)
    try:
        if sys.platform == "win32":
            if os.path.exists(norm):
                subprocess.Popen(["explorer", "/select," + norm])
                return
            if folder and os.path.isdir(folder):
                os.startfile(folder)
                return
        elif folder and os.path.isdir(folder):
            if sys.platform == "darwin":
                subprocess.Popen(["open", "-R", norm] if os.path.exists(norm) else ["open", folder])
            else:
                subprocess.Popen(["xdg-open", folder])
    except Exception:
        if folder and os.path.isdir(folder) and hasattr(os, "startfile"):
            try:
                os.startfile(folder)
            except Exception:
                pass


class DatabaseLockedDialog(tk.Toplevel):
    """缓存数据库被其他程序占用（SQLite locked）时的友好提示与操作对话框。"""

    def __init__(self, parent, db_path, on_retry, on_temp_mode, on_quit=None):
        super().__init__(parent)
        self.title(t("db_lock.dialog_title"))
        self.configure(bg=BG)
        self.resizable(False, False)
        self._db_path = db_path or ""
        self._on_retry = on_retry
        self._on_temp_mode = on_temp_mode
        self._on_quit = on_quit
        self._closed = False
        self.choice = None  # "retry" | "temp" | "quit" | "recovered"

        # 注意：不设 transient（root 是 withdrawn 的），用置顶提升确保弹窗可见
        try:
            self.attributes("-topmost", True)
        except tk.TclError:
            pass

        body = tk.Frame(self, bg=BG, padx=theme.px(18), pady=theme.px(14))
        body.pack(fill="both", expand=True)

        # 标题行
        head = tk.Frame(body, bg=BG)
        head.pack(fill="x")
        tk.Label(
            head, text="⚠", bg=BG, fg=WARN, font=(theme.FONT, 15, "bold"),
        ).pack(side="left", padx=(0, theme.px(8)))
        tk.Label(
            head, text=t("db_lock.headline"), bg=BG, fg=FG,
            font=(theme.FONT, 11, "bold"), justify="left",
        ).pack(side="left", fill="x", expand=True)

        # 说明文案
        tk.Label(
            body, text=t("db_lock.body"), bg=BG, fg=FG_DIM,
            font=(theme.FONT, 9), justify="left", anchor="w",
            wraplength=theme.px(460),
        ).pack(fill="x", pady=(theme.px(10), theme.px(10)))

        # 数据库文件路径
        path_row = tk.Frame(body, bg=BG)
        path_row.pack(fill="x", pady=(0, theme.px(8)))
        tk.Label(
            path_row, text=t("db_lock.path_label") + ":", bg=BG, fg=FG_DIM,
            font=(theme.FONT, 9),
        ).pack(side="left", padx=(0, theme.px(6)))
        self._path_var = tk.StringVar(value=self._db_path)
        path_entry = ttk.Entry(path_row, textvariable=self._path_var, state="readonly", width=48)
        path_entry.pack(side="left", fill="x", expand=True)

        # 实时重试反馈
        self.feedback_lbl = tk.Label(
            body, text="", bg=BG, fg=WARN, font=(theme.FONT, 9),
            justify="left", anchor="w", wraplength=theme.px(460),
        )
        self.feedback_lbl.pack(fill="x", pady=(theme.px(2), theme.px(10)))

        # 操作按钮区
        btn_row = ttk.Frame(body)
        btn_row.pack(fill="x")
        btn(btn_row, t("db_lock.btn_open_dir"), self._open_location).pack(side="left")
        if self._on_quit is not None:
            btn(btn_row, t("db_lock.btn_quit"), self._do_quit).pack(side="left", padx=(theme.px(6), 0))
        btn(btn_row, t("db_lock.btn_retry"), self._do_retry, style="Accent.TButton").pack(side="right")
        btn(btn_row, t("db_lock.btn_temp_mode"), self._do_temp_mode).pack(side="right", padx=(0, theme.px(8)))

        self.protocol("WM_DELETE_WINDOW", self._do_temp_mode)
        self.bind("<Escape>", lambda _e: self._do_temp_mode())
        self.bind("<Return>", lambda _e: self._do_retry())
        self.lift()
        try:
            self.focus_force()
        except Exception:
            pass

    def _open_location(self):
        _reveal_file_in_explorer(self._db_path)

    def _do_retry(self):
        if self._closed:
            return
        ok, _err = (self._on_retry() if callable(self._on_retry) else (True, ""))
        if ok:
            self.choice = "retry"
            self._closed = True
            try:
                self.destroy()
            except Exception:
                pass
        else:
            try:
                self.feedback_lbl.config(text=t("db_lock.retry_still_locked"), fg=WARN)
            except tk.TclError:
                pass

    def _do_temp_mode(self):
        if self._closed:
            return
        self.choice = "temp"
        self._closed = True
        if callable(self._on_temp_mode):
            try:
                self._on_temp_mode()
            except Exception:
                pass
        try:
            self.destroy()
        except Exception:
            pass

    def _do_quit(self):
        if self._closed:
            return
        self.choice = "quit"
        self._closed = True
        try:
            self.destroy()
        except Exception:
            pass
        if callable(self._on_quit):
            self._on_quit()

    def mark_recovered(self):
        """后台自动恢复连接时关闭弹窗。"""
        if self._closed:
            return
        self.choice = "recovered"
        self._closed = True
        try:
            if self.winfo_exists():
                self.destroy()
        except Exception:
            pass


class MainWindow:
    def __init__(self, root, config, matcher, apply_hooks, overlay=None, on_quit=None,
                 presence_engine=None):
        self.root = root
        self.config = config
        self.matcher = matcher
        self.apply_hooks = list(apply_hooks)
        self.on_quit = on_quit
        self.overlay = overlay
        self.presence_engine = presence_engine
        self._is_demo = bool(getattr(root, "_demo", False))
        self._content_area = None
        self._db_lock_banner = None
        self._db_lock_banner_lbl = None
        self._db_lock_banner_override_spec = None
        self._db_lock_dialog = None
        self._db_lock_queue = queue.Queue()
        self._db_lock_poll_after = None
        self._db_lock_init_after = None
        self._db_lock_destroyed = False
        self.notebook = None
        self.lang_bar = None
        self.lang_combo = None
        self.lang_var = None
        self.lang_icon_lbl = None
        self.update_badge = None
        self._available_update = None
        self._update_check_after = None
        self._star_bar = None
        self._star_prompt_state = None
        self._thanks_popup = None
        self._thanks_after = None
        self._usage_tick_after = None

        self.top = tk.Toplevel(root)
        self._update_title()
        w = int(config.get("ui", "main_w", default=820) * theme.SCALE)
        h = int(config.get("ui", "main_h", default=640) * theme.SCALE)
        sw = self.top.winfo_screenwidth()
        sh = self.top.winfo_screenheight()
        w = min(w, int(sw * 0.9))
        h = min(h, int(sh * 0.9))
        self.top.geometry("%dx%d" % (w, h))
        self.top.minsize(min(theme.px(700), int(sw * 0.85)), min(theme.px(520), int(sh * 0.85)))
        self.top.configure(bg=BG)
        # 关闭主窗口 = 退出整个程序（悬浮窗一并关闭）
        self.top.protocol("WM_DELETE_WINDOW", self._on_close)
        self.top.bind("<Destroy>", self._on_top_destroy, add="+")
        self.top.bind("<Unmap>", self._on_top_unmap, add="+")
        theme.enable_keyboard_navigation(self.top)
        for idx, tab_key in enumerate(("radar", "presence", "reminder", "profiles", "general"), start=1):
            self.top.bind(
                "<Control-Key-%d>" % idx,
                lambda _e, k=tab_key: self._select_tab_and_focus(k),
                add="+",
            )

        self._build_ui()
        self._setup_db_lock_watch()
        self._setup_update_check()
        self._init_usage_and_star_prompt()

    def _build_ui(self, selected_tab_key="radar", selected_radar_sub=0, selected_presence_sub=0):
        config = self.config
        matcher = self.matcher
        presence_engine = self.presence_engine
        overlay = self.overlay

        # 顶部数据库占用警告横幅（默认隐藏，仅在临时模式或数据库被锁定时展示）
        self._build_db_lock_banner()

        self._content_area = tk.Frame(self.top, bg=BG)
        self._content_area.pack(fill="both", expand=True)

        self.notebook = ttk.Notebook(self._content_area)
        self.notebook.pack(fill="both", expand=True, padx=8, pady=8)

        # ---- 1. 雷达（内置二级 Notebook：规则 / 房间 / 插件 / 雷达设置） ----
        self.radar_tab = ttk.Frame(self.notebook)
        self.radar_notebook = ttk.Notebook(self.radar_tab)
        self.radar_notebook.pack(fill="both", expand=True, padx=4, pady=(6, 2))

        self.rule_editor = RuleEditor(
            self.radar_notebook, config, get_api=lambda: self.matcher.api,
            on_rules_changed=self._on_rules_changed, matcher=matcher,
        )
        self.status_tab = StatusTab(self.radar_notebook, matcher)
        self.plugins_tab = PluginsTab(
            self.radar_notebook, matcher, config, on_plugins_changed=self._on_plugins_changed,
        )
        self.radar_settings_tab = RadarSettingsTab(
            self.radar_notebook, config, matcher, self.apply_hooks,
            on_rules_changed=self._on_rules_imported,
        )
        self.radar_notebook.add(self.rule_editor, text=" %s " % t("tab.radar.rules"))
        self.radar_notebook.add(self.status_tab, text=" %s " % t("tab.radar.room"))
        self.radar_notebook.add(self.plugins_tab, text=" %s " % t("tab.radar.plugins"))
        self.radar_notebook.add(self.radar_settings_tab, text=" %s " % t("tab.radar.settings"))
        self.radar_notebook.bind("<<NotebookTabChanged>>", self._on_tab_changed)

        # ---- 2. 状态切换 & 3. 提醒 ----
        if presence_engine is not None:
            try:
                from presence_ui import PresenceTab, ReminderTab
                self.presence_tab = PresenceTab(
                    self.notebook, config, presence_engine, matcher=matcher,
                    get_api=lambda: self.matcher.api,
                )
                self.reminder_tab = ReminderTab(
                    self.notebook, config, presence_engine, matcher=matcher,
                    get_api=lambda: self.matcher.api,
                )
            except ImportError:
                self.presence_tab = self._build_placeholder(t("tab.placeholder.presence"))
                self.reminder_tab = self._build_placeholder(t("tab.placeholder.reminder"))
        else:
            self.presence_tab = self._build_placeholder(t("tab.placeholder.presence"))
            self.reminder_tab = self._build_placeholder(t("tab.placeholder.reminder"))

        # ---- 4. 配置文件（多套规则方案：仅涵盖雷达/状态切换/提醒规则） ----
        self.profiles_tab = ProfilesTab(
            self.notebook, config,
            on_before_switch=self._flush_all_rule_editors,
            on_profile_changed=self._on_profile_changed,
        )

        # ---- 5. 通用设置 ----
        self.general_settings_tab = GeneralSettingsTab(
            self.notebook, config, matcher, self.apply_hooks, overlay=overlay,
        )
        self.settings_tab = self.general_settings_tab

        self.notebook.add(self.radar_tab, text=" %s " % t("tab.radar"))
        self.notebook.add(self.presence_tab, text=" %s " % t("tab.presence"))
        self.notebook.add(self.reminder_tab, text=" %s " % t("tab.reminder"))
        self.notebook.add(self.profiles_tab, text=" %s " % t("tab.profiles"))
        self.notebook.add(self.general_settings_tab, text=" %s " % t("tab.general"))
        self.notebook.bind("<<NotebookTabChanged>>", self._on_tab_changed)
        self.notebook.enable_traversal()
        self.radar_notebook.enable_traversal()

        # ---- 右上角语言选择器（顶层 Tab 行最右侧：新版本提示 + 线框地球图标 + 语言下拉框） ----
        self._build_language_bar()

        # ---- 底部右下角引导 Star 弹窗容器（默认隐藏，不遮挡页面元素） ----
        self._star_bar = tk.Frame(self.top, bg=BG)
        if self._star_prompt_state is not None:
            self._render_star_prompt()

        # 恢复切换前的选项卡
        self.select_tab(selected_tab_key)
        try:
            r_tabs = self.radar_notebook.tabs()
            if 0 <= selected_radar_sub < len(r_tabs):
                self.radar_notebook.select(r_tabs[selected_radar_sub])
        except Exception:
            pass
        if hasattr(self.presence_tab, "sub_notebook"):
            try:
                p_tabs = self.presence_tab.sub_notebook.tabs()
                if 0 <= selected_presence_sub < len(p_tabs):
                    self.presence_tab.sub_notebook.select(p_tabs[selected_presence_sub])
            except Exception:
                pass

    def _build_language_bar(self):
        parent = self._content_area if self._content_area is not None else self.top
        self.lang_bar = tk.Frame(parent, bg=BG)
        globe_img = theme.globe_icon_image(self.top, size=17, color=FG_DIM)
        if globe_img is not None:
            self.lang_icon_lbl = tk.Label(self.lang_bar, image=globe_img, bg=BG)
            self.lang_icon_lbl._globe_ref = globe_img
        else:
            self.lang_icon_lbl = tk.Label(self.lang_bar, text="🌐", bg=BG, fg=FG_DIM, font=(theme.FONT, 10))
        self.lang_icon_lbl.pack(side="left", padx=(0, theme.px(5)))

        cur_code = i18n.get_language()
        cur_name = i18n.LANGUAGE_NAMES.get(cur_code, i18n.LANGUAGE_NAMES[i18n.DEFAULT_LANGUAGE])
        self.lang_var = tk.StringVar(value=cur_name)
        lang_values = [name for _, name in i18n.SUPPORTED_LANGUAGES]
        self.lang_combo = ttk.Combobox(
            self.lang_bar,
            textvariable=self.lang_var,
            values=lang_values,
            width=9,
            state="readonly",
        )
        self.lang_combo.pack(side="left")
        self.lang_combo.bind("<<ComboboxSelected>>", self._on_language_selected)

        tip_text = t("app.lang_tooltip")
        for w in (self.lang_bar, self.lang_icon_lbl, self.lang_combo):
            theme.add_tooltip(w, tip_text)

        self.lang_bar.place(relx=1.0, x=-theme.px(12), y=theme.px(11), anchor="ne")
        self.lang_bar.lift()
        self.update_badge = None
        if self._available_update is not None:
            self._render_update_badge(self._available_update)

    # ---- 自动版本更新检测（静默检测，有新稳定版时在语言选择左侧展示可点击提示） ----

    def _setup_update_check(self):
        if getattr(self.root, "_disable_network_checks", False):
            return
        try:
            self._update_check_after = self.top.after(800, self._start_update_check)
        except tk.TclError:
            pass

    def _start_update_check(self):
        self._update_check_after = None
        if self._db_lock_destroyed:
            return
        update_checker.check_for_update_async(self._on_update_found_bg)

    def _on_update_found_bg(self, info):
        if self._db_lock_destroyed or not info:
            return
        try:
            self.top.after(0, lambda i=info: self._apply_available_update(i))
        except (tk.TclError, RuntimeError):
            pass

    def _apply_available_update(self, info):
        if self._db_lock_destroyed or not info:
            return
        try:
            if not self.top.winfo_exists():
                return
        except tk.TclError:
            return
        self._available_update = dict(info)
        self._render_update_badge(self._available_update)

    def _render_update_badge(self, info):
        if self.lang_bar is None or self.lang_icon_lbl is None:
            return
        if self.update_badge is not None:
            try:
                self.update_badge.destroy()
            except Exception:
                pass
            self.update_badge = None
        ver = str(info.get("version") or "").strip()
        url = str(info.get("url") or "").strip()
        if not ver or not url:
            return

        badge_bg = "#22364d"
        badge_hover = "#2d4969"
        badge_fg = "#8cc4ff"
        badge_fg_hover = "#c2e0ff"
        badge = tk.Label(
            self.lang_bar,
            text=t("update.badge", version=ver),
            bg=badge_bg,
            fg=badge_fg,
            font=(theme.FONT, 8, "bold"),
            padx=theme.px(8),
            pady=theme.px(2),
            cursor="hand2",
            highlightthickness=1,
            highlightbackground="#3b5e85",
            highlightcolor="#3b5e85",
        )
        badge.pack(side="left", before=self.lang_icon_lbl, padx=(0, theme.px(10)))
        badge.bind("<Button-1>", lambda _e, u=url: self._open_external_url(u))
        badge.bind("<Enter>", lambda _e, b=badge: b.config(bg=badge_hover, fg=badge_fg_hover))
        badge.bind("<Leave>", lambda _e, b=badge: b.config(bg=badge_bg, fg=badge_fg))
        theme.make_keyboard_activatable(
            badge,
            lambda u=url: self._open_external_url(u),
            on_focus_in=lambda _e, b=badge: b.config(bg=badge_hover, fg=badge_fg_hover),
            on_focus_out=lambda _e, b=badge: b.config(bg=badge_bg, fg=badge_fg),
            highlight_color=theme.ACCENT,
            unfocused_color="#3b5e85",
        )
        theme.add_tooltip(badge, t("update.badge_tooltip", version=ver))
        self.update_badge = badge
        self.lang_bar.lift()

    @staticmethod
    def _open_external_url(url):
        if not url:
            return
        try:
            webbrowser.open(url)
        except Exception:
            pass

    # ---- 累计使用天数统计 & 右下角引导 Star 弹窗 + 淡出「谢谢」小窗 ----

    def _init_usage_and_star_prompt(self):
        if self._is_demo or getattr(self.root, "_disable_usage_tracking", False):
            return
        self._check_usage_milestone(delay_ms=250)
        try:
            self._usage_tick_after = self.top.after(3600 * 1000, self._on_usage_hourly_tick)
        except tk.TclError:
            pass

    def _on_usage_hourly_tick(self):
        self._usage_tick_after = None
        if self._db_lock_destroyed:
            return
        try:
            if not self.top.winfo_exists():
                return
        except tk.TclError:
            return
        self._check_usage_milestone(delay_ms=0)
        try:
            self._usage_tick_after = self.top.after(3600 * 1000, self._on_usage_hourly_tick)
        except tk.TclError:
            pass

    def _check_usage_milestone(self, delay_ms=0):
        try:
            usage_tracker.record_active_day(self.config)
            due = usage_tracker.check_star_prompt(self.config)
        except Exception:
            return
        if not due or self._star_prompt_state is not None:
            return
        try:
            usage_tracker.mark_star_prompt_shown(self.config)
        except Exception:
            return
        if delay_ms > 0:
            try:
                self.top.after(
                    delay_ms,
                    lambda d=due: self.show_star_prompt(
                        show_already_starred=d["show_already_starred"],
                        active_days=d["active_days"],
                    ),
                )
            except tk.TclError:
                pass
        else:
            self.show_star_prompt(
                show_already_starred=due["show_already_starred"],
                active_days=due["active_days"],
            )

    def show_star_prompt(self, show_already_starred=False, active_days=None):
        """在程序窗口右下角展示引导 Star 弹窗（不自动消失，不遮挡主区域控件）。"""
        if self._db_lock_destroyed:
            return
        self._star_prompt_state = {
            "show_already_starred": bool(show_already_starred),
            "active_days": active_days,
        }
        self._render_star_prompt()

    def _render_star_prompt(self):
        if self._star_bar is None or self._star_prompt_state is None:
            return
        for child in self._star_bar.winfo_children():
            child.destroy()

        card_bg = "#252932"
        card_border = "#425878"
        card = tk.Frame(
            self._star_bar,
            bg=card_bg,
            highlightthickness=1,
            highlightbackground=card_border,
            highlightcolor=card_border,
            padx=theme.px(12),
            pady=theme.px(8),
        )
        card.pack(side="right", padx=(theme.px(8), theme.px(10)), pady=(0, theme.px(8)))

        top_row = tk.Frame(card, bg=card_bg)
        top_row.pack(fill="x")

        tk.Label(
            top_row, text="★", bg=card_bg, fg="#ffd166",
            font=(theme.FONT, 10, "bold"),
        ).pack(side="left", anchor="n", padx=(0, theme.px(6)))

        msg_lbl = tk.Label(
            top_row,
            text=t("star_prompt.message"),
            bg=card_bg,
            fg=FG,
            font=(theme.FONT, 9),
            justify="left",
            anchor="w",
            wraplength=theme.px(310),
        )
        msg_lbl.pack(side="left", fill="x", expand=True)

        close_lbl = tk.Label(
            top_row,
            text="×",
            bg=card_bg,
            fg=FG_DIM,
            font=(theme.FONT, 11, "bold"),
            padx=theme.px(4),
            cursor="hand2",
        )
        close_lbl.pack(side="right", anchor="ne", padx=(theme.px(8), 0))
        close_lbl.bind("<Button-1>", lambda _e: self._dismiss_star_prompt())
        close_lbl.bind("<Enter>", lambda _e: close_lbl.config(fg=FG))
        close_lbl.bind("<Leave>", lambda _e: close_lbl.config(fg=FG_DIM))
        theme.make_keyboard_activatable(
            close_lbl,
            self._dismiss_star_prompt,
            on_focus_in=lambda _e: close_lbl.config(fg=FG),
            on_focus_out=lambda _e: close_lbl.config(fg=FG_DIM),
            highlight_color=theme.ACCENT,
            unfocused_color=card_bg,
        )
        theme.add_tooltip(close_lbl, t("star_prompt.close_tip"))

        btn_row = tk.Frame(card, bg=card_bg)
        btn_row.pack(fill="x", pady=(theme.px(8), 0))

        open_btn = btn(btn_row, t("star_prompt.open_github"), self._on_star_open_github, style="Accent.TButton")
        open_btn.pack(side="right")

        if self._star_prompt_state.get("show_already_starred"):
            already_btn = btn(btn_row, t("star_prompt.already_starred"), self._on_star_already_starred)
            already_btn.pack(side="right", padx=(0, theme.px(8)))
            theme.add_tooltip(already_btn, t("star_prompt.already_starred_tip"))

        if not self._star_bar.winfo_ismapped():
            if self._content_area is not None:
                self._star_bar.pack(side="bottom", fill="x", before=self._content_area)
            else:
                self._star_bar.pack(side="bottom", fill="x")

    def _dismiss_star_prompt(self):
        self._star_prompt_state = None
        if self._star_bar is not None:
            try:
                for child in self._star_bar.winfo_children():
                    child.destroy()
                self._star_bar.pack_forget()
            except tk.TclError:
                pass

    def _on_star_open_github(self):
        self._dismiss_star_prompt()
        self._open_external_url(GITHUB_REPO_URL)
        self.show_thanks_popup()

    def _on_star_already_starred(self):
        try:
            usage_tracker.mark_starred_forever(self.config)
        except Exception:
            pass
        self._dismiss_star_prompt()
        self.show_thanks_popup()

    def _close_thanks_popup(self):
        if self._thanks_after is not None:
            try:
                self.top.after_cancel(self._thanks_after)
            except Exception:
                pass
            self._thanks_after = None
        tw = self._thanks_popup
        self._thanks_popup = None
        if tw is not None:
            try:
                if tw.winfo_exists():
                    tw.destroy()
            except Exception:
                pass

    def _on_top_unmap(self, event=None):
        if event is not None and event.widget is not self.top:
            return
        self._close_thanks_popup()

    def show_thanks_popup(self, duration_ms=2400):
        """在程序右下角弹出简短「谢谢」小窗，弹出即立刻开始平滑淡出，约 2~3 秒自动消失。"""
        if self._db_lock_destroyed:
            return
        self._close_thanks_popup()
        try:
            if not self.top.winfo_exists():
                return
        except tk.TclError:
            return

        card_bg = "#252932"
        card_border = "#425878"
        try:
            tw = tk.Toplevel(self.top)
            tw.wm_overrideredirect(True)
            try:
                tw.transient(self.top)
            except tk.TclError:
                pass
            tw.configure(bg=card_border)
            inner = tk.Frame(tw, bg=card_bg, padx=theme.px(14), pady=theme.px(7))
            inner.pack(padx=1, pady=1)
            tk.Label(
                inner,
                text=t("star_prompt.thanks"),
                bg=card_bg,
                fg="#e8f0ff",
                font=(theme.FONT, 9, "bold"),
            ).pack()
            tw.update_idletasks()

            tw_w = tw.winfo_reqwidth()
            tw_h = tw.winfo_reqheight()
            top_x = self.top.winfo_rootx()
            top_y = self.top.winfo_rooty()
            top_w = max(self.top.winfo_width(), theme.px(300))
            top_h = max(self.top.winfo_height(), theme.px(200))
            x = max(0, top_x + top_w - tw_w - theme.px(18))
            y = max(0, top_y + top_h - tw_h - theme.px(16))
            tw.wm_geometry("+%d+%d" % (x, y))
            try:
                tw.attributes("-alpha", 0.96)
            except tk.TclError:
                pass
            self._thanks_popup = tw
        except tk.TclError:
            return

        step_ms = 50
        total_steps = max(1, int(duration_ms // step_ms))
        state = {"step": 0}

        def _fade_tick():
            self._thanks_after = None
            if self._db_lock_destroyed or self._thanks_popup is not tw:
                return
            try:
                if not tw.winfo_exists() or not self.top.winfo_exists():
                    self._close_thanks_popup()
                    return
                state["step"] += 1
                if state["step"] >= total_steps:
                    self._close_thanks_popup()
                    return
                alpha = max(0.0, 0.96 * (1.0 - float(state["step"]) / float(total_steps)))
                try:
                    tw.attributes("-alpha", alpha)
                except tk.TclError:
                    pass
                self._thanks_after = self.top.after(step_ms, _fade_tick)
            except tk.TclError:
                self._close_thanks_popup()

        try:
            self._thanks_after = self.top.after(step_ms, _fade_tick)
        except tk.TclError:
            self._close_thanks_popup()

    def _current_tab_state(self):
        tab_key = "radar"
        radar_sub = 0
        pres_sub = 0
        if self.notebook is not None:
            try:
                cur = self.notebook.select()
                mapping = (
                    ("radar", self.radar_tab),
                    ("presence", self.presence_tab),
                    ("reminder", self.reminder_tab),
                    ("profiles", self.profiles_tab),
                    ("general", self.general_settings_tab),
                )
                for key, frame in mapping:
                    if str(frame) == cur:
                        tab_key = key
                        break
            except Exception:
                pass
        if hasattr(self, "radar_notebook"):
            try:
                radar_sub = self.radar_notebook.index(self.radar_notebook.select())
            except Exception:
                pass
        if hasattr(self, "presence_tab") and hasattr(self.presence_tab, "sub_notebook"):
            try:
                pres_sub = self.presence_tab.sub_notebook.index(self.presence_tab.sub_notebook.select())
            except Exception:
                pass
        return tab_key, radar_sub, pres_sub

    def _on_language_selected(self, _event=None):
        chosen = self.lang_var.get() if self.lang_var is not None else ""
        code = i18n.normalize_language(chosen)
        if code:
            self.set_language(code)

    def set_language(self, lang_code):
        """切换界面语言：持久化用户选择，刷新主面板与悬浮窗，不改动已保存的规则文本。"""
        code = i18n.normalize_language(lang_code)
        if not code:
            return
        self.config.set(code, "ui", "language")
        if code == i18n.get_language():
            if self.lang_var is not None:
                self.lang_var.set(i18n.LANGUAGE_NAMES[code])
            return

        self._flush_all_rule_editors()
        tab_key, radar_sub, pres_sub = self._current_tab_state()
        i18n.set_language(code)

        if self.matcher is not None and hasattr(self.matcher, "refresh_language"):
            try:
                self.matcher.refresh_language()
            except Exception:
                pass
        if self.presence_engine is not None and hasattr(self.presence_engine, "refresh_language"):
            try:
                self.presence_engine.refresh_language()
            except Exception:
                pass

        if self.lang_bar is not None:
            try:
                self.lang_bar.destroy()
            except Exception:
                pass
            self.lang_bar = None
        if self.notebook is not None:
            try:
                self.notebook.destroy()
            except Exception:
                pass
            self.notebook = None
        if self._content_area is not None:
            try:
                self._content_area.destroy()
            except Exception:
                pass
            self._content_area = None
        if self._star_bar is not None:
            try:
                self._star_bar.destroy()
            except Exception:
                pass
            self._star_bar = None
        if self._db_lock_banner is not None:
            try:
                self._db_lock_banner.destroy()
            except Exception:
                pass
            self._db_lock_banner = None
            self._db_lock_banner_lbl = None

        self._build_ui(
            selected_tab_key=tab_key,
            selected_radar_sub=radar_sub,
            selected_presence_sub=pres_sub,
        )
        if hasattr(self, "status_tab"):
            try:
                self.status_tab._refresh()
            except Exception:
                pass
        self._sync_db_lock_banner()
        self._update_title()
        if self.overlay is not None and hasattr(self.overlay, "apply_language"):
            try:
                self.overlay.apply_language()
            except Exception:
                pass

    def _update_title(self):
        pname = t("default_rules.profile_name")
        if hasattr(self.config, "get_active_rule_profile"):
            active = self.config.get_active_rule_profile()
            if active and active.get("name"):
                pname = active["name"]
        title = "%s · [%s]" % (t("app.name"), pname)
        if self._is_demo:
            title += t("app.demo_suffix")
        self.top.title(title)

    def _build_placeholder(self, text):
        frame = ttk.Frame(self.notebook, padding=16)
        ttk.Label(frame, text=text, style="Dim.TLabel").pack(anchor="w")
        return frame

    def select_tab(self, tab_name):
        mapping = {
            "radar": self.radar_tab,
            "presence": self.presence_tab,
            "reminder": self.reminder_tab,
            "profiles": self.profiles_tab,
            "general": self.general_settings_tab,
        }
        target = mapping.get(tab_name)
        if target is not None:
            self.notebook.select(target)

    def _select_tab_and_focus(self, tab_name):
        self.select_tab(tab_name)
        if self.notebook is not None:
            try:
                self.notebook.focus_set()
            except tk.TclError:
                pass
        return "break"

    def _flush_all_rule_editors(self):
        if hasattr(self, "rule_editor") and getattr(self.rule_editor, "_pending_wb", None):
            self.rule_editor._flush_wb()
        for tab_attr in ("presence_tab", "reminder_tab"):
            tab = getattr(self, tab_attr, None)
            if tab is not None and hasattr(tab, "flush_pending"):
                tab.flush_pending()

    def _on_tab_changed(self, event=None):
        self._flush_all_rule_editors()
        if hasattr(self, "profiles_tab"):
            try:
                if self.notebook.select() == str(self.profiles_tab):
                    self.profiles_tab.refresh()
            except Exception:
                pass

    def _on_profile_changed(self, activated=False):
        self._update_title()
        if not activated:
            return
        if hasattr(self, "rule_editor"):
            try:
                self.rule_editor.reload_from_config()
            except Exception:
                pass
        reloaded_engine = False
        for tab_attr in ("presence_tab", "reminder_tab"):
            tab = getattr(self, tab_attr, None)
            if tab is not None and hasattr(tab, "reload_from_config"):
                try:
                    tab.reload_from_config()
                    reloaded_engine = True
                except Exception:
                    pass
        if not reloaded_engine and self.presence_engine is not None:
            if getattr(self.presence_engine, "_demo_reminder_rules", None) is not None:
                self.presence_engine._demo_reminder_rules = None
            self.presence_engine.reload_settings()
        if self.matcher is not None:
            self.matcher.reload_settings()
            self.matcher.rescan(immediate=True)
        if hasattr(self, "status_tab"):
            try:
                self.status_tab._refresh()
            except Exception:
                pass

    def _on_plugins_changed(self):
        if hasattr(self, "rule_editor"):
            try:
                self.rule_editor._refresh_plugin_buttons()
                self.rule_editor._reload_tree()
            except Exception:
                pass
        self._on_rules_changed()

    def _on_rules_changed(self):
        if self.matcher:
            self.matcher.rescan(immediate=True)
        if hasattr(self, "status_tab"):
            try:
                self.status_tab._refresh()
            except Exception:
                pass
        for tab_attr in ("presence_tab", "reminder_tab"):
            tab = getattr(self, tab_attr, None)
            if tab is not None and hasattr(tab, "refresh_radar_rules"):
                try:
                    tab.refresh_radar_rules()
                except Exception:
                    pass

    def _on_rules_imported(self):
        self.rule_editor.reload_from_config()
        self._on_rules_changed()

    def _reload_rules(self):
        self._on_rules_imported()

    def show(self, tab=None):
        self.top.deiconify()
        self.top.lift()
        self.top.focus_force()
        self._update_title()
        self.general_settings_tab.refresh()
        self.radar_settings_tab.refresh()
        if hasattr(self, "profiles_tab"):
            self.profiles_tab.refresh()
        if tab:
            self.select_tab(tab)
        if self.notebook is not None:
            try:
                cur_focus = self.top.focus_get()
                if cur_focus is None or cur_focus is self.top:
                    self.notebook.focus_set()
            except tk.TclError:
                pass

    # ---- 缓存数据库占用检测与提示 ----

    def _get_cache(self):
        return getattr(self.matcher, "cache", None) if self.matcher is not None else None

    def _build_db_lock_banner(self):
        banner = tk.Frame(
            self.top, bg="#453008",
            highlightthickness=1, highlightbackground=WARN, highlightcolor=WARN,
            padx=theme.px(10), pady=theme.px(5),
        )
        # 右侧按钮先 pack，避免多语言长告警文案在窄宽下把按钮挤扁
        btn_wrap = tk.Frame(banner, bg="#453008")
        btn_wrap.pack(side="right", padx=(theme.px(8), 0))
        btn(btn_wrap, t("db_lock.banner_btn_open"), self._open_db_location).pack(side="right", padx=(theme.px(6), 0))
        btn(btn_wrap, t("db_lock.banner_btn_retry"), self._on_banner_retry, style="Accent.TButton").pack(side="right")

        lbl = tk.Label(
            banner, text="", bg="#453008", fg="#ffe6a3",
            font=(theme.FONT, 9), anchor="w", justify="left",
        )
        lbl.pack(side="left", fill="x", expand=True)

        def _sync_banner_wrap(_event=None):
            try:
                if not banner.winfo_exists() or not lbl.winfo_exists():
                    return
                bw = banner.winfo_width()
                rw = btn_wrap.winfo_reqwidth()
                if bw > 1:
                    lbl.configure(wraplength=max(theme.px(160), bw - rw - theme.px(32)))
            except tk.TclError:
                pass

        banner.bind("<Configure>", _sync_banner_wrap, add="+")
        self._db_lock_banner = banner
        self._db_lock_banner_lbl = lbl

    def _sync_db_lock_banner(self, override_text=None, override_spec=None):
        if i18n.is_spec(override_spec):
            self._db_lock_banner_override_spec = override_spec
        elif override_text is None and self._db_lock_banner_override_spec is not None:
            override_text = i18n.render_spec(self._db_lock_banner_override_spec)
        if self._db_lock_banner is None or self._db_lock_banner_lbl is None:
            return
        cache = self._get_cache()
        if cache is None or not hasattr(cache, "get_lock_status"):
            self._db_lock_banner_override_spec = None
            self._db_lock_banner.pack_forget()
            return
        st = cache.get_lock_status()
        if st.get("temporary_mode") or st.get("locked"):
            text = override_text or (
                i18n.render_spec(self._db_lock_banner_override_spec)
                if self._db_lock_banner_override_spec is not None
                else (t("db_lock.banner_temp") if st.get("temporary_mode") else t("db_lock.banner_locked"))
            )
            self._db_lock_banner_lbl.config(text=text)
            if not self._db_lock_banner.winfo_ismapped():
                if self._content_area is not None:
                    self._db_lock_banner.pack(
                        side="top", fill="x", padx=8, pady=(8, 0), before=self._content_area,
                    )
                else:
                    self._db_lock_banner.pack(side="top", fill="x", padx=8, pady=(8, 0))
        else:
            self._db_lock_banner_override_spec = None
            self._db_lock_banner.pack_forget()

    def _setup_db_lock_watch(self):
        cache = self._get_cache()
        if cache is None or not hasattr(cache, "add_lock_listener"):
            return
        cache.add_lock_listener(self._on_db_lock_event_bg)
        self._sync_db_lock_banner()
        if getattr(cache, "is_locked", False):
            self._db_lock_init_after = self.top.after(120, self._check_initial_db_lock)
        self._db_lock_poll_after = self.top.after(300, self._poll_db_lock)

    def _on_db_lock_event_bg(self, event):
        """后台线程回调：只入队，绝不在此直接触碰 Tkinter。"""
        if not self._db_lock_destroyed:
            self._db_lock_queue.put(event)

    def _check_initial_db_lock(self):
        self._db_lock_init_after = None
        if self._db_lock_destroyed:
            return
        cache = self._get_cache()
        if cache is not None and getattr(cache, "is_locked", False):
            self._handle_db_lock_event(cache.get_lock_status())

    def _poll_db_lock(self):
        self._db_lock_poll_after = None
        if self._db_lock_destroyed:
            return
        try:
            if not self.top.winfo_exists():
                return
        except tk.TclError:
            return
        latest = None
        try:
            while True:
                latest = self._db_lock_queue.get_nowait()
        except queue.Empty:
            pass
        if latest is not None:
            self._handle_db_lock_event(latest)
        try:
            if not self._db_lock_destroyed and self.top.winfo_exists():
                self._db_lock_poll_after = self.top.after(300, self._poll_db_lock)
        except tk.TclError:
            pass

    def _emit_db_status(self, text_or_spec, level="info"):
        if self.matcher is not None and hasattr(self.matcher, "_status"):
            try:
                if i18n.is_spec(text_or_spec):
                    self.matcher._status(None, level=level, text_spec=text_or_spec)
                else:
                    self.matcher._status(text_or_spec, level=level)
            except Exception:
                pass

    def _handle_db_lock_event(self, event):
        if self._db_lock_destroyed:
            return
        locked = bool(event.get("locked"))
        temp_mode = bool(event.get("temporary_mode"))
        if locked and not temp_mode:
            self._db_lock_banner_override_spec = None
            self._sync_db_lock_banner()
            self._emit_db_status(i18n.spec("db_lock.overlay_locked"), level="warn")
            self._show_db_lock_dialog(event.get("path") or "")
        elif temp_mode:
            self._sync_db_lock_banner()
        else:
            self._on_db_recovered(rescan=False)

    def _show_db_lock_dialog(self, db_path=""):
        if self._db_lock_destroyed:
            return
        dlg = self._db_lock_dialog
        if dlg is not None:
            try:
                if dlg.winfo_exists():
                    dlg.lift()
                    return dlg
            except tk.TclError:
                pass
            self._db_lock_dialog = None
        cache = self._get_cache()
        path = db_path or (getattr(cache, "path", "") if cache is not None else "")
        dlg = DatabaseLockedDialog(
            self.top,
            db_path=path,
            on_retry=self._retry_db_connection,
            on_temp_mode=self._enter_db_temp_mode,
            on_quit=self._on_close,
        )
        self._db_lock_dialog = dlg
        return dlg

    def _retry_db_connection(self):
        cache = self._get_cache()
        if cache is None or not hasattr(cache, "retry_connection"):
            return True, ""
        ok, err = cache.retry_connection()
        if ok:
            self._on_db_recovered(rescan=True)
        return ok, err

    def _on_banner_retry(self):
        ok, _err = self._retry_db_connection()
        if not ok:
            self._sync_db_lock_banner(override_spec=i18n.spec("db_lock.banner_still_locked"))

    def _enter_db_temp_mode(self):
        cache = self._get_cache()
        if cache is not None and hasattr(cache, "set_temporary_mode"):
            cache.set_temporary_mode(True)
        self._db_lock_banner_override_spec = None
        self._sync_db_lock_banner()
        self._emit_db_status(i18n.spec("db_lock.overlay_temp"), level="warn")

    def _open_db_location(self):
        cache = self._get_cache()
        path = getattr(cache, "path", "") if cache is not None else getattr(self.config, "cache_path", "")
        _reveal_file_in_explorer(path)

    def _on_db_recovered(self, rescan=True):
        had_alert = False
        dlg = self._db_lock_dialog
        self._db_lock_dialog = None
        if dlg is not None:
            had_alert = True
            try:
                dlg.mark_recovered()
            except Exception:
                pass
        if self._db_lock_banner is not None and self._db_lock_banner.winfo_ismapped():
            had_alert = True
        self._db_lock_banner_override_spec = None
        self._sync_db_lock_banner()
        if had_alert or rescan:
            self._emit_db_status(i18n.spec("db_lock.overlay_recovered"), level="info")
        if rescan and self.matcher is not None and hasattr(self.matcher, "rescan"):
            try:
                self.matcher.rescan(immediate=True)
            except Exception:
                pass

    def _on_top_destroy(self, event=None):
        if event is not None and event.widget is not self.top:
            return
        self._db_lock_destroyed = True
        self._close_thanks_popup()
        for attr in ("_db_lock_poll_after", "_db_lock_init_after", "_update_check_after", "_usage_tick_after"):
            aid = getattr(self, attr, None)
            if aid:
                try:
                    self.top.after_cancel(aid)
                except Exception:
                    pass
                setattr(self, attr, None)
        cache = self._get_cache()
        if cache is not None and hasattr(cache, "remove_lock_listener"):
            try:
                cache.remove_lock_listener(self._on_db_lock_event_bg)
            except Exception:
                pass

    def _on_close(self):
        self._flush_all_rule_editors()
        if self.on_quit:
            self.on_quit()
        else:
            self.top.destroy()


class RuleEditor(ttk.Frame):
    def __init__(self, parent, config, get_api=None, on_rules_changed=None, matcher=None):
        super().__init__(parent, padding=6)
        self.config = config
        self.get_api = get_api or (lambda: None)
        self.on_rules_changed = on_rules_changed
        self.matcher = matcher
        self.selected_id = None
        self._pending_wb = {}     # rule_id -> writeback 函数
        self._wb_after = None
        self.bind("<Destroy>", self._on_destroy, add="+")

        # 第 1 行：新增规则按钮区（自动换行，不裁剪、无滚动条）
        self.add_bar = _FlowFrame(self, hgap=4, vgap=4)
        self.add_bar.pack(fill="x", pady=(0, 4))
        self._refresh_plugin_buttons()

        # 第 2 行：当前选中规则操作栏
        action_bar = ttk.Frame(self)
        action_bar.pack(fill="x", pady=(0, 6))
        btn(action_bar, t("common.copy"), self._copy_rule).pack(side="left")
        btn(action_bar, t("common.delete"), self._delete).pack(side="left", padx=(4, 0))
        btn(action_bar, t("common.move_up"), lambda: self._move(-1)).pack(side="left", padx=(12, 0))
        btn(action_bar, t("common.move_down"), lambda: self._move(1)).pack(side="left", padx=(4, 0))
        self.rule_count_lbl = ttk.Label(action_bar, text="", style="Dim.TLabel")
        self.rule_count_lbl.pack(side="right")

        columns = ("enabled", "name", "type", "summary")
        tree_wrap = ttk.Frame(self)
        tree_wrap.pack(fill="x")
        tree_wrap.columnconfigure(0, weight=1)
        self.tree = ttk.Treeview(tree_wrap, columns=columns, show="headings", height=6, selectmode="browse")
        theme.fit_tree_columns(self.tree, (
            ("enabled", t("rule_editor.col.enabled"), 48, "w", False),
            ("name", t("rule_editor.col.name"), 170, "w", False),
            ("type", t("rule_editor.col.type"), 96, "w", False),
            ("summary", t("rule_editor.col.summary"), 320, "w", True),
        ))
        tree_scroll = theme.AutoScrollbar(tree_wrap, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=tree_scroll.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        tree_scroll.grid(row=0, column=1, sticky="ns")
        self.tree.tag_configure("dim", foreground=FG_DIM)
        self.tree.bind("<<TreeviewSelect>>", self._on_select)

        # 下方规则编辑表单放入可滚动容器，避免矮窗口或长多语言提示挤压内部按钮
        self._form_scroll_box = theme.ScrollableFrame(
            self, bg=BG, pad_right=2, fill_viewport=True, fit_child_height=True,
        )
        self._form_scroll_box.pack(fill="both", expand=True, pady=(8, 0))
        self._form_canvas = self._form_scroll_box.canvas
        self._form_scroll = self._form_scroll_box.scrollbar
        self.form_holder = self._form_scroll_box.inner
        self._sync_form_viewport = self._form_scroll_box.sync

        self._reload_tree()
        if self.tree.get_children():
            first_iid = self.tree.get_children()[0]
            self.tree.selection_set(first_iid)
            self.tree.focus(first_iid)

    def _on_destroy(self, event=None):
        if (event is None or event.widget is self) and self._wb_after:
            try:
                self.after_cancel(self._wb_after)
            except Exception:
                pass
            self._wb_after = None

    # ---- 即时写回 ----

    def _queue_wb(self, rule_id, fn):
        self._pending_wb[rule_id] = fn
        if self._wb_after:
            self.after_cancel(self._wb_after)
        self._wb_after = self.after(WRITEBACK_DEBOUNCE_MS, self._flush_wb)

    def _flush_wb(self):
        if self._wb_after:
            self.after_cancel(self._wb_after)
            self._wb_after = None
        fns = list(self._pending_wb.values())
        self._pending_wb.clear()
        changed = False
        for fn in fns:
            try:
                fn()
                changed = True
            except Exception:
                pass
        if changed and self.on_rules_changed:
            try:
                self.on_rules_changed()
            except Exception:
                pass

    def _update_rule_count(self):
        if hasattr(self, "rule_count_lbl"):
            rules = self._rules()
            enabled_cnt = sum(1 for r in rules if r.get("enabled", True))
            self.rule_count_lbl.config(text=t("rule_editor.rule_count", total=len(rules), enabled=enabled_cnt))

    def _refresh_tree_item(self, rule):
        iid = rule.get("id")
        if iid and self.tree.exists(iid):
            tags = self._rule_tags(rule)
            if tags and tags[0].startswith("c:"):
                self.tree.tag_configure(tags[0], foreground=tags[0][2:])
            self.tree.item(iid, values=tree_values(rule, self.matcher), tags=tags)
        self._update_rule_count()

    # ---- 列表 ----

    def _rules(self):
        return self.config.rules

    @staticmethod
    def _rule_tags(rule):
        """行标签：自定义颜色的规则整行文字用该颜色，禁用的置灰。"""
        if not rule.get("enabled", True):
            return ("dim",)
        color = str(rule.get("color") or "").strip()
        return ("c:" + color,) if color else ()

    def _reload_tree(self):
        selected = self.selected_id
        self.tree.delete(*self.tree.get_children())
        for rule in self._rules():
            tags = self._rule_tags(rule)
            if tags and tags[0].startswith("c:"):
                self.tree.tag_configure(tags[0], foreground=tags[0][2:])
            self.tree.insert("", "end", iid=rule.get("id", ""),
                             values=tree_values(rule, self.matcher), tags=tags)
        if selected and selected in self.tree.get_children():
            self.tree.selection_set(selected)
        elif self.tree.get_children():
            self.tree.selection_set(self.tree.get_children()[0])
        self._update_rule_count()

    def reload_from_config(self):
        """切换配置文件或导入规则后，彻底重建规则列表与右侧编辑表单。"""
        if self._wb_after:
            try:
                self.after_cancel(self._wb_after)
            except Exception:
                pass
            self._wb_after = None
        self._pending_wb.clear()
        self.selected_id = None
        self._reload_tree()
        children = self.tree.get_children()
        if children:
            self.tree.selection_set(children[0])
            self._on_select()
        else:
            for w in self.form_holder.winfo_children():
                w.destroy()

    def _refresh_plugin_buttons(self):
        if not hasattr(self, "add_bar"):
            return
        self.add_bar.clear()
        builtin_specs = (
            (t("rule_editor.add_keyword"), KEYWORD),
            (t("rule_editor.add_regex"), REGEX),
            (t("rule_editor.add_language"), LANGUAGE),
            (t("rule_editor.add_llm"), LLM),
            (t("rule_editor.add_exclude"), EXCLUDE),
            (t("rule_editor.add_mutual"), MUTUAL),
        )
        for label, rtype in builtin_specs:
            self.add_bar.add(btn(self.add_bar, label, lambda rt=rtype: self._add(rt)))
        pm = getattr(self.matcher, "plugin_manager", None) if self.matcher else None
        if pm:
            for idx, rt in enumerate(pm.get_available_rule_types()):
                name = rt.get("name") or t("rule_type.plugin")
                self.add_bar.add(
                    btn(self.add_bar, "+ " + name, lambda r=rt: self._add_plugin_rule(r)),
                    gap_before=6 if idx == 0 else 0,
                )
        self.add_bar.relayout()

    def _add_plugin_rule(self, rt):
        rules = self._rules()
        new_rule = {
            "id": self.config.new_rule_id(),
            "type": rt.get("type", "plugin"),
            "plugin_id": rt.get("plugin_id", ""),
            "name": rt.get("default_name") or rt.get("name") or t("rule_editor.new.plugin"),
            "color": rt.get("default_color") or "#ffd700",
            "enabled": True,
        }
        for f in rt.get("fields", []):
            k = f.get("key")
            if k:
                new_rule[k] = f.get("default", "")
        rules.append(new_rule)
        self._save_rules(rules, select_id=new_rule["id"])

    def _on_select(self, _=None):
        if self._pending_wb:
            self._flush_wb()
        selection = self.tree.selection()
        if not selection:
            return
        self.selected_id = selection[0]
        rule = next((r for r in self._rules() if r.get("id") == self.selected_id), None)
        if rule:
            self._build_form(rule)

    # ---- 增删改 ----

    def _add(self, rule_type):
        rules = self._rules()
        defaults = {
            KEYWORD: {"name": t("rule_editor.new.keyword"), "keywords": [], "mode": "any", "fields": ["bio"]},
            REGEX: {"name": t("rule_editor.new.regex"), "pattern": "", "fields": ["bio", "bioLinks"]},
            LANGUAGE: {"name": t("rule_editor.new.language"), "languages": [], "mode": "any"},
            LLM: {"name": t("rule_editor.new.llm"), "prompt": "", "min_bio_length": 0},
            EXCLUDE: {"name": t("rule_editor.new.exclude"), "exclude_self": True, "exclude_friends": False,
                      "users": []},
            MUTUAL: {"name": t("rule_editor.new.mutual"), "operator": ">=", "count": 5,
                     "limit_users": False, "users": []},
        }
        rule = {"id": self.config.new_rule_id(), "type": rule_type, "enabled": True,
                **defaults[rule_type]}
        rules.append(rule)
        self._save_rules(rules, select_id=rule["id"])

    def _copy_rule(self):
        rule = self._current_rule()
        if not rule:
            return
        import copy
        new_rule = copy.deepcopy(rule)
        new_rule["id"] = self.config.new_rule_id()
        new_rule["name"] = rule.get("name", "") + t("common.copy_suffix")
        rules = self._rules()
        rules.insert(rules.index(rule) + 1, new_rule)
        self._save_rules(rules, select_id=new_rule["id"])

    def _delete(self):
        rule = self._current_rule()
        if not rule:
            return
        rules = [r for r in self._rules() if r is not rule]
        self._pending_wb.pop(rule.get("id"), None)
        self.selected_id = None
        self._save_rules(rules)

    def _move(self, delta):
        rule = self._current_rule()
        if not rule:
            return
        rules = self._rules()
        i = rules.index(rule)
        j = i + delta
        if 0 <= j < len(rules):
            rules[i], rules[j] = rules[j], rules[i]
            self._save_rules(rules, select_id=rule["id"])

    def _current_rule(self):
        return next((r for r in self._rules() if r.get("id") == self.selected_id), None)

    def _save_rules(self, rules, select_id=None):
        self.config.set(rules, "rules")
        self.selected_id = select_id or self.selected_id
        self._reload_tree()
        if self.on_rules_changed:
            try:
                self.on_rules_changed()
            except Exception:
                pass

    # ---- 表单（更改即时写回配置） ----

    def _build_form(self, rule):
        for child in self.form_holder.winfo_children():
            child.destroy()
        form = ttk.Frame(self.form_holder)
        form.pack(fill="both", expand=True)
        rule_id = rule.get("id")

        err_label = ttk.Label(form, text="")
        row = 0

        ttk.Label(form, text=t("rule_editor.label.name")).grid(row=row, column=0, sticky="e", padx=(0, 6), pady=4)
        name_var = tk.StringVar(value=rule.get("name", ""))
        name_entry = ttk.Entry(form, textvariable=name_var, width=16)
        name_entry.grid(row=row, column=1, sticky="we", pady=4)

        # 标签颜色：色板放在名称与启用之间的空闲空间，选中色用于悬浮窗标签文字（单 Tab 停靠，左右键选色）
        color_selected = {"v": str(rule.get("color") or "")}
        color_frame = tk.Frame(
            form,
            bg=BG,
            takefocus=1,
            highlightthickness=1,
            highlightbackground=BG,
            highlightcolor=theme.ACCENT,
            padx=1,
            pady=1,
        )
        color_frame.grid(row=row, column=2, sticky="w", padx=(12, 0))
        swatches = []
        swatch_focus = {"active": False, "idx": 0}
        for idx_c, c in enumerate(theme.RULE_COLORS):
            sw = tk.Frame(color_frame, width=theme.px(14), height=theme.px(14),
                          background=c, highlightthickness=1,
                          highlightbackground=BORDER, highlightcolor=BORDER,
                          cursor="hand2")
            sw.pack(side="left", padx=theme.px(1))
            sw.pack_propagate(False)
            swatches.append((sw, c))
            sw.bind("<Button-1>", lambda e, cc=c, i=idx_c: (color_frame.focus_set(), _pick_at(i, cc)))
        theme.add_tooltip(color_frame, t("rule_editor.tooltip.color"))

        def repaint_color():
            for i, (sw, c) in enumerate(swatches):
                sel = color_selected["v"] == c
                cur = swatch_focus["active"] and swatch_focus["idx"] == i
                if cur:
                    sw.configure(highlightthickness=theme.px(2),
                                 highlightbackground=theme.ACCENT,
                                 highlightcolor=theme.ACCENT)
                elif sel:
                    sw.configure(highlightthickness=theme.px(2),
                                 highlightbackground=FG,
                                 highlightcolor=FG)
                else:
                    sw.configure(highlightthickness=1,
                                 highlightbackground=BORDER,
                                 highlightcolor=BORDER)

        def pick(cc):
            color_selected["v"] = "" if color_selected["v"] == cc else cc
            repaint_color()
            flush_now()

        def _pick_at(i, cc):
            swatch_focus["idx"] = i
            pick(cc)

        def _color_focus_in(_e=None):
            swatch_focus["active"] = True
            cur_val = color_selected["v"]
            if cur_val in theme.RULE_COLORS:
                swatch_focus["idx"] = theme.RULE_COLORS.index(cur_val)
            repaint_color()

        def _color_focus_out(_e=None):
            swatch_focus["active"] = False
            repaint_color()

        def _color_step(delta):
            if not swatches:
                return "break"
            swatch_focus["idx"] = (swatch_focus["idx"] + delta) % len(swatches)
            repaint_color()
            return "break"

        def _color_jump(idx):
            if swatches and 0 <= idx < len(swatches):
                swatch_focus["idx"] = idx
                repaint_color()
            return "break"

        def _color_toggle(_e=None):
            if swatches:
                pick(swatches[swatch_focus["idx"]][1])
            return "break"

        def _color_clear(_e=None):
            if color_selected["v"]:
                color_selected["v"] = ""
                repaint_color()
                flush_now()
            return "break"

        color_frame.bind("<FocusIn>", _color_focus_in)
        color_frame.bind("<FocusOut>", _color_focus_out)
        color_frame.bind("<Left>", lambda _e: _color_step(-1))
        color_frame.bind("<Right>", lambda _e: _color_step(1))
        color_frame.bind("<Home>", lambda _e: _color_jump(0))
        color_frame.bind("<End>", lambda _e: _color_jump(len(swatches) - 1))
        color_frame.bind("<space>", _color_toggle)
        color_frame.bind("<Return>", _color_toggle)
        color_frame.bind("<KP_Enter>", _color_toggle)
        color_frame.bind("<Delete>", _color_clear)
        color_frame.bind("<BackSpace>", _color_clear)

        repaint_color()

        enabled_var = tk.BooleanVar(value=rule.get("enabled", True))
        ttk.Checkbutton(form, text=t("common.enabled"), variable=enabled_var, command=lambda: flush_now()).grid(
            row=row, column=3, sticky="w", padx=(12, 0), pady=4)
        row += 1

        field_vars = {}
        keywords = []
        selected_langs = []
        mode_var = None
        pattern_var = None
        prompt_text = None
        test_result = None
        kw_listbox = None

        if rule.get("type") == KEYWORD:
            keywords = list(rule.get("keywords") or [])
            ttk.Label(form, text=t("rule_editor.label.keywords")).grid(row=row, column=0, sticky="ne", padx=(0, 6), pady=4)
            kw_box = ttk.Frame(form)
            kw_box.grid(row=row, column=1, columnspan=3, sticky="nsew", pady=4)

            list_wrap = ttk.Frame(kw_box)
            list_wrap.pack(side="left", fill="both", expand=True)
            list_wrap.columnconfigure(0, weight=1)
            list_wrap.rowconfigure(0, weight=1)
            kw_listbox = tk.Listbox(list_wrap, height=6, bg=BG_INPUT, fg=FG, relief="flat",
                                    highlightthickness=1, highlightbackground=BORDER,
                                    selectbackground="#34435c", font=(theme.FONT, 9),
                                    exportselection=False, activestyle="none")
            kw_listbox.grid(row=0, column=0, sticky="nsew")
            kw_scroll = theme.AutoScrollbar(list_wrap, orient="vertical", command=kw_listbox.yview)
            kw_scroll.grid(row=0, column=1, sticky="ns")
            kw_listbox.config(yscrollcommand=kw_scroll.set)
            for k in keywords:
                kw_listbox.insert("end", k)

            kw_tools = ttk.Frame(kw_box)
            kw_tools.pack(side="left", fill="y", padx=(8, 0))
            new_kw_var = tk.StringVar()
            new_kw_entry = ttk.Entry(kw_tools, textvariable=new_kw_var, width=16)
            new_kw_entry.pack(fill="x")

            def add_kw(_=None):
                k = new_kw_var.get().strip()
                if not k:
                    return
                if k in keywords:
                    err_label.config(text=t("rule_editor.err.kw_exists", kw=short_text(k, 12)), foreground=WARN)
                    return
                keywords.append(k)
                kw_listbox.insert("end", k)
                new_kw_var.set("")
                err_label.config(text="")
                flush_now()

            def del_kw(_=None):
                for i in reversed(kw_listbox.curselection()):
                    del keywords[i]
                    kw_listbox.delete(i)
                flush_now()

            btn(kw_tools, t("common.add"), add_kw).pack(fill="x", pady=(6, 0))
            btn(kw_tools, t("common.remove_selected"), del_kw).pack(fill="x", pady=(4, 0))
            new_kw_entry.bind("<Return>", add_kw)
            kw_listbox.bind("<Double-Button-1>", del_kw)
            kw_listbox.bind("<Delete>", del_kw)
            kw_listbox.bind("<BackSpace>", del_kw)
            theme.add_tooltip(new_kw_entry, t("rule_editor.tooltip.new_kw"))
            theme.add_tooltip(kw_listbox, t("rule_editor.tooltip.kw_list"))
            row += 1
            ttk.Label(form, text=t("rule_editor.label.match_mode")).grid(row=row, column=0, sticky="e", padx=(0, 6), pady=4)
            mode_var = tk.StringVar(value=rule.get("mode", "any"))
            mode_box = ttk.Frame(form)
            mode_box.grid(row=row, column=1, columnspan=3, sticky="w", pady=4)
            ttk.Radiobutton(mode_box, text=t("rule_editor.mode.any"), variable=mode_var, value="any",
                            command=lambda: flush_now()).pack(side="left")
            ttk.Radiobutton(mode_box, text=t("rule_editor.mode.all"), variable=mode_var, value="all",
                            command=lambda: flush_now()).pack(side="left", padx=(10, 0))
            row += 1
        elif rule.get("type") == REGEX:
            ttk.Label(form, text=t("rule_editor.label.regex")).grid(row=row, column=0, sticky="e", padx=(0, 6), pady=4)
            pattern_var = tk.StringVar(value=rule.get("pattern", ""))
            ttk.Entry(form, textvariable=pattern_var, width=42).grid(row=row, column=1, columnspan=3, sticky="we", pady=4)
            row += 1
            ttk.Label(form, text=t("rule_editor.label.test_text")).grid(row=row, column=0, sticky="e", padx=(0, 6), pady=4)
            test_var = tk.StringVar()
            ttk.Entry(form, textvariable=test_var, width=42).grid(row=row, column=1, columnspan=3, sticky="we", pady=4)
            row += 1
            test_result = ttk.Label(form, text="", foreground=FG_DIM)
            test_result.grid(row=row, column=1, columnspan=3, sticky="w", pady=(0, 4))
            theme.bind_wraplength(test_result, form, pad=130)
            row += 1

            def update_test(_=None):
                pattern = pattern_var.get()
                try:
                    compiled = re.compile(pattern, re.IGNORECASE)
                except re.error as exc:
                    test_result.config(text=t("rule_editor.regex.error", err=exc), foreground=WARN)
                    return
                m = compiled.search(test_var.get())
                if not test_var.get():
                    test_result.config(text=t("rule_editor.regex.prompt"), foreground=FG_DIM)
                elif m:
                    test_result.config(text=t("rule_editor.regex.matched", text=m.group(0)), foreground=OK)
                else:
                    test_result.config(text=t("rule_editor.regex.unmatched"), foreground=FG_DIM)

            pattern_var.trace_add("write", lambda *_: (update_test(), queue()))
            test_var.trace_add("write", update_test)
        elif rule.get("type") == LLM:
            ttk.Label(form, text=t("rule_editor.label.prompt")).grid(row=row, column=0, sticky="ne", padx=(0, 6), pady=4)
            prompt_text = tk.Text(form, height=5, wrap="word", bg=BG_INPUT, fg=FG,
                                  insertbackground=FG, selectbackground="#34435c", selectforeground=FG,
                                  relief="flat", padx=6, pady=4,
                                  highlightthickness=1, highlightbackground=BORDER,
                                  font=(theme.FONT, 9))
            prompt_text.insert("1.0", rule.get("prompt", ""))
            prompt_text.grid(row=row, column=1, columnspan=3, sticky="nsew", pady=4)

            def on_prompt_modified(_=None):
                prompt_text.edit_modified(False)
                queue()

            prompt_text.bind("<<Modified>>", on_prompt_modified)
            row += 1

            ttk.Label(form, text=t("rule_editor.label.min_bio_length")).grid(
                row=row, column=0, sticky="e", padx=(0, 6), pady=4
            )
            min_len_row = ttk.Frame(form)
            min_len_row.grid(row=row, column=1, columnspan=3, sticky="w", pady=4)
            try:
                init_min_len = max(0, int(rule.get("min_bio_length", 0) or 0))
            except (TypeError, ValueError):
                init_min_len = 0
            min_bio_len_var = tk.StringVar(value=str(init_min_len))
            ttk.Entry(min_len_row, textvariable=min_bio_len_var, width=8).pack(side="left")
            unit_txt = t("rule_editor.llm.min_len_unit")
            if unit_txt:
                ttk.Label(min_len_row, text=unit_txt).pack(side="left", padx=(4, 0))
            min_bio_len_var.trace_add("write", lambda *_: queue())
            row += 1
            min_len_hint = ttk.Label(
                form, text=t("rule_editor.llm.min_len_hint"), style="Dim.TLabel", justify="left"
            )
            min_len_hint.grid(row=row, column=1, columnspan=3, sticky="we", pady=(0, 4))
            theme.bind_wraplength(min_len_hint, form, pad=130)
            row += 1
        elif rule.get("type") == EXCLUDE:
            self_var = tk.BooleanVar(value=rule.get("exclude_self", False))
            ttk.Checkbutton(form, text=t("rule_editor.exclude.self"), variable=self_var,
                            command=lambda: flush_now()).grid(row=row, column=1, columnspan=3, sticky="w", pady=4)
            row += 1
            friends_var = tk.BooleanVar(value=rule.get("exclude_friends", False))
            ttk.Checkbutton(form, text=t("rule_editor.exclude.friends"), variable=friends_var,
                            command=lambda: flush_now()).grid(row=row, column=1, columnspan=3, sticky="w", pady=4)
            row += 1
            ttk.Label(form, text=t("rule_editor.exclude.list")).grid(row=row, column=0, sticky="ne", padx=(0, 6), pady=4)
            list_row = row
            users = [dict(u) for u in (rule.get("users") or [])]
            kw_box = ttk.Frame(form)
            kw_box.grid(row=row, column=1, columnspan=3, sticky="nsew", pady=4)

            list_wrap = ttk.Frame(kw_box)
            list_wrap.pack(side="left", fill="both", expand=True)
            list_wrap.columnconfigure(0, weight=1)
            list_wrap.rowconfigure(0, weight=1)
            users_listbox = tk.Listbox(list_wrap, height=6, bg=BG_INPUT, fg=FG, relief="flat",
                                       highlightthickness=1, highlightbackground=BORDER,
                                       selectbackground="#34435c", font=(theme.FONT, 9),
                                       exportselection=False, activestyle="none")
            users_listbox.grid(row=0, column=0, sticky="nsew")
            users_scroll = theme.AutoScrollbar(list_wrap, orient="vertical", command=users_listbox.yview)
            users_scroll.grid(row=0, column=1, sticky="ns")
            users_listbox.config(yscrollcommand=users_scroll.set)

            def render_users():
                users_listbox.delete(0, "end")
                for u in users:
                    users_listbox.insert("end", "%s  (%s)" % (u.get("name", "?"), u.get("user_id", "")))

            for u in users:
                users_listbox.insert("end", "%s  (%s)" % (u.get("name", "?"), u.get("user_id", "")))

            def del_user(_=None):
                for i in reversed(users_listbox.curselection()):
                    del users[i]
                    users_listbox.delete(i)
                flush_now()

            def search_add():
                from user_search_dialog import UserSearchDialog

                def on_pick(user):
                    uid = user.get("id", "")
                    if not uid:
                        return
                    if any(u.get("user_id") == uid for u in users):
                        err_label.config(text=t("rule_editor.err.user_exists", name=short_text(
                            user.get("displayName", ""), 12)), foreground=WARN)
                        return
                    users.append({"user_id": uid, "name": user.get("displayName", "")})
                    render_users()
                    err_label.config(text="")
                    flush_now()

                UserSearchDialog(self, self.get_api, on_pick, title=t("rule_editor.exclude.search_title"))

            tools = ttk.Frame(kw_box)
            tools.pack(side="left", fill="y", padx=(8, 0))
            btn(tools, t("common.search_add"), search_add).pack(fill="x", pady=(6, 0))
            btn(tools, t("common.remove_selected"), del_user).pack(fill="x", pady=(4, 0))
            users_listbox.bind("<Double-Button-1>", del_user)
            users_listbox.bind("<Delete>", del_user)
            users_listbox.bind("<BackSpace>", del_user)
            theme.add_tooltip(users_listbox, t("rule_editor.tooltip.user_list"))
            row += 1
        elif rule.get("type") == MUTUAL:
            ttk.Label(form, text=t("rule_editor.mutual.count")).grid(row=row, column=0, sticky="e", padx=(0, 6), pady=4)
            op_box = ttk.Frame(form)
            op_box.grid(row=row, column=1, columnspan=3, sticky="w", pady=4)
            op_var = tk.StringVar(value=OP_TO_DISPLAY.get(rule.get("operator", ">="), "≥"))
            ttk.Combobox(op_box, textvariable=op_var, values=OP_DISPLAY_LIST,
                         width=4, state="readonly").pack(side="left")
            count_var = tk.StringVar(value=str(rule.get("count", 5)))
            ttk.Entry(op_box, textvariable=count_var, width=8).pack(side="left", padx=(8, 0))
            unit_m = t("rule_editor.mutual.unit")
            if unit_m:
                ttk.Label(op_box, text=unit_m, style="Dim.TLabel").pack(side="left", padx=(4, 0))
            op_var.trace_add("write", lambda *_: flush_now())
            count_var.trace_add("write", lambda *_: queue())
            row += 1

            hint_lbl = ttk.Label(form, text="", style="Dim.TLabel", justify="left")
            hint_lbl.grid(row=row, column=1, columnspan=3, sticky="we", pady=(0, 2))
            theme.bind_wraplength(hint_lbl, form, pad=130)
            row += 1

            tip_lbl = ttk.Label(form, text=t("rule_editor.mutual.placeholder_tip"),
                                style="Dim.TLabel", justify="left")
            tip_lbl.grid(row=row, column=1, columnspan=3, sticky="we", pady=(0, 4))
            theme.bind_wraplength(tip_lbl, form, pad=130)
            row += 1

            limit_users_var = tk.BooleanVar(value=bool(rule.get("limit_users", False)))
            mutual_users = [dict(u) for u in (rule.get("users") or [])]

            users_frame = ttk.Frame(form)
            list_row = row + 1

            def update_limit_ui():
                if limit_users_var.get():
                    hint_lbl.config(text=t("rule_editor.mutual.hint_limited"))
                    users_frame.grid(row=list_row, column=0, columnspan=4, sticky="nsew", pady=(2, 4))
                else:
                    hint_lbl.config(text=t("rule_editor.mutual.hint_all"))
                    users_frame.grid_remove()
                self._sync_form_viewport()

            ttk.Checkbutton(form, text=t("rule_editor.mutual.limit_chk"),
                            variable=limit_users_var,
                            command=lambda: (update_limit_ui(), flush_now())).grid(
                                row=row, column=1, columnspan=3, sticky="w", pady=4)
            row += 1

            # 构建指定共同好友名单管理面板
            ttk.Label(users_frame, text=t("rule_editor.mutual.limit_list")).grid(
                row=0, column=0, sticky="ne", padx=(0, 6), pady=4)
            kw_box = ttk.Frame(users_frame)
            kw_box.grid(row=0, column=1, columnspan=2, sticky="nsew", pady=4)

            list_wrap = ttk.Frame(kw_box)
            list_wrap.pack(side="left", fill="both", expand=True)
            list_wrap.columnconfigure(0, weight=1)
            list_wrap.rowconfigure(0, weight=1)
            m_listbox = tk.Listbox(list_wrap, height=6, bg=BG_INPUT, fg=FG, relief="flat",
                                   highlightthickness=1, highlightbackground=BORDER,
                                   selectbackground="#34435c", selectforeground=FG,
                                   font=(theme.FONT, 9), exportselection=False, activestyle="none")
            m_listbox.grid(row=0, column=0, sticky="nsew")
            m_scroll = theme.AutoScrollbar(list_wrap, orient="vertical", command=m_listbox.yview)
            m_scroll.grid(row=0, column=1, sticky="ns")
            m_listbox.config(yscrollcommand=m_scroll.set)

            def render_m_users():
                m_listbox.delete(0, "end")
                for u in mutual_users:
                    m_listbox.insert("end", "%s  (%s)" % (u.get("name", "?"), u.get("user_id", "")))

            render_m_users()

            def del_m_user(_=None):
                for i in reversed(m_listbox.curselection()):
                    del mutual_users[i]
                    m_listbox.delete(i)
                flush_now()

            def search_add_m():
                from user_search_dialog import UserSearchDialog

                def on_pick(user):
                    uid = user.get("id", "")
                    if not uid:
                        return
                    if any(u.get("user_id") == uid for u in mutual_users):
                        err_label.config(text=t("rule_editor.err.user_exists", name=short_text(
                            user.get("displayName", ""), 12)), foreground=WARN)
                        return
                    mutual_users.append({"user_id": uid, "name": user.get("displayName", "")})
                    render_m_users()
                    err_label.config(text="")
                    flush_now()

                UserSearchDialog(self, self.get_api, on_pick, title=t("rule_editor.mutual.search_title"))

            tools = ttk.Frame(kw_box)
            tools.pack(side="left", fill="y", padx=(8, 0))
            btn(tools, t("common.search_add"), search_add_m).pack(fill="x", pady=(4, 0))
            btn(tools, t("common.remove_selected"), del_m_user).pack(fill="x", pady=(4, 0))
            m_listbox.bind("<Double-Button-1>", del_m_user)
            m_listbox.bind("<Delete>", del_m_user)
            m_listbox.bind("<BackSpace>", del_m_user)
            theme.add_tooltip(m_listbox, t("rule_editor.tooltip.user_list"))

            priv_lbl = ttk.Label(users_frame, text=t("rule_editor.mutual.privacy_note"),
                                 style="Dim.TLabel", justify="left")
            priv_lbl.grid(row=1, column=1, columnspan=2, sticky="we", pady=(2, 0))
            theme.bind_wraplength(priv_lbl, users_frame, pad=130)
            users_frame.columnconfigure(1, weight=1)

            update_limit_ui()
            row += 1
        elif rule.get("type") == LANGUAGE:
            seen_init = set()
            for raw_code in (rule.get("languages") or []):
                c = normalize_language_code(raw_code)
                if c and c not in seen_init:
                    seen_init.add(c)
                    selected_langs.append(c)

            ttk.Label(form, text=t("rule_editor.lang.list")).grid(row=row, column=0, sticky="ne", padx=(0, 6), pady=4)
            lang_box = ttk.Frame(form)
            lang_box.grid(row=row, column=1, columnspan=3, sticky="nsew", pady=4)
            lang_box.columnconfigure(0, weight=2)
            lang_box.columnconfigure(2, weight=3)
            lang_box.rowconfigure(1, weight=1)

            # 左列：已选语言
            sel_head = ttk.Frame(lang_box)
            sel_head.grid(row=0, column=0, sticky="we", pady=(0, 4))
            sel_title = ttk.Label(sel_head, text=t("rule_editor.lang.selected", count=len(selected_langs)), style="Dim.TLabel")
            sel_title.pack(side="left")

            sel_wrap = ttk.Frame(lang_box)
            sel_wrap.grid(row=1, column=0, sticky="nsew")
            sel_wrap.columnconfigure(0, weight=1)
            sel_wrap.rowconfigure(0, weight=1)
            sel_listbox = tk.Listbox(sel_wrap, height=6, bg=BG_INPUT, fg=FG, relief="flat",
                                     highlightthickness=1, highlightbackground=BORDER,
                                     selectbackground="#34435c", selectforeground=FG,
                                     font=(theme.FONT, 9), exportselection=False, activestyle="none",
                                     selectmode="extended")
            sel_listbox.grid(row=0, column=0, sticky="nsew")
            sel_scroll = theme.AutoScrollbar(sel_wrap, orient="vertical", command=sel_listbox.yview)
            sel_scroll.grid(row=0, column=1, sticky="ns")
            sel_listbox.config(yscrollcommand=sel_scroll.set)

            # 中间操作按钮
            mid_btns = ttk.Frame(lang_box)
            mid_btns.grid(row=1, column=1, padx=6)

            # 右列：搜索 + 可选语言 + 刷新 API 列表
            avail_head = ttk.Frame(lang_box)
            avail_head.grid(row=0, column=2, sticky="we", pady=(0, 4))
            search_var = tk.StringVar()
            search_entry = ttk.Entry(avail_head, textvariable=search_var, width=18)
            search_entry.pack(side="left", fill="x", expand=True)
            theme.add_tooltip(search_entry, t("rule_editor.lang.search_tip"))

            avail_wrap = ttk.Frame(lang_box)
            avail_wrap.grid(row=1, column=2, sticky="nsew")
            avail_wrap.columnconfigure(0, weight=1)
            avail_wrap.rowconfigure(0, weight=1)
            avail_listbox = tk.Listbox(avail_wrap, height=6, bg=BG_INPUT, fg=FG, relief="flat",
                                       highlightthickness=1, highlightbackground=BORDER,
                                       selectbackground="#34435c", selectforeground=FG,
                                       font=(theme.FONT, 9), exportselection=False, activestyle="none",
                                       selectmode="extended")
            avail_listbox.grid(row=0, column=0, sticky="nsew")
            avail_scroll = theme.AutoScrollbar(avail_wrap, orient="vertical", command=avail_listbox.yview)
            avail_scroll.grid(row=0, column=1, sticky="ns")
            avail_listbox.config(yscrollcommand=avail_scroll.set)

            sync_status = ttk.Label(lang_box, text="", style="Dim.TLabel")
            sync_status.grid(row=2, column=0, columnspan=3, sticky="w", pady=(3, 0))

            avail_codes = []

            def render_lang_lists(*_):
                catalog = get_spoken_languages()
                sel_title.config(text=t("rule_editor.lang.selected", count=len(selected_langs)))
                sel_listbox.delete(0, "end")
                for c in selected_langs:
                    sel_listbox.insert("end", language_picker_label(c, catalog=catalog))

                q = search_var.get().strip().casefold()
                chosen_set = set(selected_langs)
                avail_codes.clear()
                avail_listbox.delete(0, "end")
                for c in sorted(catalog.keys(), key=lambda x: (catalog[x].casefold(), x)):
                    if c in chosen_set:
                        continue
                    if q and q not in language_search_text(c, catalog=catalog):
                        continue
                    avail_codes.append(c)
                    avail_listbox.insert("end", language_picker_label(c, catalog=catalog))

            def add_selected_langs(_=None):
                idxs = list(avail_listbox.curselection())
                if not idxs:
                    return
                changed = False
                for i in idxs:
                    if 0 <= i < len(avail_codes):
                        c = avail_codes[i]
                        if c not in selected_langs:
                            selected_langs.append(c)
                            changed = True
                if changed:
                    render_lang_lists()
                    flush_now()

            def remove_selected_langs(_=None):
                idxs = list(sel_listbox.curselection())
                if not idxs:
                    return
                for i in reversed(idxs):
                    if 0 <= i < len(selected_langs):
                        del selected_langs[i]
                render_lang_lists()
                flush_now()

            refresh_btn = None

            def refresh_langs_from_api(quiet=False):
                if refresh_btn is not None:
                    refresh_btn.config(state="disabled")
                if not quiet:
                    sync_status.config(text=t("rule_editor.lang.syncing"), foreground=FG_DIM)

                api_obj = self.get_api()

                def worker():
                    opts, ok, err_msg = fetch_spoken_languages(api=api_obj)

                    def done():
                        if not form.winfo_exists():
                            return
                        if refresh_btn is not None:
                            refresh_btn.config(state="normal")
                        render_lang_lists()
                        if ok:
                            sync_status.config(
                                text=t("rule_editor.lang.synced", count=len(opts)),
                                foreground=OK if not quiet else FG_DIM,
                            )
                        elif not quiet:
                            sync_status.config(
                                text=t("rule_editor.lang.sync_failed", err=err_msg or t("api.err.network_generic"), count=len(opts)),
                                foreground=WARN,
                            )

                    try:
                        form.after(0, done)
                    except (tk.TclError, RuntimeError):
                        pass

                threading.Thread(target=worker, daemon=True, name="FetchLanguages").start()

            refresh_btn = btn(avail_head, t("rule_editor.lang.refresh"), lambda: refresh_langs_from_api(quiet=False))
            refresh_btn.pack(side="left", padx=(6, 0))
            theme.add_tooltip(refresh_btn, t("rule_editor.lang.refresh_tip"))

            btn(mid_btns, t("rule_editor.lang.add_btn"), add_selected_langs).pack(fill="x", pady=(0, 4))
            btn(mid_btns, t("rule_editor.lang.remove_btn"), remove_selected_langs).pack(fill="x")

            avail_listbox.bind("<Double-Button-1>", add_selected_langs)
            avail_listbox.bind("<Return>", add_selected_langs)
            avail_listbox.bind("<KP_Enter>", add_selected_langs)
            sel_listbox.bind("<Double-Button-1>", remove_selected_langs)
            sel_listbox.bind("<Delete>", remove_selected_langs)
            sel_listbox.bind("<BackSpace>", remove_selected_langs)
            theme.add_tooltip(avail_listbox, t("rule_editor.lang.avail_tip"))
            theme.add_tooltip(sel_listbox, t("rule_editor.lang.sel_tip"))
            search_var.trace_add("write", render_lang_lists)

            catalog_now = get_spoken_languages()
            if is_synced_from_api():
                sync_status.config(text=t("rule_editor.lang.synced", count=len(catalog_now)))
            else:
                sync_status.config(text=t("rule_editor.lang.builtin_info", count=len(catalog_now)))
            render_lang_lists()

            # 首次打开语言规则且已有 API 对象时静默同步一次（离线/测试 api=None 不发网络请求）
            if not is_synced_from_api() and self.get_api() is not None:
                refresh_langs_from_api(quiet=True)

            row += 1
            ttk.Label(form, text=t("rule_editor.label.match_mode")).grid(row=row, column=0, sticky="e", padx=(0, 6), pady=4)
            mode_var = tk.StringVar(value=rule.get("mode", "any"))
            mode_box = ttk.Frame(form)
            mode_box.grid(row=row, column=1, columnspan=3, sticky="w", pady=4)
            ttk.Radiobutton(mode_box, text=t("rule_editor.lang.mode_any"), variable=mode_var, value="any",
                            command=lambda: flush_now()).pack(side="left")
            ttk.Radiobutton(mode_box, text=t("rule_editor.lang.mode_all"), variable=mode_var, value="all",
                            command=lambda: flush_now()).pack(side="left", padx=(10, 0))
            row += 1

        if rule.get("type") in (KEYWORD, REGEX):
            ttk.Label(form, text=t("rule_editor.label.fields")).grid(row=row, column=0, sticky="ne", padx=(0, 6), pady=4)
            fields_box = _FlowFrame(form, hgap=12, vgap=4)
            fields_box.grid(row=row, column=1, columnspan=3, sticky="we", pady=4)
            for field_name in ALL_FIELDS:
                var = tk.BooleanVar(value=field_name in (rule.get("fields") or ["bio"]))
                field_vars[field_name] = var
                fields_box.add(
                    ttk.Checkbutton(fields_box, text=field_label(field_name), variable=var,
                                    command=lambda: flush_now())
                )
            fields_box.relayout()
            row += 1

        plugin_field_vars = {}
        pm = getattr(self.matcher, "plugin_manager", None) if self.matcher else None
        rt_def = pm.get_rule_type(rule.get("type")) if pm else None
        if rule.get("type") not in (KEYWORD, REGEX, LLM, EXCLUDE, MUTUAL, LANGUAGE) or rt_def:
            desc = (rt_def.get("description") if rt_def else "") or rule.get("description", "")
            if desc:
                ttk.Label(form, text=t("rule_editor.label.plugin_desc")).grid(row=row, column=0, sticky="ne", padx=(0, 6), pady=4)
                desc_lbl = ttk.Label(form, text=desc, style="Dim.TLabel", justify="left")
                desc_lbl.grid(row=row, column=1, columnspan=3, sticky="we", pady=4)
                theme.bind_wraplength(desc_lbl, form, pad=130)
                row += 1

            fields_list = rt_def.get("fields", []) if rt_def else []
            if not fields_list:
                for k in rule.keys():
                    if k not in ("id", "name", "type", "enabled", "color", "plugin_id"):
                        fields_list.append({"key": k, "label": k, "default": ""})

            for f_spec in fields_list:
                k = f_spec.get("key")
                if not k:
                    continue
                label = f_spec.get("label") or k
                default_val = f_spec.get("default", "")
                val = rule.get(k, default_val)
                ttk.Label(form, text=label).grid(row=row, column=0, sticky="e", padx=(0, 6), pady=4)
                var = tk.StringVar(value=str(val if val is not None else ""))
                plugin_field_vars[k] = var
                e = ttk.Entry(form, textvariable=var, width=38)
                e.grid(row=row, column=1, columnspan=3, sticky="we", pady=4)
                var.trace_add("write", lambda *_: queue())
                row += 1

        display_var = None
        update_preview = lambda: None
        if rule.get("type") in DISPLAY_TYPES:
            rtype = rule.get("type")
            ttk.Separator(form).grid(row=row, column=0, columnspan=4, sticky="we", pady=(8, 4))
            row += 1
            ttk.Label(form, text=t("rule_editor.label.overlay_display")).grid(row=row, column=0, sticky="e", padx=(0, 6), pady=4)
            disp_box = ttk.Frame(form)
            disp_box.grid(row=row, column=1, columnspan=3, sticky="w", pady=4)
            mode = rule.get("display") if rule.get("display") in DISPLAY_MODES else DISPLAY_NAME
            display_var = tk.StringVar(value=mode)
            segmented(disp_box, display_options(rtype), display_var,
                      on_change=lambda: (update_preview(), flush_now())).pack(side="left")
            row += 1

            # 预览：仿悬浮窗的一行（昵称 + 彩色标签），随名称/颜色/关键词/测试文本实时变化
            ttk.Label(form, text=t("rule_editor.label.preview")).grid(row=row, column=0, sticky="ne", padx=(0, 6), pady=4)
            prev_wrap = ttk.Frame(form)
            prev_wrap.grid(row=row, column=1, columnspan=3, sticky="we", pady=4)
            prev_card = tk.Frame(prev_wrap, bg=BG, highlightthickness=1,
                                 highlightbackground=BORDER, padx=theme.px(8), pady=theme.px(5))
            prev_card.pack(side="left")
            tk.Label(prev_card, text=t("rule_editor.preview.sample_player"), bg=BG, fg=FG,
                     font=(theme.FONT, 10)).pack(side="left")
            prev_chip = tk.Label(prev_card, text="", bg=theme.CHIP_BG, fg=FG,
                                 font=(theme.FONT, 8), padx=5, pady=1)
            prev_chip.pack(side="left", padx=(5, 0))
            prev_note = ttk.Label(prev_wrap, text="", style="Dim.TLabel")
            prev_note.pack(side="left", padx=(10, 0))
            row += 1
            disp_hint = ttk.Label(form, text="", style="Dim.TLabel", justify="left")
            disp_hint.grid(row=row, column=1, columnspan=3, sticky="we", pady=(0, 2))
            theme.bind_wraplength(disp_hint, form, pad=130)
            row += 1

            def sample_hits():
                """预览用的命中内容：尽量用真实数据（关键词 / 正则测试文本 / 语言），否则用占位词。"""
                if rtype == KEYWORD and keywords:
                    return list(keywords), t("rule_editor.preview_note.keyword_live")
                if rtype == LANGUAGE and selected_langs:
                    return [language_display_name(c) for c in selected_langs], t("rule_editor.preview_note.language_live")
                if rtype == REGEX and pattern_var is not None and test_var.get():
                    probe = Rule.from_dict({"type": REGEX, "pattern": pattern_var.get(),
                                            "fields": ["bio"]})
                    hits = display_hits(probe, {"bio": test_var.get()})
                    if hits:
                        return hits, t("rule_editor.preview_note.regex_live")
                if rtype == REGEX:
                    return [display_placeholder(rtype)], t("rule_editor.preview_note.regex_demo")
                if rtype == KEYWORD:
                    return [display_placeholder(rtype)], t("rule_editor.preview_note.keyword_demo")
                if rtype == LANGUAGE:
                    return [display_placeholder(rtype)], t("rule_editor.preview_note.language_demo")
                return [display_placeholder(rtype)], t("rule_editor.preview_note.llm_demo")

            def update_preview():
                mode_now = display_var.get()
                probe = Rule.from_dict({"type": rtype, "name": name_var.get().strip() or rule.get("name", ""),
                                        "display": mode_now})
                hits, note = sample_hits() if mode_now != DISPLAY_NAME else ([], "")
                if rtype == LLM:
                    label = chip_label(probe, reason=hits[0] if hits else "")
                else:
                    label = chip_label(probe, hits=hits)
                color = color_selected["v"] or theme.chip_color(probe.name)
                prev_chip.config(text=chip_text({"name": probe.name, "label": label}), fg=color)
                prev_note.config(text=note)
                disp_hint.config(text=display_hint(mode_now, rtype))

            if rtype == REGEX:
                test_var.trace_add("write", lambda *_: update_preview())

        err_label.grid(row=row, column=0, columnspan=4, sticky="we", pady=(8, 0))
        theme.bind_wraplength(err_label, form, pad=24)
        if rule.get("type") in (KEYWORD, LLM, LANGUAGE):
            form.rowconfigure(1, weight=1)  # 关键词列表 / AI 提示词 / 语言选择器占满剩余高度
        if rule.get("type") in (EXCLUDE, MUTUAL):
            form.rowconfigure(list_row, weight=1)  # 名单占满剩余高度
        form.columnconfigure(1, weight=1)

        def writeback():
            current = next((r for r in self._rules() if r.get("id") == rule_id), None)
            if current is None:
                return
            name = name_var.get().strip()
            if name:
                current["name"] = name
            current["enabled"] = bool(enabled_var.get())
            current["color"] = color_selected["v"]
            if display_var is not None:
                current["display"] = display_var.get()
            update_preview()
            if plugin_field_vars:
                for k, var in plugin_field_vars.items():
                    current[k] = var.get().strip()
            if rule.get("type") == KEYWORD:
                current["keywords"] = list(keywords)
                if mode_var is not None:
                    current["mode"] = mode_var.get()
                current["fields"] = self._chosen_fields(field_vars)
                if not keywords:
                    err_label.config(text=t("rule_editor.err.no_keywords"), foreground=WARN)
                else:
                    err_label.config(text="")
            elif rule.get("type") == REGEX:
                current["pattern"] = pattern_var.get()
                current["fields"] = self._chosen_fields(field_vars)
            elif rule.get("type") == LLM:
                p = prompt_text.get("1.0", "end").strip()
                raw_min = min_bio_len_var.get().strip()
                bad_min = False
                if not raw_min:
                    current["min_bio_length"] = 0
                else:
                    try:
                        parsed_min = int(raw_min)
                        if parsed_min < 0:
                            raise ValueError("negative")
                        current["min_bio_length"] = parsed_min
                    except ValueError:
                        bad_min = True
                if p:
                    current["prompt"] = p
                if not p:
                    err_label.config(text=t("rule_editor.err.no_prompt"), foreground=WARN)
                elif bad_min:
                    err_label.config(
                        text=t("rule_editor.err.invalid_min_bio_len", n=current.get("min_bio_length", 0)),
                        foreground=WARN,
                    )
                else:
                    err_label.config(text="")
            elif rule.get("type") == EXCLUDE:
                current["exclude_self"] = bool(self_var.get())
                current["exclude_friends"] = bool(friends_var.get())
                current["users"] = list(users)
                if not (self_var.get() or friends_var.get() or users):
                    err_label.config(text=t("rule_editor.err.no_exclude"), foreground=WARN)
                else:
                    err_label.config(text="")
            elif rule.get("type") == MUTUAL:
                current["operator"] = OP_FROM_DISPLAY.get(op_var.get(), ">=")
                bad_count = False
                try:
                    current["count"] = int(count_var.get())
                    err_label.config(text="")
                except ValueError:
                    bad_count = True
                    err_label.config(text=t("rule_editor.err.invalid_count", count=current.get("count", 5)),
                                     foreground=WARN)
                current["limit_users"] = bool(limit_users_var.get())
                current["users"] = list(mutual_users)
                if limit_users_var.get() and not mutual_users:
                    err_label.config(text=t("rule_editor.err.no_mutual_users"), foreground=WARN)
                elif not bad_count:
                    err_label.config(text="")
            elif rule.get("type") == LANGUAGE:
                current["languages"] = list(selected_langs)
                if mode_var is not None:
                    current["mode"] = mode_var.get()
                if not selected_langs:
                    err_label.config(text=t("rule_editor.err.no_languages"), foreground=WARN)
                else:
                    err_label.config(text="")
            self._refresh_tree_item(current)
            self.config.schedule_save()

        def queue(_=None):
            self._queue_wb(rule_id, writeback)

        def flush_now(_=None):
            self._queue_wb(rule_id, writeback)
            self._flush_wb()

        name_var.trace_add("write", lambda *_: (update_preview(), queue()))
        if rule.get("type") == REGEX:
            update_test()
        update_preview()
        form.bind("<Configure>", self._sync_form_viewport, add="+")
        self._form_canvas.yview_moveto(0)
        self.form_holder.update_idletasks()
        self._sync_form_viewport()
        self.after_idle(self._sync_form_viewport)

    def _chosen_fields(self, field_vars):
        fields = [f for f in ALL_FIELDS if field_vars[f].get()]
        return fields or ["bio"]


class StatusTab(ttk.Frame):
    """状态页：表格显示当前实例内的所有人（含零命中的），及其检测状态与命中规则。"""

    def __init__(self, parent, matcher):
        super().__init__(parent, padding=6)
        self.matcher = matcher
        self._row_ids = {}    # user_id -> tree item id（保持选中不闪烁用不上，简单重建）
        self._poll_after = None
        self._destroyed = False

        self.summary = ttk.Label(self, text=t("status_tab.not_in_instance"), style="Dim.TLabel")
        self.summary.pack(fill="x", pady=(0, 6))

        columns = ("name", "status", "encounters", "rules", "bio")
        table_frame = ttk.Frame(self)
        table_frame.pack(fill="both", expand=True)
        table_frame.rowconfigure(0, weight=1)
        table_frame.columnconfigure(0, weight=1)

        self.tree = ttk.Treeview(table_frame, columns=columns, show="headings", selectmode="none")
        theme.fit_tree_columns(self.tree, (
            ("name", t("status_tab.col.name"), 120, "w", False),
            ("status", t("status_tab.col.status"), 80, "w", False),
            ("encounters", t("status_tab.col.encounters"), 128, "w", False),
            ("rules", t("status_tab.col.rules"), 160, "w", True),
            ("bio", t("status_tab.col.bio"), 160, "w", True),
        ))
        self.tree.tag_configure("matched", background="#25384d")
        self.tree.tag_configure("local", foreground=FG_DIM)
        self.tree.tag_configure("failed", foreground=ERR)

        scrollbar = theme.AutoScrollbar(table_frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scrollbar.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        scrollbar.grid(row=0, column=1, sticky="ns")

        self.bind("<Destroy>", self._on_destroy, add="+")
        try:
            self._refresh()
        except Exception:
            pass
        self._poll_after = self.after(1000, self._poll)

    def _on_destroy(self, event=None):
        if event is None or event.widget is self:
            self._destroyed = True
            if self._poll_after:
                try:
                    self.after_cancel(self._poll_after)
                except Exception:
                    pass
                self._poll_after = None

    def _poll(self):
        self._poll_after = None
        if self._destroyed:
            return
        try:
            if not self.winfo_exists():
                return
            self._refresh()
        except Exception:
            pass
        try:
            if not self._destroyed and self.winfo_exists():
                self._poll_after = self.after(1000, self._poll)
        except tk.TclError:
            pass

    def _refresh(self):
        info = self.matcher.get_summary()
        parts = []
        if info["instance"]:
            parts.append(t("status_tab.instance", name=short_text(info["instance"], 24)))
        else:
            parts.append(t("status_tab.not_in_instance"))
        parts.append(t("status_tab.players", count=info["players"]))
        parts.append(t("status_tab.matched", count=info["matched"]))
        if info["scanning"]:
            parts.append(t("status_tab.scanning"))
        elif info["last_scan"]:
            parts.append(t("status_tab.last_scan", time=time.strftime("%H:%M:%S", time.localtime(info["last_scan"]))))
        self.summary.config(text=" · ".join(parts))

        roster = self.matcher.get_roster()
        self.tree.delete(*self.tree.get_children())
        for entry in roster:
            matched = bool(entry["rules"])
            rules_text = i18n.list_sep().join(
                short_text(r["name"], 12) + ("(%s)" % short_text(r["reason"], 16) if r["reason"] else "")
                for r in entry["rules"]
            ) or "—"
            name = entry["name"] or t("common.unknown_parens")
            status = entry["status"]
            status_key = entry.get("status_key") or ("local" if status == "本机" else ("failed" if status == "获取失败" else ""))
            enc = entry.get("encounters") or {}
            enc_total = int(enc.get("total", 0))
            if status_key == "local" or enc_total <= 0:
                enc_text = "—"
            else:
                enc_text = t(
                    "status_tab.enc_fmt",
                    total=enc_total,
                    pub=int(enc.get("public", 0)),
                    priv=int(enc.get("private", 0)),
                )
            bio = entry.get("bio", "") or "—"
            if status_key == "local":
                name += t("status_tab.you_suffix")
            tags = []
            if matched:
                tags.append("matched")
            if status_key == "local":
                tags.append("local")
            if status_key == "failed":
                tags.append("failed")
            self.tree.insert("", "end", values=(name, status, enc_text, rules_text, bio), tags=tags)


class RulePickDialog(tk.Toplevel):
    """规则多选对话框（导入/导出共用）：默认全选，带全选/全不选。

    调用方用 wait_window 等待；关闭后 self.result 为选中的 Rule 列表，取消时为 None。
    """

    def __init__(self, parent, title, rules, confirm_text):
        super().__init__(parent)
        self.title(title)
        self.configure(bg=BG)
        self.result = None
        # 注意：不设 transient —— 本程序的 root 是 withdrawn 的，transient 会让对话框跟着隐藏
        self.rules = list(rules)
        self.vars = [tk.BooleanVar(value=True) for _ in self.rules]

        bar = ttk.Frame(self, padding=(10, 8))
        bar.pack(fill="x")
        btn(bar, t("common.select_all"), lambda: self._set_all(True)).pack(side="left")
        btn(bar, t("common.select_none"), lambda: self._set_all(False)).pack(side="left", padx=(6, 0))
        ttk.Label(bar, text=t("rule_pick.total", count=len(self.rules)), style="Dim.TLabel").pack(
            side="left", padx=(12, 0))

        body = ttk.Frame(self, padding=(10, 0))
        body.pack(fill="both", expand=True)
        scroll_box = theme.ScrollableFrame(
            body, bg=BG,
            canvas_width=theme.px(560),
            canvas_height=min(len(self.rules) * theme.px(30) + theme.px(10), theme.px(320)),
            pad_right=0,
        )
        scroll_box.pack(fill="both", expand=True)
        canvas = scroll_box.canvas
        inner = scroll_box.inner

        for i, rule in enumerate(self.rules):
            d = rule.to_dict()
            text = "%s (%s)" % (d.get("name", ""), type_label(d.get("type")))
            summary = rule_summary(d)
            if summary:
                text += "  " + short_text(summary, 48)
            ttk.Checkbutton(inner, text=text, variable=self.vars[i]).pack(
                fill="x", anchor="w", pady=1)

        btns = ttk.Frame(self, padding=(10, 8))
        btns.pack(fill="x", side="bottom")
        btn(btns, t("common.cancel"), self._cancel, style="TButton").pack(side="right")
        btn(btns, confirm_text, self._confirm, style="Accent.TButton").pack(side="right", padx=(0, 8))

        self.update_idletasks()
        needed_w = max(theme.px(520), min(theme.px(740), inner.winfo_reqwidth() + theme.px(44)))
        canvas.configure(width=needed_w)
        self.minsize(theme.px(460), theme.px(240))

        self.bind("<Escape>", lambda e: self._cancel())
        theme.make_modal_over_parent(self, parent)

    def _set_all(self, value):
        for v in self.vars:
            v.set(value)

    def _confirm(self):
        self.result = [r for r, v in zip(self.rules, self.vars) if v.get()]
        self.destroy()

    def _cancel(self):
        self.result = None
        self.destroy()


class _BaseSettingsTab(ttk.Frame):
    KEY_LABEL_KEYS = {
        ("llm", "batch_size"): "settings.key.batch_size",
        ("llm", "concurrency"): "settings.key.concurrency",
        ("api", "profile_cache_hours"): "settings.key.profile_cache_hours",
        ("llm", "result_cache_max"): "settings.key.result_cache_max",
        ("api", "requests_per_second"): "settings.key.requests_per_second",
        ("scan", "debounce_seconds"): "settings.key.debounce_seconds",
        ("presence", "voice_threshold"): "settings.key.voice_threshold",
        ("llm", "decision_threshold"): "settings.key.decision_threshold",
    }

    def __init__(self, parent, config, matcher, apply_hooks):
        super().__init__(parent, padding=8)
        self.config = config
        self.matcher = matcher
        self.apply_hooks = list(apply_hooks)
        self.vars = {}
        self._apply_after = None
        self._loading = False
        self.bind("<Destroy>", self._on_destroy, add="+")

        self._scroll_box = theme.ScrollableFrame(self, bg=BG, pad_right=4)
        self._scroll_box.pack(fill="both", expand=True)
        self.canvas = self._scroll_box.canvas
        self.page = self._scroll_box.inner
        self.page.columnconfigure(0, weight=1)
        self.status_label = None

    def _section(self, page, r, title):
        box = ttk.Labelframe(page, text=title, padding=8)
        box.grid(row=r, column=0, sticky="we", pady=(0, 10))
        box.columnconfigure(1, weight=1)
        return box

    def _add_row(self, box, row, label, key, show="", width=36):
        """创建带即时写回的输入框：每键写入配置并去抖应用。"""
        ttk.Label(box, text=label).grid(row=row, column=0, sticky="e", padx=(0, 8), pady=3)
        var = tk.StringVar(value=str(self.config.get(*key, default="") or ""))
        ttk.Entry(box, textvariable=var, show=show, width=width).grid(row=row, column=1, sticky="we", pady=3)
        self.vars[key] = var
        var.trace_add("write", lambda *_: self._on_var(key))
        return var

    def _on_var(self, key):
        if self._loading:
            return
        var = self.vars[key]
        raw = var.get()
        if key in INT_KEYS:
            try:
                value = int(raw)
            except ValueError:
                self._hint(t("settings.err.int", label=self._key_label(key)), WARN)
                return
        elif key in FLOAT_KEYS:
            try:
                value = float(raw)
            except ValueError:
                self._hint(t("settings.err.float", label=self._key_label(key)), WARN)
                return
            if key in (("presence", "voice_threshold"), ("llm", "decision_threshold")):
                value = max(0.0, min(1.0, value))
        else:
            value = raw
        self.config.set(value, *key, defer=True)
        self._schedule_apply()
        self._hint(t("settings.applied"))

    def _key_label(self, key):
        lbl_key = self.KEY_LABEL_KEYS.get(key)
        return t(lbl_key) if lbl_key else "/".join(key)

    def _on_destroy(self, event=None):
        if (event is None or event.widget is self) and self._apply_after:
            try:
                self.after_cancel(self._apply_after)
            except Exception:
                pass
            self._apply_after = None

    def _schedule_apply(self):
        if self._apply_after:
            self.after_cancel(self._apply_after)
        self._apply_after = self.after(APPLY_DEBOUNCE_MS, self._apply_now)

    def _apply_now(self):
        self._apply_after = None
        for hook in self.apply_hooks:
            try:
                hook()
            except Exception as exc:
                self._hint(t("settings.apply_failed", err=exc), ERR)
                return

    def _hint(self, text, color=FG_DIM):
        if self.status_label is not None:
            self.status_label.config(text=text, foreground=color)

    def refresh(self):
        self._loading = True
        try:
            for key, var in self.vars.items():
                value = self.config.get(*key, default=None)
                if value is None:
                    continue
                if isinstance(var, tk.BooleanVar):
                    var.set(bool(value))
                else:
                    var.set(str(value))
        finally:
            self._loading = False


class RadarSettingsTab(_BaseSettingsTab):
    def __init__(self, parent, config, matcher, apply_hooks, on_rules_changed=None):
        super().__init__(parent, config, matcher, apply_hooks)
        self.on_rules_changed = on_rules_changed
        self._radar_section(self.page, r=0)
        self._llm_section(self.page, r=1)
        self._scan_section(self.page, r=2)
        self._actions(self.page, r=3)

    def _radar_section(self, page, r):
        box = self._section(page, r, t("settings.radar.sec_toggle"))
        var = tk.BooleanVar(value=bool(self.config.get("radar", "enabled", default=True)))
        self.vars[("radar", "enabled")] = var
        ttk.Checkbutton(
            box,
            text=t("settings.radar.enable_chk"),
            variable=var,
            command=self._on_radar_toggle,
        ).grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 3))
        desc_lbl = ttk.Label(
            box,
            text=t("settings.radar.enable_desc"),
            style="Dim.TLabel",
            justify="left",
        )
        desc_lbl.grid(row=1, column=0, columnspan=2, sticky="we")
        theme.bind_wraplength(desc_lbl, box, pad=20)

    def _on_radar_toggle(self):
        if self._loading:
            return
        self.config.set(bool(self.vars[("radar", "enabled")].get()), "radar", "enabled")
        self._apply_now()
        self._hint(t("settings.applied"), OK)

    LLM_API_TYPE_OPTIONS = (
        (API_OPENAI_CHAT, "settings.radar.llm_api_chat", "settings.radar.llm_api_hint_chat"),
        (API_OPENAI_DECISIONS, "settings.radar.llm_api_openai_decisions", "settings.radar.llm_api_hint_openai_decisions"),
        (API_TYPESAFE_SYSTEMONE, "settings.radar.llm_api_typesafe_systemone", "settings.radar.llm_api_hint_typesafe_systemone"),
    )

    def _llm_section(self, page, r):
        box = self._section(page, r, t("settings.radar.sec_llm"))
        self._llm_api_label_to_type = {}
        self._llm_api_type_to_label = {}
        self._llm_api_type_to_hint = {}
        combo_values = []
        for api_type, lbl_key, hint_key in self.LLM_API_TYPE_OPTIONS:
            lbl = t(lbl_key)
            combo_values.append(lbl)
            self._llm_api_label_to_type[lbl] = api_type
            self._llm_api_type_to_label[api_type] = lbl
            self._llm_api_type_to_hint[api_type] = t(hint_key)

        cur_type = normalize_api_type(self.config.get("llm", "api_type", default=API_OPENAI_CHAT))
        ttk.Label(box, text=t("settings.radar.llm_api_type")).grid(
            row=0, column=0, sticky="e", padx=(0, 8), pady=3
        )
        self._llm_api_var = tk.StringVar(value=self._llm_api_type_to_label[cur_type])
        self._llm_api_combo = ttk.Combobox(
            box, textvariable=self._llm_api_var, values=combo_values, state="readonly", width=34
        )
        self._llm_api_combo.grid(row=0, column=1, sticky="we", pady=3)
        self._llm_api_combo.bind("<<ComboboxSelected>>", self._on_llm_api_type_changed)

        self._llm_api_hint = ttk.Label(box, text="", style="Dim.TLabel", justify="left")
        self._llm_api_hint.grid(row=1, column=1, sticky="we", pady=(0, 4))
        theme.bind_wraplength(self._llm_api_hint, box, pad=140)

        self._add_row(box, 2, "base_url", ("llm", "base_url"))
        self._add_row(box, 3, "api_key", ("llm", "api_key"), show="*")
        self._add_row(box, 4, "model", ("llm", "model"), width=20)

        self._llm_batch_lbl = ttk.Label(box, text=t("settings.radar.llm_batch"))
        self._llm_batch_lbl.grid(row=5, column=0, sticky="e", padx=(0, 8), pady=3)
        batch_var = tk.StringVar(value=str(self.config.get("llm", "batch_size", default=10) or ""))
        self._llm_batch_entry = ttk.Entry(box, textvariable=batch_var, width=8)
        self._llm_batch_entry.grid(row=5, column=1, sticky="we", pady=3)
        self.vars[("llm", "batch_size")] = batch_var
        batch_var.trace_add("write", lambda *_: self._on_var(("llm", "batch_size")))

        self._llm_thresh_lbl = ttk.Label(box, text=t("settings.radar.llm_threshold"))
        self._llm_thresh_lbl.grid(row=6, column=0, sticky="e", padx=(0, 8), pady=3)
        self._llm_thresh_wrap = ttk.Frame(box)
        self._llm_thresh_wrap.grid(row=6, column=1, sticky="we", pady=3)
        thresh_val = self.config.get("llm", "decision_threshold", default=0.5)
        thresh_var = tk.StringVar(value=str(0.5 if thresh_val is None else thresh_val))
        ttk.Entry(self._llm_thresh_wrap, textvariable=thresh_var, width=8).pack(side="left")
        thresh_hint = ttk.Label(
            self._llm_thresh_wrap, text=t("settings.radar.llm_threshold_hint"),
            style="Dim.TLabel", justify="left",
        )
        thresh_hint.pack(side="left", padx=(8, 0), fill="x", expand=True)
        theme.bind_wraplength(thresh_hint, self._llm_thresh_wrap, pad=90)
        self.vars[("llm", "decision_threshold")] = thresh_var
        thresh_var.trace_add("write", lambda *_: self._on_var(("llm", "decision_threshold")))

        self._add_row(box, 7, t("settings.radar.llm_conc"), ("llm", "concurrency"), width=8)
        self._add_row(box, 8, t("settings.radar.llm_cache_max"),
                      ("llm", "result_cache_max"), width=8)

        self._llm_test_seq = 0
        self.llm_test_result = ttk.Label(box, text="", justify="left")
        self.llm_test_result.grid(row=9, column=1, sticky="we", pady=(4, 0))
        theme.bind_wraplength(self.llm_test_result, box, pad=160)
        self._llm_test_btn = btn(box, t("settings.radar.test_llm"), self._test_llm)
        self._llm_test_btn.grid(row=9, column=0, sticky="e", padx=(0, 8), pady=(4, 0))

        self._sync_llm_api_widgets(cur_type)

    def _test_llm(self):
        from llm_matcher import test_ai_connection

        self._llm_test_seq += 1
        seq = self._llm_test_seq
        api_type = self._llm_api_label_to_type.get(self._llm_api_var.get(), API_OPENAI_CHAT)
        base_url = self.vars[("llm", "base_url")].get().strip()
        api_key = self.vars[("llm", "api_key")].get().strip()
        model = self.vars[("llm", "model")].get().strip()
        timeout = int(self.config.get("llm", "timeout_seconds", default=20) or 20)
        self.llm_test_result.config(text=t("settings.general.testing"), foreground=FG_DIM)

        def finish(text, color):
            if seq != self._llm_test_seq:
                return
            try:
                if self.llm_test_result.winfo_exists():
                    self.llm_test_result.config(text=text, foreground=color)
            except tk.TclError:
                pass

        result_q = queue.Queue()

        def work():
            try:
                res = test_ai_connection(
                    api_type=api_type,
                    base_url=base_url,
                    api_key=api_key,
                    model=model,
                    timeout=min(timeout, 30),
                )
                result_q.put((res["message"], OK))
            except Exception as exc:
                result_q.put((str(exc), ERR))

        def poll():
            if seq != self._llm_test_seq:
                return
            try:
                text, color = result_q.get_nowait()
            except queue.Empty:
                try:
                    if self.llm_test_result.winfo_exists():
                        self.after(40, poll)
                except tk.TclError:
                    pass
                return
            finish(text, color)

        threading.Thread(target=work, daemon=True, name="AITest").start()
        self.after(40, poll)

    def _sync_llm_api_widgets(self, api_type):
        atype = normalize_api_type(api_type)
        self._llm_api_hint.config(text=self._llm_api_type_to_hint.get(atype, ""))
        if atype in DECISION_API_TYPES:
            self._llm_batch_lbl.grid_remove()
            self._llm_batch_entry.grid_remove()
            self._llm_thresh_lbl.grid()
            self._llm_thresh_wrap.grid()
        else:
            self._llm_thresh_lbl.grid_remove()
            self._llm_thresh_wrap.grid_remove()
            self._llm_batch_lbl.grid()
            self._llm_batch_entry.grid()

    def _on_llm_api_type_changed(self, _=None):
        if self._loading:
            return
        new_type = self._llm_api_label_to_type.get(self._llm_api_var.get(), API_OPENAI_CHAT)
        known_urls = {d["base_url"].rstrip("/") for d in API_DEFAULTS.values()}
        known_models = {d["model"] for d in API_DEFAULTS.values()}

        self.config.set(new_type, "llm", "api_type", defer=True)
        self._loading = True
        try:
            url_var = self.vars.get(("llm", "base_url"))
            if url_var is not None:
                cur_url = url_var.get().strip().rstrip("/")
                if not cur_url or cur_url in known_urls:
                    new_url = API_DEFAULTS[new_type]["base_url"]
                    url_var.set(new_url)
                    self.config.set(new_url, "llm", "base_url", defer=True)
            model_var = self.vars.get(("llm", "model"))
            if model_var is not None:
                cur_model = model_var.get().strip()
                if not cur_model or cur_model in known_models:
                    new_model = API_DEFAULTS[new_type]["model"]
                    model_var.set(new_model)
                    self.config.set(new_model, "llm", "model", defer=True)
        finally:
            self._loading = False

        self._sync_llm_api_widgets(new_type)
        self._schedule_apply()
        self._hint(t("settings.applied"))

    def refresh(self):
        super().refresh()
        cur_type = normalize_api_type(self.config.get("llm", "api_type", default=API_OPENAI_CHAT))
        self._loading = True
        try:
            if hasattr(self, "_llm_api_var"):
                self._llm_api_var.set(self._llm_api_type_to_label.get(cur_type, ""))
        finally:
            self._loading = False
        if hasattr(self, "_llm_api_hint"):
            self._sync_llm_api_widgets(cur_type)

    def _scan_section(self, page, r):
        box = self._section(page, r, t("settings.radar.sec_scan"))
        self._add_row(box, 0, t("settings.radar.api_rps"), ("api", "requests_per_second"), width=8)
        self._add_row(box, 1, t("settings.radar.debounce"), ("scan", "debounce_seconds"), width=8)
        self._add_row(box, 2, t("settings.radar.cache_hours"),
                      ("api", "profile_cache_hours"), width=8)

    def _actions(self, page, r):
        box = ttk.Frame(page)
        box.grid(row=r, column=0, sticky="we", pady=(2, 4))
        btn_bar = _FlowFrame(box, hgap=8, vgap=6)
        btn_bar.pack(fill="x")
        btn_bar.add(btn(btn_bar, t("settings.radar.export_rules"), self._export_rules))
        btn_bar.add(btn(btn_bar, t("settings.radar.import_rules"), self._import_rules))
        btn_bar.add(btn(btn_bar, t("settings.radar.clear_profiles"), self._clear_profiles), gap_before=8)
        btn_bar.add(btn(btn_bar, t("settings.radar.clear_llm"), self._clear_llm))
        btn_bar.relayout()

        self.status_label = ttk.Label(box, text=t("settings.radar.footer_hint"), style="Dim.TLabel", justify="left")
        self.status_label.pack(fill="x", padx=(2, 0), pady=(6, 0))
        theme.bind_wraplength(self.status_label, box, pad=12)

    def _export_rules(self):
        rules = [Rule.from_dict(r) for r in self.config.rules if isinstance(r, dict)]
        dlg = RulePickDialog(self, t("rule_pick.export_title"), rules, t("rule_pick.export_confirm"))
        self.wait_window(dlg)
        if dlg.result is None:
            return
        if not dlg.result:
            self._hint(t("settings.radar.no_rules_selected"), WARN)
            return
        path = filedialog.asksaveasfilename(
            parent=self, title=t("settings.radar.export_dialog_title"), defaultextension=".json",
            initialfile="radar-rules-" + time.strftime("%Y%m%d") + ".json",
            filetypes=[(t("common.json_files"), "*.json"), (t("common.all_files"), "*.*")])
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(rules_payload([r.to_dict() for r in dlg.result]), f,
                          ensure_ascii=False, indent=2)
            self._hint(t("settings.radar.exported", count=len(dlg.result)), OK)
        except OSError as exc:
            self._hint(t("settings.radar.export_failed", err=exc), ERR)

    def _import_rules(self):
        path = filedialog.askopenfilename(
            parent=self, title=t("settings.radar.import_dialog_title"),
            filetypes=[(t("common.json_files"), "*.json"), (t("common.all_files"), "*.*")])
        if not path:
            return
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError) as exc:
            self._hint(t("settings.radar.import_read_err", err=exc), ERR)
            return
        parsed, invalid = load_rules_payload(data)
        if not parsed:
            self._hint(t("settings.radar.import_empty", invalid=invalid), WARN)
            return
        dlg = RulePickDialog(self, t("rule_pick.import_title"), parsed, t("rule_pick.import_confirm"))
        self.wait_window(dlg)
        if dlg.result is None:
            return
        if not dlg.result:
            self._hint(t("settings.radar.no_rules_selected"), WARN)
            return

        existing = self.config.rules
        used_ids = set()
        existing_sigs = set()
        for r in existing:
            rule = Rule.from_dict(r)
            used_ids.add(rule.id)
            existing_sigs.add(rule_signature(rule))
        imported, skipped = 0, 0
        for rule in dlg.result:
            sig = rule_signature(rule)
            if sig in existing_sigs:
                skipped += 1
                continue
            if rule.id in used_ids:
                rule.id = self.config.new_rule_id()
            existing.append(rule.to_dict())
            used_ids.add(rule.id)
            existing_sigs.add(sig)
            imported += 1
        if imported:
            self.config.set(existing, "rules")
            if self.on_rules_changed:
                self.on_rules_changed()
        self._hint(t("settings.radar.imported", imported=imported, skipped=skipped), OK if imported else WARN)

    def _clear_llm(self):
        if self.matcher.cache.clear_llm() is False:
            self._hint(t("db_lock.clear_failed"), WARN)
            return
        self._hint(t("settings.radar.llm_cleared"), OK)

    def _clear_profiles(self):
        if self.matcher.cache.clear_profiles() is False:
            self._hint(t("db_lock.clear_failed"), WARN)
            return
        self._hint(t("settings.radar.profiles_cleared"), OK)


class GeneralSettingsTab(_BaseSettingsTab):
    def __init__(self, parent, config, matcher, apply_hooks, overlay=None):
        super().__init__(parent, config, matcher, apply_hooks)
        self.overlay = overlay
        self._cookie_section(self.page, r=0)
        self._overlay_section(self.page, r=1)
        self._osc_section(self.page, r=2)
        self._startup_section(self.page, r=3)
        self._data_section(self.page, r=4)
        self._footer(self.page, r=5)

    def _cookie_section(self, page, r):
        box = self._section(page, r, t("settings.general.sec_cookie"))
        self._add_row(box, 0, "auth", ("cookies", "auth"), show="*")
        self._add_row(box, 1, t("settings.general.two_factor"), ("cookies", "twoFactorAuth"), show="*")
        self.cookie_result = ttk.Label(box, text="", justify="left")
        self.cookie_result.grid(row=2, column=1, sticky="we", pady=(2, 0))
        theme.bind_wraplength(self.cookie_result, box, pad=160)
        btn(box, t("settings.general.test_cookie"), self._test_cookie).grid(row=2, column=0, sticky="e", padx=(0, 8), pady=(2, 0))

    def _overlay_section(self, page, r):
        box = self._section(page, r, t("settings.general.sec_overlay"))
        ttk.Label(box, text=t("settings.general.alpha")).grid(row=0, column=0, sticky="e", padx=(0, 8), pady=3)
        alpha = float(self.config.get("ui", "alpha", default=0.9) or 0.9)
        self.alpha_var = tk.DoubleVar(value=alpha)
        scale = ttk.Scale(box, from_=0.5, to=1.0, variable=self.alpha_var, orient="horizontal")
        scale.grid(row=0, column=1, sticky="we", pady=3)

        def _step_alpha(delta):
            try:
                cur = float(self.alpha_var.get())
            except (tk.TclError, ValueError):
                cur = 0.9
            nxt = round(max(0.5, min(1.0, cur + delta)), 2)
            self.alpha_var.set(nxt)
            return "break"

        def _set_alpha(val):
            self.alpha_var.set(val)
            return "break"

        scale.bind("<Left>", lambda _e: _step_alpha(-0.05))
        scale.bind("<Down>", lambda _e: _step_alpha(-0.05))
        scale.bind("<Right>", lambda _e: _step_alpha(0.05))
        scale.bind("<Up>", lambda _e: _step_alpha(0.05))
        scale.bind("<Prior>", lambda _e: _step_alpha(-0.10))
        scale.bind("<Next>", lambda _e: _step_alpha(0.10))
        scale.bind("<Home>", lambda _e: _set_alpha(0.5))
        scale.bind("<End>", lambda _e: _set_alpha(1.0))

        self.alpha_label = ttk.Label(box, text="%d%%" % round(alpha * 100))
        self.alpha_label.grid(row=0, column=2, padx=(8, 0))
        self.alpha_var.trace_add("write", lambda *_: self._on_alpha())

        self.vars[("ui", "show_avatars")] = tk.BooleanVar(
            value=bool(self.config.get("ui", "show_avatars", default=True)))
        ttk.Checkbutton(box, text=t("settings.general.show_avatars"), variable=self.vars[("ui", "show_avatars")],
                        command=self._on_flag).grid(row=1, column=1, columnspan=2, sticky="w", pady=3)
        self.vars[("ui", "always_on_top")] = tk.BooleanVar(
            value=bool(self.config.get("ui", "always_on_top", default=True)))
        ttk.Checkbutton(box, text=t("settings.general.always_on_top"), variable=self.vars[("ui", "always_on_top")],
                        command=self._on_flag).grid(row=2, column=1, columnspan=2, sticky="w", pady=3)

        ttk.Label(box, text=t("settings.general.max_rows")).grid(row=3, column=0, sticky="e", padx=(0, 8), pady=3)
        row_box = ttk.Frame(box)
        row_box.grid(row=3, column=1, columnspan=2, sticky="we", pady=3)
        max_rows_val = str(self.config.get("ui", "overlay_max_rows", default=20) or 20)
        self.vars[("ui", "overlay_max_rows")] = tk.StringVar(value=max_rows_val)
        spin = ttk.Spinbox(row_box, from_=3, to=100, width=6,
                           textvariable=self.vars[("ui", "overlay_max_rows")],
                           command=self._on_max_rows)
        spin.pack(side="left")
        self.vars[("ui", "overlay_max_rows")].trace_add("write", lambda *_: self._on_max_rows())
        max_rows_hint = ttk.Label(row_box, text=t("settings.general.max_rows_hint"), justify="left")
        max_rows_hint.pack(side="left", fill="x", expand=True, padx=(6, 0))
        theme.bind_wraplength(max_rows_hint, row_box, pad=75)

        ttk.Label(box, text=t("settings.general.chip_lines")).grid(row=4, column=0, sticky="e", padx=(0, 8), pady=3)
        lines_box = ttk.Frame(box)
        lines_box.grid(row=4, column=1, columnspan=2, sticky="we", pady=3)
        self._chip_lines_var = tk.StringVar(value=str(chip_lines_setting(self.config)))
        self._chip_lines_seg = segmented(
            lines_box, [(t("settings.general.chip_line_n", n=n), str(n)) for n in range(1, MAX_CHIP_LINES + 1)],
            self._chip_lines_var, on_change=self._on_chip_lines)
        self._chip_lines_seg.pack(side="left")
        chip_hint = ttk.Label(lines_box, text=t("settings.general.chip_lines_hint", per_line=CHIPS_PER_LINE),
                              style="Dim.TLabel", justify="left")
        chip_hint.pack(side="left", fill="x", expand=True, padx=(8, 0))
        theme.bind_wraplength(chip_hint, lines_box, pad=220)

    def _osc_section(self, page, r):
        box = self._section(page, r, t("settings.general.sec_osc"))
        ttk.Label(box, text=t("settings.general.voice_threshold")).grid(row=0, column=0, sticky="e", padx=(0, 8), pady=3)
        th_row = ttk.Frame(box)
        th_row.grid(row=0, column=1, sticky="we", pady=3)
        key = ("presence", "voice_threshold")
        th_val = str(self.config.get(*key, default=0.05))
        var = tk.StringVar(value=th_val)
        self.vars[key] = var
        ent = ttk.Entry(th_row, textvariable=var, width=8)
        ent.pack(side="left")
        var.trace_add("write", lambda *_: self._on_var(key))
        th_hint = ttk.Label(
            th_row,
            text=t("settings.general.voice_threshold_hint"),
            style="Dim.TLabel",
            justify="left",
        )
        th_hint.pack(side="left", fill="x", expand=True, padx=(6, 0))
        theme.bind_wraplength(th_hint, th_row, pad=90)

    def _startup_section(self, page, r):
        box = self._section(page, r, t("settings.general.sec_startup"))
        key = ("startup", "steamvr_autolaunch")
        var = tk.BooleanVar(value=bool(self.config.get(*key, default=False)))
        self.vars[key] = var
        self.steamvr_autolaunch_chk = ttk.Checkbutton(
            box,
            text=t("settings.general.steamvr_autolaunch"),
            variable=var,
            command=self._on_steamvr_autolaunch,
        )
        self.steamvr_autolaunch_chk.grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 3))
        desc = ttk.Label(
            box,
            text=t("settings.general.steamvr_autolaunch_desc"),
            style="Dim.TLabel",
            justify="left",
        )
        desc.grid(row=1, column=0, columnspan=2, sticky="we")
        theme.bind_wraplength(desc, box, pad=20)

    def _on_steamvr_autolaunch(self):
        if self._loading:
            return
        key = ("startup", "steamvr_autolaunch")
        want = bool(self.vars[key].get())
        data_dir = getattr(self.config, "data_dir", "")
        ok, err = steamvr_autolaunch.set_steamvr_autolaunch(want, data_dir)
        if ok:
            self.config.set(want, *key)
            msg = t("settings.general.steamvr_enabled") if want else t("settings.general.steamvr_disabled")
            self._hint(msg, OK)
        else:
            self._loading = True
            try:
                self.vars[key].set(False)
            finally:
                self._loading = False
            self.config.set(False, *key)
            if err == "steamvr_not_found":
                self._hint(t("settings.general.steamvr_not_found"), WARN)
            else:
                self._hint(t("settings.general.steamvr_failed", err=err), ERR)

    def _data_section(self, page, r):
        box = self._section(page, r, t("settings.general.sec_data"))
        ttk.Label(box, text=t("settings.general.data_dir")).grid(row=0, column=0, sticky="e", padx=(0, 8), pady=3)
        self._data_dir_var = tk.StringVar(value=getattr(self.config, "data_dir", ""))
        dir_entry = ttk.Entry(box, textvariable=self._data_dir_var, state="readonly")
        dir_entry.grid(row=0, column=1, sticky="we", pady=3)

        btn_row = _FlowFrame(box, hgap=8, vgap=6)
        btn_row.grid(row=1, column=1, sticky="we", pady=(4, 2))
        btn_row.add(btn(btn_row, "📂 " + t("settings.general.open_data_dir"), self._open_data_dir))
        btn_row.add(btn(btn_row, t("settings.general.backup_now"), self._backup_now))
        btn_row.relayout()

        backup_desc = ttk.Label(
            box,
            text=t("settings.general.backup_desc"),
            style="Dim.TLabel",
            justify="left",
        )
        backup_desc.grid(row=2, column=1, sticky="we", pady=(4, 0))
        theme.bind_wraplength(backup_desc, box, pad=140)

    def _footer(self, page, r):
        box = ttk.Frame(page)
        box.grid(row=r, column=0, sticky="we", pady=(2, 0))
        normal_font = (theme.FONT, 9)
        hover_font = (theme.FONT, 9, "underline")
        self.version_label = tk.Label(
            box,
            text=t("settings.general.version", version=__version__),
            bg=BG,
            fg=FG_DIM,
            font=normal_font,
            cursor="hand2",
            justify="right",
        )
        self.version_label.pack(side="right", anchor="e", padx=(12, 4))
        self.version_label.bind("<Button-1>", lambda _e: MainWindow._open_external_url(GITHUB_REPO_URL))
        self.version_label.bind(
            "<Enter>",
            lambda _e: self.version_label.config(fg=theme.LINK, font=hover_font),
        )
        self.version_label.bind(
            "<Leave>",
            lambda _e: self.version_label.config(fg=FG_DIM, font=normal_font),
        )
        theme.make_keyboard_activatable(
            self.version_label,
            lambda: MainWindow._open_external_url(GITHUB_REPO_URL),
            on_focus_in=lambda _e: self.version_label.config(fg=theme.LINK, font=hover_font),
            on_focus_out=lambda _e: self.version_label.config(fg=FG_DIM, font=normal_font),
            highlight_color=theme.ACCENT,
            unfocused_color=BG,
        )
        theme.add_tooltip(self.version_label, t("settings.general.github_tooltip"))
        self.status_label = ttk.Label(box, text=t("settings.radar.footer_hint"), style="Dim.TLabel", justify="left")
        self.status_label.pack(side="left", fill="x", expand=True, padx=(4, 0))
        theme.bind_wraplength(self.status_label, box, pad=160)

    def _open_data_dir(self):
        path = getattr(self.config, "data_dir", "")
        if path:
            os.makedirs(path, exist_ok=True)
            try:
                os.startfile(path)
            except Exception as exc:
                self._hint(t("settings.general.open_failed", err=exc), ERR)

    def _backup_now(self):
        try:
            self.config.save()
            self._hint(t("settings.general.backed_up", path=getattr(self.config, "backup_dir", "backups")), OK)
        except Exception as exc:
            self._hint(t("settings.general.backup_failed", err=exc), ERR)

    def _on_alpha(self, _value=None):
        if self._loading:
            return
        alpha = round(min(1.0, max(0.5, float(self.alpha_var.get()))), 2)
        self.alpha_label.config(text="%d%%" % round(alpha * 100))
        self.config.set(alpha, "ui", "alpha", defer=True)
        if self.overlay is not None:
            self.overlay.set_alpha(alpha)

    def _on_flag(self):
        if self._loading:
            return
        self.config.set(bool(self.vars[("ui", "show_avatars")].get()), "ui", "show_avatars")
        self.config.set(bool(self.vars[("ui", "always_on_top")].get()), "ui", "always_on_top")
        self._schedule_apply()
        self._hint(t("settings.applied"))

    def _on_chip_lines(self):
        if self._loading:
            return
        self.config.set(int(self._chip_lines_var.get()), "ui", "overlay_chip_lines")
        self._schedule_apply()
        self._hint(t("settings.applied"))

    def _on_max_rows(self):
        if self._loading:
            return
        try:
            val = int(self.vars[("ui", "overlay_max_rows")].get())
            val = max(1, min(200, val))
        except (ValueError, TypeError):
            return
        self.config.set(val, "ui", "overlay_max_rows")
        self._schedule_apply()
        self._hint(t("settings.applied"))

    def refresh(self):
        super().refresh()
        self._loading = True
        try:
            alpha = float(self.config.get("ui", "alpha", default=0.9) or 0.9)
            self.alpha_var.set(alpha)
            self.alpha_label.config(text="%d%%" % round(alpha * 100))
            self._chip_lines_var.set(str(chip_lines_setting(self.config)))
            self._chip_lines_seg.repaint()
        finally:
            self._loading = False

    def _test_cookie(self):
        from vrchat_api import VRChatAPI

        self.cookie_result.config(text=t("settings.general.testing"), foreground=FG_DIM)

        def work():
            api = VRChatAPI(self.vars[("cookies", "auth")].get().strip(),
                            self.vars[("cookies", "twoFactorAuth")].get().strip())
            try:
                me = api.get_me()
                self.cookie_result.after(0, lambda: self.cookie_result.config(
                    text=t("settings.general.cookie_ok", name=me.get("displayName", "?")), foreground=OK))
            except Exception as exc:
                self.cookie_result.after(0, lambda: self.cookie_result.config(
                    text=str(exc), foreground=ERR))

        threading.Thread(target=work, daemon=True).start()


SettingsTab = GeneralSettingsTab


class PluginsTab(ttk.Frame):
    """插件管理选项卡：管理内置插件与外部插件（启用/禁用、热重载、目录直达）。"""
    def __init__(self, parent, matcher, config, on_plugins_changed=None):
        super().__init__(parent)
        self.matcher = matcher
        self.config = config
        self.on_plugins_changed = on_plugins_changed

        self.rowconfigure(1, weight=1)
        self.columnconfigure(0, weight=1)

        self._build_toolbar()
        self._build_table()
        self._build_details()
        self._reload_tree()

    def _build_toolbar(self):
        bar = _FlowFrame(self, hgap=8, vgap=6)
        bar.grid(row=0, column=0, sticky="ew", padx=10, pady=(10, 6))

        bar.add(btn(bar, "🔄 " + t("plugins.reload"), self._reload_plugins))
        bar.add(btn(bar, t("plugins.toggle"), self._toggle_selected))
        bar.add(btn(bar, "📂 " + t("plugins.open_user"), self._open_user_dir), gap_before=12)
        bar.add(btn(bar, "📂 " + t("plugins.open_dev"), self._open_dev_dir))
        bar.relayout()

    def _build_table(self):
        table_frame = ttk.Frame(self)
        table_frame.grid(row=1, column=0, sticky="nsew", padx=10, pady=(0, 6))
        table_frame.rowconfigure(0, weight=1)
        table_frame.columnconfigure(0, weight=1)

        cols = ("enabled", "name", "id", "version", "source", "status")
        self.tree = ttk.Treeview(table_frame, columns=cols, show="headings", selectmode="browse")
        theme.fit_tree_columns(self.tree, (
            ("enabled", t("plugins.col.enabled"), 48, "center", False),
            ("name", t("plugins.col.name"), 150, "w", True),
            ("id", t("plugins.col.id"), 120, "w", False),
            ("version", t("plugins.col.version"), 66, "center", False),
            ("source", t("plugins.col.source"), 100, "center", False),
            ("status", t("plugins.col.status"), 120, "w", True),
        ))

        scrollbar = theme.AutoScrollbar(table_frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scrollbar.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        scrollbar.grid(row=0, column=1, sticky="ns")

        self.tree.bind("<<TreeviewSelect>>", self._on_select)
        self.tree.bind("<Double-Button-1>", lambda e: self._toggle_selected())

    def _build_details(self):
        self.detail_frame = ttk.LabelFrame(self, text=t("plugins.detail_frame"), padding=8)
        self.detail_frame.grid(row=2, column=0, sticky="ew", padx=10, pady=(0, 10))

        self.lbl_name = ttk.Label(self.detail_frame, text="", font=(theme.FONT, 10, "bold"))
        self.lbl_name.pack(anchor="w")

        self.lbl_desc = ttk.Label(self.detail_frame, text=t("plugins.select_hint"), style="Dim.TLabel", justify="left")
        self.lbl_desc.pack(anchor="w", fill="x", pady=(4, 2))
        theme.bind_wraplength(self.lbl_desc, self.detail_frame, pad=20)

        self.lbl_path = ttk.Label(self.detail_frame, text="", style="Dim.TLabel", justify="left")
        self.lbl_path.pack(anchor="w", fill="x")
        theme.bind_wraplength(self.lbl_path, self.detail_frame, pad=20)

    def _reload_tree(self):
        for item in self.tree.get_children():
            self.tree.delete(item)
        if not self.matcher or not hasattr(self.matcher, "plugin_manager"):
            return

        source_labels = {
            "builtin": t("plugins.source.builtin"),
            "dev": t("plugins.source.dev"),
            "user": t("plugins.source.user"),
        }
        plugins = self.matcher.plugin_manager.get_all_plugins()
        for p in plugins:
            status_text = t("plugins.status.ok") if not p.error else t("plugins.status.error", err=p.error)
            source_text = source_labels.get(p.source, p.source)
            item_id = self.tree.insert("", "end", values=(
                "✓" if p.enabled else "×",
                p.name,
                p.id,
                p.version,
                source_text,
                status_text,
            ))
            self.tree.item(item_id, tags=(p.id,))

    def _on_select(self, event=None):
        sel = self.tree.selection()
        if not sel:
            return
        item_id = sel[0]
        plugin_id = self.tree.item(item_id, "tags")[0]
        if self.matcher and hasattr(self.matcher, "plugin_manager"):
            p = self.matcher.plugin_manager.plugins.get(plugin_id)
            if p:
                self.lbl_name.config(text=f"{p.name} (v{p.version})")
                desc = p.description or t("plugins.no_desc")
                if p.author:
                    desc += t("plugins.author_suffix", author=p.author)
                if p.error:
                    desc += t("plugins.load_err_suffix", err=p.error)
                self.lbl_desc.config(text=desc)
                self.lbl_path.config(text=t("plugins.path_dir", path=p.path) if p.path else t("plugins.path_builtin"))

    def _toggle_selected(self):
        sel = self.tree.selection()
        if not sel:
            return
        item_id = sel[0]
        plugin_id = self.tree.item(item_id, "tags")[0]
        if self.matcher and hasattr(self.matcher, "plugin_manager"):
            p = self.matcher.plugin_manager.plugins.get(plugin_id)
            if p:
                new_state = not p.enabled
                self.matcher.plugin_manager.set_plugin_enabled(plugin_id, new_state)
                self.tree.set(item_id, "enabled", "✓" if new_state else "×")
                if self.on_plugins_changed:
                    self.on_plugins_changed()

    def _reload_plugins(self):
        if self.matcher and hasattr(self.matcher, "plugin_manager"):
            self.matcher.plugin_manager.reload()
            self._reload_tree()
            if self.on_plugins_changed:
                self.on_plugins_changed()

    def _open_dev_dir(self):
        if self.matcher and hasattr(self.matcher, "plugin_manager"):
            path = self.matcher.plugin_manager.dev_plugins_dir
            os.makedirs(path, exist_ok=True)
            try:
                os.startfile(path)
            except Exception:
                pass

    def _open_user_dir(self):
        if self.matcher and hasattr(self.matcher, "plugin_manager"):
            path = self.matcher.plugin_manager.user_plugins_dir
            os.makedirs(path, exist_ok=True)
            try:
                os.startfile(path)
            except Exception:
                pass


class _ProfileCreateDialog(tk.Toplevel):
    """新建规则配置文件对话框：输入名称、选择初始模板与是否立即激活。"""

    def __init__(self, parent, default_name=None):
        super().__init__(parent)
        self.title(t("profiles.create_title"))
        self.configure(bg=BG)
        self.resizable(False, False)
        self.result = None  # {"name": str, "template": str, "activate": bool} | None

        body = ttk.Frame(self, padding=14)
        body.pack(fill="both", expand=True)
        body.columnconfigure(1, weight=1)

        ttk.Label(body, text=t("profiles.label.name")).grid(row=0, column=0, sticky="e", padx=(0, 8), pady=4)
        self.name_var = tk.StringVar(value=default_name or t("profiles.default_new_name"))
        entry = ttk.Entry(body, textvariable=self.name_var, width=28)
        entry.grid(row=0, column=1, sticky="we", pady=4)

        ttk.Label(body, text=t("profiles.label.initial")).grid(row=1, column=0, sticky="e", padx=(0, 8), pady=6)
        self.tpl_var = tk.StringVar(value="default")
        seg = segmented(
            body,
            [
                (t("profiles.tpl.default"), "default"),
                (t("profiles.tpl.blank"), "blank"),
                (t("profiles.tpl.current"), "current"),
            ],
            self.tpl_var,
        )
        seg.grid(row=1, column=1, sticky="w", pady=6)

        self.activate_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(body, text=t("profiles.activate_after"), variable=self.activate_var).grid(
            row=2, column=1, sticky="w", pady=(4, 2)
        )

        self.err_lbl = ttk.Label(body, text="", style="Dim.TLabel")
        self.err_lbl.grid(row=3, column=1, sticky="w", pady=(2, 0))

        btns = ttk.Frame(self, padding=(14, 0, 14, 12))
        btns.pack(fill="x")
        btn(btns, t("common.cancel"), self._cancel, style="TButton").pack(side="right")
        btn(btns, t("common.create"), self._confirm, style="Accent.TButton").pack(
            side="right", padx=(0, 8)
        )

        self.bind("<Return>", lambda e: self._confirm())
        self.bind("<Escape>", lambda e: self._cancel())
        theme.make_modal_over_parent(self, parent)
        entry.focus_set()
        entry.selection_range(0, "end")

    def _confirm(self):
        name = self.name_var.get().strip()
        if not name:
            self.err_lbl.config(text=t("profiles.err.empty_name"), foreground=ERR)
            return
        self.result = {
            "name": name,
            "template": self.tpl_var.get(),
            "activate": bool(self.activate_var.get()),
        }
        self.destroy()

    def _cancel(self):
        self.result = None
        self.destroy()


class _ProfileRenameDialog(tk.Toplevel):
    """重命名配置文件对话框。"""

    def __init__(self, parent, current_name):
        super().__init__(parent)
        self.title(t("profiles.rename_title"))
        self.configure(bg=BG)
        self.resizable(False, False)
        self.result = None

        body = ttk.Frame(self, padding=14)
        body.pack(fill="both", expand=True)
        body.columnconfigure(1, weight=1)

        ttk.Label(body, text=t("profiles.label.new_name")).grid(row=0, column=0, sticky="e", padx=(0, 8), pady=4)
        self.name_var = tk.StringVar(value=current_name or "")
        entry = ttk.Entry(body, textvariable=self.name_var, width=28)
        entry.grid(row=0, column=1, sticky="we", pady=4)

        self.err_lbl = ttk.Label(body, text="", style="Dim.TLabel")
        self.err_lbl.grid(row=1, column=1, sticky="w", pady=(2, 0))

        btns = ttk.Frame(self, padding=(14, 0, 14, 12))
        btns.pack(fill="x")
        btn(btns, t("common.cancel"), self._cancel, style="TButton").pack(side="right")
        btn(btns, t("common.ok"), self._confirm, style="Accent.TButton").pack(
            side="right", padx=(0, 8)
        )

        self.bind("<Return>", lambda e: self._confirm())
        self.bind("<Escape>", lambda e: self._cancel())
        theme.make_modal_over_parent(self, parent)
        entry.focus_set()
        entry.selection_range(0, "end")

    def _confirm(self):
        name = self.name_var.get().strip()
        if not name:
            self.err_lbl.config(text=t("profiles.err.empty_name"), foreground=ERR)
            return
        self.result = name
        self.destroy()

    def _cancel(self):
        self.result = None
        self.destroy()


class ProfilesTab(ttk.Frame):
    """配置文件管理页：维护多套规则方案（仅涵盖雷达规则、状态切换规则、提醒规则）。"""

    def __init__(self, parent, config, on_before_switch=None, on_profile_changed=None):
        super().__init__(parent, padding=10)
        self.config = config
        self.on_before_switch = on_before_switch
        self.on_profile_changed = on_profile_changed
        self._selected_id = None

        self.columnconfigure(0, weight=1)
        self.rowconfigure(3, weight=1)
        self.rowconfigure(4, weight=1)

        # ---- 顶部当前激活提示 ----
        head = ttk.Frame(self)
        head.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        self.active_lbl = ttk.Label(head, text="", font=(theme.FONT, 10, "bold"))
        self.active_lbl.pack(anchor="w")
        scope_lbl = ttk.Label(
            head,
            text=t("profiles.scope_desc"),
            style="Dim.TLabel",
            justify="left",
        )
        scope_lbl.pack(anchor="w", fill="x", pady=(2, 0))
        theme.bind_wraplength(scope_lbl, head, pad=8)

        # ---- 操作栏 1：激活 / 新建 / 复制 / 重命名 / 删除 / 排序（自动换行） ----
        bar1 = _FlowFrame(self, hgap=6, vgap=4)
        bar1.grid(row=1, column=0, sticky="ew", pady=(0, 4))
        self.btn_activate = bar1.add(btn(bar1, t("common.activate"), self._on_activate, style="Accent.TButton"))
        bar1.add(btn(bar1, t("profiles.btn_new"), self._on_create), gap_before=2)
        bar1.add(btn(bar1, t("common.copy"), self._on_duplicate))
        bar1.add(btn(bar1, t("common.rename"), self._on_rename))
        bar1.add(btn(bar1, t("common.delete"), self._on_delete))
        bar1.add(btn(bar1, t("common.move_up"), lambda: self._on_move(-1)), gap_before=8)
        bar1.add(btn(bar1, t("common.move_down"), lambda: self._on_move(1)))
        bar1.relayout()

        # ---- 操作栏 2：整套导入导出 + 状态提示 ----
        bar2 = ttk.Frame(self)
        bar2.grid(row=2, column=0, sticky="ew", pady=(0, 8))
        bar2_btns = ttk.Frame(bar2)
        bar2_btns.pack(side="left")
        btn(bar2_btns, t("profiles.btn_export"), self._on_export).pack(side="left")
        btn(bar2_btns, t("profiles.btn_import"), self._on_import).pack(side="left", padx=(6, 0))
        self.status_label = ttk.Label(bar2, text=t("profiles.dblclick_hint"), style="Dim.TLabel",
                                      anchor="e", justify="right")
        self.status_label.pack(side="right", fill="x", expand=True, padx=(10, 0))

        def _sync_bar2_wrap(_event=None):
            try:
                if not bar2.winfo_exists() or not self.status_label.winfo_exists():
                    return
                bw = bar2.winfo_width()
                lw = bar2_btns.winfo_reqwidth()
                if bw > 1:
                    self.status_label.configure(wraplength=max(theme.px(120), bw - lw - theme.px(20)))
            except tk.TclError:
                pass

        bar2.bind("<Configure>", _sync_bar2_wrap, add="+")

        # ---- 配置文件列表 ----
        table_frame = ttk.Frame(self)
        table_frame.grid(row=3, column=0, sticky="nsew", pady=(0, 8))
        table_frame.rowconfigure(0, weight=1)
        table_frame.columnconfigure(0, weight=1)

        cols = ("active", "name", "radar_cnt", "status_cnt", "reminder_cnt")
        self.tree = ttk.Treeview(table_frame, columns=cols, show="headings", height=7, selectmode="browse")
        theme.fit_tree_columns(self.tree, (
            ("active", t("profiles.col.active"), 72, "center", False),
            ("name", t("profiles.col.name"), 180, "w", True),
            ("radar_cnt", t("profiles.col.radar"), 115, "w", False),
            ("status_cnt", t("profiles.col.status"), 115, "w", False),
            ("reminder_cnt", t("profiles.col.reminder"), 115, "w", False),
        ))
        self.tree.tag_configure("active_profile", background="#25384d")

        scroll = theme.AutoScrollbar(table_frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        scroll.grid(row=0, column=1, sticky="ns")

        self.tree.bind("<<TreeviewSelect>>", self._on_select)
        self.tree.bind("<Double-Button-1>", lambda e: self._on_activate())
        self.tree.bind("<Return>", lambda e: self._on_activate())
        self.tree.bind("<KP_Enter>", lambda e: self._on_activate())

        # ---- 选中配置规则预览 ----
        preview_box = ttk.LabelFrame(self, text=t("profiles.preview_frame"), padding=8)
        preview_box.grid(row=4, column=0, sticky="nsew")
        preview_box.rowconfigure(0, weight=1)
        preview_box.columnconfigure(0, weight=1)

        self.preview_text = tk.Text(
            preview_box, height=8, wrap="word", relief="flat",
            bg="#131417", fg=FG, insertbackground=FG,
            selectbackground="#34435c", selectforeground=FG,
            font=(theme.FONT, 9), padx=8, pady=6,
            highlightthickness=1, highlightbackground=BORDER,
        )
        p_scroll = theme.AutoScrollbar(preview_box, orient="vertical", command=self.preview_text.yview)
        self.preview_text.configure(yscrollcommand=p_scroll.set, state="disabled")
        self.preview_text.grid(row=0, column=0, sticky="nsew")
        p_scroll.grid(row=0, column=1, sticky="ns")

        self.refresh()

    def _hint(self, text, color=FG_DIM):
        self.status_label.config(text=text, foreground=color)

    def _flush_editors(self):
        if callable(self.on_before_switch):
            try:
                self.on_before_switch()
            except Exception:
                pass

    def _selected_profile_id(self):
        sel = self.tree.selection()
        if sel:
            return sel[0]
        return self._selected_id

    @staticmethod
    def _count_summary(items):
        total = len(items or [])
        enabled = sum(1 for r in (items or []) if isinstance(r, dict) and r.get("enabled", True))
        return t("profiles.count_fmt", total=total, enabled=enabled)

    def refresh(self, select_id=None):
        self._flush_editors()
        active_id, items = self.config.list_rule_profiles()
        active_item = next((p for p in items if p["id"] == active_id), items[0] if items else None)
        active_name = active_item["name"] if active_item else t("default_rules.profile_name")
        self.active_lbl.config(text=t("profiles.active_banner", name=active_name))

        keep_id = select_id or self._selected_profile_id() or active_id
        self.tree.delete(*self.tree.get_children())
        for p in items:
            pid = p["id"]
            is_active = pid == active_id
            tags = ("active_profile",) if is_active else ()
            self.tree.insert(
                "", "end", iid=pid,
                values=(
                    t("profiles.active_badge") if is_active else "",
                    p["name"],
                    self._count_summary(p.get("rules")),
                    self._count_summary(p.get("status_rules")),
                    self._count_summary(p.get("reminder_rules")),
                ),
                tags=tags,
            )
        if keep_id and self.tree.exists(keep_id):
            self.tree.selection_set(keep_id)
            self._selected_id = keep_id
        elif self.tree.get_children():
            first = self.tree.get_children()[0]
            self.tree.selection_set(first)
            self._selected_id = first
        self._render_preview()

    def _on_select(self, _=None):
        sel = self.tree.selection()
        if sel:
            self._selected_id = sel[0]
        self._render_preview()

    def _render_preview(self):
        pid = self._selected_profile_id()
        profile = self.config.get_rule_profile(pid) if pid else None
        lines = []
        if profile is None:
            lines.append(t("profiles.preview_empty"))
        else:
            r_rules = profile.get("rules") or []
            s_rules = profile.get("status_rules") or []
            m_rules = profile.get("reminder_rules") or []

            lines.append(t("profiles.preview.radar", count=len(r_rules)))
            if not r_rules:
                lines.append(t("profiles.preview.none"))
            else:
                for r in r_rules:
                    mark = "✓" if r.get("enabled", True) else "×"
                    tname = type_label(r.get("type")) or r.get("type", "")
                    summ = rule_summary(r)
                    lines.append("  %s [%s] %s%s" % (mark, tname, r.get("name", ""), (" — " + summ) if summ else ""))

            lines.append("")
            lines.append(t("profiles.preview.status", count=len(s_rules)))
            if not s_rules:
                lines.append(t("profiles.preview.none"))
            else:
                for r in s_rules:
                    mark = "✓" if r.get("enabled", True) else "×"
                    fb = t("profiles.preview.fallback") if r.get("is_fallback") else ""
                    lines.append("  %s %s%s → %s" % (mark, r.get("name", ""), fb, r.get("status", "")))

            lines.append("")
            lines.append(t("profiles.preview.reminder", count=len(m_rules)))
            if not m_rules:
                lines.append(t("profiles.preview.none"))
            else:
                for r in m_rules:
                    mark = "✓" if r.get("enabled", True) else "×"
                    snd = t("common.on") if r.get("play_sound", False) else t("common.off")
                    cd = t("presence.rem.cooldown_fmt", val=float(r.get("cooldown_minutes", 10)))
                    lines.append("  %s %s (%s: %s, %s)" % (
                        mark, r.get("name", ""), t("presence.rem.col.sound"), snd, cd
                    ))

        self.preview_text.config(state="normal")
        self.preview_text.delete("1.0", "end")
        self.preview_text.insert("1.0", "\n".join(lines))
        self.preview_text.config(state="disabled")

    def activate_profile(self, pid):
        if not pid:
            return False
        self._flush_editors()
        active_id, items = self.config.list_rule_profiles()
        if pid == active_id:
            cur = next((p for p in items if p["id"] == pid), None)
            self._hint(t("profiles.hint.already_active", name=(cur or {}).get("name", "")), FG_DIM)
            return False
        prof = self.config.activate_rule_profile(pid)
        self.refresh(select_id=prof["id"])
        if callable(self.on_profile_changed):
            self.on_profile_changed(activated=True)
        self._hint(t("profiles.hint.activated", name=prof["name"]), OK)
        return True

    def _on_activate(self):
        pid = self._selected_profile_id()
        if not pid:
            return
        try:
            self.activate_profile(pid)
        except Exception as exc:
            self._hint(t("profiles.hint.op_failed", err=exc), ERR)

    def _on_create(self):
        self._flush_editors()
        dlg = _ProfileCreateDialog(self, default_name=self.config._unique_profile_name(t("profiles.default_new_name")))
        self.wait_window(dlg)
        if not dlg.result:
            return
        try:
            created = self.config.create_rule_profile(
                dlg.result["name"],
                template=dlg.result["template"],
                activate=dlg.result["activate"],
            )
            self.refresh(select_id=created["id"])
            if callable(self.on_profile_changed):
                self.on_profile_changed(activated=bool(dlg.result["activate"]))
            self._hint(t("profiles.hint.created", name=created["name"]), OK)
        except Exception as exc:
            self._hint(t("profiles.hint.op_failed", err=exc), ERR)

    def _on_duplicate(self):
        pid = self._selected_profile_id()
        if not pid:
            return
        self._flush_editors()
        try:
            dup = self.config.duplicate_rule_profile(pid)
            self.refresh(select_id=dup["id"])
            if callable(self.on_profile_changed):
                self.on_profile_changed(activated=False)
            self._hint(t("profiles.hint.duplicated", name=dup["name"]), OK)
        except Exception as exc:
            self._hint(t("profiles.hint.op_failed", err=exc), ERR)

    def _on_rename(self):
        pid = self._selected_profile_id()
        if not pid:
            return
        cur = self.config.get_rule_profile(pid)
        if cur is None:
            return
        dlg = _ProfileRenameDialog(self, cur["name"])
        self.wait_window(dlg)
        if not dlg.result or dlg.result == cur["name"]:
            return
        try:
            updated = self.config.rename_rule_profile(pid, dlg.result)
            self.refresh(select_id=updated["id"])
            if callable(self.on_profile_changed):
                self.on_profile_changed(activated=False)
            self._hint(t("profiles.hint.renamed", name=updated["name"]), OK)
        except Exception as exc:
            self._hint(t("profiles.hint.op_failed", err=exc), ERR)

    def _on_delete(self):
        pid = self._selected_profile_id()
        if not pid:
            return
        self._flush_editors()
        active_id, items = self.config.list_rule_profiles()
        if len(items) <= 1:
            self._hint(t("profiles.hint.keep_one"), WARN)
            return
        idx = next((i for i, p in enumerate(items) if p["id"] == pid), None)
        if idx is None:
            return
        target = items[idx]
        if pid == active_id:
            confirm_msg = t("profiles.delete_confirm_active", name=target["name"])
        else:
            confirm_msg = t("profiles.delete_confirm_msg", name=target["name"])
        if not messagebox.askyesno(t("profiles.delete_confirm_title"), confirm_msg, parent=self):
            return
        try:
            removed, active_now, switched = self.config.delete_rule_profile(pid)
            self.refresh(select_id=active_now["id"])
            if callable(self.on_profile_changed):
                self.on_profile_changed(activated=switched)
            if switched:
                self._hint(t("profiles.hint.deleted_switched", removed=removed["name"], active=active_now["name"]), OK)
            else:
                self._hint(t("profiles.hint.deleted", removed=removed["name"]), OK)
        except Exception as exc:
            self._hint(t("profiles.hint.op_failed", err=exc), ERR)

    def _on_move(self, delta):
        pid = self._selected_profile_id()
        if not pid:
            return
        if self.config.move_rule_profile(pid, delta):
            self.refresh(select_id=pid)

    def _on_export(self):
        pid = self._selected_profile_id()
        if not pid:
            return
        self._flush_editors()
        prof = self.config.get_rule_profile(pid)
        if prof is None:
            return
        safe_name = re.sub(r'[\\/:*?"<>|]+', "_", prof["name"]).strip() or "profile"
        path = filedialog.asksaveasfilename(
            parent=self,
            title=t("profiles.export_dialog_title"),
            defaultextension=".json",
            initialfile="vrc-profile-%s-%s.json" % (safe_name, time.strftime("%Y%m%d")),
            filetypes=[(t("common.json_files"), "*.json"), (t("common.all_files"), "*.*")],
        )
        if not path:
            return
        try:
            payload = self.config.export_rule_profile(pid)
            with open(path, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
            self._hint(t("profiles.hint.exported", name=prof["name"]), OK)
        except Exception as exc:
            self._hint(t("profiles.hint.op_failed", err=exc), ERR)

    def _on_import(self):
        path = filedialog.askopenfilename(
            parent=self,
            title=t("profiles.import_dialog_title"),
            filetypes=[(t("common.json_files"), "*.json"), (t("common.all_files"), "*.*")],
        )
        if not path:
            return
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError) as exc:
            self._hint(t("settings.radar.import_read_err", err=exc), ERR)
            return
        try:
            created, skipped = self.config.import_rule_profile(data)
            self.refresh(select_id=created["id"])
            if callable(self.on_profile_changed):
                self.on_profile_changed(activated=False)
            self._hint(t("profiles.hint.imported", name=created["name"], skipped=skipped), OK)
        except Exception as exc:
            self._hint(t("profiles.hint.op_failed", err=exc), ERR)
