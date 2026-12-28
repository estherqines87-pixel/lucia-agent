"""（收尾小项）回归测试。

1. 分卷机密音视频的时间索引泄露（交回的发现·价格红线 / 隐私）：`media_time_index.search` 原来按原资料名精确 LEFT JOIN
   kb_sources查密级，超长音视频自动分卷（`原名(第i部分/共N)`）后对不上 → 回落「内部」→ 非老板在全局搜索里搜得到机密录
   音的命中段。内存替身按**两种 SQL 形状**（原来的 LEFT JOIN / 现在的分卷认名）照 Postgres 语义模拟，反跑（还原原文件）
   这里会红。
"""
from __future__ import annotations

import asyncio
import json
import re
from contextlib import asynccontextmanager
from typing import Any

import pytest

from poc_pharma.shared import media_time_index as mti
from poc_pharma.shared import unified_search as us

BOSS = {"user_id": 7, "enterprise_id": 1, "role": "boss", "account": "u7"}
STAFF = {"user_id": 9, "enterprise_id": 1, "role": "sales", "account": "u9"}
MANAGER = {"user_id": 8, "enterprise_id": 1, "role": "manager", "account": "u8"}


# ── 内存库：kb_media_index + kb_sources，照 Postgres 语义执行检索用到的两种 SQL 形状 ─────────────────────────────────
class _MemDB:
    def __init__(self, index: list[dict[str, Any]], sources: list[tuple[str, str, Any]]) -> None:
        self.index = index            # {scope, source_name, kind, speech, screen, body, updated_at}
        self.sources = sources        # (chat_id, source_name, sensitivity)
        self.sql: list[str] = []

    @staticmethod
    def _ilike(body: str, pat: str) -> bool:
        core = pat[1:-1] if pat.startswith("%") and pat.endswith("%") else pat
        core = core.replace("\\%", "%").replace("\\_", "_").replace("\\\\", "\\")
        return core.lower() in body.lower()

    async def execute(self, sql: str, *a: Any) -> str:
        self.sql.append(sql)
        return "OK"

    async def fetch(self, sql: str, *a: Any) -> list[dict[str, Any]]:
        self.sql.append(sql)
        flat = " ".join(sql.split())
        if "FROM kb_media_index i" in flat:
            scope, pat, lim = a[0], a[1], int(a[2])
            assert "i.scope = $1" in flat and "i.body ILIKE $2" in flat
            hits = sorted((r for r in self.index if r["scope"] == scope and self._ilike(r["body"], pat)),
                          key=lambda r: -r["updated_at"])[:lim]
            if "LEFT JOIN kb_sources s ON s.chat_id = i.scope AND s.source_name = i.source_name" in flat:
                # 原来的形状：按原名精确对·对不上 COALESCE 成 internal（Postgres LEFT JOIN 每个匹配行一行）
                out = []
                for r in hits:
                    ms = [sv for (c, n, sv) in self.sources if c == r["scope"] and n == r["source_name"]]
                    for sv in ms or [None]:
                        out.append({**r, "sens": sv if sv is not None else "internal"})
                return out
            assert "JOIN kb_sources" not in flat, "命中查询不再按原名精确连 kb_sources"
            return [dict(r) for r in hits]
        if "FROM unnest($2::text[]) AS n(base)" in flat:
            # 现在的形状：同名原篇 OR left(资料名, length(原名) + 2) = 原名 || '(第'，且只在本知识库（chat_id = $1）
            assert "JOIN kb_sources s ON s.chat_id = $1" in flat
            assert "s.source_name = n.base" in flat
            assert "left(s.source_name, length(n.base) + 2) = n.base || '(第'" in flat
            scope, bases = a[0], list(a[1])
            out = []
            for b in bases:
                for (c, n, sv) in self.sources:
                    if c == scope and (n == b or n[:len(b) + 2] == b + "(第"):
                        out.append({"base": b, "source_name": n, "sensitivity": sv})
            return out
        raise AssertionError(f"没想到的 SQL：{flat[:120]}")


