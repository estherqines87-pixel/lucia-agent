"""业务全景·负责人自动认。

谁是这位客户的「负责人」：
  1. **老板 / 经理在业务全景里指定的**（`bizview_entities.owner_uid`）——有指定就只认指定的那个人（指定的优先）；
  2. 没指定 → 自动认的**候选**：Lucia 订单上的销售是他本人 / CRM 同步来的负责人（owner）是他 / 询盘分配给了他。
     只是在渠道里接待过这位客户（C11 的 interaction）不算负责人——照旧看得到这位客户，但金额不按负责人放开。

CRM 的负责人怎么对到本系统的账号（**绝不调任何通讯录接口**——飞书 / 企业微信 / 钉钉的没有，CRM 的成员目录接口也不调）：

**编号对编号**（「有什么信息是员工永远改不了的且不一致的」→ 只认两个系统各自生成、员工改不了、不重复的编号）：CRM 同步
  来的负责人说法带着这位负责人在那家 CRM 里的**用户编号**（值是 `{"id": 编号, "name": 名字, "email": 邮箱, "dept": 部
  门}`·后三样拿得到才有、只作显示与第一次对上用）。「这位 CRM 用户是 Lucia 的谁」只认记下来的那一对「<来源> 的用户编号
  ↔ 账号编号」（`bv_ownermap`·存 biz_docs·键 `<来源>|id:<编号>`·不建新表）——没有这一对就不认，**不现比名字 / 邮箱**：
    · 对上之后 CRM 那边给这位用户改名字、换邮箱，Lucia 这边又来了一位同名的人，这一对都不变；
    · 员工在 CRM 里把自己的名字改成别人的名字：说法里带的还是他自己的编号 → 认到的还是他自己；
    · 账号停用 / 离开企业 → 这一对当场不算数（成员表里没有他）；重新启用 → 恢复。同一个 CRM 用户编号只对一个账号。
  **第一次怎么对上**（`auto_bind`·CRM 同步完跑一遍·能自动的都自动、对上后告诉老板和经理 `tell_auto`·他们随时能改 / 取消）：
    ⓪ 工号一致：CRM 给了这位用户的工号（说法里只带指纹 emp_fp）、组织架构导入时登记的工号指纹（`org_people.ext_key_hash`·
       老板 / 管理员导入的那一份·只存了指纹）**恰好一个**在用账号对得上 → 对上（how=emp）；两个账号同一个工号 → 不认、往下走；
    ① CRM 用户的邮箱 = 本公司某个在用账号的登录邮箱（大小写、首尾空白不计）→ 对上（how=email）；
    ② 否则 CRM 用户的名字与本公司**恰好一个**在用账号的账号姓名相同（`match_member` 的口径·不认显示名）→ 对上（how=name）；
       例外：CRM 给了这位用户的邮箱、这位同名账号的登录账号也是邮箱、两个邮箱**不一样** → 不自动对上、留给人选
       （多半是两个人：CRM 里的那位没有 Lucia 账号·同名的这位是别人）。CRM 没给邮箱、或这位账号是手机号登录（没有邮箱可比）→ 照旧自动；
    ③ 重名：CRM 给了这位用户的部门、组织架构（老板 / 管理员定的那一份）里这几位同名账号恰好一位在这个部门 → 对上（how=dept）；
    ④ 还分不出 → 留给老板 / 经理在「CRM 负责人对应」里选一次（how=bound）。手机号、显示名一律不参与。
  老板 / 经理取消过的（状态 off）不再自动对上，要人重新选。自动对上只在这位 CRM 用户**从没有过**对应记录时做（原子·不会盖掉人选的）。

**老写法**（说法只是一段文字·没有编号：这版之前记下的老数据 / 某条记录对方没给负责人编号）照原来的办法：
  - 先看**本系统绑定**：老板 / 经理在业务全景里把「CRM 里的这个负责人」对到一个账号（键 `<来源>|<规范化后的写法>`）；
  - 没绑定 → 按**姓名 / 邮箱对应**：CRM 给的是邮箱就对账号（登录邮箱），给的是姓名就对成员姓名；本公司在用的成员里**恰
    好对上一个**才认；对不上、对上两个（重名）一律不认（宁可不认也不认错——认错 = 让不相干的人看到金额）。**只认本人改
    不了的两样**：账号上的姓名（`name`·开户 / 加入时定、老板加的或老板批准的、之后没有任何接口能改）与登录账号（邮箱）。
    **不认「显示名」**（`display_name`·个人资料里本人随时可改、不查重、不审核）——原来认它 = 员工把显示名改成 CRM 里某
    位负责人的写法就成了那位负责人，改成和真负责人同名还能把真负责人挤掉。
  - 老写法里以 `id:` 开头的文字不认（否则在只给名字的地方把名字写成「id:某人的编号」就冒成了那位用户）。
  - HubSpot / Salesforce 这类记录上只有负责人编号、没有名字邮箱的：自动对不上，界面列出「还没对上的负责人」等人选一次。

CRM 的负责人说法从业务全景的断言账本里现读（`owner` 字段·`crm:*` 来源·每个客户每个来源**里的每条记录**各取最新一条）：
CRM 那边换了负责人，下一轮同步写进新断言就跟着变；断开 CRM 连带删断言也就没有了——不另存一份会过期的副本。读出来在进程里缓存一小会儿。

**哪些 CRM 负责人说法不自动认**（员工在 CRM 里自己建一条与真实客户全名相同的公司、负责人填自己，就成了那位客户的负责人、
看到金额，真负责人反被挤掉）：
  - **只凭名称挂上来、这位客户身上又有别的来源的东西**（`held`·why=`name_only`）：CRM 同步来的公司，线索只有这家 CRM 自己的编号 + 名称——
    那个编号对不上别的系统的任何记录，这条公司与别的系统的数之间只可能靠名称（或 CRM 里填的联系方式）对上（`crm_sync` 记这条负责人说法时
    一律把把握记成 `NAME_ONLY_CONF`·第一次按名称并上来、之后每轮按 CRM 编号硬对上都一样）。这位客户（整个合并族）身上只要有**别的来源**的：
      · 编号（系统编号 / 进销存客户编码 / 税号…·手机邮箱渠道指纹与对方自报登记的不算），或
      · 直接记在它身上的**钱类字段**（只有客户名的对账单余额、没带编码的导入应收、聊天里提炼的价格异议…），或
      · 名下的单据（只凭买方名称的发票、只凭手机号认客户的电商订单…·负责人看得到名下单据的金额）——这条负责人说法先不算。
    「别的来源」= 不是这家 CRM、也不是人工确认。判的是**此刻**有没有，不看谁先谁后：先建同名空壳、真实客户的数后来才并
    上来 / 挂到它名下，同样先不算。别的来源记上来的不是钱（名片上的联系人）、名下也没有单据 → 不搁置。只在 CRM 里有的
    客户照旧自动认；按编号对上的说法（把握没标低·D2 的口径）照旧自动认。**兜底（不是钱的往来）**：别的来源的**往来**（
    客户聊天 / 外部 AI 买家来源的任何记录，询盘、预约、渠道身份）**直接落在这条 CRM 记录所在的那一条实体上**、又没有人
    确认过这层关系 → 同样先不算（why 仍是 `name_only`）。「有人确认过」=合并族里有人工确认的渠道身份（客户身份里点认 /
    侧边栏亲手关联），或往来是在**并进来的另一条**上（合并只有老板 / 经理点得出来）。正常情况下走不到：CRM 里填的联系
    方式现在只当对方自报（`bizview._resolve`），凭它进来的往来另记一条、等人确认——这一条防的是存量、以及以后哪条路径又
    把没核实的号码当成了硬编号。名片上的联系人、员工自己记的面谈不算往来（否则任何员工记一条面谈就能把真负责人搁置）。
    取舍：老板 / 经理在「待确认」里把一条线索和 CRM 公司点成同一位之后，CRM 里那条的负责人就看得到这位客户的往来（不含
    金额）——不再要求第二次确认，否则每位在渠道里说过话的 CRM 客户都要确认两次。
  - **同一位客户同一个来源里两条记录的负责人不一样**（`held`·why=`disputed`）：这个来源对这位客户的负责人说法都不算（谁也不因它看到金额）。
    （与 R1 合并后，同一个 CRM 里编号不同的两条公司不会再自动并到一位客户上、界面上也合并不了——这条留作兜底。）
  两种都等老板 / 经理在业务全景里**指定负责人**（指定的优先）；`overview()` 的 `held_items` 列出来。先不算的说法也不参与「信息不一致问谁」。
  按 CRM 自己的记录判「这条商机是不是他的」（`_crm_deal_rel`）时，被搁置的人仍按 CRM 里这条商机 / 公司自己的负责人认——那是 CRM 自己的数。

**待确认的负责人**（R4：上面两种「先不算」原来只有接口、界面没接 = 永远没人能确认）：`overview()` 的 `held_items`每条
带上这位客户的显示名、CRM 里写的负责人对到了哪个账号（没对上的要先在「CRM 负责人对应」里对上人）；老板 / 经理已经指定
了负责人的客户不再列（指定的优先·那条说法算不算都不影响了）。界面逐位「确认由 TA 负责」= 调现成的指定负责人接口——**不
做批量、不自动生效**。CRM 同步完待确认的客户变多了 → `tell_held()` 给老板和经理各留一条通知（一天最多一条·只按人投递）。
判定口径（`split_claims` 等）一字没动。R8：对到的那个人**已经从别的来路是这位客户的负责人**（订单上的销售是他 / 询盘分
配给了他 / 另一条算数的 CRM 说法…·`bizview.owner_roots`）→ 这条不再列、不计数、不提醒：他本来就看得到这位客户的金额，
确认不确认没有区别（核实过：搁置只是不把这条 CRM 说法算进候选，别的来路照旧算数）。没有别的来路印证的照旧列、照旧等确
认。
"""
from __future__ import annotations

