# ruff: noqa: N802
"""升级提醒四处。

① 按积分的几项不写死数字（被指定了更高档配置的企业「不到 1 个积分」不成立）；② 中央托管的企业也各发一次；
③ 提醒归「系统」类、点了去「员工与权限」（原来被归成审批类、跳审批页）；④ 超长拆成几条发、每条有长度锁；
⑤ 进销存导入要加密钥匙、每周 AI 小结这两件新行为写进提醒。全部替身（内存缓存库 / 假连接），不发任何真通知。"""
from __future__ import annotations

import re
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest

from poc_pharma.shared import notify_format as nf
from poc_pharma.shared import runtime_flags as rf
from poc_pharma.shared import upgrade_notices as un
from poc_pharma.tests.unit.test_release_1373_supply_upgrade import _DB, _R

ROOT = Path(__file__).resolve().parents[3]
ALL = list(un.NEW_DEFAULTS_1375)
BANNED = re.compile(r"(?i)token|claude|anthropic|openai|gpt|模型|美元|\$")


def _full(hosted: bool = False) -> str:
    return un.new_defaults_text_1375(ALL, hosted=hosted)


# ── ① 文字 ──────────────────────────────────────────────────────────────────────────
def test_按积分的几项不写死数字_并照实说会随配置变() -> None:
    t = _full()
    assert "不到 1 个积分" not in t
    rows = {k: what for k, _n, what, _w in un.NEW_DEFAULTS_1375}
    # 这几项的调用跟着服务方给企业指定的配置走：不许再说「少量积分」这类对贵配置不成立的话
    for k in ("FF_BIZ_FACTS", "FF_DUNNING_AUTO_SEND", "FF_FIELD_MAP_SUGGEST", "FF_BIZ_INSIGHTS"):
        assert "少量积分" not in rows[k] and not re.search(r"不到\s*\d+\s*个?积分", rows[k]), k
        assert "积分" in rows[k], k
    assert un.POINTS_FOOTER_1375 in t and "更高档" in un.POINTS_FOOTER_1375 and "「我的积分」" in un.POINTS_FOOTER_1375
    assert t.rstrip().endswith(un.POINTS_FOOTER_1375)
    assert not BANNED.search(t) and not BANNED.search(_full(hosted=True))   # 客户可见面只许积分口径


def test_两件新行为写进了提醒_与代码事实对得上() -> None:
    t = _full()
    assert "进销存 / 财务软件导出文件的导入" in t and "加密钥匙" in t
    assert "每周一" in t and "AI 同事自动办成多少件事" in t and "「员工与权限」→「AI 工作日志」" in t
    from poc_pharma.shared import ai_worklog, erp_import
    assert "加密钥匙" in erp_import.NO_KEY_MSG
    src = (ROOT / "poc_pharma" / "erp_api.py").read_text(encoding="utf-8")
    assert "status_code=409, detail=ei.NO_KEY_MSG" in src
    import inspect
    wk = inspect.getsource(ai_worklog.push_weekly)
    assert 'audience="all"' in wk and 'if not rep["done"] and not rep["failed"]' in wk
    assert "weekday() == 0" in inspect.getsource(ai_worklog.loop)
    assert "员工与权限 → AI 工作日志" in inspect.getsource(ai_worklog.value_text)
    # 托管的企业不列「这台服务器要配加密钥匙」那一条（钥匙是服务方的事）
    assert "进销存 / 财务软件导出文件的导入" not in _full(hosted=True) and "每周一" in _full(hosted=True)


