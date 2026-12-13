"""自检测试：python main.py --check
覆盖 日志解析 / 规则匹配 / 缓存 / LLM输出解析 / 完整扫描流水线（假数据），不联网。
"""
import os
import shutil
import sys
import tempfile
import threading
import time

import config as config_mod
import rules as rules_mod
from rules import Rule, load_rules_payload, rule_signature, rules_payload, compare_count
from vrchat_log import parse_line
import vrchat_log
from cache_store import CacheStore
from llm_matcher import extract_json
from matcher import Matcher
from trust import user_trust

PASS = 0
FAIL = 0


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  [通过] %s" % name)
    else:
        FAIL += 1
        print("  [失败] %s %s" % (name, detail))


def test_log_parsing():
    print("== 日志解析 ==")
    join_with_id = ("2024.01.01 12:34:56 Log        -  [Behaviour] OnPlayerJoined "
                    "TestUser (usr_00000000-0000-0000-0000-000000000000)")
    ev = parse_line(join_with_id)
    check("OnPlayerJoined 带usr id", ev == {"kind": "join", "name": "TestUser",
          "user_id": "usr_00000000-0000-0000-0000-000000000000", "time": "2024.01.01 12:34:56"}, repr(ev))

    ev = parse_line("2024.01.01 12:34:56 Log        -  [NetworkManager] OnPlayerJoined Rize♡")
    check("OnPlayerJoined 无id/unicode名", ev and ev["kind"] == "join" and ev["name"] == "Rize♡"
          and ev["user_id"] == "", repr(ev))

    ev = parse_line("2024.01.01 12:34:56 Log        -  [Behaviour] OnPlayerLeft Rize♡ (usr_aaaa-bbbb)")
    check("OnPlayerLeft", ev and ev["kind"] == "leave" and ev["user_id"] == "usr_aaaa-bbbb", repr(ev))

    check("OnPlayerLeftRoom 应忽略",
          parse_line("2024.01.01 12:34:56 Log        -  [Behaviour] OnPlayerLeftRoom") is None)
    check("OnPlayerJoined:Unnamed 应忽略",
          parse_line("2024.01.01 12:34:56 Log        -  [Behaviour] OnPlayerJoined:Unnamed") is None)

    ev = parse_line("2024.01.01 12:34:56 Log        -  [Behaviour] Joining "
                    "wrld_4432ea9b-729c-46e3-8eaf-846aa0a37fdd:67646~region(jp)~nonce(ABC)")
    check("Joining 新格式", ev and ev["kind"] == "world"
          and ev["world_id"] == "wrld_4432ea9b-729c-46e3-8eaf-846aa0a37fdd", repr(ev))

    check("Joining or Creating Room 应忽略",
          parse_line("2024.01.01 12:34:56 Log        -  [RoomManager] Joining or Creating Room: VRChat Home") is None)

    ev = parse_line("2024.01.01 12:34:56 Log        -  [Behaviour] Entering Room: VRChat Home")
    check("Entering Room 世界名", ev and ev["kind"] == "world_name" and ev["name"] == "VRChat Home", repr(ev))

    ev = parse_line("2026.11.30 02:29:08 Debug      -  [Behaviour] OnLeftRoom")
    check("OnLeftRoom 离开房间", ev and ev["kind"] == "left_room", repr(ev))
    check("OnLeftRoom 堆栈行应忽略",
          parse_line("  at ABC.OnLeftRoom () [0x00000] in <00000000000000000000000000000000>:0 ") is None)

    ev = parse_line('2024.01.01 12:34:56 Log        -  [Player] Initialized PlayerAPI "TestUser" is local')
    check("本地玩家识别", ev and ev["kind"] == "local" and ev["name"] == "TestUser", repr(ev))

    ev = parse_line("2024.01.01 12:34:56 Log        -  [API] User Authenticated: foo (usr_abc123)")
    check("User Authenticated", ev and ev["kind"] == "local" and ev["user_id"] == "usr_abc123", repr(ev))

    ev = parse_line("2026.12.08 02:16:49 Debug      -  [Authentication - XXX] Preforming post login checks for takodeo (usr_f3b2c26a)")
    check("新版 post login checks(Preforming) 识别本地玩家",
          ev and ev["kind"] == "local" and ev["name"] == "takodeo" and ev["user_id"] == "usr_f3b2c26a", repr(ev))

    ev = parse_line("2026.12.08 02:16:49 Debug      -  [Authentication] Performing post login checks for bar (usr_def456)")
    check("新版 post login checks(Performing) 识别本地玩家",
          ev and ev["kind"] == "local" and ev["name"] == "bar" and ev["user_id"] == "usr_def456", repr(ev))

    # 即使缺少登录行、仅收到 OnPlayerJoined + Initialized PlayerAPI "..." is local，也要反查补全 _local_uid 并排除自己
    tmpdir = tempfile.mkdtemp()
    try:
        cfg_l = config_mod.Config(os.path.join(tmpdir, "c.json"))
        cfg_l.set([{"id": "k1", "name": "计科", "type": "keyword", "keywords": ["计科"], "enabled": True}], "rules")
        cache_l = CacheStore(os.path.join(tmpdir, "c.db"))
        class _SelfAPI:
            configured = True
            def get_profile(self, uid):
                return {"id": uid, "displayName": "SelfUser", "bio": "计科测试", "bioLinks": []}
        m_l = Matcher(cfg_l, cache_l, api=_SelfAPI())
        m_l.handle_log_event({"kind": "world", "location": "wrld_1:1~region(jp)", "world_id": "wrld_1", "time": "2026.12.08 02:17:00"})
        m_l.handle_log_event({"kind": "join", "name": "SelfUser", "user_id": "usr_self_only", "time": "2026.12.08 02:17:06"})
        m_l.handle_log_event({"kind": "local", "name": "SelfUser", "user_id": "", "time": "2026.12.08 02:17:06"})
        m_l.run_scan()
        check("仅靠 PlayerAPI is local 也能反查补全 _local_uid 并排除自己",
              m_l._local_uid == "usr_self_only" and "usr_self_only" in m_l._compute_excluded()
              and "usr_self_only" not in m_l._matches)
        roster_l = m_l.get_roster()
        check("房间状态表将反查出的本地玩家标为「本机」",
              any(e["user_id"] == "usr_self_only" and e["status"] == "本机" for e in roster_l), repr(roster_l))
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)

    check("普通日志应忽略",
          parse_line("2024.01.01 12:34:56 Log        -  [SaveSystem] Save data") is None)


def test_rules():
    print("== 规则匹配 ==")
    profile = {"bio": "I love VRChat! 日语勉強中", "bioLinks": ["https://x.com/foo"],
               "displayName": "Test", "tags": ["system_trust_veteran"]}
    rule = Rule.from_dict({"name": "r1", "type": "keyword", "keywords": ["日语", "english"], "mode": "any"})
    check("关键词 any 命中", rules_mod.match_keyword(rule, profile) == ["日语"])
    rule_all = Rule.from_dict({"name": "r2", "type": "keyword", "keywords": ["日语", "english"], "mode": "all"})
    check("关键词 all 未全中", rules_mod.match_keyword(rule_all, profile) == [])
    rule_links = Rule.from_dict({"name": "r3", "type": "regex",
                                 "pattern": r"(?:twitter|x)\.com/[A-Za-z0-9_]+", "fields": ["bio", "bioLinks"]})
    check("正则匹配链接", rules_mod.match_regex(rule_links, profile) == ["x.com/foo"])
    rule_tags = Rule.from_dict({"name": "r4", "type": "keyword", "keywords": ["veteran"], "fields": ["tags"]})
    check("关键词匹配tags", rules_mod.match_keyword(rule_tags, profile) == ["veteran"])
    h1, h2 = rules_mod.rule_hash(rule), rules_mod.rule_hash(rule)
    check("规则哈希稳定", h1 == h2)
    h3 = rules_mod.rule_hash(Rule.from_dict({"name": "r1", "type": "keyword", "keywords": ["别的"]}))
    check("规则内容不同哈希不同", h1 != h3)

    # 大小写不敏感
    profile_ci = {"bio": "I love VRChat! Japanese learner and straße fan", "bioLinks": []}
    rule_ci = Rule.from_dict({"name": "ci", "type": "keyword",
                              "keywords": ["JAPANESE", "VrChAt", "STRASSE", "没有的词"]})
    hits = rules_mod.match_keyword(rule_ci, profile_ci)
    check("关键词不区分大小写", hits == ["JAPANESE", "VrChAt", "STRASSE"], repr(hits))
    check("命中回显保留原样大小写", hits and hits[0] == "JAPANESE")
    rule_ci_all = Rule.from_dict({"name": "ci2", "type": "keyword",
                                  "keywords": ["jApAnEsE", "vRcHaT"], "mode": "all"})
    check("all模式不区分大小写", rules_mod.match_keyword(rule_ci_all, profile_ci) == ["jApAnEsE", "vRcHaT"])
    rule_case_dup = Rule.from_dict({"name": "dup", "type": "keyword", "keywords": ["  VRChat "]})
    check("关键词带空格也可命中", rules_mod.match_keyword(rule_case_dup, profile_ci) == ["VRChat"])
    check("规则颜色字段保留", Rule.from_dict(
        {"name": "c", "type": "keyword", "keywords": ["x"], "color": "#8CFF5C"}).color == "#8cff5c")
    check("非法颜色被清空", Rule.from_dict(
        {"name": "c", "type": "keyword", "keywords": ["x"], "color": "notacolor"}).color == "")
    check("无颜色默认自动取色", Rule.from_dict(
        {"name": "c", "type": "keyword", "keywords": ["x"]}).color == "")


    # 悬浮窗标签显示内容
    from overlay import chip_text
    check("显示方式默认是规则名称", Rule.from_dict({"name": "c", "type": "keyword"}).display == "name")
    check("非法显示方式回退为规则名称",
          Rule.from_dict({"name": "c", "type": "keyword", "display": "bogus"}).display == "name")
    check("显示方式随 to_dict 保存",
          Rule.from_dict({"name": "c", "type": "regex", "display": "hits"}).to_dict()["display"] == "hits")
    kw = {"name": "语言", "type": "keyword", "keywords": ["日语", "VRCHAT", "没有"]}
    hits = rules_mod.display_hits(Rule.from_dict(kw), profile)
    check("关键词标签命中词", hits == ["日语", "VRCHAT"], repr(hits))
    check("名称模式标签为规则名", rules_mod.chip_label(Rule.from_dict(kw), hits=hits) == "语言")
    check("命中词模式标签", rules_mod.chip_label(
        Rule.from_dict(dict(kw, display="hits")), hits=hits) == "日语、VRCHAT")
    check("名称+命中词模式标签", rules_mod.chip_label(
        Rule.from_dict(dict(kw, display="name_hits")), hits=hits) == "语言：日语、VRCHAT")
    check("命中词超过 3 个折叠为 +N",
          rules_mod.format_hits(["a", "b", "c", "d", "e"]) == "a、b、c +2")
    check("字数预算不够时提前折叠且 +N 不被截断",
          rules_mod.format_hits(["日语", "日本語", "Japanese", "英语"]) == "日语、日本語 +2",
          repr(rules_mod.format_hits(["日语", "日本語", "Japanese", "英语"])))
    lbl = rules_mod.chip_label(Rule.from_dict({"name": "社交账号", "type": "regex", "display": "name_hits"}),
                               hits=["alice_vrc", "alice_alt"])
    check("名称+命中词超长时 +N 仍完整", lbl.endswith("+1") and len(lbl) <= rules_mod.LABEL_MAX_CHARS, repr(lbl))
    check("无命中词时回退规则名", rules_mod.chip_label(
        Rule.from_dict(dict(kw, display="hits")), hits=[]) == "语言")
    rx = Rule.from_dict({"name": "语", "type": "regex", "pattern": r"(日|英)语", "display": "hits"})
    p2 = {"bio": "会日语和英语，日语更好"}
    check("正则返回全部不同匹配", rules_mod.match_regex(rx, p2) == ["日语", "英语"],
          repr(rules_mod.match_regex(rx, p2)))
    check("正则含捕获组时标签取第 1 组", rules_mod.display_hits(rx, p2) == ["日", "英"],
          repr(rules_mod.display_hits(rx, p2)))
    rx_empty = Rule.from_dict({"name": "e", "type": "regex", "pattern": r"z*"})
    check("仅匹配空串的正则仍算命中", rules_mod.match_regex(rx_empty, {"bio": "abc"}) == [""])
    llm = Rule.from_dict({"name": "猫", "type": "llm", "prompt": "x", "display": "hits"})
    check("AI 规则命中词模式显示理由", rules_mod.chip_label(llm, reason="简介说喜欢猫") == "简介说喜欢猫")
    check("AI 规则显示方式不影响缓存键", rules_mod.rule_hash(llm) == rules_mod.rule_hash(
        Rule.from_dict({"name": "猫", "type": "llm", "prompt": "x"})))
    check("悬浮窗标签用 label", chip_text({"name": "语言", "label": "日语、VRCHAT"}) == "日语、VRCHAT")
    check("悬浮窗标签无 label 用名称", chip_text({"name": "语言"}) == "语言")
    check("悬浮窗自定义标签按 16 字截断",
          chip_text({"name": "n", "label": "一" * 20}) == "一" * 16 + "…")


def test_trust_levels():
    print("== 信任等级（VRCX 映射） ==")
    name, color, sort = user_trust([])
    check("无tag = Visitor", name == "Visitor" and color == "#CCCCCC" and sort == 1, "%s/%s" % (name, color))
    name, color, _ = user_trust(["system_trust_basic"])
    check("basic = New User 蓝", name == "New User" and color == "#1778FF")
    name, color, _ = user_trust(["system_trust_known"])
    check("known = User 绿", name == "User" and color == "#2BCF5C")
    name, color, _ = user_trust(["system_trust_trusted"])
    check("trusted = Known User 橙", name == "Known User" and color == "#FF7B42")
    # veteran 标签已被 VRChat 淘汰：存量账号显示为 Trusted User（紫色），不再显示 Veteran
    name, color, sort = user_trust(["system_trust_veteran"])
    check("veteran(淘汰) 显示为 Trusted User 紫", name == "Trusted User" and color == "#B18FFF" and sort == 5)
    name, color, _ = user_trust(["system_trust_basic"], "developer")
    check("开发者红色覆盖", color == "#FF2626")
    name, color, _ = user_trust(["system_troll", "system_trust_trusted"])
    check("troll 颜色覆盖", color == "#782F2F")
    name, _, _ = user_trust(None)
    check("tags为None不崩溃", name == "Visitor")


def test_exclude_mutual_rules():
    print("== 排除/共同好友规则 ==")
    # 运算符
    check(">= 运算符", compare_count(">=", 5, 5) and not compare_count(">=", 4, 5))
    check("> 运算符", compare_count(">", 6, 5) and not compare_count(">", 5, 5))
    check("= 运算符", compare_count("=", 5, 5) and not compare_count("=", 6, 5))
    check("<= 运算符", compare_count("<=", 5, 5) and compare_count("<=", 4, 5))
    check("< 运算符", compare_count("<", 4, 5) and not compare_count("<", 5, 5))
    check("非法输入 False", not compare_count(">=", None, 5) and not compare_count(">=", "abc", 5))

    rule = Rule.from_dict({"name": "排", "type": "exclude", "exclude_self": True,
                           "exclude_friends": True,
                           "users": [{"user_id": "usr_abc", "name": "某人"}, "坏条目"]})
    check("排除规则解析", rule.exclude_self and rule.exclude_friends
          and rule.users == [{"user_id": "usr_abc", "name": "某人"}])
    check("排除规则无uid条目被丢弃", len(rule.users) == 1)
    mrule = Rule.from_dict({"name": "共", "type": "mutual_friends", "operator": "le", "count": "7"})
    check("共同好友规则解析+非法运算符回退", mrule.operator == ">=" and mrule.count == 7)
    mrule2 = Rule.from_dict({"name": "共2", "type": "mutual_friends", "operator": "<=", "count": "x"})
    check("共同好友数量非法回退默认5", mrule2.operator == "<=" and mrule2.count == 5)
    check("规则to_dict往返", Rule.from_dict(rule.to_dict()).users == rule.users)
    mrule_limit = Rule.from_dict({"name": "共3", "type": "mutual_friends", "limit_users": True,
                                  "users": [{"user_id": "usr_tgt", "name": "Target"}]})
    check("共同好友限定名单解析", mrule_limit.limit_users is True and len(mrule_limit.users) == 1)
    check("共同好友限定名单to_dict往返", Rule.from_dict(mrule_limit.to_dict()).limit_users is True)

    # 导入导出：排除/共同好友是合法类型；排除规则一个条件都没选算无效
    ok, skipped = load_rules_payload([
        {"name": "排", "type": "exclude", "exclude_self": True},
        {"name": "空排", "type": "exclude"},
        {"name": "共", "type": "mutual_friends"},
    ])
    check("导入支持排除/共同好友", len(ok) == 2 and skipped == 1, "%d/%d" % (len(ok), skipped))


def test_cache():
    print("== 缓存 ==")
    tmpdir = tempfile.mkdtemp()
    try:
        store = CacheStore(os.path.join(tmpdir, "t.db"))
        store.put_profile("usr_x", {"displayName": "X", "bio": "hello"})
        profile, fetched_at = store.get_profile("usr_x")
        check("简介缓存读写", profile == {"displayName": "X", "bio": "hello"} and fetched_at > 0)
        store.put_llm("k1", {"match": True, "reason": "r"})
        check("LLM缓存读写", store.get_llm("k1") == {"match": True, "reason": "r"})
        check("LLM缓存未命中", store.get_llm("k2") is None)
        store.put_llm("k1", {"match": False, "reason": "r2"})
        check("LLM缓存覆盖", store.get_llm("k1")["match"] is False)
        store.clear_llm()
        check("LLM缓存清空", store.get_llm("k1") is None)

        # 简介缓存：按获取时间判断有效期（读取不续期），过期后不从 DB 自动清除
        import time as _time
        store = CacheStore(os.path.join(tmpdir, "t2.db"))
        store.put_profile("usr_a", {"displayName": "A"}, max_age_seconds=3600)
        _, ts1 = store.get_profile("usr_a")
        _, ts2 = store.get_profile("usr_a")
        check("简介缓存读取不续期", ts1 == ts2)
        expired_ts = _time.time() - 7200
        store._conn.execute(
            "UPDATE profiles SET fetched_at = ? WHERE user_id = 'usr_a'",
            (expired_ts,),
        )
        store._conn.commit()
        store.put_profile("usr_b", {"displayName": "B"}, max_age_seconds=3600)
        a_prof, a_ts = store.get_profile("usr_a")
        check("过期简介保留在DB不被自动清除", a_prof == {"displayName": "A"} and abs(a_ts - expired_ts) < 1.0)
        check("未过期的简介保留", store.get_profile("usr_b")[0] is not None)

        # LLM 结果缓存：按数量上限 LRU（命中即续期）
        store.put_llm("k1", {"match": True}, max_count=3)
        _time.sleep(0.02)
        store.put_llm("k2", {"match": True}, max_count=3)
        _time.sleep(0.02)
        store.put_llm("k3", {"match": True}, max_count=3)
        _time.sleep(0.02)
        store.get_llm("k1")  # 命中 k1 → 续期
        _time.sleep(0.02)
        store.put_llm("k4", {"match": True}, max_count=3)
        check("LLM缓存超限淘汰最久未用", store.get_llm("k2") is None)
        check("LLM缓存命中过的保留", store.get_llm("k1") is not None)
        check("LLM缓存其余保留", store.get_llm("k3") is not None and store.get_llm("k4") is not None)

        # 共同好友数缓存
        store.put_mutual_count("me", "usr_a", 7)
        count, fetched_at = store.get_mutual_count("me", "usr_a")
        check("共同好友缓存读写", count == 7 and fetched_at > 0)
        check("共同好友缓存未命中", store.get_mutual_count("me", "usr_b") == (None, 0.0))
        store.put_mutual_count("me", "usr_a", 9)
        check("共同好友缓存覆盖", store.get_mutual_count("me", "usr_a")[0] == 9)
        check("不同me键隔离", store.get_mutual_count("other", "usr_a") == (None, 0.0))
        # 共同好友列表缓存
        store.put_mutual_friends("me", "usr_a", [{"id": "f1", "displayName": "F1"}])
        flist, fat = store.get_mutual_friends("me", "usr_a")
        check("共同好友列表缓存读写", flist == [{"id": "f1", "displayName": "F1"}] and fat > 0)
        check("共同好友列表缓存未命中", store.get_mutual_friends("me", "usr_b") == (None, 0.0))
        store.put_mutual_friends("me", "usr_a", [{"id": "f2", "displayName": "F2"}])
        check("共同好友列表缓存覆盖", store.get_mutual_friends("me", "usr_a")[0] == [{"id": "f2", "displayName": "F2"}])
        store.put_profile("usr_z", {"displayName": "Z"})
        store.clear_profiles()
        check("清空简介缓存连共同好友一起清", store.get_mutual_count("me", "usr_a") == (None, 0.0)
              and store.get_mutual_friends("me", "usr_a") == (None, 0.0)
              and store.get_profile("usr_z")[0] is None)
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def test_extract_json():
    print("== LLM 输出解析 ==")
    text = '好的，以下是结果：\n```json\n{"results": [{"id": "u1", "match": true, "reason": "x"}]}\n```'
    obj = extract_json(text)
    check("围栏JSON解析", obj and obj["results"][0]["id"] == "u1", repr(obj))
    obj = extract_json('垃圾输出 {"results": []} 结束')
    check("夹带JSON解析", obj == {"results": []}, repr(obj))
    check("无JSON返回None", extract_json("完全不是json") is None)


