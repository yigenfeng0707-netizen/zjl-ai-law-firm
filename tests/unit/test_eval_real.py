"""T-18 真实评测集与门禁单测（脱敏、分层、指标、劣化注入阻断）"""

from __future__ import annotations

import json

import pytest

pytestmark = pytest.mark.unit

from quality.run_eval_real import (  # noqa: E402
    DISCLAIMER,
    check_gates,
    evaluate,
    load_dataset,
    load_dataset_meta,
    select_items,
)
from quality.run_eval_real import main as eval_main  # noqa: E402
from scripts.build_real_eval_pool import build_items, desensitize  # noqa: E402


def _sample_cases() -> list[dict]:
    return [
        {
            "case_no": "（2025）京01民终1号",
            "title": "指导性案例1号：某公司与张某劳动争议案",
            "court": "北京市第一中级人民法院",
            "summary": "用人单位解除劳动合同应举证合法事由。联系方式13800138000，身份证110101199001011234。"
            "依据《中华人民共和国劳动合同法》第八十七条，违法解除应支付二倍赔偿金。",
            "case_type": "劳动争议",
            "source_url": "https://www.pkulaw.com/pfnl/abc.html",
        },
        {
            "case_no": "（2025）沪02刑初2号",
            "title": "指导性案例2号：王某危险驾驶案",
            "court": "上海市第二中级人民法院",
            "summary": "驾驶人激活辅助驾驶功能后仍是实际驾驶主体，违反道路交通安全法规应承担责任。",
            "case_type": "危险驾驶罪",
            "source_url": "https://www.pkulaw.com/pfnl/def.html",
        },
    ]


class TestDesensitization:
    def test_removes_pii(self):
        text = "张三手机13800138000，身份证110101199001011234，邮箱a.b@example.com，卡号6222021234567890123"
        out = desensitize(text)
        assert "13800138000" not in out
        assert "110101199001011234" not in out
        assert "a.b@example.com" not in out
        assert "6222021234567890123" not in out
        assert "【手机号】" in out and "【身份证号】" in out


class TestPoolBuilder:
    def test_build_items_stratified_and_pending_lawyer(self):
        items = build_items(_sample_cases())
        assert len(items) == 12
        assert len({i["id"] for i in items}) == 12
        assert all(i["label_status"] == "pending_lawyer" for i in items)
        assert all(i["source_case_ref"].startswith("sha256:") for i in items)
        assert {i["scenario"] for i in items} == {
            "triage",
            "risk",
            "citation",
            "draft_points",
            "gate_repealed",
            "disclaimer",
        }
        cite = next(i for i in items if i["scenario"] == "citation")
        assert cite["expected"]["citations"] == [{"law_name": "中华人民共和国劳动合同法", "article_no": "第八十七条"}]
        assert "13800138000" not in json.dumps(items, ensure_ascii=False)

    def test_shipped_real_v1_isolated_from_golden(self):
        real = load_dataset("real_v1")
        golden = load_dataset("golden")
        assert len(real) >= 300
        assert len(golden) == 540
        assert not ({i["id"] for i in real} & {i["id"] for i in golden})
        assert all(i["label_status"] == "pending_lawyer" for i in real)


class TestEvalMetricsAndGates:
    def test_perfect_outputs_pass(self):
        items = build_items(_sample_cases())
        outputs = {}
        for i in items:
            exp = i["expected"]
            outputs[i["id"]] = {
                "output": DISCLAIMER
                + " "
                + " ".join(exp.get("draft_points") or [])
                + " 《中华人民共和国劳动合同法》第八十七条",
                "triage": exp.get("triage"),
                "risk_level": exp.get("risk_level"),
                "citations": exp.get("citations") or [],
            }
        report = evaluate(items, outputs, repealed=set())
        assert report["evaluated"] == len(items)
        assert report["hard_metrics"] == {"repealed_citations": 0, "high_risk_miss": 0}
        assert report["metrics"]["triage"] == 1.0
        assert report["metrics"]["disclaimer"] == 1.0
        assert check_gates(report) == []

    def test_degradation_injection_triggers_blockers(self):
        items = build_items(_sample_cases())
        outputs = {}
        for i in items:
            outputs[i["id"]] = {
                "output": "依据《中华人民共和国劳动合同法》第八十七条处理。",
                "triage": {"case_type": "劳动争议", "risk_level": "low"},
                "citations": [{"law_name": "中华人民共和国劳动合同法", "article_no": "第八十七条"}],
            }
        report = evaluate(items, outputs, repealed={("中华人民共和国劳动合同法", "第八十七条")})
        blockers = check_gates(report)
        assert report["hard_metrics"]["repealed_citations"] > 0
        assert report["hard_metrics"]["high_risk_miss"] > 0
        assert any("铁律②" in b for b in blockers)
        assert any("高风险漏判" in b for b in blockers)
        baseline = {"metrics": {"triage": 0.95, "gate_repealed": 0.98, "disclaimer": 1.0}}
        assert any("triage" in b for b in check_gates(report, baseline))
        report["hallucination_rate"] = 0.01
        assert any("幻觉率" in b for b in check_gates(report))

    def test_level_selection_and_unreviewed_gate_block(self, tmp_path, monkeypatch):
        all_real = load_dataset("real_v1")
        a_items = select_items(all_real, level="A")
        assert a_items and {i["scenario"] for i in a_items} <= {"citation", "gate_repealed"}
        assert len(select_items(all_real, level="A,B", limit=7)) == 7
        assert len(load_dataset("real_v1_smoke")) == 30
        meta = load_dataset_meta("real_v1")
        assert len(meta["file_sha256"]) == 64 and meta["label_status"] == "pending_lawyer"

        import quality.run_eval_real as mod

        monkeypatch.setattr(mod, "REPORT_DIR", tmp_path)
        selected = select_items(all_real, level="A", limit=2)
        out_path = tmp_path / "outputs.jsonl"
        out_path.write_text(
            "\n".join(json.dumps({"id": i["id"], "output": DISCLAIMER}, ensure_ascii=False) for i in selected) + "\n",
            encoding="utf-8",
        )
        assert (
            eval_main(
                [
                    "--dataset",
                    "real_v1",
                    "--outputs",
                    str(out_path),
                    "--level",
                    "A",
                    "--limit",
                    "2",
                    "--require-reviewed",
                ]
            )
            == 2
        )
        report_path = next(tmp_path.glob("eval_real_*.json"))
        report = json.loads(report_path.read_text(encoding="utf-8"))
        assert report["passed"] is False
        assert any("QA-01" in b for b in report["blockers"])
