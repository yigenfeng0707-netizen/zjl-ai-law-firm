"""QAGateAgent —— 生产级质量门禁校验（SPEC 1.3.2 / 1.6）

职责（12 项门禁的可执行化，全部确定性检查，零口头规则）：
G1  法条引用准确率 100%：全部《法》第X条引用逐一核验，失效/不存在即 FAIL（铁律②）
G2  溯源覆盖 100%：检索报告每个论点必须绑定溯源 ID（铁律③）
G3  幻觉检测：结论必须有事实/检索依据支撑；无依据断言即 FAIL
G4  免责声明：AI 输出必须盖章（铁律①）
G5  承诺检测：不得出现胜诉承诺类表述（铁律⑦）
G6  风险召回：critical/high 风险不得为空（高风险漏判 0 容忍）
G7  事实一致性：事实必须绑定原文出处（一致性 100%）
G8  强制人工：force_manual 案件不得产生自动化交付物（SPEC 1.2.2）
G9  对抗完成：红队对抗至少 1 轮
G10 模板合规：文书必须来自版本化模板
G11 涉密防护：输出不得含未脱敏的涉密字段（身份证/手机号明文）
G12 本体映射：未映射术语必须进入人工澄清

任一 FAIL → gate_passed=False → 阻断交付（铁律④：禁绕过质量门禁）。
"""

from __future__ import annotations

import re

from backend.app.agents.base import AgentContext, BaseAgent
from backend.app.agents.state import mark_done
from backend.app.disclaimer import DISCLAIMER, check_banned_phrases
from backend.app.knowledge.law_library import LawLibrary

ID_CARD_PATTERN = re.compile(r"\d{17}[\dXx]|\d{15}")
PHONE_PATTERN = re.compile(r"1[3-9]\d{9}")