def _seg(t: str, s: float = 15.0) -> list[dict[str, Any]]:
    return [{"s": s, "e": s + 15, "t": t}]


def _row(scope: str, name: str, text: str, ts: int, kind: str = "video") -> dict[str, Any]:
    return {"scope": scope, "source_name": name, "kind": kind, "speech": json.dumps(_seg(text), ensure_ascii=False),
            "screen": [], "body": text, "updated_at": ts}


@pytest.fixture
def mem(monkeypatch: pytest.MonkeyPatch) -> Any:
    from poc_pharma.db import db_client

    holder: dict[str, _MemDB] = {}

    def _use(index: list[dict[str, Any]], sources: list[tuple[str, str, Any]]) -> _MemDB:
        db = _MemDB(index, sources)
        holder["db"] = db

        @asynccontextmanager
        async def _gc() -> Any:
            yield db
        monkeypatch.setattr(db_client, "get_connection", _gc)
        mti._READY["ok"] = True
        return db

    async def _scope(user: dict[str, Any]) -> str:
        return "internal"
    monkeypatch.setattr(us, "_kb_scope", _scope)
    return _use


SC = "internal"


def _names(rows: list[dict[str, Any]]) -> list[str]:
    return [r["source"] for r in rows]


# 分卷的机密录音：任一卷机密即机密——员工 / 经理搜不到，老板搜得到并标机密
def test_media_index_series_confidential_hidden_from_non_boss(mem: Any) -> None:
    mem([_row(SC, "董事会.mp4", "报价底线 讨论", 3), _row(SC, "培训.mp4", "报价流程 第三步", 2)],
        [(SC, "董事会.mp4(第1部分/共2)", "internal"), (SC, "董事会.mp4(第2部分/共2)", "confidential"),
         (SC, "培训.mp4", "internal")])
    staff = asyncio.run(mti.search(SC, "报价"))
    assert _names(staff) == ["培训.mp4"], "分卷机密录音的时间命中段不许给非老板"
    boss = asyncio.run(mti.search(SC, "报价", include_confidential=True))
    assert _names(boss) == ["董事会.mp4", "培训.mp4"]
    assert boss[0]["confidential"] is True and boss[1]["confidential"] is False


# 全局搜索那一路（_time_leg）同样：员工 / 经理看不到分卷机密录音，老板看得到
def test_media_index_series_confidential_via_unified_search(mem: Any) -> None:
    mem([_row(SC, "董事会.mp4", "报价底线 讨论", 3)],
        [(SC, "董事会.mp4(第1部分/共3)", "confidential"), (SC, "董事会.mp4(第2部分/共3)", "confidential"),
         (SC, "董事会.mp4(第3部分/共3)", "confidential")])
    assert asyncio.run(us._time_leg(STAFF, "报价")) == []
    assert asyncio.run(us._time_leg(MANAGER, "报价")) == []
    got = asyncio.run(us._time_leg(BOSS, "报价"))
    assert [g["title"] for g in got] == ["董事会.mp4"] and got[0]["confidential"] is True


# 就地再拆的卷名 `原名(第i-j部分)` 也算同一份
def test_media_index_resplit_volume_counts(mem: Any) -> None:
    mem([_row(SC, "会议.m4a", "报价 结论", 1, kind="audio")],
        [(SC, "会议.m4a(第1部分/共2)", "internal"), (SC, "会议.m4a(第2-1部分)", "confidential"),
         (SC, "会议.m4a(第2-2部分)", "internal")])
    assert asyncio.run(mti.search(SC, "报价")) == []
    assert _names(asyncio.run(mti.search(SC, "报价", include_confidential=True))) == ["会议.m4a"]


# 分卷都是内部 / 不分卷的内部资料：员工照常搜得到（与原来一样）
def test_media_index_internal_series_and_single_still_visible(mem: Any) -> None:
    mem([_row(SC, "讲座.mp4", "报价 培训", 2), _row(SC, "门店.mp4", "报价 门店", 1)],
        [(SC, "讲座.mp4(第1部分/共2)", "internal"), (SC, "讲座.mp4(第2部分/共2)", "public"),
         (SC, "门店.mp4", "public")])
    got = asyncio.run(mti.search(SC, "报价"))
    assert _names(got) == ["讲座.mp4", "门店.mp4"] and all(r["confidential"] is False for r in got)


