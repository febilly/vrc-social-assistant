"""规则定义与本地匹配（关键词 / 正则 / 语言 / 排除 / 共同好友）。LLM 规则的匹配在 llm_matcher.py。"""
import hashlib
import json
import operator
import re
from dataclasses import dataclass, field

import i18n
from i18n import t
from languages import (
    extract_profile_languages,
    language_display_name,
    normalize_language_code,
)

KEYWORD = "keyword"
REGEX = "regex"
LLM = "llm"
EXCLUDE = "exclude"
MUTUAL = "mutual_friends"
LANGUAGE = "language"

ALL_FIELDS = ("bio", "bioLinks", "displayName", "pronouns", "statusDescription", "tags")

# 共同好友规则可用的比较运算符
OPERATORS = {
    ">=": operator.ge,
    ">": operator.gt,
    "=": operator.eq,
    "<=": operator.le,
    "<": operator.lt,
}

OPERATOR_DISPLAY = {">=": "≥", ">": ">", "=": "=", "<=": "≤", "<": "<"}

# 悬浮窗标签显示内容（关键词 / 正则 / AI / 语言规则可选）
DISPLAY_NAME = "name"            # 规则名称（默认）
DISPLAY_HITS = "hits"            # 匹配到的词（AI 规则为判断理由，语言规则为命中的语言）
DISPLAY_NAME_HITS = "name_hits"  # 名称：匹配到的词
DISPLAY_MODES = (DISPLAY_NAME, DISPLAY_HITS, DISPLAY_NAME_HITS)
DISPLAY_TYPES = (KEYWORD, REGEX, LLM, LANGUAGE)
LABEL_MAX_HITS = 3               # 标签上最多列出几个命中词，其余折叠为「+N」
LABEL_MAX_CHARS = 16             # 自定义标签最大字数（悬浮窗按此截断）


def compare_count(operator_str, count, threshold):
    """count 与阈值按运算符比较；非法输入一律 False。"""
    fn = OPERATORS.get(operator_str, operator.ge)
    try:
        return fn(int(count), int(threshold))
    except (TypeError, ValueError):
        return False


def format_rule_display_name(name_template, count):
    """将规则名称模板中的占位符（{count}, {n} 等）替换为实际数字。"""
    if not name_template:
        return ""
    text = str(name_template)
    for ph in ("{count}", "{Count}", "{COUNT}", "{n}", "{N}"):
        text = text.replace(ph, str(count))
    return text


def bio_effective_length(bio):
    """统计简介有效字数（去除所有空白字符后的长度，避免纯空行/空格绕过字数筛选）。"""
    return len(re.sub(r"\s+", "", str(bio or "")))


def _valid_color(value):
    """只接受 #rrggbb 形式的颜色，其他一律清空（回退自动取色）。"""
    m = re.fullmatch(r"#([0-9a-fA-F]{6})", str(value or "").strip())
    return "#" + m.group(1).lower() if m else ""


