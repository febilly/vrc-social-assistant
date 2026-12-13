r"""配置读写。首次运行时在数据目录（%LOCALAPPDATA%\VRCSocialAssistant）生成 config.json（含示例规则）。

自带防丢保护：每次保存都会在 backups/ 里镜像一份最新配置（config-latest.json）
和每日快照（保留 7 天）；config.json 丢失或损坏时，启动会自动从最近的备份恢复，
规则不会因为文件被误删而丢失。
"""
import json
import os
import shutil
import threading
import time
import uuid

import i18n
from i18n import t


class DataMigrationError(RuntimeError):
    """旧数据目录迁移失败时抛出，避免静默生成空配置导致用户以为规则丢失。"""


def get_legacy_data_dir():
    local_appdata = os.environ.get("LOCALAPPDATA")
    if local_appdata:
        return os.path.join(local_appdata, "VRCProfileRadar")
    appdata = os.environ.get("APPDATA")
    if appdata:
        return os.path.join(appdata, "VRCProfileRadar")
    return os.path.join(os.path.expanduser("~"), ".vrc-profile-radar")


def get_default_data_dir():
    local_appdata = os.environ.get("LOCALAPPDATA")
    if local_appdata:
        return os.path.join(local_appdata, "VRCSocialAssistant")
    appdata = os.environ.get("APPDATA")
    if appdata:
        return os.path.join(appdata, "VRCSocialAssistant")
    return os.path.join(os.path.expanduser("~"), ".vrc-social-assistant")


def migrate_legacy_data_dir(new_dir=None, old_dir=None):
    """若新数据目录不存在而旧目录存在，则完整复制旧目录内容过来并保留旧目录。

    复制过程先写入同级临时目录再原子重命名，失败时清理临时目录并抛出 DataMigrationError，
    绝不静默降级为空配置。返回 True 表示执行了迁移，False 表示无需迁移。
    """
    new_dir = os.path.abspath(new_dir or get_default_data_dir())
    old_dir = os.path.abspath(old_dir or get_legacy_data_dir())
    if new_dir == old_dir:
        return False
    if os.path.exists(new_dir):
        return False
    if not os.path.isdir(old_dir):
        return False

    parent = os.path.dirname(new_dir)
    staging = os.path.join(parent, ".%s.migrating-%d" % (os.path.basename(new_dir), os.getpid()))
    try:
        if parent:
            os.makedirs(parent, exist_ok=True)
        if os.path.exists(staging):
            shutil.rmtree(staging)
        shutil.copytree(old_dir, staging)
        os.replace(staging, new_dir)
        return True
    except Exception as exc:
        try:
            if os.path.exists(staging):
                shutil.rmtree(staging, ignore_errors=True)
        except Exception:
            pass
        raise DataMigrationError(
            t("config.err.migration_failed", old=old_dir, new=new_dir, err=exc)
        ) from exc


DATA_DIR = get_default_data_dir()
CONFIG_PATH = os.path.join(DATA_DIR, "config.json")
CACHE_PATH = os.path.join(DATA_DIR, "cache.db")
AVATAR_DIR = os.path.join(DATA_DIR, "cache", "avatars")
BACKUP_DIR = os.path.join(DATA_DIR, "backups")

DEFAULT_LOG_DIR = os.path.join(
    os.environ.get("USERPROFILE", ""), "AppData", "LocalLow", "VRChat", "VRChat", "Output Log"
)