# 密级查不到：一卷都对不上（资料已删 / 只在别的知识库里有）→ 谁都不给；密级为空 / 不认识 → 当机密
def test_media_index_unknown_sensitivity_strict(mem: Any) -> None:
    mem([_row(SC, "已删.mp4", "报价 已删", 4), _row(SC, "空密级.mp4", "报价 空", 3), _row(SC, "怪密级.mp4", "报价 怪", 2),
         _row(SC, "别家.mp4", "报价 别家", 1)],
        [(SC, "已删.mp4(第二版)", "internal"),            # 只是名字以「原名(第」开头的另一份资料，不是它的分卷
         (SC, "空密级.mp4(第1部分/共2)", None), (SC, "空密级.mp4(第2部分/共2)", "internal"),
         (SC, "怪密级.mp4", "secret"),
         ("other_scope", "别家.mp4", "internal")])       # 别的知识库里的同名资料不算
    assert asyncio.run(mti.search(SC, "报价")) == []
    boss = asyncio.run(mti.search(SC, "报价", include_confidential=True))
    assert _names(boss) == ["空密级.mp4", "怪密级.mp4"], "资料已不在本知识库里的索引谁都不给"
    assert all(r["confidential"] is True for r in boss)


# 名字恰好以「原名(第」开头的别的资料，不影响这一份的密级（原名本身内部 → 员工照样看得到）
def test_media_index_prefix_collision_not_counted(mem: Any) -> None:
    mem([_row(SC, "年会.mp4", "报价 年会", 1)],
        [(SC, "年会.mp4", "internal"), (SC, "年会.mp4(第二版)", "confidential")])
    assert _names(asyncio.run(mti.search(SC, "报价"))) == ["年会.mp4"]


# 一次查询把所有命中资料的各卷取回（不按条再查）
def test_media_index_sensitivity_one_query(mem: Any) -> None:
    db = mem([_row(SC, f"录音{i}.mp4", "报价", 10 - i) for i in range(5)],
             [(SC, f"录音{i}.mp4(第1部分/共2)", "internal") for i in range(5)])
    asyncio.run(mti.search(SC, "报价"))
    assert sum("FROM unnest(" in s for s in db.sql) == 1


def test_series_sens_rules() -> None:
    assert mti.series_sens("A.mp4", []) == mti.MISSING
    assert mti.series_sens("A.mp4", [("A.mp4(第二版)", "internal")]) == mti.MISSING
    assert mti.series_sens("A.mp4", [("A.mp4", "internal")]) == "internal"
    assert mti.series_sens("A.mp4", [("A.mp4(第1部分/共2)", "public"), ("A.mp4(第2部分/共2)", "public")]) == "public"
    assert mti.series_sens("A.mp4", [("A.mp4(第1部分/共2)", "public"), ("A.mp4(第2部分/共2)", "internal")]) == "internal"
    assert mti.series_sens("A.mp4", [("A.mp4(第1部分/共2)", "internal"), ("A.mp4(第2部分/共2)", "confidential")]) \
        == "confidential"
    assert mti.series_sens("A.mp4", [("A.mp4(第1部分/共2)", None)]) == "confidential"
    assert mti.series_sens("A.mp4", [("A.mp4", "")]) == "confidential"


def test_media_index_sql_shape() -> None:
    flat = " ".join(mti._SQL_SENS.split())
    assert re.search(r"unnest\(\$2::text\[\]\) AS n\(base\)", flat)
    assert "s.chat_id = $1" in flat and "s.source_name = n.base" in flat
    assert "left(s.source_name, length(n.base) + 2) = n.base || '(第'" in flat
    assert "JOIN" not in mti._SQL_HITS and "kb_sources" not in mti._SQL_HITS
    # 认分卷名与知识库改密级（整个系列一起改）同一个口径
    from poc_pharma.shared import knowledge_base as kb
    assert kb.series_base("董事会.mp4(第2部分/共3)") == "董事会.mp4" and kb.series_base("董事会.mp4(第2-1部分)") == "董事会.mp4"


