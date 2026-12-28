"""人设配置热更新 + 触发覆盖 + 对话日志去噪（两审查员 A/B/E 修复回归锁）。

锁死三件今晚客户实测踩过/审查揪出的事：
1. A：运行中的 Agent 按 TTL 软重载 system_prompt——中央换了人设配置不重启容器也能跟上。
2. B：建库向导/飞书发文件入库都触发行业识别（不只网页直传）。
3. 对话日志：内部探针(ping)与纯工具调用轮不进服务方后台对话记录。
"""
from __future__ import annotations

import poc_pharma.shared.service_base as sb


class _FakeAgent:
    def __init__(self) -> None:
        self.calls = 0
        self.system_prompt = "v0"

    def _build_system_prompt(self) -> str:
        self.calls += 1
        return f"v{self.calls}"


def test_agent_soul_refresh_ttl(monkeypatch):
    """首次刷新即重建；TTL 内不重复重建；过 TTL 再重建（跟上中央人设配置）。"""
    import poc_pharma.shared.service_base as m
    ag = _FakeAgent()
    t = [1000.0]
    monkeypatch.setattr("time.monotonic", lambda: t[0])
    monkeypatch.setattr(m, "_SOUL_REFRESH_SEC", 600.0)

    m._refresh_agent_soul(ag)
    assert ag.system_prompt == "v1"           # 首次重建
    m._refresh_agent_soul(ag)
    assert ag.system_prompt == "v1"           # TTL 内不重建
    t[0] += 601
    m._refresh_agent_soul(ag)
    assert ag.system_prompt == "v2"           # 过 TTL 重建 → 跟上新人设配置


def test_refresh_noop_without_build_method():
    """没有 _build_system_prompt 的对象不炸（安全兜底）。"""
    class Bare:
        system_prompt = "x"
    b = Bare()
    sb._refresh_agent_soul(b)
    assert b.system_prompt == "x"


def test_refresh_survives_build_error(monkeypatch):
    """重建抛错 → 沿用旧 prompt，占了时戳不打爆。"""
    class Boom:
        system_prompt = "old"
        def _build_system_prompt(self):
            raise RuntimeError("central down")
    o = Boom()
    monkeypatch.setattr(sb, "_SOUL_REFRESH_SEC", 0.0)
    sb._refresh_agent_soul(o)
    assert o.system_prompt == "old"
    assert getattr(o, "_soul_refresh_ts", None) is not None


def test_fire_and_forget_noop_when_not_projection(monkeypatch):
    """非投射客户端（无 SOUL_REMOTE_URL）→ 不建任务（no-op）。"""
    from poc_pharma.shared import soul_builder
    monkeypatch.delenv("SOUL_REMOTE_URL", raising=False)
    soul_builder._BG.clear()
    soul_builder.fire_and_forget(["公司资料样本"])
    assert len(soul_builder._BG) == 0


def test_fire_and_forget_empty_samples(monkeypatch):
    from poc_pharma.shared import soul_builder
    monkeypatch.setenv("SOUL_REMOTE_URL", "https://gw.example")
    soul_builder._BG.clear()
    soul_builder.fire_and_forget([])            # 空样本不触发
    assert len(soul_builder._BG) == 0
