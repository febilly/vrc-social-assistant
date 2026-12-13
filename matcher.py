"""扫描流水线：日志事件 -> 限流拉取资料 -> 本地规则 + LLM 规则 -> 输出匹配结果。

线程模型：
  LogTailer 线程 -> handle_log_event()（只更新玩家表、安排扫描）
  扫描工作线程 -> run_scan()（拉资料、跑规则、emit 结果）
  头像线程池   -> 下载匹配用户的头像缩略图
结果通过 emit(event dict) 发给各 sink（UI 队列 / 控制台）。
"""
import hashlib
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import requests

import i18n
from i18n import t
import rules as rules_mod
from languages import extract_profile_languages
from rules import (
    Rule, KEYWORD, REGEX, LLM, EXCLUDE, MUTUAL, LANGUAGE, compare_count, format_rule_display_name
)
from plugin_manager import PluginManager, PluginUserInfo
from presence_rules import classify_instance_privacy
from llm_matcher import LLMMatcher, LLMNotConfigured
from vrchat_api import VRChatAPIError

FRIENDS_TTL = 900       # 好友列表刷新间隔（秒）
MUTUAL_TTL = 86400      # 共同好友数缓存时长（秒）
_FETCH_KIND_ORDER = {
    "profile": 0,
    "mutual_count": 1,
    "mutual_friends": 2,
}


def _parse_log_timestamp(ts_str):
    """解析 VRChat 日志时间戳 'YYYY.MM.DD HH:MM:SS' -> Unix 秒，无法解析时回退当前时间。"""
    if isinstance(ts_str, (int, float)):
        return float(ts_str)
    if isinstance(ts_str, str) and ts_str:
        try:
            return time.mktime(time.strptime(ts_str.strip(), "%Y.%m.%d %H:%M:%S"))
        except ValueError:
            pass
    return time.time()


def parse_mutual_count(data):
    """从 /users/{id}/mutuals 响应中解析共同好友数量（隐藏的好友也计入）。

    实测响应形如 {"friends": N, "groups": M}；其余键名作为兼容兜底。
    """
    if not isinstance(data, dict):
        return None
    for key in ("friends", "friendCount", "friendsCount", "mutualFriendCount",
                "mutualFriends"):
        value = data.get(key)
        if isinstance(value, bool):
            continue
        if isinstance(value, int):
            return value
        if isinstance(value, list):
            return len(value)
    return None

PROFILE_FIELDS = (
    "displayName", "bio", "bioLinks", "pronouns", "tags", "trustTags", "languages",
    "status", "statusDescription", "date_joined", "last_platform",
    "iconUrl", "profilePicOverride", "userIcon",
    "currentAvatarThumbnailImageUrl", "currentAvatarImageUrl",
)
_AVATAR_FALLBACK = (
    "iconUrl", "profilePicOverride", "userIcon",
    "currentAvatarThumbnailImageUrl", "currentAvatarImageUrl",
)


def slim_profile(full):
    """从 API 原始响应提取匹配与展示所需的字段。

    头像按 fallback 链取（/profile 与 /users 现在只返回 iconUrl，旧字段保留兜底）；
    tags 缺失时用 trustTags（/profile 返回的信任等级）代替；
    languages 同时兼容 /profile 的 languages 字段与 /users 的 language_* 标签。
    """
    profile = {
        "displayName": full.get("displayName", ""),
        "bio": full.get("bio", ""),
        "bioLinks": full.get("bioLinks") or [],
        "avatar": "",
        "pronouns": full.get("pronouns", ""),
        "status": full.get("status", ""),
        "statusDescription": full.get("statusDescription", ""),
        "date_joined": full.get("date_joined", ""),
        "languages": extract_profile_languages(full),
    }
    tags = full.get("tags") or full.get("trustTags")
    if tags:
        profile["tags"] = tags
    for key in _AVATAR_FALLBACK:
        if full.get(key):
            profile["avatar"] = full[key]
            break
    return profile


def _refresh_hit_display(hit, rule):
    """规则改名/改色/改显示方式后，同步已有命中条目的展示字段（不重新匹配）。"""
    hit["color"] = rule.color
    if hit.get("type") == MUTUAL:
        return  # 共同好友的 name 是按 {count} 模板渲染过的，由共同好友流程自己刷新
    hit["name"] = rule.name
    if rule.type == LLM:
        hit["label"] = rules_mod.chip_label(rule, reason=hit.get("reason", ""))
    elif rule.type in (KEYWORD, REGEX, LANGUAGE):
        hit["label"] = rules_mod.chip_label(rule, hits=hit.get("hits") or [])


