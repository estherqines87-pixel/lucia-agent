"""RBAC 覆盖边界：dashboard `/ask` 的 RBAC 主体只认飞书 open_id，**网页注册未绑飞书**的员工 open_id 为空 → `can_use` 把他
  当「定时任务/系统调用」放行**全部**工具。实测未被利用（价格红线+产品知识+Nova 正交挡下），但覆盖面确实漏了。修＝补一
  条只传身份、不传角色的网页身份线（`web:{user_id}`），角色仍由各进程查 app_users 权威表——**绝不接受调用方自报角色**。
  安全响应头：nginx `add_header` 子块不继承父块，两个 location 各有 Cache-Control →server 层写的两个安全头对所有真实请
  求一个都没发出（写了等于没写）。修＝每个 location 重复整套。`/soul` 错误回显 `FileNotFoundError` 原文，含服务端绝对
  路径 → 脱路径只回请求参数。
"""
from __future__ import annotations

import pathlib

import pytest

from poc_pharma.shared import rbac
from poc_pharma.shared.operator_context import current_operator, current_web_uid

ROOT = pathlib.Path(__file__).resolve().parents[3]
MAIN_SRC = (ROOT / "poc_pharma" / "main.py").read_text(encoding="utf-8")


# ══════════ RBAC 主体覆盖网页会话 ══════════

@pytest.fixture
def _rbac_on(monkeypatch):
    """开 RBAC（默认关）并清角色缓存；每例后复原 contextvar，防泄漏到别的用例。"""
    monkeypatch.setattr(rbac, "_enabled", lambda: True)
    rbac._USER_ROLES.clear()
    rbac._ADMIN_ROLES.clear()
    t1, t2 = current_operator.set(""), current_web_uid.set("")
    try:
        yield
    finally:
        current_operator.reset(t1)
        current_web_uid.reset(t2)
        rbac._USER_ROLES.clear()
        rbac._ADMIN_ROLES.clear()


def test_web_user_no_openid_is_no_longer_treated_as_system(_rbac_on):
    """核心回归：网页员工（open_id 空）不再被当系统调用放全权。

    default 角色＝只读，所以销售类写工具必须被拦。
    """
    rbac._USER_ROLES["web:77"] = "default"
    current_web_uid.set("77")

    assert rbac.can_use("generate_contract") is False, "网页员工仍被放行=FIND-3 回归"
    assert rbac.can_use("query_product") is True, "只读工具照旧可用（别误伤）"


def test_web_user_role_is_honored(_rbac_on):
    """网页身份按其**真实角色**判定：销售能出合同，仍不能碰经营分析。"""
    rbac._USER_ROLES["web:88"] = "sales"
    current_web_uid.set("88")

    assert rbac.can_use("generate_contract") is True
    assert rbac.can_use("analyze_sales") is False


def test_web_boss_keeps_full_access(_rbac_on):
    """老板（网页登录、未绑飞书）必须仍是全权——改严了＝功能变摆设。"""
    rbac._USER_ROLES["web:1"] = "boss"
    current_web_uid.set("1")

    for tool in ("generate_contract", "analyze_sales", "generate_financial_report"):
        assert rbac.can_use(tool) is True, f"老板被误锁：{tool}"


def test_real_system_call_still_allowed(_rbac_on):
    """不误伤：定时任务/晨会（既无 open_id 也无 web_uid）照旧放行。"""
    assert rbac.subject_key() == ""
    assert rbac.can_use("generate_contract") is True


def test_feishu_openid_takes_precedence(_rbac_on):
    """飞书路径行为完全不变：open_id 有值时以它为准，web_uid 不参与判定。"""
    rbac._USER_ROLES["ou_sales"] = "sales"
    rbac._USER_ROLES["web:99"] = "boss"      # 就算网页键是 boss 也不该被采信
    current_operator.set("ou_sales")
    current_web_uid.set("99")

    assert rbac.subject_key() == "ou_sales"
    assert rbac.can_use("analyze_sales") is False, "open_id 必须优先于 web_uid"


def test_unknown_web_user_falls_back_to_default_role(_rbac_on):
    """未知网页身份落 default（只读）＝fail-closed，绝不因查不到角色就放行。"""
    current_web_uid.set("does-not-exist")

    assert rbac.role_of("web:does-not-exist") == "default"
    assert rbac.can_use("generate_contract") is False


