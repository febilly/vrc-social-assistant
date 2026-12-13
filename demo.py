"""演示模式：不连 VRChat、不联网，用假日志事件+假资料走完整流水线，用于体验、截图与自测。"""
import copy
import hashlib
import os
import shutil
import sys
import threading
import time

import i18n
from i18n import t
from llm_matcher import LLMMatcher

LOCAL_UID = "usr_11111111-1111-1111-1111-111111111111"

CANNED_PROFILES = [
    {
        "id": "usr_aaaaaaaa-1111-2222-3333-444444444444",
        "displayName": "星野くるみ",
        "bio": "VRChatで日本語を勉強中です！写真取るのが好きです📷 よろしくね",
        "bioLinks": [],
        "pronouns": "she/her",
        "tags": ["system_trust_basic"],
        "languages": ["jpn", "eng"],
        "currentAvatarThumbnailImageUrl": "",
    },
    {
        "id": "usr_bbbbbbbb-1111-2222-3333-444444444444",
        "displayName": "Jack_Miller",
        "bio": "Just chilling in VRChat. I can speak a little Japanese. 日语水平一般，欢迎来聊天",
        "bioLinks": ["https://jack-miller.example.com"],
        "pronouns": "he/him",
        "tags": ["system_trust_known"],
        "languages": ["eng", "jpn"],
        "currentAvatarThumbnailImageUrl": "",
    },
    {
        "id": "usr_cccccccc-1111-2222-3333-444444444444",
        "displayName": "Alice",
        "bio": "hi! follow me on twitter https://x.com/alice_vrc 迷路しやすい",
        "bioLinks": ["https://x.com/alice_vrc", "https://alice.example.com"],
        "pronouns": "",
        "tags": [],
        "languages": ["eng"],
        "currentAvatarThumbnailImageUrl": "",
    },
    {
        "id": "usr_dddddddd-1111-2222-3333-444444444444",
        "displayName": "Bob_Builder",
        "bio": "全职做模型的，Blender/Unity 都会，接过几次 commissions。也写点小工具，算半个开发者。平时喜欢逛世界。",
        "bioLinks": ["https://bobbooth.example.com"],
        "pronouns": "",
        "tags": ["system_trust_veteran"],
        "languages": ["zho", "cmn"],
        "currentAvatarThumbnailImageUrl": "",
    },
    {
        "id": "usr_eeeeeeee-1111-2222-3333-444444444444",
        "displayName": "Charlie",
        "bio": "普通玩家，下班上来瞎逛，偶尔蹦迪",
        "bioLinks": [],
        "pronouns": "",
        "tags": [],
        "languages": ["zho"],
        "currentAvatarThumbnailImageUrl": "",
    },
    {
        "id": "usr_ffffffff-1111-2222-3333-444444444444",
        "displayName": "Diana",
        "bio": "VRChat 摄影 / 视频剪辑，出片请私信。世界打卡爱好者。",
        "bioLinks": ["https://youtube.com/@diana_vrc"],
        "pronouns": "she/her",
        "tags": [],
        "languages": ["zho", "yue", "eng"],
        "currentAvatarThumbnailImageUrl": "",
    },
    {
        "id": "usr_77777777-1111-2222-3333-444444444444",
        "displayName": "Eve",
        "bio": "",
        "bioLinks": [],
        "pronouns": "",
        "tags": [],
        "languages": ["zxx"],
        "currentAvatarThumbnailImageUrl": "",
    },
]

EXTRA_PLUGIN_PROFILES = [
    {
        "id": "usr_88888888-1111-2222-3333-444444444444",
        "displayName": "PluginDemoUser",
        "bio": "插件演示用户，包含示例外部链接",
        "bioLinks": ["https://example.com/?r=demo_code_12345"],
        "pronouns": "",
        "tags": [],
        "currentAvatarThumbnailImageUrl": "",
    },
]


