"""CRM 同步（C3-1 令牌 / 健康检查 + C3-4 进业务全景）。

做三件事：
1. **拿可用的访问令牌**（`conn_for`）：OAuth 五家快到期就经中央无状态代理刷新（client secret 只在中央）；
   纷享销客 / 销售易用客户自己的应用凭证直连对方换令牌（不经中央）。刷新被拒 → 连接标「授权已失效」、提醒老板重连。
2. **增量同步**（`sync_once`）：每家每类按游标翻页（每轮每类封顶几页·对方限流额度留给客户自己用），记录落本机 crm_records；
   外来文本过注入防护（归一化 + 中和）、命中打污染标记；受管制品相关的商机金额打 rx 标记（出口一律不出价）；
   CRM 客户与 Lucia 客户名册**只建对应关系**（crm_links·绝不改 Lucia 客户表）。
3. **进业务全景**：每条记录的关键字段调 `bizview.record_assertion(source="crm:<家>")`（C1 实现；import 失败 / 关着 /
   返回 None 一律跳过）。手机号 / 邮箱只给指纹；受管制品的商机金额不送（价格红线新出口）。

后台循环（main 生命周期）：FF_CRM_CONNECT 开、单企业实例、至少连了一家才动；每家每 CRM_SYNC_MIN（默认 30）分钟一轮。
没连任何一家 = 每分钟看一眼本机缓存库，不碰网络。
"""
from __future__ import annotations

import asyncio
import json
import os
import time
from typing import Any

from poc_pharma.shared import crm_adapters as ca
from poc_pharma.shared import crm_model as cm
from poc_pharma.shared import crm_store as store

FLAG = "FF_CRM_CONNECT"
REFRESH_AHEAD = 300                 # 离到期不足 5 分钟就刷新
SYNC_ORDER: tuple[str, ...] = ("company", "contact", "deal", "activity", "task")
BIZ_FIELDS = {"company": ("name", "domain", "industry", "city", "country", "owner"),
              "deal": ("name", "stage", "stage_state", "amount", "currency", "close_date")}


def enabled() -> bool:
    try:
        from poc_pharma.shared import runtime_flags
        return runtime_flags.is_on(FLAG)
    except Exception:  # noqa: BLE001
        return True


def sync_every() -> int:
    try:
        return max(5, min(int(os.getenv("CRM_SYNC_MIN", "30") or 30), 24 * 60)) * 60
    except ValueError:
        return 30 * 60


def _log(event: str, **kw: Any) -> None:
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision(event, **kw)
    except Exception:  # noqa: BLE001
        pass


# ── 令牌 ──────────────────────────────────────────────────────────────────────
class ConnError(Exception):
    """拿不到能用的连接。kind：not_connected / reconnect（授权失效·要老板重连）/ broker（中央暂时不通）/ unavailable。"""

    def __init__(self, kind: str) -> None:
        super().__init__(kind)
        self.kind = kind


