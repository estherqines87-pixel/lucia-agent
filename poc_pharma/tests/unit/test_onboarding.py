"""开箱上线引导测试：秘书主持·真数知识库定 ready/needs_upload·上传复核。

Redis + knowledge_base 全 mock，纯逻辑离线跑。价格红线正交：本模块只数资料条数、不碰价格。
"""
from __future__ import annotations

import pytest

from poc_pharma.shared import onboarding, webauth


@pytest.fixture(autouse=True)
def _feishu_stage_off(monkeypatch):
    """本文件测的是知识库流程态（ready/needs_upload）——飞书引导阶段显式关。

    FF_FEISHU_ONBOARD 代码默认已开：不钉死会插 feishu_setup 阶段改变状态机路径（CI 裸环境红过·本机全量绿是别的测试把
    =0 泄进 os.environ 掩盖的）。开关开的路径由 test_feishu_provision.py 专测。"""
    monkeypatch.setenv("FF_FEISHU_ONBOARD", "0")


class _FakeRedis:
    def __init__(self) -> None:
        self.kv: dict = {}

    async def set(self, k, v, ex=None):
        self.kv[k] = v
        return True

    async def get(self, k):
        return self.kv.get(k)


@pytest.fixture
def fake_redis(monkeypatch):
    fr = _FakeRedis()

    async def _gr():
        return fr

    monkeypatch.setattr(webauth, "_get_redis", _gr)
    return fr


def _mock_kb(monkeypatch, sources: list[str], chunks: int = 3):
    """mock knowledge_base：ensure_kb_schema no-op + list_sources 回给定资料（带 chunk_count 供核实）。"""
    import poc_pharma.shared.knowledge_base as kb

    async def _ensure():
        return None

    async def _list(scope):
        # 只在 internal scope 放资料，concierge 空——验证跨 scope 分类汇总
        return [{"source_name": n, "chunk_count": chunks} for n in sources] if scope == "internal" else []

    monkeypatch.setattr(kb, "ensure_kb_schema", _ensure)
    monkeypatch.setattr(kb, "list_sources", _list)


async def test_start_with_kb_ready(fake_redis, monkeypatch):
    _mock_kb(monkeypatch, ["公司简介.pdf", "产品手册.docx"])
    await onboarding.start(7)
    st = await onboarding.state(7)
    assert st["state"] == "ready"
    assert st["kb_count"] == 2 and st["internal"] == 2 and st["bad"] == 0
    assert st["speaker"] == "mi"
    assert "全部就绪" in st["message"] and "贵司资料 2 份" in st["message"]


async def test_ready_flags_bad_sources(fake_redis, monkeypatch):
    """核实保险：入库但没切片(chunk_count=0)的资料记为 bad，秘书如实提示建议重传。"""
    _mock_kb(monkeypatch, ["坏文件.pdf"], chunks=0)
    await onboarding.start(7)
    st = await onboarding.state(7)
    assert st["state"] == "ready" and st["bad"] == 1
    assert "未成功入库" in st["message"]


async def test_start_without_kb_needs_upload(fake_redis, monkeypatch):
    _mock_kb(monkeypatch, [])
    await onboarding.start(7)
    st = await onboarding.state(7)
    assert st["state"] == "needs_upload"
    assert st["kb_count"] == 0
    assert "手动" in st["message"] or "上传" in st["message"]


async def test_confirm_uploaded_now_has_kb(fake_redis, monkeypatch):
    _mock_kb(monkeypatch, [])
    await onboarding.start(7)                       # 先空 → needs_upload
    _mock_kb(monkeypatch, ["刚传的资料.pdf"])         # 客户传了
    r = await onboarding.confirm_uploaded(7)
    assert r["state"] == "ready" and r["kb_count"] == 1
    assert "全部就绪" in r["message"]
    assert (await onboarding.state(7))["state"] == "ready"


async def test_confirm_uploaded_still_empty(fake_redis, monkeypatch):
    _mock_kb(monkeypatch, [])
    await onboarding.start(7)
    r = await onboarding.confirm_uploaded(7)
    assert r["state"] == "still_empty"             # 仍没传上 → 提示确认
    assert "仍未检测" in r["message"]
    # 底层状态回落 needs_upload（常态·按钮还在）
    assert (await onboarding.state(7))["state"] == "needs_upload"


async def test_state_none_when_not_started(fake_redis):
    assert (await onboarding.state(999))["state"] == "none"
    assert (await onboarding.state(None))["state"] == "none"


async def test_start_none_eid_noop(fake_redis):
    await onboarding.start(None)   # 不抛
    assert (await onboarding.state(None))["state"] == "none"