class FakeAPI:
    """代替 VRChatAPI：内存里返回假资料，模拟少量延迟。"""

    configured = True

    def __init__(self, latency=0.15, extra_profiles=None):
        self.latency = latency
        all_profiles = list(CANNED_PROFILES) + list(extra_profiles or [])
        self.by_id = {p["id"]: p for p in all_profiles}
        self.status = "join me"
        self.status_description = t("demo.init_status")

    def get_config(self):
        from languages import DEFAULT_SPOKEN_LANGUAGES
        return {"constants": {"LANGUAGE": {"SPOKEN_LANGUAGE_OPTIONS": dict(DEFAULT_SPOKEN_LANGUAGES)}}}

    def get_spoken_languages(self):
        from languages import DEFAULT_SPOKEN_LANGUAGES
        return dict(DEFAULT_SPOKEN_LANGUAGES)

    def get_me(self):
        return {
            "displayName": "DemoLocalUser",
            "id": LOCAL_UID,
            "status": self.status,
            "statusDescription": self.status_description,
        }

    def update_status(self, user_id, status=None, status_description=None):
        from vrchat_api import truncate_status_description
        if status is not None:
            self.status = str(status)
        if status_description is not None:
            self.status_description = truncate_status_description(status_description)
        return {
            "id": user_id or LOCAL_UID,
            "displayName": "DemoLocalUser",
            "status": self.status,
            "statusDescription": self.status_description,
        }

    def get_friends(self):
        """假好友列表：Alice 是 Cookie 账号（演示里即本机账号）的好友。"""
        return [{"id": "usr_cccccccc-1111-2222-3333-444444444444", "displayName": "Alice"}]

    def get_mutual_counts(self, user_id):
        """假共同好友计数（响应形状与真实 API 一致）：Charlie 10 个，其他人 2 个。"""
        return {"friends": 10 if user_id == "usr_eeeeeeee-1111-2222-3333-444444444444" else 2,
                "groups": 0}

    def get_mutual_friends(self, user_id):
        """假共同好友列表：Charlie 有 Alice 和 Bob 作为共同好友，其他人只有 Alice。"""
        alice = {"id": "usr_cccccccc-1111-2222-3333-444444444444", "displayName": "Alice"}
        bob = {"id": "usr_dddddddd-1111-2222-3333-444444444444", "displayName": "Bob"}
        if user_id == "usr_eeeeeeee-1111-2222-3333-444444444444":
            return [alice, bob]
        return [alice]

    def get_profile(self, user_id):
        time.sleep(self.latency)
        profile = self.by_id.get(user_id)
        if profile is None:
            from vrchat_api import VRChatAPIError
            err_spec = i18n.spec("api.err.not_found")
            raise VRChatAPIError(i18n.render_spec(err_spec), status=404, i18n_spec=err_spec)
        return dict(profile)


class FakeLLM(LLMMatcher):
    """只替换网络调用部分，批量/缓存逻辑与真实 LLMMatcher 完全一致。"""

    @property
    def configured(self):
        return True

    @property
    def api_type(self):
        return "openai_chat"

    def _match_chunk_with_fallback(self, rule, chunk):
        time.sleep(0.6)
        results = {}
        for user in chunk:
            bio = user.get("bio") or ""
            hit = any(w in bio for w in ("做模型", "开发者", "摄影", "视频"))
            results[user["user_id"]] = {
                "match": hit,
                "reason": t("demo.llm_creator") if hit else t("demo.llm_normal"),
            }
        return results


def setup(matcher, config, console=False, include_plugin_demo=False):
    """把 matcher 换成假数据源并开始播事件脚本。"""
    extra = EXTRA_PLUGIN_PROFILES if include_plugin_demo else None
    matcher.api = FakeAPI(extra_profiles=extra)
    matcher.llm = FakeLLM(config, matcher.cache)
    matcher.debounce = 1.0
    matcher._local_uid = LOCAL_UID

    profiles_to_play = list(CANNED_PROFILES)
    if include_plugin_demo:
        profiles_to_play.extend(EXTRA_PLUGIN_PROFILES)

    def script():
        time.sleep(0.3)
        matcher.handle_log_event({
            "kind": "world", "location": "wrld_4432ea9b-729c-46e3-8eaf-846aa0a37fdd:67646~region(jp)",
            "world_id": "wrld_4432ea9b-729c-46e3-8eaf-846aa0a37fdd", "time": "demo",
        })
        matcher.handle_log_event({"kind": "world_name", "name": t("demo.world_name"), "time": "demo"})
        matcher.handle_log_event({"kind": "local", "name": "DemoLocalUser", "user_id": LOCAL_UID, "time": "demo"})
        for profile in profiles_to_play:
            if profile["id"] == LOCAL_UID:
                continue
            time.sleep(0.4)
            matcher.handle_log_event({
                "kind": "join", "name": profile["displayName"],
                "user_id": profile["id"], "time": "demo",
            })
        time.sleep(9)
        matcher.handle_log_event({
            "kind": "join", "name": "Diana",
            "user_id": "usr_ffffffff-1111-2222-3333-444444444444", "time": "demo",
        })
        time.sleep(6)
        matcher.handle_log_event({
            "kind": "leave", "name": "Eve",
            "user_id": "usr_77777777-1111-2222-3333-444444444444", "time": "demo",
        })

    threading.Thread(target=script, daemon=True, name="DemoScript").start()
    if console:
        print(t("demo.console_radar", count=len(profiles_to_play)))


