"""北大法宝批量采集（T-15 知识库扩容）

- 法条：检索中央法规现行有效条文，生成可入库结构化草稿（含来源链接/gid/原文哈希）
- 案例：检索最高人民法院指导性案例，生成判例摘要草稿（仅存题录/裁判要点/链接，不存整篇文书）
- 结果写入 `backend/app/knowledge/data/pkulaw_laws.json` 与 `pkulaw_cases.json`
- 所有调用受客户端日预算/缓存/熔断/涉密拦截保护；重复运行命中 Redis 缓存不额外扣积分

用法：
  python -m scripts.harvest_pkulaw
  python -m scripts.harvest_pkulaw --laws-only
"""

from __future__ import annotations

import argparse
import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from backend.app.knowledge.pkulaw_client import PkulawClient, PkulawError
from backend.app.knowledge.pkulaw_ingest import content_sha256, parse_law_article_search

DATA_DIR = Path(__file__).resolve().parents[1] / "backend" / "app" / "knowledge" / "data"

# 按法律领域分散检索词，最大化覆盖不同中央法规
LAW_QUERIES: list[str] = [
    "应当",
    "不得",
    "人民法院",
    "合同",
    "劳动者",
    "用人单位",
    "公司",
    "股东",
    "行政处罚",
    "犯罪",
    "知识产权",
    "婚姻",
    "继承",
    "建设工程",
    "保险",
    "票据",
    "证券",
    "税收",
    "土地",
    "生态环境",
    "食品安全",
    "个人信息",
    "网络安全",
    "仲裁",
    "破产",
    "担保",
]

_CASE_HEADER_RE = re.compile(
    r"^-\s*\[(?P<case_no>[^\]]+)\]\((?P<url>[^)]+)\)\s*(?P<title>.+?)\s+—\s+"
    r"(?P<court>[^，]+)，(?P<date>\d{4}-\d{2}-\d{2})，(?P<grade>[^，]+)，(?P<category>.+?)\s*$"
)
_CURSOR_RE = re.compile(r"^next_cursor[：:]\s*(\S+)")


def parse_case_search(text: str) -> dict[str, Any]:
    """解析 `search_cases_by_keyword` 返回文本 → {items, next_cursor}"""
    items: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    cursor = None
    for raw_line in (text or "").splitlines():
        line = raw_line.strip()
        m_cur = _CURSOR_RE.match(line)
        if m_cur:
            cursor = m_cur.group(1)
            continue
        m_head = _CASE_HEADER_RE.match(line)
        if m_head:
            if current:
                items.append(current)
            current = {
                "case_no": m_head.group("case_no"),
                "source_url": m_head.group("url"),
                "title": m_head.group("title"),
                "court": m_head.group("court"),
                "judgment_date": m_head.group("date"),
                "case_grade": m_head.group("grade"),
                "case_type": m_head.group("category"),
                "summary": "",
                "holding": "",
                "gid": None,
            }
            continue
        if current is None:
            continue
        if line.startswith("gid："):
            current["gid"] = line.split("：", 1)[1].strip()
        elif line.startswith("裁判要点："):
            current["summary"] = line.split("：", 1)[1].strip()
        elif line.startswith(("裁判结果：", "刑罚原文：")):
            val = line.split("：", 1)[1].strip()
            if val and not val.startswith("库里没有"):
                current["holding"] = val
    if current:
        items.append(current)
    return {"items": items, "next_cursor": cursor}


def harvest_laws(client: PkulawClient) -> list[dict[str, Any]]:
    out: dict[tuple[str, str], dict[str, Any]] = {}
    for keyword in LAW_QUERIES:
        try:
            text = client.call_tool(
                "search_law_articles_by_keyword",
                {
                    "title": "中华人民共和国",
                    "fulltext": keyword,
                    "timeliness": ["现行有效"],
                    "page_size": 10,
                },
                sensitivity="internal",
            )
        except PkulawError as e:
            print(f"[WARN] 法条检索失败 keyword={keyword}: {e}")
            continue
        parsed = parse_law_article_search(text)
        from backend.app.knowledge.seed import is_seed_law

        for item in parsed["items"]:
            if item["validity"] != "effective" or len(item["content"]) < 20 or not is_seed_law(item):
                continue
            key = (item["law_name"], item["article_no"])
            if key in out:
                continue
            out[key] = {
                "law_name": item["law_name"],
                "law_code": item["law_name"],
                "article_no": item["article_no"],
                "content": item["content"],
                "validity": "effective",
                "effective_date": item["effective_date"],
                "source": "北大法宝",
                "version": item["version"],
                "source_url": item["source_url"],
                "gid": item["gid"],
                "fetched_at": datetime.now(UTC).isoformat(),
                "raw_sha256": content_sha256(item["content"]),
                "status": "published",
                "query_keyword": keyword,
            }
        print(f"[LAW] {keyword}: parsed={len(parsed['items'])}, unique_total={len(out)}")
    return list(out.values())


def harvest_cases(client: PkulawClient, pages: int = 3) -> list[dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    cursor = None
    for page in range(1, pages + 1):
        args: dict[str, Any] = {"case_grade": ["指导性案例"], "page_size": 20}
        if cursor:
            args["cursor"] = cursor
        try:
            text = client.call_tool("search_cases_by_keyword", args, sensitivity="internal")
        except PkulawError as e:
            print(f"[WARN] 案例检索失败 page={page}: {e}")
            break
        parsed = parse_case_search(text)
        for item in parsed["items"]:
            if not item["summary"]:
                continue
            # 无案号时以指导性案例编号或标题作为稳定键
            key = item["case_no"] if "号" in item["case_no"] else item["title"]
            if key in out:
                continue
            out[key] = {
                "case_no": item["case_no"],
                "title": item["title"],
                "court": item["court"],
                "judgment_date": item["judgment_date"],
                "summary": item["summary"],
                "holding": item["holding"],
                "validity": "effective",
                "case_grade": item["case_grade"],
                "case_type": item["case_type"],
                "source_url": item["source_url"],
                "gid": item["gid"],
                "fetched_at": datetime.now(UTC).isoformat(),
                "raw_sha256": content_sha256(item["summary"]),
                "status": "published",
            }
        print(f"[CASE] page={page}: parsed={len(parsed['items'])}, unique_total={len(out)}")
        cursor = parsed["next_cursor"]
        if not cursor:
            break
    return list(out.values())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="北大法宝批量采集（T-15）")
    parser.add_argument("--laws-only", action="store_true")
    parser.add_argument("--cases-only", action="store_true")
    args = parser.parse_args(argv)

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    client = PkulawClient()
    if not args.cases_only:
        laws = harvest_laws(client)
        (DATA_DIR / "pkulaw_laws.json").write_text(json.dumps(laws, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"SAVED laws={len(laws)} distinct_laws={len({i['law_name'] for i in laws})}")
    if not args.laws_only:
        cases = harvest_cases(client)
        (DATA_DIR / "pkulaw_cases.json").write_text(json.dumps(cases, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"SAVED cases={len(cases)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
