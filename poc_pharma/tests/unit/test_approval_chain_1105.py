"""覆盖：①「同一句话」只容虚词增删（否定词 / 名字里多一个字一律不同句）②续办「已开始办」只认「请求已发出、超时、单子已核销」，
出错 / 断线 / 查单子抖动 = 结果未知 ③企业微信 / 海外通道 / 飞书续办产出的文件真发出去，发不出去的转存 7 天、通知里下载
④没送到经办人的那句回到老板批复的渠道 ⑤回执不再叫人「把原话再发一遍拿文件」⑥飞书人设凭证回退配置助手、
会话没记机器人时先试单子所属同事 ⑦像口令却没认出来的话确定性回格式提示、一次只批一张 ⑧待批单不再被 100 条截掉
⑨追问内容保留 / 离职员工 / 外部群 / 补偿巡检不饿死价格页 / 超时封顶 / 前端计时器 / 多位老板 / 老板自己发起的单 /
渠道提示按企业 / 账户删除新单只给老板。
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import pathlib
from typing import Any

import httpx
import pytest

from poc_pharma.shared import approval_gate as ag

ROOT = pathlib.Path(__file__).resolve().parents[3]
FE = ROOT / "frontend" / "src"


def _src(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def _strings(rel: str) -> str:
    """模块里所有字符串常量（含 f-string 的字面部分）拼起来——查「会发给人看的话」，注释里引用的旧说法不算。"""
    import ast
    out: list[str] = []
    for node in ast.walk(ast.parse(_src(rel))):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            out.append(node.value)
    return "\n".join(out)


def _ret(v: Any):
    async def _c(*a: Any, **k: Any) -> Any:
        return v
    return _c


def _raise(exc: BaseException):
    async def _c(*a: Any, **k: Any) -> Any:
        raise exc
    return _c


class _FakeRedis:
    def __init__(self) -> None:
        self.kv: dict[str, Any] = {}
        self.ttl: dict[str, Any] = {}

    async def set(self, k: str, v: Any, ex: Any = None, **kw: Any) -> bool:
        self.kv[k] = v
        self.ttl[k] = ex
        return True

    async def get(self, k: str) -> Any:
        return self.kv.get(k)


@pytest.fixture
def notes(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    got: list[dict] = []

    async def ns(text, from_agent="team", eid=None, *, dedup="", to_uid=None, audience=""):
        got.append({"text": text, "from": from_agent, "eid": eid, "to_uid": to_uid, "audience": audience})
        return True
    monkeypatch.setattr("poc_pharma.shared.secretary_outbox.notify_secretary", ns)
    return got


@pytest.fixture
def kv(monkeypatch: pytest.MonkeyPatch) -> _FakeRedis:
    r = _FakeRedis()
    monkeypatch.setattr("poc_pharma.shared.webauth._get_redis", _ret(r))
    return r


def _res(state: str, reply: str = "", atts: list | None = None) -> Any:
    return _ret({"resumed": state == "done", "reply": reply, "why": "", "attachments": list(atts or []), "state": state})


PDF = {"name": "报价单.pdf", "mime": "application/pdf", "b64": "aGVsbG8="}
DOC = {"name": "合同.docx", "mime": "application/octet-stream", "b64": "d29ybGQ="}


# ══════════ ① 「同一句话」只容虚词增删 ══════════

@pytest.mark.parametrize("a, b", [
    ("给华康连锁出30万的合同，不含税", "给华康连锁出30万的合同，含税"),
    ("给华康报价，含运费", "给华康报价，不含运费"),
    ("给张三特批5万额度", "给张三丰特批5万额度"),
    ("给华康连锁出30万的合同", "给华康泰连锁出30万的合同"),
    ("给华康免运费出30万合同", "给华康出30万合同"),
    ("给华康出30万合同，没有赠品", "给华康出30万合同，有赠品"),
    ("给他三个月账期", "给他三月账期"),          # 「个」在数词后是量词，不是虚词
])
def test_same_sentence_rejects_negation_and_extra_chars(a: str, b: str) -> None:
    """增删否定词、名字里多 / 少一个字（不是虚词）= 不同句——批了 A 的单不能被 B 核销。"""
    assert ag._same_sentence(a, b) is False
    assert ag._same_sentence(b, a) is False


@pytest.mark.parametrize("a, b", [
    ("给华康连锁出30万的合同", "给华康连锁出30万合同"),
    ("帮我给华康连锁出个30万的合同吧", "帮我给华康连锁出30万的合同"),
    ("给华康连锁出30万的合同了", "给华康连锁出30万的合同"),
    ("给华康连锁出30万的合同", "给华康连锁出 30万 的合同。"),
])
def test_same_sentence_still_tolerates_fillers(a: str, b: str) -> None:
    """只增删虚词（的 / 了 / 吧 / 个…）或只差标点空格：仍认作同一句（续办与重敲不受影响）。"""
    assert ag._same_sentence(a, b) is True
    assert ag._same_sentence(b, a) is True


def test_negations_never_count_as_fillers() -> None:
    assert not (ag._NEGATION_CJK & ag._FILLER_CJK)
    for ch in "不无非未没免别":
        assert ch in ag._NEGATION_CJK
    for ch in "的了吧呢啊个哈嘛":
        assert ch in ag._FILLER_CJK


# ══════════ ② 续办结果：已开始办 / 结果未知 / 失败 分清 ══════════

def _http_500() -> httpx.HTTPStatusError:
    req = httpx.Request("POST", "http://sales:8000/ask")
    return httpx.HTTPStatusError("boom", request=req, response=httpx.Response(500, request=req))


ROW = {"ticket_id": 10, "agent": "sales", "chat_id": "wecom-zs", "task_text": "给华康出30万合同", "requester": "ou_1"}


@pytest.fixture
def resume_env(monkeypatch: pytest.MonkeyPatch) -> list:
    monkeypatch.setenv("FF_APPROVAL_AUTORESUME", "1")
    slept: list = []

    async def _sleep(s):
        slept.append(s)
    monkeypatch.setattr(ag.asyncio, "sleep", _sleep)
    return slept


@pytest.mark.parametrize("exc", [_http_500(), httpx.ReadError("dropped"), httpx.RemoteProtocolError("gone"),
                                 ValueError("bad json")])
async def test_error_after_consumed_is_unknown(resume_env, monkeypatch: pytest.MonkeyPatch, exc) -> None:
    """同事那边出错返回 / 半路断线 / 回复解析不了，而单子已被核销 → 结果未知（不是「已开始办」），回执不叫人直接重发。"""
    monkeypatch.setattr(ag, "_ask_agent", _raise(exc))
    monkeypatch.setattr(ag, "_status_of", _ret("CONSUMED"))
    r = await ag.resume_after_approval(ROW)
    assert r["state"] == "unknown" and resume_env == [], "只有超时才等一会儿再查"
    txt = ag.receipt_text(ROW, approved=True, by="老板", res=r, limit=600)
    assert "可能没办成" in txt and "不要直接重发" in txt and "已经开始办" not in txt


async def test_error_while_still_approved_is_failed(resume_env, monkeypatch: pytest.MonkeyPatch) -> None:
    """出错时单子还是 APPROVED（没被核销=风控那步都没过=确定没办）→ 执行失败，可以重发。"""
    monkeypatch.setattr(ag, "_ask_agent", _raise(_http_500()))
    monkeypatch.setattr(ag, "_status_of", _ret("APPROVED"))
    r = await ag.resume_after_approval(ROW)
    assert r["state"] == "failed"
    assert "再发一遍" in ag.receipt_text(ROW, approved=True, by="老板", res=r, limit=600)


async def test_timeout_after_consumed_is_started_and_says_where(resume_env, monkeypatch: pytest.MonkeyPatch) -> None:
    """只有「请求已发出、超时、单子已核销」才是已开始办；回执如实说结果存在哪，不再写「会出现在你和 X 的对话里」。"""
    monkeypatch.setattr(ag, "_ask_agent", _raise(httpx.ReadTimeout("slow")))
    monkeypatch.setattr(ag, "_status_of", _ret("CONSUMED"))
    r = await ag.resume_after_approval(ROW)
    assert r["state"] == "started" and len(resume_env) == 1
    txt = ag.receipt_text(ROW, approved=True, by="老板", res=r, limit=600)
    assert "结果会出现在你和" not in txt and "历史会话" in txt and "行为监控" in txt
    assert "Aria「审批单 #10 办好了吗」" in txt and "不用再发一遍" in txt
    assert "结果会出现在你和" not in _strings("poc_pharma/shared/approval_gate.py")


async def test_status_check_jitter_is_unknown_not_failed(resume_env, monkeypatch: pytest.MonkeyPatch) -> None:
    """续办后查单子状态时库抖动：结果未知（不记成「失败请重发」）；同事回了话的，回复与文件都留着。"""
    monkeypatch.setattr(ag, "_status_of", _raise(RuntimeError("db down")))
    monkeypatch.setattr(ag, "_ask_agent", _raise(httpx.ReadTimeout("slow")))
    assert (await ag.resume_after_approval(ROW))["state"] == "unknown"
    monkeypatch.setattr(ag, "_ask_agent", _ret(("合同已生成", [PDF])))
    r = await ag.resume_after_approval(ROW)
    assert r["state"] == "unknown" and r["reply"] == "合同已生成" and r["attachments"] == [PDF]
    txt = ag.receipt_text(ROW, approved=True, by="老板", res=r, limit=600)
    assert "合同已生成" in txt and "确认确实没办再重发" in txt


async def test_connect_error_is_failed_without_recheck(resume_env, monkeypatch: pytest.MonkeyPatch) -> None:
    checked: list = []

    async def _st(t):
        checked.append(t)
        return "CONSUMED"
    monkeypatch.setattr(ag, "_ask_agent", _raise(httpx.ConnectError("down")))
    monkeypatch.setattr(ag, "_status_of", _st)
    r = await ag.resume_after_approval(ROW)
    assert r["state"] == "failed" and checked == [], "请求根本没送到：确定没办，不用再查"


def test_reach_kind_mapping() -> None:
    k = ag._reach_kind
    assert k(httpx.ConnectError("x")) == "" and k(httpx.ConnectTimeout("x")) == ""
    assert k(httpx.ReadTimeout("x")) == "timeout" and k(TimeoutError()) == "timeout"
    assert k(_http_500()) == "error"
    assert k(httpx.ReadError("x")) == "dropped" and k(httpx.RemoteProtocolError("x")) == "dropped"
    assert k(ConnectionRefusedError()) == "" and k(ConnectionResetError()) == "dropped"
    assert k(ValueError("x")) == "other"


def test_outcome_unknown_shown_honestly() -> None:
    from datetime import UTC, datetime
    now = datetime.now(UTC)
    assert "unknown" in ag.RESUME_STATES
    assert ag.outcome_of({"status": "CONSUMED", "agent": "sales"}, {"resume_state": "unknown"}) == "unknown"
    assert ag.outcome_of({"status": "APPROVED", "agent": "sales", "decided_at": now}, {"resume_state": "unknown"}) == "unknown"
    assert ag.outcome_of({"status": "CONSUMED", "agent": "sales"}, {"resume_state": "done"}) == "done"
    s = (FE / "ApprovalSheets.tsx").read_text(encoding="utf-8")
    assert 'unknown: ["已批准 · 结果待确认", "acc"]' in s


# ══════════ ③ 文件：企业微信 / 海外通道 / 飞书直接发，发不出去的转存、通知里下载 ══════════

async def test_wecom_receipt_sends_files_and_stashes_failed(notes, kv, monkeypatch: pytest.MonkeyPatch) -> None:
    """企业微信发起的单：续办产出的文件用企业微信文件消息发；发不出去的转存 7 天，补一句去通知中心下载（不叫人重发）。"""
    texts: list[str] = []
    files: list[str] = []

    async def _st(userid, text):
        texts.append(text)
        return True

    async def _sf(userid, name, data, mime=""):
        files.append(name)
        return name == "报价单.pdf"
    monkeypatch.setattr("poc_pharma.wecom.client.send_text", _st)
    monkeypatch.setattr("poc_pharma.wecom.client.send_file", _sf)
    monkeypatch.setattr(ag, "resume_after_approval", lambda row: _res("done", "报价单和合同都出好了", [PDF, DOC])())
    row = {"ticket_id": 21, "agent": "sales", "chat_id": "wecom-zs", "task_text": "t", "requester": "ou_z",
           "requester_uid": 9, "enterprise_id": 1}
    assert await ag.notify_requester(row, approved=True, by="王总", by_uid=1) is True
    assert files == ["报价单.pdf", "合同.docx"]
    assert "Aria 已继续办" in texts[0]
    assert "合同.docx" in texts[1] and "下载文件" in texts[1] and "再发" not in texts[1]
    stash = json.loads(kv.kv["approval:files:21"])
    assert [f["name"] for f in stash["files"]] == ["合同.docx"] and stash["uid"] == 9
    assert kv.ttl["approval:files:21"] == 7 * 86400
    web = [n for n in notes if n["to_uid"] == 9]
    assert web and "审批单 #21 老板已批准" in web[0]["text"] and "下载文件" in web[0]["text"]


async def test_im_receipt_sends_files_via_deliver_files(notes, kv, monkeypatch: pytest.MonkeyPatch) -> None:
    """海外通道发起的单：文件经通道层 deliver_files 发（同一回信地址）；发不出去的同样转存并补一句。"""
    from poc_pharma.channels import router
    from poc_pharma.channels.base import InboundMessage
    said: list[str] = []
    sent_files: list[str] = []

    async def _stc(cid, text, **k):
        said.append(text)
        return True

    class _Ad:
        async def send_file(self, msg, name, data, mime):
            sent_files.append(name)
            return name == "报价单.pdf"
    monkeypatch.setattr(router, "send_to_chat", _stc)
    msg = InboundMessage(channel="telegram", account="B1", sender_id="111", conversation_id="111")
    monkeypatch.setattr(ag, "_im_target", _ret((_Ad(), msg)))
    monkeypatch.setattr(ag, "resume_after_approval", lambda row: _res("done", "出好了", [PDF, DOC])())
    row = {"ticket_id": 22, "agent": "sales", "chat_id": "telegram-abcd", "task_text": "t", "requester_uid": 9}
    assert await ag.notify_requester(row, approved=True, by="王总", by_uid=1) is True
    assert sent_files == ["报价单.pdf", "合同.docx"]
    assert "Telegram" in said[1] and "下载文件" in said[1] and "再发" not in said[1]
    assert "approval:files:22" in kv.kv


async def test_deliver_files_reports_failed_items() -> None:
    """通道层 deliver_files 加了可选的 failed_out（签名兼容）：没发出去的原样交回调用方。"""
    from poc_pharma.channels import router
    from poc_pharma.channels.base import InboundMessage

    class _Ad:
        async def send_file(self, msg, name, data, mime):
            return False
    out: list = []
    note = await router.deliver_files(_Ad(), InboundMessage(channel="telegram", account="a", sender_id="1",
                                                            conversation_id="1"), [PDF], failed_out=out)
    assert out == [PDF] and "报价单.pdf" in note
    assert await router.deliver_files(_Ad(), InboundMessage(channel="telegram", account="a", sender_id="1",
                                                            conversation_id="1"), [PDF]) == note


async def test_feishu_receipt_text_first_then_files_note(notes, kv, monkeypatch: pytest.MonkeyPatch) -> None:
    """飞书：文字先发、文件随后；发不出去的文件补一句去通知中心下载（原来叫人把原话再发一遍）。"""
    posted: list[tuple] = []

    async def _post(persona, chat_id, text):
        posted.append((persona, text))
        return True

    async def _send(persona, chat_id, path, name, **k):
        return False
    monkeypatch.setattr("poc_pharma.feishu.group_post.post_as_persona", _post)
    monkeypatch.setattr("poc_pharma.feishu.group_post.send_file_as_persona", _send)
    monkeypatch.setattr("poc_pharma.feishu.colleague.chat_bot", _ret("sales"))
    monkeypatch.setattr(ag, "resume_after_approval", lambda row: _res("done", "出好了", [PDF])())
    row = {"ticket_id": 23, "agent": "sales", "chat_id": "oc_g", "task_text": "t", "requester_uid": 9}
    assert await ag.notify_requester(row, approved=True, by="王总", by_uid=1) is True
    assert "已继续办" in posted[0][1] and "下载文件" in posted[1][1] and "再发" not in posted[1][1]


async def test_feishu_requester_uid_resolved_for_stash(notes, kv, monkeypatch: pytest.MonkeyPatch) -> None:
    """飞书发起的单只记了 open_id：文件发不出去时按绑定关系认回网页账号，转存并推到他的通知中心。"""
    async def _post(persona, chat_id, text):
        return True
    monkeypatch.setattr("poc_pharma.feishu.group_post.post_as_persona", _post)
    monkeypatch.setattr("poc_pharma.feishu.group_post.send_file_as_persona", _ret(False))
    monkeypatch.setattr("poc_pharma.feishu.colleague.chat_bot", _ret("sales"))
    monkeypatch.setattr(ag, "uid_of_open_id", _ret(12))
    monkeypatch.setattr(ag, "resume_after_approval", lambda row: _res("done", "出好了", [PDF])())
    row = {"ticket_id": 28, "agent": "sales", "chat_id": "oc_g", "task_text": "t", "requester": "ou_emp"}
    await ag.notify_requester(row, approved=True, by="王总", by_uid=1)
    assert json.loads(kv.kv["approval:files:28"])["uid"] == 12
    assert any(n["to_uid"] == 12 and "下载文件" in n["text"] for n in notes)


# ══════════ ④ 没送到经办人的那句回到老板批复的渠道 ══════════

async def test_undelivered_line_goes_back_to_boss_channel(notes, monkeypatch: pytest.MonkeyPatch) -> None:
    back: list[str] = []

    async def _boss_back(line):
        back.append(line)
        return True
    monkeypatch.setattr("poc_pharma.wecom.client.send_text", _ret(False))
    monkeypatch.setattr(ag, "resume_after_approval", lambda row: _res("done", "好了")())
    row = {"ticket_id": 24, "agent": "sales", "chat_id": "wecom-ls", "task_text": "t", "enterprise_id": 1}
    assert await ag.notify_requester(row, approved=True, by="王总", by_uid=2, boss_reply=_boss_back) is False
    assert back and "结果没能送达经办人" in back[0], "老板在企业微信 / 飞书里批的，那句也回到那边"
    assert any(n["to_uid"] == 2 and "结果没能送达经办人" in n["text"] for n in notes), "网页通知中心照样有"
    back.clear()
    monkeypatch.setattr("poc_pharma.wecom.client.send_text", _ret(True))
    assert await ag.notify_requester(row, approved=True, by="王总", by_uid=2, boss_reply=_boss_back) is True
    assert back == [], "送到了就不往老板渠道里多发"


def test_feishu_and_wecom_pass_boss_reply() -> None:
    m = _src("poc_pharma/main.py")
    seg = m[m.index("async def _do_feishu_approval("):m.index("_APPROVAL_LIST_RE = re.compile")]
    assert "boss_reply=_boss_back" in seg and 'route.get("chat_type") == "group"' in seg
    assert "dm_user(open_id, line)" in seg, "群里批的，先私信老板（用他绑定所经的机器人）"
    assert '{**route, "chat_type": message.get("chat_type") or ""}' in m
    w = _src("poc_pharma/wecom/service.py")
    assert "boss_reply=_boss_back" in w and "return bool(await wc.send_text(userid, line))" in w


# ══════════ ⑤ 回执不再引导重发取文件 ══════════

async def test_dash_receipt_files_downloadable_no_resend(notes, kv, monkeypatch: pytest.MonkeyPatch) -> None:
    """网页单：文件转存 7 天，回执写「在这条通知上点『下载文件』」——不再叫人回对话把原话再发一遍（会整件事再办一遍）。"""
    monkeypatch.setattr(ag, "resume_after_approval", lambda row: _res("done", "合同已生成", [PDF])())
    row = {"ticket_id": 25, "agent": "sales", "chat_id": "dash:1:9:main", "task_text": "t", "enterprise_id": 1}
    assert await ag.notify_requester(row, approved=True, by="王总", by_uid=1) is True
    mine = [n for n in notes if n["to_uid"] == 9]
    assert len(mine) == 1 and "生成了 1 份文件" in mine[0]["text"] and "下载文件" in mine[0]["text"]
    assert "再发一遍" not in mine[0]["text"] and "10 分钟内" not in mine[0]["text"]
    src = _strings("poc_pharma/shared/approval_gate.py")
    assert "把原话再发一遍就能直接拿到" not in src and "这 10 分钟内不会再要审批" not in src
    assert "原话再发一遍" not in src, "回执里任何一句都不再叫人重发原话去拿文件"


async def test_dash_receipt_says_so_when_files_cannot_be_kept(notes, monkeypatch: pytest.MonkeyPatch) -> None:
    async def _down():
        raise RuntimeError("redis down")
    monkeypatch.setattr("poc_pharma.shared.webauth._get_redis", _down)
    monkeypatch.setattr(ag, "resume_after_approval", lambda row: _res("done", "好了", [PDF])())
    row = {"ticket_id": 26, "agent": "sales", "chat_id": "dash:1:9:main", "task_text": "t"}
    await ag.notify_requester(row, approved=True, by="王总", by_uid=1)
    mine = [n for n in notes if n["to_uid"] == 9][0]["text"]
    assert "没能保存到通知中心" in mine and "下载文件" not in mine and "再发一遍" not in mine


async def test_files_download_endpoint_access(kv, monkeypatch: pytest.MonkeyPatch) -> None:
    """下载接口：经办人本人与本企业老板能下；别人 / 别家企业老板 / 过期 → 404。"""
    from fastapi import HTTPException

    from poc_pharma import dashboard_api as d
    from poc_pharma.shared import tenant
    await ag.stash_files({"ticket_id": 31, "requester_uid": 9, "enterprise_id": 1, "chat_id": "dash:1:9:x",
                          "agent": "sales"}, [PDF, {"name": "大文件.pptx", "too_large": True}])
    out = await d.approval_files(31, user={"user_id": 9, "role": "sales", "enterprise_id": 1})
    assert out["files"] == [{"name": "报价单.pdf", "mime": "application/pdf", "b64": "aGVsbG8="}]
    assert (await d.approval_files(31, user={"user_id": 1, "role": "boss", "enterprise_id": 1}))["files"]
    for u in ({"user_id": 8, "role": "sales", "enterprise_id": 1}, {"user_id": 7, "role": "manager", "enterprise_id": 1}):
        with pytest.raises(HTTPException) as e:
            await d.approval_files(31, user=u)
        assert e.value.status_code == 404
    monkeypatch.setattr(tenant, "is_multi_tenant", _ret(True))
    with pytest.raises(HTTPException):
        await d.approval_files(31, user={"user_id": 5, "role": "boss", "enterprise_id": 2})
    with pytest.raises(HTTPException):
        await d.approval_files(99, user={"user_id": 9, "role": "boss", "enterprise_id": 1})


async def test_stash_respects_size_cap(kv, monkeypatch: pytest.MonkeyPatch) -> None:
    """一张单暂存有上限（缓存库有内存上限）：放不下的那份不存，回执如实写「文件较大没能暂存，请在对话里让同事重新生成」；坏的
    上限配置不崩。"""
    big = {"name": "大图.png", "mime": "image/png", "b64": "A" * 4000}
    monkeypatch.setenv("APPROVAL_FILES_MAX_BYTES", "2000")
    saved = await ag.stash_files({"ticket_id": 33, "requester_uid": 9}, [PDF, big])
    assert saved == ["报价单.pdf"]
    line = ag._files_line(saved, ["报价单.pdf", "大图.png"], ag.oversize_names([PDF, big]))
    assert "下载文件" in line and "「大图.png」文件较大没能暂存，请在对话里让同事重新生成" in line
    monkeypatch.setenv("APPROVAL_FILES_MAX_BYTES", "oops")
    assert ag._files_max_bytes() == ag._FILES_MAX_DEFAULT


def test_notify_panel_offers_download() -> None:
    np_ = (FE / "NotifyPanel.tsx").read_text(encoding="utf-8")
    assert "onFiles?: (n: NotifyView) => Promise<void> | void;" in np_
    assert '/生成了\\s*\\d+\\s*份文件/.test(n.body || "")' in np_ and '(n.body || "").includes("下载文件")' in np_
    app = (FE / "LiquidApp.tsx").read_text(encoding="utf-8")
    assert "await api.approvalFiles(n.ticket)" in app and "onFiles={demo ? undefined" in app
    assert "approvalFiles: (ticket: number) => req(`/api/dashboard/approvals/files/${Number(ticket)}`" in \
        (FE / "api.ts").read_text(encoding="utf-8")
    for f in ("i18n_en.ts", "i18n_ms.ts"):
        s = (FE / f).read_text(encoding="utf-8")
        for k in ("下载文件", "文件已过期（只保留 7 天）或没有下载权限", "已批准 · 结果待确认"):
            assert f'"{k}":' in s, (f, k)


# ══════════ ⑥ 飞书人设凭证回退配置助手 / 没记机器人先试单子所属同事 ══════════

async def test_group_post_falls_back_to_provisioned_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.feishu import group_post
    from poc_pharma.shared import feishu_provision
    for k in ("FEISHU_SALES_APP_ID", "FEISHU_SALES_APP_SECRET", "FEISHU_APP_ID", "FEISHU_APP_SECRET"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(feishu_provision, "all_configured",
                        _ret({"sales": {"app_id": "cli_sales_x", "app_secret": "sec"}}))
    fc = await group_post._client("sales")
    assert fc is not None and fc.app_id == "cli_sales_x" and fc.mock_mode is False
    assert await group_post._client("orchestrator") is None, "别的同事没配就是没配，不拿 Aria 的身份冒名发"
    monkeypatch.setenv("FEISHU_SALES_APP_ID", "cli_env")
    monkeypatch.setenv("FEISHU_SALES_APP_SECRET", "s2")
    assert (await group_post._client("sales")).app_id == "cli_env", "env 配了仍以 env 为准（原口径）"
    monkeypatch.setattr(feishu_provision, "all_configured", _raise(RuntimeError("redis down")))
    monkeypatch.delenv("FEISHU_SALES_APP_ID")
    assert await group_post._client("sales") is None


async def test_plain_text_error_code_is_not_success(monkeypatch: pytest.MonkeyPatch) -> None:
    """机器人不在会话里：卡片和纯文本都回错误码——原来纯文本不看返回码就报成功，回执不会换身份再试。"""
    from poc_pharma.feishu import group_post

    class _FC:
        async def call_api(self, method, path, payload):
            return {"code": 230002, "msg": "bot not in chat"}
    monkeypatch.setattr(group_post, "_client_for", lambda persona: _FC())
    assert await group_post.post_as_persona("sales", "oc_x", "hi") is False
    assert await group_post.dm_as_persona("sales", "ou_x", "hi") is False


async def test_feishu_no_bot_record_tries_ticket_agent_first(notes, monkeypatch: pytest.MonkeyPatch) -> None:
    posted: list[str] = []

    async def _post(persona, chat_id, text):
        posted.append(persona)
        return persona == "orchestrator"
    monkeypatch.setattr("poc_pharma.feishu.group_post.post_as_persona", _post)
    monkeypatch.setattr("poc_pharma.feishu.colleague.chat_bot", _ret(""))
    row = {"ticket_id": 27, "agent": "cockpit", "chat_id": "oc_g", "task_text": "t"}
    assert await ag.notify_requester(row, approved=False, by="老板") is True
    assert posted == ["cockpit", "orchestrator"]


# ══════════ ⑦ 像口令却没认出来 → 确定性格式提示；一次只批一张 ══════════

@pytest.mark.parametrize("text", ["批准 12 号", "批准12号", "驳回 3 天内再提", "同意5", "通过 2", "拒绝3",
                                  "同意 12 号", "同意 12，价格可以", "通过 #2 号方案", "批准 5 个点的方案", "批准",
                                  "批准一下", "驳回这单"])
def test_near_miss_commands_get_format_hint(text: str) -> None:
    assert ag.parse_decision_text(text) is None
    assert ag.decision_hint(text) == ag.DECIDE_FORMAT_HINT


@pytest.mark.parametrize("text", ["批准 12, 13", "批准 12 和 13", "批准12和13", "驳回 12、13", "批准 #12 #13",
                                  "批准所有", "全部批准", "都驳回吧"])
def test_multi_ticket_commands_approve_nothing(text: str) -> None:
    """一句带几个单号：一张都不批（原来批了 #12、把「13」当批注），回一句「一次只批一张」。"""
    assert ag.parse_decision_text(text) is None
    assert ag.decision_hint(text) == ag.DECIDE_MULTI_HINT