def _mock_kb_concierge_only(monkeypatch, n: int = 5):
    """mock：internal 空、concierge 有 n 篇预装对外客服资料（全新客户实况）。"""
    import poc_pharma.shared.knowledge_base as kb

    async def _ensure():
        return None

    async def _list(scope):
        if scope == "internal":
            return []
        return [{"source_name": f"内置对外{i}", "chunk_count": 3} for i in range(n)]

    monkeypatch.setattr(kb, "ensure_kb_schema", _ensure)
    monkeypatch.setattr(kb, "list_sources", _list)


async def test_builtin_concierge_docs_do_not_fake_ready(fake_redis, monkeypatch):
    """回归锁（"感觉像演示的"）：
    全新客户 0 上传时，预装 5 篇对外客服资料绝不能把引导演成"全部就绪"——
    必须走 needs_upload 引导上传，且话术明说内置资料、不冒充贵司资料。"""
    _mock_kb_concierge_only(monkeypatch, 5)
    await onboarding.start(14)
    st = await onboarding.state(14)
    assert st["state"] == "needs_upload", "预装对外资料凑数把就绪门骗过了"
    assert st["internal"] == 0 and st["concierge"] == 5
    assert "内置对外客服资料 5 份" in st["message"]      # 内置的要挑明
    assert "全部就绪" not in st["message"]

    # 上传复核同口径：仍只有预装 → still_empty，不许假就绪
    r = await onboarding.confirm_uploaded(14)
    assert r["state"] == "still_empty"


async def test_ready_message_separates_builtin(fake_redis, monkeypatch):
    """ready 话术必须把「贵司资料」与「系统内置」分开说，绝不合并冒功。"""
    import poc_pharma.shared.knowledge_base as kb

    async def _ensure():
        return None

    async def _list(scope):
        if scope == "internal":
            return [{"source_name": "公司介绍", "chunk_count": 3}]
        return [{"source_name": f"内置{i}", "chunk_count": 3} for i in range(5)]

    monkeypatch.setattr(kb, "ensure_kb_schema", _ensure)
    monkeypatch.setattr(kb, "list_sources", _list)
    await onboarding.start(15)
    st = await onboarding.state(15)
    assert st["state"] == "ready"
    assert "贵司资料 1 份" in st["message"]
    assert "系统内置对外客服资料 5 份" in st["message"]


async def test_fake_ready_self_heals_to_needs_upload(fake_redis, monkeypatch):
    """自愈锁：旧版把 0 上传客户记成 ready(被预装资料骗过·状态存30天)——升级后下次登录必须自动退回 needs_upload 重新引导；真就
    绪(有贵司资料)绝不动。"""
    # 先伪造旧版遗留的假就绪状态(internal=0, concierge=5)
    _mock_kb_concierge_only(monkeypatch, 5)
    await onboarding._set(14, "ready", {"total": 5, "internal": 0, "concierge": 5, "bad": 0})
    await onboarding.start_if_fresh(14)
    st = await onboarding.state(14)
    assert st["state"] == "needs_upload", "假就绪没有自愈"
    assert "上传" in st["message"]

    # 真就绪(有贵司资料)绝不被降级
    _mock_kb(monkeypatch, ["公司简介.pdf"])
    await onboarding._set(15, "ready", {"total": 1, "internal": 1, "concierge": 0, "bad": 0})
    await onboarding.start_if_fresh(15)
    assert (await onboarding.state(15))["state"] == "ready"



async def test_confirm_enters_recognizing_on_projection(fake_redis, monkeypatch):
    """投射客户端:资料核实后进「识别中」,不许直接宣布就绪。"""
    from poc_pharma.shared import soul_builder
    monkeypatch.setenv("SOUL_REMOTE_URL", "https://gw.example")
    monkeypatch.setattr(soul_builder, "fire_from_kb", lambda: None)
    _mock_kb(monkeypatch, ["公司简介.pdf"])
    r = await onboarding.confirm_uploaded(20)
    assert r["state"] == "recognizing"
    assert "认识贵司" in r["message"] and "开工" in r["message"]
    assert "全部就绪" not in r["message"]


async def test_recognizing_flips_ready_only_on_real_receipt(fake_redis, monkeypatch):
    """只有真回执(soul:recognized·识别成功后才写)能转就绪,且就绪话术带真行业。"""
    import json as _json
    import time as _time

    from poc_pharma.shared import soul_builder
    monkeypatch.setenv("SOUL_REMOTE_URL", "https://gw.example")
    monkeypatch.setattr(soul_builder, "fire_from_kb", lambda: None)
    _mock_kb(monkeypatch, ["公司简介.pdf"])
    await onboarding.confirm_uploaded(21)
    assert (await onboarding.state(21))["state"] == "recognizing"   # 没回执→仍在识别中
    fake_redis.kv["soul:recognized"] = _json.dumps(
        {"industry": "教育培训", "t": int(_time.time()) + 1})
    st = await onboarding.state(21)
    assert st["state"] == "ready"
    assert "教育培训" in st["message"] and "正式开工" in st["message"]


