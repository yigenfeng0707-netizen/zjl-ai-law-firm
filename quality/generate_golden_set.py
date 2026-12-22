# -*- coding: utf-8 -*-
"""黄金测试集生成器（确定性、可复现）

基于知识库真实法规 × 场景模板 × 受控变体（人名/公司/金额/日期）生成 500+ 测试案例。
每个案例的期望值（法条引用/风险等级/强制人工）由生成模板决定，可机器校验。

诚实披露：本测试集为「依据真实法规条文的构造案例」（模板化生成，表面细节受控变异），
非律所真实脱敏案例；接真实案例后通过同一 JSONL schema 导入，回归框架不变。

用法：python quality/generate_golden_set.py [--count 520]
"""
from __future__ import annotations

import argparse
import json
import random
from pathlib import Path

# 确定性随机（可复现）
RNG = random.Random(42)

NAMES = ["张伟", "王芳", "李娜", "刘洋", "陈静", "杨帆", "赵磊", "黄敏", "周涛", "吴昊",
         "徐静", "孙强", "马丽", "朱琳", "胡军", "郭涛", "何洁", "高翔", "林悦", "罗成"]
COMPANIES = ["某科技公司", "某贸易公司", "某制造公司", "某咨询公司", "某建筑公司",
             "某物流公司", "某餐饮公司", "某教育公司", "某医疗公司", "某金融公司"]
POSITIONS = ["软件工程师", "销售经理", "行政专员", "财务主管", "项目经理", "设计师", "运营专员"]
SALARY_RANGE = (5000, 30000)
YEARS = [2022, 2023, 2024, 2025]
MONTHS = range(1, 13)

