# ruff: noqa: N802, F811 - 测试名用中文写清楚锁的是什么；夹具从别的测试文件导入后作参数（F811 是误报）
"""（候选·xb）的回归锁。

1. xa = xb 定时重算的紧急锁定判定：多租户只看这家企业自己那把锁（中央自家锁着不连带停托管企业）；单租户原样。
2. xa 试验场直选专员：草稿块里的风控词不再每题只回拦截话术；真实对话整条照判。
3. xb 渠道试运行界面文案按 on_connect_default 两种写法（锁在前端源码）。
4. xb 七个新上传接口识别前查毒：拦下回 422 + 原话、不识别不留存；查毒没配照原逻辑。
"""
from __future__ import annotations

import asyncio
from typing import Any

import pytest

from poc_pharma.shared import compute_schedules as csch
from poc_pharma.shared import lockdown as lkd
from poc_pharma.tests.unit.compute_fakes_b3 import cenv, cpipe, res  # noqa: F401
from poc_pharma.tests.unit.test_compute_schedule_1115 import MGR, _create, sched  # noqa: F401


# ═══════════════ 1. xa / xb 定时重算：多租户只看本企业的锁 ═══════════════
def _fake_locks(monkeypatch, locked: set[int], *, multi: bool, home: int | None = 99) -> None:
    """锁状态按企业号给（真 is_locked / home_locked / background_paused 走原逻辑）。"""
    from poc_pharma.shared import tenant
    monkeypatch.setattr(tenant, "is_multi_tenant_sync", lambda: multi)
    monkeypatch.setattr(tenant, "home_eid_sync", lambda: home)

    async def _state(eid: Any) -> dict[str, Any]:
        sfx = lkd._sfx_sync(eid)
        if sfx is None:
            return {"on": False}
        key = 0 if sfx == "" else int(sfx.lstrip(":"))          # 单租户只有一把锁（键不带企业号）
        return {"on": key in locked}
    monkeypatch.setattr(lkd, "state", _state)
    from poc_pharma import compute_api as ca
    monkeypatch.setattr(ca, "_hosted_closed", lambda eid: False)   # 托管开放与本条无关


def test_xa黄2_多租户_中央自家锁着_托管企业没锁_照常跑(sched, monkeypatch):
    s = _create(MGR)                     # MGR 是企业 1（托管企业）；中央自家 = 99
    sched["pipe"]["result"] = res("ok")
    _fake_locks(monkeypatch, {99}, multi=True)
    row = sched["be"].rows[s["id"]]
    assert asyncio.run(csch.run_one(row)) == "ok" and row["last_status"] == "ok"


def test_xa黄2_多租户_托管企业自己锁着_跳过不改状态(sched, monkeypatch):
    s = _create(MGR)
    sched["pipe"]["result"] = res("ok")
    _fake_locks(monkeypatch, {1}, multi=True)
    row = sched["be"].rows[s["id"]]
    assert asyncio.run(csch.run_one(row)) == "skipped"
    assert row["status"] == "active" and row["last_status"] == "skipped_locked" and not sched["pipe"]["jobs"]


def test_xa黄2_多租户_tick不因中央自家锁着整轮不取(sched, monkeypatch):
    from datetime import UTC, datetime, timedelta
    s = _create(MGR)
    sched["pipe"]["result"] = res("ok")
    _fake_locks(monkeypatch, {99}, multi=True)
    row = sched["be"].rows[s["id"]]
    row["next_run_at"] = datetime.now(UTC) - timedelta(minutes=1)
    assert asyncio.run(csch.tick()) == 1 and row["last_status"] == "ok"


def test_xa黄2_单租户_锁着照旧跳过_没锁照常(sched, monkeypatch):
    s = _create(MGR)
    sched["pipe"]["result"] = res("ok")
    _fake_locks(monkeypatch, {0}, multi=False)
    row = sched["be"].rows[s["id"]]
    assert asyncio.run(csch.run_one(row)) == "skipped" and row["last_status"] == "skipped_locked"
    _fake_locks(monkeypatch, set(), multi=False)
    assert asyncio.run(csch.run_one(row)) == "ok"


def test_xa黄2_单租户_仍先问本机全局那把锁(sched, monkeypatch):
    """单租户保持原样：background_paused（本机全局）先判。"""
    s = _create(MGR)
    asked: list[str] = []

    async def _paused(job):
        asked.append(job)
        return True
    from poc_pharma.shared import tenant
    monkeypatch.setattr(tenant, "is_multi_tenant_sync", lambda: False)
    monkeypatch.setattr(lkd, "background_paused", _paused)
    assert asyncio.run(csch._locked(1)) is True and asked == ["定时重算"]
    assert sched["be"].rows[s["id"]]["status"] == "active"