import hashlib
import json
import re
import time
import unicodedata
from typing import Any

MAP_KIND = "bv_ownermap"        # biz_docs 的 kind（≤24）：ref = "<来源>|id:<CRM 用户编号>"（老写法 "<来源>|<规范化后的负责人>"），owner_uid = 对到的账号
ID_PREFIX = "id:"               # 编号说法在本模块里的写法：「id:<CRM 用户编号>」（区分大小写·一个字不动）
ID_PLAIN_MAX = 48               # 对应记录的键最长 80（来源 + 竖线 + 写法）：编号超过 48 位的换成摘要
AUTO_HOWS = ("emp", "email", "name", "dept")      # 自动对上的四种办法（见文件头）；人选的 = manual（界面上叫 bound）
_FP_RE = re.compile(r"^[0-9a-f]{64}$")
AUTO_MAX = 500                  # 一轮同步最多自动对上这么多位（再多的下一轮接着对）
AUTO_NOTE_GAP = 86400           # 「自动对上了 N 位」一天最多告诉一次
AUTO_NOTE = ("自动对上了 {n} 位 CRM 用户\n"
             "CRM 里的这些负责人已经按工号、登录邮箱、姓名或部门对到了本公司的成员，之后只认这一对编号（CRM 里改名字、换邮箱都不影响）。"
             "去「业务全景」的「CRM 负责人对应」里看一眼，不对的可以改或取消。")
CACHE_SEC = 60.0
MAX_CLAIMS = 20000
NAME_ONLY_CONF = 0.85    # crm_sync 记 CRM 公司的负责人说法用的把握（< 自动线 0.9·见文件头）；没标把握 / ≥ 自动线 = 带着能对上的编号记的
_AUTO_LINE = 0.9         # 与 bizview_match.AUTO 同值（有锁）
HELD_SHOW = 500          # 「待确认的负责人」一次最多列这么多条
HELD_READ_MAX = 2000     # 一次最多现读这么多位待确认客户的显示名 / 有没有指定负责人（再多的照样算待确认·名字给编号占位）
HELD_NOTE_GAP = 86400    # 「有客户的负责人等你确认」一天最多告诉一次
HELD_NOTE_FROM = "client"
HELD_NOTE = ("有 {n} 位客户的负责人等你确认\n"
             "这些客户在 CRM 里写的负责人暂时没有算数（客户是按公司名称或联系方式对上的，或 CRM 里两条记录写的负责人不一样），"
             "确认之前他们不会因此看到客户的金额。去「业务全景」的「CRM 负责人对应」里逐位确认。")
MSG: dict[str, str] = {
    "bad_source": "不认识这个来源",
    "bad_owner": "要说明是 CRM 里的哪个负责人",
    "no_member": "找不到这个人（只能对到本公司在用的成员）",
}
_SOURCE_RE = re.compile(r"^crm:[a-z0-9_\-]{1,30}$")
_EMAIL_RE = re.compile(r"^[\w.+-]+@[\w-]+(\.[\w-]+)+$")
_ID_RE = re.compile(r"^[A-Za-z0-9_.:@{}-]{1,64}$")                                   # 与 crm_model.ext_id 同一套安全字符
_ID_TEXT_RE = re.compile(r"^id:(?:[A-Za-z0-9_.:@{}-]{1,48}|#[0-9a-f]{40})$")
_cache: dict[int, tuple[float, dict[str, Any]]] = {}


class OwnerMapError(ValueError):
    def __init__(self, code: str) -> None:
        super().__init__(MSG.get(code, code))
        self.code = code


def norm(raw: Any) -> str:
    """负责人写法的比对口径：全角半角一样、大小写不敏感、去掉首尾与中间多余空白。"""
    s = unicodedata.normalize("NFKC", str(raw if raw is not None else ""))
    return re.sub(r"\s+", " ", s).strip().casefold()[:60]


def id_text(oid: Any) -> str:
    """CRM 用户编号 → 编号说法的写法「id:<编号>」（区分大小写）。太长的换成摘要（「id:#」+ 40 位十六进制·「#」不是编号里会有的字符）。
    不是合规编号（空 / 有空白或别的字符 / 布尔值）→ 空串。"""
    if oid is None or isinstance(oid, (bool, dict, list, tuple, set)):
        return ""
    if isinstance(oid, float):
        if not oid.is_integer():
            return ""
        oid = int(oid)
    s = str(oid).strip()
    if not _ID_RE.match(s):
        return ""
    if len(s) > ID_PLAIN_MAX:
        s = "#" + hashlib.sha256(s.encode("utf-8")).hexdigest()[:40]
    return ID_PREFIX + s


def okey(text: Any) -> str:
    """一个负责人写法 → 对应记录的键。编号说法（id:…）原样、区分大小写；老写法（名字 / 邮箱文字）→ norm()。
    老写法规范化后以 id: 开头的不认（见文件头）；不合规 → 空串（= 这个写法谁也对不上）。"""
    s = str(text if text is not None else "").strip()
    if s.startswith(ID_PREFIX):
        return s if _ID_TEXT_RE.match(s) else ""
    k = norm(s)
    return "" if k.startswith(ID_PREFIX) else k


