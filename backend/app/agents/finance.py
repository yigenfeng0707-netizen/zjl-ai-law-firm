"""FinanceAgent —— 成本 & 账单核算（SPEC 1.3.2）

职责：
- 单案成本核算：模型调用成本（按档位计价）+ Agent 执行耗时
- 账单生成：基础服务费 + 模型成本加成（对账依据）

确定性计算，数据源为 agent_runs 运行记录（审计可溯）。
"""

from __future__ import annotations

from sqlalchemy import select

from backend.app.agents.base import AgentContext, BaseAgent
from backend.app.agents.state import mark_done
from backend.app.models import AgentRun

# 模型档位单价（元/千 token，示例 tariff；实际以采购合同价为准，版本化配置）
MODEL_TARIFF = {
    "low": 0.002,
    "mid": 0.008,
    "high": 0.020,
    "private": 0.000,  # 本地私有化：无 token 计费，仅硬件折旧（单列）
}
BASE_SERVICE_FEE = 50.0  # 单案基础服务费（元）


class FinanceAgent(BaseAgent):
    name = "FinanceAgent"
    description = "成本 & 账单核算"
    complexity = "low"
    sensitivity = "internal"  # 财务数据内部级
    timeout_seconds = 60
    max_retries = 0

    def input_keys(self) -> list[str]:
        return ["case_id", "delivery_result"]

    def run(self, state: dict, ctx: AgentContext) -> dict:
        runs = ctx.db.execute(
            select(AgentRun).where(AgentRun.case_id == state["case_id"])
        ).scalars()

        by_tier: dict[str, dict] = {}
        total_duration = 0
        run_count = 0
        for r in runs:
            run_count += 1
            total_duration += r.duration_ms or 0
            meta = {}
            if r.model_meta:
                import json

                try:
                    meta = json.loads(r.model_meta)
                except (ValueError, TypeError):
                    meta = {}
            tier = meta.get("tier", "mid")
            slot = by_tier.setdefault(tier, {"calls": 0, "duration_ms": 0, "tokens_est": 0})
            slot["calls"] += 1
            slot["duration_ms"] += r.duration_ms or 0
            # mock 模式无真实 token；按耗时估算（仅成本核算口径，非计费依据）
            slot["tokens_est"] += int((r.duration_ms or 0) / 10)

        model_cost = sum(
            slot["tokens_est"] / 1000.0 * MODEL_TARIFF.get(tier, 0.008)
            for tier, slot in by_tier.items()
        )
        bill_amount = round(BASE_SERVICE_FEE + model_cost, 2)
        try:
            from backend.app.metrics import CASE_COST, MODEL_COST

            CASE_COST.set(bill_amount)
            for tier, slot in by_tier.items():
                tier_cost = slot["tokens_est"] / 1000.0 * MODEL_TARIFF.get(tier, 0.008)
                MODEL_COST.labels(tier).inc(round(tier_cost, 4))
        except Exception:  # noqa: BLE001
            pass

        result = {
            "bill_id": f"BILL-{state['case_id'][-8:]}",
            "run_count": run_count,
            "by_tier": by_tier,
            "total_duration_ms": total_duration,
            "model_cost": round(model_cost, 4),
            "base_service_fee": BASE_SERVICE_FEE,
            "bill_amount": bill_amount,
            "currency": "CNY",
            "done": True,
        }
        return {**mark_done(state, self.name), "finance_result": result}
