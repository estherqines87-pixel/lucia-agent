"""通用岗位模板库（HR 简历筛选器·行业中性化）。

每个岗位定义：硬性要求 / 加分项 / 风险关注点 / 评分维度（带权重·和=100）。这些注入打分提示词，
让 AI 有据、可解释地评估候选人。**默认岗位库行业中性**——各行业通用职能（销售/客服/运营/
财务/行政/技术/采购/市场），实际评估以 HR 填的岗位描述(JD)为准。HR 也可不选模板、直接填
自定义 JD（job_key='custom'），AI 按 JD 综合评估，适配任意行业。

权重只作引导：AI 综合给分（不是代码机械加权），但维度让评分有据、可解释。
"""
from __future__ import annotations

from typing import Any

# 岗位模板：key → {title, summary, must_have, nice_to_have, red_flags, dimensions}
# 行业中性通用职能——任意行业企业都适用；行业特化的具体要求由 HR 填 JD 补充。
JOBS: dict[str, dict[str, Any]] = {
    "sales": {
        "title": "销售 / 业务代表",
        "summary": "负责客户开发与维护、产品或服务推广、达成销售目标。",
        "must_have": ["良好的沟通与客户开发能力", "相关销售或业务经验"],
        "nice_to_have": ["现有客户资源 / 渠道", "可量化的业绩数据", "本行业或相邻行业经验"],
        "red_flags": ["1 年内频繁跳槽", "业绩描述夸大、无具体数据支撑", "完全无相关背景"],
        "dimensions": [("教育与专业背景", 15), ("相关经验", 30), ("客户资源与渠道", 20),
                       ("沟通与推广能力", 20), ("稳定性", 15)],
    },
    "cs": {
        "title": "客服 / 客户成功",
        "summary": "负责客户咨询答复、售后跟进、客户关系维护与满意度提升。",
        "must_have": ["良好的沟通与服务意识", "客服或对客工作经验"],
        "nice_to_have": ["投诉处理 / 客户成功经验", "多渠道客服经验", "耐心细致的服务口碑"],
        "red_flags": ["无对客经验", "沟通表达明显欠缺", "抗压能力存疑"],
        "dimensions": [("沟通与服务意识", 30), ("客服相关经验", 30), ("问题处理能力", 20),
                       ("专业背景", 10), ("稳定性", 10)],
    },
    "ops": {
        "title": "运营专员",
        "summary": "负责日常业务运营、数据跟踪、流程执行与优化、跨部门协作。",
        "must_have": ["运营或相关执行经验", "数据意识与执行力"],
        "nice_to_have": ["数据分析 / 报表能力", "流程优化经验", "跨部门协作经验"],
        "red_flags": ["无运营 / 执行背景", "缺乏数据意识", "频繁跳槽"],
        "dimensions": [("运营相关经验", 30), ("数据与执行力", 25), ("协作与推动", 20),
                       ("专业背景", 15), ("稳定性", 10)],
    },
    "sales_mgr": {
        "title": "销售经理 / 区域经理",
        "summary": "负责区域销售团队管理、目标达成、渠道与大客户维护、销售策略落地。",
        "must_have": ["销售管理经验", "团队管理与目标达成能力"],
        "nice_to_have": ["带过 5 人以上团队", "区域 / 大客户资源", "完成率 / 增长率等量化业绩"],
        "red_flags": ["无管理经验直接应聘经理", "业绩无量化数据", "频繁跳槽"],
        "dimensions": [("团队管理经验", 30), ("销售业绩（量化）", 30), ("渠道 / 客户资源", 20),
                       ("行业资历", 10), ("稳定性", 10)],
    },
    "store_mgr": {
        "title": "店长 / 门店负责人",
        "summary": "负责门店日常运营、销售达成、库存与陈列、团队与会员管理、合规经营。",
        "must_have": ["门店 / 零售运营经验", "门店管理与销售能力"],
        "nice_to_have": ["连锁门店店长经验", "会员运营经验", "多店管理经验"],
        "red_flags": ["无零售 / 门店背景", "无管理经验", "合规意识薄弱"],
        "dimensions": [("门店运营经验", 30), ("销售与会员管理", 25), ("团队管理", 15),
                       ("合规与规范", 20), ("稳定性", 10)],
    },
    "procurement": {
        "title": "采购专员",
        "summary": "负责采购、供应商开发与管理、价格谈判、资质审核与合规入库。",
        "must_have": ["采购 / 供应链相关经验", "供应商管理与谈判能力"],
        "nice_to_have": ["本行业采购经验", "供应商资质审核经验", "成本控制业绩"],
        "red_flags": ["无采购背景", "无供应商资源", "合规 / 资质意识薄弱"],
        "dimensions": [("采购 / 供应链经验", 30), ("供应商与谈判", 25), ("资质 / 合规审核", 20),
                       ("行业背景", 15), ("稳定性", 10)],
    },
    "finance": {
        "title": "财务 / 会计",
        "summary": "负责账务处理、报表编制、成本与预算管理、税务与合规。",
        "must_have": ["财务 / 会计相关专业或经验", "账务与报表能力"],
        "nice_to_have": ["会计职称 / CPA", "税务 / 成本管理经验", "财务系统使用经验"],
        "red_flags": ["无财务背景", "专业知识明显欠缺", "责任心与细致度存疑"],
        "dimensions": [("财务专业能力", 30), ("相关经验", 30), ("证照与背景", 15),
                       ("细致与合规意识", 15), ("稳定性", 10)],
    },
    "admin_hr": {
        "title": "行政 / 人事",
        "summary": "负责行政事务、招聘与员工关系、制度执行、后勤保障。",
        "must_have": ["行政或人事相关经验", "沟通协调与执行能力"],
        "nice_to_have": ["招聘 / 员工关系经验", "制度建设经验", "细心稳妥"],
        "red_flags": ["无行政 / 人事背景", "沟通协调欠缺", "频繁跳槽"],
        "dimensions": [("行政 / 人事经验", 30), ("沟通协调", 25), ("执行与细致", 20),
                       ("专业背景", 15), ("稳定性", 10)],
    },
}