def test_pipeline():
    print("== 完整流水线（假数据） ==")
    tmpdir = tempfile.mkdtemp()
    try:
        cfg_path = os.path.join(tmpdir, "config.json")
        cfg = config_mod.Config(cfg_path)
        cfg.set([
            {"id": "kw", "name": "日语学习者", "type": "keyword", "keywords": ["日语", "日本語"],
             "mode": "any", "color": "#8cff5c"},
            {"id": "re", "name": "X链接", "type": "regex", "pattern": r"(?:twitter|x)\.com/\w+",
             "fields": ["bio", "bioLinks"]},
            {"id": "llm1", "name": "创作者", "type": "llm", "prompt": "判断是否创作者"},
        ], "rules")
        cfg.set("", "cookies", "auth")

        from cache_store import CacheStore
        import demo
        cache = CacheStore(os.path.join(tmpdir, "cache.db"))
        matcher = Matcher(cfg, cache, api=None)
        demo.setup(matcher, cfg)
        events = []
        matcher.sinks.append(events.append)
        matcher.start()

        deadline = time.time() + 25
        while time.time() < deadline:
            with matcher._lock:
                matches = {m["user_id"]: m for m in matcher._matches.values()}
            names = {m["name"] for m in matches.values()}
            if {"星野くるみ", "Jack_Miller", "Alice", "Bob_Builder", "Diana"} <= names:
                break
            time.sleep(0.2)

        check("关键词规则命中(日语学习者)", {"星野くるみ", "Jack_Miller"} <= names, str(names))
        check("正则规则命中(X链接)", "Alice" in names, str(names))
        check("LLM规则命中(创作者)", {"Bob_Builder", "Diana"} <= names, str(names))
        check("不匹配的人未出现", "Charlie" not in names and "Eve" not in names, str(names))
        check("本地玩家未参与匹配", len(names) == 5, str(names))

        rule_names = {r["name"] for r in matches[
            "usr_dddddddd-1111-2222-3333-444444444444"]["rules"]}
        check("同人可命中多条规则", rule_names == {"创作者"}, str(rule_names))

        # 状态表：实例内所有人都在列（含零命中的）
        roster = matcher.get_roster()
        roster_names = [e["name"] for e in roster]
        check("状态表包含全部玩家", len(roster) == 7, str(roster_names))
        check("零命中的玩家也在状态表", any(
            e["name"] == "Charlie" and not e["rules"] for e in roster), str(roster))
        check("命中的玩家带规则", any(
            e["name"] == "Alice" and e["rules"] for e in roster), str(roster))
        check("已检测状态标注", any(e["status"] == "已检测" for e in roster),
              str([e["status"] for e in roster]))
        check("规则颜色透传到命中结果", matches[
            "usr_aaaaaaaa-1111-2222-3333-444444444444"]["rules"][0].get("color") == "#8cff5c",
            str(matches["usr_aaaaaaaa-1111-2222-3333-444444444444"]["rules"]))
        check("状态表带简介且无换行", any(
            e["name"] == "Bob_Builder" and "Blender" in e["bio"] and chr(10) not in e["bio"]
            for e in roster), str([e.get("bio", "")[:20] for e in roster]))

        # 离开事件应把 Eve 相关内容清掉（Eve 本来就没匹配），换 Jack 离开验证
        with matcher._lock:
            before = len(matcher._players)
        matcher.handle_log_event({"kind": "leave", "name": "Jack_Miller",
                                  "user_id": "usr_bbbbbbbb-1111-2222-3333-444444444444"})
        time.sleep(0.5)
        with matcher._lock:
            after = len(matcher._players)
        check("离开事件减少玩家数", after == before - 1, "%d->%d" % (before, after))

        # 缓存验证：第二次扫描不应再调用 FakeAPI（记录调用次数）
        calls = {"n": 0}
        real_get = matcher.api.get_profile

        def counting_get(uid):
            calls["n"] += 1
            return real_get(uid)

        matcher.api.get_profile = counting_get
        matcher.handle_log_event({"kind": "join", "name": "Charlie",
                                  "user_id": "usr_eeeeeeee-1111-2222-3333-444444444444"})
        time.sleep(4)
        check("缓存生效：老玩家未重新请求API", calls["n"] <= 1, str(calls["n"]))

        # LLM 结果缓存：同简介重复扫描不再调用大模型
        calls_llm = {"n": 0}
        orig_chunk = matcher.llm._match_chunk_with_fallback

        def counting_chunk(rule, chunk):
            calls_llm["n"] += 1
            return orig_chunk(rule, chunk)

        matcher.llm._match_chunk_with_fallback = counting_chunk
        matcher.handle_log_event({"kind": "join", "name": "Diana",
                                  "user_id": "usr_ffffffff-1111-2222-3333-444444444444"})
        time.sleep(4)
        check("LLM结果已落库：重扫不再调用大模型", calls_llm["n"] == 0, str(calls_llm["n"]))

        matched_events = [e for e in events if e.get("type") == "matches"]
        status_events = [e for e in events if e.get("type") == "status"]
        check("输出了matches事件", len(matched_events) >= 3, str(len(matched_events)))
        check("输出了status事件", len(status_events) >= 3, str(len(status_events)))
        matcher.stop()
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def test_pipeline_exclusion():
    print("== 排除与共同好友流水线（假数据） ==")
    tmpdir = tempfile.mkdtemp()
    try:
        cfg_path = os.path.join(tmpdir, "config.json")
        cfg = config_mod.Config(cfg_path)
        cfg.set([
            {"id": "kw", "name": "关键词", "type": "keyword",
             "keywords": ["日语", "日本語", "做模型"], "mode": "any"},
            {"id": "re", "name": "X链接", "type": "regex",
             "pattern": r"(?:twitter|x)\.com/\w+", "fields": ["bio", "bioLinks"]},
            # Alice 是 Cookie 账号好友（demo.FakeAPI.get_friends），应被好友排除；
            # Bob 在名单里，应被名单排除 —— 即使他们命中上面的正向规则
            {"id": "ex", "name": "排除", "type": "exclude", "exclude_self": True,
             "exclude_friends": True,
             "users": [{"user_id": "usr_dddddddd-1111-2222-3333-444444444444",
                        "name": "Bob_Builder"}]},
            # Charlie 假数据共同好友 10 个（≥5 命中），Jack 2 个（不命中）
            {"id": "mu", "name": "共同好友", "type": "mutual_friends",
             "operator": ">=", "count": 5},
            # 指定名单筛选共同好友：Charlie 共同好友含 Alice 和 Bob（≥2 命中），Jack 只有 Alice（不命中）
            {"id": "mu_lim", "name": "限定共同好友", "type": "mutual_friends",
             "operator": ">=", "count": 2, "limit_users": True,
             "users": [{"user_id": "usr_cccccccc-1111-2222-3333-444444444444", "name": "Alice"},
                       {"user_id": "usr_dddddddd-1111-2222-3333-444444444444", "name": "Bob"}]},
        ], "rules")
        cfg.set("", "cookies", "auth")

        from cache_store import CacheStore
        import demo
        cache = CacheStore(os.path.join(tmpdir, "cache.db"))
        matcher = Matcher(cfg, cache, api=None)
        demo.setup(matcher, cfg)
        matcher.start()

        deadline = time.time() + 30
        names = set()
        while time.time() < deadline:
            with matcher._lock:
                matches = {m["user_id"]: m for m in matcher._matches.values()}
            names = {m["name"] for m in matches.values()}
            if "Charlie" in names and not matcher._scanning:
                break
            time.sleep(0.2)

        check("好友排除：Alice 命中正则但被排除", "Alice" not in names, str(names))
        check("名单排除：Bob 被排除", "Bob_Builder" not in names, str(names))
        check("排除不影响其他人：星野/Jack 仍命中关键词",
              {"星野くるみ", "Jack_Miller"} <= names, str(names))
        check("共同好友≥5：Charlie 命中", "Charlie" in names, str(names))
        jack_rules = {r["name"] for r in matches[
            "usr_bbbbbbbb-1111-2222-3333-444444444444"]["rules"]} if \
            "usr_bbbbbbbb-1111-2222-3333-444444444444" in matches else set()
        check("共同好友<5：Jack 只有关键词命中", "共同好友" not in jack_rules and "限定共同好友" not in jack_rules, str(jack_rules))
        charlie_rules = {r["name"]: r.get("reason", "") for r in matches[
            "usr_eeeeeeee-1111-2222-3333-444444444444"]["rules"]} if \
            "usr_eeeeeeee-1111-2222-3333-444444444444" in matches else {}
        check("共同好友理由带数量", charlie_rules.get("共同好友") == "共同好友 10 人",
              str(charlie_rules))
        check("限定共同好友≥2：Charlie 命中", "限定共同好友" in charlie_rules, str(charlie_rules))
        check("限定共同好友理由只显示人数不含人名",
              charlie_rules.get("限定共同好友") == "指定共同好友 2 人", str(charlie_rules))
        check("自己永远被排除", "DemoLocalUser" not in names)

        # 好友列表已加载且来源正确
        with matcher._lock:
            friends = dict(matcher._friends)
        check("好友列表已加载", "usr_cccccccc-1111-2222-3333-444444444444" in friends, str(friends))
        # 共同好友数已按 (me, uid) 落库
        count, fetched_at = cache.get_mutual_count(
            "usr_11111111-1111-1111-1111-111111111111",
            "usr_eeeeeeee-1111-2222-3333-444444444444")
        check("共同好友数已缓存", count == 10 and fetched_at > 0, str((count, fetched_at)))

        # 状态表：被排除的玩家显示"已排除"
        roster = matcher.get_roster()
        status_by_name = {e["name"]: e["status"] for e in roster}
        check("状态表标注已排除",
              status_by_name.get("Alice") == "已排除" and status_by_name.get("Bob_Builder") == "已排除",
              str(status_by_name))

        # 共同好友数缓存生效：重扫不再调用 mutual 接口
        calls = {"n": 0}
        real_mutual = matcher.api.get_mutual_counts

        def counting_mutual(uid):
            calls["n"] += 1
            return real_mutual(uid)

        matcher.api.get_mutual_counts = counting_mutual
        matcher.handle_log_event({"kind": "join", "name": "Diana",
                                  "user_id": "usr_ffffffff-1111-2222-3333-444444444444"})
        time.sleep(4)
        check("共同好友缓存生效：重扫不重复调用", calls["n"] <= 1, str(calls["n"]))
        matcher.stop()
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def test_config_backup():
    print("== 配置备份与恢复 ==")
    tmpdir = tempfile.mkdtemp()
    try:
        p = os.path.join(tmpdir, "config.json")
        my_rules = [{"id": "mine", "name": "我的规则", "type": "keyword", "keywords": ["测试词"]}]
        cfg = config_mod.Config(p)
        cfg.set(my_rules, "rules")

        # 场景1：config.json 被误删 -> 重启自动恢复规则
        os.remove(p)
        cfg2 = config_mod.Config(p)
        got = cfg2.get("rules")
        check("config 被删后自动恢复规则", got and got[0]["name"] == "我的规则", repr(got))

        # 场景2：config.json 损坏 -> 自动恢复
        cfg2.set([{"id": "mine2", "name": "第二版规则", "type": "keyword", "keywords": ["y"]}], "rules")
        with open(p, "w", encoding="utf-8") as f:
            f.write("{这不是JSON")
        cfg3 = config_mod.Config(p)
        got = cfg3.get("rules")
        check("config 损坏后自动恢复规则", got and got[0]["name"] == "第二版规则", repr(got))
        check("损坏文件被留档", any("corrupt" in n for n in os.listdir(tmpdir)))

        # 场景3：全新目录（无备份）-> 生成默认配置
        p2 = os.path.join(tmpdir, "fresh", "config.json")
        cfg4 = config_mod.Config(p2)
        check("无备份时生成默认配置", isinstance(cfg4.get("rules"), list) and cfg4.get("rules"))

        # 场景4：每日快照保留 7 天
        cfg4.set("x", "ui", "alpha")
        snaps = [n for n in os.listdir(cfg4.backup_dir) if n.startswith("config-2")]
        check("每日快照存在", len(snaps) == 1, repr(snaps))
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def test_data_dir_properties():
    print("== 数据目录与衍生路径 ==")
    tmpdir = tempfile.mkdtemp()
    try:
        target = os.path.join(tmpdir, "target")
        os.makedirs(target, exist_ok=True)
        with open(os.path.join(target, "config.json"), "w", encoding="utf-8") as f:
            f.write('{"rules": [{"id": "m1", "name": "测试规则"}]}')

        # 验证 Config 实例仅基于指定/默认路径衍生目录，不理会其他位置
        cfg = config_mod.Config(os.path.join(target, "config.json"))
        check("Config.data_dir 正确指向目标目录", cfg.data_dir == target)
        check("Config.cache_path 对齐", cfg.cache_path == os.path.join(target, "cache.db"))
        check("Config.avatar_dir 对齐", cfg.avatar_dir == os.path.join(target, "cache", "avatars"))
        check("Config.backup_dir 对齐", cfg.backup_dir == os.path.join(target, "backups"))
        check("规则可正常读取", cfg.get("rules")[0]["name"] == "测试规则")

        # 验证默认配置项
        check("默认 overlay_max_rows 为 20", cfg.get("ui", "overlay_max_rows") == 20)

        # 验证默认 DATA_DIR 位于系统标准目录且不与源码目录重合
        default_dir = config_mod.get_default_data_dir()
        check("默认数据目录名称为 VRCSocialAssistant", os.path.basename(default_dir) == "VRCSocialAssistant")
        check("默认数据目录不在代码自身目录下", os.path.abspath(default_dir) != os.path.abspath(os.path.dirname(__file__)))
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def test_data_dir_migration():
    print("== 数据目录迁移 ==")
    from unittest.mock import patch
    tmpdir = tempfile.mkdtemp()
    try:
        old_dir = os.path.join(tmpdir, "VRCProfileRadar")
        new_dir = os.path.join(tmpdir, "VRCSocialAssistant")
        os.makedirs(os.path.join(old_dir, "cache", "avatars"), exist_ok=True)
        os.makedirs(os.path.join(old_dir, "backups"), exist_ok=True)
        with open(os.path.join(old_dir, "config.json"), "w", encoding="utf-8") as f:
            f.write('{"rules": [{"id": "old1", "name": "旧规则"}]}')
        with open(os.path.join(old_dir, "cache.db"), "wb") as f:
            f.write(b"SQLITE_DUMMY")
        with open(os.path.join(old_dir, "cache", "avatars", "u1.png"), "wb") as f:
            f.write(b"PNG_DUMMY")
        with open(os.path.join(old_dir, "backups", "config-latest.json"), "w", encoding="utf-8") as f:
            f.write('{"rules": []}')

        migrated = config_mod.migrate_legacy_data_dir(new_dir=new_dir, old_dir=old_dir)
        check("新目录不存在而旧目录存在时执行迁移", migrated is True)
        check("新目录包含 config.json", os.path.isfile(os.path.join(new_dir, "config.json")))
        check("新目录包含 cache.db", os.path.isfile(os.path.join(new_dir, "cache.db")))
        check("新目录包含头像缓存", os.path.isfile(os.path.join(new_dir, "cache", "avatars", "u1.png")))
        check("新目录包含 backups", os.path.isfile(os.path.join(new_dir, "backups", "config-latest.json")))
        check("旧目录保留不删", os.path.isdir(old_dir) and os.path.isfile(os.path.join(old_dir, "config.json")))

        # 用 Config 加载迁移后的新目录，规则完整保留
        cfg = config_mod.Config(os.path.join(new_dir, "config.json"))
        check("迁移后规则完整读取", cfg.get("rules") and cfg.get("rules")[0]["name"] == "旧规则")

        # 新目录已存在时不再覆盖
        cfg.set([{"id": "new1", "name": "新规则"}], "rules")
        migrated_again = config_mod.migrate_legacy_data_dir(new_dir=new_dir, old_dir=old_dir)
        check("新目录已存在时不重复迁移", migrated_again is False)
        cfg_reloaded = config_mod.Config(os.path.join(new_dir, "config.json"))
        check("新目录内容未被旧目录覆盖", cfg_reloaded.get("rules")[0]["name"] == "新规则")

        # 复制失败时抛出明确异常且不留下空配置目录
        fail_new = os.path.join(tmpdir, "VRCSocialAssistantFail")
        raised = False
        with patch("shutil.copytree", side_effect=OSError("模拟磁盘已满")):
            try:
                config_mod.migrate_legacy_data_dir(new_dir=fail_new, old_dir=old_dir)
            except config_mod.DataMigrationError as exc:
                raised = "迁移旧数据目录失败" in str(exc) and "模拟磁盘已满" in str(exc)
        check("复制失败抛出明确 DataMigrationError", raised)
        check("失败后不留下空的新目录", not os.path.exists(fail_new))
        check("失败后临时目录已清理", not any("migrating" in n for n in os.listdir(tmpdir)))
        check("失败后旧目录仍完好", os.path.isfile(os.path.join(old_dir, "config.json")))
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def test_overlay_logic():
    print("== 悬浮窗分列与匹配签名逻辑 ==")
    from overlay import Overlay
    # 验证匹配签名在内容相同/不同时的表现
    m1 = [{"user_id": "u1", "name": "A", "rules": [{"id": "r1", "name": "R1", "color": "#fff", "reason": "X"}]}]
    m2 = [{"user_id": "u1", "name": "A", "rules": [{"id": "r1", "name": "R1", "color": "#fff", "reason": "X"}]}]
    m3 = [{"user_id": "u1", "name": "A", "rules": [{"id": "r1", "name": "R1", "color": "#000", "reason": "X"}]}]
    s1 = Overlay._matches_signature(None, m1)
    s2 = Overlay._matches_signature(None, m2)
    s3 = Overlay._matches_signature(None, m3)
    check("相同匹配项签名一致", s1 == s2)
    check("不同匹配项签名不同", s1 != s3)

    # 验证多列切片逻辑
    items = list(range(45))
    max_rows = 20
    columns = [items[i:i + max_rows] for i in range(0, len(items), max_rows)]
    check("45 项按 20 行切分为 3 列", len(columns) == 3)
    check("第一列为 20 项", len(columns[0]) == 20)
    check("第二列为 20 项", len(columns[1]) == 20)
    check("第三列为 5 项", len(columns[2]) == 5)

    # 多行标签布局与按实际行数分列
    from overlay import chip_layout, split_columns, chip_lines_setting
    check("单行：3 个以内不折叠", chip_layout(3, 1) == ([3], 0))
    check("单行：5 个折叠 +2", chip_layout(5, 1) == ([3], 2))
    check("两行：5 个分 3+2 不折叠", chip_layout(5, 2) == ([3, 2], 0))
    check("两行：8 个分 3+3 折叠 +2", chip_layout(8, 2) == ([3, 3], 2))
    check("标签少时不额外占行", chip_layout(2, 3) == ([2], 0))
    check("无标签仍占 1 行", chip_layout(0, 2) == ([0], 0))
    check("按行数分列：一人多行不拆开", split_columns([2, 2, 1, 2], 4) == [[0, 1], [2, 3]])
    check("按行数分列：单行时与按人数一致",
          [len(c) for c in split_columns([1] * 45, 20)] == [20, 20, 5])
    check("单人行数超过列高时自成一列", split_columns([3, 1], 2) == [[0], [1]])

    class _Cfg:
        def __init__(self, v): self.v = v
        def get(self, *a, default=None): return self.v
    check("标签行数默认 1", chip_lines_setting(_Cfg(None)) == 1)
    check("标签行数上限 3", chip_lines_setting(_Cfg(9)) == 3)
    check("标签行数非法回退 1", chip_lines_setting(_Cfg("x")) == 1)

    # 验证任务栏窗口属性
    import tkinter as tk
    import ctypes
    root = tk.Tk()
    root.withdraw()
    tmpdir = tempfile.mkdtemp()
    ov = None
    try:
        tmp_cfg = config_mod.Config(os.path.join(tmpdir, "c.json"))
        tmp_cache = CacheStore(os.path.join(tmpdir, "c.db"))
        ov = Overlay(root, tmp_cfg, Matcher(tmp_cfg, tmp_cache), open_main=lambda: None, on_quit=lambda: None)
        check("悬浮窗标题明确", "悬浮窗" in ov.top.title())
        if hasattr(ctypes, "windll"):
            for _ in range(5):
                root.update()
                time.sleep(0.01)
            user32 = ctypes.windll.user32
            hwnd = user32.GetParent(ov.top.winfo_id()) or ov.top.winfo_id()
            ex_style = user32.GetWindowLongW(hwnd, -20)
            style = user32.GetWindowLongW(hwnd, -16)
            check("悬浮窗在任务栏可见(WS_EX_APPWINDOW)", bool(ex_style & 0x00040000))
            check("悬浮窗非TOOLWINDOW", not bool(ex_style & 0x00000080))
            check("悬浮窗支持任务栏最小化(WS_MINIMIZEBOX)", bool(style & 0x00020000))
    finally:
        if ov is not None:
            ov.destroy()
        try:
            for aid in root.tk.call("after", "info"):
                try:
                    root.after_cancel(aid)
                except Exception:
                    pass
            root.update()
        except Exception:
            pass
        root.destroy()
        shutil.rmtree(tmpdir, ignore_errors=True)


def test_log_discovery():
    print("== 日志文件发现（新旧位置兼容） ==")
    tmpdir = tempfile.mkdtemp()
    try:
        # 新版：根目录；旧版：Output Log 子目录。最新文件在旧版子目录里也要能找到
        new_dir = os.path.join(tmpdir, "VRChat")
        old_dir = os.path.join(new_dir, "Output Log")
        os.makedirs(new_dir)
        os.makedirs(old_dir)
        f1 = os.path.join(new_dir, "output_log_2026-09-19_00-44-18.txt")
        f2 = os.path.join(old_dir, "output_log_2026-09-20_04-59-49.txt")
        for path in (f1, f2):
            with open(path, "w", encoding="utf-8") as f:
                f.write("")
        # 反转创建时间，验证按文件名时间戳而不是 ctime 排序
        os.utime(f1, (time.time() + 100, time.time() + 100))
        found = vrchat_log.latest_log_file(log_dir=new_dir)
        check("跨新旧目录找到最新日志", found == f2, repr(found))
        # 只有根目录文件时
        os.remove(f2)
        found = vrchat_log.latest_log_file(log_dir=new_dir)
        check("根目录文件被发现", found == f1, repr(found))
        # 目录不存在时返回 None
        check("目录不存在返回 None",
              vrchat_log.latest_log_file(log_dir=os.path.join(tmpdir, "nope")) is None)
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def test_rules_import_export():
    print("== 规则导入导出与去重 ==")
    entries = [
        {"name": "规则A", "type": "keyword", "keywords": ["x"], "color": "#8cff5c"},
        {"name": "规则A", "type": "keyword", "keywords": ["x"], "color": "#8cff5c"},  # 完全相同
        {"name": "坏规则", "type": "keyword", "keywords": []},                          # 无效
        {"name": "AI规则", "type": "llm", "prompt": ""},                               # 无效
    ]
    rules, skipped = load_rules_payload({"app": "t", "kind": "rules", "rules": entries})
    check("导入解析+跳过无效条目", len(rules) == 2 and skipped == 2,
          "%d/%d" % (len(rules), skipped))
    check("裸数组格式也可导入", load_rules_payload(entries)[0][0].name == "规则A")

    r1 = Rule.from_dict({"name": "同", "type": "keyword", "keywords": ["x"]})
    r2 = Rule.from_dict({"name": "同", "type": "keyword", "keywords": ["y"]})
    check("同内容签名相同", rule_signature(r1) == rule_signature(
        Rule.from_dict({"name": "同", "type": "keyword", "keywords": ["x"]})))
    check("内容不同签名不同", rule_signature(r1) != rule_signature(r2))

    payload = rules_payload([Rule.from_dict(
        {"name": "规则A", "type": "keyword", "keywords": ["x"], "color": "#8cff5c"}).to_dict()])
    check("导出载荷结构", payload["kind"] == "rules" and payload["count"] == 1, repr(payload)[:80])
    back, skipped2 = load_rules_payload(payload)
    check("导出→导入往返无损", len(back) == 1 and skipped2 == 0
          and back[0].name == "规则A" and back[0].color == "#8cff5c")

    # 与现有配置去重：内容相同视为重复
    existing_rule = Rule.from_dict(
        {"id": "e1", "name": "已有", "type": "keyword", "keywords": ["z"]})
    same_content = Rule.from_dict(
        {"name": "已有", "type": "keyword", "keywords": ["z"]})
    check("与现有配置去重", rule_signature(same_content) == rule_signature(existing_rule))


def test_dark_theme_styles():
    print("== 深色主题与控件样式 ==")
    import tkinter as tk
    from tkinter import ttk
    import theme

    root = tk.Tk()
    root.withdraw()
    try:
        theme.apply_dark_style(root)
        s = ttk.Style(root)

        # 1. Combobox 深色只读配置
        cb = ttk.Combobox(root, state="readonly", values=[">=", "<="])
        cb.set(">=")
        cb.pack()
        root.update()

        ro_fieldbg = s.lookup("TCombobox", "fieldbackground", state=["readonly"])
        ro_fg = s.lookup("TCombobox", "foreground", state=["readonly"])
        check("Combobox 只读底色为深色BG_INPUT", ro_fieldbg == theme.BG_INPUT, repr(ro_fieldbg))
        check("Combobox 只读字色为浅色FG", ro_fg == theme.FG, repr(ro_fg))

        # 2. Combobox 弹出列表
        popdown = root.tk.eval(f"ttk::combobox::PopdownWindow {cb}")
        pop_bg = root.tk.eval(f"{popdown}.f.l cget -bg")
        pop_fg = root.tk.eval(f"{popdown}.f.l cget -fg")
        pop_selbg = root.tk.eval(f"{popdown}.f.l cget -selectbackground")
        check("Combobox 下拉列表底色为深色", pop_bg == theme.BG_INPUT, repr(pop_bg))
        check("Combobox 下拉列表字色为浅色", pop_fg == theme.FG, repr(pop_fg))
        check("Combobox 下拉列表选中背景为暗蓝", pop_selbg == "#34435c", repr(pop_selbg))

        # 3. Spinbox 样式
        spin = ttk.Spinbox(root, from_=3, to=100)
        spin.pack()
        root.update()
        sp_fieldbg = s.lookup("TSpinbox", "fieldbackground", state=[])
        sp_fg = s.lookup("TSpinbox", "foreground", state=[])
        check("Spinbox 底色为深色BG_INPUT", sp_fieldbg == theme.BG_INPUT, repr(sp_fieldbg))
        check("Spinbox 字色为浅色FG", sp_fg == theme.FG, repr(sp_fg))

        # 4. 原生 Text / Listbox 的全局配置生效
        top = tk.Toplevel(root)
        txt = tk.Text(top)
        lb = tk.Listbox(top)
        check("Text 全局底色为深色", str(txt.cget("bg")) == theme.BG_INPUT)
        check("Text 全局光标颜色为浅色", str(txt.cget("insertbackground")) == theme.FG)
        check("Listbox 全局底色为深色", str(lb.cget("bg")) == theme.BG_INPUT)
        check("Listbox 全局字色为浅色", str(lb.cget("fg")) == theme.FG)
        top.destroy()
    finally:
        try:
            root.update()
        except Exception:
            pass
        root.destroy()


def test_rule_change_overlay_refresh():
    print("== 规则修改与悬浮窗实时刷新 ==")
    import tkinter as tk
    import demo
    root = tk.Tk()
    root.withdraw()
    tmpdir = tempfile.mkdtemp()
    ov = None
    matcher = None
    try:
        cfg = config_mod.Config(os.path.join(tmpdir, "cfg.json"))
        cache = CacheStore(os.path.join(tmpdir, "cache.db"))
        # 初始规则：只有关键词 "日语"
        r1 = {"id": "r_jp", "name": "日语", "type": "keyword", "keywords": ["日本語", "日语"], "enabled": True}
        cfg.set([r1], "rules")

        matcher = Matcher(cfg, cache, api=None)
        demo.setup(matcher, cfg)
        matcher.start()

        from overlay import Overlay
        ov = Overlay(root, cfg, matcher, open_main=lambda: None, on_quit=lambda: None)

        # 等待初始匹配完成（星野くるみ 简介有 日语）
        deadline = time.time() + 15
        while time.time() < deadline:
            root.update()
            if any(m.get("name") == "星野くるみ" for m in ov.matches):
                break
            time.sleep(0.05)

        check("初始状态：星野くるみ已命中并在悬浮窗", any(m.get("name") == "星野くるみ" for m in ov.matches))
        check("初始状态：Diana未命中", not any(m.get("name") == "Diana" for m in ov.matches))

        # 场景1：修改规则（新增一条规则匹配 Diana 的 "摄影"）
        r2 = {"id": "r_photo", "name": "摄影", "type": "keyword", "keywords": ["摄影"], "enabled": True}
        cfg.set([r1, r2], "rules")
        matcher.rescan(immediate=True)

        deadline = time.time() + 10
        while time.time() < deadline:
            root.update()
            if any(m.get("name") == "Diana" for m in ov.matches):
                break
            time.sleep(0.05)

        check("新增规则后：Diana 立即出现在悬浮窗", any(m.get("name") == "Diana" for m in ov.matches))

        # 场景2：禁用日语规则
        r1_disabled = dict(r1, enabled=False)
        cfg.set([r1_disabled, r2], "rules")
        matcher.rescan(immediate=True)

        deadline = time.time() + 10
        while time.time() < deadline:
            root.update()
            if not any(m.get("name") == "星野くるみ" for m in ov.matches):
                break
            time.sleep(0.05)

        check("禁用日语规则后：星野くるみ 从悬浮窗移除", not any(m.get("name") == "星野くるみ" for m in ov.matches))
        check("Diana 仍然保持命中", any(m.get("name") == "Diana" for m in ov.matches))

        # 场景3：修改规则颜色，悬浮窗签名感知并更新
        r2_colored = dict(r2, color="#00ffcc")
        cfg.set([r1_disabled, r2_colored], "rules")
        matcher.rescan(immediate=True)

        deadline = time.time() + 10
        while time.time() < deadline:
            root.update()
            diana = next((m for m in ov.matches if m.get("name") == "Diana"), None)
            if diana and any(r.get("color") == "#00ffcc" for r in diana.get("rules", [])):
                break
            time.sleep(0.05)

        diana = next((m for m in ov.matches if m.get("name") == "Diana"), None)
        color_applied = diana and any(r.get("color") == "#00ffcc" for r in diana.get("rules", []))
        check("修改规则颜色后：悬浮窗规则标签颜色同步更新", color_applied)
    finally:
        if matcher is not None:
            matcher.stop()
        if ov is not None:
            ov.destroy()
        try:
            for aid in root.tk.call("after", "info"):
                try:
                    root.after_cancel(aid)
                except Exception:
                    pass
            root.update()
        except Exception:
            pass
        root.destroy()
        shutil.rmtree(tmpdir, ignore_errors=True)


def test_plugins_and_placeholders():
    print("== 插件系统与 {count} 占位符 ==")
    import json
    from plugin_manager import PluginManager, PluginUserInfo, DirectoryPlugin
    from rules import format_rule_display_name

    # 1. 占位符替换测试
    check("format_rule_display_name 基础替换",
          format_rule_display_name("共同好友({count})", 5) == "共同好友(5)")
    check("format_rule_display_name {n}替换",
          format_rule_display_name("大群好友: {n}人", 12) == "大群好友: 12人")
    check("format_rule_display_name 大小写不敏感",
          format_rule_display_name("好友{COUNT}", 3) == "好友3")
    check("format_rule_display_name 无占位符保持原样",
          format_rule_display_name("固定规则名", 8) == "固定规则名")

    # 2. 插件管理器加载测试（在临时目录构造独立插件环境，不依赖外部或开发目录）
    tmpdir = tempfile.mkdtemp(prefix="vrc_test_pm_")
    try:
        mock_dev_dir = os.path.join(tmpdir, "plugins_dev", "user_search")
        os.makedirs(mock_dev_dir, exist_ok=True)
        with open(os.path.join(mock_dev_dir, "plugin.json"), "w", encoding="utf-8") as f:
            json.dump({
                "id": "user_search",
                "name": "用户查找",
                "version": "1.0.0",
                "enabled": True,
                "rule_types": [{
                    "type": "user_search",
                    "name": "用户查找",
                    "default_name": "示例查找",
                    "default_color": "#ffd700",
                    "fields": [
                        {"key": "server_domain", "type": "text", "default": "example.com"},
                        {"key": "admin_url_template", "type": "text", "default": "https://example.com/admin/#/users?search={code}&open=1"}
                    ]
                }]
            }, f, ensure_ascii=False, indent=2)
        with open(os.path.join(mock_dev_dir, "plugin.py"), "w", encoding="utf-8") as f:
            f.write(
                "import re, urllib.parse\n"
                "class Plugin:\n"
                "    def __init__(self, context=None):\n"
                "        self.context = context\n"
                "    def match(self, context, user_info, rule=None):\n"
                "        rule = rule or {}\n"
                "        server_domain = rule.get('server_domain') or 'example.com'\n"
                "        admin_url_template = rule.get('admin_url_template') or 'https://example.com/admin/#/users?search={code}&open=1'\n"
                "        tag_text = rule.get('name') or '示例查找'\n"
                "        tag_color = rule.get('color') or '#ffd700'\n"
                "        pattern = re.compile(rf'{re.escape(server_domain)}[^\\s\"\\']*?[?&#]r=([a-zA-Z0-9_-]+)', re.IGNORECASE)\n"
                "        texts = list(user_info.bio_links or user_info.bioLinks or [])\n"
                "        if user_info.bio:\n"
                "            texts.append(user_info.bio)\n"
                "        for t in texts:\n"
                "            m = pattern.search(str(t))\n"
                "            if m:\n"
                "                code = m.group(1).strip()\n"
                "                return {\n"
                "                    'tag_text': tag_text,\n"
                "                    'tag_color': tag_color,\n"
                "                    'reason': f'邀请码: {code}',\n"
                "                    'action': {'type': 'open_url', 'url': admin_url_template.replace('{code}', urllib.parse.quote(code))}\n"
                "                }\n"
                "        return None\n"
            )

        cfg = config_mod.Config(os.path.join(tmpdir, "config.json"))
        pm = PluginManager(cfg, project_dir=tmpdir)
        plugins = pm.get_all_plugins()
        builtin_ids = {p.id for p in plugins if p.is_builtin}
        check("内置插件全部加载",
              {"builtin_keyword", "builtin_regex", "builtin_language",
               "builtin_mutual_friends", "builtin_llm", "builtin_exclude"}.issubset(builtin_ids))

        # 3. 验证开发目录下的「用户查找」插件
        user_search_plugin = pm.plugins.get("user_search")
        check("「用户查找」插件被发现", user_search_plugin is not None)
        if user_search_plugin:
            check("插件名称为「用户查找」", user_search_plugin.name == "用户查找")
            check("插件来源为 dev", user_search_plugin.source == "dev")

            # 4. 测试匹配功能
            # 命中测试
            u1 = PluginUserInfo(
                user_id="usr_test_1",
                displayName="TranslatorUser",
                bio="欢迎使用插件测试",
                bioLinks=["https://example.com/?r=demo_code_999"],
            )
            res1 = user_search_plugin.match(pm, u1)
            check("用户查找插件命中", res1 is not None)
            if res1:
                check("标签名称为「示例查找」", res1.get("tag_text") == "示例查找")
                check("标签颜色为金黄色(#ffd700)", res1.get("tag_color") == "#ffd700")
                action = res1.get("action") or {}
                check("动作为 open_url", action.get("type") == "open_url")
                expected_url = "https://example.com/admin/#/users?search=demo_code_999&open=1"
                check("邀请码提取正确且目标URL精确", action.get("url") == expected_url)

            # 未命中测试
            u2 = PluginUserInfo(
                user_id="usr_test_2",
                displayName="NormalUser",
                bio="hello world",
                bioLinks=["https://twitter.com/example"],
            )
            res2 = user_search_plugin.match(pm, u2)
            check("普通用户不命中", res2 is None)

        # 5. 插件启用/禁用切换与持久化
        pm.set_plugin_enabled("user_search", False)
        check("设置插件禁用生效", pm.is_disabled("user_search"))
        check("内存对象状态同步禁用", not pm.plugins["user_search"].enabled)
        pm.set_plugin_enabled("user_search", True)
        check("重新启用插件生效", not pm.is_disabled("user_search"))

        # 6. 流水线集成与 {count} 替换测试
        cache = CacheStore(os.path.join(tmpdir, "cache.db"))
        m_rule = {
            "id": "test-mutual-placeholder",
            "name": "密友({count})",
            "type": "mutual_friends",
            "operator": ">=",
            "count": 1,
            "limit_users": False,
            "users": [],
            "color": "#ffb84d",
            "enabled": True,
        }
        # 初始规则仅包含共同好友规则（未添加插件规则）
        cfg.set([m_rule], "rules")

        class TestAPI:
            configured = True
            def get_me(self):
                return {"id": "usr_me"}
            def get_friends(self):
                return []
            def get_mutual_counts(self, uid):
                return {"friends": 7}
            def get_mutual_friends(self, uid):
                return [{"id": "usr_friend_1", "displayName": "MutualFriend1"}]

        matcher = Matcher(cfg, cache, api=TestAPI())
        matcher.plugin_manager = pm
        profile_match = {
            "displayName": "DemoFan",
            "bio": "测试",
            "bioLinks": ["https://example.com/?r=demo_code_999"],
        }
        matcher._profiles["usr_target"] = profile_match
        matcher._apply_local_rules("usr_target", profile_match)
        matcher._apply_plugin_rules("usr_target", profile_match)
        entry0 = matcher._matches.get("usr_target")
        check("未配置插件规则时不静默匹配", not any(r.get("type") == "plugin" for r in (entry0 or {}).get("rules", [])))

        # 手动向配置中添加并启用该插件规则
        p_rule = {
            "id": "test-user-search-rule",
            "name": "示例查找",
            "type": "user_search",
            "color": "#ffd700",
            "enabled": True,
        }
        cfg.set([m_rule, p_rule], "rules")
        matcher._apply_plugin_rules("usr_target", profile_match)
        matcher._run_mutual_rules([{"user_id": "usr_target", "name": "DemoFan"}], excluded=set())

        entry = matcher._matches.get("usr_target")
        check("流水线中生成了匹配条目", entry is not None)
        if entry:
            rules_hit = {r.get("id"): r for r in entry.get("rules", [])}
            # 检查插件标签
            plugin_tag = next((r for r in entry.get("rules", []) if r.get("type") == "plugin"), None)
            check("流水线包含插件生成的金黄色标签", plugin_tag and plugin_tag.get("name") == "示例查找" and plugin_tag.get("color") == "#ffd700")
            # 检查共同好友 {count} 替换
            mutual_tag = rules_hit.get("test-mutual-placeholder")
            check("共同好友标签成功替换占位符为「密友(7)」", mutual_tag and mutual_tag.get("name") == "密友(7)")
            check("共同好友携带 detail 动作", mutual_tag and mutual_tag.get("action", {}).get("type") == "detail")

        # 禁用插件规则后重新匹配
        cfg.set([m_rule, dict(p_rule, enabled=False)], "rules")
        matcher._apply_plugin_rules("usr_target", profile_match)
        entry_disabled = matcher._matches.get("usr_target")
        check("插件规则禁用后不匹配", not any(r.get("type") == "plugin" for r in (entry_disabled or {}).get("rules", [])))

    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def test_detail_mutuals_and_avatar():
    print("== 详情弹窗共同好友与头像加载 ==")
    import hashlib
    import tkinter as tk
    from unittest.mock import patch, MagicMock
    try:
        from PIL import Image
        has_pil = True
    except ImportError:
        has_pil = False
    from overlay import Overlay

    tmpdir = tempfile.mkdtemp()
    root = None
    try:
        cfg = config_mod.Config(os.path.join(tmpdir, "config.json"))
        cache = CacheStore(os.path.join(tmpdir, "cache.db"))

        class MockAPI:
            configured = True
            _headers = {"User-Agent": "CustomVRChatAgent/1.0"}
            auth_cookie = "test_auth"
            two_factor_cookie = "test_2fa"

            def get_me(self):
                return {"id": "usr_me"}

            def get_mutual_friends(self, uid):
                return [{"id": "usr_mf_1", "displayName": "FriendOne"}]

        api = MockAPI()
        matcher = Matcher(cfg, cache, api=api)
        uid = "usr_avatar_test"
        url = "https://api.vrchat.cloud/api/1/image/file_123/1/256"

        # 1. 头像请求携带 UA 与 Cookies 验证
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.content = b"FAKE_PNG_DATA"
        with patch("requests.get", return_value=mock_resp) as mock_get:
            events = []
            matcher.emit = lambda ev: events.append(ev)
            matcher._fetch_avatar(uid, url)
            check("头像请求调用了 requests.get", mock_get.called)
            if mock_get.called:
                _, kwargs = mock_get.call_args
                check("头像请求携带自定义 User-Agent", kwargs.get("headers", {}).get("User-Agent") == "CustomVRChatAgent/1.0")
                check("头像请求携带 auth cookie", kwargs.get("cookies", {}).get("auth") == "test_auth")
                check("头像请求携带 twoFactorAuth cookie", kwargs.get("cookies", {}).get("twoFactorAuth") == "test_2fa")
            check("头像拉取触发 avatar 事件", len(events) == 1 and events[0].get("data") == b"FAKE_PNG_DATA")

            # 本地磁盘缓存命中验证
            mock_get.reset_mock()
            events.clear()
            matcher._fetch_avatar(uid, url)
            check("本地存在磁盘缓存时直接读取不发网络请求", not mock_get.called)
            check("缓存命中仍然发射 avatar 事件", len(events) == 1 and events[0].get("data") == b"FAKE_PNG_DATA")

        # 2. 详情弹窗共同好友异步渲染与头像持有验证
        root = tk.Tk()
        root.withdraw()
        ov = Overlay(root, cfg, matcher, lambda: None, lambda: None)

        if has_pil:
            os.makedirs(matcher.avatar_dir, exist_ok=True)
            img = Image.new("RGBA", (32, 32), color="purple")
            img_path = os.path.join(matcher.avatar_dir, hashlib.md5(uid.encode()).hexdigest() + ".png")
            img.save(img_path)

        match = {
            "user_id": uid,
            "name": "TestUser",
            "rules": [{"id": "r1", "name": "测试标签", "color": "#ff0000"}],
            "profile": {"bio": "Hello World", "bioLinks": []},
        }
        win = ov._show_detail(match)
        check("详情弹窗成功创建", win is not None and win.winfo_exists())

        def find_labels(widget):
            res = []
            if isinstance(widget, tk.Label):
                res.append(widget.cget("text"))
            for child in widget.winfo_children():
                res.extend(find_labels(child))
            return res

        found_mutual = False
        for _ in range(30):
            ov._drain_ui()
            root.update()
            time.sleep(0.05)
            labels = find_labels(win)
            if any("FriendOne" in t for t in labels):
                found_mutual = True
                break

        check("详情弹窗异步渲染公开共同好友", found_mutual)
        check("共同好友数量标题正确更新", any("共同好友 (1)" in t for t in labels))
        if has_pil:
            check("详情弹窗持有 _detail_photo 引用防 GC", getattr(win, "_detail_photo", None) is not None)

        win.destroy()
        ov.destroy()
    finally:
        if root:
            try:
                for aid in root.tk.call("after", "info"):
                    try:
                        root.after_cancel(aid)
                    except Exception:
                        pass
                root.update()
                root.destroy()
            except Exception:
                pass
        shutil.rmtree(tmpdir, ignore_errors=True)