def setup_presence(engine, osc, config=None, matcher=None, console=False, run_script=True):
    """为状态切换引擎准备演示数据源与时间线（不启动真实 OSCQuery，不改写用户 config.json）。"""
    from presence_osc import PARAM_AFK, PARAM_MUTE, PARAM_VOICE
    from presence_rules import default_reminder_rules

    fake_api = matcher.api if (matcher is not None and isinstance(matcher.api, FakeAPI)) else FakeAPI()
    engine.demo_mode = True
    engine._demo_auto_switch = True
    engine._demo_min_switch_interval = 1.0
    engine._demo_reminder_rules = default_reminder_rules()
    engine._vrc_running_fn = lambda: True
    engine.vrc_running = True
    engine.set_api(fake_api)

    # 注入初始 OSC 参数值
    osc.handle_osc_message(PARAM_MUTE, False)
    osc.handle_osc_message(PARAM_AFK, False)
    osc.handle_osc_message(PARAM_VOICE, 0.01)
    engine.step()

    if not run_script:
        return fake_api

    def presence_script():
        # 1. 等待雷达脚本放人进房并完成首轮匹配 (~4s)
        time.sleep(4.0)
        if engine._stop.is_set():
            return
        # 模拟用户开口聊天 6.5 秒 -> 触发「聊天中」切换为 ask me
        osc.speech.seed_demo_state(recent_duration=6.5, idle_seconds=0.2)
        osc.handle_osc_message(PARAM_VOICE, 0.36)
        engine.step()

        time.sleep(2.5)
        if engine._stop.is_set():
            return
        osc.handle_osc_message(PARAM_VOICE, 0.0)
        engine.step()

        # 2. 再等待 3 秒后模拟 11 分钟没开口 -> 回退 join me 并触发「长时间未开口」提醒
        time.sleep(3.0)
        if engine._stop.is_set():
            return
        osc.speech.seed_demo_state(recent_duration=0.0, idle_seconds=660.0)
        with engine._lock:
            engine.hold_until = 0.0
        engine.step()

    threading.Thread(target=presence_script, daemon=True, name="DemoPresenceScript").start()
    if console:
        print(t("demo.console_presence"))
    return fake_api


# =====================================================================
# 固定演示场景（python main.py --demo）：
# - 使用隔离的临时配置与缓存，绝不读取/覆盖用户真实规则与数据
# - 固定规则、固定 18 人房间（命中 6 人）、固定头像与相遇/共同好友详情
# - 状态栏稳定显示「join me · 闲着 · 2 分钟没开口」，不弹出提醒，方便游戏内实际截图
# =====================================================================

SHOWCASE_WORLD_NAME = "JP 深夜酒馆"
SHOWCASE_WORLD_ID = "wrld_4432ea9b-729c-46e3-8eaf-846aa0a37fdd"
SHOWCASE_LOCATION = "wrld_4432ea9b-729c-46e3-8eaf-846aa0a37fdd:67646~region(jp)"
SHOWCASE_IDLE_SECONDS = 125.0  # 固定 2 分钟未开口，不触发 10 分钟提醒

