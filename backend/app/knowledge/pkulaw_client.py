"""北大法宝 MCP 网关客户端（T-15A / KB-04）

协议：MCP Streamable HTTP（JSON-RPC 2.0，无状态网关，SSE 响应）
- 端点：`{pkulaw_gateway_base}{pkulaw_endpoint}`（默认综合检索聚合端点 `/mcp-law-agg/mcp`）
- 鉴权：`Authorization: Bearer <PKULAW_TOKEN>`
- 返回：`result.content[].text` 为 Markdown/纯文本（解析见 `pkulaw_ingest.py`）

护栏（SPEC SEC-04 / 铁律⑥）：
- 开关：`PKULAW_ENABLED=false` 时直接 `PKULAW_DISABLED`，不发外部请求
- 预算：Redis 日计数器 `zjl:pkulaw:calls:{YYYYMMDD}`，超限 `PKULAW_BUDGET_EXCEEDED`
- 缓存：Redis `zjl:pkulaw:cache:{sha256(tool+args)}`，命中不计预算
- 熔断：复用服务级熔断器（Redis 共享，`zjl:cb:pkulaw:*`），打开时 `PKULAW_CIRCUIT_OPEN`
- 涉密：`sensitivity="secret"` 且 `PKULAW_SECRET_CASE_BLOCK=true` → `PKULAW_SECRET_BLOCKED`
- 审计：每次调用写结构化日志 `pkulaw_call`（不记录 Token 与案卷正文）
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
from datetime import datetime
from typing import Any

import httpx
import structlog

from backend.app.core.config import get_settings
from backend.app.core.utils import DomainError
from backend.app.security.circuit_breaker import CircuitOpenError, get_breaker

logger = structlog.get_logger(__name__)

PROTOCOL_VERSION = "2025-03-26"
BREAKER_NAME = "pkulaw"
TOOLS_CACHE_KEY = "zjl:pkulaw:tools"
TOOLS_CACHE_TTL = 86400

# 0 积分工具：不占日预算
FREE_TOOLS = frozenset({"get_points_balance", "get_points_usage", "list_entitlements", "submit_feedback"})
# 上游/网络类错误才计入熔断（参数错误等业务错误不计）
BREAKER_FAILURE_CODES = frozenset(
    {"PKULAW_TIMEOUT", "PKULAW_UNAVAILABLE", "PKULAW_UPSTREAM_ERROR", "PKULAW_EMPTY_RESULT"}
)


class PkulawError(DomainError):
    """北大法宝网关调用失败（显式失败，不静默降级为本地数据）"""

    def __init__(self, message: str, code: str = "PKULAW_ERROR", details: Any = None):
        super().__init__(message, code=code, details=details)


def _today() -> str:
    return datetime.now().strftime("%Y%m%d")


class PkulawClient:
    """北大法宝 MCP 客户端（同步 httpx）"""

    def __init__(
        self,
        settings: Any = None,
        transport: httpx.BaseTransport | None = None,
        redis_client: Any = None,
    ):
        self.settings = settings or get_settings()
        self._transport = transport
        self._redis_client = redis_client
        self._http: httpx.Client | None = None
        self._initialized = False
        self._tools: list[str] | None = None
        self._mem_calls: dict[str, int] = {}
        self._lock = threading.Lock()

    # ---------- 基础 ----------

    @property
    def enabled(self) -> bool:
        return bool(self.settings.pkulaw_enabled and self.settings.pkulaw_token)

    def _ensure_enabled(self) -> None:
        if not self.enabled:
            raise PkulawError("北大法宝未启用（PKULAW_ENABLED/PKULAW_TOKEN）", code="PKULAW_DISABLED")

    def _redis(self) -> Any:
        if self._redis_client is not None:
            return self._redis_client
        from backend.app.security.redis_client import get_redis

        return get_redis()

    def _url(self) -> str:
        base = (self.settings.pkulaw_gateway_base or "").rstrip("/")
        endpoint = (self.settings.pkulaw_endpoint or "").strip("/")
        return f"{base}/{endpoint}"

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.settings.pkulaw_token}",
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": PROTOCOL_VERSION,
        }

    def _client(self) -> httpx.Client:
        if self._http is None:
            kwargs: dict[str, Any] = {"timeout": float(self.settings.pkulaw_timeout_seconds)}
            if self._transport is not None:
                kwargs["transport"] = self._transport
            self._http = httpx.Client(**kwargs)
        return self._http

    def close(self) -> None:
        if self._http is not None:
            self._http.close()
            self._http = None

    # ---------- 协议层 ----------

    @staticmethod
    def _parse_events(resp: httpx.Response) -> list[dict]:
        ct = resp.headers.get("content-type", "")
        if "text/event-stream" in ct:
            events: list[dict] = []
            for line in resp.text.splitlines():
                if line.startswith("data:"):
                    raw = line[5:].strip()
                    if not raw:
                        continue
                    try:
                        events.append(json.loads(raw))
                    except json.JSONDecodeError:
                        continue
            return events
        try:
            data = resp.json()
        except ValueError as e:
            raise PkulawError(
                "北大法宝网关返回非 JSON 内容", code="PKULAW_BAD_RESPONSE", details=resp.text[:200]
            ) from e
        return data if isinstance(data, list) else [data]

    def _post(self, payload: dict, *, expect_response: bool = True) -> list[dict]:
        try:
            resp = self._client().post(self._url(), headers=self._headers(), json=payload)
        except httpx.TimeoutException as e:
            raise PkulawError("北大法宝网关超时", code="PKULAW_TIMEOUT") from e
        except httpx.HTTPError as e:
            raise PkulawError("北大法宝网关不可用", code="PKULAW_UNAVAILABLE", details=str(e)[:200]) from e

        status = resp.status_code
        if status == 401:
            raise PkulawError("北大法宝 Token 无效或已过期", code="PKULAW_UNAUTHORIZED")
        if status == 402:
            raise PkulawError("北大法宝积分不足（402）", code="PKULAW_QUOTA_EXCEEDED")
        if status == 403:
            raise PkulawError("北大法宝拒绝访问：服务未开通或无权限（403）", code="PKULAW_FORBIDDEN")
        if status == 429:
            raise PkulawError("北大法宝限流（429）", code="PKULAW_RATE_LIMITED")
        if status >= 500:
            raise PkulawError(f"北大法宝网关异常（{status}）", code="PKULAW_UPSTREAM_ERROR", details=resp.text[:200])
        if status >= 400:
            raise PkulawError(f"北大法宝请求错误（{status}）", code="PKULAW_HTTP_ERROR", details=resp.text[:300])
        if not expect_response or status == 202 or not resp.content:
            return []
        return self._parse_events(resp)

    @staticmethod
    def _pick_result(events: list[dict]) -> dict:
        for ev in events:
            if not isinstance(ev, dict):
                continue
            if ev.get("error"):
                err = ev["error"]
                msg = err.get("message") if isinstance(err, dict) else str(err)
                raise PkulawError(f"北大法宝 RPC 错误：{msg}", code="PKULAW_RPC_ERROR", details=err)
            if "result" in ev:
                return ev["result"] or {}
        raise PkulawError("北大法宝网关未返回结果", code="PKULAW_BAD_RESPONSE")

    @staticmethod
    def _extract_text(result: dict) -> str:
        parts = []
        for item in result.get("content") or []:
            if isinstance(item, dict) and isinstance(item.get("text"), str):
                parts.append(item["text"])
        return "\n".join(parts).strip()

    def _initialize(self) -> None:
        if self._initialized:
            return
        self._post(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {},
                    "clientInfo": {"name": "zjl-law-platform", "version": "1.0"},
                },
            }
        )
        self._post({"jsonrpc": "2.0", "method": "notifications/initialized"}, expect_response=False)
        self._initialized = True

    def list_tools(self, *, force: bool = False) -> list[str]:
        """工具清单（内存 + Redis 缓存 1 天）"""
        self._ensure_enabled()
        if self._tools is not None and not force:
            return self._tools
        if not force:
            try:
                cached = self._redis().get(TOOLS_CACHE_KEY)
                if cached:
                    self._tools = json.loads(cached)
                    return self._tools
            except Exception:  # noqa: BLE001, S110 缓存不可用则直连
                pass
        self._initialize()
        result = self._pick_result(self._post({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}))
        tools = result.get("tools") or []
        names = [t.get("name") for t in tools if isinstance(t, dict) and t.get("name")]
        self._tools = names
        try:
            self._redis().set(TOOLS_CACHE_KEY, json.dumps(names, ensure_ascii=False), ex=TOOLS_CACHE_TTL)
        except Exception:  # noqa: BLE001, S110
            pass
        return names

    # ---------- 护栏 ----------

    def _consume_budget(self) -> None:
        budget = int(self.settings.pkulaw_daily_call_budget or 0)
        if budget <= 0:
            return
        day = _today()
        key = f"zjl:pkulaw:calls:{day}"
        try:
            r = self._redis()
            n = int(r.incr(key))
            r.expire(key, 2 * 86400)
        except Exception:  # noqa: BLE001 Redis 不可用时退回进程内计数
            with self._lock:
                n = self._mem_calls.get(day, 0) + 1
                self._mem_calls[day] = n
        if n > budget:
            raise PkulawError(f"北大法宝日调用预算已用尽（{budget} 次/日）", code="PKULAW_BUDGET_EXCEEDED")

    @staticmethod
    def _cache_key(tool: str, args: dict) -> str:
        raw = json.dumps({"tool": tool, "args": args}, ensure_ascii=False, sort_keys=True, default=str)
        return "zjl:pkulaw:cache:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def _cache_get(self, key: str) -> str | None:
        try:
            val = self._redis().get(key)
            return val if isinstance(val, str) else None
        except Exception:  # noqa: BLE001, S110
            return None

    def _cache_set(self, key: str, value: str) -> None:
        try:
            self._redis().set(key, value, ex=int(self.settings.pkulaw_cache_ttl_seconds))
        except Exception:  # noqa: BLE001, S110
            pass

    # ---------- 核心调用 ----------

    def call_tool(
        self,
        name: str,
        arguments: dict | None = None,
        *,
        sensitivity: str = "internal",
        use_cache: bool = True,
    ) -> str:
        """调用北大法宝工具，返回文本结果（显式失败，不静默降级）"""
        self._ensure_enabled()
        if sensitivity == "secret" and self.settings.pkulaw_secret_case_block:
            raise PkulawError("涉密案件禁止调用公域数据源（铁律⑥）", code="PKULAW_SECRET_BLOCKED")

        args = {k: v for k, v in (arguments or {}).items() if v is not None}
        cache_key = self._cache_key(name, args)
        if use_cache:
            cached = self._cache_get(cache_key)
            if cached is not None:
                logger.info("pkulaw_call", tool=name, cached=True, ok=True)
                return cached

        breaker = get_breaker(BREAKER_NAME)
        try:
            breaker.check(BREAKER_NAME)
        except CircuitOpenError as e:
            raise PkulawError("北大法宝网关熔断中，降级本地知识库", code="PKULAW_CIRCUIT_OPEN") from e

        if name not in FREE_TOOLS:
            self._consume_budget()

        started = time.perf_counter()
        try:
            self._initialize()
            if self._tools is None:
                try:
                    self.list_tools()
                except PkulawError:
                    self._tools = []  # 清单拉取失败不阻塞调用（调用本身会暴露上游问题）
            if self._tools and name not in self._tools:
                raise PkulawError(f"北大法宝网关不存在工具：{name}", code="PKULAW_TOOL_MISSING")

            events = self._post(
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {"name": name, "arguments": args},
                }
            )
            result = self._pick_result(events)
            text = self._extract_text(result)
            if result.get("isError"):
                raise PkulawError(f"北大法宝工具 {name} 返回错误：{text[:300]}", code="PKULAW_TOOL_ERROR")
            if not text:
                raise PkulawError(f"北大法宝工具 {name} 返回空结果", code="PKULAW_EMPTY_RESULT")
        except PkulawError as e:
            if e.code in BREAKER_FAILURE_CODES:
                breaker.record_failure(BREAKER_NAME)
            logger.warning("pkulaw_call", tool=name, cached=False, ok=False, error=e.code)
            raise
        except Exception as e:  # noqa: BLE001 未预期异常同样显式失败
            breaker.record_failure(BREAKER_NAME)
            logger.warning("pkulaw_call", tool=name, cached=False, ok=False, error=type(e).__name__)
            raise PkulawError(f"北大法宝调用异常：{type(e).__name__}", code="PKULAW_UNAVAILABLE") from e

        breaker.record_success()
        logger.info(
            "pkulaw_call", tool=name, cached=False, ok=True, duration_ms=int((time.perf_counter() - started) * 1000)
        )
        if use_cache:
            self._cache_set(cache_key, text)
        return text

    # ---------- 业务便捷方法 ----------

    def search_law_articles_by_keyword(self, fulltext: str, *, sensitivity: str = "internal", **opts: Any) -> str:
        return self.call_tool("search_law_articles_by_keyword", {"fulltext": fulltext, **opts}, sensitivity=sensitivity)

    def search_law_articles(self, query_text: str, *, sensitivity: str = "internal", **opts: Any) -> str:
        return self.call_tool("search_law_articles", {"query_text": query_text, **opts}, sensitivity=sensitivity)

    def get_law_article(self, law_title: str, article_number: str, *, sensitivity: str = "internal") -> str:
        return self.call_tool(
            "get_law_article",
            {"law_title": law_title, "article_number": article_number},
            sensitivity=sensitivity,
        )

    def get_law_articles_by_range(
        self, law_title: str, start_article_number: str, end_article_number: str, *, sensitivity: str = "internal"
    ) -> str:
        return self.call_tool(
            "get_law_articles_by_range",
            {
                "law_title": law_title,
                "start_article_number": start_article_number,
                "end_article_number": end_article_number,
            },
            sensitivity=sensitivity,
        )

    def list_law_versions(self, law_title: str, *, sensitivity: str = "internal") -> str:
        return self.call_tool("list_law_versions", {"law_title": law_title}, sensitivity=sensitivity)

    def get_law_article_history(
        self, law_title: str, article_number: str, as_of: str | None = None, *, sensitivity: str = "internal"
    ) -> str:
        return self.call_tool(
            "get_law_article_history",
            {"law_title": law_title, "article_number": article_number, "as_of": as_of},
            sensitivity=sensitivity,
        )

    def search_cases_by_keyword(self, *, sensitivity: str = "internal", **opts: Any) -> str:
        return self.call_tool("search_cases_by_keyword", opts, sensitivity=sensitivity)

    def search_cases(self, text: str, *, sensitivity: str = "internal", **opts: Any) -> str:
        return self.call_tool("search_cases", {"text": text, **opts}, sensitivity=sensitivity)

    def recognize_law_citations(self, text: str, *, sensitivity: str = "internal") -> str:
        return self.call_tool("recognize_law_citations", {"text": text}, sensitivity=sensitivity)

    def verify_law_citations(
        self,
        user_law: list[str] | None = None,
        answer_law: list[str] | None = None,
        prompt: str = "",
        *,
        sensitivity: str = "internal",
    ) -> str:
        args: dict[str, Any] = {"user_law": user_law or [], "answer_law": answer_law or []}
        if prompt:
            args["prompt"] = prompt
        return self.call_tool("verify_law_citations", args, sensitivity=sensitivity)

    def recognize_case_numbers(self, text: str, *, sensitivity: str = "internal") -> str:
        return self.call_tool("recognize_case_numbers", {"text": text}, sensitivity=sensitivity)

    # ---------- 账户/积分（0 积分，不缓存、不占预算） ----------

    def get_points_balance(self) -> str:
        return self.call_tool("get_points_balance", {}, use_cache=False)

    def get_points_usage(self, days: int = 7) -> str:
        return self.call_tool("get_points_usage", {"days": days}, use_cache=False)

    def list_entitlements(self) -> str:
        return self.call_tool("list_entitlements", {}, use_cache=False)


_default_client: PkulawClient | None = None
_default_lock = threading.Lock()


def get_pkulaw_client() -> PkulawClient:
    """进程内默认客户端（读取当前 settings；测试请直接构造 PkulawClient）"""
    global _default_client
    with _default_lock:
        if _default_client is None:
            _default_client = PkulawClient()
        return _default_client


def reset_pkulaw_client() -> None:
    """重置默认客户端（配置变更/测试用）"""
    global _default_client
    with _default_lock:
        if _default_client is not None:
            _default_client.close()
        _default_client = None