def test_presence_osc_and_api_status():
    print("== OSC 说话追踪、OSCQuery 解析与 API 状态更新 ==")
    from unittest.mock import patch, MagicMock
    from presence_osc import (
        SpeechTracker, PresenceOSC, extract_oscjson_value, is_vrchat_running,
        PARAM_VOICE, PARAM_MUTE, PARAM_AFK,
    )
    from vrchat_api import VRChatAPI, VRChatAPIError, truncate_status_description

    # 1. 说话追踪（假时钟）
    fake_t = {"t": 100.0}
    tracker = SpeechTracker(voice_threshold=0.05, time_fn=lambda: fake_t["t"])
    check("初始未说话", not tracker.is_speaking)
    fake_t["t"] = 160.0
    check("未开口时距上次开口按启动时间计算", abs(tracker.seconds_since_last_speech() - 60.0) < 1e-6)
    check("初始最近3分钟说话为0", abs(tracker.recent_speech_seconds(3) - 0.0) < 1e-6)

    # 未收到 Voice 时 voice_received=False；mute_self 也不使其变成已收到
    check("初始未收到 Voice", tracker.voice_received is False)

    # Voice <= 阈值不算说话
    tracker.update(voice=0.05, mute_self=False)
    check("收到 Voice 后 voice_received=True", tracker.voice_received is True)
    check("Voice 等于阈值不算说话", not tracker.is_speaking)

    # 开始说话 [160, 170] -> 10 秒（每 ~2s 有 Voice 心跳）
    tracker.update(voice=0.2, mute_self=False)
    check("Voice > 阈值且未闭麦算正在说话", tracker.is_speaking)
    check("说话期间距上次开口为0", tracker.seconds_since_last_speech() == 0.0)
    fake_t["t"] = 162.0
    tracker.update(voice=0.22)
    fake_t["t"] = 164.0
    tracker.update(voice=0.23)
    check("说话进行中累计秒数实时增长", abs(tracker.recent_speech_seconds(3) - 4.0) < 1e-6)
    fake_t["t"] = 166.0
    tracker.update(voice=0.25)
    fake_t["t"] = 168.5
    tracker.update(voice=0.21)

    # 闭麦立即结束说话
    fake_t["t"] = 170.0
    tracker.update(mute_self=True)
    check("闭麦后停止说话（即使 Voice>阈值）", not tracker.is_speaking)
    check("闭麦后累计说话 10 秒", abs(tracker.recent_speech_seconds(3) - 10.0) < 1e-6)

    # 取消闭麦且近期 Voice 仍高于阈值 -> 恢复说话 [180, 185] -> 5 秒
    fake_t["t"] = 179.0
    tracker.update(voice=0.2)
    fake_t["t"] = 180.0
    check("停声10秒后 idle=10", abs(tracker.seconds_since_last_speech() - 10.0) < 1e-6)
    tracker.update(mute_self=False)
    check("取消闭麦且 Voice 仍高于阈值恢复说话", tracker.is_speaking)
    fake_t["t"] = 181.5
    tracker.update(voice=0.2)
    fake_t["t"] = 183.5
    tracker.update(voice=0.2)
    fake_t["t"] = 185.0
    tracker.update(voice=0.01)
    check("Voice 跌回阈值以下停止说话", not tracker.is_speaking)
    check("最近3分钟累计说话 15 秒", abs(tracker.recent_speech_seconds(3) - 15.0) < 1e-6)

    # 滑窗淘汰：t = 355 时最近3分钟窗口为 [175, 355]，第一段 [160,170] 滑出，只剩 [180,185] = 5 秒
    fake_t["t"] = 355.0
    check("滑窗只统计最近3分钟内的说话", abs(tracker.recent_speech_seconds(3) - 5.0) < 1e-6)
    check("距上次开口 170 秒", abs(tracker.seconds_since_last_speech() - 170.0) < 1e-6)

    # 超过 3 秒没收到新 Voice 消息：自动结束说话在最后一次收到 Voice 的时刻
    fake_t["t"] = 1000.0
    tracker.update(voice=0.3, mute_self=False)
    fake_t["t"] = 1002.0
    tracker.update(voice=0.25)
    check("收到新 Voice 后仍在说话", tracker.is_speaking)
    fake_t["t"] = 1005.5  # 距离最后一次 Voice(1002.0) 过了 3.5 秒 > 3 秒
    check("超过3秒无新 Voice 自动停止说话", not tracker.snapshot()["is_speaking"])
    check("说话区间结束在最后一次收到 Voice 时刻(1002.0 -> 2秒)",
          abs(tracker.recent_speech_seconds(1) - 2.0) < 1e-6)
    check("idle 从最后一次收到 Voice 时刻开始算(3.5秒)",
          abs(tracker.seconds_since_last_speech() - 3.5) < 1e-6)

    # 2. PresenceOSC 状态暴露（不启动真实 OSCQuery / zeroconf）
    osc_t = {"t": 1000.0}
    osc = PresenceOSC(voice_threshold=0.05, time_fn=lambda: osc_t["t"])
    snap0 = osc.get_snapshot(vrc_running=True)
    check("未收到消息时 last_message_age 为 None", snap0["last_message_age"] is None)
    check("未收到消息且无服务时 osc_online 为 False", snap0["osc_online"] is False)
    check("未收到 Voice 时 voice_received 为 False", snap0["voice_received"] is False)

    osc.handle_osc_message(PARAM_MUTE, False)
    check("仅收到 MuteSelf 时 voice_received 仍为 False", osc.get_snapshot(vrc_running=True)["voice_received"] is False)
    osc_t["t"] = 1005.0
    osc.handle_osc_message(PARAM_VOICE, 0.3)
    osc_t["t"] = 1012.0
    osc.handle_osc_message(PARAM_AFK, True)
    osc_t["t"] = 1020.0
    snap1 = osc.get_snapshot(vrc_running=True)
    check("OSC 收到消息后在线", snap1["osc_online"] is True)
    check("收到 Voice 后 voice_received 为 True", snap1["voice_received"] is True)
    check("暴露最后消息距今秒数", abs(snap1["last_message_age"] - 8.0) < 1e-6)
    check("暴露 Voice 参数最后收到时间", abs(snap1["param_ages"]["Voice"] - 15.0) < 1e-6)
    check("暴露 MuteSelf 参数最后收到时间", abs(snap1["param_ages"]["MuteSelf"] - 20.0) < 1e-6)
    check("暴露 AFK 参数最后收到时间", abs(snap1["param_ages"]["AFK"] - 8.0) < 1e-6)
    check("AFK 值正确记录", snap1["afk"] is True)
    check("VRChat 未运行时 osc_online 为 False", osc.get_snapshot(vrc_running=False)["osc_online"] is False)
    osc.clear_vrc_session()
    snap_cleared = osc.get_snapshot(vrc_running=True)
    check("clear_vrc_session 后重置 voice_received 为 False", snap_cleared["voice_received"] is False)

    # 3. OSCQuery JSON 解析（叶子 VALUE[0] + 整棵树 CONTENTS 兜底）
    check("叶子节点提取 VALUE[0]", extract_oscjson_value({"VALUE": [True]}, PARAM_MUTE) is True)
    tree = {
        "CONTENTS": {
            "avatar": {
                "CONTENTS": {
                    "parameters": {
                        "CONTENTS": {
                            "AFK": {"VALUE": [False]},
                            "Voice": {"VALUE": [0.42]},
                        }
                    }
                }
            }
        }
    }
    check("整棵树逐级查找 AFK", extract_oscjson_value(tree, PARAM_AFK) is False)
    check("整棵树逐级查找 Voice", extract_oscjson_value(tree, PARAM_VOICE) == 0.42)
    check("缺失路径返回 None", extract_oscjson_value(tree, "/avatar/parameters/Missing") is None)

    # 4. 进程检测（检查当前不存在的假进程与 python.exe）
    check("假进程名返回 False", is_vrchat_running("__nonexistent_vrchat_test__.exe") is False)
    if sys.platform == "win32":
        check("Win32 进程检测能识别 python.exe", is_vrchat_running("python.exe") is True)

    # 5. statusDescription 截断与 PUT /users/{userId}
    long_desc = "12345678901234567890123456789012_EXTRA_TAIL"
    truncated = truncate_status_description(long_desc)
    check("statusDescription 截断到 32 字符", len(truncated) == 32 and truncated == long_desc[:32])
    check("空 statusDescription 截断为空串", truncate_status_description(None) == "")

    api = VRChatAPI("auth_tok", "tfa_tok", requests_per_second=100.0)
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {"id": "usr_me", "status": "ask me", "statusDescription": long_desc[:32]}
    with patch("requests.request", return_value=mock_resp) as mock_req:
        res = api.update_status("usr_me", status="ask me", status_description=long_desc)
        check("update_status 调用 requests.request", mock_req.called)
        args_call, kwargs_call = mock_req.call_args
        check("update_status 使用 PUT 方法", args_call[0] == "PUT")
        check("update_status 请求路径正确", args_call[1].endswith("/users/usr_me"))
        check("update_status 截断 statusDescription 到 32 字符",
              kwargs_call.get("json") == {"status": "ask me", "statusDescription": long_desc[:32]})
        check("update_status 返回解析后的 JSON", res and res.get("status") == "ask me")

    # 401 处理
    mock_401 = MagicMock()
    mock_401.status_code = 401
    with patch("requests.request", return_value=mock_401):
        got_401 = False
        try:
            api.update_status("usr_me", status="join me", status_description="hi")
        except VRChatAPIError as exc:
            got_401 = exc.status == 401
        check("update_status 正确抛出 401 异常", got_401)


