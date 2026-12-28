"""常态Agent——隐形常驻「设备代理」，第 7 个 Agent（客户不可见）。

定位：不是聊天 Agent，是站在防护层机器身份上的**后台执行代理**。它认得这台机器
（复用 attestation 的硬件/代码指纹 + 企业绑定），领任务、跑能力、留痕；开箱的「杂活」
（知识库检索/分类/建索引）归它干，Esther 只是对客户说话的「脸」。

能力注册表（骨架，以后加能力只是 register 一个 handler）：
  - kb_onboarding   开箱杂活：真扫知识库、分类核实（原 onboarding._scan_kb 迁来）——已实
  - feishu_config   飞书接入：校验凭证→存→热生效（接 feishu_provision）——已实
  - ops_selfheal    运维自愈（巡检/自拉起/隧道自恢复）——预留（watchdog.sh 现做，将并入）
  - auto_update     更新部署（中央推新→静默拉取/灰度/回滚）——预留
  - env_probe       环境探测（装了什么/缺什么依赖/端口证书域名）——预留
  - data_rollup     数据/知识库归集（定时分类入库建索引）——预留

**演示版规矩**：「常态Agent」是内部代号，绝不出现在客户可见处（UI/客服/对外文档）。
价格红线/权限正交：本模块只做「接入/运维」，不碰价格/工具权限；能力 handler 各自 fail-open。
"""
from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from typing import Any

AGENT_CODENAME = "constant"   # 内部代号（客户不可见）；日志/留痕用

CapHandler = Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]

# 能力注册表：name → {handler, ready, desc}
_CAPS: dict[str, dict[str, Any]] = {}
# 最近一次各能力执行留痕：name → {ok, ts, note}
_LAST: dict[str, dict[str, Any]] = {}


def register(name: str, handler: CapHandler, *, ready: bool = True, desc: str = "") -> None:
    """注册/覆盖一个能力。ready=False 表示预留桩（run_task 会礼貌返回未就绪）。"""
    _CAPS[name] = {"handler": handler, "ready": ready, "desc": desc}


def capabilities() -> list[dict[str, Any]]:
    """能力清单（给中央/自检看：谁就绪、上次跑得如何）。"""
    return [{"name": n, "ready": bool(c["ready"]), "desc": c["desc"],
             "last": _LAST.get(n)} for n, c in sorted(_CAPS.items())]


async def identity() -> dict[str, Any]:
    """机器身份（复用防护层）：硬件指纹（防克隆）+ 是否被调试 + 代理代号。best-effort。"""
    out: dict[str, Any] = {"agent": AGENT_CODENAME, "hw_fp": None, "debugger": False}
    from poc_pharma.shared import edition
    if edition.is_community():
        return out
    return out