# 通用兜底（自定义 JD 或未知岗位）：通用五维。
_GENERIC = {
    "title": "通用岗位",
    "summary": "按所填岗位描述（JD）综合评估候选人匹配度。",
    "must_have": [],
    "nice_to_have": [],
    "red_flags": ["频繁跳槽", "经历与岗位明显不符", "信息严重缺失"],
    "dimensions": [("教育与专业背景", 20), ("相关工作经验", 35), ("专业技能", 20),
                   ("岗位匹配度", 15), ("稳定性", 10)],
}


# ── 行业岗位包(KB2.0·评分维度按行业·有的公司没这些岗位就不出现)──
# 按本实例行业(industry_packs.current_label·env 一处切换)追加行业特有岗位;
# 其他行业实例的下拉里看不到无关岗位。通用 8 岗永远都在(行业中性打底)。
INDUSTRY_JOBS: dict[str, dict[str, dict[str, Any]]] = {
    "医药健康": {
        "pharma_rep": {
            "title": "医药代表",
            "summary": "负责医院/药店渠道的产品推广、客情维护与合规拜访。",
            "must_have": ["医药或大健康行业销售经验", "合规意识（学术推广边界）"],
            "nice_to_have": ["医院/连锁药店渠道资源", "医学/药学相关背景", "两票制/集采政策熟悉"],
            "red_flags": ["有商业贿赂/违规推广记录或暗示", "完全无行业背景", "频繁跳槽"],
            "dimensions": [("行业与渠道资源", 30), ("合规意识", 25), ("销售能力与业绩", 25),
                           ("专业背景", 10), ("稳定性", 10)],
        },
        "pharma_quality": {
            "title": "质量管理（GSP）",
            "summary": "负责药品经营质量管理体系运行、GSP 合规与验收养护。",
            "must_have": ["GSP 质量管理经验", "药学或相关专业背景"],
            "nice_to_have": ["执业药师资格", "飞检应对经验", "质量体系文件编写"],
            "red_flags": ["无 GSP 经验", "资质证书存疑", "对法规不熟悉"],
            "dimensions": [("GSP/法规功底", 35), ("质量体系经验", 30), ("专业资质", 20),
                           ("细致与责任心", 15)],
        },
    },
    "教育培训": {
        "edu_consult": {
            "title": "课程顾问",
            "summary": "负责咨询接待、试听转化、续费与转介绍。",
            "must_have": ["教育或服务行业销售/顾问经验", "良好的家长沟通能力"],
            "nice_to_have": ["续费/转介绍数据佳", "懂课程产品设计", "活动策划经验"],
            "red_flags": ["过度承诺话术倾向", "无对客经验", "频繁跳槽"],
            "dimensions": [("咨询转化能力", 30), ("家长沟通", 25), ("续费与转介绍", 25),
                           ("行业理解", 10), ("稳定性", 10)],
        },
        "edu_teacher": {
            "title": "授课老师 / 教务",
            "summary": "负责授课/教学服务、课耗管理与教学质量。",
            "must_have": ["相关学科教学经验", "教学资质或专业背景"],
            "nice_to_have": ["教师资格证", "续班率数据佳", "课程研发经验"],
            "red_flags": ["资质存疑", "无教学经验", "投诉记录暗示"],
            "dimensions": [("教学能力", 35), ("资质与背景", 25), ("学员/家长口碑", 20),
                           ("课耗与续班", 10), ("稳定性", 10)],
        },
    },
    "医美": {
        "medaes_consult": {
            "title": "医美咨询师",
            "summary": "负责面诊咨询、方案沟通、成交转化与复购维护。",
            "must_have": ["医美或大健康消费行业咨询经验", "合规沟通意识（不过度承诺效果）"],
            "nice_to_have": ["高客单转化数据", "皮肤学/医学美容知识", "会员运营经验"],
            "red_flags": ["夸大效果话术倾向", "无行业经验", "客诉记录暗示"],
            "dimensions": [("咨询转化", 30), ("合规与风险意识", 25), ("专业知识", 20),
                           ("复购与会员维护", 15), ("稳定性", 10)],
        },
        "medaes_nurse": {
            "title": "医美护理 / 治疗师",
            "summary": "负责术前术后护理、仪器操作与客户安全告知。",
            "must_have": ["护理资质或医美操作经验", "安全与无菌意识"],
            "nice_to_have": ["护士执业资格", "光电仪器操作认证", "客户服务口碑"],
            "red_flags": ["无资质操作史", "安全意识欠缺", "资质证书存疑"],
            "dimensions": [("资质与合规", 35), ("操作经验", 30), ("服务与沟通", 20),
                           ("稳定性", 15)],
        },
    },
}