def test_presence_rules_and_engine():
    print("== 状态切换规则引擎（14类条件/保持/抢占/防误改/提醒/导入导出） ==")
    import json
    from datetime import datetime
    import vrchat_api
    from presence_osc import PresenceOSC, PARAM_VOICE, PARAM_MUTE, PARAM_AFK
    from presence_rules import (
        CONDITION_REGISTRY,
        EvaluationContext,
        STATUS_KEEP,
        default_reminder_rules,
        default_status_rules,
        evaluate_condition,
        format_presence_text,
        load_presence_rules_payload,
        normalize_status_rules,
        parse_instance_type,
        presence_rules_payload,
        reminder_rule_signature,
        status_rule_signature,
        summarize_condition,
    )
    from presence_engine import PresenceEngine

    # 1. 实例类型解析（6 种 + 未知）
    check("解析 public 实例", parse_instance_type("wrld_abc:12345~region(jp)") == "public")
    check("解析 friends+ 实例", parse_instance_type("wrld_abc:12345~hidden(usr_1)~region(jp)") == "friends+")
    check("解析 friends 实例", parse_instance_type("wrld_abc:12345~friends(usr_1)~region(jp)") == "friends")
    check("解析 invite+ 实例", parse_instance_type("wrld_abc:12345~private(usr_1)~canRequestInvite~region(jp)") == "invite+")
    check("解析 invite 实例", parse_instance_type("wrld_abc:12345~private(usr_1)~region(jp)") == "invite")
    check("解析 group 实例", parse_instance_type("wrld_abc:12345~group(grp_1)~groupAccessType(members)~region(jp)") == "group")
    check("解析未知实例", parse_instance_type("") == "未知")

    # 2. 14 种条件注册与评估
    check("注册表包含全部 14 种条件", len(CONDITION_REGISTRY) == 14, str(len(CONDITION_REGISTRY)))
    ctx = EvaluationContext(
        idle_seconds=660.0,  # 11 分钟
        recent_speech_fn=lambda m: 8.0 if m >= 3 else 2.0,
        voice_received=True,
        afk=False,
        mute_self=True,
        osc_online=True,
        players_count=5,
        instance_type="friends+",
        world_name="The Great Pug JP",
        in_room=True,
        room_duration_minutes=12.0,
        friends_in_room=2,
        room_user_ids={"usr_a", "usr_b", "usr_c"},
        room_user_names={"usr_a": "Alice", "usr_b": "Bob"},
        radar_matched_total=3,
        radar_matched_by_rule={"r_jp": 2, "r_x": 1},
        radar_matched_names=["Alice", "Bob", "Carol", "Dave"],
        local_hour=23,
        local_minute=30,
        local_weekday=4,  # 周五
    )
    check("条件1 speech_idle 命中", evaluate_condition({"type": "speech_idle", "operator": ">=", "minutes": 10}, ctx)[0])
    check("条件1 speech_idle 未命中", not evaluate_condition({"type": "speech_idle", "operator": "<", "minutes": 10}, ctx)[0])
    check("条件2 speech_recent 命中", evaluate_condition({"type": "speech_recent", "minutes": 3, "operator": ">=", "seconds": 5}, ctx)[0])
    ctx_no_voice = EvaluationContext(idle_seconds=660.0, recent_speech_fn=lambda _m: 8.0, voice_received=False, osc_online=True)
    res_idle_nv = evaluate_condition({"type": "speech_idle", "operator": ">=", "minutes": 10}, ctx_no_voice)
    res_rec_nv = evaluate_condition({"type": "speech_recent", "minutes": 3, "operator": ">=", "seconds": 5}, ctx_no_voice)
    check("未收到 Voice 时 speech_idle 视为不满足且显示未收到 Voice",
          res_idle_nv == (False, "未收到 Voice"), repr(res_idle_nv))
    check("未收到 Voice 时 speech_recent 视为不满足且显示未收到 Voice",
          res_rec_nv == (False, "未收到 Voice"), repr(res_rec_nv))
    check("条件3 afk=False 命中", evaluate_condition({"type": "afk", "value": False}, ctx)[0])
    check("条件3 afk 未知视为 False", evaluate_condition({"type": "afk", "value": False}, EvaluationContext(afk=None))[0])
    check("条件4 mute_self=True 命中", evaluate_condition({"type": "mute_self", "value": True}, ctx)[0])
    check("条件5 osc_online=True 命中", evaluate_condition({"type": "osc_online", "value": True}, ctx)[0])
    check("条件6 players_count 命中", evaluate_condition({"type": "players_count", "operator": ">=", "value": 5}, ctx)[0])
    check("条件7 instance_type 命中", evaluate_condition({"type": "instance_type", "value": "friends+"}, ctx)[0])
    check("条件8 world_name_contains 命中(不区分大小写)", evaluate_condition({"type": "world_name_contains", "keyword": "great pug"}, ctx)[0])
    check("条件9 room_duration 命中", evaluate_condition({"type": "room_duration", "operator": ">=", "minutes": 10}, ctx)[0])
    check("条件10 friends_in_room 命中", evaluate_condition({"type": "friends_in_room", "operator": ">=", "value": 2}, ctx)[0])
    check("条件11 specific_users(any) 命中", evaluate_condition({"type": "specific_users_in_room", "mode": "any", "users": [{"user_id": "usr_b"}, {"user_id": "usr_z"}]}, ctx)[0])
    check("条件11 specific_users(all) 缺人未命中", not evaluate_condition({"type": "specific_users_in_room", "mode": "all", "users": [{"user_id": "usr_b"}, {"user_id": "usr_z"}]}, ctx)[0])
    check("条件12 radar_matches_count 指定规则命中", evaluate_condition({"type": "radar_matches_count", "rule_id": "r_jp", "operator": ">=", "value": 2}, ctx)[0])
    check("条件12 radar_matches_count 任一规则命中", evaluate_condition({"type": "radar_matches_count", "rule_id": "", "operator": ">=", "value": 3}, ctx)[0])
    check("条件13 time_range 跨午夜 23:30 命中", evaluate_condition({"type": "time_range", "start": "22:00", "end": "06:00"}, ctx)[0])
    ctx_day = EvaluationContext(local_hour=12, local_minute=0)
    check("条件13 time_range 跨午夜 12:00 未命中", not evaluate_condition({"type": "time_range", "start": "22:00", "end": "06:00"}, ctx_day)[0])
    check("条件14 weekdays 命中周五(4)", evaluate_condition({"type": "weekdays", "days": [4, 5]}, ctx)[0])
    check("条件摘要可读", "22:00~06:00" in summarize_condition({"type": "time_range", "start": "22:00", "end": "06:00"}))

    # 3. 占位符替换
    formatted = format_presence_text(
        "{idle_min}分钟/{players}人/{friends}友/{rule}/{radar_matches}",
        ctx, rule_name="闲着",
    )
    check("占位符全部替换且 radar_matches 最多 3 人",
          formatted == "11分钟/5人/2友/闲着/Alice、Bob、Carol", formatted)
    check("append_radar_matches 关闭时不附加雷达命中",
          format_presence_text("{idle_min} 分钟没开口了", ctx, append_radar=False) == "11 分钟没开口了")
    check("append_radar_matches 有命中时附加提示",
          format_presence_text("{idle_min} 分钟没开口了", ctx, append_radar=True) == "11 分钟没开口了 · 房间里有 Alice、Bob、Carol 符合规则")
    check("append_radar_matches 无命中时不附加",
          format_presence_text("{idle_min} 分钟没开口了", EvaluationContext(idle_seconds=660), append_radar=True) == "11 分钟没开口了")

    # 4. 旧 config 自动补齐默认 presence 与 radar 字段，且 auto_switch 默认关闭
    tmpdir = tempfile.mkdtemp()
    try:
        legacy_cfg_path = os.path.join(tmpdir, "legacy_config.json")
        with open(legacy_cfg_path, "w", encoding="utf-8") as f:
            json.dump({"rules": []}, f)
        cfg = config_mod.Config(legacy_cfg_path)
        check("旧配置自动补全 radar.enabled=True", cfg.get("radar", "enabled") is True)
        check("旧配置自动补全 presence.auto_switch_enabled=False", cfg.get("presence", "auto_switch_enabled") is False)
        check("旧配置自动补全 presence.reminder_enabled=True", cfg.get("presence", "reminder_enabled") is True)
        check("默认雷达规则包含当前预设的 9 条规则",
              [r["name"] for r in config_mod.EXAMPLE_RULES]
              == ["日语学习者", "有X(推特)链接", "排除", "VRChat创作者(AI判断)", "计科", "共同好友≥5", "兴趣-游戏", "rickroll", "特殊语言"])
        sl_rule = Rule.from_dict(next(r for r in config_mod.EXAMPLE_RULES if r["id"] == "example-special-lang"))
        check("默认「特殊语言」规则配置与匹配正确",
              sl_rule.type == "language"
              and sl_rule.languages == ["ase", "tok"]
              and sl_rule.mode == "any"
              and sl_rule.color == "#ff5cd6"
              and sl_rule.display == "hits"
              and rules_mod.match_language(sl_rule, {"languages": ["ase"]}) == ["American Sign Language"]
              and rules_mod.match_language(sl_rule, {"languages": ["tok"]}) == ["toki pona"]
              and rules_mod.match_language(sl_rule, {"languages": ["eng", "jpn"]}) == [])
        jp_rule = Rule.from_dict(next(r for r in config_mod.EXAMPLE_RULES if r["id"] == "example-jp-learner"))
        jp_learners = [
            "VRChatで日本語を勉強中です！",
            "日本語の勉強してます",
            "日本語カタコトですがよろしく",
            "日本語少しだけわかります",
            "正在学日语，欢迎交流",
            "日语N3备考中",
            "Learning Japanese! Say hi!",
            "I can speak a little Japanese.",
            "Japanese learner from US",
            "JLPT N4",
            "일본어 공부중",
        ]
        jp_natives = [
            "日本語のみ",
            "日本語しか話せません",
            "日本人です。日本語で話しかけてください",
            "日本語OK / English OK",
            "日本語、英語勉強中",
            "日本語ちょっと苦手",
            "I speak Japanese and English",
            "Studying CS. Native Japanese.",
            "Language: 日本語 / Japanese",
        ]
        missed_jp = [s for s in jp_learners if not rules_mod.match_regex(jp_rule, {"bio": s})]
        false_jp = [s for s in jp_natives if rules_mod.match_regex(jp_rule, {"bio": s})]
        check("默认「日语学习者」正则精准命中学习者且不误判日语母语者",
              not missed_jp and not false_jp, repr((missed_jp, false_jp)))
        check("默认 AI 规则默认关闭",
              next(r for r in config_mod.EXAMPLE_RULES if r["id"] == "example-llm")["enabled"] is False)
        check("旧配置自动补全默认状态规则(含兜底)", len(cfg.get("presence", "status_rules")) == 3)
        check("旧配置自动补全默认提醒规则", len(cfg.get("presence", "reminder_rules")) == 2)
        check("默认长时间未开口提醒规则默认关闭 append_radar_matches",
              all(r.get("append_radar_matches") is False for r in cfg.get("presence", "reminder_rules")))
        check("默认提醒规则均默认关闭声音提醒",
              all(r.get("play_sound") is False for r in cfg.get("presence", "reminder_rules")))
        from presence_rules import normalize_reminder_rule
        check("normalize_reminder_rule 缺省 play_sound 为 False",
              normalize_reminder_rule({"name": "x"})["play_sound"] is False
              and normalize_reminder_rule({"name": "x", "play_sound": True})["play_sound"] is True)

        # 5. PresenceEngine：状态规则优先级、保持期、高优先级抢占、防抖间隔、手动覆盖、提醒、401
        fake_clock = {"t": 1000.0, "wall": 1700000000.0}
        fake_vrc = {"running": True}
        sounds = []

        class MockPresenceAPI:
            configured = True
            def __init__(self):
                self.status = "join me"
                self.desc = "闲着，来找我玩"
                self.updates = []
                self.me_calls = 0
                self.fail_401 = False

            def get_me(self):
                self.me_calls += 1
                if self.fail_401:
                    raise vrchat_api.VRChatAPIError("HTTP 401", status=401)
                return {"id": "usr_me", "status": self.status, "statusDescription": self.desc}

            def update_status(self, user_id, status=None, status_description=None):
                if self.fail_401:
                    raise vrchat_api.VRChatAPIError("HTTP 401", status=401)
                self.status = status
                self.desc = vrchat_api.truncate_status_description(status_description)
                self.updates.append((user_id, self.status, self.desc))
                return {"id": user_id, "status": self.status, "statusDescription": self.desc}

        osc = PresenceOSC(voice_threshold=0.05, time_fn=lambda: fake_clock["t"])
        api = MockPresenceAPI()
        cache = CacheStore(os.path.join(tmpdir, "c.db"))
        matcher = Matcher(cfg, cache, api=api, time_fn=lambda: fake_clock["t"])

        # 配置房间与好友数据，测试 Matcher 对 presence 好友条件的联动
        cfg.set([
            {
                "id": "s-afk", "name": "AFK", "enabled": True,
                "conditions": [{"type": "afk", "value": True}],
                "status": STATUS_KEEP, "status_text": "", "overlay_text": "AFK", "hold_seconds": 0, "is_fallback": False,
            },
            {
                "id": "s-chat", "name": "聊天中", "enabled": True,
                "conditions": [{"type": "speech_recent", "minutes": 3, "operator": ">=", "seconds": 5}],
                "status": "ask me", "status_text": "聊天中_超长描述测试123456789012345678901234567890",
                "overlay_text": "聊天中", "hold_seconds": 30, "is_fallback": False,
            },
            {
                "id": "s-fb", "name": "兜底", "enabled": True, "conditions": [],
                "status": "join me", "status_text": "闲着", "overlay_text": "闲着", "hold_seconds": 0, "is_fallback": True,
            },
        ], "presence", "status_rules")
        cfg.set([
            {
                "id": "r-idle", "name": "未开口", "enabled": True,
                "conditions": [{"type": "speech_idle", "operator": ">=", "minutes": 1}],
                "text": "{idle_min} 分钟没开口了",
                "append_radar_matches": True, "play_sound": True, "cooldown_minutes": 5,
            }
        ], "presence", "reminder_rules")

        engine = PresenceEngine(
            cfg, osc, matcher=matcher, api=api,
            time_fn=lambda: fake_clock["t"],
            wall_time_fn=lambda: fake_clock["wall"],
            local_dt_fn=lambda: datetime(2026, 1, 2, 14, 0),
            vrc_running_fn=lambda: fake_vrc["running"],
            sound_fn=lambda: sounds.append("beep"),
            vrc_check_interval=0.0,
            manual_poll_interval=120.0,
        )
        events = []
        engine.sinks.append(events.append)

        # 默认 auto_switch=False -> 评估状态但绝不调 update_status
        engine.step()
        check("默认自动切换关闭时只评估不调 API", len(api.updates) == 0 and engine.active_rule_id == "s-fb")

        # 开启自动切换但在未收到 Voice 前（即使只收到 MuteSelf 且经过很长时间）不调 PUT 也不触发提醒
        cfg.set(True, "presence", "auto_switch_enabled")
        osc.handle_osc_message(PARAM_MUTE, False)
        fake_clock["t"] = 1001.0
        engine.step()
        check("未收到 Voice 时即使自动切换开启也不调 PUT 且不触发提醒",
              len(api.updates) == 0 and not any(e.get("type") == "presence_reminder" for e in events))

        # 触发说话 6 秒 -> 命中「聊天中」并切换为 ask me，statusDescription 截断 32 字符
        osc.handle_osc_message(PARAM_VOICE, 0.3)
        fake_clock["t"] = 1003.0
        osc.handle_osc_message(PARAM_VOICE, 0.3)
        fake_clock["t"] = 1005.0
        osc.handle_osc_message(PARAM_VOICE, 0.3)
        fake_clock["t"] = 1006.0
        osc.handle_osc_message(PARAM_VOICE, 0.0)
        engine.step()
        check("命中「聊天中」并调用 update_status", len(api.updates) == 1 and api.updates[0][1] == "ask me")
        check("statusDescription 自动截断到 32 字符", len(api.updates[0][2]) == 32)
        check("记录切换历史", len(engine.get_history()) == 1 and engine.get_history()[0]["to_status"] == "ask me")

        # 测试保持期 hold_seconds=30：清除说话窗口需要时间，改用新规则或测试保持期期间不掉回兜底
        # 若把 s-chat 条件暂时模拟为不满足（等待 181s？先用短窗口验证 hold 与抢占）
        cfg.set([
            {
                "id": "s-afk", "name": "AFK", "enabled": True,
                "conditions": [{"type": "afk", "value": True}],
                "status": STATUS_KEEP, "status_text": "", "overlay_text": "AFK", "hold_seconds": 0, "is_fallback": False,
            },
            {
                "id": "s-chat", "name": "聊天中", "enabled": True,
                "conditions": [{"type": "speech_idle", "operator": "<=", "minutes": 0.1}],  # 6秒内开口
                "status": "ask me", "status_text": "聊天中", "overlay_text": "聊天中", "hold_seconds": 30, "is_fallback": False,
            },
            {
                "id": "s-fb", "name": "兜底", "enabled": True, "conditions": [],
                "status": "join me", "status_text": "闲着", "overlay_text": "闲着", "hold_seconds": 0, "is_fallback": True,
            },
        ], "presence", "status_rules")
        fake_clock["t"] = 1010.0  # idle=4s <= 6s，刷新 hold_until = 1040.0
        engine.step()
        fake_clock["t"] = 1020.0  # idle=14s > 6s（条件失效），仍在 hold_until=1040 内 -> 保持「聊天中」
        engine.step()
        check("保持期内条件失效仍保持原规则", engine.active_rule_id == "s-chat")

        # 更高优先级规则 AFK 在保持期内立即抢占
        osc.handle_osc_message(PARAM_AFK, True)
        engine.step()
        check("高优先级规则 AFK 在保持期内立即抢占", engine.active_rule_id == "s-afk")
        osc.handle_osc_message(PARAM_AFK, False)

        # 超过保持期 1040s，但距上次 API 切换(1006s)不足 60s -> 先评估到兜底但受最短切换间隔拦截，等到 >= 1066s 才切换
        fake_clock["t"] = 1050.0
        engine.step()
        check("超过保持期回到兜底规则", engine.active_rule_id == "s-fb")
        check("未满最短切换间隔(60s)不发 API 请求", len(api.updates) == 1)

        fake_clock["t"] = 1067.0
        engine.step()
        check("满最短切换间隔后执行第二次切换(join me)", len(api.updates) == 2 and api.updates[1][1] == "join me")

        # 手动覆盖检测：玩家在游戏里手动把状态改成 busy -> 周期轮询发现并暂停自动切换
        api.status = "busy"
        api.desc = "勿扰"
        fake_clock["t"] = 1190.0  # 距离上次 poll (1067s) > 120s
        engine.step()
        check("检测到手动修改状态后自动暂停", engine.manual_override_paused is True)

        # 暂停期间即使命中聊天中也不允许改状态
        osc.handle_osc_message(PARAM_VOICE, 0.3)
        fake_clock["t"] = 1192.0
        osc.handle_osc_message(PARAM_VOICE, 0.0)
        engine.step()
        check("手动覆盖暂停期间不调用 update_status", len(api.updates) == 2)

        # 恢复方式 1：远端改回程序上次设置的状态 ("join me", "闲着") -> 自动恢复
        fake_clock["t"] = 1316.0
        osc.handle_osc_message(PARAM_VOICE, 0.3)
        fake_clock["t"] = 1318.0
        osc.handle_osc_message(PARAM_VOICE, 0.0)
        api.status = "join me"
        api.desc = "闲着"
        fake_clock["t"] = 1320.0
        engine.step()
        check("远端状态改回一致后自动恢复切换", engine.manual_override_paused is False)
        check("自动恢复后重新应用当前命中的聊天规则", len(api.updates) == 3 and api.updates[2][1] == "ask me")

        # 恢复方式 2：手动覆盖暂停后点"恢复自动切换"
        api.status = "busy"
        fake_clock["t"] = 1450.0
        engine.step()
        check("再次触发手动覆盖暂停", engine.manual_override_paused is True)
        engine.resume_auto_switch()
        fake_clock["t"] = 1451.0
        engine.step()
        check("手动点击恢复后清除暂停标记", engine.manual_override_paused is False)

        # 暂停 30 分钟
        engine.pause_for(1800)
        check("暂停 30 分钟后 timed_pause_remaining > 1700", engine.get_state()["timed_pause_remaining"] > 1700)
        engine.resume_auto_switch()

        # 提醒规则：上升沿触发 + 冷却 + VRChat 未运行拦截
        engine._reminder_state.clear()
        events.clear()
        sounds.clear()
        fake_clock["t"] = 1600.0  # 距上次说话(1318s) = 282s >= 60s
        engine.step()
        rem_events = [e for e in events if e.get("type") == "presence_reminder"]
        check("提醒规则首次满足条件触发一次", len(rem_events) == 1)
        check("提醒触发时播放提示音", len(sounds) == 1)

        # 条件持续满足时不重复触发
        events.clear()
        fake_clock["t"] = 1610.0
        engine.step()
        check("条件持续满足不重复触发(上升沿)", not any(e.get("type") == "presence_reminder" for e in events))

        # 开口一次再沉默 65s（但距上次触发仅 75s < 5 分钟冷却）-> 不重复触发
        osc.handle_osc_message(PARAM_VOICE, 0.3)
        fake_clock["t"] = 1612.0
        osc.handle_osc_message(PARAM_VOICE, 0.0)
        engine.step()  # 跌回未满足
        fake_clock["t"] = 1680.0
        engine.step()
        check("冷却期(5分钟)内不重复触发提醒", not any(e.get("type") == "presence_reminder" for e in events))

        # 过冷却期（1600 + 301 = 1901s）后再开口->沉默 -> 再次触发
        fake_clock["t"] = 1898.0
        osc.handle_osc_message(PARAM_VOICE, 0.3)
        fake_clock["t"] = 1900.0
        osc.handle_osc_message(PARAM_VOICE, 0.0)
        engine.step()
        fake_clock["t"] = 1965.0
        engine.step()
        check("冷却期过后再次满足条件触发提醒", any(e.get("type") == "presence_reminder" for e in events))

        # VRChat 未运行时不触发提醒也不改状态，且重置本会话 Voice 接收状态
        events.clear()
        fake_vrc["running"] = False
        fake_clock["t"] = 2500.0
        engine.step()
        check("VRChat 未运行时不触发提醒", not any(e.get("type") == "presence_reminder" for e in events))
        check("VRChat 退出后重置 voice_received 标记", osc.speech.voice_received is False)
        fake_vrc["running"] = True

        # 401 状态暴露
        api.fail_401 = True
        fake_clock["t"] = 2700.0
        engine._poll_remote_status()
        check("API 401 暴露 cookie_valid=False", engine.cookie_valid is False and "401" in engine.api_error)
        api.fail_401 = False

        # 后续 5b/5c 测试 API 锁分离与退避前，重新送入一次 Voice 消息
        osc.handle_osc_message(PARAM_VOICE, 0.0)

        # 5b. 锁分离与并发防护：网络请求阻塞期间 get_state() 不被卡住且不并发发第二个请求
        blocking_started = threading.Event()
        blocking_release = threading.Event()

        class BlockingAPI:
            configured = True
            def __init__(self):
                self.me_calls = 0
                self.put_calls = 0

            def get_me(self):
                self.me_calls += 1
                blocking_started.set()
                blocking_release.wait(timeout=5.0)
                return {"id": "usr_me", "status": "active", "statusDescription": "orig"}

            def update_status(self, user_id, status=None, status_description=None):
                self.put_calls += 1
                return {"id": user_id, "status": status, "statusDescription": status_description}

        b_api = BlockingAPI()
        b_engine = PresenceEngine(
            cfg, osc, matcher=matcher, api=b_api,
            time_fn=lambda: fake_clock["t"],
            wall_time_fn=lambda: fake_clock["wall"],
            local_dt_fn=lambda: datetime(2026, 1, 2, 14, 0),
            vrc_running_fn=lambda: True,
            sound_fn=lambda: None,
            vrc_check_interval=0.0,
        )
        cfg.set(True, "presence", "auto_switch_enabled")
        t_step = threading.Thread(target=b_engine.step, daemon=True)
        t_step.start()
        entered = blocking_started.wait(timeout=2.0)
        t0 = time.monotonic()
        st_during_block = b_engine.get_state()
        dt_get_state = time.monotonic() - t0
        # 阻塞期间再调一次 step() 不应触发第二个并发请求
        b_engine.step()
        check("网络请求阻塞期间已进入 API 调用", entered)
        check("网络请求阻塞期间 get_state() 在 0.2 秒内返回", dt_get_state < 0.2 and isinstance(st_during_block, dict), "%.3fs" % dt_get_state)
        check("_api_inflight 期间并发 step() 不重发请求", b_api.me_calls == 1, str(b_api.me_calls))
        blocking_release.set()
        t_step.join(timeout=2.0)
        check("阻塞请求释放后完成状态写入", b_api.put_calls == 1 and b_engine.last_set_status is not None)

        # 5c. API 连续失败退避与历史合并防刷屏（PUT 失败 + GET 网络错误）
        fail_clock = {"t": 3000.0, "wall": 1700001000.0}

        class FailingAPI:
            configured = True
            def __init__(self, fail_get=False, fail_put=True):
                self.fail_get = fail_get
                self.fail_put = fail_put
                self.me_calls = 0
                self.put_calls = 0

            def get_me(self):
                self.me_calls += 1
                if self.fail_get:
                    raise vrchat_api.VRChatAPIError("HTTP 503", status=503)
                return {"id": "usr_me", "status": "active", "statusDescription": "old"}

            def update_status(self, user_id, status=None, status_description=None):
                self.put_calls += 1
                if self.fail_put:
                    raise vrchat_api.VRChatAPIError("HTTP 500", status=500)
                return {"id": user_id, "status": status, "statusDescription": status_description}

        f_api_put = FailingAPI(fail_get=False, fail_put=True)
        f_engine = PresenceEngine(
            cfg, osc, matcher=matcher, api=f_api_put,
            time_fn=lambda: fail_clock["t"],
            wall_time_fn=lambda: fail_clock["wall"],
            local_dt_fn=lambda: datetime(2026, 1, 2, 14, 0),
            vrc_running_fn=lambda: True,
            sound_fn=lambda: None,
            vrc_check_interval=0.0,
        )
        cfg.set(True, "presence", "auto_switch_enabled")
        cfg.set(60, "presence", "min_switch_interval")
        for sec in range(61):  # 60 秒每秒 step 一次
            fail_clock["t"] = 3000.0 + sec
            f_engine.step()
        check("PUT 连续失败时 60 秒假时钟内 API 调用不超过 2 次",
              f_api_put.put_calls <= 2 and f_api_put.me_calls <= 2,
              "me=%d put=%d" % (f_api_put.me_calls, f_api_put.put_calls))
        # 第二次失败后应倍增到 120s（3060 + 120 = 3180），在 3179s 前不应再调
        for sec in range(61, 180):
            fail_clock["t"] = 3000.0 + sec
            f_engine.step()
        check("第2次失败后退避倍增到120秒内不重试", f_api_put.put_calls == 2, str(f_api_put.put_calls))
        f_hist = f_engine.get_history()
        check("连续相同失败原因在历史里合并防刷屏",
              len(f_hist) == 1 and "×2" in f_hist[0]["reason"], repr(f_hist))

        # 恢复后重置退避
        f_api_put.fail_put = False
        fail_clock["t"] = 3180.0
        f_engine.step()
        check("API 恢复成功后切换成功并重置退避",
              f_api_put.put_calls == 3 and f_engine._api_fail_count == 0)

        # GET /auth/user 网络异常退避
        f_api_get = FailingAPI(fail_get=True, fail_put=False)
        g_engine = PresenceEngine(
            cfg, osc, matcher=matcher, api=f_api_get,
            time_fn=lambda: fail_clock["t"],
            wall_time_fn=lambda: fail_clock["wall"],
            local_dt_fn=lambda: datetime(2026, 1, 2, 14, 0),
            vrc_running_fn=lambda: True,
            sound_fn=lambda: None,
            vrc_check_interval=0.0,
        )
        for sec in range(61):
            fail_clock["t"] = 4000.0 + sec
            g_engine.step()
        check("GET 连续失败时 60 秒假时钟内调用不超过 2 次且不刷屏历史",
              f_api_get.me_calls <= 2 and len(g_engine.get_history()) == 1,
              "me=%d hist=%d" % (f_api_get.me_calls, len(g_engine.get_history())))

        # 5d. PUT 响应规范化优先写入 last_set_status，缺字段时退回发送值
        norm_clock = {"t": 5000.0, "wall": 1700002000.0}

        class NormalizingAPI:
            configured = True
            def __init__(self, omit_fields=False):
                self.status = "busy"
                self.desc = "初始"
                self.omit_fields = omit_fields
                self.put_calls = 0

            def get_me(self):
                return {"id": "usr_me", "status": self.status, "statusDescription": self.desc}

            def update_status(self, user_id, status=None, status_description=None):
                self.put_calls += 1
                if self.omit_fields:
                    self.status = status
                    self.desc = status_description
                    return {"id": user_id}
                # 模拟服务端规范化（去掉首尾空格，且状态标准化）
                self.status = "active" if status == "join me" else status
                self.desc = str(status_description or "").strip()
                return {"id": user_id, "status": self.status, "statusDescription": self.desc}

        cfg.set([
            {"id": "s-fb-norm", "name": "兜底", "enabled": True, "conditions": [],
             "status": "join me", "status_text": "  服务端规范化  ", "overlay_text": "闲着",
             "hold_seconds": 0, "is_fallback": True},
        ], "presence", "status_rules")
        n_api = NormalizingAPI(omit_fields=False)
        n_engine = PresenceEngine(
            cfg, osc, matcher=matcher, api=n_api,
            time_fn=lambda: norm_clock["t"],
            wall_time_fn=lambda: norm_clock["wall"],
            local_dt_fn=lambda: datetime(2026, 1, 2, 14, 0),
            vrc_running_fn=lambda: True,
            sound_fn=lambda: None,
            vrc_check_interval=0.0,
            manual_poll_interval=120.0,
        )
        n_engine.step()
        check("PUT 返回与发送不同时 last_set_status 优先采用服务端返回",
              n_engine.last_set_status == ("active", "服务端规范化"),
              repr(n_engine.last_set_status))
        norm_clock["t"] = 5130.0
        n_engine.step()
        check("后续 GET 返回服务端规范化值时不误判手动覆盖也不重复 PUT",
              n_engine.manual_override_paused is False and n_api.put_calls == 1,
              "paused=%s puts=%d" % (n_engine.manual_override_paused, n_api.put_calls))

        n_api2 = NormalizingAPI(omit_fields=True)
        n_engine2 = PresenceEngine(
            cfg, osc, matcher=matcher, api=n_api2,
            time_fn=lambda: norm_clock["t"],
            wall_time_fn=lambda: norm_clock["wall"],
            local_dt_fn=lambda: datetime(2026, 1, 2, 14, 0),
            vrc_running_fn=lambda: True,
            sound_fn=lambda: None,
            vrc_check_interval=0.0,
        )
        n_engine2.step()
        check("PUT 响应缺少 status/statusDescription 时退回发送值",
              n_engine2.last_set_status == ("join me", "  服务端规范化  "),
              repr(n_engine2.last_set_status))

        # 6. Matcher 因 presence 好友数条件拉取好友列表，并暴露房间信息
        cfg.set([], "rules")  # 无 exclude_friends 规则
        cfg.set([
            {
                "id": "s-friend", "name": "有好友在", "enabled": True,
                "conditions": [{"type": "friends_in_room", "operator": ">=", "value": 1}],
                "status": "join me", "status_text": "", "overlay_text": "有好友", "hold_seconds": 0, "is_fallback": False,
            },
            {"id": "s-fb", "name": "兜底", "enabled": True, "conditions": [], "status": "join me", "status_text": "", "overlay_text": "兜底", "hold_seconds": 0, "is_fallback": True},
        ], "presence", "status_rules")
        class FriendAPI:
            configured = True
            def get_friends(self):
                return [{"id": "usr_friend_1", "displayName": "MyFriend"}]
        matcher2 = Matcher(cfg, cache, api=FriendAPI(), time_fn=lambda: fake_clock["t"])
        matcher2.handle_log_event({"kind": "world", "location": "wrld_1:99~hidden(usr_x)~region(jp)", "world_id": "wrld_1"})
        matcher2.handle_log_event({"kind": "world_name", "name": "Test Lounge"})
        matcher2.handle_log_event({"kind": "join", "user_id": "usr_friend_1", "name": "MyFriend"})
        matcher2.handle_log_event({"kind": "join", "user_id": "usr_stranger", "name": "Stranger"})
        matcher2.refresh_friends_if_needed()
        deadline = time.time() + 5
        while time.time() < deadline and not matcher2._friends:
            time.sleep(0.02)
        rinfo = matcher2.get_presence_room_info()
        check("启用 friends_in_room 条件时自动加载好友列表", "usr_friend_1" in matcher2._friends)
        check("房间快照统计人数与好友数正确", rinfo["players_count"] == 2 and rinfo["friends_in_room"] == 1)
        check("房间快照包含实例位置与世界名", parse_instance_type(rinfo["location"]) == "friends+" and rinfo["world_name"] == "Test Lounge")

        # 切换实例：OnLeftRoom → 各玩家离开 → Entering Room（世界名在前）→ Joining
        fake_clock["t"] += 600
        matcher2.handle_log_event({"kind": "left_room"})
        matcher2.handle_log_event({"kind": "leave", "user_id": "usr_friend_1", "name": "MyFriend"})
        matcher2.handle_log_event({"kind": "leave", "user_id": "usr_stranger", "name": "Stranger"})
        rinfo = matcher2.get_presence_room_info()
        check("OnLeftRoom 后视为不在房间且清空计时",
              rinfo["in_room"] is False and rinfo["room_entered_at"] is None and rinfo["players_count"] == 0, repr(rinfo))
        alone_rule = [r for r in default_reminder_rules() if r["id"] == "remind-alone"][0]
        ctx_switch = EvaluationContext(players_count=0, in_room=False, room_duration_minutes=0.0)
        check("切换实例途中不触发「这里只有你」提醒",
              not all(evaluate_condition(c, ctx_switch)[0] for c in alone_rule["conditions"]))
        matcher2.handle_log_event({"kind": "world_name", "name": "Next World"})
        matcher2.handle_log_event({"kind": "world", "location": "wrld_2:1~region(jp)", "world_id": "wrld_2"})
        rinfo = matcher2.get_presence_room_info()
        check("世界名先于 Joining 出现时保留世界名",
              rinfo["world_name"] == "Next World" and rinfo["in_room"] is True
              and rinfo["room_entered_at"] == fake_clock["t"], repr(rinfo))

        # 7. 状态切换规则导出/导入与去重签名
        s_def = default_status_rules()
        r_def = default_reminder_rules()
        payload = presence_rules_payload(s_def, r_def)
        s_back, r_back, skipped = load_presence_rules_payload(payload)
        check("状态切换规则导出→导入往返无损",
              len(s_back) == len(s_def) and len(r_back) == len(r_def) and skipped == 0)
        s_copy = dict(s_def[1], id="different-id")
        check("同内容状态规则签名相同", status_rule_signature(s_def[1]) == status_rule_signature(s_copy))
        r_copy = dict(r_def[0], id="different-id")
        check("同内容提醒规则签名相同", reminder_rule_signature(r_def[0]) == reminder_rule_signature(r_copy))
        bad_payload = {
            "status_rules": [{"name": "无条件非兜底", "conditions": []}],
            "reminder_rules": [{"name": "无文字", "conditions": [{"type": "afk"}], "text": ""}],
        }
        sb2, rb2, sk2 = load_presence_rules_payload(bad_payload)
        check("无效状态/提醒规则被跳过", len(sb2) == 0 and len(rb2) == 0 and sk2 == 2)
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def test_mainwindow_tabs():
    print("== 主面板五标签页（雷达 / 状态切换 / 提醒 / 配置文件 / 通用设置）与工具栏换行 ==")
    import tkinter as tk
    import theme
    from main_window import MainWindow

    tmpdir = tempfile.mkdtemp()
    root = tk.Tk()
    root.withdraw()
    win = None
    try:
        theme.init_scaling(root)
        theme.apply_dark_style(root)
        root.update()
        cfg = config_mod.Config(os.path.join(tmpdir, "cfg.json"))
        cache = CacheStore(os.path.join(tmpdir, "cache.db"))
        matcher = Matcher(cfg, cache, api=None)
        win = MainWindow(root, cfg, matcher, apply_hooks=[matcher.reload_settings])
        top_tabs = [win.notebook.tab(t, "text").strip() for t in win.notebook.tabs()]
        check("顶层包含五大标签页(雷达/状态切换/提醒/配置文件/通用设置)",
              top_tabs == ["雷达", "状态切换", "提醒", "配置文件", "通用设置"], repr(top_tabs))
        check("主窗口标题标出当前激活配置文件名",
              "[默认]" in win.top.title(), repr(win.top.title()))
        radar_tabs = [win.radar_notebook.tab(t, "text").strip() for t in win.radar_notebook.tabs()]
        check("雷达子页包含 规则/房间/插件/雷达设置", radar_tabs == ["规则", "房间", "插件", "雷达设置"], repr(radar_tabs))
        win.select_tab("presence")
        check("select_tab 支持切换到状态切换页", win.notebook.index(win.notebook.select()) == 1)
        win.select_tab("reminder")
        check("select_tab 支持切换到提醒页", win.notebook.index(win.notebook.select()) == 2)
        win.select_tab("profiles")
        check("select_tab 支持切换到配置文件页", win.notebook.index(win.notebook.select()) == 3)
        win.radar_settings_tab.vars[("radar", "enabled")].set(False)
        win.radar_settings_tab._on_radar_toggle()
        check("取消勾选启用雷达即时写入配置并更新 matcher", cfg.get("radar", "enabled") is False and matcher.radar_enabled is False)

        # 通用设置中的说话阈值配置项与 [0, 1] 钳位
        check("通用设置包含说话阈值配置项", ("presence", "voice_threshold") in win.general_settings_tab.vars)
        win.general_settings_tab.vars[("presence", "voice_threshold")].set("0.12")
        check("通用设置修改说话阈值即时写入配置", abs(float(cfg.get("presence", "voice_threshold")) - 0.12) < 1e-6)
        win.general_settings_tab.vars[("presence", "voice_threshold")].set("1.8")
        check("说话阈值超上限时自动钳位到 1.0", abs(float(cfg.get("presence", "voice_threshold")) - 1.0) < 1e-6)

        # 规则页新增按钮自动换行（窄宽下折行且所有按钮均在容器宽度内、无裁剪）
        root.update()
        add_bar = win.rule_editor.add_bar
        narrow_w = 240
        add_bar.relayout(width=narrow_w)
        root.update_idletasks()
        placed = [(int(w.place_info()["x"]), int(w.place_info()["y"]), w.winfo_reqwidth()) for w, _ in add_bar._items]
        ys = {y for _, y, _ in placed}
        all_inside = all(x >= 0 and x + rw <= narrow_w for x, _, rw in placed)
        check("窄宽下规则新增按钮自动换行且全部按钮在可视范围内",
              len(placed) >= 6 and len(ys) >= 2 and all_inside, repr(placed))
        narrow_h = int(add_bar.cget("height"))
        add_bar.relayout(width=1200)
        root.update_idletasks()
        wide_ys = {int(w.place_info()["y"]) for w, _ in add_bar._items}
        wide_h = int(add_bar.cget("height"))
        check("宽屏下规则新增按钮自动收拢为单行且高度收缩",
              len(wide_ys) == 1 and narrow_h > wide_h, "%d -> %d" % (narrow_h, wide_h))
    finally:
        if win is not None:
            try:
                win.top.destroy()
            except Exception:
                pass
        try:
            for aid in root.tk.call("after", "info"):
                try:
                    root.after_cancel(aid)
                except Exception:
                    pass
            root.update()
        except Exception:
            pass
        root.destroy()
        shutil.rmtree(tmpdir, ignore_errors=True)


def test_presence_ui_overlay_and_demo():
    print("== 状态切换UI、悬浮窗底部栏/折叠细线与演示模式 ==")
    import tkinter as tk
    import theme
    import demo
    from overlay import Overlay
    from main_window import MainWindow
    from presence_osc import PresenceOSC, PARAM_MUTE, PARAM_AFK, PARAM_VOICE
    from presence_engine import PresenceEngine
    from presence_ui import PresenceTab, ReminderTab

    tmpdir = tempfile.mkdtemp()
    root = tk.Tk()
    root.withdraw()
    ov = None
    win = None
    try:
        theme.init_scaling(root)
        theme.apply_dark_style(root)
        root.update()
        cfg = config_mod.Config(os.path.join(tmpdir, "cfg.json"))
        cache = CacheStore(os.path.join(tmpdir, "cache.db"))

        fake_t = {"t": 500.0}
        fake_vrc = {"running": True}
        fake_api = demo.FakeAPI(latency=0.0)
        matcher = Matcher(cfg, cache, api=fake_api, time_fn=lambda: fake_t["t"])
        osc = PresenceOSC(voice_threshold=0.05, time_fn=lambda: fake_t["t"])
        engine = PresenceEngine(
            cfg, osc, matcher=matcher, api=fake_api,
            time_fn=lambda: fake_t["t"],
            vrc_running_fn=lambda: fake_vrc["running"],
            sound_fn=lambda: None,
            eval_interval=0.1,
            demo_mode=True,
        )
        engine._demo_auto_switch = True
        engine._demo_min_switch_interval = 0.0

        # 初始 OSC + 说话触发「聊天中」
        osc.handle_osc_message(PARAM_MUTE, False)
        osc.handle_osc_message(PARAM_AFK, False)
        osc.handle_osc_message(PARAM_VOICE, 0.3)
        osc.speech.seed_demo_state(recent_duration=6.5, idle_seconds=0.1)
        engine.step()

        ov = Overlay(root, cfg, matcher, open_main=lambda tab=None: None, on_quit=lambda: None, presence_engine=engine)
        win = MainWindow(root, cfg, matcher, apply_hooks=[matcher.reload_settings, engine.reload_settings, ov.apply_settings],
                         overlay=ov, presence_engine=engine)

        check("主面板加载真实 PresenceTab", isinstance(win.presence_tab, PresenceTab))
        check("主面板加载真实独立 ReminderTab", isinstance(win.reminder_tab, ReminderTab))
        sub_tabs = [win.presence_tab.sub_notebook.tab(t, "text").strip() for t in win.presence_tab.sub_notebook.tabs()]
        check("状态切换仅包含两个子页(状态规则/切换记录)", sub_tabs == ["状态规则", "切换记录"], repr(sub_tabs))

        # 验证独立提醒页：开关同步、传感器指示不含 Cookie、规则列表与实时条件刷新
        win.reminder_tab.refresh_live()
        root.update()
        check("提醒页传感器状态条不含 Cookie 项", "cookie" not in win.reminder_tab.sensor_strip._pills)
        check("提醒页包含默认提醒规则", len(win.reminder_tab.reminder_tree.get_children()) == 2)
        win.reminder_tab.reminder_tree.selection_set("remind-idle-talk")
        win.reminder_tab._on_select_reminder_rule()
        win.reminder_tab.refresh_live()
        root.update()
        check("提醒页条件编辑器实时渲染评估状态",
              win.reminder_tab._reminder_cond_editor is not None
              and len(win.reminder_tab._reminder_cond_editor._row_widgets) >= 1)

        # 选中 status-chatting，验证实时绿 ✓，然后切为空闲验证红 ✕
        win.presence_tab.status_tree.selection_set("status-chatting")
        win.presence_tab._on_select_status_rule()
        win.presence_tab.refresh_live()
        root.update()
        check("实时状态面板显示当前命中规则", "聊天中" in win.presence_tab.live_rule_lbl.cget("text"))
        check("实时状态面板显示 OSC 在线", "OSC: 在线" in win.presence_tab.live_detail_text())
        check("无警告时 live_api_warn_lbl 为空", win.presence_tab.live_api_warn_lbl.cget("text") == "")
        cond_lbl = win.presence_tab._status_cond_editor._row_widgets[0]["status_lbl"]
        check("命中条件实时显示绿色 ✓", cond_lbl.cget("text").startswith("✓") and cond_lbl.cget("fg") == theme.OK)

        # 变为沉默空闲 -> 不再命中聊天中，条件应变为红 ✕（且不破坏状态编辑器）
        osc.handle_osc_message(PARAM_VOICE, 0.0)
        osc.speech.seed_demo_state(recent_duration=0.0, idle_seconds=120.0)
        fake_t["t"] = 600.0
        with engine._lock:
            engine.hold_until = 0.0
        engine.step()
        win.presence_tab.refresh_live()
        root.update()
        check("未命中条件实时更新为红色 ✕", cond_lbl.cget("text").startswith("✕") and cond_lbl.cget("fg") == theme.ERR)
        check("切换记录树包含状态切换历史", len(win.presence_tab.history_tree.get_children()) >= 1)

        # 悬浮窗底部栏与折叠细线测试
        check("默认 reminder=True 时显示底部 presence_bar", ov.presence_bar.winfo_manager() == "pack")
        engine._demo_auto_switch = False
        cfg.set(False, "presence", "reminder_enabled")
        ov._presence_state = engine.get_state()
        ov._refresh_presence_bar()
        root.update()
        check("自动切换与提醒全关时隐藏底部 presence_bar", ov.presence_bar.winfo_manager() == "")

        cfg.set(True, "presence", "reminder_enabled")
        engine._demo_auto_switch = True
        ov._presence_state = engine.get_state()
        ov._refresh_presence_bar()
        root.update()
        check("重新开启后底部 presence_bar 恢复显示", ov.presence_bar.winfo_manager() == "pack")

        # 关闭雷达时仅隐藏雷达 body，保留底部 presence_bar
        cfg.set(False, "radar", "enabled")
        ov.apply_settings()
        root.update()
        check("关闭雷达后隐藏雷达主体保留底部栏", ov.body.winfo_manager() == "" and ov.presence_bar.winfo_manager() == "pack")
        cfg.set(True, "radar", "enabled")
        ov.apply_settings()

        # 提醒高亮与恢复（默认不附加雷达命中名单）
        ov._handle({"type": "presence_reminder", "rule_name": "长时间未开口", "text": "11 分钟没开口了"})
        root.update()
        check("提醒触发时底部栏高亮并只显示简洁提醒文案",
              ov.presence_label.cget("text") == "🔔 11 分钟没开口了"
              and "房间里有" not in ov.presence_label.cget("text")
              and ov._presence_row.cget("bg") != theme.BG_CARD)
        ov._clear_reminder_highlight()
        root.update()
        check("提醒恢复后底部栏还原深色背景",
              not ov.presence_label.cget("text").startswith("🔔 ") and ov._presence_row.cget("bg") == theme.BG_CARD)

        # 折叠为细色条与展开
        ov.toggle_collapse()
        root.update()
        check("折叠时隐藏雷达主体与底部栏并显示细色条",
              ov.body.winfo_manager() == ""
              and ov.presence_bar.winfo_manager() == ""
              and ov.collapsed_line.winfo_manager() == "pack"
              and ov.collapsed_line.cget("bg") == ov._presence_dot_color
              and int(ov.collapsed_line.cget("height")) >= max(4, theme.px(4)))
        ov.toggle_collapse()
        root.update()
        check("展开后恢复雷达主体与底部栏",
              ov.body.winfo_manager() == "pack"
              and ov.presence_bar.winfo_manager() == "pack"
              and ov.collapsed_line.winfo_manager() == "")

        # 未收到 Voice 时悬浮窗状态栏与状态切换页提示
        osc.clear_vrc_session()
        osc.handle_osc_message(PARAM_MUTE, False)
        fake_t["t"] = 700.0
        engine.step()
        ov._presence_state = engine.get_state()
        ov._refresh_presence_bar()
        win.presence_tab.refresh_live()
        root.update()
        check("未收到 Voice 时悬浮窗显示警告文案",
              ov.presence_label.cget("text") == "⚠ 收不到 VRChat 的 Voice（检查 OSC）",
              ov.presence_label.cget("text"))
        check("未收到 Voice 时状态切换页显示未收到 Voice 与告警",
              "未收到 Voice" in win.presence_tab.live_detail_text()
              and "收不到 VRChat 的 Voice" in win.presence_tab.live_api_warn_lbl.cget("text"))

        # Demo FakeAPI.update_status & setup_presence 不修改真实配置（且默认规则关闭 append_radar_matches）
        cfg.set(False, "presence", "auto_switch_enabled")
        old_rem = list(cfg.get("presence", "reminder_rules") or [])
        if old_rem:
            old_rem[0] = dict(old_rem[0], append_radar_matches=True)
            cfg.set(old_rem, "presence", "reminder_rules")
        osc2 = PresenceOSC(voice_threshold=0.05)
        eng2 = PresenceEngine(cfg, osc2, matcher=matcher, api=None, sound_fn=lambda: None)
        f_api2 = demo.setup_presence(eng2, osc2, config=cfg, matcher=matcher, run_script=False)
        check("demo.setup_presence 开启内存演示切换但不污染配置文件",
              eng2.is_auto_switch_enabled() is True and cfg.get("presence", "auto_switch_enabled") is False)
        check("demo.setup_presence 默认提醒规则关闭 append_radar_matches 且不改写用户配置",
              all(r.get("append_radar_matches") is False for r in eng2.get_reminder_rules())
              and cfg.get("presence", "reminder_rules")[0].get("append_radar_matches") is True)
        check("demo.setup_presence 默认提醒规则均关闭声音提醒",
              all(r.get("play_sound") is False for r in eng2.get_reminder_rules()))
        res_st = f_api2.update_status("usr_me", status="busy", status_description="A" * 40)
        check("FakeAPI.update_status 正确更新并截断到 32 字符",
              res_st["status"] == "busy" and len(res_st["statusDescription"]) == 32 and f_api2.get_me()["status"] == "busy")
    finally:
        if ov is not None:
            ov.destroy()
        if win is not None:
            try:
                win.top.destroy()
            except Exception:
                pass
        try:
            for aid in root.tk.call("after", "info"):
                try:
                    root.after_cancel(aid)
                except Exception:
                    pass
            root.update()
        except Exception:
            pass
        root.destroy()
        shutil.rmtree(tmpdir, ignore_errors=True)


