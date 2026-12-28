"""Dashboard 多任务分发 + 附件透传 + 路由别名（一条消息多件事→并行执行→动态显示→汇总）。

钉死的契约：
  1. 花名/角色名双认（修「单聊 Aria 实际全落 Nova」的路由错配）。
  2. 上传载荷消毒：只认 image/document/text 块、条数上限。
  3. 拆任务：短消息快路不进 LLM；LLM 失败回退单任务（绝不丢消息）；locked 强制归一人。
  4. 汇总：LLM 失败回退手工拼接（绝不丢各同事结果）；最终文本过 rx_filter+identity_guard（价格红线纵深）。
  5. /api/dashboard/ask-multi SSE：plan→task_done×N→done 帧序完整；企业隔离与 /ask 同铁律。
"""
from __future__ import annotations

import json

import httpx
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from poc_pharma import dashboard_api

# ---------------- 1. 路由别名 ----------------

def test_agent_url_花名角色名双认():
    urls = dashboard_api._SECRETARY_AGENT_URLS
    assert dashboard_api._agent_url("aria") == urls["sales"]
    assert dashboard_api._agent_url("iris") == urls["client"]
    assert dashboard_api._agent_url("atlas") == urls["cockpit"]
    assert dashboard_api._agent_url("anan") == urls["concierge"]
    assert dashboard_api._agent_url("mi") == urls["secretary"]
    assert dashboard_api._agent_url("sales") == urls["sales"]          # 角色名也认
    assert dashboard_api._agent_url("nova") == urls["orchestrator"]
    assert dashboard_api._agent_url("") == urls["orchestrator"]        # 未指定→Nova
    assert dashboard_api._agent_url("hacker") == urls["orchestrator"]  # 未知→Nova 兜底


# ---------------- 2. 上传载荷消毒 ----------------

def test_clean_upload_payload_只认三类块():
    # 普查#12 后第三个返回值=截断诚实提示（此处没截断→应为空）
    blocks, derived, notes = dashboard_api._clean_upload_payload({
        "content": [
            {"type": "image", "source": {}},
            {"type": "tool_use", "id": "evil"},       # 伪造工具调用块 → 必须丢弃
            {"type": "text", "text": "hi"},
            "not-a-dict",
            {"type": "document", "source": {}},
        ],
        "derived": ["a", "", None, "b"],
    })
    assert [b["type"] for b in blocks] == ["image", "text", "document"]
    assert derived == ["a", "b"]
    assert notes == []   # 没触上限就不该有任何「截断提示」噪音


def test_compose_multimodal_与飞书同构():
    fwd, content = dashboard_api._compose_multimodal("看下这图", [{"type": "image", "source": {}}], ["用户上传图片：x.png。"])
    assert content[-1] == {"type": "text", "text": "看下这图"}   # 用户文字随块喂 LLM
    assert "看下这图" in fwd and "x.png" in fwd                   # 风控/记忆看得到派生文字
    fwd2, content2 = dashboard_api._compose_multimodal("你好", [], [])
    assert fwd2 == "你好" and content2 is None                    # 纯文本零变化


# ---------------- 3. 拆任务 ----------------

async def test_split_tasks_短消息快路不进LLM(monkeypatch):
    def _boom():
        raise AssertionError("短消息不应调 LLM")
    monkeypatch.setattr(dashboard_api, "_multi_client", _boom)
    tasks = await dashboard_api._split_tasks("你好", None)
    assert tasks == [{"agent": "orchestrator", "task": "你好"}]
    tasks = await dashboard_api._split_tasks("出个报价", "sales")
    assert tasks == [{"agent": "sales", "task": "出个报价"}]


class _FakeMsg:
    def __init__(self, text: str):
        class _B:
            pass
        b = _B()
        b.text = text
        self.content = [b]


class _FakeLLM:
    def __init__(self, text: str):
        self._text = text

        class _Messages:
            def __init__(self, outer):
                self._outer = outer

            async def create(self, **kw):
                return _FakeMsg(self._outer._text)
        self.messages = _Messages(self)