def _industry_extra() -> dict[str, dict[str, Any]]:
    """本实例行业的追加岗位(识别不出行业/通用=空·别的行业岗位不出现)。"""
    try:
        from poc_pharma.shared.industry_packs import current_label
        return INDUSTRY_JOBS.get(current_label(), {})
    except Exception:  # noqa: BLE001
        return {}


def all_jobs() -> dict[str, dict[str, Any]]:
    """通用 8 岗 + 本行业追加岗(单一入口·get_job/list_jobs 都走这)。"""
    return {**JOBS, **_industry_extra()}


def get_job(job_key: str, jd: str = "") -> dict[str, Any]:
    """取岗位定义。已知模板→返回模板；custom/未知→通用框架 + 调用方自带 JD。"""
    job = all_jobs().get(job_key)
    if job:
        return {"key": job_key, **job}
    g = dict(_GENERIC)
    if jd:
        g["summary"] = jd
    return {"key": "custom", **g}


def list_jobs() -> list[dict[str, str]]:
    """岗位模板清单（前端下拉用）：key + title + summary。行业岗排前面(本行业的最常用)。"""
    extra = _industry_extra()
    ordered = {**extra, **{k: v for k, v in JOBS.items() if k not in extra}}
    return [{"key": k, "title": v["title"], "summary": v["summary"]} for k, v in ordered.items()]


def job_brief(job: dict[str, Any]) -> str:
    """把岗位定义渲染成给打分模型看的简洁要求块。"""
    lines = [f"岗位：{job.get('title', '')}", f"职责：{job.get('summary', '')}"]
    if job.get("must_have"):
        lines.append("硬性要求：" + "；".join(job["must_have"]))
    if job.get("nice_to_have"):
        lines.append("加分项：" + "；".join(job["nice_to_have"]))
    if job.get("red_flags"):
        lines.append("风险关注点：" + "；".join(job["red_flags"]))
    dims = job.get("dimensions") or []
    if dims:
        lines.append("评分维度（权重）：" + "、".join(f"{n}({w})" for n, w in dims))
    return "\n".join(lines)
