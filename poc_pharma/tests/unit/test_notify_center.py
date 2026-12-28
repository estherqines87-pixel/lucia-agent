"""消息通知中心行为锁。

铁律：①历史与 toast 同咽喉（notify_secretary 落账）——drain 取走队列后历史仍在（可回溯的根）；
②已读水位按用户各记各的；③非 boss/manager 端点回空；④客户侧积分提醒阈值=2000（只积分口径）。
"""

from __future__ import annotations

import json

from poc_pharma.shared import secretary_outbox


class _FakeRedis:
    def __init__(self):
        self.kv: dict = {}
        self.lists: dict = {}

    async def get(self, k):
        return self.kv.get(k)

    async def set(self, k, v, nx=False, ex=None):
        if nx and k in self.kv:
            return None
        self.kv[k] = str(v)
        return True

    async def incr(self, k):
        self.kv[k] = str(int(self.kv.get(k, 0)) + 1)
        return int(self.kv[k])

    async def lpush(self, k, v):
        self.lists.setdefault(k, []).insert(0, v)

    async def ltrim(self, k, a, b):
        self.lists[k] = self.lists.get(k, [])[a:b + 1]

    async def lrange(self, k, a, b):
        return self.lists.get(k, [])[a:b + 1]

    async def lrem(self, k, count, v):
        lst = self.lists.get(k, [])
        if v in lst:
            lst.remove(v)
            return 1
        return 0

    async def delete(self, k):
        self.kv.pop(k, None)
        self.lists.pop(k, None)
        return 1

    async def rpop(self, k):
        lst = self.lists.get(k, [])
        return lst.pop() if lst else None


def _wire(monkeypatch):
    fr = _FakeRedis()

    async def _r():
        return fr

    monkeypatch.setattr(secretary_outbox, "_get_redis", _r)

    async def _no_wecom(text, from_agent):
        return None

    monkeypatch.setattr(secretary_outbox, "_push_wecom", _no_wecom)
    return fr


async def test_历史与队列同咽喉_drain后历史仍在(monkeypatch):
    _wire(monkeypatch)
    await secretary_outbox.notify_secretary("出图完成了", "Aria")
    # 队列取走（toast 链路）
    drained = await secretary_outbox.drain_dashboard()
    assert drained and drained[0]["text"] == "出图完成了"
    assert await secretary_outbox.drain_dashboard() == []      # 队列已空
    # 历史仍在（回溯的根）
    hist = await secretary_outbox.center_history()
    assert len(hist) == 1 and hist[0]["text"] == "出图完成了" and hist[0]["from"] == "Aria"
    assert hist[0]["id"] == 1 and hist[0]["ts"] > 0


async def test_历史新在前_有序id(monkeypatch):
    _wire(monkeypatch)
    await secretary_outbox.notify_secretary("第一条", "Nova")
    await secretary_outbox.notify_secretary("第二条", "Iris")
    hist = await secretary_outbox.center_history()
    assert [h["text"] for h in hist] == ["第二条", "第一条"]
    assert hist[0]["id"] > hist[1]["id"]


async def test_已读水位_按用户各记各的(monkeypatch):
    _wire(monkeypatch)
    await secretary_outbox.notify_secretary("待办一条", "Atlas")
    assert await secretary_outbox.center_read_mark(7) == 0      # 没读过
    assert await secretary_outbox.center_mark_read(7) is True
    assert await secretary_outbox.center_read_mark(7) == 1      # 推到最新
    assert await secretary_outbox.center_read_mark(8) == 0      # 别的用户不受影响
    await secretary_outbox.notify_secretary("又来一条", "Atlas2")   # 去重 key 不同
    assert await secretary_outbox.center_read_mark(7) == 1      # 新通知>水位 → 该用户有 1 条未读