def test_role_is_never_taken_from_caller():
    """安全契约：/ask 请求体**不得**有角色字段——角色只能由本进程查权威表。

    否则等于让调用方自报权限（打到 Agent 端口即可伪造 boss）。
    """
    from poc_pharma.shared.service_base import AskRequest

    fields = set(AskRequest.model_fields)
    assert "web_uid" in fields, "身份线字段缺失＝FIND-3 修复没接上"
    for banned in ("role", "roles", "rbac_role", "is_boss", "permissions"):
        assert banned not in fields, f"/ask 出现可伪造的角色字段：{banned}"


def test_ask_forwards_identity_on_every_path():
    """dashboard 每个转发点都要带 web_uid——漏一条链路＝那条路上修复失效。"""
    dash = (ROOT / "poc_pharma" / "dashboard_api.py").read_text(encoding="utf-8")
    # 四处转发里，三处网页会话路径必须带 web_uid（第四处是秘书 env operator，非网页会话）
    assert dash.count('"web_uid": web_uid') >= 3, "转发点漏带 web_uid"
    assert dash.count('web_uid=web_uid') >= 3, "helper 调用漏传 web_uid"


def test_role_source_registers_web_key():
    """角色源必须同时登记 web:{user_id} 键，且不再把未绑飞书的员工整批排除。"""
    src = (ROOT / "poc_pharma" / "shared" / "rbac.py").read_text(encoding="utf-8")
    assert 'f"web:{r[' in src, "app_users 刷新未登记 web: 键"
    assert "WHERE feishu_open_id <> '' AND status='active'" not in src, (
        "仍在按 feishu_open_id 非空过滤 → 网页员工无角色可查"
    )


# ══════════ 安全响应头 ══════════

_MUST_HEADERS = [
    "X-Content-Type-Options", "X-Frame-Options", "Referrer-Policy",
    "Strict-Transport-Security", "Permissions-Policy", "Content-Security-Policy",
]


def test_vercel_headers_keep_microphone():
    """Vercel 演示站的安全头是**第三处**配置（nginx / main 之外），口径必须一致。

    发布 时才发现它写的是 `microphone=` ＝ 演示站上语音输入功能一直是死的——正是 nginx 侧特意避开的坑，这份早就踩了。安
    全头有几处配置就要核几处。
    """
    import json
    v = json.loads((ROOT / "frontend" / "vercel.json").read_text(encoding="utf-8"))
    pp = [x["value"] for h in v.get("headers", []) for x in h.get("headers", [])
          if x.get("key") == "Permissions-Policy"]
    assert pp, "vercel.json 未配 Permissions-Policy"
    for policy in pp:
        assert "microphone=(self)" in policy, "Vercel 禁了 microphone → 演示站语音输入会死"


def test_vercel_csp_does_not_strangle_api():
    """Vercel 的 CSP 写了 default-src，必须靠显式 connect-src 兜住跨域 API，否则演示站调不通后端。"""
    import json
    v = json.loads((ROOT / "frontend" / "vercel.json").read_text(encoding="utf-8"))
    csp = [x["value"] for h in v.get("headers", []) for x in h.get("headers", [])
           if x.get("key") == "Content-Security-Policy"]
    assert csp, "vercel.json 未配 CSP"
    for policy in csp:
        if "default-src" in policy:
            assert "connect-src" in policy, "写了 default-src 却没放开 connect-src → API 全断"


def test_main_adds_security_headers():
    """后端也要自带安全头：实测 CF 边缘没补任何一个，这层是唯一一层。"""
    assert "_security_headers" in MAIN_SRC and "_SEC_HEADERS" in MAIN_SRC
    for h in ("X-Content-Type-Options", "X-Frame-Options", "Referrer-Policy",
              "Content-Security-Policy"):
        assert h in MAIN_SRC, f"main 安全头缺 {h}"
    assert 'resp.headers["Server"]' in MAIN_SRC, "未改写 Server 头 → 外泄 uvicorn"
    assert "setdefault" in MAIN_SRC, "必须 setdefault，不能覆盖路由已显式设的头"


def test_main_hsts_only_on_https():
    """HSTS 只在 https 上加：私有化客户可能走内网 http，给 http 打 HSTS 会把浏览器锁死。"""
    seg = MAIN_SRC[MAIN_SRC.index("async def _security_headers"):]
    seg = seg[:1200]
    assert "Strict-Transport-Security" in seg
    assert "https" in seg and ("x-forwarded-proto" in seg or "url.scheme" in seg), (
        "HSTS 未做 https 条件判断"
    )


# ══════════ soul 错误不泄内部路径 ══════════