class Matcher:
    def __init__(self, config, cache, api=None, log_dir="", time_fn=None):
        self.config = config
        self.cache = cache
        self.api = api
        self._time_fn = time_fn or time.monotonic
        self.llm = LLMMatcher(config, cache)
        self.sinks = []
        self.debounce = float(config.get("scan", "debounce_seconds", default=3.0) or 3.0)
        self.profile_cache_hours = float(config.get("api", "profile_cache_hours", default=4) or 4)
        self.radar_enabled = bool(config.get("radar", "enabled", default=True))

        self._players = {}          # key -> {"name", "user_id"}
        self._profiles = {}         # user_id -> slim profile
        self._matches = {}          # user_id -> {"user_id","name","rules":[...]}
        self._failed_uids = set()   # 最近一次扫描里获取失败的玩家
        self._scanning = False
        self._fetching_uid = None
        self._fetching_uids = set()
        self._fetching_counts = {}
        self.last_scan_time = 0.0
        self._local_uid = ""
        self._local_name = ""
        self.location = ""
        self.world_name = ""
        self.room_entered_at = None
        self._visit_key = ""
        self._visit_privacy = None  # "public" | "private" | None
        self._visit_seq = 0
        self._visit_recorded = set()
        self._cookie_error = False
        self._llm_warned = False
        self._last_status_spec = None
        self._last_status_text = ""
        self._last_status_level = "info"

        # 排除/共同好友相关状态
        self._friends = {}          # Cookie 账号好友：uid -> 名字
        self._friends_at = 0.0
        self._friends_loading = False
        self._me_uid = ""           # Cookie 账号的用户 id（共同好友数以它为基准）

        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._wakeup = threading.Event()
        self._timer = None
        self._scan_thread = None
        self._avatar_pool = None
        self._scan_pool = None
        self.avatar_dir = getattr(
            config, "avatar_dir", os.path.join(os.path.dirname(os.path.abspath(config.path)), "cache", "avatars")
        )
        self.plugin_manager = PluginManager(config, cache=cache, api=api, matcher=self)

    # ---- sink ----

    def emit(self, event):
        for sink in list(self.sinks):
            try:
                sink(event)
            except Exception:
                pass

    def _status(self, text, level="info", text_spec=None):
        with self._lock:
            if text_spec is not None:
                text = i18n.render_spec(text_spec)
            if text is not None or text_spec is not None:
                self._last_status_spec = text_spec
                self._last_status_text = text or ""
                self._last_status_level = level
            self.emit({
                "type": "status", "text": text, "text_spec": text_spec, "level": level,
                "players": len(self._players),
                "instance": self.world_name or self.location,
            })

    def _status_i18n(self, key, level="info", **kwargs):
        self._status(None, level=level, text_spec=i18n.spec(key, **kwargs))

    def refresh_language(self):
        """切换界面语言后，按新语言重新渲染当前状态文案与命中理由（不改写用户或内置规则名称）。"""
        with self._lock:
            enabled_rules_map = {r.id: r for r in self._enabled_rules()}
            for entry in self._matches.values():
                for hit in entry.get("rules", []):
                    if i18n.is_spec(hit.get("reason_spec")):
                        hit["reason"] = i18n.render_spec(hit["reason_spec"])
                    elif isinstance(hit.get("reason_i18n"), dict):
                        hit["reason"] = i18n.resolve_i18n_map(hit["reason_i18n"], fallback=hit.get("reason") or "")
                    elif hit.get("type") in (KEYWORD, REGEX, LANGUAGE) and hit.get("raw_hits"):
                        hit["reason"] = i18n.list_sep().join(hit["raw_hits"])
                    rid = hit.get("id")
                    if rid in enabled_rules_map:
                        _refresh_hit_display(hit, enabled_rules_map[rid])
            last_spec = self._last_status_spec
            last_level = self._last_status_level
        if last_spec is not None:
            self._status(None, level=last_level, text_spec=last_spec)
        self._emit_matches()

    def get_encounter(self, uid):
        """查询某位玩家的相遇次数统计：{"total", "public", "private", "last_seen_at"}。"""
        if uid and self.cache is not None and hasattr(self.cache, "get_encounter"):
            return self.cache.get_encounter(uid)
        return {"total": 0, "public": 0, "private": 0, "last_seen_at": 0.0}

    def _emit_matches(self):
        with self._lock:
            raw_matches = [dict(m, rules=list(m["rules"])) for m in self._matches.values()]
            players_count = len(self._players)
        if raw_matches and self.cache is not None and hasattr(self.cache, "get_encounters"):
            enc_map = self.cache.get_encounters([m.get("user_id") for m in raw_matches])
            for m in raw_matches:
                uid = m.get("user_id")
                m["encounters"] = enc_map.get(uid) or {
                    "total": 0, "public": 0, "private": 0, "last_seen_at": 0.0,
                }
        self.emit({
            "type": "matches",
            "matches": raw_matches,
            "players": players_count,
        })

    # ---- 生命周期 ----

    def _get_scan_pool(self):
        with self._lock:
            if self._scan_pool is None or getattr(self._scan_pool, "_shutdown", False):
                self._scan_pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="ScanWorker")
            return self._scan_pool

    def start(self):
        self._scan_thread = threading.Thread(target=self._scan_loop, daemon=True, name="Scanner")
        self._scan_thread.start()
        self._avatar_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="Avatar")
        self._scan_pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="ScanWorker")
        self._status_i18n("matcher.monitoring")

    def stop(self):
        self._stop.set()
        self._wakeup.set()
        if hasattr(self, "_avatar_pool") and self._avatar_pool:
            self._avatar_pool.shutdown(wait=False)
        if hasattr(self, "_scan_pool") and self._scan_pool:
            self._scan_pool.shutdown(wait=False)

    def reload_settings(self):
        self.debounce = float(self.config.get("scan", "debounce_seconds", default=3.0) or 3.0)
        self.profile_cache_hours = float(self.config.get("api", "profile_cache_hours", default=4) or 4)
        self._llm_warned = False
        new_radar = bool(self.config.get("radar", "enabled", default=True))
        was_radar = self.radar_enabled
        self.radar_enabled = new_radar
        if hasattr(self, "plugin_manager"):
            self.plugin_manager.reload()
        if not new_radar:
            with self._lock:
                if self._matches:
                    self._matches.clear()
                    self._emit_matches()
            self._status_i18n("matcher.radar_off")
        elif not was_radar and new_radar:
            self.rescan(immediate=True)
        self._ensure_friends()

    def set_api(self, api):
        """替换 API 客户端（设置里换了 Cookie 后调用）：好友/身份缓存一并失效。"""
        self.api = api
        self._me_uid = ""
        self._friends = {}
        self._friends_at = 0.0
        if hasattr(self, "plugin_manager"):
            self.plugin_manager.api = api

    # ---- 日志事件入口 ----

    def handle_log_event(self, ev):
        kind = ev.get("kind")
        if kind == "world":
            with self._lock:
                self.location = ev.get("location", "")
                if ev.get("world_id"):
                    self.location = self.location or ev["world_id"]
                self.room_entered_at = self._time_fn()
                self._visit_seq += 1
                ev_time = (ev.get("time") or "").strip() if isinstance(ev.get("time"), str) else ""
                self._visit_privacy = classify_instance_privacy(self.location)
                if self.location and self._visit_privacy in ("public", "private"):
                    if ev_time:
                        self._visit_key = "%s@%s" % (self.location, ev_time)
                    else:
                        self._visit_key = "%s#seq:%d" % (self.location, self._visit_seq)
                else:
                    self._visit_key = ""
                self._visit_recorded.clear()
                self._players.clear()
                self._matches.clear()
                self._profiles.clear()
                # 不清 world_name：新版日志里 Entering Room（世界名）排在 Joining 之前，
                # 清掉会丢失刚拿到的世界名；旧世界名已在 left_room 时清掉。
            self._status_i18n("matcher.entering_instance")
            self._emit_matches()
            self._schedule_scan()
        elif kind == "left_room":
            # 离开房间后到 Joining 之间不在任何房间：清空位置与计时，
            # 避免旧房间的「在房间时长」+ 人数归零误触发「这里只有你」之类的提醒。
            with self._lock:
                self.location = ""
                self.world_name = ""
                self.room_entered_at = None
                self._visit_key = ""
                self._visit_privacy = None
                self._visit_recorded.clear()
                self._players.clear()
                self._matches.clear()
                self._profiles.clear()
            self._status_i18n("matcher.switching_instance")
            self._emit_matches()
        elif kind == "world_name":
            with self._lock:
                self.world_name = ev.get("name", "")
            self._status(None)  # 刷新实例名显示
        elif kind == "join":
            uid = ev.get("user_id", "")
            name = ev.get("name", "")
            key = uid or ("name:" + name)
            record_args = None
            with self._lock:
                self._players[key] = {"name": name, "user_id": uid}
                if not self._local_uid and self._local_name and name and name == self._local_name and uid:
                    self._local_uid = uid
                is_self = bool(
                    (uid and uid == self._local_uid)
                    or (not self._local_uid and self._local_name and name and name == self._local_name)
                )
                if (
                    uid
                    and not is_self
                    and self._visit_key
                    and self._visit_privacy in ("public", "private")
                    and uid not in self._visit_recorded
                ):
                    self._visit_recorded.add(uid)
                    record_args = (
                        uid,
                        self._visit_key,
                        self._visit_privacy == "public",
                        _parse_log_timestamp(ev.get("time")),
                    )
            if record_args is not None and self.cache is not None and hasattr(self.cache, "record_encounter"):
                self.cache.record_encounter(*record_args)
            self._schedule_scan()
        elif kind == "leave":
            key = ev.get("user_id") or ("name:" + ev.get("name", ""))
            with self._lock:
                self._players.pop(key, None)
                uid = ev.get("user_id")
                if uid and uid in self._matches:
                    del self._matches[uid]
            self._emit_matches()
            self._status(None)
        elif kind == "local":
            removed_match = False
            with self._lock:
                if ev.get("user_id"):
                    self._local_uid = ev["user_id"]
                if ev.get("name"):
                    self._local_name = ev["name"]
                # 日志里只有名字没有 uid 时（如 Initialized PlayerAPI "xxx" is local），
                # 从房间玩家表按名字反查补全 _local_uid，确保始终能准确排除本机玩家
                if not self._local_uid and self._local_name:
                    for p in self._players.values():
                        if p.get("name") == self._local_name and p.get("user_id"):
                            self._local_uid = p["user_id"]
                            break
                if self._local_uid and self._matches.pop(self._local_uid, None) is not None:
                    removed_match = True
                if self._local_name and self._matches.pop("name:" + self._local_name, None) is not None:
                    removed_match = True
            if removed_match:
                self._emit_matches()

    def _schedule_scan(self):
        with self._lock:
            if self._timer:
                self._timer.cancel()
            self._timer = threading.Timer(self.debounce, self._wakeup.set)
            self._timer.daemon = True
            self._timer.start()

    def rescan(self, immediate=True):
        """重新对当前实例内的玩家运行匹配流水线（规则修改或配置更新后调用）。"""
        with self._lock:
            if self._timer:
                self._timer.cancel()
                self._timer = None
            if self._scan_thread and self._scan_thread.is_alive():
                self._wakeup.set()
            else:
                self.run_scan()

    # ---- 扫描 ----

    def _scan_loop(self):
        while not self._stop.is_set():
            self._wakeup.wait()
            self._wakeup.clear()
            if self._stop.is_set():
                return
            try:
                self.run_scan()
            except Exception as exc:
                self._status_i18n("matcher.scan_error", level="error", err=getattr(exc, "i18n_spec", None) or str(exc))

    def run_scan(self):
        if not self.radar_enabled:
            self._ensure_friends()
            with self._lock:
                if self._matches:
                    self._matches.clear()
                    self._emit_matches()
            return
        with self._lock:
            snapshot = list(self._players.values())
        if not snapshot:
            with self._lock:
                if self._matches:
                    self._matches.clear()
                    self._emit_matches()
            return

        has_api = self.api is not None and self.api.configured
        if not has_api and not self._profiles:
            self._cookie_error = True
            self._status_i18n("matcher.no_cookie", level="warn")
            return

        self._cookie_error = False
        self._status_i18n("matcher.fetching_n", count=len(snapshot))
        self._scanning = True
        try:
            self._ensure_friends()
            excluded = self._compute_excluded()
            active_uids = {p.get("user_id") for p in snapshot if p.get("user_id")}
            enabled_rules_map = {r.id: r for r in self._enabled_rules()}
            with self._lock:
                for uid in list(self._matches.keys()):
                    if uid not in active_uids or uid in excluded:
                        del self._matches[uid]
                    else:
                        entry = self._matches[uid]
                        new_rules = []
                        for r in entry.get("rules", []):
                            rid = r.get("id")
                            if r.get("type") == "plugin":
                                new_rules.append(r)
                            elif rid in enabled_rules_map:
                                _refresh_hit_display(r, enabled_rules_map[rid])
                                new_rules.append(r)
                        if new_rules:
                            entry["rules"] = new_rules
                        else:
                            del self._matches[uid]
            self._refresh_exclude_names(snapshot)

            # ---- 阶段 1：优先利用已有信息（内存缓存/本地SQLite缓存/已知昵称）立即进行初筛匹配并推送，
            #             同时收集本轮真正需要通过 API 拉取的任务（未过期的跳过，缺失优先，过期按老到新） ----
            mutual_rules = self._enabled_rules(MUTUAL)
            need_languages = bool(self._enabled_rules(LANGUAGE))
            me = self._get_me_uid() if mutual_rules else ""
            need_mutual_count = bool(me and any(not getattr(r, "limit_users", False) for r in mutual_rules))
            need_mutual_friends = bool(me and any(getattr(r, "limit_users", False) for r in mutual_rules))

            valid_targets = [p for p in snapshot if p.get("user_id") and p["user_id"] not in excluded]
            skipped = len(snapshot) - len(valid_targets)

            now = time.time()
            profile_ttl = self.profile_cache_hours * 3600
            fetch_tasks = []  # (priority_key, kind, player)

            for idx, player in enumerate(valid_targets):
                uid = player["user_id"]
                fresh_profile = None
                stale_profile = None
                stale_fetched_at = 0.0

                with self._lock:
                    mem = self._profiles.get(uid)
                if mem is not None:
                    mem_ts = mem.get("_fetched_at")
                    missing_langs = need_languages and has_api and ("languages" not in mem)
                    if (mem_ts is None or (now - mem_ts < profile_ttl)) and not missing_langs:
                        fresh_profile = mem
                    else:
                        # 内存里的资料已超过有效期（或旧缓存缺少 languages 字段）：移出 _profiles，待阶段 2 刷新
                        with self._lock:
                            if self._profiles.get(uid) is mem:
                                self._profiles.pop(uid, None)
                        stale_profile = mem
                        stale_fetched_at = mem_ts or 0.0

                if fresh_profile is None:
                    cached_data, fetched_at = self.cache.get_profile(uid)
                    if cached_data:
                        cached_copy = dict(cached_data)
                        cached_copy["_fetched_at"] = fetched_at
                        missing_langs = need_languages and has_api and ("languages" not in cached_data)
                        if now - fetched_at < profile_ttl and not missing_langs:
                            fresh_profile = cached_copy
                            with self._lock:
                                self._profiles[uid] = fresh_profile
                        else:
                            stale_profile = cached_copy
                            stale_fetched_at = fetched_at

                if fresh_profile is not None:
                    self._apply_local_rules(uid, fresh_profile)
                    self._apply_plugin_rules(uid, fresh_profile)
                elif stale_profile is not None:
                    # 过期资料保留在 DB 中：先用旧资料做初筛展示，同时按 fetched_at 由老到新排入刷新队列
                    self._apply_local_rules(uid, stale_profile)
                    self._apply_plugin_rules(uid, stale_profile)
                    fetch_tasks.append((
                        (1, stale_fetched_at, _FETCH_KIND_ORDER["profile"], idx),
                        "profile",
                        player,
                    ))
                else:
                    # 缺失资料：先用已知昵称初筛，同时以最高优先级（tier=0）排入获取队列
                    if player.get("name"):
                        temp_profile = {"displayName": player["name"], "bio": "", "bioLinks": [], "languages": []}
                        self._apply_local_rules(uid, temp_profile)
                        self._apply_plugin_rules(uid, temp_profile)
                    fetch_tasks.append((
                        (0, 0.0, _FETCH_KIND_ORDER["profile"], idx),
                        "profile",
                        player,
                    ))

                if mutual_rules and me:
                    self._apply_mutual_rules_for_player(
                        player, excluded, mutual_rules, me, cached_only=True, allow_stale=True
                    )
                    if need_mutual_count:
                        cnt, cnt_ts = self.cache.get_mutual_count(me, uid)
                        if cnt is None:
                            fetch_tasks.append((
                                (0, 0.0, _FETCH_KIND_ORDER["mutual_count"], idx),
                                "mutual_count",
                                player,
                            ))
                        elif now - cnt_ts >= MUTUAL_TTL:
                            fetch_tasks.append((
                                (1, cnt_ts, _FETCH_KIND_ORDER["mutual_count"], idx),
                                "mutual_count",
                                player,
                            ))
                    if need_mutual_friends:
                        flist, flist_ts = self.cache.get_mutual_friends(me, uid)
                        if flist is None:
                            fetch_tasks.append((
                                (0, 0.0, _FETCH_KIND_ORDER["mutual_friends"], idx),
                                "mutual_friends",
                                player,
                            ))
                        elif now - flist_ts >= MUTUAL_TTL:
                            fetch_tasks.append((
                                (1, flist_ts, _FETCH_KIND_ORDER["mutual_friends"], idx),
                                "mutual_friends",
                                player,
                            ))

            # 初筛完成后立刻通知悬浮窗刷新（零等待，缓存数据毫秒级展示）
            self._emit_matches()
            self._request_avatars()

            # ---- 阶段 2：按优先级顺序拉取缺失/过期信息（先缺失，再按老到新；未过期的不重复拉取） ----
            fetch_tasks.sort(key=lambda item: item[0])
            total_tasks = len(fetch_tasks)

            fetched, failed = 0, 0
            with self._lock:
                self._failed_uids = set()

            if fetch_tasks:
                auth_failed = threading.Event()
                progress_lock = threading.Lock()

                def _on_task_finished(succ):
                    nonlocal fetched, failed
                    with progress_lock:
                        if succ:
                            fetched += 1
                        else:
                            failed += 1
                        total_done = fetched + failed
                    if total_done % 5 == 0 or total_done == total_tasks:
                        self._status_i18n("matcher.fetching_progress", done=total_done, total=total_tasks)
                    # 每完成一项即实时推送更新到界面
                    self._emit_matches()
                    self._request_avatars()

                def _run_one_task(kind, player, pre_throttled=False, started_event=None):
                    uid = player["user_id"]
                    if self._stop.is_set() or auth_failed.is_set():
                        if started_event is not None:
                            started_event.set()
                        return uid, kind, False
                    with self._lock:
                        self._fetching_counts[uid] = self._fetching_counts.get(uid, 0) + 1
                        self._fetching_uids.add(uid)
                    success = False
                    api_local = getattr(self.api, "_local", None) if pre_throttled else None
                    try:
                        if api_local is not None:
                            api_local.skip_next_throttle = True
                            if started_event is not None:
                                api_local.on_dispatch = started_event.set
                        if kind == "profile":
                            profile = self._get_profile(uid, require_languages=need_languages)
                            if self._stop.is_set():
                                return uid, kind, False
                            if profile is None:
                                with self._lock:
                                    self._failed_uids.add(uid)
                            else:
                                with self._lock:
                                    self._profiles[uid] = profile
                                self._apply_local_rules(uid, profile)
                                self._apply_plugin_rules(uid, profile)
                                success = True
                        elif kind == "mutual_count":
                            count = self._get_mutual_count(me, uid)
                            if self._stop.is_set():
                                return uid, kind, False
                            if count is not None:
                                self._apply_mutual_rules_for_player(
                                    player, excluded, mutual_rules, me,
                                    cached_only=True, allow_stale=True,
                                )
                                success = True
                        elif kind == "mutual_friends":
                            friends = self._get_mutual_friends_list(me, uid)
                            if self._stop.is_set():
                                return uid, kind, False
                            if friends is not None:
                                self._apply_mutual_rules_for_player(
                                    player, excluded, mutual_rules, me,
                                    cached_only=True, allow_stale=True,
                                )
                                success = True
                        return uid, kind, success
                    except VRChatAPIError as exc:
                        if exc.status == 401:
                            auth_failed.set()
                        return uid, kind, False
                    finally:
                        if api_local is not None:
                            api_local.skip_next_throttle = False
                            api_local.on_dispatch = None
                        if started_event is not None:
                            started_event.set()
                        with self._lock:
                            cnt = self._fetching_counts.get(uid, 1) - 1
                            if cnt <= 0:
                                self._fetching_counts.pop(uid, None)
                                self._fetching_uids.discard(uid)
                            else:
                                self._fetching_counts[uid] = cnt

                if has_api and callable(getattr(self.api, "wait_for_slot", None)):
                    # 真实 VRChatAPI：主扫描线程按严格优先级预占限流令牌，工作线程池并发执行网络 I/O
                    pool = self._get_scan_pool()
                    in_flight = threading.Semaphore(8)
                    futures = []

                    def _pooled_worker(kind, player, started_event):
                        try:
                            _uid, _kind, succ = _run_one_task(
                                kind, player, pre_throttled=True, started_event=started_event
                            )
                            if not self._stop.is_set():
                                _on_task_finished(succ)
                            return succ
                        except Exception:
                            if not self._stop.is_set():
                                _on_task_finished(False)
                            return False
                        finally:
                            in_flight.release()

                    for _prio, kind, player in fetch_tasks:
                        if self._stop.is_set() or auth_failed.is_set():
                            break
                        in_flight.acquire()
                        if self._stop.is_set() or auth_failed.is_set():
                            in_flight.release()
                            break
                        if not self.api.wait_for_slot(stop_event=self._stop):
                            in_flight.release()
                            break
                        if self._stop.is_set() or auth_failed.is_set():
                            in_flight.release()
                            break
                        started_event = threading.Event()
                        fut = pool.submit(_pooled_worker, kind, player, started_event)
                        futures.append(fut)
                        started_event.wait(timeout=0.5)

                    for fut in futures:
                        if self._stop.is_set():
                            break
                        try:
                            fut.result()
                        except Exception:
                            pass
                else:
                    # 演示/模拟 API（无限流槽）：按优先级顺序逐项执行，确保调用顺序严格确定
                    for _prio, kind, player in fetch_tasks:
                        if self._stop.is_set() or auth_failed.is_set():
                            break
                        try:
                            _uid, _kind, succ = _run_one_task(kind, player, pre_throttled=False)
                        except Exception:
                            succ = False
                        if not self._stop.is_set():
                            _on_task_finished(succ)

            # ---- 阶段 3：LLM 大模型规则批量计算 ----
            self._run_llm_rules()
            with self._lock:
                count = len(self._matches)
            level = "warn" if failed else "info"
            excluded_spec = i18n.spec("matcher.excluded_part", count=skipped) if skipped else ""
            self._status_i18n(
                "matcher.scan_done",
                level=level,
                total=len(snapshot),
                excluded=excluded_spec,
                matched=count,
            )
            self._emit_matches()
            self._request_avatars()
        finally:
            self._scanning = False
            self._fetching_uid = None
            with self._lock:
                self._fetching_uids.clear()
                self._fetching_counts.clear()
            self.last_scan_time = time.time()

    def _get_profile(self, uid, require_languages=False):
        now = time.time()
        ttl = self.profile_cache_hours * 3600
        has_api = bool(self.api and self.api.configured)
        with self._lock:
            mem = self._profiles.get(uid)
        if mem is not None:
            mem_ts = mem.get("_fetched_at")
            if (mem_ts is None or now - mem_ts < ttl) and not (require_languages and has_api and "languages" not in mem):
                return mem
        cached, fetched_at = self.cache.get_profile(uid)
        if cached and now - fetched_at < ttl and not (require_languages and has_api and "languages" not in cached):
            cached_copy = dict(cached)
            cached_copy["_fetched_at"] = fetched_at
            return cached_copy  # 简介缓存按时间过期（默认 4 小时），期内直接复用
        if not has_api:
            if cached:
                cached_copy = dict(cached)
                cached_copy["_fetched_at"] = fetched_at
                return cached_copy
            return None
        try:
            full = self.api.get_profile(uid)
        except VRChatAPIError as exc:
            if exc.status == 401:
                self._status_i18n("matcher.cookie_expired", level="error")
                raise
            self._status_i18n("matcher.fetch_failed", level="warn", uid=uid, err=getattr(exc, "i18n_spec", None) or str(exc))
            if cached:
                cached_copy = dict(cached)
                cached_copy["_fetched_at"] = fetched_at
                return cached_copy  # API 失败时退回过期缓存也比没有强
            return None
        profile = slim_profile(full)
        profile["_fetched_at"] = time.time()
        self.cache.put_profile(uid, profile)
        return profile

    def _apply_local_rules(self, uid, profile):
        """跑所有本地规则并更新该用户的匹配结果。"""
        enabled_rules = self._enabled_rules()
        enabled_rules_map = {r.id: r for r in enabled_rules}
        hit_rules = []
        for rule in enabled_rules:
            if rule.type not in (KEYWORD, REGEX, LANGUAGE):
                continue
            hits = rules_mod.match_local(rule, profile)
            if hits:
                shown = rules_mod.display_hits(rule, profile)
                raw_hits = list(hits[:5])
                hit_rules.append({
                    "id": rule.id, "name": rule.name, "type": rule.type,
                    "reason": i18n.list_sep().join(raw_hits), "color": rule.color,
                    "raw_hits": raw_hits,
                    "hits": shown,
                    "label": rules_mod.chip_label(rule, hits=shown),
                    "action": {"type": "detail"},
                })
        with self._lock:
            entry = self._matches.get(uid) or self._new_entry(uid, profile)
            if profile and (not entry.get("profile", {}).get("avatar") or profile.get("avatar")):
                entry["profile"] = profile
            if profile.get("displayName"):
                entry["name"] = profile["displayName"]
            old_rules = list(entry.get("rules", []))
            preserved = []
            for r in old_rules:
                if r.get("type") not in (KEYWORD, REGEX, LANGUAGE):
                    rid = r.get("id")
                    if r.get("type") == "plugin" or r.get("plugin_id") or rid in enabled_rules_map:
                        if rid in enabled_rules_map:
                            _refresh_hit_display(r, enabled_rules_map[rid])
                        preserved.append(r)
            self._update_entry(uid, entry, hit_rules + preserved)

    def _apply_plugin_rules(self, uid, profile):
        """跑用户添加并启用的插件规则并更新该用户的匹配结果。"""
        if not hasattr(self, "plugin_manager"):
            return
        uinfo = PluginUserInfo.from_profile(uid, profile, context=self.plugin_manager)
        plugin_hits = self.plugin_manager.match_external_plugins(uinfo, enabled_rules=self._enabled_rules())
        with self._lock:
            entry = self._matches.get(uid) or self._new_entry(uid, profile)
            if profile and (not entry.get("profile", {}).get("avatar") or profile.get("avatar")):
                entry["profile"] = profile
            if profile.get("displayName"):
                entry["name"] = profile["displayName"]
            other_rules = [r for r in entry.get("rules", []) if r.get("type") in (KEYWORD, REGEX, LANGUAGE, MUTUAL, LLM, EXCLUDE)]
            self._update_entry(uid, entry, other_rules + plugin_hits)

    def _apply_llm_rule_results(self, rule, results, profiles):
        for uid, res in results.items():
            profile = profiles.get(uid)
            with self._lock:
                entry = self._matches.get(uid) or self._new_entry(uid, profile or {})
            hit_rules = [r for r in entry["rules"] if r["id"] != rule.id]
            if res.get("match"):
                reason = res.get("reason", "")
                hit_rules.append({
                    "id": rule.id, "name": rule.name, "type": LLM,
                    "reason": reason, "color": rule.color,
                    "label": rules_mod.chip_label(rule, reason=reason),
                    "action": {"type": "detail"},
                })
            self._update_entry(uid, entry, hit_rules)
        self._emit_matches()

    def _run_llm_rules(self):
        llm_rules = self._enabled_rules(LLM)
        if not llm_rules:
            return
        with self._lock:
            profiles = dict(self._profiles)
        users = []
        for uid, profile in profiles.items():
            if profile.get("bio") or profile.get("bioLinks"):
                users.append({
                    "user_id": uid,
                    "displayName": profile.get("displayName", ""),
                    "bio": profile.get("bio", ""),
                    "bioLinks": profile.get("bioLinks") or [],
                    "pronouns": profile.get("pronouns", ""),
                    "tags": profile.get("tags") or [],
                })
        if not users:
            return

        # 决策模型支持单次请求并行评估多条规则，多条 AI 规则开启时按用户合并请求以省 token 与延迟
        if getattr(self.llm, "is_decision_api", False) and len(llm_rules) > 1 and hasattr(self.llm, "match_rules"):
            rule_count = len(llm_rules)
            self._status_i18n("matcher.llm_decision_running", count=rule_count)
            try:
                all_results = self.llm.match_rules(
                    llm_rules, users,
                    progress=lambda done, total: self._status_i18n(
                        "matcher.llm_decision_progress", count=rule_count, done=done, total=total),
                )
            except LLMNotConfigured:
                if not self._llm_warned:
                    self._llm_warned = True
                    self._status_i18n("matcher.llm_no_key", level="warn")
                return
            except Exception as exc:
                self._status_i18n(
                    "matcher.llm_failed", level="warn",
                    name=i18n.list_sep().join(r.name for r in llm_rules),
                    err=getattr(exc, "i18n_spec", None) or str(exc),
                )
                return
            for rule in llm_rules:
                self._apply_llm_rule_results(rule, all_results.get(rule.id, {}), profiles)
            return

        for rule in llm_rules:
            self._status_i18n("matcher.llm_running", name=rule.name)
            try:
                results = self.llm.match_rule(
                    rule, users,
                    progress=lambda done, total, _r=rule: self._status_i18n(
                        "matcher.llm_progress", name=_r.name, done=done, total=total),
                )
            except LLMNotConfigured:
                if not self._llm_warned:
                    self._llm_warned = True
                    self._status_i18n("matcher.llm_no_key", level="warn")
                return
            except Exception as exc:
                self._status_i18n("matcher.llm_failed", level="warn", name=rule.name, err=getattr(exc, "i18n_spec", None) or str(exc))
                continue

            self._apply_llm_rule_results(rule, results, profiles)

    # ---- 排除规则 ----

    def _compute_excluded(self):
        """所有启用中的排除规则命中的 uid 集合（自己永远在其中，避免匹配到自己）。"""
        excluded = set()
        with self._lock:
            local_uid = self._local_uid
            if not local_uid and self._local_name:
                for p in self._players.values():
                    if p.get("name") == self._local_name and p.get("user_id"):
                        local_uid = p["user_id"]
                        self._local_uid = local_uid
                        break
        if local_uid:
            excluded.add(local_uid)
        for rule in self._enabled_rules(EXCLUDE):
            if rule.exclude_self and local_uid:
                excluded.add(local_uid)
            if rule.exclude_friends:
                with self._lock:
                    excluded.update(self._friends.keys())
            for u in rule.users:
                uid = u.get("user_id")
                if uid:
                    excluded.add(uid)
        return excluded

    def _refresh_exclude_names(self, snapshot):
        """排除名单按 uid 匹配；在实例里见到名单成员时同步一次最新名字。"""
        changed = False
        by_uid = {p.get("user_id"): p.get("name", "") for p in snapshot if p.get("user_id")}
        for data in self.config.rules:
            if not isinstance(data, dict) or data.get("type") != EXCLUDE:
                continue
            for u in (data.get("users") or []):
                uid = u.get("user_id")
                new_name = by_uid.get(uid)
                if uid and new_name and u.get("name") != new_name:
                    u["name"] = new_name
                    changed = True
        if changed:
            self.config.schedule_save()

    def _needs_friends_data(self):
        if any(r.exclude_friends for r in self._enabled_rules(EXCLUDE)):
            return True
        from presence_rules import rules_require_friends
        s_rules = self.config.get("presence", "status_rules", default=[]) or []
        r_rules = self.config.get("presence", "reminder_rules", default=[]) or []
        return rules_require_friends(s_rules, r_rules)

    def refresh_friends_if_needed(self):
        self._ensure_friends()

    def _ensure_friends(self):
        """排除规则或状态切换好友条件需要好友数据时，确保好友列表已加载（过期自动刷新）。"""
        if not self._needs_friends_data():
            return
        if not self.api or not getattr(self.api, "configured", False):
            return
        if self._friends_loading:
            return
        if self._friends and time.time() - self._friends_at < FRIENDS_TTL:
            return
        self._friends_loading = True
        threading.Thread(target=self._fetch_friends, daemon=True, name="FriendsFetch").start()

    def get_presence_room_info(self):
        """供状态切换规则引擎读取当前房间人数、好友数、世界、雷达命中等快照。"""
        with self._lock:
            room_uids = set()
            room_names = {}
            for p in self._players.values():
                uid = p.get("user_id")
                if uid:
                    room_uids.add(uid)
                    room_names[uid] = p.get("name", "")
            friends_in_room = sum(1 for uid in room_uids if uid in self._friends and uid != self._local_uid)
            by_rule = {}
            matched_names = []
            for m in self._matches.values():
                if m.get("name"):
                    matched_names.append(m["name"])
                for r in m.get("rules", []):
                    rid = r.get("id")
                    if rid:
                        by_rule[rid] = by_rule.get(rid, 0) + 1
            return {
                "players_count": len(self._players),
                "room_user_ids": room_uids,
                "room_user_names": room_names,
                "location": self.location,
                "world_name": self.world_name,
                "in_room": bool(self.location or self.world_name or self._players),
                "room_entered_at": self.room_entered_at,
                "friends": dict(self._friends),
                "friends_in_room": friends_in_room,
                "radar_matched_total": len(self._matches),
                "radar_matched_by_rule": by_rule,
                "radar_matched_names": matched_names,
            }

    def _fetch_friends(self):
        try:
            friends = self.api.get_friends()
            with self._lock:
                self._friends = {
                    u.get("id", ""): u.get("displayName", "")
                    for u in friends if isinstance(u, dict) and u.get("id")
                }
                self._friends_at = time.time()
            self._status_i18n("matcher.friends_loaded", count=len(self._friends))
            self._schedule_scan()  # 好友数据到位后重扫一次，让排除立即生效
        except VRChatAPIError as exc:
            if exc.status == 401:
                self._status_i18n("matcher.friends_cookie_expired", level="error")
            else:
                self._status_i18n("matcher.friends_failed", level="warn", err=getattr(exc, "i18n_spec", None) or str(exc))
        finally:
            self._friends_loading = False

    # ---- 共同好友规则 ----

    def _apply_mutual_rules_for_player(self, player, excluded, mutual_rules=None, me=None,
                                       cached_only=False, allow_stale=False):
        """对单个玩家评估共同好友规则。
        cached_only=True 时仅读缓存不发起网络请求；
        allow_stale=True 时允许使用已过期但仍保留在 DB 里的旧缓存做预览/展示。
        """
        if mutual_rules is None:
            mutual_rules = self._enabled_rules(MUTUAL)
        if not mutual_rules:
            return
        if not me:
            me = self._get_me_uid()
        if not me:
            return
        uid = player.get("user_id")
        if not uid or uid in excluded:
            return

        rule_results = {}  # rule_id -> hit dict | None（不在 dict 表示无数据，沿用旧项）
        for rule in mutual_rules:
            limit_users = getattr(rule, "limit_users", False)
            target_uids = {u["user_id"] for u in (rule.users or []) if u.get("user_id")} if limit_users else None
            if limit_users:
                if cached_only:
                    friends, fetched_at = self.cache.get_mutual_friends(me, uid)
                    if friends is None or (not allow_stale and time.time() - fetched_at >= MUTUAL_TTL):
                        continue
                else:
                    friends = self._get_mutual_friends_list(me, uid)
                if friends is None:
                    continue
                matched_count = sum(1 for f in friends if (f.get("id") or f.get("userId")) in target_uids)
                hit = compare_count(rule.operator, matched_count, rule.count)
                actual_count = matched_count
                reason_spec = i18n.spec("matcher.mutual_target_reason", count=matched_count)
                reason = i18n.render_spec(reason_spec)
            else:
                if cached_only:
                    count, fetched_at = self.cache.get_mutual_count(me, uid)
                    if count is None or (not allow_stale and time.time() - fetched_at >= MUTUAL_TTL):
                        continue
                else:
                    count = self._get_mutual_count(me, uid)
                if count is None:
                    continue
                hit = compare_count(rule.operator, count, rule.count)
                actual_count = count
                reason_spec = i18n.spec("matcher.mutual_reason", count=count)
                reason = i18n.render_spec(reason_spec)

            if hit:
                display_name = format_rule_display_name(rule.name, actual_count)
                rule_results[rule.id] = {
                    "id": rule.id, "name": display_name, "raw_name": rule.name, "type": MUTUAL,
                    "reason": reason, "reason_spec": reason_spec, "color": rule.color,
                    "action": {"type": "detail"},
                }
            else:
                rule_results[rule.id] = None

        with self._lock:
            profile = self._profiles.get(uid) or {}
            entry = self._matches.get(uid) or self._new_entry(uid, profile)
            if not entry.get("name"):
                entry["name"] = player.get("name", "")
            existing_rules = list(entry.get("rules", []))
            other_rules = [r for r in existing_rules if r.get("type") != MUTUAL]
            existing_mutual_map = {r.get("id"): r for r in existing_rules if r.get("type") == MUTUAL}

            new_mutual_rules = []
            for rule in mutual_rules:
                if rule.id in rule_results:
                    if rule_results[rule.id] is not None:
                        new_mutual_rules.append(rule_results[rule.id])
                elif rule.id in existing_mutual_map:
                    new_mutual_rules.append(existing_mutual_map[rule.id])

            final_rules = other_rules + new_mutual_rules
            self._update_entry(uid, entry, final_rules)

    def _run_mutual_rules(self, snapshot, excluded):
        rules = self._enabled_rules(MUTUAL)
        if not rules:
            return
        me = self._get_me_uid()
        if not me:
            return
        targets = [p for p in snapshot
                   if p.get("user_id") and p["user_id"] not in excluded]
        if not targets:
            return

        for rule in rules:
            self._status_i18n("matcher.mutual_running", name=rule.name)

        now = time.time()
        need_count = any(not getattr(r, "limit_users", False) for r in rules)
        need_friends = any(getattr(r, "limit_users", False) for r in rules)
        tasks = []
        for idx, player in enumerate(targets):
            uid = player["user_id"]
            self._apply_mutual_rules_for_player(
                player, excluded, rules, me, cached_only=True, allow_stale=True
            )
            if need_count:
                cnt, cnt_ts = self.cache.get_mutual_count(me, uid)
                if cnt is None:
                    tasks.append(((0, 0.0, _FETCH_KIND_ORDER["mutual_count"], idx), "mutual_count", player))
                elif now - cnt_ts >= MUTUAL_TTL:
                    tasks.append(((1, cnt_ts, _FETCH_KIND_ORDER["mutual_count"], idx), "mutual_count", player))
            if need_friends:
                flist, flist_ts = self.cache.get_mutual_friends(me, uid)
                if flist is None:
                    tasks.append(((0, 0.0, _FETCH_KIND_ORDER["mutual_friends"], idx), "mutual_friends", player))
                elif now - flist_ts >= MUTUAL_TTL:
                    tasks.append(((1, flist_ts, _FETCH_KIND_ORDER["mutual_friends"], idx), "mutual_friends", player))

        tasks.sort(key=lambda item: item[0])
        for _prio, kind, player in tasks:
            uid = player["user_id"]
            if kind == "mutual_count":
                self._get_mutual_count(me, uid)
            elif kind == "mutual_friends":
                self._get_mutual_friends_list(me, uid)
            self._apply_mutual_rules_for_player(
                player, excluded, rules, me, cached_only=True, allow_stale=True
            )
        self._emit_matches()

    def _get_me_uid(self):
        """Cookie 账号的用户 id（共同好友数以它为基准），进程内缓存。"""
        if self._me_uid:
            return self._me_uid
        if not self.api or not self.api.configured:
            return ""
        try:
            me = self.api.get_me()
        except VRChatAPIError as exc:
            if exc.status == 401:
                self._status_i18n("matcher.cookie_expired", level="error")
                raise
            self._status_i18n("matcher.me_failed", level="warn", err=getattr(exc, "i18n_spec", None) or str(exc))
            return ""
        self._me_uid = me.get("id", "")
        return self._me_uid

    def _get_mutual_count(self, me, uid):
        """共同好友数：先查缓存（24h 过期），未命中调 API。失败时退回旧缓存。"""
        cached, fetched_at = self.cache.get_mutual_count(me, uid)
        if cached is not None and time.time() - fetched_at < MUTUAL_TTL:
            return cached
        try:
            data = self.api.get_mutual_counts(uid)
        except VRChatAPIError as exc:
            if exc.status == 401:
                raise
            self._status_i18n("matcher.mutual_count_failed", level="warn", err=getattr(exc, "i18n_spec", None) or str(exc))
            return cached
        count = parse_mutual_count(data)
        if count is None:
            return cached
        self.cache.put_mutual_count(me, uid, count)
        return count

    def _get_mutual_friends_list(self, me, uid):
        """获取公开可见共同好友列表：先查缓存（24h 过期），未命中调 API。失败时退回旧缓存。"""
        cached, fetched_at = self.cache.get_mutual_friends(me, uid)
        if cached is not None and time.time() - fetched_at < MUTUAL_TTL:
            return cached
        try:
            data = self.api.get_mutual_friends(uid)
        except VRChatAPIError as exc:
            if exc.status == 401:
                raise
            self._status_i18n("matcher.mutual_list_failed", level="warn", err=getattr(exc, "i18n_spec", None) or str(exc))
            return cached
        if not isinstance(data, list):
            return cached
        self.cache.put_mutual_friends(me, uid, data)
        return data

    # ---- 状态表（主界面"状态"页用） ----

    def get_roster(self):
        """当前实例内所有玩家的状态：名字、检测状态、命中的规则（含零命中的）。"""
        excluded = self._compute_excluded()
        with self._lock:
            roster = []
            for p in self._players.values():
                uid = p.get("user_id", "")
                entry = {
                    "user_id": uid,
                    "name": p.get("name", ""),
                    "rules": [],
                    "status_key": "waiting",
                    "status": t("roster.waiting"),
                    "bio": "",
                }
                is_local = bool(
                    (uid and uid == self._local_uid)
                    or (self._local_name and p.get("name") == self._local_name)
                )
                if is_local:
                    entry["status_key"] = "local"
                    entry["status"] = t("roster.local")
                elif uid and uid in excluded:
                    entry["status_key"] = "excluded"
                    entry["status"] = t("roster.excluded")
                elif not uid:
                    entry["status_key"] = "unqueryable"
                    entry["status"] = t("roster.unqueryable")
                elif uid in self._failed_uids:
                    entry["status_key"] = "failed"
                    entry["status"] = t("roster.failed")
                elif uid in self._profiles:
                    entry["status_key"] = "checked"
                    entry["status"] = t("roster.checked")
                elif self._scanning and (uid in self._fetching_uids or self._fetching_uid == uid):
                    entry["status_key"] = "checking"
                    entry["status"] = t("roster.checking")
                profile = self._profiles.get(uid) or {}
                entry["bio"] = re.sub(r"\s+", " ", profile.get("bio") or "").strip()
                match = self._matches.get(uid)
                if match:
                    roster_rules = []
                    for r in match.get("rules", []):
                        if i18n.is_spec(r.get("reason_spec")):
                            reason_txt = i18n.render_spec(r["reason_spec"])
                        elif isinstance(r.get("reason_i18n"), dict):
                            reason_txt = i18n.resolve_i18n_map(r["reason_i18n"], fallback=r.get("reason") or "")
                        else:
                            reason_txt = r.get("reason", "")
                        roster_rules.append({"name": r.get("name", ""), "reason": reason_txt})
                    entry["rules"] = roster_rules
                roster.append(entry)
        enc_map = (
            self.cache.get_encounters([e["user_id"] for e in roster if e["user_id"]])
            if self.cache is not None and hasattr(self.cache, "get_encounters")
            else {}
        )
        for entry in roster:
            uid = entry["user_id"]
            entry["encounters"] = enc_map.get(uid) or {
                "total": 0, "public": 0, "private": 0, "last_seen_at": 0.0,
            }
        return roster

    def get_summary(self):
        """状态页顶栏信息：实例名、人数、匹配数、上次扫描时间。"""
        with self._lock:
            return {
                "instance": self.world_name or self.location or "",
                "players": len(self._players),
                "matched": len(self._matches),
                "last_scan": self.last_scan_time,
                "scanning": self._scanning,
            }

    # ---- 匹配表维护 ----

    def _enabled_rules(self, *types):
        out = []
        for data in self.config.rules:
            if not isinstance(data, dict):
                continue
            rule = Rule.from_dict(data)
            if rule.enabled and (not types or rule.type in types):
                out.append(rule)
        return out

    def _new_entry(self, uid, profile):
        return {
            "user_id": uid,
            "name": profile.get("displayName", ""),
            "rules": [],
            "profile": profile,
        }

    def _update_entry(self, uid, entry, hit_rules):
        with self._lock:
            if hit_rules:
                entry["rules"] = hit_rules
                self._matches[uid] = entry
            else:
                self._matches.pop(uid, None)

    # ---- 头像 ----

    def _request_avatars(self):
        with self._lock:
            items = []
            for uid, m in self._matches.items():
                p = self._profiles.get(uid) or m.get("profile") or {}
                url = p.get("avatar", "")
                if url:
                    items.append((uid, url))
        for uid, url in items:
            self._avatar_pool.submit(self._fetch_avatar, uid, url)

    def _fetch_avatar(self, uid, url):
        os.makedirs(self.avatar_dir, exist_ok=True)
        path = os.path.join(self.avatar_dir, hashlib.md5(uid.encode()).hexdigest() + ".png")
        data = None
        if os.path.exists(path):
            try:
                with open(path, "rb") as f:
                    data = f.read()
            except OSError:
                data = None
        if not data:
            headers = {}
            if self.api and hasattr(self.api, "_headers"):
                headers["User-Agent"] = self.api._headers.get("User-Agent") or "profile-check/1.0"
            else:
                headers["User-Agent"] = "profile-check/1.0 (personal VRChat profile matcher; contact: local-user)"
            cookies = {}
            if self.api and getattr(self.api, "auth_cookie", None):
                cookies["auth"] = self.api.auth_cookie
                if getattr(self.api, "two_factor_cookie", None):
                    cookies["twoFactorAuth"] = self.api.two_factor_cookie
            try:
                resp = requests.get(url, headers=headers, cookies=cookies, timeout=15)
                if resp.status_code == 200 and resp.content:
                    data = resp.content
                    with open(path, "wb") as f:
                        f.write(data)
            except Exception:
                data = None
        if data:
            self.emit({"type": "avatar", "user_id": uid, "data": data})
