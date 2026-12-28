"""提示词版本登记表（V3.0 R2-09 / LAW-03）

治理约定：
- 所有调用 LLM 的 Agent 必须在本表登记 prompt_id / version / reviewed_by / reviewed_at；
- 修改任何提示词文本必须提升 version 并重新跑合成集 + 真实试点集回归，报告归档；
- 生产环境未登记 Agent 调用 LLM 将直接拒绝（PROMPT_VERSION_MISSING）；
- 每次 LLM 调用由 BaseAgent 将 prompt_version/prompt_sha256/model/tier/fallback 写入 agent_runs.model_meta。

命令：
    python -m backend.app.agents.prompt_registry --check
    python -m backend.app.agents.prompt_registry --json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class PromptMeta:
    prompt_id: str
    version: str
    reviewed_by: str
    reviewed_at: str
    note: str = ""


# 基线版本（2026-12-28）：所有 8 个 LLM 调用 Agent 统一 v1.0 登记
PROMPT_MANIFEST: dict[str, PromptMeta] = {
    "IntakeAgent": PromptMeta("intake.extract", "1.0", "项目技术负责人（基线登记）", "2026-12-28", "需求事实抽取"),
    "FactAgent": PromptMeta("fact.extract", "1.0", "项目技术负责人（基线登记）", "2026-12-28", "事实要素抽取"),
    "TriageAgent": PromptMeta("triage.classify", "1.0", "项目技术负责人（基线登记）", "2026-12-28", "案由分类辅助"),
    "OntologyAgent": PromptMeta("ontology.recall", "1.0", "项目技术负责人（基线登记）", "2026-12-28", "本体术语映射"),
    "RiskAgent": PromptMeta("risk.analyze", "1.0", "项目技术负责人（基线登记）", "2026-12-28", "风险识别补充"),
    "RedTeamAgent": PromptMeta("red_team.attack", "1.0", "项目技术负责人（基线登记）", "2026-12-28", "对抗审查"),
    "ResearchAgent": PromptMeta(
        "research.summarize", "1.0", "项目技术负责人（基线登记）", "2026-12-28", "检索报告摘要"
    ),
    "DraftAgent": PromptMeta("draft.fill", "1.0", "项目技术负责人（基线登记）", "2026-12-28", "模板占位填充"),
    # 数字员工角色提示词（追加到底层 Agent system 提示，保留 SECURITY_SYSTEM_PROMPT 在末尾）
    "DigitalStaffRole:intake_assistant": PromptMeta(
        "digital_staff.intake_assistant",
        "1.1",
        "项目技术负责人（工程登记，合规签字待办）",
        "2026-12-28",
        "接案分诊助理内部受控角色约束",
    ),
    "DigitalStaffRole:contract_review_assistant": PromptMeta(
        "digital_staff.contract_review_assistant",
        "1.1",
        "项目技术负责人（工程登记，合规签字待办）",
        "2026-12-28",
        "合同审查助理内部受控角色约束",
    ),
    "DigitalStaffRole:labor_assistant": PromptMeta(
        "digital_staff.labor_assistant",
        "1.1",
        "项目技术负责人（工程登记，合规签字待办）",
        "2026-12-28",
        "劳动争议专项助理内部受控角色约束",
    ),
}

_VERSION_RE = re.compile(r"^\d+\.\d+$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def get_prompt_meta(agent_name: str) -> PromptMeta | None:
    return PROMPT_MANIFEST.get(agent_name)


def get_prompt_by_id(prompt_id: str) -> PromptMeta | None:
    for meta in PROMPT_MANIFEST.values():
        if meta.prompt_id == prompt_id:
            return meta
    return None


def manifest_digest() -> str:
    payload = {k: asdict(v) for k, v in sorted(PROMPT_MANIFEST.items())}
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def validate_manifest() -> list[str]:
    """校验登记表完整性；返回错误列表（空表示通过）。"""
    errors: list[str] = []
    for agent_name, meta in PROMPT_MANIFEST.items():
        if not meta.prompt_id or not agent_name:
            errors.append(f"{agent_name}: 缺少 prompt_id")
        if not _VERSION_RE.match(meta.version):
            errors.append(f"{agent_name}: 版本格式应为 MAJOR.MINOR，实际 {meta.version!r}")
        if not _DATE_RE.match(meta.reviewed_at):
            errors.append(f"{agent_name}: reviewed_at 应为 YYYY-MM-DD，实际 {meta.reviewed_at!r}")
        if not meta.reviewed_by:
            errors.append(f"{agent_name}: 缺少 reviewed_by")
    ids = [m.prompt_id for m in PROMPT_MANIFEST.values()]
    if len(ids) != len(set(ids)):
        errors.append("prompt_id 存在重复")
    return errors


def manifest_snapshot() -> dict:
    return {
        "manifest_sha256": manifest_digest(),
        "entries": {k: asdict(v) for k, v in sorted(PROMPT_MANIFEST.items())},
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="提示词版本登记表")
    parser.add_argument("--check", action="store_true", help="校验登记表完整性")
    parser.add_argument("--json", action="store_true", help="输出 JSON 快照")
    args = parser.parse_args(argv)

    errors = validate_manifest()
    if args.json:
        print(json.dumps({"errors": errors, **manifest_snapshot()}, ensure_ascii=False, indent=2))
    elif args.check:
        if errors:
            print("PROMPT_MANIFEST_INVALID:")
            for err in errors:
                print(" -", err)
        else:
            print(f"PROMPT_MANIFEST_OK entries={len(PROMPT_MANIFEST)} sha256={manifest_digest()}")
    else:
        for name, meta in sorted(PROMPT_MANIFEST.items()):
            print(f"{name}: {meta.prompt_id} v{meta.version} reviewed={meta.reviewed_at} by={meta.reviewed_by}")
        print("manifest_sha256:", manifest_digest())
    if args.check or args.json:
        return 0 if not errors else 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