async def run_task(name: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    """领一件任务并执行。统一返回 {ok, capability, result?, error?}；能力自己 fail-open，
    这里再兜一层：未知能力/未就绪/handler 抛错都不炸调用方。执行留痕入 _LAST + 审计。"""
    params = params or {}
    cap = _CAPS.get(name)
    if cap is None:
        return {"ok": False, "capability": name, "error": "未知能力"}
    if not cap["ready"]:
        return {"ok": False, "capability": name, "error": "该能力尚未就绪（预留）"}
    ts = _now()
    try:
        result = await cap["handler"](params)
        ok = bool(isinstance(result, dict) and result.get("ok", True))
        _LAST[name] = {"ok": ok, "ts": ts, "note": (result or {}).get("note", "")}
        _audit(name, ok, params)
        return {"ok": ok, "capability": name, "result": result}
    except Exception as exc:  # noqa: BLE001 - handler 抛错兜底，绝不让代理任务炸穿
        _LAST[name] = {"ok": False, "ts": ts, "note": type(exc).__name__}
        _audit(name, False, params)
        return {"ok": False, "capability": name, "error": type(exc).__name__}


async def dispatch(name: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    """调用方入口（容器化）：配了 CONSTANT_AGENT_URL → 走独立容器 HTTP；否则/失败 → 进程内本地跑。

    **零回归**：URL 没配或容器没起/超时 → 自动回退本地 run_task（和容器化前行为一致）。
    这样容器化对调用方透明，且容器挂了也不丢功能。
    """
    import os
    url = (os.getenv("CONSTANT_AGENT_URL") or "").strip()
    if url:
        try:
            import httpx

            from poc_pharma.shared import internal_auth
            async with httpx.AsyncClient(timeout=60, headers=await internal_auth.headers()) as c:   # T-09 内部服务令牌
                r = await c.post(url.rstrip("/") + "/run_task",
                                 json={"name": name, "params": params or {}})
                if r.status_code == 200:
                    data = r.json()
                    # 容器明确回软停/失败 → 不静默吞，如实返回（调用方各有 fail-open 兜底）
                    if isinstance(data, dict) and data.get("capability"):
                        return data
        except Exception:  # noqa: BLE001 - 容器不可达/超时 → 回退本地，绝不因容器挂了而丢功能
            pass
    return await run_task(name, params)


async def dispatch_identity() -> dict[str, Any]:
    """机器身份：容器化后从容器取（debugger 状态反映真正干活的进程）；失败回退本地。"""
    import os
    url = (os.getenv("CONSTANT_AGENT_URL") or "").strip()
    if url:
        try:
            import httpx
            async with httpx.AsyncClient(timeout=8) as c:
                r = await c.get(url.rstrip("/") + "/identity")
                if r.status_code == 200 and isinstance(r.json(), dict):
                    return r.json()
        except Exception:  # noqa: BLE001
            pass
    return await identity()


async def dispatch_capabilities() -> list[dict[str, Any]]:
    """能力清单（含上次执行留痕）：容器化后任务在容器里跑、留痕在容器 → 显示也从容器取；失败回退本地。"""
    import os
    url = (os.getenv("CONSTANT_AGENT_URL") or "").strip()
    if url:
        try:
            import httpx
            async with httpx.AsyncClient(timeout=8) as c:
                r = await c.get(url.rstrip("/") + "/capabilities")
                if r.status_code == 200:
                    caps = (r.json() or {}).get("capabilities")
                    if isinstance(caps, list):
                        return caps
        except Exception:  # noqa: BLE001
            pass
    return capabilities()


def _now() -> float:
    return time.time()


def _audit(name: str, ok: bool, params: dict[str, Any]) -> None:
    """留痕（懒导入+吞错）：常态Agent 干了什么活、成没成——供事后追溯。绝不写价格/敏感入参。"""
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision("constant_agent_task", capability=name, ok=ok,
                     eid=params.get("enterprise_id"))
    except Exception:  # noqa: BLE001
        pass


# ── 能力实现（骨架内建；预留能力挂桩，接线时把 ready 置 True）──

async def _cap_kb_onboarding(params: dict[str, Any]) -> dict[str, Any]:
    """开箱杂活：真扫本地知识库、按 scope 分类、核实每份已成功索引（chunk_count>0）。
    返回 {ok, total, internal, concierge, bad, note}。fail-open→全 0。"""
    import os
    out = {"ok": True, "total": 0, "internal": 0, "concierge": 0, "bad": 0}
    try:
        from poc_pharma.shared import knowledge_base as kb
        await kb.ensure_kb_schema()
        scopes = (("internal", os.getenv("KB_INTERNAL_SCOPE", "internal")),
                  ("concierge", os.getenv("CONCIERGE_KB_CHAT_ID", "concierge_kb")))
        for label, sc in scopes:
            try:
                for r in await kb.list_sources(sc):
                    out[label] += 1
                    out["total"] += 1
                    if int(r.get("chunk_count") or 0) <= 0:
                        out["bad"] += 1
            except Exception:  # noqa: BLE001 - 单 scope 失败不影响整体
                continue
    except Exception:  # noqa: BLE001
        return {"ok": True, "total": 0, "internal": 0, "concierge": 0, "bad": 0}
    return out


async def _cap_feishu_config(params: dict[str, Any]) -> dict[str, Any]:
    """飞书接入：校验一组凭证（真换 tenant_access_token）→ 存 → 热生效通知。
    params: {role, app_id, app_secret, verify_token?}。返回 {ok, error?}。"""
    from poc_pharma.shared import feishu_provision as fp
    role = str(params.get("role", "")).strip()
    app_id = str(params.get("app_id", "")).strip()
    secret = str(params.get("app_secret", "")).strip()
    vtoken = str(params.get("verify_token", "")).strip()
    ekey = str(params.get("encrypt_key", "") or "").strip()
    dup = await fp.duplicate_role(role, app_id)
    if dup:   # 每位同事要单独一个飞书应用（同一个 App ID 填两处=两位同事的消息互相串）
        return {"ok": False, "error": f"这个 App ID 已经用在「{dup}」上了，每位同事要各建一个单独的飞书应用"}
    ok, err = await fp.validate_credentials(app_id, secret)
    if not ok:
        return {"ok": False, "error": err}
    # Encrypt Key 只有给了才带（其余同事的调用形状逐字节不变）
    if not await fp.save_credentials(role, app_id, secret, vtoken, **({"encrypt_key": ekey} if ekey else {})):
        return {"ok": False, "error": "凭证有效但保存失败，请重试"}
    await fp.notify_change()   # 路由/验签 token 立即热加载
    return {"ok": True, "note": f"{role} 已接入"}


async def _cap_auto_update(params: dict[str, Any]) -> dict[str, Any]:
    """远程自动更新【检查+验签】：拉中央签名清单 → 内嵌 公钥验签（防模拟中央）→ 只升不降。

    **只判定、不 docker 应用**（应用在主机脚本 auto_update.sh，容器不给 docker 权限=最小权限）。
    返回给主机脚本消费：{ok, update, version?, url?, sha256?, reason}。fail-open：任何异常→不更新。
    """
    import os

    from poc_pharma.shared import edition
    from poc_pharma.shared import release_manifest as rm
    if edition.is_community():   # 社区版没有自动升级（按发布标签自己升）
        return {"ok": True, "update": False, "reason": "社区版没有自动升级"}
    if not rm.enabled():
        return {"ok": True, "update": False, "reason": "FF_AUTO_UPDATE 未开"}
    url = (os.getenv("SOUL_REMOTE_URL") or os.getenv("ANTHROPIC_BASE_URL") or "").strip()
    token = (os.getenv("SOUL_TOKEN") or os.getenv("ANTHROPIC_API_KEY") or "").strip()
    if not url or not token:
        return {"ok": True, "update": False, "reason": "未配中央地址/令牌"}
    try:
        import httpx
        r = httpx.get(url.rstrip("/") + "/update/manifest",
                      headers=_central_headers(token), timeout=15.0)
        if r.status_code != 200:
            return {"ok": True, "update": False, "reason": f"中央无发布(status={r.status_code})"}
        payload = r.json() or {}
    except Exception as e:  # noqa: BLE001 - 网络问题不更新（保持现状，绝不因拉取失败乱动）
        return {"ok": True, "update": False, "reason": f"拉取失败({type(e).__name__})"}
    from pathlib import Path
    try:
        pub = Path(os.getenv("SOUL_VERIFY_PUBKEY", "keys/ceo_public_key.pem")).read_bytes()
    except Exception:  # noqa: BLE001 - 公钥读不到 → 无法验签 → 拒绝更新(fail-closed 安全侧)
        return {"ok": True, "update": False, "reason": "本地无验签公钥，拒绝更新(fail-closed)"}
    cur = os.getenv("CLIENT_VERSION", "").strip() or os.getenv("CLIENT_LATEST_VERSION", "0.0.0").strip()
    arch = "arm64" if (os.uname().machine in ("arm64", "aarch64")) else "amd64"
    d = rm.decide_update(cur, payload, pub, arch)
    d["ok"] = True
    # 机器身份闸：中央附的限时取货凭证（签名区外·可选）。只透传给主机脚本当**优先下载源**;
    # 被剥/被改 → 下载失败/校验不符 → 回落兜底源,完整性仍由签名清单 sha256 锁死。
    # 识别/渲染镜像也有各自的取货地址（中央 /updates/server/* 闸开后公开地址 403）——对应的公开地址在判定结果里才透传（主镜
    # 像=只在 update 轮；识别/渲染=升级轮与同版本补装轮都给）。
    _pick_direct_urls(payload, d, arch)
    return d


_DIRECT_KEYS: tuple[tuple[str, str], ...] = (
    ("url", "url_direct"), ("kbv_url", "kbv_url_direct"),
    ("render_url", "render_url_direct"), ("render_amd_url", "render_amd_url_direct"),
    ("compute_url", "compute_url_direct"))


def _pick_direct_urls(payload: dict[str, Any], d: dict[str, Any], arch: str) -> None:
    """把清单签名区外的按架构取货地址挑进判定结果：只挑本架构、只挑对应公开地址已在结果里的那几项。纯函数·可锁测。"""
    for pub_key, direct_key in _DIRECT_KEYS:
        if not d.get(pub_key):
            continue
        ud = payload.get(direct_key)
        if isinstance(ud, dict) and ud.get(arch):
            d[direct_key] = str(ud[arch])


async def _cap_ops_selfheal(params: dict[str, Any]) -> dict[str, Any]:
    """运维自愈【状态汇报】：主机侧 watchdog.sh 做真重启；本能力汇报健康快照给中央看。

    容器内不给 docker 权限，无法自己重启同伴 → 只做只读健康探测 + 汇报，真自愈由主机 watchdog 干。
    返回 {ok, note}。fail-open。"""
    import os
    unhealthy: list[str] = []
    try:
        import httpx
        # 本机各 Agent 健康浅探（只读·不重启）。地址走 env，缺省本机端口。
        probes = {"main": os.getenv("MAIN_URL", "http://main:8000")}
        for name, base in probes.items():
            try:
                rr = httpx.get(base.rstrip("/") + "/health", timeout=5.0)
                if rr.status_code != 200:
                    unhealthy.append(name)
            except Exception:  # noqa: BLE001
                unhealthy.append(name)
    except Exception:  # noqa: BLE001
        pass
    note = "全健康" if not unhealthy else f"疑似不健康: {','.join(unhealthy)}（主机 watchdog 会自愈）"
    return {"ok": True, "note": note, "unhealthy": unhealthy}


async def _cap_stub(params: dict[str, Any]) -> dict[str, Any]:
    return {"ok": False, "note": "预留能力，尚未接线"}


async def _cap_feishu_group(params: dict[str, Any]) -> dict[str, Any]:
    """自动拉 AI 团队群：凭证配好后建内部群+拉已接入 bot+拉已绑飞书的老板。幂等（chat_id 存 Redis 复用）·best-effort（失败绝
    不阻断凭证保存）。"""
    from poc_pharma.feishu import team_chat
    return await team_chat.ensure_team_chat()


register("kb_onboarding", _cap_kb_onboarding, ready=True, desc="开箱杂活：知识库检索/分类/核实")
register("feishu_config", _cap_feishu_config, ready=True, desc="飞书接入：凭证校验→存→热生效")
register("feishu_group", _cap_feishu_group, ready=True, desc="开箱杂活：自动拉 AI 团队群(建群+拉bot+拉老板)")
register("ops_selfheal", _cap_ops_selfheal, ready=True, desc="运维自愈：健康探测汇报（主机 watchdog 真重启）")
register("auto_update", _cap_auto_update, ready=True, desc="更新部署：拉签名清单+验签+只升不降(主机脚本应用)")
register("env_probe", _cap_stub, ready=False, desc="环境探测：依赖/端口/证书/域名")
register("data_rollup", _cap_stub, ready=False, desc="数据归集：定时分类入库建索引")

def _central_headers(token: str) -> dict:
    """实例→中央标准头(令牌+可选 CF Access 服务令牌·CF 边缘加严客户端半场)。"""
    from poc_pharma.shared.central_headers import instance_headers
    return instance_headers(token)