async def _broker(path: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    from poc_pharma.channels import connect
    return await connect._broker("POST", path, body)


async def conn_for(eid: int, provider: str) -> ca.Conn:
    rec = await store.load_conn(eid, provider)
    if rec is None:
        raise ConnError("not_connected")
    sec = rec.get("secrets")
    if not sec:
        raise ConnError("reconnect")           # 钥匙换了 / 数据坏了：解不开 = 要重新连接
    extra = dict(rec.get("extra") or {})
    try:
        from poc_pharma.channels import base
        raw = await (await base.redis()).get(f"crm:stages:{int(eid)}:{provider}")
        extra["stage_map"] = json.loads(raw) if raw else {}
    except Exception:  # noqa: BLE001
        extra["stage_map"] = {}
    now = time.time()
    token = sec.get("token", "")
    exp = float(rec.get("expires_at") or 0)
    if token and exp - now > REFRESH_AHEAD:
        return ca.Conn(provider, token, str(rec.get("api_base") or ""), extra)
    if provider in cm.CREDS_PROVIDERS:
        return await _creds_token(eid, provider, rec, sec, extra)
    st, d = await _broker(f"/crm/{provider}/refresh", {
        "refresh_token": sec.get("refresh", ""), "api_base": rec.get("api_base") or "",
        "accounts_server": extra.get("accounts_server") or "", "login": extra.get("login") or ""})
    if st == 0 or st >= 500 or st == 429:
        raise ConnError("broker")
    if st == 409:
        raise ConnError("unavailable")
    if st == 200:       # F3（Y-4）：中央通、对方令牌接口一时不通（网络错 / 限流 / 5xx）→ 不是授权失效：不改状态，下一轮再试
        from poc_pharma.channels import connect
        if connect.refresh_transient(d):
            err = d.get("error")
            up = err.get("status") if isinstance(err, dict) else None
            _log("crm_refresh_transient", provider=provider)
            raise ConnError("rate" if up == 429 else "server")
    at = str(d.get("access_token") or "")
    if st != 200 or d.get("status") != "ok" or not at:
        await store.update_public(eid, provider, status="error", error="reconnect", last_check=int(now))
        _log("crm_refresh_failed", provider=provider)
        raise ConnError("reconnect")
    new_sec = {**sec, "token": at}
    if d.get("refresh_token"):
        new_sec["refresh"] = str(d["refresh_token"])       # Microsoft 每次刷新都给新的刷新令牌
    api_base = str(d.get("api_base") or rec.get("api_base") or "")
    await store.update_secrets(eid, provider, new_sec, expires_at=int(now) + int(d.get("expires_in") or 1800),
                               refreshed_at=int(now), api_base=api_base, status="ok", error="")
    return ca.Conn(provider, at, api_base, extra)


async def _creds_token(eid: int, provider: str, rec: dict[str, Any], sec: dict[str, str],
                       extra: dict[str, Any]) -> ca.Conn:
    now = int(time.time())
    try:
        if provider == "fxiaoke":
            ad = ca.Fxiaoke()
            api = str(rec.get("api_base") or ad.DEFAULT_BASE)
            tok, corp, exp = await ad.token(sec, api)
            extra = {**extra, "corp_id": corp, "open_user_id": sec.get("open_user_id", "")}
            await store.update_secrets(eid, provider, {**sec, "token": tok}, expires_at=now + exp,
                                       extra={k: v for k, v in extra.items() if k != "stage_map"}, status="ok", error="")
            return ca.Conn(provider, tok, api, extra)
        ad2 = ca.Xiaoshouyi()
        tok, exp = await ad2.token(sec)
        await store.update_secrets(eid, provider, {**sec, "token": tok}, expires_at=now + exp, status="ok", error="")
        return ca.Conn(provider, tok, str(rec.get("api_base") or ad2.DEFAULT_BASE), extra)
    except ca.CrmError as e:
        if e.kind == "auth":
            await store.update_public(eid, provider, status="error", error="reconnect", last_check=now)
            raise ConnError("reconnect") from None
        raise ConnError("broker") from None


async def probe(eid: int, provider: str) -> dict[str, Any]:
    """健康检查：拿令牌（必要时刷新）+ 对方最便宜的一次只读调用。→ {ok, kind}。"""
    now = int(time.time())
    try:
        c = await conn_for(eid, provider)
        await ca.get(provider).probe(c)
    except ConnError as e:
        return {"ok": False, "kind": e.kind}
    except ca.CrmError as e:
        if e.kind == "auth":
            await store.update_public(eid, provider, status="error", error="reconnect", last_check=now)
            return {"ok": False, "kind": "reconnect"}
        return {"ok": False, "kind": e.kind}
    await store.update_public(eid, provider, status="ok", error="", last_check=now)
    return {"ok": True, "kind": ""}


# ── 外来内容 / 价格红线 ───────────────────────────────────────────────────────────
_TEXT_FIELDS = ("body", "stage", "industry", "title", "owner", "owner_name", "owner_dept")


async def _guard(eid: int, provider: str, rows: list[dict[str, Any]], names: set[str] | None
                 ) -> list[dict[str, Any]]:
    """每条：外来文本过注入防护（命中 → 这条所有文字中和 + tainted）；含受管制名（或名单读不到）→ rx_hit。"""
    from poc_pharma.shared import compute_guard, injection_guard
    out = []
    for r in rows:
        texts = [r.get("name") or ""] + [str((r.get("fields") or {}).get(k) or "") for k in _TEXT_FIELDS] \
            + [f"{k}: {v}" for k, v in (r.get("custom") or {}).items()]
        blob = "\n".join(t for t in texts if t)
        tainted = False
        if blob:
            try:
                v = await injection_guard.inspect(blob, source=f"external:crm:{provider}", enterprise_id=eid)
                if v.blocked():
                    tainted = True
                    r = {**r, "name": injection_guard.neutralize(r.get("name") or ""),
                         "fields": {k: (injection_guard.neutralize(v2) if isinstance(v2, str) else v2)
                                    for k, v2 in (r.get("fields") or {}).items()},
                         "custom": {k: injection_guard.neutralize(str(v2)) for k, v2 in (r.get("custom") or {}).items()}}
            except Exception:  # noqa: BLE001 - 防线 4 非承重
                pass
        rx = compute_guard.rx_hit(blob, names)
        out.append({**r, "tainted": tainted, "rx_hit": rx})
    return out


# ── 业务全景 ──────────────────────────────────────────────────────────────────
def _bizview() -> Any:
    try:
        from poc_pharma.shared import bizview  # type: ignore[attr-defined]
        return bizview
    except Exception:  # noqa: BLE001 - C1 的业务全景还没合进来 / 出错 → 跳过
        return None


async def record_bizview(eid: int, provider: str, rows: list[dict[str, Any]], *, by_uid: int | None = None) -> int:
    """同步来的记录 → 业务全景断言（只追加·谁在什么时候说了什么）。返回记了几条。全程不抛。
    - 客户（company）：名称 / 域名 / 行业 / 城市 / 国家 / 负责人；
    - 联系人：只把**指纹**挂到所属客户上（contact_fp），姓名职位不进全景。CRM 里填的联系方式只当「对方自报」——业务全景
      把 CRM 来源带来的手机 / 邮箱指纹记成 crm_contact（不算硬编号·`bizview._resolve`）：别的来源凭这个号码进来不自动
      认到这条公司上，只提一条待确认；可信来源（进销存 / 客户名册）把同一个号码登记在同一位客户名下才转正。这里的写法
      没变；
    - 商机：名称 / 阶段 / 金额 / 币种 / 预计成交日——**受管制品相关（或名单读不到）的金额不送**；
      业务全景认 "deal" 这一类就按商机记，不认就挂到所属客户上（field = deal:<编号那一段>:字段·见 crm_model.deal_field）；
    - 跟进：最近一次跟进（类型 / 主题 / 时间）挂到所属客户上。"""
    bv = _bizview()
    if bv is None:
        return 0
    try:
        if not bv.enabled(int(eid)):
            return 0
    except Exception:  # noqa: BLE001
        return 0
    kinds = getattr(bv, "ENTITY_KINDS", None) or getattr(bv, "KINDS", None) or ()
    deal_kind = "deal" if "deal" in kinds else ""
    src = f"crm:{provider}"
    n = 0

    async def put(kind: str, key: dict[str, Any], field_: str, value: Any, row: dict[str, Any]) -> None:
        nonlocal n
        if value in (None, ""):
            return
        kw: dict[str, Any] = dict(
            source=src, source_ref=f"{provider}:{row['kind']}:{row['external_id']}", entity_kind=kind,
            entity_key=key, field=field_, value=value, as_of=row.get("updated_at"),
            evidence={"system": cm.PROVIDERS[provider]["name"], "kind": row["kind"], "id": row["external_id"]},
            tainted=bool(row.get("tainted")), by_uid=by_uid)
        if field_ == "owner":
            # CRM 公司的线索 = 这家 CRM 自己的客户编号 + 名称。这个编号只在这家 CRM 里有意义，对不上别的系统（进销存 / 客户名册 /
            # 单据…）的任何记录——这条公司与别的系统的数之间**只可能靠名称**（或 CRM 里填的联系方式）对上：第一次进来是按名称并到客
            # 户上的，之后每轮同步按 CRM 编号硬对上，但「它和别的系统的那位客户是不是同一个」始终没人核实过。所以负责人说法一律照实
            # 标成「只凭名称」（把握 < 自动线·不因为后来有了硬编号而变）。读的那一头（bizview_owners）据此判：这位客户身上有别的来
            # 源的东西（编号 / 钱类字段 / 名下单据）时，这条负责人说法先不算，等老板 / 经理指定——否则员工在 CRM 里自己建一条同名公
            # 司、负责人填自己，就成了真实客户的负责人、看到金额。以后公司线索里要是带上能和别的系统对上的硬编号（税号 / 进销存客户
            # 编码…），这里要跟着改（锁会提醒）。
            from poc_pharma.shared.bizview_owners import NAME_ONLY_CONF
            kw["confidence"] = NAME_ONLY_CONF
        cur = str((row.get("data") or {}).get("currency") or "")
        if field_.endswith("amount") and cur:
            kw["currency"] = cur                         # 接口补充：金额带币种（旧版全景不认 → 去掉重试）
        try:
            try:
                res = await bv.record_assertion(int(eid), **kw)
            except TypeError:
                kw.pop("currency", None)
                res = await bv.record_assertion(int(eid), **kw)
            if res is not None:
                n += 1
        except Exception:  # noqa: BLE001 - 全景出错不影响同步
            pass

    async def owner_of(r: dict[str, Any]) -> Any:
        """负责人说法的值（编号对编号·形状见 crm_model.owner_claim）：带 CRM 用户编号的 → {"id", "name", "email", "dept"}；这条记
        录没拿到编号 → 原来那段文字。优先用这一轮同步带回来的原样（fields·邮箱是原值）——落本机 CRM 记录的 data 里邮箱
        只有打码值。对方给了工号的：只带**指纹**（emp_fp·与组织架构导入同一种算法·bizview_owners.emp_fp），原文不记。"""
        src_f = r.get("fields") if isinstance(r.get("fields"), dict) and r.get("fields") else (r.get("data") or {})
        v = cm.owner_claim(src_f)
        if isinstance(v, dict) and src_f.get("owner_emp"):
            try:
                from poc_pharma.shared import bizview_owners
                fp = await bizview_owners.emp_fp(int(eid), src_f.get("owner_emp"))
                if fp:
                    v["emp_fp"] = fp
            except Exception:  # noqa: BLE001 - 算不出就不带（= 不按工号对）
                pass
        return v

    def customs(r: dict[str, Any], *, deal: Any = None) -> list[tuple[str, Any]]:
        """自定义字段 → [("custom:<API 名>", 值)]（商机上的 → "custom:deal:<那一段>:<API 名>"·字段名经 crm_model.custom_field）：
        个人信息只送指纹；受管制品相关（或名单读不到）→ 数字一律打码。"""
        from poc_pharma.shared import compute_guard
        fps = r.get("custom_fp") or {}
        out: list[tuple[str, Any]] = []
        for k, v in ((r.get("data") or {}).get("custom") or {}).items():
            val: Any = {"fingerprint": fps[k]} if k in fps else str(v)
            if r.get("rx_hit") and isinstance(val, str):
                val = compute_guard.mask_price(val, None)
            name = cm.custom_field(k, deal=deal)
            if name:
                out.append((name, val))
        return out

    for r in rows:
        f = r.get("data") or r.get("fields") or {}
        refs = r.get("refs") or {}
        if r["kind"] == "company":
            key = {"crm": f"{provider}:{r['external_id']}", "name": r.get("name") or ""}
            if f.get("domain"):
                key["domain"] = f["domain"]
            for fld in BIZ_FIELDS["company"]:
                await put("customer", key, fld, r.get("name") if fld == "name" else await owner_of(r) if fld == "owner" else f.get(fld), r)
            for fld, v in customs(r):
                await put("customer", key, fld, v, r)
        elif r["kind"] == "contact" and refs.get("company"):
            fp = {k: v for k, v in (("phone_fp", r.get("phone_fp")), ("email_fp", r.get("email_fp"))) if v}
            if fp:
                await put("customer", {"crm": f"{provider}:{refs['company']}", **fp}, "contact_fp", fp, r)
        elif r["kind"] == "deal":
            vals = {fld: (r.get("name") if fld == "name" else f.get(fld)) for fld in BIZ_FIELDS["deal"]}
            if r.get("rx_hit"):
                vals["amount"] = None               # 价格红线：受管制品的商机金额不进全景
            if deal_kind:
                key = {"crm": f"{provider}:{r['external_id']}", "name": r.get("name") or ""}
                if refs.get("company"):
                    key["customer_crm"] = f"{provider}:{refs['company']}"
                for fld, v in [*vals.items(), *customs(r)]:
                    await put(deal_kind, key, fld, v, r)
            elif refs.get("company") and cm.deal_seg(r["external_id"]):
                # 字段名经 crm_model.deal_field：原来把商机编号原样拼进字段名，Salesforce / Dynamics / 纷享销客这类带大写字母、横杠或超
                # 过 24 位的编号整条被业务全景拒收——商机没进去，而且没有任何动静。
                key = {"crm": f"{provider}:{refs['company']}"}
                for fld, v in vals.items():
                    await put("customer", key, cm.deal_field(r["external_id"], fld), v, r)
                for name, v in customs(r, deal=r["external_id"]):
                    await put("customer", key, name, v, r)
        elif r["kind"] == "activity" and refs.get("company"):
            await put("customer", {"crm": f"{provider}:{refs['company']}"}, "last_activity",
                      {"type": f.get("type"), "subject": r.get("name"), "at": f.get("at")}, r)
    return n


# ── 一轮同步（大数据量：增量 + 分页 + 每页落游标可中断续跑 + 限流退避 + 不拖慢主服务）──────────────────
def _cur_key(eid: int, provider: str, kind: str) -> str:
    return f"crm:cursor:{int(eid)}:{provider}:{kind}"


def _page_pause() -> float:
    """每翻一页歇一下（默认 0.2 秒）：首次全量同步几十万条时把事件循环让给主服务。"""
    try:
        return max(0.0, min(float(os.getenv("CRM_SYNC_PAGE_PAUSE", "0.2") or 0.2), 5.0))
    except ValueError:
        return 0.2


async def _sleep(sec: float) -> None:          # 测试替身改这里
    await asyncio.sleep(sec)


class StoppedError(Exception):
    """老板点了「暂停同步」：这一页处理完就停，游标已落，下次接着翻。"""


async def _stop_requested(r: Any, eid: int, provider: str) -> bool:
    try:
        return bool(await r.get(f"crm:stop:{int(eid)}:{provider}"))
    except Exception:  # noqa: BLE001
        return False


async def _sync_kind(eid: int, provider: str, kind: str, c: ca.Conn, r: Any, names: set[str] | None
                     ) -> tuple[int, bool]:
    """同步一类：从上次断点（游标）接着翻，**每翻完一页就落库 + 落游标**（中途断电 / 重启 / 暂停都从这一页接着来）；
    这一轮最多翻 max_pages 页（超了留到下一轮·不一次把对方限流额度用光）。翻完记下这一轮开始的时间（往回留 5 分钟）作下一轮 since。
    → (这一轮拿了几条, 还有没有没翻完的)。"""
    ad = ca.get(provider)
    try:      # 客户自己加的字段：每轮每类问一次元数据（问不到 = 这轮只同步标准字段·不影响别的）
        c.extra.setdefault("custom_fields", {})[kind] = await ad.custom_fields(c, kind)
    except ca.CrmError:
        c.extra.setdefault("custom_fields", {})[kind] = []
    raw = await r.get(_cur_key(eid, provider, kind))
    st = json.loads(raw) if raw else {}
    since, cursor = st.get("since"), st.get("cursor")
    started = st.get("started") or time.time()
    n = 0
    for _ in range(ad.max_pages):
        if await _stop_requested(r, eid, provider):
            raise StoppedError()
        recs, nxt = await ad.fetch(c, kind, since, cursor)
        rows = await _guard(eid, provider, recs, names)
        prepared = [{**(await store.prepare(x, eid)), "rx_hit": x["rx_hit"], "tainted": x["tainted"]} for x in rows]
        if prepared:
            await store.upsert_records(eid, provider, prepared)
            if kind == "company":
                await store.link_companies(eid, provider, prepared)
            await record_bizview(eid, provider, prepared)
            if any(x["tainted"] for x in rows):
                _log("crm_injection_neutralized", provider=provider, kind=kind)
        n += len(prepared)
        cursor = nxt
        state = ({"since": since, "cursor": cursor, "started": started} if cursor
                 else {"since": started - 300, "cursor": None, "started": None})
        await r.set(_cur_key(eid, provider, kind), json.dumps(state))
        if not nxt:
            return n, False
        await _sleep(_page_pause())
    return n, True


async def sync_provider(eid: int, provider: str) -> dict[str, Any]:
    """同步一家：五类依次（该家支持的）。→ {"got": {类: 条数}, "pending": 还有没翻完的}。"""
    from poc_pharma.channels import base
    from poc_pharma.shared import compute_guard
    ad = ca.get(provider)
    c = await conn_for(eid, provider)
    r = await base.redis()
    try:
        if provider in ("hubspot", "pipedrive"):
            sm = await ad.stages(c)
            if sm:
                await r.set(f"crm:stages:{int(eid)}:{provider}", json.dumps(sm, ensure_ascii=False))
                c.extra["stage_map"] = sm
    except ca.CrmError as e:
        if e.kind in ("auth", "gone"):
            raise
    names = await compute_guard.restricted_names()
    total: dict[str, int] = {}
    pending = False
    for kind in SYNC_ORDER:
        if kind not in ad.reads:
            continue
        got, more = await _sync_kind(eid, provider, kind, c, r, names)
        total[kind] = got
        pending = pending or more
    return {"got": total, "pending": pending}


# ── 提醒老板（Argus 只告诉老板；Argus 关着走秘书通知·与海外通道 / 发布连接同一口径）──────────────────
NOTE_TITLES = {"reconnect": "CRM 授权已失效", "failing": "CRM 同步一直失败", "api": "CRM 平台接口有变化"}
NOTE_TEXT = {
    "reconnect": "{name} 的授权已失效（可能被管理员撤销、改了密码或长期没用），Lucia 现在读不到也写不进去。"
                 "请在「系统状态 → CRM」里重新连接。",
    "failing": "{name} 已经连续 {n} 次同步失败（最近一次：{why}），数据截至 {asof}。可以在「系统状态 → CRM」里看同步记录、点「重新同步」。",
    "api": "{name} 回了「接口已弃用 / 停用」的提示（{detail}），说明对方在改接口。我们会跟着升级；"
           "在这之前同步可能缺数据，请留意「系统状态 → CRM」。",
}
KIND_CN = {"reconnect": "授权失效", "broker": "暂时连不上服务商中心", "unavailable": "服务商暂停了这家的连接",
           "rate": "对方限流（稍后自动接着同步）", "network": "网络不通", "server": "对方服务出错", "gone": "对方接口已停用",
           "bad": "对方拒绝了请求", "busy": "上一轮还没跑完", "stopped": "已暂停", "other": "未知原因",
           "not_connected": "还没连接"}
FAIL_NOTIFY_AFTER = 3


def _asof(ts: Any) -> str:
    try:
        return time.strftime("%m-%d %H:%M", time.localtime(float(ts))) if ts else "（还没有成功过）"
    except (TypeError, ValueError):
        return "（还没有成功过）"


async def notify_boss(eid: int, provider: str, kind: str, text: str, *, ttl: int = 86400) -> bool:
    """同一家同一类提醒 ttl 内只发一次。→ 这次发没发。"""
    try:
        from poc_pharma.channels import base
        r = await base.redis()
        if not await r.set(f"crm:notified:{int(eid)}:{provider}:{kind}", "1", nx=True, ex=ttl):
            return False
    except Exception:  # noqa: BLE001
        pass
    try:
        from poc_pharma.shared import argus
        sev = "high" if kind in ("reconnect", "api") else "medium"
        f = argus.Finding("auth.crm", f"auth.crm:{kind}:{provider}", sev, NOTE_TITLES[kind], text,
                          ttl=7 * 86400 if kind == "api" else 0)
        if await argus.signal(eid, f):
            return True
        from poc_pharma.shared.secretary_outbox import notify_secretary
        await notify_secretary(text, from_agent="secretary", eid=eid)
        return True
    except Exception:  # noqa: BLE001
        return False


async def _resolve_note(eid: int, provider: str, kind: str) -> None:
    try:
        from poc_pharma.channels import base
        from poc_pharma.shared import argus
        await (await base.redis()).delete(f"crm:notified:{int(eid)}:{provider}:{kind}")
        await argus.signal(eid, resolve_key=f"auth.crm:{kind}:{provider}")
    except Exception:  # noqa: BLE001
        pass


async def _tell_owner_held(eid: int) -> None:
    """同步完，负责人这一头要做的两件（业务全景没接上 / 出错 → 什么都不做）：
    1. 还没对上账号的 CRM 用户，按登录邮箱 / 姓名 / 部门自动对上并记下「CRM 用户编号 ↔ 账号编号」（
       bizview_owners.auto_bind），对上了几位告诉老板和经理一声（tell_auto·一天最多一条）——先对上再算下面的待确认；
    2. 「先不算」的 CRM 负责人说法里待老板 / 经理确认的客户变多了 → 留一条通知（判定、节流、发给谁都在
       bizview_owners.tell_held·一天最多一条）。"""
    if _bizview() is None:
        return
    try:
        from poc_pharma.shared import bizview_owners
        await bizview_owners.tell_auto(int(eid), await bizview_owners.auto_bind(int(eid)))
    except Exception:  # noqa: BLE001
        pass
    try:
        from poc_pharma.shared import bizview_owners
        await bizview_owners.tell_held(int(eid))
    except Exception:  # noqa: BLE001
        pass


def _lock_key(eid: int, provider: str) -> str:
    return f"crm:synclock:{int(eid)}:{provider}"


async def sync_once(eid: int, provider: str, *, run_by: str = "auto") -> dict[str, Any]:
    """同步一家（同一家同一时刻只跑一轮·跨进程锁）+ 同步日志 + 写回连接的公开字段（界面「数据截至 / 各类条数 / 出错原因」）
    + 该提醒的提醒。全程不抛。"""
    from poc_pharma.channels import base
    r = await base.redis()
    if not await r.set(_lock_key(eid, provider), "1", nx=True, ex=1800):
        return {"ok": False, "kind": "busy"}
    now = int(time.time())
    try:
        lid = await store.log_start(eid, provider, run_by)
    except Exception:  # noqa: BLE001 - 日志表写不进不耽误同步
        lid = 0
    notices: list[dict[str, str]] = []
    token = ca.API_NOTICES.set(notices)
    res: dict[str, Any]
    try:
        out = await sync_provider(eid, provider)
        res = {"ok": True, "kind": "", **out}
    except StoppedError:
        res = {"ok": False, "kind": "stopped", "got": {}, "pending": True}
    except ConnError as e:
        res = {"ok": False, "kind": e.kind, "got": {}, "pending": False}
    except ca.CrmError as e:
        res = {"ok": False, "kind": "reconnect" if e.kind == "auth" else e.kind, "got": {}, "pending": e.kind == "rate"}
    except Exception as exc:  # noqa: BLE001
        print(f"[crm] 同步出错(下一轮再试): {type(exc).__name__}")
        res = {"ok": False, "kind": "other", "got": {}, "pending": False}
    finally:
        ca.API_NOTICES.reset(token)
        try:
            await r.delete(_lock_key(eid, provider))
        except Exception:  # noqa: BLE001
            pass
    if lid:
        try:
            await store.log_finish(lid, ok=bool(res["ok"]), kind=str(res["kind"]), got=dict(res.get("got") or {}),
                                   pending=bool(res.get("pending")))
        except Exception:  # noqa: BLE001
            pass
    cur = (await store.load_all_public(eid)).get(provider) or {}
    name = cm.PROVIDERS[provider]["name"]
    upd: dict[str, Any] = {"last_sync": {"at": now, "ok": bool(res["ok"]), "kind": res["kind"],
                                         "got": res.get("got") or {}, "pending": bool(res.get("pending"))}}
    if res["ok"]:
        upd.update(status="ok", error="", fails=0)
        if not res.get("pending"):
            upd["data_as_of"] = now - 300            # 这一轮从头翻到尾：数据截至本轮开始（往回留的 5 分钟重叠算进去）
        try:
            upd["counts"] = await store.counts(eid, provider)
        except Exception:  # noqa: BLE001
            pass
        await _resolve_note(eid, provider, "failing")
        await _tell_owner_held(eid)
    elif res["kind"] not in ("busy", "stopped", "rate"):
        fails = int(cur.get("fails") or 0) + 1
        upd["fails"] = fails
        if res["kind"] == "reconnect":
            upd.update(status="error", error="reconnect")
            await notify_boss(eid, provider, "reconnect", NOTE_TEXT["reconnect"].format(name=name))
        elif fails >= FAIL_NOTIFY_AFTER:
            await notify_boss(eid, provider, "failing", NOTE_TEXT["failing"].format(
                name=name, n=fails, why=KIND_CN.get(res["kind"], res["kind"]), asof=_asof(cur.get("data_as_of"))))
    if notices or res["kind"] == "gone":
        detail = notices[0]["detail"] if notices else "接口已停用"
        upd["api_notice"] = {"at": now, "kind": notices[0]["kind"] if notices else "gone", "detail": detail[:200]}
        await notify_boss(eid, provider, "api", NOTE_TEXT["api"].format(name=name, detail=detail[:120]), ttl=7 * 86400)
        _log("crm_api_notice", provider=provider, kind=upd["api_notice"]["kind"])
    await store.update_public(eid, provider, **upd)
    return res


async def start_sync(eid: int, provider: str) -> bool:
    """「重新同步」按钮：清掉暂停标记，后台起一轮（不等它跑完·界面轮询看结果）。同一家正在跑 → False。"""
    from poc_pharma.channels import base
    r = await base.redis()
    if await r.get(_lock_key(eid, provider)):
        return False
    await r.delete(f"crm:stop:{int(eid)}:{provider}")
    task = asyncio.create_task(sync_once(eid, provider, run_by="manual"))
    _BG.add(task)
    task.add_done_callback(_BG.discard)
    return True


async def stop_sync(eid: int, provider: str) -> None:
    """「暂停同步」：正在跑的那一轮处理完当前这一页就停（游标已落·下次从这一页接着翻）；后台定时轮也先不跑，直到点「重新同步」。"""
    from poc_pharma.channels import base
    await (await base.redis()).set(f"crm:stop:{int(eid)}:{provider}", "1", ex=30 * 86400)


_BG: set[asyncio.Task[Any]] = set()


def due(rec: dict[str, Any], now: float) -> bool:
    """这一家这一分钟该不该跑：授权失效 / 暂停的不跑；首次全量或上一轮没翻完 → 1 分钟后接着翻；
    被限流 → 5 分钟后；平常每 CRM_SYNC_MIN 分钟一轮。"""
    if rec.get("status") == "error":
        return False
    ls = rec.get("last_sync") or {}
    last = float(ls.get("at") or 0)
    if not last:
        return True
    if ls.get("kind") == "stopped":
        return False
    if ls.get("kind") == "rate":
        return now - last >= 300
    if ls.get("pending"):
        return now - last >= 60
    return now - last >= sync_every()


async def background_loop() -> None:
    """main 生命周期里常驻。没连任何 CRM 时只是每分钟看一眼本机缓存库，不碰网络；每天清一次 90 天前的同步日志。"""
    last_prune = 0.0
    while True:
        try:
            from poc_pharma.shared import tenant
            if enabled() and not tenant.is_multi_tenant_sync():
                eid = await tenant.own_eid()
                if eid:
                    conns = await store.load_all_public(int(eid))
                    now = time.time()
                    for p, rec in conns.items():
                        if p in cm.PROVIDERS and due(rec, now):
                            await sync_once(int(eid), p)
                    if conns and now - last_prune > 86400:
                        last_prune = now
                        await store.prune_logs()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            print(f"[crm] 同步循环跳过: {type(exc).__name__}")
        await asyncio.sleep(60.0)


async def forget_bizview(eid: int, provider: str, *, by: str = "") -> int:
    """断开某家 CRM：业务全景里来自它的断言连带删（接口补充 bizview.forget·source_ref 前缀「<家>:」）。全程不抛。"""
    bv = _bizview()
    fn = getattr(bv, "forget", None) if bv is not None else None
    if not callable(fn):
        return 0
    try:
        return int(await fn(int(eid), source_ref_prefix=f"{provider}:", by=by) or 0)
    except Exception:  # noqa: BLE001
        return 0


async def clear_state(eid: int, provider: str) -> None:
    """断开后清本机游标 / 阶段表 / 暂停 / 提醒去重标记（重新连接 = 从头全量同步）。"""
    try:
        from poc_pharma.channels import base
        r = await base.redis()
        keys = [_cur_key(eid, provider, k) for k in cm.KINDS] + [
            f"crm:stages:{int(eid)}:{provider}", f"crm:stop:{int(eid)}:{provider}"] + [
            f"crm:notified:{int(eid)}:{provider}:{k}" for k in NOTE_TITLES]
        await r.delete(*keys)
    except Exception:  # noqa: BLE001
        pass


__all__ = ["ConnError", "FLAG", "KIND_CN", "NOTE_TITLES", "StoppedError", "background_loop", "clear_state", "conn_for", "due",
           "enabled", "forget_bizview", "notify_boss", "probe", "record_bizview", "start_sync", "stop_sync",
           "sync_every", "sync_once", "sync_provider"]
