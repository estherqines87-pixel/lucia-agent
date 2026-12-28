"""回归锁：状态一致性 + ZIP 入库明细点名。

① 飞书接入判定单一真相：env 或面板库任一有凭证=已配置；live=真探活(60s 缓存)。
② env 通道角色映射与 main.py 分发器同表；原始 FEISHU_APP_ID 兼容映射到 orchestrator。
③ 面板库压过 env 同名角色。
④ ZIP 内非文档文件必须逐个点名(不再只给总数)——12 个传 5 个入库、7 个不知去向的根治。
"""
import io
import zipfile

import pytest

from poc_pharma.shared import feishu_provision as fp

# ── env 通道角色识别 ──

def test_env_configured_roles_per_role(monkeypatch):
    for k in list(fp._ENV_ROLE_CREDS.values()):
        monkeypatch.delenv(k[0], raising=False)
        monkeypatch.delenv(k[1], raising=False)
    monkeypatch.delenv("FEISHU_APP_ID", raising=False)
    monkeypatch.delenv("FEISHU_APP_SECRET", raising=False)
    monkeypatch.setenv("FEISHU_SALES_APP_ID", "cli_sales123456789")
    monkeypatch.setenv("FEISHU_SALES_APP_SECRET", "s" * 20)
    out = fp.env_configured_roles()
    assert set(out) == {"sales"}
    assert out["sales"]["app_id"] == "cli_sales123456789"


def test_env_original_appid_maps_to_orchestrator(monkeypatch):
    """早期 .env 只有 FEISHU_APP_ID/SECRET（Nova 原始身份）→ 计入 orchestrator 已配置。"""
    for k in list(fp._ENV_ROLE_CREDS.values()):
        monkeypatch.delenv(k[0], raising=False)
        monkeypatch.delenv(k[1], raising=False)
    monkeypatch.setenv("FEISHU_APP_ID", "cli_orig1234567890")
    monkeypatch.setenv("FEISHU_APP_SECRET", "x" * 20)
    out = fp.env_configured_roles()
    assert "orchestrator" in out


def test_env_role_table_matches_specs():
    """env 角色表必须覆盖 app_specs 全部 6 角色（漏一个=那个角色永远被判未接入）。"""
    assert {s["role"] for s in fp.app_specs()} == set(fp._ENV_ROLE_CREDS)


# ── 合并口径：面板库压过 env ──

async def test_all_configured_panel_overrides_env(monkeypatch):
    monkeypatch.setenv("FEISHU_SALES_APP_ID", "cli_fromenv123456")
    monkeypatch.setenv("FEISHU_SALES_APP_SECRET", "e" * 20)

    async def fake_load_all():
        return {"sales": {"app_id": "cli_frompanel1234", "app_secret": "p" * 20, "verify_token": ""}}

    monkeypatch.setattr(fp, "load_all", fake_load_all)
    merged = await fp.all_configured()
    assert merged["sales"]["app_id"] == "cli_frompanel1234"   # 面板(后配)赢


# ── unified_status：单一真相 + 真探活 ──

async def test_unified_status_env_only_counts_as_configured(monkeypatch):
    """命案现场复现：只有 env 凭证(面板库空)——过去助手喊未接入。现在必须 configured=True。"""
    monkeypatch.setenv("FEISHU_ORCHESTRATOR_APP_ID", "cli_env12345678901")
    monkeypatch.setenv("FEISHU_ORCHESTRATOR_APP_SECRET", "z" * 20)

    async def fake_load_all():
        return {}

    async def fake_validate(a, b):
        return True, ""

    monkeypatch.setattr(fp, "load_all", fake_load_all)
    monkeypatch.setattr(fp, "validate_credentials", fake_validate)
    fp._LIVE_CACHE.update({"at": 0.0, "ok": False, "why": "未探测"})
    st = await fp.unified_status()
    assert st["configured"] is True
    assert st["live"] is True
    assert "orchestrator" in st["roles"]


async def test_unified_status_nothing_configured(monkeypatch):
    for k in list(fp._ENV_ROLE_CREDS.values()):
        monkeypatch.delenv(k[0], raising=False)
        monkeypatch.delenv(k[1], raising=False)
    monkeypatch.delenv("FEISHU_APP_ID", raising=False)
    monkeypatch.delenv("FEISHU_APP_SECRET", raising=False)

    async def fake_load_all():
        return {}

    monkeypatch.setattr(fp, "load_all", fake_load_all)
    st = await fp.unified_status()
    assert st["configured"] is False and st["live"] is False


