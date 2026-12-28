"""北大法宝采集结果解析与草稿构造（T-15A / T-15）

- `parse_law_article`：解析 `get_law_article` 返回文本 → 结构化条文
- `parse_law_article_search`：解析 `search_law_articles_by_keyword` 返回文本 → 条文列表
- `build_law_draft`：结构化条文 → 运营草稿（`status="draft"`，待复核发布；含来源/版本/抓取时间/原文哈希）
- 时效映射：现行有效→effective；废止或失效→repealed；已被修改/部分废止或失效→amended；尚未施行→pending；
  未知→unknown（检索层只放行 effective，未知时效默认不可参与推理——铁律②）

用法（手工采集到 JSONL 草稿文件，不直接写库）：
  python -m backend.app.knowledge.pkulaw_ingest --law-title 中华人民共和国劳动合同法 \
      --articles 第三十九条,第四十条 --out quality/drafts/labor_contract.jsonl
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from datetime import UTC, datetime
from typing import Any

import structlog

from backend.app.core.utils import DomainError

logger = structlog.get_logger(__name__)

VALIDITY_MAP: dict[str, str] = {
    "现行有效": "effective",
    "废止或失效": "repealed",
    "失效": "repealed",
    "部分废止或失效": "amended",
    "已被修改": "amended",
    "尚未施行": "pending",
}

_CN_DIGITS = "零一二三四五六七八九"
_CN_UNITS = ["", "十", "百", "千"]


class PkulawParseError(DomainError):
    """北大法宝返回文本无法解析（显式失败，不猜测入库）"""

    def __init__(self, message: str, code: str = "PKULAW_PARSE_ERROR"):
        super().__init__(message, code=code)


def int_to_cn(n: int) -> str:
    """整数转中文数字（1–9999），用于条号标准化：39 → 三十九"""
    if n <= 0 or n >= 10000:
        return str(n)
    parts: list[str] = []
    s = str(n)
    length = len(s)
    zero_pending = False
    for i, ch in enumerate(s):
        d = int(ch)
        pos = length - i - 1
        if d == 0:
            zero_pending = True
            continue
        if zero_pending and parts:
            parts.append("零")
        zero_pending = False
        # 10–19 习惯写作「十X」而非「一十X」
        if not (d == 1 and pos == 1 and not parts):
            parts.append(_CN_DIGITS[d])
        parts.append(_CN_UNITS[pos])
    return "".join(parts)


def normalize_article_no(raw: str) -> str:
    """条号标准化为 `第X条` / `第X条之一`（兼容 39、第39条、120.1、第一百二十条之一）"""
    s = raw.strip().replace(" ", "")
    m = re.match(r"^第?(\d+)条?(?:\.(\d+))?$", s)
    if m:
        base = int_to_cn(int(m.group(1)))
        sub = m.group(2)
        return f"第{base}条" + (f"之{int_to_cn(int(sub))}" if sub else "")
    m = re.match(r"^第?([零一二三四五六七八九十百千]+)条(?:之([零一二三四五六七八九十]+))?$", s)
    if m:
        return f"第{m.group(1)}条" + (f"之{m.group(2)}" if m.group(2) else "")
    return s if s.startswith("第") else f"第{s}条"


def map_validity(raw: str) -> str:
    key = raw.strip()
    mapped = VALIDITY_MAP.get(key)
    if mapped is None:
        logger.warning("pkulaw_unknown_validity", raw=key)
        return "unknown"
    return mapped


def split_title_version(title: str) -> tuple[str, str]:
    """拆分《法名(2012修正)》→ (法名, 2012修正)；括号内容非版本标记时保留在法名中"""
    m = re.match(r"^(?P<name>.+?)[(（](?P<ver>[^()（）]+)[)）]\s*$", title)
    if m and re.search(r"(修正|修订|年版)", m.group("ver")):
        return m.group("name").strip(), m.group("ver").strip()
    return title.strip(), ""


# ================= get_law_article 解析 =================

_ARTICLE_HEADER_RE = re.compile(
    r"^《(?P<title>.+?)》第(?P<no>[零一二三四五六七八九十百千0-9]+)条(?:之[零一二三四五六七八九十]+)?（(?P<validity>[^）]+)）\s*$"
)
_EFFECTIVE_DATE_RE = re.compile(r"施行日期[：:]\s*(\d{4}-\d{2}-\d{2})")
_GID_RE = re.compile(r"gid[：:]\s*([0-9a-zA-Z]+)")
_URL_RE = re.compile(r"https://www\.pkulaw\.com/\S+")


def parse_law_article(text: str) -> dict[str, Any]:
    """解析 `get_law_article` 返回文本；查无此条抛 `PKULAW_NOT_FOUND`"""
    lines = [ln.rstrip() for ln in (text or "").splitlines()]
    header_idx = None
    header_match = None
    for i, ln in enumerate(lines):
        m = _ARTICLE_HEADER_RE.match(ln.strip())
        if m:
            header_idx, header_match = i, m
            break
    if header_idx is None or header_match is None:
        if any(k in (text or "") for k in ("查无", "未找到", "不存在")):
            raise PkulawParseError(f"北大法宝查无此条：{(text or '').strip()[:120]}", code="PKULAW_NOT_FOUND")
        raise PkulawParseError(f"无法解析条文头部：{(text or '').strip()[:120]}")

    law_name, version = split_title_version(header_match.group("title"))
    article_no = normalize_article_no(f"第{header_match.group('no')}条")
    raw_validity = header_match.group("validity").strip()

    effective_date = None
    gid = None
    source_url = None
    content_lines: list[str] = []
    in_content = False
    for ln in lines[header_idx + 1 :]:
        s = ln.strip()
        if not s:
            continue
        m_date = _EFFECTIVE_DATE_RE.search(s)
        if m_date and not in_content:
            effective_date = m_date.group(1)
            continue
        m_gid = _GID_RE.search(s)
        if m_gid:
            gid = m_gid.group(1)
            in_content = False
            continue
        m_url = _URL_RE.search(s)
        if m_url:
            source_url = m_url.group(0)
            in_content = False
            continue
        if s.startswith("request_id"):
            continue
        in_content = True
        content_lines.append(s)

    content = "".join(content_lines).strip()
    # 去掉正文开头重复的条号（如「第三十九条 」）
    content = re.sub(r"^第[零一二三四五六七八九十百千0-9]+条(?:之[零一二三四五六七八九十]+)?\s*", "", content).strip()
    if not content:
        raise PkulawParseError("条文正文为空", code="PKULAW_NOT_FOUND")

    return {
        "law_name": law_name,
        "version": version,
        "law_title_raw": header_match.group("title"),
        "article_no": article_no,
        "content": content,
        "validity": map_validity(raw_validity),
        "raw_validity": raw_validity,
        "effective_date": effective_date,
        "gid": gid,
        "source_url": source_url,
    }


# ================= search_law_articles_by_keyword 解析 =================

_SEARCH_TOTAL_RE = re.compile(r"命中约\s*(\d+)\s*条")
_ITEM_HEADER_RE = re.compile(
    r"^-\s*《(?P<title>.+?)》第(?P<no>[零一二三四五六七八九十百千0-9]+)条"
    r"(?P<sub>之[零一二三四五六七八九十]+)?"
    r"（(?P<validity>[^，）]+)(?:，\s*(?P<date>\d{4}-\d{2}-\d{2}))?）\s*$"
)


def parse_law_article_search(text: str) -> dict[str, Any]:
    """解析 `search_law_articles_by_keyword` 返回文本 → {total_hint, items}"""
    total_hint = None
    m_total = _SEARCH_TOTAL_RE.search(text or "")
    if m_total:
        total_hint = int(m_total.group(1))

    items: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    content_lines: list[str] = []

    def flush() -> None:
        nonlocal current, content_lines
        if current is None:
            return
        raw_content = " ".join(content_lines).strip()
        raw_content = re.sub(
            r"^第[零一二三四五六七八九十百千0-9]+条(?:之[零一二三四五六七八九十]+)?\s*", "", raw_content
        )
        current["content"] = raw_content
        items.append(current)
        current, content_lines = None, []

    for raw_line in (text or "").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("request_id"):
            continue
        m_item = _ITEM_HEADER_RE.match(line)
        if m_item:
            flush()
            law_name, version = split_title_version(m_item.group("title"))
            raw_validity = m_item.group("validity").strip()
            current = {
                "law_name": law_name,
                "version": version,
                "law_title_raw": m_item.group("title"),
                "article_no": normalize_article_no(f"第{m_item.group('no')}条{m_item.group('sub') or ''}"),
                "content": "",
                "validity": map_validity(raw_validity),
                "raw_validity": raw_validity,
                "effective_date": m_item.group("date"),
                "gid": None,
                "source_url": None,
            }
            continue
        if current is None:
            continue
        m_gid = _GID_RE.search(line)
        if m_gid:
            current["gid"] = m_gid.group(1)
            continue
        m_url = _URL_RE.search(line)
        if m_url:
            current["source_url"] = m_url.group(0)
            continue
        content_lines.append(line)

    flush()
    if not items:
        raise PkulawParseError(f"未解析到任何法条条目：{(text or '').strip()[:120]}")
    return {"total_hint": total_hint, "items": items}


# ================= 草稿构造 =================


def content_sha256(content: str) -> str:
    return hashlib.sha256((content or "").encode("utf-8")).hexdigest()


def build_law_draft(parsed: dict[str, Any], *, source: str = "北大法宝") -> dict[str, Any]:
    """结构化条文 → 运营草稿字段（不直接写库；由 T-16 运营后台/迁移 0008 落库）"""
    content = parsed.get("content") or ""
    return {
        "law_name": parsed["law_name"],
        "article_no": parsed["article_no"],
        "content": content,
        "validity": parsed["validity"],
        "effective_date": parsed.get("effective_date"),
        "source": source,
        "version": parsed.get("version") or "",
        "source_url": parsed.get("source_url"),
        "gid": parsed.get("gid"),
        "fetched_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "raw_sha256": content_sha256(content),
        "status": "draft",
        "review_status": "pending",
    }


def collect_law_articles(
    client: Any, law_title: str, articles: list[str], *, sensitivity: str = "internal"
) -> list[dict[str, Any]]:
    """按法名 + 条号列表逐条拉取并解析为草稿（每条 25 积分；失败显式抛出，不吞错）"""
    drafts: list[dict[str, Any]] = []
    for raw_no in articles:
        article_no = normalize_article_no(raw_no)
        text = client.get_law_article(law_title, article_no, sensitivity=sensitivity)
        parsed = parse_law_article(text)
        drafts.append(build_law_draft(parsed))
    return drafts


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="北大法宝条文采集（输出 JSONL 草稿，不写库）")
    parser.add_argument("--law-title", required=True, help="法规名称（全称或简称）")
    parser.add_argument("--articles", required=True, help="条号列表，逗号分隔，如 第三十九条,第四十条 或 39,40")
    parser.add_argument("--out", default="", help="输出 JSONL 路径（默认输出到标准输出）")
    args = parser.parse_args(argv)

    from backend.app.knowledge.pkulaw_client import get_pkulaw_client

    articles = [a.strip() for a in re.split(r"[,，\s]+", args.articles) if a.strip()]
    drafts = collect_law_articles(get_pkulaw_client(), args.law_title, articles)
    lines = [json.dumps(d, ensure_ascii=False) for d in drafts]
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        print(f"已写入 {len(drafts)} 条草稿 → {args.out}", file=sys.stderr)
    else:
        print("\n".join(lines))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