SHOWCASE_RULES = [
    {
        "id": "demo-creator-ai",
        "name": "VRChat创作者(AI)",
        "type": "llm",
        "enabled": True,
        "color": "#4de5ff",
        "prompt": "判断该用户是否是 VRChat 相关的创作者（模型/地图/摄影/视频/插件）",
        "display": "hits",
    },
    {
        "id": "demo-mutual-5",
        "name": "共同好友 {count}人",
        "type": "mutual_friends",
        "enabled": True,
        "color": "#ffe14d",
        "operator": ">=",
        "count": 5,
        "limit_users": False,
        "users": [],
    },
    {
        "id": "demo-jp-lang",
        "name": "日语交流",
        "type": "language",
        "enabled": True,
        "color": "#8cff5c",
        "languages": ["jpn"],
        "mode": "any",
        "display": "name",
    },
    {
        "id": "demo-blender-3d",
        "name": "Blender/3D",
        "type": "keyword",
        "enabled": True,
        "color": "#b84dff",
        "keywords": ["Blender", "Unity", "Udon", "Shader", "建模"],
        "mode": "any",
        "fields": ["bio", "statusDescription"],
        "display": "name",
    },
    {
        "id": "demo-games",
        "name": "同好-游戏",
        "type": "keyword",
        "enabled": True,
        "color": "#ff8c4d",
        "keywords": ["Outer Wilds", "空洞骑士", "蔚蓝", "Balatro"],
        "mode": "any",
        "fields": ["bio"],
        "display": "hits",
    },
    {
        "id": "demo-twitter",
        "name": "有X(推特)链接",
        "type": "regex",
        "enabled": True,
        "color": "#ffb84d",
        "pattern": r"(?:twitter|x)\.com/[A-Za-z0-9_]{1,20}",
        "fields": ["bio", "bioLinks"],
        "display": "name",
    },
    {
        "id": "demo-exclude-self",
        "name": "排除自己",
        "type": "exclude",
        "enabled": True,
        "color": "#c0c0c0",
        "exclude_self": True,
        "exclude_friends": False,
        "users": [],
    },
]