def _mail(raw: Any) -> str:
    """邮箱的比对口径：去首尾空白、不分大小写；不像邮箱 → 空串。"""
    s = str(raw if raw is not None else "").strip().lower()
    return s if len(s) <= 120 and _EMAIL_RE.match(s) else ""


def _txt(raw: Any, n: int = 80) -> str:
    return str(raw).strip()[:n] if isinstance(raw, str) else ""


def who_of(value_json: Any) -> dict[str, str] | None:
    """断言里存的负责人说法 → {"text": 本模块里的写法, "id": CRM 用户编号, "name": 名字, "email": 邮箱, "dept": 部门, "emp": 工号指纹}。
    带编号的（R8）：text = 「id:<编号>」；写了编号但不合规（被抹过 / 被改坏）→ 整条不认（**不退回按名字**）。
    没有编号（老写法 / 对方没给）：text = 那段文字（字典形状取邮箱、没有邮箱取名字）；以 id: 开头的不认。读不懂 → None。"""
    v = value_json
    if isinstance(v, str):
        try:
            v = json.loads(v)
        except ValueError:
            pass
    emp = ""
    if isinstance(v, dict):
        name, email, dept = _txt(v.get("name")), _mail(v.get("email")), _txt(v.get("dept"))
        emp = str(v.get("emp_fp")) if isinstance(v.get("emp_fp"), str) and _FP_RE.match(str(v.get("emp_fp"))) else ""
        rid = v.get("id")
        if rid is not None and rid != "":
            text = id_text(rid)
            return {"text": text, "id": str(rid).strip(), "name": name, "email": email, "dept": dept, "emp": emp} if text else None
        raw = email or name
    else:
        raw = _raw_of(v)
        name, email, dept = ("", _mail(raw), "") if _mail(raw) else (raw, "", "")
    if not raw or not norm(raw) or norm(raw).startswith(ID_PREFIX):      # 一段文字写成「id:…」：不当成编号说法（见文件头）
        return None
    return {"text": raw, "id": "", "name": name, "email": email, "dept": dept, "emp": emp}


def _raw_of(value_json: Any) -> str:
    """断言里存的值（JSON 文字）→ 负责人原样（只认文字 / 数字；字典等别的形状不认）。"""
    v = value_json
    if isinstance(v, str):
        try:
            v = json.loads(v)
        except ValueError:
            pass
    if isinstance(v, bool) or v is None:
        return ""
    if isinstance(v, (int, float)):
        return str(int(v)) if float(v).is_integer() else str(v)
    return str(v).strip()[:80] if isinstance(v, str) else ""


def match_member(members: list[dict[str, Any]], raw: Any) -> int | None:
    """姓名 / 邮箱对应（纯函数）：恰好对上一个在用的成员才认；对不上 / 对上两个 → None。纯数字编号、单个字的名字不按姓名认。
    只比账号上的姓名（name）与登录账号（邮箱）——本人改不了的两样；**不比显示名**（本人可改·见文件头）。"""
    key = norm(raw)
    if not key:
        return None
    if _EMAIL_RE.match(key):
        hit = {int(m["user_id"]) for m in members if norm(m.get("account")) == key}
        return next(iter(hit)) if len(hit) == 1 else None
    if len(key) < 2 or key.isdigit():
        return None
    hit = {int(m["user_id"]) for m in members if norm(m.get("name")) == key}
    return next(iter(hit)) if len(hit) == 1 else None


def same_name(members: list[dict[str, Any]], name: Any) -> list[int]:
    """账号姓名与这个名字相同的在用成员（给人选的时候排在前面·也是「重名按部门分」的候选）。单个字 / 纯数字 / 邮箱不按姓名找。"""
    key = norm(name)
    if len(key) < 2 or key.isdigit() or _EMAIL_RE.match(key):
        return []
    return sorted({int(m["user_id"]) for m in members if norm(m.get("name")) == key})


def first_match(members: list[dict[str, Any]], depts: dict[int, list[str]], who: dict[str, str],
                emps: dict[int, str] | None = None) -> tuple[int | None, str]:
    """编号说法第一次对上谁（纯函数·见文件头 ⓪①②③）→ (账号 | None, emp / email / name / dept / "")。
    depts = {账号: 组织架构里的部门路径}、emps = {账号: 组织架构里登记的工号指纹}（都是老板 / 管理员定的那一份；没有就是空 → 那一步跳过）。"""
    fp = str(who.get("emp") or "")
    if fp and emps:
        active = {int(m["user_id"]) for m in members}
        hit0 = [u for u, h in emps.items() if h == fp and int(u) in active]
        if len(hit0) == 1:                # 两个账号登记了同一个工号 → 不认，照常往下走
            return int(hit0[0]), "emp"
    key = _mail(who.get("email"))
    if key:
        hit = {int(m["user_id"]) for m in members if _mail(m.get("account")) == key}
        if len(hit) == 1:
            return next(iter(hit)), "email"
    cand = same_name(members, who.get("name"))
    if len(cand) == 1:
        login = next((_mail(m.get("account")) for m in members if int(m["user_id"]) == cand[0]), "")
        if key and login and login != key:        # 名字只有他一位，可 CRM 给的邮箱和他的登录邮箱不一样 → 多半是两个人：不自动，留给人选
            return None, ""
        return cand[0], "name"
    dept = norm(who.get("dept"))
    if len(cand) > 1 and dept:
        hit2 = [u for u in cand if dept in {norm(d) for d in depts.get(u) or ()}]
        if len(hit2) == 1:
            return hit2[0], "dept"
    return None, ""


SQL_ENT_MULTI = "enterprise_id=$1"
SQL_ENT_SINGLE = "(enterprise_id=$1 OR enterprise_id IS NULL)"


def _ent_cond() -> str:
    """成员表的企业条件：多租户（或判不了）→ 企业号必须相等；单租户 → 相等或为空。"""
    try:
        from poc_pharma.shared import tenant
        return SQL_ENT_MULTI if tenant.is_multi_tenant_sync() else SQL_ENT_SINGLE
    except Exception:  # noqa: BLE001
        return SQL_ENT_MULTI


# ── 读本系统的账号与绑定（测试替身改这两个函数）────────────────────────────────────────
async def load_members(eid: int) -> list[dict[str, Any]]:
    """本公司在用的成员（只读自己的账号表）。读不到 → []（= 谁都对不上·从严）。
    多租户下只认企业号对得上的账号——原来 `OR enterprise_id IS NULL` 把所有「没有企业号」的账号混进每一家的成员名单（姓
    名出现在别家的「CRM 负责人对应」里、还能被绑成 / 自动对成别家客户的负责人）。单租户照旧带上没有企业号的账号（老库
    里最早那位老板和他加的人就是这样）。"""
    where = (f"FROM app_users WHERE {_ent_cond()} AND COALESCE(status, 'active')='active' "
             "AND COALESCE(role, '') <> 'vendor' LIMIT 5000")
    for cols in ("user_id, account, name, COALESCE(display_name, '') AS display_name, role",
                 "user_id, account, name, role"):       # 老库还没有 display_name 列 → 只按姓名
        try:
            from poc_pharma.db import db_client
            async with db_client.get_connection() as conn:
                rows = await conn.fetch(f"SELECT {cols} {where}", int(eid))
            return [dict(r) for r in rows]
        except Exception:  # noqa: BLE001
            continue
    return []