async def test_split_tasks_解析过滤与locked(monkeypatch):
    raw = json.dumps([
        {"agent": "sales", "task": "给宝丰出报价"},
        {"agent": "外星人", "task": "должен быть отброшен"},   # 未知 agent → 丢弃
        {"agent": "atlas", "task": "看本月经营"},                 # 花名也认 → cockpit
    ], ensure_ascii=False)
    monkeypatch.setattr(dashboard_api, "_multi_client", lambda: _FakeLLM(raw))
    tasks = await dashboard_api._split_tasks("给宝丰出报价，然后看本月经营", None)
    assert tasks == [{"agent": "sales", "task": "给宝丰出报价"},
                     {"agent": "cockpit", "task": "看本月经营"}]
    # locked：所有任务强制归一人（单聊 Aria 时绝不外派）
    tasks = await dashboard_api._split_tasks("给宝丰出报价，然后看本月经营", "sales")
    assert all(t["agent"] == "sales" for t in tasks)


async def test_split_tasks_LLM挂了回退单任务(monkeypatch):
    def _boom():
        raise RuntimeError("api down")
    monkeypatch.setattr(dashboard_api, "_multi_client", _boom)
    tasks = await dashboard_api._split_tasks("给宝丰出报价，然后看本月经营，再写个话术", None)
    assert tasks == [{"agent": "orchestrator", "task": "给宝丰出报价，然后看本月经营，再写个话术"}]


# ---------------- 3b. 会话粘性（修「答'优品'被当成新查询」）----------------

async def test_粘性时短消息不走快路_续轮原话直达(monkeypatch):
    # 上一轮 Aria 在等答复：短回复「优品」必须让 LLM 带语境判定；判定续轮后 task 强制原话
    # （反问回放 is_answer_to/resolve_selection 按原话匹配，LLM 改写会破坏它）
    monkeypatch.setattr(dashboard_api, "_multi_client",
                        lambda: _FakeLLM('[{"agent":"sales","task":"用户选择了优品款的维生素C片"}]'))
    tasks = await dashboard_api._split_tasks("优品", None, stick="sales")
    assert tasks == [{"agent": "sales", "task": "优品"}]   # 原话，不是 LLM 改写


async def test_粘性时LLM挂了_回退给粘性同事(monkeypatch):
    def _boom():
        raise RuntimeError("api down")
    monkeypatch.setattr(dashboard_api, "_multi_client", _boom)
    tasks = await dashboard_api._split_tasks("1", None, stick="sales")
    assert tasks == [{"agent": "sales", "task": "1"}]      # 绝不落回 Nova 丢语境


async def test_粘性时新意图仍可派别人(monkeypatch):
    monkeypatch.setattr(dashboard_api, "_multi_client",
                        lambda: _FakeLLM('[{"agent":"cockpit","task":"看下本月经营情况"}]'))
    tasks = await dashboard_api._split_tasks("看下本月经营情况", None, stick="sales")
    assert tasks == [{"agent": "cockpit", "task": "看下本月经营情况"}]   # 全新的事→对口同事


class _FakeStickRedis:
    def __init__(self):
        self.store: dict = {}

    async def get(self, k):
        return self.store.get(k)

    async def set(self, k, v, ex=None):
        self.store[k] = v

    async def delete(self, k):
        self.store.pop(k, None)


async def test_ask_multi_单任务记粘性_多任务清粘性(api_app, monkeypatch, _pass_gates):
    fake_r = _FakeStickRedis()

    async def _r():
        return fake_r
    monkeypatch.setattr(dashboard_api, "_stick_r", _r)
    captured: list[dict] = []
    _fake_worker(monkeypatch, captured)
    transport = ASGITransport(app=api_app)

    # 第一轮：单任务（快路）→ 记粘性。提速快路：单一销售域「出个报价」直接派 sales（原来短消息回退 orchestrator；现在关键词
    # 命中 → 直接对口 worker，省一次 Nova 路由）。
    async with AsyncClient(transport=transport, base_url="http://t") as ac:
        await ac.post("/api/dashboard/ask-multi", json={"message": "出个报价"},
                      headers={"X-Session-Token": "TOK"})
    assert fake_r.store.get("dashstick:dash:7:3:main") == "sales"

    # 第二轮：多任务 → 清粘性（归属模糊防误粘）
    split = json.dumps([{"agent": "sales", "task": "报价"}, {"agent": "cockpit", "task": "经营"}])
    monkeypatch.setattr(dashboard_api, "_multi_client", lambda: _FakeLLM(split))
    async with AsyncClient(transport=transport, base_url="http://t") as ac:
        await ac.post("/api/dashboard/ask-multi", json={"message": "出个报价，然后看经营"},
                      headers={"X-Session-Token": "TOK"})
    assert "dashstick:dash:7:3:main" not in fake_r.store