SHOWCASE_PROFILES = [
    {
        "id": "usr_4f8a2b1c-9e3d-4a7b-8c1f-2d6e5a9b0c3d",
        "displayName": "星野くるみ",
        "bio": "VRChatで日本語を勉強中！写真撮るのが好きです📷\n周末常在 JP 酒馆和夜景世界闲逛，喜欢 Outer Wilds 和独立游戏，欢迎随时来搭话~",
        "bioLinks": ["https://kurumi-photo.booth.pm"],
        "pronouns": "she/her",
        "tags": ["system_trust_known"],
        "languages": ["jpn", "zho", "eng"],
        "currentAvatarThumbnailImageUrl": "",
        "_avatar_file": "av_1.png",
        "_mutual_friends": [
            {"id": "usr_demo_m1", "displayName": "Alice"},
            {"id": "usr_demo_m2", "displayName": "白茶_Shiracha"},
            {"id": "usr_demo_m3", "displayName": "Mika_VRC"},
            {"id": "usr_demo_m4", "displayName": "Kuro_3D"},
            {"id": "usr_demo_m5", "displayName": "Neko_Rin"},
            {"id": "usr_demo_m6", "displayName": "Sora_JP"},
            {"id": "usr_demo_m7", "displayName": "Yuki_09"},
            {"id": "usr_demo_m8", "displayName": "Tomo"},
        ],
        "_encounters": (3, 1),  # (public, private) -> 共 4 次
        "_llm_hit": (False, ""),
    },
    {
        "id": "usr_7c2e9d4a-1b5f-4e8a-9d2c-6a1f8b3e4d7a",
        "displayName": "Kuro_3D",
        "bio": "全职做 VRC 改模和世界地图，Blender / Unity / Udon 都会，偶尔写点小工具。有技术问题可以找我聊！",
        "bioLinks": ["https://kuro3d.booth.pm"],
        "pronouns": "he/him",
        "tags": ["system_trust_veteran"],
        "languages": ["zho", "eng"],
        "currentAvatarThumbnailImageUrl": "",
        "_avatar_file": "av_2.png",
        "_mutual_friends": [
            {"id": "usr_demo_m1", "displayName": "Alice"},
            {"id": "usr_demo_m2", "displayName": "白茶_Shiracha"},
        ],
        "_encounters": (2, 0),
        "_llm_hit": (True, "模型/地图作者"),
    },
    {
        "id": "usr_9a3c5e71-2d4f-4b6a-8e1c-3f5a7b9d2e4c",
        "displayName": "Mika_VRC",
        "bio": "VRC 摄影出片 / 剪辑，喜欢逛氛围感夜景地图，欢迎约拍✨",
        "bioLinks": ["https://x.com/mika_shots"],
        "pronouns": "she/her",
        "tags": ["system_trust_known"],
        "languages": ["zho", "eng"],
        "currentAvatarThumbnailImageUrl": "",
        "_avatar_file": "av_3.png",
        "_mutual_friends": [
            {"id": "usr_demo_m1", "displayName": "Alice"},
            {"id": "usr_demo_m4", "displayName": "Kuro_3D"},
            {"id": "usr_demo_m7", "displayName": "Yuki_09"},
        ],
        "_encounters": (4, 2),
        "_llm_hit": (True, "摄影/视频作者"),
    },
    {
        "id": "usr_2e6b8d10-4c9a-4f3e-a7b2-5d8e1c4a9f6b",
        "displayName": "白茶_Shiracha",
        "bio": "计算机在读，下班上来练日语口语，最近沉迷 Balatro，社恐但很想聊天",
        "bioLinks": [],
        "pronouns": "",
        "tags": ["system_trust_basic"],
        "languages": ["zho", "jpn"],
        "currentAvatarThumbnailImageUrl": "",
        "_avatar_file": "av_4.png",
        "_mutual_friends": [
            {"id": "usr_demo_m1", "displayName": "Alice"},
        ],
        "_encounters": (3, 0),
        "_llm_hit": (False, ""),
    },
    {
        "id": "usr_6d1f3a8e-7b2c-4d9f-9a4e-1c6b8e3d5a2f",
        "displayName": "Neko_Rin",
        "bio": "Shader & 粒子特效摸鱼中 / 经常和朋友在公共房闲聊",
        "bioLinks": [],
        "pronouns": "she/her",
        "tags": ["system_trust_veteran"],
        "languages": ["zho", "eng"],
        "currentAvatarThumbnailImageUrl": "",
        "_avatar_file": "av_5.png",
        "_mutual_friends": [
            {"id": "usr_demo_m1", "displayName": "Alice"},
            {"id": "usr_demo_m2", "displayName": "白茶_Shiracha"},
            {"id": "usr_demo_m3", "displayName": "Mika_VRC"},
            {"id": "usr_demo_m4", "displayName": "Kuro_3D"},
            {"id": "usr_demo_m6", "displayName": "Sora_JP"},
            {"id": "usr_demo_m7", "displayName": "Yuki_09"},
            {"id": "usr_demo_m8", "displayName": "Tomo"},
            {"id": "usr_demo_m9", "displayName": "Riku_VR"},
            {"id": "usr_demo_m10", "displayName": "Haru_chan"},
            {"id": "usr_demo_m11", "displayName": "Ren_99"},
            {"id": "usr_demo_m12", "displayName": "Aoi_Sky"},
        ],
        "_encounters": (5, 2),
        "_llm_hit": (False, ""),
    },
    {
        "id": "usr_8b4e2c9a-5f1d-4a6e-b3c8-9d2f4e7a1b5c",
        "displayName": "Sora_JP",
        "bio": "日本語練習部屋によくいます。写真と音楽が好きです！",
        "bioLinks": ["https://x.com/sora_vrchat"],
        "pronouns": "",
        "tags": ["system_trust_known"],
        "languages": ["jpn"],
        "currentAvatarThumbnailImageUrl": "",
        "_avatar_file": "av_6.png",
        "_mutual_friends": [],
        "_encounters": (1, 0),
        "_llm_hit": (False, ""),
    },
]

SHOWCASE_EXTRA_PLAYERS = [
    ("usr_demo_bg_01", "Yuki_09"),
    ("usr_demo_bg_02", "Tomo"),
    ("usr_demo_bg_03", "Riku_VR"),
    ("usr_demo_bg_04", "Haru_chan"),
    ("usr_demo_bg_05", "Ren_99"),
    ("usr_demo_bg_06", "Aoi_Sky"),
    ("usr_demo_bg_07", "Kaito_JP"),
    ("usr_demo_bg_08", "Mei_Lin"),
    ("usr_demo_bg_09", "Zero_Two"),
    ("usr_demo_bg_10", "Lumi_Art"),
    ("usr_demo_bg_11", "Shiro_Cat"),
    ("usr_demo_bg_12", "Satoshi"),
]


def _demo_assets_dir():
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, "demo_assets", "avatars")


def _clean_profile_dict(raw):
    return {k: copy.deepcopy(v) for k, v in raw.items() if not k.startswith("_")}