from pathlib import Path  # noqa: E402

ROOT = Path(__file__).resolve().parents[3]
SRC = ROOT / "frontend" / "src"


def _r(name: str) -> str:
    return (SRC / name).read_text(encoding="utf-8")


def _dict_keys(name: str) -> set[str]:
    return set(re.findall(r'^\s*"((?:[^"\\]|\\.)*)":', _r(name), re.M))


# Teams 租户 ID 已是必填（后端 connect_creds FIELDS）——界面文案不再写「单租户机器人才填」，新文案三语齐
def test_r3_teams_tenant_id_required_copy() -> None:
    from poc_pharma.channels import connect_creds
    assert ("TEAMS_TENANT_ID", True) in [(n, r) for n, r, _ in connect_creds.FIELDS["teams"]]
    src = _r("ChannelCredsConnect.tsx")
    assert "单租户机器人才填" not in src and "单租户机器人还要填" not in src
    step = "把 App ID、客户端密码和租户 ID 粘贴到下面（三项都要填·租户 ID 在 Azure 门户里这个应用的「概览」页）"
    label = "租户 ID（本公司的目录 ID）"
    assert f'"{step}"' in src and f'TEAMS_TENANT_ID: "{label}"' in src
    en, ms = _dict_keys("i18n_en.ts"), _dict_keys("i18n_ms.ts")
    for k in (step, label):
        assert k in en and k in ms, k
    for old in ("把 App ID 和客户端密码粘贴到下面（单租户机器人还要填租户 ID）", "租户 ID（单租户机器人才填）"):
        assert old not in en and old not in ms, "旧句子已不用，不留死键"


# 收款对账：被藏订单关联的流水金额后端给 null——标题显示「—」，不再出现空白 / "null"
def test_r3_recon_hidden_amount_shows_dash() -> None:
    src = _r("ReconPanel.tsx")
    assert 'function amountText(v: unknown): string { return v === null || v === undefined || v === "" ? "—" : String(v); }' in src
    assert "title={<>{amountText(x.amount)} · " in src and "title={<>{x.amount} · " not in src


# 电商订单 / 收款对账「按条删除」：只老板看得到按钮，uiConfirm 确认，接口与后端路由一致（后端 _boss_only·幂等）
def test_r3_per_row_delete_buttons() -> None:
    import inspect

    from poc_pharma.channels import ecom_api, recon_api
    api = _r("api.ts")
    assert 'ecomDelete: (id: number) => req(`/api/dashboard/ecom/orders/${Number(id)}/delete`, { method: "POST", body: {} })' in api
    assert 'reconDelete: (id: number) => req(`/api/dashboard/recon/txns/${Number(id)}/delete`, { method: "POST", body: {} })' in api
    paths = {r.path for r in ecom_api.router.routes} | {r.path for r in recon_api.router.routes}
    assert {"/api/dashboard/ecom/orders/{oid}/delete", "/api/dashboard/recon/txns/{txn_id}/delete"} <= paths
    assert "Depends(_boss_only)" in inspect.getsource(ecom_api.ecom_delete)
    assert "Depends(_boss_only)" in inspect.getsource(recon_api.recon_delete)
    for f, call, msg in (
            ("ReconPanel.tsx", "b6Api.reconDelete(id)", "删除这笔流水？金额、对方户名和备注会一起删掉，删了找不回来。"),
            ("EcomOrders.tsx", "b6Api.ecomDelete(id)", "删除这条订单？订单和买家昵称、手机号会一起删掉，删了找不回来。")):
        src = _r(f)
        assert 'import { uiConfirm } from "./confirm";' in src
        assert f'if (!(await uiConfirm(t("{msg}")))) return;' in src
        assert call in src and 'notify(r?.deleted ? t("已删除") : t("这一条已经不在了"))' in src
        assert 'isBoss && ' in src and 'kind="danger"' in src
        assert "window.confirm" not in src and "window.prompt" not in src and "alert(" not in src
        en, ms = _dict_keys("i18n_en.ts"), _dict_keys("i18n_ms.ts")
        for k in (msg, "这一条已经不在了", "已删除", "删除"):
            assert k in en and k in ms, k
    assert 'isBoss && <QsBtn sm kind="danger" disabled={busy} onClick={() => void remove(x.id)}>' in _r("ReconPanel.tsx")
    assert 'isBoss && o.id != null && <QsBtn sm kind="danger" disabled={busy} onClick={() => void remove(Number(o.id))}>' \
        in _r("EcomOrders.tsx")


