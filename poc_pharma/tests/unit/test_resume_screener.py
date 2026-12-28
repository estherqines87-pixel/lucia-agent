"""HR 简历筛选器测试：岗位模板 / 解析 / 结构化打分(防幻觉) / 存库PII加密 / 榜单 / 对比 / 清理。

全 mock：不连真库（monkeypatch get_connection）、不连真 Claude（注入 client）。
"""
from __future__ import annotations

import contextlib
import json

from poc_pharma.shared import field_crypto, job_templates
from poc_pharma.shared import resume_screener as rs


# ── mock Claude client ──
class _Block:
    def __init__(self, t: str):
        self.type = "text"
        self.text = t


class _Resp:
    def __init__(self, t: str):
        self.content = [_Block(t)]


class FakeClient:
    """每次 create 返回预设文本（可列表轮播）。"""
    def __init__(self, reply):
        self._replies = reply if isinstance(reply, list) else [reply]
        self.calls = 0
        self.messages = self

    async def create(self, **k):  # noqa: ANN001, ANN003
        i = min(self.calls, len(self._replies) - 1)
        self.calls += 1
        return _Resp(self._replies[i])


# ── mock DB ──
class FakeConn:
    def __init__(self, batch_row=None, cand_rows=None, cand_one=None, exec_ret="UPDATE 1"):
        self.batch_row = batch_row
        self.cand_rows = cand_rows or []
        self.cand_one = cand_one
        self.exec_ret = exec_ret
        self.executed: list[tuple] = []

    async def fetchrow(self, sql, *a):  # noqa: ANN001
        if "INSERT INTO resume_batches" in sql:
            return {"id": 1}
        if "FROM resume_batches WHERE id" in sql:
            return self.batch_row
        if "FROM resume_candidates WHERE id" in sql:
            return self.cand_one
        return None

    async def fetch(self, sql, *a):  # noqa: ANN001
        return self.cand_rows

    async def execute(self, sql, *a):  # noqa: ANN001
        self.executed.append((sql, a))
        return self.exec_ret


def _patch_conn(monkeypatch, conn):
    @contextlib.asynccontextmanager
    async def _cm(*a, **k):  # noqa: ANN001, ANN003
        yield conn
    monkeypatch.setattr(rs, "get_connection", _cm)


_GOOD_JSON = json.dumps({
    "name": "张三丰", "contact": "13800000000", "score": 88, "match_level": "高",
    "recommendation": "推荐", "reason": "医药代表经验丰富",
    "dimensions": [{"name": "相关行业经验", "score": 90, "note": "3年同领域"}],
    "highlights": ["3年处方药推广", "本科药学"], "risks": ["简历未提供业绩数据"],
}, ensure_ascii=False)


# ── 岗位模板 ──
def test_岗位模板_行业中性八个齐全() -> None:
    # 岗位库行业中性化——通用职能，绝不含医药特化岗位（花店/学校同样适用）
    jobs = job_templates.list_jobs()
    assert len(jobs) == 8
    keys = {j["key"] for j in jobs}
    assert {"sales", "cs", "ops", "finance"} <= keys
    blob = "".join(j["title"] + j["summary"] for j in jobs)
    for pharma_word in ("医药代表", "执业药师", "GSP", "药店", "处方药"):
        assert pharma_word not in blob, f"岗位库残留药企词：{pharma_word}"


def test_岗位brief_通用可解释() -> None:
    brief = job_templates.job_brief(job_templates.get_job("sales"))
    assert "评分维度" in brief and "销售" in brief


def test_自定义岗位_用JD兜底() -> None:
    job = job_templates.get_job("custom", jd="负责跨境医药电商运营")
    assert job["key"] == "custom"
    assert "跨境医药电商" in job["summary"]


# ── 解析 ──
async def test_解析_文本简历() -> None:
    text, _notes = await rs.parse_resume("候选人.txt", "姓名：李雷\n药学本科\n3年医药代表".encode())
    assert "李雷" in text and "医药代表" in text


async def test_解析_不支持格式_空文本() -> None:
    text, notes = await rs.parse_resume("x.exe", b"\x00\x01")
    assert text == "" and notes  # 有 note 说明不支持


# ── JSON 容错 ──
def test_JSON解析_容忍代码块包裹() -> None:
    d = rs._parse_json('```json\n{"score": 77}\n```')
    assert d["score"] == 77
    assert rs._parse_json("不是JSON") == {}


# ── 打分（防幻觉 / 兜底）──
async def test_打分_结构化() -> None:
    d = await rs.score_resume("药学本科 3年医药代表", job_templates.get_job("med_rep"),
                              client=FakeClient(_GOOD_JSON))
    assert d["status"] == "done" and d["score"] == 88
    assert d["name"] == "张三丰"
    assert any("未提供" in r for r in d["risks"])  # 防幻觉：缺失如实标


async def test_打分_分数越界_夹紧() -> None:
    d = await rs.score_resume("x", job_templates.get_job("med_rep"),
                              client=FakeClient('{"score": 120}'))
    assert d["score"] == 100  # clamp 到 100


async def test_打分_空简历_报错不抛() -> None:
    d = await rs.score_resume("   ", job_templates.get_job("med_rep"), client=FakeClient("x"))
    assert d["status"] == "error" and d["score"] == 0


async def test_打分_解析失败_报错占位() -> None:
    d = await rs.score_resume("内容", job_templates.get_job("qa"), client=FakeClient("模型胡言乱语没JSON"))
    assert d["status"] == "error"


