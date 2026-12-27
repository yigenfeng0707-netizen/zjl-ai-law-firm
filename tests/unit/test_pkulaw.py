"""北大法宝 MCP 客户端与采集解析单测（T-15A）

用 httpx.MockTransport 模拟网关（SSE/JSON、401/402/403/429/5xx、超时、isError），
用 fakeredis 模拟预算/缓存/熔断状态；不发起真实外部请求。
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import fakeredis
import httpx
import pytest

pytestmark = pytest.mark.unit

REAL_ARTICLE_TEXT = """《中华人民共和国劳动合同法(2012修正)》第三十九条（现行有效）
施行日期：2013-07-01

第三十九条 劳动者有下列情形之一的，用人单位可以解除劳动合同： （一）在试用期间被证明不符合录用条件的； （二）严重违反用人单位的规章制度的； （三）严重失职，营私舞弊，给用人单位造成重大损害的； （四）劳动者同时与其他用人单位建立劳动关系，对完成本单位的工作任务造成严重影响，或者经用人单位提出，拒不改正的； （五）因本法第二十六条第一款第一项规定的情形致使劳动合同无效的； （六）被依法追究刑事责任的。

gid：7ab5e7d605f859e6bdfb
https://www.pkulaw.com/chl/7ab5e7d605f859e6bdfb.html?way=mcp#tiao_39

request_id: 6b12af5d-4038-4441-b8e2-5336c33a9cf7
"""

REAL_SEARCH_TEXT = """命中约 176 条法条。本页 3 条，最多 5 页，一次最多 50 条。

- 《山东省高级人民法院、山东省人力资源和社会保障厅关于审理劳动人事争议案件若干问题会议纪要》第五条（现行有效，2019-06-10）
  五、关于未约定经济补偿的竞业限制协议的效力问题 竞业限制协议只约定了竞业限制义务和违约金，未约定竞业限制经济补偿，该竞业限制协议有效。
  gid：11d0d26c38378a9eb61a79ad2eab9622bdfb
  https://www.pkulaw.com/lar/11d0d26c38378a9eb61a79ad2eab9622bdfb.html?way=mcp#tiao_5

- 《浙江省高级人民法院民事审判第一庭、浙江省劳动人事争议仲裁院关于印发《关于审理劳动争议案件若干问题的解答(三)》的通知》第二条（废止或失效，2015-09-29）
  二、用人单位与劳动者约定了竞业限制，但未约定经济补偿或者约定的经济补偿过低，竞业限制条款或协议的效力如何认定？
  gid：31a724289e0478ce841b832df3b50ad1bdfb
  https://www.pkulaw.com/lar/31a724289e0478ce841b832df3b50ad1bdfb.html?way=mcp#tiao_2

- 《中华全国律师协会律师从事劳动法律服务业务操作指引》第26条（已被修改）
  第26条 【竞业限制约定的解除】 26.1当事人在劳动合同或者保密协议中约定了竞业限制和经济补偿。
  gid：c187bd8498f9909abdfb
  https://www.pkulaw.com/chl/c187bd8498f9909abdfb.html?way=mcp#tiao_26

