"""AI 规则匹配：支持通用大模型（OpenAI Chat Completions）与决策模型（OpenAI Decisions / TypeSafe System One）。

设计取舍：
  - OpenAI 兼容 Chat Completions（/chat/completions）：
    按 batch_size（默认 10 人）分块批量请求，整间房只发几次请求；
    某一块解析失败时自动降级为该块内逐人请求。
  - OpenAI Decisions API（/decisions，predicate 概率判断）与 TypeSafe System One API（/systemone，noul 概率判断）：
    决策模型不生成自然语言文本，而是对单个用户资料并行评估多个问题并直接返回 0~1 校准概率；
    因此多条 AI 规则开启时，会把同一位用户的多条未命中缓存规则合并到单次请求的 questions 中并行判断，
    输入 token 只计费一次，延迟极低；再按 decision_threshold（默认 0.5）判定是否命中。
  - 本地长度预筛：支持规则级的 min_bio_length（有效字数下限，不含空白），不满足的用户本地直接跳过，不调接口。
  - 结果缓存：按 (接口/模型 + 规则内容 + 用户id + 简介内容) 哈希缓存，bio 不变的用户不会重复计费；
    决策 API 缓存原始 probability，调整阈值或切换界面语言时无需重调接口即可即时生效。
"""
import hashlib
import json
import os
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime

import requests

from i18n import t
import rules as rules_mod


def _init_vt_mode():
    if sys.platform == "win32":
        try:
            import ctypes
            kernel32 = ctypes.windll.kernel32
            handle = kernel32.GetStdHandle(-11)
            mode = ctypes.c_ulong()
            if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
                kernel32.SetConsoleMode(handle, mode.value | 0x0004)
        except Exception:
            try:
                os.system("")
            except Exception:
                pass


_init_vt_mode()


def _format_usage_tokens(data):
    """从响应 usage 字段提取简洁的 token 用量摘要（兼容 Chat / Decisions / System One / OpenRouter）。"""
    if not isinstance(data, dict):
        return ""
    usage = data.get("usage")
    if not isinstance(usage, dict):
        return ""
    total = usage.get("total_tokens")
    in_tok = usage.get("input_tokens") if usage.get("input_tokens") is not None else usage.get("prompt_tokens")
    out_tok = usage.get("output_tokens") if usage.get("output_tokens") is not None else usage.get("completion_tokens")
    if isinstance(in_tok, int) and isinstance(out_tok, int):
        return "tokens=%d+%d" % (in_tok, out_tok) if out_tok else "tokens=%d" % in_tok
    if isinstance(total, int):
        return "tokens=%d" % total
    if isinstance(in_tok, int):
        return "tokens=%d" % in_tok
    return ""


def _log_ai_api(url, status_code=None, status_text=None, duration_ms=None,
                detail=None, is_error=False):
    """在控制台输出带时间戳和 ANSI 彩色的 AI API 请求日志（风格与 VRChat API 日志一致）。"""
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    time_str = f"\033[90m[{ts}]\033[0m"
    tag_str = "\033[1;95m[AI API]\033[0m"
    method_str = "\033[1;37mPOST\033[0m"
    url_str = f"\033[97m{url}\033[0m"

    if status_code == 200 and not is_error:
        status_fmt = f"\033[1;92m{status_text or '200 OK'}\033[0m"
    elif status_code == 429:
        status_fmt = f"\033[1;93m{status_text or '429 Too Many Requests'}\033[0m"
    elif status_code == 401:
        status_fmt = f"\033[1;91m{status_text or '401 Unauthorized'}\033[0m"
    elif status_code == 403:
        status_fmt = f"\033[1;91m{status_text or '403 Forbidden'}\033[0m"
    elif status_code == 404:
        status_fmt = f"\033[33m{status_text or '404 Not Found'}\033[0m"
    elif status_code and status_code >= 500:
        status_fmt = f"\033[1;91m{status_text or f'HTTP {status_code}'}\033[0m"
    elif status_code and not is_error:
        status_fmt = f"\033[1;93m{status_text or f'HTTP {status_code}'}\033[0m"
    elif status_text:
        status_fmt = f"\033[1;91m{status_text}\033[0m"
    elif status_code:
        status_fmt = f"\033[1;91mHTTP {status_code}\033[0m"
    else:
        status_fmt = "\033[90m---\033[0m"

    dur_str = ""
    if duration_ms is not None:
        if duration_ms < 500:
            dur_str = f" \033[90m({duration_ms:.0f}ms)\033[0m"
        elif duration_ms < 2000:
            dur_str = f" \033[33m({duration_ms:.0f}ms)\033[0m"
        else:
            dur_str = f" \033[91m({duration_ms:.0f}ms)\033[0m"

    detail_str = ""
    if detail:
        if status_code == 429:
            detail_str = f" \033[33m[{detail}]\033[0m"
        elif is_error or status_code in (401, 403) or (status_code and status_code >= 500):
            detail_str = f" \033[91m[{detail}]\033[0m"
        else:
            detail_str = f" \033[90m[{detail}]\033[0m"

    line = f"{time_str} {tag_str} {method_str} {url_str} \033[90m->\033[0m {status_fmt}{dur_str}{detail_str}"
    try:
        print(line, flush=True)
    except UnicodeEncodeError:
        enc = getattr(sys.stdout, "encoding", None) or "utf-8"
        print(line.encode(enc, errors="replace").decode(enc, errors="replace"), flush=True)
    except Exception:
        pass


