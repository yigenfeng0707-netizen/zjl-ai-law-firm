"""从国家法律法规数据库免费补充核心法常用/代表性条文（不消耗北大法宝积分）

策略：按法名精确匹配现行有效法律 → 下载官方 DOCX 全文 → 解析全部条文 →
优先选取精选条号，其余按全文均匀抽样补足目标条数（全部条文均来自同一现行版本原文）。

用法：python -m scripts.expand_core_npc_laws
"""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime
from typing import Any

import httpx

from scripts.harvest_npc import (
    BASE,
    DATA_DIR,
    HEADERS,
    SKIP_TITLE_RE,
    _get_json,
    clean_title,
    extract_docx_paragraphs,
    parse_articles,
    sha256,
)

# 目标条数优先达到 20+，解决“每部只有前 4 条”的 RAG 召回深度不足
CORE_LAW_TARGETS: dict[str, int] = {
    "中华人民共和国劳动合同法": 24,
    "中华人民共和国公司法": 24,
    "中华人民共和国刑法": 24,
    "中华人民共和国民事诉讼法": 30,
    "中华人民共和国行政诉讼法": 24,
    "中华人民共和国刑事诉讼法": 24,
    "中华人民共和国行政处罚法": 20,
    "中华人民共和国行政复议法": 20,
    "中华人民共和国劳动争议调解仲裁法": 20,
    "中华人民共和国仲裁法": 16,
    "中华人民共和国消费者权益保护法": 20,
    "中华人民共和国保险法": 20,
    "中华人民共和国著作权法": 16,
    "中华人民共和国专利法": 16,
    "中华人民共和国商标法": 16,
    "中华人民共和国个人信息保护法": 20,
    "中华人民共和国数据安全法": 16,
    "中华人民共和国网络安全法": 16,
    "中华人民共和国道路交通安全法": 20,
    "中华人民共和国产品质量法": 16,
    "中华人民共和国反不正当竞争法": 16,
    "中华人民共和国企业破产法": 16,
}

# 优先覆盖的高频条号（存在才选，不做强行编号假设）
PREFERRED_ARTICLES: dict[str, list[str]] = {
    "中华人民共和国劳动合同法": [
        "第七条",
        "第十条",
        "第十四条",
        "第十七条",
        "第十九条",
        "第三十九条",
        "第四十条",
        "第四十六条",
        "第四十七条",
        "第四十八条",
        "第八十二条",
        "第八十七条",
    ],
    "中华人民共和国公司法": [
        "第三条",
        "第四条",
        "第四十七条",
        "第四十九条",
        "第六十三条",
        "第八十四条",
        "第八十八条",
        "第一百八十条",
        "第一百九十一条",
    ],
    "中华人民共和国刑法": [
        "第一条",
        "第二条",
        "第三条",
        "第四条",
        "第十三条",
        "第十四条",
        "第十五条",
        "第十六条",
        "第十七条",
        "第二十三条",
        "第二十四条",
        "第六十七条",
        "第二百三十二条",
        "第二百三十四条",
        "第二百六十四条",
        "第二百六十六条",
        "第二百七十四条",
    ],
    "中华人民共和国民事诉讼法": [
        "第二十二条",
        "第三十五条",
        "第六十七条",
        "第一百二十二条",
        "第一百二十六条",
        "第一百七十七条",
        "第二百四十六条",
    ],
    "中华人民共和国行政诉讼法": ["第十二条", "第二十五条", "第三十四条", "第四十六条", "第六十九条", "第七十条"],
    "中华人民共和国劳动争议调解仲裁法": ["第二条", "第六条", "第二十七条", "第四十七条", "第四十八条", "第五十条"],
    "中华人民共和国个人信息保护法": ["第十三条", "第十四条", "第十七条", "第二十八条", "第五十一条", "第六十六条"],
    "中华人民共和国消费者权益保护法": ["第七条", "第八条", "第二十四条", "第二十五条", "第五十五条"],
    "中华人民共和国保险法": ["第十条", "第十六条", "第十七条", "第二十三条", "第六十条"],
}


# 合订基准日早于后续修正案的法律只收录未受修订影响/已核对的精选条号，不做全文均匀外推
PREFERRED_ONLY = {"中华人民共和国刑法"}


def _pick_evenly(
    articles: list[dict[str, Any]], count: int, preferred: list[str], title: str = ""
) -> list[dict[str, Any]]:
    by_no = {a["article_no"]: a for a in articles if len(a["content"].strip()) >= 15}
    chosen: dict[str, dict[str, Any]] = {}
    for no in preferred:
        if no in by_no and len(chosen) < count:
            chosen[no] = by_no[no]
    if title in PREFERRED_ONLY:
        return [a for a in articles if a["article_no"] in chosen]
    remaining = [a for a in articles if a["article_no"] not in chosen and len(a["content"].strip()) >= 15]
    need = count - len(chosen)
    if need > 0 and remaining:
        for i in range(need):
            idx = min(len(remaining) - 1, round(i * (len(remaining) - 1) / max(1, need - 1)))
            chosen[remaining[idx]["article_no"]] = remaining[idx]
    # 按原文条号在全文中的顺序输出，便于阅读与检索
    order = {a["article_no"]: idx for idx, a in enumerate(articles)}
    return sorted(chosen.values(), key=lambda a: order[a["article_no"]])