async def test_历史写失败_不反噬toast队列(monkeypatch):
    fr = _wire(monkeypatch)

    async def _boom(k):
        raise RuntimeError("seq down")

    monkeypatch.setattr(fr, "incr", _boom)
    await secretary_outbox.notify_secretary("历史挂了", "Nova")   # 不抛
    assert (await secretary_outbox.drain_dashboard())[0]["text"] == "历史挂了"   # 队列照进
    assert await secretary_outbox.center_history() == []


async def test_历史上限_丢最旧(monkeypatch):
    fr = _wire(monkeypatch)
    # 时间戳：ts 要是「现在」——ts=1(1970) 会被 90 天 TTL 剪尾（那是另一条锁 test_timestamps_b）
    _now = secretary_outbox._now_ts()
    fr.lists[secretary_outbox._KEY_LOG] = [
        json.dumps({"id": i, "ts": _now, "from": "x", "text": f"旧{i}"}) for i in range(300, 0, -1)
    ]
    fr.kv[secretary_outbox._KEY_LOG_SEQ] = "300"
    await secretary_outbox.notify_secretary("新来的", "Nova")
    hist = await secretary_outbox.center_history(limit=300)
    assert len(hist) == 300 and hist[0]["text"] == "新来的" and hist[-1]["text"] != "旧1"


async def test_端点_角色门与未读数(monkeypatch):
    _wire(monkeypatch)
    from poc_pharma import dashboard_api
    await secretary_outbox.notify_secretary("只有老板看得见", "Nova")
    boss = {"role": "boss", "user_id": 1}
    got = await dashboard_api.dashboard_notify_center(user=boss)
    assert got["unread"] == 1 and got["items"][0]["text"] == "只有老板看得见"
    assert (await dashboard_api.dashboard_notify_center_read(user=boss))["ok"] is True
    assert (await dashboard_api.dashboard_notify_center(user=boss))["unread"] == 0
    # 员工/未知角色 → 看不到全企业通知（后端已限，前端装不装样子都拿不到）；员工能看到、能标已读「点名给自己的」通知（这里
    # 没有点名给 2 号的 → 空）
    for role in ("sales", "default", None):
        got = await dashboard_api.dashboard_notify_center(user={"role": role, "user_id": 2})
        assert got == {"items": [], "unread": 0}


def test_客户侧积分提醒阈值2000_只积分口径():
    from poc_pharma.shared import points_reminder
    assert points_reminder._levels() == [2000]          # 2026-07-31:低于 2000 就提醒
    msg = points_reminder._message(1800, False)
    assert "积分" in msg and "1,800" in msg
    for word in ("token", "Token", "模型", "Claude", "美元", "$"):
        assert word not in msg                           # 客户可见面只许积分口径


# ── 逐条删 + 清空 ────────────────


async def test_center_delete_按id删一条(monkeypatch):
    r = _FakeRedis()

    async def _r():
        return r

    monkeypatch.setattr(secretary_outbox, "_get_redis", _r)
    for i in (1, 2, 3):
        await r.lpush(secretary_outbox._KEY_LOG, json.dumps({"id": i, "ts": 1000 + i, "text": f"n{i}"}))
    assert await secretary_outbox.center_delete(2) is True
    left = [json.loads(v)["id"] for v in r.lists[secretary_outbox._KEY_LOG]]
    assert left == [3, 1], "只删 id=2 那条，其余保序"
    assert await secretary_outbox.center_delete(99) is False, "不存在的 id 如实 False"


async def test_center_clear_清空历史不动已读水位(monkeypatch):
    r = _FakeRedis()

    async def _r():
        return r

    monkeypatch.setattr(secretary_outbox, "_get_redis", _r)
    await r.lpush(secretary_outbox._KEY_LOG, json.dumps({"id": 1, "ts": 1, "text": "x"}))
    r.kv["notify:center:seq"] = "7"
    assert await secretary_outbox.center_clear() is True
    assert await secretary_outbox.center_history() == []
    assert r.kv["notify:center:seq"] == "7", "自增序号(已读水位基准)不动"