@pytest.mark.parametrize("text", ["同意 5 个点的方案，帮我出报价", "通过 2 号方案", "拒绝 3 次就算了", "帮我查下32号订单",
                                  "都批了吗", "批准的那单怎么样了", "批准 32", "驳回 12，价格太低"])
def test_everyday_speech_and_valid_commands_get_no_hint(text: str) -> None:
    assert ag.decision_hint(text) == ""


def test_comment_starting_with_number_still_ok() -> None:
    assert ag.parse_decision_text("驳回 12，3 天后再提") == (False, 12, "3 天后再提")
    assert ag.parse_decision_text("驳回 12，13号那单另说") == (False, 12, "13号那单另说")


async def test_wecom_near_miss_replies_hint_not_ai(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.wecom import service as ws
    out: list[str] = []
    monkeypatch.setattr("poc_pharma.wecom.client.send_text", lambda u, t: (out.append(t), _ret(True)())[1])

    def _no_ai(*a: Any, **k: Any) -> Any:
        raise AssertionError("不该交给 AI")
    monkeypatch.setattr(httpx, "AsyncClient", _no_ai)
    await ws.handle_text("boss1", "批准 12 号")
    await ws.handle_text("boss1", "批准 12, 13")
    assert out == [ag.DECIDE_FORMAT_HINT, ag.DECIDE_MULTI_HINT]


@pytest.fixture
def feishu_wh(monkeypatch: pytest.MonkeyPatch) -> dict:
    import poc_pharma.main as main
    rec: dict[str, list] = {"sent": [], "appr": [], "ai": []}

    async def _true(*a: Any, **k: Any) -> bool:
        return True

    async def _false(*a: Any, **k: Any) -> bool:
        return False

    async def _noop(*a: Any, **k: Any) -> None:
        return None

    async def _send(fc, chat_id, text, **k):
        rec["sent"].append(text)

    async def _appr(route, chat_id, operator, *a):
        rec["appr"].append((route.get("chat_type"), a))

    async def _bg(chat_id, route, message, **k):
        rec["ai"].append(chat_id)

    def _agg(chat_id, responder, route, message, operator, send_ack, **k):
        rec["ai"].append(chat_id)

    async def _canon(oid: str, uni: str) -> str:
        return oid
    monkeypatch.setattr(main, "_route_for", lambda app_id: {"name": "orchestrator", "url": "", "client": None})
    monkeypatch.setattr(main, "_already_processed", _false)
    monkeypatch.setattr(main, "_claim_bind_once", _true)
    monkeypatch.setattr(main, "_feishu_account_status", _ret("active"))
    monkeypatch.setattr(main, "_canonical_open_id", _canon)
    monkeypatch.setattr(main, "_send_reply", _send)
    monkeypatch.setattr(main, "_do_feishu_approval", _appr)
    monkeypatch.setattr(main, "_process_message_bg", _bg)
    monkeypatch.setattr(main, "_agg_schedule", _agg)
    monkeypatch.setattr(main, "_mark_handled", _noop)
    monkeypatch.setattr(main, "_cover_check", _noop)
    from poc_pharma.feishu import colleague
    for f in ("remember_group", "mark_chat_kind", "set_last_agent", "mark_chat_bot", "mark_chat_external"):
        monkeypatch.setattr(colleague, f, _noop)
    monkeypatch.setattr(colleague, "get_last_agent", _ret(None))
    return rec


def _fs_event(msg_id: str, text: str, chat_type: str = "p2p", open_id: str = "ou_boss",
              mentions: list | None = None, snd_tk: str = "") -> dict:
    message: dict[str, Any] = {"chat_id": "oc_c", "message_id": msg_id, "message_type": "text", "chat_type": chat_type,
                               "content": json.dumps({"text": text}, ensure_ascii=False)}
    if mentions is not None:
        message["mentions"] = mentions
    sender: dict[str, Any] = {"sender_type": "user", "sender_id": {"open_id": open_id}}
    hdr: dict[str, Any] = {"event_type": "im.message.receive_v1", "event_id": f"evt_{msg_id}", "app_id": "cli_nova"}
    if snd_tk:
        hdr["tenant_key"] = "tk_home"
        sender["tenant_key"] = snd_tk
    return {"header": hdr, "event": {"message": message, "sender": sender}}


def test_feishu_near_miss_replies_hint_not_ai(feishu_wh, monkeypatch: pytest.MonkeyPatch) -> None:
    """飞书私聊「批准 12 号」：确定性回格式提示，不交给 AI；正确口令照常带上会话类型去批。"""
    from fastapi.testclient import TestClient

    import poc_pharma.main as main
    from poc_pharma.shared import rbac
    monkeypatch.setattr(rbac, "role_of", lambda oid: "sales")
    c = TestClient(main.app)
    assert c.post("/webhook", json=_fs_event("om_h1", "批准 12 号")).json()["msg"] == "feishu approval hint"
    assert feishu_wh["sent"] == [ag.DECIDE_FORMAT_HINT] and feishu_wh["ai"] == []
    # 群里：普通员工没 @ 谁随口说「同意 2」不招来提示（照常走后面的群聊分流）；老板说就回
    c.post("/webhook", json=_fs_event("om_h2", "同意 2", chat_type="group"))
    assert feishu_wh["sent"] == [ag.DECIDE_FORMAT_HINT]
    monkeypatch.setattr(rbac, "role_of", lambda oid: "boss")
    assert c.post("/webhook", json=_fs_event("om_h3", "批准 12 和 13", chat_type="group")).json()["msg"] == \
        "feishu approval hint"
    assert feishu_wh["sent"][-1] == ag.DECIDE_MULTI_HINT
    c.post("/webhook", json=_fs_event("om_h4", "批准 12", chat_type="group"))
    assert feishu_wh["appr"] == [("group", (True, 12, ""))]


def test_feishu_external_member_marks_chat(feishu_wh, monkeypatch: pytest.MonkeyPatch) -> None:
    """外部成员在群里说话 → 记下「外部群」（审批回执不往这种群里贴）。"""
    from fastapi.testclient import TestClient

    import poc_pharma.main as main
    from poc_pharma.feishu import colleague
    marked: list[str] = []

    async def _mark(chat_id):
        marked.append(chat_id)
    monkeypatch.setattr(colleague, "mark_chat_external", _mark)
    r = TestClient(main.app).post("/webhook", json=_fs_event("om_x1", "hello", chat_type="group", snd_tk="tk_other"))
    assert r.json()["msg"] == "external tenant ignored" and marked == ["oc_c"]


# ══════════ ⑧ 待批单不再被 100 条截掉 ══════════

class _SqlConn:
    def __init__(self) -> None:
        self.sql: list[tuple] = []

    async def execute(self, *a: Any) -> None:
        return None

    async def fetch(self, sql: str, *a: Any) -> list:
        self.sql.append((sql, a))
        return []


def _cm(conn: Any):
    @contextlib.asynccontextmanager
    async def _c(*a: Any, **k: Any):
        yield conn
    return _c


async def test_list_all_returns_every_pending_plus_recent(monkeypatch: pytest.MonkeyPatch) -> None:
    conn = _SqlConn()
    monkeypatch.setattr(ag, "get_connection", _cm(conn))
    monkeypatch.setattr(ag, "_schema_ready", True)
    await ag.list_requests(None)
    sql = conn.sql[-1][0]
    assert "status='PENDING' ORDER BY ticket_id DESC LIMIT 500) UNION ALL" in sql
    assert "status<>'PENDING' ORDER BY ticket_id DESC LIMIT 100)" in sql
    assert sql.count("NOT COALESCE(is_test, FALSE)") == 2
    await ag.list_requests("PENDING")
    assert "LIMIT 500" in conn.sql[-1][0]


async def test_approvals_list_does_not_truncate_pending(monkeypatch: pytest.MonkeyPatch) -> None:
    from datetime import UTC, datetime

    from poc_pharma import dashboard_api as d
    now = datetime.now(UTC)
    rows = [{"ticket_id": i, "status": "PENDING" if i <= 130 else "CONSUMED", "agent": "sales", "task_text": "t",
             "reason": "r", "requester": "", "created_at": now, "decided_at": now} for i in range(230, 0, -1)]
    monkeypatch.setattr(ag, "list_requests", _ret(rows))
    monkeypatch.setattr(ag, "outcomes", _ret({}))
    out = await d.approvals_list(all=1, user={"enterprise_id": None, "role": "boss"})   # 角色空不再当老板
    assert len(out["items"]) == 230 and out["pending"] == 130
    assert any(it["ticket"] == 1 and it["status"] == "PENDING" for it in out["items"]), "最早的待批单还在"


# ══════════ ⑨ 其余：追问保留 / 离职员工 / 外部群 / 巡检 / 超时上限 / 前端计时器 / 多位老板 / 老板自己的单 ══════════

def test_not_run_receipt_keeps_colleague_question() -> None:
    row = {"ticket_id": 40, "agent": "client"}
    txt = ag.receipt_text(row, approved=True, by="老板", res={"state": "not_run", "reply": "请问是哪个客户的哪款产品？"},
                          limit=600)
    assert "请问是哪个客户的哪款产品？" in txt and "Iris 这次没有直接办" in txt and "改了内容就要重新审批" in txt


async def test_disabled_requester_not_resumed_nor_messaged(notes, monkeypatch: pytest.MonkeyPatch) -> None:
    """离职（已停用）员工发起的单：不替他办、回执不发给他；老板那句写明原因（也回到老板批复的渠道）。"""
    sent: list = []
    back: list[str] = []
    monkeypatch.setattr(ag, "_requester_state", _ret("disabled"))
    monkeypatch.setattr(ag, "resume_after_approval", _raise(AssertionError("不该续办")))
    monkeypatch.setattr("poc_pharma.wecom.client.send_text", lambda u, t: (sent.append(t), _ret(True)())[1])

    async def _boss_back(line):
        back.append(line)
    row = {"ticket_id": 41, "agent": "sales", "chat_id": "wecom-gone", "task_text": "t", "enterprise_id": 1}
    assert await ag.notify_requester(row, approved=True, by="王总", by_uid=2, boss_reply=_boss_back) is False
    assert sent == []
    assert notes and notes[-1]["to_uid"] == 2 and "经办人账号已停用（离职）" in notes[-1]["text"]
    assert "没有替他办" in notes[-1]["text"] and back and "已停用" in back[0]


async def test_requester_disabled_lookup(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APPROVAL_GATE", "1")
    seen: list = []

    class _C:
        async def fetchval(self, sql, *a):
            seen.append((sql, a))
            return "disabled" if a and a[0] in (7, "ou_gone", "zs") else "active"
    monkeypatch.setattr(ag, "get_connection", _cm(_C()))
    assert await ag._requester_disabled({"requester_uid": 7}) is True
    assert await ag._requester_disabled({"requester_uid": 8}) is False
    assert await ag._requester_disabled({"requester": "ou_gone"}) is True
    assert await ag._requester_disabled({"requester": "wecom:zs"}) is True
    assert await ag._requester_disabled({"requester": ""}) is False
    monkeypatch.setattr(ag, "get_connection", _cm(None))
    assert await ag._requester_disabled({"requester_uid": 7}) is False, "查不了 → 照常（各同事入口另有停用拦截）"


async def test_external_group_receipt_goes_private(notes, monkeypatch: pytest.MonkeyPatch) -> None:
    """外部群里发起的单：回执不贴进群里，私信经办人；私信不了 → 老板那句写明是外部群。"""
    posted: list = []
    dms: list = []

    async def _post(persona, chat_id, text):
        posted.append(chat_id)
        return True

    async def _dm(persona, oid, text):
        dms.append((persona, oid))
        return True
    monkeypatch.setattr("poc_pharma.feishu.group_post.post_as_persona", _post)
    monkeypatch.setattr("poc_pharma.feishu.group_post.dm_as_persona", _dm)
    monkeypatch.setattr("poc_pharma.feishu.colleague.chat_bot", _ret("sales"))
    monkeypatch.setattr(ag, "_feishu_external", _ret(True))
    monkeypatch.setattr(ag, "resume_after_approval", lambda row: _res("done", "好了")())
    row = {"ticket_id": 42, "agent": "sales", "chat_id": "oc_ext", "task_text": "t", "requester": "ou_me"}
    assert await ag.notify_requester(row, approved=True, by="王总", by_uid=1) is True
    assert posted == [] and dms == [("orchestrator", "ou_me")]
    dms.clear()
    row2 = {**row, "requester": ""}
    assert await ag.notify_requester(row2, approved=True, by="王总", by_uid=1) is False
    assert posted == [] and "外部群" in notes[-1]["text"] and "请当面告知" in notes[-1]["text"]


async def test_feishu_external_check_order(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APPROVAL_GATE", "1")
    from poc_pharma.feishu import colleague, group_post
    monkeypatch.setattr(colleague, "chat_external", _ret(False))
    asked: list[str] = []

    async def _info(p, cid):
        asked.append(p)
        return None if p == "sales" else {"external": True}
    monkeypatch.setattr(group_post, "chat_info", _info)
    assert await ag._feishu_external("oc_x", ["sales", "orchestrator"]) is True and asked == ["sales", "orchestrator"]
    monkeypatch.setattr(colleague, "chat_external", _ret(True))
    asked.clear()
    assert await ag._feishu_external("oc_x", ["sales"]) is True and asked == [], "记过外部群就不用再问飞书"
    monkeypatch.setenv("APPROVAL_GATE", "0")
    assert await ag._feishu_external("oc_x", ["sales"]) is False, "单测旁路：不打真接口"


async def test_sweep_does_not_starve_price_page(monkeypatch: pytest.MonkeyPatch) -> None:
    """普通单补续办单独起任务：它还在跑（等同事办完）时，价格页补偿照常一趟趟跑；上一轮没完不叠新一轮。"""
    from poc_pharma.shared import price_page_approval as ppa
    real_sleep = asyncio.sleep
    calls = {"unexec": 0, "resume": 0}
    gate = asyncio.Event()

    async def _sleep(s, *a, **k):
        await real_sleep(0)

    async def _unexec(*a, **k):
        calls["unexec"] += 1
        return 0

    async def _resume(*a, **k):
        calls["resume"] += 1
        await gate.wait()
        return 0
    monkeypatch.setattr(ppa, "sweep_unexecuted", _unexec)
    monkeypatch.setattr(ag, "sweep_unresumed", _resume)
    monkeypatch.setattr(asyncio, "sleep", _sleep)
    task = asyncio.get_running_loop().create_task(ppa.sweep_loop(interval_s=0))
    try:
        for _ in range(200):
            await real_sleep(0)
            if calls["unexec"] >= 5:
                break
        assert calls["unexec"] >= 5 and calls["resume"] == 1
        gate.set()
        for _ in range(200):
            await real_sleep(0)
            if calls["resume"] >= 2:
                break
        assert calls["resume"] >= 2, "上一轮跑完了，下一趟照常补"
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


def test_resume_timeout_capped_below_sweep_threshold(monkeypatch: pytest.MonkeyPatch) -> None:
    assert ag._RESUME_TIMEOUT_MAX + ag._RECHECK_MAX < ag._STALE_RESUME_MIN * 60
    assert f"interval '{ag._STALE_RESUME_MIN} minutes'" in _src("poc_pharma/shared/approval_gate.py")
    monkeypatch.setenv("APPROVAL_RESUME_TIMEOUT_S", "99999")
    assert ag._resume_timeout_from_env() == ag._RESUME_TIMEOUT_MAX
    monkeypatch.setenv("APPROVAL_RESUME_TIMEOUT_S", "10")
    assert ag._resume_timeout_from_env() == ag._RESUME_TIMEOUT_MIN
    monkeypatch.setenv("APPROVAL_RESUME_TIMEOUT_S", "abc")
    assert ag._resume_timeout_from_env() == 300.0
    monkeypatch.setenv("APPROVAL_RESUME_RECHECK_S", "9999")
    assert ag._recheck_delay() == ag._RECHECK_MAX
    assert ag._RESUME_TIMEOUT <= ag._RESUME_TIMEOUT_MAX


def test_frontend_hide_timer_not_reset_by_refresh() -> None:
    app = (FE / "LiquidApp.tsx").read_text(encoding="utf-8")
    seg = app[app.index("const settled = (k: number) =>"):][:1400]
    assert "if (apprHideTimers.current[k]) return;" in seg and "apprHideTimers.current[k] = window.setTimeout(" in seg
    assert "return () => { if (t2) clearTimeout(t2); };" in seg, "effect 重跑只清 5 秒刷新，不清 8 秒收走"
    assert "if (t1) clearTimeout(t1)" not in app


async def test_result_line_goes_to_all_bosses(notes, monkeypatch: pytest.MonkeyPatch) -> None:
    """企业有多位老板：结果那句给每一位（点名到人）；老板批自己发起的单，他已收到回执，其他老板仍收到这句。"""
    monkeypatch.setattr(ag, "_boss_uids", _ret([1, 2, 3]))
    monkeypatch.setattr("poc_pharma.wecom.client.send_text", _ret(True))
    monkeypatch.setattr(ag, "resume_after_approval", lambda row: _res("done", "好了")())
    row = {"ticket_id": 43, "agent": "sales", "chat_id": "wecom-zs", "task_text": "t", "enterprise_id": 1}
    await ag.notify_requester(row, approved=True, by="王总", by_uid=1)
    assert sorted(n["to_uid"] for n in notes if n["text"] == "审批单 #43 已批准并已办好。") == [1, 2, 3]
    notes.clear()
    row2 = {"ticket_id": 44, "agent": "sales", "chat_id": "dash:1:1:main", "task_text": "t", "enterprise_id": 1}
    await ag.notify_requester(row2, approved=True, by="王总", by_uid=1)
    assert [n["to_uid"] for n in notes if "已继续办" in n["text"]] == [1]
    assert sorted(n["to_uid"] for n in notes if n["text"] == "审批单 #44 已批准并已办好。") == [2, 3]


async def test_boss_uids_query(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APPROVAL_GATE", "1")
    seen: list = []

    class _C:
        async def fetch(self, sql, *a):
            seen.append((sql, a))
            return [{"user_id": 1}, {"user_id": 5}]
    monkeypatch.setattr(ag, "get_connection", _cm(_C()))
    assert await ag._boss_uids(None) == [1, 5]
    assert "role='boss'" in seen[-1][0] and "'active'" in seen[-1][0]
    from poc_pharma.shared import tenant
    monkeypatch.setattr(tenant, "is_multi_tenant", _ret(True))
    assert await ag._boss_uids(None) is None, "多租户认不出企业：不查（回落批复人）"
    assert await ag._boss_uids(7) == [1, 5] and seen[-1][1] == (7,)


@pytest.mark.parametrize("chat_id, word", [
    ("relay:workbuddy-secretary:wb:ab12cd34ef56", "WorkBuddy"),
    ("workbuddy-secretary:wb", "WorkBuddy"),
    ("relay:secretary-relay", "WorkBuddy"),
    ("dash:3:goal:sales", "长期目标"),
    ("relay:h0123456789abcdef01234567", "Esther"),
])
async def test_boss_own_tickets_receipt_to_bosses(notes, monkeypatch: pytest.MonkeyPatch, chat_id: str, word: str) -> None:
    """经 WorkBuddy / 秘书接入 / 长期目标 / 转达发起的单：回执直接给老板（这单是你自己发起的），不发「没能送达经办人」。"""
    monkeypatch.setattr(ag, "_boss_uids", _ret([1, 2]))
    monkeypatch.setattr(ag, "resume_after_approval", lambda row: _res("done", "办好了")())
    row = {"ticket_id": 45, "agent": "sales", "chat_id": chat_id, "task_text": "t", "enterprise_id": 3,
           "requester": "ou_boss"}
    assert await ag.notify_requester(row, approved=True, by="王总", by_uid=1) is True
    assert sorted(n["to_uid"] for n in notes) == [1, 2]
    assert all(word in n["text"] and "办好了" in n["text"] for n in notes)
    assert not any("没能送达经办人" in n["text"] for n in notes)
    assert ag.own_source("dash:3:5:main") == "" and ag.own_source("relay:dash:3:5:main") == ""


async def test_decide_hint_only_real_channels_of_this_enterprise(monkeypatch: pytest.MonkeyPatch) -> None:
    """中央多租户上的托管企业用不了中央的飞书 / 企业微信：提示里不写；中央自家企业照写。"""
    from poc_pharma.shared import feishu_provision
    from poc_pharma.wecom import service as ws
    monkeypatch.setattr(feishu_provision, "all_configured", _ret({"orchestrator": {}}))
    monkeypatch.setattr(ws, "configured", lambda: True)
    monkeypatch.setenv("FF_MULTI_TENANT", "1")
    monkeypatch.setenv("CENTRAL_HOME_ENTERPRISE_ID", "5")
    assert await ag.decide_hint(3, eid=7) == ""
    assert await ag.decide_hint(3, eid=None) == ""
    assert await ag.decide_hint(3, eid=5) == "或在飞书/企业微信里直接回「批准 3」/「驳回 3」"
    assert "hint = await decide_hint(int(ticket), eid=eid)" in _src("poc_pharma/shared/approval_gate.py")


def test_account_deletion_new_ticket_is_boss_only() -> None:
    from poc_pharma.shared import notify_format as nf
    t = ("📋 新审批单 #9｜账户管理｜员工申请删除账户\n内容：删除账户申请：张三（138****0000）本人申请删除自己的账户"
         "（个人信息删除权）。\n处理：Lucia「经营概览 → 待我审批」一键批准/驳回。")
    assert nf.audience_for(t) == "boss"
    assert nf.audience_for("📋 新审批单 #8｜Aria｜大额须经老板审批\n内容：给华康出 30 万合同") == "all"