@dataclass
class Rule:
    id: str = ""
    name: str = ""
    type: str = KEYWORD
    keywords: list = field(default_factory=list)
    mode: str = "any"          # any=命中任一关键词 / all=全部命中
    pattern: str = ""
    fields: list = field(default_factory=lambda: ["bio"])
    prompt: str = ""           # 仅 llm 类型
    min_bio_length: int = 0    # 仅 llm 类型：简介最少有效字数（0 = 不限；低于此值直接本地跳过，不调 AI）
    color: str = ""            # 悬浮窗标签颜色（#rrggbb）；空 = 按名字自动取色
    enabled: bool = True
    # exclude 类型：命中任一所选条件的玩家从悬浮窗结果中剔除
    exclude_self: bool = False                 # 排除游戏客户端登录的玩家（自己）
    exclude_friends: bool = False              # 排除 Cookie 账号的好友
    users: list = field(default_factory=list)  # 名单 [{"user_id", "name"}]，按 uid 排除
    # mutual_friends 类型：与 Cookie 账号的共同好友数满足比较条件
    operator: str = ">="
    count: int = 5
    limit_users: bool = False                  # 是否仅从指定名单(users)中筛选共同好友
    # language 类型：按个人资料里的语言代码筛选（如 ["jpn", "cmn"]），复用 mode ("any" / "all")
    languages: list = field(default_factory=list)
    display: str = DISPLAY_NAME                # 悬浮窗标签显示内容，见 DISPLAY_MODES
    extra: dict = field(default_factory=dict)  # 插件规则等自定义配置

    def get(self, key, default=None):
        if hasattr(self, key):
            val = getattr(self, key)
            return val if val is not None else default
        return self.extra.get(key, default)

    @classmethod
    def from_dict(cls, data):
        users = []
        for u in (data.get("users") or []):
            if isinstance(u, dict) and u.get("user_id"):
                users.append({"user_id": str(u["user_id"]), "name": str(u.get("name", ""))})
        try:
            count = int(data.get("count", 5))
        except (TypeError, ValueError):
            count = 5
        op = str(data.get("operator", ">="))
        if op not in OPERATORS:
            op = ">="

        langs = []
        seen_langs = set()
        for raw_lang in (data.get("languages") or []):
            code = normalize_language_code(raw_lang)
            if code and code not in seen_langs:
                seen_langs.add(code)
                langs.append(code)

        known_keys = {
            "id", "name", "type", "keywords", "mode", "pattern", "fields",
            "prompt", "min_bio_length", "color", "enabled", "exclude_self", "exclude_friends",
            "users", "operator", "count", "limit_users", "languages", "display",
        }
        extra = {k: v for k, v in data.items() if k not in known_keys}
        try:
            min_bio_length = max(0, int(data.get("min_bio_length", 0) or 0))
        except (TypeError, ValueError):
            min_bio_length = 0

        rule = cls(
            id=str(data.get("id") or ""),
            name=str(data.get("name") or t("common.unnamed_rule")),
            type=str(data.get("type") or KEYWORD).lower(),
            keywords=[str(k) for k in (data.get("keywords") or [])],
            mode="all" if data.get("mode") == "all" else "any",
            pattern=str(data.get("pattern") or ""),
            fields=[str(f) for f in (data.get("fields") or ["bio"]) if str(f) in ALL_FIELDS],
            prompt=str(data.get("prompt") or ""),
            min_bio_length=min_bio_length,
            color=_valid_color(data.get("color")),
            enabled=bool(data.get("enabled", True)),
            exclude_self=bool(data.get("exclude_self", False)),
            exclude_friends=bool(data.get("exclude_friends", False)),
            users=users,
            operator=op,
            count=count,
            limit_users=bool(data.get("limit_users", False)),
            languages=langs,
            display=(str(data.get("display")) if data.get("display") in DISPLAY_MODES
                     else DISPLAY_NAME),
            extra=extra,
        )
        if not rule.id:
            rule.id = "rule-" + hashlib.md5(
                json.dumps(data, ensure_ascii=False, sort_keys=True).encode("utf-8")
            ).hexdigest()[:8]
        if not rule.fields:
            rule.fields = ["bio"]
        return rule

    def to_dict(self):
        d = {
            "id": self.id, "name": self.name, "type": self.type,
            "keywords": self.keywords, "mode": self.mode, "pattern": self.pattern,
            "fields": self.fields, "prompt": self.prompt, "min_bio_length": self.min_bio_length,
            "color": self.color,
            "enabled": self.enabled,
            "exclude_self": self.exclude_self, "exclude_friends": self.exclude_friends,
            "users": self.users, "operator": self.operator, "count": self.count,
            "limit_users": self.limit_users, "languages": self.languages,
            "display": self.display,
        }
        if self.extra:
            d.update(self.extra)
        return d


def rule_hash(rule):
    """规则内容指纹（参与 LLM 缓存 key：改了规则文本就自动失效重算）。"""
    if rule.type == LLM:
        payload = {"type": LLM, "prompt": rule.prompt}
    elif rule.type == KEYWORD:
        payload = {"type": KEYWORD, "keywords": sorted(rule.keywords), "mode": rule.mode,
                   "fields": sorted(rule.fields)}
    elif rule.type == MUTUAL:
        payload = {"type": MUTUAL, "operator": rule.operator, "count": rule.count,
                   "limit_users": rule.limit_users,
                   "users": sorted(u.get("user_id", "") for u in rule.users)}
    elif rule.type == LANGUAGE:
        payload = {"type": LANGUAGE, "languages": sorted(rule.languages), "mode": rule.mode}
    else:
        payload = {"type": REGEX, "pattern": rule.pattern, "fields": sorted(rule.fields)}
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()[:16]


