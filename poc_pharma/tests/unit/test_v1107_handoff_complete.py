# ruff: noqa: N802  （中文测试名里有 R1 / VIP / Ann 等大小写混排·与同类测试文件同口径）
"""转派交代完整 + Nova 能自己答行为锁。

对话中枢传 DWG 问「天花灯具布置图里有多少个 R1」——读取结果（一层 144、二层 54、全图 199）在 Nova 的消息里是全的，转派
只交了 Nova 改写的一句 task，专员答「只读取到一层」，Nova 照抄；同事还许诺「重新上传并注明要坐标，我按该口径再读」。

锁住：
A. run_route 给对内专员 = 原生块 + 「转派材料」块（本轮原话与附件读取内容 + 对话前情）+ task 块；材料不拼进 task；
   专员风控只判 task（材料里有「返点」不拦、task 里有照拦）；核销放行仍只认 task；Ann 不带材料；材料真到模型眼前。
E. 对话前情：默认 6 轮 / 单条 1200 / 总 6000（env 可调）、超了先丢最早的、块列表取文字、**不再删含敏感词的行**。
B. 读图结果写明边界（CAD / 电路板 / 原理图 / Gerber / STEP / IGES / 网格）。
C. 规则块：转述前核对（Nova）/ 交回前核对（被转派的同事）。
D. Nova 首调 auto：答案在眼前直接答；查价 / 客户 / 经营 / 报价 / 改数据、受管制品类、风控、回答里有价格或「已办成」
   → 首调没派工就丢弃、以 any 重调一次（同一份思考设置）；NOVA_FORCE_ROUTE=1 回原样。
全部用假客户端，不调任何真接口。
"""
from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from poc_pharma.shared import approval_gate as ag
from poc_pharma.shared import handoff_context as hc
from poc_pharma.shared import route_guard, runtime_flags


@pytest.fixture(autouse=True)
def _nova_legacy_path(monkeypatch: pytest.MonkeyPatch) -> None:
    """默认「首调前判必须交同事」+「单派答完直接交」（锁在 test_v1108_nova_fewer_calls）；本文件锁的是 Nova 汇总轮 / 事后兜底
    那条路（多步派工与开关关掉时仍走它）→ 这里固定走老路。"""
    monkeypatch.setenv("NOVA_PASSTHROUGH", "0")
    monkeypatch.setenv("NOVA_PRECHECK_ROUTE", "0")

APPROVED = "给华东代理商安排 3 个点的返点，本月执行"


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch) -> None:
    for k in ("FF_CHAT_MEMORY", "FF_CONVO_ARCHIVE", "FF_MEMORY_CONTEXT", "FF_MEMORY_ROUTER",
              "FF_SEMCACHE", "FF_AUTO_MEMORY", "FF_CLOCK_CONTEXT"):
        monkeypatch.setenv(k, "0")
    monkeypatch.setenv("FF_HANDOFF_CONTEXT", "1")
    monkeypatch.setenv("FF_THINKING", "0")
    monkeypatch.setenv("APPROVAL_GATE", "0")
    for k in ("TYPESAFE_API_KEY", "SOUL_REMOTE_URL", "NOVA_PARALLEL_ROUTES", "NOVA_FORCE_ROUTE",
              "HANDOFF_CONTEXT_TURNS", "HANDOFF_CONTEXT_CLIP", "HANDOFF_CONTEXT_TOTAL", "HANDOFF_MATERIAL_MAX",
              "AGENT_MAX_TOKENS", "THINKING_EFFORT", "THINKING_CALL_TIMEOUT"):
        monkeypatch.delenv(k, raising=False)
    runtime_flags._CACHE.pop("FF_THINKING", None)
    for key in [k for k in runtime_flags._ECACHE if k[1] == "FF_THINKING"]:
        runtime_flags._ECACHE.pop(key, None)
    from poc_pharma.shared import judge_slots
    monkeypatch.setattr(judge_slots, "risk_escalate", AsyncMock(return_value=(False, "")))
    monkeypatch.setattr(ag, "consume_approved", AsyncMock(return_value=None))