API_OPENAI_CHAT = "openai_chat"
API_OPENAI_DECISIONS = "openai_decisions"
API_TYPESAFE_SYSTEMONE = "typesafe_systemone"
API_TYPES = (API_OPENAI_CHAT, API_OPENAI_DECISIONS, API_TYPESAFE_SYSTEMONE)
DECISION_API_TYPES = (API_OPENAI_DECISIONS, API_TYPESAFE_SYSTEMONE)

API_DEFAULTS = {
    API_OPENAI_CHAT: {
        "base_url": "https://api.openai.com/v1",
        "model": "gpt-4o-mini",
    },
    API_OPENAI_DECISIONS: {
        "base_url": "https://api.openai.com/v1",
        "model": "gpt-6-luna",
    },
    API_TYPESAFE_SYSTEMONE: {
        "base_url": "https://api.typesafe.ai/v1",
        "model": "jev-latest",
    },
}


class LLMNotConfigured(Exception):
    pass


def normalize_api_type(value):
    raw = str(value or "").strip().lower()
    return raw if raw in API_TYPES else API_OPENAI_CHAT


def normalize_threshold(value, default=0.5):
    try:
        v = float(value)
    except (TypeError, ValueError):
        return default
    return max(0.0, min(1.0, v))


def resolve_endpoint(base_url, suffix, alt_suffixes=()):
    """拼接接口路径，若 base_url 已包含目标后缀或完整端点后缀（如 OpenRouter 的 /decisions）则不重复追加。"""
    base = str(base_url or "").strip().rstrip("/")
    low = base.lower()
    sfx = "/" + str(suffix or "").lstrip("/")
    for cand in (sfx,) + tuple("/" + str(a).lstrip("/") for a in alt_suffixes):
        if low.endswith(cand.lower()):
            return base
    return base + sfx


def extract_json(text):
    """从模型输出中抠出第一个 JSON 对象（容忍 ```json 围栏和前后闲话）。"""
    text = re.sub(r"```(?:json)?", "", text or "")
    start = text.find("{")
    while start >= 0:
        try:
            obj, _ = json.JSONDecoder().raw_decode(text[start:])
            if isinstance(obj, dict):
                return obj
        except ValueError:
            pass
        start = text.find("{", start + 1)
    return None


def passes_bio_length(rule, user):
    """检查用户简介是否满足规则设置的最小有效字数（min_bio_length <= 0 表示不限）。"""
    try:
        min_len = max(0, int(getattr(rule, "min_bio_length", 0) or 0))
    except (TypeError, ValueError):
        min_len = 0
    if min_len <= 0:
        return True
    return rules_mod.bio_effective_length(user.get("bio", "")) >= min_len


def format_profile_for_decision(user):
    """将 VRChat 用户资料整理为简洁文本，作为决策 API 的 input / state。"""
    parts = []
    name = str(user.get("displayName") or "").strip()
    if name:
        parts.append("Display Name: " + name)
    pronouns = str(user.get("pronouns") or "").strip()
    if pronouns:
        parts.append("Pronouns: " + pronouns)
    bio = str(user.get("bio") or "").strip()
    if bio:
        parts.append("Bio:\n" + bio)
    else:
        parts.append("Bio: (empty)")
    links = [str(x).strip() for x in (user.get("bioLinks") or []) if str(x).strip()]
    if links:
        parts.append("Bio Links: " + ", ".join(links))
    return "\n".join(parts)


