"""知识库上线核验（V3.0 R1-04 / R1-06）

在目标环境（容器内）执行：
    python -m backend.app.knowledge.verify_rollout --sample 20
    python -m backend.app.knowledge.verify_rollout --sample 20 --json

检查内容：
1. 发布态规模阈值（现行有效法名/条文、版本链、判例、模板、规则、本体、向量块）
2. 发布态守卫抽样：LawLibrary.search 不得返回草稿/非现行条目（铁律②）
3. 引用抽样：随机确定性抽取 N 条现行有效法条，verify_citation 必须全部通过且可溯源
退出码：0=通过，1=存在失败项。
"""

from __future__ import annotations

import argparse
import json
from collections import Counter

from sqlalchemy import select

from backend.app.db.session import get_session_sync
from backend.app.knowledge.law_library import LawLibrary
from backend.app.models import (
    DocTemplate,
    KbChunk,
    LawArticle,
    LawVersion,
    OntologyEntity,
    OntologyRelation,
    Precedent,
    RiskRule,
)

THRESHOLDS = {
    "distinct_effective_laws": 100,
    "effective_laws": 400,
    "law_versions": 100,
    "precedents_total": 50,
    "templates_published": 30,
    "risk_rules_published_enabled": 50,
    "ontology_entities": 40,
    "ontology_relations": 10,
}


def _is_published(status: str | None) -> bool:
    return status in (None, "published")


def collect_report(sample_size: int = 20) -> dict:
    db = get_session_sync()
    try:
        laws = list(db.execute(select(LawArticle)).scalars())
        published_effective = [x for x in laws if _is_published(x.status) and x.validity == "effective"]
        unpublished = [x for x in laws if not _is_published(x.status)]
        source_counter = Counter(x.source or "unspecified" for x in laws)

        precedents = list(db.execute(select(Precedent)).scalars())
        precedents_published = [p for p in precedents if _is_published(p.status) and p.validity == "effective"]
        templates = list(db.execute(select(DocTemplate)).scalars())
        templates_published = [t for t in templates if _is_published(t.status)]
        rules = list(db.execute(select(RiskRule)).scalars())
        rules_published = [r for r in rules if _is_published(r.status) and r.enabled]

        counts = {
            "laws_total": len(laws),
            "effective_laws": len(published_effective),
            "distinct_effective_laws": len({x.law_name for x in published_effective}),
            "draft_or_unpublished_laws": len(unpublished),
            "law_versions": db.query(LawVersion).count(),
            "precedents_total": len(precedents),
            "precedents_published": len(precedents_published),
            "templates_total": len(templates),
            "templates_published": len(templates_published),
            "risk_rules_total": len(rules),
            "risk_rules_published_enabled": len(rules_published),
            "ontology_entities": db.query(OntologyEntity).count(),
            "ontology_relations": db.query(OntologyRelation).count(),
            "kb_chunks": db.query(KbChunk).count(),
        }

        failures: list[str] = []
        warnings: list[str] = []

        for key, minimum in THRESHOLDS.items():
            if counts.get(key, 0) < minimum:
                failures.append(f"规模阈值未达标: {key}={counts.get(key, 0)} < {minimum}")

        if counts["draft_or_unpublished_laws"]:
            warnings.append(f"存在 {counts['draft_or_unpublished_laws']} 条草稿/未发布法条，需运营复核后发布")
        if counts["precedents_published"] < counts["precedents_total"]:
            warnings.append(
                f"判例发布态 {counts['precedents_published']}/{counts['precedents_total']}，"
                "未发布条目不会参与检索（双人复核后发布）"
            )

        # 发布态守卫抽样：检索结果只能包含 published + effective
        lib = LawLibrary(db)
        guard_violations: list[str] = []
        for kw in ("合同", "劳动", "赔偿", "法律"):
            for row in lib.search(kw, limit=50):
                if not _is_published(row.status) or row.validity != "effective":
                    guard_violations.append(
                        f"{row.law_name} {row.article_no} status={row.status} validity={row.validity}"
                    )
        if guard_violations:
            failures.append(f"检索守卫失败: {len(guard_violations)} 条非发布/非现行条目被检索返回")

        # 引用抽样：确定性地取前 N 条现行有效法条
        sample_rows = sorted(published_effective, key=lambda x: (x.law_name, x.article_no))[:sample_size]
        citations = []
        for row in sample_rows:
            check = lib.verify_citation(row.law_name, row.article_no)
            has_source = bool(row.source_url or row.source)
            citations.append(
                {
                    "law_name": row.law_name,
                    "article_no": row.article_no,
                    "validity": row.validity,
                    "status": row.status,
                    "ok": check.ok,
                    "reason": check.reason,
                    "has_source": has_source,
                    "source_url": row.source_url,
                    "source": row.source,
                }
            )
        failed_citations = [c for c in citations if not c["ok"]]
        missing_source = [c for c in citations if not c["has_source"]]
        if failed_citations:
            failures.append(f"引用抽样未通过: {len(failed_citations)}/{len(citations)}")
        if missing_source:
            failures.append(f"引用抽样缺少来源: {len(missing_source)}/{len(citations)}")
        if len(citations) < sample_size:
            failures.append(f"可抽样法条不足: {len(citations)} < {sample_size}")

        return {
            "passed": not failures,
            "counts": counts,
            "sources": dict(source_counter),
            "guard_violations": guard_violations[:20],
            "citation_sample_size": len(citations),
            "citation_all_ok": not failed_citations and not missing_source,
            "citations": citations,
            "failures": failures,
            "warnings": warnings,
        }
    finally:
        db.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="知识库上线核验（V3.0 R1-04/R1-06）")
    parser.add_argument("--sample", type=int, default=20, help="引用抽样条数（默认 20）")
    parser.add_argument("--json", action="store_true", help="输出完整 JSON")
    args = parser.parse_args(argv)

    report = collect_report(sample_size=max(1, args.sample))
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print("== 知识库上线核验 ==")
        for key, value in report["counts"].items():
            print(f"  {key}: {value}")
        print("  sources:", json.dumps(report["sources"], ensure_ascii=False))
        print(f"  引用抽样: {report['citation_sample_size']} 条, 全部通过: {report['citation_all_ok']}")
        for item in report["citations"]:
            flag = "OK" if item["ok"] and item["has_source"] else "FAIL"
            print(f"    [{flag}] 《{item['law_name']}》{item['article_no']} status={item['status']}")
        for warn in report["warnings"]:
            print(f"  WARN: {warn}")
        for failure in report["failures"]:
            print(f"  FAIL: {failure}")
        print("RESULT:", "PASS" if report["passed"] else "FAIL")
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