async def load_depts(eid: int) -> dict[int, list[str]]:
    """本公司成员在组织架构里的部门：{账号: [第一层, …, 所在部门]}。只读进程里已有的组织架构缓存——那一份是老板 / 管理员定的，
    不读员工自己能改的任何资料。组织架构没建 / 关着 / 读不到 → {}（= 不按部门分·重名的留给人选）。"""
    try:
        from poc_pharma.shared import org
        snap = org._snap_for(int(eid))
        if not snap:
            return {}
        out: dict[int, list[str]] = {}
        for uid, pid in (snap.get("uid_pid") or {}).items():
            did = (snap["people"].get(pid) or {}).get("dept_id")
            if did is not None and org.active_dept(snap, int(did)):
                path = [str(x) for x in org.dept_path(snap, int(did)) if x]
                if path:
                    out[int(uid)] = path
        return out
    except Exception:  # noqa: BLE001
        return {}


async def load_emp_fps(eid: int) -> dict[int, str]:
    """本公司成员在组织架构里登记的工号指纹：{账号: 指纹}。来自组织架构导入时选作「用户ID / 账号 / 工号」的那一列
    （`org_people.ext_key_hash`·导入时只存了指纹、没存原文）——老板 / 管理员导入的那一份，不读员工自己能改的任何资料。
    没导入过 / 组织架构关着 / 读不到 → {}（= 不按工号对）。已离开的不算。"""
    try:
        from poc_pharma.shared import org
        snap = org._snap_for(int(eid))
        if not snap:
            return {}
        out: dict[int, str] = {}
        for uid, pid in (snap.get("uid_pid") or {}).items():
            p = snap["people"].get(pid) or {}
            h = str(p.get("ext_key_hash") or "")
            if _FP_RE.match(h) and str(p.get("status") or "active") != "left":
                out[int(uid)] = h
        return out
    except Exception:  # noqa: BLE001
        return {}


async def emp_fp(eid: int, raw: Any) -> str:
    """对方系统里的工号 → 指纹：与组织架构导入**同一种算法**（org_import：同一把实例密钥·按企业隔开·同一套规范化——全角半角、
    大小写、空白不计）。这样两边比的是指纹，谁的工号原文都不用存。空 / 算不出 → 空串（= 不按工号对）。"""
    s = str(raw if raw is not None else "").strip()[:64]
    if not s:
        return ""
    try:
        from poc_pharma.shared import org_import
        hm = org_import.make_hm(await org_import.pepper(), int(eid))
        kid = org_import._key_id(org_import.tokenize(s, hm))
        return str(hm("k", kid)) if kid else ""
    except Exception:  # noqa: BLE001
        return ""


async def _binding_docs(eid: int) -> list[dict[str, Any]]:
    """对应记录（在用的 + 人取消过的·新 → 旧）。读不到 → []。"""
    try:
        from poc_pharma.shared import biz_store
        return list(await biz_store.store().list(MAP_KIND, int(eid), status=("active", "off"), limit=2000))
    except Exception:  # noqa: BLE001
        return []


def _bind_maps(docs: list[dict[str, Any]]) -> tuple[dict[tuple[str, str], int], dict[tuple[str, str], dict[str, Any]]]:
    """对应记录 → ({(来源, 键): 账号}, {(来源, 键): {"how": email / name / dept / manual / off, "by": 谁选的 | None}})。
    同一键只认最新那条：最新的是「取消过」→ 没有对应（并且不再自动对上）。"""
    binds: dict[tuple[str, str], int] = {}
    notes: dict[tuple[str, str], dict[str, Any]] = {}
    for d in docs:
        src, _, key = str(d.get("ref") or "").partition("|")
        if not src or not key or (src, key) in notes:
            continue
        raw = d.get("data")
        data: dict[str, Any] = raw if isinstance(raw, dict) else {}
        off = str(d.get("status") or "") == "off" or not d.get("owner_uid")
        how = str(data.get("how") or "")
        notes[(src, key)] = {"how": "off" if off else how if how in AUTO_HOWS else "manual", "by": data.get("by")}
        if not off:
            binds[(src, key)] = int(d["owner_uid"])
    return binds, notes


async def load_bindings(eid: int) -> dict[tuple[str, str], int]:
    """记下来的对应：{(来源, 键): 账号}（键 = 「id:<CRM 用户编号>」或老写法规范化后的文字）。读不到 → {}。"""
    return _bind_maps(await _binding_docs(eid))[0]


def _by_name(conf: Any) -> bool:
    """这条负责人说法是不是「只凭名称挂上来的」（记的时候把握标在自动线以下）。没标 / 读不懂 → 不是（按编号对上的·原口径）。"""
    try:
        return conf is not None and not isinstance(conf, bool) and float(conf) < _AUTO_LINE
    except (TypeError, ValueError):
        return False


def _money_field(field: Any) -> bool:
    """这个字段是不是钱（与业务全景「谁能看钱」同一个判定）。判不了 → 当是（从严）。"""
    try:
        from poc_pharma.shared import bizview_policy as pol
        return bool(pol.is_money_field(str(field or "")))
    except Exception:  # noqa: BLE001
        return True


def _other_systems(r: dict[str, Any]) -> bool:
    """这位客户身上有没有**别的系统**的东西（与这条 CRM 负责人说法只靠名称 / CRM 里填的联系方式对上的那些）：
    别的来源登记的编号（mixed）/ 别的系统直接记在它身上的钱类字段 / 名下有别的系统记的单据。见 bizview_store.join_owner_claims。"""
    return bool(r.get("mixed")) or bool(r.get("foreign_kids")) or any(_money_field(f) for f in r.get("foreign_fields") or ())


_TALK_FAMILIES = ("chat", "agent")                                        # 这两族来源记的任何东西都算往来
_TALK_FIELDS = ("interaction", "inquiry", "booking", "channel_identity")  # 别的来源记的这几种也算（询盘 / 预约里的联系方式是对方填的）


def _talk(src: Any, field: Any) -> bool:
    return str(src or "").split(":", 1)[0] in _TALK_FAMILIES or str(field or "") in _TALK_FIELDS


def _loose_talk(r: dict[str, Any]) -> bool:
    """别的来源的**往来**直接落在这条 CRM 记录所在的那一条上、又没有人确认过这层关系（兜底·见文件头）。存储层没给这几样（旧替
    身）→ 不算（与原来一样）。"""
    here = r.get("here") or ()
    if not any(_talk(p[0], p[1]) for p in here):
        return False
    if r.get("human_id"):
        return False
    return not any(_talk(p[0], p[1]) for p in r.get("elsewhere") or ())


def split_claims(rows: list[dict[str, Any]]) -> tuple[list[tuple[int, str, str]], list[tuple[int, str, str, str]]]:
    """存储层读出的负责人说法 → (算数的 [(根, 来源, 负责人)], 先不算的 [(根, 来源, 负责人, 为什么)])。纯函数。
    ① 只凭名称挂上来、这位客户身上又有别的系统的东西（编号 / 钱类字段 / 名下单据·_other_systems），或别的来源的往来直接落在
       CRM 记录那一条上又没人确认过（_loose_talk·R5 兜底）→ name_only；
    ② 剩下的里，同一位客户同一来源出现两个不同的负责人 → 都 disputed。
    ①里的说法不参与②的比较（否则后建一条同名公司就能把按编号对上的真负责人挤成「有争议」）。"""
    live: list[tuple[int, str, str]] = []
    held: list[tuple[int, str, str, str]] = []
    for r in rows:
        w = who_of(r.get("value_json"))      # R8：带编号的说法 → 「id:<编号>」；老写法 → 原来那段文字
        if w is None:
            continue
        raw = w["text"]
        root, src = int(r["root"]), str(r["source"])
        if _by_name(r.get("confidence")) and (_other_systems(r) or _loose_talk(r)):
            held.append((root, src, raw, "name_only"))
        else:
            live.append((root, src, raw))
    said: dict[tuple[int, str], set[str]] = {}
    for root, src, raw in live:
        said.setdefault((root, src), set()).add(okey(raw))
    bad = {k for k, v in said.items() if len(v) > 1}
    held += [(root, src, raw, "disputed") for root, src, raw in live if (root, src) in bad]
    return [c for c in live if (c[0], c[1]) not in bad], held