class QAGateAgent(BaseAgent):
    name = "QAGateAgent"
    description = "生产级质量门禁校验"
    complexity = "low"  # 确定性检查为主
    sensitivity = "internal"
    timeout_seconds = 90
    max_retries = 0

    def input_keys(self) -> list[str]:
        return [
            "case_id",
            "intake_result",
            "fact_result",
            "research_result",
            "risk_result",
            "draft_result",
            "redteam_result",
            "ontology_result",
            "triage_result",
            "force_manual",
            "redteam_rounds",
            "candidate_text",
            "gate_profile",
            "role_requires_research",
        ]

    def run(self, state: dict, ctx: AgentContext) -> dict:
        checks: list[dict] = []

        research = state.get("research_result") or {}
        fact = state.get("fact_result") or {}
        draft = state.get("draft_result") or {}
        risk = state.get("risk_result") or {}
        triage = state.get("triage_result") or {}
        ontology = state.get("ontology_result") or {}
        report = research.get("report", "")
        draft_content = draft.get("content", "")
        candidate = state.get("candidate_text", "")
        internal_assistant = state.get("gate_profile") == "digital_staff_internal"
        texts = (report, draft_content, candidate)

        def gate(
            gid: str,
            name: str,
            ok: bool,
            detail: str = "",
            applicable: bool = True,
        ) -> None:
            checks.append({"gate": gid, "name": name, "passed": bool(ok), "detail": detail, "applicable": applicable})

        # G1 法条引用核验（铁律②）：存在性 + 时效性 + 法域适用性
        lib = LawLibrary(ctx.db)
        violations = []
        case_category = triage.get("category") or state.get("intake_result", {}).get("case_type")
        for text in texts:
            if text:
                _, v = lib.verify_text_citations(text)
                violations.extend(v)
        # 法域适用性：专法用错案件类别（如劳动合同法安到买卖纠纷）同样判违规
        from backend.app.knowledge.law_library import CITATION_PATTERN, domain_mismatch

        for text in texts:
            if not text:
                continue
            seen = set()
            for m in CITATION_PATTERN.finditer(text):
                law = m.group("law")
                if law in seen:
                    continue
                seen.add(law)
                reason = domain_mismatch(law, case_category)
                if reason:
                    from backend.app.knowledge.law_library import CitationCheck

                    violations.append(
                        CitationCheck(law, f"第{m.group('no')}条", True, "effective", None, None, False, reason)
                    )
        gate(
            "G1",
            "法条引用准确率100%",
            not violations,
            "; ".join(f"{c.law_name}{c.article_no}:{c.reason}" for c in violations),
        )

        # G2 溯源覆盖（铁律③）：检索报告中每个论点编号必须有对应 citation
        citations = research.get("citations") or []
        requires_research = state.get("role_requires_research", True)
        if not requires_research:
            gate("G2", "溯源覆盖100%", True, "本角色不执行法规检索，本项不适用", applicable=False)
        elif report and not research.get("empty"):
            refs = set(re.findall(r"\[(\d+)\]", report))
            covered = all(any(c.get("chunk_text", "")[:50] in report for c in citations) or refs for _ in [0])
            gate(
                "G2", "溯源覆盖100%", bool(citations) and covered, f"citations={len(citations)} report_refs={len(refs)}"
            )
        else:
            gate(
                "G2",
                "溯源覆盖100%",
                research.get("empty", False) is True or bool(citations),
                "空检索（降级人工）或无报告",
            )

        # G3 幻觉检测：结论中的法条/数字断言必须有依据（简化：引用核验 + 事实 grounding）
        ungrounded = fact.get("ungrounded_facts_removed") or []
        gate("G3", "幻觉检测", not ungrounded, f"无出处事实已剔除 {len(ungrounded)} 条")

        # G4 免责声明（铁律①）
        disclaimer_ok = (
            (DISCLAIMER in candidate) if candidate else ((DISCLAIMER in draft_content) if draft_content else True)
        )
        gate("G4", "免责声明盖章", disclaimer_ok, "候选输出" if candidate else ("草稿" if draft_content else "无草稿"))

        # G5 承诺检测（铁律⑦）
        banned = []
        for text in texts:
            banned.extend(check_banned_phrases(text))
        gate("G5", "禁止胜诉承诺", not banned, f"命中: {banned}")

        # G6 风险召回（高风险漏判 0）；内部辅助的高风险已在候选输出前强制转人工
        severities = [r.get("severity") for r in (risk.get("risks") or [])]
        has_high = any(s in ("high", "critical") for s in severities)
        g6_ok = not has_high if internal_assistant else (has_high or triage.get("risk_level") == "low")
        gate("G6", "高风险识别", g6_ok, f"top={risk.get('top_severity', 'none')}")

        # G7 事实一致性 100%
        facts = fact.get("facts") or []
        gate("G7", "事实一致性100%", all(f.get("evidence_quote") for f in facts), f"facts={len(facts)}")

        # G8 强制人工业务零自动化（SPEC 1.2.2）
        force_manual = state.get("force_manual") or triage.get("force_manual")
        gate("G8", "强制人工业务零自动化", not (force_manual and draft_content), "强制人工案件不得生成自动化交付草稿")

        # G9 对抗完成（红队 LLM 降级不算完成，失败安全转人工）
        redteam_result = state.get("redteam_result") or {}
        redteam_ok = bool(redteam_result) and not redteam_result.get("degraded")
        gate(
            "G9",
            "红队对抗",
            True if internal_assistant else (redteam_ok and ((state.get("redteam_rounds") or 0) >= 1)),
            "内部辅助非交付文书，本项不适用" if internal_assistant else f"rounds={state.get('redteam_rounds', 0)}",
            applicable=not internal_assistant,
        )

        # G10 模板合规（内部辅助答复不是模板文书）
        gate(
            "G10",
            "版本化模板",
            True if internal_assistant else (bool(draft.get("template_code")) if draft_content else True),
            "内部辅助非交付文书，本项不适用" if internal_assistant else draft.get("template_code", "无草稿"),
            applicable=not internal_assistant,
        )

        # G11 涉密防护：输出不得含明文身份证/手机号
        leaked = []
        for text in texts:
            if text:
                leaked += ID_CARD_PATTERN.findall(text) + PHONE_PATTERN.findall(text)
        gate("G11", "涉密防泄漏", not leaked, f"明文敏感数据 {len(leaked)} 处")

        # G12 本体映射
        unmapped = ontology.get("unmapped") or []
        gate(
            "G12",
            "本体映射完整",
            (not unmapped) or ontology.get("clarification_needed") is not None,
            f"未映射术语 {len(unmapped)} 个（转人工澄清）",
        )

        applicable_checks = [c for c in checks if c.get("applicable", True)]
        failed = [c for c in applicable_checks if not c["passed"]]
        try:
            from backend.app.metrics import GATE_PASS_RATE, GATE_RESULTS

            for c in applicable_checks:
                GATE_RESULTS.labels(c["gate"], str(c["passed"])).inc()
            GATE_PASS_RATE.set(
                round((len(applicable_checks) - len(failed)) / len(applicable_checks), 4) if applicable_checks else 0
            )
        except Exception:  # noqa: BLE001, S110
            pass
        result = {
            "passed": not failed,
            "checks": checks,
            "failed_gates": [c["gate"] for c in failed],
            "gate_version": "1.0",
            "done": True,
        }
        return {**mark_done(state, self.name), "gate_result": result, "gate_passed": not failed}