def fields_text(profile, fields):
    """取出要匹配的文本片段列表。"""
    texts = []
    for name in fields:
        value = profile.get(name)
        if name == "bioLinks":
            texts.extend(str(v) for v in (value or []))
        elif isinstance(value, list):
            texts.extend(str(v) for v in value)
        elif value:
            texts.append(str(value))
    return texts


def match_keyword(rule, profile):
    """返回命中的关键词列表（保留关键词原样大小写用于展示）；不符合则空列表。

    匹配用 casefold()，保证不区分大小写（比 lower() 覆盖更全的 Unicode 大小写折叠）。
    """
    texts = [t.casefold() for t in fields_text(profile, rule.fields)]
    kws = [(k.strip(), k.strip().casefold()) for k in rule.keywords if k.strip()]
    if not kws:
        return []
    if rule.mode == "all":
        hits = [orig for orig, folded in kws if any(folded in t for t in texts)]
        return hits if len(hits) == len(kws) else []
    return [orig for orig, folded in kws if any(folded in t for t in texts)]


def _regex_matches(rule, profile):
    """正则在所选字段里的全部命中，返回 [(完整匹配, 展示用文本)]，按展示文本去重（不区分大小写）。

    展示用文本：正则含捕获组且第 1 组有内容时取第 1 组，否则取完整匹配。
    非法正则返回空列表。
    """
    if not rule.pattern:
        return []
    try:
        compiled = re.compile(rule.pattern, re.IGNORECASE)
    except re.error:
        return []
    out, seen, empty_hit = [], set(), False
    for text in fields_text(profile, rule.fields):
        for m in compiled.finditer(text):
            full = m.group(0)
            shown = full
            if compiled.groups and m.group(1):
                shown = m.group(1)
            if not full:
                empty_hit = True
                continue
            key = shown.casefold()
            if key not in seen:
                seen.add(key)
                out.append((full, shown))
    if not out and empty_hit:
        out.append(("", ""))  # 只匹配到空串（如 a*）时仍视为命中，与旧行为一致
    return out


def match_regex(rule, profile):
    """返回命中的文本片段列表（去重）；不符合则空列表。"""
    return [full for full, _ in _regex_matches(rule, profile)]


def match_language(rule, profile):
    """按个人资料中的语言列表筛选，返回命中的语言展示名列表；不符合则空列表。"""
    targets = []
    seen = set()
    for raw in (getattr(rule, "languages", None) or []):
        code = normalize_language_code(raw)
        if code and code not in seen:
            seen.add(code)
            targets.append(code)
    if not targets:
        return []
    user_langs = set(extract_profile_languages(profile))
    if not user_langs:
        return []
    matched = [code for code in targets if code in user_langs]
    if rule.mode == "all":
        if len(matched) != len(targets):
            return []
    elif not matched:
        return []
    return [language_display_name(code) for code in matched]


def display_hits(rule, profile):
    """悬浮窗标签用的命中词：关键词为命中的词，正则为匹配文本（有捕获组取第 1 组），语言为命中的语言名。"""
    if rule.type == KEYWORD:
        return match_keyword(rule, profile)
    if rule.type == REGEX:
        return [shown for _, shown in _regex_matches(rule, profile) if shown]
    if rule.type == LANGUAGE:
        return match_language(rule, profile)
    return []