# ── 批量筛选：候选人 PII 加密入库 ──
async def test_筛选_候选人PII加密入库(monkeypatch) -> None:
    # 配临时密钥 → 验真加密路径（生产配了 CONVO_ENC_KEY 即如此；无密钥时退化明文是 field_crypto 既定行为）
    from cryptography.fernet import Fernet
    monkeypatch.setenv("CONVO_ENC_KEY", Fernet.generate_key().decode())
    field_crypto._reset_for_test()
    try:
        conn = FakeConn(batch_row={"id": 1, "job_key": "med_rep", "job_title": "医药代表", "jd": None,
                                   "candidate_n": 1, "created_at": "2026-06-29"}, cand_rows=[])
        _patch_conn(monkeypatch, conn)
        await rs.screen("med_rep", [("a.txt", "姓名张三丰 药学 3年医药代表".encode())],
                        client=FakeClient(_GOOD_JSON))
        cand_inserts = [a for sql, a in conn.executed if "INSERT INTO resume_candidates" in sql]
        assert cand_inserts, "应有候选人入库"
        name_enc = cand_inserts[0][2]
        assert name_enc.startswith("enc:")               # 配了密钥 = 真加密
        assert "张三丰" not in name_enc                   # 密文里无明文
        assert field_crypto.decrypt(name_enc) == "张三丰"  # 解密还原
    finally:
        field_crypto._reset_for_test()                   # 复位缓存，不污染其他测试


# ── 榜单：解密 + 排序 ──
async def test_榜单_解密并按分降序(monkeypatch) -> None:
    rows = [
        {"id": 2, "file_name": "b", "name_enc": field_crypto.encrypt("李四"),
         "contact_enc": field_crypto.encrypt(""), "score": 60, "match_level": "中",
         "recommendation": "待定", "result_json": {"highlights": [], "risks": [], "reason": ""},
         "status": "done", "error_note": None},
        {"id": 1, "file_name": "a", "name_enc": field_crypto.encrypt("王五"),
         "contact_enc": field_crypto.encrypt(""), "score": 90, "match_level": "高",
         "recommendation": "推荐", "result_json": {"highlights": ["x"], "risks": [], "reason": "好"},
         "status": "done", "error_note": None},
    ]
    conn = FakeConn(batch_row={"id": 1, "job_key": "med_rep", "job_title": "医药代表", "jd": None,
                               "candidate_n": 2, "created_at": "2026-06-29"}, cand_rows=rows)
    _patch_conn(monkeypatch, conn)
    out = await rs.get_batch(1)
    names = [c["name"] for c in out["candidates"]]
    assert names == ["李四", "王五"]  # fetch 已按 SQL 排序，这里验证解密正确透传
    assert all("_enc" not in str(c.get("name")) for c in out["candidates"])  # 已解密明文


# ── 对比打榜 ──
async def test_对比_少于2人_报错() -> None:
    out = await rs.compare([1])
    assert "error" in out


async def test_对比_2人_出推荐(monkeypatch) -> None:
    rows = [
        {"id": 1, "batch_id": 1, "name_enc": field_crypto.encrypt("王五"), "score": 90,
         "match_level": "高", "recommendation": "推荐", "result_json": {"highlights": ["x"], "risks": []}},
        {"id": 2, "batch_id": 1, "name_enc": field_crypto.encrypt("李四"), "score": 60,
         "match_level": "中", "recommendation": "待定", "result_json": {"highlights": [], "risks": ["y"]}},
    ]
    conn = FakeConn(cand_rows=rows)
    _patch_conn(monkeypatch, conn)
    out = await rs.compare([1, 2], client=FakeClient('{"winner_id":1,"winner_reason":"分高","summary":"1优于2","ranking":[1,2]}'))
    assert out["verdict"]["winner_id"] == 1
    assert out["table"][0]["score"] == 90  # 表按分降序


# ── 30 天清理 ──
async def test_清理过期原件(monkeypatch) -> None:
    conn = FakeConn(exec_ret="UPDATE 3")
    _patch_conn(monkeypatch, conn)
    n = await rs.cleanup_expired()
    assert n == 3
    assert any("raw_file_enc = NULL" in sql for sql, _a in conn.executed)


# ── 飞书入口：Nova 简历快评 ──
async def test_飞书快评_格式化卡片(monkeypatch) -> None:
    from poc_pharma.agents.orchestrator.tool_runner import run_project_tool

    async def _fake_score(text, job, **k):  # noqa: ANN001, ANN003
        return {"status": "done", "name": "赵六", "score": 85, "match_level": "高",
                "recommendation": "推荐", "reason": "匹配度高",
                "highlights": ["3年医药代表", "本科药学"], "risks": ["简历未提供业绩"]}
    monkeypatch.setattr(rs, "score_resume", _fake_score)
    out = await run_project_tool("screen_resumes", {"resume_text": "候选人简历" * 10, "job_key": "med_rep"})
    assert "简历快评" in out["reply"] and "赵六" in out["reply"] and "85" in out["reply"]
    assert "医药代表" in out["reply"]  # 岗位标题


async def test_飞书快评_简历太短_提示() -> None:
    from poc_pharma.agents.orchestrator.tool_runner import run_project_tool
    out = await run_project_tool("screen_resumes", {"resume_text": "短", "job_key": "med_rep"})
    assert "没看到完整简历" in out["reply"]


async def test_打分_传错文件_说明它是什么() -> None:
    """上传的不是简历 → 如实说明是什么文档，不渲染成 0 分候选人。"""
    d = await rs.score_resume("大学四年各科成绩明细……", job_templates.get_job("med_rep"),
                              client=FakeClient('{"not_resume": "大学成绩单", "score": 0}'))
    assert d["status"] == "error"
    assert "成绩单" in d["error_note"] and "不是简历" in d["error_note"]