async def test_recognizing_auto_retries_never_gives_up(fake_redis, monkeypatch):
    """识别没回执 → 系统自动重试(不允许失败·想尽一切办法完成):诚实报次数、绝不冒充完成、绝不甩给用户手动重试。"""
    from poc_pharma.shared import soul_builder
    monkeypatch.setenv("SOUL_REMOTE_URL", "https://gw.example")
    fired = []
    monkeypatch.setattr(soul_builder, "fire_from_kb", lambda: fired.append(1))
    _mock_kb(monkeypatch, ["公司简介.pdf"])
    await onboarding.confirm_uploaded(22)
    # 把 since 拨回 20 分钟前,模拟识别一直没回执
    import json as _json
    d = _json.loads(fake_redis.kv[onboarding._key(22)])
    d["scan"]["since"] -= 1200
    fake_redis.kv[onboarding._key(22)] = _json.dumps(d)
    st = await onboarding.state(22)
    assert st["state"] == "recognizing"                  # 不放弃:仍在识别中
    assert fired, "没有自动补触发识别"
    st2 = await onboarding.state(22)                     # 下一轮轮询:话术诚实报重试
    assert "自动重试" in st2["message"] and "第 1 次" in st2["message"]
    assert "假装" in st2["message"] and "全部就绪" not in st2["message"]
    # 重试期间真回执到了 → 立即就绪
    import time as _time
    fake_redis.kv["soul:recognized"] = _json.dumps({"industry": "通用", "t": int(_time.time()) + 1})
    assert (await onboarding.state(22))["state"] == "ready"


async def test_non_projection_confirm_unchanged(fake_redis, monkeypatch):
    """非投射端(开发/中央)无识别环节:确认后直接就绪,行为与旧版一致。"""
    monkeypatch.delenv("SOUL_REMOTE_URL", raising=False)
    _mock_kb(monkeypatch, ["公司简介.pdf"])
    r = await onboarding.confirm_uploaded(23)
    assert r["state"] == "ready"


async def test_ledger_result_is_reported_truthfully(fake_redis, monkeypatch):
    """真实播报锁:台账建没建成必须如实进话术——失败要明说,跳过要说因未接飞书。"""
    _mock_kb(monkeypatch, [])

    async def _seed_fail():
        return {"created": 15, "existed": 1, "failed": 2}
    monkeypatch.setattr(onboarding, "_seed_ledgers_best_effort", _seed_fail)
    await onboarding.start(30)
    st = await onboarding.state(30)
    assert "2 张创建失败" in st["message"]          # 失败绝不含糊带过

    async def _seed_skip():
        return {"skipped": "未接飞书"}
    monkeypatch.setattr(onboarding, "_seed_ledgers_best_effort", _seed_skip)
    await onboarding.start(31)
    st = await onboarding.state(31)
    assert "尚未创建" in st["message"] and "飞书" in st["message"]

    async def _seed_ok():
        return {"created": 18, "existed": 0, "failed": 0}
    monkeypatch.setattr(onboarding, "_seed_ledgers_best_effort", _seed_ok)
    _mock_kb(monkeypatch, ["公司简介.pdf"])
    monkeypatch.delenv("SOUL_REMOTE_URL", raising=False)
    await onboarding.start(32)
    st = await onboarding.state(32)
    assert "新建 18 张" in st["message"]


async def test_ledger_failure_spawns_retry(fake_redis, monkeypatch):
    """台账有失败 → 必须挂后台重试任务(不允许失败);全成功则不挂。"""
    _mock_kb(monkeypatch, [])
    spawned = []
    monkeypatch.setattr(onboarding, "_spawn_ledger_retry", lambda eid: spawned.append(eid))

    async def _seed_fail():
        return {"created": 16, "existed": 0, "failed": 2}
    monkeypatch.setattr(onboarding, "_seed_ledgers_best_effort", _seed_fail)
    await onboarding.start(40)
    assert spawned == [40], "台账失败没有挂自动重试"

    async def _seed_ok():
        return {"created": 18, "existed": 0, "failed": 0}
    monkeypatch.setattr(onboarding, "_seed_ledgers_best_effort", _seed_ok)
    await onboarding.start(41)
    assert spawned == [40], "全成功不该挂重试"