def _parse_probability(value, prefer_keys=("probability", "noul", "score", "value")):
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return max(0.0, min(1.0, float(value)))
    if isinstance(value, dict):
        for k in prefer_keys:
            v = value.get(k)
            if isinstance(v, bool):
                continue
            if isinstance(v, (int, float)):
                return max(0.0, min(1.0, float(v)))
    return None


def _parse_openai_decisions_answers(data):
    """解析 OpenAI Decisions API (/v1/decisions) 响应 -> {name: probability}。"""
    if not isinstance(data, dict):
        raise ValueError(t("llm.err.parse_failed"))
    answers = data.get("answers")
    out = {}
    if isinstance(answers, list):
        for item in answers:
            if not isinstance(item, dict) or not item.get("name"):
                continue
            prob = _parse_probability(item, prefer_keys=("probability", "score", "value"))
            if prob is not None:
                out[str(item["name"])] = prob
        return out
    if isinstance(answers, dict):
        for k, v in answers.items():
            prob = _parse_probability(v, prefer_keys=("probability", "score", "value"))
            if prob is not None:
                out[str(k)] = prob
        return out
    raise ValueError(t("llm.err.parse_failed"))


def _parse_typesafe_systemone_answers(data):
    """解析 TypeSafe System One API (/v1/systemone) 响应 -> {key: probability}。"""
    if not isinstance(data, dict):
        raise ValueError(t("llm.err.parse_failed"))
    answers = data.get("answers")
    out = {}
    if isinstance(answers, dict):
        for k, v in answers.items():
            prob = _parse_probability(v, prefer_keys=("noul", "probability", "score", "value"))
            if prob is not None:
                out[str(k)] = prob
        return out
    if isinstance(answers, list):
        for item in answers:
            if not isinstance(item, dict):
                continue
            key = item.get("name") or item.get("id")
            if not key:
                continue
            prob = _parse_probability(item, prefer_keys=("noul", "probability", "score", "value"))
            if prob is not None:
                out[str(key)] = prob
        return out
    raise ValueError(t("llm.err.parse_failed"))


def _decision_result(prob, threshold):
    pct = int(round(prob * 100))
    return {
        "match": bool(prob >= threshold),
        "reason": t("llm.decision_reason", pct=pct),
        "probability": round(prob, 4),
    }


def _extract_error_message(resp):
    """从错误响应体中提取最有用的可读错误信息（兼容 OpenAI / OpenRouter / TypeSafe 等格式）。"""
    text = (getattr(resp, "text", None) or "").strip()
    try:
        body = resp.json()
    except Exception:
        body = None
    if isinstance(body, dict):
        err = body.get("error")
        if isinstance(err, dict):
            msg = err.get("message") or err.get("detail") or err.get("type") or err.get("code")
            if msg:
                return str(msg).strip()[:220]
        elif isinstance(err, str) and err.strip():
            return err.strip()[:220]
        for key in ("message", "detail", "msg"):
            val = body.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()[:220]
    if text:
        return re.sub(r"\s+", " ", text)[:220]
    return "HTTP %s" % getattr(resp, "status_code", "?")