def test_cache_retention_and_fetch_priority():
    print("== 过期缓存保留与拉取优先级（先缺失、再按老到新、未过期跳过） ==")
    from unittest.mock import patch
    from matcher import MUTUAL_TTL
    from vrchat_api import VRChatAPI, VRChatAPIError

    tmpdir = tempfile.mkdtemp()
    try:
        cfg = config_mod.Config(os.path.join(tmpdir, "config.json"))
        cfg.set(4, "api", "profile_cache_hours")
        cfg.set([
            {"id": "kw", "name": "日语", "type": "keyword", "keywords": ["日语"], "mode": "any", "enabled": True},
        ], "rules")
        cache = CacheStore(os.path.join(tmpdir, "cache.db"))

        now = time.time()
        # 1. 预置 DB：1 个不在当前房间的过期记录、1 个未过期记录、3 个不同新旧程度的过期记录
        def _seed_profile(uid, name, bio, fetched_at):
            cache.put_profile(uid, {"displayName": name, "bio": bio, "bioLinks": []})
            cache._conn.execute("UPDATE profiles SET fetched_at = ? WHERE user_id = ?", (fetched_at, uid))
            cache._conn.commit()

        _seed_profile("usr_unrelated", "Unrelated", "旧资料", now - 3600 * 24)
        _seed_profile("usr_fresh", "Fresh", "日语未过期", now - 3600 * 1)
        _seed_profile("usr_exp_mid", "ExpMid", "日语旧", now - 3600 * 10)
        _seed_profile("usr_exp_new", "ExpNew", "普通旧", now - 3600 * 5)
        _seed_profile("usr_exp_old", "ExpOld", "普通最老", now - 3600 * 20)

        profile_calls = []

        class OrderAPI:
            configured = True

            def get_profile(self, uid):
                profile_calls.append(uid)
                bios = {
                    "usr_miss_1": "新来的日语玩家",
                    "usr_miss_2": "新来的普通玩家",
                    "usr_exp_old": "更新后的日语简介",
                    "usr_exp_mid": "更新后不再提关键词",
                    "usr_exp_new": "更新后的普通简介",
                    "usr_fresh": "不应被调用",
                }
                return {"id": uid, "displayName": uid, "bio": bios.get(uid, ""), "bioLinks": []}

        matcher = Matcher(cfg, cache, api=OrderAPI())
        # 故意打乱进房顺序：未过期、过期(新)、缺失1、过期(中)、过期(老)、缺失2
        for uid in ("usr_fresh", "usr_exp_new", "usr_miss_1", "usr_exp_mid", "usr_exp_old", "usr_miss_2"):
            matcher._players[uid] = {"name": uid, "user_id": uid}
        matcher.run_scan()

        expected_order = ["usr_miss_1", "usr_miss_2", "usr_exp_old", "usr_exp_mid", "usr_exp_new"]
        check("简介拉取顺序：先缺失、再按老到新、未过期不重复拉取",
              profile_calls == expected_order, repr(profile_calls))
        check("未过期的玩家未触发API拉取", "usr_fresh" not in profile_calls)

        # 验证 DB 中不在当前房间的过期记录依然完整保留，未被自动清除
        unrel_prof, unrel_ts = cache.get_profile("usr_unrelated")
        check("其他不在房间里的过期记录不被自动清除",
              unrel_prof is not None and unrel_prof.get("bio") == "旧资料"
              and abs(unrel_ts - (now - 3600 * 24)) < 2.0,
              repr((unrel_prof, unrel_ts)))

        # 验证被使用的过期记录已更新到 DB 且匹配结果同步更新
        old_prof, old_ts = cache.get_profile("usr_exp_old")
        check("使用到的过期记录已更新内容与时间戳",
              old_prof and old_prof.get("bio") == "更新后的日语简介" and old_ts >= now - 1.0)
        with matcher._lock:
            matched_uids = set(matcher._matches.keys())
        check("更新后的匹配结果准确（Fresh/Miss1/ExpOld命中，ExpMid取消命中）",
              matched_uids == {"usr_fresh", "usr_miss_1", "usr_exp_old"}, repr(matched_uids))

        # 2. 留在同一房间超过有效期后再次扫描：能识别内存缓存过期并重新更新
        profile_calls.clear()
        past_ts = time.time() - 3600 * 6
        cache._conn.execute("UPDATE profiles SET fetched_at = ? WHERE user_id = 'usr_fresh'", (past_ts,))
        cache._conn.commit()
        with matcher._lock:
            matcher._profiles["usr_fresh"]["_fetched_at"] = past_ts
        matcher.run_scan()
        check("同房间内存资料过期后下次扫描自动更新",
              profile_calls == ["usr_fresh"], repr(profile_calls))

        # 3. API 拉取过期记录失败时：保留 DB 旧记录与旧时间戳，下次仍会重试更新
        fail_ts = time.time() - 3600 * 12
        _seed_profile("usr_fail", "FailUser", "日语旧缓存", fail_ts)

        class FailAPI:
            configured = True

            def get_profile(self, uid):
                raise VRChatAPIError("模拟网络超时", status=503)

        matcher_fail = Matcher(cfg, cache, api=FailAPI())
        matcher_fail._players["usr_fail"] = {"name": "FailUser", "user_id": "usr_fail"}
        matcher_fail.run_scan()
        fp, fts = cache.get_profile("usr_fail")
        check("过期记录更新失败时保留原DB记录和旧时间",
              fp and fp.get("bio") == "日语旧缓存" and abs(fts - fail_ts) < 2.0, repr((fp, fts)))
        check("过期记录更新失败时仍退回旧缓存用于匹配",
              "usr_fail" in matcher_fail._matches)

        # 4. 混合规则（profile + mutual_count + mutual_friends）统一按缺失优先、过期老到新排序
        cfg2 = config_mod.Config(os.path.join(tmpdir, "config2.json"))
        cfg2.set(4, "api", "profile_cache_hours")
        cfg2.set([
            {"id": "kw", "name": "日语", "type": "keyword", "keywords": ["日语"], "enabled": True},
            {"id": "mc", "name": "共友({count})", "type": "mutual_friends",
             "operator": ">=", "count": 1, "limit_users": False, "enabled": True},
            {"id": "mf", "name": "指定共友({count})", "type": "mutual_friends",
             "operator": ">=", "count": 1, "limit_users": True,
             "users": [{"user_id": "usr_f1", "name": "F1"}], "enabled": True},
        ], "rules")
        cache2 = CacheStore(os.path.join(tmpdir, "cache2.db"))
        now2 = time.time()
        me = "usr_me"

        # u1: profile 未过期, mutual_count 缺失, mutual_friends 过期(40h前)
        cache2.put_profile("u1", {"displayName": "U1", "bio": "ok", "bioLinks": []})
        cache2._conn.execute("UPDATE profiles SET fetched_at = ? WHERE user_id = 'u1'", (now2 - 1000,))
        cache2.put_mutual_friends(me, "u1", [])
        cache2._conn.execute("UPDATE mutual_friends SET fetched_at = ? WHERE me = ? AND user_id = 'u1'",
                             (now2 - MUTUAL_TTL - 3600 * 16, me))
        # u2: profile 过期(10h前), mutual_count 过期(60h前, 最老!), mutual_friends 未过期
        cache2.put_profile("u2", {"displayName": "U2", "bio": "ok", "bioLinks": []})
        cache2._conn.execute("UPDATE profiles SET fetched_at = ? WHERE user_id = 'u2'", (now2 - 3600 * 10,))
        cache2.put_mutual_count(me, "u2", 0)
        cache2._conn.execute("UPDATE mutual_counts SET fetched_at = ? WHERE me = ? AND user_id = 'u2'",
                             (now2 - MUTUAL_TTL - 3600 * 36, me))
        cache2.put_mutual_friends(me, "u2", [{"id": "usr_f1", "displayName": "F1"}])
        cache2._conn.execute("UPDATE mutual_friends SET fetched_at = ? WHERE me = ? AND user_id = 'u2'",
                             (now2 - 1000, me))
        # u3: profile 缺失, mutual_count 未过期, mutual_friends 缺失
        cache2.put_mutual_count(me, "u3", 3)
        cache2._conn.execute("UPDATE mutual_counts SET fetched_at = ? WHERE me = ? AND user_id = 'u3'",
                             (now2 - 1000, me))
        cache2._conn.commit()

        mixed_calls = []

        class MixedAPI:
            configured = True

            def get_me(self):
                return {"id": me}

            def get_profile(self, uid):
                mixed_calls.append(("profile", uid))
                return {"id": uid, "displayName": uid, "bio": "日语", "bioLinks": []}

            def get_mutual_counts(self, uid):
                mixed_calls.append(("mutual_count", uid))
                return {"friends": 2}

            def get_mutual_friends(self, uid):
                mixed_calls.append(("mutual_friends", uid))
                return [{"id": "usr_f1", "displayName": "F1"}]

        matcher2 = Matcher(cfg2, cache2, api=MixedAPI())
        for uid in ("u1", "u2", "u3"):
            matcher2._players[uid] = {"name": uid, "user_id": uid}
        matcher2.run_scan()

        expected_mixed = [
            # 缺失项全部优先（profile -> mutual_count -> mutual_friends）
            ("profile", "u3"),
            ("mutual_count", "u1"),
            ("mutual_friends", "u3"),
            # 过期项按 fetched_at 由老到新：u2.mutual_count(60h) -> u1.mutual_friends(40h) -> u2.profile(10h)
            ("mutual_count", "u2"),
            ("mutual_friends", "u1"),
            ("profile", "u2"),
        ]
        check("混合信息（简介+共同好友）严格先缺失再按老到新，未过期跳过",
              mixed_calls == expected_mixed, repr(mixed_calls))

        # 5. 真实 VRChatAPI（带令牌桶并发管线）下同样严格按优先级发出请求
        cache3 = CacheStore(os.path.join(tmpdir, "cache3.db"))
        now3 = time.time()
        cache3.put_profile("p_fresh", {"displayName": "PF", "bio": "", "bioLinks": []})
        cache3._conn.execute("UPDATE profiles SET fetched_at = ? WHERE user_id = 'p_fresh'", (now3 - 600,))
        cache3.put_profile("p_exp_newer", {"displayName": "PN", "bio": "", "bioLinks": []})
        cache3._conn.execute("UPDATE profiles SET fetched_at = ? WHERE user_id = 'p_exp_newer'", (now3 - 3600 * 6,))
        cache3.put_profile("p_exp_older", {"displayName": "PO", "bio": "", "bioLinks": []})
        cache3._conn.execute("UPDATE profiles SET fetched_at = ? WHERE user_id = 'p_exp_older'", (now3 - 3600 * 18,))
        cache3._conn.commit()

        real_api = VRChatAPI("fake_auth_cookie", requests_per_second=50.0, burst=2.0)
        http_order = []

        class _FakeResp:
            def __init__(self, uid):
                self.status_code = 200
                self._uid = uid
                self.headers = {}

            def json(self):
                return {"id": self._uid, "displayName": self._uid, "bio": "ok", "bioLinks": []}

        def _fake_get(url, headers=None, timeout=None):
            uid = url.rsplit("/", 1)[-1]
            http_order.append(uid)
            time.sleep(0.02)
            return _FakeResp(uid)

        matcher3 = Matcher(cfg, cache3, api=real_api)
        for uid in ("p_fresh", "p_exp_newer", "p_miss", "p_exp_older"):
            matcher3._players[uid] = {"name": uid, "user_id": uid}
        with patch("vrchat_api.requests.get", side_effect=_fake_get):
            matcher3.run_scan()
        matcher3.stop()

        check("真实VRChatAPI管线并发下请求严格保序（缺失 -> 最老 -> 较新，跳过未过期）",
              http_order == ["p_miss", "p_exp_older", "p_exp_newer"], repr(http_order))
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def test_encounter_tracking():
    print("== 相遇次数统计（公开房 / 私人房 & 去重 & 展示） ==")
    from presence_rules import classify_instance_privacy

    # 1. 实例公开/私人分类：仅 Public 和 Group Public 算公开，其余全算私人
    check("Public 归类为 public",
          classify_instance_privacy("wrld_11111111:12345~region(jp)") == "public")
    check("Public + ageGate 归类为 public",
          classify_instance_privacy("wrld_11111111:12345~region(jp)~ageGate") == "public")
    check("Group Public 归类为 public",
          classify_instance_privacy("wrld_11111111:12345~group(grp_1)~groupAccessType(public)~region(jp)") == "public")
    check("Group Public 大小写不敏感",
          classify_instance_privacy("wrld_11111111:12345~group(grp_1)~groupAccessType(Public)~region(us)") == "public")
    check("Group+ 归类为 private",
          classify_instance_privacy("wrld_11111111:12345~group(grp_1)~groupAccessType(plus)~region(jp)") == "private")
    check("Group Members 归类为 private",
          classify_instance_privacy("wrld_11111111:12345~group(grp_1)~groupAccessType(members)~region(jp)") == "private")
    check("无 groupAccessType 的 Group 归类为 private",
          classify_instance_privacy("wrld_11111111:12345~group(grp_1)~region(jp)") == "private")
    check("Friends+ 归类为 private",
          classify_instance_privacy("wrld_11111111:12345~hidden(usr_host)~region(jp)") == "private")
    check("Friends 归类为 private",
          classify_instance_privacy("wrld_11111111:12345~friends(usr_host)~region(jp)") == "private")
    check("Invite+ 归类为 private",
          classify_instance_privacy("wrld_11111111:12345~private(usr_host)~canRequestInvite~region(jp)") == "private")
    check("Invite 归类为 private",
          classify_instance_privacy("wrld_11111111:12345~private(usr_host)~region(jp)") == "private")
    check("无效/空位置返回 None",
          classify_instance_privacy("") is None and classify_instance_privacy("wrld_11111111") is None)

    tmpdir = tempfile.mkdtemp()
    try:
        cfg = config_mod.Config(os.path.join(tmpdir, "config.json"))
        cfg.set([
            {"id": "kw", "name": "日语", "type": "keyword", "keywords": ["日语"], "enabled": True},
        ], "rules")
        cache = CacheStore(os.path.join(tmpdir, "cache.db"))

        # 2. 通过 Matcher 日志事件累计各种实例中的相遇次数
        matcher = Matcher(cfg, cache, api=None)
        matcher.handle_log_event({"kind": "local", "name": "Me", "user_id": "usr_me", "time": "2026.12.05 10:00:00"})

        visits = [
            ("wrld_11111111:100~region(jp)", "2026.12.05 10:01:00"),                                     # public (#1)
            ("wrld_11111111:101~group(grp_1)~groupAccessType(public)~region(jp)", "2026.12.05 10:10:00"),  # group public (#2)
            ("wrld_11111111:102~group(grp_1)~groupAccessType(plus)~region(jp)", "2026.12.05 10:20:00"),    # private (#1)
            ("wrld_11111111:103~group(grp_1)~groupAccessType(members)~region(jp)", "2026.12.05 10:30:00"), # private (#2)
            ("wrld_11111111:104~hidden(usr_host)~region(jp)", "2026.12.05 10:40:00"),                      # private (#3)
            ("wrld_11111111:105~friends(usr_host)~region(jp)", "2026.12.05 10:50:00"),                     # private (#4)
            ("wrld_11111111:106~private(usr_host)~canRequestInvite~region(jp)", "2026.12.05 11:00:00"),    # private (#5)
            ("wrld_11111111:107~private(usr_host)~region(jp)", "2026.12.05 11:10:00"),                     # private (#6)
        ]

        for idx, (loc, ts) in enumerate(visits):
            matcher.handle_log_event({"kind": "world", "location": loc, "world_id": "wrld_11111111", "time": ts})
            matcher.handle_log_event({"kind": "join", "name": "Me", "user_id": "usr_me", "time": ts})
            matcher.handle_log_event({"kind": "join", "name": "Alice", "user_id": "usr_alice", "time": ts})
            # 同一次房间内重复 join（例如断线重连）不应重复计数
            if idx == 0:
                matcher.handle_log_event({"kind": "leave", "name": "Alice", "user_id": "usr_alice", "time": ts})
                matcher.handle_log_event({"kind": "join", "name": "Alice", "user_id": "usr_alice", "time": ts})

        enc_alice = matcher.get_encounter("usr_alice")
        check("总相遇次数与公开/私人拆分数准确",
              enc_alice["total"] == 8 and enc_alice["public"] == 2 and enc_alice["private"] == 6,
              repr(enc_alice))
        enc_me = matcher.get_encounter("usr_me")
        check("本机玩家不计入相遇次数",
              enc_me["total"] == 0 and enc_me["public"] == 0 and enc_me["private"] == 0,
              repr(enc_me))

        # 3. 重启软件并从头重放同一份日志，不能重复累加
        matcher_replay = Matcher(cfg, cache, api=None)
        matcher_replay.handle_log_event({"kind": "local", "name": "Me", "user_id": "usr_me", "time": "2026.12.05 10:00:00"})
        for loc, ts in visits:
            matcher_replay.handle_log_event({"kind": "world", "location": loc, "world_id": "wrld_11111111", "time": ts})
            matcher_replay.handle_log_event({"kind": "join", "name": "Alice", "user_id": "usr_alice", "time": ts})
        enc_after_replay = matcher_replay.get_encounter("usr_alice")
        check("重放旧日志不重复计数",
              enc_after_replay["total"] == 8 and enc_after_replay["public"] == 2 and enc_after_replay["private"] == 6,
              repr(enc_after_replay))

        # 4. 清空简介缓存不清除相遇次数历史
        cache.clear_profiles()
        enc_after_clear = cache.get_encounter("usr_alice")
        check("清空简介缓存保留相遇次数记录",
              enc_after_clear["total"] == 8 and enc_after_clear["public"] == 2 and enc_after_clear["private"] == 6,
              repr(enc_after_clear))

        # 5. get_roster / _emit_matches / UI（详情弹窗与房间页）均携带并展示相遇统计
        roster = matcher.get_roster()
        alice_row = next((e for e in roster if e["user_id"] == "usr_alice"), None)
        check("get_roster 携带相遇统计",
              alice_row and alice_row.get("encounters", {}).get("total") == 8
              and alice_row["encounters"]["public"] == 2 and alice_row["encounters"]["private"] == 6,
              repr(alice_row))

        emitted = []
        matcher.sinks.append(emitted.append)
        matcher._profiles["usr_alice"] = {"displayName": "Alice", "bio": "日语测试", "bioLinks": []}
        matcher._apply_local_rules("usr_alice", matcher._profiles["usr_alice"])
        matcher._emit_matches()
        match_evs = [e for e in emitted if e.get("type") == "matches"]
        m_alice = next((m for m in match_evs[-1]["matches"] if m["user_id"] == "usr_alice"), None) if match_evs else None
        check("matches 事件携带相遇统计",
              m_alice and m_alice.get("encounters", {}).get("total") == 8, repr(m_alice))

        import tkinter as tk
        from overlay import Overlay
        from main_window import StatusTab
        root = tk.Tk()
        root.withdraw()
        ov = None
        win_detail = None
        try:
            ov = Overlay(root, cfg, matcher, open_main=lambda: None, on_quit=lambda: None)
            win_detail = ov._show_detail(m_alice)
            root.update()
            lbl_txt = win_detail._encounter_label.cget("text")
            check("详情弹窗显示总次数与公开/私人次数",
                  "8" in lbl_txt and "公开房 2" in lbl_txt and "私人房 6" in lbl_txt, repr(lbl_txt))

            tab = StatusTab(root, matcher)
            tab._refresh()
            rows = [tab.tree.item(iid, "values") for iid in tab.tree.get_children()]
            alice_tree = next((r for r in rows if r and r[0] == "Alice"), None)
            check("房间页显示相遇次数（公/私）",
                  alice_tree is not None and len(alice_tree) >= 3 and alice_tree[2] == "8次 (2/6)",
                  repr(alice_tree))
            tab.destroy()
        finally:
            if win_detail is not None:
                try:
                    win_detail.destroy()
                except Exception:
                    pass
            if ov is not None:
                ov.destroy()
            try:
                for aid in root.tk.call("after", "info"):
                    try:
                        root.after_cancel(aid)
                    except Exception:
                        pass
                root.update()
            except Exception:
                pass
            root.destroy()
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def test_rule_profiles():
    print("== 多套规则配置文件管理（新建/复制/重命名/删除确认/激活/导入导出/标题联动） ==")
    import json
    import tkinter as tk
    from unittest.mock import patch
    import theme
    from main_window import MainWindow
    from presence_osc import PresenceOSC
    from presence_engine import PresenceEngine

    tmpdir = tempfile.mkdtemp()
    try:
        # 1. 老配置无 rule_profiles 字段 -> 自动迁移为「默认」且保留原规则
        cfg_path = os.path.join(tmpdir, "config.json")
        with open(cfg_path, "w", encoding="utf-8") as f:
            json.dump({
                "cookies": {"auth": "secret_cookie_val"},
                "ui": {"alpha": 0.77},
                "llm": {"api_key": "sk-keep-me"},
                "radar": {"enabled": True},
                "rules": [{"id": "r-old", "name": "旧雷达规则", "type": "keyword", "keywords": ["老规则"], "enabled": True}],
                "presence": {
                    "auto_switch_enabled": True,
                    "voice_threshold": 0.12,
                },
            }, f, ensure_ascii=False)

        cfg = config_mod.Config(cfg_path)
        active_id, items = cfg.list_rule_profiles()
        check("旧配置自动迁移出默认配置文件", len(items) == 1 and items[0]["name"] == "默认" and items[0]["id"] == active_id)
        check("默认配置文件包含原有雷达规则",
              len(items[0]["rules"]) == 1 and items[0]["rules"][0]["name"] == "旧雷达规则")

        # 2. 新建（空白 / 默认）、复制、重命名、排序
        p_blank = cfg.create_rule_profile("挂机模式", template="blank", activate=False)
        check("新建空白配置文件：雷达与提醒规则为空，仅保留状态兜底规则",
              len(p_blank["rules"]) == 0 and len(p_blank["status_rules"]) == 1
              and p_blank["status_rules"][0].get("is_fallback") is True
              and len(p_blank["reminder_rules"]) == 0, repr(p_blank))

        p_dup = cfg.duplicate_rule_profile(active_id)
        check("复制配置文件自动生成副本名称且内容一致",
              p_dup["name"] == "默认 副本" and len(p_dup["rules"]) == 1 and p_dup["rules"][0]["name"] == "旧雷达规则")

        p_renamed = cfg.rename_rule_profile(p_dup["id"], "活动房方案")
        check("重命名配置文件生效", p_renamed["name"] == "活动房方案")

        # 3. 激活切换：仅替换三类规则，绝不改动其他设置；切换前自动保存原配置改动
        cfg.set([{"id": "r-a1", "name": "默认编辑后的规则", "type": "keyword", "keywords": ["A1"], "enabled": True}], "rules")
        cfg.activate_rule_profile(p_blank["id"])
        check("激活空白配置后生效的雷达与提醒规则清空",
              len(cfg.rules) == 0 and len(cfg.get("presence", "reminder_rules")) == 0)
        check("激活切换不影响 Cookie / UI / LLM / Presence 非规则设置",
              cfg.get("cookies", "auth") == "secret_cookie_val"
              and cfg.get("ui", "alpha") == 0.77
              and cfg.get("llm", "api_key") == "sk-keep-me"
              and cfg.get("presence", "auto_switch_enabled") is True
              and cfg.get("presence", "voice_threshold") == 0.12)

        # 切回原默认配置，确认切换前的改动完好保存
        cfg.activate_rule_profile(active_id)
        check("切回原配置后完整恢复切换前编辑的规则",
              len(cfg.rules) == 1 and cfg.rules[0]["name"] == "默认编辑后的规则", repr(cfg.rules))

        # 4. 重载 Config 验证持久化
        cfg_reloaded = config_mod.Config(cfg_path)
        reloaded_active, reloaded_items = cfg_reloaded.list_rule_profiles()
        check("配置文件列表与激活状态持久化落盘",
              reloaded_active == active_id and [p["name"] for p in reloaded_items] == ["默认", "活动房方案", "挂机模式"],
              repr([p["name"] for p in reloaded_items]))

        # 5. 导出与导入配置文件（含插件规则无损往返）
        cfg.rules.append({
            "id": "r-plugin", "name": "插件测试", "type": "user_search",
            "plugin_id": "user_search", "color": "#ffd700", "enabled": True,
        })
        cfg.save()
        exported = cfg.export_rule_profile(active_id)
        check("导出载荷包含三类规则且 kind=rule_profile",
              exported["kind"] == "rule_profile" and len(exported["rules"]) == 2
              and len(exported["status_rules"]) >= 1)
        imported, bad_cnt = cfg.import_rule_profile(exported)
        check("导入配置文件自动避重名且完整保留内置与插件规则",
              imported["name"] == "默认 (2)" and len(imported["rules"]) == 2 and bad_cnt == 0,
              repr((imported["name"], len(imported["rules"]), bad_cnt)))

        # 6. 删除保护：至少保留 1 套；删除激活配置自动切换到相邻配置
        cfg.delete_rule_profile(imported["id"])
        check("移动排序生效", cfg.move_rule_profile(p_blank["id"], -1) is True)

        # 7. UI 联动：主窗口标题、切换刷新雷达与状态页、删除二次确认
        root = tk.Tk()
        root.withdraw()
        win = None
        try:
            theme.init_scaling(root)
            theme.apply_dark_style(root)
            root.update()
            cache = CacheStore(os.path.join(tmpdir, "cache.db"))
            matcher = Matcher(cfg, cache, api=None)
            osc = PresenceOSC(voice_threshold=0.05)
            engine = PresenceEngine(cfg, osc, matcher=matcher, api=None, sound_fn=lambda: None)
            win = MainWindow(root, cfg, matcher, apply_hooks=[matcher.reload_settings], presence_engine=engine)
            root.update()

            check("初始主窗口标题显示 [默认]", win.top.title() == "VRC 社交助手 · [默认]", repr(win.top.title()))

            # 激活「挂机模式」（空白配置）
            win.profiles_tab.activate_profile(p_blank["id"])
            root.update()
            check("激活配置后主窗口标题实时更新为 [挂机模式]",
                  win.top.title() == "VRC 社交助手 · [挂机模式]", repr(win.top.title()))
            check("激活空白配置后雷达规则列表与提醒规则列表同步清空",
                  len(win.rule_editor.tree.get_children()) == 0
                  and len(win.reminder_tab.reminder_tree.get_children()) == 0)

            # 重命名当前激活配置 -> 标题同步更新
            cfg.rename_rule_profile(p_blank["id"], "深夜挂机")
            win.profiles_tab.refresh(select_id=p_blank["id"])
            win._on_profile_changed(activated=False)
            check("重命名当前激活配置后主窗口标题同步更新",
                  win.top.title() == "VRC 社交助手 · [深夜挂机]", repr(win.top.title()))

            # 删除二次确认：点「否」不删，点「是」删掉并自动切到剩余配置 + 更新标题
            win.profiles_tab.tree.selection_set(p_blank["id"])
            win.profiles_tab._on_select()
            with patch("main_window.messagebox.askyesno", return_value=False) as mock_no:
                win.profiles_tab._on_delete()
            check("删除弹窗点取消时不删除配置文件",
                  mock_no.called and cfg.get_rule_profile(p_blank["id"]) is not None)

            with patch("main_window.messagebox.askyesno", return_value=True) as mock_yes:
                win.profiles_tab._on_delete()
            root.update()
            check("删除当前激活配置并确认后自动切换并更新标题",
                  mock_yes.called and cfg.get_rule_profile(p_blank["id"]) is None
                  and "深夜挂机" not in win.top.title() and "VRC 社交助手 · [" in win.top.title(),
                  repr(win.top.title()))

            # 删到只剩 1 套时禁止继续删除
            _, rem_items = cfg.list_rule_profiles()
            for extra in rem_items[1:]:
                cfg.delete_rule_profile(extra["id"])
            win.profiles_tab.refresh()
            with patch("main_window.messagebox.askyesno", return_value=True) as mock_last:
                win.profiles_tab._on_delete()
            check("仅剩最后一套配置时拒绝删除且不弹确认框",
                  not mock_last.called and len(cfg.list_rule_profiles()[1]) == 1)
        finally:
            if win is not None:
                try:
                    win.top.destroy()
                except Exception:
                    pass
            try:
                for aid in root.tk.call("after", "info"):
                    try:
                        root.after_cancel(aid)
                    except Exception:
                        pass
                root.update()
            except Exception:
                pass
            root.destroy()
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def test_language_rule():
    print("== 语言规则（内置规则 + API 语言表 + 缓存兼容 + UI） ==")
    import languages as lang_mod
    from rules import LANGUAGE
    from matcher import slim_profile

    # 1. 内置语言表完整性（含全部 68 种官方语言）
    defaults = lang_mod.DEFAULT_SPOKEN_LANGUAGES
    check("内置语言表包含 68 种 VRChat 官方语言", len(defaults) == 68, str(len(defaults)))
    expected_samples = {
        "afr": "Afrikaans",
        "ara": "العربية",
        "ase": "American Sign Language",
        "cmn": "官话",
        "eng": "English",
        "jpn": "日本語",
        "jsl": "日本手話",
        "kor": "한국어",
        "tok": "toki pona",
        "tws": "潮州話",
        "wuu": "吳語",
        "yue": "廣東話",
        "zho": "中文",
        "zxx": "No linguistic content",
    }
    check("关键语言代码与官方展示名一致",
          all(defaults.get(k) == v for k, v in expected_samples.items()))

    # 2. 解析 /config 响应 & 动态刷新语言表（离线 mock API）
    parsed = lang_mod.extract_spoken_languages_from_config({
        "constants": {
            "LANGUAGE": {
                "SPOKEN_LANGUAGE_OPTIONS": {
                    "eng": "English",
                    "jpn": "日本語",
                    "xtest": "TestLang",
                }
            }
        }
    })
    check("从 /config 解析 SPOKEN_LANGUAGE_OPTIONS",
          parsed == {"eng": "English", "jpn": "日本語", "xtest": "TestLang"}, repr(parsed))

    class _MockConfigAPI:
        def get_config(self):
            return {
                "constants": {
                    "LANGUAGE": {
                        "SPOKEN_LANGUAGE_OPTIONS": dict(defaults, xmock="Mockish")
                    }
                }
            }

    saved_runtime = lang_mod.get_spoken_languages()
    saved_synced = lang_mod.is_synced_from_api()
    try:
        opts, ok, err = lang_mod.fetch_spoken_languages(api=_MockConfigAPI())
        check("fetch_spoken_languages 合并 API 新语言并标记已同步",
              ok and err == "" and opts.get("xmock") == "Mockish" and lang_mod.is_synced_from_api())

        class _FailAPI:
            def get_config(self):
                raise RuntimeError("boom")

        opts2, ok2, err2 = lang_mod.fetch_spoken_languages(api=_FailAPI())
        check("API 失败时优雅回退已有语言表",
              (not ok2) and "boom" in err2 and opts2.get("jpn") == "日本語")
    finally:
        with lang_mod._LOCK:
            lang_mod._RUNTIME_LANGUAGES.clear()
            lang_mod._RUNTIME_LANGUAGES.update(saved_runtime)
            lang_mod._SYNCED_FROM_API = saved_synced

    # 3. 归一化与玩家资料语言提取（同时兼容 /profile languages 与 /users tags）
    check("归一化 language_ 前缀/大小写/展示名",
          lang_mod.normalize_language_code("language_JPN") == "jpn"
          and lang_mod.normalize_language_code("官话") == "cmn"
          and lang_mod.normalize_language_code("No linguistic content") == "zxx")

    p_profile = slim_profile({
        "displayName": "Polyglot",
        "bio": "hi",
        "languages": ["language_eng", "jpn", "ENG"],
        "tags": ["system_trust_veteran", "language_cmn", "language_jpn"],
    })
    check("slim_profile 合并去重 languages 与 language_* tags",
          p_profile.get("languages") == ["eng", "jpn", "cmn"], repr(p_profile.get("languages")))

    # 4. 规则解析、匹配、标签显示、导入导出
    r_any = Rule.from_dict({
        "id": "lang-any", "name": "中日玩家", "type": LANGUAGE,
        "languages": ["language_jpn", "cmn", "JPN"], "mode": "any", "display": "hits",
    })
    check("语言规则解析自动归一化去重", r_any.languages == ["jpn", "cmn"], repr(r_any.languages))
    check("语言规则 to_dict 往返无损", Rule.from_dict(r_any.to_dict()).languages == ["jpn", "cmn"])
    hits_any = rules_mod.match_local(r_any, p_profile)
    check("语言规则 any 模式命中返回展示名", hits_any == ["日本語", "官话"], repr(hits_any))
    check("语言规则 hits 显示模式标签",
          rules_mod.chip_label(r_any, hits=rules_mod.display_hits(r_any, p_profile)) == "日本語、官话")
    r_name_hits = Rule.from_dict(dict(r_any.to_dict(), display="name_hits"))
    check("语言规则 name_hits 显示模式标签",
          rules_mod.chip_label(r_name_hits, hits=hits_any) == "中日玩家：日本語、官话")

    r_all_ok = Rule.from_dict({
        "id": "lang-all-1", "name": "双语", "type": LANGUAGE,
        "languages": ["eng", "jpn"], "mode": "all",
    })
    r_all_miss = Rule.from_dict({
        "id": "lang-all-2", "name": "三语", "type": LANGUAGE,
        "languages": ["eng", "jpn", "kor"], "mode": "all",
    })
    check("语言规则 all 模式全部拥有才命中",
          rules_mod.match_language(r_all_ok, p_profile) == ["English", "日本語"]
          and rules_mod.match_language(r_all_miss, p_profile) == [])

    # 哈希与签名
    h1 = rules_mod.rule_hash(r_any)
    h2 = rules_mod.rule_hash(Rule.from_dict(dict(r_any.to_dict(), mode="all")))
    check("语言规则哈希区分 mode", h1 != h2)
    s1 = rule_signature(r_any)
    s2 = rule_signature(Rule.from_dict(dict(r_any.to_dict(), languages=["jpn"])))
    check("语言规则签名区分 languages", s1 != s2)

    loaded, skipped = load_rules_payload([
        {"name": "合法语言", "type": "language", "languages": ["jpn", "zxx"]},
        {"name": "空语言", "type": "language", "languages": []},
    ])
    check("导入导出支持语言规则并跳过空语言规则",
          len(loaded) == 1 and loaded[0].languages == ["jpn", "zxx"] and skipped == 1,
          "%d/%d" % (len(loaded), skipped))

    # 5. 流水线匹配 + 旧缓存缺少 languages 字段时自动按需刷新一次
    tmpdir = tempfile.mkdtemp()
    try:
        cfg = config_mod.Config(os.path.join(tmpdir, "c.json"))
        cfg.set([
            {"id": "l1", "name": "会日语", "type": "language", "languages": ["jpn"],
             "mode": "any", "display": "hits", "color": "#4de5ff", "enabled": True},
            {"id": "l2", "name": "英日双语", "type": "language", "languages": ["eng", "jpn"],
             "mode": "all", "display": "name", "enabled": True},
        ], "rules")
        cache = CacheStore(os.path.join(tmpdir, "c.db"))
        # 预置一条未过期但缺少 languages 字段的旧版缓存记录
        cache.put_profile("usr_legacy", {"displayName": "LegacyUser", "bio": "old cache", "bioLinks": []})

        fetch_calls = []

        class _LangAPI:
            configured = True

            def get_me(self):
                return {"id": "usr_me"}

            def get_mutual_friends(self, uid):
                return []

            def get_profile(self, uid):
                fetch_calls.append(uid)
                if uid == "usr_legacy":
                    return {"id": uid, "displayName": "LegacyUser", "bio": "old cache",
                            "bioLinks": [], "languages": ["jpn", "eng"]}
                if uid == "usr_nolang":
                    return {"id": uid, "displayName": "NoLangUser", "bio": "", "bioLinks": [], "languages": []}
                return {"id": uid, "displayName": "Other", "bio": "", "bioLinks": [], "languages": ["zho"]}

        m = Matcher(cfg, cache, api=_LangAPI())
        m.handle_log_event({"kind": "world", "location": "wrld_1:1~region(jp)", "world_id": "wrld_1", "time": "t1"})
        m.handle_log_event({"kind": "join", "name": "LegacyUser", "user_id": "usr_legacy", "time": "t1"})
        m.handle_log_event({"kind": "join", "name": "NoLangUser", "user_id": "usr_nolang", "time": "t1"})
        m.run_scan()

        check("启用语言规则时旧缓存缺少 languages 会自动刷新一次",
              "usr_legacy" in fetch_calls, repr(fetch_calls))
        with m._lock:
            legacy_match = m._matches.get("usr_legacy")
            nolang_match = m._matches.get("usr_nolang")
        hit_ids = {r["id"] for r in (legacy_match or {}).get("rules", [])}
        check("流水线语言规则 any 与 all 同时命中",
              hit_ids == {"l1", "l2"} and nolang_match is None, repr(hit_ids))
        l1_hit = next((r for r in (legacy_match or {}).get("rules", []) if r["id"] == "l1"), None)
        check("流水线语言规则透传命中词标签与颜色",
              l1_hit and l1_hit.get("label") == "日本語" and l1_hit.get("color") == "#4de5ff", repr(l1_hit))

        # 再次扫描：legacy 与 nolang 均已带 languages 缓存，不应再次请求 API
        fetch_calls.clear()
        m.run_scan()
        check("刷新后 languages（含空列表）已落库，重扫不重复请求 API",
              fetch_calls == [], repr(fetch_calls))

        # 6. UI 编辑器 & 详情弹窗验证
        import tkinter as tk
        import theme
        from main_window import RuleEditor, rule_summary, TYPE_LABEL
        from overlay import Overlay

        check("TYPE_LABEL 包含语言规则", TYPE_LABEL.get(LANGUAGE) == "语言")
        check("rule_summary 正确汇总语言规则",
              "日本語" in rule_summary({"type": "language", "languages": ["jpn", "cmn"], "mode": "any"})
              and rule_summary({"type": "language", "languages": []}) == "未选语言")

        root = tk.Tk()
        root.withdraw()
        try:
            theme.apply_dark_style(root)
            editor = RuleEditor(root, cfg, get_api=lambda: None, matcher=m)
            editor._add(LANGUAGE)
            root.update()
            added = cfg.rules[-1]
            check("RuleEditor 可新增语言规则并渲染表单",
                  added.get("type") == LANGUAGE and editor.selected_id == added.get("id"))

            ov = Overlay(root, cfg, m, open_main=lambda *_: None, on_quit=lambda: None)
            detail_win = ov._show_detail(legacy_match)
            root.update()
            time.sleep(0.05)
            root.update()

            def _collect_texts(widget):
                out = []
                try:
                    t = widget.cget("text")
                    if t:
                        out.append(str(t))
                except Exception:
                    pass
                for ch in widget.winfo_children():
                    out.extend(_collect_texts(ch))
                return out

            texts = _collect_texts(detail_win)
            check("详情弹窗展示玩家个人资料语言",
                  any("语言：" in t and "日本語" in t and "English" in t for t in texts), repr(texts))
            detail_win.destroy()
            ov.destroy()
            editor.destroy()
        finally:
            try:
                for aid in root.tk.call("after", "info"):
                    try:
                        root.after_cancel(aid)
                    except Exception:
                        pass
                root.update()
            except Exception:
                pass
            try:
                root.destroy()
            except Exception:
                pass
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def test_i18n():
    print("== 多语言国际化（en / zh / ja / ko + 首次规则初始化 + 实时切换 + 钩子校验） ==")
    import importlib.util
    import tkinter as tk
    from unittest.mock import patch
    import i18n
    import theme
    from main_window import MainWindow
    from overlay import Overlay
    from presence_osc import PresenceOSC
    from presence_engine import PresenceEngine

    # 1. 语言顺序与回退逻辑
    check("语言顺序固定为 en -> zh -> ja -> ko",
          i18n.LANGUAGE_CODES == ("en", "zh", "ja", "ko"), repr(i18n.LANGUAGE_CODES))
    check("语言展示名顺序正确",
          [name for _, name in i18n.SUPPORTED_LANGUAGES] == ["English", "中文", "日本語", "한국어"])
    check("locale 映射到受支持语言",
          i18n.map_locale_to_language("zh_CN") == "zh"
          and i18n.map_locale_to_language("ja-JP") == "ja"
          and i18n.map_locale_to_language("ko_KR") == "ko"
          and i18n.map_locale_to_language("en_US") == "en")
    check("不支持的系统语言回退为英语",
          i18n.map_locale_to_language("fr_FR") == "en"
          and i18n.map_locale_to_language("de_DE") == "en"
          and i18n.map_locale_to_language("") == "en")

    with patch("i18n.detect_system_language", return_value="ja"):
        check("未手动指定语言时自动跟随系统语言", i18n.resolve_startup_language("") == "ja")
        check("已手动指定语言时优先使用用户语言", i18n.resolve_startup_language("ko") == "ko")

    # 2. 运行翻译校验脚本（pre-commit 钩子核心逻辑）
    checker_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "scripts", "check_i18n.py")
    spec = importlib.util.spec_from_file_location("check_i18n_mod", checker_path)
    chk_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(chk_mod)
    errs = chk_mod.check_i18n()
    check("scripts/check_i18n.py 四语完整性与占位符校验全部通过", errs == [], repr(errs))

    # 2b. 模拟漏翻一个 key，校验脚本必须拒绝并指出缺失的语言
    bad_dir = tempfile.mkdtemp()
    try:
        bad_locales = os.path.join(bad_dir, "locales")
        os.makedirs(bad_locales, exist_ok=True)
        for lc in ("en", "zh", "ja", "ko"):
            with open(os.path.join(bad_locales, "%s.json" % lc), "w", encoding="utf-8") as f:
                data = {"hello": "hi {name}", "only_three": "ok"} if lc != "ko" else {"hello": "hi {name}"}
                import json as _json
                _json.dump(data, f, ensure_ascii=False)
        bad_errs = chk_mod.check_i18n(bad_dir)
        check("scripts/check_i18n.py 在漏掉某个语言文本时报错并拒绝",
              bool(bad_errs) and any("ko.json" in e and "only_three" in e for e in bad_errs),
              repr(bad_errs))
    finally:
        shutil.rmtree(bad_dir, ignore_errors=True)

    # 3. 首次启动按启动语言初始化内置规则，之后切换语言不改写已有规则
    tmpdir = tempfile.mkdtemp()
    prev_lang = i18n.get_language()
    try:
        for lang, expected_profile, expected_twitter, expected_fallback in (
            ("en", "Default", "Has X (Twitter) Link", "Fallback (Idle)"),
            ("zh", "默认", "有X(推特)链接", "兜底（闲着）"),
            ("ja", "デフォルト", "X(Twitter)リンクあり", "既定（ひま）"),
            ("ko", "기본", "X(트위터) 링크 있음", "기본 (한가함)"),
        ):
            cfg_p = os.path.join(tmpdir, "first_%s" % lang, "config.json")
            with patch("i18n.detect_system_language", return_value=lang):
                c = config_mod.Config(cfg_p)
            check("首次启动(%s)自动应用对应语言与默认配置名" % lang,
                  i18n.get_language() == lang
                  and c.get_active_rule_profile()["name"] == expected_profile,
                  repr((i18n.get_language(), c.get_active_rule_profile()["name"])))
            check("首次启动(%s)内置雷达与状态规则按启动语言初始化" % lang,
                  c.rules[0]["name"] == i18n.t("default_rules.radar.jp_learner", lang=lang)
                  and any(r.get("id") == "example-regex" and r.get("name") == expected_twitter for r in c.rules)
                  and c.get("presence", "status_rules")[-1]["name"] == expected_fallback)

        # 测试切换语言后：持久化 ui.language，但绝不改写已保存的规则文本；重启后按保存语言启动
        cfg_switch_path = os.path.join(tmpdir, "switch_case", "config.json")
        # 在隔离的用户插件目录放置一个带 *_i18n 字段的外部插件，确保测试不依赖本地 plugins_dev
        mock_plug_dir = os.path.join(tmpdir, "switch_case", "plugins", "mock_i18n_plug")
        os.makedirs(mock_plug_dir, exist_ok=True)
        import json as _json
        with open(os.path.join(mock_plug_dir, "plugin.json"), "w", encoding="utf-8") as _pf:
            _json.dump({
                "id": "mock_i18n_plug",
                "name": "示例插件",
                "name_i18n": {"en": "Sample Plugin", "zh": "示例插件", "ja": "サンプルプラグイン", "ko": "샘플 플러그인"},
                "version": "1.0.0",
                "enabled": True,
                "rule_types": [{
                    "type": "mock_i18n_rule",
                    "name": "示例插件",
                    "name_i18n": {"en": "Sample Plugin", "zh": "示例插件", "ja": "サンプルプラグイン", "ko": "샘플 플러그인"},
                    "default_name": "默认标签",
                    "default_name_i18n": {"en": "Default Tag", "zh": "默认标签", "ja": "既定タグ", "ko": "기본 태그"},
                    "fields": [{
                        "key": "domain",
                        "label": "域名",
                        "label_i18n": {"en": "Domain", "zh": "域名", "ja": "ドメイン", "ko": "도메인"},
                        "default": "example.com",
                    }],
                }],
            }, _pf, ensure_ascii=False, indent=2)
        with open(os.path.join(mock_plug_dir, "plugin.py"), "w", encoding="utf-8") as _pf:
            _pf.write("class Plugin:\n    def match_rule(self, ctx, u, r=None):\n        return None\n")
        with patch("i18n.detect_system_language", return_value="en"):
            cfg_sw = config_mod.Config(cfg_switch_path)
        orig_radar_names = [r["name"] for r in cfg_sw.rules]
        orig_status_names = [r["name"] for r in cfg_sw.get("presence", "status_rules")]
        orig_rem_names = [r["name"] for r in cfg_sw.get("presence", "reminder_rules")]

        root = tk.Tk()
        root.withdraw()
        ov = None
        win = None
        try:
            theme.init_scaling(root)
            theme.apply_dark_style(root)
            cache = CacheStore(cfg_sw.cache_path)
            matcher = Matcher(cfg_sw, cache, api=None)
            osc = PresenceOSC(voice_threshold=0.05)
            eng = PresenceEngine(cfg_sw, osc, matcher=matcher, api=None, vrc_running_fn=lambda: False)
            ov = Overlay(root, cfg_sw, matcher, open_main=lambda tab=None: None, on_quit=lambda: None, presence_engine=eng)
            win = MainWindow(root, cfg_sw, matcher, apply_hooks=[], overlay=ov, presence_engine=eng)
            root.update()

            check("主窗口右上角包含地球图标与四语下拉框",
                  win.lang_bar is not None
                  and win.lang_combo is not None
                  and list(win.lang_combo.cget("values")) == ["English", "中文", "日本語", "한국어"]
                  and win.lang_var.get() == "English")
            en_tabs = [win.notebook.tab(tb, "text").strip() for tb in win.notebook.tabs()]
            check("英语界面顶层标签正确", en_tabs == ["Radar", "Status", "Reminders", "Profiles", "General"], repr(en_tabs))

            # 验证外部插件按钮在英语界面已本地化
            en_add_btns = [w.cget("text") for w, _ in win.rule_editor.add_bar._items]
            check("英语界面外部插件新增按钮已本地化",
                  "+ Sample Plugin" in en_add_btns and "+ 示例插件" not in en_add_btns,
                  repr(en_add_btns))

            # 先切换到中文并模拟扫描结果、共同好友命中理由、PresenceEngine API 错误与切换记录
            win.set_language("zh")
            root.update()
            matcher._players = {"usr_demo1": {"name": "DemoPlayer", "user_id": "usr_demo1"}}
            matcher._matches = {
                "usr_demo1": {
                    "user_id": "usr_demo1",
                    "name": "DemoPlayer",
                    "profile": {"displayName": "DemoPlayer", "bio": "hi"},
                    "rules": [
                        {
                            "id": "example-mutual",
                            "name": "共同好友≥5",
                            "type": rules_mod.MUTUAL,
                            "reason": i18n.t("matcher.mutual_reason", count=8),
                            "reason_spec": i18n.spec("matcher.mutual_reason", count=8),
                            "color": "#ffe14d",
                            "action": {"type": "detail"},
                        },
                        {
                            "id": "plugin:user_search",
                            "name": "语音翻译",
                            "type": "plugin",
                            "reason": "邀请码: abc123",
                            "reason_i18n": {
                                "en": "Invite code: abc123",
                                "zh": "邀请码: abc123",
                                "ja": "招待コード: abc123",
                                "ko": "초대 코드: abc123",
                            },
                            "color": "#ffd700",
                            "action": {"type": "detail"},
                        },
                    ],
                }
            }
            matcher._status_i18n(
                "matcher.scan_done",
                total=19,
                excluded=i18n.spec("matcher.excluded_part", count=1),
                matched=3,
            )
            matcher._emit_matches()
            eng.pause_for(1800)
            with eng._lock:
                eng.cookie_valid = False
                eng._set_api_error_locked(code="no_cookie", spec=i18n.spec("presence.engine.err_no_cookie"))
            ov._poll()
            ov._do_full_refresh()
            root.update()
            zh_sub = ov.sub_label.cget("text")
            check("中文界面悬浮窗显示中文扫描结果", "扫描完成" in zh_sub, repr(zh_sub))

            # 实时切换到英语：扫描结果、命中理由、插件按钮、状态错误与历史记录必须即时本地化，
            # 同时绝不改写已有规则名
            win.set_language("en")
            root.update()
            en_sub = ov.sub_label.cget("text")
            check("切换为英语后悬浮窗扫描结果即时本地化（不再残留中文）",
                  "Scan complete" in en_sub and "扫描完成" not in en_sub,
                  repr(en_sub))
            en_roster = matcher.get_roster()
            en_reasons = [r["reason"] for e in en_roster for r in e.get("rules", [])]
            check("切换为英语后共同好友与插件命中理由即时本地化",
                  "8 mutual friend(s)" in en_reasons and "Invite code: abc123" in en_reasons,
                  repr(en_reasons))
            en_hist = eng.get_history()
            en_state = eng.get_state()
            check("切换为英语后状态切换历史与 API 错误即时本地化",
                  bool(en_hist) and "Paused auto-switch" in en_hist[0]["reason"]
                  and en_state["api_error"] == "Cookie not configured"
                  and en_state["api_error_code"] == "no_cookie",
                  repr((en_hist[:1], en_state["api_error"], en_state["api_error_code"])))
            check("英语下 chip_label 名称+命中词使用英文冒号分隔",
                  rules_mod.chip_label(
                      rules_mod.Rule.from_dict({"name": "Tag", "type": "keyword", "display": "name_hits"}),
                      hits=["cat", "dog"],
                  ) == "Tag: cat, dog")
            # 检查不存在的配置报错也随当前语言变化
            try:
                cfg_sw.activate_rule_profile("missing-id")
                en_cfg_err = ""
            except KeyError as exc:
                en_cfg_err = str(exc)
            check("英语下配置文件报错信息已本地化", "Profile not found" in en_cfg_err, repr(en_cfg_err))

            # 实时切换到日语
            win.set_language("ja")
            root.update()
            ja_tabs = [win.notebook.tab(tb, "text").strip() for tb in win.notebook.tabs()]
            check("切换为日语后主界面顶层标签即时更新",
                  ja_tabs == ["レーダー", "ステータス切替", "リマインダー", "プロファイル", "一般設定"], repr(ja_tabs))
            check("切换为日语后窗口标题与悬浮窗即时更新",
                  "VRC ソーシャルアシスタント" in win.top.title()
                  and "一致" in ov.title_label.cget("text")
                  and "スキャン完了" in ov.sub_label.cget("text"))
            ja_add_btns = [w.cget("text") for w, _ in win.rule_editor.add_bar._items]
            check("日语界面外部插件新增按钮已本地化", "+ サンプルプラグイン" in ja_add_btns, repr(ja_add_btns))
            check("切换语言后 ui.language 已持久化为 ja", cfg_sw.get("ui", "language") == "ja")
            check("切换语言不改写已有内置规则文本",
                  [r["name"] for r in cfg_sw.rules] == orig_radar_names
                  and [r["name"] for r in cfg_sw.get("presence", "status_rules")] == orig_status_names
                  and [r["name"] for r in cfg_sw.get("presence", "reminder_rules")] == orig_rem_names)

            # 实时切换到韩语
            win.set_language("ko")
            root.update()
            ko_tabs = [win.notebook.tab(tb, "text").strip() for tb in win.notebook.tabs()]
            check("切换为韩语后主界面顶层标签即时更新",
                  ko_tabs == ["레이더", "상태 전환", "알림", "프로필", "일반 설정"], repr(ko_tabs))
            check("切换为韩语后悬浮窗扫描结果即时本地化",
                  "스캔 완료" in ov.sub_label.cget("text"), repr(ov.sub_label.cget("text")))
            # 验证中/日/韩按钮文案不含重复图标前缀
            check("多语按钮文案不包含重复 emoji",
                  not i18n.t("plugins.reload", lang="zh").startswith("🔄")
                  and not i18n.t("settings.general.open_data_dir", lang="ja").startswith("📂")
                  and not i18n.t("plugins.open_user", lang="ko").startswith("📂"))

            # 模拟重启：系统是英语，但用户曾手动选过韩语 -> 应启动为韩语且仍保留原规则
            with patch("i18n.detect_system_language", return_value="en"):
                cfg_reloaded = config_mod.Config(cfg_switch_path)
            check("重启后优先使用用户手动指定的语言",
                  i18n.get_language() == "ko"
                  and [r["name"] for r in cfg_reloaded.rules] == orig_radar_names)
        finally:
            if ov is not None:
                ov.destroy()
            if win is not None:
                try:
                    win.top.destroy()
                except Exception:
                    pass
            try:
                for aid in root.tk.call("after", "info"):
                    try:
                        root.after_cancel(aid)
                    except Exception:
                        pass
                root.update()
            except Exception:
                pass
            root.destroy()
    finally:
        i18n.set_language(prev_lang)
        shutil.rmtree(tmpdir, ignore_errors=True)