def default_example_rules(lang=None):
    """生成指定语言（默认当前运行语言）的内置示例雷达规则。"""
    return [
        {
            "id": "example-jp-learner",
            "name": t("default_rules.radar.jp_learner", lang=lang),
            "type": "regex",
            "pattern": (
                r"(?:日本語[のをはがも\s]{0,2}(?:まだ|少し|すこし|ちょっと)?(?:勉強|学習|学んで|練習|初心者|片言|カタコト|教えて)"
                r"|日本語[はが\s]{0,2}(?:少し|すこし|ちょっと)(?:だけ|わかる|分かる|話せ|喋れ|でき|(?=$|[\s、。!！,.／/]))"
                r"|(?:在学|正在学|学习|自学|练习|想学|初学|刚学|学点)日语"
                r"|日语[的\s]?(?:学习|自学|练习|初学|入门|小白|备考|考级|N[1-5])"
                r"|(?:learn(?:ing)?|study(?:ing)?|practic(?:e|ing))\s+(?:a\s+(?:little|bit\s+of)\s+|some\s+|basic\s+)?(?:japanese|jp\b)"
                r"|(?:a\s+little|a\s+bit\s+of|broken|basic)\s+japanese"
                r"|(?:japanese|jp)\s+(?:learner|student|beginner)"
                r"|JLPT\s*N[1-5]"
                r"|일본어\s*(?:공부|학습|초보|배우는|배우고))"
            ),
            "fields": ["bio", "statusDescription"],
            "color": "#4db8ff",
            "display": "name",
            "enabled": True,
        },
        {
            "id": "example-regex",
            "name": t("default_rules.radar.twitter", lang=lang),
            "type": "regex",
            "pattern": "(?:twitter|x)\\.com/[A-Za-z0-9_]{1,20}",
            "fields": ["bio", "bioLinks"],
            "enabled": True,
        },
        {
            "id": "example-exclude",
            "name": t("default_rules.radar.exclude", lang=lang),
            "type": "exclude",
            "exclude_self": True,
            "exclude_friends": False,
            "users": [],
            "enabled": True,
        },
        {
            "id": "example-llm",
            "name": t("default_rules.radar.creator", lang=lang),
            "type": "llm",
            "prompt": t("default_rules.radar.creator_prompt", lang=lang),
            "min_bio_length": 0,
            "enabled": False,
        },
        {
            "id": "example-meaningful-bio",
            "name": t("default_rules.radar.meaningful_bio", lang=lang),
            "type": "llm",
            "prompt": t("default_rules.radar.meaningful_bio_prompt", lang=lang),
            "min_bio_length": 30,
            "color": "#5ce1e6",
            "display": "name",
            "enabled": False,
        },
        {
            "id": "example-cs",
            "name": t("default_rules.radar.cs", lang=lang),
            "type": "keyword",
            "keywords": [
                "计科", "计算机", "Computer science", "Computerscience", "CompSci",
                "机器学习", "Machine learning", "人工智能", "Artificial intelligence", "llm",
            ],
            "mode": "any",
            "fields": ["bio"],
            "color": "#8cff5c",
            "display": "name",
            "enabled": True,
        },
        {
            "id": "example-mutual",
            "name": t("default_rules.radar.mutual", lang=lang),
            "type": "mutual_friends",
            "operator": ">=",
            "count": 5,
            "limit_users": False,
            "users": [],
            "color": "#ffe14d",
            "enabled": True,
        },
        {
            "id": "example-games",
            "name": t("default_rules.radar.games", lang=lang),
            "type": "keyword",
            "keywords": [
                "a short hike", "outer wilds",
            ],
            "mode": "any",
            "fields": ["bio"],
            "color": "#ffffff",
            "display": "hits",
            "enabled": True,
        },
        {
            "id": "example-rickroll",
            "name": t("default_rules.radar.rickroll", lang=lang),
            "type": "keyword",
            "keywords": ["dQw4w9WgXcQ", "BV1GJ411x7h7", "BV1UT42167xb"],
            "mode": "any",
            "fields": ["bio", "bioLinks"],
            "color": "#ff5c5c",
            "display": "name",
            "enabled": True,
        },
        {
            "id": "example-special-lang",
            "name": t("default_rules.radar.special_lang", lang=lang),
            "type": "language",
            "languages": ["ase", "tok"],
            "mode": "any",
            "color": "#ff5cd6",
            "display": "hits",
            "enabled": True,
        },
    ]


EXAMPLE_RULES = default_example_rules("zh")

from presence_rules import (
    default_reminder_rules,
    default_status_rules,
    normalize_reminder_rules,
    normalize_status_rules,
)