def _hist(monkeypatch: pytest.MonkeyPatch, items: list[dict[str, Any]]) -> None:
    async def _fake(agent: str, chat_id: str | None) -> list[dict[str, Any]]:
        return items
    import poc_pharma.shared.chat_memory as cm
    monkeypatch.setattr(cm, "get_history", _fake)


def _cad_text() -> str:
    from poc_pharma.shared import cad_text
    s = {"format": "dwg", "release": "AutoCAD 2018", "layers": 12,
         "views": [{"layout": "布局1", "index": 1, "title": "一层天花灯具布置图", "labels": [["R1", 144]]},
                   {"layout": "布局1", "index": 2, "title": "二层天花灯具布置图", "labels": [["R1", 54]]}],
         "model": {"labels": [["R1", 199]]}}
    return cad_text.render(s, "天花灯具布置图.dwg")


def _dwg_message() -> str:
    return ("天花灯具布置图里有多少个 R1\n\n用户上传文件「天花灯具布置图.dwg」，请阅读后把要点、关键信息和你的分析"
            "清楚地讲给我。内容如下：\n" + _cad_text())


class _Rec:
    """假专员：记下收到的 task / content_blocks / clarify / 当时的放行标记。"""

    def __init__(self) -> None:
        self.seen: list[dict[str, Any]] = []

    async def ask(self, task: str, clarify: bool = True, content_blocks: Any = None, **_kw: Any) -> str:
        self.seen.append({"task": task, "blocks": content_blocks, "clarify": clarify,
                          "cleared": ag._DISPATCH_CLEARED.get(), "cleared_task": ag.dispatch_cleared(task)})
        return "办好了"

    async def ask_internal(self, task: str, **_kw: Any) -> str:
        self.seen.append({"task": task, "blocks": None, "internal": True})
        return "办好了"


def _llm(text: str = "看到了，这是回复") -> AsyncMock:
    client = AsyncMock()
    resp = MagicMock()
    resp.stop_reason = "end_turn"
    blk = MagicMock()
    blk.type = "text"
    blk.text = text
    resp.content = [blk]
    resp.usage = None
    client.messages.create = AsyncMock(return_value=resp)
    return client