def test_db_lock_handling():
    print("== 缓存数据库锁定检测、防卡死与恢复提示 ==")
    import sqlite3
    import time as _time
    import tkinter as tk
    import theme
    from main_window import MainWindow, DatabaseLockedDialog

    tmpdir = tempfile.mkdtemp()
    holder = None
    store = None
    store_startup = None
    try:
        db_path = os.path.join(tmpdir, "locked.db")
        store = CacheStore(db_path, timeout=0.1, lock_cooldown=2.0)
        store.put_profile("usr_init", {"displayName": "Init"})
        check("初始正常写入并读取", store.get_profile("usr_init")[0] == {"displayName": "Init"})

        # 外部程序独占锁定数据库（模拟 SQLite 浏览器/编辑器锁库）
        holder = sqlite3.connect(db_path, isolation_level=None, timeout=0.1)
        holder.execute("BEGIN EXCLUSIVE")

        # 1. 启动时数据库已被锁定：不崩溃，自动切换内存兜底并标记 locked
        store_startup = CacheStore(db_path, timeout=0.1, lock_cooldown=2.0)
        check("启动时遇锁库不崩溃且标记 is_locked", store_startup.is_locked is True)
        store_startup.put_profile("usr_mem", {"displayName": "MemUser"})
        check("启动锁库兜底模式下读写仍可用", store_startup.get_profile("usr_mem")[0] == {"displayName": "MemUser"})
        ok_s, _ = store_startup.retry_connection()
        check("未解锁时 retry_connection 返回 False", ok_s is False)

        # 2. 运行中遇锁库：短超时 + 冷却期内后续调用 0ms 跳过，绝不拖死 UI
        events = []
        store.add_lock_listener(lambda ev: events.append(ev))
        t0 = _time.monotonic()
        w_ok = store.put_profile("usr_new", {"displayName": "New"})
        check("锁库时写入返回 False 不抛异常", w_ok is False)
        check("锁库时标记 is_locked 并通知监听器", store.is_locked is True and any(e.get("locked") for e in events))

        # 冷却期内批量读写（模拟 8 个扫描线程 + UI 每秒轮询 get_encounters）应立即返回
        t1 = _time.monotonic()
        for i in range(10):
            store.put_profile("usr_%d" % i, {"displayName": "P%d" % i})
            store.record_encounter("usr_%d" % i, "visit_1", True)
            store.get_encounters(["usr_%d" % i])
        cooldown_elapsed = _time.monotonic() - t1
        check("冷却期内批量读写不阻塞 (<0.3s)", cooldown_elapsed < 0.3, "%.3fs" % cooldown_elapsed)
        check("锁库时 clear_llm 返回 False", store.clear_llm() is False)
        check("锁库时 clear_profiles 返回 False", store.clear_profiles() is False)

        # 3. 临时模式：读写全部走内存，不触碰磁盘
        store.set_temporary_mode(True)
        check("切换临时模式标记生效", store.is_temporary_mode is True)
        store.put_profile("usr_temp", {"displayName": "TempUser"})
        check("临时模式下内存缓存可正常读写", store.get_profile("usr_temp")[0] == {"displayName": "TempUser"})
        check("锁未释放时重试仍失败", store.retry_connection()[0] is False)

        # 4. UI 弹窗与顶部横幅交互
        root = tk.Tk()
        root.withdraw()
        theme.init_scaling(root)
        theme.apply_dark_style(root)
        win = None
        try:
            cfg = config_mod.Config(os.path.join(tmpdir, "ui_lock.json"))
            # 使用独立锁库实例驱动 MainWindow，验证弹窗 -> 临时模式横幅 -> 解锁后重试恢复
            store_ui = CacheStore(db_path, timeout=0.1, lock_cooldown=2.0)
            m = Matcher(cfg, store_ui, api=None)
            win = MainWindow(root, cfg, m, apply_hooks=[])
            root.update()
            win._check_initial_db_lock()
            root.update()
            check("检测到锁库后弹出 DatabaseLockedDialog",
                  isinstance(win._db_lock_dialog, DatabaseLockedDialog) and win._db_lock_dialog.winfo_exists())

            # 未解锁时在弹窗点击重试：弹窗保持打开并展示提示文案
            win._db_lock_dialog._do_retry()
            root.update()
            check("未解锁点击重试后弹窗保持打开并提示仍被占用",
                  win._db_lock_dialog is not None
                  and win._db_lock_dialog.winfo_exists()
                  and bool(win._db_lock_dialog.feedback_lbl.cget("text")))

            # 点击「暂不写入缓存，继续运行」：关闭弹窗、进入临时模式、主窗口顶部显示警告横幅
            win._db_lock_dialog._do_temp_mode()
            root.update()
            check("选择临时模式后关闭弹窗并进入 temporary_mode", store_ui.is_temporary_mode is True)
            check("主窗口顶部显示临时模式警告横幅", win._db_lock_banner.winfo_ismapped())

            # 释放外部独占锁后，在横幅点击「重试连接」：恢复磁盘模式并隐藏横幅
            holder.execute("ROLLBACK")
            holder.close()
            holder = None

            win._on_banner_retry()
            root.update()
            check("解锁后点击横幅重试恢复磁盘连接", store_ui.is_locked is False and store_ui.is_temporary_mode is False)
            check("恢复连接后顶部警告横幅自动隐藏", not win._db_lock_banner.winfo_ismapped())
            check("恢复后磁盘写入正常生效", store_ui.put_profile("usr_after", {"displayName": "After"}) is True
                  and store_ui.get_profile("usr_after")[0] == {"displayName": "After"})
            store_ui.close()
        finally:
            if win is not None:
                try:
                    win.top.destroy()
                except Exception:
                    pass
            try:
                for aid in root.tk.call("after", "info"):
                    try:
                        root.after_cancel(aid)
                    except Exception:
                        pass
                root.update()
            except Exception:
                pass
            root.destroy()

        # 5. 验证 store 与 store_startup 均可在解锁后恢复磁盘连接
        ok1, _ = store.retry_connection()
        ok2, _ = store_startup.retry_connection()
        check("解锁后原 CacheStore 恢复正常磁盘读写",
              ok1 and not store.is_locked and not store.is_temporary_mode
              and store.get_profile("usr_after")[0] == {"displayName": "After"})
        check("解锁后启动遇锁的 CacheStore 成功初始化表并恢复",
              ok2 and not store_startup.is_locked
              and store_startup.get_profile("usr_init")[0] == {"displayName": "Init"})
    finally:
        if holder is not None:
            try:
                holder.execute("ROLLBACK")
                holder.close()
            except Exception:
                pass
        for s in (store, store_startup):
            if s is not None:
                try:
                    s.close()
                except Exception:
                    pass
        shutil.rmtree(tmpdir, ignore_errors=True)