def test_ai_connection(api_type, base_url, api_key, model, timeout=20):
    """发送一次极简探测请求验证 AI 接口连通性、鉴权、模型与协议。

    成功返回 {"ok": True, "message": str, "duration_ms": float, "model": str, "url": str, ...}；
    失败抛出 RuntimeError（携带明确原因文本），并同样在控制台输出 [AI API] 日志。
    """
    atype = normalize_api_type(api_type)
    defaults = API_DEFAULTS[atype]
    key = str(api_key or "").strip()
    if not key:
        raise RuntimeError(t("llm.err.no_api_key"))

    raw_url = str(base_url or "").strip() or defaults["base_url"]
    if not re.match(r"^https?://", raw_url, re.IGNORECASE):
        raise RuntimeError(t("llm.test.err_bad_url", url=raw_url))

    mdl = str(model or "").strip() or defaults["model"]
    timeout_sec = max(5, min(60, int(timeout or 20)))
    headers = {
        "Authorization": "Bearer " + key,
        "Content-Type": "application/json",
    }

    if atype == API_OPENAI_CHAT:
        url = resolve_endpoint(raw_url, "/chat/completions")
        payload = {
            "model": mdl,
            "temperature": 0,
            "max_tokens": 16,
            "messages": [
                {"role": "user", "content": "Reply with OK."},
            ],
        }
    elif atype == API_OPENAI_DECISIONS:
        url = resolve_endpoint(raw_url, "/decisions")
        payload = {
            "model": mdl,
            "input": "I love VRChat photography and making worlds.",
            "questions": [
                {
                    "type": "predicate",
                    "name": "ping",
                    "instructions": "Does this text mention photography?",
                }
            ],
        }
    else:
        url = resolve_endpoint(raw_url, "/systemone", alt_suffixes=("/decisions",))
        payload = {
            "model": mdl,
            "state": "I love VRChat photography and making worlds.",
            "questions": {
                "ping": {
                    "type": "noul",
                    "instructions": "Does this text mention photography?",
                }
            },
        }

    t0 = time.perf_counter()
    try:
        resp = requests.post(url, headers=headers, json=payload, timeout=timeout_sec)
        duration_ms = (time.perf_counter() - t0) * 1000
    except requests.Timeout as exc:
        duration_ms = (time.perf_counter() - t0) * 1000
        _log_ai_api(
            url, status_text=t("api.err.network_generic"), duration_ms=duration_ms,
            detail=f"test | {mdl} | timeout {timeout_sec}s", is_error=True,
        )
        raise RuntimeError(t("llm.test.err_timeout", sec=timeout_sec, url=url)) from exc
    except requests.RequestException as exc:
        duration_ms = (time.perf_counter() - t0) * 1000
        _log_ai_api(
            url, status_text=t("api.err.network_generic"), duration_ms=duration_ms,
            detail=f"test | {mdl} | {exc}", is_error=True,
        )
        raise RuntimeError(t("llm.test.err_network", url=url, err=str(exc))) from exc

    if resp.status_code != 200:
        err_msg = _extract_error_message(resp)
        _log_ai_api(
            url, status_code=resp.status_code, duration_ms=duration_ms,
            detail=f"test | {mdl} | {err_msg}", is_error=True,
        )
        code = resp.status_code
        if code in (401, 403):
            raise RuntimeError(t("llm.test.err_auth", code=code, msg=err_msg))
        if code == 404:
            raise RuntimeError(t("llm.test.err_not_found", url=url, msg=err_msg))
        if code in (400, 422):
            raise RuntimeError(t("llm.test.err_bad_request", code=code, msg=err_msg))
        if code == 429:
            raise RuntimeError(t("llm.test.err_rate_limit", msg=err_msg))
        raise RuntimeError(t("llm.test.err_http", code=code, msg=err_msg))

    try:
        data = resp.json()
    except Exception as exc:
        snippet = re.sub(r"\s+", " ", (resp.text or "").strip())[:160]
        _log_ai_api(
            url, status_code=200, status_text=t("api.log.non_json_status"), duration_ms=duration_ms,
            detail=f"test | {mdl} | {snippet}", is_error=True,
        )
        raise RuntimeError(t("llm.test.err_non_json", snippet=snippet or "(empty)")) from exc

    resp_model = str(data.get("model") or mdl) if isinstance(data, dict) else mdl
    tok = _format_usage_tokens(data)

    if atype == API_OPENAI_CHAT:
        try:
            choices = data["choices"]
            if not isinstance(choices, list) or not choices:
                raise ValueError("empty choices")
            _ = choices[0]["message"]["content"]
        except Exception as exc:
            _log_ai_api(
                url, status_code=200, status_text=t("llm.err.parse_failed"), duration_ms=duration_ms,
                detail=f"test | {mdl} | {exc}", is_error=True,
            )
            raise RuntimeError(t("llm.test.err_bad_schema", protocol="Chat Completions", detail=str(exc))) from exc
        detail_parts = ["test", resp_model, "ok"]
        if tok:
            detail_parts.append(tok)
        _log_ai_api(url, status_code=200, duration_ms=duration_ms, detail=" | ".join(detail_parts))
        return {
            "ok": True,
            "url": url,
            "model": resp_model,
            "duration_ms": duration_ms,
            "message": t("llm.test.ok_chat", ms=int(round(duration_ms)), model=resp_model),
        }

    parser = _parse_openai_decisions_answers if atype == API_OPENAI_DECISIONS else _parse_typesafe_systemone_answers
    proto_label = "OpenAI Decisions" if atype == API_OPENAI_DECISIONS else "TypeSafe System One"
    try:
        probs = parser(data)
        prob = probs.get("ping")
        if prob is None:
            raise ValueError("missing 'ping' answer")
    except Exception as exc:
        _log_ai_api(
            url, status_code=200, status_text=t("llm.err.parse_failed"), duration_ms=duration_ms,
            detail=f"test | {mdl} | {exc}", is_error=True,
        )
        raise RuntimeError(t("llm.test.err_bad_schema", protocol=proto_label, detail=str(exc))) from exc

    pct = int(round(prob * 100))
    detail_parts = ["test", resp_model, f"ping={pct}%"]
    if tok:
        detail_parts.append(tok)
    _log_ai_api(url, status_code=200, duration_ms=duration_ms, detail=" | ".join(detail_parts))
    return {
        "ok": True,
        "url": url,
        "model": resp_model,
        "probability": round(prob, 4),
        "duration_ms": duration_ms,
        "message": t("llm.test.ok_decision", ms=int(round(duration_ms)), model=resp_model, pct=pct),
    }


