"""Feature flags / 杀开关（第五章 爆炸半径）。

一个子系统出事时，不用回滚整个版本——env 置 0 重启即可单独关掉它，其余功能照常。统一入口 `ff("NAME", default)`（env
`FF_<NAME>`），调用处即查即用（改 env 重启生效，单进程不需要热更）。不许有暗开关。

已登记开关（默认全开）：
  FF_MULTIMODAL_MEDIA 语音/视频重处理（whisper/ffmpeg 出问题时关——退化为提示用户发文字）FF_KB_AUTO_INGEST 上传文档自动
  入知识库（嵌入/DB 出问题时关——不影响问答主链路）FF_KB_SEARCH 知识库检索工具（检索把 Agent 带偏/库坏时关——Agent 如实
  说没查到）已登记开关（默认关·2.0 增强）：
  FF_RESEARCH_V2 深度研究 2.0（反思补查+编号引用·关= 单轮行为）FF_HANDOFF_CONTEXT 转派交接背景包（Nova 派工带最近几轮
  浓缩上下文；关=纯 task）FF_TEAM_PULSE 日间团队冒泡（每天 15:00 值班同事按日轮换在群里说句真数据的话；关=只有晨会）
  FF_TEAM_FEED 事件驱动团队动态（办成值得说的事→当事同事群里说一句+推老板通知；节流防刷屏）FF_LOOSE_ENDS 遗漏巡检（每
  天 11:00/16:30 查超期跟进/项目卡点，有漏才行动；干净静默）（MEMORY_RECALL_VECTOR 为普通 env 非 FF_*：L12 冷库语义向
  量召回，关=关键词重叠）已登记开关（默认开·注入防护第四层）：
  FF_INJECTION_GUARD 输入层注入防护（对外面命中疑似提示词注入→中和后再喂 LLM+告警；关=仍照常扫描/告警但不【中和/拦截】
                        动作，退化为"只看不拦"·向后兼容）已登记开关（默认开·对话连续性）：
  FF_CONVO_CONTINUITY 对话中枢一个对话一份完整记录（shared/hub_transcript·谁接话都看同一份·超长自动压成前情摘要；关=回
                        到按同事分开的 12 轮记忆、粘性回到 10 分钟·其它渠道本来就不受影响）已登记开关（默认开·Claude
                        模式第一阶段·走 runtime_flags 可按企业关）：FF_THINKING 先想再答（shared/thinking_mode·同事生
                        成回答的调用带 adaptive 思考+放宽回答上限；关=请求参数与改前逐字节相同·太慢/太贵时先关它）已登
                        记开关（默认开·组织架构·运维应急总闸·只认 env·不进老板面板）：FF_ORG_POLICY 组织架构参与判定的
                        总闸（shared/org.policy_on）。本来就没有任何判定读组织架构；置 0 = 组织数据照存照改，上级链 /
                        团队成员等判定类函数一律回「没有组织架构」的结果，后续阶段按上级审批 / 额度 / 团队可见等新判定
                        全部回到原来的路（数据保留·改回 1 即恢复）注：风控/价格红线/注入防护判定逻辑本身【没有】关红线
                        的开关——FF_INJECTION_GUARD 只控"拦不拦"，scan/告警恒开；红线(处方药0价)由价格红线代码独立兜底，
                        与本层正交、本层关了也不破。其余既有 env 开关（APPROVAL_GATE/KB_BACKEND 等）各留原位。
"""

from __future__ import annotations

import os


def ff(name: str, default: bool = True) -> bool:
    """查 feature flag：env FF_<NAME>（"0"/"false"/"off"=关，"1"/"true"/"on"=开），未设用默认。"""
    raw = os.getenv(f"FF_{name.upper()}", "").strip().lower()
    if raw in ("0", "false", "off", "no"):
        return False
    if raw in ("1", "true", "on", "yes"):
        return True
    return default