def crm_users(rows: list[dict[str, Any]]) -> dict[tuple[str, str], dict[str, Any]]:
    """存储层读出的负责人说法 → {(来源, 键): {"text", "id", "name", "email", "dept"}}：同一位 CRM 用户（同一个键）取**最新**那条说法
    带的名字 / 邮箱 / 部门（断言号大的·CRM 里改了名字，没被改动过的老记录上还是旧名字）。只作显示与第一次对上用。纯函数。"""
    out: dict[tuple[str, str], dict[str, Any]] = {}
    for r in rows:
        w = who_of(r.get("value_json"))
        if w is None:
            continue
        k = (str(r.get("source") or ""), okey(w["text"]))
        try:
            aid = int(r.get("id") or 0)
        except (TypeError, ValueError):
            aid = 0
        if k not in out or aid >= out[k]["aid"]:
            out[k] = {**w, "aid": aid}
    return out


async def _snapshot(eid: int, *, fresh: bool = False) -> dict[str, Any]:
    """这家企业的「CRM 负责人说法 + 成员 + 绑定」一起读一遍（缓存 CACHE_SEC 秒）。任何一步出错 → 那一步当空。
    claims = 算数的说法；held = 先不算的（见文件头）。"""
    e = int(eid or 0)
    hit = _cache.get(e)
    if hit and not fresh and time.monotonic() - hit[0] < CACHE_SEC:
        return hit[1]
    from poc_pharma.shared import bizview as bv
    claims: list[tuple[int, str, str]] = []
    held: list[tuple[int, str, str, str]] = []
    who: dict[tuple[str, str], dict[str, Any]] = {}
    try:
        async with bv._store.session() as s:
            rows = [dict(r) for r in await s.owner_claims(e, MAX_CLAIMS)]
            for r in rows:
                if r.get("root") is None:               # 存储层没给根（旧替身）→ 现查
                    r["root"] = await s.root(e, int(r["entity_id"]))
        claims, held = split_claims(rows)
        who = crm_users(rows)
    except Exception as exc:  # noqa: BLE001
        print(f"[bizview] 读 CRM 负责人说法失败: {type(exc).__name__}")
        claims, held, who = [], [], {}
    binds, notes = _bind_maps(await _binding_docs(e))
    snap = {"claims": claims, "held": held, "members": await load_members(e), "bindings": binds, "notes": notes, "who": who}
    _cache[e] = (time.monotonic(), snap)
    return snap


def reset_cache(eid: int | None = None) -> None:
    if eid is None:
        _cache.clear()
    else:
        _cache.pop(int(eid), None)


def _uid_of(snap: dict[str, Any], source: str, raw: str) -> tuple[int | None, str]:
    """一个 CRM 负责人写法 → (账号 | None, 怎么对上的)。**所有「CRM 负责人是哪个账号」都经这里**。
    记下来的对应优先：bound = 老板 / 经理选的；email / name / dept = 编号说法第一次自动对上时记下的（见文件头）；对到的人已不在用 → 不认。
    没有记下来的对应：编号说法（id:…）→ 不认（只认那一对编号·不现比名字邮箱；人取消过的 how=off）；
    老写法 → matched = 按姓名 / 邮箱现比（原口径）。"""
    key = okey(raw)
    if not key:
        return None, ""
    active = {int(m["user_id"]) for m in snap["members"]}
    b = snap["bindings"].get((source, key))
    if b is not None:
        how = str(((snap.get("notes") or {}).get((source, key)) or {}).get("how") or "")
        return (int(b), how if how in AUTO_HOWS else "bound") if int(b) in active else (None, "")
    if key.startswith(ID_PREFIX):
        return None, "off" if ((snap.get("notes") or {}).get((source, key)) or {}).get("how") == "off" else ""
    u = match_member(snap["members"], raw)
    return (u, "matched") if u is not None else (None, "")


async def name_is_unique(eid: int, uid: int, name: Any) -> bool:
    """这个姓名在本公司在用的成员里是不是只有他一个（Lucia 订单上的销售是按姓名对的——重名的两个人不能都算负责人）。
    成员表读不到 / 他不在里面 / 有重名 → False（从严：这条按姓名认的候选不算）。"""
    key = norm(name)
    if not key:
        return False
    try:
        snap = await _snapshot(eid)
        hit = {int(m["user_id"]) for m in snap["members"] if norm(m.get("name")) == key}
        return hit == {int(uid)}
    except Exception:  # noqa: BLE001
        return False


async def crm_owned(eid: int, uid: int) -> set[int]:
    """CRM 里负责人是这个人的客户（根编号）。读不到 / 对不上 → 空集（只会少认、不会多认）。"""
    try:
        snap = await _snapshot(eid)
        return {root for root, source, raw in snap["claims"] if _uid_of(snap, source, raw)[0] == int(uid)}
    except Exception:  # noqa: BLE001
        return set()


async def crm_owner_uids(eid: int, root: int) -> set[int]:
    """这位客户（根编号）在 CRM 里的负责人对到了本系统的哪些账号（绑定或姓名 / 邮箱对应·对不上的不在里面）。「信息不一致」找
    人问时用。读不到 → 空集。"""
    try:
        snap = await _snapshot(eid)
        out = {_uid_of(snap, source, raw)[0] for r, source, raw in snap["claims"] if int(r) == int(root)}
        return {int(u) for u in out if u is not None}
    except Exception:  # noqa: BLE001
        return set()


async def held_uids(eid: int, root: int) -> set[int]:
    """这位客户（根编号）身上**先不算**的 CRM 负责人说法对到了哪些账号（见文件头）。读不到 → 空集。"""
    try:
        snap = await _snapshot(eid)
        out = {_uid_of(snap, source, raw)[0] for r, source, raw, _why in snap.get("held") or () if int(r) == int(root)}
        return {int(u) for u in out if u is not None}
    except Exception:  # noqa: BLE001
        return set()


def owner_text(data: Any) -> str:
    """本机 CRM 记录（data）上的负责人 → 本模块里的写法：带用户编号（owner_id）→「id:<编号>」（写了但不合规 → 空串·不退回按名字）；
    这版之前同步的老记录只有 owner 那段文字 → 原样。"""
    d = data if isinstance(data, dict) else {}
    oid = d.get("owner_id")
    if oid is not None and oid != "":
        return id_text(oid)
    return str(d.get("owner") or "")


async def owner_uid_of(eid: int, provider: str, raw: Any) -> int | None:
    """CRM（某一家）里的一个负责人写法（「id:<编号>」或老写法的文字）→ 本系统账号（查 CRM 的同事工具用）。对不上 → None。"""
    try:
        snap = await _snapshot(eid)
        return _uid_of(snap, f"crm:{provider}", str(raw or ""))[0]
    except Exception:  # noqa: BLE001
        return None


# ── 查 CRM 的同事工具（lookup_crm·同事进程里跑）：商机金额按同一口径放开（D2-1）────────────────────────
MONEY_OWNER_ONLY = "（经营数据·只有这位客户的负责人、老板和经理可见）"
SQL_UID_BY_IDENTITY = ("SELECT user_id FROM app_users WHERE ((feishu_open_id=$1 AND $1<>'') OR (wecom_userid=$2 AND $2<>'')) "
                       "AND COALESCE(status, 'active')='active' ORDER BY user_id LIMIT 1")