async def test_ask_multi_done帧带应答人(api_app, monkeypatch, _pass_gates):
    fake_r = _FakeStickRedis()
    fake_r.store["dashstick:dash:7:3:main"] = "sales"      # 上一轮 Aria 在等答复

    async def _r():
        return fake_r
    monkeypatch.setattr(dashboard_api, "_stick_r", _r)
    captured: list[dict] = []
    _fake_worker(monkeypatch, captured)
    monkeypatch.setattr(dashboard_api, "_multi_client",
                        lambda: _FakeLLM('[{"agent":"sales","task":"优品"}]'))
    transport = ASGITransport(app=api_app)
    async with AsyncClient(transport=transport, base_url="http://t") as ac:
        r = await ac.post("/api/dashboard/ask-multi", json={"message": "优品"},
                          headers={"X-Session-Token": "TOK"})
    done = next(f for f in _frames(r.text) if f.get("done"))
    assert done["k"] == "aria" and done["name"] == "Aria"   # 前端归属到 Aria 头像
    assert captured[0]["url"] == dashboard_api._SECRETARY_AGENT_URLS["sales"]
    assert captured[0]["message"] == "优品"                  # 原话直达（保反问回放）


# ---------------- 4. 汇总 ----------------

async def test_aggregate_LLM挂了回退拼接_绝不丢结果(monkeypatch):
    def _boom():
        raise RuntimeError("api down")
    monkeypatch.setattr(dashboard_api, "_multi_client", _boom)
    items = [{"name": "Aria", "task": "报价", "reply": "报价单已出 ¥1200"},
             {"name": "Atlas", "task": "经营", "reply": "本月成交 8 单"}]
    text = await dashboard_api._aggregate_replies("交办", items)
    assert "报价单已出" in text and "本月成交 8 单" in text


async def test_aggregate_汇总过价格红线纵深(monkeypatch):
    # worker 回复带处方药合规话术=该轮已判定 Rx 场景；汇总模型若「加戏」编出价格 → 兜底拦截
    monkeypatch.setattr(dashboard_api, "_multi_client",
                        lambda: _FakeLLM("都办好了。阿莫西林胶囊 协议价：¥25.00/盒"))
    items = [{"name": "Aria", "task": "报价",
              "reply": "该查询涉及处方药/管控品类。依规不可向非医疗机构提供价格或报价。"}]
    text = await dashboard_api._aggregate_replies("交办", items)
    assert "25.00" not in text   # 价格红线：任何路径不出 Rx 价


async def test_aggregate_非Rx场景价格不误伤(monkeypatch):
    # OTC 正常报价:汇总保留价格（filter 只在 Rx 场景动手，不误伤）
    monkeypatch.setattr(dashboard_api, "_multi_client",
                        lambda: _FakeLLM("都办好了。维生素C 报价 ¥12.00/瓶，已出单。"))
    items = [{"name": "Aria", "task": "报价", "reply": "维生素C 报价单已出，¥12.00/瓶"}]
    text = await dashboard_api._aggregate_replies("交办", items)
    assert "12.00" in text


# ---------------- 5. SSE 端点全链路 ----------------

@pytest.fixture
def api_app():
    app = FastAPI()
    app.include_router(dashboard_api.router)
    return app


@pytest.fixture
def _pass_gates(monkeypatch):
    async def _active(eid):
        return True
    monkeypatch.setattr(dashboard_api.webauth, "enterprise_active", _active)
    import poc_pharma.shared.instance_gate as ig
    monkeypatch.setattr(ig, "is_suspended", lambda: False)
    async def fake_get_session(tok):
        return {"role": "boss", "enterprise_id": 7, "user_id": 3, "open_id": "o7"}
    monkeypatch.setattr(dashboard_api.webauth, "get_session", fake_get_session)


def _fake_worker(monkeypatch, captured: list[dict]):
    class FakeResp:
        status_code = 200

        def json(self):
            return {"reply": "办好了", "attachments": [{"name": "a.png", "mime": "image/png", "b64": "x"}]}

    class FakeClient:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, json=None):
            captured.append({"url": url, **(json or {})})
            return FakeResp()

    monkeypatch.setattr(httpx, "AsyncClient", FakeClient)


def _frames(text: str) -> list[dict]:
    return [json.loads(ln[6:]) for ln in text.split("\n") if ln.startswith("data: ")]