# ── ④ 长度 ──────────────────────────────────────────────────────────────────────────
def test_全文超过单条上限_拆成几条_每条都在上限内_一个字不丢() -> None:
    import inspect

    from poc_pharma.shared import secretary_outbox
    assert "text[:2000]" in inspect.getsource(secretary_outbox.notify_secretary)   # 通知中心每条按 2000 字截
    assert un.NOTICE_PART_MAX <= 1800
    for hosted in (False, True):
        t = _full(hosted)
        parts = un.notice_parts(t)
        assert len(t) > un.NOTICE_PART_MAX and len(parts) >= 2
        assert all(len(p) <= un.NOTICE_PART_MAX for p in parts), [len(p) for p in parts]
        head, _, body = t.partition("\n")
        got = "\n".join(p.partition("\n")[2] for p in parts)
        assert got == body                                                     # 拼回去 = 原文（没有被截掉的）
        for i, p in enumerate(parts, 1):
            assert p.startswith(head.rstrip("：") + f"（第 {i}/{len(parts)} 部分）：\n")
    for _k, name, _what, _where in un.NEW_DEFAULTS_1375:
        assert sum(f"· {name}：" in p for p in un.notice_parts(_full())) == 1, name


def test_拆条_短的原样_单行超长硬切不丢字() -> None:
    assert un.notice_parts("标题：\n· 一条") == ["标题：\n· 一条"] and un.notice_parts("") == []
    long_line = "· " + "字" * 4000
    parts = un.notice_parts("标题：\n" + long_line, limit=1000)
    assert all(len(p) <= 1000 for p in parts)
    assert "".join(p.partition("\n")[2] for p in parts).replace("\n", "") == long_line


# ── ③ 类别 ──────────────────────────────────────────────────────────────────────────
def test_升级提醒归系统类_去员工与权限_只给老板() -> None:
    texts = [*un.notice_parts(_full()), _full(), un.new_defaults_text_1374(list(un.NEW_DEFAULTS_1374)),
             un.new_defaults_text(list(un.NEW_DEFAULTS)), un.feature_usage_text(list(un.FEATURE_USAGE_ITEMS))]
    for t in texts:
        p = nf.present(t, "system")
        assert (p["kind"], p["target"]) == ("system", "staff"), t[:30]       # 审计复现：原来是 approval / approvals
        assert nf.audience_for(t, "system") == "boss"
    assert "审批" in _full() and "积分" in _full()                           # 正文里确实有会被别的规则抢走的字样
    # 真的审批通知不受影响
    assert nf.present("新审批单 #12｜李伟｜特批返点\n内容：给客户甲返点", "orchestrator")["kind"] == "approval"
    assert nf._kind_target("审批单 #3 老板已批准")[0] == "approval"
    ts = (ROOT / "frontend" / "src" / "notifyFormat.ts").read_text(encoding="utf-8")
    i, j = ts.index('text.startsWith("本次升级")'), ts.index("if (/审批/.test(text))")
    assert i < j and 'return ["system", "staff"]' in ts[i:j]                # 前端同一条规则、同样排在审批规则前面


# ── 发送流程 ────────────────────────────────────────────────────────────────────────
@pytest.fixture
def up(monkeypatch: pytest.MonkeyPatch) -> Any:
    from poc_pharma.shared import secretary_outbox, synthetic, tenant
    r = _R()

    async def _gr() -> _R:
        return r
    monkeypatch.setattr("poc_pharma.shared.webauth._get_redis", _gr)
    for k in rf.TOGGLEABLE:
        monkeypatch.delenv(k, raising=False)
    saved = (dict(rf._CACHE), dict(rf._ECACHE), dict(rf._UPGRADE))
    rf._CACHE.clear()
    rf._ECACHE.clear()
    rf._UPGRADE.clear()
    st: dict[str, Any] = {"multi": False, "db": _DB(), "boss": [], "ent": [], "fake": frozenset()}

    async def _mt() -> bool:
        return bool(st["multi"])

    async def _nb(text: str, *, security: bool) -> bool:
        st["boss"].append(text)
        return True

    async def _ns(text: str, from_agent: str = "team", eid: Any = None, **kw: Any) -> bool:
        st["ent"].append((eid, text, kw))
        return True

    async def _fake(r2: Any = None) -> frozenset[int]:
        return st["fake"]

    @asynccontextmanager
    async def _gc() -> Any:
        yield st["db"]
    monkeypatch.setattr(tenant, "is_multi_tenant", _mt)
    monkeypatch.setattr(un, "_notify_boss", _nb)
    monkeypatch.setattr(secretary_outbox, "notify_secretary", _ns)
    monkeypatch.setattr(synthetic, "eids", _fake)
    monkeypatch.setattr("poc_pharma.db.db_client.get_connection", _gc)
    st["r"] = r
    yield st
    rf._CACHE.clear()
    rf._CACHE.update(saved[0])
    rf._ECACHE.clear()
    rf._ECACHE.update(saved[1])
    rf._UPGRADE.clear()
    rf._UPGRADE.update(saved[2])


