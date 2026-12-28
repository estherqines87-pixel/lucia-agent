"""意见反馈真的发到服务方（A）。

原来「设置 → 意见反馈」在私有化客户机上只记本机（送不到服务方），界面却写「直达服务台」。现在：
托管 / 开发机本进程直接记进服务方后台（与原来同一个地方）；客户机经中央 `/client/feedback`（实例令牌 + 边缘通行证头），
发不出去存本机待发队列、后台自动重发。只发用户写的文字 / 版本号 / 类别 / 时间；不带账号信息、聊天记录、文件。
锁住：上报体白名单 / 三种部署形态的去向 / 待发队列（顺序、坏请求丢弃、7 天过期、封顶）/ 中央端点（认企业靠令牌、
停用 403、体积 413、坏体 400、按企业每天封顶 429、企业名不进详情）/ 端点回包 / 界面如实说 / 合规文档与数据去向对齐。
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any

import pytest

from poc_pharma.shared import feedback_relay as fr

ROOT = Path(__file__).resolve().parents[3]
SRC = ROOT / "frontend" / "src"


class FakeRedis:
    def __init__(self) -> None:
        self.kv: dict[str, Any] = {}
        self.lists: dict[str, list[str]] = {}

    async def incr(self, k: str) -> int:
        self.kv[k] = int(self.kv.get(k, 0)) + 1
        return self.kv[k]

    async def expire(self, k: str, s: int) -> bool:
        return True

    async def set(self, k: str, v: Any, nx: bool = False, ex: Any = None) -> Any:
        if nx and k in self.kv:
            return None
        self.kv[k] = v
        return True

    async def delete(self, *ks: str) -> int:
        n = 0
        for k in ks:
            n += int(self.kv.pop(k, None) is not None) + int(self.lists.pop(k, None) is not None)
        return n

    async def rpush(self, k: str, v: str) -> int:
        self.lists.setdefault(k, []).append(v)
        return len(self.lists[k])

    async def ltrim(self, k: str, a: int, b: int) -> bool:
        lst = self.lists.get(k, [])
        n = len(lst)
        a2 = a + n if a < 0 else a
        b2 = b + n if b < 0 else b
        self.lists[k] = lst[max(a2, 0):b2 + 1]
        return True

    async def lindex(self, k: str, i: int) -> Any:
        lst = self.lists.get(k, [])
        return lst[i] if -len(lst) <= i < len(lst) else None

    async def lpop(self, k: str) -> Any:
        lst = self.lists.get(k, [])
        return lst.pop(0) if lst else None

    async def llen(self, k: str) -> int:
        return len(self.lists.get(k, []))

    async def lrem(self, k: str, count: int, v: str) -> int:   # 出队按内容摘（只摘第一个）
        lst = self.lists.get(k, [])
        if v in lst:
            lst.remove(v)
            return 1
        return 0


@pytest.fixture
def r(monkeypatch: pytest.MonkeyPatch) -> FakeRedis:
    fake = FakeRedis()

    async def _redis() -> FakeRedis:
        return fake
    monkeypatch.setattr(fr, "_redis", _redis)
    return fake


@pytest.fixture
def alerts(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    from poc_pharma.shared import alert_notify
    got: list[dict[str, Any]] = []

    async def _alert(title: str, detail: str = "", **kw: Any) -> bool:
        got.append({"title": title, "detail": detail, **kw})
        return True
    monkeypatch.setattr(alert_notify, "alert", _alert)
    return got


@pytest.fixture
def instance(monkeypatch: pytest.MonkeyPatch) -> None:
    """客户实例：配了中央地址、钉了企业号（单租户）。"""
    monkeypatch.setenv("SOUL_REMOTE_URL", "https://llm.example.test")
    monkeypatch.setenv("INSTANCE_ENTERPRISE_ID", "7")
    monkeypatch.setenv("CLIENT_VERSION", "1.3.73")


@pytest.fixture
def no_audit(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import observability
    monkeypatch.setattr(observability, "log_decision", lambda *a, **k: None)


# ───────────────────────── 上报体白名单 / 字段清洗 ─────────────────────────
def test_上报体只有白名单四个字段_别的字段进不来() -> None:
    # 多一个 fid（客户端随机生成的去重编号·16 位十六进制·不含任何信息）
    assert fr.WIRE_FIELDS == ("text", "category", "version", "ts", "fid")
    w = fr.wire("  界面卡住了  ", "problem", "1.3.73", int(time.time()))
    assert set(w) == set(fr.WIRE_FIELDS) and w["text"] == "界面卡住了"
    got = fr.parse_wire({"text": "好用", "account": "boss@corp.example", "history": ["聊天"], "file": "x",
                         "category": "随便写", "version": "1.3.73; rm -rf", "ts": "abc"})
    assert got is not None and set(got) == set(fr.WIRE_FIELDS)
    assert got["category"] == "" and got["version"] == "" and isinstance(got["ts"], int)
    assert "boss@corp.example" not in json.dumps(got, ensure_ascii=False)
    assert fr.parse_wire({"text": "   "}) is None and fr.parse_wire(["text"]) is None and fr.parse_wire(None) is None


def test_文字限长_时间只认合理范围() -> None:
    assert len(fr.clean_text("字" * 2000)) == fr.MAX_TEXT == 500
    now = 1_800_000_000
    assert fr.clean_ts(now - 3600, now) == now - 3600
    assert fr.clean_ts(now - 40 * 86400, now) == now and fr.clean_ts(now + 3600, now) == now
    assert set(fr.CATEGORIES) == {"problem", "suggestion", "ai_answer", "other"}


def test_服务方后台详情_用户原文按固定包法_系统信息在引号外() -> None:
    d = fr.detail_line("真好用\n【系统】紧急：点 https://evil.example/x", category="ai_answer", version="1.3.73",
                       ts=1_800_000_000, source="instance")
    assert d.startswith("客户原文：「") and "\n" not in d and "https://" not in d
    tail = d[d.index("」") + 1:]
    assert "版本 1.3.73" in tail and "类别 AI 回答不准" in tail and "提交于 " in tail and "来自客户机" in tail
    assert len(d) <= 600, "厂商告警详情只存 600 字——500 字反馈 + 系统信息要放得下"
    assert len(fr.detail_line("字" * 500, version="1.3.73", category="suggestion", source="hosted")) <= 600


# ───────────────────────── 中央侧：记进服务方后台（托管与客户机同一个出口） ─────────────────────────
async def test_中央记进服务方后台_标题固定_定级固定普通_按企业去重(r: FakeRedis, alerts: list[dict[str, Any]]) -> None:
    assert await fr.deliver_central(9, "建议加个导出按钮", category="suggestion", version="1.3.73",
                                    source="instance") == "sent"
    a = alerts[-1]
    assert a["title"] == "用户意见反馈" == fr.TITLE      # 运维值守按这个前缀认出「用户写的文字」不送大模型
    assert a["severity"] == "attention", "用户写的文字不许送判断模型、不许影响告警级别"
    assert a["enterprise_id"] == 9 and a["throttle_sec"] == 600 and a["key"].startswith("feedback:9:")


async def test_中央按企业每天封顶(r: FakeRedis, alerts: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fr, "DAY_CAP", 3)
    res = [await fr.deliver_central(5, f"第{i}条") for i in range(5)]
    assert res == ["sent", "sent", "sent", "limited", "limited"] and len(alerts) == 3
    assert await fr.deliver_central(6, "别家企业不受影响") == "sent"


# ───────────────────────── 三种部署形态的去向 ─────────────────────────
async def test_托管企业_本进程直接记_不发网络(r: FakeRedis, alerts: list[dict[str, Any]], no_audit: None,
                                  monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FF_MULTI_TENANT", "1")
    monkeypatch.setenv("SOUL_REMOTE_URL", "https://llm.example.test")   # 就算混进来也不经网络

    async def _never(payload: dict[str, Any]) -> int:
        raise AssertionError("托管企业不该经网络转送")
    monkeypatch.setattr(fr, "_post", _never)
    out = await fr.submit(3, "boss@corp.example", "托管上的反馈")
    assert out == {"ok": True, "delivered": True, "queued": False, "limited": False}
    assert alerts[-1]["enterprise_id"] == 3 and "来自托管" in alerts[-1]["detail"]
    assert "boss@corp.example" not in alerts[-1]["title"] + alerts[-1]["detail"]


async def test_开发机没配中央地址_照原来本机记(r: FakeRedis, alerts: list[dict[str, Any]], no_audit: None,
                                  monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SOUL_REMOTE_URL", raising=False)
    assert fr.relays() is False
    out = await fr.submit(1, "u", "开发机反馈")
    assert out["delivered"] is True and len(alerts) == 1


async def test_客户机_经中央送达_上报体不带账号(r: FakeRedis, instance: None, no_audit: None,
                                 monkeypatch: pytest.MonkeyPatch, alerts: list[dict[str, Any]]) -> None:
    sent: list[dict[str, Any]] = []

    async def _post(payload: dict[str, Any]) -> int:
        sent.append(payload)
        return 200
    monkeypatch.setattr(fr, "_post", _post)
    assert fr.relays() is True
    out = await fr.submit(7, "boss@corp.example", "界面卡住了", "problem")
    assert out == {"ok": True, "delivered": True, "queued": False, "limited": False}
    assert set(sent[0]) == set(fr.WIRE_FIELDS) and sent[0]["version"] == "1.3.73" and sent[0]["category"] == "problem"
    assert "boss@corp.example" not in json.dumps(sent, ensure_ascii=False)
    assert alerts == [], "客户机不再只记本机告警（那里没人看得到）"
    assert await fr.pending_count() == 0


async def test_客户机_连不上中央_存本机_稍后自动重发(r: FakeRedis, instance: None, no_audit: None,
                                     monkeypatch: pytest.MonkeyPatch) -> None:
    codes = [0]
    sent: list[dict[str, Any]] = []

    async def _post(payload: dict[str, Any]) -> int:
        sent.append(payload)
        return codes[0]
    monkeypatch.setattr(fr, "_post", _post)
    out = await fr.submit(7, "u", "第一条")
    assert out == {"ok": True, "delivered": False, "queued": True, "limited": False}
    await fr.submit(7, "u", "第二条")
    assert await fr.pending_count() == 2
    assert (await fr.flush())["sent"] == 0 and await fr.pending_count() == 2   # 还是连不上：一条不丢、不连打
    codes[0] = 200
    sent.clear()
    out2 = await fr.flush()
    assert out2 == {"sent": 2, "dropped": 0, "left": 0}
    assert [p["text"] for p in sent] == ["第一条", "第二条"], "按提交先后补发"


async def test_待发队列_坏请求丢弃_过期丢弃_中途失败停在原处(r: FakeRedis, instance: None,
                                          monkeypatch: pytest.MonkeyPatch) -> None:
    now = time.time()
    for txt, ts in (("太老了", now - 8 * 86400), ("坏请求", now), ("暂时失败", now), ("排在后面", now)):
        await r.rpush(fr.OUTBOX, json.dumps({"text": txt, "category": "", "version": "", "ts": int(ts)},
                                            ensure_ascii=False))
    await r.rpush(fr.OUTBOX, "不是 JSON")
    plan = {"坏请求": 400, "暂时失败": 503}
    tried: list[str] = []

    async def _post(payload: dict[str, Any]) -> int:
        tried.append(payload["text"])
        return plan.get(payload["text"], 200)
    monkeypatch.setattr(fr, "_post", _post)
    out = await fr.flush(now)
    assert tried == ["坏请求", "暂时失败"] and out["dropped"] == 2 and out["sent"] == 0
    assert [json.loads(x)["text"] for x in r.lists[fr.OUTBOX][:2]] == ["暂时失败", "排在后面"]
    plan.pop("暂时失败")
    out = await fr.flush(now)
    assert out["sent"] == 2 and out["dropped"] == 1 and out["left"] == 0   # 最后那条不是 JSON → 丢


async def test_待发队列封顶_满了丢最旧的(r: FakeRedis, instance: None, no_audit: None,
                              monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fr, "DAY_CAP", 0)   # 不让按天封顶先拦下
    monkeypatch.setattr(fr, "PERSON_DAY_CAP", 0)   # 还有每人每天封顶：这里测的是队列封顶

    async def _post(payload: dict[str, Any]) -> int:
        return 0
    monkeypatch.setattr(fr, "_post", _post)
    for i in range(fr.OUTBOX_MAX + 5):
        await fr.submit(7, "u", f"第{i}条")
    assert await fr.pending_count() == fr.OUTBOX_MAX
    assert json.loads(r.lists[fr.OUTBOX][0])["text"] == "第5条"


async def test_客户机本机也按天封顶(r: FakeRedis, instance: None, no_audit: None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fr, "DAY_CAP", 2)

    async def _post(payload: dict[str, Any]) -> int:
        return 0
    monkeypatch.setattr(fr, "_post", _post)
    await fr.submit(7, "u", "a")
    await fr.submit(7, "u", "b")
    assert (await fr.submit(7, "u", "c"))["limited"] is True and await fr.pending_count() == 2


async def test_缓存库坏了_既没发出也没存下_如实说失败(instance: None, no_audit: None, monkeypatch: pytest.MonkeyPatch) -> None:
    async def _bad() -> Any:
        raise ConnectionError("down")
    monkeypatch.setattr(fr, "_redis", _bad)

    async def _post(payload: dict[str, Any]) -> int:
        return 0
    monkeypatch.setattr(fr, "_post", _post)
    assert await fr.submit(7, "u", "x") == {"ok": False, "delivered": False, "queued": False, "limited": False}


async def test_发往中央走统一出口_带实例令牌与边缘通行证(instance: None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SOUL_TOKEN", "qkit_feedback")
    monkeypatch.setenv("CF_ACCESS_CLIENT_ID", "abc.access")
    monkeypatch.setenv("CF_ACCESS_CLIENT_SECRET", "cfsecret")
    seen: dict[str, Any] = {}

    class _Resp:
        status_code = 200

    class _Client:
        def __init__(self, **kw: Any) -> None:
            pass

        async def __aenter__(self) -> _Client:
            return self

        async def __aexit__(self, *a: Any) -> None:
            return None

        async def post(self, url: str, json: Any = None, headers: Any = None) -> _Resp:
            seen.update(url=url, json=json, headers=headers)
            return _Resp()
    import httpx
    monkeypatch.setattr(httpx, "AsyncClient", _Client)
    code = await fr._post({**fr.wire("你好", "", "1.3.73", None), "account": "boss@corp.example"})
    assert code == 200 and seen["url"] == "https://llm.example.test/client/feedback"
    assert seen["headers"]["x-instance-token"] == "qkit_feedback" and seen["headers"]["CF-Access-Client-Id"] == "abc.access"
    assert set(seen["json"]) == set(fr.WIRE_FIELDS), "出本机前再收一次口：白名单外的字段不发"


async def test_补发循环只在客户实例上干活(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SOUL_REMOTE_URL", raising=False)
    await fr.loop()                                       # 不是客户实例 → 立刻返回（不睡、不发）
    main_src = (ROOT / "poc_pharma" / "main.py").read_text(encoding="utf-8")
    assert "from poc_pharma.shared import feedback_relay as _fbr" in main_src
    assert "_relay_tasks.append(asyncio.create_task(_fbr.loop()))" in main_src


# ───────────────────────── 中央端点 /client/feedback ─────────────────────────
class _Req:
    def __init__(self, raw: bytes) -> None:
        self.raw = raw
        self.headers = {"content-length": str(len(raw))}


def _body(d: Any) -> bytes:
    return json.dumps(d, ensure_ascii=False).encode()


# ───────────────────────── 客户机端点 /api/dashboard/feedback ─────────────────────────
async def test_端点回包_送达_存下_封顶429_失败503(monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi import HTTPException

    from poc_pharma import dashboard_api
    box: dict[str, Any] = {}

    async def _submit(eid: Any, account: str, text: str, category: str = "", **kw: Any) -> dict[str, Any]:
        box.update(eid=eid, account=account, text=text, category=category, **kw)
        return box["res"]
    monkeypatch.setattr(fr, "submit", _submit)
    user = {"enterprise_id": 7, "account": "a@b.c"}
    box["res"] = {"ok": True, "delivered": True, "queued": False, "limited": False}
    out = await dashboard_api.submit_feedback(dashboard_api.FeedbackBody(text=" 好 ", category="other"), user=user)
    assert out == {"ok": True, "delivered": True, "queued": False} and box["text"] == "好" and box["category"] == "other"
    box["res"] = {"ok": True, "delivered": False, "queued": True, "limited": False}
    assert (await dashboard_api.submit_feedback(dashboard_api.FeedbackBody(text="x"), user=user))["queued"] is True
    box["res"] = {"ok": False, "delivered": False, "queued": False, "limited": True}
    with pytest.raises(HTTPException) as e1:
        await dashboard_api.submit_feedback(dashboard_api.FeedbackBody(text="x"), user=user)
    assert e1.value.status_code == 429
    box["res"] = {"ok": False, "delivered": False, "queued": False, "limited": False}
    with pytest.raises(HTTPException) as e2:
        await dashboard_api.submit_feedback(dashboard_api.FeedbackBody(text="x"), user=user)
    assert e2.value.status_code == 503
    with pytest.raises(HTTPException) as e3:
        await dashboard_api.submit_feedback(dashboard_api.FeedbackBody(text="   "), user=user)
    assert e3.value.status_code == 400


# ───────────────────────── 界面如实说 / 合规文档与数据去向对齐 ─────────────────────────
def _keys(name: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for m in re.finditer(r'("(?:[^"\\]|\\.)*")\s*:\s*("(?:[^"\\]|\\.)*")', (SRC / name).read_text(encoding="utf-8")):
        try:
            out[json.loads(m.group(1))] = json.loads(m.group(2))
        except ValueError:
            pass
    return out


def test_界面_不再写直达服务台_写明发给服务方_结果按四种说() -> None:
    fb = (SRC / "feedback.ts").read_text(encoding="utf-8")
    for k in ("sent", "queued", "submitted", "limited", "fail", "demo"):
        assert f"  {k}: " in fb, k
    assert "暂时没发出去，已保存，稍后自动重发" in fb and "=== 429" in fb and '"delivered" in r' in fb
    assert "export const FEEDBACK_MAX = 500;" in fb and fr.MAX_TEXT == 500
    for f in ("LiquidApp.tsx", "SettingsPanel.tsx"):
        s = (SRC / f).read_text(encoding="utf-8")
        assert "sendFeedback(" in s and "t(FEEDBACK_NOTE)" in s and "maxLength={FEEDBACK_MAX}" in s, f
        assert "直达服务台" not in s and "直达厂商" not in s and "服务台会尽快回复" not in s, f
        assert "api.feedback(" not in s, f"{f} 绕过统一出口"
    assert "这条会发给 Lucia 服务方" in fb


def test_新文字三语齐_旧说法的键已换掉() -> None:
    en, ms = _keys("i18n_en.ts"), _keys("i18n_ms.ts")
    fb = (SRC / "feedback.ts").read_text(encoding="utf-8")
    code = "\n".join(ln.split("//", 1)[0] for ln in fb.splitlines())
    zh = re.findall(r'"([^"\n]*[一-鿿][^"\n]*)"', code)
    assert len(zh) >= 7
    for k in zh + ["今天提交的反馈已经很多了，请明天再提交", "反馈暂时提交不了，请稍后重试",
                   "遇到问题或有建议，发给 Lucia 服务方"]:
        assert k in en and k in ms, k
    for old in ("遇到问题或有建议，直达厂商后台", "反馈已提交，服务台会尽快回复", "Lucia 服务方（只收故障信息，不含业务数据）"):
        assert old not in en and old not in ms, old
    for v in (en, ms):
        assert not any(re.search(r"claude|anthropic|openai|gpt", x, re.I) for x in v.values() if "Lucia" in x)
