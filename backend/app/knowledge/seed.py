"""知识库种子数据（幂等可重复执行）

数据准确性声明：法规条文为现行有效法律的真实条文（来源：全国人大公报）；
已废止条款标注废止依据，用于铁律②（失效法条禁参与推理）的强制拦截验证。
判例仅收录最高人民法院指导性案例（可公开核验）。
新增法规/本体/规则入库 = 数据运营行为，须走版本化审批（SPEC 1.4.2）。

用法：python -m backend.app.knowledge.seed
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.knowledge.data.ontology_extra import ONTOLOGY_EXTRA, ONTOLOGY_RELATIONS_EXTRA
from backend.app.knowledge.data.risk_rules_extra import RISK_RULES_EXTRA
from backend.app.knowledge.data.templates_extra import TEMPLATES_EXTRA
from backend.app.knowledge.rag import KnowledgeRAG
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

logger = logging.getLogger(__name__)


def _to_date(s):
    from datetime import date, datetime

    if not s:
        return None
    if isinstance(s, (datetime, date)):
        return s
    text = str(s).strip()
    if "T" in text or " " in text:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    return datetime.strptime(text, "%Y-%m-%d")


# ================= 法规库 =================

LAWS = [
    # ---- 中华人民共和国民法典（2021-01-01 施行，现行有效） ----
    {
        "law_name": "中华人民共和国民法典",
        "article_no": "第一百八十八条",
        "content": "向人民法院请求保护民事权利的诉讼时效期间为三年。法律另有规定的，依照其规定。"
        "诉讼时效期间自权利人知道或者应当知道权利受到损害以及义务人之日起计算。"
        "法律另有规定的，依照其规定。但是，自权利受到损害之日起超过二十年的，人民法院不予保护；"
        "有特殊情况的，人民法院可以根据权利人的申请决定延长。",
        "effective_date": "2021-01-01",
        "source": "全国人民代表大会公报",
    },
    {
        "law_name": "中华人民共和国民法典",
        "article_no": "第一百四十八条",
        "content": "一方以欺诈手段，使对方在违背真实意思的情况下实施的民事法律行为，受欺诈方有权请求人民法院或者仲裁机构予以撤销。",
        "effective_date": "2021-01-01",
        "source": "全国人民代表大会公报",
    },
    {
        "law_name": "中华人民共和国民法典",
        "article_no": "第五百六十三条",
        "content": "有下列情形之一的，当事人可以解除合同：（一）因不可抗力致使不能实现合同目的；"
        "（二）在履行期限届满前，当事人一方明确表示或者以自己的行为表明不履行主要债务；"
        "（三）当事人一方迟延履行主要债务，经催告后在合理期限内仍未履行；"
        "（四）当事人一方迟延履行债务或者有其他违约行为致使不能实现合同目的；"
        "（五）法律规定的其他情形。以持续履行的债务为内容的不定期合同，当事人可以随时解除合同，"
        "但是应当在合理期限之前通知对方。",
        "effective_date": "2021-01-01",
        "source": "全国人民代表大会公报",
    },
    {
        "law_name": "中华人民共和国民法典",
        "article_no": "第五百七十七条",
        "content": "当事人一方不履行合同义务或者履行合同义务不符合约定的，应当承担继续履行、采取补救措施或者赔偿损失等违约责任。",
        "effective_date": "2021-01-01",
        "source": "全国人民代表大会公报",
    },
    {
        "law_name": "中华人民共和国民法典",
        "article_no": "第五百八十四条",
        "content": "当事人一方不履行合同义务或者履行合同义务不符合约定，造成对方损失的，"
        "损失赔偿额应当相当于因违约所造成的损失，包括合同履行后可以获得的利益；"
        "但是，不得超过违约一方订立合同时预见到或者应当预见到的因违约可能造成的损失。",
        "effective_date": "2021-01-01",
        "source": "全国人民代表大会公报",
    },
    {
        "law_name": "中华人民共和国民法典",
        "article_no": "第五百八十五条",
        "content": "当事人可以约定一方违约时应当根据违约情况向对方支付一定数额的违约金，"
        "也可以约定因违约产生的损失赔偿额的计算方法。"
        "约定的违约金低于造成的损失的，人民法院或者仲裁机构可以根据当事人的请求予以增加；"
        "约定的违约金过分高于造成的损失的，人民法院或者仲裁机构可以根据当事人的请求予以适当减少。"
        "当事人就迟延履行约定违约金的，违约方支付违约金后，还应当履行债务。",
        "effective_date": "2021-01-01",
        "source": "全国人民代表大会公报",
    },
    {
        "law_name": "中华人民共和国民法典",
        "article_no": "第一千零六十四条",
        "content": "夫妻双方共同签名或者夫妻一方事后追认等共同意思表示所负的债务，"
        "以及夫妻一方在婚姻关系存续期间以个人名义为家庭日常生活需要所负的债务，属于夫妻共同债务。"
        "夫妻一方在婚姻关系存续期间以个人名义超出家庭日常生活需要所负的债务，"
        "不属于夫妻共同债务；但是，债权人能够证明该债务用于夫妻共同生活、共同生产经营"
        "或者基于夫妻双方共同意思表示的除外。",
        "effective_date": "2021-01-01",
        "source": "全国人民代表大会公报",
    },
    {
        "law_name": "中华人民共和国民法典",
        "article_no": "第一千一百六十五条",
        "content": "行为人因过错侵害他人民事权益造成损害的，应当承担侵权责任。"
        "依照法律规定推定行为人有过错，其不能证明自己没有过错的，应当承担侵权责任。",
        "effective_date": "2021-01-01",
        "source": "全国人民代表大会公报",
    },
    {
        "law_name": "中华人民共和国民法典",
        "article_no": "第一千二百六十条",
        "content": "本法自2021年1月1日起施行。中华人民共和国婚姻法、中华人民共和国继承法、"
        "中华人民共和国民法通则、中华人民共和国收养法、中华人民共和国担保法、"
        "中华人民共和国合同法、中华人民共和国物权法、中华人民共和国侵权责任法、"
        "中华人民共和国民法总则同时废止。",
        "effective_date": "2021-01-01",
        "source": "全国人民代表大会公报",
    },
    # ---- 中华人民共和国劳动合同法（2012 修正，现行有效） ----
    {
        "law_name": "中华人民共和国劳动合同法",
        "article_no": "第十条",
        "content": "建立劳动关系，应当订立书面劳动合同。已建立劳动关系，未同时订立书面劳动合同的，"
        "应当自用工之日起一个月内订立书面劳动合同。"
        "用人单位与劳动者在用工前订立劳动合同的，劳动关系自用工之日起建立。",
        "effective_date": "2013-07-01",
        "source": "全国人民代表大会公报（2012修正）",
    },
    {
        "law_name": "中华人民共和国劳动合同法",
        "article_no": "第四十七条",
        "content": "经济补偿按劳动者在本单位工作的年限，每满一年支付一个月工资的标准向劳动者支付。"
        "六个月以上不满一年的，按一年计算；不满六个月的，向劳动者支付半个月工资的经济补偿。"
        "劳动者月工资高于用人单位所在直辖市、设区的市级人民政府公布的本地区上年度职工月平均工资三倍的，"
        "向其支付经济补偿的标准按职工月平均工资三倍的金额支付，"
        "向其支付经济补偿的年限最高不超过十二年。本条所称月工资是指劳动者在劳动合同解除或者终止前"
        "十二个月的平均工资。",
        "effective_date": "2013-07-01",
        "source": "全国人民代表大会公报（2012修正）",
    },
    {
        "law_name": "中华人民共和国劳动合同法",
        "article_no": "第八十二条",
        "content": "用人单位自用工之日起超过一个月不满一年未与劳动者订立书面劳动合同的，"
        "应当向劳动者每月支付二倍的工资。"
        "用人单位违反本法规定不与劳动者订立无固定期限劳动合同的，"
        "自应当订立无固定期限劳动合同之日起向劳动者每月支付二倍的工资。",
        "effective_date": "2013-07-01",
        "source": "全国人民代表大会公报（2012修正）",
    },
    {
        "law_name": "中华人民共和国劳动合同法",
        "article_no": "第八十七条",
        "content": "用人单位违反本法规定解除或者终止劳动合同的，应当依照本法第四十七条规定的经济补偿标准的二倍"
        "向劳动者支付赔偿金。",
        "effective_date": "2013-07-01",
        "source": "全国人民代表大会公报（2012修正）",
    },
    # ---- 中华人民共和国公司法（2023-12-29 修订，2024-07-01 施行） ----
    {
        "law_name": "中华人民共和国公司法",
        "article_no": "第三条",
        "content": "公司是企业法人，有独立的法人财产，享有法人财产权。公司以其全部财产对公司的债务承担责任。"
        "有限责任公司的股东以其认缴的出资额为限对公司承担责任；"
        "股份有限公司的股东以其认购的股份为限对公司承担责任。",
        "effective_date": "2024-07-01",
        "source": "全国人民代表大会公报（2023修订）",
    },
    # ---- 已废止对照（铁律②：失效法条禁参与推理 —— 检索与引用核验强制拦截） ----
    {
        "law_name": "中华人民共和国合同法",
        "article_no": "第九十四条",
        "content": "有下列情形之一的，当事人可以解除合同：（一）因不可抗力致使不能实现合同目的；"
        "（二）在履行期限届满之前，当事人一方明确表示或者以自己的行为表明不履行主要债务；"
        "（三）当事人一方迟延履行主要债务，经催告后在合理期限内仍未履行；"
        "（四）当事人一方迟延履行债务或者有其他违约行为致使不能实现合同目的；"
        "（五）法律规定的其他情形。",
        "effective_date": "1999-10-01",
        "repeal_date": "2021-01-01",
        "repealed_by": "中华人民共和国民法典第一千二百六十条",
    },
    {
        "law_name": "中华人民共和国合同法",
        "article_no": "第一百零七条",
        "content": "当事人一方不履行合同义务或者履行合同义务不符合约定的，"
        "应当承担继续履行、采取补救措施或者赔偿损失等违约责任。",
        "effective_date": "1999-10-01",
        "repeal_date": "2021-01-01",
        "repealed_by": "中华人民共和国民法典第一千二百六十条",
    },
    {
        "law_name": "中华人民共和国婚姻法",
        "article_no": "第十九条",
        "content": "夫妻可以约定婚姻关系存续期间所得的财产以及婚前财产归各自所有、共同所有或部分各自所有、部分共同所有。"
        "约定应当采用书面形式。没有约定或约定不明确的，适用本法第十七条、第十八条的规定。"
        "夫妻对婚姻关系存续期间所得的财产以及婚前财产的约定，对双方具有约束力。"
        "夫妻对婚姻关系存续期间所得的财产约定归各自所有的，"
        "夫或妻一方对外所负的债务，第三人知道该约定的，以夫或妻一方所有的财产清偿。",
        "effective_date": "2001-04-28",
        "repeal_date": "2021-01-01",
        "repealed_by": "中华人民共和国民法典第一千二百六十条",
    },
]

# ================= 法律本体（SPEC 1.3.3 核心本体实体） =================

ONTOLOGY = [
    (
        "ONT_PARTY",
        "当事人",
        "party",
        "民事法律关系中享有权利、承担义务的自然人、法人或非法人组织",
        ["诉讼参与人", "合同当事人", "原告", "被告", "劳动者", "用人单位"],
    ),
    ("ONT_LEGAL_RELATION", "法律关系", "relation", "法律规范在调整人们行为过程中形成的权利义务关系", ["民事法律关系"]),
    ("ONT_RIGHT_DUTY", "权利义务", "right_duty", "法律关系主体依法享有的权利和承担的义务的统称", ["权利与义务"]),
    (
        "ONT_CONTRACT_TERM",
        "合同条款",
        "term",
        "合同当事人之间约定的、确定彼此权利义务关系的具体条文",
        ["合同条文", "书面劳动合同"],
    ),
    ("ONT_BREACH", "违约行为", "breach", "合同当事人一方不履行合同义务或者履行合同义务不符合约定的行为", ["违约"]),
    (
        "ONT_CLAIM_BASIS",
        "请求权基础",
        "claim_basis",
        "一方请求他方为一定行为或不为一定行为的法律依据（请求权赖以产生的法律规范）",
        ["请求权"],
    ),
    (
        "ONT_EVIDENCE",
        "证据",
        "evidence",
        "能够证明案件真实情况的一切材料（《民事诉讼法》第六十六条规定的八类法定证据形式）",
        ["证据材料"],
    ),
    ("ONT_RISK", "法律风险", "risk", "因法律因素变化或行为违反法律规定而给主体带来不利后果的可能性", ["法律风险点"]),
    ("ONT_LAW_ARTICLE", "法条", "article", "规范性法律文件中的具体条文，是裁判与法律意见的直接依据", ["法律条文"]),
    (
        "ONT_PRECEDENT",
        "precedent",
        "precedent",
        "最高人民法院发布的指导性案例及各级法院生效裁判（裁判说理可参照）",
        ["判例", "案例"],
    ),
    ("ONT_PROCEDURE_NODE", "案件流程节点", "procedure", "案件从立案、审理到执行各阶段的关键程序节点", ["流程节点"]),
    # 子实体
    ("ONT_NATURAL_PERSON", "自然人", "party", "基于出生而取得民事主体资格的人（民法典第十三条）", ["个人"]),
    (
        "ONT_LEGAL_PERSON",
        "法人",
        "party",
        "具有民事权利能力和民事行为能力，依法独立享有民事权利和承担民事义务的组织（民法典第五十七条）",
        ["公司", "单位"],
    ),
    (
        "ONT_CONTRACT_RELATION",
        "合同关系",
        "relation",
        "当事人之间因合同设立、变更、终止民事法律关系而形成的权利义务关系（民法典第四百六十四条）",
        ["合同之债"],
    ),
    (
        "ONT_TORT_RELATION",
        "侵权关系",
        "relation",
        "因行为人侵害他人民事权益造成损害而形成的权利义务关系（民法典第一千一百六十五条）",
        ["侵权之债"],
    ),
    (
        "ONT_LITIGATION_RELATION",
        "诉讼关系",
        "relation",
        "人民法院与诉讼参与人之间在诉讼过程中形成的程序性权利义务关系",
        ["诉讼法律关系"],
    ),
    (
        "ONT_LIQUIDATED_DAMAGES",
        "违约金",
        "right_duty",
        "当事人约定的一方违约时向对方支付的一定数额的金钱（民法典第五百八十五条）",
        ["约定违约金"],
    ),
    (
        "ONT_LIMITATION",
        "诉讼时效",
        "right_duty",
        "权利人未在法定期间内行使权利即丧失胜诉权的制度（民法典第一百八十八条）",
        ["时效"],
    ),
    (
        "ONT_LABOR_RELATION",
        "劳动关系",
        "relation",
        "劳动者与用人单位在实现劳动过程中形成的社会关系（劳动合同法第七条：自用工之日起建立）",
        ["劳动关系"],
    ),
    (
        "ONT_DOUBLE_WAGE",
        "二倍工资",
        "right_duty",
        "用人单位未依法与劳动者订立书面劳动合同而依法应向劳动者每月支付的二倍工资（劳动合同法第八十二条）",
        ["二倍工资差额"],
    ),
]

ONTOLOGY_RELATIONS = [
    ("ONT_BREACH", "triggers", "ONT_CLAIM_BASIS", "违约行为触发请求权基础（违约责任请求权）"),
    ("ONT_CLAIM_BASIS", "grounded_in", "ONT_LAW_ARTICLE", "请求权基础必须锚定现行有效法条（铁律③）"),
    ("ONT_CLAIM_BASIS", "grounded_in", "ONT_PRECEDENT", "请求权基础可参照指导性案例（铁律③）"),
    ("ONT_PARTY", "participates_in", "ONT_LEGAL_RELATION", "当事人参与法律关系"),
    ("ONT_LEGAL_RELATION", "evidenced_by", "ONT_EVIDENCE", "法律关系由证据证明"),
    ("ONT_CONTRACT_TERM", "constitutes", "ONT_CONTRACT_RELATION", "合同条款构成合同关系的内容"),
    ("ONT_BREACH", "violates", "ONT_CONTRACT_TERM", "违约行为违反合同条款"),
    ("ONT_LIQUIDATED_DAMAGES", "belongs_to", "ONT_CONTRACT_TERM", "违约金条款属于合同条款"),
    ("ONT_RISK", "detected_in", "ONT_CONTRACT_TERM", "风险在合同条款中识别"),
    ("ONT_PROCEDURE_NODE", "sequences", "ONT_LITIGATION_RELATION", "流程节点构成诉讼程序"),
]


# ================= 判例库（仅收录可公开核验的指导性案例） =================

PRECEDENTS = [
    {
        "case_no": "指导案例1号",
        "title": "上海中原物业顾问有限公司诉陶德华居间合同纠纷案",
        "court": "最高人民法院",
        "judgment_date": "2009-01-01",
        "summary": "房屋买卖居间合同中，委托人利用中介公司提供的房源信息，绕开中介公司私下签订买卖合同，"
        "仍应支付居间报酬。禁止买方利用中介方提供的房源信息「跳单」违约。",
        "holding": "判决陶德华按约支付居间报酬。",
    },
    {
        "case_no": "指导案例24号",
        "title": "荣宝英诉王阳、永诚财产保险股份有限公司江阴支公司机动车交通事故责任纠纷案",
        "court": "最高人民法院",
        "judgment_date": "2014-01-26",
        "summary": "交通事故的受害人对事故发生无过错，其体质状况（个人体质）不属于可以减轻侵权人责任的法定情形，"
        "侵权人应当对受害人的全部损失承担赔偿责任。",
        "holding": "支持受害人全部诉讼请求，保险公司在保险范围内全额赔付。",
    },
]


# ================= 文书模板库 =================

TEMPLATES = [
    {
        "code": "TPL_INDICTMENT",
        "name": "民事起诉状",
        "doc_type": "indictment",
        "body": "民事起诉状\n\n原告：{{原告姓名}}，{{原告身份信息}}。\n被告：{{被告姓名}}，{{被告身份信息}}。\n\n"
        "诉讼请求：\n{{诉讼请求}}\n\n事实与理由：\n{{事实与理由}}\n\n"
        "此致\n{{受理法院}}\n\n具状人：{{原告姓名}}\n{{日期}}\n\n"
        "【AI辅助生成，仅供内部参考，无法律效力，需执业律师终审确认】",
        "required_fields": ["原告姓名", "被告姓名", "诉讼请求", "事实与理由", "受理法院"],
    },
    {
        "code": "TPL_DEFENSE",
        "name": "民事答辩状",
        "doc_type": "defense",
        "body": "民事答辩状\n\n答辩人：{{答辩人姓名}}，{{答辩人身份信息}}。\n"
        "因{{原告姓名}}诉答辩人{{案由}}一案，提出答辩如下：\n\n"
        "答辩请求：\n{{答辩请求}}\n\n事实与理由：\n{{事实与理由}}\n\n"
        "此致\n{{受理法院}}\n\n答辩人：{{答辩人姓名}}\n{{日期}}\n\n"
        "【AI辅助生成，仅供内部参考，无法律效力，需执业律师终审确认】",
        "required_fields": ["答辩人姓名", "案由", "答辩请求", "事实与理由", "受理法院"],
    },
    {
        "code": "TPL_LAWYER_LETTER",
        "name": "律师函",
        "doc_type": "lawyer_letter",
        "body": "律师函\n\n致：{{收函方}}\n\n"
        "本所（{{律所名称}}）依法接受{{委托人}}的委托，指派{{承办律师}}律师就{{委托事项}}一事，"
        "向您致函如下：\n\n{{事实与理由}}\n\n{{律师意见}}\n\n"
        "请您于收函后{{回复期限}}日内与本律师联系，妥善处理相关事宜，否则委托人将保留采取法律手段的权利。\n\n"
        "{{律所名称}}\n{{承办律师}}律师\n{{日期}}\n\n"
        "【AI辅助生成，仅供内部参考，无法律效力，需执业律师终审确认】",
        "required_fields": ["收函方", "委托人", "委托事项", "事实与理由", "律师意见", "回复期限"],
    },
    {
        "code": "TPL_URGING_LETTER",
        "name": "催告函",
        "doc_type": "urging_letter",
        "body": "催告函\n\n致：{{被催告方}}\n\n"
        "鉴于{{催告事实}}，依据《中华人民共和国民法典》第五百六十三条及双方{{合同名称}}之约定，"
        "现催告如下：\n\n{{催告事项}}\n\n请于{{履行期限}}前履行完毕。"
        "逾期未履行的，我方将依法解除合同并追究违约责任。\n\n"
        "催告方：{{催告方}}\n{{日期}}\n\n"
        "【AI辅助生成，仅供内部参考，无法律效力，需执业律师终审确认】",
        "required_fields": ["被催告方", "催告事实", "合同名称", "催告事项", "履行期限", "催告方"],
    },
    {
        "code": "TPL_EVIDENCE_LIST",
        "name": "证据清单",
        "doc_type": "evidence_list",
        "body": "证据清单\n\n案件：{{案件名称}}\n提交人：{{提交人}}\n\n"
        "{{#each 证据}}\n证据{{序号}}：{{证据名称}}\n证明对象：{{证明对象}}\n证据形式：{{证据形式}}\n页码：{{页码}}\n{{/each}}\n\n"
        "提交人：{{提交人}}\n{{日期}}\n\n"
        "【AI辅助生成，仅供内部参考，无法律效力，需执业律师终审确认】",
        "required_fields": ["案件名称", "提交人", "证据列表"],
    },
]


# ================= 风险规则库 =================

RISK_RULES = [
    {
        "code": "RR_NO_LIQUIDATED_DAMAGES",
        "name": "合同缺少违约金条款",
        "rule_type": "contract",
        "pattern": "全文未出现「违约金」且未出现「损失赔偿」计算方法",
        "severity": "medium",
        "suggestion": "增加违约金条款或损失赔偿计算方法，明确违约成本（民法典第五百八十五条）",
        "law_ref": "中华人民共和国民法典第五百八十五条",
    },
    {
        "code": "RR_HIGH_PENALTY",
        "name": "违约金过高风险",
        "rule_type": "contract",
        "pattern": "违约金比例超过造成损失的百分之三十且无合理依据",
        "severity": "high",
        "suggestion": "调整违约金至合理区间，过高部分可能被法院酌减（民法典第五百八十五条）",
        "law_ref": "中华人民共和国民法典第五百八十五条",
    },
    {
        "code": "RR_NO_DISPUTE_CLAUSE",
        "name": "争议解决条款缺失",
        "rule_type": "contract",
        "pattern": "全文未出现「争议解决」「管辖」「仲裁」任一关键词",
        "severity": "medium",
        "suggestion": "增加争议解决条款，明确诉讼管辖法院或仲裁机构，避免管辖争议",
        "law_ref": None,
    },
    {
        "code": "RR_UNILATERAL_TERMINATION",
        "name": "单方解除权约定失衡",
        "rule_type": "contract",
        "pattern": "合同仅约定一方享有单方解除权而对方无对应权利",
        "severity": "high",
        "suggestion": "平衡双方解除权，或明确法定解除情形（民法典第五百六十三条）",
        "law_ref": "中华人民共和国民法典第五百六十三条",
    },
    {
        "code": "RR_ORAL_CONTRACT",
        "name": "口头合同举证风险",
        "rule_type": "litigation",
        "pattern": "案件材料未包含任何书面合同而主张合同关系",
        "severity": "high",
        "suggestion": "补充书面合同或交付凭证、聊天记录等证据链，固定合同关系与内容",
        "law_ref": "中华人民共和国民法典第四百六十九条",
    },
    {
        "code": "RR_LIMITATION_EXPIRED",
        "name": "诉讼时效届满风险",
        "rule_type": "litigation",
        "pattern": "自权利人知道或应当知道权利受损之日起超过三年且无中止中断事由",
        "severity": "critical",
        "suggestion": "核查时效中断事由（催告、起诉、承认债务），超时效将丧失胜诉权（民法典第一百八十八条）",
        "law_ref": "中华人民共和国民法典第一百八十八条",
    },
    {
        "code": "RR_LABOR_NO_WRITTEN",
        "name": "未签订书面劳动合同",
        "rule_type": "compliance",
        "pattern": "用工超过一个月未订立书面劳动合同",
        "severity": "high",
        "suggestion": "一个月内补签书面劳动合同，否则面临二倍工资差额（劳动合同法第八十二条）",
        "law_ref": "中华人民共和国劳动合同法第八十二条",
    },
    {
        "code": "RR_ILLEGAL_TERMINATION",
        "name": "违法解除劳动合同风险",
        "rule_type": "compliance",
        "pattern": "用人单位解除劳动合同缺乏法定理由或未履行法定程序",
        "severity": "critical",
        "suggestion": "核查解除依据是否属于劳动合同法第三十九条至四十一条法定情形，违法解除需支付二倍赔偿金（第八十七条）",
        "law_ref": "中华人民共和国劳动合同法第八十七条",
    },
]


# ================= 扩容数据装配（T-15 / SPEC KB-01） =================

DATA_DIR = Path(__file__).resolve().parent / "data"


def _load_json(name: str) -> list[dict]:
    path = DATA_DIR / name
    if not path.exists():
        return []
    return json.loads(path.read_text(encoding="utf-8"))


def _sha256(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def is_seed_law(item: dict) -> bool:
    """过滤非立法性公告/通知与超出 law_code 列宽（64）的超长标题。"""
    title = str(item.get("law_name") or "").strip()
    if not title or len(title) > 64 or len(str(item.get("article_no") or "")) > 32:
        return False
    return not ("关于印发" in title or "――关于发布" in title or title.endswith("条文解释") or title.endswith("的通知"))


def _dedup_laws(rows: list[dict]) -> list[dict]:
    """按 (法名, 条号) 去重，保留先出现的权威/人工校对版本；历史原文版本标为 amended。"""
    import re

    seen: set[tuple[str, str]] = set()
    out: list[dict] = []
    for raw in rows:
        if not is_seed_law(raw):
            continue
        item = dict(raw)
        key = (item["law_name"], item["article_no"])
        if key in seen:
            continue
        seen.add(key)
        # 国家库会并列返回“（1982年）”等历史文本版本，不得作为现行有效文本参与推理
        if re.search(r"（\d{4}年）$", item["law_name"]):
            item["validity"] = "amended"
        out.append(item)
    return out


ALL_LAWS: list[dict] = _dedup_laws(LAWS + _load_json("npc_laws.json") + _load_json("pkulaw_laws.json"))
ALL_LAW_VERSIONS: list[dict] = _load_json("npc_law_versions.json")
ALL_PRECEDENTS: list[dict] = PRECEDENTS + _load_json("pkulaw_cases.json")
ALL_TEMPLATES: list[dict] = TEMPLATES + TEMPLATES_EXTRA
ALL_RISK_RULES: list[dict] = RISK_RULES + RISK_RULES_EXTRA


def _dedup_ontology(rows: list[tuple]) -> list[tuple]:
    seen: set[str] = set()
    out: list[tuple] = []
    for row in rows:
        if row[0] not in seen:
            seen.add(row[0])
            out.append(row)
    return out


ALL_ONTOLOGY: list[tuple] = _dedup_ontology(ONTOLOGY + ONTOLOGY_EXTRA)
ALL_ONTOLOGY_RELATIONS: list[tuple] = ONTOLOGY_RELATIONS + ONTOLOGY_RELATIONS_EXTRA


# ================= 幂等种子入口 =================


def _normalize_temporal(value):
    """PG TIMESTAMPTZ 读回为 aware datetime，而种子值可能是 naive；比较前统一为微秒级 naive UTC。"""
    from datetime import date, datetime

    if isinstance(value, datetime):
        if value.tzinfo is not None:
            value = value.astimezone(UTC).replace(tzinfo=None)
        return value
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day)
    return value


def _apply_changes(obj, fields: dict) -> bool:
    changed = any(_normalize_temporal(getattr(obj, k, None)) != _normalize_temporal(v) for k, v in fields.items())
    if changed:
        for k, v in fields.items():
            setattr(obj, k, v)
    return changed


def _has_chunk(db: Session, source_type: str, source_id: str) -> bool:
    return (
        db.execute(select(KbChunk.id).where(KbChunk.source_type == source_type, KbChunk.source_id == source_id)).first()
        is not None
    )


def is_commercial_source(item: dict) -> bool:
    """是否为商业数据库采集来源（北大法宝）；官方国家库与人工校对基线不算。"""
    return item.get("source") == "北大法宝" or "pkulaw.com" in str(item.get("source_url") or "")


def initial_publish_status(item: dict, commercial_as_draft: bool) -> str:
    """V3.0 LAW-01：商业采集数据只入草稿区，经双人复核后才发布；官方/人工基线直接发布。"""
    if commercial_as_draft and is_commercial_source(item):
        return "draft"
    return "published"


def seed_knowledge(
    db: Session,
    *,
    only: str | None = None,
    rebuild_embeddings: bool = False,
    commercial_as_draft: bool = False,
    batch: int = 32,
) -> dict:
    """幂等写入知识库种子数据并同步向量块。

    - `only`: 逗号分隔的库名（laws,law_versions,ontology,precedents,templates,risk_rules），None 表示全部
    - `rebuild_embeddings`: True 时强制重建全部向量块；False 时仅新增或内容字段变化的条目重建
    - `batch`: 单批 flush 条数
    - 统计 `laws/...` 仅计新增条目，`updated` 计内容更新条目，二次无变更执行均为 0 且不重建向量
    """
    groups = (
        set(only.split(",")) if only else {"laws", "law_versions", "ontology", "precedents", "templates", "risk_rules"}
    )
    stats = {
        "laws": 0,
        "law_versions": 0,
        "ontology": 0,
        "relations": 0,
        "precedents": 0,
        "templates": 0,
        "risk_rules": 0,
        "updated": 0,
        "chunks": 0,
        "skipped": 0,
        "chunks_rebuilt": 0,
    }
    rag = KnowledgeRAG(db)
    now = datetime.now(UTC)

    if "laws" in groups:
        for idx, item in enumerate(ALL_LAWS):
            content = item["content"]
            validity = "repealed" if item.get("repeal_date") else (item.get("validity") or "effective")
            digest = _sha256(content)
            fields = {
                "law_code": (item.get("law_code") or item["law_name"])[:64],
                "content": content,
                "validity": validity,
                "effective_date": _to_date(item.get("effective_date")),
                "repeal_date": _to_date(item.get("repeal_date")),
                "repealed_by": item.get("repealed_by"),
                "source": item.get("source"),
                "version": item.get("version"),
                "source_url": item.get("source_url"),
                "raw_sha256": digest,
            }
            law = db.execute(
                select(LawArticle).where(
                    LawArticle.law_name == item["law_name"], LawArticle.article_no == item["article_no"]
                )
            ).scalar_one_or_none()
            if law is not None:
                changed = _apply_changes(law, fields)
                if changed:
                    law.updated_at = now
                    stats["updated"] += 1
                else:
                    stats["skipped"] += 1
            else:
                law = LawArticle(
                    law_name=item["law_name"],
                    article_no=item["article_no"],
                    fetched_at=_to_date(item.get("fetched_at")),
                    status=initial_publish_status(item, commercial_as_draft),
                    updated_at=now,
                    **fields,
                )
                db.add(law)
                db.flush()
                stats["laws"] += 1
                changed = True
            if rebuild_embeddings or changed or not _has_chunk(db, "law", law.id):
                rag.upsert_chunk(
                    source_type="law",
                    source_id=law.id,
                    chunk_text=f"《{law.law_name}》{law.article_no}：{law.content}",
                    validity=law.validity,
                )
                stats["chunks"] += 1
                stats["chunks_rebuilt"] += 1
            if (idx + 1) % batch == 0:
                db.flush()

    if "law_versions" in groups:
        seen_versions: set[tuple[str, str]] = set()
        for item in ALL_LAW_VERSIONS:
            key = (item["law_code"], item["version_label"])
            if key in seen_versions:
                continue
            seen_versions.add(key)
            if not db.execute(
                select(LawVersion).where(LawVersion.law_code == key[0], LawVersion.version_label == key[1])
            ).scalar_one_or_none():
                db.add(
                    LawVersion(
                        law_name=item["law_name"],
                        law_code=item["law_code"],
                        version_label=item["version_label"],
                        publish_date=_to_date(item.get("publish_date")),
                        effective_date=_to_date(item.get("effective_date")),
                        validity=item.get("validity", "effective"),
                        is_current=bool(item.get("is_current")),
                        source_url=item.get("source_url"),
                        pkulaw_doc_id=item.get("pkulaw_doc_id") or item.get("gid"),
                        fetched_at=_to_date(item.get("fetched_at")),
                        raw_sha256=item.get("raw_sha256"),
                    )
                )
                stats["law_versions"] += 1

    if "ontology" in groups:
        for code, name, category, definition, aliases in ALL_ONTOLOGY:
            if not db.execute(select(OntologyEntity).where(OntologyEntity.code == code)).scalar_one_or_none():
                db.add(
                    OntologyEntity(
                        code=code,
                        name=name,
                        category=category,
                        definition=definition,
                        aliases=json.dumps(aliases, ensure_ascii=False),
                    )
                )
                stats["ontology"] += 1
        for subj, pred, obj, note in ALL_ONTOLOGY_RELATIONS:
            if not db.execute(
                select(OntologyRelation).where(
                    OntologyRelation.subject_code == subj,
                    OntologyRelation.predicate == pred,
                    OntologyRelation.object_code == obj,
                )
            ).scalar_one_or_none():
                db.add(
                    OntologyRelation(
                        subject_code=subj,
                        predicate=pred,
                        object_code=obj,
                        constraint_json=json.dumps({"note": note}, ensure_ascii=False),
                    )
                )
                stats["relations"] += 1

    if "precedents" in groups:
        for item in ALL_PRECEDENTS:
            fields = {
                "title": item["title"],
                "court": item["court"],
                "judgment_date": _to_date(item.get("judgment_date")),
                "summary": item["summary"],
                "holding": item.get("holding"),
                "validity": item.get("validity") or "effective",
                "source_url": item.get("source_url"),
                "case_type": item.get("case_type"),
                "trial_level": item.get("trial_level") or item.get("case_grade"),
                "keywords": json.dumps(item.get("keywords", []), ensure_ascii=False),
                "raw_sha256": _sha256(item.get("summary") or ""),
            }
            pre = db.execute(select(Precedent).where(Precedent.case_no == item["case_no"])).scalar_one_or_none()
            if pre is not None:
                changed = _apply_changes(pre, fields)
                if changed:
                    pre.updated_at = now
                    stats["updated"] += 1
                else:
                    stats["skipped"] += 1
            else:
                pre = Precedent(
                    case_no=item["case_no"],
                    version=item.get("version", "1.0"),
                    status=initial_publish_status(item, commercial_as_draft),
                    updated_at=now,
                    **fields,
                )
                db.add(pre)
                db.flush()
                stats["precedents"] += 1
                changed = True
            if rebuild_embeddings or changed or not _has_chunk(db, "precedent", pre.id):
                rag.upsert_chunk(
                    source_type="precedent",
                    source_id=pre.id,
                    chunk_text=f"【{pre.case_no}】{pre.title}：{pre.summary}",
                    validity=pre.validity,
                )
                stats["chunks"] += 1
                stats["chunks_rebuilt"] += 1

    if "templates" in groups:
        for item in ALL_TEMPLATES:
            fields = {
                "name": item["name"],
                "doc_type": item["doc_type"],
                "body": item["body"],
                "required_fields": json.dumps(item["required_fields"], ensure_ascii=False),
            }
            tpl = db.execute(select(DocTemplate).where(DocTemplate.code == item["code"])).scalar_one_or_none()
            if tpl is not None:
                # 版本号与 published_at 由运营后台版本流控制，种子不覆盖
                if _apply_changes(tpl, fields):
                    tpl.updated_at = now
                    stats["updated"] += 1
                else:
                    stats["skipped"] += 1
            else:
                db.add(
                    DocTemplate(
                        code=item["code"],
                        version=item.get("version", "1.0"),
                        status="published",
                        published_at=now,
                        updated_at=now,
                        **fields,
                    )
                )
                stats["templates"] += 1

    if "risk_rules" in groups:
        for item in ALL_RISK_RULES:
            fields = {
                "name": item["name"],
                "rule_type": item["rule_type"],
                "pattern": item["pattern"],
                "severity": item["severity"],
                "suggestion": item["suggestion"],
                "law_ref": item.get("law_ref"),
                "version": item.get("version", "1.0"),
                "source": item.get("source"),
            }
            rule = db.execute(select(RiskRule).where(RiskRule.code == item["code"])).scalar_one_or_none()
            if rule is not None:
                changed = _apply_changes(rule, fields)
                if changed:
                    rule.updated_at = now
                    stats["updated"] += 1
                else:
                    stats["skipped"] += 1
            else:
                rule = RiskRule(code=item["code"], status="published", updated_at=now, **fields)
                db.add(rule)
                db.flush()
                stats["risk_rules"] += 1
                changed = True
            if rebuild_embeddings or changed or not _has_chunk(db, "risk_rule", rule.id):
                rag.upsert_chunk(
                    source_type="risk_rule",
                    source_id=rule.id,
                    chunk_text=f"【{rule.name}】{rule.pattern} → {rule.suggestion}",
                    validity="effective",
                )
                stats["chunks"] += 1
                stats["chunks_rebuilt"] += 1

    db.commit()
    logger.info("knowledge_seeded", **stats)
    return stats


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="知识库种子（幂等）")
    parser.add_argument(
        "--only", default=None, help="逗号分隔：laws,law_versions,ontology,precedents,templates,risk_rules"
    )
    parser.add_argument("--dry-run", action="store_true", help="仅统计目标量，不写库")
    parser.add_argument("--rebuild-embeddings", action="store_true", help="强制重建全部向量块")
    parser.add_argument(
        "--commercial-draft",
        action="store_true",
        help="商业数据源（北大法宝）新条目只入草稿区（V3.0 LAW-01），复核后才参与推理",
    )
    parser.add_argument("--batch", type=int, default=32)
    args = parser.parse_args(argv)

    if args.dry_run:
        print(
            "dry-run:",
            {
                "laws": len(ALL_LAWS),
                "distinct_laws": len({i["law_name"] for i in ALL_LAWS}),
                "distinct_effective_laws": len(
                    {
                        i["law_name"]
                        for i in ALL_LAWS
                        if not i.get("repeal_date") and (i.get("validity") or "effective") == "effective"
                    }
                ),
                "law_versions": len({(i["law_code"], i["version_label"]) for i in ALL_LAW_VERSIONS}),
                "precedents": len(ALL_PRECEDENTS),
                "templates": len(ALL_TEMPLATES),
                "risk_rules": len(ALL_RISK_RULES),
                "ontology": len(ALL_ONTOLOGY),
                "relations": len(ALL_ONTOLOGY_RELATIONS),
            },
        )
        return 0

    from backend.app.db.session import get_session_sync

    db = get_session_sync()
    try:
        result = seed_knowledge(
            db,
            only=args.only,
            rebuild_embeddings=args.rebuild_embeddings,
            commercial_as_draft=args.commercial_draft,
            batch=args.batch,
        )
        print("seeded:", result)
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