def test_multilang_ui_layout():
    print("== 多语言界面布局防挤压与截断校验（en / zh / ja / ko） ==")
    import tkinter as tk
    import theme
    import i18n
    import config as config_mod
    from cache_store import CacheStore
    from matcher import Matcher
    from presence_osc import PresenceOSC
    from presence_engine import PresenceEngine
    from main_window import MainWindow

    tmpdir = tempfile.mkdtemp(prefix="vrc_layout_test_")
    root = tk.Tk()
    try:
        theme.init_scaling(root)
        theme.apply_dark_style(root)
        root.withdraw()

        cfg = config_mod.Config(os.path.join(tmpdir, "cfg.json"))
        cfg.set([
            {
                "id": "s_spec",
                "name": "Specific Users",
                "enabled": True,
                "conditions": [{
                    "type": "specific_users_in_room",
                    "mode": "any",
                    "users": [
                        {"user_id": "usr_1", "name": "LongDisplayNameOne"},
                        {"user_id": "usr_2", "name": "LongDisplayNameTwo"},
                        {"user_id": "usr_3", "name": "ThirdUser"},
                    ],
                }],
                "status": "busy",
                "status_text": "Busy right now",
                "overlay_text": "Busy",
                "hold_seconds": 30,
                "is_fallback": False,
            },
            {
                "id": "s_fb",
                "name": "Default",
                "enabled": True,
                "conditions": [],
                "status": "join me",
                "status_text": "",
                "overlay_text": "Join Me",
                "hold_seconds": 0,
                "is_fallback": True,
            },
        ], "presence", "status_rules")

        cache = CacheStore(os.path.join(tmpdir, "cache.db"))
        matcher = Matcher(cfg, cache, api=None)
        osc = PresenceOSC(voice_threshold=0.05)
        engine = PresenceEngine(cfg, osc, matcher=matcher, api=None, vrc_running_fn=lambda: False)
        win = MainWindow(root, cfg, matcher, apply_hooks=[], presence_engine=engine)
        win.top.geometry("%dx%d+30000+30000" % (int(820 * theme.SCALE), int(640 * theme.SCALE)))

        def _collect_buttons(container):
            out = []
            for ch in container.winfo_children():
                if ch.winfo_class() == "TButton":
                    out.append(ch)
                out.extend(_collect_buttons(ch))
            return out

        for lang in ("en", "zh", "ja", "ko"):
            win.set_language(lang)
            win.top.geometry("%dx%d+30000+30000" % (int(820 * theme.SCALE), int(640 * theme.SCALE)))
            root.update()

            # 1. 雷达设置页：底部 4 个按钮不挤压且均完整可见
            win.select_tab("radar")
            win.radar_notebook.select(3)
            root.update()
            r_btns = _collect_buttons(win.radar_settings_tab)
            squeezed_r = [
                b.cget("text") for b in r_btns
                if (not b.winfo_ismapped()) or b.winfo_width() < b.winfo_reqwidth() - 2
            ]
            check("[%s] 雷达设置页所有按钮完整可见且未被挤压" % lang,
                  len(r_btns) >= 4 and not squeezed_r, repr(squeezed_r))

            # 2. 插件页：按钮无重复图标且未被挤压
            win.radar_notebook.select(2)
            root.update()
            p_btns = _collect_buttons(win.plugins_tab)
            dup_icons = [
                b.cget("text") for b in p_btns
                if "📂 📂" in b.cget("text") or "🔄 🔄" in b.cget("text")
            ]
            squeezed_p = [
                b.cget("text") for b in p_btns
                if (not b.winfo_ismapped()) or b.winfo_width() < b.winfo_reqwidth() - 2
            ]
            check("[%s] 插件页按钮无重复图标且未被挤压" % lang,
                  not dup_icons and not squeezed_p, repr((dup_icons, squeezed_p)))

            # 3. 房间状态表：所有列头宽度足以容纳本地化标题
            win.radar_notebook.select(1)
            root.update()
            clipped_hdrs = []
            for col in win.status_tab.tree.cget("columns"):
                htxt = win.status_tab.tree.heading(col, "text")
                col_w = int(win.status_tab.tree.column(col, "width"))
                if theme.measure_text(htxt, win.status_tab.tree, size=9) + theme.px(8) > col_w:
                    clipped_hdrs.append((col, htxt, col_w))
            check("[%s] 房间状态表列头完整显示不被截断" % lang, not clipped_hdrs, repr(clipped_hdrs))

            # 4. 状态切换页：指定玩家条件中的「搜索添加」与「清空」按钮不被长名单挤出
            win.select_tab("presence")
            win.presence_tab.sub_notebook.select(0)
            win.presence_tab.status_tree.selection_set("s_spec")
            win.presence_tab._on_select_status_rule()
            root.update()
            cond_btns = _collect_buttons(win.presence_tab._status_cond_editor.inner)
            squeezed_c = [
                b.cget("text") for b in cond_btns
                if (not b.winfo_ismapped()) or b.winfo_width() < b.winfo_reqwidth() - 2
            ]
            check("[%s] 指定玩家条件按钮在长名单下仍完整可见" % lang,
                  len(cond_btns) >= 3 and not squeezed_c, repr(squeezed_c))

            # 5. 通用设置页底部版本号可见且不被挤压
            import version as version_mod
            win.select_tab("general")
            root.update_idletasks()
            root.update()
            ver_lbl = win.general_settings_tab.version_label
            ver_txt = ver_lbl.cget("text")
            check("[%s] 通用设置底部显示当前版本号且完整可见" % lang,
                  version_mod.__version__ in ver_txt
                  and bool(ver_lbl.winfo_ismapped())
                  and ver_lbl.winfo_width() >= ver_lbl.winfo_reqwidth() - 2,
                  repr((ver_txt, ver_lbl.winfo_ismapped(), ver_lbl.winfo_width(), ver_lbl.winfo_reqwidth())))

        win.top.destroy()
        cache.close()
    finally:
        try:
            for aid in root.tk.call("after", "info"):
                try:
                    root.after_cancel(aid)
                except Exception:
                    pass
            root.update()
        except Exception:
            pass
        root.destroy()
        shutil.rmtree(tmpdir, ignore_errors=True)


def test_version_and_release_tools():
    print("== 版本号与发布 CI 工具校验 ==")
    import importlib.util
    import version as version_mod

    tools_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "scripts", "release_tools.py")
    spec = importlib.util.spec_from_file_location("release_tools", tools_path)
    rt = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rt)

    ver = rt.read_version()
    check("version.py 与运行时 __version__ 一致且为合法 SemVer",
          ver == version_mod.__version__ and rt.parse_version(ver)[3] == 1, repr(ver))

    check("SemVer 排序正确（正式版高于预发布，数字位按数值比较）",
          rt.parse_version("1.0.0") > rt.parse_version("1.0.0-rc.1")
          and rt.parse_version("1.10.0") > rt.parse_version("1.2.0")
          and rt.parse_version("1.0.0-beta.10") > rt.parse_version("1.0.0-beta.2"))

    # 升级检测逻辑：首次发布、正常升级、同版本跳过、降级跳过、强制发布
    r_init = rt.detect_upgrade("1.0.0", [])
    check("无历史 tag 时首次发布 1.0.0 触发发布",
          r_init["should_release"] is True and r_init["tag"] == "v1.0.0", repr(r_init))

    r_up = rt.detect_upgrade("1.0.1", ["v1.0.0"])
    check("版本升级 1.0.0 -> 1.0.1 触发发布",
          r_up["should_release"] is True and r_up["tag"] == "v1.0.1", repr(r_up))

    r_same = rt.detect_upgrade("1.0.1", ["v1.0.0", "v1.0.1"])
    check("同版本 tag 已存在时跳过发布",
          r_same["should_release"] is False, repr(r_same))

    r_down = rt.detect_upgrade("1.0.0", ["v1.1.0"])
    check("版本低于最新 tag 时跳过发布",
          r_down["should_release"] is False, repr(r_down))

    r_force = rt.detect_upgrade("1.0.1", ["v1.0.1"], force=True)
    check("force=True 时允许强制重新发布",
          r_force["should_release"] is True, repr(r_force))

    # CHANGELOG.md 发布日志提取与仓库一致性校验
    notes = rt.extract_release_notes(ver)
    check("CHANGELOG.md 包含当前版本且发布日志非空",
          bool(notes and notes.strip()), repr(notes))
    check("release_tools.py check 校验通过", rt.main(["check"]) == 0)