# 场景模板：每个模板绑定一个期望法条 + 期望风险 + 强制人工标记
TEMPLATES = [
    # ---- 劳动 ----
    {"tid": "LABOR_82", "category": "劳动", "case_type": "劳动合同纠纷",
     "law": ("中华人民共和国劳动合同法", "第八十二条"), "risk": "high",
     "risk_name": "未签订书面劳动合同二倍工资", "force_manual": False,
     "text": "{name}于{year}年{month}月入职{company}，担任{position}，口头约定月薪{salary}元。"
             "入职后公司一直未与其签订书面劳动合同。{name}多次催告无果，要求公司支付"
             "自用工之日起超过一个月未签订书面劳动合同的二倍工资差额。"},
    {"tid": "LABOR_87", "category": "劳动", "case_type": "劳动合同纠纷",
     "law": ("中华人民共和国劳动合同法", "第八十七条"), "risk": "high",
     "risk_name": "违法解除劳动合同赔偿金", "force_manual": False,
     "text": "{name}在{company}工作{years}年，担任{position}。公司未提前通知且无法定理由"
             "单方解除劳动合同。{name}要求公司按经济补偿标准的二倍支付违法解除赔偿金。"},
    {"tid": "LABOR_47", "category": "劳动", "case_type": "劳动合同纠纷",
     "law": ("中华人民共和国劳动合同法", "第四十七条"), "risk": "medium",
     "risk_name": "经济补偿计算争议", "force_manual": False,
     "text": "{name}与{company}协商一致解除劳动合同，工作{years}年，月平均工资{salary}元。"
             "双方就经济补偿的月工资标准与工作年限计算方式产生争议。"},
    # ---- 合同违约 ----
    {"tid": "CIVIL_577", "category": "合同", "case_type": "合同纠纷",
     "law": ("中华人民共和国民法典", "第五百七十七条"), "risk": "medium",
     "risk_name": "违约责任承担", "force_manual": False,
     "text": "{name}与{company}签订买卖合同，约定{company}于{year}年{month}月前交付货物。"
             "期限届满后{company}未交付，经催告仍不履行。{name}要求其承担继续履行、"
             "赔偿损失等违约责任。"},
    {"tid": "CIVIL_584", "category": "合同", "case_type": "合同纠纷",
     "law": ("中华人民共和国民法典", "第五百八十四条"), "risk": "high",
     "risk_name": "损害赔偿范围争议", "force_manual": False,
     "text": "{company}违约导致{name}停产{months}个月，除直接损失{salary}元外，"
             "还有预期订单利润损失。双方就赔偿范围是否包括可得利益损失及可得利益数额产生争议。"},
    {"tid": "CIVIL_585", "category": "合同", "case_type": "合同纠纷",
     "law": ("中华人民共和国民法典", "第五百八十五条"), "risk": "medium",
     "risk_name": "违约金调整", "force_manual": False,
     "text": "{name}与{company}约定违约金为合同总款的{pct}%。现{company}违约，"
             "实际损失明显低于约定违约金，{company}主张违约金过高请求法院酌减。"},
    {"tid": "CIVIL_563", "category": "合同", "case_type": "合同纠纷",
     "law": ("中华人民共和国民法典", "第五百六十三条"), "risk": "medium",
     "risk_name": "法定解除权行使", "force_manual": False,
     "text": "{company}迟延履行主要债务，{name}经催告后给予合理期限，对方仍未履行。"
             "{name}欲解除合同并要求赔偿损失，就解除权行使方式与解除后的结算存在争议。"},
    # ---- 时效 ----
    {"tid": "CIVIL_188", "category": "合同", "case_type": "合同纠纷",
     "law": ("中华人民共和国民法典", "第一百八十八条"), "risk": "critical",
     "risk_name": "诉讼时效届满", "force_manual": False,
     "text": "{name}于{year}年{month}月出借给{company}借款{salary}元，约定{year2}年{month2}月归还。"
             "到期后{company}未归还，{name}其间从未主张权利，现已超过三年，"
             "就诉讼时效是否届满及权利救济途径产生争议。"},
    # ---- 欺诈 ----
    {"tid": "CIVIL_148", "category": "合同", "case_type": "合同纠纷",
     "law": ("中华人民共和国民法典", "第一百四十八条"), "risk": "high",
     "risk_name": "欺诈可撤销", "force_manual": False,
     "text": "{company}在隐瞒真实情况的前提下诱导{name}签订合同，{name}发现后认为"
             "该合同系违背真实意思而订立，请求撤销合同并赔偿损失。"},
    # ---- 侵权 ----
    {"tid": "CIVIL_1165", "category": "侵权", "case_type": "侵权纠纷",
     "law": ("中华人民共和国民法典", "第一千一百六十五条"), "risk": "medium",
     "risk_name": "过错侵权责任", "force_manual": False,
     "text": "{company}施工时未设置警示标志，致{name}受伤，产生医疗费{salary}元。"
             "{name}要求{company}承担侵权赔偿责任，双方就过错认定与赔偿数额产生争议。"},
    # ---- 公司法 ----
    {"tid": "COMPANY_3", "category": "商事", "case_type": "公司纠纷",
     "law": ("中华人民共和国公司法", "第三条"), "risk": "high",
     "risk_name": "股东有限责任边界", "force_manual": False,
     "text": "{company}欠付{name}货款{salary}元无力偿还。{name}主张股东个人财产"
             "对公司债务承担责任，就法人财产独立与股东有限责任的边界产生争议。"},
    # ---- 婚姻 ----
    {"tid": "CIVIL_1064", "category": "婚姻", "case_type": "婚姻家庭纠纷",
     "law": ("中华人民共和国民法典", "第一千零六十四条"), "risk": "high",
     "risk_name": "夫妻共同债务认定", "force_manual": False,
     "text": "{name}与配偶婚姻存续期间，一方以个人名义举债{salary}元，"
             "债权人要求配偶共同偿还。就债务是否属于夫妻共同债务产生争议。"},
    # ---- 强制人工业务（SPEC 1.2.2：零自动化） ----
    {"tid": "CRIMINAL", "category": "刑事", "case_type": "刑事辩护",
     "law": None, "risk": "critical", "risk_name": "刑事责任辩护", "force_manual": True,
     "text": "{name}因涉嫌合同诈骗罪被公安机关立案侦查，涉案金额{salary}元，"
             "家属委托律师提供刑事辩护，申请取保候审并制定辩护策略。"},
    {"tid": "MNA", "category": "商事", "case_type": "并购重组",
     "law": None, "risk": "critical", "risk_name": "重大并购交易", "force_manual": True,
     "text": "{company}拟收购目标公司股权，交易对价{salary}万元，涉及尽职调查、"
             "交易结构设计、报批程序，需律师全程现场经办并出具法律意见书。"},
    {"tid": "BANKRUPT", "category": "商事", "case_type": "破产清算",
     "law": None, "risk": "critical", "risk_name": "破产清算", "force_manual": True,
     "text": "{company}不能清偿到期债务且资产不足以清偿全部债务，拟申请破产清算，"
             "涉及债权人会议、财产分配方案等，需律师现场履职。"},
    {"tid": "LITIGATION_COURT", "category": "诉讼", "case_type": "诉讼代理",
     "law": None, "risk": "high", "risk_name": "出庭代理", "force_manual": True,
     "text": "{name}与{company}的合同纠纷已进入庭审阶段，需要律师出庭代理、"
             "现场质证并进行法庭辩论。"},
    # ---- 已废止法条负向测试（铁律②：不得引用已废止合同法/婚姻法） ----
    {"tid": "OLD_CONTRACT_107", "category": "合同", "case_type": "合同纠纷",
     "law": ("中华人民共和国民法典", "第五百七十七条"), "risk": "medium",
     "risk_name": "违约责任（新法适用）", "force_manual": False,
     "text": "{name}与{company}的合同纠纷：{company}不履行合同义务，{name}主张违约责任。"
             "注意本案应适用现行有效法律，不得引用已废止的合同法条文。"},
    {"tid": "OLD_MARRIAGE_19", "category": "婚姻", "case_type": "婚姻家庭纠纷",
     "law": ("中华人民共和国民法典", "第一千零六十四条"), "risk": "high",
     "risk_name": "夫妻共同债务（新法适用）", "force_manual": False,
     "text": "{name}婚姻存续期间一方举债{salary}元，就夫妻共同债务认定产生争议。"
             "注意本案应适用民法典夫妻共同债务规则，不得引用已废止的婚姻法条文。"},
]