async def test_独立部署_拆成几条发_第一部分最后发(up: Any) -> None:
    assert await un.new_defaults_notice_1375() == "sent"
    want = un.notice_parts(_full())
    assert up["boss"] == list(reversed(want)) and len(want) >= 2             # 通知中心最新的在上：第 1 部分排最上面
    assert await un.new_defaults_notice_1375() == "already" and len(up["boss"]) == len(want)
    assert not up["ent"]


class _HostedDB(_DB):
    def __init__(self, eids: list[int]) -> None:
        super().__init__()
        self.eids, self.sql = eids, ""

    async def fetch(self, sql: str, *a: Any) -> list[dict[str, Any]]:
        if "FROM enterprises" in sql:
            self.sql = sql
            return [{"enterprise_id": e} for e in self.eids]
        return await super().fetch(sql, *a)


async def test_托管_每家老板各发一次_按本企业的开关列_不跑的不列(up: Any) -> None:
    """审计复现：原来多租户直接记 skip、一条不发，新后台功能却对托管企业同样默认开、同样扣积分。"""
    up["multi"] = True
    up["db"] = _HostedDB([3, 4, 9])
    up["fake"] = frozenset({9})                                              # 巡检测试 / 演示企业不发
    rf._ECACHE[(4, "FF_BIZ_FACTS")] = False                                  # 企业 4 的老板自己关过事实整理 → 不列
    assert await un.new_defaults_notice_1375() == "hosted:2"
    assert "status='active'" in up["db"].sql and "created_at < NOW() - INTERVAL '1 day'" in up["db"].sql
    by: dict[int, str] = {}
    for eid, text, kw in up["ent"]:
        assert kw.get("audience") == "boss" and kw.get("boss_private") is True
        by[eid] = by.get(eid, "") + text
    assert set(by) == {3, 4} and not up["boss"]
    assert "客户对话事实整理" in by[3] and "客户对话事实整理" not in by[4] and "业务全景" in by[4]
    for t in by.values():
        assert "自动发送催收消息" not in t                                    # 托管环境不发催收邮件 → 不列
        assert "进销存 / 财务软件导出文件的导入" not in t and un.POINTS_FOOTER_1375 in t
    h = up["r"].h[un.DECIDED_KEY]
    assert f"{un.NEW_DEFAULTS_FIELD_1375}:ent:3" in h and f"{un.NEW_DEFAULTS_FIELD_1375}:ent:4" in h
    assert f"{un.NEW_DEFAULTS_FIELD_1375}:ent:9" not in h and un.NEW_DEFAULTS_FIELD_1375 in h
    n = len(up["ent"])
    assert await un.new_defaults_notice_1375() == "already" and len(up["ent"]) == n   # 重启不再发


async def test_托管_以前几版的提醒照旧不发(up: Any) -> None:
    up["multi"] = True
    up["db"] = _HostedDB([3])
    assert await un.new_defaults_notice_1374() == "multi_tenant"
    assert await un.new_defaults_notice() == "multi_tenant"
    assert await un.feature_usage_notice() == "multi_tenant"
    assert not up["ent"] and not up["boss"]


def test_托管不列的开关_写了原因_而且真在提醒表里() -> None:
    listed = {row[0] for row in un.NEW_DEFAULTS_1375}
    assert set(un.HOSTED_NOT_RUNNING_1375) <= listed
    assert all(v.strip() for v in un.HOSTED_NOT_RUNNING_1375.values())