async def _uid_of_subject(key: str) -> int | None:
    """rbac 的发起人键 → 本系统账号：web:<账号号> 直接认；飞书 open_id / wecom:<userid> 查自己的账号表（绑定过才有）。
    海外通道陌生人等别的身份 → None。绝不调通讯录。"""
    if key.startswith("web:"):
        return int(key[4:]) if key[4:].isdigit() else None
    oid, wid = ("", key[6:]) if key.startswith("wecom:") else (key, "")
    if ":" in oid:
        return None
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            v = await conn.fetchval(SQL_UID_BY_IDENTITY, oid, wid)
        return int(v) if v is not None else None
    except Exception:  # noqa: BLE001
        return None


async def crm_amount_scope(eid: int) -> tuple[str, dict[str, Any] | None]:
    """当前发起人看 CRM 商机金额的范围：("all", None) 老板 / 经理 / 系统调用（定时任务等没有发起人）；
    ("own", 用户) 员工且企业开关开着——只看自己负责客户的；("none", None) 开关关着 / 认不出是谁（从严）。"""
    from poc_pharma.shared import bizview as bv
    from poc_pharma.shared import rbac
    key = rbac.subject_key()
    if not key:
        return "all", None
    role = rbac.role_of(key)
    if role in ("boss", "manager"):
        return "all", None
    if not bv.staff_money_on(eid):
        return "none", None
    uid = await _uid_of_subject(key)
    if uid is None:
        return "none", None
    snap = await _snapshot(eid)
    me = next((m for m in snap["members"] if int(m["user_id"]) == uid), None)
    if me is None:
        return "none", None
    return "own", {"user_id": uid, "role": role, "name": str(me.get("name") or ""), "enterprise_id": int(eid)}


async def _crm_deal_rel(eid: int, user: dict[str, Any], provider: str, deal: dict[str, Any],
                        company: dict[str, Any] | None, *, money: bool) -> bool:
    try:
        from poc_pharma.shared import bizview as bv
        uid = int(user["user_id"])
        if money and not bv.staff_money_on(int(eid)):
            return False      # 看金额先过企业开关——原来只有「业务全景认得出」那一支看，回落到 CRM 自己的负责人时不看
        src = f"crm:{provider}"
        refs = [f"{provider}:deal:{deal.get('external_id')}"]
        if company is not None:
            refs.append(f"{provider}:company:{company.get('external_id')}")
        if bv.enabled(int(eid)):
            for ref in refs:
                root, picked = await bv.designated_owner(int(eid), src, ref)
                if root is not None:
                    ok = bool(await bv.money_can_see(int(eid), user, root)) if money \
                        else root in await bv.owner_roots(int(eid), user)
                    if ok or picked is not None or uid not in await held_uids(int(eid), root):
                        return ok
                    break     # 他在这位客户身上的 CRM 负责人说法被搁置了（见文件头）、也没人指定负责人 → 这条 CRM 记录按 CRM 自己的负责人认
        raws = [owner_text(deal.get("data")), owner_text((company or {}).get("data"))]
        for raw in raws:
            if raw and await owner_uid_of(int(eid), provider, raw) == uid:
                return True
        return False
    except Exception:  # noqa: BLE001
        return False


async def crm_deal_money_ok(eid: int, user: dict[str, Any], provider: str, deal: dict[str, Any],
                            company: dict[str, Any] | None) -> bool:
    """这位员工能不能看这条商机的金额：这条商机 / 它所属的客户在业务全景里认得出 → 以业务全景的负责人为准
    （老板 / 经理指定的优先·否则自动认的候选）；认不出（业务全景关着 / 还没记进去）→ 只看 CRM 自己的负责人是不是他。出错 → 不给。"""
    return await _crm_deal_rel(eid, user, provider, deal, company, money=True)


async def crm_deal_owner_ok(eid: int, user: dict[str, Any], provider: str, deal: dict[str, Any],
                            company: dict[str, Any] | None) -> bool:
    """这位员工是不是这条商机（它所属客户）的**负责人**（确认「改商机」用）。与 crm_deal_money_ok 同一套认法，只是不看「员工
    看金额」开关（开关管的是看不看得到数，不是谁负责）。出错 → 不是。"""
    return await _crm_deal_rel(eid, user, provider, deal, company, money=False)


async def _held_ents(eid: int, roots: list[int]) -> dict[int, dict[str, Any]]:
    """待确认的那些客户 → {根: {"name": 显示名, "picked": 老板 / 经理指定的账号 | None}}。经业务全景的存储会话读实体
    （与 _snapshot 同一个读法·不直接查底表）。读不到的不在里面——调用方照样列出来、名字给编号占位（读不到不当成「已经有人确认过」）。"""
    out: dict[int, dict[str, Any]] = {}
    if not roots:
        return out
    try:
        from poc_pharma.shared import bizview as bv
        async with bv._store.session() as s:
            for r in roots[:HELD_READ_MAX]:
                ent = await s.get_entity(int(eid or 0), int(r))
                if ent:
                    out[int(r)] = {"name": str(ent.get("display_name") or "").strip()[:120], "picked": ent.get("owner_uid")}
    except Exception as exc:  # noqa: BLE001
        print(f"[bizview] 读待确认负责人的客户失败: {type(exc).__name__}")
    return out


async def _held_view(eid: int, snap: dict[str, Any]) -> list[dict[str, Any]]:
    """界面「待确认的负责人」（R4）：先不算的 CRM 负责人说法，一位客户 × 一个来源 × 一个负责人写法一行（同一个写法记了两条只列一行）。
    老板 / 经理已经指定了负责人的客户不列。每行：entity_id / source / source_label / owner / why / uid（R3 原有）
    + customer（客户显示名·读不到给「#编号」）+ uid_name（对到的账号姓名·没对上为空）+ how（bound / matched / email / name / dept / off / ""）；
    编号说法（R8）另带 owner_key（「id:<CRM 用户编号>」）与 owner_email。对到的人已经从别的来路负责这位客户的不列（见文件头）。
    没对上账号的（uid 为空）要先在「CRM 负责人对应」里对上人才能确认。只是列出来——不改任何判定。"""
    from poc_pharma.shared import bizview_policy as pol
    rows: dict[tuple[int, str, str], tuple[int, str, str, str]] = {}
    for r, sc, rw, why in snap.get("held") or ():
        rows.setdefault((int(r), str(sc), okey(rw)), (int(r), str(sc), str(rw), str(why)))
    if not rows:
        return []
    ents = await _held_ents(eid, sorted({k[0] for k in rows}))
    names = {int(m["user_id"]): str(m.get("name") or m.get("display_name") or "") for m in snap["members"]}
    todo: list[tuple[int, str, str, str, int | None, str, dict[str, Any]]] = []
    for key in sorted(rows):
        root, sc, rw, why = rows[key]
        info = ents.get(root) or {}
        if info.get("picked") is not None:
            continue
        uid, how = _uid_of(snap, sc, rw)
        todo.append((root, sc, rw, why, uid, how, info))
    already = await _already_owner(eid, snap, {int(t[4]) for t in todo if t[4] is not None})
    out: list[dict[str, Any]] = []
    for root, sc, rw, why, uid, how, info in todo:
        if uid is not None and root in already.get(int(uid), ()):
            continue      # R8：他已经从别的来路是这位客户的负责人 → 确认不确认没有区别，不列（见文件头）
        w = (snap.get("who") or {}).get((sc, okey(rw))) or {}
        row = {"entity_id": root, "source": sc, "source_label": pol.source_label(sc), "owner": _shown(rw, w), "why": why,
               "uid": uid, "customer": info.get("name") or f"#{root}",
               "uid_name": names.get(uid, "") if uid is not None else "", "how": how}
        if str(rw).startswith(ID_PREFIX):      # 编号说法：owner 是 CRM 里的名字（给人看）；owner_key 才是这位用户（两位重名的用户靠它分开）
            row.update(owner_key=rw, owner_email=str(w.get("email") or ""))
        out.append(row)
    return out