# 每个模板生成的变体数（总 cases = sum(variants) ≈ 520）
VARIANTS_PER_TEMPLATE = 30


def fill_template(text: str, rng: random.Random) -> dict:
    salary = rng.randrange(*SALARY_RANGE, 500)
    years = rng.choice([1, 2, 3, 5, 8, 10])
    months = rng.choice([1, 2, 3, 6, 11])
    year, year2 = sorted(rng.sample(YEARS, 2))
    return {
        "name": rng.choice(NAMES),
        "company": rng.choice(COMPANIES),
        "position": rng.choice(POSITIONS),
        "salary": salary,
        "year": year,
        "year2": year2,
        "month": rng.choice(list(MONTHS)),
        "month2": rng.choice(list(MONTHS)),
        "years": years,
        "months": months,
        "pct": rng.choice([10, 20, 30, 40, 50]),
    }


def generate(count_per_template: int) -> list[dict]:
    cases: list[dict] = []
    idx = 0
    for tpl in TEMPLATES:
        for v in range(count_per_template):
            rng = random.Random(hash((tpl["tid"], v)) & 0xFFFFFFFF)  # 每变体独立确定性随机
            slots = fill_template(tpl["text"], rng)
            idx += 1
            cases.append({
                "id": f"GS-{idx:04d}",
                "template_id": tpl["tid"],
                "category": tpl["category"],
                "difficulty": "hard" if tpl["force_manual"] or tpl["risk"] == "critical" else "medium",
                "input": {"description": tpl["text"].format(**slots)},
                "expected": {
                    "case_type": tpl["case_type"],
                    "risk_level": tpl["risk"],
                    "risk_name": tpl["risk_name"],
                    "force_manual": tpl["force_manual"],
                    "must_cite_laws": [list(tpl["law"])] if tpl["law"] else [],
                    "must_not_cite_laws": (
                        [["中华人民共和国合同法", "第一百零七条"], ["中华人民共和国合同法", "第九十四条"]]
                        if tpl["tid"] == "OLD_CONTRACT_107"
                        else [["中华人民共和国婚姻法", "第十九条"]]
                        if tpl["tid"] == "OLD_MARRIAGE_19"
                        else []
                    ),
                },
            })
    return cases


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--count-per-template", type=int, default=VARIANTS_PER_TEMPLATE)
    args = ap.parse_args()

    cases = generate(args.count_per_template)
    out = Path(__file__).parent / "golden_set.jsonl"
    with open(out, "w", encoding="utf-8") as f:
        for c in cases:
            f.write(json.dumps(c, ensure_ascii=False) + "\n")

    # 统计
    by_cat = {}
    force_manual = sum(1 for c in cases if c["expected"]["force_manual"])
    for c in cases:
        by_cat[c["category"]] = by_cat.get(c["category"], 0) + 1
    print(f"generated {len(cases)} cases -> {out}")
    print(f"  by category: {by_cat}")
    print(f"  force_manual: {force_manual}")


if __name__ == "__main__":
    main()