request_id: 4fe59bf3-5f73-4db7-aa3c-6e0bf319eafe
"""


def make_settings(**kw):
    base = dict(
        pkulaw_enabled=True,
        pkulaw_token="tok-test",
        pkulaw_gateway_base="https://gw.example.com",
        pkulaw_endpoint="/mcp-law-agg/mcp",
        pkulaw_timeout_seconds=5.0,
        pkulaw_daily_call_budget=40,
        pkulaw_cache_ttl_seconds=3600,
        pkulaw_secret_case_block=True,
    )
    base.update(kw)
    return SimpleNamespace(**base)


def sse(payload: dict) -> httpx.Response:
    body = "event: message\ndata: " + json.dumps(payload, ensure_ascii=False) + "\n\n"
    return httpx.Response(200, headers={"content-type": "text/event-stream; charset=UTF-8"}, content=body.encode())


class FakeGateway:
    """模拟北大法宝聚合网关（无状态 + SSE）"""

    def __init__(self, tools=None, text="", fail_status=None, raise_timeout=False, is_error=False, json_mode=False):
        self.tools = (
            tools if tools is not None else ["get_law_article", "search_law_articles_by_keyword", "get_points_balance"]
        )
        self.text = text
        self.fail_status = fail_status
        self.raise_timeout = raise_timeout
        self.is_error = is_error
        self.json_mode = json_mode
        self.calls: list[str] = []

    def _resp(self, payload: dict) -> httpx.Response:
        if self.json_mode:
            return httpx.Response(200, json=payload)
        return sse(payload)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content.decode("utf-8"))
        method = payload.get("method", "")
        if method == "tools/call":
            self.calls.append("call:" + payload["params"]["name"])
        else:
            self.calls.append(method)
        if self.raise_timeout:
            raise httpx.ReadTimeout("timeout", request=request)
        if self.fail_status:
            return httpx.Response(self.fail_status, json={"error": "upstream"})
        if method == "initialize":
            return self._resp(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "result": {
                        "protocolVersion": "2025-03-26",
                        "serverInfo": {"name": "pkulaw-search", "version": "0.1.0"},
                        "capabilities": {"tools": {}},
                    },
                }
            )
        if method == "notifications/initialized":
            return httpx.Response(202)
        if method == "tools/list":
            return self._resp({"jsonrpc": "2.0", "id": 2, "result": {"tools": [{"name": n} for n in self.tools]}})
        if method == "tools/call":
            name = payload["params"]["name"]
            if self.is_error:
                return self._resp(
                    {
                        "jsonrpc": "2.0",
                        "id": 3,
                        "result": {
                            "isError": True,
                            "content": [{"type": "text", "text": "参数错误：fulltext 不能为空"}],
                        },
                    }
                )
            text = self.text or f"结果:{name}"
            return self._resp(
                {"jsonrpc": "2.0", "id": 3, "result": {"isError": False, "content": [{"type": "text", "text": text}]}}
            )
        return httpx.Response(400, json={"error": "unknown method"})


@pytest.fixture(autouse=True)
def _reset_breaker():
    from backend.app.security.circuit_breaker import get_breaker

    b = get_breaker("pkulaw")
    b.failures = 0
    b.opened_at = None
    yield
    b.failures = 0
    b.opened_at = None


def make_client(gw: FakeGateway, **setting_kw):
    from backend.app.knowledge.pkulaw_client import PkulawClient

    redis_client = fakeredis.FakeStrictRedis(decode_responses=True)
    return PkulawClient(
        settings=make_settings(**setting_kw),
        transport=httpx.MockTransport(gw),
        redis_client=redis_client,
    ), redis_client


# ================= 客户端协议与护栏 =================


class TestPkulawClient:
    def test_disabled_raises_without_http(self):
        from backend.app.knowledge.pkulaw_client import PkulawError

        gw = FakeGateway()
        client, _ = make_client(gw, pkulaw_enabled=False)
        with pytest.raises(PkulawError) as ei:
            client.get_law_article("劳动合同法", "第三十九条")
        assert ei.value.code == "PKULAW_DISABLED"
        assert gw.calls == []

    def test_call_tool_sse_and_cache(self):
        gw = FakeGateway(text="《劳动合同法》第三十九条 ...")
        client, redis_client = make_client(gw)
        r1 = client.get_law_article("中华人民共和国劳动合同法", "第三十九条")
        assert r1.startswith("《劳动合同法》")
        assert gw.calls == ["initialize", "notifications/initialized", "tools/list", "call:get_law_article"]
        # 同参数第二次命中缓存：不再发起 HTTP，不重复计预算
        r2 = client.get_law_article("中华人民共和国劳动合同法", "第三十九条")
        assert r2 == r1
        assert gw.calls.count("call:get_law_article") == 1
        day_key = [k for k in redis_client.keys("zjl:pkulaw:calls:*")]
        assert len(day_key) == 1 and redis_client.get(day_key[0]) == "1"

    def test_json_response_mode_supported(self):
        gw = FakeGateway(text="ok-text", json_mode=True)
        client, _ = make_client(gw)
        assert client.get_points_balance() == "ok-text"

    def test_tool_missing(self):
        from backend.app.knowledge.pkulaw_client import PkulawError

        gw = FakeGateway(tools=["get_law_article"])
        client, _ = make_client(gw)
        with pytest.raises(PkulawError) as ei:
            client.search_law_articles_by_keyword("竞业限制")
        assert ei.value.code == "PKULAW_TOOL_MISSING"

    @pytest.mark.parametrize(
        ("status", "code"),
        [
            (401, "PKULAW_UNAUTHORIZED"),
            (402, "PKULAW_QUOTA_EXCEEDED"),
            (403, "PKULAW_FORBIDDEN"),
            (429, "PKULAW_RATE_LIMITED"),
            (500, "PKULAW_UPSTREAM_ERROR"),
        ],
    )
    def test_http_status_mapping(self, status, code):
        from backend.app.knowledge.pkulaw_client import PkulawError

        gw = FakeGateway(fail_status=status)
        client, _ = make_client(gw)
        with pytest.raises(PkulawError) as ei:
            client.get_law_article("劳动合同法", "第三十九条")
        assert ei.value.code == code

    def test_is_error_result_raises_tool_error(self):
        from backend.app.knowledge.pkulaw_client import PkulawError

        gw = FakeGateway(is_error=True)
        client, _ = make_client(gw)
        with pytest.raises(PkulawError) as ei:
            client.search_law_articles_by_keyword("x")
        assert ei.value.code == "PKULAW_TOOL_ERROR"

    def test_daily_budget_exceeded(self):
        from backend.app.knowledge.pkulaw_client import PkulawError

        gw = FakeGateway()
        client, _ = make_client(gw, pkulaw_daily_call_budget=1)
        client.get_law_article("劳动合同法", "第三十九条")
        with pytest.raises(PkulawError) as ei:
            client.get_law_article("劳动合同法", "第四十条")
        assert ei.value.code == "PKULAW_BUDGET_EXCEEDED"

    def test_free_tool_not_counted_in_budget(self):
        gw = FakeGateway(text="可用积分 1000")
        client, redis_client = make_client(gw, pkulaw_daily_call_budget=1)
        client.get_points_balance()
        client.get_points_balance()
        assert redis_client.keys("zjl:pkulaw:calls:*") == []

    def test_secret_case_blocked_before_http(self):
        from backend.app.knowledge.pkulaw_client import PkulawError

        gw = FakeGateway()
        client, _ = make_client(gw)
        with pytest.raises(PkulawError) as ei:
            client.recognize_law_citations("涉密材料文本", sensitivity="secret")
        assert ei.value.code == "PKULAW_SECRET_BLOCKED"
        assert gw.calls == []

    def test_timeout_opens_breaker(self):
        from backend.app.knowledge.pkulaw_client import PkulawError

        gw = FakeGateway(raise_timeout=True)
        client, _ = make_client(gw)
        for i in range(5):
            with pytest.raises(PkulawError) as ei:
                client.get_law_article("劳动合同法", f"第{30 + i}条")
            assert ei.value.code == "PKULAW_TIMEOUT"
        # 熔断打开后不再发 HTTP
        before = len(gw.calls)
        with pytest.raises(PkulawError) as ei:
            client.get_law_article("劳动合同法", "第四十一条")
        assert ei.value.code == "PKULAW_CIRCUIT_OPEN"
        assert len(gw.calls) == before

    def test_tools_cached_in_redis_across_clients(self):
        gw = FakeGateway()
        client1, redis_client = make_client(gw)
        client1.list_tools()
        assert gw.calls.count("tools/list") == 1
        # 新客户端共享同一 Redis 缓存，不再拉取 tools/list
        from backend.app.knowledge.pkulaw_client import PkulawClient

        client2 = PkulawClient(
            settings=make_settings(),
            transport=httpx.MockTransport(gw),
            redis_client=redis_client,
        )
        assert "get_law_article" in client2.list_tools()
        assert gw.calls.count("tools/list") == 1


# ================= 采集解析 =================


class TestPkulawParsers:
    def test_int_to_cn(self):
        from backend.app.knowledge.pkulaw_ingest import int_to_cn

        assert int_to_cn(10) == "十"
        assert int_to_cn(11) == "十一"
        assert int_to_cn(20) == "二十"
        assert int_to_cn(39) == "三十九"
        assert int_to_cn(101) == "一百零一"
        assert int_to_cn(110) == "一百一十"
        assert int_to_cn(1260) == "一千二百六十"
        assert int_to_cn(1001) == "一千零一"

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("39", "第三十九条"),
            ("第39条", "第三十九条"),
            ("第三十九条", "第三十九条"),
            ("120.1", "第一百二十条之一"),
            ("第一百二十条之一", "第一百二十条之一"),
            ("第十条", "第十条"),
        ],
    )
    def test_normalize_article_no(self, raw, expected):
        from backend.app.knowledge.pkulaw_ingest import normalize_article_no

        assert normalize_article_no(raw) == expected

    def test_parse_law_article_real_sample(self):
        from backend.app.knowledge.pkulaw_ingest import parse_law_article

        p = parse_law_article(REAL_ARTICLE_TEXT)
        assert p["law_name"] == "中华人民共和国劳动合同法"
        assert p["version"] == "2012修正"
        assert p["article_no"] == "第三十九条"
        assert p["validity"] == "effective"
        assert p["raw_validity"] == "现行有效"
        assert p["effective_date"] == "2013-07-01"
        assert p["gid"] == "7ab5e7d605f859e6bdfb"
        assert p["source_url"].startswith("https://www.pkulaw.com/chl/7ab5e7d605f859e6bdfb.html")
        assert p["content"].startswith("劳动者有下列情形之一的")
        assert "第三十九条" not in p["content"][:10]

    def test_parse_law_article_not_found(self):
        from backend.app.knowledge.pkulaw_ingest import PkulawParseError, parse_law_article

        with pytest.raises(PkulawParseError) as ei:
            parse_law_article("查无此条：现行版《劳动合同法》没有第九百九十九条。")
        assert ei.value.code == "PKULAW_NOT_FOUND"

    def test_parse_law_article_unparseable(self):
        from backend.app.knowledge.pkulaw_ingest import PkulawParseError, parse_law_article

        with pytest.raises(PkulawParseError) as ei:
            parse_law_article("服务暂时不可用，请稍后重试")
        assert ei.value.code == "PKULAW_PARSE_ERROR"

    def test_parse_law_article_search_mixed_validity(self):
        from backend.app.knowledge.pkulaw_ingest import parse_law_article_search

        res = parse_law_article_search(REAL_SEARCH_TEXT)
        assert res["total_hint"] == 176
        items = res["items"]
        assert len(items) == 3
        # 1) 现行有效 + 日期
        assert items[0]["law_name"].startswith("山东省高级人民法院")
        assert items[0]["article_no"] == "第五条"
        assert items[0]["validity"] == "effective"
        assert items[0]["effective_date"] == "2019-06-10"
        assert items[0]["gid"] == "11d0d26c38378a9eb61a79ad2eab9622bdfb"
        assert "竞业限制协议只约定了" in items[0]["content"]
        # 2) 嵌套书名号 + 废止或失效
        assert items[1]["law_name"].startswith("浙江省高级人民法院")
        assert items[1]["validity"] == "repealed"
        assert items[1]["article_no"] == "第二条"
        # 3) 阿拉伯条号 + 已被修改
        assert items[2]["law_name"] == "中华全国律师协会律师从事劳动法律服务业务操作指引"
        assert items[2]["article_no"] == "第二十六条"
        assert items[2]["validity"] == "amended"
        assert items[2]["content"].startswith("【竞业限制约定的解除】")

    def test_unknown_validity_maps_to_unknown(self):
        from backend.app.knowledge.pkulaw_ingest import map_validity

        assert map_validity("现行有效") == "effective"
        assert map_validity("废止或失效") == "repealed"
        assert map_validity("已被修改") == "amended"
        assert map_validity("尚未施行") == "pending"
        assert map_validity("神秘状态") == "unknown"

    def test_build_law_draft(self):
        from backend.app.knowledge.pkulaw_ingest import build_law_draft, parse_law_article

        parsed = parse_law_article(REAL_ARTICLE_TEXT)
        d1 = build_law_draft(parsed)
        d2 = build_law_draft(parsed)
        assert d1["status"] == "draft" and d1["review_status"] == "pending"
        assert d1["source"] == "北大法宝"
        assert len(d1["raw_sha256"]) == 64 and d1["raw_sha256"] == d2["raw_sha256"]
        assert d1["source_url"].startswith("https://www.pkulaw.com/")
        assert d1["law_name"] == "中华人民共和国劳动合同法" and d1["version"] == "2012修正"

    def test_collect_law_articles_end_to_end(self):
        from backend.app.knowledge.pkulaw_ingest import collect_law_articles

        class FakeClient:
            def __init__(self):
                self.calls = []

            def get_law_article(self, law_title, article_number, *, sensitivity="internal"):
                self.calls.append((law_title, article_number, sensitivity))
                return REAL_ARTICLE_TEXT

        fake = FakeClient()
        drafts = collect_law_articles(fake, "中华人民共和国劳动合同法", ["39"], sensitivity="internal")
        assert fake.calls == [("中华人民共和国劳动合同法", "第三十九条", "internal")]
        assert len(drafts) == 1 and drafts[0]["article_no"] == "第三十九条"