DEFAULT_PROFILE_ID = "profile-default"
DEFAULT_PROFILE_NAME = "默认"


def default_profile_name(lang=None):
    return t("default_rules.profile_name", lang=lang)


def _deepcopy_json(obj):
    return json.loads(json.dumps(obj, ensure_ascii=False))


def _build_default_config(lang=None):
    return {
        "cookies": {
            "auth": "",
            "twoFactorAuth": "",
        },
        "api": {
            "requests_per_second": 8.0,
            "profile_cache_hours": 4,
        },
        "llm": {
            "api_type": "openai_chat",
            "base_url": "https://api.openai.com/v1",
            "api_key": "",
            "model": "gpt-4o-mini",
            "decision_threshold": 0.5,
            "batch_size": 10,
            "concurrency": 2,
            "timeout_seconds": 90,
            "result_cache_max": 10000,
        },
        "scan": {
            "debounce_seconds": 3.0,
        },
        "radar": {
            "enabled": True,
        },
        "rules": default_example_rules(lang=lang),
        "presence": {
            "auto_switch_enabled": False,
            "reminder_enabled": True,
            "voice_threshold": 0.05,
            "min_switch_interval": 60,
            "status_rules": default_status_rules(lang=lang),
            "reminder_rules": default_reminder_rules(lang=lang),
        },
        "ui": {
            "language": "",
            "always_on_top": True,
            "alpha": 0.9,
            "show_avatars": True,
            "overlay_max_rows": 20,
            "overlay_chip_lines": 1,
            "overlay_x": -1,
            "overlay_y": -1,
            "main_w": 820,
            "main_h": 640,
        },
        "startup": {
            "steamvr_autolaunch": False,
        },
        "usage": {
            "active_days": 0,
            "last_active_date": "",
            "star_prompt_count": 0,
            "last_prompt_day": 0,
            "star_dismissed_forever": False,
        },
        "log_dir": "",
    }


DEFAULT_CONFIG = _build_default_config("zh")