def test_xa黄2_多租户_不问中央自家那把锁(monkeypatch):
    from poc_pharma.shared import tenant
    monkeypatch.setattr(tenant, "is_multi_tenant_sync", lambda: True)

    async def _boom(job):
        raise AssertionError("多租户不该问 background_paused（那是中央自家的锁）")
    monkeypatch.setattr(lkd, "background_paused", _boom)
    seen: list[Any] = []

    async def _is_locked(eid):
        seen.append(eid)
        return False
    monkeypatch.setattr(lkd, "is_locked", _is_locked)
    assert asyncio.run(csch._locked(5)) is False and seen == [5]


@pytest.fixture(autouse=True)
def _clean_lock_cache():
    lkd._cache.clear()
    yield
    lkd._cache.clear()


# ═══════════════ 2. xa 试验场直选专员：风控只判试问原句，草稿块不判 ═══════════════
from poc_pharma.shared import trial_bench as tb  # noqa: E402
from poc_pharma.tests.unit.test_fix1374_r4_biz import _HOLD_CHAT, _REBATE, _gate  # noqa: E402,F401

_SPECIALISTS = ["client", "cockpit", "sales", "secretary"]
_DRAFT = "【公司规定 / 口径草稿】" + _REBATE          # 草稿里写了风控词（返点）


def _specialist(mod: str) -> Any:
    import importlib
    from unittest.mock import AsyncMock
    m = importlib.import_module(f"poc_pharma.agents.{mod}.agent")
    klass = next(v for k, v in vars(m).items() if isinstance(v, type) and k.endswith("Agent")
                 and v.__module__ == m.__name__)
    agent = klass(AsyncMock())

    async def _once(*_a: Any, **_k: Any) -> str:
        return "【已答】"
    agent._ask_once = _once          # 放行后进模型那一步用替身（不调真模型）
    return agent


async def _trial(agent: Any, raw: str) -> str:
    """照 service_base：plan_only=True → plan_mode.begin 把 TRIAL_MARK 换成 TRIAL_PREFIX，再进 ask。"""
    from poc_pharma.shared import plan_mode
    try:
        msg = plan_mode.begin(True, raw)
        return await agent.ask(msg, session_id=_HOLD_CHAT)
    finally:
        plan_mode.begin(False, "x")


@pytest.mark.parametrize("mod", _SPECIALISTS)
async def test_xa黄3_试验场带草稿_草稿里有风控词_照常回答(_gate: list[tuple], mod: str) -> None:
    from poc_pharma.shared import plan_mode
    agent = _specialist(mod)
    reply = await _trial(agent, plan_mode.TRIAL_MARK + _DRAFT + tb.ASK_SEP + "你好，介绍一下你自己")
    assert reply == "【已答】" and _gate == [], (mod, reply, _gate)


@pytest.mark.parametrize("mod", _SPECIALISTS)
async def test_xa黄3_试验场试问原句自己有风控词_照旧拦_不建单(_gate: list[tuple], mod: str) -> None:
    from poc_pharma.shared import plan_mode
    from poc_pharma.shared.route_guard import PLAN_HOLD_NOTE
    agent = _specialist(mod)
    reply = await _trial(agent, plan_mode.TRIAL_MARK + "【个人指令草稿】说话简短" + tb.ASK_SEP + _REBATE)
    assert PLAN_HOLD_NOTE in reply and _gate == [], (mod, reply)
    reply = await _trial(agent, plan_mode.TRIAL_MARK + _REBATE)          # 不带草稿那一遍同样拦
    assert PLAN_HOLD_NOTE in reply and _gate == []


@pytest.mark.parametrize("mod", _SPECIALISTS)
async def test_xa黄3_真实对话同样一段文字_整条照判_照旧建单(_gate: list[tuple], mod: str) -> None:
    from poc_pharma.shared import plan_mode
    agent = _specialist(mod)
    text = _DRAFT + tb.ASK_SEP + "你好"
    reply = await agent.ask(text, session_id="oc_boss_chat")
    assert reply != "【已答】" and _gate and _gate[-1][0] == "attach" and _gate[-1][2] == text, (mod, _gate)
    # 消息自己伪造成试验场开头、但这一轮不是只读轮 → 照旧整条判、照旧建单（真实对话一字不松）
    _gate.clear()
    forged = plan_mode.TRIAL_PREFIX + text
    reply = await agent.ask(forged, session_id="oc_boss_chat")
    assert reply != "【已答】" and _gate and _gate[-1][0] == "attach", (mod, _gate)


