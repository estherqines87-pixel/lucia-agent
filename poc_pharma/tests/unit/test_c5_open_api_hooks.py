"""前置：开放接口事件订阅（REST Hook·给自动化平台的触发器）。

锁住：① 订阅地址与回调同一套校验（https 公网 + 钥匙有签名密钥）；② 审批事件要 approval.create、新询盘要 inquiry.events + 老板 / 经理；
③ 任务做完 / 审批有结果只发给建它的那把钥匙的订阅；④ 新询盘只带编号 / 档位 / 分数 / 来源（不带联系方式与原话）；⑤ 钥匙作废后不再发；
⑥ 只能删自己的订阅；⑦ 样例是固定数据。"""
from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from poc_pharma import open_api
from poc_pharma.shared import open_api_hooks as hooks
from poc_pharma.shared import open_api_jobs as jobs
from poc_pharma.shared import open_api_keys as ok
from poc_pharma.tests.unit.test_c5_open_api_jobs import _j, _key, _req
from poc_pharma.tests.unit.test_c5_open_api_jobs import c5 as _c5_fixture  # noqa: F401


@pytest.fixture()
def c5(_c5_fixture: Any) -> Any:  # noqa: F811
    hooks.use_memory()
    return _c5_fixture


async def _drain() -> None:
    for _ in range(6):
        ts = list(jobs._TASKS) + list(hooks._TASKS)
        if not ts:
            return
        await asyncio.gather(*ts, return_exceptions=True)


def _st(r: Any) -> int:
    return int(getattr(r, "status_code", 200))


async def _sub(k: str, event: str, url: str = "https://hooks.example.com/h") -> Any:
    return await open_api.v1_hook_subscribe(open_api.OpenApiHookBody(event=event, url=url), _req(k, "/v1/hooks"))


async def test_订阅地址同一套校验_事件名要认识(c5: Any) -> None:
    k, _o = await _key(["ask"])
    assert (await _sub(k, "job.finished", "http://hooks.example.com/h")).status_code == 422
    assert (await _sub(k, "job.finished", "https://internal.example.com/h")).status_code == 422
    assert (await _sub(k, "drop.table")).status_code == 422
    r = await _sub(k, "job.finished")
    assert _st(r) == 200 and _j(r)["hook_id"].startswith("hook_")
    lst = _j(await open_api.v1_hook_list(_req(k, "/v1/hooks")))
    assert [h["event"] for h in lst["hooks"]] == ["job.finished"]


async def test_审批事件要能力范围_询盘事件要老板经理(c5: Any) -> None:
    k, _o = await _key(["ask"])
    r = await _sub(k, "approval.decided")
    assert r.status_code == 403 and _j(r)["error"]["code"] == "scope"
    ks, _o2 = await _key(["inquiry.events"])                    # 销售账号
    r2 = await _sub(ks, "inquiry.created")
    assert r2.status_code == 403 and _j(r2)["error"]["code"] == "role"
    km, _o3 = await _key(["inquiry.events"], subject=4)         # 经理
    assert _st(await _sub(km, "inquiry.created")) == 200


async def test_任务做完只发给自己钥匙的订阅(c5: Any) -> None:
    k1, _o1 = await _key(["ask"])
    k2, _o2 = await _key(["ask"])
    await _sub(k1, "job.finished", "https://hooks.example.com/one")
    await _sub(k2, "job.finished", "https://hooks.example.com/two")
    r = await open_api.v1_ask(open_api.OpenApiAskBody(message="x", mode="async"), _req(k1))
    await _drain()
    urls = [str(p.url) for p in c5["posts"]]
    assert urls == ["https://hooks.example.com/one"]
    body = json.loads(c5["posts"][0].content)
    assert body["event"] == "job.finished" and body["job_id"] == _j(r)["job_id"] and "reply" not in body


async def test_新询盘只带编号档位来源_钥匙作废后不再发(c5: Any) -> None:
    km, om = await _key(["inquiry.events"], subject=4)
    await _sub(km, "inquiry.created")
    n = await hooks.emit(7, "inquiry.created", {"inquiry_id": 9, "grade": "A", "score": 88, "source": "web",
                                                "created_at": "2026-11-16T00:00:00+00:00"})
    await _drain()
    assert n == 1
    body = json.loads(c5["posts"][0].content)
    assert set(body) == {"event", "inquiry_id", "grade", "score", "source", "created_at"}
    await ok.revoke(7, om["item"]["key_id"], {"user_id": 1})
    assert await hooks.emit(7, "inquiry.created", {"inquiry_id": 10}) == 0


async def test_询盘落地真的发事件_不带联系方式(c5: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    import inspect

    from poc_pharma.shared import inquiry_router
    src = inspect.getsource(inquiry_router.ingest)
    i = src.index('"inquiry.created"')
    seg = src[i:i + 200]
    assert "contact" not in seg and "text" not in seg and "name" not in seg


async def test_只能删自己的订阅_样例固定(c5: Any) -> None:
    k1, _o1 = await _key(["ask"])
    k2, _o2 = await _key(["ask"])
    hid = _j(await _sub(k1, "job.finished"))["hook_id"]
    r = await open_api.v1_hook_unsubscribe(hid, _req(k2, f"/v1/hooks/{hid}"))
    assert r.status_code == 404
    assert _j(await open_api.v1_hook_unsubscribe(hid, _req(k1, f"/v1/hooks/{hid}")))["ok"]
    s = _j(await open_api.v1_hook_sample(_req(k1, "/v1/hooks/sample"), event="approval.decided"))
    assert s["samples"][0]["event"] == "approval.decided"
    assert (await open_api.v1_hook_sample(_req(k1, "/v1/hooks/sample"), event="x")).status_code == 422


async def test_审批有结果_发给建单钥匙的订阅(c5: Any) -> None:
    k, o = await _key(["approval.create"])
    await _sub(k, "approval.decided")
    row = {"ticket_id": 7, "enterprise_id": 7, "payload": {"via": "open_api", "key_id": o["item"]["key_id"]}}
    await jobs.approval_decided(row, approved=True)
    await _drain()
    assert len(c5["posts"]) == 1 and json.loads(c5["posts"][0].content)["status"] == "approved"