def format_hits(hits, max_hits=LABEL_MAX_HITS, max_chars=LABEL_MAX_CHARS):
    """命中词列表 -> 标签文本，如「猫娘、日语 +2」。

    在 max_chars 字数预算内尽量多列（最多 max_hits 个），放不下的折叠为「+N」，
    保证「+N」不会被悬浮窗截断吃掉（必要时截短第一个词）。
    """
    hits = [str(h).strip() for h in (hits or []) if str(h).strip()]
    if not hits:
        return ""
    sep = i18n.list_sep()
    shown = []
    for h in hits[:max_hits]:
        rest = len(hits) - len(shown) - 1
        suffix = " +%d" % rest if rest else ""
        candidate = sep.join(shown + [h]) + suffix
        if len(candidate) > max_chars:
            if shown:
                break
            if suffix:  # 第一个词就放不下「+N」：先截短它，保证 +N 可见
                h = h[:max(1, max_chars - len(suffix) - 1)] + "…"
        shown.append(h)
    text = sep.join(shown)
    if len(hits) > len(shown):
        text += " +%d" % (len(hits) - len(shown))
    return text


def chip_label(rule, hits=None, reason=""):
    """按规则的显示设置生成悬浮窗标签文字。

    hits：关键词/正则规则的命中词；reason：AI 规则的判断理由。
    没有可显示的命中内容时回退为规则名称。
    """
    name = rule.name
    mode = getattr(rule, "display", DISPLAY_NAME)
    if mode == DISPLAY_NAME or rule.type not in DISPLAY_TYPES:
        return name
    if rule.type == LLM:
        detail = str(reason or "").strip()
    elif mode == DISPLAY_HITS:
        detail = format_hits(hits)
    else:
        detail = format_hits(hits, max_chars=max(4, LABEL_MAX_CHARS - len(name) - 1))
    if not detail:
        return name
    if mode == DISPLAY_HITS:
        return detail
    return "%s%s%s" % (name, t("common.kv_sep"), detail)


def match_local(rule, profile):
    """本地规则统一入口，返回命中描述列表。"""
    if rule.type == KEYWORD:
        return match_keyword(rule, profile)
    if rule.type == REGEX:
        return match_regex(rule, profile)
    if rule.type == LANGUAGE:
        return match_language(rule, profile)
    return []


def rule_signature(rule):
    """规则内容指纹（不含 id 与启用状态）：内容完全相同才视为重复，导入去重用。"""
    return json.dumps({
        "name": rule.name, "type": rule.type,
        "keywords": sorted(rule.keywords), "mode": rule.mode,
        "pattern": rule.pattern, "fields": sorted(rule.fields),
        "prompt": rule.prompt, "min_bio_length": getattr(rule, "min_bio_length", 0),
        "color": rule.color,
        "exclude_self": rule.exclude_self, "exclude_friends": rule.exclude_friends,
        "users": sorted(u.get("user_id", "") for u in rule.users),
        "operator": rule.operator, "count": rule.count,
        "limit_users": getattr(rule, "limit_users", False),
        "languages": sorted(getattr(rule, "languages", None) or []),
        "display": getattr(rule, "display", DISPLAY_NAME),
    }, ensure_ascii=False, sort_keys=True)


def rules_payload(rules_dicts):
    """打包成导出文件载荷。"""
    return {"app": "vrchat-profile-check", "kind": "rules", "version": 1,
            "count": len(rules_dicts), "rules": rules_dicts}


def load_rules_payload(data):
    """解析导入文件内容（接受导出载荷或裸数组）。

    返回 (Rule 列表, 无效/不完整条数)。缺必需内容（关键词/正则/判断要求/语言为空、
    排除规则一个条件都没选）的算无效。
    """
    entries = data.get("rules") if isinstance(data, dict) else data
    if not isinstance(entries, list):
        return [], 0
    rules, skipped = [], 0
    for entry in entries:
        if not isinstance(entry, dict):
            skipped += 1
            continue
        rule = Rule.from_dict(entry)
        if rule.type not in (KEYWORD, REGEX, LLM, EXCLUDE, MUTUAL, LANGUAGE) or not rule.name:
            skipped += 1
            continue
        if ((rule.type == KEYWORD and not rule.keywords)
                or (rule.type == REGEX and not rule.pattern)
                or (rule.type == LLM and not rule.prompt)
                or (rule.type == LANGUAGE and not rule.languages)
                or (rule.type == EXCLUDE and not rule.exclude_self
                    and not rule.exclude_friends and not rule.users)):
            skipped += 1
            continue
        rules.append(rule)
    return rules, skipped