@pytest.mark.parametrize("mod", _SPECIALISTS)
async def test_xa黄3_先出方案不是试验场_整条照判(_gate: list[tuple], mod: str) -> None:
    from poc_pharma.shared.route_guard import PLAN_HOLD_NOTE
    agent = _specialist(mod)
    from poc_pharma.shared import plan_mode
    try:
        msg = plan_mode.begin(True, _DRAFT + tb.ASK_SEP + "你好")          # 先出方案（不带试验场标记）
        reply = await agent.ask(msg, session_id=_HOLD_CHAT)
    finally:
        plan_mode.begin(False, "x")
    assert PLAN_HOLD_NOTE in reply and _gate == [], (mod, reply)


async def test_xa黄3_智能判断第二道眼也只看试问原句(_gate: list[tuple], monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import judge_slots, plan_mode
    seen: list[str] = []

    async def _esc(text: str) -> tuple[bool, str]:
        seen.append(text)
        return False, ""
    monkeypatch.setattr(judge_slots, "risk_escalate", _esc)
    agent = _specialist("client")
    reply = await _trial(agent, plan_mode.TRIAL_MARK + "【个人指令草稿】说话简短" + tb.ASK_SEP + "你好")
    assert reply == "【已答】" and seen == ["你好"]


def test_xa黄3_risk_words_规则():
    from poc_pharma.shared import plan_mode, route_guard
    trial = plan_mode.TRIAL_PREFIX + _DRAFT + tb.ASK_SEP + "你好"
    assert route_guard.risk_words(trial) == trial, "不是只读轮 → 整条"
    try:
        plan_mode.begin(True, "x")
        assert route_guard.risk_words(trial) == "你好"
        assert route_guard.risk_words(plan_mode.TRIAL_PREFIX + "问一句") == "问一句"
        plain = _DRAFT + tb.ASK_SEP + "你好"
        assert route_guard.risk_words(plain) == plain, "不以试验场开头 → 整条"
        pfx = plan_mode.PLAN_PREFIX + plain
        assert route_guard.risk_words(pfx) == pfx, "先出方案 → 整条"
        assert route_guard.risk_words(plan_mode.TRIAL_PREFIX + "   ") == plan_mode.TRIAL_PREFIX + "   ", "切出来是空 → 整条"
    finally:
        plan_mode.begin(False, "x")


# ═══════════════ 3. xb 渠道试运行界面：说明按 on_connect_default 两种写法 ═══════════════
from pathlib import Path  # noqa: E402

_SRC = Path(__file__).resolve().parents[3] / "frontend" / "src"


def _src(name: str) -> str:
    return (_SRC / name).read_text(encoding="utf-8")


def test_xb黄2_说明按后端开关两种写法_没读到按关着写():
    p = _src("ChannelTrialPanel.tsx")
    assert "const autoTrial = d?.on_connect_default === true;" in p              # 只有后端明说开着才写「先只接待测试名单」
    assert ('sub={autoTrial ? t("新接的渠道先只接待测试名单，真客户的消息先不回；确认没问题再正式上线")\n'
            '      : t("新接的渠道接通即对真客户回复；要先试一遍请点「开始试运行」")}') in p
    assert 'sub={t("新接的渠道先只接待测试名单' not in p                          # 原来不看开关一律这么写
    iso = _src("IsolationCenter.tsx")
    assert 'desc: "新接的渠道先只接待测试名单"' not in iso                         # 页签说明改成两种模式下都成立的一句
    assert 'desc: "可以让渠道先只接待测试名单，确认没问题再正式上线"' in iso


def test_xb黄2_从没试运行过_按钮叫开始试运行_标签不写已正式上线():
    p = _src("ChannelTrialPanel.tsx")
    assert ('const pill = (x: any) => (!x.configured ? "未接通" : x.on ? "试运行中" : x.started_at ? "已正式上线" : "接待中");') in p
    assert '{t(pill(x))}' in p and 't(!x.configured ? "未接通" : x.on ? "试运行中" : "已正式上线")' not in p
    assert ('onClick={() => act(x.channel, "start", !x.started_at)}>{t(x.started_at ? "重新试运行" : "开始试运行")}') in p
    # 第一次开始与重新开始各自一句确认（都写清真客户先不回）；先确认、再发请求
    i = p.index('if (kind === "start" && first) { if (!(await uiConfirm(t("开始试运行后，真客户在这个渠道发来的消息会先不回')
    j = p.index('else if (kind === "start" && !(await uiConfirm(t("重新试运行后，真客户在这个渠道发来的消息会先不回')
    assert i < j < p.index("await iso.channelTrialStart(ch)")
    assert 'x.configured && !x.started_at ? t("没试运行过：接通后就对真客户回复")' in p
    assert 'x.unknown ? t("试运行状态暂时读不到，这期间照常接待真客户")' in p    # 缓存库读不到 → 不说成「已正式上线」那样的确定状态


def test_xb黄2_新句子三语都有():
    import re
    en, ms = _src("i18n_en.ts"), _src("i18n_ms.ts")
    keys = ["新接的渠道接通即对真客户回复；要先试一遍请点「开始试运行」", "开始试运行",
            "开始试运行后，真客户在这个渠道发来的消息会先不回（只计数），只有测试名单里的对话由 AI 接待，直到你点「正式上线」。确定吗？",
            "试运行状态暂时读不到，这期间照常接待真客户", "没试运行过：接通后就对真客户回复",
            "可以让渠道先只接待测试名单，确认没问题再正式上线", "接待中"]
    for k in keys:
        for name, d in (("en", en), ("ms", ms)):
            m = re.search(r'^\s*"' + re.escape(k) + r'":\s*"(.+)",\s*$', d, re.M)
            assert m and not re.search(r"[一-鿿]", m.group(1)), (name, k)
    assert '"新接的渠道先只接待测试名单":' not in en and '"新接的渠道先只接待测试名单":' not in ms   # 旧页签句子已不用（就地换键·不留死键）


def test_xb黄2_后端照旧返回开关值():
    src = (Path(__file__).resolve().parents[2] / "channel_trial_api.py").read_text(encoding="utf-8")
    assert '"on_connect_default": ct.on_connect_default()' in src


# ═══════════════ 4. xb 七个新上传接口：识别之前先查毒 ═══════════════
import io  # noqa: E402

from fastapi import HTTPException, UploadFile  # noqa: E402

from poc_pharma.shared import file_guard, virus_scan  # noqa: E402

BOSS4 = {"user_id": 7, "enterprise_id": 1, "role": "boss", "account": "boss", "name": "王总", "open_id": ""}
CLEAN = "订单编号,金额\nA1,10\n".encode()


@pytest.fixture
def up4(monkeypatch: pytest.MonkeyPatch, tmp_path) -> dict[str, Any]:
    """七个接口的开关 / 积分闸 / 限流 / 企业号都放行；识别那一步换成记账替身（看它跑没跑）。"""
    from poc_pharma import dashboard_api as d
    from poc_pharma import doc_api, recognition_api
    from poc_pharma.channels import ecom_api, recon_api  # noqa: F401
    from poc_pharma.shared import (
        doc_records,
        ecom_orders,
        erp_import,
        recon,
        tenant,
        universal_reader,
    )
    from poc_pharma.shared import face_meeting as fm
    from poc_pharma.shared import visual_search as vs
    hits: list[str] = []
    scans: list[dict[str, Any]] = []

    async def _ok(*_a: Any, **_k: Any) -> None:
        return None
    monkeypatch.setattr(d, "_points_gate", _ok)
    monkeypatch.setattr(recognition_api, "_rate_limit", _ok)
    monkeypatch.setattr(doc_api, "flag_on", lambda eid: True)
    monkeypatch.setattr(vs, "flag_on", lambda eid: True)
    monkeypatch.setattr(tenant, "is_multi_tenant_sync", lambda: False)

    async def _own() -> int:
        return 1
    monkeypatch.setattr(tenant, "own_eid", _own)
    monkeypatch.setattr(ecom_orders, "enabled", lambda: True)
    monkeypatch.setattr(recon, "enabled", lambda: True)
    monkeypatch.setattr("poc_pharma.shared.argus_notify.deliver", lambda *a, **k: asyncio.sleep(0, True))

    real_scan = universal_reader.scan_first

    async def _spy(name: str, raw: bytes | None = None, **kw: Any) -> dict[str, Any]:
        scans.append({"name": name, "raw": raw is not None, "path": kw.get("path"), "source": kw.get("source")})
        return await real_scan(name, raw, **kw)
    monkeypatch.setattr(universal_reader, "scan_first", _spy)

    async def _extract(user, name, raw, doc_type, **kw):
        hits.append("doc")
        return {"ok": True, "id": 1}

    async def _get(user, rid):
        return {"id": rid}
    monkeypatch.setattr(doc_api, "extract_and_save", _extract)
    monkeypatch.setattr(doc_records, "get", _get)
    made: list[str] = []
    import tempfile as _tf
    real_mk = _tf.mkstemp

    def _mk(*a: Any, **k: Any) -> Any:
        fd, p = real_mk(*a, **k)
        made.append(p)
        return fd, p
    from poc_pharma import face_meeting_api
    monkeypatch.setattr(face_meeting_api.tempfile, "mkstemp", _mk)

    async def _start(user, path, title="", customer=""):
        hits.append("meeting")
        return 42
    monkeypatch.setattr(fm, "start", _start)

    def _rec(tag: str, ret: Any) -> Any:
        async def f(*_a: Any, **_k: Any) -> Any:
            hits.append(tag)
            return ret
        return f
    monkeypatch.setattr(vs, "search_similar", _rec("img_search", {"items": []}))
    monkeypatch.setattr(vs, "recognize_product", _rec("photo_item", {"items": []}))
    monkeypatch.setattr(vs, "check_photo", _rec("site_check", {"results": []}))
    monkeypatch.setattr(vs, "load_pack", _rec("load_pack", {"name": "p", "rules": []}))
    monkeypatch.setattr(erp_import, "preview", _rec("erp", {"rows": []}))
    monkeypatch.setattr(erp_import, "encryption_ready", lambda: True)   # D2-3：没配加密钥匙拒收导出文件——这里测的是查毒，当已配

    def _parse_orders(platform, name, raw):
        hits.append("ecom")
        return [], {}

    def _parse_txns(name, raw):
        hits.append("recon")
        return [], {}
    monkeypatch.setattr(ecom_orders, "parse_import", _parse_orders)
    monkeypatch.setattr(recon, "parse_txns", _parse_txns)
    yield {"hits": hits, "scans": scans, "made": made}
    import os
    for p in made:                        # 放行那几条：fm.start 是替身，临时录音文件由测试自己收走
        if os.path.exists(p):
            os.remove(p)


def _f(raw: bytes, name: str) -> UploadFile:
    return UploadFile(file=io.BytesIO(raw), filename=name)


async def _call(kind: str, raw: bytes) -> Any:
    from poc_pharma import doc_api, face_meeting_api, recognition_api
    from poc_pharma.channels import ecom_api, recon_api
    if kind == "doc":
        return await doc_api.doc_extract(file=_f(raw, "发票.jpg"), doc_type="invoice", handwriting=False, sensitivity="",
                                         user=BOSS4)
    if kind == "meeting":
        return await face_meeting_api.upload_meeting(file=_f(raw, "面谈.m4a"), customer="", title="", user=BOSS4)
    if kind == "img_search":
        return await recognition_api.visual_similar(file=_f(raw, "图.jpg"), user=BOSS4)
    if kind == "photo_item":
        return await recognition_api.visual_product(file=_f(raw, "商品.jpg"), user=BOSS4)
    if kind == "site_check":
        return await recognition_api.visual_site_check(pack="p", file=_f(raw, "现场.jpg"), user=BOSS4)
    if kind == "erp":
        return await recognition_api.erp_preview(file=_f(raw, "导出.csv"), user=BOSS4)
    if kind == "ecom":
        return await ecom_api.ecom_import_preview("taobao", _f(raw, "订单.csv"), BOSS4)
    if kind == "recon":
        return await recon_api.recon_import("bank", _f(raw, "流水.csv"), BOSS4)
    raise AssertionError(kind)


_KINDS = ["doc", "meeting", "img_search", "photo_item", "site_check", "erp", "ecom", "recon"]


@pytest.mark.parametrize("kind", _KINDS)
async def test_xb黄3_带病毒_拦下422原话_不识别不留存(up4: dict[str, Any], kind: str) -> None:
    virus_scan.set_engine(virus_scan.EicarTestEngine())
    with pytest.raises(HTTPException) as e:
        await _call(kind, virus_scan.EICAR)
    assert e.value.status_code == 422 and e.value.detail == file_guard.MSG["infected"], (kind, e.value.detail)
    assert [h for h in up4["hits"] if h != "load_pack"] == [], f"拦下的不许识别：{kind} {up4['hits']}"
    rows = file_guard._backend.rows  # type: ignore[attr-defined]
    assert rows[-1]["blocked"] is True and rows[-1]["source"] == kind and rows[-1]["user_id"] == 7
    assert file_guard.SOURCES[kind] and len(kind) <= 16
    if kind == "meeting":
        import os
        assert up4["made"] and not os.path.exists(up4["made"][-1]), "面谈录音临时文件当场删"


@pytest.mark.parametrize("kind", _KINDS)
async def test_xb黄3_伪装成文档的程序_没配查毒引擎也照原逻辑拦(up4: dict[str, Any], kind: str) -> None:
    """结构风险（file_risk）与原来五个入口同口径：没配引擎也拦；拦下不识别。"""
    with pytest.raises(HTTPException) as e:
        await _call(kind, b"MZ\x90\x00" + b"\x00" * 60)
    assert e.value.status_code == 422 and e.value.detail == file_guard.MSG["suspicious"]
    assert [h for h in up4["hits"] if h != "load_pack"] == []


@pytest.mark.parametrize("kind", _KINDS)
async def test_xb黄3_没配查毒引擎_干净文件照常识别_记一条未启用查毒(up4: dict[str, Any], kind: str) -> None:
    try:
        await _call(kind, CLEAN)
    except HTTPException as exc:          # 电商 / 对账替身认不出任何一行 → 照原样 400「没认出」（已经过了查毒那一步）
        assert kind in ("ecom", "recon") and exc.status_code == 400, (kind, exc.detail)
    assert kind in up4["hits"], f"没拦就照常识别：{kind}"
    rows = file_guard._backend.rows  # type: ignore[attr-defined]
    assert rows[-1]["source"] == kind and rows[-1]["blocked"] is False and rows[-1]["state"] == "skipped"
    assert file_guard.view(rows[-1])["label"] == "未启用查毒"


async def test_xb黄3_面谈录音按落盘路径查毒_不整份读进内存(up4: dict[str, Any]) -> None:
    await _call("meeting", CLEAN)
    sc = up4["scans"][-1]
    assert sc["source"] == "meeting" and sc["raw"] is False and sc["path"] == up4["made"][-1]


async def test_xb黄3_查毒在识别之前_空文件与超限照原样不查(up4: dict[str, Any]) -> None:
    from poc_pharma.shared import tabular
    for kind in ("ecom", "recon"):
        with pytest.raises(HTTPException):
            await _call(kind, b"")
        with pytest.raises(HTTPException):
            await _call(kind, b"x" * (tabular.MAX_BYTES + 1))
    assert up4["scans"] == [], "空文件 / 超限不记查毒（下面照原样报错）"


def test_xb黄3_新来源名三语都有():
    import re
    en, ms = _src("i18n_en.ts"), _src("i18n_ms.ts")
    for k in _KINDS:
        label = file_guard.SOURCES[k]
        for name, d in (("en", en), ("ms", ms)):
            m = re.search(r'^\s*"' + re.escape(label) + r'":\s*"(.+)",\s*$', d, re.M)
            assert m and not re.search(r"[一-鿿]", m.group(1)), (name, label)


def test_xb黄3_源码顺序_查毒在识别之前():
    import inspect

    from poc_pharma import doc_api, face_meeting_api, recognition_api
    from poc_pharma.channels import ecom_api, recon_api
    pairs = [(doc_api.doc_extract, '"doc", user)', "extract_and_save("),
             (face_meeting_api.upload_meeting, '"meeting", user, path=path)', "fm.start("),
             (recognition_api.visual_similar, '"img_search", user)', "vs.search_similar("),
             (recognition_api.visual_product, '"photo_item", user)', "vs.recognize_product("),
             (recognition_api.visual_site_check, '"site_check", user)', "vs.check_photo("),
             (recognition_api.erp_preview, '"erp", user, path=path)', "erp_import.preview("),   # C4：按落盘路径查毒
             (ecom_api.ecom_import_preview, '"ecom", user)', "parse_import("),
             (recon_api.recon_import, '"recon", user)', "parse_txns(")]
    for fn, scan, run in pairs:
        src = inspect.getsource(fn)
        assert "_scan_or_422(" in src and src.index(scan) < src.index(run), fn.__name__
