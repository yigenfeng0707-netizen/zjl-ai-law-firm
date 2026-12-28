"""国家法律法规数据库（flk.npc.gov.cn）公开数据采集（T-15 知识库扩容）

- 数据源：全国人大国家法律法规数据库公开检索/详情/下载接口（权威、免费、无积分限制）
- 采集内容：现行有效中央法规目录 → 官方 DOCX 全文 → 前若干条条文 + 历史沿革（law_versions）
- 输出：`backend/app/knowledge/data/npc_laws.json` 与 `npc_law_versions.json`

用法：python -m scripts.harvest_npc --limit 120 --articles-per-law 4
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import re
import time
import xml.etree.ElementTree as ET
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

DATA_DIR = Path(__file__).resolve().parents[1] / "backend" / "app" / "knowledge" / "data"
BASE = "https://flk.npc.gov.cn"
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Content-Type": "application/json;charset=utf-8",
    "Origin": BASE,
    "Referer": BASE + "/",
}
W_NS = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
SXX_MAP = {1: "repealed", 2: "amended", 3: "effective", 4: "pending"}
ARTICLE_RE = re.compile(r"^第([零一二三四五六七八九十百千0-9]+)条(?:之([零一二三四五六七八九十]+))?[\s\u3000]*(.*)$")
SKIP_TITLE_RE = re.compile(r"(修正案|修改的决定|修改决定|废止的决定|关于修改|的决定$)")


def clean_title(raw: str) -> str:
    return re.sub(r"<[^>]+>", "", raw or "").strip()


def sha256(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def list_laws(client: httpx.Client, pages: int = 2, page_size: int = 100) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for page in range(1, pages + 1):
        payload = {
            "pageNum": page,
            "pageSize": page_size,
            "searchType": 2,
            "searchRange": 1,
            "searchContent": "中华人民共和国",
            "sxx": [3],  # 现行有效
            "gbrq": [],
            "sxrq": [],
            "flfgCodeId": [],
            "zdjgCodeId": [],
            "gbrqYear": [],
            "orderByParam": {"order": "-1", "sort": ""},
        }
        resp = client.post(BASE + "/law-search/search/list", json=payload, timeout=30)
        resp.raise_for_status()
        data = resp.json()
        for row in data.get("rows") or []:
            title = clean_title(row.get("title"))
            if (
                not title
                or SKIP_TITLE_RE.search(title)
                or row.get("flxz") not in ("法律", "宪法", "行政法规", "监察法规")
            ):
                continue
            if title in seen:
                continue
            seen.add(title)
            out.append(
                {
                    "title": title,
                    "bbbs": row["bbbs"],
                    "gbrq": row.get("gbrq"),
                    "sxrq": row.get("sxrq"),
                    "sxx": row.get("sxx"),
                    "flxz": row.get("flxz"),
                    "zdjgName": row.get("zdjgName"),
                    "source_url": f"{BASE}/detail?id={row['bbbs']}&type=flfg",
                }
            )
        print(f"[LIST] page={page}: unique_laws={len(out)}", flush=True)
    return out


def extract_docx_paragraphs(content: bytes) -> list[str]:
    with zipfile.ZipFile(io.BytesIO(content)) as z:
        root = ET.fromstring(z.read("word/document.xml"))  # noqa: S314 官方公开法规 DOCX
    paragraphs = []
    for p in root.findall(".//w:p", W_NS):
        text = "".join(t.text or "" for t in p.findall(".//w:t", W_NS)).strip()
        if text:
            paragraphs.append(text)
    return paragraphs


def parse_articles(paragraphs: list[str], limit: int | None = 20) -> list[dict[str, Any]]:
    """从官方 DOCX 文本中顺序提取条文，合并跨段正文；limit=None 时解析全部条文"""
    articles: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    in_toc = False
    for line in paragraphs:
        if re.match(r"^目\s*录$", line):
            in_toc = True
            continue
        if in_toc and re.match(r"^第[一二三四五六七八九十]+[章节编]", line):
            continue
        if re.match(r"^第[一二三四五六七八九十]+[章节编]", line) or re.match(r"^附\s*则$", line):
            in_toc = False
            if current:
                articles.append(current)
                current = None
            continue
        m = ARTICLE_RE.match(line)
        if m:
            if current:
                articles.append(current)
            no = f"第{m.group(1)}条" + (f"之{m.group(2)}" if m.group(2) else "")
            body = m.group(3).strip()
            current = {"article_no": no, "content": body}
            if limit is not None and len(articles) >= limit:
                break
        elif current is not None:
            # 续行：款/项内容，避免将附注、页码混入
            if not re.match(r"^(https?://|注：|第[一二三四五六七八九十]+章)", line):
                current["content"] += "\n" + line
    if current and (limit is None or len(articles) < limit):
        articles.append(current)
    return articles if limit is None else articles[:limit]


def _get_json(client: httpx.Client, path: str, params: dict[str, Any]) -> dict[str, Any]:
    """带退避重试的 JSON 请求；WAF 返回 HTML 时等待后重试，避免空结果覆盖数据"""
    for attempt in range(5):
        resp = client.get(BASE + path, params=params, timeout=25)
        if resp.status_code == 200 and "application/json" in resp.headers.get("content-type", ""):
            return resp.json() or {}
        time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"{path} 连续返回非 JSON（可能为 WAF 限流）")


def harvest(
    client: httpx.Client, laws: list[dict[str, Any]], limit: int, articles_per_law: int
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    all_articles: list[dict[str, Any]] = []
    all_versions: list[dict[str, Any]] = []
    fetched = 0
    for law in laws:
        if fetched >= limit:
            break
        bbbs = law["bbbs"]
        try:
            detail = _get_json(client, "/law-search/search/flfgDetails", {"bbbs": bbbs}).get("data") or {}
            # 历史沿革（每个版本记录一条，供 law_versions 使用）
            for hist in detail.get("lsyg") or []:
                all_versions.append(
                    {
                        "law_name": law["title"],
                        "law_code": law["title"],
                        "version_label": hist.get("gbrq") or law["gbrq"] or "现行有效",
                        "publish_date": hist.get("gbrq"),
                        "effective_date": law["sxrq"] if hist.get("highLight") else None,
                        "validity": "effective" if hist.get("highLight") else "amended",
                        "is_current": bool(hist.get("highLight")),
                        "source_url": f"{BASE}/detail?id={hist.get('bbbs')}&type=flfg",
                        "pkulaw_doc_id": hist.get("bbbs"),
                        "fetched_at": datetime.now(UTC).isoformat(),
                    }
                )
            url = (
                _get_json(client, "/law-search/download/pc", {"bbbs": bbbs, "format": "docx"}).get("data") or {}
            ).get("url")
            if not url:
                print(f"[SKIP] 无下载地址: {law['title']}")
                continue
            docx = client.get(url, timeout=30)
            docx.raise_for_status()
            articles = parse_articles(extract_docx_paragraphs(docx.content), articles_per_law)
            # 国家库并列收录“（1982年）”等历史原文版本，其条文不属于现行版本正文
            validity = "amended" if re.search(r"（\d{4}年）$", law["title"]) else SXX_MAP.get(law.get("sxx"), "unknown")
            for art in articles:
                if len(art["content"]) < 10:
                    continue
                all_articles.append(
                    {
                        "law_name": law["title"],
                        "law_code": law["title"],
                        "article_no": art["article_no"],
                        "content": art["content"],
                        "validity": validity,
                        "effective_date": law.get("sxrq"),
                        "source": "国家法律法规数据库",
                        "version": law.get("gbrq") or "",
                        "source_url": law["source_url"],
                        "gid": bbbs,
                        "fetched_at": datetime.now(UTC).isoformat(),
                        "raw_sha256": sha256(art["content"]),
                        "status": "published",
                    }
                )
            fetched += 1
            time.sleep(0.4)  # 温和限速，避免触发官方 WAF
            if fetched % 20 == 0:
                print(
                    f"[FETCH] {fetched}/{limit} laws, articles={len(all_articles)}, versions={len(all_versions)}",
                    flush=True,
                )
        except Exception as e:  # noqa: BLE001 采集单部失败不中断整体
            print(f"[WARN] {law['title']}: {type(e).__name__} {str(e)[:120]}")
            continue
    return all_articles, all_versions


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="国家法律法规数据库采集（T-15）")
    parser.add_argument("--limit", type=int, default=120)
    parser.add_argument("--articles-per-law", type=int, default=4)
    parser.add_argument("--pages", type=int, default=2)
    args = parser.parse_args(argv)

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    # 仅使用公开接口标准请求头；遇到 WAF 拦截时显式失败，不自动绕过或复用挑战 Cookie
    with httpx.Client(headers=dict(HEADERS), follow_redirects=True) as client:
        laws = list_laws(client, pages=args.pages)
        articles, versions = harvest(client, laws, args.limit, args.articles_per_law)
    if not articles:
        print("[ERROR] 未采集到任何条文，保留现有数据文件不覆盖")
        return 1
    (DATA_DIR / "npc_laws.json").write_text(json.dumps(articles, ensure_ascii=False, indent=2), encoding="utf-8")
    (DATA_DIR / "npc_law_versions.json").write_text(
        json.dumps(versions, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(
        "SAVED",
        {
            "articles": len(articles),
            "distinct_laws": len({a["law_name"] for a in articles}),
            "versions": len(versions),
        },
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