# ═════════════ A. 转派材料 ═════════════
async def test_专员收到原话_附件读取内容_前情_且task没被拼长(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.agents.orchestrator import tool_runner as tr
    _hist(monkeypatch, [{"role": "user", "content": "上周那份图纸你先别管"},
                        {"role": "assistant", "content": "好的，先放着"}])
    w = _Rec()
    msg = _dwg_message()
    out = await tr.run_route("route_to_atlas", {"task": "数一下天花图里 R1 有多少个"}, {"atlas": w},
                             chat_id="dash:1:2:abc", user_message=msg)
    assert out["ok"] is True
    got = w.seen[0]
    blocks = got["blocks"]
    assert [b["type"] for b in blocks] == ["text", "text"]          # 材料块 + task 块（没有原生块）
    material, task_blk = blocks[0]["text"], blocks[1]["text"]
    assert "【转派材料" in material and "【本轮用户原话与附件读取内容】" in material
    assert "天花灯具布置图里有多少个 R1" in material                     # 原话
    assert "一层天花灯具布置图" in material and "R1 144" in material and "R1 54" in material and "R1 199" in material
    assert "【对话前情" in material and "上周那份图纸你先别管" in material
    # task 原样 + 回执要求，材料一个字都没拼进去
    core = "数一下天花图里 R1 有多少个"
    assert got["task"].startswith(core + "\n\n【回执要求】")
    assert "转派材料" not in got["task"] and "R1 144" not in got["task"] and "上周那份图纸" not in got["task"]
    assert task_blk == got["task"]


async def test_有原生块时_顺序是原生块_材料_task(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.agents.orchestrator import tool_runner as tr
    _hist(monkeypatch, [])
    img = {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "QUJD"}}
    w = _Rec()
    await tr.run_route("route_to_aria", {"task": "看这产品图报个价"}, {"aria": w},
                       content_blocks=[img], user_message="这个多少钱\n\n用户上传图片：a.png。")
    blocks = w.seen[0]["blocks"]
    assert blocks[0] == img and "这个多少钱" in blocks[1]["text"] and blocks[2]["text"] == w.seen[0]["task"]
    assert w.seen[0]["clarify"] is False                             # Aria 走全链路仍关自带澄清


async def test_没有原话没有前情没有媒体_不传块_行为不变(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.agents.orchestrator import tool_runner as tr
    w = _Rec()
    await tr.run_route("route_to_aria", {"task": "查维C价格"}, {"aria": w})
    assert w.seen[0]["blocks"] is None


async def test_Ann_不带材料_task原样(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.agents.orchestrator import tool_runner as tr
    _hist(monkeypatch, [{"role": "user", "content": "前情里的话"}])
    w = _Rec()
    await tr.run_route("route_to_concierge", {"task": "客服今天怎么样"}, {"concierge": w},
                       chat_id="dash:1:2:abc", user_message=_dwg_message())
    assert w.seen[0] == {"task": "客服今天怎么样", "blocks": None, "internal": True}


@pytest.mark.parametrize("cls_path,tool,task", [
    ("poc_pharma.agents.sales.agent.PharmaSalesAgent", "route_to_aria", "帮我看看这张图纸讲了什么"),
    ("poc_pharma.agents.client.agent.PharmaClientAgent", "route_to_iris", "帮我看看这张图纸讲了什么"),
    ("poc_pharma.agents.cockpit.agent.PharmaCockpitAgent", "route_to_atlas", "帮我看看这张图纸讲了什么"),
])
async def test_真专员_有块就把材料与task一起喂给模型(monkeypatch: pytest.MonkeyPatch, cls_path: str,
                                         tool: str, task: str) -> None:
    import importlib

    from poc_pharma.agents.orchestrator import tool_runner as tr
    mod, cls = cls_path.rsplit(".", 1)
    llm = _llm()
    agent = getattr(importlib.import_module(mod), cls)(llm)
    key = tr.ROUTE_MAP[tool]
    out = await tr.run_route(tool, {"task": task}, {key: agent}, user_message=_dwg_message())
    assert out["ok"] is True and out["reply"] == "看到了，这是回复"
    sent = llm.messages.create.call_args_list[0].kwargs["messages"][0]["content"]
    assert isinstance(sent, list) and len(sent) == 2
    assert "R1 144" in sent[0]["text"] and sent[1]["text"].startswith(task)


async def test_专员风控只判task_材料里有返点不拦() -> None:
    from poc_pharma.agents.orchestrator import tool_runner as tr
    from poc_pharma.agents.sales.agent import PharmaSalesAgent
    llm = _llm()
    out = await tr.run_route("route_to_aria", {"task": "把这张图纸的要点讲一下"}, {"aria": PharmaSalesAgent(llm)},
                             user_message=f"{APPROVED}\n\n另外看看这张图纸")
    assert out["reply"] == "看到了，这是回复"
    llm.messages.create.assert_called()                              # 材料里的「返点」没触发二次风控


async def test_专员风控只判task_task里有返点照拦() -> None:
    from poc_pharma.agents.orchestrator import tool_runner as tr
    from poc_pharma.agents.sales.agent import PharmaSalesAgent
    llm = _llm()
    out = await tr.run_route("route_to_aria", {"task": APPROVED}, {"aria": PharmaSalesAgent(llm)},
                             user_message="随便一句")
    assert "审批" in out["reply"]
    llm.messages.create.assert_not_called()


async def test_核销放行仍只认task_材料里有批过的原话也不放() -> None:
    """材料里出现老板批过的那句，不等于核销过：没经 Nova 核销（approval_cleared=False）→ task 照拦。"""
    from poc_pharma.agents.orchestrator import tool_runner as tr
    from poc_pharma.agents.sales.agent import PharmaSalesAgent
    llm = _llm()
    out = await tr.run_route("route_to_aria", {"task": APPROVED}, {"aria": PharmaSalesAgent(llm)},
                             user_message=APPROVED)
    assert "审批" in out["reply"]
    llm.messages.create.assert_not_called()


async def test_核销放行仍只认task_Nova核销过的那句照放() -> None:
    from poc_pharma.agents.orchestrator import tool_runner as tr
    from poc_pharma.agents.sales.agent import PharmaSalesAgent
    llm = _llm()
    out = await tr.run_route("route_to_aria", {"task": APPROVED}, {"aria": PharmaSalesAgent(llm)},
                             user_message=f"老板批了：{APPROVED}", approval_cleared=True)
    assert out["reply"] == "看到了，这是回复"
    w = _Rec()
    await tr.run_route("route_to_aria", {"task": APPROVED}, {"aria": w},
                       user_message="材料里随便写点别的", approval_cleared=True)
    assert w.seen[0]["cleared"] == APPROVED and w.seen[0]["cleared_task"] is True   # 放行标记 = task 原句（不含材料）
    assert ag._DISPATCH_CLEARED.get() == ""                         # 派完即清


async def test_原话超长_截到上限并写明() -> None:
    long = "甲" * 90000
    txt = hc.material_text(long)
    assert "甲" * 80000 in txt and "甲" * 80001 not in txt
    assert "共 90000 字，这里只带了前 80000 字" in txt


def test_材料两样都没有_空串() -> None:
    assert hc.material_text(None, "") == "" and hc.material_text("   ", "") == ""


async def test_Nova把整条消息交给转派(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.agents.orchestrator import agent as nova_mod
    monkeypatch.setattr(nova_mod, "query_product", AsyncMock(return_value={"needs_clarification": False}))
    rr = AsyncMock(return_value={"ok": True, "reply": "一层 144、二层 54、全图 199"})
    monkeypatch.setattr(nova_mod, "run_route", rr)
    rec = _Client([_tool_resp("route_to_atlas", {"task": "数 R1"}), _text_resp("一层 144、二层 54、全图 199")])
    msg = _dwg_message()
    await nova_mod.PharmaOrchestratorAgent(rec)._ask_once(msg, session_id="dash:1:2:abc")
    assert rr.call_args.kwargs["user_message"] == msg


# ═════════════ E. 对话前情 ═════════════
async def test_前情默认6轮_单条1200_不删敏感行_块列表取文字(monkeypatch: pytest.MonkeyPatch) -> None:
    hist: list[dict[str, Any]] = []
    for i in range(10):
        hist.append({"role": "user", "content": f"第{i}问" + ("长" * 1500 if i == 9 else "")})
        hist.append({"role": "assistant", "content": f"第{i}答"})
    hist[-1] = {"role": "assistant", "content": [{"type": "text", "text": "第9答·给专员回扣的事别提",
                                                  "cache_control": {"type": "ephemeral"}}]}
    _hist(monkeypatch, hist)
    pack = await hc.context_pack("dash:1:2:abc")
    assert "第3问" not in pack and "第4问" in pack                    # 最近 6 轮 = 12 条
    assert "第9问" + "长" * 1197 + "……" in pack and "只带了前 1200 字" in pack   # 单条连同「第9问」共 1200 字
    assert "回扣" in pack and "cache_control" not in pack            # 敏感行照带；块列表只取文字


async def test_前情超总长_先丢最早的_env可调(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HANDOFF_CONTEXT_TOTAL", "300")
    monkeypatch.setenv("HANDOFF_CONTEXT_TURNS", "2")
    _hist(monkeypatch, [{"role": "user", "content": "最早" + "a" * 200},
                        {"role": "assistant", "content": "中间" + "b" * 200},
                        {"role": "user", "content": "最近" + "c" * 50}])
    pack = await hc.context_pack("dash:1:2:abc")
    assert "最近" in pack and "最早" not in pack and "更早的" in pack
    assert len(pack) < 400


async def test_前情开关关了_只带本轮原话(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.agents.orchestrator import tool_runner as tr
    monkeypatch.setenv("FF_HANDOFF_CONTEXT", "0")
    _hist(monkeypatch, [{"role": "user", "content": "前情里的话"}])
    w = _Rec()
    await tr.run_route("route_to_atlas", {"task": "数 R1"}, {"atlas": w}, chat_id="dash:1:2:abc",
                       user_message="原话在这")
    material = w.seen[0]["blocks"][0]["text"]
    assert "原话在这" in material and "前情里的话" not in material


# ═════════════ B. 读图结果写明边界 ═════════════
def test_CAD读取结果写明没有坐标_重传也一样_要导出坐标表() -> None:
    t = _cad_text()
    head = t.split("\n一、", 1)[0]                                    # 开头的口径段里
    assert "没有每个标注的坐标" in head and "也没有它属于哪个房间" in head
    assert "重新上传读出来也一样" in head and "导出坐标表" in head


@pytest.mark.parametrize("fn,s,needle", [
    ("pcb_text.render_board", {"doc": "board"}, "没有每个元件的坐标"),
    ("pcb_text.render_board", {"doc": "schematic"}, "没有每个符号在图上的位置"),
    ("pcb_text.render_gerber", {}, "没有每个孔 / 焊盘的坐标"),
    ("mech_text.render_step", {}, "没有每个零件实例的摆放坐标"),
    ("mech_text.render_iges", {}, "没有每个实体的坐标"),
    ("mech_text.render_mesh", {}, "没有每个物体的摆放坐标"),
])
def test_其它工程文件读取结果也写明边界(fn: str, s: dict[str, Any], needle: str) -> None:
    import importlib
    mod, name = fn.split(".")
    t = getattr(importlib.import_module(f"poc_pharma.shared.{mod}"), name)(s, "x")
    head = t.split("\n一、", 1)[0]
    assert needle in head and "重新上传读出来也一样" in head


# ═════════════ D. Nova 能自己答 ═════════════
def _snap(kw: dict[str, Any]) -> dict[str, Any]:
    return json.loads(json.dumps(kw, ensure_ascii=False, default=lambda o: dict(vars(o))))


def _text_resp(t: str) -> SimpleNamespace:
    return SimpleNamespace(content=[SimpleNamespace(type="text", text=t)], stop_reason="end_turn", usage=None,
                           model="m")


def _tool_resp(name: str, inp: dict[str, Any]) -> SimpleNamespace:
    return SimpleNamespace(content=[SimpleNamespace(type="tool_use", id="tu_1", name=name, input=inp)],
                           stop_reason="tool_use", usage=None, model="m")


class _Client:
    def __init__(self, script: list[Any]) -> None:
        self.script, self.calls = list(script), []
        self.messages = self

    async def create(self, **kw: Any) -> Any:
        self.calls.append(_snap(kw))
        return self.script.pop(0) if self.script else _text_resp("好的")


async def _nova(monkeypatch: pytest.MonkeyPatch, message: str, script: list[Any]) -> tuple[_Client, str, AsyncMock]:
    from poc_pharma.agents.orchestrator import agent as nova_mod
    from poc_pharma.shared import clock_context
    monkeypatch.setattr(nova_mod, "query_product", AsyncMock(return_value={"needs_clarification": False}))
    rr = AsyncMock(return_value={"ok": True, "reply": "同事：查到了"})
    monkeypatch.setattr(nova_mod, "run_route", rr)
    monkeypatch.setattr(clock_context, "context_text", lambda: "【当前时间】冻结")
    rec = _Client(script)
    reply = await nova_mod.PharmaOrchestratorAgent(rec)._ask_once(message, session_id="dash:1:2:abc")
    return rec, reply, rr


async def test_图纸R1_附件材料在眼前_Nova直接答_只调一次(monkeypatch: pytest.MonkeyPatch) -> None:
    ans = "一层 144 处、二层 54 处，全图合计 199 处（按标注文字数，请核对）。"
    rec, reply, rr = await _nova(monkeypatch, _dwg_message(), [_text_resp(ans)])
    assert len(rec.calls) == 1 and rec.calls[0]["tool_choice"] == {"type": "auto"}
    assert rec.calls[0]["max_tokens"] == 2048
    assert reply == ans and rr.call_count == 0
    assert route_guard.must_route(_dwg_message(), None, ans) == ""


@pytest.mark.parametrize("q", ["感冒灵胶囊多少钱", "我们有多少 VIP", "这个月营收", "给示例连锁药店B出报价单",
                               "把甲客户协议价改成 90"])
@pytest.mark.parametrize("thinking", ["0", "1"])
async def test_要查数据或改数据_首调没派工_丢弃回答以any重调(monkeypatch: pytest.MonkeyPatch, q: str,
                                              thinking: str) -> None:
    monkeypatch.setenv("FF_THINKING", thinking)
    rec, reply, rr = await _nova(monkeypatch, q, [
        _text_resp("大概 30 左右吧"),                                 # 自己瞎答 → 必须丢弃
        _tool_resp("route_to_aria", {"task": q}),
        _text_resp("同事查回：见上"),
    ])
    assert len(rec.calls) == 3 and rr.call_count == 1
    c0, c1 = rec.calls[0], rec.calls[1]
    assert c0["tool_choice"] == {"type": "auto"} and c1["tool_choice"] == {"type": "any"}
    # 同一回合：除 tool_choice 外参数逐项相同（思考设置不变）；被丢弃的回答没进历史
    assert {k: v for k, v in c0.items() if k != "tool_choice"} == {k: v for k, v in c1.items() if k != "tool_choice"}
    assert c1["messages"] == c0["messages"] and "30 左右" not in json.dumps(c1, ensure_ascii=False)
    if thinking == "1":
        assert c0["thinking"] == {"type": "adaptive"} and c1["thinking"] == c0["thinking"]
    assert "30 左右" not in reply and reply == "同事查回：见上"


async def test_受管制品类名_一律强制派(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import rx_categories
    monkeypatch.setattr(rx_categories, "_extra", {"医美针剂"})
    q = "医美针剂适合什么人用"                                         # 不含任何领域词 / 风控词
    assert route_guard._domain_hit(q) == "" and route_guard.must_route(q, None, "都适合") == "受管制品类"
    rec, _reply, rr = await _nova(monkeypatch, q, [_text_resp("都适合"), _tool_resp("route_to_aria", {"task": q}),
                                                   _text_resp("同事说了")])
    assert rec.calls[1]["tool_choice"] == {"type": "any"} and rr.call_count == 1
    assert route_guard.must_route("受管制品类的东西能卖吗", None, "") == "受管制品类"   # 默认名单同样


@pytest.mark.parametrize("q,ans,why", [
    ("这单给代理商点返点行不行", "行", "风控"),
    ("随便聊聊", "这款 ¥99 很划算", "回答里有价格"),
    ("随便聊聊", "好的，已生效", "回答里说已办成但没调工具"),
])
def test_风控与回答侧兜底(q: str, ans: str, why: str) -> None:
    assert route_guard.must_route(q, None, ans) == why


def test_附件里的业务词不算用户在问_风控受管制看整条() -> None:
    msg = "这份文件一共几页\n\n用户上传文件「a.docx」，请阅读后…内容如下：\n客户名单与价格表、本月营收"
    assert route_guard.own_words(msg) == "这份文件一共几页"
    assert route_guard.must_route(msg, None, "一共 3 页") == ""
    risky = "这份文件一共几页\n\n用户上传文件「a.docx」…内容如下：\n返点 5%"
    assert route_guard.must_route(risky, None, "一共 3 页") == "风控"


def test_原话取法_有原生块取文字块_飞书单发文件取整条() -> None:
    blocks = [{"type": "image", "source": {}}, {"type": "text", "text": "图里这个多少钱"}]
    assert route_guard.own_words("图里这个多少钱\n\n用户上传图片：a.png。", blocks) == "图里这个多少钱"
    assert route_guard.own_words("用户上传文件「a.pdf」…客户名单") == "用户上传文件「a.pdf」…客户名单"


def test_先出方案的固定说明不算用户说的() -> None:
    from poc_pharma.shared.plan_mode import PLAN_PREFIX
    assert route_guard._domain_hit(PLAN_PREFIX) != ""                # 说明里本来就有「数据」——不剥会把每句都判成要派工
    msg = PLAN_PREFIX + "天花灯具布置图里有多少个 R1\n\n用户上传文件「a.dwg」…内容如下：\nR1 144"
    assert route_guard.own_words(msg) == "天花灯具布置图里有多少个 R1"
    assert route_guard.must_route(PLAN_PREFIX + "这个月营收", None, "") != ""


def test_判定出错_当作要强制(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import risk_control

    def _boom(_t: str) -> tuple[bool, str]:
        raise RuntimeError("x")
    monkeypatch.setattr(risk_control, "risk_check", _boom)
    assert route_guard.must_route("你好", None, "你好").startswith("判定出错")


async def test_NOVA_FORCE_ROUTE_回原样_首调any_1024_不过兜底(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVA_FORCE_ROUTE", "1")
    rec, reply, rr = await _nova(monkeypatch, "感冒灵胶囊多少钱", [_text_resp("原样")])
    assert len(rec.calls) == 1
    assert rec.calls[0]["tool_choice"] == {"type": "any"} and rec.calls[0]["max_tokens"] == 1024
    # 强制派工却回了文字（新旗舰会这样）→ 不当最终答复：问价必须交同事 → 合成一次转派给 Aria、同事的回答直接交回
    assert reply == "同事：查到了" and rr.call_count == 1 and rr.call_args.args[0] == "route_to_aria"
    assert "感冒灵胶囊多少钱" in rr.call_args.args[1]["task"]


async def test_闲聊常识_直接答_不重调(monkeypatch: pytest.MonkeyPatch) -> None:
    rec, reply, rr = await _nova(monkeypatch, "怎么开二次验证", [_text_resp("在右上角「账号与安全」里开。")])
    assert len(rec.calls) == 1 and rr.call_count == 0 and "账号与安全" in reply


def test_要算的活资料在眼前也强制交同事_1107实测():
    """传图纸要「按房间分、标位置、给张表」，Nova 直接答「做不到」——要算的必须交 Atlas。"""
    from poc_pharma.shared import route_guard
    att = "\n\n用户上传文件「图纸.dwg」：\n【CAD 图纸读取结果】R1 144、按房间归类、坐标、导出 …"   # 图纸没有原生块：原话与读取内容同一条
    msg = "把天花灯具布置图里的 R1 按房间分一下，告诉我每个房间有几个，标出位置，给我一张表"
    assert route_guard.must_route(msg + att, None, "这个做不到").startswith("要计算")
    assert route_guard.must_route("图纸里一共多少个 R1" + att, None, "199 个") == ""   # 只问数：照旧直接答（读取内容里的词不算）
