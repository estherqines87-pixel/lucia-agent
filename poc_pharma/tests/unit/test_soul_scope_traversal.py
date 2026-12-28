"""跨企业人设配置读取（路径穿越）回归锁—— 真实漏洞。

中央 /soul 的 agent_role（及空行业分支的 store）由客户端完全控制，直接拼进服务端文件路径 →
`agent_role=../jinnang/store/ent_5` 可读到【别家企业】企业专属配置 yaml（eid 自增可枚举=扒光同中央所有企业企业专属配置）。
修：jinnang_loader 单一咽喉白名单守卫 + 网关 _safe 拒 ent_ 前缀。
"""
from __future__ import annotations

from pathlib import Path

import pytest

from poc_pharma.jinnang import jinnang_loader as jl

_BASE = Path(jl.__file__).parent


@pytest.fixture(autouse=True)
def _local(monkeypatch):
    monkeypatch.delenv("SOUL_REMOTE_URL", raising=False)
    monkeypatch.delenv("JINNANG_ROLE_PREFIX", raising=False)


# ---------------- 穿越被拒 ----------------

@pytest.mark.parametrize("evil", [
    "../jinnang/store/ent_5",
    "../store/ent_5",
    "../../etc/passwd",
    "..\\..\\x",
    "a/b",
    "role.yaml",          # 带扩展名=含点，拒
    "..",
])
def test_agent_role_穿越一律拒(evil):
    with pytest.raises(FileNotFoundError):
        jl.load_jinnang(universal_name="generic_base", industry_name="generic_business",
                        store_name="generic_demo", agent_role=evil, base_dir=_BASE)


@pytest.mark.parametrize("evil", ["../store/ent_5", "../../x", "a/b", "x\\y", ".."])
def test_scope三层穿越一律拒(evil):
    with pytest.raises(FileNotFoundError):
        jl.load_jinnang(universal_name=evil, industry_name="generic_business",
                        store_name="generic_demo", base_dir=_BASE)
    with pytest.raises(FileNotFoundError):
        jl.load_jinnang(universal_name="generic_base", industry_name="generic_business",
                        store_name=evil, base_dir=_BASE)


# ---------------- 合法 scope 不误伤 ----------------

def test_guard_scope放行合法名():
    for ok in ("generic_base", "pharma_wholesale", "sales_role", "ent_5", "edu_client_role"):
        assert jl._guard_scope(ok, "x") == ok


def test_guard_scope拒穿越():
    for bad in ("../x", "a/b", "x\\y", "..", "a.b", "", "a b"):
        with pytest.raises(FileNotFoundError):
            jl._guard_scope(bad, "x")


if __name__ == "__main__":
    pytest.main([__file__, "-q"])
