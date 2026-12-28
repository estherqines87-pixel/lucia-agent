"""三轮审计的回归锁：自测锁语义 + 提速快路不丢活。

这两个坑都是**修复引入的新回归**（修复相互作用），必须钉死：
① 自测：抢不到锁必须诚实回 started=False。曾经无脑回 started=True，而后台任务里抢锁失败的返回值
   无人消费 → 用户看到"已启动"却永远没进度（容器重启后残留长 TTL 锁静默卡人整整 1 小时）。
② 提速快路：只吃**单个干净短句**。含任何句读/连接词的跨域多任务必须交 LLM 拆分——
   曾漏「，、。」→「看下库存，还有客户回访」被整条误派给 client，库存那半**静默没人办**。
"""
from __future__ import annotations

import json

import pytest

from poc_pharma import dashboard_api
from poc_pharma.dashboard_api import _split_tasks
from poc_pharma.shared import kb_self_test as st

from .test_dashboard_multitask import _FakeLLM


async def test_自测_抢不到锁_诚实回未启动(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _no_lock(eid: int | None) -> bool:
        return False

    monkeypatch.setattr(st, "_lock", _no_lock)
    r = await st.start_async("internal", enterprise_id=1)
    assert r.get("started") is False and r.get("note")   # 绝不假装已启动


async def test_自测_锁TTL短_进程死了能自愈() -> None:
    # 锁 TTL 必须短（≤10min）+ 靠心跳续期；长死 TTL 会在 rebuild 后静默卡人整个 TTL
    assert st._LOCK_TTL <= 600
    assert hasattr(st, "_touch_lock")   # 心跳续期存在（任务活着锁就不过期）


@pytest.mark.parametrize("msg,agent", [
    ("产品报价多少", "sales"),
    ("客户跟进情况", "client"),
    ("本月业绩怎么样", "cockpit"),
])
async def test_快路_干净单句_直接派对口worker(msg: str, agent: str) -> None:
    tasks = await _split_tasks(msg, None, stick=None)
    assert tasks == [{"agent": agent, "task": msg}]   # 免掉拆分 LLM 往返


@pytest.mark.parametrize("msg", [
    "看下库存，还有客户回访安排",   # 逗号 + 「还有」：跨域两件事
    "查下库存。安排回访王总",       # 句号：跨域两件事
    "出个报价然后看客户",           # 连接词
    "查报价、看库存",               # 顿号
])
async def test_快路_跨域多任务_必须走LLM拆分(msg: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """含句读/连接词 → 绝不进快路（不被 classify_domain 整条派给单一 worker 而静默丢一半活）。
    注入返回两个任务的假 LLM：若走了 LLM 拆分 → 得到 2 个任务；若被快路误派 → 只有 1 个 worker。
    （不依赖"无 key 回退 orchestrator"——那受模块级 _multi_client_box 缓存污染影响、不可靠。）
    """
    split = json.dumps([{"agent": "cockpit", "task": "看库存"}, {"agent": "client", "task": "回访"}])
    monkeypatch.setattr(dashboard_api, "_multi_client", lambda: _FakeLLM(split))
    tasks = await _split_tasks(msg, None, stick=None)
    assert len(tasks) == 2   # 真的走了 LLM 拆分（快路会在这之前 return 单任务，到不了 LLM）
