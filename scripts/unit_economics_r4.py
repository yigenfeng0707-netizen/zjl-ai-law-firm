"""R4-06 单位经济测算模型（SPEC SCALE-05 / §7.4 成本底线：单案 LLM+基础设施成本 ≤ 定价 40%）

纯标准库计算工具：将成本看板实测单案 LLM 成本 + 云基础设施月成本代入，测算三档套餐毛利与盈亏平衡。
注意：SPEC §7.4 年订阅建议价仅为待商业验证的参考占位值，默认占位可用 --price-* 覆盖；3 家试点复盘须外部数据。
"""

from __future__ import annotations

import argparse
import json
from dataclasses import dataclass


@dataclass(frozen=True)
class UnitEconomicInput:
    price_annual_cny: float
    infra_monthly_cny: float
    cases_per_month: int
    llm_cost_per_case_cny: float
    max_users: int

    def compute(self) -> dict:
        if (
            self.price_annual_cny <= 0
            or self.cases_per_month < 0
            or self.llm_cost_per_case_cny < 0
            or self.infra_monthly_cny < 0
        ):
            raise ValueError("收入、成本参数必须为非负且年订阅价大于 0")
        revenue_month = self.price_annual_cny / 12.0
        llm_total = self.cases_per_month * self.llm_cost_per_case_cny
        direct_cost = llm_total + self.infra_monthly_cny
        gross_profit = revenue_month - direct_cost
        cost_ratio = direct_cost / revenue_month if revenue_month > 0 else 0.0
        gross_margin = 1.0 - cost_ratio
        # 单案完全分摊成本（含基础设施分摊）
        per_case_total = (
            (self.llm_cost_per_case_cny + self.infra_monthly_cny / max(1, self.cases_per_month))
            if self.cases_per_month > 0
            else None
        )
        # 达到 40% 成本红线所能承受的最大月案件量（超出后单所 LLM+infra 占比超线）
        max_cases_for_40pct = (
            max(0.0, (0.4 * revenue_month - self.infra_monthly_cny) / self.llm_cost_per_case_cny)
            if self.llm_cost_per_case_cny > 0
            else None
        )
        # 盈亏平衡所需月案件量（收入=成本；若 LLM 为 0 则盈亏平衡与案件量无关）
        breakeven_cases = (
            max(0.0, (revenue_month - self.infra_monthly_cny) / self.llm_cost_per_case_cny)
            if self.llm_cost_per_case_cny > 0
            else None
        )
        return {
            "price_annual_cny": round(self.price_annual_cny, 2),
            "price_monthly_cny": round(revenue_month, 2),
            "infra_monthly_cny": round(self.infra_monthly_cny, 2),
            "llm_cost_per_case_cny": round(self.llm_cost_per_case_cny, 4),
            "cases_per_month": self.cases_per_month,
            "llm_total_monthly_cny": round(llm_total, 2),
            "direct_cost_monthly_cny": round(direct_cost, 2),
            "gross_profit_monthly_cny": round(gross_profit, 2),
            "breakeven_cases_per_month": round(breakeven_cases, 1) if breakeven_cases is not None else None,
            "per_case_full_cost_cny": round(per_case_total, 2) if per_case_total is not None else None,
            "cost_to_price_ratio_pct": round(cost_ratio * 100, 2),
            "gross_margin_pct": round(gross_margin * 100, 2),
            "meets_40pct_cost_ceiling": cost_ratio <= 0.40,
            "max_cases_for_40pct_ceiling": round(max_cases_for_40pct, 1) if max_cases_for_40pct is not None else None,
            "note": "年订阅价格为待验证占位参数；毛利率按单所独享一套基础设施保守口径估算，多租户共享部署时可按租户数分摊基础设施成本。",
            "max_users": self.max_users,
        }


def compute_unit_economics(
    price_annual: float, infra_monthly: float, cases: int, llm_per_case: float, max_users: int
) -> dict:
    return UnitEconomicInput(price_annual, infra_monthly, cases, llm_per_case, max_users).compute()


def main() -> int:
    ap = argparse.ArgumentParser(description="单案成本与套餐报价测算（SPEC SCALE-05）")
    ap.add_argument(
        "--infra-monthly-cny",
        type=float,
        default=500.0,
        help="单套实例月基础设施成本（ECS/带宽/存储，按实际云账单填写）",
    )
    ap.add_argument("--cases-per-month", type=int, default=60, help="预估单所月案件量")
    ap.add_argument(
        "--llm-cost-per-case-cny", type=float, default=15.0, help="单案 LLM 成本（应从成本看板实测取值代入）"
    )
    ap.add_argument("--price-basic-annual", type=float, default=36000.0)
    ap.add_argument("--price-pro-annual", type=float, default=96000.0)
    ap.add_argument("--price-group-annual", type=float, default=240000.0)
    args = ap.parse_args()

    tiers = {
        "basic": compute_unit_economics(
            args.price_basic_annual, args.infra_monthly_cny, args.cases_per_month, args.llm_cost_per_case_cny, 10
        ),
        "pro": compute_unit_economics(
            args.price_pro_annual, args.infra_monthly_cny, args.cases_per_month, args.llm_cost_per_case_cny, 30
        ),
        "group": compute_unit_economics(
            args.price_group_annual, args.infra_monthly_cny, args.cases_per_month, args.llm_cost_per_case_cny, 100
        ),
    }
    print(json.dumps(tiers, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