async def test_unified_status_role_status_per_app(monkeypatch):
    """#9/#11:卡片级三态数据源——per-role 探活结果必须逐个透出(''=连通/why=失效)。"""
    for k in list(fp._ENV_ROLE_CREDS.values()):
        monkeypatch.delenv(k[0], raising=False)
        monkeypatch.delenv(k[1], raising=False)
    monkeypatch.delenv("FEISHU_APP_ID", raising=False)
    monkeypatch.delenv("FEISHU_APP_SECRET", raising=False)
    monkeypatch.setenv("FEISHU_ORCHESTRATOR_APP_ID", "cli_ok12345678901")
    monkeypatch.setenv("FEISHU_ORCHESTRATOR_APP_SECRET", "o" * 20)
    monkeypatch.setenv("FEISHU_SALES_APP_ID", "cli_dead345678901")
    monkeypatch.setenv("FEISHU_SALES_APP_SECRET", "d" * 20)

    async def fake_load_all():
        return {}

    async def fake_validate(app_id, secret):
        return (True, "") if app_id.startswith("cli_ok") else (False, "app deleted")

    monkeypatch.setattr(fp, "load_all", fake_load_all)
    monkeypatch.setattr(fp, "validate_credentials", fake_validate)
    fp.bust_live_cache()
    st = await fp.unified_status()
    assert st["role_status"]["orchestrator"] == ""            # 连通
    assert "deleted" in st["role_status"]["sales"]            # 失效带原因(卡片黄标 tooltip 用)
    assert st["live"] is False


def test_bust_live_cache_forces_reprobe():
    fp._LIVE_CACHE["at"] = 999999.0
    fp.bust_live_cache()
    assert fp._LIVE_CACHE["at"] == 0.0


async def test_unified_status_network_error_not_marked_failed(monkeypatch):
    """网络抖动(连不上飞书)≠凭证失效——不置黄、保留上次状态，避免老板断网点「⚡一键」把正常应用误当失效重复建应用。"""
    for k in list(fp._ENV_ROLE_CREDS.values()):
        monkeypatch.delenv(k[0], raising=False)
        monkeypatch.delenv(k[1], raising=False)
    monkeypatch.delenv("FEISHU_APP_ID", raising=False)
    monkeypatch.setenv("FEISHU_ORCHESTRATOR_APP_ID", "cli_net123456789012")
    monkeypatch.setenv("FEISHU_ORCHESTRATOR_APP_SECRET", "n" * 20)

    async def fake_load_all():
        return {}

    async def fake_validate(a, b):
        return False, "暂时连不上飞书开放平台（ConnectError），请稍后重试"

    monkeypatch.setattr(fp, "load_all", fake_load_all)
    monkeypatch.setattr(fp, "validate_credentials", fake_validate)
    fp._LIVE_CACHE.update({"at": 0.0, "ok": True, "why": "上次正常", "per_role": {}})   # 上次是绿
    st = await fp.unified_status()
    assert st["live"] is True                       # 全网络错 → 保留上次绿，绝不误翻黄
    assert st["role_status"]["orchestrator"] == ""  # 网络错角色不标失效（前端不显示"凭证失效"）
    assert "网络" in st["why"]


async def test_unified_status_real_failure_still_marked(monkeypatch):
    """对照：飞书**明确拒绝**凭证（非网络）→ 仍置黄、role_status 带原因（可重配）。"""
    for k in list(fp._ENV_ROLE_CREDS.values()):
        monkeypatch.delenv(k[0], raising=False)
        monkeypatch.delenv(k[1], raising=False)
    monkeypatch.setenv("FEISHU_ORCHESTRATOR_APP_ID", "cli_bad1234567890123")
    monkeypatch.setenv("FEISHU_ORCHESTRATOR_APP_SECRET", "b" * 20)

    async def fake_load_all():
        return {}

    async def fake_validate(a, b):
        return False, "飞书拒绝了该凭证（code=10003：app not found）"

    monkeypatch.setattr(fp, "load_all", fake_load_all)
    monkeypatch.setattr(fp, "validate_credentials", fake_validate)
    fp._LIVE_CACHE.update({"at": 0.0, "ok": True, "why": "", "per_role": {}})
    st = await fp.unified_status()
    assert st["live"] is False                              # 真失效→黄
    assert "拒绝" in st["role_status"]["orchestrator"]      # 带原因，可重配


async def test_primary_credentials_reads_env(monkeypatch):
    """#14 根治:凭证只在 .env(面板库空)时,primary_credentials 必须能取到——
    否则建台账/建 base/拉群全链 no_credentials(状态却显示已接入=摆设)。"""
    for k in list(fp._ENV_ROLE_CREDS.values()):
        monkeypatch.delenv(k[0], raising=False)
        monkeypatch.delenv(k[1], raising=False)
    monkeypatch.delenv("FEISHU_APP_ID", raising=False)
    monkeypatch.delenv("FEISHU_APP_SECRET", raising=False)
    monkeypatch.setenv("FEISHU_ORCHESTRATOR_APP_ID", "cli_envonly1234567")
    monkeypatch.setenv("FEISHU_ORCHESTRATOR_APP_SECRET", "s" * 20)

    async def fake_load_all():
        return {}      # 面板库空

    monkeypatch.setattr(fp, "load_all", fake_load_all)
    cred = await fp.primary_credentials()
    assert cred is not None and cred[0] == "cli_envonly1234567"