class LLMMatcher:
    def __init__(self, config, cache):
        self.config = config
        self.cache = cache
        self.result_cache_max = int(config.get("llm", "result_cache_max", default=10000) or 10000)
        conc = max(1, int(config.get("llm", "concurrency", default=2) or 2))
        self._limit_concurrency = conc
        self._limit_lock = threading.Semaphore(conc)
        self._sem_guard = threading.Lock()

    @property
    def configured(self):
        return bool((self.config.get("llm", "api_key", default="") or "").strip())

    @property
    def api_type(self):
        return normalize_api_type(self.config.get("llm", "api_type", default=API_OPENAI_CHAT))

    @property
    def is_decision_api(self):
        return self.api_type in DECISION_API_TYPES

    def _get_concurrency(self):
        conc = max(1, int(self.config.get("llm", "concurrency", default=2) or 2))
        with self._sem_guard:
            if conc != self._limit_concurrency:
                self._limit_concurrency = conc
                self._limit_lock = threading.Semaphore(conc)
            return conc, self._limit_lock

    def _get_cache_max(self):
        try:
            val = int(self.config.get("llm", "result_cache_max", default=self.result_cache_max) or self.result_cache_max)
            return max(1, val)
        except (TypeError, ValueError):
            return self.result_cache_max

    def _get_threshold(self):
        return normalize_threshold(self.config.get("llm", "decision_threshold", default=0.5), default=0.5)

    def _get_endpoint_config(self, api_type=None):
        atype = normalize_api_type(api_type or self.api_type)
        defaults = API_DEFAULTS[atype]
        base_url = (self.config.get("llm", "base_url", default="") or "").strip() or defaults["base_url"]
        model = (self.config.get("llm", "model", default="") or "").strip() or defaults["model"]
        timeout = int(self.config.get("llm", "timeout_seconds", default=90) or 90)
        api_key = (self.config.get("llm", "api_key", default="") or "").strip()
        return atype, base_url, model, timeout, api_key

    def _cache_key(self, rule, user, api_type=None, model=None):
        atype = normalize_api_type(api_type or self.api_type)
        bio = json.dumps(
            [user.get("displayName"), user.get("bio"), user.get("bioLinks")],
            ensure_ascii=False,
        )
        digest = hashlib.sha256(bio.encode("utf-8")).hexdigest()[:16]
        rhash = rules_mod.rule_hash(rule)
        uid = user.get("user_id", "")
        if atype == API_OPENAI_CHAT:
            return "%s|%s|%s" % (rhash, uid, digest)
        mdl = (model if model is not None else self._get_endpoint_config(atype)[2]) or ""
        return "%s|%s|%s|%s|%s" % (atype, mdl, rhash, uid, digest)

    def _hydrate_cached(self, cached, api_type, threshold):
        if not isinstance(cached, dict):
            return cached
        if api_type in DECISION_API_TYPES:
            prob = _parse_probability(cached.get("probability"))
            if prob is not None:
                return _decision_result(prob, threshold)
        return dict(cached)

    def match_rule(self, rule, users, progress=None):
        """对一组用户执行一条 AI 规则。

        users: [{user_id, displayName, bio, bioLinks, ...}]
        返回 {user_id: {"match": bool, "reason": str, ...}}；未配置 API Key 时抛 LLMNotConfigured。
        不满足 rule.min_bio_length 的用户直接本地判定不命中，不调用远端接口。
        """
        if not self.configured:
            raise LLMNotConfigured(t("llm.err.no_api_key"))

        atype = self.api_type
        if atype in DECISION_API_TYPES:
            by_rule = self.match_rules([rule], users, progress=progress)
            return by_rule.get(rule.id, {})

        results = {}
        pending = []
        pending_keys = {}
        for user in users:
            uid = user["user_id"]
            if not passes_bio_length(rule, user):
                results[uid] = {"match": False, "reason": ""}
                continue
            key = self._cache_key(rule, user, api_type=atype)
            cached = self.cache.get_llm(key)
            if cached is not None:
                results[uid] = cached
            else:
                pending.append(user)
                pending_keys[uid] = key

        if not pending:
            return results

        batch_size = max(1, int(self.config.get("llm", "batch_size", default=10) or 10))
        chunks = [pending[i : i + batch_size] for i in range(0, len(pending), batch_size)]
        total_done = 0
        concurrency, sem = self._get_concurrency()
        cache_max = self._get_cache_max()

        def work(chunk):
            with sem:
                return self._match_chunk_with_fallback(rule, chunk)

        with ThreadPoolExecutor(max_workers=min(len(chunks), concurrency)) as pool:
            futures = {pool.submit(work, chunk): chunk for chunk in chunks}
            for future in as_completed(futures):
                chunk_results = future.result()
                for user_id, res in chunk_results.items():
                    no_cache = bool(res.pop("_no_cache", False)) if isinstance(res, dict) else False
                    results[user_id] = res
                    key = pending_keys.get(user_id)
                    if key and not no_cache:
                        # 结果落库：同一段简介 + 同一条规则下次不再花钱重调
                        self.cache.put_llm(key, res, max_count=cache_max)
                total_done += len(chunk_results)
                if progress:
                    progress(total_done, len(pending))

        return results

    def match_rules(self, rules_list, users, progress=None):
        """对一组用户执行多条 AI 规则，返回 {rule.id: {user_id: result}}。

        - 通用大模型（openai_chat）：逐条规则按用户分批调用 match_rule。
        - 决策模型（openai_decisions / typesafe_systemone）：
          先按每条规则各自的 min_bio_length 预筛并查缓存；
          对同一位用户的多条未命中缓存规则合并到单次请求的 questions 中并行评估，显著降低延迟与输入 token 费用。
        """
        if not self.configured:
            raise LLMNotConfigured(t("llm.err.no_api_key"))

        atype, _base_url, model, _timeout, _api_key = self._get_endpoint_config()
        if atype == API_OPENAI_CHAT:
            all_results = {}
            for rule in rules_list:
                all_results[rule.id] = self.match_rule(rule, users, progress=progress)
            return all_results

        threshold = self._get_threshold()
        all_results = {r.id: {} for r in rules_list}
        user_by_id = {}
        pending_by_uid = {}       # uid -> [rule, ...]
        pending_keys = {}         # (rule.id, uid) -> cache_key

        for user in users:
            uid = user["user_id"]
            user_by_id[uid] = user
            for rule in rules_list:
                if not passes_bio_length(rule, user):
                    all_results[rule.id][uid] = {"match": False, "reason": ""}
                    continue
                key = self._cache_key(rule, user, api_type=atype, model=model)
                cached = self.cache.get_llm(key)
                if cached is not None:
                    all_results[rule.id][uid] = self._hydrate_cached(cached, atype, threshold)
                else:
                    pending_by_uid.setdefault(uid, []).append(rule)
                    pending_keys[(rule.id, uid)] = key

        if not pending_by_uid:
            return all_results

        concurrency, sem = self._get_concurrency()
        cache_max = self._get_cache_max()
        pending_items = list(pending_by_uid.items())
        total_pending = len(pending_items)
        total_done = 0

        def work(uid, u_rules):
            user = user_by_id[uid]
            with sem:
                return uid, self._match_decision_user_with_fallback(u_rules, user, atype, threshold)

        with ThreadPoolExecutor(max_workers=min(total_pending, concurrency)) as pool:
            futures = [pool.submit(work, uid, u_rules) for uid, u_rules in pending_items]
            for future in as_completed(futures):
                uid, rule_res_map = future.result()
                for rid, res in rule_res_map.items():
                    no_cache = bool(res.pop("_no_cache", False)) if isinstance(res, dict) else False
                    all_results[rid][uid] = res
                    key = pending_keys.get((rid, uid))
                    if key and not no_cache:
                        self.cache.put_llm(key, res, max_count=cache_max)
                total_done += 1
                if progress:
                    progress(total_done, total_pending)

        return all_results

    # ---- OpenAI Chat Completions ----

    def _match_chunk_with_fallback(self, rule, chunk):
        try:
            return self._match_chunk(rule, chunk)
        except Exception:
            results = {}
            for user in chunk:
                try:
                    results.update(self._match_chunk(rule, [user]))
                except Exception:
                    results[user["user_id"]] = {
                        "match": False,
                        "reason": t("llm.err.request_failed"),
                        "_no_cache": True,
                    }
            return results

    def _match_chunk(self, rule, chunk):
        _, base_url, model, timeout, api_key = self._get_endpoint_config(API_OPENAI_CHAT)
        url = resolve_endpoint(base_url, "/chat/completions")

        user_list = [
            {
                "id": u.get("user_id", ""),
                "name": u.get("displayName", ""),
                "bio": u.get("bio", ""),
                "links": u.get("bioLinks") or [],
            }
            for u in chunk
        ]
        schema = '{"results": [{"id": "<user_id>", "match": true, "reason": "<short reason>"}]}'
        system = t("llm.system_prompt", schema=schema)
        user_content = t(
            "llm.user_prompt",
            rule=rule.prompt,
            users=json.dumps(user_list, ensure_ascii=False),
        )

        t0 = time.perf_counter()
        try:
            resp = requests.post(
                url,
                headers={"Authorization": "Bearer " + api_key, "Content-Type": "application/json"},
                json={
                    "model": model,
                    "temperature": 0,
                    "messages": [
                        {"role": "system", "content": system},
                        {"role": "user", "content": user_content},
                    ],
                },
                timeout=timeout,
            )
            duration_ms = (time.perf_counter() - t0) * 1000
        except requests.RequestException as exc:
            duration_ms = (time.perf_counter() - t0) * 1000
            _log_ai_api(
                url, status_text=t("api.err.network_generic"), duration_ms=duration_ms,
                detail=f"{model} | rule={rule.name} | users={len(chunk)} | {exc}", is_error=True,
            )
            raise

        if resp.status_code != 200:
            snippet = (resp.text or "").strip().replace("\n", " ")[:180]
            _log_ai_api(
                url, status_code=resp.status_code, duration_ms=duration_ms,
                detail=f"{model} | rule={rule.name} | users={len(chunk)} | {snippet}", is_error=True,
            )
            raise RuntimeError("LLM HTTP %s: %s" % (resp.status_code, resp.text[:200]))

        try:
            data = resp.json()
            content = data["choices"][0]["message"]["content"]
        except Exception as exc:
            _log_ai_api(
                url, status_code=200, status_text=t("api.log.non_json_status"), duration_ms=duration_ms,
                detail=f"{model} | rule={rule.name} | {exc}", is_error=True,
            )
            raise ValueError(t("llm.err.parse_failed")) from exc

        parsed = extract_json(content)
        if not parsed or not isinstance(parsed.get("results"), list):
            _log_ai_api(
                url, status_code=200, status_text=t("llm.err.parse_failed"), duration_ms=duration_ms,
                detail=f"{model} | rule={rule.name} | users={len(chunk)}", is_error=True,
            )
            raise ValueError(t("llm.err.parse_failed"))

        results = {}
        by_id = {}
        for item in parsed["results"]:
            if isinstance(item, dict) and "id" in item:
                by_id[str(item["id"])] = item
        matched_cnt = 0
        for user in chunk:
            uid = user["user_id"]
            item = by_id.get(uid)
            if item is None:
                results[uid] = {"match": False, "reason": t("llm.err.user_missing"), "_no_cache": True}
            else:
                is_match = bool(item.get("match"))
                if is_match:
                    matched_cnt += 1
                results[uid] = {
                    "match": is_match,
                    "reason": str(item.get("reason", ""))[:120],
                }

        detail_parts = [model, f"rule={rule.name}", f"users={len(chunk)}", f"matched={matched_cnt}"]
        tok = _format_usage_tokens(data)
        if tok:
            detail_parts.append(tok)
        _log_ai_api(url, status_code=200, duration_ms=duration_ms, detail=" | ".join(detail_parts))
        return results

    # ---- Decision APIs (OpenAI Decisions / TypeSafe System One) ----

    def _match_decision_user_with_fallback(self, rules_list, user, api_type, threshold):
        try:
            return self._match_decision_user(rules_list, user, api_type, threshold)
        except Exception:
            if len(rules_list) <= 1:
                return {
                    r.id: {
                        "match": False,
                        "reason": t("llm.err.request_failed"),
                        "_no_cache": True,
                    }
                    for r in rules_list
                }
            out = {}
            for rule in rules_list:
                try:
                    out.update(self._match_decision_user([rule], user, api_type, threshold))
                except Exception:
                    out[rule.id] = {
                        "match": False,
                        "reason": t("llm.err.request_failed"),
                        "_no_cache": True,
                    }
            return out

    def _match_decision_user(self, rules_list, user, api_type, threshold):
        atype, base_url, model, timeout, api_key = self._get_endpoint_config(api_type)
        profile_text = format_profile_for_decision(user)
        headers = {
            "Authorization": "Bearer " + api_key,
            "Content-Type": "application/json",
        }
        q_map = [("q%d" % i, rule) for i, rule in enumerate(rules_list)]
        uname = str(user.get("displayName") or user.get("user_id") or "").strip()

        if atype == API_OPENAI_DECISIONS:
            url = resolve_endpoint(base_url, "/decisions")
            payload = {
                "model": model,
                "input": profile_text,
                "questions": [
                    {
                        "type": "predicate",
                        "name": qkey,
                        "instructions": t("llm.decision_instruction", rule=rule.prompt),
                    }
                    for qkey, rule in q_map
                ],
            }
            parser = _parse_openai_decisions_answers
            err_prefix = "Decision API"
        elif atype == API_TYPESAFE_SYSTEMONE:
            url = resolve_endpoint(base_url, "/systemone", alt_suffixes=("/decisions",))
            payload = {
                "model": model,
                "state": profile_text,
                "questions": {
                    qkey: {
                        "type": "noul",
                        "instructions": t("llm.decision_instruction", rule=rule.prompt),
                    }
                    for qkey, rule in q_map
                },
            }
            parser = _parse_typesafe_systemone_answers
            err_prefix = "System One API"
        else:
            raise ValueError("Unsupported decision API type: %s" % atype)

        t0 = time.perf_counter()
        try:
            resp = requests.post(url, headers=headers, json=payload, timeout=timeout)
            duration_ms = (time.perf_counter() - t0) * 1000
        except requests.RequestException as exc:
            duration_ms = (time.perf_counter() - t0) * 1000
            _log_ai_api(
                url, status_text=t("api.err.network_generic"), duration_ms=duration_ms,
                detail=f"{model} | user={uname} | rules={len(q_map)} | {exc}", is_error=True,
            )
            raise

        if resp.status_code != 200:
            snippet = (resp.text or "").strip().replace("\n", " ")[:180]
            _log_ai_api(
                url, status_code=resp.status_code, duration_ms=duration_ms,
                detail=f"{model} | user={uname} | rules={len(q_map)} | {snippet}", is_error=True,
            )
            raise RuntimeError("%s HTTP %s: %s" % (err_prefix, resp.status_code, resp.text[:200]))

        try:
            data = resp.json()
            probs = parser(data)
        except Exception as exc:
            _log_ai_api(
                url, status_code=200, status_text=t("llm.err.parse_failed"), duration_ms=duration_ms,
                detail=f"{model} | user={uname} | {exc}", is_error=True,
            )
            raise

        results = {}
        summary_items = []
        for qkey, rule in q_map:
            prob = probs.get(qkey)
            if prob is None:
                results[rule.id] = {
                    "match": False,
                    "reason": t("llm.err.user_missing"),
                    "_no_cache": True,
                }
                summary_items.append(f"{rule.name}=?")
            else:
                res = _decision_result(prob, threshold)
                results[rule.id] = res
                mark = "Y" if res["match"] else "N"
                summary_items.append(f"{rule.name}={int(round(prob * 100))}%({mark})")

        detail_parts = [model, f"user={uname}", ", ".join(summary_items)]
        tok = _format_usage_tokens(data)
        if tok:
            detail_parts.append(tok)
        _log_ai_api(url, status_code=200, duration_ms=duration_ms, detail=" | ".join(detail_parts))
        return results