class ShowcaseAPI(FakeAPI):
    """固定演示场景数据源：立即返回固定资料与共同好友，不联网。"""

    def __init__(self, latency=0.0):
        super().__init__(latency=latency)
        self.by_id = {}
        self._mutuals = {}
        for p in SHOWCASE_PROFILES:
            self.by_id[p["id"]] = _clean_profile_dict(p)
            self._mutuals[p["id"]] = list(p.get("_mutual_friends") or [])
        for uid, name in SHOWCASE_EXTRA_PLAYERS:
            self.by_id[uid] = {
                "id": uid,
                "displayName": name,
                "bio": "下班上来随便逛逛",
                "bioLinks": [],
                "pronouns": "",
                "tags": [],
                "languages": ["zho"],
                "currentAvatarThumbnailImageUrl": "",
            }
            self._mutuals[uid] = []
        self.status = "join me"
        self.status_description = t("default_rules.status.fallback_text")

    def get_friends(self):
        return [
            {"id": SHOWCASE_PROFILES[0]["id"], "displayName": SHOWCASE_PROFILES[0]["displayName"]},
            {"id": SHOWCASE_PROFILES[3]["id"], "displayName": SHOWCASE_PROFILES[3]["displayName"]},
        ]

    def get_mutual_counts(self, user_id):
        return {"friends": len(self._mutuals.get(user_id, [])), "groups": 0}

    def get_mutual_friends(self, user_id):
        return list(self._mutuals.get(user_id, []))


class ShowcaseLLM(LLMMatcher):
    """固定演示场景 LLM：返回封面同款的创作者标签理由。"""

    @property
    def configured(self):
        return True

    @property
    def api_type(self):
        return "openai_chat"

    def _match_chunk_with_fallback(self, rule, chunk):
        hit_map = {p["id"]: p.get("_llm_hit", (False, "")) for p in SHOWCASE_PROFILES}
        results = {}
        for user in chunk:
            uid = user["user_id"]
            hit, reason = hit_map.get(uid, (False, ""))
            results[uid] = {
                "match": bool(hit),
                "reason": reason or t("demo.llm_normal"),
            }
        return results


def create_showcase_config(demo_dir):
    """在临时目录中创建与用户配置完全隔离的固定演示配置。"""
    import config as config_mod
    from presence_rules import default_status_rules, default_reminder_rules

    os.makedirs(demo_dir, exist_ok=True)
    cfg = config_mod.Config(os.path.join(demo_dir, "config.json"), initial_language="zh")
    cfg.set("zh", "ui", "language")
    cfg.set(True, "ui", "show_avatars")
    cfg.set(True, "ui", "always_on_top")
    cfg.set(0.9, "ui", "alpha")
    cfg.set(1, "ui", "overlay_chip_lines")
    cfg.set(True, "radar", "enabled")
    cfg.set(copy.deepcopy(SHOWCASE_RULES), "rules")
    cfg.set(default_status_rules(lang="zh"), "presence", "status_rules")
    cfg.set(default_reminder_rules(lang="zh"), "presence", "reminder_rules")
    cfg.set(True, "presence", "auto_switch_enabled")
    cfg.set(False, "presence", "reminder_enabled")
    return cfg


def _seed_showcase_avatars_and_encounters(matcher):
    """把内置演示头像和历史相遇记录预写入演示临时目录，确保悬浮窗与详情弹窗开箱即用。"""
    src_dir = _demo_assets_dir()
    os.makedirs(matcher.avatar_dir, exist_ok=True)
    now_ts = time.time()
    for p in SHOWCASE_PROFILES:
        uid = p["id"]
        av_name = p.get("_avatar_file")
        if av_name:
            src_path = os.path.join(src_dir, av_name)
            if os.path.exists(src_path):
                dst_path = os.path.join(matcher.avatar_dir, hashlib.md5(uid.encode()).hexdigest() + ".png")
                try:
                    shutil.copyfile(src_path, dst_path)
                except OSError:
                    pass
        # 预写入历史相遇记录（公开房次数减 1，留给本次进入 JP 深夜酒馆自动记满）
        pub_cnt, priv_cnt = p.get("_encounters", (1, 0))
        for i in range(max(0, pub_cnt - 1)):
            matcher.cache.record_encounter(uid, f"demo_hist_pub_{i}", True, seen_at=now_ts - (i + 2) * 86400)
        for i in range(max(0, priv_cnt)):
            matcher.cache.record_encounter(uid, f"demo_hist_priv_{i}", False, seen_at=now_ts - (i + 3) * 86400)


