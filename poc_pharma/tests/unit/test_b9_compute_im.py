# ruff: noqa: N802, F811
"""飞书 / 企业微信私聊里也能「写程序算数」——多一道身份核对，认人绝不调通讯录。

只认私聊（飞书 p2p / 企业微信应用消息）、main 收消息时登记这一轮是谁在问（AI 改不了）、真跑前按平台身份再查一次绑定、
近期网页 / 桌面登录过；企业开关 FF_COMPUTE_IM 出厂关；输入只许本轮数据；文件由 main 直接发到私聊、回给同事的结果不带文件内容；
价格红线出口照旧。
"""
from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from poc_pharma import compute_api as ca
from poc_pharma.shared import compute_im as im
from poc_pharma.shared import compute_tool as ct
from poc_pharma.tests.unit.test_compute_sandbox_1107 import (  # noqa: F401 （夹具按名字注入）
    _R,
    _res,
    _table_bytes,
    env,
    pipeline,
)

ROOT = Path(__file__).resolve().parents[3]
FS = "oc_p2pchat0001"
WC = "wecom-zhangsan"


@pytest.fixture
def imenv(env: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """在 compute 的假 main 环境上再加：企业私聊开关、绑定表（飞书 open_id / 企业微信 userid → 账号）。"""
    r = env["r"]
    flags = {1: True}
    accts: dict[tuple[str, str], dict[str, Any]] = {
        ("feishu", "ou_boss"): {"user_id": 7, "account": "u7", "name": "老板", "role": "boss", "enterprise_id": 1,
                                "status": "active", "last_login_at": datetime.now(UTC) - timedelta(days=2)},
        ("wecom", "zhangsan"): {"user_id": 8, "account": "u8", "name": "经理", "role": "manager", "enterprise_id": 1,
                                "status": "active", "last_login_at": datetime.now(UTC) - timedelta(days=1)},
        ("feishu", "ou_sales"): {"user_id": 9, "account": "u9", "name": "销售", "role": "sales", "enterprise_id": 1,
                                 "status": "active", "last_login_at": datetime.now(UTC)},
    }

    async def _redis() -> Any:
        return r

    async def _acct(channel: str, ext: str) -> dict[str, Any] | None:
        a = accts.get((channel, ext))
        return dict(a) if a else None
    monkeypatch.setattr(im, "_redis", _redis)
    monkeypatch.setattr(im, "_account_by_ext", _acct)
    monkeypatch.setattr(im, "flag_on", lambda eid: flags.get(int(eid), False))
    im._EXT_CACHE.clear()
    return {**env, "flags": flags, "accts": accts}


def _note(chat: str, channel: str, ext: str, uid: int = 7, eid: int = 1, persona: str = "orchestrator") -> None:
    asyncio.run(im.note_turn(chat, channel=channel, ext_id=ext, uid=uid, eid=eid, persona=persona))


# ═══════════════ 会话号形状 ═══════════════
@pytest.mark.parametrize("cid,ok", [(FS, True), (WC, True), ("dash:1:7:main", False), ("wecom-", False),
                                    ("oc_x", False), ("relay:oc_p2pchat0001", False), ("wecom-a b", False)])
def test_只认私聊会话号形状(cid: str, ok: bool) -> None:
    assert im.looks_like_im(cid) is ok


# ═══════════════ 登记这一轮是谁在问 ═══════════════
def test_登记_开关关不登记_开了登记身份与活人标记(imenv: dict[str, Any]) -> None:
    imenv["flags"][1] = False
    _note(FS, "feishu", "ou_boss")
    assert "compute:imlive:" + FS not in imenv["r"].kv
    imenv["flags"][1] = True
    _note(FS, "feishu", "ou_boss")
    m = json.loads(imenv["r"].kv["compute:imlive:" + FS])
    assert m["uid"] == 7 and m["eid"] == 1 and m["channel"] == "feishu" and m["ext"] == "ou_boss"
    assert imenv["r"].kv["compute:live:" + FS] == m["turn"], "与对话中枢同一个「这一轮有人在问」标记"


def test_登记_形状不对或平台不认识一律不登记(imenv: dict[str, Any]) -> None:
    _note("dash:1:7:main", "feishu", "ou_boss")
    _note(FS, "wecom", "zhangsan")                     # 飞书会话号配企业微信平台
    _note(WC, "feishu", "ou_boss")
    _note(FS, "dingtalk", "x")
    _note(FS, "feishu", "")
    assert not [k for k in imenv["r"].kv if k.startswith("compute:imlive:")]


def test_飞书入口按绑定表认人_停用与厂商不登记(imenv: dict[str, Any]) -> None:
    asyncio.run(im.note_turn_from("feishu", FS, "ou_nobody", "cockpit"))
    assert "compute:imlive:" + FS not in imenv["r"].kv
    imenv["accts"][("feishu", "ou_x")] = {**imenv["accts"][("feishu", "ou_boss")], "status": "disabled"}
    asyncio.run(im.note_turn_from("feishu", FS, "ou_x", "cockpit"))
    assert "compute:imlive:" + FS not in imenv["r"].kv
    asyncio.run(im.note_turn_from("feishu", FS, "ou_boss", "cockpit-ws"))
    assert json.loads(imenv["r"].kv["compute:imlive:" + FS])["persona"] == "cockpit"


# ═══════════════ 认人 + 多一道身份核对 ═══════════════
def test_认人_绑定还在且近期登录过才放(imenv: dict[str, Any]) -> None:
    _note(FS, "feishu", "ou_boss")
    u, code = asyncio.run(im.user_of(FS))
    assert code == "" and u and u["user_id"] == 7 and u["channel"] == "feishu" and u["conv"] == "im"


def test_认人_登记之后换绑或停用_拒(imenv: dict[str, Any]) -> None:
    _note(FS, "feishu", "ou_boss")
    imenv["accts"][("feishu", "ou_boss")]["user_id"] = 99          # 这个飞书身份现在绑的是别人
    assert asyncio.run(im.user_of(FS)) == (None, "im_unbound")
    imenv["accts"][("feishu", "ou_boss")].update(user_id=7, status="disabled")
    assert asyncio.run(im.user_of(FS)) == (None, "im_unbound")


def test_认人_太久没在网页或桌面登录_要先登录一次(imenv: dict[str, Any]) -> None:
    _note(FS, "feishu", "ou_boss")
    imenv["accts"][("feishu", "ou_boss")]["last_login_at"] = datetime.now(UTC) - timedelta(days=45)
    u, code = asyncio.run(im.user_of(FS))
    assert code == "im_login" and u is not None and "30 天" in im.fail_message("im_login")
    imenv["accts"][("feishu", "ou_boss")]["last_login_at"] = None
    assert asyncio.run(im.user_of(FS))[1] == "im_login"


def test_没登记过的飞书会话_就是群聊或后台_按原来拒(imenv: dict[str, Any]) -> None:
    imenv["r"].kv["compute:live:" + FS] = "t1"                      # 光有活人标记不够
    _u, err = asyncio.run(ca.gate(FS, "cockpit"))
    assert err and err["code"] == "not_personal"


# ═══════════════ 接进 gate ═══════════════
def test_gate_私聊老板经理能用_销售出厂不能用(imenv: dict[str, Any]) -> None:
    _note(FS, "feishu", "ou_boss")
    _u, err = asyncio.run(ca.gate(FS, "cockpit"))
    assert err is None
    _note(WC, "wecom", "zhangsan", uid=8)
    assert asyncio.run(ca.gate(WC, "cockpit"))[1] is None
    _note("oc_p2psales0001", "feishu", "ou_sales", uid=9)
    assert asyncio.run(ca.gate("oc_p2psales0001", "cockpit"))[1]["code"] == "no_capability"


def test_gate_开关后来关了_说清楚(imenv: dict[str, Any]) -> None:
    _note(FS, "feishu", "ou_boss")
    imenv["flags"][1] = False
    _u, err = asyncio.run(ca.gate(FS, "cockpit"))
    assert err and err["code"] == "im_off" and "功能开关" in err["message"]


def test_gate_只给Atlas(imenv: dict[str, Any]) -> None:
    _note(FS, "feishu", "ou_boss")
    assert asyncio.run(ca.gate(FS, "orchestrator"))[1]["code"] == "agent"


def test_私聊里要原件_说清楚去网页版_可以改用数据(imenv: dict[str, Any]) -> None:
    _note(FS, "feishu", "ou_boss")
    out = asyncio.run(ca.run_compute(ca._Body(chat_id=FS, agent="cockpit", code="import lucia\nprint(1)",
                                              purpose="汇总", inputs=["upload:latest"], data={})))
    assert out["code"] == "im_no_upload" and out["fixable"] is True and "网页版" in out["message"]


# ═══════════════ 跑完：文件直接发到私聊 ═══════════════
@pytest.fixture
def impipe(imenv: dict[str, Any], pipeline: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    sent: list[tuple[str, list[str]]] = []

    async def _send(user: dict[str, Any], files: list[dict[str, Any]]) -> list[str]:
        sent.append((user["channel"], [f["name"] for f in files]))
        return [f["name"] for f in files if f["name"].startswith("坏")]
    monkeypatch.setattr(im, "_send", _send)
    _note(FS, "feishu", "ou_boss")
    pipeline["sent"] = sent
    return pipeline


def _go_im(chat: str = FS) -> dict[str, Any]:
    return asyncio.run(ca.run_compute(ca._Body(chat_id=chat, agent="cockpit", code="import lucia\nprint(1)",
                                               purpose="汇总", inputs=[], data={})))


def test_私聊_文件直接发到私聊_结果不带文件内容(impipe: dict[str, Any]) -> None:
    tb = _table_bytes(["房间", "R1数量"], [["会议室", 3]])
    impipe["result"] = _res("total 3", [({"name": "R1计数.table.json", "kind": "table", "size": len(tb)}, tb)])
    out = _go_im()
    assert out["ok"] is True and out["files"] == [] and out["delivered_files"] == ["R1计数.xlsx"]
    assert impipe["sent"] == [("feishu", ["R1计数.xlsx"])]
    assert any("飞书私聊" in n for n in out["notes"])
    # 查的是「文件内容字段 b64」不在——带引号查键名（裸子串会撞上随机 run_id，如 c_fe8b640bb4…·CI）
    assert '"b64"' not in json.dumps(out, ensure_ascii=False)


def test_私聊_发不出去的文件_说清楚去网页版(impipe: dict[str, Any]) -> None:
    tb = _table_bytes(["a"], [[1]])
    impipe["result"] = _res("ok", [({"name": "坏表.table.json", "kind": "table", "size": len(tb)}, tb)])
    out = _go_im()
    assert out["delivered_files"] == [] and any("没能在飞书里发出" in n for n in out["notes"])


def test_价格红线_私聊路径_受管制名出现照样打结构化标记_文字抹价(impipe: dict[str, Any]) -> None:
    from poc_pharma.shared.rx_filter import filter_rx_price
    tb = _table_bytes(["产品", "数量", "金额"], [["管制品A", 3, 384.0]])
    impipe["result"] = _res("管制品A 单价 128 元，合计 384 元",
                            [({"name": "汇总.table.json", "kind": "table", "size": len(tb)}, tb)])
    out = _go_im()
    assert out["ok"] and out["is_prescription"] is True and "128" not in out["summary"] and "384" not in out["summary"]
    assert "384" not in filter_rx_price("管制品A 合计 384 元", str(out))


def test_发文件_飞书按会话所属机器人_再Atlas_再Nova(imenv: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.feishu import colleague
    from poc_pharma.shared import approval_gate
    tried: list[str] = []

    async def _bot(chat_id: str) -> str:
        return "sales"

    async def _att(persona: str, target: str, atts: list[dict[str, Any]], rtype: str = "chat_id") -> list[dict[str, Any]]:
        tried.append(persona)
        return atts if persona != "orchestrator" else []
    monkeypatch.setattr(colleague, "chat_bot", _bot)
    monkeypatch.setattr(approval_gate, "_send_attachments", _att)
    user = {"channel": "feishu", "chat_id": FS, "persona": "orchestrator"}
    failed = asyncio.run(im._send(user, [{"name": "a.xlsx", "b64": "eA=="}]))
    assert failed == [] and tried == ["sales", "cockpit", "orchestrator"]


def test_发文件_企业微信发给本人(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.wecom import service as wsvc
    got: list[tuple[str, list[str]]] = []

    async def _sf(userid: str, atts: list[dict[str, Any]], *, failed_out: list[dict[str, Any]] | None = None) -> str:
        got.append((userid, [a["name"] for a in atts]))
        if failed_out is not None:
            failed_out.extend(a for a in atts if a["name"] == "b.png")
        return ""
    monkeypatch.setattr(wsvc, "_send_files", _sf)
    failed = asyncio.run(im._send({"channel": "wecom", "chat_id": WC}, [{"name": "a.xlsx"}, {"name": "b.png"}]))
    assert got == [("zhangsan", ["a.xlsx", "b.png"])] and failed == ["b.png"]


# ═══════════════ 同事侧 / 接线 / 认人绝不调通讯录 ═══════════════
def test_同事侧_私聊开关没开_零IO拿掉工具(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import kb_tool, runtime_flags
    calls: list[str] = []

    async def _post(path: str, payload: dict[str, Any], timeout: float) -> dict[str, Any]:
        calls.append(path)
        return {"available": True}
    monkeypatch.setattr(ct, "_post", _post)
    ct._PRE.clear()
    tok = kb_tool.current_chat_id.set(FS)
    try:
        monkeypatch.setattr(runtime_flags, "is_on", lambda name, default=None: name == "FF_COMPUTE_SANDBOX")
        assert asyncio.run(ct.usable()) is False and calls == []
        monkeypatch.setattr(runtime_flags, "is_on", lambda name, default=None: True)
        assert asyncio.run(ct.usable()) is True and calls == ["/api/internal/compute/precheck"]
    finally:
        kb_tool.current_chat_id.reset(tok)


def test_接线_飞书私聊与企业微信入口登记_群聊不登记() -> None:
    main = (ROOT / "poc_pharma/main.py").read_text(encoding="utf-8")
    i = main.index("async def _process_message_bg(")
    body = main[i:i + 3000]
    assert 'if message.get("chat_type") == "p2p" and operator:' in body and "note_turn_from(\"feishu\"" in body
    wsvc = (ROOT / "poc_pharma/wecom/service.py").read_text(encoding="utf-8")
    assert 'compute_im.note_turn(chat_id, channel="wecom", ext_id=userid' in wsvc


def test_认人绝不调通讯录() -> None:
    import re
    src = (ROOT / "poc_pharma/shared/compute_im.py").read_text(encoding="utf-8")
    code = "\n".join(ln for ln in src.splitlines() if not ln.strip().startswith("#"))
    code = re.sub(r'"""[\s\S]*?"""', "", code)
    assert "contact" not in code.lower() and "/user/get" not in code and "/users/" not in code


def test_开关登记_出厂关_两三语齐() -> None:
    from poc_pharma.shared import runtime_flags
    assert "FF_COMPUTE_IM" in runtime_flags.TOGGLEABLE and "FF_COMPUTE_IM" not in runtime_flags._DEFAULT_ON
    for f in ("ModuleDetail.tsx", "LiquidModules.tsx"):     # 团队管理页（老面板真身 + 2.0 拷贝·同一份逻辑）
        src = (ROOT / "frontend/src" / f).read_text(encoding="utf-8")
        assert 'toggleFlag("FF_COMPUTE_IM")' in src and 't("私聊里也能写程序算数")' in src, f
    from poc_pharma import sys_actions_api as sa
    assert sa.FLAG_NAMES["私聊里也能写程序算数"] == "FF_COMPUTE_IM", "对 Nova / Esther 说开关名也认得"
    for f in ("i18n_en.ts", "i18n_ms.ts"):
        t = (ROOT / "frontend/src" / f).read_text(encoding="utf-8")
        assert '  "私聊里也能写程序算数": ' in t, f
    for m in im.MSG.values():
        for bad in ("模型", "token", "Claude", "美元"):
            assert bad not in m


def test_没开私聊算数的普通私聊_一切照旧(imenv: dict[str, Any]) -> None:
    _r = _R()
    assert _r is not None
    imenv["flags"][1] = False
    _note(FS, "feishu", "ou_boss")
    _u, err = asyncio.run(ca.gate(FS, "cockpit"))
    assert err and err["code"] == "not_personal", "没登记 = 与原来一样（飞书会话一律不能用）"