async def test_team_chat_env_only_not_no_credentials(monkeypatch):
    """#14:凭证在 env、面板库空 → 拉群不再 no_credentials（改走 all_configured）。"""
    from poc_pharma.feishu import team_chat as tc
    for k in list(fp._ENV_ROLE_CREDS.values()):
        monkeypatch.delenv(k[0], raising=False)
        monkeypatch.delenv(k[1], raising=False)
    monkeypatch.setenv("FEISHU_ORCHESTRATOR_APP_ID", "cli_env98765432101")
    monkeypatch.setenv("FEISHU_ORCHESTRATOR_APP_SECRET", "s" * 20)

    async def fake_load_all():
        return {}

    class _R:
        async def get(self, k):
            return None

    async def fake_redis():
        return _R()

    monkeypatch.setattr(fp, "load_all", fake_load_all)
    monkeypatch.setattr(tc, "_get_redis", fake_redis)
    # FeishuClient 真调飞书会失败→返回异常 error,但**绝不能**是 no_credentials
    r = await tc.ensure_team_chat()
    assert r.get("error") != "no_credentials"


async def test_unified_status_configured_but_dead(monkeypatch):
    """有凭证但飞书换不出 token → configured=True 而 live=False（前端黄灯,不冒充健康）。"""
    monkeypatch.setenv("FEISHU_ORCHESTRATOR_APP_ID", "cli_dead1234567890")
    monkeypatch.setenv("FEISHU_ORCHESTRATOR_APP_SECRET", "d" * 20)

    async def fake_load_all():
        return {}

    async def fake_validate(a, b):
        return False, "飞书拒绝了该凭证"

    monkeypatch.setattr(fp, "load_all", fake_load_all)
    monkeypatch.setattr(fp, "validate_credentials", fake_validate)
    fp._LIVE_CACHE.update({"at": 0.0, "ok": False, "why": "未探测"})
    st = await fp.unified_status()
    assert st["configured"] is True and st["live"] is False
    assert "拒绝" in st["why"]


async def test_unified_status_probe_cached_60s(monkeypatch):
    """探活 60s 缓存：窗口内绝不重复打飞书。

    先清空全部角色 env（全量套件里有模块加载 .env→真实 6 组凭证在环境里，不清会一次刷新打 6 次，断言 1 次就飘）。"""
    calls = {"n": 0}
    for k in list(fp._ENV_ROLE_CREDS.values()):
        monkeypatch.delenv(k[0], raising=False)
        monkeypatch.delenv(k[1], raising=False)
    monkeypatch.delenv("FEISHU_APP_ID", raising=False)
    monkeypatch.delenv("FEISHU_APP_SECRET", raising=False)
    monkeypatch.setenv("FEISHU_ORCHESTRATOR_APP_ID", "cli_cache123456789")
    monkeypatch.setenv("FEISHU_ORCHESTRATOR_APP_SECRET", "c" * 20)

    async def fake_load_all():
        return {}

    async def fake_validate(a, b):
        calls["n"] += 1
        return True, ""

    monkeypatch.setattr(fp, "load_all", fake_load_all)
    monkeypatch.setattr(fp, "validate_credentials", fake_validate)
    fp._LIVE_CACHE.update({"at": 0.0, "ok": False, "why": "未探测"})
    await fp.unified_status()
    await fp.unified_status()
    await fp.unified_status()
    assert calls["n"] == 1


# ── ZIP 明细点名（dashboard_api._expand_zip）──

def _mkzip(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


def test_expand_zip_names_each_skipped_file():
    from poc_pharma.dashboard_api import _expand_zip
    # 多模态批：图片/扫描照片（含 HEIC）已是知识库支持格式（本机识别+精读）→ 不再跳过；跳过点名的口径不变，换成真正不支持的
    # 格式来锁。
    # 全格式批：老版 Excel（.xls）已能本机转换读取 → 不再跳过；换成真正不支持的 .bin 来锁。
    raw = _mkzip({"资料.txt": b"hello", "护照.jpg": b"\xff\xd8\xff", "安装包.exe": b"MZ", "旧表.xls": b"\xd0\xcf",
                  "固件.bin": b"\x00"})
    out, failed = _expand_zip("学生资料.zip", raw, 20 * 1024 * 1024)
    assert [n for n, _ in out] == ["资料.txt", "护照.jpg", "旧表.xls"]
    named = {f["name"] for f in failed}
    assert "安装包.exe" in named and "固件.bin" in named    # 逐个点名,不再只报总数
    assert all("不支持的格式" in f["note"] for f in failed)


def test_expand_zip_ok_files_pass_through():
    from poc_pharma.dashboard_api import _expand_zip
    raw = _mkzip({"a.pdf": b"%PDF-1.4 fake", "b.docx": b"PK\x03\x04fake"})
    out, failed = _expand_zip("docs.zip", raw, 20 * 1024 * 1024)
    assert {n for n, _ in out} == {"a.pdf", "b.docx"}
    assert failed == []


if __name__ == "__main__":
    pytest.main([__file__, "-q"])