def setup_showcase(matcher, config, console=False):
    """启动固定演示雷达场景：固定规则、固定 18 人房间（6 人命中）、固定头像与标题栏。"""
    api = ShowcaseAPI(latency=0.0)
    matcher.api = api
    matcher.llm = ShowcaseLLM(config, matcher.cache)
    matcher.debounce = 0.05
    matcher._local_uid = LOCAL_UID
    _seed_showcase_avatars_and_encounters(matcher)

    def script():
        time.sleep(0.15)
        matcher.handle_log_event({
            "kind": "world", "location": SHOWCASE_LOCATION,
            "world_id": SHOWCASE_WORLD_ID, "time": "demo",
        })
        matcher.handle_log_event({"kind": "world_name", "name": SHOWCASE_WORLD_NAME, "time": "demo"})
        matcher.handle_log_event({"kind": "local", "name": "DemoLocalUser", "user_id": LOCAL_UID, "time": "demo"})
        for p in SHOWCASE_PROFILES:
            matcher.handle_log_event({
                "kind": "join", "name": p["displayName"],
                "user_id": p["id"], "time": "demo",
            })
        for uid, name in SHOWCASE_EXTRA_PLAYERS:
            matcher.handle_log_event({
                "kind": "join", "name": name,
                "user_id": uid, "time": "demo",
            })

        # 等待首次扫描完成后，按 SHOWCASE_RULES 顺序整理每个玩家的标签（保留正常扫描状态文案）
        deadline = time.time() + 10.0
        while time.time() < deadline and not matcher._stop.is_set():
            with matcher._lock:
                done = (len(matcher._matches) >= len(SHOWCASE_PROFILES)) and (not matcher._scanning)
            if done:
                break
            time.sleep(0.08)
        if not matcher._stop.is_set():
            rule_order = {r["id"]: idx for idx, r in enumerate(SHOWCASE_RULES)}
            with matcher._lock:
                ordered = {}
                for p in SHOWCASE_PROFILES:
                    uid = p["id"]
                    entry = matcher._matches.get(uid)
                    if entry:
                        entry["rules"].sort(key=lambda r: rule_order.get(r.get("id"), 999))
                        ordered[uid] = entry
                for uid, entry in matcher._matches.items():
                    if uid not in ordered:
                        ordered[uid] = entry
                matcher._matches = ordered
            matcher._emit_matches()

    threading.Thread(target=script, daemon=True, name="ShowcaseDemoScript").start()
    if console:
        total = len(SHOWCASE_PROFILES) + len(SHOWCASE_EXTRA_PLAYERS)
        print(t("demo.console_radar", count=total))
    return api


def setup_showcase_presence(engine, osc, config=None, matcher=None, console=False):
    """启动固定演示状态栏：稳定显示「蓝点 · 闲着 · 2 分钟没开口」，不弹出任何提醒。"""
    from presence_osc import PARAM_AFK, PARAM_MUTE, PARAM_VOICE

    fake_api = matcher.api if (matcher is not None and isinstance(matcher.api, FakeAPI)) else ShowcaseAPI()
    engine.demo_mode = True
    engine._demo_auto_switch = True
    engine._demo_min_switch_interval = 60.0
    engine._demo_reminder_rules = []
    engine._vrc_running_fn = lambda: True
    engine.vrc_running = True
    engine.set_api(fake_api)

    # 冻结演示说话时长在 2 分钟未开口，无论长时间截图多久都不会漂移或触发提醒
    osc.speech.seed_demo_state(recent_duration=0.0, idle_seconds=SHOWCASE_IDLE_SECONDS)
    osc.speech.seconds_since_last_speech = lambda now=None: SHOWCASE_IDLE_SECONDS
    osc.speech.recent_speech_seconds = lambda minutes, now=None: 0.0
    osc.handle_osc_message(PARAM_MUTE, False)
    osc.handle_osc_message(PARAM_AFK, False)
    osc.handle_osc_message(PARAM_VOICE, 0.0)
    engine.step()

    if console:
        print(t("demo.console_presence"))
    return fake_api