def _shown(text: str, who: dict[str, Any]) -> str:
    """界面上「CRM 里写的负责人」这一栏：编号说法 → CRM 里的名字（没有名字给编号）；老写法 → 那段文字。"""
    if str(text).startswith(ID_PREFIX):
        return str(who.get("name") or who.get("id") or str(text)[len(ID_PREFIX):])
    return str(text)


ALREADY_MAX = 100      # 「待确认」里一次最多替这么多位成员查「是不是已经从别的来路负责」（再多的不查 = 照样列）


async def _already_owner(eid: int, snap: dict[str, Any], uids: set[int]) -> dict[int, set[int]]:
    """这些成员各自**此刻已经负责**的客户（根编号）：订单上的销售是他 / 老板经理指定了他 / 询盘分配给了他 / 算数的 CRM 说法是他
    （业务全景的 owner_roots·搁置的说法不在里面）。读不到 / 出错 → 那位成员当没有（= 照样列在待确认里·从严）。"""
    out: dict[int, set[int]] = {}
    if not uids:
        return out
    try:
        from poc_pharma.shared import bizview as bv
        by_uid = {int(m["user_id"]): m for m in snap["members"]}
        for uid in sorted(uids)[:ALREADY_MAX]:
            m = by_uid.get(uid)
            if m is None:
                continue
            user = {"user_id": uid, "role": str(m.get("role") or ""), "name": str(m.get("name") or ""), "enterprise_id": int(eid or 0)}
            out[uid] = {int(x) for x in await bv.owner_roots(int(eid or 0), user)}
    except Exception as exc:  # noqa: BLE001
        print(f"[bizview] 查待确认的人是否已是负责人失败: {type(exc).__name__}")
    return out


def _held_note_uids(snap: dict[str, Any]) -> list[int]:
    """老板和经理（本公司在用的·成员表读不到 = 谁也不发）。"""
    return sorted({int(m["user_id"]) for m in snap["members"] if m.get("role") in ("boss", "manager")})[:20]


async def tell_held(eid: int) -> int:
    """CRM 同步完调用（R4）：待确认负责人的客户从没有变成有、或比上次告诉时多了 → 给老板和经理各留一条通知
    （只按人投递进通知中心·不发群·同一家一天最多一条；被一天一条挡住的不记数，明天的同步再告诉）。→ 这次告诉了几位。
    缓存库不可用 / 任何一步出错 → 不发（宁可少一条，不要每轮同步都发）。全程不抛。"""
    try:
        e = int(eid or 0)
        from poc_pharma.shared import bizview as bv
        if not bv.enabled(e):
            return 0
        from poc_pharma.channels import base
        r = await base.redis()
        seen = f"bizview:ownerheld:seen:{e}"
        snap = await _snapshot(e, fresh=True)
        n = len({h["entity_id"] for h in await _held_view(e, snap)}) if snap.get("held") else 0
        raw = await r.get(seen)
        last = int(raw) if raw else 0
        if n <= last:
            if n < last:
                await r.set(seen, str(n))          # 确认掉了一些：记下新的数，以后再多出来才再告诉
            return 0
        day = f"bizview:ownerheld:told:{e}"
        if not await r.set(day, "1", nx=True, ex=HELD_NOTE_GAP):
            return 0
        from poc_pharma.shared.secretary_outbox import notify_secretary
        text = HELD_NOTE.format(n=n)
        sent = 0
        for uid in _held_note_uids(snap):
            try:
                if await notify_secretary(text, from_agent=HELD_NOTE_FROM, eid=e, to_uid=uid):
                    sent += 1
            except Exception:  # noqa: BLE001
                pass
        if sent:
            await r.set(seen, str(n))
        else:
            await r.delete(day)                    # 一位也没送到 → 不占今天这一条，下一轮同步再试
        return sent
    except Exception as exc:  # noqa: BLE001
        print(f"[bizview] 待确认负责人的提醒没发成: {type(exc).__name__}")
        return 0


async def overview(eid: int) -> dict[str, Any]:
    """界面「CRM 负责人对应」：每个出现过的负责人对上了谁、名下几位客户、怎么对上的；外加成员表（给人挑）。"""
    from poc_pharma.shared import bizview_policy as pol
    snap = await _snapshot(eid, fresh=True)
    names = {int(m["user_id"]): str(m.get("name") or m.get("display_name") or "") for m in snap["members"]}
    depts = {u: " / ".join(p) for u, p in (await load_depts(int(eid or 0))).items()}
    mails = {int(m["user_id"]): _mail(m.get("account")) for m in snap["members"]}      # 登录账号是邮箱的才给（手机号不出）
    bosses = {int(m["user_id"]) for m in snap["members"] if m.get("role") == "boss"}   # 下拉里本来就不列老板
    agg: dict[tuple[str, str], dict[str, Any]] = {}
    held = list(snap.get("held") or ())
    for _root, source, raw in [*snap["claims"], *[(r, sc, rw) for r, sc, rw, _why in held]]:   # 先不算的也列出来（照样可以先绑好）
        k = (source, okey(raw))
        it = agg.setdefault(k, {"source": source, "source_label": pol.source_label(source), "owner": raw, "customers": 0})
        it["customers"] += 1
    items = []
    for (source, key), it in agg.items():
        uid, how = _uid_of(snap, source, it["owner"])
        w = (snap.get("who") or {}).get((source, key)) or {}
        by = ((snap.get("notes") or {}).get((source, key)) or {}).get("by")
        # R8：每行是 CRM 里的一位用户——他在 CRM 里的名字 / 邮箱 / 部门（有的话）、对到的账号（姓名 + 部门 + 登录邮箱·方便区分重名）、
        # 怎么对上的（email / name / dept = 自动；bound = 某人选的·by_name；off = 取消过；matched = 老写法现比）、名字相同的账号（给人选时排前面）
        items.append({**it, "uid": uid, "name": names.get(uid or -1, ""), "how": how,
                      "by_id": bool(key.startswith(ID_PREFIX)), "owner_id": str(w.get("id") or ""),
                      "owner_name": _shown(it["owner"], w) if key.startswith(ID_PREFIX) else str(w.get("name") or ""),
                      "owner_email": str(w.get("email") or ""), "owner_dept": str(w.get("dept") or ""),
                      "dept": depts.get(uid or -1, ""), "account": mails.get(uid or -1, ""),
                      "by_name": names.get(int(by), "") if how == "bound" and isinstance(by, int) else "",
                      "same_name": [u for u in same_name(snap["members"], w.get("name")) if u not in bosses] if uid is None else []})
    items.sort(key=lambda x: (x["uid"] is not None, -x["customers"], x["source"], x["owner"]))
    # 先不算的负责人说法（等老板 / 经理指定负责人）：哪位客户、哪个来源、CRM 里写的是谁、为什么（name_only / disputed）
    # R4：每条带客户显示名与对到的账号姓名；已经指定了负责人的客户不再列（见 _held_view）
    held_items = await _held_view(eid, snap)
    return {"items": items[:500], "unmatched": sum(1 for x in items if x["uid"] is None),
            "held": len(held_items), "held_items": held_items[:HELD_SHOW],
            "held_customers": len({h["entity_id"] for h in held_items}),
            "members": [{"user_id": int(m["user_id"]), "name": names[int(m["user_id"])], "role": m.get("role") or "",
                         "dept": depts.get(int(m["user_id"]), ""), "account": mails.get(int(m["user_id"]), "")}
                        for m in snap["members"] if m.get("role") != "boss"][:2000]}