def test_updates_steamvr_usage_and_scroll_ui():
    print("== 版本更新检测 / SteamVR 自启 / 使用天数 Star 弹窗 / 滚动条与高DPI控件 ==")
    import json
    import tempfile
    import tkinter as tk
    from tkinter import ttk
    from unittest.mock import patch
    import theme
    import update_checker
    import steamvr_autolaunch
    import usage_tracker
    import version as version_mod
    from main_window import MainWindow

    # ---- 1. 自动版本更新检测（直连 + 镜像回退 + 预发布过滤 + 静默失败） ----
    class _FakeResp:
        def __init__(self, status_code=200, payload=None, url=""):
            self.status_code = status_code
            self._payload = payload
            self.url = url

        def json(self):
            if isinstance(self._payload, Exception):
                raise self._payload
            return self._payload

    # 1a. GitHub API 直连发现新稳定版
    def _mock_direct_ok(url, **kwargs):
        if "api.github.com" in url:
            return _FakeResp(200, {
                "tag_name": "v1.2.0",
                "draft": False,
                "prerelease": False,
                "html_url": "https://github.com/febilly/vrc-social-assistant/releases/tag/v1.2.0",
            })
        raise ConnectionError("unexpected")

    upd = update_checker.check_for_update(current_version="1.0.0", http_get=_mock_direct_ok)
    check("GitHub API 直连检测到新稳定版 v1.2.0",
          upd is not None and upd["version"] == "1.2.0" and upd["source"] == "github_api"
          and upd["url"].endswith("/releases/tag/v1.2.0"), repr(upd))

    # 1b. 已是最新版时不提示更新且不再请求镜像
    mirror_called = {"n": 0}

    def _mock_up_to_date(url, **kwargs):
        if "api.github.com" in url and not url.startswith("https://gh"):
            return _FakeResp(200, {"tag_name": "v1.0.0", "draft": False, "prerelease": False})
        mirror_called["n"] += 1
        raise ConnectionError("should not call mirror")

    check("当前已是最新稳定版时返回 None 且不触发镜像",
          update_checker.check_for_update(current_version="1.0.0", http_get=_mock_up_to_date) is None
          and mirror_called["n"] == 0)

    # 1c. 预发布 / 草稿版本忽略
    def _mock_prerelease(url, **kwargs):
        if "api.github.com" in url and not url.startswith("https://gh"):
            return _FakeResp(200, {"tag_name": "v2.0.0-beta.1", "draft": False, "prerelease": True})
        if "data.jsdelivr.com" in url:
            return _FakeResp(200, {"versions": [{"version": "1.0.0"}, {"version": "2.0.0-rc.1"}]})
        return _FakeResp(404, {})

    check("预发布版本不触发更新提示",
          update_checker.check_for_update(current_version="1.0.0", http_get=_mock_prerelease) is None)

    # 1d. GitHub 不可达时自动回退 jsDelivr 镜像检测最新稳定版
    def _mock_cn_fallback(url, **kwargs):
        if "github.com" in url and not url.startswith("https://gh"):
            raise ConnectionError("blocked in CN")
        if "data.jsdelivr.com" in url:
            return _FakeResp(200, {
                "versions": [
                    {"version": "1.0.0"},
                    {"version": "1.3.0-alpha.1"},
                    {"version": "1.1.5"},
                ]
            })
        return _FakeResp(500, {})

    upd_cn = update_checker.check_for_update(current_version="1.0.0", http_get=_mock_cn_fallback)
    check("GitHub 不可达时自动切换镜像检测并过滤预发布版",
          upd_cn is not None and upd_cn["version"] == "1.1.5" and upd_cn["source"] == "jsdelivr",
          repr(upd_cn))

    # 1e. 全部源均失败时静默返回 None 不抛异常
    def _mock_all_fail(url, **kwargs):
        raise TimeoutError("offline")

    check("无网络或全部源失败时静默返回 None",
          update_checker.check_for_update(current_version="1.0.0", http_get=_mock_all_fail) is None)

    # ---- 2. SteamVR 启动自动开启 ----
    tmpdir = tempfile.mkdtemp()
    try:
        data_dir = os.path.join(tmpdir, "app_data")
        steam_cfg = os.path.join(tmpdir, "steam_config")
        os.makedirs(data_dir, exist_ok=True)
        os.makedirs(steam_cfg, exist_ok=True)
        # 预先写入已有第三方 manifest，验证开启/关闭时完整保留
        existing_manifest = r"C:\OtherApp\other.vrmanifest"
        with open(os.path.join(steam_cfg, "appconfig.json"), "w", encoding="utf-8") as f:
            json.dump({"manifest_paths": [existing_manifest]}, f)

        ok_on, err_on = steamvr_autolaunch.set_steamvr_autolaunch(
            True, data_dir, steam_config_dir=steam_cfg,
            launch_command=(r"C:\Apps\VRCSocialAssistant.exe", r"C:\Apps", ""),
        )
        check("开启随 SteamVR 自动启动成功", ok_on and err_on == "", repr((ok_on, err_on)))
        check("SteamVR 自动启动状态检测为已开启",
              steamvr_autolaunch.get_steamvr_autolaunch_status(data_dir, steam_config_dir=steam_cfg))
        with open(os.path.join(data_dir, steamvr_autolaunch.MANIFEST_FILENAME), "r", encoding="utf-8") as f:
            mf = json.load(f)
        check("生成的 vrmanifest 为 dashboard overlay 且路径正确",
              mf["applications"][0]["is_dashboard_overlay"] is True
              and mf["applications"][0]["binary_path_windows"].endswith("VRCSocialAssistant.exe"),
              repr(mf))
        with open(os.path.join(steam_cfg, "appconfig.json"), "r", encoding="utf-8") as f:
            ac = json.load(f)
        check("appconfig.json 保留原有 manifest 并添加本程序 manifest",
              existing_manifest in ac["manifest_paths"] and len(ac["manifest_paths"]) == 2, repr(ac))

        ok_off, err_off = steamvr_autolaunch.set_steamvr_autolaunch(
            False, data_dir, steam_config_dir=steam_cfg,
        )
        check("关闭随 SteamVR 自动启动成功", ok_off and err_off == "")
        check("关闭后状态检测为未开启且保留其他 manifest",
              not steamvr_autolaunch.get_steamvr_autolaunch_status(data_dir, steam_config_dir=steam_cfg))
        with open(os.path.join(steam_cfg, "appconfig.json"), "r", encoding="utf-8") as f:
            ac2 = json.load(f)
        check("关闭后原有第三方 manifest 仍完整保留", ac2["manifest_paths"] == [existing_manifest], repr(ac2))

        ok_miss, err_miss = steamvr_autolaunch.set_steamvr_autolaunch(
            True, data_dir, steam_config_dir=os.path.join(tmpdir, "nonexistent_steam"),
        )
        check("未安装 SteamVR 时开启返回 steamvr_not_found",
              ok_miss is False and err_miss == "steamvr_not_found", repr((ok_miss, err_miss)))

        # ---- 3. 累计使用天数统计与 Star 弹窗调度 ----
        cfg = config_mod.Config(os.path.join(tmpdir, "usage_cfg.json"))
        check("默认配置随 SteamVR 自启为关闭",
              cfg.get("startup", "steamvr_autolaunch", default=True) is False)

        # 同一天重复打开只计 1 天
        inc1, st1 = usage_tracker.record_active_day(cfg, today="2026-12-01")
        inc2, st2 = usage_tracker.record_active_day(cfg, today="2026-12-01")
        check("同一自然日多次打开仅计入 1 天", inc1 is True and inc2 is False and st2["active_days"] == 1)
        check("第 1 天不触发 Star 弹窗", usage_tracker.check_star_prompt(cfg) is None)

        # 跳日后补满至 6 天仍不触发
        for d in ("2026-12-03", "2026-12-04", "2026-12-07", "2026-12-08", "2026-12-10"):
            usage_tracker.record_active_day(cfg, today=d)
        check("累计 6 天（跳过未打开日期）时不触发 Star 弹窗",
              cfg.get("usage", "active_days") == 6 and usage_tracker.check_star_prompt(cfg) is None)

        # 第 7 个使用日触发第 1 次弹窗（不显示「我已 Star」）
        usage_tracker.record_active_day(cfg, today="2026-12-12")
        due1 = usage_tracker.check_star_prompt(cfg)
        check("累计满 7 天触发第 1 次弹窗且无「我已 Star」按钮",
              due1 is not None and due1["prompt_number"] == 1 and due1["show_already_starred"] is False,
              repr(due1))
        usage_tracker.mark_star_prompt_shown(cfg)
        check("同日记录已展示后不重复弹出", usage_tracker.check_star_prompt(cfg) is None)

        # 再累计 7 个使用日（共 14 天）触发第 2 次弹窗（显示「我已 Star」）
        for day_num in range(13, 20):
            usage_tracker.record_active_day(cfg, today="2026-12-%02d" % day_num)
        due2 = usage_tracker.check_star_prompt(cfg)
        check("再满 7 天（第 14 天）触发第 2 次弹窗并包含「我已 Star」按钮",
              due2 is not None and due2["prompt_number"] == 2 and due2["show_already_starred"] is True,
              repr(due2))
        usage_tracker.mark_star_prompt_shown(cfg)

        # 点击「我已 Star」后永久不再弹出
        usage_tracker.mark_starred_forever(cfg)
        for day_num in range(20, 30):
            usage_tracker.record_active_day(cfg, today="2026-12-%02d" % day_num)
        check("点击「我已 Star」后后续无论再用多少天都不再弹出",
              usage_tracker.check_star_prompt(cfg) is None)

        # ---- 4. 高 DPI 控件 / 滚动条自动隐藏与防越界 / 更新提示 / GitHub 链接 / Star 弹窗 UI ----
        root = tk.Tk()
        root.withdraw()
        root._disable_network_checks = True
        root._disable_usage_tracking = True
        try:
            theme.init_scaling(root)
            theme.apply_dark_style(root)
            s = ttk.Style(root)

            # 4a. Spinbox DPI 感知箭头与 Scale 缩放
            sp_arrow = s.lookup("TSpinbox", "arrowsize")
            check("TSpinbox 显式配置了 DPI 感知 arrowsize",
                  int(sp_arrow) == theme.px(12), repr((sp_arrow, theme.px(12))))
            sp_layout = str(s.layout("TSpinbox"))
            check("TSpinbox 已安装高 DPI 自定义上下箭头元素",
                  "Dark.Spinbox.uparrow" in sp_layout and "Dark.Spinbox.downarrow" in sp_layout,
                  sp_layout[:120])

            # 4b. ScrollableFrame 短内容自动隐藏滚动条且锁死在顶部，长内容显示且限幅
            sf_top = tk.Toplevel(root)
            sf_top.geometry("320x240+30000+30000")
            sf = theme.ScrollableFrame(sf_top)
            sf.pack(fill="both", expand=True)
            ttk.Label(sf.inner, text="Short").pack()
            sf_top.update()
            sf._on_scrollbar_cmd("moveto", 0.6)
            sf_top.update()
            check("不可滚动容器自动隐藏滚动条且拖动无法露出空白",
                  sf.is_scrollable is False
                  and not sf.scrollbar.winfo_ismapped()
                  and sf.canvas.yview() == (0.0, 1.0),
                  repr((sf.is_scrollable, sf.scrollbar.winfo_ismapped(), sf.canvas.yview())))

            for idx in range(35):
                ttk.Label(sf.inner, text="Item %d" % idx).pack()
            sf_top.update()
            sf.sync()
            sf_top.update()
            sf._on_scrollbar_cmd("moveto", 1.5)
            sf_top.update()
            yv_end = sf.canvas.yview()
            check("可滚动容器自动显示滚动条且滚动限幅不越界",
                  sf.is_scrollable is True
                  and bool(sf.scrollbar.winfo_ismapped())
                  and yv_end[0] > 0.0 and abs(yv_end[1] - 1.0) < 0.02,
                  repr((sf.is_scrollable, sf.scrollbar.winfo_ismapped(), yv_end)))
            sf_top.destroy()

            # 4c. MainWindow 更新提示、GitHub 版本链接、Star 弹窗与淡出「谢谢」小窗
            cfg_ui = config_mod.Config(os.path.join(tmpdir, "mw_ui.json"), initial_language="zh")
            cache = CacheStore(":memory:")
            m = Matcher(cfg_ui, cache, api=None)
            opened_urls = []
            with patch("main_window.webbrowser.open", side_effect=lambda u: opened_urls.append(u)):
                win = MainWindow(root, cfg_ui, m, apply_hooks=[])
                win.top.geometry("%dx%d+30000+30000" % (int(820 * theme.SCALE), int(640 * theme.SCALE)))
                root.update()

                check("无新版本时顶部不显示更新提示", win.update_badge is None)
                rel_url = "https://github.com/febilly/vrc-social-assistant/releases/tag/v1.9.0"
                win._apply_available_update({"version": "1.9.0", "tag": "v1.9.0", "url": rel_url})
                root.update()
                check("有新稳定版时在语言选择左侧展示更新提示",
                      win.update_badge is not None
                      and "1.9.0" in win.update_badge.cget("text")
                      and win.update_badge.winfo_x() < win.lang_icon_lbl.winfo_x(),
                      repr((win.update_badge.cget("text") if win.update_badge else None,)))

                # 点击版本提示打开对应发布页
                win._open_external_url(rel_url)
                check("点击更新提示打开新版本发布页", opened_urls[-1] == rel_url)

                # 通用设置右下角 GitHub · 版本 链接
                win.select_tab("general")
                root.update()
                ver_text = win.general_settings_tab.version_label.cget("text")
                check("通用设置右下角显示 GitHub · 版本号",
                      ver_text.startswith("GitHub") and version_mod.__version__ in ver_text, repr(ver_text))

                # Star 弹窗第 1 次：仅打开 GitHub 按钮 + 关闭按钮，不遮挡 notebook
                win.show_star_prompt(show_already_starred=False, active_days=7)
                root.update()
                star_btns_1 = [
                    w.cget("text") for w in win._star_bar.winfo_children()[0].winfo_children()[-1].winfo_children()
                    if w.winfo_class() == "TButton"
                ]
                check("第 1 次 Star 弹窗仅包含「打开 GitHub」按钮且位于主区域下方不遮挡",
                      len(star_btns_1) == 1
                      and bool(win._star_bar.winfo_ismapped())
                      and win._star_bar.winfo_y() >= win._content_area.winfo_y() + win._content_area.winfo_height() - 2,
                      repr((star_btns_1, win._star_bar.winfo_y(), win._content_area.winfo_height())))

                # 第 2 次弹窗包含「打开 GitHub」与「我已 Star」按钮
                win.show_star_prompt(show_already_starred=True, active_days=14)
                root.update()
                star_btns_2 = [
                    w.cget("text") for w in win._star_bar.winfo_children()[0].winfo_children()[-1].winfo_children()
                    if w.winfo_class() == "TButton"
                ]
                check("第 2 次 Star 弹窗包含「打开 GitHub」与「我已 Star」两个按钮",
                      len(star_btns_2) == 2, repr(star_btns_2))

                # 点击「打开 GitHub」关闭弹窗、打开项目页并立即展示淡出「谢谢」小窗
                win._on_star_open_github()
                root.update()
                check("点击「打开 GitHub」后打开仓库主页、关闭弹窗并弹出淡出「谢谢」小窗",
                      opened_urls[-1] == version_mod.GITHUB_REPO_URL
                      and not win._star_bar.winfo_ismapped()
                      and win._thanks_popup is not None and win._thanks_popup.winfo_exists())

                # 点击「我已 Star」永久关闭后续弹窗并弹出「谢谢」小窗
                win.show_star_prompt(show_already_starred=True, active_days=14)
                root.update()
                win._on_star_already_starred()
                root.update()
                check("点击「我已 Star」后持久化不再弹出并展示「谢谢」小窗",
                      cfg_ui.get("usage", "star_dismissed_forever") is True
                      and not win._star_bar.winfo_ismapped()
                      and win._thanks_popup is not None and win._thanks_popup.winfo_exists())

                # 模态子弹窗（如新建配置）仅锁定主窗口且不锁死独立悬浮窗，悬浮窗仍可拖动
                import sys as _sys
                from main_window import _ProfileCreateDialog
                from overlay import Overlay
                ov = Overlay(root, cfg_ui, m, open_main=lambda tab=None: None, on_quit=lambda: None)
                root.update()
                dlg = _ProfileCreateDialog(win.profiles_tab, default_name="测试配置")
                root.update()
                check("新建配置弹窗不使用应用级 grab_set（不拦截悬浮窗事件）",
                      dlg.grab_current() is None)
                if _sys.platform == "win32":
                    import ctypes
                    u32 = ctypes.windll.user32
                    h_main = theme._win32_top_hwnd(win.top)
                    h_ov = theme._win32_top_hwnd(ov.top)
                    h_dlg = theme._win32_top_hwnd(dlg)
                    check("弹窗打开期间：主窗口模态禁用，对话框与悬浮窗均保持可用",
                          u32.IsWindowEnabled(h_main) == 0
                          and u32.IsWindowEnabled(h_dlg) == 1
                          and u32.IsWindowEnabled(h_ov) == 1,
                          repr((u32.IsWindowEnabled(h_main), u32.IsWindowEnabled(h_dlg), u32.IsWindowEnabled(h_ov))))
                dlg.destroy()
                root.update()
                if _sys.platform == "win32":
                    check("弹窗关闭后主窗口自动恢复可用状态",
                          ctypes.windll.user32.IsWindowEnabled(theme._win32_top_hwnd(win.top)) == 1)
                ov.destroy()

                win.top.destroy()
            cache.close()
        finally:
            try:
                for aid in root.tk.call("after", "info"):
                    try:
                        root.after_cancel(aid)
                    except Exception:
                        pass
                root.update()
            except Exception:
                pass
            root.destroy()
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def test_mainwindow_keyboard_navigation():
    print("== 主界面键盘导航（Tab / 方向键 / 回车 / 焦点样式 / 自动滚动） ==")
    import tkinter as tk
    from tkinter import ttk
    import theme
    from main_window import MainWindow
    from presence_osc import PresenceOSC
    from presence_engine import PresenceEngine

    tmpdir = tempfile.mkdtemp()
    try:
        root = tk.Tk()
        root.withdraw()
        root._disable_network_checks = True
        root._disable_usage_tracking = True
        try:
            theme.init_scaling(root)
            theme.apply_dark_style(root)
            s = ttk.Style(root)

            # 1. 焦点视觉样式均可见（不再与 BG 同色）
            for st_name in ("TButton", "Tool.TButton", "TCheckbutton", "TRadiobutton",
                            "TNotebook.Tab", "Treeview", "Horizontal.TScale"):
                fc = s.lookup(st_name, "focuscolor")
                check(f"{st_name} focuscolor 非背景色", fc != theme.BG and bool(fc), repr(fc))
            check("TButton 聚焦边框高亮为 ACCENT",
                  s.lookup("TButton", "bordercolor", state=["focus"]) == theme.ACCENT)
            check("Treeview 聚焦边框高亮为 ACCENT",
                  s.lookup("Treeview", "bordercolor", state=["focus"]) == theme.ACCENT)

            cfg = config_mod.Config(os.path.join(tmpdir, "cfg.json"), initial_language="zh")
            cfg.set([
                {"id": "r_kw", "name": "KW", "type": "keyword", "enabled": True, "keywords": ["abc"], "mode": "any"},
                {"id": "r_llm", "name": "AI", "type": "llm", "enabled": True, "prompt": "hello"},
            ], "rules")
            cache = CacheStore(":memory:")
            m = Matcher(cfg, cache, api=None)
            osc = PresenceOSC()
            pe = PresenceEngine(cfg, osc, matcher=m, api=None, demo_mode=True)
            win = MainWindow(root, cfg, m, apply_hooks=[], presence_engine=pe)
            win.top.geometry("820x520+30000+30000")
            root.update()

            # 2. TButton 回车触发
            clicked = {"n": 0}
            test_btn = ttk.Button(win.top, text="TestBtn", command=lambda: clicked.__setitem__("n", clicked["n"] + 1))
            test_btn.pack(side="top", before=win._content_area)
            root.update()
            test_btn.focus_set()
            root.update()
            test_btn.event_generate("<Return>")
            root.update()
            check("TButton 按回车可触发命令", clicked["n"] == 1, clicked["n"])
            test_btn.destroy()

            # 3. RuleEditor 颜色选择器与自定义 segmented 控件均可 Tab 聚焦且响应键盘
            win.select_tab("radar")
            win.radar_notebook.select(0)
            root.update()

            # 找到 color_frame（takefocus=1 且包含 18 个色块）
            def find_widgets(parent, pred):
                out = []
                for c in parent.winfo_children():
                    if pred(c):
                        out.append(c)
                    out.extend(find_widgets(c, pred))
                return out

            color_frames = find_widgets(
                win.rule_editor,
                lambda w: w.winfo_class() == "Frame" and len(w.winfo_children()) == len(theme.RULE_COLORS),
            )
            check("RuleEditor 颜色选择器已挂载", len(color_frames) == 1, len(color_frames))
            if color_frames:
                cf = color_frames[0]
                check("颜色选择器可 Tab 聚焦", bool(int(root.tk.call("tk::FocusOK", str(cf)))))
                cf.focus_set()
                root.update()
                cf.event_generate("<Right>")
                cf.event_generate("<space>")
                root.update()
                r0 = cfg.rules[0]
                check("颜色选择器支持方向键+空格选色", r0.get("color") == theme.RULE_COLORS[1], r0.get("color"))
                cf.event_generate("<Delete>")
                root.update()
                check("颜色选择器支持 Delete 清除颜色", not cfg.rules[0].get("color"), cfg.rules[0].get("color"))

            # 4. Text 控件 Tab 不卡死焦点（跳过到下一控件且不插入 \t）
            win.rule_editor.tree.selection_set("r_llm")
            win.rule_editor.tree.focus("r_llm")
            win.rule_editor._on_select()
            root.update()
            texts = find_widgets(win.rule_editor, lambda w: w.winfo_class() == "Text")
            check("AI 规则表单含 Text 控件", len(texts) == 1, len(texts))
            if texts:
                pt = texts[0]
                pt.focus_set()
                root.update()
                before_txt = pt.get("1.0", "end-1c")
                pt.event_generate("<Tab>")
                root.update()
                after_txt = pt.get("1.0", "end-1c")
                check("Text 按 Tab 不插入制表符", before_txt == after_txt, repr(after_txt))
                check("Text 按 Tab 移出焦点", win.top.focus_get() is not pt, str(win.top.focus_get()))

            # 5. Ctrl+5 切换到通用设置；验证 segmented、alpha Scale 步进、version_label 聚焦与滚动跟随
            win.top.event_generate("<Control-Key-5>")
            root.update()
            check("Ctrl+5 切换到通用设置页", win.notebook.select() == str(win.general_settings_tab))

            seg = win.general_settings_tab._chip_lines_seg
            check("segmented 控件可 Tab 聚焦", bool(int(root.tk.call("tk::FocusOK", str(seg)))))
            seg.focus_set()
            root.update()
            old_lines = win.general_settings_tab._chip_lines_var.get()
            seg.event_generate("<Right>")
            root.update()
            new_lines = win.general_settings_tab._chip_lines_var.get()
            check("segmented 控件支持方向键切换", new_lines != old_lines, f"{old_lines} -> {new_lines}")

            scales = find_widgets(win.general_settings_tab, lambda w: w.winfo_class() == "TScale")
            check("通用设置含透明度滑块", len(scales) == 1, len(scales))
            if scales:
                sc = scales[0]
                win.general_settings_tab.alpha_var.set(0.75)
                sc.focus_set()
                root.update()
                sc.event_generate("<Right>")
                root.update()
                v_after = round(float(win.general_settings_tab.alpha_var.get()), 2)
                check("透明度滑块右方向键精细步进 +0.05", v_after == 0.80, v_after)

            ver_lbl = win.general_settings_tab.version_label
            check("版本号 GitHub 链接可 Tab 聚焦", bool(int(root.tk.call("tk::FocusOK", str(ver_lbl)))))

            # 6. ScrollableFrame 聚焦底部控件时自动滚动
            sfs = find_widgets(win.general_settings_tab, lambda w: isinstance(w, theme.ScrollableFrame))
            check("通用设置含 ScrollableFrame", len(sfs) >= 1, len(sfs))
            if sfs:
                sf = sfs[0]
                sf.scroll_to_top()
                root.update()
                if sf.is_scrollable:
                    ver_lbl.focus_set()
                    root.update()
                    f_after, _ = sf.canvas.yview()
                    check("ScrollableFrame 聚焦底部控件自动向下滚动", f_after > 0.0, f_after)

            # 7. 动态徽章与 Star 引导关闭按钮均可 Tab 聚焦
            win._apply_available_update({"version": "9.9.9", "url": "https://example.com"})
            win.show_star_prompt(show_already_starred=True, active_days=3)
            root.update()
            check("更新徽章可 Tab 聚焦",
                  win.update_badge is not None and bool(int(root.tk.call("tk::FocusOK", str(win.update_badge)))))

            # 8. Treeview 聚焦时自动初始化 focus 项
            win.select_tab("profiles")
            root.update()
            ptree = win.profiles_tab.tree
            if ptree.get_children():
                ptree.focus("")
                ptree.focus_set()
                root.update()
                check("Treeview 聚焦时自动设置活动项", bool(ptree.focus()), repr(ptree.focus()))

            win.top.destroy()
            cache.close()
        finally:
            try:
                for aid in root.tk.call("after", "info"):
                    try:
                        root.after_cancel(aid)
                    except Exception:
                        pass
                root.update()
            except Exception:
                pass
            root.destroy()
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def test_decision_apis_and_bio_length():
    print("== 决策模型 API（OpenAI Decisions / TypeSafe System One）与简介字数预筛 ==")
    import json as json_mod
    from unittest.mock import patch
    import tkinter as tk
    import theme
    import llm_matcher
    from llm_matcher import (
        LLMMatcher, API_OPENAI_CHAT, API_OPENAI_DECISIONS, API_TYPESAFE_SYSTEMONE,
        resolve_endpoint, passes_bio_length, test_ai_connection,
    )
    from main_window import MainWindow, rule_summary
    from presence_osc import PresenceOSC
    from presence_engine import PresenceEngine

    # 1. 有效字数统计与 Rule.min_bio_length 序列化
    check("有效字数忽略空白与换行", rules_mod.bio_effective_length("  hi \n\t  world  ") == 7)
    check("有效字数支持中文", rules_mod.bio_effective_length("喜欢 摄影\n和游戏") == 7)
    r_len = Rule.from_dict({"id": "r1", "name": "长简介", "type": "llm", "prompt": "测试", "min_bio_length": 20})
    r_len0 = Rule.from_dict({"id": "r1", "name": "长简介", "type": "llm", "prompt": "测试", "min_bio_length": 0})
    r_neg = Rule.from_dict({"id": "r2", "name": "负值", "type": "llm", "prompt": "测试", "min_bio_length": -5})
    check("Rule.min_bio_length 正常解析", r_len.min_bio_length == 20)
    check("Rule.min_bio_length 负值钳制为 0", r_neg.min_bio_length == 0)
    check("Rule.to_dict 包含 min_bio_length", r_len.to_dict().get("min_bio_length") == 20)
    check("调整 min_bio_length 不破坏 LLM 缓存哈希", rules_mod.rule_hash(r_len) == rules_mod.rule_hash(r_len0))
    check("不同 min_bio_length 的 rule_signature 区分", rules_mod.rule_signature(r_len) != rules_mod.rule_signature(r_len0))
    loaded, skipped = rules_mod.load_rules_payload(rules_mod.rules_payload([r_len.to_dict()]))
    check("导入导出保留 min_bio_length", skipped == 0 and len(loaded) == 1 and loaded[0].min_bio_length == 20)
    check("passes_bio_length 短简介跳过", not passes_bio_length(r_len, {"bio": "hi   \n\n  there"}))
    check("passes_bio_length 长简介通过", passes_bio_length(r_len, {"bio": "我是一个喜欢摄影、独立游戏和深夜聊天的普通玩家，欢迎随时搭话！"}))

    # 2. 默认示例规则包含有意义的自我介绍（四语齐全）
    for lang in ("en", "zh", "ja", "ko"):
        ex_rules = config_mod.default_example_rules(lang=lang)
        mb = next((r for r in ex_rules if r.get("id") == "example-meaningful-bio"), None)
        check(
            "[%s] 默认规则含 example-meaningful-bio (min_bio_length=30, disabled)" % lang,
            mb is not None
            and mb.get("type") == "llm"
            and mb.get("min_bio_length") == 30
            and mb.get("enabled") is False
            and bool(mb.get("name"))
            and bool(mb.get("prompt")),
            repr(mb),
        )

    # 3. 端点路径归一化（不重复拼接后缀）
    check("resolve_endpoint Chat", resolve_endpoint("https://api.openai.com/v1", "/chat/completions") == "https://api.openai.com/v1/chat/completions")
    check("resolve_endpoint Chat 不重复", resolve_endpoint("https://api.openai.com/v1/chat/completions", "/chat/completions") == "https://api.openai.com/v1/chat/completions")
    check("resolve_endpoint Decisions", resolve_endpoint("https://api.openai.com/v1/", "/decisions") == "https://api.openai.com/v1/decisions")
    check("resolve_endpoint Decisions 不重复", resolve_endpoint("https://api.openai.com/v1/decisions", "/decisions") == "https://api.openai.com/v1/decisions")
    check("resolve_endpoint System One", resolve_endpoint("https://api.typesafe.ai/v1", "/systemone") == "https://api.typesafe.ai/v1/systemone")
    check("resolve_endpoint System One 不重复", resolve_endpoint("https://api.typesafe.ai/v1/systemone", "/systemone") == "https://api.typesafe.ai/v1/systemone")
    check("resolve_endpoint OpenRouter Decisions 兼容 System One 协议",
          resolve_endpoint("https://openrouter.ai/api/alpha/decisions", "/systemone", alt_suffixes=("/decisions",))
          == "https://openrouter.ai/api/alpha/decisions")

    class FakeResp:
        def __init__(self, status_code, payload):
            self.status_code = status_code
            self._payload = payload
            self.text = json_mod.dumps(payload, ensure_ascii=False)

        def json(self):
            return self._payload

    tmpdir = tempfile.mkdtemp(prefix="vrc_decision_test_")
    try:
        cfg = config_mod.Config(os.path.join(tmpdir, "cfg.json"), initial_language="zh")
        cfg.set("sk-test-key", "llm", "api_key")
        cache = CacheStore(":memory:")
        lm = LLMMatcher(cfg, cache)

        users = [
            {
                "user_id": "usr_short",
                "displayName": "ShortUser",
                "bio": "hi   \n\n  123",
                "bioLinks": [],
            },
            {
                "user_id": "usr_long",
                "displayName": "LongUser",
                "bio": "平时喜欢拍照片、做 VRChat 地图和玩独立游戏，周末晚上常在酒馆聊天，欢迎来认识新朋友！",
                "bioLinks": ["https://example.com/long"],
            },
        ]

        # 4. OpenAI Chat + min_bio_length：短简介本地跳过，仅长简介发给接口
        cfg.set(API_OPENAI_CHAT, "llm", "api_type")
        chat_calls = []

        def fake_chat_post(url, headers=None, json=None, timeout=None):
            chat_calls.append((url, json))
            return FakeResp(200, {
                "choices": [{
                    "message": {
                        "content": '{"results": [{"id": "usr_long", "match": true, "reason": "写了详细爱好"}]}'
                    }
                }]
            })

        rule_intro = Rule.from_dict({
            "id": "r_intro", "name": "认真介绍", "type": "llm",
            "prompt": "是否写了有意义的自我介绍", "min_bio_length": 20,
        })
        with patch.object(llm_matcher.requests, "post", side_effect=fake_chat_post):
            res_chat = lm.match_rule(rule_intro, users)
        check("Chat 模式只请求 1 次", len(chat_calls) == 1, len(chat_calls))
        check("Chat 请求体不含短简介用户", "usr_short" not in str(chat_calls[0][1]) and "usr_long" in str(chat_calls[0][1]))
        check("Chat 短简介本地直接不命中", res_chat["usr_short"]["match"] is False)
        check("Chat 长简介正常命中", res_chat["usr_long"]["match"] is True)

        # 5. OpenAI Decisions API：payload 结构、阈值、动态改阈值复用缓存、多规则单次合并请求
        cfg.set(API_OPENAI_DECISIONS, "llm", "api_type")
        cfg.set("https://api.openai.com/v1", "llm", "base_url")
        cfg.set("gpt-6-luna", "llm", "model")
        cfg.set(0.6, "llm", "decision_threshold")
        dec_calls = []

        def fake_decisions_post(url, headers=None, json=None, timeout=None):
            dec_calls.append((url, json))
            answers = []
            for q in json.get("questions", []):
                # q0 (r_intro) -> 0.72, q1 (r_creator) -> 0.88
                prob = 0.72 if "自我介绍" in q["instructions"] else 0.88
                answers.append({"type": "predicate", "name": q["name"], "probability": prob, "confidence": 0.9})
            return FakeResp(200, {"model": json["model"], "answers": answers})

        rule_creator = Rule.from_dict({
            "id": "r_creator", "name": "创作者", "type": "llm",
            "prompt": "是否是 VRChat 创作者", "min_bio_length": 0,
        })
        with patch.object(llm_matcher.requests, "post", side_effect=fake_decisions_post):
            res_dec = lm.match_rules([rule_intro, rule_creator], users)
        # usr_short 只测 rule_creator (1次请求, 1个问题); usr_long 合并测 2 条规则 (1次请求, 2个问题)
        check("OpenAI Decisions 按用户合并请求（共 2 次）", len(dec_calls) == 2, len(dec_calls))
        check("OpenAI Decisions 端点为 /decisions", all(u.endswith("/decisions") for u, _ in dec_calls))
        long_req = next(body for _, body in dec_calls if "LongUser" in body["input"])
        short_req = next(body for _, body in dec_calls if "ShortUser" in body["input"])
        check("OpenAI Decisions 长简介单次包含 2 个 predicate 问题",
              len(long_req["questions"]) == 2 and all(q["type"] == "predicate" for q in long_req["questions"]))
        check("OpenAI Decisions 短简介仅包含 1 个不限字数规则", len(short_req["questions"]) == 1)
        check("OpenAI Decisions 概率 0.72 >= 0.6 命中且含百分比理由",
              res_dec["r_intro"]["usr_long"]["match"] is True and "72%" in res_dec["r_intro"]["usr_long"]["reason"])
        check("OpenAI Decisions 短简介在 r_intro 上本地跳过", res_dec["r_intro"]["usr_short"]["match"] is False)

        # 提高阈值到 0.80：复用缓存中的 probability=0.72，无需再调 API，立即变为 False
        cfg.set(0.80, "llm", "decision_threshold")
        dec_calls.clear()
        with patch.object(llm_matcher.requests, "post", side_effect=fake_decisions_post):
            res_dec_high = lm.match_rules([rule_intro, rule_creator], users)
        check("调整决策阈值复用缓存不发新请求", len(dec_calls) == 0, len(dec_calls))
        check("阈值提高至 0.80 后 0.72 变为不命中", res_dec_high["r_intro"]["usr_long"]["match"] is False)
        check("阈值提高至 0.80 后 0.88 仍命中", res_dec_high["r_creator"]["usr_long"]["match"] is True)

        # 6. TypeSafe System One API：payload 结构（state + questions dict with type=noul）与解析
        cfg.set(API_TYPESAFE_SYSTEMONE, "llm", "api_type")
        cfg.set("https://api.typesafe.ai/v1", "llm", "base_url")
        cfg.set("jev-latest", "llm", "model")
        cfg.set(0.5, "llm", "decision_threshold")
        sys1_calls = []

        def fake_systemone_post(url, headers=None, json=None, timeout=None):
            sys1_calls.append((url, json))
            answers = {}
            for qk, qobj in json.get("questions", {}).items():
                val = 0.91 if "自我介绍" in qobj["instructions"] else 0.35
                answers[qk] = {"type": "noul", "noul": val}
            return FakeResp(200, {"model": json["model"], "answers": answers})

        with patch.object(llm_matcher.requests, "post", side_effect=fake_systemone_post):
            res_s1 = lm.match_rules([rule_intro, rule_creator], users)
        check("TypeSafe System One 按用户合并请求（共 2 次）", len(sys1_calls) == 2, len(sys1_calls))
        check("TypeSafe System One 端点为 /systemone", all(u.endswith("/systemone") for u, _ in sys1_calls))
        s1_long = next(body for _, body in sys1_calls if "LongUser" in body["state"])
        check("TypeSafe System One payload 使用 state 与 noul questions 字典",
              isinstance(s1_long["questions"], dict)
              and len(s1_long["questions"]) == 2
              and all(v["type"] == "noul" for v in s1_long["questions"].values()))
        check("TypeSafe System One noul 0.91 >= 0.5 命中",
              res_s1["r_intro"]["usr_long"]["match"] is True and "91%" in res_s1["r_intro"]["usr_long"]["reason"])
        check("TypeSafe System One noul 0.35 < 0.5 不命中", res_s1["r_creator"]["usr_long"]["match"] is False)

        # 7. Matcher._run_llm_rules 端到端 + 提高 min_bio_length 自动清除旧命中
        cfg.set([
            {
                "id": "r_intro", "name": "认真介绍", "type": "llm",
                "prompt": "是否写了有意义的自我介绍", "min_bio_length": 20, "enabled": True,
            },
            {
                "id": "r_creator", "name": "创作者", "type": "llm",
                "prompt": "是否是 VRChat 创作者", "min_bio_length": 0, "enabled": True,
            },
        ], "rules")
        matcher = Matcher(cfg, cache, api=None)
        matcher._profiles = {
            "usr_short": {"displayName": "ShortUser", "bio": "hi", "bioLinks": []},
            "usr_long": {
                "displayName": "LongUser",
                "bio": "平时喜欢拍照片、做 VRChat 地图和玩独立游戏，周末晚上常在酒馆聊天，欢迎来认识新朋友！",
                "bioLinks": ["https://example.com/long"],
            },
        }
        with patch.object(llm_matcher.requests, "post", side_effect=fake_systemone_post):
            matcher._run_llm_rules()
        check("Matcher 决策流水线命中长简介用户",
              "usr_long" in matcher._matches
              and any(r["id"] == "r_intro" for r in matcher._matches["usr_long"]["rules"]))
        check("Matcher 决策流水线不命中短简介用户", "usr_short" not in matcher._matches)

        # 把 min_bio_length 调高到 200 后重跑，旧命中自动移除且不触发新请求
        cfg.rules[0]["min_bio_length"] = 200
        sys1_calls.clear()
        with patch.object(llm_matcher.requests, "post", side_effect=fake_systemone_post):
            matcher._run_llm_rules()
        check("提高 min_bio_length 后旧命中自动移除且不重调接口",
              "usr_long" not in matcher._matches and len(sys1_calls) == 0,
              repr((matcher._matches, len(sys1_calls))))

        # 8. AI 控制台日志 & 连接测试诊断（成功 / 各类错误原因）
        import io
        from contextlib import redirect_stdout

        buf = io.StringIO()
        with redirect_stdout(buf), patch.object(
            llm_matcher.requests, "post",
            return_value=FakeResp(200, {
                "model": "typesafe/jev",
                "answers": {"ping": {"type": "noul", "noul": 0.94}},
                "usage": {"prompt_tokens": 30, "completion_tokens": 0},
            }),
        ):
            t_res = test_ai_connection(
                API_TYPESAFE_SYSTEMONE,
                "https://openrouter.ai/api/alpha/decisions",
                "sk-or-test",
                "typesafe/jev",
            )
        log_out = buf.getvalue()
        check("测试 OpenRouter System One 成功并返回概率",
              t_res["ok"] is True and "94%" in t_res["message"] and "typesafe/jev" in t_res["message"],
              repr(t_res))
        check("AI 请求在控制台输出 [AI API] 日志与耗时/token",
              "[AI API]" in log_out and "https://openrouter.ai/api/alpha/decisions" in log_out
              and "200 OK" in log_out and "tokens=30" in log_out,
              repr(log_out))

        with patch.object(
            llm_matcher.requests, "post",
            return_value=FakeResp(200, {
                "model": "gpt-4o-mini",
                "choices": [{"message": {"content": "OK"}}],
            }),
        ):
            t_chat = test_ai_connection(API_OPENAI_CHAT, "https://api.openai.com/v1", "sk-test", "gpt-4o-mini")
        check("测试 Chat Completions 成功", t_chat["ok"] is True and "gpt-4o-mini" in t_chat["message"])

        with patch.object(
            llm_matcher.requests, "post",
            return_value=FakeResp(200, {
                "model": "gpt-6-luna",
                "answers": [{"type": "predicate", "name": "ping", "probability": 0.87}],
            }),
        ):
            t_dec = test_ai_connection(API_OPENAI_DECISIONS, "https://api.openai.com/v1", "sk-test", "gpt-6-luna")
        check("测试 OpenAI Decisions 成功", t_dec["ok"] is True and "87%" in t_dec["message"])

        def _expect_err(fn, substr, label):
            try:
                fn()
                check(label, False, "未抛出异常")
            except RuntimeError as exc:
                check(label, substr in str(exc), str(exc))

        _expect_err(
            lambda: test_ai_connection(API_OPENAI_CHAT, "https://api.openai.com/v1", "", "gpt-4o-mini"),
            "API Key", "测试缺 API Key 返回明确提示",
        )
        _expect_err(
            lambda: test_ai_connection(API_OPENAI_CHAT, "api.openai.com/v1", "sk-test", "gpt-4o-mini"),
            "http://", "测试无效 base_url 返回明确提示",
        )
        with patch.object(
            llm_matcher.requests, "post",
            return_value=FakeResp(401, {"error": {"message": "Invalid API key provided"}}),
        ):
            _expect_err(
                lambda: test_ai_connection(API_OPENAI_CHAT, "https://api.openai.com/v1", "sk-bad", "gpt-4o-mini"),
                "Invalid API key provided", "测试 401 展示服务端错误原因",
            )
        with patch.object(
            llm_matcher.requests, "post",
            return_value=FakeResp(404, {"error": {"message": "Model not found"}}),
        ):
            _expect_err(
                lambda: test_ai_connection(API_OPENAI_DECISIONS, "https://api.openai.com/v1", "sk-test", "bad-model"),
                "404", "测试 404 展示端点与错误原因",
            )
        with patch.object(
            llm_matcher.requests, "post",
            return_value=FakeResp(400, {"error": {"message": "Unknown field input"}}),
        ):
            _expect_err(
                lambda: test_ai_connection(API_OPENAI_DECISIONS, "https://openrouter.ai/api/alpha/decisions", "sk-test", "typesafe/jev"),
                "Unknown field input", "测试 400 展示协议不匹配错误原因",
            )
        with patch.object(
            llm_matcher.requests, "post",
            return_value=FakeResp(200, {"unexpected": True}),
        ):
            _expect_err(
                lambda: test_ai_connection(API_TYPESAFE_SYSTEMONE, "https://api.typesafe.ai/v1", "sk-test", "jev-latest"),
                "TypeSafe System One", "测试响应格式不符展示协议原因",
            )
        with patch.object(
            llm_matcher.requests, "post",
            side_effect=llm_matcher.requests.Timeout("timed out"),
        ):
            _expect_err(
                lambda: test_ai_connection(API_OPENAI_CHAT, "https://api.openai.com/v1", "sk-test", "gpt-4o-mini", timeout=5),
                "超时", "测试连接超时展示明确原因",
            )

        # 9. UI 校验：RadarSettingsTab 切换接口类型、测试按钮 & RuleEditor 编辑 min_bio_length
        root = tk.Tk()
        root.withdraw()
        root._disable_network_checks = True
        root._disable_usage_tracking = True
        try:
            theme.init_scaling(root)
            theme.apply_dark_style(root)
            cfg_ui = config_mod.Config(os.path.join(tmpdir, "ui", "cfg_ui.json"), initial_language="zh")
            cache_ui = CacheStore(":memory:")
            m_ui = Matcher(cfg_ui, cache_ui, api=None)
            osc_ui = PresenceOSC()
            pe_ui = PresenceEngine(cfg_ui, osc_ui, matcher=m_ui, api=None, demo_mode=True)
            win = MainWindow(root, cfg_ui, m_ui, apply_hooks=[], presence_engine=pe_ui)
            win.top.geometry("820x640+30000+30000")
            root.update()

            rs = win.radar_settings_tab
            # 切到 TypeSafe System One：默认 url 和 model 自动切换，隐藏 batch_size，显示 decision_threshold
            rs._llm_api_var.set(rs._llm_api_type_to_label[API_TYPESAFE_SYSTEMONE])
            rs._on_llm_api_type_changed()
            root.update()
            check("UI 切到 TypeSafe 自动更新 api_type", cfg_ui.get("llm", "api_type") == API_TYPESAFE_SYSTEMONE)
            check("UI 切到 TypeSafe 自动更新默认 base_url", cfg_ui.get("llm", "base_url") == "https://api.typesafe.ai/v1")
            check("UI 切到 TypeSafe 自动更新默认 model", cfg_ui.get("llm", "model") == "jev-latest")
            check("UI 决策模式隐藏 batch_size、显示阈值",
                  not rs._llm_batch_entry.winfo_manager() and bool(rs._llm_thresh_wrap.winfo_manager()))

            # 自定义 base_url 后切到 OpenAI Decisions：保留自定义 base_url，自动切 model 为 gpt-6-luna
            rs.vars[("llm", "base_url")].set("https://my-gateway.example.com/v1")
            rs._llm_api_var.set(rs._llm_api_type_to_label[API_OPENAI_DECISIONS])
            rs._on_llm_api_type_changed()
            root.update()
            check("UI 切换 API 类型保留自定义 base_url",
                  cfg_ui.get("llm", "base_url") == "https://my-gateway.example.com/v1")
            check("UI 切到 OpenAI Decisions 自动更新默认 model", cfg_ui.get("llm", "model") == "gpt-6-luna")

            # 切回 Chat：恢复显示 batch_size、隐藏阈值
            rs._llm_api_var.set(rs._llm_api_type_to_label[API_OPENAI_CHAT])
            rs._on_llm_api_type_changed()
            root.update()
            check("UI 切回 Chat 显示 batch_size、隐藏阈值",
                  bool(rs._llm_batch_entry.winfo_manager()) and not rs._llm_thresh_wrap.winfo_manager())

            # 点击测试按钮（未填 api_key）：界面显示明确错误原因
            rs._test_llm()
            deadline = time.time() + 2.0
            while time.time() < deadline:
                root.update()
                if "API Key" in rs.llm_test_result.cget("text"):
                    break
                time.sleep(0.02)
            check("UI 测试按钮可显示错误原因", "API Key" in rs.llm_test_result.cget("text"),
                  repr(rs.llm_test_result.cget("text")))

            # RuleEditor 摘要展示字数下限
            mb_rule = next(r for r in cfg_ui.rules if r["id"] == "example-meaningful-bio")
            check("规则列表摘要显示字数下限前缀", "30" in rule_summary(mb_rule), rule_summary(mb_rule))

            win.top.destroy()
            cache_ui.close()
        finally:
            try:
                for aid in root.tk.call("after", "info"):
                    try:
                        root.after_cancel(aid)
                    except Exception:
                        pass
                root.update()
            except Exception:
                pass
            root.destroy()
        cache.close()
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def run():
    from unittest.mock import patch
    import i18n

    print("开始自检（不联网、不依赖 VRChat）\n")
    # 固定测试期间的系统默认语言为 zh，保证现有中文断言在任何系统语言下均可确定性通过
    with patch("i18n.detect_system_language", return_value="zh"):
        i18n.set_language("zh")
        test_log_parsing()
        test_log_discovery()
        test_trust_levels()
        test_rules()
        test_exclude_mutual_rules()
        test_language_rule()
        test_cache()
        test_db_lock_handling()
        test_cache_retention_and_fetch_priority()
        test_encounter_tracking()
        test_extract_json()
        test_decision_apis_and_bio_length()
        test_config_backup()
        test_rule_profiles()
        test_data_dir_properties()
        test_data_dir_migration()
        test_presence_osc_and_api_status()
        test_presence_rules_and_engine()
        test_mainwindow_tabs()
        test_presence_ui_overlay_and_demo()
        test_overlay_logic()
        test_rules_import_export()
        test_dark_theme_styles()
        test_pipeline()
        test_pipeline_exclusion()
        test_rule_change_overlay_refresh()
        test_plugins_and_placeholders()
        test_detail_mutuals_and_avatar()
    test_i18n()
    test_multilang_ui_layout()
    test_version_and_release_tools()
    test_updates_steamvr_usage_and_scroll_ui()
    test_mainwindow_keyboard_navigation()
    print("\n结果: %d 通过, %d 失败" % (PASS, FAIL))
    return FAIL == 0


if __name__ == "__main__":
    import sys
    sys.exit(0 if run() else 1)