class Config:
    def __init__(self, path=None, initial_language=None):
        if path is None:
            migrate_legacy_data_dir()
            self.path = os.path.join(get_default_data_dir(), "config.json")
        else:
            self.path = path
        self.data_dir = os.path.dirname(os.path.abspath(self.path))
        self.backup_dir = os.path.join(self.data_dir, "backups")
        self._lock = threading.RLock()
        self._save_timer = None
        self._initial_language = initial_language
        self.data = {}
        self.load()

    @property
    def cache_path(self):
        return os.path.join(self.data_dir, "cache.db")

    @property
    def avatar_dir(self):
        return os.path.join(self.data_dir, "cache", "avatars")

    def load(self):
        with self._lock:
            loaded = False
            if os.path.exists(self.path):
                try:
                    with open(self.path, "r", encoding="utf-8") as f:
                        self.data = json.load(f)
                    loaded = True
                except (OSError, ValueError):
                    # 文件损坏：留档一份供检查，按丢失处理
                    try:
                        os.replace(self.path, "%s.corrupt-%d" % (self.path, int(time.time())))
                    except OSError:
                        pass
            if not loaded and self._restore_from_backup():
                try:
                    with open(self.path, "r", encoding="utf-8") as f:
                        self.data = json.load(f)
                    loaded = True
                except (OSError, ValueError):
                    self.data = {}
            if not loaded:
                self.data = {}
            if not isinstance(self.data, dict):
                self.data = {}

            saved_lang = ""
            if isinstance(self.data.get("ui"), dict):
                saved_lang = self.data["ui"].get("language", "") or ""
            forced_lang = i18n.normalize_language(self._initial_language)
            startup_lang = forced_lang or i18n.resolve_startup_language(saved_lang)
            i18n.set_language(startup_lang)

            defaults = _build_default_config(startup_lang)
            self._fill_defaults(self.data, defaults)
            self._ensure_rule_profiles(lang=startup_lang)
            if not os.path.exists(self.path):
                self.save()

    def _restore_from_backup(self):
        """config.json 丢失或损坏时，用最新的备份（backups/config-latest.json 优先）恢复。"""
        candidates = []
        latest = os.path.join(self.backup_dir, "config-latest.json")
        if os.path.exists(latest):
            candidates.append(latest)
        if os.path.isdir(self.backup_dir):
            for name in os.listdir(self.backup_dir):
                if name.startswith("config-2") and name.endswith(".json"):
                    candidates.append(os.path.join(self.backup_dir, name))
        if not candidates:
            return False
        newest = max(candidates, key=os.path.getmtime)
        try:
            shutil.copyfile(newest, self.path)
            return True
        except OSError:
            return False

    def _fill_defaults(self, target, defaults):
        for key, value in defaults.items():
            if key not in target:
                target[key] = json.loads(json.dumps(value))
            elif isinstance(value, dict) and isinstance(target[key], dict):
                self._fill_defaults(target[key], value)

    def save(self):
        with self._lock:
            self._sync_active_profile_from_live()
            try:
                os.makedirs(os.path.dirname(os.path.abspath(self.path)) or ".", exist_ok=True)
                tmp = self.path + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(self.data, f, ensure_ascii=False, indent=2)
                os.replace(tmp, self.path)
            finally:
                self._mirror_backup()

    def _mirror_backup(self):
        """保存后镜像一份到 backups/：config-latest.json 永远是最后一次保存的状态，
        另外每天留一份快照（保留 7 天），供 config.json 被误删/损坏时恢复。"""
        try:
            os.makedirs(self.backup_dir, exist_ok=True)
            shutil.copyfile(self.path, os.path.join(self.backup_dir, "config-latest.json"))
            daily = os.path.join(self.backup_dir, "config-%s.json" % time.strftime("%Y-%m-%d"))
            if not os.path.exists(daily):
                shutil.copyfile(self.path, daily)
            snaps = sorted(
                (n for n in os.listdir(self.backup_dir)
                 if n.startswith("config-2") and n.endswith(".json"))
            )
            for name in snaps[:-7]:
                os.remove(os.path.join(self.backup_dir, name))
        except OSError:
            pass

    def get(self, *keys, default=None):
        with self._lock:
            node = self.data
            for key in keys:
                if not isinstance(node, dict) or key not in node:
                    return default
                node = node[key]
            return node

    def set(self, value, *keys, defer=False):
        """写入配置；defer=True 时内存立即生效、写盘防抖合并（用于输入框逐键回调）。"""
        with self._lock:
            node = self.data
            for key in keys[:-1]:
                node = node.setdefault(key, {})
            node[keys[-1]] = value
            if defer:
                self.schedule_save()
            else:
                self.save()

    def schedule_save(self, delay=0.4):
        """合并短时间内的多次更改，延迟统一写盘；内存中的 data 始终是最新值。"""
        with self._lock:
            if self._save_timer:
                self._save_timer.cancel()
        timer = threading.Timer(delay, self.save)
        timer.daemon = True
        with self._lock:
            self._save_timer = timer
        timer.start()

    @property
    def rules(self):
        return self.get("rules", default=[])

    @property
    def auth_cookie(self):
        return (self.get("cookies", "auth", default="") or "").strip()

    @property
    def two_factor_cookie(self):
        return (self.get("cookies", "twoFactorAuth", default="") or "").strip()

    def new_rule_id(self):
        return "rule-" + uuid.uuid4().hex[:8]

    def new_profile_id(self):
        return "profile-" + uuid.uuid4().hex[:8]

    # ---- 多套规则配置文件（仅涵盖：雷达规则 / 状态切换规则 / 提醒规则） ----

    def _live_rule_bundle(self):
        rules = self.data.get("rules")
        if not isinstance(rules, list):
            rules = []
        pres = self.data.setdefault("presence", {})
        s_rules = normalize_status_rules(pres.get("status_rules"))
        r_rules = normalize_reminder_rules(pres.get("reminder_rules"))
        return {
            "rules": _deepcopy_json(rules),
            "status_rules": _deepcopy_json(s_rules),
            "reminder_rules": _deepcopy_json(r_rules),
        }

    def _apply_rule_bundle_to_live(self, bundle):
        rules = bundle.get("rules")
        if not isinstance(rules, list):
            rules = []
        self.data["rules"] = _deepcopy_json(rules)
        pres = self.data.setdefault("presence", {})
        pres["status_rules"] = normalize_status_rules(_deepcopy_json(bundle.get("status_rules")))
        pres["reminder_rules"] = normalize_reminder_rules(_deepcopy_json(bundle.get("reminder_rules")))

    def _ensure_rule_profiles(self, lang=None):
        """保证 data['rule_profiles'] 始终合法且至少含 1 套配置；老配置无缝迁移为「默认」。"""
        rp = self.data.get("rule_profiles")
        items = []
        fallback_name = default_profile_name(lang=lang)
        if isinstance(rp, dict) and isinstance(rp.get("items"), list):
            seen_ids = set()
            for raw in rp["items"]:
                if not isinstance(raw, dict):
                    continue
                pid = str(raw.get("id") or "").strip() or self.new_profile_id()
                if pid in seen_ids:
                    pid = self.new_profile_id()
                seen_ids.add(pid)
                name = str(raw.get("name") or "").strip() or fallback_name
                rules = raw.get("rules") if isinstance(raw.get("rules"), list) else []
                s_rules = normalize_status_rules(raw.get("status_rules"), lang=lang)
                r_rules = normalize_reminder_rules(raw.get("reminder_rules"), lang=lang)
                items.append({
                    "id": pid,
                    "name": name,
                    "rules": _deepcopy_json(rules),
                    "status_rules": _deepcopy_json(s_rules),
                    "reminder_rules": _deepcopy_json(r_rules),
                })

        if not items:
            bundle = self._live_rule_bundle()
            items = [{
                "id": DEFAULT_PROFILE_ID,
                "name": fallback_name,
                **bundle,
            }]
            active_id = DEFAULT_PROFILE_ID
        else:
            active_id = str((rp or {}).get("active_id") or "")
            if not any(p["id"] == active_id for p in items):
                active_id = items[0]["id"]

        self.data["rule_profiles"] = {"active_id": active_id, "items": items}
        self._sync_active_profile_from_live()

    def _sync_active_profile_from_live(self):
        """将当前生效的三类规则同步写回当前激活的配置文件条目，避免切换或保存时丢改动。"""
        rp = self.data.get("rule_profiles")
        if not isinstance(rp, dict) or not isinstance(rp.get("items"), list) or not rp["items"]:
            return
        active_id = rp.get("active_id")
        target = next((p for p in rp["items"] if p.get("id") == active_id), None)
        if target is None:
            target = rp["items"][0]
            rp["active_id"] = target["id"]
        bundle = self._live_rule_bundle()
        target["rules"] = bundle["rules"]
        target["status_rules"] = bundle["status_rules"]
        target["reminder_rules"] = bundle["reminder_rules"]

    def _unique_profile_name(self, base_name, exclude_id=None):
        base = str(base_name or "").strip() or t("profiles.default_new_name")
        rp = self.data.get("rule_profiles") or {}
        used = {
            p.get("name") for p in (rp.get("items") or [])
            if p.get("id") != exclude_id
        }
        if base not in used:
            return base
        n = 2
        while "%s (%d)" % (base, n) in used:
            n += 1
        return "%s (%d)" % (base, n)

    def list_rule_profiles(self):
        """返回 (active_id, profiles_list)，包含每套配置的最新规则副本。"""
        with self._lock:
            self._ensure_rule_profiles()
            rp = self.data["rule_profiles"]
            return rp["active_id"], _deepcopy_json(rp["items"])

    def get_active_rule_profile(self):
        with self._lock:
            self._ensure_rule_profiles()
            rp = self.data["rule_profiles"]
            active_id = rp["active_id"]
            item = next((p for p in rp["items"] if p["id"] == active_id), rp["items"][0])
            return _deepcopy_json(item)

    def get_rule_profile(self, profile_id):
        with self._lock:
            self._ensure_rule_profiles()
            for item in self.data["rule_profiles"]["items"]:
                if item["id"] == profile_id:
                    return _deepcopy_json(item)
            return None

    def create_rule_profile(self, name, template="default", activate=False):
        """新建规则配置文件。

        template:
          - 'default': 使用系统默认规则（示例雷达规则 + 默认状态/提醒规则）
          - 'blank':   空白规则（空雷达规则 + 仅含兜底的状态规则 + 空提醒规则）
          - 'current': 复制当前激活配置的三类规则
        """
        clean_name = str(name or "").strip()
        if not clean_name:
            raise ValueError(t("profiles.err.empty_name"))
        with self._lock:
            self._ensure_rule_profiles()
            if template == "blank":
                bundle = {
                    "rules": [],
                    "status_rules": [default_status_rules()[-1]],
                    "reminder_rules": [],
                }
            elif template == "current":
                bundle = self._live_rule_bundle()
            else:
                bundle = {
                    "rules": default_example_rules(),
                    "status_rules": default_status_rules(),
                    "reminder_rules": default_reminder_rules(),
                }
            item = {
                "id": self.new_profile_id(),
                "name": clean_name,
                **bundle,
            }
            self.data["rule_profiles"]["items"].append(item)
            if activate:
                self.data["rule_profiles"]["active_id"] = item["id"]
                self._apply_rule_bundle_to_live(item)
            self.save()
            return _deepcopy_json(item)

    def duplicate_rule_profile(self, profile_id, new_name=None):
        """复制指定配置文件，返回新创建的配置副本。"""
        with self._lock:
            self._ensure_rule_profiles()
            items = self.data["rule_profiles"]["items"]
            idx = next((i for i, p in enumerate(items) if p["id"] == profile_id), None)
            if idx is None:
                raise KeyError(t("profiles.err.not_found", pid=profile_id))
            src = items[idx]
            name = str(new_name or "").strip()
            if not name:
                name = self._unique_profile_name(src["name"] + t("common.copy_suffix"))
            dup = {
                "id": self.new_profile_id(),
                "name": name,
                "rules": _deepcopy_json(src.get("rules") or []),
                "status_rules": normalize_status_rules(_deepcopy_json(src.get("status_rules"))),
                "reminder_rules": normalize_reminder_rules(_deepcopy_json(src.get("reminder_rules"))),
            }
            items.insert(idx + 1, dup)
            self.save()
            return _deepcopy_json(dup)

    def rename_rule_profile(self, profile_id, new_name):
        clean_name = str(new_name or "").strip()
        if not clean_name:
            raise ValueError(t("profiles.err.empty_name"))
        with self._lock:
            self._ensure_rule_profiles()
            target = next((p for p in self.data["rule_profiles"]["items"] if p["id"] == profile_id), None)
            if target is None:
                raise KeyError(t("profiles.err.not_found", pid=profile_id))
            target["name"] = clean_name
            self.save()
            return _deepcopy_json(target)

    def delete_rule_profile(self, profile_id):
        """删除指定配置文件（至少保留 1 套）。若删除的是当前激活配置，自动切换到相邻配置。

        返回 (被删除的配置, 当前激活的配置, 是否发生了激活切换)。
        """
        with self._lock:
            self._ensure_rule_profiles()
            rp = self.data["rule_profiles"]
            items = rp["items"]
            if len(items) <= 1:
                raise ValueError(t("profiles.hint.keep_one"))
            idx = next((i for i, p in enumerate(items) if p["id"] == profile_id), None)
            if idx is None:
                raise KeyError(t("profiles.err.not_found", pid=profile_id))
            removed = items.pop(idx)
            switched = False
            if rp["active_id"] == profile_id:
                next_idx = min(idx, len(items) - 1)
                next_active = items[next_idx]
                rp["active_id"] = next_active["id"]
                self._apply_rule_bundle_to_live(next_active)
                switched = True
            self.save()
            active_now = next(p for p in items if p["id"] == rp["active_id"])
            return _deepcopy_json(removed), _deepcopy_json(active_now), switched

    def activate_rule_profile(self, profile_id):
        """激活指定配置文件：先将当前改动存回旧配置，再把目标配置的三类规则载入生效。"""
        with self._lock:
            self._ensure_rule_profiles()
            rp = self.data["rule_profiles"]
            target = next((p for p in rp["items"] if p["id"] == profile_id), None)
            if target is None:
                raise KeyError(t("profiles.err.not_found", pid=profile_id))
            if rp["active_id"] != profile_id:
                self._sync_active_profile_from_live()
                rp["active_id"] = profile_id
                self._apply_rule_bundle_to_live(target)
                self.save()
            return _deepcopy_json(target)

    def move_rule_profile(self, profile_id, delta):
        with self._lock:
            self._ensure_rule_profiles()
            items = self.data["rule_profiles"]["items"]
            idx = next((i for i, p in enumerate(items) if p["id"] == profile_id), None)
            if idx is None:
                return False
            new_idx = idx + int(delta)
            if 0 <= new_idx < len(items):
                items[idx], items[new_idx] = items[new_idx], items[idx]
                self.save()
                return True
            return False

    def export_rule_profile(self, profile_id):
        """导出单套配置文件（包含雷达规则、状态切换规则与提醒规则）。"""
        profile = self.get_rule_profile(profile_id)
        if profile is None:
            raise KeyError(t("profiles.err.not_found", pid=profile_id))
        return {
            "app": "vrc-social-assistant",
            "kind": "rule_profile",
            "version": 1,
            "name": profile["name"],
            "rules": profile["rules"],
            "status_rules": profile["status_rules"],
            "reminder_rules": profile["reminder_rules"],
        }

    def import_rule_profile(self, data, name_override=None, activate=False):
        """从 JSON 载荷导入为一套新的配置文件，返回 (新配置, 跳过的无效规则数)。"""
        if not isinstance(data, dict):
            raise ValueError(t("profiles.err.invalid_json"))
        kind = data.get("kind")
        if kind and kind != "rule_profile":
            raise ValueError(t("profiles.err.invalid_kind", kind=kind))
        if not any(k in data for k in ("rules", "status_rules", "reminder_rules")):
            raise ValueError(t("profiles.err.no_rules"))

        from rules import load_rules_payload
        from presence_rules import load_presence_rules_payload

        skipped = 0
        raw_radar = data.get("rules")
        radar_dicts = []
        if isinstance(raw_radar, list):
            builtin_entries = []
            for entry in raw_radar:
                if isinstance(entry, dict) and entry.get("plugin_id") and entry.get("type") and entry.get("name"):
                    p_copy = _deepcopy_json(entry)
                    if not p_copy.get("id"):
                        p_copy["id"] = self.new_rule_id()
                    radar_dicts.append(p_copy)
                else:
                    builtin_entries.append(entry)
            parsed_radar, bad_radar = load_rules_payload(builtin_entries)
            radar_dicts = [r.to_dict() for r in parsed_radar] + radar_dicts
            skipped += bad_radar

        s_rules, r_rules, bad_pres = load_presence_rules_payload({
            "status_rules": data.get("status_rules") or [],
            "reminder_rules": data.get("reminder_rules") or [],
        })
        skipped += bad_pres
        # 确保状态切换规则至少包含兜底规则
        s_rules = normalize_status_rules(s_rules) if s_rules else [default_status_rules()[-1]]
        r_rules = normalize_reminder_rules(r_rules)

        with self._lock:
            self._ensure_rule_profiles()
            raw_name = str(name_override or data.get("name") or t("profiles.imported_default_name")).strip()
            name = self._unique_profile_name(raw_name)
            item = {
                "id": self.new_profile_id(),
                "name": name,
                "rules": radar_dicts,
                "status_rules": s_rules,
                "reminder_rules": r_rules,
            }
            self.data["rule_profiles"]["items"].append(item)
            if activate:
                self._sync_active_profile_from_live()
                self.data["rule_profiles"]["active_id"] = item["id"]
                self._apply_rule_bundle_to_live(item)
            self.save()
            return _deepcopy_json(item), skipped
