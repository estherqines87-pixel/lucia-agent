"""Dashboard 只读聚合 API —— 前端中控台接真数据。

设计约束（勿违背）：
1. 价格红线：本模块绝不查 prices / customer_agreements 表、绝不返回任何价格字段。
   orders.total_amount 是单据级总额且 orders 无行项目（无产品/数量列），反推不出任何单价。
2. 公网 main 网关不开无鉴权端点：一律要真登录会话（X-Session-Token / cookie）；旧共享口令DASHBOARD_TOKEN 的过渡分支 已
   删，无会话一律 401。
3. 只读：仅 SELECT 聚合，无任何变更操作。
"""

from __future__ import annotations

import contextlib
import os
import re as _re_mod
import secrets
from typing import Any

from fastapi import (
    APIRouter,
    Cookie,
    Depends,
    File,
    Form,
    Header,
    HTTPException,
    Request,
    Response,
    UploadFile,
)
from pydantic import BaseModel, ConfigDict

from poc_pharma.db import db_client
from poc_pharma.shared import brain_tiers as _bt
from poc_pharma.shared import edition, webauth
from poc_pharma.shared import team_roster as _team_roster
from poc_pharma.shared.content_pack import text as content_text


# ── 请求体模型（Pydantic 化首批）：类型闸从「路径存在性」升到「字段级」
# OpenAPI 里长出真字段 schema → 前端 gen:api-types 拿到真类型 → CI drift gate 兜底。口径：extra="ignore"（旧前端多传字
# 段不拒）·默认值与旧 dict.get 逐一对齐=行为不变。逐批补：本批 4 个写端点
class SetFlagBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    name: str = ""
    on: bool | None = False   # None=清除本层表态回未表态


class ExceptionSpecBody(BaseModel):
    """「批准并在本对话破例」的破例内容（组织架构）。"""
    model_config = ConfigDict(extra="ignore")
    kind: str = ""                 # capability 能力 / quota 额度
    key: str = ""                  # 能力组 key 或额度项 key
    value: float | None = None     # 额度类：临时额度；能力类不填
    until: str | None = None       # 有效至（不填 = 当天 23:59·最长 24 小时）
    max_uses: int | None = None    # 只用几次（不填 = 有效期内不限）
    reason: str = ""


class ApprovalDecideBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    ticket: int | str | None = 0   # 宽收窄验：沿用端点内 int() 校验保 400 文案不变
    action: str = ""               # approve / reject / forward（同意并上送·组织架构）/ approve_exception
    comment: str = ""
    step: int | None = None        # 点的是第几级（防点到已经过去的那一步·按上级走的单才看）
    exception: ExceptionSpecBody | None = None   # action=approve_exception 时的破例内容


class CdkRedeemBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    code: str = ""


class FeedbackBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    text: str = ""
    category: str = ""   # 可空；只认 feedback_relay.CATEGORIES 里的固定值（其它一律当空）


class EntCurrencySetBody(BaseModel):
    """E4-1 企业本币（只换界面金额的符号与写法·不换算金额）。currency 空串 = 清掉、回到默认取法。"""
    model_config = ConfigDict(extra="ignore")
    currency: str = ""


class GoalCreateBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    agent: str = ""
    objective: str = ""
    points_budget: int | None = None   # 缺省=GOALS_DEFAULT_BUDGET


class MonitorAckBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    operator: Any = ""   # 端点内 str() 包裹沿用（None→"None" 原语义不变）
    event: Any = ""
    by: Any = ""
    note: Any = ""


class GoalActionBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    goal_id: int | str | None = 0
    action: str = ""                   # pause / resume / budget
    points_budget: int | None = None   # 仅 action=budget 时需要


# ── 续批：其余 dict Body 端点全部改模型，行为零变化。
# 口径同首批：extra="ignore"·默认值与旧 dict.get 逐一对齐。三条派生规矩——
# ① 宽收窄验：端点内已有 int()/自定义校验的字段收 `int | str | None`，沿用端点内校验保 400 文案；
# ② 原代码做 truthy / isinstance 分支或原样交下游的字段用 `Any = None` 保原语义
#    （isinstance(list) 判定的默认绝不能是 []，否则回落文本分支永远走不到）；
# ③ 整体交下游 dict 的（_kb_scope/_split_records/_clean_upload_payload）用 body.model_dump() 透传。
class AuthLoginBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    account: str = ""
    password: str = ""
    code: str = ""            # 二次验证第二步：验证器 6 位码或恢复码·没开二次验证的账号忽略


class ReauthBody(BaseModel):
    """高危操作再验身：开了二次验证给 code，没开的给 password。"""
    model_config = ConfigDict(extra="ignore")
    code: str = ""
    password: str = ""


class ChangePasswordBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    old: str = ""
    new: str = ""


class AuthRegisterBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    account: str = ""
    password: str = ""
    name: str = ""
    signup_code: str = ""     # 首注册 boss 时·邀请制开启须有效
    role: str = ""            # 空=default（端点内 or "default"）


class RegisterEnterpriseBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    enterprise_name: str = ""
    account: str = ""
    password: str = ""
    name: str = ""
    code: str = ""            # 手机/邮箱验证码（FF_VERIFY_CODE 开时校验）
    signup_code: str = ""     # 厂商邀请码（FF_SIGNUP_INVITE 开时必填）


class RegisterEmployeeBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    invite_code: str = ""
    account: str = ""
    password: str = ""
    name: str = ""
    position: str = ""
    id_card: str = ""
    code: str = ""


class SendCodeBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    account: str = ""
    purpose: str = "register"   # register / reset


class ResetPasswordBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    account: str = ""
    code: str = ""
    new: str = ""


class ForgotPasswordBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    account: str = ""


class ApproveEmployeeBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    user_id: int | str | None = 0     # 宽收窄验：沿用端点内 int()
    role: str = ""                    # 空=default


class ResetEmployeePasswordBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    account: str = ""
    new: str = ""


class DisableEmployeeBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    user_id: int | str | None = 0     # 宽收窄验：端点内 int()


class SecretaryAskBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    message: str = ""
    agent: str = ""           # 空=secretary
    source: str = ""          # 桥的来源（workbuddy / wechat / openclaw…）——会话、令牌、身份按来源分开
    sender: str = ""          # 桥上带的发送人标识（如微信号）——带了就必须在该来源的白名单里


class NotifyCenterReadBody(BaseModel):
    """标已读：不带 id=全部已读（原行为）；带 id=只读这一条（通知中心重做）。"""
    model_config = ConfigDict(extra="ignore")
    id: int | str | None = None


class NotifyCenterDeleteBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: int | str | None = None


class AutoMemoryUpdateBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: int | str | None = None
    content: str = ""


class AutoMemoryDeleteBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: int | str | None = None


class I18nTranslateBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    texts: Any = None         # 端点内 isinstance(list) 判定·非列表=空结果
    to: str = ""              # 空=en


class DashboardAskBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    message: str = ""
    conv: str = ""            # 会话分段（服务端 sanitize·只能伪造自己的）
    agent: Any = None         # 花名/服务名·空=Nova 分诊
    content: Any = None       # 上传件原生块（_clean_upload_payload 消毒）
    derived: Any = None       # 上传件派生文字
    plan_only: bool = False   # 「先出方案」：本轮只出方案（Agent 侧工具闸代码强制·见 shared/plan_mode）
    cards: bool = False       # 界面能显示「确认卡/打开」按钮（新版对话框才带；旧版/桌面旧包不带→后台不弹卡改说人话）
    keep_files: bool = False  # 这个界面会把同事生成的文件引用存进对话（两个对话中枢才带）→ 服务器加密存一份（默认 90 天）；
                              #        浮层面板 / 旧版桌面包不带 → 不存（它们重开就看不到·存了白占地方）
    lang: str = ""            # 界面语言 zh / en / ms（计算结果的图表与表头跟着走·只登记·不改别的行为）


class DashboardAskMultiBody(DashboardAskBody):
    """多任务对话：载荷与 /ask 同形（每端点一模型·OpenAPI 各出各的 schema）。"""


# E2（英文客户实测）：只传文件、没写一个字时替用户补的那句——拿不到原话就按界面语言（同事据此判本轮语种、回复与尾注跟着
# 走）。中文界面 / 没带 / 别的语言 = 原来那句中文（逐字不变）。
_UPLOAD_ONLY_MSG = {
    "zh": "请查看我上传的内容并处理。",
    "en": "Please review what I uploaded and handle it.",
    "ms": "Sila semak kandungan yang saya muat naik, kemudian uruskan.",
}


def _upload_only_message(lang: Any) -> str:
    return _UPLOAD_ONLY_MSG.get(str(lang or "").strip().lower(), _UPLOAD_ONLY_MSG["zh"])


class RpaJudgeBody(BaseModel):
    """飞书自动配置引擎的判断请求（桌面端转来）：pick=按意图选按钮 / state=是否到预期 / error=报错归类。"""
    model_config = ConfigDict(extra="ignore")
    kind: str = ""
    intent: str = ""
    candidates: list[str] | None = None
    expect: str = ""
    page_text: str = ""


class ClientErrorBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    where: str = ""
    detail: str = ""


class FeishuCredentialsBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    items: Any = None         # [{role, app_id, app_secret, verify_token}]·端点内 isinstance(list)


class EvolutionApplyBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    item_id: int | str | None = 0


class HistorySettingsBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    convo_retention_days: Any = None    # 原样交 conversation_store.set_settings 自校验
    history_visibility: Any = None
    archive_after_days: Any = None


class MemoryCompactBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    older_than_days: int | str | None = None


class ExperienceAnalyzeBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    source: str = ""          # history=从会话历史拉语料
    days: int | str | None = 90
    limit: int | str | None = 200
    agent: Any = None
    won_records: Any = None   # 数组优先；否则 won_text 按空行切（_split_records）
    won_text: str = ""
    lost_records: Any = None
    lost_text: str = ""


class ExperienceItemsBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    items: list[Any] | None = None


class KbRestoreSourceBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    scope: str = ""
    source_name: str = ""


class TopicPageActionBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    scope: str = ""
    topic: str = ""
    action: str = ""          # mark_poor / distill / delete


class EvolutionSweepBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    days: int | str | None = 7
    estimate: Any = None      # truthy=只预告积分


class KbWizardProposeBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    source: str = ""          # folder=扫部署文件夹
    path: Any = None
    docs: Any = None          # [{name,text}]·非列表=按 name/text 单篇
    name: str = ""
    text: str = ""


class KbWizardConfirmBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    decisions: Any = None


class GoLiveBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    online: Any = True        # 端点内 bool() truthy


class RedlineAddBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    term: str = ""
    level: str = ""
    source: str = ""
    must_block: list[Any] | None = None   # 加词正反例自验
    must_pass: list[Any] | None = None


class KbFilesMarkBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    name: str = ""
    status: str = "ignored"


class KbReadinessDismissBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    ids: Any = None
    questions: Any = None     # 传题面则后端算哈希
    on: Any = True


class RedlineLevelBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    term: str = ""
    level: str | None = None  # 缺省两处默认不同（set_level=price / 台账留痕=""）·端点内分别落


class RedlineHealthAckBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    names: Any = None         # None=全量（须显式 all=true）
    all: Any = None
    on: Any = True


class RedlineReviewBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    term: str = ""            # D2：只盖「复核时间」，名单内容零变化


class ChatSyncPushBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    data: str = ""
    updated: int | str | None = None


class KbResearchBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    query: str = ""
    scope: str = ""


class KbResearchStreamBody(KbResearchBody):
    """流式深研：载荷与 /kb/research 同形。"""


class KbResearchExportBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    query: str = ""
    answer: str = ""
    sources: list[Any] | None = None


class KbSensitivityBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    scope: str = ""
    name: str = ""
    sensitivity: str = "internal"


class KbClearBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    scope: str = ""


class KbSelfTestBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    scope: str = ""
    n: int | str | None = 0   # 0=KB_SELFTEST_QUESTIONS


class KbSelfTestRecheckBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    scope: str = ""
    q: str = ""
    expected: str = ""


class FlowStartBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    subject: str = ""
    template: str = ""        # 空=project_delivery


class FlowAdvanceBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    subject: str = ""
    note: str = ""


class RenewRequestBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    months: int | str | None = 12
    kind: str = "recharge"    # recharge / contact / desktop_install[:<平台>-<架构>]；旧客户端的 renew / pack:<名> 照收


class HrJobUpsertBody(BaseModel):
    # 唯一 extra="allow"：旧协议允许「job 缺省=整个 body 就是岗位定义」→ model_dump 必须保留未声明字段
    model_config = ConfigDict(extra="allow")
    key: str = ""
    job: Any = None


class HrCompareBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    candidate_ids: list[Any] | None = None


class HrDecideBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    decision: str = ""


class HrScreenUrlBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    url: str = ""
    job_key: str = "custom"
    jd: str = ""
    batch_id: int | None = None      # 给了=追加进当前榜单（只认本企业批次·岗位以批次为准）


router = APIRouter()

_SEED_TASKS: set[Any] = set()   # 后台建台账任务引用（防 asyncio create_task 被 GC 掐掉）

# 库存低于此水位计入「库存预警」（与 Atlas 库存建议的演示口径一致，可 env 调）
LOW_STOCK_THRESHOLD = int(os.environ.get("DASHBOARD_LOW_STOCK_THRESHOLD", "50"))
_SESSION_MAX_AGE = int(os.getenv("SESSION_TTL_SEC", str(7 * 24 * 3600)))


# ── 鉴权（P1-b）：只认真登录会话。旧共享口令 DASHBOARD_TOKEN 的过渡分支已删除（T-10：
#    一枚无会话的静态老板身份=绕过设备信任/会话作废；前端早已不用）——锁测试禁止回潮。──
async def current_user(
    x_session_token: str | None = Header(default=None),
    session: str | None = Cookie(default=None),
    request: Request = None,  # type: ignore[assignment]  # FastAPI 按注解注入；直接调用（单测）可不传
) -> dict[str, Any]:
    """认出请求者：会话 token→真实用户与角色；没有/无效→401。"""
    tok = x_session_token or session
    if tok:
        sess = await webauth.get_session(tok)
        if sess:
            # #1 停用立刻断：每次请求复查实例软停 + 企业状态——被远程停用/未付费/待开通的，
            #    已登录的会话也即时失效（否则厂商只调 instance/suspend 时旧会话能活到 token 过期 7 天）。
            if sess.get("role") != "vendor":
                from poc_pharma.shared import instance_gate
                # 断供闸：实例被远程停用 或 license 失效——与 bot/concierge 的 is_active() 单一口径对齐
                # （原只查 is_suspended 漏 license：签发正式 license 到期时 bot 停了网页却照放=单边漏洞）
                if not instance_gate.is_active():
                    msg = instance_gate.suspend_message() if instance_gate.is_suspended() else "系统授权已到期，请联系 Lucia"
                    # 402=断供，前端弹全屏拦截层（与功能级 403 区分）；X-QK-402 头=结构化分型（原来前端靠中文正则 /积分/ 猜类型，英文/马来
                    # 客户积分不足会被误判成断供全屏）
                    raise HTTPException(status_code=402, detail=msg, headers={"X-QK-402": "suspend"})
                try:
                    active = await webauth.enterprise_active(sess.get("enterprise_id"))
                except Exception:  # noqa: BLE001 - DB 故障放行防误锁（与 is_suspended 缓存容错同口径，不因 DB 抖动锁全员）
                    active = True
                if not active:
                    raise HTTPException(status_code=402, detail="贵司服务已暂停或待开通，请联系 Lucia",
                                        headers={"X-QK-402": "suspend"})
                # 自查：个人状态也复查——登录闸补 pending 前已发的旧会话要即时失效（否则修复部署前钻进来的待审批员工，会话还能活满 7 天
                # TTL）。DB 抖动放行同口径。角色也每次回库读（与状态合并成一次查询）——原来角色写在会话里，老板把经理降成销售，旧登录最
                # 长 7 天还按经理放行。读不到库就沿用会话里的角色（同口径不误锁）。
                uid = sess.get("user_id")
                if uid is not None:
                    try:
                        async with db_client.get_connection() as conn:
                            st_row = await conn.fetchrow(
                                "SELECT status, role FROM app_users WHERE user_id = $1", uid)
                    except Exception:  # noqa: BLE001
                        st_row = None
                    st = st_row["status"] if st_row is not None else None
                    if st == "disabled":
                        raise HTTPException(status_code=403, detail="你的账号已被停用，如有疑问请联系老板")
                    if st == "pending":
                        raise HTTPException(status_code=403,
                                            detail="你的账号待老板审批激活，暂无法使用")
                    db_role = str(st_row["role"] or "") if st_row is not None else ""
                    if db_role and db_role != sess.get("role"):
                        sess = {**sess, "role": db_role}
                # Argus 紧急锁定：锁着时除老板以外的会话一律 423（上锁那一刻已全部作废·这里兜住漏网的旧会话）
                if sess.get("role") != "boss":
                    from poc_pharma.shared import lockdown as _ld
                    if await _ld.is_locked(sess.get("enterprise_id")):
                        raise HTTPException(status_code=423, detail=_ld.SESSION_LOCKED)
            # 老板强制二次验证：登录时被标记「须先去开启」的会话，只放行账户/个人资料/登出/版本/翻译这几条路径，其余一律 428 +
            # X-QK-2FA-Setup（前端据此打开「个人资料 › 账户」）。本人开好了即自动解除。
            if sess.get("tfa_setup"):
                from poc_pharma.shared import second_factor as _sf2
                _path = str(getattr(getattr(request, "url", None), "path", "") or "")
                if not _sf2.path_allowed_during_setup(_path):
                    _still = True
                    try:
                        _still = not await _sf2.is_enabled(int(sess["user_id"]))
                    except Exception:  # noqa: BLE001 - 判不了按仍需开启（策略已开·安全侧）
                        _still = True
                    if _still:
                        raise HTTPException(status_code=428, detail=_sf2.MSG_SETUP_REQUIRED,
                                            headers={"X-QK-2FA-Setup": "1"})
                    try:
                        await webauth.update_session(tok, tfa_setup=None)
                    except Exception:  # noqa: BLE001
                        pass
            # 活跃会话「最近活动」（每会话每分钟最多写一次·绝不抛）
            try:
                from poc_pharma.shared import account_security as _acs
                await _acs.touch(tok, sess)
            except Exception:  # noqa: BLE001
                pass
            # 巡检测试企业的请求不进服务质量统计（按企业身份认·见 observability.metrics_path_label）
            from poc_pharma.shared.observability import mark_if_synthetic
            await mark_if_synthetic(request, sess.get("enterprise_id"))
            return sess
    raise HTTPException(status_code=401, detail="未登录或会话已过期，请登录")


def _require_role(allowed: set[str]):
    """生成一个「限定角色」依赖：不在 allowed 里 → 403。"""
    async def _dep(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
        if user.get("role") not in allowed:
            raise HTTPException(status_code=403, detail="无权访问此功能")
        return user
    return _dep


# 经营数据可见范围 = boss + manager；监控/花名册/员工管理 = boss 专属
_biz_viewer = _require_role({"boss", "manager"})
_boss_only = _require_role({"boss"})
# 高危操作再验身（shared/stepup）：最近 10 分钟内没验过身（验证器码/密码）→ 428 + X-QK-Reauth。审批批准 / 权限开关 / 团
# 队管理 / 积分·CDK 走这两个；价格页老板直办在 price_api；删除账户等在 profile_api。
from poc_pharma.shared import stepup as _stepup  # noqa: E402

_boss_only_stepup = _stepup.guarded(_boss_only)
_user_stepup = _stepup.guarded(current_user)
_NOTIFY_TASKS: set[Any] = set()   # 后台回执任务持引用防 GC


async def _approver_view(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """审批中心的门（组织架构）：老板照旧；其他人只有在**本企业设了组织架构且总闸开着**时才进得来（看「待我审批 / 我发起的 /
    我团队发起的」）。没有组织数据 → 403「无权访问此功能」——与原来 `_boss_only` 逐字相同。"""
    if user.get("role") == "boss":
        return user
    try:
        from poc_pharma.shared import org_route
        await org_route.refresh()
        if org_route.has_org(user.get("enterprise_id")):
            return user
        # 组织架构：老板的代批人（企业没设组织架构也能有）——只认库里此刻有效的代批行
        from poc_pharma.shared import delegation
        if user.get("user_id") is not None and delegation.boss_acting(user.get("enterprise_id"), int(user["user_id"])):
            return user
    except Exception:  # noqa: BLE001 - 判不了 = 当没有组织架构（只老板）
        pass
    raise HTTPException(status_code=403, detail="无权访问此功能")


# 批 / 驳 / 同意并上送：老板，或（有组织架构时）这张单当前这一级的审批人——在端点里按单核；都要先再验身（与原来同口径）
_approver_stepup = _stepup.guarded(_approver_view)


def _boss_path(user: dict[str, Any]) -> bool:
    """审批端点里走「老板原路」还是「上级按单核」：只有角色明确是老板才走原路。角色空 / 缺 → 一律按非老板（上级按单核·
    原来空角色当老板＝判不了就放行；会话里角色读丢了的人也能越级批）。"""
    return str(user.get("role") or "") == "boss"


async def _require_reg_code(account: str, code: str, purpose: str = "register") -> None:
    """注册/找回 验证码闸。FF_VERIFY_CODE 默认关=不校验(向后兼容)；开了才必须验。"""
    if os.getenv("FF_VERIFY_CODE", "0") != "1":
        return
    from poc_pharma.shared import verify_code
    if not await verify_code.check_code(account, code, purpose):
        raise HTTPException(status_code=400, detail="验证码错误或已过期，请重新获取")


def _signup_invite_required() -> bool:
    """邀请制开关：FF_SIGNUP_INVITE=1 时注册企业必须凭厂商发的邀请码；默认关=向后兼容。"""
    if edition.is_community():   # 没有服务方发注册邀请码；第一家之后的注册由 create_enterprise 拦
        return False
    return os.getenv("FF_SIGNUP_INVITE", "0") == "1"


async def _require_signup_code(signup_code: str) -> None:
    """邀请制闸：开了就必须带有效未用的注册邀请码（最终原子消费在 create_enterprise 事务内）。"""
    if not _signup_invite_required():
        return
    if not await webauth.signup_code_valid(signup_code):
        raise HTTPException(status_code=403, detail="需要有效的注册邀请码——请向 Lucia 申请")


# ── 登录暴力破解防护：账号+IP 失败计数·连错阈值锁定·成功清零 ──
_LOGIN_MAX_FAILS = int(os.getenv("LOGIN_MAX_FAILS", "8"))
_LOGIN_LOCK_SECONDS = int(os.getenv("LOGIN_LOCK_SECONDS", "900"))   # 15 分钟


def _real_login_ip(request: Request) -> str:
    """真实客户端 IP：经 cloudflared 隧道来的真源 IP 在 cf-connecting-ip 头；
    退化到 x-forwarded-for 首跳；都没有则返回空串（绝不落隧道常量 socket 对端 IP）。

    （安全审计）：直接用 request.client.host 时，所有流量都经隧道/docker-proxy 进来→ 容器看到的是同一个常量 IP → 「按
    IP 锁」会变成「全公司一把锁」（任一员工错 8 次或公网攻击者刷 8 次 → 含老板全部登不进）。只有拿到 **头里真实的
    per-user IP** 才用 IP 键，否则不用。"""
    hdr = (request.headers.get("cf-connecting-ip")
           or (request.headers.get("x-forwarded-for") or "").split(",")[0]).strip()
    return hdr   # 空=没有可信的 per-user IP → 调用方只用账号键


async def _login_keys(account: str, ip: str) -> list[str]:
    ks = []
    if account.strip():
        ks.append(f"login:fail:acct:{account.strip()[:120]}")
    # 只有拿到「头里的真实 per-user IP」才加 IP 键——退化的隧道常量 IP（socket 对端）绝不入键，
    # 否则一人被锁全公司连累。account 键始终在=撞库/暴力破解仍被逐账号锁死兜底。
    if ip:
        ks.append(f"login:fail:ip:{ip[:60]}")
    return ks


async def _login_locked(account: str, ip: str) -> bool:
    try:
        r = await webauth._get_redis()
        for k in await _login_keys(account, ip):
            v = await r.get(k)
            if v is not None and int(v) >= _LOGIN_MAX_FAILS:
                return True
    except Exception:  # noqa: BLE001 - Redis 不可达 → 不锁（可用性优先·撞库仍受密码强度兜底）
        return False
    return False


async def _login_fail(account: str, ip: str) -> None:
    try:
        r = await webauth._get_redis()
        for k in await _login_keys(account, ip):
            n = await r.incr(k)
            if n == 1:
                await r.expire(k, _LOGIN_LOCK_SECONDS)
    except Exception:  # noqa: BLE001
        pass


async def _login_ok(account: str, ip: str) -> None:
    try:
        r = await webauth._get_redis()
        for k in await _login_keys(account, ip):
            await r.delete(k)
    except Exception:  # noqa: BLE001
        pass


# ── 登录 / 登出 / 当前用户 / 改密 / 注册（P1-b）──
@router.post("/api/auth/login")
async def auth_login(request: Request, resp: Response, body: AuthLoginBody) -> dict[str, Any]:
    account = str(body.account)
    # 登录限流（唯一在线撞库敞口）：按账号+IP 计失败数，Redis 滑窗——连错 8 次锁 15 分钟，返回 429。成功即清计数。防在线暴力
    # 破解。
    _ip = _real_login_ip(request)   # 只在拿到头里真实 per-user IP 时才按 IP 锁，防隧道常量 IP 全公司连累
    if await _login_locked(account, _ip):
        raise HTTPException(status_code=429, detail="尝试过于频繁，请 15 分钟后再试（或联系管理员）")
    # 安全巡检 S3：被攻击的账号临时锁定（到点自动解锁）
    from poc_pharma.shared import abuse_guard
    if await abuse_guard.is_banned(account=account):
        raise HTTPException(status_code=429, detail="尝试过于频繁，请稍后再试（或联系管理员）")
    user = await webauth.authenticate(account, str(body.password))
    if not user:
        await _login_fail(account, _ip)
        await abuse_guard.note("login_fail", ip=_ip, account=account)
        raise HTTPException(status_code=401, detail="账号或密码不正确")
    await _login_ok(account, _ip)
    # 企业未开通(待厂商审批)/被停用(未付款)→ 全员(含老板)登不进。vendor/无企业账号不受影响。
    if user.get("role") != "vendor":
        from poc_pharma.shared import instance_gate
        if not instance_gate.is_active():       # 软停门(4A)：远程停用 或 license 失效 → 含老板都登不进（与 current_user 同口径）
            raise HTTPException(status_code=403, detail=instance_gate.suspend_message() if instance_gate.is_suspended() else "系统授权已到期，请联系 Lucia")
        st = await webauth.enterprise_status(user.get("enterprise_id"))
        if st == "pending":
            raise HTTPException(status_code=403, detail="贵司账号正在审核开通中，请等 Lucia 开通后再登录")
        if st == "suspended":
            raise HTTPException(status_code=403, detail="贵司服务已暂停，请联系 Lucia 客服开通")
        if st == "banned":   # #191 永久封禁(终态)：与「暂停」话术区分——不引导续费
            raise HTTPException(status_code=403, detail="贵司服务已终止，如有疑问请联系 Lucia")
        # 个人状态闸(e2e 抓漏)：企业闸之外还要查本人——凭码注册后 pending 的员工在老板审批前不能进系统（原来漏了这道，pending 也
        # 能以只读身份登录）。
        if user.get("status") == "pending":
            raise HTTPException(status_code=403, detail="你的注册已提交，等老板在「员工管理」里审批激活后即可登录")
        # Argus 紧急锁定：锁定期间除老板以外一律登不进来（不发会话）
        if user.get("role") != "boss":
            from poc_pharma.shared import lockdown as _ld
            if await _ld.is_locked(user.get("enterprise_id")):
                raise HTTPException(status_code=423, detail=_ld.SESSION_LOCKED)
    # 二次验证第二步：密码与状态闸都过了之后——账号开了二次验证且本次没带码 → 不发会话，回 428 + X-QK-2FA（与受信任设备 428
    # 同款「需要第二步」回包）；码错同样 428（留在输码那一步·计入 5 次锁）；锁着 429。没开二次验证的账号此段零影响。
    from poc_pharma.shared import second_factor as _sf
    _sf_verified = False
    try:
        _sf_verified = await _sf.login_step(user, str(body.code or ""))
    except _sf.SecondFactorRequired as _e:
        raise HTTPException(status_code=428, detail=_e.message, headers={"X-QK-2FA": "1"}) from None
    except _sf.LockedError as _e:
        raise HTTPException(status_code=429, detail=_e.message) from None
    except _sf.SecondFactorError as _e:
        raise HTTPException(status_code=428, detail=_e.message, headers={"X-QK-2FA": "1"}) from None
    # 受信任设备（个人资料批）：密码与状态闸都过了之后——本人或企业开了「要求使用受信任的设备」且这是新设备 → 不发会话，回
    # 428 + 人话（同时已通知受信任设备/飞书/企业微信去确认）。
    from poc_pharma.shared import account_security as _acs
    try:
        _did = await _acs.login_gate(user, _acs.read_device_cookie(getattr(request, "cookies", None)),
                                     getattr(request, "headers", None) or {})
    except _acs.DeviceVerifyRequired as _dv:
        _h = {"X-QK-Device-Verify": "1"}
        if _dv.set_cookie:
            _h["Set-Cookie"] = _dv.set_cookie   # 新设备号随 428 下发——批准后同一设备再登录才认得出
        raise HTTPException(status_code=428, detail=_dv.message, headers=_h) from None
    except Exception:  # noqa: BLE001 - 已开要求却判不了（Redis 故障）→ 安全侧：本次不放行
        raise HTTPException(status_code=503, detail="登录确认服务暂时不可用，请稍后再试") from None
    token = await webauth.create_session(user, extra={"dh": _acs.device_hash(_did)})
    # 二次验证批：刚用验证器码登进来 = 已验身（10 分钟内高危操作不再追问）；老板强制策略开着而本人没开 → 会话打「须先去开启」
    # 标记（current_user 据此只放行账户分区）。
    _tfa_setup_required = False
    try:
        if _sf_verified:
            import time as _time
            await webauth.update_session(token, reauth_at=_time.time())
        _tfa_setup_required = await _sf.setup_required(user)
        if _tfa_setup_required:
            await webauth.update_session(token, tfa_setup=1)
    except Exception:  # noqa: BLE001 - 标记失败不影响登录本身
        pass
    try:   # 活跃会话/设备登记 + 新设备登录提醒（fail-soft·绝不影响登录）
        await _acs.on_login_success(user, token, _did, getattr(request, "headers", None) or {})
    except Exception:  # noqa: BLE001
        pass
    _acs.set_device_cookie(resp, _did)
    # 时间戳：登录成功 → 刷 app_users.last_login_at（唯一登录成功点=这里；飞书/企微绑定只是绑身份不是登录）。fail-soft：写
    # 不上只打印，登录照常。
    try:
        from poc_pharma.shared import account_watch
        await account_watch.touch_login(account)
    except Exception:  # noqa: BLE001
        pass
    # 老板首次登录 → 启动开箱引导（部署审计）：私有部署下激活码兑在服务商账本，原「兑码成功」这个唯一触发点在本机永不发生——
    # 首登补上（幂等，引导过就不再动）。巡检测试企业（synthetic.py 统一判据）绝不触发开箱引导：引导会建飞书台账、动上线开关
    # ——测试账号每 5 分钟登录一次，30 天状态过期后会反复触发真实副作用。
    from poc_pharma.shared import synthetic as _syn
    _is_syn = False
    try:
        _is_syn = user.get("enterprise_id") is not None and int(user["enterprise_id"]) in await _syn.eids()
    except Exception:  # noqa: BLE001
        _is_syn = False
    if _is_syn:   # 巡检每 5 分钟登录一次：不进「登录可用率」统计
        from poc_pharma.shared.observability import mark_slo_exclude
        mark_slo_exclude(request, "synthetic")
    if user.get("role") == "boss" and user.get("enterprise_id") and not _is_syn:
        try:
            import asyncio as _aio

            from poc_pharma.shared import onboarding
            # M3：开箱含建 17 张飞书表(串行可达数十秒)——**丢后台**别阻塞登录响应；前端登录后 2.5s 轮询 /onboarding 拉进度。
            _aio.get_running_loop().create_task(
                onboarding.start_if_fresh(int(user["enterprise_id"])))
        except Exception:  # noqa: BLE001 - 引导失败绝不影响登录
            pass
    # cookie 给同源(经隧道直连后台)用；token 也返回给前端(跨域 Vercel 用 header 带回)
    resp.set_cookie(
        "session", token, httponly=True, samesite="lax",
        secure=os.getenv("COOKIE_SECURE", "1") == "1", max_age=_SESSION_MAX_AGE,
    )
    return {"ok": True, "token": token, "user": {
        "account": user.get("account"), "role": user.get("role", "default"), "name": user.get("name", ""),
        "twofa_setup_required": bool(_tfa_setup_required),
    }}


@router.post("/api/auth/reauth")
async def auth_reauth(
    request: Request, body: ReauthBody, user: dict[str, Any] = Depends(current_user),
    x_session_token: str | None = Header(default=None), session: str | None = Cookie(default=None),
) -> dict[str, Any]:
    """高危操作再验身：开了二次验证 → 验验证器码/恢复码；没开 → 验登录密码。通过 → 会话记 reauth_at（10 分钟内高危端点放行）。
    错码/错密码回 403（不是 401：401 会被前端当会话过期清掉）。"""
    from poc_pharma.shared import second_factor as _sf
    from poc_pharma.shared import stepup as _su
    tok = x_session_token or session
    if not _su.applicable(user) or not tok:
        raise HTTPException(status_code=400, detail=_su.MSG_NEED_PERSONAL)
    uid = int(user["user_id"])
    if await _sf.is_enabled(uid):
        if not str(body.code or "").strip():
            raise HTTPException(status_code=400, detail=_su.MSG_CODE_NEEDED)
        try:
            await _sf.verify(uid, body.code)
        except _sf.LockedError as _e:
            raise HTTPException(status_code=429, detail=_e.message) from None
        except _sf.SecondFactorError as _e:
            raise HTTPException(status_code=403, detail=_e.message) from None
    else:
        if not body.password:
            raise HTTPException(status_code=400, detail=_su.MSG_PASSWORD_NEEDED)
        acct = str(user.get("account") or "")
        _ip = _real_login_ip(request)
        if await _login_locked(acct, _ip):   # 与登录同一套暴力破解计数：错 8 次锁 15 分钟
            raise HTTPException(status_code=429, detail="尝试过于频繁，请 15 分钟后再试（或联系管理员）")
        if not await webauth.authenticate(acct, str(body.password)):
            await _login_fail(acct, _ip)
            raise HTTPException(status_code=403, detail=_su.MSG_PASSWORD_WRONG)
        await _login_ok(acct, _ip)
    import time as _time
    await webauth.update_session(tok, reauth_at=_time.time())
    return {"ok": True, "valid_for": _su.REAUTH_TTL}


@router.post("/api/auth/logout")
async def auth_logout(
    resp: Response,
    x_session_token: str | None = Header(default=None),
    session: str | None = Cookie(default=None),
) -> dict[str, Any]:
    await webauth.revoke_session(x_session_token or session)
    resp.delete_cookie("session")
    return {"ok": True}


@router.get("/api/auth/me")
async def auth_me(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    out: dict[str, Any] = {"account": user.get("account"), "role": user.get("role", "default"),
                           "name": user.get("name", ""), "legacy": bool(user.get("legacy")),
                           "twofa_setup_required": bool(user.get("tfa_setup"))}
    try:   # （需求）：员工 / 经理拿不到开关表——只读告诉侧栏「工单与帮助中心」开没开（读不到不带）
        from poc_pharma import support_api
        out["support"] = bool(support_api.enabled_for(user.get("enterprise_id")))
    except Exception:  # noqa: BLE001
        pass
    try:   # E4-1：界面金额用的企业本币（所有角色都要显示金额·只读）；读不到不带 → 前端按人民币（= 改前）
        from poc_pharma.shared import ent_currency
        out["currency"] = await ent_currency.currency(user.get("enterprise_id"))
    except Exception:  # noqa: BLE001
        pass
    return out


@router.get("/api/dashboard/currency")
async def get_ent_currency(user: dict[str, Any] = Depends(_biz_viewer)) -> dict[str, Any]:
    """E4-1 设置页「本币」：此刻生效的本币 + 怎么来的 + 可选清单。老板可改，经理只读。"""
    from poc_pharma.shared import ent_currency
    r = await ent_currency.resolve(user.get("enterprise_id"))
    return {**r, "choices": ent_currency.choices(), "can_edit": user.get("role") == "boss"}


@router.post("/api/dashboard/currency")
async def set_ent_currency(body: EntCurrencySetBody, user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    """E4-1：老板改本币——只换界面金额的符号与写法，**不换算任何金额**（数据按什么币种录入就是什么）。"""
    from poc_pharma.shared import ent_currency
    from poc_pharma.shared import tenant as _tenant
    eid = user.get("enterprise_id")
    if eid is None and await _tenant.is_multi_tenant():   # 解析不出归属（旧 token / 厂商）→ 拒改，绝不落到本机键
        raise HTTPException(status_code=403, detail="当前账号未绑定企业，无法设置本币")
    code = str(body.currency or "").strip()
    if code and not ent_currency.valid(code):
        raise HTTPException(status_code=400, detail="不认识这个币种")
    old = await ent_currency.resolve(eid)
    try:
        await ent_currency.set_currency(eid, code)
    except ValueError:
        raise HTTPException(status_code=400, detail="不认识这个币种") from None
    except Exception:  # noqa: BLE001 - 缓存库不可用
        raise HTTPException(status_code=503, detail="暂时保存不了，请稍后再试") from None
    r = await ent_currency.resolve(eid)
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision("ent_currency_set", enterprise_id=eid, old=old["currency"], new=r["currency"],
                     cleared=not code, by_uid=user.get("user_id"))
    except Exception:  # noqa: BLE001
        pass
    return {"ok": True, **r, "choices": ent_currency.choices(), "can_edit": True}


@router.post("/api/auth/change-password")
async def auth_change_password(
    body: ChangePasswordBody, user: dict[str, Any] = Depends(current_user),
) -> dict[str, Any]:
    r = await webauth.change_password(
        str(user.get("account", "")), str(body.old), str(body.new),
    )
    if "error" in r:
        raise HTTPException(status_code=400, detail=r["error"])
    return {"ok": True}


@router.post("/api/auth/feishu/claim-code")
async def feishu_claim_code(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """已登录用户领取飞书认领码：去飞书给任意 AI 同事发「绑定 <码>」即把飞书身份绑到本账号。"""
    if user.get("legacy"):
        raise HTTPException(status_code=400, detail="请用真实账号登录后再绑定飞书")
    code = await webauth.issue_claim_code(str(user.get("account", "")))
    return {"ok": True, "code": code, "expires_in": webauth._CLAIM_TTL,
            "hint": f"在飞书里给任意 AI 同事发：绑定 {code}"}


@router.post("/api/auth/register")
async def auth_register(
    body: AuthRegisterBody,
    x_session_token: str | None = Header(default=None),
    session: str | None = Cookie(default=None),
) -> dict[str, Any]:
    """注册账号。引导：系统第一个注册的人=老板(boss)；之后必须老板已登录才能加新账号(防路人乱注册)。
    手机/邮箱验证码(真实注册)待接短信/邮件服务后在后续块加；账号付费下载=产品化大阶段。"""
    account, password = str(body.account), str(body.password)
    name = str(body.name)
    if not await webauth.any_user_exists():
        # 防旁路：全新实例「首注册即 boss」在开启邀请制时也必须凭厂商发的码（挡陌生人 curl 抢 boss）
        sc = "" if edition.is_community() else str(body.signup_code)
        await _require_signup_code(sc)
        if edition.is_community():   # 第一个账号即老板：连企业一起建好并开通（没有企业号的老板很多功能用不了）
            r = await webauth.create_enterprise(name or "我的公司", account, password, boss_name=name or "老板")
        else:
            r = await webauth.create_user(account, password, role="boss", name=name or "老板")
        if "error" not in r and sc:
            await webauth.consume_signup_code(sc, account)  # 建 boss 成功后原子消费——防同码再用去注册另一家
    else:
        sess = await webauth.get_session(x_session_token or session)
        if not sess or sess.get("role") != "boss":
            raise HTTPException(status_code=403, detail="只有老板能添加新账号")
        # 角色白名单：vendor（厂商总控）绝不能经客户侧端点创建——否则老板自助提权接管整个厂商层。
        req_role = str(body.role or "default")
        # hr 原是幽灵角色——能力页展示 HR、_hr_viewer 放行 hr，但注册白名单发不出=永远无人能被授予
        if req_role not in {"boss", "manager", "sales", "ops", "hr", "default"}:
            raise HTTPException(status_code=400, detail="非法角色")
        r = await webauth.create_user(
            account, password, role=req_role, name=name,
            enterprise_id=sess.get("enterprise_id"),  # 员工继承老板企业（防混部跨租户旁路）
        )
    if "error" in r:
        raise HTTPException(status_code=400, detail=r["error"])
    return {"ok": True, "user": r["user"]}


# ── 企业注册：老板建药企发邀请码 / 员工凭码加入 ──
# 二者均开放注册（登录页「注册账号」入口）。真实性：手机/邮箱验证码待接短信/邮件服务，
# 当前 verified=False；员工还须老板审批才激活（老板=人肉关卡），boss 注册创建企业是厂商可见的。
@router.post("/api/auth/register-enterprise")
async def register_enterprise(body: RegisterEnterpriseBody) -> dict[str, Any]:
    """老板注册一家药企：建企业 + 发企业邀请码 + 建老板账号。返回邀请码（发给员工用）。"""
    await _require_reg_code(str(body.account), str(body.code))
    signup_code = str(body.signup_code).strip()
    await _require_signup_code(signup_code)   # 邀请制开启时：无有效邀请码直接挡掉
    r = await webauth.create_enterprise(
        str(body.enterprise_name),
        str(body.account),
        str(body.password),
        boss_name=str(body.name),
        signup_code=signup_code if _signup_invite_required() else "",
    )
    if "error" in r:
        raise HTTPException(status_code=400, detail=r["error"])
    trial_note = ""
    return {"ok": True, "invite_code": r["invite_code"],
            "enterprise": {"name": r["enterprise"]["name"],
                           "invite_code": r["enterprise"]["invite_code"]},
            "user": {"account": r["user"]["account"], "role": "boss"}, "trial_note": trial_note}


@router.post("/api/auth/register-employee")
async def register_employee(body: RegisterEmployeeBody) -> dict[str, Any]:
    """员工凭企业邀请码注册：归入药企、待老板审批分配角色。真实信息(姓名/职位/身份证)必填。"""
    await _require_reg_code(str(body.account), str(body.code))
    r = await webauth.register_employee(
        str(body.invite_code),
        str(body.account),
        str(body.password),
        name=str(body.name),
        position=str(body.position),
        id_card=str(body.id_card),
    )
    if "error" in r:
        raise HTTPException(status_code=400, detail=r["error"])
    return {"ok": True, "enterprise_name": r["enterprise_name"],
            "message": f"已提交加入「{r['enterprise_name']}」，请等老板审批后登录"}


# ── 验证码：发码 / 自助找回。公开端点。
# T-01：出厂与中央都没配发送通道时，原来「开发模式」把码直接回显 → 匿名可重置任意账号（含老板 / 厂商）密码。
#   现在：没配真实通道 → 发码直接拒（不生成码）；回显只在 APP_ENV=dev 且 VERIFY_CODE_DEV_ECHO=1；端点侧再剥一次。
# T-63：按 IP / 按账号 / 全局三只小时桶（Redis·带 TTL），超限 429 同一句话——不泄露账号是否存在。
_VCODE_IP_PER_HOUR = int(os.getenv("VCODE_IP_PER_HOUR", "10"))
_VCODE_ACCT_PER_HOUR = int(os.getenv("VCODE_ACCT_PER_HOUR", "5"))
_VCODE_GLOBAL_PER_HOUR = int(os.getenv("VCODE_GLOBAL_PER_HOUR", "300"))     # 短信计费泵的总闸
_VCODE_RESET_IP_PER_HOUR = int(os.getenv("VCODE_RESET_IP_PER_HOUR", "20"))  # 跨账号试码的 IP 桶（单账号另有连错 5 次作废）


def _public_ip(request: Request) -> str:
    from poc_pharma.shared.abuse_guard import client_ip
    return client_ip(request) or "?"


@router.post("/api/auth/send-code")
async def send_code(body: SendCodeBody, request: Request) -> dict[str, Any]:
    """给手机/邮箱发验证码。purpose: register(注册) / reset(找回)。限频内置；生产面永不回显码。"""
    from poc_pharma.shared import verify_code
    purpose = "reset" if str(body.purpose or "register") == "reset" else "register"
    account = str(body.account or "").strip()
    if not webauth.account_type(account):
        raise HTTPException(status_code=400, detail="请输入有效的手机号或邮箱")
    if not verify_code.configured() and not verify_code.dev_echo():
        raise HTTPException(status_code=400, detail=verify_code.MSG_NOT_CONFIGURED)   # fail-closed：不生成码
    ip = _public_ip(request)
    await _rate_limit_window(f"vcode:rl:ip:{ip}", _VCODE_IP_PER_HOUR, 3600, verify_code.MSG_TOO_MANY)
    await _rate_limit_window(f"vcode:rl:acct:{purpose}:{account.lower()}", _VCODE_ACCT_PER_HOUR, 3600,
                             verify_code.MSG_TOO_MANY)
    await _rate_limit_window("vcode:rl:all", _VCODE_GLOBAL_PER_HOUR, 3600, verify_code.MSG_TOO_MANY)
    r = await verify_code.issue_code(account, purpose)
    if "error" in r:
        raise HTTPException(status_code=400, detail=r["error"])
    if not verify_code.dev_echo():      # 无论发码层返回什么，非 dev 回显一律剥掉（双保险）
        r.pop("dev_code", None)
        r.pop("dev", None)
    return r


async def _after_password_reset(account: str) -> None:
    """找回密码成功后（T-01）：作废该账号**全部**会话（谁拿着旧会话都得重新登录）+ 本人安全提示 + 飞书/企微私信
    （与新设备登录提醒同一条通道）。全程 fail-soft：这里出错不影响密码已重置这个事实。"""
    try:
        u = await webauth.get_user(account)
        uid = (u or {}).get("user_id")
        if uid is None:
            return
        import time as _time

        from poc_pharma.shared import account_security as _acs
        try:
            await _acs.revoke_all(uid)
        except Exception as exc:  # noqa: BLE001
            print(f"[auth] 重置密码后作废会话失败(忽略): {type(exc).__name__}")
        text = ("您的账户密码刚刚通过「找回密码」重置 · " + _acs._fmt_local(_time.time()) +
                " · 所有设备已退出登录，请用新密码重新登录 · 如果不是您本人操作，请立即联系管理员")
        await _acs.push_notice(uid, "password_reset", text)

        async def _bg() -> None:
            try:
                await _acs._dm(await _acs.bindings(int(uid)), "【Lucia 安全提醒】" + text)
            except Exception:  # noqa: BLE001
                pass
        _acs._spawn(_bg())
    except Exception as exc:  # noqa: BLE001
        print(f"[auth] 重置密码后续处理失败(忽略): {type(exc).__name__}")


@router.post("/api/auth/reset-password")
async def reset_password(body: ResetPasswordBody, request: Request) -> dict[str, Any]:
    """自助找回密码：手机/邮箱验证码核对通过 → 直接设新密码（不需原密码）→ 作废全部旧会话并提醒本人。"""
    account = str(body.account or "").strip()
    if not webauth.account_type(account):
        raise HTTPException(status_code=400, detail="请输入有效的手机号或邮箱")
    from poc_pharma.shared import verify_code
    await _rate_limit_window(f"vcode:reset:ip:{_public_ip(request)}", _VCODE_RESET_IP_PER_HOUR, 3600,
                             "尝试太频繁，请稍后再试")
    if not await verify_code.check_code(account, str(body.code), "reset"):
        raise HTTPException(status_code=400, detail="验证码错误或已过期，请重新获取")
    r = await webauth.set_password(account, str(body.new))
    if "error" in r:
        raise HTTPException(status_code=400, detail=r["error"])
    await _after_password_reset(account)
    return {"ok": True}


@router.post("/api/auth/forgot-password")
async def forgot_password(body: ForgotPasswordBody) -> dict[str, Any]:
    """忘记密码（兼容旧端点）：现已支持自助找回——请改用 send-code(purpose=reset) + reset-password。"""
    account = str(body.account)
    if not webauth.account_type(account):
        raise HTTPException(status_code=400, detail="请输入有效的手机号或邮箱")
    return {"ok": True, "use": "send-code+reset-password",
            "message": "请用「获取验证码」+「重置密码」自助找回。"}


# ── 老板：本企业员工管理（boss 专属，作用域限自己的 enterprise_id）──
@router.get("/api/dashboard/employees")
async def list_employees(user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    """本企业全部成员（含待审批）。脱敏字段，无密码/明文身份证。

    带 invite_code（企业邀请码）：原来只在建号那一刻回显一次，老板事后没处查 →员工没码就注册不进来。本端点本就 boss 专
    属，回给老板无泄漏面。
    """
    eid = user.get("enterprise_id")
    if eid is None:
        return {"members": [], "note": "当前账号未绑定企业（旧版登录或服务商账号）"}
    members = await webauth.list_enterprise_members(eid)
    invite = ""
    try:
        async with db_client.get_connection() as conn:
            row = await conn.fetchrow(
                "SELECT invite_code FROM enterprises WHERE enterprise_id = $1", eid)
            invite = str(row["invite_code"]) if row and row["invite_code"] else ""
    except Exception:  # noqa: BLE001 查不到不拦名单主功能
        pass
    return {"members": members, "invite_code": invite,
            "pending_count": sum(1 for m in members if m["status"] == "pending")}


# 工具名 → 老板能看懂的能力名（角色能力范围可点开）。没登记的工具不外显（不泄内部词汇）。表搬到 shared/tool_labels（对
# 话进度要在各同事容器里就地换人话标签）；这里原名照旧，能力页口径逐字不变。
from poc_pharma.shared.tool_labels import TOOL_LABELS as _TOOL_LABELS  # noqa: E402

_ROLE_META = [("boss", "老板"), ("manager", "经理"), ("sales", "销售"),
              ("ops", "运营"), ("hr", "HR"), ("default", "只读")]


@router.post("/api/dashboard/invite-code/rotate")
async def rotate_invite_code(user: dict[str, Any] = Depends(_boss_only_stepup)) -> dict[str, Any]:
    """老板一键换新企业邀请码：旧码立即失效、已注册员工不受影响（码只在注册那一刻校验）。防码外泄后被陌生人占用。"""
    eid = user.get("enterprise_id")
    if eid is None:
        raise HTTPException(status_code=400, detail="当前账号未绑定企业")
    r = await webauth.rotate_invite_code(int(eid))
    if r.get("error"):
        raise HTTPException(status_code=500, detail=r["error"])
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision("invite_code_rotated", operator=str(user.get("account", "")),
                     enterprise_id=eid)
    except Exception:  # noqa: BLE001
        pass
    return r


@router.get("/api/dashboard/role-capabilities")
async def role_capabilities(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """每个角色具体能用哪些 AI 能力（真数据=RBAC 运行时判定用的同一张表，不是摆设文案）。

    老板在「能力权限」里按角色开关过的，这里要按**现行设置**算（原来只展示出厂表——老板关了销售的报价，这里还写着销售能
    报价）。按人单独设的不在角色口径里（那是个人例外）。"""
    from poc_pharma.shared import capability_policy as cp
    from poc_pharma.shared import rbac

    view: dict[str, Any] = {}
    eid = user.get("enterprise_id")
    if eid is not None:
        try:
            view = (await cp.view(int(eid))).get("roles") or {}
        except Exception:  # noqa: BLE001 - 读不到设置 → 按出厂表（与 can_use 读不到设置同口径）
            view = {}

    def _effective(key: str, base: Any) -> set[str]:
        tools = set(base or frozenset())
        for g, st in (view.get(key) or {}).items():
            if not st.get("custom") or g not in cp.GROUPS:
                continue
            gtools = cp.GROUPS[g][2]
            tools = (tools | set(gtools)) if st.get("on") else (tools - set(gtools))
        return tools

    all_labels = sorted(set(_TOOL_LABELS.values()))
    roles = []
    for key, label in _ROLE_META:
        tools = rbac.ROLE_TOOLS.get(key)
        if tools == "*":
            caps = all_labels
        else:
            caps = sorted({_TOOL_LABELS[t] for t in _effective(key, tools) if t in _TOOL_LABELS})
        roles.append({"key": key, "label": label, "count": len(caps), "capabilities": caps,
                      "all": tools == "*",
                      "customized": any(st.get("custom") for st in (view.get(key) or {}).values())})
    return {"roles": roles}


@router.post("/api/dashboard/employees/approve")
async def approve_employee(
    body: ApproveEmployeeBody, user: dict[str, Any] = Depends(_boss_only_stepup),
) -> dict[str, Any]:
    """老板审批员工：分配角色 + 激活。只能操作本企业的人（作用域防越权）。"""
    eid = user.get("enterprise_id")
    if eid is None:
        raise HTTPException(status_code=400, detail="当前账号未绑定企业")
    role = str(body.role or "default")
    from poc_pharma.shared import rbac_admin
    if role not in rbac_admin.ROLES:
        raise HTTPException(status_code=400, detail=f"未知角色，可选：{'/'.join(rbac_admin.ROLES)}")
    # 与对话确认卡同口径——不能把人设成老板、不能改自己、不能改另一位老板
    if role == "boss":
        raise HTTPException(status_code=400, detail="不能把员工设成老板")
    try:
        target = int(body.user_id or 0)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="员工编号不对") from None
    if target == int(user.get("user_id") or -1):
        raise HTTPException(status_code=400, detail="不能改自己的角色")
    cur_role, cur_status = None, None
    try:   # 读不到就交给下一步（approve_member 同样要读库·读不到照样失败）
        async with db_client.get_connection() as conn:
            _cur = await conn.fetchrow(
                "SELECT role, status FROM app_users WHERE user_id=$1 AND enterprise_id=$2", target, eid)
        if _cur is not None:
            cur_role, cur_status = _cur["role"], _cur["status"]
    except Exception:  # noqa: BLE001
        cur_role, cur_status = None, None
    if cur_role == "boss":
        raise HTTPException(status_code=400, detail="不能改老板的角色")
    r = await webauth.approve_member(target, role, enterprise_id=eid)
    if "error" in r:
        raise HTTPException(status_code=400, detail=r["error"])
    # 在职员工的角色真的变了 → 踢掉他已登录的全部会话（旧会话不再按旧角色放行·要重新登录）
    if cur_status == "active" and cur_role is not None and cur_role != role:
        await _revoke_sessions(target)
    # 审批/改角色后即时刷新 RBAC 角色缓存（本进程立刻·其它进程几秒内按版本号跟上）
    await _sync_roles()
    return r


async def _revoke_sessions(uid: int) -> int:
    """踢掉某人全部已登录会话（account_security.revoke_all·写作废水位）。失败只记日志、不挡主操作。"""
    try:
        from poc_pharma.shared import account_security
        return await account_security.revoke_all(int(uid))
    except Exception as exc:  # noqa: BLE001
        print(f"[employees] 踢下线失败(忽略): {type(exc).__name__}")
        return 0


async def _sync_roles() -> None:
    """改角色 / 停用后：本进程立刻重读账号表；跳能力版本号，各 AI 同事进程几秒内跟上（不再等 60 秒）。"""
    try:
        from poc_pharma.shared import capability_policy
        await capability_policy.bump_roles()
    except Exception:  # noqa: BLE001
        from poc_pharma.shared import rbac
        await rbac.refresh_roles_from_app_users()


@router.post("/api/dashboard/employees/disable")
async def disable_employee(
    body: DisableEmployeeBody, user: dict[str, Any] = Depends(_boss_only_stepup),
) -> dict[str, Any]:
    """老板停用离职员工：账号停用、踢掉他所有已登录设备、各 AI 同事不再替他干活。

    只能停本企业的人；不能停老板、不能停自己。要先再验身（与改角色 / 重置密码同口径）。"""
    eid = user.get("enterprise_id")
    if eid is None:
        raise HTTPException(status_code=400, detail="当前账号未绑定企业")
    try:
        target = int(body.user_id or 0)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="员工编号不对") from None
    if not target:
        raise HTTPException(status_code=400, detail="员工编号不对")
    if target == int(user.get("user_id") or -1):
        raise HTTPException(status_code=400, detail="不能停用自己")
    async with db_client.get_connection() as conn:
        row = await conn.fetchrow(
            "SELECT role, status, account, name FROM app_users WHERE user_id=$1 AND enterprise_id=$2",
            target, int(eid))
        if row is None:
            raise HTTPException(status_code=404, detail="找不到该员工，或不属于贵司")
        if row["role"] == "boss":
            raise HTTPException(status_code=400, detail="不能停用老板")
        already = row["status"] == "disabled"
        if not already:
            await conn.execute(
                "UPDATE app_users SET status='disabled' WHERE user_id=$1 AND enterprise_id=$2 AND role<>'boss'",
                target, int(eid))
    kicked = await _revoke_sessions(target)
    await _sync_roles()
    try:   # 组织架构：他名下还在等他审批的那一级当场改派给再上一级（只在设了组织架构时）
        from poc_pharma.shared import approval_chain, org_route
        if org_route.any_org():
            await approval_chain.after_org_change(int(eid))
    except Exception:  # noqa: BLE001
        pass
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision("employee_disabled", target_user=target, enterprise_id=eid,
                     by=str(user.get("account", "")), sessions_revoked=kicked)
    except Exception:  # noqa: BLE001
        pass
    return {"ok": True, "user_id": target, "status": "disabled", "already": already,
            "sessions_revoked": kicked}


@router.post("/api/dashboard/employees/reset-password")
async def reset_employee_password(
    body: ResetEmployeePasswordBody, user: dict[str, Any] = Depends(_boss_only_stepup),
) -> dict[str, Any]:
    """老板替本企业员工重置密码（无需原密码；作用域限本企业）。"""
    eid = user.get("enterprise_id")
    if eid is None:
        raise HTTPException(status_code=400, detail="当前账号未绑定企业")
    r = await webauth.admin_reset_password(
        str(body.account), str(body.new), enterprise_id=eid,
    )
    if "error" in r:
        raise HTTPException(status_code=400, detail=r["error"])
    # 重置密码＝怀疑账号被别人拿着 → 旧密码登录的设备一并踢下线
    if r.get("user_id") is not None:
        await _revoke_sessions(int(r["user_id"]))
    return {"ok": True}


# ── 厂商总控层：跨企业总览，「给我们(厂商)自己看的」。vendor 角色 / VENDOR_TOKEN 闸 ──
# 产品仍是单企业私有实例；本端点是厂商「自建注册+激活+监控各企业」那条线的总览（单实例时只一家）。
# 价格红线正交：只看注册/分组元数据，绝不返回任何价格字段。


# ── WorkBuddy 秘书接入：在 WorkBuddy 发指令→转飞书团队；团队主动推→出站队列 ──
_SECRETARY_AGENT_URLS = {
    # 默认 secretary=小秘 Agent；SECRETARY_AGENT_URL 未配时回退 Nova(向后兼容·小秘容器没起也能用)
    "secretary": os.getenv("SECRETARY_AGENT_URL") or os.getenv("ORCHESTRATOR_URL", "http://localhost:8104/ask"),
    "orchestrator": os.getenv("ORCHESTRATOR_URL", "http://localhost:8104/ask"),
    "sales": os.getenv("SALES_URL", "http://sales:8000/ask"),
    "client": os.getenv("CLIENT_URL", "http://client:8000/ask"),
    "cockpit": os.getenv("COCKPIT_URL", "http://cockpit:8000/ask"),
    "concierge": os.getenv("CONCIERGE_URL", "http://concierge:8000/ask"),
}


_SECRETARY_SOURCE_RE = _re_mod.compile(r"^[a-z0-9_-]{1,24}$")
# 同一条消息「执行中/刚执行完」不重复执行（MCP 桥超时重试、AI 重复调工具都会再发一遍）
_SECRETARY_RUNNING_TTL = 360          # 占位最长活多久（≥ 下面转发超时 300 秒）
_SECRETARY_DONE_TTL = int(os.getenv("SECRETARY_DEDUP_SECONDS", "120"))   # 办完后多久内同一句话直接回同一结果
_SECRETARY_LOCAL_DEDUP: dict[str, tuple[float, dict[str, Any]]] = {}     # Redis 不可用时的进程内兜底


def _secretary_source(raw: str) -> str:
    """桥的来源：小写字母/数字/-/_，最长 24；没给/不合规 → workbuddy（老桥不带来源=WorkBuddy）。"""
    s = str(raw or "").strip().lower()
    return s if _SECRETARY_SOURCE_RE.match(s) else "workbuddy"


def _secretary_env(base: str, source: str) -> str:
    """按来源取配置：先 `<base>_<来源大写>`（如 SECRETARY_TOKEN_WECHAT），没配再取通用 `<base>`。"""
    if source:
        v = os.getenv(f"{base}_{source.upper().replace('-', '_')}", "").strip()
        if v:
            return v
    return os.getenv(base, "").strip()


def _require_secretary_token(token: str, source: str = "") -> None:
    """秘书接入鉴权：X-Secretary-Token 须等于 env SECRETARY_TOKEN。未配/不符 → 403(fail-closed·防开放中继)。

    （微信、WorkBuddy 共用令牌）：可按来源配独立令牌 `SECRETARY_TOKEN_<来源>`——配了就只认它（WorkBuddy 那把通用令牌冒
    充不了微信那条桥）；没配沿用通用令牌（老部署零变化）。"""
    expect = _secretary_env("SECRETARY_TOKEN", source)
    if not expect or not token or not secrets.compare_digest(token, expect):
        raise HTTPException(status_code=403, detail="secretary token 无效或未配置")


def _secretary_sender_ok(source: str, sender: str) -> bool:
    """发送人白名单 `SECRETARY_ALLOWED_SENDERS[_<来源>]`（逗号分隔）。
    带了发送人 → 必须在名单里（没配名单也拒：桥说「是谁发的」但后端没法核对）；
    配了名单 → 必须带发送人（不能靠不带来绕过）；两样都没有 → 放行（老 WorkBuddy 桥：令牌即身份）。"""
    allow = {x.strip() for x in _secretary_env("SECRETARY_ALLOWED_SENDERS", source).split(",") if x.strip()}
    snd = str(sender or "").strip()
    if snd:
        return snd in allow
    return not allow


async def _secretary_operator_active(operator: str) -> bool:
    """SECRETARY_OPERATOR 指向的账号已停用 → False（离职老板的身份不能再被桥借用）。查不到人/库抖动 → True。"""
    try:
        async with db_client.get_connection() as conn:
            st = await conn.fetchval(
                "SELECT status FROM app_users WHERE feishu_open_id=$1 OR account=$1 "
                "ORDER BY (COALESCE(status,'active')='active') DESC LIMIT 1", operator)
        return str(st or "active") != "disabled"
    except Exception:  # noqa: BLE001
        return True


def _secretary_chat_id(source: str, sender: str) -> str:
    """会话号按来源（再按发送人）分开：原来所有桥、所有人共用 `workbuddy-secretary` 一条记忆与审批会话。
    前缀保持 `workbuddy` 开头（出图推送等按前缀认桥会话的地方照旧）。"""
    import hashlib as _hl
    cid = f"workbuddy-secretary:{source}"
    snd = str(sender or "").strip()
    if snd:
        cid += ":" + _hl.sha256(f"{source}|{snd}".encode()).hexdigest()[:12]
    return cid


async def _secretary_dedup_claim(key: str) -> dict[str, Any] | None:
    """占位：本次可以执行 → None；同一条正在办 → {"state":"running"}；刚办完 → {"state":"done","reply":…}。"""
    import json as _json
    import time as _time
    try:
        r = await webauth._get_redis()
        if await r.set(key, _json.dumps({"state": "running"}), nx=True, ex=_SECRETARY_RUNNING_TTL):
            return None
        raw = await r.get(key)
        cur = _json.loads(raw) if raw else {}
        return cur if isinstance(cur, dict) and cur.get("state") else {"state": "running"}
    except Exception:  # noqa: BLE001 - Redis 不可用 → 进程内兜底（单 main 进程足够）
        now = _time.monotonic()
        for k in [k for k, (exp, _v) in _SECRETARY_LOCAL_DEDUP.items() if exp <= now]:
            _SECRETARY_LOCAL_DEDUP.pop(k, None)
        hit = _SECRETARY_LOCAL_DEDUP.get(key)
        if hit is not None:
            return hit[1]
        _SECRETARY_LOCAL_DEDUP[key] = (now + _SECRETARY_RUNNING_TTL, {"state": "running"})
        return None


async def _secretary_dedup_finish(key: str, reply: str | None) -> None:
    """办完：记下结果（短时内同一句话直接回它）；没办成（reply=None）→ 撤掉占位，允许重试。"""
    import json as _json
    import time as _time
    try:
        r = await webauth._get_redis()
        if reply is None:
            await r.delete(key)
        else:
            await r.set(key, _json.dumps({"state": "done", "reply": reply}, ensure_ascii=False), ex=_SECRETARY_DONE_TTL)
        _SECRETARY_LOCAL_DEDUP.pop(key, None)
        return
    except Exception:  # noqa: BLE001
        pass
    if reply is None:
        _SECRETARY_LOCAL_DEDUP.pop(key, None)
    else:
        _SECRETARY_LOCAL_DEDUP[key] = (_time.monotonic() + _SECRETARY_DONE_TTL, {"state": "done", "reply": reply})


@router.post("/api/secretary/ask")
async def secretary_ask(
    body: SecretaryAskBody, x_secretary_token: str = Header(default=""),
) -> dict[str, Any]:
    """WorkBuddy / 微信等秘书接入把指令转给团队（默认 Esther·可指定 agent）。价格红线/RBAC 经 /ask 正交照旧。

    ①没配 SECRETARY_OPERATOR（老板身份）→ 拒绝，绝不按「系统」身份执行（系统身份=权限全放、底价不裁）；
    ②会话按来源/发送人分开；③桥带了发送人 → 核对白名单；④同一条消息执行中/刚执行完不重复执行（MCP 超时重试）。"""
    source = _secretary_source(body.source)
    _require_secretary_token(x_secretary_token, source)
    message = str(body.message).strip()
    # Argus 紧急锁定：锁定期间整条秘书接入暂停——默认代办身份就是老板（SECRETARY_BOSS_OPEN_ID），原来「代办是老板就放行」等
    # 于锁定挡不住；现在不论代办是谁一律 423（与其它锁定接口同一个状态码），话术按这句话的语言出中 / 英 / 马（与飞书 / 企微
    # 员工入口同一份锁定话术）。解锁后照常。
    from poc_pharma.shared import lockdown as _ld
    if await _ld.home_locked():
        raise HTTPException(status_code=423, detail=_ld.locked_staff_reply_for(message))
    if not message:
        return {"reply": "（空消息）"}
    sender = str(body.sender or "").strip()[:128]
    if not _secretary_sender_ok(source, sender):
        raise HTTPException(status_code=403, detail="发送人不在秘书对接的白名单里（SECRETARY_ALLOWED_SENDERS），已拒绝")
    operator = _secretary_env("SECRETARY_OPERATOR", source)   # 老板 open_id(看经营数据·价格红线仍 0 价)
    if not operator:
        # 没单配代办身份 → 用装机时配好的老板飞书身份（秘书主动汇报同一个人·rbac/caller_identity 都认成老板）。
        # 仍是「老板本人」身份，不会退回原来那种无身份的系统调用；两样都没配才拒绝。
        operator = os.getenv("SECRETARY_BOSS_OPEN_ID", "").strip()
    if not operator:
        raise HTTPException(status_code=503,
                            detail="秘书对接还没配置代办身份（SECRETARY_OPERATOR 或 SECRETARY_BOSS_OPEN_ID），已拒绝执行")
    if not await _secretary_operator_active(operator):
        raise HTTPException(status_code=403, detail="秘书对接配置的代办账号已停用，已拒绝执行")
    # 注入防护（防线4·秘书接入外部入口）：WorkBuddy 可能转来外部聊天的注入 → 判恶意先中和再转团队。
    # 价格红线/RBAC 经 /ask 正交照旧；扫描/告警恒开、拦截受 FF 控。
    try:
        from poc_pharma.shared import injection_guard
        from poc_pharma.shared.feature_flags import ff
        _v = await injection_guard.inspect(message, source="secretary_bridge")
        if _v.blocked() and ff("INJECTION_GUARD") and injection_guard.enforce_for("secretary_bridge"):
            message = injection_guard.neutralize(message)
    except Exception:  # noqa: BLE001 防护绝不反噬转发主链路
        pass
    # 默认走小秘 Agent(它自己再分诊转达团队)；WorkBuddy 也可显式指定 agent 直达某成员
    agent = str(body.agent or "secretary").strip()
    url = _SECRETARY_AGENT_URLS.get(agent, _SECRETARY_AGENT_URLS["secretary"])
    import hashlib as _hl
    dkey = "qk:secbridge:dedup:" + _hl.sha256(
        f"{source}\x1f{sender}\x1f{agent}\x1f{message}".encode()).hexdigest()[:40]
    seen = await _secretary_dedup_claim(dkey)
    if seen is not None:
        if seen.get("state") == "done":
            return {"reply": str(seen.get("reply") or "（团队没有返回内容）"), "deduped": True}
        return {"reply": "这条正在办，稍等一会儿；办完后再发同一句话就能拿到结果（不会重复执行）。", "pending": True}
    reply: str | None = None
    try:
        import httpx

        from poc_pharma.shared import internal_auth
        async with httpx.AsyncClient(timeout=300, headers=await internal_auth.headers()) as c:   # 超时层级统一递增；T-09 内部令牌
            r = await c.post(url, json={"message": message, "operator": operator,
                                        "chat_id": _secretary_chat_id(source, sender)})
            if r.status_code == 200:
                reply = str((r.json() or {}).get("reply", "") or "")
    except Exception as exc:  # noqa: BLE001 - 转发失败给友好兜底，绝不抛
        print(f"[secretary-ask] 转发失败: {type(exc).__name__}")
        await _secretary_dedup_finish(dkey, None)   # 没办成 → 撤占位，允许重试
        return {"reply": "（团队暂时没接住，请稍后再试~）"}
    await _secretary_dedup_finish(dkey, reply)
    return {"reply": reply or "（团队没有返回内容）"}


@router.get("/api/secretary/updates")
async def secretary_updates(x_secretary_token: str = Header(default=""),
                            x_secretary_source: str = Header(default="")) -> dict[str, Any]:
    """WorkBuddy 秘书拉取飞书团队主动推来的消息（取走即清）。

    多租户（中央）只取中央自家企业那一桶（托管企业的进展不经中央 WorkBuddy 流出）。令牌按来源认（与 /api/secretary/ask
    同一套）：桥带 `X-Secretary-Source`，配了 `SECRETARY_TOKEN_<来源>`就只认那一把；不带来源 = workbuddy（老桥零变化）。

    队列只有一条、取走即清——原来哪座桥来拉都取同一个队列，微信那座桥一拉，WorkBuddy 就再也看不到（反过来也一样）。现在
    只有 env `SECRETARY_UPDATES_SOURCES`（逗号分隔·不配 = 只有 workbuddy）里的来源能取；其余来源令牌照验，拉到空列表。"""
    source = _secretary_source(x_secretary_source)
    _require_secretary_token(x_secretary_token, source)
    allowed = {s.strip().lower() for s in (os.getenv("SECRETARY_UPDATES_SOURCES") or "workbuddy").split(",")
               if s.strip()}
    if source not in allowed:
        return {"updates": []}
    # Argus 紧急锁定：锁定期间对外推送暂停——不取队列（解锁后桥再来拉，一条不丢）
    from poc_pharma.shared import lockdown as _ld
    if await _ld.home_locked():
        return {"updates": [], "paused": True}
    from poc_pharma.shared import secretary_outbox
    return {"updates": await secretary_outbox.drain_workbuddy()}


def _notify_viewer(user: dict[str, Any]) -> dict[str, Any]:
    """通知可见范围按这个人判（角色 + 本人 user_id·都来自服务端会话，前端不可伪造）。"""
    return {"role": str(user.get("role") or ""), "user_id": user.get("user_id")}


@router.get("/api/dashboard/notifications")
async def dashboard_notifications(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """Dashboard 桌面通知：取走「AI 主动事件」队列（出图完成/紧急阻塞/审批待办），前端轮询 → 弹系统通知。老板/经理取本企业公
    共通知（老板另取老板专属）；每个人都取点名给自己的（通知按人投递）。价格红线正交（队列只搬已过滤安全文本，无价格）。"""
    from poc_pharma.shared import secretary_outbox
    return {"updates": await secretary_outbox.drain_dashboard(eid=user.get("enterprise_id"),
                                                              viewer=_notify_viewer(user))}


@router.get("/api/dashboard/notify-center")
async def dashboard_notify_center(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """消息通知中心：历史可回溯 + 未读数。历史与桌面 toast 同源同咽喉（notify_secretary 落账），drain 取走的只是队列、历史长
    存。可见范围：点名给某人的只给那个人；老板专属的只给老板；其余老板与经理看；员工看点名给自己的。新账号开户时已读水
    位钉在「当前最新」（webauth 建号处·不一上来就满屏未读）。价格红线正交（历史只存已过滤安全文本）。"""
    from poc_pharma.shared import secretary_outbox
    items = await secretary_outbox.center_history(limit=100, eid=user.get("enterprise_id"),
                                                  viewer=_notify_viewer(user))
    mark = await secretary_outbox.center_read_mark(user.get("user_id"))
    one = await secretary_outbox.center_read_ids(user.get("user_id"))
    for it in items:   # 每条带 unread（水位之后且没单条读过）——前端「未读」页签与小圆点
        nid = int(it.get("id") or 0)
        it["unread"] = bool(nid > mark and nid not in one)
    unread = sum(1 for it in items if it["unread"])
    return {"items": items, "unread": unread}


@router.post("/api/dashboard/notify-center/read")
async def dashboard_notify_center_read(
    body: NotifyCenterReadBody | None = None, user: dict[str, Any] = Depends(current_user),
) -> dict[str, Any]:
    """通知中心标记已读：不带 id=全部已读（水位推到最新）；带 id=只读这一条（点开一条）。水位按人记（员工也有点名给自己的通知
    ·也能标已读）。"""
    from poc_pharma.shared import secretary_outbox
    try:
        nid = int((body.id if body else None) or 0)
    except (TypeError, ValueError):
        nid = 0
    if nid > 0:   # 回显 id：旧后端没有这一行（整体标已读）→ 前端见不到 id 就知道该停用「只读这一条」
        return {"ok": await secretary_outbox.center_mark_one(user.get("user_id"), nid), "id": nid}
    return {"ok": await secretary_outbox.center_mark_read(user.get("user_id"))}


@router.post("/api/dashboard/notify-center/delete")
async def dashboard_notify_center_delete(
    body: NotifyCenterDeleteBody, user: dict[str, Any] = Depends(current_user),
) -> dict[str, Any]:
    """删一条通知。按历史账 id 删；只能删自己看得见的那条（员工只能删点名给自己的·经理删不到老板专属与别人的）。"""
    from poc_pharma.shared import secretary_outbox
    return {"ok": await secretary_outbox.center_delete(int(body.id or 0), eid=user.get("enterprise_id"),
                                                       viewer=_notify_viewer(user))}


@router.post("/api/dashboard/notify-center/clear")
async def dashboard_notify_center_clear(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """清空通知历史（回溯列表清干净·队列与已读水位不动）。按人清：只清这个人看得见的。"""
    from poc_pharma.shared import secretary_outbox
    return {"ok": await secretary_outbox.center_clear(eid=user.get("enterprise_id"),
                                                      viewer=_notify_viewer(user))}


async def _auto_mem_eid(user: dict[str, Any]) -> Any:
    """自动记忆的企业归属：与捕获侧同一解析器（单租户恒 None=同一家；多租户按操作者归位）。

    多租户下 operator 反查不出（如 boss 没绑飞书）时**回落会话里的 enterprise_id**——
    否则 eid=None 会落进共享 NULL 桶，读到/改到别人未归属的沉淀（与 tenant_and 的
    fail-closed 口径不一致）。单租户 current_eid 恒 None 是设计（就一家），不受影响。
    """
    from poc_pharma.shared import tenant
    eid = await tenant.current_eid(operator=str(user.get("feishu_open_id") or "") or None)
    if eid is None and await tenant.is_multi_tenant():
        try:
            return int(user.get("enterprise_id")) if user.get("enterprise_id") is not None else None
        except (TypeError, ValueError):
            return None
    return eid


async def _auto_mem_scope(user: dict[str, Any]) -> tuple[Any, list[str], bool]:
    """设置页「自动记忆」能看/能改的范围（记忆分人）→ (企业, 本人个人条目键, 能否碰公司级)。

    老板/经理：公司级 + 自己的个人条目；其他角色：只有自己的个人条目。**别人的个人条目谁都看不到**
    （原来经理能看到老板对 Esther 说的私事被记成的「企业记忆」）。"""
    from poc_pharma.shared import auto_memory
    can_company = user.get("role") in ("boss", "manager")
    keys = await auto_memory.owner_keys_for_user(user)
    return await _auto_mem_eid(user), keys, can_company


@router.get("/api/dashboard/auto-memory")
async def dashboard_auto_memory(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """自动记忆目录（FF_AUTO_MEMORY）。老板/经理：公司级 + 自己的个人条目；其他人：只看自己的个人条目。"""
    from poc_pharma.shared import auto_memory
    eid, keys, can_company = await _auto_mem_scope(user)
    if not can_company and not keys:
        return {"items": []}
    items = await auto_memory.list_memories(eid, owner_keys=keys, include_company=can_company)
    try:   # 和公司规矩冲突、已不再带上的那几条加标记（总闸 / 开关关 → 原样）
        from poc_pharma.shared import memory_guard
        if memory_guard.master_on():
            if can_company:   # 老板定的公司规矩一条不落（列表按最近提起排、只取前 100 条——老规矩可能排不进来）
                have = {int(i["id"]) for i in items if i.get("id") is not None}
                all_rules = await auto_memory.rule_rows_all(eid, fresh=True)
                items = items + [{**r, "scope": "company", "stale": False, "created": "", "last_seen": "", "source_agent": "boss"}
                                 for r in all_rules if int(r["id"]) not in have]
                # 规矩都生效（到上限就不让再加）；万一库里已经超出上限（上限调小 / 直接改库），放不下的那几条照实标「暂不生效」
                live = {int(r["id"]) for r in auto_memory.rules_in_effect(all_rules)}
                for it in items:
                    if it.get("kind") == "rule" and it.get("id") is not None and int(it["id"]) not in live:
                        it["over_cap"] = True
            items = await memory_guard.annotate(eid, items, kind="memory")
    except Exception:  # noqa: BLE001
        pass
    return {"items": items}


@router.post("/api/dashboard/auto-memory/update")
async def dashboard_auto_memory_update(
    body: AutoMemoryUpdateBody, user: dict[str, Any] = Depends(current_user),
) -> dict[str, Any]:
    """编辑一条自动记忆（内容照过价格红线文本闸）。只能改看得到的那些（公司级只给老板/经理；公司规矩只给老板）。"""
    from poc_pharma.shared import auto_memory
    eid, keys, can_company = await _auto_mem_scope(user)
    if not can_company and not keys:
        return {"ok": False}
    boss = user.get("role") == "boss"
    if not boss and can_company and await auto_memory.is_company_rule(int(body.id or 0), eid):
        return {"ok": False, "reason": auto_memory.RULE_BOSS_ONLY_MSG}   # （ai-1）：规矩只有老板能改
    # 老板以外的人不能靠「编辑」把一条记忆改成业务做法（捕获那头已经交给老板处理·这里同口径）
    try:
        from poc_pharma.shared import memory_guard
        if user.get("role") != "boss" and await memory_guard.edit_blocked(eid, str(body.content or "")):
            return {"ok": False, "reason": memory_guard.EDIT_BLOCKED_MSG}
    except Exception:  # noqa: BLE001 - 判不了：照原来的闸走
        pass
    if boss:   # 把一条规矩改长到超出总字数上限：不保存，告诉老板现状与上限（真正的闸在 update_memory 里）
        full = await auto_memory.rule_edit_room_error(int(body.id or 0), str(body.content or ""), eid)
        if full:
            return {"ok": False, "reason": full}
    return {"ok": await auto_memory.update_memory(
        int(body.id or 0), str(body.content or ""), eid, owner_keys=keys, allow_company=can_company,
        allow_rules=boss)}


@router.post("/api/dashboard/auto-memory/delete")
async def dashboard_auto_memory_delete(
    body: AutoMemoryDeleteBody, user: dict[str, Any] = Depends(current_user),
) -> dict[str, Any]:
    """删一条自动记忆（软删）。只能删看得到的那些（公司规矩只给老板）。"""
    from poc_pharma.shared import auto_memory
    eid, keys, can_company = await _auto_mem_scope(user)
    if not can_company and not keys:
        return {"ok": False}
    boss = user.get("role") == "boss"
    if not boss and can_company and await auto_memory.is_company_rule(int(body.id or 0), eid):
        return {"ok": False, "reason": auto_memory.RULE_BOSS_ONLY_MSG}   # （ai-1）：规矩只有老板能删
    return {"ok": await auto_memory.delete_memory(int(body.id or 0), eid, owner_keys=keys,
                                                  allow_company=can_company, allow_rules=boss)}


@router.post("/api/dashboard/auto-memory/touch")
async def dashboard_auto_memory_touch(
    body: AutoMemoryDeleteBody, user: dict[str, Any] = Depends(current_user),
) -> dict[str, Any]:
    """点「仍有效」（新鲜度）：刷新时间戳，过期条目回到常驻注入名单。只能动看得到的那些。"""
    from poc_pharma.shared import auto_memory
    eid, keys, can_company = await _auto_mem_scope(user)
    if not can_company and not keys:
        return {"ok": False}
    return {"ok": await auto_memory.touch_memory(int(body.id or 0), eid, owner_keys=keys,
                                                 allow_company=can_company,
                                                 allow_rules=user.get("role") == "boss")}


@router.get("/api/dashboard/trends")
async def dashboard_trends(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """海外热门话题（X trends·每天真拉 1 次其余走缓存）。纯外部公开数据，登录即可看；
    未配 X_BEARER_TOKEN → enabled=False（前端不露窗口）。价格红线正交。"""
    from poc_pharma.shared import x_trends
    return await x_trends.get_trends()


@router.post("/api/i18n/translate")
async def i18n_translate(body: I18nTranslateBody, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """数据值实时翻译（界面切英文时，前端批量送后端数据值的中文→英文；缓存优先）。
    价格红线正交：只译展示文本、绝不碰价格/逻辑；fail-open：失败回退原文。登录可用（断供时 UI 已被拦、不会调）。"""
    texts = body.texts
    to = str(body.to or "en")
    if not isinstance(texts, list) or not texts:
        return {"translations": {}}
    await _rate_limit(f"i18nrate:{user.get('enterprise_id')}:{user.get('user_id')}",
                      int(os.getenv("TRANSLATE_RATE_PER_MIN", "30")),
                      "翻译请求太频繁，请稍后再试")   # 每批最多 80 条新串进 LLM，无闸=刷成本
    await _points_gate(user)   # 积分用尽 → 402（前端回退原文）
    _set_billing_ctx(user)     # 进程内直跑翻译模型 → 记到本企业（原来托管下落「未归属」不扣）
    from poc_pharma.shared import auto_translate
    return {"translations": await auto_translate.translate_batch([str(x) for x in texts[:80]], to)}


@router.post("/api/dashboard/rpa/judge")
async def rpa_judge(body: RpaJudgeBody, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """飞书自动配置引擎的判断桥：引擎按原文找不到按钮时把页面可见按钮文字送来选一个；或判页面是否到预期；或报错归类。只判不动
    作，点击仍在桌面端引擎里。送来的只有按钮文字/页面可见文字（飞书控制台界面文案·非客户业务数据）。拿不准一律
    ok=false。"""
    if user.get("role") not in ("boss", "manager"):
        return {"ok": False}
    _set_billing_ctx(user)
    await _rate_limit(f"rpaj:{user.get('enterprise_id')}:{user.get('user_id')}",
                      int(os.getenv("RPA_JUDGE_PER_MIN", "120")), "判断请求太频繁，请稍后再试")
    from poc_pharma.shared import judge_slots as _js
    try:
        kind = str(body.kind or "")
        if kind == "pick":
            i = await _js.rpa_pick(str(body.intent or ""), list(body.candidates or []))
            return {"ok": i is not None, "index": i}
        if kind == "state":
            r = await _js.rpa_state_ok(str(body.expect or ""), str(body.page_text or ""))
            return {"ok": r is not None, "reached": r}
        if kind == "error":
            k = await _js.rpa_error_kind(str(body.page_text or ""))
            return {"ok": k is not None, "kind": k or ""}
        return {"ok": False}
    except Exception:  # noqa: BLE001 判断层非承重
        return {"ok": False}


async def _rate_limit(key: str, per_min: int, msg: str) -> None:
    """每分钟滑窗限流（ask 与翻译端点原来无闸=可脚本化刷积分/刷中央成本）。

    Redis 不可用时 fail-open 放行——限流是防刷不是价格红线，不能因为 Redis 抖动拦正常客户。"""
    try:
        from poc_pharma.shared.webauth import _get_redis
        r = await _get_redis()
        n = await r.incr(key)
        if n == 1:
            await r.expire(key, 60)
        if n > per_min:
            raise HTTPException(status_code=429, detail=msg)
    except HTTPException:
        raise
    except Exception:  # noqa: BLE001
        pass


@router.post("/api/dashboard/ask")
async def dashboard_ask(
    body: DashboardAskBody, user: dict[str, Any] = Depends(current_user),
    x_ask_retry: str | None = Header(default=None),
) -> dict[str, Any]:
    """Dashboard 对话：用登录会话鉴权，转给 Nova Nova 分诊真实回答（价格红线/RBAC 经 /ask 正交照旧）。

    **企业/用户隔离铁律**：对话身份 chat_id 由服务端从登录会话派生为 `dash:{企业}:{用户}`，
    前端只带登录令牌、绝不传 chat_id——无法伪造别人的对话身份。多轮记忆(chat_memory)与历史
    底账(conversation_store)都按这个可信身份隔离，A 企业永远聊不到/看不到 B 企业。
    """
    eid = user.get("enterprise_id")
    uid = user.get("user_id")
    # 挡掉 legacy-token / 无企业归属的会话：否则派生成 dash:None:None 共享桶 → 串企业（核查泄漏点）
    if eid is None or uid is None:
        raise HTTPException(status_code=403, detail="该账号未归属企业，暂无法使用对话（请用企业账号登录）")
    await _rate_limit(f"askrate:{eid}:{uid}", int(os.getenv("ASK_RATE_PER_MIN", "20")),
                      "您的消息发得太快啦，休息几秒再发～")   # 与 ask-multi 同键共享闸
    message = str(body.message).strip()
    blocks, derived, _hnotes = _clean_upload_payload(body.model_dump(), eid)
    if not message and not blocks and not derived:
        return {"reply": "（空消息）"}
    if not message:
        message = _upload_only_message(body.lang)   # E2：只传文件没写字 → 按界面语言（中文 / 认不出 = 原句）
    # eid:uid 由服务端派生（保证企业/用户隔离·前端伪造不了）；conv 仅同一用户内分段，
    # 前端可传（最多伪造自己的会话分段=无害），sanitize 防注入 chat_id。
    import re
    conv = re.sub(r"[^A-Za-z0-9]", "", str(body.conv or ""))[:32] or "main"
    chat_id = f"dash:{eid}:{uid}:{conv}"
    try:   # 这条路回不了确认卡（只有 ask-multi 的 done 帧带卡）→ 登记「本轮显示不了卡」，同事改说人话
        from poc_pharma.sys_actions_api import note_client_cards
        await note_client_cards(chat_id, False)
    except Exception:  # noqa: BLE001
        pass
    try:   # 计算沙箱：登记「这一轮真有人在问」（AI 写程序算数只认活人发起的对话中枢会话·无人值守一律拒）
        from poc_pharma.compute_api import note_live_turn
        await note_live_turn(chat_id, lang=str(body.lang or ""))
    except Exception:  # noqa: BLE001
        pass
    # b：ask-multi 失败后的整单重发（X-Ask-Retry 头）——若原单已在服务端开工（ask:seen 标记在），绝不重跑副作用，请老板到历
    # 史会话确认。普通发送不受影响。
    if x_ask_retry:
        try:
            import hashlib as _hl
            _r0 = await webauth._get_redis()
            if await _r0.get("ask:seen:" + _hl.sha1(f"{chat_id}|{message}".encode()).hexdigest()[:24]):
                return {"reply": "（刚才那条已经在办了——请稍等片刻，或到「历史会话」里确认结果，"
                                 "别急着重发~）", "attachments": []}
        except Exception:  # noqa: BLE001 - 查不到标记就按普通请求办
            pass
    operator = str(user.get("open_id", "") or "")       # 对话归属 + 边界/模型判定
    # 没绑飞书的员工 operator 为空 → 光凭它 RBAC 会当「系统调用」放全权。补传登录用户 ID 作独立身份线（只传身份不传角色，角
    # 色由 Agent 侧查 app_users 权威表）。
    web_uid = str(user.get("user_id", "") or "")
    _eff_agent = body.agent or ((blocks or derived) and _compute_route_target(message)) or None   # 要算的带附件直接交 Atlas
    url = _agent_url(_eff_agent)
    # 对话连续性：自动重读当时没读出来的文件 / 没新附件时带上最近的图片（不在范围=None=原路）
    hub = await _hub_begin(user, chat_id, blocks, derived)
    user_derived = list(derived)
    if hub:
        blocks = blocks + list(hub["carry"])
        derived = derived + list(hub["reread"])
    fwd_msg, content = _compose_multimodal(message, blocks, derived, notes=_hnotes)
    try:
        import httpx

        from poc_pharma.shared import internal_auth
        from poc_pharma.shared.observability import slo_hop_headers
        # 入口已记一次 SLO：转给同事这一跳带 hop 头，同事那边不再记（observability.metrics_path_label）
        async with httpx.AsyncClient(timeout=1000, headers=await internal_auth.headers() | slo_hop_headers()) as c:   # 与 worker deadline 严格递增(下180<上300)；T-09 内部令牌·300→1000 容得下计算沙箱推后的作答上限（整轮最长 15 分钟）
            r = await c.post(url, json={"message": fwd_msg, "operator": operator,
                                        "web_uid": web_uid,
                                        "chat_id": chat_id, "content": content,
                                        **_plan_kw(url, bool(body.plan_only))})
            if r.status_code != 200:
                # 非 200 原来整个吞成"（没有返回内容）"——积分不足(402)/权限(403)这类下游已写好客户话术的原因要如实转达；其余状态给友好
                # 兜底+暗线告警。
                _detail = ""
                try:
                    _detail = str((r.json() or {}).get("detail", "") or "")
                except Exception:  # noqa: BLE001
                    _detail = ""
                if r.status_code in (402, 403) and _detail:
                    return {"reply": _detail, "attachments": []}
                await _silent_alert("对话下游非200", f"HTTP {r.status_code} @ {url}", eid)
                return {"reply": "（AI 同事正忙，请稍等片刻再发一次~）", "attachments": []}
            data = r.json() or {}
            reply = data.get("reply", "")
            attachments = data.get("attachments") or []   # 出图=飞书：把生成的图/PDF 带给前端渲染
    except Exception as exc:  # noqa: BLE001 - 转发失败给友好兜底，绝不抛
        # 客户只见友好话术（不露异常类型名）；真实异常走暗线告警 （客户无感，你先知道）
        await _silent_alert("对话转发失败", f"{type(exc).__name__} @ {url}", eid)
        return {"reply": "（AI 同事正忙，请稍等片刻再发一次~）", "attachments": []}
    reply = _hub_strip(str(reply or ""), hub)
    _hub_end(hub, user, message=message, derived=user_derived, notes=_hnotes, reply=reply,
             speakers=_AGENT_ALIAS.get(str(_eff_agent or "").strip().lower(), "orchestrator"), ok=bool(reply.strip()))
    attachments = await _keep_outputs(user, conv, attachments, bool(body.keep_files))   # 生成的文件随对话保留
    out = {"reply": reply or "（没有返回内容）", "attachments": attachments}
    # 「先出方案」回执——前端只在收到 plan_only=true 时才挂「按方案执行」；旧后端（没有这个字段）= 前端知道这轮是按普通模式
    # 直接办的，不再把同一件事挂出来执行第二遍。
    if body.plan_only and _plan_kw(url, True):
        out["plan_only"] = True
    return out


async def _silent_alert(title: str, detail: str, eid: Any = None) -> None:
    """静默告警：真实故障推 手机，客户端永远只见友好话术。绝不抛。"""
    try:
        from poc_pharma.shared import alert_notify
        await alert_notify.alert(title, detail, key=title, enterprise_id=eid)
    except Exception:  # noqa: BLE001
        pass


async def _keep_outputs(user: dict[str, Any], conv: str, atts: Any, keep: bool) -> Any:
    """生成的文件随对话保留（Atlas 算出的 xlsx / 红点图当场能看能下，重新点进对话就没了）。转给浏览器之前，把同事带回的每个文
    件（base64）加密存一份进 shared/upload_vault（origin=output·默认 90 天），每个附件加上引用 ref={id, name, mime,
    size}——**base64 照旧保留**（当场照旧内联显示），前端保存对话时只剥 base64、留引用，重开对话再按引用取回（GET
    /api/dashboard/output-files/{id}·只本人）。只在界面声明会把引用存进对话时才存（keep=True·两个对话中枢）；存不下（
    没钥匙 / 磁盘不够 / 过大 / 关了）→ 附件原样（与原来一样）。价格红线正交：只搬运同事已生成的文件，不碰内容。永不抛。"""
    if not keep or not isinstance(atts, list) or not atts:
        return atts
    try:
        import base64 as _b64

        from poc_pharma.shared import upload_vault
        out: list[Any] = []
        for a in atts:
            if isinstance(a, dict) and a.get("b64") and not a.get("too_large") and not a.get("ref"):
                try:
                    raw = _b64.b64decode(str(a["b64"]), validate=True)
                except (ValueError, TypeError):
                    raw = b""
                ref = await upload_vault.store_output(
                    user, str(a.get("name") or "文件"), str(a.get("mime") or ""), raw, conv) if raw else None
                if ref:
                    a = {**a, "ref": ref}
            out.append(a)
        return out
    except Exception as exc:  # noqa: BLE001 - 存不下绝不影响这次回复
        print(f"[output_vault] 生成的文件保存失败(本轮只当场显示): {type(exc).__name__}")
        return atts


# ── Dashboard 多任务分发（一条消息多件事→各 AI 同事并行执行→动态显示→汇总一条回复）──
# 花名(前端)/角色名(服务)双认：修「单聊 Aria 实际全落 Nova」的路由错配。
_AGENT_ALIAS = {
    "nova": "orchestrator", "team": "orchestrator", "orchestrator": "orchestrator",
    "aria": "sales", "sales": "sales", "iris": "client", "client": "client",
    "atlas": "cockpit", "cockpit": "cockpit", "anan": "concierge", "concierge": "concierge",
    "mi": "secretary", "secretary": "secretary",
}
# 服务名 → 前端头像 key / 中文花名（plan 帧给前端渲染执行动态用）
_AGENT_FRONT = {"orchestrator": ("nova", "Nova"), "sales": ("aria", "Aria"), "client": ("iris", "Iris"),
                "cockpit": ("atlas", "Atlas"), "concierge": ("anan", "Ann"), "secretary": ("mi", "Esther")}
# 调研职责归 Atlas。审计 L ：花名册改为一处定义（shared/team_roster）——原来这里把「简历筛选」写给 Aria，工具却只在 Nova
# 手里；短视频/剪辑/价目表/改价/公司文件只读也没补；Esther 写了「日程待办」却没日程工具。每条能力背后的工具真在对应同事
# 工具面里=锁 test_team_roster。
_ROSTER = _team_roster.dispatch_roster()


def _compute_route_target(message: str) -> str | None:
    """带着附件、话里明说要「算」（按房间分 / 统计 / 画图 / 标位置 / 出表）→ 直接交 Atlas（他有写程序算）。原来先到 Nova、
    Nova 想一遍再转 Atlas、算完 Nova 再汇总一遍——多一层、多一分多钟，实测整轮超时。只看用户原话。"""
    try:
        from poc_pharma.shared.route_guard import _compute_hit
        return "cockpit" if _compute_hit(str(message or "")) else None
    except Exception:  # noqa: BLE001
        return None


def _agent_url(name: Any) -> str:
    svc = _AGENT_ALIAS.get(str(name or "").strip().lower(), "orchestrator")
    return _SECRETARY_AGENT_URLS.get(svc, _SECRETARY_AGENT_URLS["orchestrator"])


_MAX_DERIVED = 12          # 单次纳入的派生文字条数（超出的如实告知，不再静默丢·普查#12）
# 普查#8：worker 侧 /ask 有 42MiB 请求体闸（service_base add_body_limit）——main 这端不设预算的话，
# 超线的附件是「白缓冲白解析白序列化两遍，然后必然被下游 413 打回」。预算=42MiB 减 message/derived
# 与 JSON 包装的余量；超预算的块整体截尾+两头都放一句诚实提示（LLM 看得到→会转告老板）。
_FORWARD_BLOCK_BUDGET = int(os.getenv("DASH_FORWARD_BLOCK_BYTES", str(38 * 1024 * 1024)))


def _block_bytes(b: dict) -> int:
    """一个内容块进 JSON 后的近似字节量（base64 data 占绝对大头，其余记 512 结构费）。"""
    src = b.get("source") if isinstance(b.get("source"), dict) else {}
    return len(str(src.get("data") or "")) + len(str(b.get("text") or "")) + 512


def _clean_upload_payload(body: dict[str, Any], eid: Any = None) -> tuple[list[dict], list[str], list[str]]:
    """前端上传件载荷消毒：只认 image/document/text 三类块，总块数/条数设上限。
    第三个返回值 notes=被上限截掉的部分（普查#12：截了必须说，绝不静默）。"""
    raw_blocks = body.get("content") if isinstance(body.get("content"), list) else []
    blocks = [b for b in raw_blocks[:100]
              if isinstance(b, dict) and b.get("type") in ("image", "document", "text")]
    all_derived = [x for x in (body.get("derived") or []) if x]
    derived = [str(x)[:200_000] for x in all_derived[:_MAX_DERIVED]]
    notes: list[str] = []
    if len(all_derived) > _MAX_DERIVED:
        notes.append(f"（诚实提示：本次只纳入了前 {_MAX_DERIVED} 份附件的文字内容，"
                     f"其余 {len(all_derived) - _MAX_DERIVED} 份**没有**进入本次分析——"
                     f"回答时请先明确告知用户这一点，建议分批发送。）")
    if len(raw_blocks) > 100:
        notes.append("（诚实提示：附件内容块超过单次上限，超出部分未纳入本次分析——"
                     "回答时请先明确告知用户，建议分批发送。）")
    try:   # 照片模糊 / 太暗 / 反光 / 拍歪 → 提醒交给同事、由他转告用户要不要重拍（只提醒不拦）
        from poc_pharma.shared import photo_quality
        if photo_quality.enabled(eid):     # 修复R2：按本企业开关（原来传 None = 全局开关·托管企业关了不生效）
            notes += photo_quality.notes_for_blocks(blocks)
    except Exception:  # noqa: BLE001
        pass
    return blocks, derived, notes


def _compose_multimodal(message: str, blocks: list[dict], derived: list[str],
                        notes: list[str] | None = None) -> tuple[str, list[dict] | None]:
    """与飞书路径同构：content=原生块+用户文字块（LLM 看的）；message=用户文字+派生文字（风控/记忆看的）。
    截断/超预算一律配诚实提示（普查#8/#12）：宁可少读，不可装读过。"""
    honest = list(notes or [])
    # 原生块按 worker 侧体闸预算截尾：超预算的整块丢弃并说明——原来是一个字节都不管，
    # 一份扫描件刚好过、两份必炸，炸完只回「（没有返回内容）」。
    kept: list[dict] = []
    used = 0
    for b in blocks:
        used += _block_bytes(b)
        if used > _FORWARD_BLOCK_BUDGET:
            dropped = len(blocks) - len(kept)
            honest.append(f"（诚实提示：附件总量超过单次转发上限，后 {dropped} 个附件内容块"
                          f"**没有**进入本次分析——回答时请先明确告知用户，建议压缩或分批发送。）")
            break
        kept.append(b)
    fwd_msg = message
    tail = derived + honest
    if tail:
        fwd_msg = message + "\n\n" + "\n\n".join(tail)
        if len(fwd_msg) > 240_000:
            cut_note = ("\n\n（诚实提示：附件文字总量超上限已截断，没读到的部分不在本次分析里——"
                        "回答时请告知用户，建议分批发送。）")
            fwd_msg = fwd_msg[:240_000] + cut_note
    content = None
    if kept:
        content = kept + [{"type": "text", "text": message}]
        if honest:   # LLM 走 content 时 fwd_msg 只进风控/记忆——提示必须也进 content 才真到 LLM 眼前
            content.append({"type": "text", "text": "\n".join(honest)})
    return fwd_msg, content


_UPLOAD_MAX_BYTES = int(os.getenv("DASH_UPLOAD_MAX_MB", "100")) * 1024 * 1024
_UPLOAD_MAX_FILES = 10
_EXPERIENCE_MAX_FILES = 10   # 经验录入单次上限（超出逐份如实回·普查#9）
_REDLINE_MAX_FILES = 5       # 红线材料单次上限（超出逐份如实回·普查#3·价格红线喂料不许静默漏）


async def _ingest_one(fname: str, raw: bytes, ctype: str) -> dict[str, Any]:
    """对话附件读一份：识别成多模态块+派生文字，再过注入防护。上传与「重新读取」原件共用这一条（不另起一套）。"""
    from poc_pharma.shared import dashboard_ingest
    item = await dashboard_ingest.ingest_upload(fname or "file", raw, ctype or "")
    return await _guard_item(item, fname)


async def _guard_item(item: dict[str, Any], fname: str) -> dict[str, Any]:
    """注入防护（大视频按路径读出的附件也走这同一道·chat_upload_api）。永不抛。"""
    # 注入防护（防线4·上传文档面·单一咽喉）：投毒文件抽出的正文判恶意→中和再喂 Agent。价格红线正交。
    try:
        from poc_pharma.shared import injection_guard
        from poc_pharma.shared.feature_flags import ff
        _d = item.get("derived") or ""
        if _d:
            _v = await injection_guard.inspect(_d, source=f"upload:{fname or 'file'}")
            if _v.blocked() and ff("INJECTION_GUARD") and injection_guard.enforce_for("upload"):
                item["derived"] = injection_guard.neutralize(_d)
    except Exception:  # noqa: BLE001 防护绝不反噬上传主链路
        pass
    return item


@router.post("/api/dashboard/upload")
async def dashboard_upload(
    files: list[UploadFile] = File(...), user: dict[str, Any] = Depends(current_user),
    conv: str = Form(""),
) -> dict[str, Any]:
    """对话附件上传：任意图片/视频/语音/文件（批量）→ 识别成多模态块+派生文字，前端随消息带走。价格红线正交：只做「进」；输出
    侧 filter_rx_price 在各 Agent 照过。读完后原件加密留存 7 天（shared/upload_vault·只有上传者本人能看·没配钥匙就不存
    =与原来一样）；存了的那份带 vault={id, days}，前端据此提示「原件已加密保存 7 天，只有你能看到」。conv=当前会话号（
    可空·只做登记）。"""
    from poc_pharma.shared import hub_transcript, upload_vault
    conv_s = conv if isinstance(conv, str) else ""   # 直接调用（单测）时 conv 是 Form 默认对象
    out: list[dict[str, Any]] = []
    total_blocks = 0
    # 超出一次上限的**如实告知**，绝不静默丢（铁律：一份都不许消失）
    for _drop in list(files or [])[_UPLOAD_MAX_FILES:]:
        out.append({"name": getattr(_drop, "filename", "") or "file", "kind": "file",
                    "blocks": [], "derived": "",
                    "note": f"一次最多 {_UPLOAD_MAX_FILES} 个，这个没处理——请分批再发"})
    _batch_left = _batch_cap()
    for f in (files or [])[:_UPLOAD_MAX_FILES]:
        # （第10轮·普查漏网的第 6 个入口，也是最常用的那个）：这里原来是`raw = await f.read()`（一口气把整份要走），而 100MB 的
        # 上限检查在**读完之后**——为了拒绝一个 1GB 的附件，先把 1GB 吞进内存。它只要求登录（任何在职员工）、又在大请求体白名单
        # 里。实测（900m 无 swap）：1GB 附件 → uvicorn 被杀、连响应都没有，而 main 是消息接入 + 对外客服 + 调度器同一个进程，一
        # 起断。改成**有界读**：最多读到上限+1 字节，超了当场如实告知，绝不进内存。
        raw = await f.read(_UPLOAD_MAX_BYTES + 1)
        if not raw:
            continue
        if len(raw) > _UPLOAD_MAX_BYTES:
            out.append({"name": f.filename or "file", "kind": "file", "blocks": [], "derived": "",
                        "note": f"「{f.filename}」超过 {_UPLOAD_MAX_BYTES // (1024 * 1024)}MB 上限，请压缩后再发"})
            continue
        # 批量端点还要管总量：单份 100MB × 一次多个照样能把内存顶穿
        _batch_left -= len(raw)
        if _batch_left < 0:
            out.append({"name": f.filename or "file", "kind": "file", "blocks": [], "derived": "",
                        "note": f"这一批总量超过 {_batch_cap() // (1024 * 1024)}MB，"
                                f"这个没处理——请分几次发"})
            continue
        # 先查毒再识别（统一读取层 scan_first）——拦下的不识别、不留存，如实告诉上传的人
        _scan = await _universal_scan(f.filename or "file", raw, "chat", user)
        if _scan.get("blocked"):
            out.append({"name": f.filename or "file", "kind": "file", "blocks": [], "derived": "",
                        "note": _scan.get("message") or "", "scan": _scan})
            del raw
            continue
        item = await _ingest_one(f.filename or "file", raw, f.content_type or "")
        item["scan"] = _scan
        # 原件加密留存（读不出内容的也留：以后读取能力上线了还能重读）。永不抛，失败=只读一遍不保存。
        kept = await upload_vault.store(user, f.filename or "file", f.content_type or "", raw, conv_s)
        if kept:
            item["vault"] = {"id": kept["id"], "days": kept["days"]}
        del raw
        # 对话连续性：记一笔（读出的文字指纹 → 原件编号 / 类型 / 读没读出来）——之后那条消息带着它来时据此把文件挂到那一轮（下一
        # 轮自动重读 / 图片自动带上都靠它）。永不抛。
        await hub_transcript.note_upload(user.get("enterprise_id"), user.get("user_id"), item,
                                         kept["id"] if kept else None)
        # 总块数护栏（AskRequest ≤120）：超了的文件退化成只报文件名，诚实提示
        if total_blocks + len(item["blocks"]) > 100:
            item["blocks"] = []
            item["note"] = (item.get("note") or "") + "（本批附件较多，该文件未随消息内联，请分批发送）"
        total_blocks += len(item["blocks"])
        out.append(item)
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision("dashboard_upload", operator=str(user.get("open_id", "") or ""), n=len(out))
    except Exception:  # noqa: BLE001
        pass
    return {"files": out}


@router.get("/api/dashboard/upload-vault")
async def upload_vault_list(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """本人最近 7 天在对话里上传的原件（文件名·大小·剩几天）。只按会话本人过滤——老板也看不到别人的。"""
    from poc_pharma.shared import upload_vault
    try:
        return await upload_vault.list_mine(user)
    except Exception as exc:  # noqa: BLE001
        print(f"[upload_vault] 列表读取失败: {type(exc).__name__}")
        raise HTTPException(status_code=503, detail="暂时读不到列表，请稍后再试") from None


@router.post("/api/dashboard/upload-vault/{vault_id}/reread")
async def upload_vault_reread(vault_id: str, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """把留存的原件按**当前**读取能力重读一遍 → 与上传返回的单个文件同一形状（前端当作附件随新一条消息发进当前对话）。"""
    from poc_pharma.shared import upload_vault
    _sz = await upload_vault.size_of(user, vault_id)
    if _sz is not None and _sz > upload_vault.read_max():   # 对话里分片发的大视频 → 按块解到暂存盘、按路径读
        from poc_pharma import chat_upload_api
        return await chat_upload_api.reread_big(user, vault_id)
    try:
        name, mime, raw = await upload_vault.read(user, vault_id)
    except upload_vault.VaultError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message) from None
    item = await _ingest_one(name, raw, mime)
    del raw
    if len(item.get("blocks") or []) > 100:   # 与上传同一条总块数护栏
        item["blocks"] = []
        item["note"] = (item.get("note") or "") + "（本批附件较多，该文件未随消息内联，请分批发送）"
    item["vault"] = {"id": vault_id, "days": upload_vault.RETENTION_DAYS}
    try:   # 对话连续性：重读结果作为新附件发进对话 → 同样记一笔（挂到那一轮·读出来了就不再自动重读）
        from poc_pharma.shared import hub_transcript
        await hub_transcript.note_upload(user.get("enterprise_id"), user.get("user_id"), item, vault_id)
    except Exception:  # noqa: BLE001
        pass
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision("upload_vault_reread", operator=str(user.get("open_id", "") or ""))
    except Exception:  # noqa: BLE001
        pass
    return item


@router.delete("/api/dashboard/upload-vault/{vault_id}")
async def upload_vault_delete(vault_id: str, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """本人提前删除一份留存的原件（磁盘文件删掉 + 登记标删除时间）。不在 / 不是本人的 → 404（不区分两者）。"""
    from poc_pharma.shared import upload_vault
    if not await upload_vault.delete(user, vault_id):
        raise HTTPException(status_code=404, detail=upload_vault.MSG["not_found"])
    return {"ok": True}


# 生成的文件随对话保留：重开对话按引用取回（图片直接显示·文档下载）
_OUT_INLINE_MIMES = frozenset({"image/png", "image/jpeg", "image/webp", "image/gif"})
_OUT_SAFE_MIMES = _OUT_INLINE_MIMES | frozenset({
    "application/pdf", "text/plain", "text/csv", "application/zip", "application/json",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "application/msword", "application/vnd.ms-excel", "application/vnd.ms-powerpoint",
    "audio/mpeg", "audio/wav", "audio/ogg", "video/mp4",
})


def _out_disposition(name: str, inline: bool) -> str:
    """Content-Disposition：ASCII 兜底名 + RFC 5987 的 UTF-8 原名（中文文件名下载不乱码）；引号 / 换行 / 路径分隔一律去掉。"""
    from urllib.parse import quote
    clean = _re_mod.sub(r'[\x00-\x1f\x7f"\\/]', "", str(name or "")).strip() or "file"
    ascii_name = _re_mod.sub(r"[^A-Za-z0-9._ -]", "_", clean)[:120] or "file"
    return f'{"inline" if inline else "attachment"}; filename="{ascii_name}"; filename*=UTF-8\'\'{quote(clean[:200], safe="")}'


@router.get("/api/dashboard/output-files/{file_id}")
async def output_file_get(file_id: str, user: dict[str, Any] = Depends(current_user)) -> Any:
    """对话里同事生成的文件（shared/upload_vault·origin=output）：只会话本人能取（企业也要对上·老板也看不到别人的）。
    返回原文件字节 + Content-Type + 下载文件名（中文名按 RFC 5987）；常见图片 inline（可直接显示），其余一律当附件下载、
    不认识的类型按二进制给（服务器上不按文件内容渲染）。别人的 / 不存在 → 404；本人的但过期 / 已删 → 410 + 人话。"""
    from fastapi.responses import Response

    from poc_pharma.shared import upload_vault
    try:
        name, mime, raw = await upload_vault.read_output(user, file_id)
    except upload_vault.VaultError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message) from None
    m = str(mime or "").split(";")[0].strip().lower()
    ctype = m if m in _OUT_SAFE_MIMES else "application/octet-stream"
    if ctype.startswith("text/"):
        ctype += "; charset=utf-8"
    return Response(content=raw, media_type=ctype, headers={
        "Content-Disposition": _out_disposition(name, m in _OUT_INLINE_MIMES),
        "Cache-Control": "private, no-store",
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "default-src 'none'; sandbox",
    })


_multi_client_box: dict[str, Any] = {}


def _multi_client() -> Any:
    """拆分/汇总用的快模型客户端（单例复用连接，不再每条消息新建不关）。"""
    c = _multi_client_box.get("c")
    if c is None:
        from poc_pharma.shared.llm_client import AsyncAnthropic
        c = AsyncAnthropic(api_key=os.getenv("ANTHROPIC_API_KEY", ""))
        _multi_client_box["c"] = c
    return c


_MULTI_MODEL = os.getenv("MULTI_SPLIT_MODEL") or _bt.LITE  # 拆/汇总走快模型(秒回)

# ── 会话粘性（修「答'优品'被当成新查询」）：上一轮由某位同事答复（且可能在等用户答复，
# 比如让选序号/品名），粘性期内的下一条消息优先判定为「对上一轮的回答」，原话直达同一位同事+同一 chat_id——这正是反问回
# 放(pop_pending)机制期望的续轮形态。粘性只影响路由，不影响价格红线/权限（worker 层照过）。fail-open：Redis 挂了=无粘性
# =回到普通分拣。对话连续性：默认 10 分钟 → 7 天（对话中枢一个对话就是一份完整记录，隔天接着聊也找回上一位同事）；
# FF_CONVO_CONTINUITY 关 = 回到原来的 10 分钟；DASH_STICK_TTL 设了以它为准。──
_STICK_TTL = int(os.getenv("DASH_STICK_TTL", "604800"))
_stick_redis: Any = None


def _stick_ttl() -> int:
    if os.getenv("DASH_STICK_TTL"):
        return _STICK_TTL
    try:
        from poc_pharma.shared import hub_transcript as _ht
        return _STICK_TTL if _ht.enabled() else 600
    except Exception:  # noqa: BLE001
        return 600


async def _stick_r() -> Any:
    global _stick_redis
    if _stick_redis is None:
        import redis.asyncio as aioredis
        _stick_redis = aioredis.from_url(
            os.getenv("REDIS_URL", "redis://poc_pharma_redis:6379/0"),
            decode_responses=True, socket_connect_timeout=2, socket_timeout=2)
    return _stick_redis


async def _get_stick(chat_id: str) -> str | None:
    try:
        r = await _stick_r()
        svc = await r.get(f"dashstick:{chat_id}")
        return svc if svc in _AGENT_FRONT else None
    except Exception:  # noqa: BLE001
        return None


def _awaits_answer(reply: str) -> bool:
    """这条回复是不是在等用户回答（结尾一段里有问号）——只有这种才把粘性拉长到 _stick_ttl()。否则仍是 10 分钟：粘性一在，拆任
    务就不走快路、还会把下一句往上一位同事那边带。"""
    tail = str(reply or "").strip()[-200:]
    return "？" in tail or "?" in tail


async def _set_stick(chat_id: str, svc: str | None, reply: str | None = None) -> None:
    try:
        r = await _stick_r()
        if svc:
            ttl = _stick_ttl() if (reply is None or _awaits_answer(reply)) else min(600, _stick_ttl())
            await r.set(f"dashstick:{chat_id}", svc, ex=ttl)
        else:
            await r.delete(f"dashstick:{chat_id}")
    except Exception:  # noqa: BLE001
        pass


# ── 对话连续性（shared/hub_transcript）：本轮开工前读最近的记录 / 收尾后台写一行 ──
_HUB_TASKS: set[Any] = set()
_HUB_DELS_SEEN: dict[str, str] = {}     # 每人上次处理过的删除墓碑指纹（进程内·重启后第一次推送再删一遍=幂等）
_HUB_REREAD_TIMEOUT = float(os.getenv("CONVO_HUB_REREAD_TIMEOUT", "45"))


def _hub_on(chat_id: str) -> bool:
    try:
        from poc_pharma.shared import hub_transcript as _ht
        return _ht.in_scope("orchestrator", chat_id)
    except Exception:  # noqa: BLE001
        return False


def _hub_strip(text: str, hub: Any) -> str:
    """对话中枢会话：回复开头模型模仿出来的「〔Atlas〕」标签展示前与写记录前剥掉。"""
    if not hub:
        return text
    try:
        from poc_pharma.shared import hub_transcript as _ht
        return _ht.strip_label(text)
    except Exception:  # noqa: BLE001
        return text


async def _hub_summarize(system: str, text: str, *, eid: int | None = None) -> str:
    """前情摘要：与拆任务同一个快模型客户端、同口径入账（dispatch）。跟着服务方后台指派的模型走（eid=本会话企业·没指派＝原快
    模型·model_registry.follow_assigned_for）。"""
    from poc_pharma.shared.model_compat import light_kwargs
    from poc_pharma.shared.model_registry import follow_assigned_for
    _m = await follow_assigned_for(eid, _MULTI_MODEL)
    # 指派成新一代旗舰时显式 effort low + 单次 120 秒（后台压缩·不卡对话）；别的型号逐字节不变
    msg = await _multi_client().messages.create(
        model=_m, max_tokens=2000, system=system,
        messages=[{"role": "user", "content": text}], **light_kwargs(_m, timeout=120.0))
    from poc_pharma.shared.llm_cache import log_cache_usage
    log_cache_usage(msg, "dispatch")
    return "".join(getattr(b, "text", "") for b in msg.content).strip()


async def _hub_reread(user: dict[str, Any], ctx: dict[str, Any]) -> tuple[list[str], list[dict[str, Any]]]:
    """会话里当时没读出内容、原件还在的文件 → 用当前读取能力重读（同一份每天最多一次）。读出来的并进本轮。"""
    import asyncio

    from poc_pharma.shared import hub_transcript as _ht
    from poc_pharma.shared import upload_vault
    out_d: list[str] = []
    out_f: list[dict[str, Any]] = []
    for vid, _nm in _ht.reread_candidates(ctx):
        if not await _ht.reread_slot(vid):
            continue
        try:
            name, mime, raw = await upload_vault.read(user, vid)
        except Exception:  # noqa: BLE001 - 不在了 / 解不开：这份就算了
            continue
        try:
            item = await asyncio.wait_for(_ingest_one(name, raw, mime), timeout=_HUB_REREAD_TIMEOUT)
        except Exception:  # noqa: BLE001 - 超时 / 读取出错：今天不再试
            continue
        finally:
            del raw
        if not _ht.item_ok(item) or not str(item.get("derived") or "").strip():
            continue
        out_d.append(_ht.REREAD_NOTE.format(name=name) + "\n" + str(item["derived"]))
        out_f.append({"vault_id": vid, "name": name, "kind": str(item.get("kind") or "file"),
                      "ok": True, "reread": True})
        try:
            from poc_pharma.shared.observability import log_decision
            log_decision("hub_auto_reread", operator=str(user.get("open_id", "") or ""))
        except Exception:  # noqa: BLE001
            pass
    return out_d, out_f


async def _hub_carry(user: dict[str, Any], ctx: dict[str, Any]) -> list[dict[str, Any]]:
    """本轮没新附件：最近几轮传过、原件还在的图片自动带上（轻路径：只转 JPEG / 转正·不跑本机精读）。"""
    import asyncio

    from poc_pharma.feishu.ingest import _image_block
    from poc_pharma.shared import hub_transcript as _ht
    from poc_pharma.shared import upload_vault
    out: list[dict[str, Any]] = []
    used = 0
    cap = _FORWARD_BLOCK_BUDGET - 1024 * 1024
    for vid, _nm in _ht.carry_candidates(ctx):
        try:
            name, _mime, raw = await upload_vault.read(user, vid)
            blk = await asyncio.to_thread(_image_block, raw, [], "图片", name)
        except Exception:  # noqa: BLE001 - 不在了 / 转不了：这张不带
            continue
        size = _block_bytes(blk)
        if used + size > cap:
            break
        used += size
        out += [{"type": "text", "text": f"（系统自动带上：本对话前面传过的图片「{name}」）"}, blk]
    if out:
        out.append({"type": "text", "text": "（以上图片是用户在本对话前面传过的，原件还在保存期内，系统自动带上供你参考；"
                                            "用户这一轮没有新传附件。用户问到的图片不在这里时，照实说看不到、请用户重新上传。）"})
    return out


async def _hub_begin(user: dict[str, Any], chat_id: str, blocks: list[dict], derived: list[str]) -> dict[str, Any] | None:
    """本轮开工前：读最近的记录（拆任务语境）、自动重读当时没读出来的文件、没新附件时带上最近的图片。
    不在范围 → None（逐字节走原路）；读不出来 → 照常办，只是不带这些。永不抛。"""
    from datetime import UTC, datetime

    from poc_pharma.shared import hub_transcript as _ht
    try:
        p = _ht.parse(chat_id)
        if p is None or not _ht.in_scope("orchestrator", chat_id):
            return None
        eid, uid, conv = p
        hub: dict[str, Any] = {"eid": eid, "uid": uid, "conv": conv, "t0": datetime.now(UTC), "ctx": None,
                               "split": "", "carry": [], "reread": [], "reread_files": []}
    except Exception:  # noqa: BLE001
        return None
    if derived:   # 本轮附件的原件先改登记到本会话——同事写程序算时按本会话取原件（网页可能带着旧会话号上传）
        try:
            await _ht.bind_turn_uploads(eid, uid, conv, derived)
        except Exception:  # noqa: BLE001
            pass
    try:
        ctx = await _ht.turn_context(eid, uid, conv)
    except Exception as exc:  # noqa: BLE001
        print(f"[hub_transcript] 读最近记录失败(本轮不带语境): {type(exc).__name__}")
        return hub
    hub["ctx"] = ctx
    hub["split"] = _ht.split_context(ctx)
    try:
        hub["reread"], hub["reread_files"] = await _hub_reread(user, ctx)
    except Exception:  # noqa: BLE001
        pass
    if not blocks and not derived:
        try:
            hub["carry"] = await _hub_carry(user, ctx)
        except Exception:  # noqa: BLE001
            pass
    return hub


def _hub_end(hub: dict[str, Any] | None, user: dict[str, Any], *, message: str, derived: list[str],
             notes: list[str], reply: str, speakers: str, ok: bool) -> None:
    """本轮收尾：后台写一行对话记录（+ 旧内容多了就压缩）。fire-and-forget·永不抛·不拖慢回复。失败 / 空回复不写。"""
    if not hub or not ok or not str(reply or "").strip():
        return
    try:
        import asyncio

        from poc_pharma.shared import hub_transcript as _ht
        user_text = _ht.compose_user_text(message, list(derived) + list(hub.get("reread") or []), notes)
        user_derived = list(derived)

        async def _job() -> None:
            _set_billing_ctx(user)     # 摘要那一次快模型调用记到本企业（新任务里的上下文·不外溢）
            ctx = hub.get("ctx") or {}
            files = await _ht.files_for_turn(hub["eid"], hub["uid"], hub["conv"], user_derived,
                                             since=ctx.get("last_at"), extra=hub.get("reread_files") or [])
            rid = await _ht.record_turn(eid=hub["eid"], uid=hub["uid"], conv=hub["conv"], user_text=user_text,
                                        reply=reply, speakers=speakers, files=files, started_at=hub["t0"])
            if rid:
                eid = hub["eid"]

                async def _summ(system: str, text: str) -> str:
                    return await _hub_summarize(system, text, eid=eid)
                await _ht.maybe_compact(hub["eid"], hub["uid"], hub["conv"], _summ)

        t = asyncio.create_task(_job())
        _HUB_TASKS.add(t)
        t.add_done_callback(_HUB_TASKS.discard)
    except Exception:  # noqa: BLE001
        pass


# 无歧义续轮短答（纯序号/确认/选择词）——只收白名单，绝不含可能是新指令的动词句
_CONT_RE = _re_mod.compile(
    r"^(?:\d{1,2}|第?[一二三四五六七八九十\d]{1,3}(?:个|项|条|种)?|好|好的|好啊|嗯|嗯嗯|行|可以|"
    r"确认|继续|要|要的|不要|对|对的|是|是的|没问题|开吧|发吧|去吧|同意|取消|算了)$")


async def _split_tasks(message: str, locked: str | None, stick: str | None = None,
                       context: str | None = None, eid: int | None = None) -> list[dict[str, str]]:
    """LLM 把一条消息拆成若干任务并派给对口同事。单意图快路不进 LLM；失败回退单任务。

    stick=上一轮的应答同事：有粘性时不走快路（哪怕短消息也让 LLM 带语境判定是「回答上一轮」还是「新事」）；判定为续轮
    时 task 强制用户原话（反问回放按原话匹配，绝不让 LLM 改写）。context=对话连续性给的最近 2 轮记录（各截 600 字·
    None=没开对话连续性=与原来逐字节一致）：只帮分拣员理解指代；并加一条规则——后一件要用前一件的结果、跨同事有先后的不
    拆，整条交 orchestrator（Nova 先派前一位、拿到结果再派下一位）。
    eid=本会话企业（拆任务跟着服务方后台指派的模型走·没指派 / 没传＝原快模型）。E9-3（英文客户批第二轮）：原话判得出英
    / 马（turn_lang·同一处判定）→ 提示词多一句「task 用原话的语言写」，拆完再核一次——有子任务写成了中文（那件事的回复
    / 文件会变中文）→ 不拆：只有一件就用原话、几件就整条交 orchestrator。中文 / 判不出：提示词与结果一字不变。
    """
    import json as _json
    import re as _re
    fallback = [{"agent": locked or stick or "orchestrator", "task": message}]
    # 粘性快路（提速）：明确无歧义的「续轮短答」（纯序号/确认词/选择词）不可能是新任务，免掉一次拆分 LLM 调用（每条续轮省
    # 1-2s）。含糊的短答仍走 LLM 带语境判定，不冒错派风险。
    if stick and _CONT_RE.match(message.strip()):
        return [{"agent": stick, "task": message}]
    # E7-2（中央英文实测审批单 #55）：「这单再让 N 个点 / 再打 N 折 / another N% off this order」= 针对一张报价单的让价→ 直
    # 接派出报价单的 Aria（原来分拣员派给了 Iris——她只能改长期协议价，批准后续办也办不成）。不论上一轮是谁答的；用户点名锁
    # 定了某位同事照旧听用户的；长期价格（以后都按… / from now on）与一句里还有别的事的不在这里抢（order_discount）
    if not locked:
        try:
            from poc_pharma.shared.order_discount import is_order_discount
            from poc_pharma.shared.route_guard import own_words
            if is_order_discount(own_words(message)):
                return [{"agent": "sales", "task": message}]
        except Exception:  # noqa: BLE001 - 判不了 = 原来的路
            pass
    # 提速快路（回复慢）：无粘性/无锁定 + 无多任务连接词 + 关键词明确命中单一 worker 域→ 直接派对口同事，免掉一次拆分 LLM
    # 往返（投射态每次都绕中央网关，省这一跳体感明显）。只对 sales/client/cockpit 三个确定域生效；含糊/多任务/编排/客服域仍
    # 走 LLM 拆分，不冒错派风险。放在「短消息回退 Nova」之前——短的单一域问题（如「产品报价多少」）直接派对口 worker，比
    # Nova 再路由更快。（两轮）：快路只吃**单个干净短句**——含任何句读/连接词一律交 LLM 拆分，绝不整条误派单一 worker 静默丢
    # 半件事（反例：「看下库存，还有客户回访」「查下库存。安排回访王总」→ classify_domain 只会给出一个域 → 另一半没人办）。
    # 宁可慢一次，不可丢活。
    if (not stick and not locked
            and not _re.search(r"然后|另外|再帮|顺便|同时|以及|还有|[，,、。；;！!？?\n]|第[一二三]|[①②③]", message)):
        try:
            from poc_pharma.feishu.colleague import classify_domain
            _dom = classify_domain(message)
        except Exception:  # noqa: BLE001
            _dom = None
        if _dom in ("sales", "client", "cockpit"):
            return [{"agent": _dom, "task": message}]
    if not stick and len(message) <= 16 and not _re.search(r"[，。；;、\n]|然后|另外|再帮|顺便|同时", message):
        return fallback
    sys = content_text("dispatch.split_sys").format(roster=_ROSTER)
    local = _split_local_lang(message)
    if local:   # E9-3：英 / 马原话 → 子任务保持原话语种（中文消息不加这一句·请求体与改前一字不差）
        sys += content_text("dispatch.split_lang").format(lang='英文' if local == 'en' else '马来语')
    if locked:
        sys += content_text("dispatch.split_locked").format(locked=locked)
    elif stick:
        _, stick_cn = _AGENT_FRONT.get(stick, ("", stick))
        sys += content_text("dispatch.split_stick").format(stick_cn=stick_cn, stick=stick)
    user_content = message
    if context is not None:
        if not locked:
            sys += content_text("dispatch.split_deps")
    if context:
        user_content = ("【最近的对话（只用来理解「这个」「刚才那个」之类指的是什么，不是本次要办的事）】\n"
                        f"{context}\n\n【老板这次说的话（只拆这一句）】\n{message}")
    try:
        from poc_pharma.shared.model_compat import light_kwargs
        from poc_pharma.shared.model_registry import follow_assigned_for
        _m = await follow_assigned_for(eid, _MULTI_MODEL)
        # 拆任务在对话的必经路上——指派成新一代旗舰时显式 effort low + 单次 45 秒（超时走下面原有的失败分支）
        msg = await _multi_client().messages.create(
            model=_m, max_tokens=800, system=sys,
            messages=[{"role": "user", "content": user_content}], **light_kwargs(_m, timeout=45.0))
        from poc_pharma.shared.llm_cache import log_cache_usage
        log_cache_usage(msg, "dispatch")   # 拆分调用入账（原绕过计费）
        raw = "".join(getattr(b, "text", "") for b in msg.content)
        m = _re.search(r"\[[\s\S]*\]", raw)
        data = _json.loads(m.group(0)) if m else []
        tasks = []
        for it in data[:6]:
            if not isinstance(it, dict):
                continue
            svc = _AGENT_ALIAS.get(str(it.get("agent", "")).strip().lower())
            task = str(it.get("task", "")).strip()
            if svc and task:
                tasks.append({"agent": locked or svc, "task": task})
        # 续轮强制原话：反问回放(is_answer_to/resolve_selection)按原话匹配，LLM 改写会破坏它
        if stick and len(tasks) == 1 and tasks[0]["agent"] == stick:
            tasks[0]["task"] = message
        if local and tasks:
            tasks = _split_keep_lang(message, tasks, locked)
        return tasks or fallback
    except Exception:  # noqa: BLE001 - 拆分失败=退回整条给一人，绝不丢消息
        return fallback


def _split_local_lang(message: str) -> str:
    """E9-3：这条消息里用户自己说的话判得出英 / 马 → "en" / "ms"；中文 / 判不出 → ""（与 turn_lang 同一处判定）。"""
    try:
        from poc_pharma.shared import turn_lang
        lang, sure = turn_lang._judge2(turn_lang.words_of(message))
        return lang if sure and lang in ("en", "ms") else ""
    except Exception:  # noqa: BLE001
        return ""


def _split_keep_lang(message: str, tasks: list[dict[str, str]], locked: str | None) -> list[dict[str, str]]:
    """E9-3：英 / 马原话拆出的子任务里有写成中文的（含汉字）→ 不拆：只有一件 → 同一位同事、task 换回原话；
    几件 → 整条原话交 orchestrator（锁定了某位同事就交他）——宁可少拆，不让那件事的回复 / 文件变中文。"""
    try:
        from poc_pharma.shared import turn_lang
        if not any(turn_lang._judge2(t["task"]) == ("zh", True) for t in tasks):
            return tasks
        try:
            from poc_pharma.shared.observability import log_decision
            log_decision("hub_split_kept_lang", n=len(tasks))
        except Exception:  # noqa: BLE001
            pass
        if len(tasks) == 1:
            return [{"agent": tasks[0]["agent"], "task": message}]
        return [{"agent": locked or "orchestrator", "task": message}]
    except Exception:  # noqa: BLE001
        return tasks


def _plan_kw(url: str, plan_only: bool) -> dict[str, Any]:
    """「先出方案」标记只在开着时才带（旧下游不认识这个字段）；Ann 自有请求模型且对内只有查询工具 → 不带。"""
    if not plan_only or url == _SECRETARY_AGENT_URLS.get("concierge"):
        return {}
    return {"plan_only": True}


async def _run_task(url: str, task_text: str, operator: str, chat_id: str,
                    content: list[dict] | None = None, web_uid: str = "",
                    plan_only: bool = False) -> dict[str, Any]:
    import httpx
    # Ann(concierge)的 /ask message 上限 4000：长文档转发前截断，防 422 整件事失败
    if url == _SECRETARY_AGENT_URLS.get("concierge") and len(task_text) > 3800:
        task_text = task_text[:3800] + "\n（内容较长已截断）"
    try:
        from poc_pharma.shared import internal_auth
        from poc_pharma.shared.observability import slo_hop_headers
        async with httpx.AsyncClient(timeout=1000, headers=await internal_auth.headers() | slo_hop_headers()) as c:   # T-09 内部令牌·入口已记 SLO·300→1000 容得下计算沙箱推后的作答上限（整轮最长 15 分钟）
            r = await c.post(url, json={"message": task_text, "operator": operator,
                                        "web_uid": web_uid,
                                        "chat_id": chat_id, "content": content,
                                        **_plan_kw(url, plan_only)})
            plan_degraded = False
            if r.status_code == 422 and _plan_kw(url, plan_only):
                # OTA 半程「新 main × 旧同事」——旧 Agent 不认 plan_only 字段（extra=forbid）会 422。去掉该字段重发一次按普通模式办，并
                # 在回执里标明方案模式没生效（前端不挂「按方案执行」）。
                plan_degraded = True
                r = await c.post(url, json={"message": task_text, "operator": operator,
                                            "web_uid": web_uid, "chat_id": chat_id, "content": content})
            # 普查#8：413（下游体闸拒收）原来被 `r.json()` 拿 {"detail":...} 当正文 →
            # reply 取不到 → 回「（没有返回内容）」——老板以为 AI 没读懂，其实文件根本没送到。
            if r.status_code == 413:
                return {"ok": False, "attachments": [], "reply":
                        "（这次的附件总量太大，没能送到同事那边——请压缩一下或分批发送，内容我一点都没看到，不敢瞎答~）"}
            try:
                data = r.json() or {}
            except Exception:  # noqa: BLE001
                data = {}
            reply = str(data.get("reply", "") or "")   # 402(未激活/停付)等也带人话 reply→诚实转述
            return {"ok": r.status_code == 200 and bool(reply), "reply": reply or "（没有返回内容）",
                    "attachments": data.get("attachments") or [], "plan_degraded": plan_degraded}
    except Exception as exc:  # noqa: BLE001
        await _silent_alert("多任务子任务失败", f"{type(exc).__name__} @ {url}")
        return {"ok": False, "reply": "（这件事没办成——请把原话重发一遍，我马上重办~）", "attachments": []}


async def _stream_task(url: str, task_text: str, operator: str, chat_id: str,
                       content: list[dict] | None = None, web_uid: str = "",
                       plan_only: bool = False):
    """流式跑单任务（应用端提速）：接 Agent 现成的 /ask_stream（价格红线帧过滤在 Agent 内做），yield ("snap", 安全全文快照)…
    最后 yield ("done", {ok,reply,attachments})。任何环节失败 → 回退非流式 _run_task，回复绝不丢。
    对话进度：请求带 X-QK-Progress 头，同事回的 progress 帧过出口检查（只放行固定表标签与花名册名字·表外一律丢）后
    yield ("prog", 步骤)；旧同事不发这种帧=没有进度，其它照旧。"""
    import json as _json

    import httpx
    if url == _SECRETARY_AGENT_URLS.get("concierge") and len(task_text) > 3800:
        task_text = task_text[:3800] + "\n（内容较长已截断）"
    stream_url = url + "_stream" if url.endswith("/ask") else ""
    from poc_pharma.shared import progress as _progress
    from poc_pharma.shared.error_signatures import ExpectedFallbackError
    got_snap = False
    got_work = False   # 收到过「转给同事 / 用某项能力 / 计算」开始帧=下游已开工（与收到快照同等对待·不整单重放）
    if stream_url:
        try:
            got_done = False
            from poc_pharma.shared import internal_auth
            from poc_pharma.shared.observability import slo_hop_headers
            async with httpx.AsyncClient(timeout=1000, headers=await internal_auth.headers() | slo_hop_headers()) as c:   # T-09 内部令牌·入口已记 SLO·300→1000 容得下计算沙箱推后的作答上限（整轮最长 15 分钟）
                async with c.stream("POST", stream_url,
                                    json={"message": task_text, "operator": operator,
                                          "web_uid": web_uid,
                                          "chat_id": chat_id, "content": content,
                                          **_plan_kw(url, plan_only)},
                                    headers={_progress.HEADER: "1"}) as r:
                    if r.status_code != 200:
                        raise ExpectedFallbackError(f"status {r.status_code}")   # 对方暂时不可用 → 下面回退非流式（不是代码 Bug）
                    async for line in r.aiter_lines():
                        if line.startswith(":"):
                            yield ("ka", "")   # 转发保活（Agent 慢工具期间浏览器连接不被掐）
                            continue
                        if not line.startswith("data: "):
                            continue
                        try:
                            d = _json.loads(line[6:])
                        except Exception:  # noqa: BLE001 - 半包跳过
                            continue
                        if d.get("done"):
                            reply = str(d.get("full", "") or "")
                            got_done = True
                            yield ("done", {"ok": bool(reply), "reply": reply or "（没有返回内容）",
                                            "attachments": d.get("attachments") or []})
                            return
                        if "progress" in d:   # 对话进度帧：出口检查不过 → 整条丢
                            pe = _progress.sanitize(d.get("progress"))
                            if pe is not None:
                                if pe["kind"] in ("route", "tool", "compute"):
                                    got_work = True
                                yield ("prog", pe)
                            continue
                        snap = d.get("snapshot")
                        if isinstance(snap, str) and snap:
                            got_snap = True
                            yield ("snap", snap)
            if not got_done:
                raise ExpectedFallbackError("stream ended without done frame")
        except Exception as exc:  # noqa: BLE001
            await _silent_alert("流式回退", f"{type(exc).__name__} @ {stream_url}")
    if got_snap or got_work:
        # 下游已开工（可能已写台账/出文件），整单重放会把副作用做两遍——诚实收尾不重跑
        yield ("done", {"ok": False, "attachments": [], "reply":
                        "（刚才连接中断了，这件事同事可能已经办到一半——请到「历史会话」里确认结果，"
                        "或跟他确认一句再决定要不要重发~）"})
        return
    # a：回退非流式期间原来零字节输出——前端 120s 闲置检测必掐（Agent 重启窗口/旧容器起流失败 + 慢任务>120s = 后端跑完、回复
    # 被丢，100% 表现为「断线」）。回退跑在后台任务里，本生成器每 15s 吐一次保活帧直到出结果。
    import asyncio as _aio2
    _fb = _aio2.create_task(_run_task(url, task_text, operator, chat_id, content=content,
                                      web_uid=web_uid, plan_only=plan_only))
    try:
        while True:
            done_set, _ = await _aio2.wait({_fb}, timeout=15)
            if done_set:
                yield ("done", _fb.result())
                return
            yield ("ka", "")
    except Exception:  # noqa: BLE001 - 回退自身异常 → 给友好终帧，连接不悬挂
        _fb.cancel()
        yield ("done", {"ok": False, "attachments": [],
                        "reply": "（AI 同事正忙，请稍等片刻再发一次~）"})


def _strip_meta(text: str) -> str:
    """去掉汇总稿开头的说明性套话与分隔线（「我已收到…」「以下是汇总回复：」「---」）。只动开头几行，正文不碰。"""
    import re as _re
    lines = (text or "").strip().splitlines()
    pat = _re.compile(r"^\s*(?:-{3,}|\*{3,}|_{3,}|(?:好的[，,]?\s*)?我已(?:经)?收到.{0,40}|以下(?:是|为).{0,20}(?:汇总|整合|总结).{0,10}[:：]?)\s*$")
    while lines and (not lines[0].strip() or pat.match(lines[0])):
        lines.pop(0)
    return "\n".join(lines).strip()


async def _aggregate_replies(message: str, items: list[dict[str, Any]]) -> str:
    """多任务结果 → 一条给老板的汇总（各同事输出已各自过价格红线/权限过滤，这里只整合不加料）。"""
    parts = "\n\n".join(f"【{it['name']}·{it['task']}】\n{it['reply']}" for it in items)
    # 汇总稿开头冒出「我已收到…完整分析。以下是汇总回复：---」、自称「Esther（汇总协调）」＝机器腔。改成「团队里负责回话的
    # 同事直接回老板」+ 明令禁说明性套话 + 下面 _strip_meta 确定性兜底。
    sys = content_text("dispatch.aggregate_sys")
    try:
        msg = await _multi_client().messages.create(
            model=_MULTI_MODEL, max_tokens=1500, system=sys,
            messages=[{"role": "user", "content": f"老板的原始交办：{message}\n\n各同事完成情况：\n\n{parts}"}])
        from poc_pharma.shared.llm_cache import log_cache_usage
        log_cache_usage(msg, "dispatch")   # 汇总调用入账
        text = "".join(getattr(b, "text", "") for b in msg.content).strip()
    except Exception:  # noqa: BLE001 - 汇总失败=手工拼接，绝不丢各同事结果
        text = ""
    text = _strip_meta(text)
    if not text:
        text = "都办好了，各位同事的结果：\n\n" + "\n\n".join(
            f"— {it['name']}：{it['reply']}" for it in items)
    try:
        from poc_pharma.shared import identity_guard, rx_filter
        # 价格红线纵深：输入已是各 worker 过滤后的安全文本。filter_rx_price 只认结构化标记——
        # worker 回复若带处方药合规话术=该轮已被 worker 层判定为 Rx 场景，汇总层继承该判定
        # （补上标记再过滤）：汇总模型若「加戏」编出价格，这里兜底拦截。不改价格红线逻辑本身。
        _ctx = parts
        if any(k in parts for k in ("受管制/敏感品类", "无资质渠道", "依规不可向无资质渠道",
                                     "涉及处方药", "依规不可向非医疗机构提供价格",
                                     # E6：价格红线替换句按语种出英 / 马——那两版同样算「该轮已判定为受管制场景」
                                     "regulated or sensitive category", "kategori terkawal atau sensitif")):
            _ctx += "\nis_prescription"
        text = rx_filter.filter_rx_price(text, _ctx)
        text = identity_guard.scrub(text)
    except Exception:  # noqa: BLE001
        pass
    return text


@router.post("/api/dashboard/ask-multi")
async def dashboard_ask_multi(
    body: DashboardAskMultiBody, user: dict[str, Any] = Depends(current_user),
):
    """多任务对话（SSE）：拆任务 → 各同事并行执行（逐个回报 task_done）→ 汇总一条回复。
    单任务自动退化成直答（零多余 LLM 调用）。企业/用户隔离与 /api/dashboard/ask 同一铁律。"""
    import asyncio
    import json as _json
    import re as _re

    from fastapi.responses import StreamingResponse

    eid, uid = user.get("enterprise_id"), user.get("user_id")
    if eid is None or uid is None:
        raise HTTPException(status_code=403, detail="该账号未归属企业，暂无法使用对话（请用企业账号登录）")
    # 拆任务 / 汇总 / 前情摘要是 main 进程里直接跑的模型调用——原来没钉计费上下文，托管企业这几次调用落「未归属」一分不扣；
    # 硬停后也照跑。先过积分闸、再把计费钉到本企业（SSE 生成器沿用本请求上下文）。
    await _points_gate(user)
    _set_billing_ctx(user)
    message = str(body.message).strip()
    blocks, derived, _hnotes = _clean_upload_payload(body.model_dump(), eid)
    if not message and not blocks and not derived:
        raise HTTPException(status_code=400, detail="空消息")
    if not message:
        message = _upload_only_message(body.lang)   # E2：只传文件没写字 → 按界面语言（中文 / 认不出 = 原句）
    conv = _re.sub(r"[^A-Za-z0-9]", "", str(body.conv or ""))[:32] or "main"
    chat_id = f"dash:{eid}:{uid}:{conv}"
    operator = str(user.get("open_id", "") or "")
    web_uid = str(user.get("user_id", "") or "")        # 网页身份线（RBAC 判定用）
    locked = _AGENT_ALIAS.get(str(body.agent or "").strip().lower()) if body.agent else None
    fwd_msg, content = _compose_multimodal(message, blocks, derived, notes=_hnotes)
    import time as _tm
    _turn_t0 = _tm.time()
    try:   # 对话里控制系统：本轮界面能不能显示确认卡（同事提议时据此决定弹卡还是说人话）
        from poc_pharma.sys_actions_api import note_client_cards
        await note_client_cards(chat_id, bool(body.cards))
    except Exception:  # noqa: BLE001
        pass
    try:   # 计算沙箱：登记「这一轮真有人在问」（同 /ask）
        from poc_pharma.compute_api import note_live_turn
        await note_live_turn(chat_id, lang=str(body.lang or ""))
    except Exception:  # noqa: BLE001
        pass
    # b：落「已开工」标记（120s）——SSE plan 帧在服务端已发但客户端没解析到的窄窗口里，前端会整单重发 /ask 兜底 = 报价/台账
    # 副作用做两遍。/ask 带 X-Ask-Retry 头时先查此标记。
    try:
        import hashlib as _hl
        _seen_r = await webauth._get_redis()
        await _seen_r.set("ask:seen:" + _hl.sha1(f"{chat_id}|{message}".encode()).hexdigest()[:24],
                          "1", ex=120)
    except Exception:  # noqa: BLE001 - 标记落不下只是少一层保险
        pass

    def _sse(obj: dict[str, Any]) -> str:
        return "data: " + _json.dumps(obj, ensure_ascii=False) + "\n\n"

    # 内部路径原零限流——一个失控/脚本化客户端循环打 ask-multi 可瞬时放大上百倍 LLM 调用。每用户 60s 固定窗口限
    # ASK_RATE_PER_MIN(默认20)次；Redis 挂了放行(fail-open)。
    try:
        _rl = await _stick_r()
        _rk = f"askrate:{eid}:{uid}"
        _n = await _rl.incr(_rk)
        if _n == 1:
            await _rl.expire(_rk, 60)
        if _n > int(os.getenv("ASK_RATE_PER_MIN", "20")):
            raise HTTPException(status_code=429, detail="您的消息发得太快啦，休息几秒再发～")
    except HTTPException:
        raise
    except Exception:  # noqa: BLE001
        pass

    async def _gen():
        # 对话连续性：开工前读最近的记录（拆任务语境）/ 自动重读 / 没新附件时带上最近的图片。不在范围（开关关）→ hub=None，下面
        # 逐字节走原路。重读可能要几十秒 → 期间照发保活帧。
        _fwd, _content, _derived = fwd_msg, content, derived
        hub: dict[str, Any] | None = None
        if _hub_on(chat_id):
            _hb = asyncio.create_task(_hub_begin(user, chat_id, blocks, derived))
            try:
                while not _hb.done():
                    await asyncio.wait({_hb}, timeout=10)
                    if not _hb.done():
                        yield ": keepalive\n\n"
                hub = _hb.result()
            except Exception:  # noqa: BLE001 - 读记录出错：本轮照常办
                hub = None
            finally:
                if not _hb.done():
                    _hb.cancel()
            if hub and (hub["carry"] or hub["reread"]):
                _derived = derived + list(hub["reread"])
                _fwd, _content = _compose_multimodal(message, blocks + list(hub["carry"]), _derived, notes=_hnotes)
        stick = None if locked else await _get_stick(chat_id)   # 会话粘性：上一轮谁在等答复
        # 带附件不拆任务（避免大图重复喂 N 个同事）：整条给指定同事/粘性同事/Nova
        if _content or _derived:
            tasks = [{"agent": locked or _compute_route_target(message) or stick or "orchestrator", "task": message}]
        elif hub is not None:
            tasks = await _split_tasks(message, locked, stick=stick, context=str(hub.get("split") or ""),
                                       eid=eid)
        else:
            tasks = await _split_tasks(message, locked, stick=stick, eid=eid)
        plan = []
        for i, t in enumerate(tasks):
            k, name = _AGENT_FRONT.get(t["agent"], ("nova", "Nova"))
            plan.append({"i": i, "agent": t["agent"], "k": k, "name": name, "task": t["task"]})
        yield _sse({"plan": plan})

        results: list[dict[str, Any] | None] = [None] * len(tasks)

        if len(tasks) == 1:
            # 单任务（最常见的对话场景）走流式：Agent 边生成边推安全快照帧（价格红线帧过滤+藏模型
            # 清洗都在 Agent 侧 /ask_stream 完成），前端打字机式渲染——首字数秒可见，不再干等整段。
            r: dict[str, Any] = {"ok": False, "reply": "（没有返回内容）", "attachments": []}
            async for kind, val in _stream_task(_agent_url(tasks[0]["agent"]), _fwd,
                                                operator, chat_id, content=_content,
                                                web_uid=web_uid, plan_only=bool(body.plan_only)):
                if kind == "ka":
                    yield ": keepalive\n\n"
                elif kind == "prog":   # 对话进度（已过出口检查）：带上是第几件事、哪位同事——旧前端不认识这种帧就忽略
                    yield _sse({"progress": val, "i": 0, "k": plan[0]["k"]})
                elif kind == "snap":
                    if hub:   # 回复开头模仿出来的「〔Atlas〕」：半截先不显示，完整了剥掉再显示
                        from poc_pharma.shared import hub_transcript as _ht
                        if _ht.label_pending(val):
                            continue
                        val = _hub_strip(val, hub)
                    yield _sse({"snap": val, "k": plan[0]["k"], "name": plan[0]["name"]})
                else:
                    r = val
            if hub and isinstance(r.get("reply"), str):
                r = {**r, "reply": _hub_strip(r["reply"], hub)}
            results[0] = r
            yield _sse({"task_done": {"i": 0, "ok": r["ok"]}})
        else:
            # 对话进度：多件事并行时也一步步显示——每件走同事的流式端点（只收进度帧与终帧·中间快照不用），进度按件号汇进这个队列，下
            # 面的等待循环按件号转给浏览器。Ann 没有流式端点、也不发进度 → 原路非流式。
            _prog_q: asyncio.Queue = asyncio.Queue()

            async def _one_task(i: int, t: dict[str, str]) -> dict[str, Any]:
                url = _agent_url(t["agent"])
                kw: dict[str, Any] = dict(web_uid=web_uid, plan_only=bool(body.plan_only))
                if url == _SECRETARY_AGENT_URLS.get("concierge"):
                    return await _run_task(url, t["task"], operator, chat_id, **kw)
                got: dict[str, Any] | None = None
                async for kind, val in _stream_task(url, t["task"], operator, chat_id, **kw):
                    if kind == "prog":
                        _prog_q.put_nowait((i, val))
                    elif kind == "done":
                        got = val
                return got or {"ok": False, "reply": "（这件事没跑完，请稍后重试）", "attachments": []}

            async def _idx_run(i: int, t: dict[str, str]):
                rr = await _one_task(i, t)
                if hub and isinstance(rr.get("reply"), str):
                    rr = {**rr, "reply": _hub_strip(rr["reply"], hub)}
                return i, rr

            # 客户端断开时 SSE 生成器被关闭，as_completed 背后的 task 不会级联取消→ 子任务白跑烧 token。显式持有 task，finally 逐个
            # 取消。多任务间隙可长达数分钟无字节，隧道/代理会掐空闲连接 → 15s 发一次SSE 注释行保活（浏览器 EventSource/SSE 规范忽略
            # 注释行，前端零改动）。
            _sem = asyncio.Semaphore(int(os.getenv("MULTI_TASK_CONCURRENCY", "3")))

            async def _sem_run(i: int, t: dict[str, str]):
                async with _sem:      # 并行度封顶（6 任务不再同时打满所有 worker）
                    return await _idx_run(i, t)

            def _prog_frames() -> list[str]:   # 队列里已有的进度帧全部取出（件号 → 那件事的同事头像 key）
                out: list[str] = []
                while not _prog_q.empty():
                    pi, pv = _prog_q.get_nowait()
                    out.append(_sse({"progress": pv, "i": pi, "k": plan[pi]["k"]}))
                return out

            pend_tasks = [asyncio.create_task(_sem_run(i, t)) for i, t in enumerate(tasks)]
            _getter: asyncio.Future | None = None
            try:
                remaining = set(pend_tasks)
                while remaining:
                    # 等「有一件办完」或「来了进度帧」，15 秒都没有 → 保活。取进度的小任务没取到就取消（东西留在队列里不会丢）
                    _getter = asyncio.ensure_future(_prog_q.get())
                    done_set, _ = await asyncio.wait(
                        remaining | {_getter}, timeout=15, return_when=asyncio.FIRST_COMPLETED)
                    if _getter.done() and not _getter.cancelled():
                        _pi, _pv = _getter.result()
                        yield _sse({"progress": _pv, "i": _pi, "k": plan[_pi]["k"]})
                        for _fr in _prog_frames():
                            yield _fr
                    else:
                        _getter.cancel()
                    _getter = None
                    finished = {f for f in done_set if f in remaining}
                    remaining -= finished
                    if not done_set:
                        yield ": keepalive\n\n"
                        continue
                    for fut in finished:
                        try:
                            i, rr = fut.result()
                        except Exception:  # noqa: BLE001 - 单任务崩不拖垮整轮
                            continue
                        for _fr in _prog_frames():   # 这件事最后几步先发，再发它的完成帧
                            yield _fr
                        results[i] = rr
                        yield _sse({"task_done": {"i": i, "ok": rr["ok"]}})
                for _fr in _prog_frames():
                    yield _fr
            finally:
                if _getter is not None and not _getter.done():
                    _getter.cancel()
                for tk in pend_tasks:
                    if not tk.done():
                        tk.cancel()
            for i in range(len(tasks)):
                if results[i] is None:
                    results[i] = {"ok": False, "reply": "（这件事没跑完，请稍后重试）", "attachments": []}

        atts: list[dict] = []
        for r in results:
            atts.extend((r or {}).get("attachments") or [])
        atts = await _keep_outputs(user, conv, atts[:12], bool(body.keep_files))   # 生成的文件随对话保留（多任务汇总的也算）
        if len(tasks) == 1:
            reply = (results[0] or {}).get("reply", "（没有返回内容）")
            # 单任务：done 帧带上实际应答的同事（前端把消息归属到本人头像，而不是「AI 团队」）；
            # 并记会话粘性——下一条短回复（选序号/品名/确认）粘性期内原话直达同一位同事。
            done_frame = {"done": True, "reply": reply, "attachments": atts[:12],
                          "k": plan[0]["k"], "name": plan[0]["name"]}
            if not locked:
                await _set_stick(chat_id, tasks[0]["agent"], str(reply or ""))
            # 方案回执（见 /ask 同款）；任一子任务因旧同事退化成普通模式 → 不发回执
            if body.plan_only and not any((r0 or {}).get("plan_degraded") for r0 in results):
                done_frame["plan_only"] = True
        else:
            items = [{"name": plan[i]["name"], "task": plan[i]["task"],
                      "reply": (results[i] or {}).get("reply", "（没接住）")} for i in range(len(tasks))]
            reply = await _aggregate_replies(message, items)
            done_frame = {"done": True, "reply": reply, "attachments": atts[:12]}
            if not locked:
                await _set_stick(chat_id, None)   # 多任务=归属模糊，清粘性防误粘
            if body.plan_only and not any((r0 or {}).get("plan_degraded") for r0 in results):
                done_frame["plan_only"] = True
        # 对话里控制系统：本轮同事提出的确认卡 / 打开按钮 / 界面语言切换，随 done 帧交给前端
        try:
            from poc_pharma.sys_actions_api import pop_turn_cards
            _acts = await pop_turn_cards(chat_id, since=_turn_t0)
            if _acts:
                done_frame["actions"] = _acts
        except Exception:  # noqa: BLE001 - 卡片取不到不影响回复
            pass
        if hub:   # 对话连续性：用户实际看到的这条（多任务=汇总后那条）后台记进对话记录；全失败不记
            _ok_idx = [i for i in range(len(tasks)) if (results[i] or {}).get("ok")]
            _hub_end(hub, user, message=message, derived=derived, notes=_hnotes, reply=str(reply or ""),
                     speakers=",".join(dict.fromkeys(tasks[i]["agent"] for i in _ok_idx)), ok=bool(_ok_idx))
        yield _sse(done_frame)

    return StreamingResponse(_gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# ── 厂商代注册──
# 流程不变，只是最前面多了「厂商代建」这一步：代建老板账号+密码 → 客户直接登录 →
# 输 CDK 激活 → 照常自动开工。建好即置 active（厂商亲手建的=已开通，客户拿号就能登）。


async def _redeem_via_central(code: str) -> dict[str, Any]:
    """私有部署兑激活码：转给授权服务（凭本机实例令牌）。网络失败 → 诚实报错不假成功。"""
    if edition.is_community():
        return {"error": edition.MSG_NOT_IN_COMMUNITY}
    url = (os.getenv("SOUL_REMOTE_URL") or os.getenv("ANTHROPIC_BASE_URL") or "").strip().rstrip("/")
    tok = (os.getenv("SOUL_TOKEN") or os.getenv("ANTHROPIC_API_KEY") or "").strip()
    if not url or not tok:
        return {"error": "本机未配置服务地址，请联系服务商"}
    try:
        import httpx
        async with httpx.AsyncClient(timeout=15) as c:
            from poc_pharma.shared.central_headers import instance_headers
            r = await c.post(f"{url}/points/redeem", json={"code": code},
                             headers=instance_headers(tok))
            data = r.json() if r.content else {}
            if r.status_code == 200:
                return data or {"ok": True}
            return {"error": str((data or {}).get("error") or "激活码无效或已使用")}
    except Exception:  # noqa: BLE001 - 网络问题不假装成功
        return {"error": "服务商暂时不可达，请稍后再试"}


@router.post("/api/dashboard/redeem-cdk", dependencies=[Depends(edition.require_commercial)])
async def redeem_cdk(
    body: CdkRedeemBody, user: dict[str, Any] = Depends(_boss_only_stepup),
) -> dict[str, Any]:
    """老板输入积分码（CDK）：面额积分到账，待开通企业顺带激活（不再延长任何时长）。

    只给老板（原来任何登录员工验过身都能兑——激活码是公司的钱）。"""
    eid = user.get("enterprise_id")
    if eid is None:
        raise HTTPException(status_code=400, detail="当前账号未绑定企业")
    from poc_pharma.shared import points
    if points.is_projection_client():
        # 私有部署（部署审计）：激活码在服务商账本，本地库查不到——转给授权服务兑，到账/延期都落真账本（「我的积分」余额本就显示
        # 远端真实值）。
        r = await _redeem_via_central(body.code)
    else:
        r = await points.redeem_cdk(body.code, int(eid))
    if "error" in r:
        raise HTTPException(status_code=400, detail=r["error"])
    # 客户付费/买积分（激活 CDK）→ 通知厂商 + 审计留痕（走厂商渠道·绝不发企业自己飞书）
    acc = str(user.get("account", ""))
    pts = r.get("points_granted") or r.get("points_added") or r.get("points") or ""
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision("cdk_redeemed", operator=acc, enterprise_id=eid, points=pts)
    except Exception:  # noqa: BLE001
        pass
    try:
        from poc_pharma.shared import ops_notify
        await ops_notify.notify_vendor(
            f"【CDK激活/充值】企业#{eid}（{acc}）兑换成功，到账积分 {pts}。")
    except Exception:  # noqa: BLE001
        pass
    # 激活成功 → 秘书 Agent 主持开箱引导（真检索本地知识库，定 ready / needs_upload）。
    try:
        from poc_pharma.shared import onboarding
        await onboarding.start(int(eid))
    except Exception:  # noqa: BLE001 - 引导失败绝不影响兑码成功
        pass
    return r


@router.get("/api/dashboard/onboarding")
async def onboarding_state(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """开箱引导状态（供 Dashboard 对话框轮询）：秘书小秘主持·{state,kb_count,speaker,message}。
    state：none(未激活/无引导) / indexing / ready / needs_upload。"""
    from poc_pharma.shared import onboarding
    return await onboarding.state(user.get("enterprise_id"))


@router.post("/api/dashboard/onboarding/uploaded-done")
async def onboarding_uploaded_done(user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    """客户点「我已全部上传完成」→ 秘书真复核知识库：有→ready，仍空→still_empty（请确认上传）。"""
    from poc_pharma.shared import onboarding
    return await onboarding.confirm_uploaded(user.get("enterprise_id"))


@router.post("/api/dashboard/onboarding/skip-feishu")
async def onboarding_skip_feishu(user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    """客户点「暂不用飞书·直接开工」→ 跳过飞书接入，直接进检索归档（不用飞书的客户不被卡住）。
    以后随时可在「设置 → 接入飞书」补接。"""
    from poc_pharma.shared import onboarding
    return await onboarding.skip_feishu(user.get("enterprise_id"))


@router.post("/api/dashboard/client-error")
async def client_error_report(
    body: ClientErrorBody, user: dict[str, Any] = Depends(current_user),
) -> dict[str, Any]:
    """前端静默上报：客户端遇到失败（对话报错/生图失败/加载异常）时 fire-and-forget 上报，后台**暗线告警 **——「客户感知不到问
    题，你已经知道」。节流防刷屏；绝不回错给前端。"""
    where = str(body.where or "")[:60]
    detail = str(body.detail or "")[:300]
    try:
        # 节流键原来含用户可控 where——换串即绕节流可刷爆厂商告警渠道。改按企业节流+ 每企业每日 20 条硬顶（fail-open：Redis 不可
        # 达不拦上报）。
        eid0 = user.get("enterprise_id")
        try:
            from poc_pharma.shared.webauth import _get_redis
            _r0 = await _get_redis()
            _n0 = await _r0.incr(f"cerr:day:{eid0}")
            if _n0 == 1:
                await _r0.expire(f"cerr:day:{eid0}", 86400)
            if _n0 > 20:
                return {"ok": True}
        except Exception:  # noqa: BLE001
            pass
        from poc_pharma.shared import alert_notify
        # where / detail 都是前端传来的（用户可控）——不进标题（标题会进运维值守的工具结果），包成「客户原文：「…」」放详情、折
        # 换行去网址。
        await alert_notify.alert(
            "客户端异常", f"位置 {alert_notify.customer_quote(where or '未知位置', 60)}·{alert_notify.customer_quote(detail, 300)}",
            key=f"client:{eid0}", enterprise_id=eid0)
    except Exception:  # noqa: BLE001 - 上报失败也不打扰客户
        pass
    return {"ok": True}


# ── 前端/桌面崩溃签名上报────────────────────────────────
# 无需登录（崩溃常发生在登录前），三道闸：体积上限 4KB（content-length + 实际字节）/ 每来源 IP 10 分钟 30 次 /
# 字段白名单（错误类名 + 「fe|desktop/资源文件名:函数:行号」最多 8 帧 + 版本）——**任何 message、用户文本、
# URL 参数都没有字段可放**，不合规的帧直接丢。签名 id 由服务端重算，再走第 2 层同一套计数与上报。
_CRASH_MAX_BYTES = 4096


@router.post("/api/crash-report", include_in_schema=False)
async def client_crash(request: Request) -> dict[str, Any]:
    import json as _json

    from poc_pharma.shared import error_signatures as es
    cl = request.headers.get("content-length") or ""
    if cl.isdigit() and int(cl) > _CRASH_MAX_BYTES:
        raise HTTPException(status_code=413, detail="too large")
    raw = await request.body()
    if len(raw) > _CRASH_MAX_BYTES:
        raise HTTPException(status_code=413, detail="too large")
    ip = request.headers.get("cf-connecting-ip") or (request.client.host if request.client else "") or "?"
    await _rate_limit_window(f"crash:{ip}", 30, 600, "too many")
    try:
        body = _json.loads(raw.decode("utf-8") or "{}")
    except Exception:  # noqa: BLE001
        raise HTTPException(status_code=400, detail="bad json") from None
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="bad json")
    w = str(body.get("w") or "fe")
    if w not in ("fe", "desktop"):
        w = "fe"
    sig = {"t": str(body.get("t") or "")[:80], "f": [str(x)[:200] for x in (body.get("f") or [])[:8]],
           "v": str(body.get("v") or "")[:32], "w": w, "c": ""}
    sid = await es.record_sig(sig)
    return {"ok": bool(sid)}


async def _rate_limit_window(key: str, limit: int, window: int, msg: str) -> None:
    """固定窗口限流（window 秒内最多 limit 次）。Redis 不可用 → 放行（防刷不是价格红线）。"""
    try:
        from poc_pharma.shared.webauth import _get_redis
        r = await _get_redis()
        n = await r.incr(key)
        if n == 1:
            await r.expire(key, window)
        if n > limit:
            raise HTTPException(status_code=429, detail=msg)
    except HTTPException:
        raise
    except Exception:  # noqa: BLE001
        pass


# ── 一键诊断包：老板下载 / 勾选同意后发给服务商 ─────────────────
class DiagUploadBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    consent: bool = False


@router.get("/api/dashboard/diag-bundle")
async def diag_bundle_download(user: dict[str, Any] = Depends(_boss_only)) -> Response:
    """生成去敏诊断包（zip）给老板下载。只含运行状况，不含业务数据/对话/个人信息/价格/密钥。

    中央多租户：包里是中央整台机器的运行状况（全体企业共用）——不给托管企业（由服务商排障）。"""
    await _deny_on_multi_tenant("诊断包", user)
    from poc_pharma.shared import diag_bundle
    from poc_pharma.shared.webauth import _get_redis
    await _rate_limit(f"diag:{user.get('enterprise_id')}", 6, "生成太频繁了，请稍等一分钟")
    data = await diag_bundle.build(await _get_redis())
    import time as _t
    fname = f"lucia-diag-{_t.strftime('%Y%m%d-%H%M')}.zip"
    return Response(content=data, media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="{fname}"'})


@router.post("/api/dashboard/diag-bundle/upload")
async def diag_bundle_upload(body: DiagUploadBody, user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    """老板勾选同意后才发给服务商（consent 必须为 true）。中央多租户不提供（同下载）。"""
    await _deny_on_multi_tenant("诊断包", user)
    if not body.consent:
        raise HTTPException(status_code=400, detail="请先勾选同意，再发送给服务商")
    from poc_pharma.shared import diag_bundle
    from poc_pharma.shared.webauth import _get_redis
    await _rate_limit(f"diagup:{user.get('enterprise_id')}", 2, "刚发过一份，请稍后再发")
    out = await diag_bundle.upload(await diag_bundle.build(await _get_redis()))
    if not out.get("ok"):
        raise HTTPException(status_code=502, detail=str(out.get("error") or "发送失败，请稍后再试"))
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision("diag_upload", operator=str(user.get("open_id", "") or ""))
    except Exception:  # noqa: BLE001
        pass
    return {"ok": True}


# ── 用量异常刹车·老板面板─────────────────────────────────
@router.get("/api/dashboard/usage-brake")
async def usage_brake_status(user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    from poc_pharma.shared import usage_brake_client
    return await usage_brake_client.status()


@router.post("/api/dashboard/usage-brake/release")
async def usage_brake_release(user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    """老板一键解除用量保护（经实例令牌转中央·留痕·厂商同时收到通知）。"""
    from poc_pharma.shared import usage_brake_client
    out = await usage_brake_client.release()
    if not out.get("ok"):
        raise HTTPException(status_code=502, detail=str(out.get("error") or "解除失败，请稍后再试"))
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision("usage_brake_release", operator=str(user.get("open_id", "") or ""))
    except Exception:  # noqa: BLE001
        pass
    return out


# ── 开箱自动化：Esther 引导注册飞书 → 配置助手建应用 → 凭证回传热生效 ──

@router.post("/api/dashboard/onboarding/feishu-registered")
async def onboarding_feishu_registered(user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    """客户点「飞书注册完成」→ 进入配置助手阶段（Esther 给下一步指引）。"""
    from poc_pharma.shared import onboarding
    return await onboarding.confirm_feishu_registered(user.get("enterprise_id"))


@router.get("/api/dashboard/feishu/setup")
async def feishu_setup_info(user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    """配置助手/手动指引需要的全部规格：6 个应用的名称/描述/权限 JSON/回调地址 + 已配置状态。
    只老板可见（凭证是企业最高权限资产）。

    中央多租户：这里的应用 ID/群号/连通状态全是中央自家飞书的——托管企业一律拒。"""
    await _deny_on_multi_tenant("飞书接入", user)
    from poc_pharma.shared import feishu_provision
    # 单一真相：面板凭证库 + env 双通道合并（早期 .env 配的 6 应用也算已接入——此前只查面板库 → 助手喊"未接入"而系统健康喊"
    # 正常"，两处打架）。
    configured = await feishu_provision.all_configured()
    from poc_pharma.feishu import team_chat as _tc
    from poc_pharma.shared import feishu_domain
    _fs = await feishu_provision.unified_status()
    # 卡片级三态（飞书后台删了应用还显示"已接入"=骗人）——per-role 真探活：live=true 连通 / false 凭证在但飞书拒绝(应用被删/
    # 停用/Secret 重置→卡片黄标提示重配) / null 未配置。
    _role_st = _fs.get("role_status") or {}
    apps = []
    for s in feishu_provision.app_specs():
        c = configured.get(s["role"]) or {}
        _live = (None if not c else (_role_st.get(s["role"], "") == "" if s["role"] in _role_st else True))
        apps.append({**{k: s[k] for k in ("role", "name", "desc", "scopes", "permission_json",
                                          "webhook_url", "events")},
                     "configured": bool(c), "app_id": c.get("app_id", ""),
                     # Argus（安全值守）是可选的第 7 个应用——不算进「全部接好」；它要 Encrypt Key 才能在飞书里确认锁定
                     "optional": bool(s.get("optional")), "needs_encrypt_key": bool(s.get("needs_encrypt_key")),
                     "live": _live, "live_why": str(_role_st.get(s["role"], "") or "")})
    return {"webhook_url": feishu_provision.webhook_url(), "apps": apps,
            "feishu_ok": _fs["configured"], "feishu_live": _fs["live"], "feishu_why": _fs["why"],
            "team_chat_id": await _tc.team_chat_id(),
            # 按 FEISHU_DOMAIN 下发飞书/Lark 域名相关链接（海外 Lark 客户前端也切对·HIGH）
            "brand": feishu_domain.brand(), "console_url": feishu_domain.console_url(),
            "download_url": feishu_domain.download_url(), "register_url": feishu_domain.register_url()}


@router.post("/api/dashboard/feishu/team-chat")
async def feishu_team_chat(user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    """手动拉/补 AI 团队群：凭证保存时会自动拉，这里给「当时失败/老板后来才绑飞书想被拉进群」的重试入口。幂等——群已在则复用并
    把缺的人补进去。中央多租户：群与机器人是中央自家飞书的——托管企业一律拒。"""
    await _deny_on_multi_tenant("飞书接入", user)
    from poc_pharma.shared import constant_agent
    task = await constant_agent.dispatch("feishu_group", {})
    res = (task or {}).get("result") or {}
    if res.get("ok"):
        # boss_bound 透出：老板没绑飞书=群建了但他进不去，前端据此给准话术，别再报喜误导。
        return {"ok": True, "chat_id": res.get("chat_id", ""), "reused": res.get("reused", False),
                "boss_bound": res.get("boss_bound", True), "boss_added": res.get("boss_added", 0)}
    return {"ok": False, "error": res.get("error") or (task or {}).get("error", "未知失败")}


@router.post("/api/dashboard/feishu/credentials")
async def feishu_save_credentials(
    body: FeishuCredentialsBody, user: dict[str, Any] = Depends(_boss_only),
) -> dict[str, Any]:
    """配置助手/手动表单回传凭证：逐组交**常态Agent**的 feishu_config 能力（真校验→存→热生效）。
    绝不存没校验过的凭证。飞书接入=常态Agent（隐形设备代理）名下的能力，这里只是入口。

    中央多租户下凭证是全栈共用的——任一托管企业老板一提交就接管了中央的机器人（连中央的告警私信都发不出）→ 一律拒。单租
    户：换凭证=换掉整台机器的飞书身份，属高危操作，要求最近 10 分钟内验过身（先拒再验身——托管企业不必白验一次）。"""
    await _deny_on_multi_tenant("飞书接入", user)
    await _stepup.require_recent(user)
    from poc_pharma.shared import constant_agent, onboarding
    items = body.items if isinstance(body.items, list) else []
    results: list[dict[str, Any]] = []
    any_ok = False
    for it in items[:12]:
        if not isinstance(it, dict):
            continue
        role = str(it.get("role", "")).strip()
        task = await constant_agent.dispatch("feishu_config", {   # 走独立容器·失败回退本地(容器化)
            "role": role, "app_id": it.get("app_id", ""), "app_secret": it.get("app_secret", ""),
            "verify_token": it.get("verify_token", ""), "enterprise_id": user.get("enterprise_id"),
            "encrypt_key": it.get("encrypt_key", ""),   # 只有 Argus 卡片有这一格；没填 = 空串（别的应用存的东西不变）
        })
        res = (task or {}).get("result") or {}
        ok = bool(task and task.get("ok"))
        err = res.get("error") or task.get("error", "") if not ok else ""
        any_ok = any_ok or ok
        results.append({"role": role, "ok": ok, "error": err})
    if any_ok:
        import asyncio as _aio
        try:
            from poc_pharma.shared import feishu_provision as _fp
            _fp.bust_live_cache()   # 新凭证已存——下一次状态查询立即真探活,别让 60s 缓存拖着黄灯
        except Exception:  # noqa: BLE001
            pass
        try:
            st = await onboarding.state(user.get("enterprise_id"))
            if st.get("state") in ("feishu_setup", "feishu_config"):
                # M3：建 17 表串行数十秒——丢后台，别撞前端 60s 超时报"提交失败"。
                _aio.get_running_loop().create_task(
                    onboarding.feishu_config_done(user.get("enterprise_id")))
        except Exception:  # noqa: BLE001 - 引导推进失败不影响凭证生效
            pass
        # #7：凭证一存好就**无条件**后台建齐 17 张业务台账（幂等·已建的复用）。原来只在 onboarding特定阶段才建，客户过了那阶段→
        # 表永远不建。best-effort。
        async def _seed_and_log() -> None:
            # 建表失败原来完全静默（无人知道 17 表没建好）——这里出错必留痕 + 告警厂商渠道。
            try:
                r = await onboarding.seed_ledgers()
                if r.get("failed"):
                    print(f"[ledgers] 建表部分失败: {r.get('failed')}")
                    from poc_pharma.shared import alert_notify
                    await alert_notify.alert("ledger_seed_partial_fail", str(r.get("failed"))[:300])
            except Exception as exc:  # noqa: BLE001
                print(f"[ledgers] 自动建台账失败: {exc!r}")
                try:
                    from poc_pharma.shared import alert_notify
                    await alert_notify.alert("ledger_seed_failed", f"{type(exc).__name__}: {exc}"[:300])
                except Exception:  # noqa: BLE001
                    pass
            # 凭证配好顺手自动拉 AI 团队群（杂活Agent 能力·幂等·失败只留痕）
            try:
                g = await constant_agent.dispatch("feishu_group", {})
                gr = (g or {}).get("result") or {}
                if gr.get("ok"):
                    print(f"[team_chat] AI 团队群就绪: {gr.get('chat_id')} "
                          f"(bot+{gr.get('bots_added', 0)}/老板+{gr.get('boss_added', 0)})")
                else:
                    print(f"[team_chat] 自动拉群未完成(不阻断): {gr.get('error', g)}")
            except Exception as exc:  # noqa: BLE001
                print(f"[team_chat] 自动拉群异常(不阻断): {exc!r}")
        try:
            _t = _aio.get_running_loop().create_task(_seed_and_log())
            _SEED_TASKS.add(_t)
            _t.add_done_callback(_SEED_TASKS.discard)
        except Exception:  # noqa: BLE001
            pass
    return {"results": results}


async def fetch_dashboard_summary(conn: Any, eid: int | None = None) -> dict[str, Any]:
    """从 Postgres 聚合经营概览。conn 注入便于测试（任何有 fetchrow/fetch 的对象）。

    价格红线检查点：所有 SQL 不触碰 prices/customer_agreements，返回体无单价字段。企业隔离：全部 SQL 过 tenant_and——单
    租户返回空串零改动；中央多租户下无 eid = fail-closed 空集，绝不聚合全栈别家营收/客户名。
    """
    from poc_pharma.shared.tenant import tenant_and
    p1: list[Any] = []
    ta1 = tenant_and(eid, p1)
    today = await conn.fetchrow(
        "SELECT COUNT(*) AS cnt, COALESCE(SUM(total_amount),0) AS amt "
        f"FROM orders WHERE order_date >= date_trunc('day', NOW()){ta1}", *p1
    )
    mtd = await conn.fetchrow(
        "SELECT COUNT(*) AS cnt, COALESCE(SUM(total_amount),0) AS amt "
        f"FROM orders WHERE order_date >= date_trunc('month', NOW()){ta1}", *p1
    )
    cust = await conn.fetchrow(
        "SELECT COUNT(*) AS total, COUNT(*) FILTER (WHERE is_vip) AS vip "
        f"FROM customers WHERE 1=1{ta1}", *p1
    )
    p2: list[Any] = [LOW_STOCK_THRESHOLD]
    ta2 = tenant_and(eid, p2)
    low_stock_rows = await conn.fetch(
        "SELECT product_name, category, stock FROM products "
        f"WHERE stock < $1{ta2} ORDER BY stock ASC LIMIT 5", *p2,
    )
    low_stock_cnt = await conn.fetchrow(
        f"SELECT COUNT(*) AS cnt FROM products WHERE stock < $1{ta2}", *p2
    )
    p3: list[Any] = []
    ta3 = tenant_and(eid, p3, "o.")
    recent = await conn.fetch(
        "SELECT o.order_id, c.customer_name, o.total_amount, o.status, o.order_date "
        "FROM orders o JOIN customers c ON c.customer_id = o.customer_id "
        f"WHERE 1=1{ta3} ORDER BY o.order_date DESC LIMIT 5", *p3
    )
    return {
        "snapshot": {
            "orders_today_count": int(today["cnt"]),
            "orders_today_amount": float(today["amt"]),
            "revenue_mtd": float(mtd["amt"]),
            "orders_mtd_count": int(mtd["cnt"]),
            "customers_total": int(cust["total"]),
            "customers_vip": int(cust["vip"]),
            "low_stock_count": int(low_stock_cnt["cnt"]),
            "low_stock_threshold": LOW_STOCK_THRESHOLD,
        },
        "low_stock": [
            {"product": r["product_name"], "category": r["category"], "stock": int(r["stock"])}
            for r in low_stock_rows
        ],
        "recent_orders": [
            {
                "order_id": r["order_id"],
                "customer": r["customer_name"],
                "amount": float(r["total_amount"]),
                "status": r["status"],
                "time": r["order_date"].strftime("%m-%d %H:%M"),
            }
            for r in recent
        ],
    }


@router.get("/api/dashboard/summary")
async def dashboard_summary(
    user: dict[str, Any] = Depends(_biz_viewer),
) -> dict[str, Any]:
    async with db_client.get_connection() as conn:
        return await fetch_dashboard_summary(conn, eid=user.get("enterprise_id"))


@router.get("/api/dashboard/roi-today")
async def roi_today(user: dict[str, Any] = Depends(_biz_viewer)) -> dict[str, Any]:
    """获得感看板：AI 今日真实办件数。

    背景：「AI 今日完成 126 件/为你节省 6.5 小时」整块原是 demo-only 写死——付费客户永远
    看不到 AI 替他干了多少活，花出去的积分值不值全靠体感。本端点给真数据：
    - actions_today = 今日 audit_log 业务事件数（风控/过滤/审查等防御类事件不计——那是保护不是办件）
    - replies_today = 今日 AI 答复条数（对话底账）
    - est_minutes_saved = 办件数×10 分钟**粗估**，note 里明示口径，绝不冒充精确统计（绝不编造铁律）。
    多租户中央栈：audit_log 无企业列 → fail-closed 全零（真客户=单租户实例不受影响）。"""
    from poc_pharma.shared import tenant
    eid = user.get("enterprise_id")
    out: dict[str, Any] = {"actions_today": 0, "replies_today": 0, "top": [],
                           "est_minutes_saved": 0, "note": "节省时间按每项办件约 10 分钟粗估"}
    _defense = {"risk_block", "rx_price_filtered", "secrecy_filtered", "injection_detected",
                "rbac_denied", "reviewer_pass", "reviewer_revised", "reviewer_discarded",
                "llm_fallback", "llm_all_models_failed", "llm_budget_block", "llm_budget_failopen",
                "monitor_alerted", "monitor_acked", "ungrounded_amount", "ungrounded_reply",
                "approval_submitted"}
    try:
        if await tenant.is_multi_tenant():
            return out
        async with db_client.get_connection() as conn:
            rows = await conn.fetch(
                "SELECT event, COUNT(*) AS n FROM audit_log "
                "WHERE ts >= date_trunc('day', NOW()) GROUP BY event ORDER BY n DESC")
            acts = 0
            top: list[dict[str, Any]] = []
            for r in rows:
                ev, n = str(r["event"]), int(r["n"])
                if ev in _defense:
                    continue
                acts += n
                if len(top) < 6:
                    top.append({"event": ev, "n": n})
            out["actions_today"], out["top"] = acts, top
            try:
                if eid is not None:
                    rep = await conn.fetchval(
                        "SELECT COUNT(*) FROM chat_messages m JOIN conversations c ON c.id=m.conversation_id "
                        "WHERE m.role='assistant' AND m.created_at >= date_trunc('day', NOW()) "
                        "AND (c.enterprise_id=$1 OR c.enterprise_id IS NULL)", int(eid))
                else:
                    rep = await conn.fetchval(
                        "SELECT COUNT(*) FROM chat_messages WHERE role='assistant' "
                        "AND created_at >= date_trunc('day', NOW())")
                out["replies_today"] = int(rep or 0)
            except Exception:  # noqa: BLE001 - 对话底账缺席不影响办件数
                pass
            out["est_minutes_saved"] = acts * 10
    except Exception:  # noqa: BLE001 - 看板取数失败 → 诚实全零，绝不裸错
        pass
    return out


# 提交人展示名（露出 ou_582f… 一长串）：审批单里存的是飞书 open_id 这类机器编号，老板看不懂也不该看到。换成注册员工表里
# 的姓名（多租户只查本企业），再用权限白名单登记名兜底；都查不到 → 空串 + requester_masked（前端显示「某员工」），绝不
# 把机器编号给人看。只读本地表，绝不调飞书通讯录（决策 5）。网页账号（web:uid / requester_uid）、企业微信（wecom）、海
# 外通道前缀也反查成姓名；手机号 / 邮箱 / 内部编号查不到一律不露。
_MACHINE_ID = _re_mod.compile(r"^(?:ou|on|oc|ob)_[0-9a-z]{8,}$|^[0-9a-f]{24,}$", _re_mod.I)
_LOOKS_INTERNAL = _re_mod.compile(r"\d{5,}|@|:|^(?:wecom|web|whatsapp|telegram|messenger|instagram)[-_]", _re_mod.I)


def _uid_key(uid: Any) -> str:
    return f"uid:{int(uid)}" if uid not in (None, "", 0) else ""


async def _requester_names(ids: set[str], eid: Any, uids: set[int] | None = None) -> dict[str, str]:
    """{requester 原值 或 "uid:{n}": 姓名}。查不到的键不出现（调用方按 _LOOKS_INTERNAL 决定显示原值还是「某员工」）。"""
    out: dict[str, str] = {}
    ent = [int(eid)] if eid is not None else []
    ent_sql = " AND enterprise_id = $2" if eid is not None else ""
    want_uid = {int(u) for u in (uids or set()) if u}
    want_uid |= {int(i[4:]) for i in ids if i.startswith("web:") and i[4:].isdigit()}
    wecom = [i[6:] for i in ids if i.startswith("wecom:") and i[6:]]
    if want_uid or wecom:
        try:
            async with db_client.get_connection() as conn:
                if want_uid:
                    rows = await conn.fetch(
                        "SELECT user_id, name FROM app_users WHERE user_id = ANY($1::bigint[]) "
                        "AND COALESCE(name, '') <> ''" + ent_sql, sorted(want_uid), *ent)
                    for r in rows:
                        out[f"uid:{int(r['user_id'])}"] = out[f"web:{int(r['user_id'])}"] = str(r["name"])
                if wecom:
                    rows = await conn.fetch(
                        "SELECT wecom_userid, name FROM app_users WHERE wecom_userid = ANY($1::text[]) "
                        "AND COALESCE(name, '') <> ''" + ent_sql, wecom, *ent)
                    out.update({f"wecom:{r['wecom_userid']}": str(r["name"]) for r in rows})
        except Exception:  # noqa: BLE001
            pass
    # 审计 C/D ：价格页审批单的申请人是登录账号（手机号/邮箱）——反查本企业用户姓名，别把手机号摆给老板看
    accts = [i for i in ids if i and not _MACHINE_ID.match(i) and ":" not in i]
    if accts:
        try:
            async with db_client.get_connection() as conn:
                q = ("SELECT account, name FROM app_users WHERE account = ANY($1::text[]) AND COALESCE(name, '') <> ''"
                     + (" AND enterprise_id = $2" if eid is not None else ""))
                rows = await conn.fetch(q, accts, *([int(eid)] if eid is not None else []))
            out.update({str(r["account"]): str(r["name"]) for r in rows})
        except Exception:  # noqa: BLE001
            pass
    want = [i for i in ids if i and _MACHINE_ID.match(i)]
    if want:
        try:
            async with db_client.get_connection() as conn:
                if eid is not None:
                    rows = await conn.fetch(
                        "SELECT feishu_open_id, name FROM app_users WHERE feishu_open_id = ANY($1::text[]) "
                        "AND COALESCE(name, '') <> '' AND enterprise_id = $2", want, int(eid))
                else:
                    rows = await conn.fetch(
                        "SELECT feishu_open_id, name FROM app_users WHERE feishu_open_id = ANY($1::text[]) "
                        "AND COALESCE(name, '') <> ''", want)
                out.update({str(r["feishu_open_id"]): str(r["name"]) for r in rows})
        except Exception:  # noqa: BLE001 - 查不到名字就不显示，绝不影响审批列表本身
            pass
    try:
        from poc_pharma.shared import rbac
        for i in [*want, *(f"web:{u}" for u in want_uid)]:
            if i not in out and rbac.name_of(i):
                out[i] = rbac.name_of(i)
                if i.startswith("web:"):
                    out.setdefault(f"uid:{i[4:]}", out[i])
    except Exception:  # noqa: BLE001
        pass
    return out


def _requester_view(rq: str, uid: Any, names: dict[str, str]) -> tuple[str, bool]:
    """(显示名, 是否「某员工」)。名字查到 → 名字；看着像手机号/邮箱/编号/通道身份却查不到 → ("", True)；
    老单里本来就写的是人名 → 原样；空 → ("", False)（系统发起）。"""
    nm = names.get(_uid_key(uid)) or names.get(rq)
    if nm:
        return nm, False
    if not rq:
        return "", bool(_uid_key(uid))
    if _MACHINE_ID.match(rq) or _LOOKS_INTERNAL.search(rq):
        return "", True
    return rq, False


def _iso(v: Any) -> str:
    try:
        return v.isoformat() if v else ""
    except Exception:  # noqa: BLE001
        return str(v or "")


# ── 待我审批──
# 数据层复用 approval_gate（风控拦截建的单）；这里只是老板侧入口：列表+一键批/驳。
# 另一入口=飞书直接回「批准 N」（main.py 分诊前拦截·仅 boss）。价格红线正交（不碰判定）。
@router.get("/api/dashboard/approvals")
async def approvals_list(
    all: int = 0,
    box: str = "",
    user: dict[str, Any] = Depends(_approver_view),
) -> dict[str, Any]:
    """待批审批单（all=1 = 全部待批 + 最近 100 张已决）。多租户下只回本企业单（企业隔离）。已批准的单带回续办结果 outcome（
    done/started/unknown/not_run/failed/expired）与 decided_at；列表与计数同一批行（原来列表只回 50 条、计数按 100 条
    算，历史筛选对不上）。原来 all=1 按单号倒序截 100 条——单子一多，较早的待批单就从首页待批卡、通知面板的批/驳按钮里
    消失；现在待批单一张不截（list_requests 的待批半），已决只留最近 100 张。组织架构：box=mine 待我审批 / requested
    我发起的 / team 我团队发起的（只读）/ all 全部（老板）。老板不带 box = 原样（返回字段逐字相同）；按上级走的单多带
    route_mode / assignee / step / can（当前用户能做什么）。非老板只有在本企业设了组织架构时进得来（_approver_view），
    不带 box = 待我审批。"""
    from poc_pharma.shared import approval_gate
    boss = _boss_path(user)
    box = str(box or "").strip().lower()
    eid = user.get("enterprise_id")
    if boss and box not in ("mine", "requested"):
        rows = await approval_gate.list_requests(None if all else "PENDING", eid=eid)
    elif boss:
        rows = await approval_gate.list_requests("PENDING" if box == "mine" else None, eid=eid)
        uid0 = user.get("user_id")
        from poc_pharma.shared import org_route as _orr
        _on = _orr.policy_on()   # 应急总闸关着：在途的逐级单只剩老板能批 → 也要出现在老板「待我审批」（原来按派给谁过滤掉了）
        rows = [r for r in rows if ((r.get("assignee_uid") is None or not _on) if box == "mine" else
                                    (uid0 is not None and approval_gate.requester_uid_of(r) == int(uid0)))]
    else:
        from poc_pharma.shared import approval_chain, org
        box = box if box in ("mine", "requested", "team") else "mine"
        team: set[int] = set()
        if box == "team" and user.get("user_id") is not None:
            team = org.team_user_ids(int(user["user_id"]), eid)
        rows = await approval_chain.list_box(user, box, team)
    extra = await approval_gate.outcomes(
        [int(r["ticket_id"]) for r in rows if r.get("status") in ("APPROVED", "CONSUMED", "PENDING")])
    uids = {int(x["requester_uid"]) for x in extra.values() if x.get("requester_uid")}
    names = await _requester_names({str(r.get("requester") or "") for r in rows}, eid, uids)
    rqs = await _requester_sets(rows) if not boss else None   # 「自己不能批自己」按飞书 / 企业微信身份也认回账号
    chain = await _chain_extras(rows, user, rqs)
    as_deleg = False
    if not boss:
        chain.update(_delegate_legacy_extras(rows, user, rqs))   # 老板的代批人看只老板批的单（没有代批 → {}）
        as_deleg = _acts_as_delegate(user)
    out = []
    for r in rows:
        rq = str(r.get("requester") or "")
        e = extra.get(int(r["ticket_id"])) or {}
        who, masked = _requester_view(rq, e.get("requester_uid") or r.get("requester_uid"), names)
        task = (r["task_text"] or "")[:200]
        if not boss:   # 非老板看到的任务句过价格红线文本侧（非承重双保险·与详情同口径）
            try:
                from poc_pharma.shared.rx_scrub import scrub_text
                task = await scrub_text(task)
            except Exception:  # noqa: BLE001
                pass
        item = {
            "ticket": r["ticket_id"], "status": r["status"], "agent": r["agent"],
            "task": task, "reason": r["reason"],
            "requester": who, "requester_masked": masked,
            "created_at": r["created_at"].isoformat() if r.get("created_at") else "",
            "decided_at": _iso(r.get("decided_at")),
            "decided_by": r.get("decided_by") or "", "comment": r.get("comment") or "",
            "outcome": approval_gate.outcome_of(r, e),
        }
        item.update(chain.get(int(r["ticket_id"])) or {})
        if not boss:
            item["readonly"] = box == "team"
            item.setdefault("can", {"approve": False, "forward": False, "reject": False, "step": None})
            if box == "team":
                item["can"] = {"approve": False, "forward": False, "reject": False, "step": item["can"].get("step")}
            elif as_deleg and box == "mine" and not item.get("assignee_is_me") and not any(
                    item["can"].get(k) for k in ("approve", "forward", "reject")):
                continue                     # 替别人代批、但这张单不在代批额度里 → 不放进「待我审批」
        out.append(item)
    # 待批数按实际给出去的条目数（代批人「待我审批」过滤掉碰不了的单之后·原来按过滤前的行数算，角标比列表多）
    res: dict[str, Any] = {"items": out, "pending": sum(1 for x in out if x["status"] == "PENDING")}
    if box or not boss:
        res["box"] = box or "all"
    return res


def _acts_as_delegate(user: dict[str, Any]) -> bool:
    """这个人此刻有没有在替谁代批（同步·读缓存）。没有代批数据 → False。"""
    try:
        from poc_pharma.shared import delegation
        uid = int(user["user_id"]) if user.get("user_id") is not None else None
        eid = user.get("enterprise_id")
        return bool(uid is not None and (delegation.delegators_of(eid, uid) or delegation.boss_acting(eid, uid)))
    except Exception:  # noqa: BLE001
        return False


async def _requester_sets(rows: list[dict[str, Any]]) -> dict[int, set[int]]:
    """每张单的发起人账号：网页账号 + 只记了飞书 open_id / 企业微信成员号时按绑定认回（与批单接口 requester_uids 同口径·
    同一个身份只查一次）。列表上「自己不能批自己」据此不给自己的单画批准按钮。"""
    from poc_pharma.shared import approval_chain, approval_gate
    seen: dict[str, int | None] = {}
    out: dict[int, set[int]] = {}
    for r in rows:
        s: set[int] = set()
        u = approval_gate.requester_uid_of(r)
        if u:
            s.add(int(u))
        rq = str(r.get("requester") or "").strip()
        if rq.startswith("ou_") or rq.startswith("wecom:"):
            if rq not in seen:
                try:
                    seen[rq] = await approval_chain.resolve_requester(None, rq)
                except Exception:  # noqa: BLE001
                    seen[rq] = None
            if seen[rq]:
                s.add(int(seen[rq]))   # type: ignore[arg-type]
        out[int(r["ticket_id"])] = s
    return out


def _rq_of(r: dict[str, Any], rqs: dict[int, set[int]] | None) -> set[int]:
    if rqs is not None and int(r["ticket_id"]) in rqs:
        return rqs[int(r["ticket_id"])]
    from poc_pharma.shared import approval_gate
    rq = approval_gate.requester_uid_of(r)
    return {int(rq)} if rq else set()


def _delegate_legacy_extras(rows: list[dict[str, Any]], user: dict[str, Any],
                            rqs: dict[int, set[int]] | None = None) -> dict[int, dict[str, Any]]:
    """只老板批的单（legacy）对老板的代批人——当前用户能做什么。不是老板的代批人 → {}（一句库都不查）。"""
    from poc_pharma.shared import delegation, org_route
    uid = int(user["user_id"]) if user.get("user_id") is not None else None
    if uid is None or delegation.boss_acting(user.get("enterprise_id"), uid) is None:
        return {}
    out: dict[int, dict[str, Any]] = {}
    for r in rows:
        if str(r.get("route_mode") or "") == "chain":
            continue
        can = org_route.can_decide(r, [], uid, str(user.get("role") or ""), requester_uids=_rq_of(r, rqs))
        if can.get("as_delegate"):
            out[int(r["ticket_id"])] = {"assignee": "老板", "assignee_is_me": False, "can": can}
    return out


async def _chain_extras(rows: list[dict[str, Any]], user: dict[str, Any],
                        rqs: dict[int, set[int]] | None = None) -> dict[int, dict[str, Any]]:
    """按上级走的那几张单：当前在谁那儿、第几级、当前用户能做什么（组织架构）。legacy 单不查库、不加字段。"""
    ids = [int(r["ticket_id"]) for r in rows if str(r.get("route_mode") or "") == "chain"]
    if not ids:
        return {}
    from poc_pharma.shared import approval_chain, org_route
    try:
        steps = await approval_chain.steps_for(ids)
    except Exception:  # noqa: BLE001 - 读不到审批步：列表照常出（只是不显示在谁那儿）
        return {}
    snap = org_route.snap_for(user.get("enterprise_id"))
    uid = int(user["user_id"]) if user.get("user_id") is not None else None
    role = str(user.get("role") or "")
    out: dict[int, dict[str, Any]] = {}
    for r in rows:
        t = int(r["ticket_id"])
        if t not in steps and t not in ids:
            continue
        st = steps.get(t) or []
        can = org_route.can_decide(r, st, uid, role, requester_uids=_rq_of(r, rqs), snap=snap)
        cur = org_route.current(st)
        out[t] = {"route_mode": "chain", "step": int(cur["step_no"]) if cur else None,
                  "assignee": (org_route.name_of(snap, cur.get("approver_uid")) if cur else ""),
                  "assignee_is_me": bool(cur and uid is not None and cur.get("approver_uid") is not None
                                         and int(cur["approver_uid"]) == uid),
                  "can": can}
    return out


@router.get("/api/dashboard/approvals/files/{ticket}")
async def approval_files(
    ticket: int,
    user: dict[str, Any] = Depends(current_user),
) -> dict[str, Any]:
    """审批续办产出、渠道里没能直接给到的文件（原来回执叫人「把原话再发一遍就能拿到」=整件事再办一遍）。暂存 7 天；只给这张单
    的经办人本人（网页账号）与本企业老板。过期 / 没有 / 不是你的 → 404（不区分，免得探单号）。"""
    from poc_pharma.shared import approval_gate, tenant
    d = await approval_gate.stashed_files(int(ticket))
    uid = user.get("user_id")
    ok = False
    if d:
        if d.get("uid") is not None and uid is not None and int(d["uid"]) == int(uid):
            ok = True
        elif str(user.get("role") or "") == "boss":
            multi = await tenant.is_multi_tenant()
            ok = (not multi) or (d.get("eid") is not None and user.get("enterprise_id") is not None
                                 and int(d["eid"]) == int(user["enterprise_id"]))
    if not ok:
        raise HTTPException(status_code=404, detail="文件已过期（只保留 7 天）或你没有下载权限")
    files = [{"name": str(f.get("name") or "文件"), "mime": str(f.get("mime") or "application/octet-stream"),
              "b64": str(f.get("b64") or "")} for f in d["files"] if isinstance(f, dict) and f.get("b64")]
    return {"ticket": int(ticket), "files": files}


@router.get("/api/dashboard/approvals/version")
async def approvals_version(
    user: dict[str, Any] = Depends(_approver_view),
) -> dict[str, Any]:
    """审批版本戳（🅲#6 P2·多端实时刷新）：超轻探测端点——只读一个 Redis GET。
    前端 5s 轮它、rev 变了才拉全量列表：手机批完桌面 5s 内跟上；Redis 挂=恒 0（前端退化为原轮询）。"""
    from poc_pharma.shared import approval_gate
    return {"rev": await approval_gate.get_rev(user.get("enterprise_id"))}


_PRICE_FIELDS_VIEW = ("factory", "wholesale", "retail", "vip")
_DETAIL_ROWS = 200


async def _approval_payload_view(agent: str, payload: Any) -> dict[str, Any] | None:
    """结构化单的明细（价格导入 / 改价单原来老板只看得到一句摘要就得批）。受管制品类的价格一律不出（行上标记 sensitive 或品类
    现属受管制·与价格页预览同口径），只出「受管制」。"""
    import json as _json
    p = payload
    if isinstance(p, (str, bytes)):
        try:
            p = _json.loads(p)
        except Exception:  # noqa: BLE001
            p = None
    if not isinstance(p, dict):
        return None
    err = str(p.get("exec_error") or "")[:200]
    if agent == "price_page":
        kind = str(p.get("kind") or "")
        view: dict[str, Any] = {"kind": kind, "exec_error": err}
        if kind == "import_commit":
            try:
                from poc_pharma.shared.rx_categories import refresh_extra, sensitive_categories
                await refresh_extra()
                sens = sensitive_categories()
            except Exception:  # noqa: BLE001 - 名单读不到从严：整批都不出价格
                sens = None
            src = [x for x in (p.get("rows") or []) if isinstance(x, dict)]
            rows = []
            for x in src[:_DETAIL_ROWS]:
                hide = bool(x.get("sensitive")) or sens is None or str(x.get("category") or "") in (sens or ())
                rows.append({
                    "row": x.get("row"), "product_id": str(x.get("product_id") or ""),
                    "product": str(x.get("product_name") or x.get("product_id") or ""),
                    "action": str(x.get("action") or ""), "sensitive": hide,
                    **{k: (None if hide else x.get(k)) for k in _PRICE_FIELDS_VIEW},
                    "from": x.get("effective_from"), "to": x.get("effective_to"),
                    "note": "；".join(str(w) for w in (x.get("warnings") or []))[:120],
                })
            view.update(filename=str(p.get("filename") or ""), effective_from=str(p.get("effective_from") or ""),
                        total=len(src), rows=rows)
        elif kind == "import_undo":
            view["batch_id"] = p.get("batch_id")
        elif kind in ("status", "cancel_promo"):
            view.update(product_id=str(p.get("product_id") or ""), status=str(p.get("status") or ""),
                        until=str(p.get("until") or ""))
        return view
    if agent == "content_pub":
        return {"kind": "content", "channels": [str(c) for c in (p.get("channels") or [])][:20],
                "draft_id": p.get("draft_id"), "exec_error": err}
    return None


@router.get("/api/dashboard/approvals/detail/{ticket}")
async def approval_detail(
    ticket: int,
    user: dict[str, Any] = Depends(_approver_view),
) -> dict[str, Any]:
    """一张审批单的全文与明细（原来列表只给前 200 字，老板看不到单子全文就得批）。多租户只认本企业；全文出口过价格红线文本侧
    （受管制品名 + 价格同现抹价·非承重双保险）。组织架构：按上级走的单多返回 steps[]（每一级：谁、结果、实际点的人、时
    间）/ assignee / can；非老板只有发起人本人、链上的人、他团队里的人发起的单（只读）看得到，其余一律 404；出厂价明细
    仍只给老板 / 经理。"""
    from poc_pharma.shared import approval_gate
    eid = user.get("enterprise_id")
    boss = _boss_path(user)
    try:
        row = await approval_gate.get_request(int(ticket), eid=eid)
    except Exception:  # noqa: BLE001
        raise HTTPException(status_code=503, detail="暂时取不到这张审批单，请稍后再试") from None
    if row and not boss and eid is not None and row.get("enterprise_id") is not None \
            and int(row["enterprise_id"]) != int(eid):
        row = None   # 单租户库里也只认本企业的单（非老板·不让别家单号探出来）
    if not row:
        raise HTTPException(status_code=404, detail=f"#{ticket} 不存在")
    chain_view = await _chain_detail(row, user)
    if not boss and chain_view.get("_deny"):
        raise HTTPException(status_code=404, detail=f"#{ticket} 不存在")
    rq = str(row.get("requester") or "")
    uid = row.get("requester_uid")
    names = await _requester_names({rq}, eid, {int(uid)} if uid else set())
    who, masked = _requester_view(rq, uid, names)
    task = str(row.get("task_text") or "")
    try:
        from poc_pharma.shared.rx_scrub import scrub_text
        task = await scrub_text(task)
    except Exception:  # noqa: BLE001
        pass
    import json as _json
    p = row.get("payload")
    if isinstance(p, (str, bytes)):
        try:
            p = _json.loads(p)
        except Exception:  # noqa: BLE001
            p = None
    p = p if isinstance(p, dict) else {}
    extra = {"resume_state": p.get("resume_state"), "executed": "executed_at" in p,
             "exec_error": "exec_error" in p, "exec_started": "exec_started_at" in p}
    detail = await _approval_payload_view(str(row.get("agent") or ""), p)
    if detail and user.get("role") not in ("boss", "manager") and isinstance(detail.get("rows"), list):
        detail["rows"] = [{**x, "factory": None} for x in detail["rows"]]   # 出厂价（底价）只给老板 / 经理
    out = {
        "ticket": row["ticket_id"], "status": row["status"], "agent": row["agent"],
        "task": task, "reason": row.get("reason") or "",
        "requester": who, "requester_masked": masked,
        "created_at": _iso(row.get("created_at")), "decided_at": _iso(row.get("decided_at")),
        "decided_by": row.get("decided_by") or "", "comment": row.get("comment") or "",
        "outcome": approval_gate.outcome_of(row, extra),
        "detail": detail,
    }
    chain_view.pop("_deny", None)
    out.update(chain_view)
    return out


async def _chain_detail(row: dict[str, Any], user: dict[str, Any]) -> dict[str, Any]:
    """详情里的审批链部分（组织架构）。老板看 legacy 单 → {}（返回字段与原来逐字相同）。非老板：发起人本人 / 链上的人 / 他团
    队里的人发起的单才看得到，否则 {"_deny": True}。"""
    from poc_pharma.shared import approval_chain, org, org_route
    boss = _boss_path(user)
    is_chain = str(row.get("route_mode") or "") == "chain"
    if boss and not is_chain:
        return {}
    uid = int(user["user_id"]) if user.get("user_id") is not None else None
    steps = await approval_chain.load_steps(int(row["ticket_id"])) if is_chain else []
    rq = await approval_chain.requester_uids(row)
    snap = org_route.snap_for(user.get("enterprise_id"))
    can = org_route.can_decide(row, steps, uid, str(user.get("role") or ""), requester_uids=rq, snap=snap)
    deleg = bool(can.get("as_delegate"))      # 此刻能以代批人身份处理（没有代批 → 恒 False）
    if not boss:
        on_chain = uid is not None and any(
            uid in (s.get("approver_uid"), s.get("acting_uid")) for s in steps)
        team = org.team_user_ids(uid, user.get("enterprise_id")) if uid is not None else set()
        if uid is None or not (uid in rq or on_chain or (rq & team) or deleg):
            return {"_deny": True}
    if not boss and uid is not None and uid not in {s.get("approver_uid") for s in steps} and not deleg:
        can = {**can, "approve": False, "forward": False, "reject": False}   # 团队 / 本人只读
    if not is_chain:
        return {"can": can}
    users = await approval_chain.users_by_id({int(u) for s in steps for u in (s.get("approver_uid"),
                                                                            s.get("acting_uid")) if u is not None})
    names = {u: str(v.get("name") or "") for u, v in users.items() if v.get("name")}
    cur = org_route.current(steps)
    return {"route_mode": "chain", "steps": [approval_chain.step_view(snap, s, names) for s in steps],
            "assignee": ("老板" if cur and cur.get("approver_uid") is None else
                         (names.get(int(cur["approver_uid"])) or org_route.name_of(snap, cur["approver_uid"]))
                         if cur else ""),
            "step": int(cur["step_no"]) if cur else None, "can": can}


@router.post("/api/dashboard/approvals/decide")
async def approvals_decide(
    body: ApprovalDecideBody,
    user: dict[str, Any] = Depends(_approver_stepup),
) -> dict[str, Any]:
    """一键批/驳：{ticket, action: approve|reject, comment?}。签名=登录老板。要先再验身（10 分钟窗）。组织架构：老板照旧（任
    何时候都能批 / 驳·越级）；有组织架构时，这张单**当前这一级**的审批人也能用——action=forward 同意并上送 / reject 驳
    回，在 _approver_decide 里按单核；都要再验身。"""
    try:
        ticket = int(body.ticket or 0)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="ticket 必须是数字") from None
    action = body.action.strip()
    if not ticket or action not in ("approve", "reject", "forward", "approve_exception"):
        raise HTTPException(status_code=400, detail="缺 ticket 或 action(approve/reject)")
    if not _boss_path(user):
        return await _approver_decide(ticket, action, body, user)
    if action == "forward":
        from poc_pharma.shared.approval_chain import MSG as _CMSG
        raise HTTPException(status_code=400, detail=_CMSG["boss_forward"])
    from poc_pharma.shared import approval_gate
    exc_norm = None
    if action == "approve_exception":   # 批准并在本对话破例——先核破例（核不过整单不批），再照老板批准走
        exc_norm = await _exception_check(ticket, body, user)
        action = "approve"
    if action == "approve":
        # 查不到单子类型 → 拒批（fail-closed）；按企业查（不跨企业暴露别家单的类型）
        _kind = await approval_gate.agent_of(ticket, eid=user.get("enterprise_id"))
        if _kind is None:
            raise HTTPException(status_code=409, detail=approval_gate.LOOKUP_FAILED)
        _msg = approval_gate.PREVIEW_ONLY_AGENTS.get(_kind)
        if _msg:
            raise HTTPException(status_code=409, detail=_msg)
    by = str(user.get("name") or user.get("account") or "老板")[:80]
    _by_uid = user.get("user_id")   # 老板那一句结果只给批复的老板本人
    row = await approval_gate.decide(
        ticket, approved=(action == "approve"), by=by,
        comment=body.comment[:500], eid=user.get("enterprise_id"), by_uid=int(_by_uid) if _by_uid else None)
    if row is None:
        raise HTTPException(status_code=404, detail=f"#{ticket} 不存在或已被处理")
    out: dict[str, Any] = {"ok": True, "ticket": ticket, "status": row["status"], "by": by}
    if exc_norm is not None:
        out.update(await _exception_open(exc_norm))
    # 审批闭环：结果回执发给发起会话（原来一键批/驳只回老板 UI，经办人石沉大海）。回执链含企微推送（最坏 16s）——改后台任务，
    # 别拖住老板的批复请求（持引用防 GC）。
    _notify_bg(row, approved=(action == "approve"), by=by, by_uid=_by_uid)
    return out


async def _exception_check(ticket: int, body: ApprovalDecideBody, user: dict[str, Any]) -> dict[str, Any]:
    """「批准并在本对话破例」的破例内容先核一遍（shared/temp_exceptions.validate）。核不过 → 4xx，单子一个字不动。"""
    from poc_pharma.shared import approval_gate, temp_exceptions
    if body.exception is None:
        raise HTTPException(status_code=400, detail=temp_exceptions.MSG["bad_kind"])
    row = await approval_gate.get_request(int(ticket), eid=user.get("enterprise_id"))
    if row is None:
        raise HTTPException(status_code=404, detail=f"#{ticket} 不存在或已被处理")
    try:
        return await temp_exceptions.validate(row, user, body.exception.model_dump())
    except temp_exceptions.ExceptionError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message) from None


async def _exception_open(norm: dict[str, Any]) -> dict[str, Any]:
    """单子已批准之后写入破例。写不进 → 批准照旧算数，回话里如实说临时口径没开成。"""
    from poc_pharma.shared import temp_exceptions
    try:
        row = await temp_exceptions.create(norm)
        return {"exception": {"id": int(row["exception_id"]), "code": temp_exceptions.code(row),
                              "label": temp_exceptions.label(row), "until": temp_exceptions.until_text(row["expires_at"])}}
    except Exception as exc:  # noqa: BLE001
        print(f"[approvals] 临时破例写入失败: {type(exc).__name__}")
        return {"exception_error": "已批准，但临时口径没开成，请稍后在审批中心重试"}


def _notify_bg(row: dict[str, Any], *, approved: bool, by: str, by_uid: Any) -> None:
    try:
        import asyncio as _aio

        from poc_pharma.shared import approval_gate
        _t = _aio.get_running_loop().create_task(
            approval_gate.notify_requester(row, approved=approved, by=by,
                                           by_uid=int(by_uid) if by_uid else None))
        _NOTIFY_TASKS.add(_t)
        _t.add_done_callback(_NOTIFY_TASKS.discard)
    except Exception:  # noqa: BLE001
        pass


async def _approver_decide(ticket: int, action: str, body: ApprovalDecideBody,
                           user: dict[str, Any]) -> dict[str, Any]:
    """非老板的审批人（组织架构）：只能处理派给他、当前轮到他的那一级。同意并上送 → 下一级接手（单子仍是待批·绝不放行任何东西）；
    驳回 → 单子驳回（与老板驳回同一个 decide + 回执）；终审批准只在这一级额度覆盖时。自己发起的不能自己批；不是他的单
    → 404（不让探单号）；点到过期的那一步 → 409。"""
    from poc_pharma.shared import approval_chain, approval_gate, org_route
    eid = user.get("enterprise_id")
    uid = int(user["user_id"]) if user.get("user_id") is not None else None
    missing = HTTPException(status_code=404, detail=f"#{ticket} {approval_chain.MSG['no_ticket']}")
    if uid is None:
        raise missing
    row = await approval_gate.get_request(int(ticket), eid=eid)
    if row is None or (eid is not None and row.get("enterprise_id") is not None and int(row["enterprise_id"]) != int(eid)):
        raise missing
    steps = await approval_chain.load_steps(int(ticket)) if str(row.get("route_mode") or "") == "chain" else []
    rq = await approval_chain.requester_uids(row)
    can = org_route.can_decide(row, steps, uid, str(user.get("role") or ""), requester_uids=rq,
                               snap=org_route.snap_for(eid))
    deleg = bool(can.get("as_delegate"))   # 以代批人身份（当前这一级审批人 / 老板层的有效代批人）
    if not deleg and not any(s.get("approver_uid") is not None and int(s["approver_uid"]) == uid for s in steps):
        raise missing
    if uid in rq:
        raise HTTPException(status_code=403, detail=approval_chain.MSG["self"])
    if not (can["approve"] or can["forward"] or can["reject"]) or \
            (body.step is not None and can["step"] is not None and int(body.step) != int(can["step"])):
        raise HTTPException(status_code=409, detail=approval_chain.MSG["stale_step"])
    act = approval_chain.act_as(can, uid)
    by = act["by"](str(user.get("name") or user.get("account") or "")[:80] or "审批人")
    comment = str(body.comment or "")[:500]
    if action in ("approve", "forward") and can["forward"]:
        try:
            r = await approval_chain.advance(int(ticket), eid=eid, uid=act["approver"], step=can["step"],
                                             comment=comment, acting_uid=act["acting"],
                                             delegation_id=act["delegation_id"], boss_if_last=deleg)
        except approval_chain.ChainError as exc:
            raise HTTPException(status_code=exc.status, detail=exc.message) from None
        return {"ok": True, "ticket": ticket, "status": "PENDING", "forwarded": True, "by": by,
                "next": r["next_name"], "boss_layer": r["boss_layer"]}
    exc_norm = None
    if action == "approve_exception":
        if not can["approve"]:
            from poc_pharma.shared import temp_exceptions
            raise HTTPException(status_code=403, detail=temp_exceptions.MSG["cannot_approve"])
        exc_norm = await _exception_check(int(ticket), body, user)
        action = "approve"
    if action == "approve" and can["approve"]:
        msg = approval_gate.PREVIEW_ONLY_AGENTS.get(str(row.get("agent") or ""))
        if msg:
            raise HTTPException(status_code=409, detail=msg)
        done = await approval_chain.finalize(row, approved=True, by=by, comment=comment, eid=eid, uid=uid, act=act)
    elif action == "reject" and can["reject"]:
        done = await approval_chain.finalize(row, approved=False, by=by, comment=comment, eid=eid, uid=uid, act=act)
    else:
        raise HTTPException(status_code=409, detail=approval_chain.MSG["stale_step"])
    if done is None:
        raise HTTPException(status_code=409, detail=approval_chain.MSG["stale_step"])
    out: dict[str, Any] = {"ok": True, "ticket": ticket, "status": done["status"], "by": by}
    if exc_norm is not None:
        out.update(await _exception_open(exc_norm))
    _notify_bg(done, approved=(action == "approve"), by=by, by_uid=uid)
    return out


# ── 员工行为监控板（第6条·boss 专属）──
# 注：沿用 current_user 同一道会话闸。「只 boss 可见」由前端按角色仅对老板渲染本板块保证
# （监控比经营数据更敏感）。只读聚合既有 audit_log，只存事件元数据，价格红线正交（无任何价格）。
@router.get("/api/dashboard/employee-monitor")
async def employee_monitor(
    days: int = 7,
    user: dict[str, Any] = Depends(_boss_only),
) -> dict[str, Any]:
    from poc_pharma.shared import employee_monitor as em
    async with db_client.get_connection() as conn:
        return await em.aggregate(conn, days=days, eid=user.get("enterprise_id"))


@router.post("/api/dashboard/employee-monitor/ack")
async def employee_monitor_ack(
    body: MonitorAckBody,
    user: dict[str, Any] = Depends(_boss_only),
) -> dict[str, Any]:
    """老板把某条(员工,事件)标「已核实无问题」（有新同类事件会再浮现）。

    ①「谁核实的」一律取登录账号（原来照收请求体里的 by＝想写谁就写谁）；
    ②被核实的人必须是本企业的（多企业部署下原来能给别家员工标已核实）；③记下企业，看板只认本企业的核实。"""
    from poc_pharma.shared import employee_monitor as em
    by = str(user.get("name") or user.get("account") or "老板")
    eid = user.get("enterprise_id")
    async with db_client.get_connection() as conn:
        if not await em.operator_in_enterprise(conn, str(body.operator), eid):
            raise HTTPException(status_code=404, detail="没有这位员工，或不属于贵司")
        return await em.acknowledge(
            conn,
            operator=str(body.operator),
            event=str(body.event),
            by=by,
            note=str(body.note),
            eid=eid,
        )


# ── 员工权限花名册（Dashboard「权限开关」数据层·boss 专属）──
# 只读返回每位已知员工的有效角色 + 展示名 + 来源（dashboard/bitable/env）。读自己的系统白名单，
# 绝不调飞书通讯录。Dashboard 据此渲染权限开关；改角色后续走 rbac_admin.set_role(本次未开放写端点)。
@router.get("/api/dashboard/roster")
async def employee_roster(
    user: dict[str, Any] = Depends(_boss_only),
) -> dict[str, Any]:
    from poc_pharma.shared import rbac, rbac_admin
    from poc_pharma.shared import tenant as _tenant
    roster = rbac_admin.list_roster()
    if await _tenant.is_multi_tenant():
        # 只显示本企业 app_users 对应的 key（feishu_open_id / web:{uid}），env/台账来源的无归属散号一律不显——照旧绝不跨企业露
        # open_id/姓名，但老板能看到自己家的花名册了。
        eid = user.get("enterprise_id")
        if eid is None:
            return {"rbac_enabled": rbac._enabled(), "roles": [], "roster": []}
        async with db_client.get_connection() as conn:
            mrows = await conn.fetch(
                "SELECT user_id, feishu_open_id FROM app_users WHERE enterprise_id = $1",
                int(eid))
        keys = set()
        for m in mrows:
            if (m["feishu_open_id"] or "").strip():
                keys.add(str(m["feishu_open_id"]))
            keys.add(f"web:{m['user_id']}")
        roster = [r for r in roster if r.get("open_id") in keys]
    return {
        "rbac_enabled": rbac._enabled(),
        "roles": list(rbac_admin.ROLES),
        "roster": roster,
    }


# ── 权限管控开关（boss 专属）：老板在 Dashboard 自己开/关 RBAC、聊天边界 ──
# 运行时开关存 Redis、跨进程共享；改完 ≤1 分钟全员 AI 生效。env 仍是初始默认(向后兼容)。
@router.get("/api/dashboard/desktop-feed")
async def desktop_update_feed(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """桌面 App 更新源地址（更新闸）：登录后换一张 24h 签名通行证。

    能走到这里 = 会话有效 + 企业未停用（current_user 已复查 enterprise_active）——
    停用/欠费客户在登录层就被 402 挡死，天然拿不到通行证。闸未开 → 回公开地址（零变化）。
    """
    edition.require_commercial()   # 社区版没有自动升级源
    from poc_pharma.shared import update_feed
    base = os.getenv("PUBLIC_UPDATE_BASE", "https://app.example.com")
    if not update_feed.gate_on():
        return {"gated": False, "url": f"{base.rstrip('/')}/updates/"}
    url = update_feed.signed_base(base)
    if not url:                        # 闸开但没配密钥：诚实报错，别发裸公开地址骗自己
        raise HTTPException(status_code=503, detail="更新通道未配置(UPDATES_FEED_SECRET)")
    return {"gated": True, "url": url, "ttl_hours": 24}


@router.get("/api/dashboard/subscription")
async def my_subscription(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """老板「我的积分」＝积分账户：余额 + 积分状态 + 积分明细（+ 企业行业给前端选文案）。

    计费只按积分（「改成按照积分吧」）：本端点不再下发 service_fee_cny / packs / evolution_pack / research_pack
    /entitlement / pay_state。「约可用天数 / 近 30 天用掉 / 钱花在哪」由 /api/dashboard/cost-overview 给（同一份用量数
    据·两页不各算一套）。"""
    eid = user.get("enterprise_id")
    sub: dict[str, Any] = {}
    if eid is not None:
        try:
            sub = await webauth.get_enterprise_subscription(int(eid))
        except Exception:  # noqa: BLE001 - 积分账户取不到不影响登录/主界面
            sub = {}
    industry = ""
    if eid is not None:
        # 把企业行业给前端——界面文案按行业显示（非医药企业不再看到药企字样）。投射客户端本地库行业可能未同步 → 空=前端按通用处
        # 理。
        try:
            from poc_pharma.db import db_client
            async with db_client.get_connection() as conn:
                row = await conn.fetchrow(
                    "SELECT industry FROM enterprises WHERE enterprise_id=$1", int(eid))
            industry = str((row or {}).get("industry") or "")
        except Exception:  # noqa: BLE001
            industry = ""
    # 积分余额+消耗记录：投射态查中央（唯一计费权威）；自托管查本地。查不到=空，不阻断。账本含「哪位 AI 同事」逐条明细=经营
    # 数据，可见范围收敛 boss+manager——普通员工只拿账户主信息，积分区留空。
    points_balance: Any = None
    points_ledger: list[dict[str, Any]] = []
    points_state: dict[str, Any] = {}
    _see_points = str(user.get("role", "")) in ("boss", "manager", "vendor")
    try:
        from poc_pharma.shared import points
        if not _see_points:
            pass
        elif points.is_projection_client():
            st = await points.fetch_central_points_state()
            if st:
                points_balance = st.get("balance")
                points_ledger = st.get("ledger") or []
                points_state = st
        elif eid is not None:
            st = await points.points_state(int(eid))
            points_balance = st.get("balance")
            points_ledger = await points.recent_ledger(int(eid), limit=50)
            points_state = st
    except Exception:  # noqa: BLE001 - 积分取不到不影响账户主信息
        pass
    if edition.is_community():   # 社区版不收积分：不给余额 / 明细，界面据 billing=off 换成说明
        return {"billing": "off", "subscription": {k: v for k, v in sub.items() if not str(k).startswith("points")},
                "industry": industry, "points_balance": None, "points_ledger": [], "points_ok": True,
                "points_in_grace": False, "points_grace_until": None}
    if not _see_points:   # 普通员工：余额 / 是否在缓冲期也不给（与积分区留空同口径）
        sub = {k: v for k, v in sub.items() if not str(k).startswith("points")}
    return {"billing": "points", "subscription": sub, "industry": industry,
            "points_balance": points_balance, "points_ledger": points_ledger,
            "points_ok": points_state.get("ok") if points_state else None,
            "points_in_grace": bool(points_state.get("in_grace")) if points_state else False,
            "points_grace_until": points_state.get("grace_until") if points_state else None}


@router.get("/api/dashboard/vip-customers")
async def vip_customers(user: dict[str, Any] = Depends(_biz_viewer)) -> dict[str, Any]:
    """客户身份分级名册 + 分布（新客/老客/VIP/流失·boss/manager）。价格红线正交·无价格列。"""
    from poc_pharma.db import customer_loyalty
    try:
        # 显式带本企业号(Dashboard 无 operator 上下文,多租户中央栈上不带会读穿全租户)
        rows = await customer_loyalty.list_by_loyalty(eid=user.get("enterprise_id"))
    except Exception:  # noqa: BLE001
        rows = []
    dist: dict[str, int] = {"VIP": 0, "老客": 0, "新客": 0, "流失": 0}
    for r in rows:
        dist[r.get("loyalty", "")] = dist.get(r.get("loyalty", ""), 0) + 1
    return {"dist": dist, "customers": rows}


@router.get("/api/dashboard/orders/recent")
async def recent_orders(
    days: int = 30, limit: int = 1000, period: str = "", user: dict[str, Any] = Depends(_biz_viewer),
) -> dict[str, Any]:
    """近期订单清单（经营概览「导出」按钮直读·boss/manager）。

    只出单据级字段（单号/客户/订单总额/状态/日期/销售）——与 summary.recent_orders 同口径只是条数放开；
    价格红线正交：不碰 prices/customer_agreements，无任何单价列。多租户无 eid → tenant_and fail-closed 空集。"""
    from poc_pharma.shared import lockdown as _ld
    if await _ld.is_locked(user.get("enterprise_id")):   # Argus 紧急锁定：订单明细（导出源）暂停·老板也一样
        raise HTTPException(status_code=423, detail=_ld.EXPORT_PAUSED)
    from poc_pharma.shared.tenant import tenant_and
    days = max(1, min(int(days or 30), 366))
    limit = max(1, min(int(limit or 1000), 5000))
    # 概览数据卡「今日成交/本月营收」点开=这张表，口径必须与卡片同一条 SQL（自然日/自然月·date_trunc），不能用「最近 N×24
    # 小时」。
    period = (period or "").strip().lower()
    unit = {"today": "day", "month": "month"}.get(period, "")
    p: list[Any] = [] if unit else [days]
    since = f"date_trunc('{unit}', NOW())" if unit else "now() - ($1 * interval '1 day')"
    ta = tenant_and(user.get("enterprise_id"), p, "o.")
    p.append(limit)
    try:
        async with db_client.get_connection() as conn:
            rows = await conn.fetch(
                "SELECT o.order_id, c.customer_name, o.total_amount, o.status, o.order_date, o.sales_person "
                "FROM orders o JOIN customers c ON c.customer_id = o.customer_id "
                f"WHERE o.order_date >= {since}{ta} "
                f"ORDER BY o.order_date DESC LIMIT ${len(p)}", *p)
    except Exception:  # noqa: BLE001
        rows = []
    totals: dict[str, Any] = {}
    if unit:
        try:
            pt: list[Any] = []
            ta_t = tenant_and(user.get("enterprise_id"), pt, "o.")
            async with db_client.get_connection() as conn:
                agg = await conn.fetchrow(
                    "SELECT COUNT(*) AS cnt, COALESCE(SUM(o.total_amount), 0) AS amt FROM orders o "
                    f"WHERE o.order_date >= {since}{ta_t}", *pt)
            totals = {"total_count": int(agg["cnt"]), "total_amount": float(agg["amt"] or 0)}
        except Exception:  # noqa: BLE001
            totals = {}
    out = [{
        "order_id": r["order_id"], "customer": r["customer_name"],
        "amount": float(r["total_amount"] or 0), "status": r["status"],
        "date": r["order_date"].strftime("%Y-%m-%d %H:%M") if r["order_date"] else "",
        "sales": r["sales_person"] or "",
    } for r in rows]
    return {"days": days, "period": unit and period, "orders": out, "capped": len(out) >= limit, **totals}


@router.get("/api/dashboard/inventory/low-stock")
async def low_stock_list(limit: int = 500, user: dict[str, Any] = Depends(_biz_viewer)) -> dict[str, Any]:
    """低于安全线的产品清单（概览「库存预警」卡/经营提醒条点开=这张表·原来丢给 AI）。

    与概览卡片同一阈值同一条件（stock < LOW_STOCK_THRESHOLD）；只出品名/品类/库存——价格红线正交，无价格列。"""
    from poc_pharma.shared.tenant import tenant_and
    limit = max(1, min(int(limit or 500), 2000))
    p: list[Any] = [LOW_STOCK_THRESHOLD]
    ta = tenant_and(user.get("enterprise_id"), p)
    p.append(limit)
    try:
        async with db_client.get_connection() as conn:
            rows = await conn.fetch(
                "SELECT product_id, product_name, category, stock FROM products "
                f"WHERE stock < $1{ta} ORDER BY stock ASC, product_name LIMIT ${len(p)}", *p)
    except Exception:  # noqa: BLE001
        rows = []
    items = [{"product_id": r["product_id"], "product": r["product_name"], "category": r["category"] or "",
              "stock": int(r["stock"] or 0)} for r in rows]
    return {"threshold": LOW_STOCK_THRESHOLD, "items": items, "capped": len(items) >= limit}


@router.get("/api/dashboard/points-ledger")
async def my_points_ledger(
    limit: int = 500, user: dict[str, Any] = Depends(_biz_viewer),
) -> dict[str, Any]:
    """积分全部流水。

    确定性数据直显——绝不丢给 AI（AI 工具白名单里本就没有积分账本，问了只能诚实拒绝）。
    字段照 recent_ledger 的脱敏口径：时间/增减/余额/原因白名单——只许积分口径，
    绝不带 tokens/模型名/美元（客户可见面铁律）。投射客户端 → 中央账本（有多少给多少）。
    """
    from poc_pharma.shared import points
    eid = user.get("enterprise_id")
    rows: list[dict[str, Any]] = []
    capped = False
    try:
        if points.is_projection_client():
            # 中央账本接口最多回 50 条——绝不能把 50 条包装成「全部流水」让老板对账时以为几百笔消费消失了。capped 标记给前端诚实显示。
            st = await points.fetch_central_points_state()
            rows = (st or {}).get("ledger") or []
            capped = True
        elif eid is not None:
            rows = await points.recent_ledger(int(eid), limit=max(1, min(int(limit or 500), 1000)))
    except Exception:  # noqa: BLE001 - 账本读不到 → 空列表（前端诚实空态），不 500
        rows = []
    return {"ledger": rows, "count": len(rows), "capped": capped}


@router.get("/api/dashboard/usage-series")
async def my_usage_series(
    days: int = 14, user: dict[str, Any] = Depends(_biz_viewer),
) -> dict[str, Any]:
    """本企业近 N 天逐日用量波形（boss/manager）：供企业端动态波形。只回本企业那段。"""
    eid = user.get("enterprise_id")
    if eid is None:
        return {"series": [], "window_days": int(days)}
    from poc_pharma.shared import usage_tracker
    try:
        alls = await usage_tracker.usage_timeseries(int(days))
    except Exception:  # noqa: BLE001
        alls = {}
    # 剥掉原始 token——企业侧永不暴露 token 量（与孪生端点 usage-breakdown 的 _points_only 同口径）。
    # 前端波形只用 calls；token 若留在响应体，老板 F12/接口直取即得=违反厂商专属量红线。
    series = [{"day": p.get("day"), "calls": p.get("calls", 0)}
              for p in alls.get(str(eid), [])]
    return {"series": series, "window_days": int(days)}


@router.get("/api/dashboard/usage-breakdown")
async def my_usage_breakdown(
    days: int = 30, user: dict[str, Any] = Depends(current_user),
) -> dict[str, Any]:
    """老板看本企业「员工效能」：人均 + 按 AI 同事 **积分消耗**（boss/manager 可见）。

    企业侧看的是积分，不是原始 token——这里直接返回 points 并剥掉 tokens，企业侧永不暴露 token 量与模型。
    """
    if user.get("role") not in ("boss", "manager"):
        raise HTTPException(status_code=403, detail="无权访问")
    eid = user.get("enterprise_id")
    if eid is None:
        return {"members": [], "agents": []}
    from poc_pharma.shared import usage_tracker
    try:
        bd = (await usage_tracker.member_agent_usage(days)).get(int(eid), {})
    except Exception:  # noqa: BLE001
        bd = {}

    def _points_only(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        # 积分已按所用模型算好(member_agent_usage 直接带 points)；剥掉原始 tokens——企业侧只看积分。
        return [{k: v for k, v in r.items() if k != "tokens"} for r in rows]

    return {"members": _points_only(bd.get("members", [])),
            "agents": _points_only(bd.get("agents", [])), "window_days": days}


@router.get("/api/dashboard/team-assets")
async def my_team_assets(user: dict[str, Any] = Depends(_biz_viewer)) -> dict[str, Any]:
    """团队资产沉淀（boss/manager 可见）：各类型计数 + 累计复用次数 + 最近资产。

    给老板看「团队用 AI 攒了多少可复用资产、越攒越厚」；Agent 复用走 find_team_assets，与此只读视图无关。
    价格红线正交：本视图只回元数据(类型/标题/计数)，不回资产正文里的任何价格。
    """
    # 曾因表无企业列整页 fail-closed → 迁移 0012 补列后按登录者企业过滤；eid 解析不出（旧 token/vendor）→ 仍旧空，绝不跨企
    # 业露标题/创建人。
    from poc_pharma.db import team_assets
    try:
        return await team_assets.asset_stats(recent_limit=8, eid=user.get("enterprise_id"))
    except Exception:  # noqa: BLE001 库未就绪/连接失败 → 空，不报错
        return {"total": 0, "reused": 0, "by_kind": [], "recent": []}


# ── 进化更新「双审批 + 一键更新」：客户老板侧 ──
# 第1道=厂商在服务方后台把进化项置 published(上架)；第2道=客户老板在这里「一键更新」。计费只按积分：原来的付款门（服务
# 费付到期内才能更新）随服务费取消，更新本身不花积分。
@router.get("/api/dashboard/evolution/available")
async def my_available_evolutions(user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    """客户老板看：已上架、本企业可一键更新的进化 + 已更新列表（boss 专属）。"""
    eid = user.get("enterprise_id")
    if eid is None:
        return {"available": [], "applied": []}
    from poc_pharma.shared import evolution
    try:
        return await evolution.available_for_enterprise(int(eid))
    except Exception:  # noqa: BLE001
        return {"available": [], "applied": []}


@router.post("/api/dashboard/evolution/apply")
async def apply_evolution(
    body: EvolutionApplyBody, user: dict[str, Any] = Depends(_boss_only),
) -> dict[str, Any]:
    """客户老板「一键更新」：厂商已上架(published) 才能更新。幂等。无付款门。"""
    eid = user.get("enterprise_id")
    if eid is None:
        raise HTTPException(status_code=400, detail="无企业归属，无法更新")
    item_id = int(body.item_id or 0)
    if not item_id:
        raise HTTPException(status_code=400, detail="缺 item_id")
    from poc_pharma.shared import evolution
    r = await evolution.apply_for_enterprise(int(eid), item_id, applied_by=str(user.get("account", "")))
    if r.get("error"):
        raise HTTPException(status_code=400, detail=r["error"])
    return r


# ── 历史会话：永久底账可查。权限=老板看全企业 / 其余（含经理·4 收窄）只看自己（按账号·open_id 兜底）──
@router.get("/api/dashboard/conversations")
async def list_history(
    days: int = 90, agent: str | None = None, limit: int = 50, offset: int = 0,
    user: dict[str, Any] = Depends(current_user),
) -> dict[str, Any]:
    """列历史会话（任意登录用户；老板看全企业，员工只看自己）。标题已解密。"""
    from poc_pharma.db import conversation_store
    try:
        rows = await conversation_store.list_conversations(
            role=str(user.get("role", "default")), open_id=str(user.get("open_id", "") or ""),
            enterprise_id=user.get("enterprise_id"), days=int(days), agent=agent,
            limit=min(int(limit), 200), offset=max(int(offset), 0),
            user_id=user.get("user_id"))   # 按账号认本人/认老板（没绑飞书也看得到自己的）
    except Exception:  # noqa: BLE001 库未就绪 → 空
        rows = []
    return {"conversations": rows}


@router.get("/api/dashboard/conversations/{conv_id}")
async def get_history_one(
    conv_id: int, user: dict[str, Any] = Depends(current_user),
) -> dict[str, Any]:
    """看一次会话全文（解密）。无权/不存在 → 404。"""
    from poc_pharma.db import conversation_store
    conv = await conversation_store.get_conversation(
        int(conv_id), role=str(user.get("role", "default")),
        open_id=str(user.get("open_id", "") or ""), enterprise_id=user.get("enterprise_id"),
        user_id=user.get("user_id"))
    if conv is None:
        raise HTTPException(status_code=404, detail="会话不存在或无权查看")
    return conv


@router.delete("/api/dashboard/conversations/{conv_id}")
async def delete_history_one(
    conv_id: int, user: dict[str, Any] = Depends(_boss_only),
) -> dict[str, Any]:
    """PIPL 硬删一次会话（boss 专属）。"""
    from poc_pharma.db import conversation_store
    ok = await conversation_store.delete_conversation(int(conv_id), enterprise_id=user.get("enterprise_id"))
    return {"ok": ok}


@router.get("/api/dashboard/history-settings")
async def get_history_settings(user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    """老板看本企业留存设置（保留天数/可见范围/归档阈值）+ 会话是否真在加密（加固·可见性）。"""
    from poc_pharma.db import conversation_store
    from poc_pharma.shared import field_crypto
    s = await conversation_store.get_settings(user.get("enterprise_id"))
    s["encryption_on"] = field_crypto.encryption_on()   # 加固：让老板一眼看出有没有真加密
    return s


@router.post("/api/dashboard/history-settings")
async def set_history_settings(
    body: HistorySettingsBody, user: dict[str, Any] = Depends(_boss_only_stepup),
) -> dict[str, Any]:
    """老板改本企业留存设置（保留天数 0=永久）。保留天数改短会让历史会话被定时清掉＝高危，先再验身。"""
    eid = user.get("enterprise_id")
    if eid is None:
        raise HTTPException(status_code=400, detail="无企业归属")
    from poc_pharma.db import conversation_store
    return await conversation_store.set_settings(
        int(eid),
        convo_retention_days=body.convo_retention_days,
        history_visibility=body.history_visibility,
        archive_after_days=body.archive_after_days)


# ── 整理记忆 L6（老板一键归纳旧对话·像 /compact·只归纳不删）──
@router.post("/api/dashboard/memory/compact")
async def compact_memory(
    body: MemoryCompactBody = MemoryCompactBody(), user: dict[str, Any] = Depends(_boss_only),
) -> dict[str, Any]:
    """老板一键「整理记忆」：把旧对话归纳成要点（原文保留）。返回本次归纳结果。"""
    from poc_pharma.shared import memory_digest
    days = body.older_than_days
    return await memory_digest.compact_old(
        user.get("enterprise_id"),
        older_than_days=int(days) if days is not None else None,
        created_by=str(user.get("account", "")))


@router.get("/api/dashboard/memory/digests")
async def list_memory_digests(user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    """老板看已生成的记忆归纳摘要。"""
    from poc_pharma.shared import memory_digest
    try:
        return {"digests": await memory_digest.list_digests(user.get("enterprise_id"))}
    except Exception:  # noqa: BLE001 库未就绪 → 空
        return {"digests": []}


# ── 经验沉淀引擎 L?（读成交/流失→洞察→确认沉淀进经验库+团队资产）──
def _split_records(body: dict[str, Any], list_key: str, text_key: str) -> list[str]:
    """优先取数组；否则把文本按空行切成多条记录。"""
    arr = body.get(list_key)
    if isinstance(arr, list):
        return [str(x) for x in arr if str(x or "").strip()]
    txt = str(body.get(text_key, "") or "")
    return [seg.strip() for seg in txt.split("\n\n") if seg.strip()]


@router.post("/api/dashboard/experience/analyze")
async def experience_analyze(
    body: ExperienceAnalyzeBody, user: dict[str, Any] = Depends(_boss_only),
) -> dict[str, Any]:
    """提炼经验：①手动粘贴成交/流失记录 ②source=history 自动从会话历史拉语料。生成 draft 待确认。

    计费只按积分：原来的买断门取消，换积分闸；并补钉计费上下文——原来这里漏了，提炼那次模型调用 operator / chat_id 双空：
    单租户按后台任务扣、**托管（多租户中央）一分没扣**。"""
    await _points_gate(user)
    _set_billing_ctx(user)
    from poc_pharma.shared import experience_engine
    eid, acc = user.get("enterprise_id"), str(user.get("account", ""))
    if str(body.source) == "history":
        return await experience_engine.analyze_from_history(
            eid, days=int(body.days or 90), limit=int(body.limit or 200),
            agent=(body.agent or None), created_by=acc)
    _raw = body.model_dump()
    won = _split_records(_raw, "won_records", "won_text")
    lost = _split_records(_raw, "lost_records", "lost_text")
    return await experience_engine.analyze(won, lost, enterprise_id=eid, created_by=acc)


@router.get("/api/dashboard/experience/reports")
async def experience_reports(user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    from poc_pharma.shared import experience_engine
    try:
        return {"reports": await experience_engine.list_reports(user.get("enterprise_id"))}
    except Exception:  # noqa: BLE001
        return {"reports": []}


@router.get("/api/dashboard/experience/reports/{report_id}")
async def experience_report_one(
    report_id: int, user: dict[str, Any] = Depends(_boss_only),
) -> dict[str, Any]:
    from poc_pharma.shared import experience_engine
    rep = await experience_engine.get_report(int(report_id), enterprise_id=user.get("enterprise_id"))
    if rep is None:
        raise HTTPException(status_code=404, detail="报告不存在或无权查看")
    return rep


@router.post("/api/dashboard/experience/reports/{report_id}/confirm")
async def experience_confirm(
    report_id: int, user: dict[str, Any] = Depends(_boss_only),
) -> dict[str, Any]:
    """确认沉淀：报告进经验知识库 + 条目进团队资产（Agent 可检索复用）。"""
    from poc_pharma.shared import experience_engine
    r = await experience_engine.confirm_report(
        int(report_id), enterprise_id=user.get("enterprise_id"),
        confirmed_by=str(user.get("account", "")))
    if r.get("error"):
        raise HTTPException(status_code=400, detail=r["error"])
    return r


@router.post("/api/dashboard/experience/reports/{report_id}/items")
async def experience_update_items(
    report_id: int, body: ExperienceItemsBody, user: dict[str, Any] = Depends(_boss_only),
) -> dict[str, Any]:
    """收件箱三键之二「改一下再入」(KB2.0 核实补漏 G2):改存疑条目后保存,再确认沉淀。"""
    from poc_pharma.shared import experience_engine
    r = await experience_engine.update_report_items(
        int(report_id), body.items or [], enterprise_id=user.get("enterprise_id"))
    if r.get("error"):
        raise HTTPException(status_code=400, detail=r["error"])
    return r


@router.post("/api/dashboard/kb/restore-source")
async def kb_restore_source(
    body: KbRestoreSourceBody, user: dict[str, Any] = Depends(_boss_only),
) -> dict[str, Any]:
    """遗忘分区捞回(KB2.0 核实补漏 G3):被取代误判的旧资料一键恢复正常检索(老板界面通道)。"""
    from poc_pharma.shared import kb_supersession
    sc = await _kb_scope(body.model_dump(), user)
    await _deny_shared_scope_write(sc, user)   # 多租户下托管企业不许改中央对外客服库
    name = str(body.source_name).strip()
    if not name:
        raise HTTPException(status_code=400, detail="缺少 source_name")
    return await kb_supersession.restore_source(sc, name)


# ── 主题页（Dashboard 补全批·四轮核查最大盲区）────────────────────
# 后端 topic_pages 一直在跑（每产品/政策蒸馏一页·检索先读页），但老板此前完全看不到
# AI 编了哪些页、内容对不对。补齐三件：列表 / 看内容 / 处置（标记失效·立即重蒸·删除）。


@router.get("/api/dashboard/kb/topic-pages")
async def kb_topic_pages(
    scope: str = "", user: dict[str, Any] = Depends(_boss_only),
) -> dict[str, Any]:
    """主题页列表（老板）：主题名/质量标记/来源资料/更新时间/字数。"""
    from poc_pharma.shared import topic_pages
    sc = await _kb_scope(scope, user)
    try:
        rows = await topic_pages.list_pages(sc)
    except Exception:  # noqa: BLE001 - 表未建/库未就绪 → 诚实空态
        rows = []
    return {"scope": sc, "pages": rows}


@router.get("/api/dashboard/kb/topic-pages/content")
async def kb_topic_page_content(
    scope: str = "", topic: str = "", user: dict[str, Any] = Depends(_boss_only),
) -> dict[str, Any]:
    """读单个主题页全文（老板审阅 AI 编的页写得对不对）。"""
    if not topic.strip():
        raise HTTPException(status_code=400, detail="缺主题名")
    sc = await _kb_scope(scope, user)
    try:
        async with db_client.get_connection() as conn:
            row = await conn.fetchrow(
                "SELECT topic, content, quality, source_names, updated_at "
                "FROM kb_topic_pages WHERE chat_id=$1 AND topic=$2", sc, topic.strip()[:200])
    except Exception:  # noqa: BLE001
        row = None
    if not row:
        raise HTTPException(status_code=404, detail="没有这个主题页")
    return {"topic": row["topic"], "content": row["content"], "quality": row["quality"],
            "source_names": row["source_names"],
            "updated_at": row["updated_at"].isoformat() if row["updated_at"] else None}


@router.post("/api/dashboard/kb/topic-pages/action")
async def kb_topic_page_action(
    body: TopicPageActionBody, user: dict[str, Any] = Depends(_boss_only),
) -> dict[str, Any]:
    """处置主题页：mark_poor=标记失效（检索回退原始资料）/ distill=立即重蒸（真调 LLM）/ delete=删除。"""
    from poc_pharma.shared import topic_pages
    sc = await _kb_scope(body.model_dump(), user)
    topic = str(body.topic).strip()
    action = str(body.action).strip()
    if not topic:
        raise HTTPException(status_code=400, detail="缺主题名")
    await _deny_shared_scope_write(sc, user)   # 标失效/重蒸/删除都改中央对外客服库 → 多租户拒
    if action == "delete":
        await _stepup_if_multi_tenant(user)   # 多租户下仍允许的知识库删除 → 要再验身
    # 查看/标记失效/删除=管理已生成的页，不产新内容 → 不设门。**distill=真调 LLM 产新页**：计费只按积分——所有企业都能重蒸，
    # 按积分扣；过积分闸（与「过一遍/进化」同一道），积分用尽/透支封顶照拦。
    if action == "mark_poor":
        return await topic_pages.mark_poor(sc, topic)
    if action == "delete":
        return await topic_pages.delete_page(sc, topic)
    if action == "distill":
        await _points_gate(user)
        _set_billing_ctx(user)   # 计费归因：重蒸消耗记到本企业（同「过一遍/进化」口径）
        r = await topic_pages.distill_topic(sc, topic)
        if r.get("error"):
            raise HTTPException(status_code=400, detail=r["error"])
        return r
    raise HTTPException(status_code=400, detail="action 应为 mark_poor / distill / delete")


# ── 客户数据一键导出（Dashboard 补全批·兑现「已沉淀资产永远归客户」铁律）──────


@router.get("/api/dashboard/export-all")
async def export_all_data(user: dict[str, Any] = Depends(_boss_only_stepup)) -> Any:
    """打包带走：知识库资料（有原件给原件·没原件给切片拼回的文本）+ 自动记忆 + 经验沉淀 + 主题页。

    诚实边界：切片拼回的文本因切片重叠可能有少量重复句（README 里写明）；
    台账数据在客户自己的飞书多维表格里，本就归客户、无需在此导出。

    内存纪律（三路审计同抓）：原件**逐件取、落盘压缩**，压缩丢线程池——绝不整库 fetch 进内存（main 是 900m 容器且与飞书
    webhook 同进程，整库 BytesIO=OOM+事件循环停摆，与第 8/10 轮审计实测 137 同型）。zip 写在磁盘临时文件，发完后台自动
    清理。

    整库带走＝高危，要先再验身（10 分钟窗·与权限开关/团队管理同口径）。
    """
    # Argus 紧急锁定：锁定期间数据导出暂停（老板也一样·解锁后再导）
    from poc_pharma.shared import lockdown as _ld
    if await _ld.is_locked(user.get("enterprise_id")):
        raise HTTPException(status_code=423, detail=_ld.EXPORT_PAUSED)
    # 安全巡检 S3：整库导出是合法的（数据归客户），但短时间反复导出=异常批量读取 → 计数+限流+告警
    from poc_pharma.shared import abuse_guard
    _acct = str(user.get("account", "") or user.get("user_id", "") or "")
    if await abuse_guard.over_limit("export_bulk", account=_acct):
        raise HTTPException(status_code=429, detail="导出太频繁了，请稍后再试")
    await abuse_guard.note("export_bulk", account=_acct, eid=user.get("enterprise_id"))   # 带企业号：Argus 多租户下只算本企业
    import asyncio as _aio
    import json as _json
    import os as _os
    import tempfile as _tmp
    import zipfile

    from fastapi.responses import FileResponse
    from starlette.background import BackgroundTask
    sc = await _kb_scope("", user)
    eid = user.get("enterprise_id")
    counts = {"originals": 0, "texts": 0, "memories": 0, "experience": 0, "topics": 0}

    def _safe(name: str) -> str:
        return "".join(c for c in name if c not in '\\/:*?"<>|').strip()[:120] or "未命名"

    tmp = _tmp.NamedTemporaryFile(suffix=".zip", delete=False)
    tmp_path = tmp.name
    tmp.close()
    try:
        with zipfile.ZipFile(tmp_path, "w", zipfile.ZIP_DEFLATED) as z:
            async def _put(path: str, data: Any) -> None:
                await _aio.to_thread(z.writestr, path, data)

            # 1) 知识库：原件优先（先取名单，再逐件取字节——单件峰值≤50MB，绝不整库进内存）
            try:
                await _kb_orig_ddl()
                orig_names: set[str] = set()
                async with db_client.get_connection() as conn:
                    names = await conn.fetch(
                        "SELECT source_name FROM kb_originals WHERE chat_id=$1", sc)
                for nrow in names:
                    nm = nrow["source_name"]
                    async with db_client.get_connection() as conn:
                        blob = await conn.fetchval(
                            "SELECT bytes FROM kb_originals WHERE chat_id=$1 AND source_name=$2 "
                            "LIMIT 1", sc, nm)
                    if blob is None:
                        continue
                    orig_names.add(nm)
                    await _put(f"知识库/原件/{_safe(nm)}", bytes(blob))
                    counts["originals"] += 1
                async with db_client.get_connection() as conn:
                    tnames = await conn.fetch(
                        "SELECT DISTINCT source_name FROM kb_chunks WHERE chat_id=$1", sc)
                for nrow in tnames:
                    nm = nrow["source_name"]
                    if nm in orig_names:
                        continue
                    async with db_client.get_connection() as conn:
                        full = await conn.fetchval(
                            "SELECT string_agg(text, E'\\n' ORDER BY chunk_idx) "
                            "FROM kb_chunks WHERE chat_id=$1 AND source_name=$2", sc, nm)
                    await _put(f"知识库/文本/{_safe(nm)}.txt", full or "")
                    counts["texts"] += 1
            except Exception:  # noqa: BLE001 - 库未就绪 → 该部分缺席（README 如实说）
                pass
            # 2) 自动记忆
            try:
                from poc_pharma.shared import auto_memory
                mems = await auto_memory.list_memories(eid)
                if mems:
                    await _put("自动记忆.json",
                               _json.dumps(mems, ensure_ascii=False, indent=1, default=str))
                    counts["memories"] = len(mems)
            except Exception:  # noqa: BLE001
                pass
            # 2a) 同事相处习惯（公司级·员工的个人级不进企业导出——与自动记忆同口径）
            try:
                from poc_pharma.shared import colleague_habits as _chab
                habs = await _chab.export_company(eid)
                if habs:
                    await _put("同事相处习惯.json",
                               _json.dumps(habs, ensure_ascii=False, indent=1, default=str))
            except Exception:  # noqa: BLE001
                pass
            # 2b) 成员个人资料（含个人指令=个人数据随企业导出·头像字节不进导出）
            try:
                from poc_pharma.shared import user_profile as _up
                profs = await _up.export_rows(eid)
                if profs:
                    await _put("成员个人资料.json",
                               _json.dumps(profs, ensure_ascii=False, indent=1, default=str))
            except Exception:  # noqa: BLE001
                pass
            # 3) 经验沉淀（已确认的报告）
            try:
                from poc_pharma.shared import experience_engine
                reps = await experience_engine.list_reports(enterprise_id=eid, limit=500)
                if reps:
                    await _put("经验沉淀.json",
                               _json.dumps(reps, ensure_ascii=False, indent=1, default=str))
                    counts["experience"] = len(reps)
            except Exception:  # noqa: BLE001
                pass
            # 4) 主题页
            try:
                async with db_client.get_connection() as conn:
                    tps = await conn.fetch(
                        "SELECT topic, content FROM kb_topic_pages WHERE chat_id=$1", sc)
                for r in tps:
                    await _put(f"主题页/{_safe(r['topic'])}.md", r["content"] or "")
                    counts["topics"] += 1
            except Exception:  # noqa: BLE001
                pass
            await _put("README.txt",
                       "Lucia 数据导出（您的沉淀资产永远归您所有）\n"
                       f"知识库原件 {counts['originals']} 份；文本版 {counts['texts']} 份"
                       "（早期入库未留原件的资料以切片拼回的文本导出，段落间可能有少量重叠句）；\n"
                       f"自动记忆 {counts['memories']} 条；经验沉淀报告 {counts['experience']} 份；"
                       f"主题页 {counts['topics']} 页。\n"
                       "业务台账在您企业自己的飞书多维表格里，本就归您、随时可看可导。\n")
    except Exception:
        try:
            _os.unlink(tmp_path)
        except OSError:
            pass
        raise
    from datetime import date
    return FileResponse(
        tmp_path, media_type="application/zip",
        headers={"Content-Disposition":
                 f"attachment; filename=lucia-export-{date.today().isoformat()}.zip"},
        background=BackgroundTask(lambda: _os.path.exists(tmp_path) and _os.unlink(tmp_path)))


@router.delete("/api/dashboard/experience/reports/{report_id}")
async def experience_delete(
    report_id: int, user: dict[str, Any] = Depends(_boss_only),
) -> dict[str, Any]:
    from poc_pharma.shared import experience_engine
    ok = await experience_engine.delete_report(int(report_id), enterprise_id=user.get("enterprise_id"))
    return {"ok": ok}


@router.get("/api/dashboard/weekly-brief")
async def weekly_brief(user: dict[str, Any] = Depends(_biz_viewer)) -> dict[str, Any]:
    """AI 本周小结真生成(KB2.0·消灭假数据):Atlas 基于真实经营数据每周真写一段。

    原状=真数字+写死模板话术(半假·"每周一更新"也不准)。改法:
    - **懒生成+周缓存**(打开页面才生成一次=消耗跟着老板动作走·同一周内命中缓存零消耗);
    - 失败/没配 LLM → text 空 → 前端回落原模板(最坏=和今天一样,不更差)。"""
    import asyncio
    import datetime as _dt
    import json as _json
    eid = user.get("enterprise_id")
    wk = _dt.date.today().isocalendar()
    cache_key = f"weekly_brief:{eid or 0}:{wk.year}w{wk.week}"
    # 打开页面就会触发生成 → 积分用尽时安静回空（前端回落模板）、不弹 402；生成那次记到本企业
    if not await _points_ok(user):
        return {"text": "", "cached": False}
    _set_billing_ctx(user)
    r = None
    try:
        r = await webauth._get_redis()
        cached = await r.get(cache_key)
        if cached:
            return {"text": cached.decode() if isinstance(cached, bytes) else str(cached),
                    "cached": True}
    except Exception:  # noqa: BLE001 缓存不可用→现生成
        pass
    try:
        async with db_client.get_connection() as conn:
            snap = await fetch_dashboard_summary(conn)
        from poc_pharma.agents.cockpit.capabilities.financial_report import (
            generate_financial_report,
        )
        fin = await generate_financial_report(30, eid=user.get("enterprise_id"))
        nums = {"今日成交单数": (snap.get("snapshot") or {}).get("orders_today_count"),
                "本月营收": (snap.get("snapshot") or {}).get("revenue_mtd"),
                "客户总数": (snap.get("snapshot") or {}).get("customers_total"),
                "VIP客户": (snap.get("snapshot") or {}).get("customers_vip"),
                "低库存品类数": (snap.get("snapshot") or {}).get("low_stock_count"),
                "近30天回款率": fin.get("collection_rate"), "近30天订单": fin.get("orders")}
        # 本周新出现、还开着的经营提醒标题（确定性算出的·关着 / 没有 = 不加这一项·与原来逐字节一样）
        try:
            from poc_pharma.shared import insights as _ins
            _lines = await _ins.weekly_lines(eid)
            if _lines:
                nums["本周经营提醒"] = _lines
        except Exception:  # noqa: BLE001
            pass
        from poc_pharma.shared.llm_client import AsyncAnthropic
        from poc_pharma.shared.model_registry import default_model, effective_model
        client = AsyncAnthropic(internal=True)
        resp = await asyncio.wait_for(client.messages.create(
            model=effective_model(default_model()), max_tokens=400,
            system=content_text("dispatch.weekly_brief_sys"),
            messages=[{"role": "user", "content": _json.dumps(nums, ensure_ascii=False)}]),
            timeout=25)
        from poc_pharma.shared.llm_cache import log_cache_usage
        log_cache_usage(resp, "weekly_brief")
        text = "".join(getattr(b, "text", "") for b in resp.content
                       if getattr(b, "type", "") == "text").strip()[:600]
        if text and r is not None:
            try:
                await r.set(cache_key, text, ex=8 * 86400)   # 周缓存(8天兜跨周)
            except Exception:  # noqa: BLE001
                pass
        return {"text": text, "cached": False}
    except Exception:  # noqa: BLE001 生成失败→空(前端回落模板·不更差)
        return {"text": "", "cached": False}


@router.post("/api/dashboard/experience/extract-file")
async def experience_extract_file(
    files: list[UploadFile] = File(...), user: dict[str, Any] = Depends(_boss_only),
) -> dict[str, Any]:
    """经验录入多模态(KB2.0残余·不光打字·文件/图片/截图/音视频都收)。

    只提取文本回给前端填进成交/流失框——**老板看过再提炼**(人在环里);
    识别不了/没把握的如实报 notes,绝不静默吞。复用 KB 同一根识别管道(一处保证一处测)。"""
    import asyncio

    from poc_pharma.feishu.ingest import _IMAGE_EXTS as _IMG_EXTS
    from poc_pharma.shared import kb_media
    from poc_pharma.shared.ocr import extract_with_ocr
    out: list[dict[str, Any]] = []
    # 普查#9：原来 `files[:10]` 裸切片——docstring 写着「绝不静默吞」，第 11 份却连循环体都没进。超出的逐份如实回。
    for _drop in list(files or [])[_EXPERIENCE_MAX_FILES:]:
        out.append({"name": getattr(_drop, "filename", "") or "文件", "text": "",
                    "notes": [f"本次未处理（一次最多 {_EXPERIENCE_MAX_FILES} 份）——请分批再传"]})
    for f in (files or [])[:_EXPERIENCE_MAX_FILES]:
        name = str(f.filename or "文件")
        try:
            if kb_media.is_media(name):
                _p, _n0, _err = await _spill_upload(f, _media_cap())   # 落盘再转，绝不整份进内存
                if _err:
                    out.append({"name": name, "text": "", "notes": [_err]})
                    continue
                try:
                    text, notes = await kb_media.media_to_text_path(name, _p)
                finally:
                    try:
                        os.remove(_p)
                    except OSError:
                        pass
            else:
                raw = await f.read(_DOC_CAP + 1)
                if len(raw) > _DOC_CAP:
                    out.append({"name": name, "text": "", "notes": ["文件过大，请压缩后再传"]})
                    continue
                # OCR/文档解析是 CPU 重活,必须丢线程池——同步跑会堵住事件循环,整台 main 停止响应(飞书 bot 全停+watchdog 判死), 已踩过一
                # 次。第13轮红④同型：docx/xlsx/txt/csv 原来只走 OCR(只认 pdf/图片)→ 半静默产零。
                _ext = os.path.splitext(name)[1].lower()
                if _ext == ".pdf" or _ext in _IMG_EXTS:
                    text, notes = await asyncio.to_thread(extract_with_ocr, name, raw)
                else:
                    from poc_pharma.feishu.ingest import extract_document_text as _ext_doc
                    text, notes = await asyncio.to_thread(_ext_doc, name, raw)
                if not (text or "").strip() and not notes:
                    notes = ["该格式没能读出文字（暂不支持或内容为空）——请转成 PDF/图片/文字/Excel 再传"]
            text = (text or "")[:5000]
            # 注入防护(防线4·审计补漏):上传件是外部不可信文本,提取出的文字会被老板贴进
            # 提炼框 → 直达 LLM。判恶意 → 中和后再回填(老板看到的也是中和后的)。
            try:
                from poc_pharma.shared import injection_guard
                from poc_pharma.shared.feature_flags import ff
                _v = await injection_guard.inspect(text, source="upload:experience")
                if _v.blocked() and ff("INJECTION_GUARD") and injection_guard.enforce_for("upload"):
                    text = injection_guard.neutralize(text)
                    notes.append("内容含疑似指令注入话术，已中和后回填")
            except Exception:  # noqa: BLE001
                pass
            out.append({"name": name, "text": text, "notes": notes})
        except Exception as exc:  # noqa: BLE001 单文件失败如实报,不吞
            print(f"[extract] {name} 提取失败: {type(exc).__name__}")
            out.append({"name": name, "text": "", "notes": ["提取失败——文件可能损坏或格式不支持，请转存后重试"]})
    return {"files": out}


# ── 「过一遍/进化」按键(KB2.0·定案v2)──
# 计费只按积分；换成积分闸——原来买断门顺带挡住了「没付费的企业在积分耗尽后还能直跑这些端点」，放开后必须补上，透支封顶
# 不能因为拆付费档位而松掉。
_POINTS_EXHAUSTED_MSG = "本企业 AI 额度（积分）已用尽，请到「我的积分」充值或输入激活码后继续使用。"


async def _points_ok(user: dict[str, Any]) -> bool:
    """本企业积分还能不能用（_points_gate 的不抛版本·给打开页面就会触发的后台生成用：用尽时安静跳过、不弹 402）。

    判定唯一在 points.points_state（与 /ask 的 service_base._blocked_by_points 同一口径）；投射客户机
    由中央网关 402 兜（server-authoritative·本地库是幽灵钱包不拿来拦人）；查不到企业 / 任何异常 → 放行
    （fail-open·绝不因积分逻辑误伤）。"""
    eid = user.get("enterprise_id")
    if eid is None:
        return True
    try:
        from poc_pharma.shared import points
        if points.is_projection_client():
            return True
        st = await points.points_state(int(eid))
    except Exception:  # noqa: BLE001
        return True
    return st.get("ok", True) is not False


async def _points_gate(user: dict[str, Any]) -> None:
    """积分闸：积分用尽且缓冲已过 / 欠过透支上限 → 402（X-QK-402: points·前端不弹全屏拦截）。402 不是 403：这是「没钱了」不是
    「没开通」，前端按积分不足提示。判定见 _points_ok。main 进程里直接跑模型的端点统一挂这道闸（翻译 / 对话中枢多任务
    / 周报 /资料向导 / 红线识别 / 知识库自测 / 简历筛选三处）——托管企业硬停后原来这些端点照跑照烧。"""
    if not await _points_ok(user):
        raise HTTPException(status_code=402, detail=_POINTS_EXHAUSTED_MSG,
                            headers={"X-QK-402": "points"})


async def _universal_scan(name: str, raw: bytes | None, source: str, user: dict[str, Any],
                          path: str | None = None) -> dict[str, Any]:
    """上传入口先查毒（统一读取层 universal_reader.scan_first·永不抛）。"""
    from poc_pharma.shared import universal_reader
    return await universal_reader.scan_first(name, raw, path=path, source=source,
                                             enterprise_id=user.get("enterprise_id"), user_id=user.get("user_id"))


async def _scan_or_422(name: str, raw: bytes | None, source: str, user: dict[str, Any],
                       path: str | None = None) -> dict[str, Any]:
    """单据识别 / 线下面谈录音 / 以图搜图 / 拍照认商品 / 现场照片检查 / 进销存预览 / 电商导入 / 对账导入这几个上传接口读完文
    件、识别之前先查毒——拦下 → 422 + 拦下时那句话（调用方不再识别、不留存）；查毒没配照原逻辑（「未启用查毒」不拦）。
    大文件给 path（按路径扫·指纹与结构检查在线程里·file_guard 同口径）。"""
    scan = await _universal_scan(name, raw, source, user, path=path)
    if scan.get("blocked"):
        from poc_pharma.shared import file_guard
        raise HTTPException(status_code=422, detail=str(scan.get("message") or file_guard.MSG["suspicious"]))
    return scan


def _set_billing_ctx(user: dict[str, Any]) -> None:
    """进程内直接跑 LLM 的端点（过一遍/进化/深研）把计费上下文钉到本企业。

    这些调用不经 /ask，operator 与 chat_id 双空 → tokens 全落「未归属」，服务方后台的按企业花费看不到这笔钱。operator
    有 open_id 用 open_id（可到人）；chat_id 设 dash:{eid} 兜底归企业（usage_tracker._dash_eid 同口径）。失败静默。
    """
    try:
        from poc_pharma.shared import operator_context
        from poc_pharma.shared.kb_tool import current_chat_id
        op = str(user.get("open_id", "") or "")
        if op:
            operator_context.current_operator.set(op)
        eid = user.get("enterprise_id")
        if eid is not None:
            # 开放接口调用已经钉了本企业的接口系统会话（dash:{企业}:{账号}:sys:api…·积分明细记「开放接口」）——同一企业时保留它（企
            # 业与扣分口径一样·只是用途写对）；其余一律照原来钉 dash:{企业}:sys
            cur = str(current_chat_id.get("") or "")
            if not (cur.startswith(f"dash:{int(eid)}:") and ":sys:api" in cur):
                current_chat_id.set(f"dash:{int(eid)}:sys")
    except Exception:  # noqa: BLE001
        pass


@router.post("/api/dashboard/evolution/sweep")
async def evolution_sweep(
    body: EvolutionSweepBody = EvolutionSweepBody(), user: dict[str, Any] = Depends(_boss_only),
) -> dict[str, Any]:
    """「过一遍」:estimate=true 只预告积分;否则提炼近期对话→三轮审核→拆储备/收件箱。"""
    from poc_pharma.shared import deposit_review
    days = int(body.days or 7)
    if body.estimate:   # 只预告、不调模型 → 不过积分闸（积分用尽的老板也能看要花多少）
        return await deposit_review.estimate(user.get("enterprise_id"), days=days)
    await _points_gate(user)
    _set_billing_ctx(user)
    r = await deposit_review.sweep(
        user.get("enterprise_id"), days=days, created_by=str(user.get("account", "")))
    if isinstance(r, dict) and r.get("error"):
        raise HTTPException(status_code=400, detail=r["error"])
    return r


@router.get("/api/dashboard/evolution/reserve")
async def evolution_reserve(user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    """储备/收件箱计数(「进化」按钮亮灯 + App 顶栏弹窗提醒)。计数不设门控(数字无内容)。"""
    from poc_pharma.shared import deposit_review
    return await deposit_review.reserve_status(user.get("enterprise_id"))


@router.post("/api/dashboard/evolution/evolve")
async def evolution_evolve(user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    """「进化」:储备≥1 即可按(不设门槛)→一键吸收全部储备→返回进化报告。"""
    await _points_gate(user)
    _set_billing_ctx(user)
    from poc_pharma.shared import deposit_review
    r = await deposit_review.evolve_all(
        user.get("enterprise_id"), confirmed_by=str(user.get("account", "")))
    if r.get("error"):
        raise HTTPException(status_code=400, detail=r["error"])
    return r


# ── 建库向导（喂资料→AI分类+抽FAQ+标密级→确认入库）──
@router.post("/api/dashboard/kb/wizard/propose")
async def kb_wizard_propose(
    body: KbWizardProposeBody, user: dict[str, Any] = Depends(_boss_only),
) -> dict[str, Any]:
    """提交资料让 AI 自动分类(生成预览·待确认)。docs=[{name,text}] 或 source=folder 扫部署文件夹。"""
    from poc_pharma.shared import kb_wizard
    await _points_gate(user)   # 分类那次模型调用先过积分闸、记到本企业
    _set_billing_ctx(user)
    if str(body.source) == "folder":
        # 部署文件夹在中央这台机器上（全体企业共用）→ 多租户下托管企业不许扫（顺带）
        await _deny_on_multi_tenant("从部署文件夹建库")
        docs = kb_wizard.scan_folder(body.path or None)
        if not docs:
            return {"error": "部署文件夹里没找到可读资料（.txt/.md/.csv）"}
    else:
        docs = body.docs
        if not isinstance(docs, list):
            docs = [{"name": str(body.name or "粘贴资料"), "text": str(body.text or "")}]
    return await kb_wizard.propose(
        docs, enterprise_id=user.get("enterprise_id"), created_by=str(user.get("account", "")))


@router.get("/api/dashboard/kb/wizard/jobs")
async def kb_wizard_jobs(user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    from poc_pharma.shared import kb_wizard
    try:
        return {"jobs": await kb_wizard.list_jobs(user.get("enterprise_id"))}
    except Exception:  # noqa: BLE001
        return {"jobs": []}


@router.get("/api/dashboard/kb/wizard/jobs/{job_id}")
async def kb_wizard_job_one(
    job_id: int, user: dict[str, Any] = Depends(_boss_only),
) -> dict[str, Any]:
    from poc_pharma.shared import kb_wizard
    j = await kb_wizard.get_job(int(job_id), enterprise_id=user.get("enterprise_id"))
    if j is None:
        raise HTTPException(status_code=404, detail="任务不存在或无权查看")
    return j


@router.post("/api/dashboard/kb/wizard/jobs/{job_id}/confirm")
async def kb_wizard_confirm(
    job_id: int, body: KbWizardConfirmBody = KbWizardConfirmBody(),
    user: dict[str, Any] = Depends(_boss_only),
) -> dict[str, Any]:
    """确认入库：对外→concierge_kb / 对内→internal + FAQ 进团队资产；机密/业务/人设不入。

    中央多租户：对外库是中央自己的公网客服库 → 托管企业的「对外公开」资料不入库、逐份如实报「由服务商统一管理」；「对
    内」落本企业内部库（internal:{eid}·原来落裸 internal＝没人读得到）。中央自家企业：公网客服库就是它自己的 → 「对外
    公开」照常入库（没配 CENTRAL_HOME_ENTERPRISE_ID → 照旧不入）。"""
    from poc_pharma.shared import kb_wizard, tenant
    _kw: dict[str, Any] = {}
    if await tenant.is_multi_tenant():
        _kw = {"allow_public": tenant.is_home(user.get("enterprise_id")),
               "internal_scope": await _kb_scope("", user)}
    r = await kb_wizard.confirm(
        int(job_id), enterprise_id=user.get("enterprise_id"),
        decisions=body.decisions, confirmed_by=str(user.get("account", "")), **_kw)
    if r.get("error"):
        raise HTTPException(status_code=400, detail=r["error"])
    return r


@router.delete("/api/dashboard/kb/wizard/jobs/{job_id}")
async def kb_wizard_delete(
    job_id: int, user: dict[str, Any] = Depends(_boss_only),
) -> dict[str, Any]:
    from poc_pharma.shared import kb_wizard
    return {"ok": await kb_wizard.delete_job(int(job_id), enterprise_id=user.get("enterprise_id"))}


# ── 财务报表（营收/回款/客单价/趋势·boss+manager·价格红线正交只用单据级金额）──
@router.get("/api/dashboard/financial")
async def financial_report(
    days: int = 180, user: dict[str, Any] = Depends(_biz_viewer),
) -> dict[str, Any]:
    """财务概览：营收/回款/客单价/月趋势/Top 销售·客户。基于订单单据级金额，不含药品单价。"""
    from poc_pharma.agents.cockpit.capabilities.financial_report import generate_financial_report
    try:
        return await generate_financial_report(int(days), eid=user.get("enterprise_id"))
    except Exception:  # noqa: BLE001
        return {"orders": 0, "revenue": 0, "collected": 0, "outstanding": 0, "avg_order": 0,
                "collection_rate": 0, "monthly": [], "top_sales": [], "top_customers": []}


# ── 上线激活编排（就绪检查 + 上线/下线·boss）──
@router.get("/api/dashboard/go-live")
async def go_live_status(user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    """看上线就绪：建库/价格红线/知识包/权限四项检查 + 当前是否已上线。"""
    from poc_pharma.shared import go_live
    try:
        return await go_live.readiness(user.get("enterprise_id"))
    except Exception:  # noqa: BLE001
        return {"ready": False, "online": True, "checks": []}


@router.post("/api/dashboard/go-live")
async def go_live_set(
    body: GoLiveBody, user: dict[str, Any] = Depends(_boss_only),
) -> dict[str, Any]:
    """老板点上线/下线：上线后 AI 团队才对客接活（默认在线·现网不变）。

    上线前过价格红线硬闸（B）：库里每个品类都得处理过（加红线 / 确认无需保护），否则拒绝上线并如实说明还差哪些。下线永
    远放行。"""
    from poc_pharma.shared import go_live
    r = await go_live.set_online(bool(body.online), user.get("enterprise_id"))
    if not r.get("ok", True) and r.get("error"):   # 多租户归属不明：如实拒（只按企业存·绝不改全局）
        raise HTTPException(status_code=400, detail=str(r["error"]))
    if not r.get("ok", True) and r.get("blocked"):
        raise HTTPException(status_code=409, detail={
            "blocked": r.get("blocked"),
            "message": "还不能上线：下面几项处理完才放行",
            "reason": r.get("reason", ""), "gates": r.get("gates", []),
            "notes": r.get("notes", [])})
    return r


# ── 价格红线企业可配（企业叠加敏感品类·只增不削弱·boss）──
@router.get("/api/dashboard/redline/terms")
async def redline_list(user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    """看价格红线名单：系统默认(锁定·不可删) + 企业叠加(可删)。"""
    from poc_pharma.shared import redline_levels, rx_categories
    try:
        r = await rx_categories.list_terms()
    except Exception:  # noqa: BLE001
        return {"defaults": ["受管制品类", "敏感品类", "管制品类"], "extra": [], "levels": {}}
    try:   # 级别只是旁边的标签，取不到 → 全按「价格保密」显示（价格红线照常）
        r["levels"] = await redline_levels.levels_for(
            list(r.get("defaults", [])) + list(r.get("extra", [])))
        r["level_options"] = [{"key": k, "label": redline_levels.label(k)}
                              for k in redline_levels.LEVELS]
    except Exception:  # noqa: BLE001
        r["levels"] = {}
    from poc_pharma.shared import tenant as _tn
    if await _tn.is_multi_tenant():   # 托管下名单由服务商维护（界面据此收起增删按钮·照样能看）
        r["vendor_managed"] = True
        r["managed_note"] = _REDLINE_MANAGED
    return r


@router.post("/api/dashboard/redline/terms")
async def redline_add(
    body: RedlineAddBody, user: dict[str, Any] = Depends(_boss_only),
) -> dict[str, Any]:
    """企业叠加一个敏感品类（这类产品的价格此后任何路径都 0 价·价格红线只增不减）。

    中央多租户：名单与 0 价判定都是全栈一份（判定在价格红线里、不能按企业分）——托管企业加的词会落到所有企业头上、还会
    出现在别家的名单里 → 收归服务商统一加，这里如实拒并说明。单租户照旧。"""
    from poc_pharma.shared import tenant as _tn
    if await _tn.is_multi_tenant():
        raise HTTPException(status_code=403, detail=_REDLINE_MANAGED)
    from poc_pharma.shared import rx_categories
    # 可选正反例自验——must_block=加词后必须拦住的样本；must_pass=不得误伤的样本。当场用运行时同款子串判定验证，不过即 400
    # 拒绝（词不入名单·保护面不变）。不带样本=行为不变。
    _mb = [str(x) for x in (body.must_block or [])][:10]
    _mp = [str(x) for x in (body.must_pass or [])][:10]
    if _mb or _mp:
        from poc_pharma.shared import term_selfcheck
        _v = term_selfcheck.validate_term(str(body.term), _mb, _mp)
        if not _v.get("ok"):
            raise HTTPException(status_code=400, detail="；".join(_v.get("errors", ["样本验证未通过"])))
    r = await rx_categories.add_term(str(body.term), added_by=str(user.get("account", "")))
    if r.get("error"):
        raise HTTPException(status_code=400, detail=r["error"])
    # 第13轮红⑧：识别管道会提议「品类**或品名**」，而 0 价判定全链只按**品类**匹配——
    # 老板加的是药名时名单里挂着词、实际零保护，UI 还承诺「任何场合 0 价」。
    # 词恰是库里某产品名 → 自动把其品类一并加入（沿用 add_term 只增机制，宁可保护面大）；
    # 品类/产品两头都对不上 → 回执明说保护不到，别让老板带着假安全感点上线。
    # 价格红线判定逻辑零改动；中央多租户栈上 products 无租户过滤=可能多保护，方向安全。
    linked: list[str] = []
    try:
        from poc_pharma.db.db_client import get_connection
        from poc_pharma.shared.rx_categories import sensitive_categories
        async with get_connection() as conn:
            _cats = [str(x["category"]) for x in await conn.fetch(
                "SELECT DISTINCT category FROM products "
                "WHERE product_name=$1 AND COALESCE(category,'')<>''", r["term"])]
            _is_cat = bool(await conn.fetchval(
                "SELECT 1 FROM products WHERE category=$1 LIMIT 1", r["term"]))
        for _c in _cats:
            if _c not in sensitive_categories():
                r2 = await rx_categories.add_term(
                    _c, added_by=f"{user.get('account', '')}(品名自动关联)")
                if not r2.get("error"):
                    linked.append(_c)
        if linked:
            r["note"] = (f"「{r['term']}」是具体产品——已同时把其品类「{'、'.join(linked)}」"
                         "加入红线（0 价按品类生效）")
        elif _cats:
            r["note"] = f"「{r['term']}」所属品类已在红线保护中"
        elif not _is_cat:
            r["note"] = (f"提醒：产品库里没有叫「{r['term']}」的品类或产品——0 价按品类名判定，"
                         "这个词暂时保护不到任何在售产品；请核对品类名或先导入产品")
    except Exception:  # noqa: BLE001 关联失败不影响词本身入名单
        pass
    # 收敛兜底（端点侧·价格红线文件 rx_categories 零改动）：add_term 的 Redis 写失败是静默的，而其他进程 refresh_extra 走「
    # Redis 有键就只信 Redis」的快路径 → 新词对它们永久不可见（价格保护出现进程间空洞）。这里核验：词没进 Redis → 删掉快路
    # 径键，逼所有进程下次查价前回落 DB（权威）重建缓存，保护面即刻收敛。
    try:
        _rd = await rx_categories._redis()
        _rkey = getattr(rx_categories, "_REDIS_KEY", "sensitive:extra")
        for _t in [r["term"], *linked]:
            if not await _rd.sismember(_rkey, _t):
                await _rd.delete(_rkey)
                break
    except Exception:  # noqa: BLE001 Redis 不可用时 refresh 本就回落 DB（权威），无需处理
        pass
    # 级别（价格保密/管制品/机密）+ 台账留底：谁加的、来自哪份材料、什么时候
    lv = str(body.level or "")
    if lv:
        from poc_pharma.shared import redline_levels
        await redline_levels.set_level(r["term"], lv, by=str(user.get("account", "")))
        for _c in linked:
            await redline_levels.set_level(_c, lv, by=str(user.get("account", "")))
    from poc_pharma.feishu import kb_ledger
    kb_ledger.fire_and_forget_redline(r["term"], "add", level=lv,
                                      source=str(body.source or ""),
                                      by=str(user.get("account", "")))
    for _c in linked:
        kb_ledger.fire_and_forget_redline(_c, "add", level=lv,
                                          source=f"品名「{r['term']}」自动关联",
                                          by=str(user.get("account", "")))
    return r


_REDLINE_MANAGED = ("托管环境下价格红线名单由服务商统一维护（加进去会对所有托管企业一起生效）——"
                    "请把要保护的品类告诉服务商，由服务商加入；已在名单里的照常保护")


async def _deny_on_multi_tenant(what: str, user: dict[str, Any] | None = None) -> None:
    """中央多租户栈拒绝「全栈生效/共享面」的企业侧写操作（跨企业互通）。

    单租户客户机恒放行（零改动）；多租户下这些面是全栈共享的——任一企业改=改到所有企业，故收归服务商管理。价格红线正交：
    红线只拦「移除/降级」方向，添加（只会多保护）不受影响。传了 user：中央自家企业（tenant.is_home·env
    CENTRAL_HOME_ENTERPRISE_ID）放行——飞书接入、台账、诊断包、公网客服库本来就是它自己的（与 dashboard_ledgers /
    system_status 同口径）；托管企业照旧拒；没配 CENTRAL_HOME_ENTERPRISE_ID → 谁都不放。不传 user（红线名单等对所有企
    业生效的面）→ 照旧一律拒。"""
    from poc_pharma.shared import tenant
    if await tenant.is_multi_tenant():
        if user is not None and tenant.is_home(user.get("enterprise_id")):
            return
        raise HTTPException(status_code=403,
                            detail=f"多租户环境下{what}由服务商统一管理，请联系服务商处理")


async def _deny_shared_scope_write(sc: str, user: dict[str, Any] | None = None) -> None:
    """多租户下对外客服共享库(concierge_kb)禁企业侧写操作（清空/删/改密级/上传/捞回/主题页处置/建库向导）。公网客服库是中央自
    家的对外面：传了 user 且是中央自家企业 → 放行（见 _deny_on_multi_tenant）。"""
    concierge = os.getenv("CONCIERGE_KB_SCOPE", "concierge_kb")
    if sc.startswith(concierge):
        await _deny_on_multi_tenant("对外客服知识库的修改", user)


async def _stepup_if_multi_tenant(user: dict[str, Any]) -> None:
    """中央多租户下仍放行的知识库删除（删本企业资料/主题页）→ 要求最近 10 分钟内验过身。单租户不变。"""
    from poc_pharma.shared import tenant
    if await tenant.is_multi_tenant():
        await _stepup.require_recent(user)


@router.delete("/api/dashboard/redline/terms")
async def redline_remove(
    term: str = "", user: dict[str, Any] = Depends(_boss_only),
) -> dict[str, Any]:
    """移除企业叠加项（系统默认 3 类删不掉=价格红线不可削弱）。删=削弱保护 → 要再验身。"""
    await _deny_on_multi_tenant("红线名单的移除")   # 全局名单·A企业删词=削弱B企业保护
    await _stepup.require_recent(user)             # 先拒再验身
    from poc_pharma.shared import rx_categories
    r = await rx_categories.remove_term(term)
    if r.get("error"):
        raise HTTPException(status_code=400, detail=r["error"])
    from poc_pharma.feishu import kb_ledger
    kb_ledger.fire_and_forget_redline(term, "remove", by=str(user.get("account", "")))
    return r


@router.get("/api/dashboard/kb/files")
async def kb_files(user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    """每一份上传文件的处理状态（一份都不许静默消失）。"""
    import asyncio

    from poc_pharma.shared import kb_intake_status, kb_media
    # 老板真正会打开的就是这一页——进来先清点一次转写孤儿（重启中断的那份立刻转成诚实失败），否则他看到的是「转写中」而实际
    # 上没有任何任务在跑。
    try:
        # 带硬超时：台账行多 / DB 慢时，这一页不能让老板干等（60s 循环那处也有 10s 上限）
        await asyncio.wait_for(kb_media.sweep_orphans(), timeout=8)
    except Exception:  # noqa: BLE001 清点失败或超时都不能反噬这一页
        pass
    eid = user.get("enterprise_id")
    return {"items": await kb_intake_status.list_files(eid),
            "gate": await kb_intake_status.all_clear(eid)}


@router.post("/api/dashboard/kb/files/mark")
async def kb_files_mark(
    body: KbFilesMarkBody, user: dict[str, Any] = Depends(_boss_only),
) -> dict[str, Any]:
    """老板对某一份的处置：ignored=明确忽略这一份（留痕，不再拦上线闸）。"""
    from poc_pharma.shared import kb_intake_status
    name, st = str(body.name), str(body.status)
    if st not in ("ignored", "failed"):
        raise HTTPException(status_code=400, detail="只能标记为忽略")
    if not name:
        raise HTTPException(status_code=400, detail="缺少文件名")
    okk = await kb_intake_status.mark(name, st, eid=user.get("enterprise_id"),
                                      note=f"老板处置：{st}")
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision("kb_file_mark", name=name, status=st, by=str(user.get("account", "")))
    except Exception:  # noqa: BLE001
        pass
    return {"ok": bool(okk)}


@router.get("/api/dashboard/kb/readiness")
async def kb_readiness_status(user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    """自测就绪：未命中清单 + 有效分数 + 是否过闸。"""
    from poc_pharma.shared import kb_readiness
    return await kb_readiness.status(user.get("enterprise_id"))


@router.post("/api/dashboard/kb/readiness/dismiss")
async def kb_readiness_dismiss(
    body: KbReadinessDismissBody, user: dict[str, Any] = Depends(_boss_only),
) -> dict[str, Any]:
    """把某几道未命中题标「不适用」（或撤销）。剔除分母 → 分数才可能到 100。"""
    from poc_pharma.shared import kb_readiness
    ids = body.ids
    qs = body.questions
    if isinstance(qs, list) and qs:      # 前端直接传题面，哈希在后端算（浏览器算 sha256 是异步的）
        ids = [kb_readiness.qid(str(q)) for q in qs]
    if not isinstance(ids, list) or not ids:
        raise HTTPException(status_code=400, detail="要标哪几道，得逐条传")
    return await kb_readiness.dismiss([str(x) for x in ids], on=bool(body.on),
                                      eid=user.get("enterprise_id"),
                                      by=str(user.get("account", "")))


@router.get("/api/dashboard/launch-gates")
async def launch_gates(user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    """上线三道硬闸的实时状态（前端把「上线」按钮按这个置灰+说明差什么）。"""
    from poc_pharma.shared import go_live
    try:
        return await go_live.launch_gates(user.get("enterprise_id"))
    except Exception:  # noqa: BLE001
        return {"pass": True, "gates": [], "blocked": [], "reason": ""}


@router.post("/api/dashboard/redline/level")
async def redline_set_level(
    body: RedlineLevelBody, user: dict[str, Any] = Depends(_boss_only),
) -> dict[str, Any]:
    """给一条红线定级别：价格保密 / 管制品 / 机密（机密=含该词的资料自动对 AI 隐藏）。

    分级只是**加在旁边的标签**，不参与"在名单里就 0 价"那条判定——价格保密永远生效。"""
    await _deny_on_multi_tenant("红线级别的调整")   # 级别表全局
    from poc_pharma.feishu import kb_ledger
    from poc_pharma.shared import redline_levels
    # level 缺省两处旧默认不同（set_level 落 price / 台账留痕落 ""）——沿用，别合并
    r = await redline_levels.set_level(str(body.term), str("price" if body.level is None else body.level),
                                       by=str(user.get("account", "")))
    if r.get("error"):
        raise HTTPException(status_code=400, detail=r["error"])
    kb_ledger.fire_and_forget_redline(str(body.term), "level",
                                      level=str("" if body.level is None else body.level),
                                      by=str(user.get("account", "")))
    return r


@router.post("/api/dashboard/redline/review")
async def redline_mark_reviewed(
    body: RedlineReviewBody, user: dict[str, Any] = Depends(_biz_viewer),
) -> dict[str, Any]:
    """老板/经理点「这条我看过了，还准」（D2·时间戳批）：只盖复核时间戳，名单一个字不动。

    boss+manager 都能点（复核是看一眼、不是改名单；加/删仍 boss 专属）。系统默认 3 类不需复核。中央多租户：复核时间戳
    全栈一份（盖了别家也看到「已复核」）→ 收归服务商。"""
    await _deny_on_multi_tenant("红线名单的复核")
    from poc_pharma.shared import rx_categories
    try:
        r = await rx_categories.mark_reviewed(str(body.term))
    except Exception as exc:  # noqa: BLE001 库挂给人话，不裸 500
        print(f"[redline] 复核标记失败: {type(exc).__name__}")
        raise HTTPException(status_code=503, detail="暂时存不上复核时间，请稍后再试") from None
    if r.get("error"):
        raise HTTPException(status_code=400, detail=r["error"])
    try:   # 台账留痕：谁、什么时候复核的（失败不影响回执）
        from poc_pharma.feishu import kb_ledger
        kb_ledger.fire_and_forget_redline(str(body.term), "review", by=str(user.get("account", "")))
    except Exception:  # noqa: BLE001
        pass
    return r


@router.get("/api/dashboard/redline/health")
async def redline_health_scan(user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    """红线覆盖体检：库里实际品类 vs 红线名单，把没被保护的如实列出来。

    只比对、只提醒——绝不自动改红线（加仍然只能老板点）。读不到库 → status=unknown。"""
    from poc_pharma.shared import redline_health
    try:
        return await redline_health.scan(user.get("enterprise_id"))
    except Exception:  # noqa: BLE001 体检失败绝不反噬
        return {"status": "unknown", "ok": True, "protected": [], "unprotected": [],
                "mismatch": [], "pending": [], "acked": [], "total_categories": 0,
                "truncated": False, "blank_category": 0, "hint": ""}


_REDLINE_SUGGEST_TTL = 24 * 3600


@router.get("/api/dashboard/redline/suggest")
async def redline_suggest(user: dict[str, Any] = Depends(_biz_viewer)) -> dict[str, Any]:
    """红线品类建议：对「库里有、但不在价格红线名单」的品类，快速判断给出加 / 不用加 / 拿不准。只往严里建议（skip 门槛高于
    add），**只建议不落库**——真加红线仍走现有加红线词接口由人点确认。结果按企业+品类集合缓存 24 小时。任何失败 → 全部
    unsure。"""
    import hashlib
    import json as _json

    from poc_pharma.shared import judge, judge_slots, redline_health
    eid = user.get("enterprise_id")
    _set_billing_ctx(user)
    enabled = judge.enabled("redline_suggest")
    try:
        scan = await redline_health.scan(eid)
    except Exception:  # noqa: BLE001 体检失败 → 没候选
        scan = {}
    cats: list[str] = []
    for x in scan.get("unprotected") or []:
        n = str((x or {}).get("name") or "")
        if n.strip() and n not in cats:
            cats.append(n)
    verdicts: dict[str, str] = dict.fromkeys(cats, "unsure")
    if enabled and cats:
        digest = hashlib.sha256("\n".join(sorted(cats)).encode("utf-8")).hexdigest()[:24]
        ck = f"redline_suggest:{eid if eid is not None else 'none'}:{digest}"
        cached: dict[str, str] | None = None
        try:
            r = await webauth._get_redis()
            raw = await r.get(ck)
            cached = _json.loads(raw) if raw else None
        except Exception:  # noqa: BLE001 缓存读不到 → 现判
            cached = None
        if isinstance(cached, dict):
            verdicts.update({k: str(v) for k, v in cached.items()
                             if k in verdicts and v in ("add", "skip", "unsure")})
        else:
            try:
                verdicts.update(await judge_slots.redline_suggest(cats))
            except Exception:  # noqa: BLE001 判断层非承重
                pass
            # 全是拿不准多半是服务没回（或真拿不准）——不缓存，下次再问（一次很便宜）
            if any(v != "unsure" for v in verdicts.values()):
                try:
                    r = await webauth._get_redis()
                    await r.set(ck, _json.dumps(verdicts, ensure_ascii=False),
                                ex=_REDLINE_SUGGEST_TTL)
                except Exception:  # noqa: BLE001
                    pass
    items = [{"category": c, "suggestion": verdicts.get(c, "unsure"),
              "reason": judge_slots.REDLINE_REASONS.get(verdicts.get(c, "unsure"),
                                                        judge_slots.REDLINE_REASONS["unsure"])
              if enabled else "快速判断未开启，请人工看"}
             for c in cats]
    return {"enabled": enabled, "items": items}


@router.get("/api/dashboard/judge/stats")
async def judge_stats(user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    """快速判断当日统计 + 各落点开关（老板面板）。顾客面只出积分与人话，不出模型名/供应商/token。积分取当日账本（agent=judge·
    本企业）；查不到给 0。saved_pct=这些输入若交给员工主模型判，按输入单价估算省下的百分比；当日无调用 → null。"""
    from poc_pharma.shared import judge, judge_slots, model_registry, runtime_flags
    from poc_pharma.shared import tenant as _tenant
    eid = user.get("enterprise_id")
    multi = await _tenant.is_multi_tenant()
    st = await judge.read_stats(judge.stats_bucket(eid if multi else None))
    calls = int(st.get("calls") or 0)
    avg_ms = int(round(int(st.get("ms") or 0) / calls)) if calls else 0
    points_today = 0
    try:
        async with db_client.get_connection() as conn:
            if multi:
                if eid is not None:
                    points_today = int(await conn.fetchval(
                        "SELECT COALESCE(SUM(v.points),0) FROM vendor_usage v "
                        "JOIN app_users u ON u.feishu_open_id = v.operator AND v.operator <> '' "
                        "WHERE v.day = CURRENT_DATE AND v.agent = 'judge' "
                        "AND u.enterprise_id = $1", int(eid)) or 0)
            else:
                points_today = int(await conn.fetchval(
                    "SELECT COALESCE(SUM(points),0) FROM vendor_usage "
                    "WHERE day = CURRENT_DATE AND agent = 'judge'") or 0)
    except Exception:  # noqa: BLE001 账本读不到 → 0
        points_today = 0
    saved_pct: int | None = None
    try:
        if int(st.get("in_tokens") or 0) > 0:
            j_in = model_registry.cost_per_mtok(judge.MODEL)[0]
            m_in = model_registry.cost_per_mtok(
                model_registry.effective_model(model_registry.default_model()))[0]
            if m_in > 0:
                # 向下取整：99.7% 显示 99 而不是「100% 免费」（不夸大）
                saved_pct = max(0, min(99, int((1 - j_in / m_in) * 100)))
    except Exception:  # noqa: BLE001
        saved_pct = None
    # 企业视角（多租户读本企业覆盖层；单租户=全局层）——与 POST /flags 写的那一层同口径
    snap = runtime_flags.snapshot(int(eid) if multi and eid is not None else None)
    slots = [{"key": k, "label": label, "desc": desc,
              "on": bool(snap.get(f"FF_JEV_{k.upper()}", True))}
             for k, label, desc in judge_slots.SLOT_CATALOG]
    # 前端「智能判断引擎」总开关要分清两件事——服务接没接通（configured）与老板开没开（master_on）；enabled 仍=两者同时成立
    # （旧前端只读这个字段·语义不变）
    if judge.relaying():
        points_today = None   # 中继：扣分在中央（积分明细里「智能判断」），本机账本恒 0 分——不显示假 0
    return {"enabled": judge.configured() and bool(snap.get("FF_JEV", True)),
            "configured": judge.configured(), "master_on": bool(snap.get("FF_JEV", True)),
            "relay": judge.relaying(),
            "today": {"calls": calls, "avg_ms": avg_ms, "points": points_today,
                      "saved_pct": saved_pct},
            "slots": slots}


@router.post("/api/dashboard/redline/health/ack")
async def redline_health_ack(
    body: RedlineHealthAckBody, user: dict[str, Any] = Depends(_boss_only),
) -> dict[str, Any]:
    """老板确认某些品类「无需价格保护」（或撤销确认）。只记「别再提醒」，不动红线名单。

    names 省略 = 对当前全部未保护品类一次性确认，属于「一键关掉整片提醒」的动作 →必须显式带 all=true（空 body 静默全量
    确认是意外致盲的入口）。"""
    from poc_pharma.shared import redline_health
    names = body.names
    if names is not None and not isinstance(names, list):
        raise HTTPException(status_code=400, detail="names 必须是列表")
    if names is None and not bool(body.all):
        raise HTTPException(status_code=400, detail="要一次性确认全部，请显式传 all=true")
    return await redline_health.acknowledge(
        names, on=bool(body.on), eid=user.get("enterprise_id"),
        by=str(user.get("account", "")))


@router.post("/api/dashboard/redline/extract-file")
async def redline_extract_file(
    files: list[UploadFile] = File(...), user: dict[str, Any] = Depends(_boss_only),
) -> dict[str, Any]:
    """红线多模态录入(KB2.0):传清单照片/PDF/录音 → 识别 → **提议**红线词。

    只提议不直接加——老板逐条点「加入红线」(现有 add 端点)才生效=人工确认;
    识别错方向=多提议(不点不进),错在安全侧。价格红线机制零改动。"""
    import asyncio

    from poc_pharma.feishu.ingest import _IMAGE_EXTS as _IMG_EXTS
    from poc_pharma.shared import kb_media, redline_intake
    from poc_pharma.shared.ocr import extract_with_ocr
    eid = user.get("enterprise_id")
    await _points_gate(user)   # 识别 / 提议那次模型调用先过积分闸、记到本企业
    _set_billing_ctx(user)
    sure: dict[str, dict[str, Any]] = {}
    unsure: dict[str, dict[str, Any]] = {}
    notes: list[str] = []
    # 普查#3(命中价格红线喂料)：原来 `files[:5]` 裸切片——前端 input 是 multiple 无上限，第 6 份起
    # 不识别、不留底、连 save_material 都不调，「重新扫一遍」也捞不回来；漏掉的管制品类进不了
    # 红线名单 → 该品类报价照价输出。超出的必须逐份如实告知（抄 dashboard_upload 已写对的口径）。
    for _drop in list(files or [])[_REDLINE_MAX_FILES:]:
        notes.append(f"《{getattr(_drop, 'filename', '') or '文件'}》本次未处理"
                     f"（一次最多 {_REDLINE_MAX_FILES} 份）——请分批再传，一份都别落下")
    for f in (files or [])[:_REDLINE_MAX_FILES]:
        name = str(f.filename or "文件")
        try:
            if kb_media.is_media(name):
                # 音视频**必须落盘再转**：整份读进内存会把 900m 的 main 打死
                _p, _n0, _err = await _spill_upload(f, _media_cap())
                if _err:
                    notes.append(f"《{name}》{_err}")
                    continue
                try:
                    text, n = await kb_media.media_to_text_path(name, _p)
                finally:
                    try:
                        os.remove(_p)
                    except OSError:
                        pass
            else:
                raw = await f.read(_DOC_CAP + 1)
                if len(raw) > _DOC_CAP:
                    notes.append(f"《{name}》文件过大，请压缩后再传")
                    continue
                # 第13轮红④：前端 accept 明写 docx/xlsx/txt/csv，后端原来对这四种一律只调
                # extract_with_ocr（只认 pdf/图片）→ 静默产零：不留底、重扫捞不回、还 toast
                # 「材料里没识别出品类」误导——这是价格红线喂料链，漏的品类照价输出。
                # 现在按格式分流：pdf/图片走 OCR，Office/文本走通用抽取（GBK/表格都已修）。
                _ext = os.path.splitext(name)[1].lower()
                if _ext == ".pdf" or _ext in _IMG_EXTS:
                    text, n = await asyncio.to_thread(extract_with_ocr, name, raw)
                else:
                    from poc_pharma.feishu.ingest import extract_document_text as _ext_doc
                    text, n = await asyncio.to_thread(_ext_doc, name, raw)
            notes += [f"《{name}》{x}" for x in n]
            if not (text or "").strip():
                # 读不出字必须说出来——「什么都没发生」本身就是老板看不见的静默丢失
                notes.append(f"《{name}》没能读出文字（格式不支持或内容为空），"
                             "这份没有参与红线识别——请转成 PDF/图片/文字/Excel 后重传")
                continue
            await redline_intake.save_material(name, text, eid)   # 留底:以后可「重新扫一遍」
            r = await redline_intake.propose(text, source=name)
            for x in r["sure"]:
                sure.setdefault(x["term"], x)
            for x in r["unsure"]:
                if x["term"] not in sure:
                    unsure.setdefault(x["term"], x)
        except Exception as exc:  # noqa: BLE001
            print(f"[kb-upload] {name} 处理失败: {type(exc).__name__}")
            notes.append(f"《{name}》处理失败——文件可能损坏或格式不支持，请转存后重试")
    return {"sure": list(sure.values()), "unsure": list(unsure.values()),
            "proposals": [x["term"] for x in list(sure.values()) + list(unsure.values())],
            "notes": notes,
            "hint": "以下为识别出的建议红线品类,每条都带原文出处,逐条确认加入后才生效"}


@router.post("/api/dashboard/redline/rescan")
async def redline_rescan(user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    """「重新扫一遍」：拿留存的红线材料原文重跑识别，不用重新传文件。"""
    from poc_pharma.shared import redline_intake
    return await redline_intake.rescan(user.get("enterprise_id"))


@router.get("/api/dashboard/redline/materials")
async def redline_materials(user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    """留存的红线材料清单（哪些材料在被反复扫描·可单独删）。"""
    from poc_pharma.shared import redline_intake
    return {"items": await redline_intake.list_materials(user.get("enterprise_id"))}


@router.delete("/api/dashboard/redline/materials")
async def redline_material_drop(
    name: str = "", user: dict[str, Any] = Depends(_boss_only),
) -> dict[str, Any]:
    from poc_pharma.shared import redline_intake
    if not name:
        raise HTTPException(status_code=400, detail="缺少材料名")
    return {"ok": await redline_intake.drop_material(name, user.get("enterprise_id"))}


# ── 知识库管理页（列清单/单条删/标密级/换新·boss）──
_DOC_CAP = int(os.getenv("KB_DOC_MAX_MB", "80")) * 1024 * 1024   # 非音视频（文档/图片）上限


def _media_cap() -> int:
    """多模态**录入**（红线/经验/简历）这几条路的音视频上限。

    它们不是知识库上传通道：产物是给老板看一眼的提取文本，没必要收几个 GB，
    收得越大越容易在 900m 的 main 上出事。默认 500MB，`KB_EXTRACT_MAX_MB` 可调；
    并且绝不超过暂存盘本身的上限。
    """
    from poc_pharma.shared import kb_media
    return min(_mem_safe_mb(int(os.getenv("KB_EXTRACT_MAX_MB", "500"))) * 1024 * 1024,
               kb_media.max_bytes())


def _spill_bytes(raw: bytes) -> str:
    """一份字节落盘，返回路径；失败返回空串。"""
    from poc_pharma.shared import kb_media
    try:
        return kb_media._spill(raw)
    except Exception:  # noqa: BLE001 磁盘满/目录不可写 → 由调用方如实记 failed
        return ""


def _read_spilled(path: str) -> bytes:
    with open(path, "rb") as fh:
        return fh.read()


def _mem_safe_mb(want_mb: int, frac: float = 0.35) -> int:
    """把一个上限压到**本容器扛得住**的范围内。

    上一轮我把上限写成 500MB/份、600MB/批，而目标容器只有 900m——**自己设的闸比容器还大**，闸内就能把 main 打死。上限必
    须跟着实际可用内存走。读不出限额（非容器/权限）→ 用调用方给的默认值。
    """
    try:
        from poc_pharma.shared import asr
        free = asr._mem_headroom_mb()
    except Exception:  # noqa: BLE001
        free = -1
    if free < 0:
        return want_mb
    return max(32, min(want_mb, int(free * frac)))


def _batch_cap() -> int:
    """**批量**端点的整批总量上限。只管单份没用——50 份 × 单份上限照样能把内存打爆。"""
    return _mem_safe_mb(int(os.getenv("KB_BATCH_MAX_MB", "600"))) * 1024 * 1024


def _voice_cap() -> int:
    """网页里录一段语音的上限（它只要求登录，任何在职员工都能打，必须收着）。"""
    return int(os.getenv("VOICE_MAX_MB", "60")) * 1024 * 1024


async def _spill_upload(f: Any, cap: int) -> tuple[str, int, str]:
    """把一个上传件**边收边写盘**，返回 (路径, 字节数, 出错原因)。出错时路径为空。

    红线/经验多模态录入原来是 `raw = await f.read()`——整份揣进内存，而这两个端点都在 6GB 请求体白名单里、红线那个连体
    积上限都没查。实测 900m 存量客户形态：818MB 素材直接**退出码 137 被 OOM 杀**（main 一断，消息接入 + 对外客服 + 后
    台任务全停）。所有音视频入口都必须走落盘，一个都不能例外。
    """
    import contextlib
    import tempfile as _tf

    from poc_pharma.shared import kb_media
    try:
        fd, path = _tf.mkstemp(prefix="kbm_up_", dir=kb_media._spill_dir())
    except Exception:  # noqa: BLE001
        return "", 0, "暂存空间不可用，请联系管理员检查磁盘"
    n = 0
    try:
        with os.fdopen(fd, "wb") as fh:
            while True:
                blk = await f.read(4 * 1024 * 1024)
                if not blk:
                    break
                n += len(blk)
                if n > cap:
                    raise ValueError("over_cap")
                fh.write(blk)
    except Exception as e:  # noqa: BLE001
        with contextlib.suppress(OSError):
            os.remove(path)
        if str(e) == "over_cap":
            return "", 0, f"超过 {cap // (1024 * 1024)}MB 上限，请拆分或走知识库上传通道"
        return "", 0, "接收失败，请重试"
    return path, n, ""


async def _kb_scope(body_or_q: Any, user: dict[str, Any] | None = None) -> str:
    """知识库 scope 解析（企业隔离·对部署客户零改动）。

    - 单租户客户机 → 原样（裸 internal / 客户端传的 scope）·一个字节不动；
    - 中央多租户 → 内部库归一到 internal:{本企业eid}，且**拒绝客户端传别家 internal:{other}**（管理端点 scope 是客户端
      任意串→能读/删别家库）——一律强制落回本企业内部库。对外客服库 concierge_kb 是共享对外面，不在此命名空间化（各自隔
      离）。
    """
    raw = str((body_or_q.get("scope") if isinstance(body_or_q, dict) else body_or_q) or "").strip()
    base_internal = os.getenv("KB_INTERNAL_SCOPE", "internal")
    concierge = os.getenv("CONCIERGE_KB_SCOPE", "concierge_kb")
    from poc_pharma.shared import tenant
    if not await tenant.is_multi_tenant():
        return raw or base_internal                     # 客户机单租户 → 原样
    if raw.startswith(concierge):                        # 对外客服库不动
        return raw
    eid = (user or {}).get("enterprise_id")
    if eid is None:
        eid = await tenant.own_eid()
    if eid is None:
        return f"{base_internal}:__none__"              # 中央无法归属 → 匹配空 scope
    # 任意别家 internal:{other}/未知 scope → 强制落本企业内部库，绝不跨企业读/写/删/清
    own = tenant.scope_kb(base_internal, int(eid))
    if raw.startswith(base_internal + ":") and raw != own:
        # 安全巡检 S3：客户端显式传了别家企业的库 → 越权尝试计数（仍照旧强制落本企业库）
        from poc_pharma.shared import abuse_guard
        await abuse_guard.note("tenant_deny", account=str((user or {}).get("account", "") or ""))
    return own


# ── 知识库原件留存──
# 入库以前只存抽取文本（AI 检索用），原件即弃 → 「看」只能给文字。现在上传时原件也落库
# （Postgres bytea·随备份走），「看」优先回原件（PDF 内嵌预览/图片直显），抽取文本降为附页。
_KB_ORIG_DDL = ("CREATE TABLE IF NOT EXISTS kb_originals ("
                "chat_id VARCHAR(80) NOT NULL, source_name VARCHAR(300) NOT NULL,"
                "mime VARCHAR(100) DEFAULT '', bytes BYTEA NOT NULL, size_bytes INT DEFAULT 0,"
                "created_at TIMESTAMPTZ DEFAULT NOW(), PRIMARY KEY(chat_id, source_name))")
_kb_orig_ready = False
_KB_MIME = {".pdf": "application/pdf",
            ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
            ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            ".txt": "text/plain; charset=utf-8", ".md": "text/markdown; charset=utf-8",
            ".csv": "text/csv; charset=utf-8"}


async def _kb_orig_ddl() -> None:
    global _kb_orig_ready
    if _kb_orig_ready:
        return
    async with db_client.get_connection() as conn:
        await conn.execute(_KB_ORIG_DDL)
    _kb_orig_ready = True


async def _kb_store_original(scope: str, name: str, raw: bytes) -> None:
    """入库成功后留存原件（best-effort：失败不影响入库本身，只是没得预览）。"""
    try:
        await _kb_orig_ddl()
        ext = "." + name.rsplit(".", 1)[-1].lower() if "." in name else ""
        async with db_client.get_connection() as conn:
            await conn.execute(
                "INSERT INTO kb_originals(chat_id, source_name, mime, bytes, size_bytes) "
                "VALUES($1,$2,$3,$4,$5) ON CONFLICT (chat_id, source_name) "
                "DO UPDATE SET mime=$3, bytes=$4, size_bytes=$5, created_at=NOW()",
                scope, name[:300], _KB_MIME.get(ext, "application/octet-stream"), raw, len(raw))
    except Exception:  # noqa: BLE001
        pass


async def _kb_orig_names(scope: str) -> set:
    try:
        await _kb_orig_ddl()
        async with db_client.get_connection() as conn:
            rows = await conn.fetch("SELECT source_name FROM kb_originals WHERE chat_id=$1", scope)
        return {r["source_name"] for r in rows}
    except Exception:  # noqa: BLE001
        return set()


async def _kb_del_original(scope: str, name: str = "") -> None:
    try:
        await _kb_orig_ddl()
        async with db_client.get_connection() as conn:
            if name:
                await conn.execute("DELETE FROM kb_originals WHERE chat_id=$1 AND source_name=$2", scope, name)
            else:
                await conn.execute("DELETE FROM kb_originals WHERE chat_id=$1", scope)
    except Exception:  # noqa: BLE001
        pass


@router.get("/api/dashboard/kb/original")
async def kb_get_original(
    scope: str = "", name: str = "", user: dict[str, Any] = Depends(_boss_only),
) -> Any:
    """取某份资料的原件（老板专属·机密也只后台可见口径不变）。没留存原件 → 404 诚实说。"""
    from fastapi.responses import Response
    if not name:
        raise HTTPException(status_code=400, detail="缺资料名")
    sc = await _kb_scope(scope, user)
    try:
        await _kb_orig_ddl()
        async with db_client.get_connection() as conn:
            row = await conn.fetchrow(
                "SELECT mime, bytes FROM kb_originals WHERE chat_id=$1 AND source_name=$2",
                sc, name[:300])
    except Exception:  # noqa: BLE001
        row = None
    if not row:
        raise HTTPException(status_code=404, detail="此资料入库较早未保留原件——重新上传一次即可预览原件")
    from urllib.parse import quote
    return Response(content=bytes(row["bytes"]), media_type=row["mime"] or "application/octet-stream",
                    headers={"Content-Disposition": f"inline; filename*=UTF-8''{quote(name)}"})


@router.get("/api/dashboard/kb/sources")
async def kb_list_sources(
    scope: str = "", user: dict[str, Any] = Depends(_boss_only),
) -> dict[str, Any]:
    """列某 scope(对内/对外)已入库资料：名/段数/密级/有无原件。"""
    from poc_pharma.shared import knowledge_base as kb
    sc = await _kb_scope(scope, user)
    try:
        rows = await kb.list_sources(sc)
    except Exception:  # noqa: BLE001
        rows = []
    orig = await _kb_orig_names(sc)
    return {"scope": sc, "sources": [
        {"source_name": r.get("source_name"), "chunk_count": r.get("chunk_count"),
         "sensitivity": r.get("sensitivity", "internal"),
         "has_original": r.get("source_name") in orig,
         "created_at": r["created_at"].isoformat() if r.get("created_at") else None,
         # 时间感(C2)：最近命中/累计命中（旧库无列 → None/0·前端暂不读）
         "last_hit_at": r["last_hit_at"].isoformat() if r.get("last_hit_at") else None,
         "hit_count": int(r.get("hit_count") or 0)} for r in rows]}


@router.delete("/api/dashboard/kb/sources")
async def kb_delete_source(
    scope: str = "", name: str = "", user: dict[str, Any] = Depends(_boss_only),
) -> dict[str, Any]:
    from poc_pharma.shared import knowledge_base as kb
    if not name:
        raise HTTPException(status_code=400, detail="缺资料名")
    sc = await _kb_scope(scope, user)
    await _deny_shared_scope_write(sc, user)
    await _stepup_if_multi_tenant(user)   # 多租户下仍允许的删除要再验身
    res = await kb.delete_source(sc, name)
    await _kb_del_original(sc, name)   # 原件同删
    return res


# ── 聊天记录云同步（同一账号换台电脑要能看到聊天记录）──
# 存储=每账号一份会话快照(前端已剥附件的轻量 JSON)。前端拉取后按会话粒度合并(新者胜)，
# 两台设备各聊各的也不会互相覆盖。价格红线正交：存的都是出口过滤后的文本。
_CONVS_DDL = ("CREATE TABLE IF NOT EXISTS user_conversations ("
              "user_id INTEGER PRIMARY KEY, data TEXT NOT NULL, updated_at BIGINT NOT NULL)")
_CONVS_MAX_BYTES = 2 * 1024 * 1024
_convs_ready: dict[str, bool] = {}   # DDL 每进程只跑一次（复查建议：别每请求一趟）


async def _ensure_convs(conn: Any) -> None:
    if not _convs_ready.get("ok"):
        await conn.execute(_CONVS_DDL)
        _convs_ready["ok"] = True


@router.get("/api/dashboard/chat-sync")
async def conversations_pull(only: str = "", user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    uid = user.get("user_id")
    if uid is None:
        return {"data": None}
    from poc_pharma.shared import chat_inbox
    if only == "inbox":
        # 只要「服务器替你追加的那几轮」（批准后自动续办的结果）——收到新通知 / 窗口回到前台时前端轻量拉一次，不拉整份会话快照。
        # 旧前端不带这个参数 = 下面原样
        return {"inbox": await chat_inbox.pull(user)}
    # DB 故障不许伪装成「从没同步过」——data:None 会让新设备以为云端是空的，随后把残缺快照推上去覆盖全部历史。故障就 503，前
    # 端本次禁推（保云端）。
    try:
        async with db_client.get_connection() as conn:
            await _ensure_convs(conn)
            row = await conn.fetchrow(
                "SELECT data, updated_at FROM user_conversations WHERE user_id = $1", uid)
        out: dict[str, Any] = {"data": row["data"] if row else None,
                               "updated_at": int(row["updated_at"]) if row else 0}
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=503, detail="云端记录暂时不可用，稍后自动重试") from exc
    inbox = await chat_inbox.pull(user)   # E7-3：有待并入的才多这个键（没有 = 回包与改前一样）
    if inbox:
        out["inbox"] = inbox
    return out


@router.post("/api/dashboard/chat-sync")
async def conversations_push(
    body: ChatSyncPushBody, user: dict[str, Any] = Depends(current_user),
) -> dict[str, Any]:
    uid = user.get("user_id")
    data = str(body.data or "")
    if uid is None or not data:
        return {"ok": False}
    if len(data.encode("utf-8", "ignore")) > _CONVS_MAX_BYTES:
        return {"ok": False, "note": "会话记录过大，云端未同步（本地不受影响）"}
    ts = int(body.updated or 0)
    try:
        async with db_client.get_connection() as conn:
            await _ensure_convs(conn)
            # 时间戳守卫——迟到/时钟落后的旧快照不许覆盖更新的云端记录
            await conn.execute(
                "INSERT INTO user_conversations (user_id, data, updated_at) VALUES ($1,$2,$3) "
                "ON CONFLICT (user_id) DO UPDATE SET data = $2, updated_at = $3 "
                "WHERE user_conversations.updated_at <= $3",
                uid, data, ts)
    except Exception:  # noqa: BLE001
        return {"ok": False}
    _hub_sync_dels(user, data)
    return {"ok": True}


def _hub_sync_dels(user: dict[str, Any], data: str) -> None:
    """对话连续性：前端删掉的会话（同步包里的 dels 墓碑 {会话号: 删除毫秒}）→ 后台删本人这些会话在删除时刻之前的对话记录（含
    前情摘要）。删除跟着走与开关无关（开关关之前记下的也删）。fire-and-forget·永不抛。这些会话里同事生成的文件（
    shared/upload_vault·origin=output）一并删。"""
    try:
        i = data.rfind('"dels":')
        if i < 0 or data.startswith('{}', i + 7):
            return
        import asyncio
        import hashlib
        import json as _json

        from poc_pharma.shared import hub_transcript
        # 前端按 {v, convs, dels} 的顺序 stringify → dels 在最后：只解析这一小段（整包最大 2MB·每次推都整包解析太费）
        tail = data[i + 7:].rstrip()
        try:
            dels = _json.loads(tail[:-1]) if tail.endswith("}}") else (_json.loads(data) or {}).get("dels")
        except ValueError:
            dels = (_json.loads(data) or {}).get("dels")
        if not isinstance(dels, dict) or not dels:
            return
        sig = hashlib.sha1(_json.dumps(dels, sort_keys=True).encode()).hexdigest()
        who = f"{user.get('enterprise_id')}:{user.get('user_id')}"
        if _HUB_DELS_SEEN.get(who) == sig:     # 墓碑没变（每次推送都带着全部墓碑）→ 不重复删
            return
        if len(_HUB_DELS_SEEN) > 5000:
            _HUB_DELS_SEEN.clear()

        async def _pass() -> bool:
            from poc_pharma.db import conversation_store
            from poc_pharma.shared import upload_vault
            eid, uid = user.get("enterprise_id"), user.get("user_id")
            n_hub = await hub_transcript.forget_convs(eid, uid, dels)
            # 服务器记下的删除时刻（第一次见到这条墓碑时＝max(客户端, 服务器此刻)）——下面两样按同一个时刻删
            eff = await hub_transcript.effective_dels(eid, uid, dels)
            n_out = await upload_vault.forget_convs(eid, uid, eff)   # 生成的文件跟对话一起删
            # 老底账（conversation_store·老板「历史会话」那份）里同一会话号的轮次也删
            n_old = await conversation_store.forget_hub_convs(eid, uid, list(eff.items()))
            # E7-3：这些会话里服务器替你追加、还没并进去的续办结果一并删（清理而已·不算进成败：取的时候本来就按服务器记下的
            # 删除记录滤掉、30 天也自动清）
            from poc_pharma.shared import chat_inbox
            await chat_inbox.forget_convs(eid, uid, eff)
            return n_hub >= 0 and n_out >= 0 and n_old >= 0

        async def _job() -> None:
            if await _pass():
                _HUB_DELS_SEEN[who] = sig
            # 删的那一刻还在跑的那一轮 / 那次压缩可能在删除之后才落库——过一会儿按服务器时刻再删一遍（另起一个任务：调用方 / 测试等
            # 的是第一遍）
            delay = _hub_del_recheck_sec()
            if delay > 0:
                async def _again() -> None:
                    await asyncio.sleep(delay)
                    await _pass()
                t2 = asyncio.create_task(_again())
                _HUB_RECHECK_TASKS.add(t2)
                t2.add_done_callback(_HUB_RECHECK_TASKS.discard)
        t = asyncio.create_task(_job())
        _HUB_TASKS.add(t)
        t.add_done_callback(_HUB_TASKS.discard)
    except Exception:  # noqa: BLE001
        pass


_HUB_RECHECK_TASKS: set[Any] = set()


def _hub_del_recheck_sec() -> int:
    """删会话后隔多久按服务器时刻再删一遍（HUB_DEL_RECHECK_SEC·默认 120 秒·0=不复删）。"""
    try:
        return max(0, int(os.getenv("HUB_DEL_RECHECK_SEC", "120")))
    except ValueError:
        return 120


@router.get("/api/dashboard/ledgers")
async def dashboard_ledgers(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """全部台账的飞书直达链接（2.0 台账中心「打开」秒开·不绕 LLM 要链接）。

    named=13 张业务台账（精确到表）；specials=专项台账（同一 base·base 级链接）；base=整个台账 Base 入口。未接飞书 →
    url 全空，前端如实引导「配置助手」。价格红线正交（仅跳转）。中央多租户：台账在中央自家飞书里——托管企业一律回空（链
    接带 app_token·绝不外给）。
    """
    from poc_pharma.shared import tenant as _tn
    if await _tn.is_multi_tenant() and not _tn.is_home(user.get("enterprise_id")):
        return {"ledgers": [], "specials": [], "base": ""}
    from poc_pharma.feishu import ledger_links
    from poc_pharma.feishu import workspace as _ws
    try:
        named = [it for it in ledger_links.all_links() if it.get("url")]
        base = _ws.ledger_base_url()
    except Exception:  # noqa: BLE001 - 链接读取失败 → 空（前端诚实空态），不 500
        named, base = [], ""
    specials = ([{"name": n, "url": base} for n in
                 ("项目进度台账", "客户拜访台账", "客户画像台账", "市场观察台账", "员工权限台账")]
                if base else [])
    return {"ledgers": named, "specials": specials, "base": base}


@router.post("/api/dashboard/ledgers/seed-all")
async def ledgers_seed_all(user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    """老板一键：把全部业务台账 + 看板表在自己飞书里**一次性建齐**（不用等首次用到才建）。

    幂等：已有的表复用、只补缺的。未接飞书业务 base → 诚实返回 skipped（先接飞书再建）。中央多租户：台账建在中央自家的
    飞书里——托管企业一律拒。
    """
    await _deny_on_multi_tenant("飞书台账", user)
    from poc_pharma.shared import onboarding
    r = await onboarding.seed_ledgers()
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision("ledgers_seed_all", operator=str(user.get("open_id", "") or ""),
                     created=len(r.get("created", [])), failed=len(r.get("failed", [])))
    except Exception:  # noqa: BLE001
        pass
    return r


# 全格式：文档（含老格式/WPS/苹果三件套·本机转换）、网页（只取可见文字）、Lottie 动画、手机/相机照片（
# HEIC/AVIF/RAW/Live Photo/Motion Photo/SVG/APNG…）——格式表统一在 media_reader
def _kb_exts() -> tuple[str, ...]:
    from poc_pharma.shared import eng_files as _ef
    from poc_pharma.shared import media_reader as _mr
    # 工程文件：要看文件头才认的共用扩展名（.sch / .brd / .xml / .hex / .obj / .tgz …）也放进来——收件时不拦，读的时候按内容
    # 决定（认不出就如实说读不了，不会把普通文件当工程文件）
    return tuple(dict.fromkeys(_mr.DOC_EXTS + _mr.IMAGE_EXTS + _ef.sniffed_exts()))


_KB_UPLOAD_EXTS = _kb_exts()


def _zip_member_name(info: Any) -> str:
    """zip 规范：没标 UTF-8 flag 的文件名按 cp437 存——Windows 打包的中文名实际是 GBK，
    直接用是乱码；还原字节再按 GBK 解。"""
    name = info.filename
    if info.flag_bits & 0x800:      # UTF-8 flag
        return name
    try:
        return name.encode("cp437").decode("gbk")
    except Exception:  # noqa: BLE001
        return name


def _expand_zip(zname: str, raw: bytes, cap: int) -> tuple[list[tuple[str, bytes]], list[dict[str, str]]]:
    """zip 解成 (文件名, 内容) 列表（纯内存、不落盘=无路径穿越面）。

    防 zip 炸弹三闸：单文件 cap（同散文件 20MB）、总解压 300MB、条数 200。
    非文档格式跳过并如实汇总，绝不静默吞。
    """
    import io
    import zipfile

    out: list[tuple[str, bytes]] = []
    failed: list[dict[str, str]] = []
    try:
        zf = zipfile.ZipFile(io.BytesIO(raw))
    except Exception:  # noqa: BLE001
        return [], [{"name": zname, "note": "压缩包损坏或不是 zip 格式"}]
    skipped, total = 0, 0
    for info in zf.infolist():
        if info.is_dir():
            continue
        mpath = _zip_member_name(info)
        name = mpath.rsplit("/", 1)[-1] or "资料"
        if "__MACOSX" in mpath or name.startswith("."):
            continue                                   # mac 打包垃圾/隐藏文件
        if not name.lower().endswith(_KB_UPLOAD_EXTS):
            skipped += 1
            # 逐个报名字（上传 12 个只见 5 篇、不知道谁被跳了——总数不够，要点名）
            if skipped <= 20:
                from poc_pharma.shared import kb_media as _km
                note = ("视频/音频不支持打包在压缩包里，请单独选择该文件上传（会自动转写入库）"
                        if _km.is_media(name)
                        else "不支持的格式（收文档/表格/演示/网页/图片照片；视频语音请单独上传）")
                failed.append({"name": name, "note": note})
            continue
        if len(out) >= 200:
            failed.append({"name": zname, "note": "压缩包内文档超 200 个，只取前 200 个（其余请分批）"})
            break
        if int(info.file_size) > cap:
            failed.append({"name": name, "note": "超过 20MB 上限，请拆分"})
            continue
        total += int(info.file_size)
        if total > 300 * 1024 * 1024:
            failed.append({"name": zname, "note": "压缩包解压后超 300MB，请分批上传"})
            break
        try:
            out.append((name, zf.read(info)))
        except Exception:  # noqa: BLE001
            failed.append({"name": name, "note": "解压失败"})
    if skipped > 20:
        failed.append({"name": zname,
                       "note": f"另有 {skipped - 20} 个非文档文件已跳过（支持文档/表格/演示/网页/图片照片）"})
    return out, failed


@router.post("/api/dashboard/kb/upload")
async def kb_upload(
    files: list[UploadFile] = File(...), scope: str = "", sensitivity: str = "",
    user: dict[str, Any] = Depends(_boss_only),
) -> dict[str, Any]:
    """知识库手动上传资料（"上传入口在哪"）：PDF/Word/PPT/Excel/文本 → 抽文字入库。

    支持 **zip 压缩包**（内存内解包逐文档入库）与**文件夹**（前端 webkitdirectory 展平成多文件，这里放宽到 100 个/次）。
    与聊天附件上传分开：这里是**建库**（进知识库、以后反复问），聊天上传是**问一次**。抽不出文字/不支持的格式 → 诚实报
    出来，绝不喂乱码假装入库。密级默认"内部"，可入库后在资料列表改（对外/内部/机密——机密=检索层物理隔离）；也可上传时
    直接带`sensitivity=confidential|internal|public`（机密资料无论开关一律不送云端看图）。

    多模态精读：扫描件/图片/HEIC/带图表的 PDF·PPT·Word 照旧先本机抽字当场入库，再进**后台串行队列**用本机多模态模型（
    或老板开了的云端看图）精读、按原名覆盖入库；一个字都抽不出来的不再直接判失败，而是登记「后台识别中」等精读结果。进
    度见 /kb/vision-status。
    """
    # 函数级公共依赖统一在**函数体最顶**绑定——分支内 import 会把名字在整个函数里局部化，另一分支先用到 → UnboundLocalError
    # → 整批 500。
    import asyncio as _aio

    from poc_pharma.feishu.ingest import extract_document_text
    from poc_pharma.shared import kb_media, kb_vision
    from poc_pharma.shared import knowledge_base as kb

    sc = await _kb_scope(scope, user)
    await _deny_shared_scope_write(sc, user)   # 托管企业不许往中央对外客服库里写（访客会看到）
    ok: list[dict[str, Any]] = []
    failed: list[dict[str, str]] = []
    queued: list[dict[str, str]] = []              # 音视频：即收即回，后台转写(kb_media)
    _sens = sensitivity if sensitivity in ("public", "internal", "confidential") else "internal"
    _eid = user.get("enterprise_id")
    _set_billing_ctx(user)                         # 云端看图（老板开了才有）按本企业入账
    try:
        _vis_on = kb_vision.cloud_enabled(_eid) or await kb_vision.local_available(_eid)
    except Exception:  # noqa: BLE001 精读是增强项，判不了就按原路
        _vis_on = False
    # 服务端在我们这里（hosted）：本机识别（精读 / 音视频转写）按用量扣积分——积分不够时文件照常入库、只是不做精读，并说人话。
    # 私有化 / 计费总开关关着：allowed 恒真、不碰库（一行行为都不变·锁）
    from poc_pharma.shared import compute_billing as _cb
    try:
        _ai_points = await _cb.allowed(_eid)
    except Exception:  # noqa: BLE001 判不了 = 放行（与积分闸同口径·fail-open）
        _ai_points = True
    # 单份文档收件上限：50MB（对齐 PDF 收件口径）——建库全走本地抽字/本地 OCR，不经 Claude 原生 document 块，所以没有 31MB
    # API 限制，只防内存/磁盘被超大件打爆。
    cap = int(os.getenv("KB_UPLOAD_DOC_MAX_MB", "50")) * 1024 * 1024
    zcap = 100 * 1024 * 1024                       # 压缩包本体上限（内含文档另按 cap 逐个查）
    pending: list[tuple[str, bytes]] = []
    _scans: list[dict[str, Any]] = []              # 每份的查毒结果（回给界面显示「已查毒·安全」/「未启用查毒」）
    # 原来是裸切片 `[:100]`，超出的文件既不进 ok/failed/queued、也不进文件台账（闸①因此看不见）→ 老板一次选 150 份，50 份人
    #间蒸发还报"全部成功"。直接违反铁律①「一份都不许静默消失」。现在超出的**如实记成失败**，让老板知道要分批。
    _files_all = list(files or [])
    _max_files = 100
    for _f in _files_all[_max_files:]:
        failed.append({"name": _f.filename or "资料",
                       "note": f"一次最多传 {_max_files} 份，这一份没处理——请分批再传一次"})
    for f in _files_all[:_max_files]:
        name = f.filename or "资料"
        is_zip = name.lower().endswith(".zip")
        is_media = kb_media.is_media(name)
        fcap = kb_media.max_bytes() if is_media else (zcap if is_zip else cap)
        # 先看声明大小/限量读，别整段进内存再拒（并发大文件=RAM 尖峰 OOM 连坐）
        if getattr(f, "size", None) and int(f.size) > fcap:
            failed.append({"name": name, "note": f"超过 {fcap // (1024 * 1024)}MB 上限，请拆分"})
            continue
        if is_media and not _ai_points:
            # hosted 积分不够：音视频不转写（转写就是识别·按用量扣积分）——收之前就说，不白收几 GB 再删
            failed.append({"name": name, "note": _cb.MSG["kb_no_points_media"]})
            continue
        if is_media:
            # 收之前先看暂存盘够不够：解析缓冲 + 我们这份 = 约 2 倍文件大小，再留 1GB 余量。
            _declared = int(getattr(f, "size", 0) or 0)
            if _declared:
                _need = _declared * 2 + (1 << 30)
                _free = kb_media.free_bytes()
                if _free and _free < _need:
                    failed.append({"name": name,
                                   "note": f"暂存空间不足（还剩 {_free // (1 << 30)}GB，这份需要约 "
                                           f"{_need // (1 << 30)}GB）——请清理磁盘或分段上传"})
                    continue
            # 视频/音频（多大的都能传）：**边收边写盘**，绝不整包进内存——原来 `await f.read()` 会把整个文件读进 RAM，5GB 视频直接把
            # 容器打爆。落盘后把**路径**交给后台，转写全程也走路径版（内存与文件大小无关）。第10轮漏网红：这里原有一句分支内
            # `import contextlib`——Python 作用域规则下contextlib 在**整个函数**里变成局部名，纯文档批次没走媒体分支就到 3140 行用它
            # → UnboundLocalError → 整批 500、一份都进不了库。删掉即用模块级 import（第 13 行）。
            import tempfile as _tf
            # mkstemp 原来在 try 外面，暂存目录不可写时 PermissionError 会一路抛穿整个端点 → HTTP 500 → **同一批里的文档一份都进不
            # 了库、文件台账零行**（直接违反「一份都不许静默消失」）。现在失败只影响这一份，如实记成 failed。
            try:
                _fd, _mpath = _tf.mkstemp(prefix="kbm_up_", dir=kb_media._spill_dir())
            except Exception:  # noqa: BLE001
                failed.append({"name": name, "note": "暂存空间不可用，请联系管理员检查磁盘"})
                continue
            _n = 0
            try:
                with os.fdopen(_fd, "wb") as _fh:
                    while True:
                        _blk = await f.read(4 * 1024 * 1024)
                        if not _blk:
                            break
                        _n += len(_blk)
                        if _n > fcap:
                            raise ValueError("over_cap")
                        _fh.write(_blk)
            except Exception as _e:  # noqa: BLE001
                with contextlib.suppress(OSError):
                    os.remove(_mpath)
                failed.append({"name": name,
                               "note": (f"超过 {fcap // (1024 * 1024 * 1024)}GB 上限，请拆分"
                                        if str(_e) == "over_cap" else "接收失败，请重传")})
                continue
            if _n == 0:
                with contextlib.suppress(OSError):
                    os.remove(_mpath)
                failed.append({"name": name, "note": "空文件"})
                continue
            # 先查毒再识别（落了盘的按路径查）——拦下的删掉暂存件、记成失败
            _scan = await _universal_scan(name, None, "kb", user, path=_mpath)
            _scans.append({"name": name, **_scan})
            if _scan.get("blocked"):
                with contextlib.suppress(OSError):
                    os.remove(_mpath)
                failed.append({"name": name, "note": _scan.get("message") or ""})
                continue
            # 竞态：必须**先把 queued 行落库、再 spawn**。反过来的话，短音频可能在端点末尾记台账之前就转写完并 mark()（匹配 0 行）→
            # 随后插入的 queued 行永远没人翻 → 上线闸① 恒不过，而界面上 queued 行还没有「忽略」按钮 = 死锁。末尾那次记账去掉之后，
            # **这里成了唯一一次记账**——它失败就意味着台账里既没有 queued 也没有 ok/failed 行，转写完 mark() 匹配 0 行，闸① 判「全
            # 部处理完」放行 → 故障方向从"卡死"翻成"静默消失"，同样违反铁律①。所以改成fail-closed：记不上账就**不启动转写**，当场判
            # 失败并如实告诉老板重传。
            _booked = 0
            try:
                from poc_pharma.shared import kb_intake_status as _kis
                _booked = await _kis.record([{"name": name, "status": "queued", "size": _n,
                                              "note": "后台转写中"}],
                                            eid=user.get("enterprise_id"), scope=sc,
                                            by=str(user.get("account", "") or ""))
            except Exception:  # noqa: BLE001
                _booked = 0
            if not _booked:
                with contextlib.suppress(OSError):
                    os.remove(_mpath)
                failed.append({"name": name, "note": "系统忙，这一份没能登记上，请重新上传这一份"})
                continue
            _fr = None
            if _vis_on and kb_media.media_kind(name) == "video":
                _conf = _sens == "confidential"

                async def _fr(frames: list[bytes], _c: bool = _conf) -> str:
                    return await kb_vision.frame_reader(frames, eid=_eid, confidential=_c)
            # requeue_spec：被重启打断后自愈重排时，按同样口径重建画面识别（企业+密级·只存这两个值）sensitivity：上传时选的密级带到
            # 入库——原来漏传，选了机密的音视频按「内部」入库
            kb_media.spawn(sc, name, uploaded_by=str(user.get("open_id", "") or ""), path=_mpath,
                           frame_reader=_fr,
                           requeue_spec={"fr": {"eid": _eid, "conf": _sens == "confidential"}} if _fr else None,
                           sensitivity=_sens, eid=_eid)
            queued.append({"name": name,
                           "note": "已接收，后台转写中（长视频需要较久，完成后自动进资料列表）"})
            continue
        raw = await f.read(fcap + 1)
        if not raw:
            failed.append({"name": name, "note": "空文件"})
            continue
        if len(raw) > fcap:
            failed.append({"name": name, "note": f"超过 {fcap // (1024 * 1024)}MB 上限，请拆分"})
            continue
        # 先查毒再识别——拦下的不入库、不落盘，如实记成失败
        _scan = await _universal_scan(name, raw, "kb", user)
        _scans.append({"name": name, **_scan})
        if _scan.get("blocked"):
            failed.append({"name": name, "note": _scan.get("message") or ""})
            del raw
            continue
        # （第10轮·建库主入口）：这里原来是 `pending.append((name, raw))`——**整批文档的字节一直攥到循环结束**（单批 100 份 ×
        # 20MB = 2GB），实测 60 份就把900m 存量客户打死，100 份（端点自己的上限）连 1600m 新装也被杀。而 要的正是"文件夹整个拖
        # 进来建库"。改成**逐份落盘、只留路径**，解析时再逐份读回。
        _web_zip = False
        if is_zip:
            try:
                import io as _io
                import zipfile as _zf

                from poc_pharma.shared import media_reader as _mr
                with _zf.ZipFile(_io.BytesIO(raw)) as _z:
                    _web_zip = _mr.is_web_project(_z.namelist())
            except Exception:  # noqa: BLE001
                _web_zip = False
            if not _web_zip:
                # 电路板资料包（整套 Gerber + 钻孔 / ODB++）：要整包一起读才是「一块板」——当成一份资料，不拆开逐个入库
                try:
                    from poc_pharma.shared import eng_reader as _er
                    _web_zip = _er.is_eng(name, raw)
                except Exception:  # noqa: BLE001
                    _web_zip = False
        if is_zip and _web_zip:
            # 网页项目整包（html+js/css）：当成一份资料——可见文字当场入库，纯动画再后台渲染看图
            _p = _spill_bytes(raw)
            if _p:
                pending.append((name, _p))
            else:
                failed.append({"name": name, "note": "暂存空间不可用，请联系管理员检查磁盘"})
        elif is_zip:
            items, zfailed = _expand_zip(name, raw, cap)
            failed.extend(zfailed)
            for _nm, _rw in items:
                _p = _spill_bytes(_rw)
                if _p:
                    pending.append((_nm, _p))
                else:
                    failed.append({"name": _nm, "note": "暂存空间不可用，请联系管理员检查磁盘"})
            del items
        else:
            _p = _spill_bytes(raw)
            if _p:
                pending.append((name, _p))
            else:
                failed.append({"name": name, "note": "暂存空间不可用，请联系管理员检查磁盘"})
        raw = b""            # 立刻释放这一份的字节引用
    # 入库按 source_name 幂等覆盖 → 同一次文件夹上传里的同名文件（不同子目录的「说明.docx」）会**互相覆盖**，回执却报两份都
    # 已入库 = 静默丢一份。这里给重名的补后缀。
    _seen_names: dict[str, int] = {}
    for _i in range(len(pending)):
        _nm, _rw = pending[_i]     # _rw 现在是**路径**（第10轮起整批不再压字节）
        _cnt = _seen_names.get(_nm, 0) + 1
        _seen_names[_nm] = _cnt
        if _cnt > 1:
            _base, _dot, _ext = _nm.rpartition(".")
            _k = _cnt
            while True:      # 补的后缀可能又跟批里已有的「名字(2).ext」撞 → 一直找到不撞为止
                _new = f"{_base}({_k}).{_ext}" if _dot else f"{_nm}({_k})"
                if _new not in _seen_names:
                    break
                _k += 1
            _seen_names[_new] = 1
            pending[_i] = (_new, _rw)
    samples: list[str] = []
    # 同上：压缩包展开后的文档也不许静默丢（多个 zip 合计超限时以前是无声消失）
    _max_docs = 200
    for _n, _ in pending[_max_docs:]:
        failed.append({"name": _n, "note": f"本次待入库文档超过 {_max_docs} 篇，这一篇没处理——请分批再传"})
    for name, _path in pending[:_max_docs]:
        try:
            raw = await _aio.to_thread(_read_spilled, _path)
        except Exception:  # noqa: BLE001
            failed.append({"name": name, "note": "暂存文件读不回来了，请重传这一份"})
            continue
        # 老格式/WPS/苹果三件套：先在本机隔离容器转成 docx/pptx/xlsx——转换后的字节用于抽字与图表精读，
        # 入库仍用原名（老板在资料列表里看到的还是他传的那个文件）
        _rname, _rraw = name, raw
        try:
            from poc_pharma.shared import media_reader as _mr
            if _mr.ext_of(name) in _mr.CONVERT_TARGET:
                _cn, _cr = await _aio.to_thread(_mr.convert_legacy, name, raw)
                if _cr:
                    _rname, _rraw = _cn, _cr
        except Exception:  # noqa: BLE001
            pass
        try:
            # 解析是 CPU 重活（PDF/Office），丢线程池——原来同步跑在 main 事件循环上，
            # 一份大 PDF 就能把 5 bot + webhook 全堵住（与飞书路第12轮红②同款、一起收）。
            text, notes = await _aio.to_thread(extract_document_text, _rname, _rraw)
        except Exception:  # noqa: BLE001
            text, notes = "", ["解析出错"]
        with contextlib.suppress(OSError):
            os.remove(_path)          # 读回来了就把暂存删掉，磁盘不翻倍占用
        if not (text or "").strip():
            # #2 本地 OCR 兜底（扫描件/图片型 PDF/图片文件·不出内网）——常规抽不出才走，慢但能入库。tesseract/渲染是同步重活，**必须
            # 丢线程池**——dashboard 与飞书 webhook 同一事件循环，直接跑会把 bot 全停几十分钟 + /health 探活失败被 watchdog 判死重启。
            try:
                from poc_pharma.shared.ocr import extract_with_ocr
                text, ocr_notes = await _aio.to_thread(extract_with_ocr, name, raw)
                notes = list(dict.fromkeys((notes or []) + ocr_notes))   # 加密/损坏说明两层都会给·去重
            except Exception:  # noqa: BLE001
                pass
        _vkind = ""
        if _vis_on:
            try:
                _vkind = await _aio.to_thread(kb_vision.plan, _rname, _rraw, text or "")
            except Exception:  # noqa: BLE001
                _vkind = ""
        _vjob = {"kind": _vkind, "eid": _eid, "sensitivity": _sens,
                 "uploaded_by": str(user.get("open_id", "") or ""),
                 "read_as": _rname if _rname != name else ""}
        if not (text or "").strip():
            if _vkind and not _ai_points:   # hosted 积分不够：一个字都抽不出的扫描件 / 图片暂时识别不了
                failed.append({"name": name, "note": _cb.MSG["kb_no_points_scan"]})
                continue
            if _vkind:
                # 与音视频同一纪律：**先登记 queued 行、再起后台**；登记不上就不起，当场判失败。
                _booked = 0
                try:
                    from poc_pharma.shared import kb_intake_status as _kis
                    _booked = await _kis.record([{"name": name, "status": "queued", "size": len(raw),
                                                  "note": "后台识别中"}],
                                                eid=_eid, scope=sc, by=str(user.get("account", "") or ""))
                except Exception:  # noqa: BLE001
                    _booked = 0
                if _booked and kb_vision.spawn(sc, name, _rraw, local_text="", queued_row=True, **_vjob):
                    queued.append({"name": name, "note": "已接收，后台用多模态模型识别中"
                                                         "（扫描件/图片按页处理，完成后自动进资料列表）"})
                    continue
                if _booked:
                    with contextlib.suppress(Exception):
                        await _kis.mark(name, "failed", scope=sc, note="暂存空间不可用，请重传这一份")
            failed.append({"name": name,
                           "note": "；".join(notes) or "没能抽出文字（请换更清晰的版本或转成文字版）"})
            continue
        try:
            r = await kb.ingest_document_whole(sc, name, text, sensitivity=_sens)
            # 对客库安全闸拒收(skipped=external_guard)或 0 段,都**不是成功**——原先一律进 ok,老板看到「已入库，可直接提问」实际库里
            # 0 段(资料静默丢失)。
            if r.get("skipped") or not r.get("chunks"):
                issues = r.get("issues") or []
                failed.append({"name": name, "note": "；".join(str(x) for x in issues)
                               or "未入库（内容为空或未通过对外资料检查）"})
                continue
            # 第13轮红③：抽取层的截断提示（>20万字截尾/xlsx 每表>500行截尾/编码还原）原来在
            # 成功路径被整个扔掉——台账 note 空、回执空，「一字不落」防线被上游绕空。
            # 现在 ok 行如实带上（下面台账 rows 读 x.get("note") 自动跟上）；分卷提示同理。
            _note_parts = [str(x) for x in (notes or []) if str(x).strip()]
            if str(r.get("note", "") or "").strip():
                _note_parts.append(str(r["note"]))
            if _vkind and not _ai_points:   # hosted 积分不够：照常入库（普通识别），只是不做精读
                _note_parts.append(_cb.MSG["kb_no_points"])
            elif _vkind and kb_vision.spawn(sc, name, _rraw, local_text=text, queued_row=False, **_vjob):
                _note_parts.append("后台正在精读图表/扫描内容，完成后自动更新")
            ok.append({"name": name, "chunks": r.get("chunks", 0),
                       "note": "；".join(_note_parts)})
            await _kb_store_original(sc, name, raw)   # 原件留存(预览用·失败不影响入库)
            samples.append(text[:2000])
        except Exception:  # noqa: BLE001
            failed.append({"name": name, "note": "入库失败，请重试"})
    if ok:
        # ⁺¹⁰：传了资料 → 自动识别行业+生成企业企业专属配置回传中央（非投射客户端自动 no-op）。
        from poc_pharma.shared import soul_builder
        soul_builder.fire_and_forget(samples)
    # 文件级零遗漏台账（交上来的每一份都必须有明确状态，一份都不许静默消失）。上线闸① 直接看这张表：还有 failed/queued 就不
    # 放行。
    ledger_warn = ""
    try:
        from poc_pharma.shared import kb_intake_status
        # **queued 的不能在这里再记一次**。它们在 spawn 之前就已经落库了，而 record() 是破坏性 DELETE+INSERT——短音频可能在端点
        # 还没返回时就转写完并mark('ok')，这里再写一遍等于把 ok 打回 queued，而且此后再没人翻它→ 上一轮刚修掉的死锁**换个位置复
        # 活**（闸① 永久红、界面又没有「忽略」按钮）。
        rows = ([{"name": x["name"], "status": "ok", "chunks": x.get("chunks", 0),
                  "note": x.get("note", "")} for x in ok]
                + [{"name": x["name"], "status": "failed", "note": x.get("note", "")} for x in failed])
        if rows:
            _n = await kb_intake_status.record(rows, eid=user.get("enterprise_id"), scope=sc,
                                               by=str(user.get("account", "") or ""))
            # 记不全 → **明说**。否则这些文件在「资料处理情况」里根本不存在，闸① 还判「全部处理完」放行，老板以为都进库了。
            if _n < len(rows):
                ledger_warn = f"有 {len(rows) - _n} 份没能登记进资料台账，请稍后在资料列表里核对"
    except Exception:  # noqa: BLE001 记台账失败绝不反噬上传结果
        ledger_warn = "资料台账暂时写不进去，请稍后在资料列表里核对这一批是否齐全"
    # 知识库资料台账（飞书多维表格·"上传的知识库也要落库到多维表格"）——best-effort
    try:
        from poc_pharma.feishu import kb_ledger
        kb_ledger.fire_and_forget_uploads(
            [{**x, "status": "ok"} for x in ok] + [{**x, "status": "failed"} for x in failed]
            + [{**x, "status": "queued"} for x in queued],
            scope=sc, by=str(user.get("account", "") or ""))
    except Exception:  # noqa: BLE001
        pass
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision("kb_upload", operator=str(user.get("open_id", "") or ""),
                     ok=len(ok), failed=len(failed), queued=len(queued))
    except Exception:  # noqa: BLE001
        pass
    return {"ok": ok, "failed": failed, "queued": queued, "scans": _scans,   # scans：每份的查毒结果
            "ledger_warn": ledger_warn, "sensitivity": _sens,   # 回显密级：旧后端没有这一项=前端知道选的密级没生效
            "note": "红线材料请到「价格红线」单独上传——知识库这边不做红线识别"}


class RenderFetchBody(BaseModel):
    token: str
    method: str = "GET"
    url: str
    headers: dict[str, str] = {}
    body_b64: str = ""


@router.post("/api/internal/render-fetch", include_in_schema=False)
async def internal_render_fetch(body: RenderFetchBody) -> dict[str, Any]:
    """隔离容器里的浏览器渲染在线简历时，每个子请求回调这里代取。

    鉴权=本进程刚签的一次性令牌（只在那次渲染期间有效·带请求数/字节预算）；代取走与抓链接同一个
    `_guarded_request`（http/https·80/443·解析全公网·连上核对端）。不合规一律 403，那边中止该请求。"""
    import base64

    from poc_pharma.shared import resume_formats
    try:
        raw = base64.b64decode(body.body_b64) if body.body_b64 else None
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail="bad body") from exc
    r = await resume_formats.proxy_fetch(body.token, body.method.upper(), body.url, body.headers, raw)
    if r is None:
        raise HTTPException(status_code=403, detail="denied")
    status, hdrs, data = r
    return {"status": status, "headers": hdrs, "body_b64": base64.b64encode(data).decode("ascii")}


class SelfhealBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    actions: list[str] | None = None      # 不传=全部白名单动作
    force: bool = False                   # 跳过限频（手动排障用；哨兵从不传）


@router.post("/api/internal/selfheal", include_in_schema=False)
async def internal_selfheal(request: Request, body: SelfhealBody = SelfhealBody()) -> dict[str, Any]:
    """运维自愈（巡检修复 Agent 第 1 层）：宿主机哨兵每 10 分钟调一次，白名单动作逐个检查、该修的修。

    鉴权=本机 Redis 里的内部令牌 + 请求不带任何转发头 + 来源回环/私网（selfheal.internal_guard）；
    经隧道/反代来的公网请求一律 403。未知动作 → 400。全确定性、零 AI、不删数据不改配置。"""
    from poc_pharma.shared import selfheal
    await selfheal.internal_guard(request)
    try:
        return await selfheal.run(body.actions, force=bool(body.force))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="unknown action") from exc


@router.get("/api/dashboard/kb/vision-status")
async def kb_vision_status(
    scope: str = "", user: dict[str, Any] = Depends(_boss_only),
) -> dict[str, Any]:
    """资料多模态精读进度：正在精读哪几份/到第几页、本机模型是否在加载（首次约半分钟）、最近结果、
    两档开关现状（本机默认开·云端默认关）。"""
    from poc_pharma.shared import kb_vision
    sc = await _kb_scope(scope, user)
    out = await kb_vision.status(sc)
    eid = user.get("enterprise_id")
    out["local_on"] = kb_vision.local_configured(eid)
    out["cloud_on"] = kb_vision.cloud_enabled(eid)
    return out


@router.get("/api/dashboard/kb/media-results")
async def kb_media_results(
    scope: str = "", user: dict[str, Any] = Depends(_boss_only),
) -> dict[str, Any]:
    """音视频后台转写的结果回执（前端上传后轮询报喜/报忧·最近 50 条 7 天）。"""
    from poc_pharma.shared import kb_media
    sc = await _kb_scope(scope, user)
    return {"items": await kb_media.recent_results(sc)}


@router.post("/api/dashboard/kb/research")
async def kb_research(
    body: KbResearchBody, user: dict[str, Any] = Depends(_biz_viewer),
) -> dict[str, Any]:
    """深度研究：复杂问题→拆子问题→跨多篇资料综合带出处答案（boss/manager·价格红线正交）。

    scope 必须过 _kb_scope 归一到本企业——原先直取请求体,多租户下客户端传 internal:{别家eid} 即可读别家库;**加了「研究
    自动沉淀」后更升级成跨企业写入/投毒**。计费只按积分；每次用量照常按积分扣。"""
    await _points_gate(user)
    _set_billing_ctx(user)
    from poc_pharma.shared import deep_research
    scope = await _kb_scope(body.model_dump(), user)
    try:
        return await deep_research.research(str(body.query), scope, eid=user.get("enterprise_id"))
    except Exception as exc:  # noqa: BLE001 - 综合阶段异常原来裸 500 直出客户
        # 流式版有 error 帧兜底，非流式没有——断粮/瞬时故障时买了深研的客户点一下=报错页。
        print(f"[kb-research] 非流式研究失败(已兜底): {type(exc).__name__}")
        await _silent_alert("深研非流式失败", type(exc).__name__, user.get("enterprise_id"))
        return {"error": "研究中断，请稍后再试"}


@router.post("/api/dashboard/kb/research-stream")
async def kb_research_stream(
    body: KbResearchStreamBody, user: dict[str, Any] = Depends(_biz_viewer),
):
    """深度研究·流式直播：SSE 逐阶段回报（拆解→检索→查漏→综合），最后带完整结果。

    等 10-20 秒的黑盒变成看得见的"AI 在干活"。客户端断开 → 取消研究任务（不白烧 token，
    Redis 研究锁经 research 的 finally 释放）。鉴权/价格红线与 /kb/research 完全同一口径。
    """
    await _points_gate(user)   # 门取消 → 积分闸（与非流式同一道门）
    _set_billing_ctx(user)   # 计费归属：create_task 会拷贝上下文，研究全程带企业归因
    import asyncio
    import json as _json

    from fastapi.responses import StreamingResponse

    from poc_pharma.shared import deep_research

    q = str(body.query)
    scope = await _kb_scope(body.model_dump(), user)   # 同 /kb/research:归一到本企业,禁客户端指定别家库
    queue: asyncio.Queue = asyncio.Queue()

    def _prog(stage: str, detail: dict[str, Any]) -> None:
        queue.put_nowait({"stage": stage, **(detail or {})})

    async def _run() -> None:
        try:
            r = await deep_research.research(q, scope, progress=_prog, eid=user.get("enterprise_id"))
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            r = {"error": "研究中断，请重试"}
        await queue.put({"done": r})

    async def _gen():
        # 自查：task 在生成器内起——响应体从未被消费就断开时，生成器不进入、研究压根不启动（原先 create_task 在外面，这个窗口会
        # 白烧整程 token）。
        task = asyncio.create_task(_run())
        try:
            while True:
                try:
                    item = await asyncio.wait_for(queue.get(), 15)
                except TimeoutError:
                    yield ": keepalive\n\n"   # 综合阶段最长几十秒无帧——保活防隧道掐连接
                    continue
                yield f"data: {_json.dumps(item, ensure_ascii=False)}\n\n"
                if "done" in item:
                    return
        finally:
            task.cancel()   # 客户端断开→停研究（已完成时 cancel 是 no-op）

    return StreamingResponse(_gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.post("/api/dashboard/kb/research-export")
async def kb_research_export(
    body: KbResearchExportBody, user: dict[str, Any] = Depends(_biz_viewer),
):
    """研究结果一键导出 Word 报告。纯排版：内容=前端回传的已过价格红线的答案。"""
    from fastapi.responses import Response

    from poc_pharma.shared import lockdown as _ld
    if await _ld.is_locked(user.get("enterprise_id")):   # Argus 紧急锁定：导出暂停
        raise HTTPException(status_code=423, detail=_ld.EXPORT_PAUSED)

    from poc_pharma.generators.research_report import build_research_docx, report_lang
    from poc_pharma.shared.rx_filter import filter_rx_price

    q = str(body.query)[:500]
    answer = str(body.answer)[:20000]
    answer = filter_rx_price(answer, answer)   # 价格红线加深一层：回传体自含 Rx 标记+价 → 兜掉
    sources = [str(s)[:200] for s in (body.sources or [])][:50]
    # E8-4：英文 / 马来语的研究导出英马版 Word（按研究问题 → 研究答案判·中文 = 原来那份）
    data = build_research_docx(q, answer, sources, report_lang(q, answer))
    return Response(
        content=data,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": 'attachment; filename="research-report.docx"'})


@router.get("/api/dashboard/memory-stats")
async def memory_stats(user: dict[str, Any] = Depends(_biz_viewer)) -> dict[str, Any]:
    """团队记忆总览（记忆中枢 2.0·boss/manager）：分层清单+冷库规模+召回引擎。

    只回结构与计数，不回记忆内容本身（内容注入走 Agent 链路、层层过价格红线）。
    """
    from poc_pharma.shared import memory_router as mr

    layers = [{"id": lay.id, "name": lay.name, "tier": lay.tier, "scope": lay.scope}
              for lay in mr.LAYERS.values()]
    entries = 0
    try:
        import redis.asyncio as aioredis
        r = aioredis.from_url(os.getenv("REDIS_URL", "redis://poc_pharma_redis:6379/0"),
                              decode_responses=True, socket_connect_timeout=2, socket_timeout=2)
        eid = user.get("enterprise_id")
        scanned = 0
        # set 去重（自查）：eid 为 None 时两个模式相同，扫两遍会把条数翻倍
        for pat in {f"mem_archive:{eid}:*", "mem_archive:None:*"}:
            async for key in r.scan_iter(match=pat, count=100):
                entries += int(await r.llen(key) or 0)
                scanned += 1
                if scanned >= 200:   # 封顶防慢扫
                    break
    except Exception:  # noqa: BLE001
        pass
    from poc_pharma.shared.feature_flags import ff
    return {
        "layers": layers,
        "router_on": ff("MEMORY_ROUTER", default=True),   # 默认开
        "recall_backend": "智能检索" if os.getenv("MEMORY_RECALL_VECTOR", "0") == "1" else "关键词",
        "handoff_on": ff("HANDOFF_CONTEXT", default=True),   # 默认开
        "archive_entries": entries,
    }


@router.get("/api/dashboard/kb/source-content")
async def kb_source_content(
    scope: str = "", name: str = "", user: dict[str, Any] = Depends(_boss_only),
) -> dict[str, Any]:
    """授权查看一篇资料全文（含机密·Fix4）：机密资料 Agent 检索不到，老板这里仍可核对。"""
    from poc_pharma.shared import knowledge_base as kb
    if not name:
        raise HTTPException(status_code=400, detail="缺资料名")
    return await kb.get_source_content(await _kb_scope(scope, user), name)


@router.post("/api/dashboard/kb/sources/sensitivity")
async def kb_set_sensitivity(
    body: KbSensitivityBody, user: dict[str, Any] = Depends(_boss_only),
) -> dict[str, Any]:
    """改资料密级：confidential=机密→Agent 立即检索不到(不用删)。"""
    from poc_pharma.shared import knowledge_base as kb
    name = str(body.name or "")
    if not name:
        raise HTTPException(status_code=400, detail="缺资料名")
    sc = await _kb_scope(body.model_dump(), user)
    await _deny_shared_scope_write(sc, user)
    return await kb.set_sensitivity(sc, name, str(body.sensitivity))


@router.post("/api/dashboard/kb/clear")
async def kb_clear_scope(
    body: KbClearBody, user: dict[str, Any] = Depends(_boss_only),
) -> dict[str, Any]:
    """换新：清空某 scope 全部资料（清旧再导新）。整库清空=高危 → 要最近 10 分钟内验过身。"""
    from poc_pharma.shared import knowledge_base as kb
    sc = await _kb_scope(body.model_dump(), user)
    await _deny_shared_scope_write(sc, user)   # 多租户禁企业清共享客服库
    await _stepup.require_recent(user)    # 先拒再验身：被拒的不必白验一次
    res = await kb.clear_scope(sc)
    await _kb_del_original(sc)   # 原件同清
    return res


# ── 知识库自测（每企业按自己资料出题→跑检索→给分）──
@router.post("/api/dashboard/kb/self-test")
async def kb_self_test_run(
    body: KbSelfTestBody = KbSelfTestBody(), user: dict[str, Any] = Depends(_boss_only),
) -> dict[str, Any]:
    """启动自测（后台异步跑 200 题·立即返回）：AI 按本企业知识库出题、跑检索、给 recall@k / MRR。

    之前同步跑必超公网 100s 网关上限（524）。现在 POST 只启动，前端轮询 GET 看进度/结果。
    """
    from poc_pharma.shared import kb_self_test
    # 这里原来直取 `body.scope or KB_INTERNAL_SCOPE`，**不走 _kb_scope**→ 多租户下上传落 `internal:{eid}`、自测却恒跑裸
    # `internal`（前端传的是空 body）。于是自测在一个空库上跑：出不了题 → 不写记录 → 上线闸③ 恒判「测的不是当前知识库」，提
    # 示让他重跑，重跑还是跑在同一个空 scope 上 = 永远上不了线（本机实测到过这个死循环）。
    scope = await _kb_scope(body.model_dump(), user)
    n = int(body.n or 0) or int(os.getenv("KB_SELFTEST_QUESTIONS", "200"))
    running = await kb_self_test.get_progress(user.get("enterprise_id"))
    if not (running and running.get("phase") in ("gen", "eval")):
        await _points_gate(user)   # 出题那批模型调用先过积分闸
    _set_billing_ctx(user)         # 后台自测任务继承本上下文 → 出题调用记到本企业（原来托管下不扣）
    if running and running.get("phase") in ("gen", "eval"):
        return {"started": False, "note": "正在自测中，请稍候", "progress": running}
    # start_async 先抢锁再 spawn：抢不到会诚实回 started=False（进度键过期但锁还在的窗口也不会假启动）
    return await kb_self_test.start_async(
        scope, enterprise_id=user.get("enterprise_id"), n=n, created_by=str(user.get("account", "")))


@router.get("/api/dashboard/kb/self-test")
async def kb_self_test_last(user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    """自测进度+最近结果（前端轮询）。running=当前进度(没在跑为null)；last 含未命中题目详情。"""
    from poc_pharma.shared import kb_self_test
    out: dict[str, Any] = {"last": None, "running": None}
    try:
        out["running"] = await kb_self_test.get_progress(user.get("enterprise_id"))
    except Exception:  # noqa: BLE001
        pass
    try:
        out["last"] = await kb_self_test.last_result(user.get("enterprise_id"))
    except Exception:  # noqa: BLE001
        pass
    return out


@router.post("/api/dashboard/kb/self-test/recheck")
async def kb_self_test_recheck(
    body: KbSelfTestRecheckBody, user: dict[str, Any] = Depends(_boss_only),
) -> dict[str, Any]:
    """单题复测：点未命中列表某题 → 立刻重跑该题检索，看现在命中没有。补传资料/调密级后不用重跑全量，点一下即知这题好没好。"""
    from poc_pharma.shared import kb_self_test
    q = str(body.q).strip()
    expected = str(body.expected).strip()
    if not q or not expected:
        raise HTTPException(status_code=400, detail="缺题目或期望来源")
    # 同上：单题复测也必须跑在老板真正的那个库上（多租户下裸 internal 是空的 → 恒不命中）
    scope = await _kb_scope(body.model_dump(), user)
    return await kb_self_test.recheck_one(scope, q, expected)


@router.get("/api/dashboard/flows")
async def dashboard_flows(user: dict[str, Any] = Depends(_biz_viewer)) -> dict[str, Any]:
    """业务流程看板（借鉴④·boss/manager 只读）：进行中/最近流程与当前步骤。空=诚实空态。"""
    from poc_pharma.shared import flow_engine
    try:
        rows = await flow_engine.flow_status("", eid=user.get("enterprise_id"))
    except Exception:  # noqa: BLE001 - 库未就绪 → 空
        rows = []
    return {"flows": rows}


@router.post("/api/dashboard/flows")
async def dashboard_flow_start(
    body: FlowStartBody, user: dict[str, Any] = Depends(_biz_viewer),
) -> dict[str, Any]:
    """确定性启动业务流程（弹窗输入的项目名经 AI 转述丢失 →台账「未标注」空跑）。老板填的名字**直落 flow 主体**，不再经任何转
    述。"""
    from poc_pharma.shared import flow_engine
    subject = str(body.subject).strip()[:60]
    tpl = str(body.template or "project_delivery").strip()
    r = await flow_engine.create_flow(tpl, subject, operator=str(user.get("account", "")),
                                      eid=user.get("enterprise_id"))
    if r.get("error"):
        raise HTTPException(status_code=400, detail=r["error"])
    return r


@router.post("/api/dashboard/flows/advance")
async def dashboard_flow_advance(
    body: FlowAdvanceBody, user: dict[str, Any] = Depends(_biz_viewer),
) -> dict[str, Any]:
    """人工确认推进当前步（0/7 永卡的活口——凭据留痕、绝不静默跳步）。"""
    from poc_pharma.shared import flow_engine
    r = await flow_engine.manual_advance(
        str(body.subject).strip()[:60], str(body.note).strip()[:200],
        operator=str(user.get("account", "")), eid=user.get("enterprise_id"))
    if r.get("error"):
        raise HTTPException(status_code=400, detail=r["error"])
    return r


@router.get("/api/dashboard/market-watch")
async def dashboard_market_watch(
    limit: int = 30, user: dict[str, Any] = Depends(_biz_viewer),
) -> dict[str, Any]:
    """市场观察台账应用内直读——机会池内容不用跳飞书，市场调研页直接列。读不到（未接飞书/台账空）→ 诚实空列表。"""
    from poc_pharma.shared import tenant as _tenant
    if await _tenant.is_multi_tenant():
        # 市场观察台账是**实例级**飞书表、无企业列。fail-closed 空；单租户客户实例照常直读。
        return {"items": [], "count": 0}
    try:
        from poc_pharma.feishu.market_watch_board import list_market_watch
        r = await list_market_watch(limit=max(1, min(int(limit or 30), 100)))
        return {"items": r.get("items") or [], "count": r.get("count") or 0}
    except Exception:  # noqa: BLE001 - 未接飞书/网络失败 → 空（前端显示喂料指引）
        return {"items": [], "count": 0}


@router.get("/api/dashboard/reviewer-stats")
async def reviewer_stats(user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    """审查员战报（借鉴②）：近30天审了几条/改了几条·按 AI 同事分——开关才有说服力。
    数据源=audit_log 元数据留痕（无任何聊天原文）。库未就绪→诚实零。"""
    from poc_pharma.db.db_client import get_connection
    from poc_pharma.shared import tenant as _tenant
    if await _tenant.is_multi_tenant():   # 复核:audit_log 无企业维度,多租户不给跨栈聚合数
        return {"days": 30, "reviewed": 0, "revised": 0, "discarded": 0, "by_agent": {}}
    try:
        async with get_connection() as conn:
            rows = await conn.fetch(
                "SELECT event, COALESCE(fields->>'agent','') AS agent, COUNT(*) AS n "
                "FROM audit_log WHERE event IN ('reviewer_pass','reviewer_revised','reviewer_discarded') "
                "AND ts >= NOW() - INTERVAL '30 days' GROUP BY event, agent")
        passed = sum(int(r["n"]) for r in rows if r["event"] == "reviewer_pass")
        revised = sum(int(r["n"]) for r in rows if r["event"] == "reviewer_revised")
        discarded = sum(int(r["n"]) for r in rows if r["event"] == "reviewer_discarded")
        by_agent: dict[str, dict[str, int]] = {}
        for r in rows:
            a = by_agent.setdefault(r["agent"] or "unknown", {"pass": 0, "revised": 0})
            a["revised" if r["event"] == "reviewer_revised" else "pass"] += int(r["n"])
        return {"days": 30, "reviewed": passed + revised + discarded, "revised": revised,
                "discarded": discarded, "by_agent": by_agent}
    except Exception:  # noqa: BLE001
        return {"days": 30, "reviewed": 0, "revised": 0, "discarded": 0, "by_agent": {}}


@router.get("/api/dashboard/audit-chain")
async def audit_chain_verify(user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    """审计链体检（借鉴①·防篡改存证）：重算最近留痕的哈希链环+对链头。断链=有人改过历史留痕（GSP 检查/争议取证用）。只 boss
    可见。"""
    from poc_pharma.shared import observability
    from poc_pharma.shared import tenant as _tenant
    if await _tenant.is_multi_tenant():   # 复核:链是全栈口径,多租户下不对单一企业开放
        return {"ok": False, "checked": 0, "unchained": 0, "broken": [],
                "head_match": False, "error": "multi-tenant"}
    try:
        return await observability.verify_chain()
    except Exception:  # noqa: BLE001 - 库未就绪 → 诚实报不可用而非假绿
        return {"ok": False, "checked": 0, "unchained": 0, "broken": [],
                "head_match": False, "error": "unavailable"}


# ── 成本总览──
# 后台自动任务清单：老板看得见每项在什么时候跑、花不花积分、能不能关。
# 诚实口径（逐条查过代码才写的，别按直觉填）：
#   · loose_ends / team_pulse / standup ＝**每次运行都真的调 AI 跑一遍**，然后才决定要不要
#     在群里说话——所以「今天没说话」≠「今天没花积分」。这正是老板觉得贵却找不到出处的地方。
#   · secretary_report 每 5 分钟只是**查一下队列**，队列空就直接返回、不调 AI ＝ 空跑不花积分。
#   · team_feed 由「办成事」事件触发、带节流，不定时。
# 计费口径：vendor_usage 只按 operator 归因，定时任务的 operator 一律是空串 → 能算出
# 「后台自动 vs 人主动」的总账，**但分不到具体某个任务头上**（要分得开需给每个任务加埋点，
# 而 operator 有 14+ 处下游消费、不能为了统计乱改）。所以任务级只给「跑几次/贵不贵」的定性，
# 绝不编造每个任务花了多少分。
# 「钱花在哪」按同事分：只认前端认识的代号（六位同事 + 系统 + 团队动态），别的（输出质检 / 快速判断 /识别·出片算力 / 被
# 丢弃的重试…）一律并进「其他」——顾客可见面不许冒出英文技术标签。
_COST_AGENT_CODES: frozenset[str] = frozenset({"orchestrator", "sales", "client", "cockpit", "concierge", "secretary",
                                               "constant", "team_feed"})


def _cost_agent_bucket(agent: Any) -> str:
    a = str(agent or "").strip()
    return a if a in _COST_AGENT_CODES else "其他"


def _cost_is_human(operator: Any) -> bool:
    """这行用量是不是「人主动用」：有发起人 open_id、或网页会话行 `dash:{企业}` 才算；空 / `ent:{企业}` 占位都算后台——`ent:`
    是算力行（C）与没人发起的后台模型调用（段落背景 / 精读重排 / 简历补打 / 音视频孤儿重排·
    usage_tracker.mark_background 打标记的上下文里落的行）。"""
    op = str(operator or "").strip()
    if not op:
        return False
    try:
        from poc_pharma.shared import usage_tracker
        return not op.startswith(usage_tracker.ENT_OPERATOR_PREFIX)
    except Exception:  # noqa: BLE001
        return True


_AUTO_TASKS: list[dict[str, Any]] = [
    {"key": "FF_MORNING_STANDUP", "name": "早会互聊", "schedule": "每天 08:30",
     "cost": "high", "toggleable": True,
     "note": "几位 AI 同事依次发言碰一次头，是所有后台任务里最花积分的一项。"},
    {"key": "FF_LOOSE_ENDS", "name": "遗漏巡检", "schedule": "每天 11:00、16:30",
     "cost": "medium", "toggleable": True,
     "note": "查超期跟进和卡住的项目，有发现才在群里提醒。注意：没发现也已经查过一遍了（照常花积分）。"},
    {"key": "FF_TEAM_PULSE", "name": "白天动态", "schedule": "每天 15:00",
     "cost": "medium", "toggleable": True,
     "note": "当天值班的 AI 同事用真数据在群里说一句。没话说就不发，但同样已经跑过一遍。"},
    {"key": "FF_TEAM_FEED", "name": "办成事播报", "schedule": "办成事时触发（有节流）",
     "cost": "low", "toggleable": True,
     "note": "同事办成值得说的事才播报一句并通知您；按事件触发，不是定时跑。"},
    {"key": "FF_SECRETARY_REPORT", "name": "秘书主动汇报", "schedule": "每 5 分钟查一次",
     "cost": "low", "toggleable": True,
     "note": "只是查一下有没有要汇报的事，没有就直接结束、不花积分。默认关着。"},
    # 知识库段落背景（shared/kb_contextual）：上传后后台处理，按资料长短花积分；关了已写的背景向量后台改回原样
    {"key": "FF_KB_CONTEXT", "name": "资料段落背景", "schedule": "上传资料后在后台处理（以前的资料每天补一部分）",
     "cost": "low", "toggleable": True,
     "note": "非机密资料会请云端 AI 为每一段写一句背景，帮助更准地找到；机密资料不会上云。大约每一万字几个积分。"},
    # 客户对话事实整理（shared/biz_facts）：话题预筛命中、对话静下来后才整理一次；每企业每天封顶
    {"key": "FF_BIZ_FACTS", "name": "客户对话事实整理", "schedule": "客户在各渠道说完一段话、静下来后在后台整理（每天封顶）",
     "cost": "low", "toggleable": True,
     "note": "从客户说的话里整理出验收、付款承诺、交期、数量或规格变更、投诉、竞品、价格异议，放进业务全景供核对——只当参考，"
             "改不了系统里的价格和金额。一般每段对话不到 1 个积分。"},
    # 字段映射建议（shared/field_mapping）：外部系统里企业自建的字段，后台请 AI 建议对到哪个统一字段（老板确认才生效）
    {"key": "FF_FIELD_MAP_SUGGEST", "name": "字段映射建议", "schedule": "每 6 小时看一次（有新的自建字段才整理·每天封顶）",
     "cost": "low", "toggleable": True,
     "note": "只把字段名和去掉具体数字、联系方式的样本特征发给云端 AI 出建议；建议要老板确认才生效。没有新字段就不花积分。"},
    {"key": "", "name": "当日总结", "schedule": "每天 23:00",
     "cost": "low", "toggleable": False,
     "note": "给各位同事发一条「交今天的总结」通知，本身不怎么花积分。暂不支持关闭。"},
    {"key": "", "name": "流程巡检", "schedule": "每天 09:30",
     "cost": "low", "toggleable": False,
     "note": "照台账推进卡住的流程，走的是规则不是 AI，基本不花积分。暂不支持关闭。"},
]


async def _central_usage(days: int) -> dict[str, Any] | None:
    """私有化客户机：从中央拉本企业近 days 天按天、按用途的扣分（/config/points?usage=N·实例令牌只看得到自己那家）。
    中央还没升级（回包没有 usage）/ 没配中央地址 / 拉不到 → None（调用方诚实标「暂时统计不到」，绝不拿本地 0 分冒充）。"""
    if edition.is_community():
        return None
    base = (os.getenv("SOUL_REMOTE_URL") or os.getenv("ANTHROPIC_BASE_URL") or "").rstrip("/")
    tok = os.getenv("SOUL_TOKEN") or os.getenv("ANTHROPIC_API_KEY") or ""
    if not base or not tok:
        return None
    try:
        import httpx

        from poc_pharma.shared.central_headers import instance_headers
        async with httpx.AsyncClient(timeout=8) as c:
            r = await c.get(f"{base}/config/points", params={"usage": int(days)}, headers=instance_headers(tok))
        if r.status_code != 200:
            return None
        u = (r.json() or {}).get("usage")
        return u if isinstance(u, dict) and isinstance(u.get("daily"), list) and "total" in u else None
    except Exception:  # noqa: BLE001
        return None


async def _community_cost(out: dict[str, Any], days: int) -> None:
    """社区版：不收积分，模型费直接付给模型厂商——成本页改给「估算花费（美元）」。按用量行里记的真实成本合计
    （价目表估算，以厂商账单为准）；读不到就不给这几项。"""
    out["billing"] = "off"
    out["balance"] = {"points": 0, "ok": True, "in_grace": False, "grace_until": None, "level": "ok"}
    out["note"] = "社区版不收积分。花费按各模型公开价目估算，实际以模型厂商的账单为准。"
    try:
        async with db_client.get_connection() as conn:
            rows = await conn.fetch(
                "SELECT agent, SUM(cost_micro_usd) AS c, SUM(calls) AS n FROM vendor_usage "
                "WHERE day >= CURRENT_DATE - ($1::int - 1) GROUP BY agent", days)
    except Exception:  # noqa: BLE001
        return
    by: dict[str, list[int]] = {}
    for r in rows:
        b = by.setdefault(_cost_agent_bucket(r["agent"]), [0, 0])
        b[0] += int(r["c"] or 0)
        b[1] += int(r["n"] or 0)
    out["cost_usd"] = {
        "total": round(sum(v[0] for v in by.values()) / 1_000_000, 4),
        "calls": sum(v[1] for v in by.values()),
        "by_agent": sorted(({"agent": k, "usd": round(v[0] / 1_000_000, 4), "calls": v[1]} for k, v in by.items()),
                           key=lambda x: x["usd"], reverse=True)}


@router.get("/api/dashboard/cost-overview")
async def cost_overview(days: int = 30, user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    """老板成本总览：还剩多少积分、这段时间花在哪、后台任务能不能关、下个月大概花多少。

    只用积分口径（客户可见面禁 tokens/模型名/美元）。价格红线正交：全程不碰任何价格。每一路独立兜底——某一路取不到数就
    诚实标空，绝不让整个面板 500。
    """
    days = max(1, min(int(days or 30), 90))
    eid = user.get("enterprise_id")
    out: dict[str, Any] = {"days": days}

    # ① 余额水位 + 断供原因（连带发现：老板原来在面板上根本看不到自己还剩多少）
    try:
        from poc_pharma.shared import points
        # 与「我的积分」同口径（透支上限批）：投射态读中央（唯一计费权威·本地库是永远充不进的幽灵钱包——原来这里读本地，投射客户
        # 的面板显示的不是中央真实余额）；中央拉不到 → 回退本地，不 500。
        st: dict[str, Any] | None = None
        if points.is_projection_client():
            st = await points.fetch_central_points_state()
        if st is None:
            st = await points.points_state(int(eid)) if eid is not None else {}
        bal = int(st.get("balance", 0) or 0)
        gu = st.get("grace_until")   # points_state/中央都已给 ISO 串（原来再 .isoformat() → 缓冲期整块不可用）
        out["balance"] = {
            "points": bal,
            "ok": bool(st.get("ok", True)),
            "in_grace": bool(st.get("in_grace", False)),
            "grace_until": (gu.isoformat() if hasattr(gu, "isoformat") else (str(gu) if gu else None)),
            "level": ("exhausted" if bal <= 0 else "low" if bal < 1000 else "ok"),
        }
    except Exception:  # noqa: BLE001
        out["balance"] = {"error": "unavailable"}

    # ② 服务状态：停用/授权到期时**直说原因**（原来只有一句「服务已暂停」，老板不知道为什么）
    try:
        from poc_pharma.shared import instance_gate
        suspended, licensed = instance_gate.is_suspended(), instance_gate.license_ok()
        out["service"] = {
            "active": (not suspended) and licensed,
            "reason": ("远程停用（欠费或服务商暂停）" if suspended
                       else "" if licensed else "系统授权已到期"),
        }
    except Exception:  # noqa: BLE001
        out["service"] = {"active": True, "reason": ""}

    # ③ 用量：后台自动 vs 人主动 + 按同事分 + 每日趋势 + 月耗预估
    projected_client = False
    try:
        from poc_pharma.shared import points as _pts
        from poc_pharma.shared import tenant
        projected_client = _pts.is_projection_client()
        if await tenant.is_multi_tenant():
            # vendor_usage 无企业维度（PRIMARY KEY 里没有 enterprise_id）——多租户下给不出
            # 单个企业的真实用量，与 reviewer_stats/audit-chain 同口径：诚实说不可用，不假造。
            out["usage"] = {"unavailable": "multi-tenant"}
        else:
            async with db_client.get_connection() as conn:
                rows = await conn.fetch(
                    "SELECT day, operator, agent, SUM(points) AS pts, SUM(calls) AS calls "
                    "FROM vendor_usage WHERE day >= CURRENT_DATE - ($1::int - 1) "
                    "GROUP BY day, operator, agent", days)
            auto = sum(int(r["pts"] or 0) for r in rows if not _cost_is_human(r["operator"]))
            human = sum(int(r["pts"] or 0) for r in rows if _cost_is_human(r["operator"]))
            # 后台任务也真扣分（usage_tracker 按本企业扣·reason=usage_deduct_bg）——运行次数照样给，单次不足 1 分的调用先累计、满 1
            # 分才扣，所以「次数多、分数少」是正常的。
            auto_calls = sum(int(r["calls"] or 0) for r in rows if not _cost_is_human(r["operator"]))
            human_calls = sum(int(r["calls"] or 0) for r in rows if _cost_is_human(r["operator"]))
            by_agent: dict[str, int] = {}
            by_agent_calls: dict[str, int] = {}
            by_day: dict[str, int] = {}
            for r in rows:
                a = _cost_agent_bucket(r["agent"])
                by_agent[a] = by_agent.get(a, 0) + int(r["pts"] or 0)
                by_agent_calls[a] = by_agent_calls.get(a, 0) + int(r["calls"] or 0)
                d = r["day"].strftime("%m-%d") if r["day"] else ""
                by_day[d] = by_day.get(d, 0) + int(r["pts"] or 0)
            total = auto + human
            # 月耗预估：按「有记录的天数」求日均再 ×30。用 0 天兜底防除零；不足 7 天标注不可靠。
            counted = len(by_day) or 1
            out["usage"] = {
                "total_points": total,
                "auto_points": auto,          # 后台自动任务（operator 空＝定时/系统发起）
                "human_points": human,        # 人主动使用（员工/老板发消息）
                "auto_calls": auto_calls,     # 后台跑了多少次
                "human_calls": human_calls,
                # 后台任务 就真扣分（原来按「这段时间后台扣没扣到分」判，小调用累计不满 1 分时会被误标成「未计积分」）——恒 True；留着这
                # 个键是给还没升级的旧桌面端（它见 False 才显示「未计积分」）
                "auto_billed": True,
                "by_agent": sorted(
                    ({"agent": k, "points": v, "calls": by_agent_calls.get(k, 0)}
                     for k, v in by_agent.items()),
                    key=lambda x: x["points"], reverse=True),
                "daily": [{"day": k, "points": by_day[k]} for k in sorted(by_day)],
                "days_counted": len(by_day),
                "projected_month": round(total / counted * 30),
                "projection_reliable": len(by_day) >= 7,   # 不足一周＝样本太少，前端要标注
            }
            if projected_client:
                # 私有化客户机本地库不扣分（中央网关是唯一计费权威）——积分数原来恒 0。积分改用中央账本（按天 / 按用途·与「积分明细」同
                # 一本账）；「人主动 / 后台」中央分不出，只给次数、积分那两项给 None（前端显示「—」），绝不拿本地 0 分冒充。中央拉不到
                # → 诚实标不可用。
                cu = await _central_usage(days)
                if cu is None:
                    out["usage"] = {"unavailable": "central"}
                else:
                    c_daily = [{"day": str(x.get("day") or "")[5:10], "points": int(x.get("points") or 0)}
                               for x in cu.get("daily") or [] if isinstance(x, dict)]
                    c_total = int(cu.get("total") or 0)
                    c_days = len([x for x in c_daily if x["day"]])
                    out["usage"].update({
                        "total_points": c_total,
                        "auto_points": None, "human_points": None,
                        "split_points": False,   # 「人主动 / 后台」只有次数、没有积分拆分
                        "by_agent": [{"agent": str(x.get("purpose") or "AI 同事服务"),
                                      "points": int(x.get("points") or 0), "calls": int(x.get("calls") or 0)}
                                     for x in cu.get("by_purpose") or [] if isinstance(x, dict)],
                        "daily": c_daily,
                        "days_counted": c_days,
                        "projected_month": round(c_total / (c_days or 1) * 30),
                        "projection_reliable": c_days >= 7,
                        "source": "central",
                    })
    except Exception:  # noqa: BLE001
        out["usage"] = {"unavailable": "error"}
    if edition.is_community():
        await _community_cost(out, days)

    # ④ 后台任务清单 + 当前开关状态
    try:
        from poc_pharma.shared import runtime_flags
        out["auto_tasks"] = [
            {**t, "on": (runtime_flags.is_on(t["key"]) if t["key"] else True)}
            for t in _AUTO_TASKS
        ]
    except Exception:  # noqa: BLE001
        out["auto_tasks"] = []

    if edition.is_community():
        return out
    # 原文「后台这部分目前不计入您的积分（所以积分显示 0）」台真扣分起就不成立了——改成现状
    out["note"] = (
        "「后台自动」= 定时任务和 AI 同事自己发起的；「人主动」= 您和员工发消息用掉的。"
        "两部分都按实际用量扣积分；单次用量不足 1 分的会先累计、满 1 分再扣，所以有时次数多、分数少。"
        "任务级只标注花得多少，不拆到每项具体分数：定时任务在账上记的是同一个发起人，"
        "拆不开的部分我们不猜。下月预估 = 这段时间的日均 × 30。"
    )
    if projected_client:
        out["note"] += "积分数字来自服务方的计费记录（与「积分明细」同一本账）；「人主动 / 后台」两项只统计次数。"
    return out


@router.get("/api/dashboard/flags")
async def get_flags(user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    from poc_pharma.shared import hosting, runtime_flags
    from poc_pharma.shared import tenant as _tenant
    eid = user.get("enterprise_id") if await _tenant.is_multi_tenant() else None
    # hosted：界面据此换开关说明——服务端在我们这里时本机识别按用量扣积分、关本地优先要说清占服务器存储
    snap = runtime_flags.snapshot(eid=int(eid) if eid is not None else None)
    return {"flags": snap, "hosted": hosting.is_hosted()}


@router.post("/api/dashboard/flags")
async def set_flag(
    body: SetFlagBody, user: dict[str, Any] = Depends(_boss_only_stepup),
) -> dict[str, Any]:
    """老板开/关某个管控开关(FF_RBAC=权限管控 / FF_CHAT_BOUNDARY=员工聊天边界)。

    多租户： 曾一刀切禁改（settings:* 全栈生效·改一家=改所有家）——现改写**本企业覆盖层**（settings:ent:{eid} hash），
    只影响自己家；单租户照旧写全局键=行为不变。
    """
    from poc_pharma.shared import runtime_flags
    from poc_pharma.shared import tenant as _tenant
    eid = None
    if await _tenant.is_multi_tenant():
        eid = user.get("enterprise_id")
        if eid is None:   # 解析不出归属（旧 token/vendor）→ 仍拒改，绝不落回全局键
            raise HTTPException(status_code=403, detail="当前账号未绑定企业，无法调整功能开关")
        # 这 5 个开关只有**定时任务**在读，而定时任务无请求上下文=恒走全局层——企业覆盖写了也管不住它们，面板显示「已关」任务却
        # 照跑照扣积分=UI 撒谎。多租户栈上对这几个诚实拒改（真客户=单租户写全局键，行为完全正确不受此限）。
        _scheduler_only = {"FF_MORNING_STANDUP", "FF_TEAM_PULSE", "FF_LOOSE_ENDS",
                           "FF_TEAM_FEED", "FF_SECRETARY_REPORT", "FF_GOALS", "FF_BG_YIELD"}
        if body.name in _scheduler_only:
            raise HTTPException(status_code=403,
                                detail="该后台任务开关在共享演示环境由运维统一管理（正式部署环境可自助开关）")
    # （「面板只动未表态项」适配）：on=null → 清除本层显式表态，回到未表态由下层接管D1 留痕：谁改的=当前登录账号（显式传·不
    # 靠上下文猜）
    r = await runtime_flags.set_flag(
        body.name, body.on,
        eid=int(eid) if eid is not None else None,
        by=str(user.get("account", "")))
    if "error" in r:
        raise HTTPException(status_code=400, detail=r["error"])
    # 写全局键时若有企业覆盖层压着 → 诚实告知（那些企业看不到这次改动），绝不静默
    if eid is None:
        shadows = runtime_flags.shadowing_enterprises(body.name)
        if shadows:
            r["shadowed_by_enterprises"] = shadows
            r["note"] = f"{len(shadows)} 家企业对该开关有自己的覆盖设置，本次全局改动对它们不生效"
    return r


@router.get("/api/dashboard/debug-config")
async def debug_config(user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    """配置自检一览（origins map 借鉴）：每个开关的生效值+来自哪一层+各层原始表态。

    「面板改了为什么不生效」从查三处（Redis 全局键/企业 hash/env）变一次调用。
    只读诊断端点，不含任何密钥/模型名/技术计量（客户可见面口径不受影响——boss 专属）。
    """
    from poc_pharma.shared import runtime_flags
    from poc_pharma.shared import tenant as _tenant
    eid = user.get("enterprise_id") if await _tenant.is_multi_tenant() else None
    _eid = int(eid) if eid is not None else None
    flags = runtime_flags.explain(eid=_eid)
    # 时间戳：三块「什么时候、谁改的」——每块各自 fail-soft，拿不到给空不给错
    try:
        flag_changes = await runtime_flags.flag_log(50, eid=_eid)     # D1 开关改动留痕（按企业隔离）
    except Exception:  # noqa: BLE001
        flag_changes = []
    try:
        from poc_pharma.jinnang.jinnang_loader import jinnang_version_info
        prompt_version = jinnang_version_info()                        # D4 提示词/知识包版本+签发日期
    except Exception:  # noqa: BLE001
        prompt_version = {"version": "", "signed_at": "", "age_days": None, "source": "unknown"}
    try:
        from poc_pharma.shared import secret_age
        secret_ages = secret_age.secret_ages()                         # D5 密钥年龄（只有天数没有值）
    except Exception:  # noqa: BLE001
        secret_ages = {}
    return {
        "flags": flags,
        "layer_order": ["enterprise", "global", "env", "default"],
        "notes": [
            "生效顺序：enterprise（本企业覆盖）> global（全局设置）> env（部署配置）> default（出厂默认）",
            "后台定时任务（晨会/巡检等）无请求上下文，恒走 global 层——enterprise 覆盖对它们不生效",
            "把某开关恢复出厂：POST /api/dashboard/flags 传 on=null 清除本层表态",
        ],
        "flag_changes": flag_changes,
        "prompt_version": prompt_version,
        "secret_ages": secret_ages,
    }


# ── 长期目标：老板面板=唯一的建/停/续/调预算入口
# （权限不对称：员工工具只能读自己的+标 complete/blocked；只有老板显式下达才建目标）──


async def _goal_eid(user: dict[str, Any]) -> int | None:
    eid = user.get("enterprise_id")
    if eid is not None:
        return int(eid)
    from poc_pharma.shared import tenant
    return await tenant.own_eid()


@router.get("/api/dashboard/goals")
async def goals_list(user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    from poc_pharma.shared import goals, runtime_flags
    try:
        rows = await goals.list_goals(eid=await _goal_eid(user))
    except Exception as exc:  # noqa: BLE001 - b：DB 降级给人话 503，不许 500 裸异常
        print(f"[goals] 列表失败: {type(exc).__name__}: {exc}")
        raise HTTPException(status_code=503, detail="长期目标服务暂时不可用，请稍后再试") from None
    return {
        "enabled": runtime_flags.is_on("FF_GOALS"),
        "agents": list(goals.GOAL_AGENTS),
        "agent_names": dict(goals._PERSONA),   # 前端显示花名不显示服务名
        "default_budget": goals.default_budget(),
        "goals": rows,
    }


@router.post("/api/dashboard/goals")
async def goals_create(
    body: GoalCreateBody, user: dict[str, Any] = Depends(_boss_only),
) -> dict[str, Any]:
    from poc_pharma.shared import goals
    # 计费只按积分；所有企业可建，续跑消耗照旧按积分扣（续跑经 /ask·积分用尽由 _blocked_by_points 拦）。建目标先过积分闸：
    # 积分已用尽时建了也跑不动，当场说清楚比建完卡住好。
    await _points_gate(user)
    try:
        r = await goals.set_goal(body.agent, body.objective, body.points_budget,
                                 created_by=str(user.get("account", "")),
                                 eid=await _goal_eid(user))
    except Exception as exc:  # noqa: BLE001
        print(f"[goals] 建目标失败: {type(exc).__name__}: {exc}")
        raise HTTPException(status_code=503, detail="长期目标服务暂时不可用，请稍后再试") from None
    if "error" in r:
        raise HTTPException(status_code=400, detail=r["error"])
    return r


@router.post("/api/dashboard/goals/action")
async def goals_action(
    body: GoalActionBody, user: dict[str, Any] = Depends(_boss_only),
) -> dict[str, Any]:
    from poc_pharma.shared import goals
    try:
        gid = int(body.goal_id or 0)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="goal_id 必须是数字") from None
    if not gid:
        raise HTTPException(status_code=400, detail="缺 goal_id")
    try:
        r = await goals.goal_action(gid, body.action, eid=await _goal_eid(user),
                                    points_budget=body.points_budget)
    except Exception as exc:  # noqa: BLE001
        print(f"[goals] 目标动作失败: {type(exc).__name__}: {exc}")
        raise HTTPException(status_code=503, detail="长期目标服务暂时不可用，请稍后再试") from None
    if "error" in r:
        raise HTTPException(status_code=400, detail=r["error"])
    return r


# ── 客户画像（管理监控页读·本地权威表·价格红线正交无价格字段）──
@router.get("/api/dashboard/customer-profiles")
async def customer_profiles(user: dict[str, Any] = Depends(_biz_viewer)) -> dict[str, Any]:
    """客户画像列表（boss/manager）。本地权威表，绝无任何药品价格字段。空租户→空列表(诚实空态)。"""
    from poc_pharma.db import customer_profile
    try:
        rows = await customer_profile.list_profiles(50, eid=user.get("enterprise_id"))
    except Exception:  # noqa: BLE001 库未就绪 → 空
        rows = []
    return {"profiles": [{
        "customer_name": r.get("customer_name"),
        "institution_type": r.get("institution_type"),
        "scale_tier": r.get("scale_tier"),
        "category_pref": r.get("category_pref"),
        "price_sensitivity": r.get("price_sensitivity"),
        "decision_maker": r.get("decision_maker"),
        "cooperation_stage": r.get("cooperation_stage"),
        "pain_points": r.get("pain_points"),
        "loyalty": r.get("loyalty"),
    } for r in rows]}


# ── 销售总览（销售面板真数据·基于财务单据级金额·价格红线正交无单价）──
# 权限=boss+manager（复审 🟠2）：总营收/回款率/全员业绩榜属【经营数据】， 铁律只对 boss+manager 可见，不放行 sales 角色
# （销售员看全公司经营数据=越权可见）。
@router.get("/api/dashboard/sales-overview")
async def sales_overview(user: dict[str, Any] = Depends(_biz_viewer)) -> dict[str, Any]:
    """销售面板：报价总额/单数/客单价/转化 + Top 销售。数据源=财务报表(订单单据级金额)，绝不含药品单价。"""
    from poc_pharma.agents.cockpit.capabilities.financial_report import generate_financial_report
    try:
        fin = await generate_financial_report(30, eid=user.get("enterprise_id"))
    except Exception:  # noqa: BLE001
        fin = {}
    return {
        "revenue": fin.get("revenue", 0),
        "orders": fin.get("orders", 0),
        "avg_order": fin.get("avg_order", 0),
        "collection_rate": fin.get("collection_rate", 0),
        "top_sales": (fin.get("top_sales") or [])[:5],
    }


# ── 系统运行真实健康（上线状态 + Redis/DB/飞书连通·无任何造假计数）──
# 微信 ClawBot 通道探活缓存（60s）：开一次面板别打一次 gateway
_WECHAT_PROBE_CACHE: dict[str, Any] = {"ts": 0.0, "on": False}


async def _wechat_gateway_alive() -> bool:
    """微信通道探活：env WECHAT_GATEWAY_URL（本机 OpenClaw gateway，微信 ClawBot 的后端）配了才探。

    任何 HTTP 响应（含 4xx）=进程活着=通道在线；没配/连不通=False（诚实灰灯，绝不摆设）。
    """
    url = os.getenv("WECHAT_GATEWAY_URL", "").strip()
    if not url:
        return False
    import time as _t
    if _t.time() - _WECHAT_PROBE_CACHE["ts"] < 60:
        return bool(_WECHAT_PROBE_CACHE["on"])
    on = False
    try:
        import httpx
        async with httpx.AsyncClient(timeout=2) as c:
            r = await c.get(url)
            on = r.status_code < 600
    except Exception:  # noqa: BLE001
        on = False
    _WECHAT_PROBE_CACHE.update(ts=_t.time(), on=on)
    return on


@router.get("/api/dashboard/system-status")
async def system_status(user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    """系统运行真实健康信号：是否上线 + Redis/Postgres/飞书连通。全部真探活，无假数据。

    中央多租户：上线状态按本企业读；飞书/企业微信/微信/对外客服地址是**中央自家**的配置——托管企业看到的只是它自己的（
    没有就是没接入），绝不把中央的飞书连通状态当成它的。"""
    from poc_pharma.shared import go_live, tenant
    try:
        online = await go_live.online_for(user.get("enterprise_id"))
    except Exception:  # noqa: BLE001
        online = True
    _hosted_other = await tenant.is_multi_tenant() and not tenant.is_home(user.get("enterprise_id"))
    redis_ok = False
    try:
        import redis.asyncio as aioredis
        r = aioredis.from_url(os.getenv("REDIS_URL", "redis://poc_pharma_redis:6379/0"),
                              socket_connect_timeout=2, socket_timeout=2)
        await r.ping()
        redis_ok = True
    except Exception:  # noqa: BLE001
        redis_ok = False
    db_ok = False
    try:
        async with db_client.get_connection() as conn:
            await conn.fetchval("SELECT 1")
        db_ok = True
    except Exception:  # noqa: BLE001
        db_ok = False
    if _hosted_other:
        # 托管企业：中央的飞书/企微/微信/公网客服都不是它的——如实显示「未接入」，不探中央凭证
        return {"online": online, "redis_ok": redis_ok, "db_ok": db_ok,
                "feishu_configured": False, "feishu_live": False, "feishu_why": _HOSTED_FEISHU_WHY,
                "wecom_on": False, "wechat_on": False, "kefu_url": ""}
    # 飞书项走单一真相(feishu_provision.unified_status)——env/面板库任一有凭证=已配置,真换 token 成功=连通。绿灯只给「连通」;
    # 已配置但连不上=黄;没配=灰。绝不再 env 存在性冒充健康。
    try:
        from poc_pharma.shared import feishu_provision
        _fs = await feishu_provision.unified_status()
    except Exception:  # noqa: BLE001
        _fs = {"configured": bool(os.getenv("FEISHU_APP_ID")), "live": False, "why": "状态探测异常"}
    # 多 IM 接入真状态（绝不摆设）：企业微信=五件 env 配齐即接通；微信=探本机 ClawBot 后端（WECHAT_GATEWAY_URL·没配=灰）。
    try:
        from poc_pharma.wecom import service as _wsvc
        wecom_on = _wsvc.configured()
    except Exception:  # noqa: BLE001
        wecom_on = False
    return {
        "online": online, "redis_ok": redis_ok, "db_ok": db_ok,
        "feishu_configured": _fs["configured"], "feishu_live": _fs["live"], "feishu_why": _fs["why"],
        "wecom_on": wecom_on, "wechat_on": await _wechat_gateway_alive(),
        # 对外客服页地址：实例配置直给，前端确定性打开——绝不丢给 AI 问地址（Ann 工具面里本就没有部署配置）。不再兜底 localhost—
        # —网页版访问者的 localhost 是**他自己的电脑**（必坏），客户机也未必映射 8106。未配置=空串，前端按钮转「地址未配置·联系
        # 服务台」说明。
        "kefu_url": (os.getenv("PUBLIC_KEFU_URL") or "").strip(),
    }


_HOSTED_FEISHU_WHY = "托管环境暂不支持接入自己的飞书，如需接入请联系服务商"


# ── 充值 / 联系申请（暂无在线支付→真实通知厂商 on-call 人工对接·绝不假装已支付）──
def _desktop_hint(probe: str) -> str:
    """网页端探到的「平台-架构」→ 给服务台的一句话（发哪个包）。只认白名单值，其它一律当探不到。"""
    plat, _, arch = (probe or "").lower().partition("-")
    if plat == "windows" and arch == "arm":
        return "客户电脑是 Windows ARM（如 RTX Spark 笔记本）→ 请发 arm64 版安装包"
    if plat == "windows" and arch == "x86":
        return "客户电脑是普通 Windows → 请发 Windows 普通版安装包"
    if plat == "macos":
        return "客户电脑是 Mac → 请发 Mac 版安装包"
    return "没识别出客户电脑类型 → 发包前请先问：Windows 普通电脑、Windows ARM 笔记本（如 RTX Spark）还是 Mac"


@router.post("/api/dashboard/renew-request", dependencies=[Depends(edition.require_commercial)])
async def renew_request(
    body: RenewRequestBody = RenewRequestBody(), user: dict[str, Any] = Depends(_boss_only),
) -> dict[str, Any]:
    """老板发起充值 / 联系意向：发到【厂商】渠道 + 审计留痕（无在线支付，先走人工对接）。

    计费只按积分：没有「续费」了——旧客户端还会发 kind=renew（续费按钮）/ pack:<名>（行），renew 按充值申请办、pack 按
    能力咨询办，厂商群里看到的就是客户现在能办的事。

    续费是【企业→厂商】的跨方请求，**绝不能走 notify_oncall**（那会发到企业自己的飞书 on-call + 老板私人秘书 = 自己通
    知自己）。改走 notify_vendor（VENDOR_ONCALL_WEBHOOK·厂商渠道），并 log_decision 留痕（厂商可在审计/服务方后台看到），
    绝不推给企业自己飞书。
    """
    try:   # 60s 去重窗——重复点击原来=重复推厂商通知
        from poc_pharma.shared.webauth import _get_redis as _gr
        _rr = await _gr()
        # 去重键带上意向类别——原来先点「下载桌面版」再点「续费」，60 秒内后一个被当重复吞掉
        _k = str(body.kind or "recharge")[:64].partition(":")[0]
        _k = "recharge" if _k == "renew" else _k   # 旧客户端的「续费」与「充值」是同一件事，同一个去重键
        if not await _rr.set(f"renew:dedup:{user.get('enterprise_id')}:{_k}", "1", nx=True, ex=60):
            return {"ok": True, "message": "已收到您的意向，服务提供商会尽快与您对接（请勿重复提交）。"}
    except Exception:  # noqa: BLE001 - Redis 不可达不拦提交
        pass
    try:
        months = int(body.months or 12)
    except (TypeError, ValueError):
        months = 12
    # kind 区分意向（面板点检）：recharge=积分充值 / contact=找客户经理 / desktop_install=要安装包；旧客户端的 renew（续费）
    # 按充值办、pack:<名>按能力咨询办（计费只按积分）。
    kind = str(body.kind or "recharge")[:64]
    if kind == "desktop_install" or kind.startswith("desktop_install:"):
        # 「下载桌面版」原来落进 else=厂商群收到「续费申请·申请续费 12 个月」。现单独一类，并带上网页端探到的电脑类型（
        # desktop_install:<平台>-<架构>·探不到为空），服务台据此发对的包（服务台区分 Windows ARM 版与普通版）。
        label = "桌面安装包申请"
        detail = f"申请最新桌面安装包，{_desktop_hint(kind.partition(':')[2])}"
    elif kind.startswith("pack:"):
        label, detail = "能力咨询", f"客户咨询「{kind[5:]}」能力（旧版界面发来·现在所有能力都按积分用）"
    elif kind in ("recharge", "renew"):
        label, detail = "充值申请", "申请积分充值"
    elif kind == "contact":
        # 「专属客户经理 · 联系」原来落进 else=厂商群收到「续费申请·申请续费 12 个月」，客户那边却被告知「已通知客户经理与您联
        # 系」——两边说的不是同一件事（desktop_install 同款）。现单独一类：厂商看到的就是客户点的那件事，不再被当续费办。
        label, detail = "客户经理联系申请", "客户希望客户经理尽快联系（充值 / 使用问题）"
    else:
        label, detail = "充值申请", "申请积分充值"
    eid, acc = user.get("enterprise_id"), str(user.get("account", ""))
    # 审计留痕（厂商可查）——即便没配厂商 webhook，这条记录也在
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision("renewal_request", operator=acc, enterprise_id=eid, months=months, kind=kind)
    except Exception:  # noqa: BLE001
        pass
    try:   # 转厂商渠道（fire-and-forget·成败都不影响对客回执）
        from poc_pharma.shared import ops_notify
        await ops_notify.notify_vendor(
            f"【{label}】企业#{eid}（{acc}）{detail}，请跟进对接。")
    except Exception:  # noqa: BLE001
        pass
    # 对客始终诚实：已记录/已转厂商；不谎称已支付
    return {"ok": True, "message": f"{label}已提交，服务提供商会尽快与您对接。"}


# ── 客户端版本（「检查更新」真实化·公开·无鉴权）──
# 私有化「厂商推更新」模式：厂商发新安装包时把 CLIENT_LATEST_VERSION 顶到新版本号；
# 客户端「关于」页拿它与本机已装版本比对，诚实提示（不再桩函数假装「已是最新」）。
class VersionInfo(BaseModel):
    """`/api/version` 的返回形状（起两个键都有·前端类型由此生成）。

    · client_version = 最新客户端版本（供「检查更新」比对·老语义一字不改）；
    · version        = **本后端自己正在跑的版本**（出厂镜像烤入的 CLIENT_VERSION；没烤时退回 client_version）。
      新网页/桌面靠它判断「后端够不够新」（api.ts backendAtLeast）——原来前端读 `version` 而后端只回
      `client_version`，判断恒假，通知中心「点一条读一条」永远走旧兜底不发请求。"""
    version: str
    client_version: str
    edition: str | None = None      # 只有社区版带这个键（"community"·前端据此藏起充值 / 兑换 / 开票 / 工单 / 反馈）；商业版不带
    setup_needed: bool | None = None   # 只有社区版、且一家企业都还没注册时为 true：注册页直接停在「创建企业」


def _version_tuple(v: str) -> tuple[int, ...]:
    try:
        return tuple(int(x) for x in v.strip().lstrip("v").split("."))
    except (ValueError, AttributeError):
        return (0,)


def running_backend_version(fallback: str) -> str:
    """本后端自身版本：Dockerfile 把 APP_VERSION 烤进 CLIENT_VERSION（客户机镜像）；中央/开发机没烤
    （空或 0.0.0）就退回 fallback（= client_version·中央每次发版前先 rebuild 到 HEAD，二者一致）。"""
    v = (os.getenv("CLIENT_VERSION") or "").strip()
    return v if any(x > 0 for x in _version_tuple(v)) else fallback


@router.get("/api/version", response_model=VersionInfo, response_model_exclude_none=True)
async def client_version() -> dict[str, Any]:
    """最新客户端版本（供桌面 App/网页「检查更新」比对）+ 本后端自身版本。公开端点。

    原来只读 env——发版脚本 sed 完 .env 不重建容器就不生效（代码默认值还烂在
    网页 UpdateBanner 永不弹。现在取 env / 发布表(每次发布必更新的权威) 的较新者。"""
    env_v = os.getenv("CLIENT_LATEST_VERSION", "")
    rel_v = ""

    cands = [v for v in (env_v, rel_v, "1.3.35") if v]
    latest = max(cands, key=_version_tuple)
    # 直接调用（测试/内部）拿 dict；HTTP 面由 response_model 钉形状——两个键缺一不可
    out = {"version": running_backend_version(latest), "client_version": latest}
    if edition.is_community():
        # 没有服务方的升级源：不拿商业版的版本号提示「有新版本」
        out["client_version"] = out["version"]
        out["edition"] = edition.COMMUNITY
        from poc_pharma.shared import tenant
        if await tenant.nothing_registered():
            out["setup_needed"] = True
    return out


@router.post("/api/dashboard/feedback")
async def submit_feedback(
    body: FeedbackBody, user: dict[str, Any] = Depends(current_user),
) -> dict[str, Any]:
    """用户意见反馈 → 发给 Lucia 服务方（服务方后台「运维告警」可见）+ 本机审计留痕。

    （A）：原来只走本机告警出口——托管企业通、私有化客户机送不到（只记本机）。现在一律经`shared/feedback_relay`：托管 /
    开发机本进程直接记进服务方后台；客户机经中央 `/client/feedback`（实例令牌），发不出去存本机待发队列、后台自动重发。
    只发用户写的文字 / 版本号 / 类别 / 时间，不带账号信息、聊天记录、文件。返回 delivered（已送达）/ queued（已存本机
    待重发）；同一企业或同一个人当天到上限 → 429；认不出企业 → 400；既没发出也没存下 → 503。"""
    from poc_pharma.shared import feedback_relay
    text = feedback_relay.clean_text(body.text)
    if not text:
        raise HTTPException(status_code=400, detail="反馈内容不能为空")
    edition.require_commercial()   # 社区版没有服务方收反馈
    res = await feedback_relay.submit(user.get("enterprise_id"), str(user.get("account", "")), text, body.category,
                                      uid=user.get("user_id"))
    if res.get("noeid"):   # 认不出企业（没有企业号的旧共享令牌会话）：直接拒
        raise HTTPException(status_code=400, detail="请使用个人账号登录后再操作")
    if res.get("limited"):
        raise HTTPException(status_code=429, detail="今天提交的反馈已经很多了，请明天再提交")
    if not res.get("ok"):
        raise HTTPException(status_code=503, detail="反馈暂时提交不了，请稍后重试")
    return {"ok": True, "delivered": bool(res.get("delivered")), "queued": bool(res.get("queued"))}


@router.post("/api/dashboard/transcribe")
async def transcribe_voice(
    audio: UploadFile = File(...),
    user: dict[str, Any] = Depends(current_user),
) -> dict[str, Any]:
    """语音转写（根治）。

    桌面 App(Electron) 里 Web Speech API 靠 Google 云、无 key→转不出字；改成前端录音→传这里，
    复用本地 whisper(shared/asr) 转写。语音字节只在本机处理、不外发。失败→503 前端友好提示。"""
    # 这条原来**一点体积上限都没有**，而它只要求登录（任何在职员工），又在 6GB 请求体白名单里——实测 640MB 素材 + 300MB 常驻
    # 就把 900m 的 main 打死。它的真实用途是网页里录一小段语音，几十兆足够。
    _p, _n, _err = await _spill_upload(audio, _voice_cap())
    if _err:
        raise HTTPException(status_code=400, detail=_err)
    if not _n:
        with contextlib.suppress(OSError):
            os.remove(_p)
        raise HTTPException(status_code=400, detail="空音频")
    try:
        from poc_pharma.shared import asr
        # 聊天短语音=低延迟档：有显卡→中文 FireRed；无显卡→Qwen3-ASR（不走 CPU 上的慢档）
        text = await asr.transcribe_audio_path(_p, purpose="chat")
    except Exception as exc:  # noqa: BLE001 - 转写不可用→503，前端提示打字
        print(f"[transcribe] 转写失败: {type(exc).__name__}")
        raise HTTPException(status_code=503, detail="语音转写暂时排不上队，请稍后再试或直接打字")
    finally:
        with contextlib.suppress(OSError):
            os.remove(_p)
    return {"text": (text or "").strip()}


# ── AI 同事真实在线状态（根治「秘书写死离线」）──
# 前端花名 key → 该 agent 的内部 /ask URL（复用 _SECRETARY_AGENT_URLS）。
_AGENT_HEALTH = {
    "nova": _SECRETARY_AGENT_URLS["orchestrator"],
    "aria": _SECRETARY_AGENT_URLS["sales"],
    "iris": _SECRETARY_AGENT_URLS["client"],
    "atlas": _SECRETARY_AGENT_URLS["cockpit"],
    "anan": _SECRETARY_AGENT_URLS["concierge"],
    "mi": _SECRETARY_AGENT_URLS["secretary"],
}


@router.get("/api/dashboard/agents-status")
async def agents_status(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """各 AI 同事【真实】在线状态——并发 ping 各 agent /health（~1.5s 超时·失败=离线）。
    取代前端写死的 online 布尔（此前小秘恒显离线）。任意登录用户可查。

    激活闸（流程）：企业未激活（还没兑 CDK 激活码）→ 系统虽在客户机上跑着，但**全部 Agent 显离线**，逼客户去「我的积分」
    输激活码；兑码 status→active 后才真实上线。无企业归属（vendor/单实例私有部署 eid=None）→ 不设闸，直接真实 ping。"""
    import asyncio

    import httpx

    eid = user.get("enterprise_id")
    if eid is not None:
        try:
            from poc_pharma.shared import webauth
            st = await webauth.enterprise_status(int(eid))
            if st is not None and st != "active":     # pending/suspended = 未激活 → 全离线
                return {"agents": {k: False for k in _AGENT_HEALTH}, "activated": False}
        except Exception:  # noqa: BLE001 - 查状态失败不误锁，退回真实 ping
            pass

    async def _ping(ask_url: str) -> bool:
        health = ask_url.replace("/ask", "/health")
        try:
            async with httpx.AsyncClient(timeout=1.5) as c:
                r = await c.get(health)
                return r.status_code == 200
        except Exception:  # noqa: BLE001
            return False

    keys = list(_AGENT_HEALTH.keys())
    results = await asyncio.gather(*[_ping(_AGENT_HEALTH[k]) for k in keys], return_exceptions=True)
    return {"agents": {k: (r is True) for k, r in zip(keys, results)}, "activated": True}


# ── HR 智能简历筛选器（boss/manager/hr 可用·价格红线正交·候选人 PII 加密存）──
_hr_viewer = _require_role({"boss", "manager", "hr"})


@router.get("/api/hr/jobs")
async def hr_jobs(user: dict[str, Any] = Depends(_hr_viewer)) -> dict[str, Any]:
    """岗位清单(KB2.0·三层):本行业默认包+企业自定义-下架的。失败回落默认包。"""
    from poc_pharma.shared import custom_jobs, job_templates
    try:
        return {"jobs": await custom_jobs.list_jobs_for(user.get("enterprise_id"))}
    except Exception:  # noqa: BLE001
        return {"jobs": job_templates.list_jobs()}


@router.post("/api/hr/jobs")
async def hr_job_upsert(
    body: HrJobUpsertBody, user: dict[str, Any] = Depends(_hr_viewer),
) -> dict[str, Any]:
    """老板新建/修改岗位(名称/要求/评分维度权重全自定·同 key 覆盖默认岗)。"""
    from poc_pharma.shared import custom_jobs
    r = await custom_jobs.upsert_job(
        user.get("enterprise_id"), str(body.key), body.job or body.model_dump())
    if r.get("error"):
        raise HTTPException(status_code=400, detail=r["error"])
    return r


@router.delete("/api/hr/jobs/{job_key}")
async def hr_job_remove(
    job_key: str, user: dict[str, Any] = Depends(_hr_viewer),
) -> dict[str, Any]:
    """删自定义岗/下架默认岗(本企业不再出现·别家不受影响;重新自定义即复活)。"""
    from poc_pharma.shared import custom_jobs
    return await custom_jobs.remove_job(user.get("enterprise_id"), job_key)


@router.post("/api/hr/screen")
async def hr_screen(
    files: list[UploadFile] = File(...),
    job_key: str = Form("custom"),
    jd: str = Form(""),
    user: dict[str, Any] = Depends(_hr_viewer),
) -> dict[str, Any]:
    """批量上传简历 → 解析打分 → 返回榜单。单批上限 50 份。

    （第9轮·**纠正我上一轮说错的话**）：上一轮的提交信息宣称「红线/经验/简历三个入口都收进落盘链路、一个都不能例外」，
    实际只改了前两个——这一条一行没动。而且它比另外两个更糟：**批量**端点（单 份）把所有字节同时压在内存里，峰值 = 全批
    之和；唯一的体积检查在解析函数里、是**读完之后**才查的，默认还是 5GB。实测（900m 存量客户形态·无 swap）：50×30MB
    的 PDF 读到第 20 份就 exit 137；1600m 新装客户读到第 45 份也被杀。
    修：逐份流式落盘 → **只把路径交下去**；单份上限 + **整批总量上限**
    （批量端点必须管总量，只管单份没用）。
    """
    from poc_pharma.shared import resume_screener
    await _points_gate(user)   # 积分用尽 → 402（收文件之前判·不白落盘）
    per_cap, batch_cap = _media_cap(), _batch_cap()
    picked: list[tuple[str, str]] = []
    skipped: list[dict[str, str]] = []
    scans: list[dict[str, Any]] = []     # 每份的查毒结果（回给界面）
    total = 0
    op = str(user.get("account") or user.get("name") or "")
    try:
        # （第10轮·**这是我上一轮加批总量闸时引入的回归**）：原来写的是踩线那一份记一条 note 然后 `break`——`break` 之后循环里**
        # 剩下的文件既不进 picked、也不进 skipped、也没有任何台账**（简历这条路没有文件级台账，老板没有第二处能对账）。实测：10
        # 份传上去，2 份进筛选、1 条回执、**7 份人间蒸发**，界面还写「已完成筛选」。这跟同一个文件里 kb_upload 早就按修过的裸切
        # 片是同一个坑（那次的修法就是「超出的逐个如实记成失败」），我在简历这条又挖了一遍。
        # 改：不再 break——**每一份都要有明确状态**，超限的逐个记进 skipped。
        _all = list(files or [])
        for _drop in _all[50:]:      # 顺带修掉遗留的裸切片：第 51 份起原来也是无声消失
            skipped.append({"name": getattr(_drop, "filename", "") or "resume",
                            "note": "一次最多 50 份，这一份没处理——请分批再传"})
        for f in _all[:50]:
            nm = f.filename or "resume"
            if total >= batch_cap:   # 已经满了 → 后面的不再收，但**每一份都要留下交代**
                skipped.append({"name": nm, "note": f"这一批总量超过 "
                                f"{batch_cap // (1024 * 1024)}MB，这一份没处理——请分几次上传"})
                continue
            p0, n0, err = await _spill_upload(f, per_cap)
            if err:
                skipped.append({"name": nm, "note": err})
                continue
            # 候选人发来的文件先查毒再识别——拦下的删掉落盘件、如实记进 skipped
            _scan = await _universal_scan(nm, None, "resume", user, path=p0)
            scans.append({"name": nm, **_scan})
            if _scan.get("blocked"):
                with contextlib.suppress(OSError):
                    os.remove(p0)
                skipped.append({"name": nm, "note": _scan.get("message") or ""})
                continue
            total += n0
            if total > batch_cap:
                with contextlib.suppress(OSError):
                    os.remove(p0)
                skipped.append({"name": nm, "note": f"这一批总量超过 "
                                f"{batch_cap // (1024 * 1024)}MB，这一份没处理——请分几次上传"})
                continue
            picked.append((nm, p0))
        if not picked:
            raise HTTPException(status_code=400,
                                detail=(skipped[0]["note"] if skipped else "没有可读取的简历文件"))
        try:
            from poc_pharma.shared.observability import log_decision
            log_decision("resume_screen", operator=op, job=job_key, n=len(picked))
        except Exception:  # noqa: BLE001
            pass
        _set_billing_ctx(user)      # 看图/打分按本企业入账（不经 /ask 的调用）
        r = await resume_screener.screen(
            job_key, picked, jd=jd, enterprise_id=user.get("enterprise_id"), operator=op)
        if skipped:
            r["skipped"] = skipped          # 被挡下的如实回给老板，绝不静默丢
        r["scans"] = scans
        return r
    finally:
        for _, p0 in picked:
            with contextlib.suppress(OSError):
                os.remove(p0)


@router.get("/api/hr/batches")
async def hr_batches(user: dict[str, Any] = Depends(_hr_viewer)) -> dict[str, Any]:
    """本企业的筛选批次列表。"""
    from poc_pharma.shared import resume_screener
    return {"batches": await resume_screener.list_batches(user.get("enterprise_id"))}


@router.get("/api/hr/batches/{batch_id}")
async def hr_batch(batch_id: int, user: dict[str, Any] = Depends(_hr_viewer)) -> dict[str, Any]:
    """某批次的候选人榜单（按综合分降序）。

    兑现「AI 暂时不可用，稍后会自动重打」：榜单里有这类失败 → 后台顺手重打（同批 5 分钟最多一次），
    前端轮询拿到新分数。重打是后台任务，绝不拖慢榜单本身。"""
    import asyncio

    from poc_pharma.shared import resume_screener
    b = await resume_screener.get_batch(batch_id, user.get("enterprise_id"))
    if any(c.get("retryable") for c in (b.get("candidates") or [])) and await _points_ok(user):
        _set_billing_ctx(user)   # 后台重打的 task 继承当前上下文 → 先钉再 create_task
        _t = asyncio.create_task(resume_screener.auto_rescore_batch(
            b, enterprise_id=user.get("enterprise_id")))
        _SEED_TASKS.add(_t)
        _t.add_done_callback(_SEED_TASKS.discard)
    return b


@router.post("/api/hr/candidates/{cand_id}/rescore")
async def hr_rescore(cand_id: int, user: dict[str, Any] = Depends(_hr_viewer)) -> dict[str, Any]:
    """重新打分（AI 恢复后一键重打·打分逻辑与首次相同）。限流同对话口径，防连点烧积分。"""
    from poc_pharma.shared import resume_screener
    await _points_gate(user)  # 积分用尽 → 402
    _set_billing_ctx(user)   # 重打分进程内直跑打分模型
    await _rate_limit(f"hrrescore:{user.get('enterprise_id')}:{user.get('user_id')}",
                      int(os.getenv("RESUME_RESCORE_PER_MIN", "20")), "重打太频繁了，请稍等一分钟")
    r = await resume_screener.rescore_candidate(int(cand_id), enterprise_id=user.get("enterprise_id"))
    if r.get("error"):
        raise HTTPException(status_code=400, detail=r["error"])
    return r


@router.post("/api/hr/screen-url")
async def hr_screen_url(
    body: HrScreenUrlBody, user: dict[str, Any] = Depends(_hr_viewer),
) -> dict[str, Any]:
    """在线简历链接（个人站/作品集/公开文档页）→ 抓取 → 与上传同一条读取打分链路。

    SSRF 防护在 resume_formats.fetch_url：只许 http/https 的 80/443·解析后与连上后两次核公网地址·
    15 秒·5MB·最多 3 跳·不带本机凭据。抓到的内容与上传文件一样当外部不可信文本（注入扫描照走）。"""
    from poc_pharma.shared import resume_formats, resume_screener
    await _points_gate(user)   # 积分用尽 → 402（抓链接之前判）
    await _rate_limit(f"hrurl:{user.get('enterprise_id')}:{user.get('user_id')}",
                      int(os.getenv("RESUME_URL_PER_MIN", "10")), "读取太频繁了，请稍等一分钟")
    try:
        fname, raw, final_url = await resume_formats.fetch_url_final(body.url)
    except resume_formats.UrlFetchError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    _set_billing_ctx(user)          # 看图/打分按本企业入账（不经 /ask 的调用）
    op = str(user.get("account") or user.get("name") or "")
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision("resume_screen", operator=op, job=body.job_key, n=1, via="url")
    except Exception:  # noqa: BLE001
        pass
    return await resume_screener.screen(
        body.job_key or "custom", [(fname, raw, resume_formats.SOURCE_LINK, final_url)], jd=body.jd,
        enterprise_id=user.get("enterprise_id"), operator=op, append_to=body.batch_id)


@router.get("/api/hr/candidates/{cand_id}")
async def hr_candidate(cand_id: int, user: dict[str, Any] = Depends(_hr_viewer)) -> dict[str, Any]:
    """候选人详情（简历全文 + 完整评分）。"""
    from poc_pharma.shared import resume_screener
    return await resume_screener.get_candidate(cand_id, user.get("enterprise_id"))


@router.post("/api/hr/compare")
async def hr_compare(
    body: HrCompareBody, user: dict[str, Any] = Depends(_hr_viewer),
) -> dict[str, Any]:
    """多候选人对比打榜（candidate_ids: list[int]）。"""
    from poc_pharma.shared import resume_screener
    return await resume_screener.compare(body.candidate_ids or [], enterprise_id=user.get("enterprise_id"))


@router.post("/api/hr/candidates/{cand_id}/decide")
async def hr_decide(
    cand_id: int, body: HrDecideBody, user: dict[str, Any] = Depends(_hr_viewer),
) -> dict[str, Any]:
    """留痕可改判。"""
    from poc_pharma.shared import resume_screener
    r = await resume_screener.decide_candidate(
        int(cand_id), str(body.decision),
        enterprise_id=user.get("enterprise_id"),
        decided_by=str(user.get("account") or user.get("name") or ""))
    if r.get("error"):
        raise HTTPException(status_code=400, detail=r["error"])
    return r


@router.get("/api/hr/candidates/{cand_id}/interview")
async def hr_interview(cand_id: int, user: dict[str, Any] = Depends(_hr_viewer)) -> dict[str, Any]:
    """针对候选人生成面试问题。"""
    from poc_pharma.shared import resume_screener
    return await resume_screener.interview_questions(cand_id, enterprise_id=user.get("enterprise_id"))


# ── 脱离发版的公告通道────────────
# 中央可对存量客户端广播公告，不用发版：厂商在客户实例 env 配ANNOUNCEMENTS_URL（中央源 JSON），实例后端代理+缓存 10 分
# 钟，前端启动拉取后按version_regex/日期窗过滤显示（过滤在前端·它知道自己的版本）。env 不配=功能不激活（返回空·行为与今
# 天一致）；拉取失败=静默旧缓存或空（绝不阻塞）。
_ANN_CACHE: dict[str, Any] = {"ts": 0.0, "data": None}


@router.get("/api/dashboard/announcements")
async def dashboard_announcements() -> dict[str, Any]:
    """中央公告代理（登录前也可拉——公告可能正是"登录坏了"的说明，故无鉴权·内容只读）。"""
    import time as _t
    url = os.getenv("ANNOUNCEMENTS_URL", "").strip()
    if not url:
        return {"announcements": []}
    if _ANN_CACHE["data"] is not None and _t.time() - _ANN_CACHE["ts"] < 600:
        return _ANN_CACHE["data"]
    try:
        import httpx
        async with httpx.AsyncClient(timeout=3) as c:
            resp = await c.get(url)
            resp.raise_for_status()
            data = resp.json()
        anns = data.get("announcements") if isinstance(data, dict) else None
        out = {"announcements": anns if isinstance(anns, list) else []}
        _ANN_CACHE.update(ts=_t.time(), data=out)
        return out
    except Exception:  # noqa: BLE001 公告绝不反噬：失败给旧缓存或空
        # b：失败也写时间戳（负缓存 60s）——否则中央挂掉时每个匿名请求都干等 3s=出网放大器
        _ANN_CACHE["ts"] = _t.time() - 540
        return _ANN_CACHE["data"] or {"announcements": []}