def _run(coro: Any) -> Any:
    return asyncio.run(coro)


# ①「工单与帮助中心开没开」的只读信号：/api/auth/me 带 support（所有登录用户）；读不到不带（前端照原来的规则）
def test_r7_auth_me_support_signal(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma import dashboard_api, support_api
    seen: list[Any] = []

    def _on(eid: Any) -> bool:
        seen.append(eid)
        return False
    monkeypatch.setattr(support_api, "enabled_for", _on)
    staff = {"account": "u9", "role": "sales", "name": "小王", "enterprise_id": 3}
    got = _run(dashboard_api.auth_me(staff))
    assert got["support"] is False and seen == [3]
    assert set(got) == {"account", "role", "name", "legacy", "twofa_setup_required", "support", "currency"}   # 多一个只读的企业本币
    monkeypatch.setattr(support_api, "enabled_for", lambda eid: True)
    assert _run(dashboard_api.auth_me(staff))["support"] is True

    def _boom(eid: Any) -> bool:
        raise RuntimeError("x")
    monkeypatch.setattr(support_api, "enabled_for", _boom)
    assert "support" not in _run(dashboard_api.auth_me(staff)), "读不到就不带（不冒充开 / 关）"


_TSG = r"""
const g = await import("@SRC@/supportGate.ts");
console.log(JSON.stringify([
  g.supportHidden("sales", null, false, false), g.supportHidden("sales", null, false, true),
  g.supportHidden("sales", null, false, undefined), g.supportHidden("manager", null, false, null),
  g.supportHidden("boss", { FF_SUPPORT: true }, false, false), g.supportHidden("boss", { FF_SUPPORT: false }, false, true),
  g.supportHidden("boss", null, false), g.supportHidden("sales", null, true, true)]));
"""


def test_r7_support_gate_uses_server_signal(tmp_path: Path) -> None:
    import shutil
    import subprocess
    node = shutil.which("node")
    if not node:
        pytest.skip("本机没有 node")
    js = tmp_path / "t.mjs"
    js.write_text(_TSG.replace("@SRC@", SRC.as_uri()), encoding="utf-8")
    run = subprocess.run([node, str(js)], capture_output=True, text=True, timeout=60)
    assert run.returncode == 0, run.stderr[-2000:]
    got = json.loads(run.stdout.strip().splitlines()[-1])
    # 服务端明确说关 → 谁都收起；说开 / 没这个字段 → 照原来的规则（老板看开关、其他人看工单页回过「已关闭」）
    assert got == [True, False, False, False, True, True, False, True]
    app = _r("LiquidApp.tsx")
    assert 'supportHidden(myRole, flagsData?.flags, supportSeenOff, demo ? undefined : me?.support)' in app


# ②短信 / 邮件「已关闭」：界面上没有这两个开关——后端原话改成和前端一致的真实入口（对 Nova / Esther 说），三语齐
def test_r7_email_sms_off_wording() -> None:
    from poc_pharma import sys_actions_api as sa
    from poc_pharma.channels import email_api, sms_api
    em, sm = email_api.MSG["off"], sms_api.MSG["disabled"]
    assert em == "邮件通道已被关闭（企业总开关）。老板可以对 Nova 或 Esther 说「打开邮件通道」重新打开。"
    assert sm == "短信渠道已被关闭（企业总开关）。老板可以对 Nova 或 Esther 说「打开短信渠道」重新打开。"
    assert sa.FLAG_NAMES["邮件通道"] == "FF_EMAIL_CHANNEL" and sa.FLAG_NAMES["短信渠道"] == "FF_SMS"
    for m in (em, sm):
        assert "请先在设置里打开" not in m
        assert m in _dict_keys("i18n_en.ts") and m in _dict_keys("i18n_ms.ts")
    # 前端：EmailInbox 对旧后端原话的替换留着（老客户机升级前），新原话直接照显示
    inbox = _r("EmailInbox.tsx")
    assert 'return why === EMAIL_OFF ? "' + em + '" : why;' in inbox


# ③询盘列表对老板 / 经理也带 members（与 config 里的 members 同形·同一份 _members）；员工不带；名单读不到不带
def test_r7_inquiry_list_members(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma import inquiry_api
    from poc_pharma.shared import inquiry_router as ir
    from poc_pharma.shared import runtime_flags

    async def _list(user: dict[str, Any], status: str = "") -> list[dict[str, Any]]:
        return [{"id": 1}]

    async def _members(eid: Any) -> dict[int, dict[str, Any]]:
        assert eid == 1
        return {5: {"display_name": "小李", "role": "sales"}, 6: {"name": "", "account": "wang", "role": "manager"}}
    monkeypatch.setattr(ir, "list_for", _list)
    monkeypatch.setattr(ir, "_members", _members)
    monkeypatch.setattr(runtime_flags, "is_on_for", lambda eid, flag: True)
    want = [{"user_id": 5, "name": "小李", "role": "sales"}, {"user_id": 6, "name": "wang", "role": "manager"}]
    for u in (BOSS, MANAGER):
        got = _run(inquiry_api.list_inquiries("", u))
        assert got["members"] == want and got["can_assign"] is True and got["items"] == [{"id": 1}]
    got = _run(inquiry_api.list_inquiries("", STAFF))
    assert "members" not in got and got["can_assign"] is False
    # 与 config 接口同一份名单（get_cfg 用替身·不连库）

    async def _cfg(eid: Any) -> tuple[dict[str, Any], None]:
        return {"rules": []}, None
    monkeypatch.setattr(ir, "get_cfg", _cfg)
    assert _run(inquiry_api.get_config(BOSS))["members"] == want

    async def _boom(eid: Any) -> dict[int, dict[str, Any]]:
        raise RuntimeError("db down")
    monkeypatch.setattr(ir, "_members", _boom)
    got = _run(inquiry_api.list_inquiries("", BOSS))
    assert "members" not in got and got["items"] == [{"id": 1}], "名单读不到不影响列表（前端有兜底）"


async def test_delete_one_volume_also_forgets_series_time_index(monkeypatch) -> None:
    """修复收尾：时间索引按原资料名整份存——删掉分卷里任意一卷，原名那份索引也要删，否则被删那一卷的讲话 / 画面文字照样能在全
    局搜索里搜到。"""
    from contextlib import asynccontextmanager

    from poc_pharma.shared import knowledge_base as kb
    from poc_pharma.shared import media_time_index as mti

    class _Conn:
        async def execute(self, *a: object) -> str:
            return "DELETE 1"

        async def fetch(self, *a: object) -> list:
            return []

        @asynccontextmanager
        async def transaction(self):
            yield

    @asynccontextmanager
    async def _gc():
        yield _Conn()

    async def _noop(*a: object, **k: object) -> None:
        return None

    forgotten: list[tuple[str, str]] = []

    async def _forget(scope: str, name: str = "") -> None:
        forgotten.append((scope, name))

    monkeypatch.setattr(kb, "ensure_kb_schema", _noop)
    monkeypatch.setattr(kb, "get_connection", _gc)
    monkeypatch.setattr(mti, "forget", _forget)
    vol = "周会录音.mp4(第2部分/共3)"
    assert kb.series_base(vol) == "周会录音.mp4"
    await kb.delete_source("internal:1", vol)
    assert ("internal:1", vol) in forgotten and ("internal:1", "周会录音.mp4") in forgotten
    forgotten.clear()
    await kb.delete_source("internal:1", "普通资料.pdf")
    assert forgotten == [("internal:1", "普通资料.pdf")]          # 不是分卷：只删自己那份