async def test_ask_multi_多任务_帧序完整_并行汇总(api_app, monkeypatch, _pass_gates):
    captured: list[dict] = []
    _fake_worker(monkeypatch, captured)
    split = json.dumps([{"agent": "sales", "task": "出报价"}, {"agent": "cockpit", "task": "看经营"}], ensure_ascii=False)
    # 第一次调 LLM=拆任务，第二次=汇总
    calls = {"n": 0}

    def _client():
        calls["n"] += 1
        return _FakeLLM(split if calls["n"] == 1 else "汇总：都办好了")
    monkeypatch.setattr(dashboard_api, "_multi_client", _client)

    transport = ASGITransport(app=api_app)
    async with AsyncClient(transport=transport, base_url="http://t") as ac:
        r = await ac.post("/api/dashboard/ask-multi", json={"message": "出个报价，然后看经营情况"},
                          headers={"X-Session-Token": "TOK"})
    assert r.status_code == 200
    fr = _frames(r.text)
    plan = next(f for f in fr if "plan" in f)
    assert [p["agent"] for p in plan["plan"]] == ["sales", "cockpit"]
    assert plan["plan"][0]["k"] == "aria" and plan["plan"][1]["name"] == "Atlas"   # 前端头像 key + 花名
    assert sum(1 for f in fr if "task_done" in f) == 2
    done = next(f for f in fr if f.get("done"))
    assert "汇总" in done["reply"]
    assert len(done["attachments"]) == 2                       # 两个任务的产物都带回
    # 两个任务分别打到对口 worker，chat_id 服务端派生
    assert {c["url"] for c in captured} == {dashboard_api._SECRETARY_AGENT_URLS["sales"],
                                            dashboard_api._SECRETARY_AGENT_URLS["cockpit"]}
    assert all(c["chat_id"] == "dash:7:3:main" for c in captured)


async def test_ask_multi_单任务_直答不汇总(api_app, monkeypatch, _pass_gates):
    captured: list[dict] = []
    _fake_worker(monkeypatch, captured)

    def _boom():
        raise AssertionError("单任务(快路)不应调 LLM")
    monkeypatch.setattr(dashboard_api, "_multi_client", _boom)
    transport = ASGITransport(app=api_app)
    async with AsyncClient(transport=transport, base_url="http://t") as ac:
        r = await ac.post("/api/dashboard/ask-multi", json={"message": "你好", "agent": "aria"},
                          headers={"X-Session-Token": "TOK"})
    fr = _frames(r.text)
    done = next(f for f in fr if f.get("done"))
    assert done["reply"] == "办好了"                            # 原样直答，零多余 LLM 调用
    assert captured[0]["url"] == dashboard_api._SECRETARY_AGENT_URLS["sales"]   # 花名路由已修


async def test_ask_multi_带附件不拆任务_content透传(api_app, monkeypatch, _pass_gates):
    captured: list[dict] = []
    _fake_worker(monkeypatch, captured)

    def _boom():
        raise AssertionError("带附件不应调拆分 LLM")
    monkeypatch.setattr(dashboard_api, "_multi_client", _boom)
    transport = ASGITransport(app=api_app)
    async with AsyncClient(transport=transport, base_url="http://t") as ac:
        r = await ac.post("/api/dashboard/ask-multi",
                          json={"message": "看下这张图，然后分析一下，再给建议",
                                "content": [{"type": "image", "source": {"type": "base64"}}],
                                "derived": ["用户上传图片：x.png。"]},
                          headers={"X-Session-Token": "TOK"})
    fr = _frames(r.text)
    assert len(next(f for f in fr if "plan" in f)["plan"]) == 1
    fwd = captured[0]
    assert fwd["content"][-1]["text"].startswith("看下这张图")   # 块+用户文字喂 LLM
    assert "x.png" in fwd["message"]                             # 派生文字进 message（风控看得到）


async def test_ask_multi_无企业归属_403(api_app, monkeypatch):
    async def _active(eid):
        return True
    monkeypatch.setattr(dashboard_api.webauth, "enterprise_active", _active)
    import poc_pharma.shared.instance_gate as ig
    monkeypatch.setattr(ig, "is_suspended", lambda: False)
    async def fake_get_session(tok):
        return {"role": "boss", "enterprise_id": None, "user_id": 5}
    monkeypatch.setattr(dashboard_api.webauth, "get_session", fake_get_session)
    transport = ASGITransport(app=api_app)
    async with AsyncClient(transport=transport, base_url="http://t") as ac:
        r = await ac.post("/api/dashboard/ask-multi", json={"message": "hi"},
                          headers={"X-Session-Token": "TOK"})
    assert r.status_code == 403