async def bind(eid: int, source: str, owner: Any, uid: int | None, *, by_uid: int | None) -> dict[str, Any]:
    """老板 / 经理把「CRM 里的这位负责人」对到一个账号。owner = 界面那一行的写法：「id:<CRM 用户编号>」（R8·之后只认这一对编号）
    或老写法的文字。uid=None → 取消：编号说法记一条「取消过」（不再自动对上·要人重新选）；老写法回到按姓名 / 邮箱现比（原口径）。
    同一位 CRM 用户只留一条在用的对应（旧的标 replaced·留着可查）。"""
    from poc_pharma.shared import biz_store
    e = int(eid or 0)
    if not _SOURCE_RE.match(str(source or "")):
        raise OwnerMapError("bad_source")
    key = okey(owner)
    if not key:
        raise OwnerMapError("bad_owner")
    if uid is not None and int(uid) not in {int(m["user_id"]) for m in await load_members(e)}:
        raise OwnerMapError("no_member")
    by_id = key.startswith(ID_PREFIX)
    ref = f"{source}|{key}"[:80]
    st = biz_store.store()
    prev: int | None = None
    for old in await st.list(MAP_KIND, e, status=("active", "off"), ref=ref, limit=50):
        if prev is None and old.get("status") == "active" and old.get("owner_uid"):
            prev = int(old["owner_uid"])
        await st.update(MAP_KIND, e, old["id"], {"status": "replaced"})
    shown = key if by_id else str(owner)[:80]          # 编号说法只存编号（不存 CRM 里的名字 / 邮箱）
    if uid is not None:
        await st.insert(MAP_KIND, e, {"source": source, "owner": shown, "by": by_uid, "how": "manual"}, status="active",
                        owner_uid=int(uid), ref=ref)
    elif by_id:
        await st.insert(MAP_KIND, e, {"source": source, "owner": shown, "by": by_uid, "how": "off"}, status="off", ref=ref)
    reset_cache(e)
    try:
        from poc_pharma.shared.observability import log_decision
        # 不记负责人写法（CRM 里的姓名 / 邮箱）；记被绑的**账号号**——这一下等于把这位负责人名下客户的金额给了一个账号，事后要查
        # 得到给了谁（账号号不是姓名手机号）。R8：编号说法另记 CRM 用户编号与改绑前的账号号（都是编号）。
        more = {"crm_user": key[len(ID_PREFIX):], "prev_uid": prev} if by_id else {}
        log_decision("bizview_owner_map", eid=e, source=source, bound=uid is not None, by=by_uid,
                     to_uid=int(uid) if uid is not None else None, **more)
    except Exception:  # noqa: BLE001
        pass
    return {"ok": True}


async def auto_bind(eid: int) -> int:
    """CRM 同步完调用（R8）：还没有任何对应记录的 CRM 用户（编号说法），按文件头 ①②③ 第一次对上 → 记下「CRM 用户编号 ↔ 账号编号」。
    → 这次新对上了几位。已经有对应的、人取消过的不动（存的时候原子地再看一眼·不会盖掉人刚选的）；分不出的留给人选。
    留痕只记编号（来源 / CRM 用户编号 / 账号号 / 怎么对上的），不记姓名邮箱。全程不抛。"""
    try:
        e = int(eid or 0)
        from poc_pharma.shared import bizview as bv
        if not bv.enabled(e):
            return 0
        snap = await _snapshot(e, fresh=True)
        todo = [(k, w) for k, w in sorted((snap.get("who") or {}).items())
                if k[1].startswith(ID_PREFIX) and k not in (snap.get("notes") or {}) and _SOURCE_RE.match(k[0])]
        if not todo or not snap["members"]:
            return 0
        depts = await load_depts(e)
        emps = await load_emp_fps(e) if any(w.get("emp") for _k, w in todo) else {}
        from poc_pharma.shared import biz_store
        st = biz_store.store()
        done = 0
        for (source, key), w in todo:
            uid, how = first_match(snap["members"], depts, w, emps)
            if uid is None:
                continue
            ref = f"{source}|{key}"[:80]
            got = await st.insert_capped(MAP_KIND, e, ref, 1, ("active", "off"),
                                         {"source": source, "owner": key, "by": None, "how": how}, status="active",
                                         owner_uid=int(uid))
            if got is None:
                continue
            done += 1
            try:
                from poc_pharma.shared.observability import log_decision
                log_decision("bizview_owner_map_auto", eid=e, source=source, crm_user=key[len(ID_PREFIX):], to_uid=int(uid), how=how)
            except Exception:  # noqa: BLE001
                pass
            if done >= AUTO_MAX:
                break
        if done:
            reset_cache(e)
        return done
    except Exception as exc:  # noqa: BLE001
        print(f"[bizview] 自动对上 CRM 负责人失败: {type(exc).__name__}")
        return 0


async def tell_auto(eid: int, n: int = 0) -> int:
    """CRM 同步完调用（R8）：这一轮（加上之前被「一天一条」挡住没说的）自动对上了几位 CRM 用户 → 给老板和经理各留一条汇总
    （只按人投递进通知中心·不发群·同一家一天最多一条·不带姓名邮箱，只说几位 + 去哪看）。→ 这次告诉了几位。
    缓存库不可用 / 出错 → 不发。全程不抛。"""
    try:
        e = int(eid or 0)
        from poc_pharma.channels import base
        r = await base.redis()
        pend = f"bizview:ownerauto:pending:{e}"
        raw = await r.get(pend)
        total = (int(raw) if raw else 0) + max(0, int(n or 0))
        if total <= 0:
            return 0
        if n:
            await r.set(pend, str(total))
        day = f"bizview:ownerauto:told:{e}"
        if not await r.set(day, "1", nx=True, ex=AUTO_NOTE_GAP):
            return 0
        from poc_pharma.shared.secretary_outbox import notify_secretary
        snap = await _snapshot(e)
        text = AUTO_NOTE.format(n=total)
        sent = 0
        for uid in _held_note_uids(snap):
            try:
                if await notify_secretary(text, from_agent=HELD_NOTE_FROM, eid=e, to_uid=uid):
                    sent += 1
            except Exception:  # noqa: BLE001
                pass
        if sent:
            await r.delete(pend)
        else:
            await r.delete(day)                    # 一位也没送到 → 不占今天这一条，下一轮同步再试
        return sent
    except Exception as exc:  # noqa: BLE001
        print(f"[bizview] 自动对上的汇总没发成: {type(exc).__name__}")
        return 0


__all__ = ["AUTO_HOWS", "ID_PREFIX", "MAP_KIND", "MONEY_OWNER_ONLY", "MSG", "NAME_ONLY_CONF", "OwnerMapError", "auto_bind",
           "bind", "crm_amount_scope", "crm_deal_money_ok", "crm_deal_owner_ok", "crm_owned", "crm_owner_uids", "crm_users",
           "emp_fp", "first_match", "held_uids", "id_text", "load_bindings", "load_depts", "load_emp_fps", "load_members", "match_member", "name_is_unique",
           "norm", "okey", "overview", "owner_text", "owner_uid_of", "reset_cache", "same_name", "split_claims", "tell_auto",
           "tell_held", "who_of"]
