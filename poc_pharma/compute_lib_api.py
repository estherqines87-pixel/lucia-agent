"""计算沙箱·界面接口。

- 预置模板清单（所有登录的人都能看·毛利模板对员工标「只有老板和经理能用」）
- 指标口径库（老板 / 经理定 / 改 / 停用·员工只看不敏感的）后续各项在这里继续加：算法库（18）/ 我的计算记录（25）/ 定时
重算（19）/ 数据快照（67）。所有接口都过角色判定（current_user / _biz_viewer），按会话里的企业号隔离；运行时判定只用自
己的角色表，不调任何通讯录接口。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from poc_pharma.dashboard_api import (
    _biz_viewer,
    _boss_only_stepup,
    _rate_limit,
    _user_stepup,
    current_user,
)

router = APIRouter()


def _lang(v: str | None) -> str:
    return v if v in ("zh", "en", "ms") else "zh"


# ── 预置模板──────────────────────────────────────────────────────
@router.get("/api/dashboard/compute/templates")
async def compute_templates(lang: str = "zh", user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    from poc_pharma.shared import compute_templates
    return {"items": compute_templates.catalog(_lang(lang), str(user.get("role") or ""))}


# ── 指标口径库──────────────────────────────────────────────────────
class MetricBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    key: str = ""
    name: str = ""
    definition: str = ""
    formula: str = ""
    aliases: list[str] | None = None


@router.get("/api/dashboard/compute/metrics")
async def compute_metrics_list(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    from poc_pharma.shared import compute_metrics
    role = str(user.get("role") or "")
    try:
        items = await compute_metrics.list_for(user.get("enterprise_id"), role)
    except Exception as exc:  # noqa: BLE001 - 读不到就如实说（前端按三态显示·绝不显示成「没有口径」）
        print(f"[compute_metrics] 读取失败: {type(exc).__name__}")
        raise HTTPException(status_code=503, detail="指标口径暂时读不到，请稍后再试") from None
    can = compute_metrics.can_edit(role)
    return {"items": items, "can_edit": can, "suggested": list(compute_metrics.SUGGESTED) if can else [],
            "max": compute_metrics.MAX_METRICS}


@router.post("/api/dashboard/compute/metrics")
async def compute_metrics_set(body: MetricBody, user: dict[str, Any] = Depends(_biz_viewer)) -> dict[str, Any]:
    from poc_pharma.shared import compute_metrics
    try:
        item = await compute_metrics.upsert(user.get("enterprise_id"), user.get("user_id"), str(user.get("role") or ""),
                                            name=body.name, definition=body.definition, formula=body.formula,
                                            aliases=body.aliases, key=body.key)
    except compute_metrics.MetricError as exc:
        raise HTTPException(status_code=403 if exc.code == "forbidden" else 400, detail=exc.message) from None
    return {"ok": True, "item": item}


@router.post("/api/dashboard/compute/metrics/{key}/archive")
async def compute_metrics_archive(key: str, user: dict[str, Any] = Depends(_biz_viewer)) -> dict[str, Any]:
    from poc_pharma.shared import compute_metrics
    try:
        ok = await compute_metrics.archive(user.get("enterprise_id"), user.get("user_id"), str(user.get("role") or ""), key)
    except compute_metrics.MetricError as exc:
        raise HTTPException(status_code=403, detail=exc.message) from None
    if not ok:
        raise HTTPException(status_code=404, detail="这个口径不在了")
    return {"ok": True}


# ── 算法库──────────────────────────────────────────────────────────
class AlgoSaveBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    run_id: str = ""
    name: str = ""
    share: bool = False


class AlgoShareBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    share: bool = False


def _algo_http(exc: Any) -> HTTPException:
    code = getattr(exc, "code", "")
    status = 403 if code in ("not_yours", "sensitive", "share_forbidden", "no_capability") else (
        404 if code in ("run_not_found", "not_found") else 400)
    return HTTPException(status_code=status, detail=getattr(exc, "message", "操作没成功，请稍后再试"))


@router.get("/api/dashboard/compute/algos")
async def compute_algos_list(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    from poc_pharma.shared import compute_algos
    try:
        items = await compute_algos.list_visible(user)
    except Exception as exc:  # noqa: BLE001
        print(f"[compute_algos] 读取失败: {type(exc).__name__}")
        raise HTTPException(status_code=503, detail="算法库暂时读不到，请稍后再试") from None
    return {"items": items, "can_share": str(user.get("role") or "") in compute_algos.SHARE_ROLES}


@router.post("/api/dashboard/compute/algos")
async def compute_algos_save(body: AlgoSaveBody, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    from poc_pharma import compute_api
    from poc_pharma.shared import compute_algos
    if user.get("user_id") is None or not await compute_api.capability_allowed(user):
        raise HTTPException(status_code=403, detail="你的账号没有「写程序算数」这项能力，存不了算法。")
    try:
        item = await compute_algos.save_from_run(user, body.run_id, body.name, share=body.share)
    except compute_algos.AlgoError as exc:
        raise _algo_http(exc) from None
    return {"ok": True, "item": item}


@router.post("/api/dashboard/compute/algos/{algo_id}/code")
async def compute_algos_code(algo_id: str, user: dict[str, Any] = Depends(_user_stepup)) -> dict[str, Any]:
    """看算法的程序原文：只给存的人和老板、要再验身（428 → 前端 withReauth 弹框后重放）。每次查看都留痕。"""
    from poc_pharma.shared import compute_algos
    got = await compute_algos.code_of(user, algo_id)
    if got is None:
        raise HTTPException(status_code=404, detail="这个算法不在了，或者不是你存的")
    if not got.get("code"):
        raise HTTPException(status_code=410, detail="这个算法的程序解不开了（服务器换过加密钥匙）")
    return await _code_view(got, user)          # 同 ：非老板看原文同口径清洗


@router.post("/api/dashboard/compute/algos/{algo_id}/share")
async def compute_algos_share(algo_id: str, body: AlgoShareBody, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    from poc_pharma.shared import compute_algos
    try:
        ok = await compute_algos.set_scope(user, algo_id, body.share)
    except compute_algos.AlgoError as exc:
        raise _algo_http(exc) from None
    if not ok:
        raise HTTPException(status_code=404, detail="这个算法不在了，或者不是你存的")
    return {"ok": True}


@router.post("/api/dashboard/compute/algos/{algo_id}/archive")
async def compute_algos_archive(algo_id: str, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    from poc_pharma.shared import compute_algos
    if not await compute_algos.archive(user, algo_id):
        raise HTTPException(status_code=404, detail="这个算法不在了，或者不是你存的")
    return {"ok": True}


# ── 定时重算────────────────────────────────────────────────────────
class ScheduleBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    name: str = ""
    program: str = ""                    # algo:编号 / tpl:编号
    inputs: list[str] = []               # live:… / snapshot:latest:…
    params: dict[str, Any] = {}
    cadence: str = "weekly"
    hour: int = 7
    weekday: int | None = None
    monthday: int | None = None
    lang: str = "zh"


_SCHED_TASKS: set[Any] = set()          # 「现在跑一次」后台任务持引用防 GC


def _sched_http(exc: Any) -> HTTPException:
    code = getattr(exc, "code", "")
    status = 403 if code in ("forbidden", "sensitive", "not_owner", "disabled") else (404 if code == "program_not_found" else 400)
    return HTTPException(status_code=status, detail=getattr(exc, "message", "操作没成功，请稍后再试"))


@router.get("/api/dashboard/compute/schedules")
async def compute_schedules_list(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    from poc_pharma.shared import compute_datasets, compute_schedules
    role = str(user.get("role") or "")
    if role not in compute_schedules.CREATE_ROLES:
        return {"items": [], "can_create": False, "enabled": compute_schedules.enabled(user.get("enterprise_id")),
                "datasets": [], "is_boss": False}
    try:
        items = await compute_schedules.list_for(user)
    except Exception as exc:  # noqa: BLE001
        print(f"[compute_schedules] 读取失败: {type(exc).__name__}")
        raise HTTPException(status_code=503, detail="定时重算暂时读不到，请稍后再试") from None
    return {"items": items, "can_create": True, "enabled": compute_schedules.enabled(user.get("enterprise_id")),
            "datasets": [{"key": k, "name": v} for k, v in compute_datasets.DATASETS.items()], "is_boss": role == "boss"}


@router.post("/api/dashboard/compute/schedules")
async def compute_schedules_create(body: ScheduleBody, user: dict[str, Any] = Depends(_user_stepup)) -> dict[str, Any]:
    """创建定时重算＝确认并锁定程序（要再验身）。按发起人身份：还要有「写程序算数」能力。"""
    from poc_pharma import compute_api
    from poc_pharma.shared import compute_schedules
    if user.get("user_id") is None or not await compute_api.capability_allowed(user):
        raise HTTPException(status_code=403, detail="你的账号没有「写程序算数」这项能力，设不了定时重算。")
    if not compute_api.flag_on(int(user.get("enterprise_id") or 0)):
        raise HTTPException(status_code=403, detail="「写程序算数」总开关关着，设不了定时重算。")
    try:
        item = await compute_schedules.create(user, name=body.name, program=body.program, inputs=body.inputs,
                                              cadence=body.cadence, hour=body.hour, weekday=body.weekday,
                                              monthday=body.monthday, params=body.params, lang=body.lang)
    except compute_schedules.ScheduleError as exc:
        raise _sched_http(exc) from None
    return {"ok": True, "item": item}


@router.post("/api/dashboard/compute/schedules/{sid}/resume")
async def compute_schedules_resume(sid: str, user: dict[str, Any] = Depends(_user_stepup)) -> dict[str, Any]:
    """恢复＝按本人身份重新确认（要再验身·程序指纹要还对得上）。"""
    from poc_pharma.shared import compute_schedules
    try:
        ok = await compute_schedules.set_status(user, sid, "resume")
    except compute_schedules.ScheduleError as exc:
        raise _sched_http(exc) from None
    if not ok:
        raise HTTPException(status_code=404, detail="这个定时重算不在了，或者不是你设的")
    return {"ok": True}


@router.post("/api/dashboard/compute/schedules/{sid}/{action}")
async def compute_schedules_action(sid: str, action: str, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    import asyncio

    from poc_pharma.shared import compute_schedules
    if action == "run-now":
        try:
            r = await compute_schedules._get_managed(user, sid)
            if r is None or int(r.get("owner_uid") or 0) != int(user.get("user_id") or -1):
                raise compute_schedules.ScheduleError("not_owner", "只有设这个定时重算的人能让它现在跑。")
            if r.get("status") != "active":
                raise compute_schedules.ScheduleError("paused", "这个定时重算暂停着，先恢复再跑。")
        except compute_schedules.ScheduleError as exc:
            raise _sched_http(exc) from None
        task = asyncio.create_task(compute_schedules.run_one(r))
        _SCHED_TASKS.add(task)
        task.add_done_callback(_SCHED_TASKS.discard)
        return {"ok": True, "started": True}
    if action not in ("pause", "delete"):
        raise HTTPException(status_code=404, detail="不认识的操作")
    try:
        ok = await compute_schedules.set_status(user, sid, action)
    except compute_schedules.ScheduleError as exc:
        raise _sched_http(exc) from None
    if not ok:
        raise HTTPException(status_code=404, detail="这个定时重算不在了，或者不是你设的")
    return {"ok": True}


# ── 数据快照────────────────────────────────────────────────────────
@router.get("/api/dashboard/compute/snapshots")
async def compute_snapshots_list(user: dict[str, Any] = Depends(_biz_viewer)) -> dict[str, Any]:
    """快照清单（经营数据·老板 / 经理）。只给元数据（日期 / 数据集 / 行数 / 指纹 / 到期），不给内容。"""
    from poc_pharma.shared import data_snapshots
    try:
        items = await data_snapshots.list_for(user.get("enterprise_id"))
    except Exception as exc:  # noqa: BLE001
        print(f"[data_snapshots] 读取失败: {type(exc).__name__}")
        raise HTTPException(status_code=503, detail="数据快照暂时读不到，请稍后再试") from None
    try:   # D3-3：删除记录（按批·只有时间 / 原因 / 份数 / 日期范围·不含内容与客户名称）；读不到不影响清单
        erasures = await data_snapshots.erasure_log(user.get("enterprise_id"))
    except Exception:  # noqa: BLE001
        erasures = []
    return {"items": items, "enabled": data_snapshots.enabled(user.get("enterprise_id")), "key_on": data_snapshots.key_on(),
            "keep_days": {"daily": data_snapshots.keep_days("daily"), "monthly": data_snapshots.keep_days("monthly")},
            "datasets": data_snapshots.datasets(), "is_boss": str(user.get("role") or "") == "boss", "erasures": erasures}


@router.post("/api/dashboard/compute/snapshots/verify")
async def compute_snapshots_verify(user: dict[str, Any] = Depends(_biz_viewer)) -> dict[str, Any]:
    """逐份解开重算指纹、核对前后相连（看有没有被改过 / 删过）。"""
    from poc_pharma.shared import data_snapshots
    try:
        return await data_snapshots.verify(user.get("enterprise_id"))
    except Exception as exc:  # noqa: BLE001
        print(f"[data_snapshots] 校验失败: {type(exc).__name__}")
        raise HTTPException(status_code=503, detail="数据快照暂时读不到，请稍后再试") from None


@router.post("/api/dashboard/compute/snapshots/{snap_id}/csv")
async def compute_snapshots_csv(snap_id: int, user: dict[str, Any] = Depends(_user_stepup)) -> Any:
    """下载一份快照（CSV）：经营数据导出——只老板 / 经理、要再验身、每次都留痕。受管制品类价格在快照里本来就是空的，导出前还按
    此刻的受管制名单再置空一遍（后来才列入的品类 / 产品·data_snapshots._reguard）。"""
    from fastapi.responses import Response

    from poc_pharma.shared import data_snapshots
    if str(user.get("role") or "") not in ("boss", "manager"):
        raise HTTPException(status_code=403, detail="无权访问此功能")
    try:
        got = await data_snapshots.get_payload(user.get("enterprise_id"), snap_id)
    except data_snapshots.SnapshotError as exc:
        raise HTTPException(status_code=410, detail=exc.message) from None
    if got is None:
        raise HTTPException(status_code=404, detail="这份快照不在了（可能已到期删除）")
    content, v = got
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision("data_snapshot_exported", eid=user.get("enterprise_id"), uid=user.get("user_id"), snap_id=snap_id,
                     dataset=v["dataset"], rows=v["rows"])
    except Exception:  # noqa: BLE001
        pass
    name = f"snapshot_{v['dataset']}_{v['date']}.csv"
    return Response(content=data_snapshots.to_csv(content), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


# ── 删快照：只老板、要再验身；先看会删几份（confirm=false）、确认后才删（confirm=true + expect）──
class ComputeSnapshotDeleteBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    date_from: str = Field(default="", max_length=10)
    date_to: str = Field(default="", max_length=10)
    datasets: list[str] | None = Field(default=None, max_length=8)
    confirm: bool = False
    expect: int | None = None


class ComputeSnapshotCustomerBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    name: str = Field(default="", max_length=200)
    confirm: bool = False
    expect: int | None = None


def _snap_http(exc: Any) -> HTTPException:
    code = str(getattr(exc, "code", ""))
    return HTTPException(status_code=409 if code == "changed" else 400, detail=str(getattr(exc, "message", exc)))


@router.post("/api/dashboard/compute/snapshots/delete")
async def compute_snapshots_delete(body: ComputeSnapshotDeleteBody,
                                   user: dict[str, Any] = Depends(_boss_only_stepup)) -> dict[str, Any]:
    """老板删某一天 / 某一段的快照。每删一份先留一行删除记录（谁 / 何时 / 哪一份），「检查有没有被改过」认得出这是有记录的删除。"""
    from poc_pharma.shared import data_snapshots
    eid = user.get("enterprise_id")
    start, end = body.date_from.strip(), (body.date_to.strip() or body.date_from.strip())
    try:
        if not body.confirm:
            return {"ok": True, "preview": await data_snapshots.preview_range(eid, start, end, body.datasets)}
        await _rate_limit(f"snap:del:{eid}", 10, "操作得太快了，请稍后再试。")
        return {"ok": True, **await data_snapshots.delete_range(eid, user, start, end, body.datasets, expect=body.expect)}
    except data_snapshots.SnapshotError as exc:
        raise _snap_http(exc) from None
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        print(f"[data_snapshots] 删除失败: {type(exc).__name__}")
        raise HTTPException(status_code=503, detail="数据快照暂时删不了，请稍后再试") from None


@router.post("/api/dashboard/compute/snapshots/erase-customer")
async def compute_snapshots_erase_customer(body: ComputeSnapshotCustomerBody,
                                           user: dict[str, Any] = Depends(_boss_only_stepup)) -> dict[str, Any]:
    """客户提出删除个人信息：按客户名称（要和系统里的名称完全一样）把含这位客户的快照整份删掉。
    名称不落任何记录（留痕只有带钥匙的指纹与份数）。新存的快照里还会不会有他，取决于系统里这位客户的资料删没删。"""
    from poc_pharma.shared import data_snapshots
    eid = user.get("enterprise_id")
    await _rate_limit(f"snap:erase:{eid}", 6, "操作得太快了，请稍后再试。")
    try:
        if not body.confirm:
            return {"ok": True, "preview": await data_snapshots.preview_customer(eid, body.name)}
        return {"ok": True, **await data_snapshots.erase_customer(eid, user, body.name, expect=body.expect)}
    except data_snapshots.SnapshotError as exc:
        raise _snap_http(exc) from None
    except Exception as exc:  # noqa: BLE001
        print(f"[data_snapshots] 按客户删除失败: {type(exc).__name__}")
        raise HTTPException(status_code=503, detail="数据快照暂时删不了，请稍后再试") from None


# ── 我的计算记录────────────────────────────────────────────────────
@router.get("/api/dashboard/compute/runs/mine")
async def compute_runs_mine(limit: int = 50, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """每个人看自己的计算记录（老板在「安全值守 › 计算记录」看全企业的）。不含程序原文。"""
    from poc_pharma.shared import compute_runs, field_crypto
    if user.get("user_id") is None:
        raise HTTPException(status_code=403, detail="请使用个人账号登录后再查看")
    try:
        items = await compute_runs.list_mine(user.get("enterprise_id"), int(user["user_id"]), max(1, min(200, limit)))
    except Exception as exc:  # noqa: BLE001
        print(f"[compute_runs] 读取失败: {type(exc).__name__}")
        raise HTTPException(status_code=503, detail="计算记录暂时读不到，请稍后再试") from None
    if str(user.get("role") or "") != "boss" and items:
        # （xa）：用途是同事写的一句话，可能抄进了受管制品类的价格——非老板看列表时与「看原文」同口径清洗
        from poc_pharma.shared import compute_guard as g
        names = await g.restricted_names()
        eid = user.get("enterprise_id")
        for it in items:
            if isinstance(it.get("purpose"), str) and it["purpose"]:
                it["purpose"] = await _clean_purpose(it["purpose"], names, eid, rx=bool(it.get("rx")))
    return {"items": items, "retention_days": compute_runs.retention_days(), "encryption": field_crypto.encryption_on()}


@router.post("/api/dashboard/compute/runs/mine/{run_id}/code")
async def compute_runs_mine_code(run_id: str, user: dict[str, Any] = Depends(_user_stepup)) -> dict[str, Any]:
    """看自己那次计算的程序原文：要再验身；不是本人的一律「不在了」（不说是别人的）。每次查看都留痕。"""
    import re

    from poc_pharma.shared import compute_runs
    if not re.fullmatch(r"c_[0-9a-f]{20}", run_id or "") or user.get("user_id") is None:
        raise HTTPException(status_code=404, detail="这条计算记录不在了")
    got = await compute_runs.code_of_mine(user.get("enterprise_id"), int(user["user_id"]), run_id)
    if got is None:
        raise HTTPException(status_code=404, detail="这条计算记录不在了（满 30 天会自动删除）")
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision("compute_code_viewed", run_id=run_id, uid=user.get("user_id"), own=True)
    except Exception:  # noqa: BLE001
        pass
    if not got.get("code"):
        raise HTTPException(status_code=410, detail="这台服务器没开加密钥匙，程序原文没有保存，只留了指纹")
    return await _code_view(got, user)


async def _code_view(got: dict[str, Any], user: dict[str, Any]) -> dict[str, Any]:
    """程序原文里可能抄进了受管制品类的价格（同事把查到 / 上传文件里的数写进程序）——非老板看原文时，和程序输出同口径清洗：受
    管制名 + 价格同现抹价、含受管制名的行数字隐藏；名单读不到 → 价格写法全抹。老板看原样。"""
    if str(user.get("role") or "") == "boss":
        return got
    from poc_pharma.shared import compute_guard as g
    names = await g.restricted_names()
    eid = user.get("enterprise_id")
    out = dict(got)
    if isinstance(got.get("code"), str) and got["code"]:
        out["code"], _neu = await g.scrub_text(got["code"], names, eid=eid)
        # 品名与价格写在不同行时逐行抹不住——程序 + 用途整份判，命中（或名单读不到）就按统一口径把价格写法与裸数字都抹（规格 /
        # 编号保留）；没命中的普通程序照常显示
        if g.rx_hit(f"{got['code']}\n{got.get('purpose') or ''}", names):
            out["code"] = g.mask_price(out["code"], names)
    if isinstance(got.get("purpose"), str) and got["purpose"]:
        out["purpose"] = await _clean_purpose(got["purpose"], names, eid,
                                              rx=g.rx_hit(str(got.get("code") or ""), names))
    if any(out.get(k) != got.get(k) for k in ("code", "purpose")):
        out["rx_hidden"] = True
    return out


async def _clean_purpose(purpose: str, names: set[str] | None, eid: Any, *, rx: bool = False) -> str:
    """一次计算的「用途」给非老板看（列表与看原文同一个函数·xa）：先与程序原文同口径 scrub_text（rx_scrub + 宽名单品名价格同
    现抹价 + 注入中和），再按统一口径整份判：用途里有受管制名 / 名单读不到 / 这次计算涉及受管制品（列表看 rx 标记、看
    原文看程序里有没有受管制名）→ 价格写法与裸数字都抹（规格 / 编号保留）。"""
    from poc_pharma.shared import compute_guard as g
    s, _neu = await g.scrub_text(purpose, names, eid=eid)
    if rx or g.rx_hit(purpose, names):
        s = g.mask_price(s, names)
    return s
