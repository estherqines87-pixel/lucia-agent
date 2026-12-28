# ruff: noqa: N802, F811 - 测试名用中文写清楚锁的是什么；夹具从 compute_fakes_b3 导入后作参数（F811 是误报）
"""模板 / 算法记工具版本，工具升级后能解释结果为什么变了。

- 每次计算都把计算环境里的工具版本（代理能力摘要：pandas / numpy / ezdxf … + 代理版本）记进运行记录；
- 存算法时把那次运行的工具版本一起存下；以后跑这个算法时版本不一样 → 告诉同事「工具升级了，结果不同可能和这个有关」；
- 出厂模板另有自己的版本号（compute_templates.Template.version·记进 source_version）。
"""
from __future__ import annotations

import asyncio
import hashlib

import pytest

from poc_pharma.shared import compute_algos as al
from poc_pharma.shared import compute_client as cc
from poc_pharma.shared import compute_insight as ci
from poc_pharma.shared import compute_runs as cr
from poc_pharma.tests.unit.compute_fakes_b3 import cenv, cpipe, go, res  # noqa: F401

INFO = {"ok": True, "v": 1, "agent": "1.1", "libs": {"pandas": "2.2.3", "numpy": "2.1.0", "ezdxf": "1.4.5"},
        "dwg2dxf": "dwg2dxf 0.14"}


def test_工具版本_从代理能力摘要来_拿不到就空():
    assert ci.tool_versions(INFO) == {"pandas": "2.2.3", "numpy": "2.1.0", "ezdxf": "1.4.5", "agent": "1.1",
                                      "dwg2dxf": "dwg2dxf 0.14"}
    assert ci.tool_versions(None) == {} and ci.tool_versions({"ok": True}) == {}


def test_版本差别与人话():
    a = {"pandas": "2.2.3", "numpy": "2.1.0", "agent": "1.1"}
    b = {"pandas": "2.3.0", "numpy": "2.1.0", "agent": "1.2", "pyarrow": "18.0"}
    assert ci.version_diff(a, b) == ["agent 1.1 → 1.2", "pandas 2.2.3 → 2.3.0", "pyarrow（新）18.0"]
    note = ci.version_note(a, b, what="这个算法存的时候")
    assert "pandas 2.2.3 → 2.3.0" in note and "工具升级" in note
    assert ci.version_note(a, dict(a), what="x") == "" and ci.version_note({}, b, what="x") == ""


@pytest.fixture
def info(monkeypatch):
    state = {"val": dict(INFO)}

    async def _info(force=False, timeout=3.0):
        return state["val"]
    monkeypatch.setattr(cc, "info", _info)
    return state


def test_每次计算都把工具版本记进运行记录(cpipe, info):
    cpipe["result"] = res("ok")
    assert go(code="import lucia\nprint(1)")["ok"]
    row = next(iter(cpipe["env"]["mem"].rows.values()))
    assert row["outputs"]["tool_versions"]["pandas"] == "2.2.3" and row["outputs"]["tool_versions"]["agent"] == "1.1"
    info["val"] = None                                                    # 问不到代理 → 不记、不报错
    assert go(code="import lucia\nprint(2)")["ok"]


def test_算法存的时候的版本和现在不同_告诉同事(cpipe, info, monkeypatch):
    from cryptography.fernet import Fernet

    from poc_pharma.shared import field_crypto
    monkeypatch.setenv("CONVO_ENC_KEY", Fernet.generate_key().decode())
    field_crypto._reset_for_test()
    monkeypatch.setattr(al, "_backend", al.MemBackend())
    code = "import lucia\nprint('x')\n"
    rid = cr.new_run_id()
    asyncio.run(cpipe["env"]["mem"].insert(cr.make_row(
        run_id=rid, eid=1, uid=7, agent="cockpit", conv_hash="h", status="ok", purpose="p", code=code,
        code_sha256=hashlib.sha256(code.encode()).hexdigest(), inputs=[],
        outputs={"source": "code", "tool_versions": {"pandas": "2.1.0", "agent": "1.0"}}, static_hits=[],
        rx_context=False, names_available=True, res={"rc": 0})))
    a = asyncio.run(al.save_from_run({"user_id": 7, "role": "boss", "enterprise_id": 1}, rid, "老算法"))
    assert a["tool_versions"] == {"pandas": "2.1.0", "agent": "1.0"}
    cpipe["result"] = res("ok")
    out = go(use=f"algo:{a['id']}")
    note = next(n for n in out["notes"] if "工具" in n)
    assert "pandas 2.1.0 → 2.2.3" in note and "agent 1.0 → 1.1" in note
    info["val"] = {"ok": True, "agent": "1.0", "libs": {"pandas": "2.1.0"}}
    out = go(use=f"algo:{a['id']}")
    assert not any("工具和" in n for n in out["notes"])                   # 一样就不说