def _find_exact_law(client: httpx.Client, title: str) -> dict[str, Any] | None:
    payload = {
        "pageNum": 1,
        "pageSize": 10,
        "searchType": 2,
        "searchRange": 1,
        "searchContent": title,
        "sxx": [3],
        "gbrq": [],
        "sxrq": [],
        "flfgCodeId": [],
        "zdjgCodeId": [],
        "gbrqYear": [],
        "orderByParam": {"order": "-1", "sort": ""},
    }
    data = client.post(BASE + "/law-search/search/list", json=payload, timeout=25).json()
    for row in data.get("rows") or []:
        name = clean_title(row.get("title"))
        if name == title and row.get("flxz") in ("法律", "宪法") and not SKIP_TITLE_RE.search(name):
            return {
                "title": name,
                "bbbs": row["bbbs"],
                "gbrq": row.get("gbrq"),
                "sxrq": row.get("sxrq"),
                "sxx": row.get("sxx"),
                "flxz": row.get("flxz"),
                "source_url": f"{BASE}/detail?id={row['bbbs']}&type=flfg",
            }
    return None


def main() -> int:
    existing = json.loads((DATA_DIR / "npc_laws.json").read_text(encoding="utf-8"))
    versions = json.loads((DATA_DIR / "npc_law_versions.json").read_text(encoding="utf-8"))
    targets = dict(CORE_LAW_TARGETS)
    fetched_at = datetime.now(UTC).isoformat()

    replaced: dict[str, list[dict[str, Any]]] = {}
    new_versions: list[dict[str, Any]] = []
    failures: list[str] = []
    with httpx.Client(headers=HEADERS, follow_redirects=True) as client:
        for title, target in targets.items():
            try:
                law = _find_exact_law(client, title)
                if not law:
                    failures.append(f"{title}: 未检索到精确现行版本")
                    continue
                detail = _get_json(client, "/law-search/search/flfgDetails", {"bbbs": law["bbbs"]}).get("data") or {}
                cur = next((v for v in (detail.get("lsyg") or []) if v.get("highLight")), None) or {}
                ver_label = cur.get("gbrq") or law["gbrq"] or "现行有效"
                new_versions.append(
                    {
                        "law_name": title,
                        "law_code": title,
                        "version_label": ver_label,
                        "publish_date": cur.get("gbrq") or law.get("gbrq"),
                        "effective_date": law.get("sxrq"),
                        "validity": "effective",
                        "is_current": True,
                        "source_url": f"{BASE}/detail?id={(cur.get('bbbs') or law['bbbs'])}&type=flfg",
                        "pkulaw_doc_id": cur.get("bbbs") or law["bbbs"],
                        "fetched_at": fetched_at,
                    }
                )
                url = (
                    _get_json(client, "/law-search/download/pc", {"bbbs": law["bbbs"], "format": "docx"}).get("data")
                    or {}
                ).get("url")
                if not url:
                    failures.append(f"{title}: 无 DOCX 下载地址")
                    continue
                resp = client.get(url, timeout=45)
                resp.raise_for_status()
                all_articles = parse_articles(extract_docx_paragraphs(resp.content), None)
                selected = _pick_evenly(all_articles, target, PREFERRED_ARTICLES.get(title, []), title)
                min_expected = (
                    min(len(PREFERRED_ARTICLES.get(title, [])), 10) if title in PREFERRED_ONLY else min(10, target)
                )
                if len(selected) < min_expected:
                    failures.append(f"{title}: 解析条文过少（{len(all_articles)} / {len(selected)}）")
                    continue
                replaced[title] = [
                    {
                        "law_name": title,
                        "law_code": title,
                        "article_no": a["article_no"],
                        "content": a["content"],
                        "validity": "effective",
                        "effective_date": law.get("sxrq"),
                        "source": "国家法律法规数据库",
                        "version": ver_label,
                        "source_url": law["source_url"],
                        "gid": law["bbbs"],
                        "fetched_at": fetched_at,
                        "raw_sha256": sha256(a["content"]),
                        "status": "published",
                    }
                    for a in selected
                ]
                print(
                    f"[OK] {title}: total={len(all_articles)} selected={len(selected)} version={ver_label}", flush=True
                )
                time.sleep(0.4)
            except Exception as e:  # noqa: BLE001
                failures.append(f"{title}: {type(e).__name__} {str(e)[:120]}")
                print(f"[WARN] {failures[-1]}", flush=True)

    if len(replaced) < int(len(targets) * 0.8):
        print(f"[ABORT] 成功 {len(replaced)}/{len(targets)}，低于 80% 阈值，保留原数据文件", failures)
        return 1

    kept = [r for r in existing if r["law_name"] not in replaced]
    merged = kept + [r for rows in replaced.values() for r in rows]
    (DATA_DIR / "npc_laws.json").write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8")

    ver_keys = {(v["law_code"], v["version_label"]) for v in new_versions}
    merged_versions = [v for v in versions if (v["law_code"], v["version_label"]) not in ver_keys] + new_versions
    (DATA_DIR / "npc_law_versions.json").write_text(
        json.dumps(merged_versions, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print("SAVED", {"npc_articles": len(merged), "upgraded_laws": len(replaced), "failures": failures})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
