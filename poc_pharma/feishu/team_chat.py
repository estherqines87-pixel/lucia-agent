"""自动拉 AI 团队群——凭证配好后自动建一个内部群，把已接入的 AI 同事（bot）都拉进去；老板绑过飞书（claim 绑定）则把老板也
拉进去。

- **真 API**（不走 chats.py 的 mock 兜底——那个返回的 chat_id 是编的）。
- **幂等**：建成的 chat_id 存 Redis，重复调用直接复用，绝不重复建群。
- **best-effort**：无凭据/无 scope/任一步失败 → 静默返回 ok=False，绝不阻断凭证保存主链路。
- 权限：im:chat 已在权限 JSON 里（客户粘贴即有）。
- 价格红线正交：只建群拉人，不发任何业务内容。
"""
from __future__ import annotations

import logging
import os
from typing import Any

_log = logging.getLogger("qk.team_chat")

_CHAT_KEY = "qk:feishu:team_chat_id"
_redis: Any = None


async def _get_redis() -> Any:
    global _redis
    if _redis is None:
        import redis.asyncio as aioredis

        _redis = aioredis.from_url(os.getenv("REDIS_URL", "redis://poc_pharma_redis:6379/0"),
                                   socket_connect_timeout=2, socket_timeout=2)
    return _redis


def _chat_name() -> str:
    return os.getenv("QK_TEAM_CHAT_NAME", "Lucia AI 团队")


async def _boss_open_ids() -> list[tuple[str, str]]:
    """已绑飞书的老板 (open_id, 绑定来源应用)（app_users·claim 绑定写入）。查不到 → []。open_id 按应用命名空间隔离，拉人必须
    用绑定来源应用的 token。"""
    try:
        from poc_pharma.db.db_client import get_connection
        async with get_connection() as conn:
            try:
                rows = await conn.fetch(
                    "SELECT feishu_open_id, COALESCE(feishu_bind_app_id,'') AS bind_app "
                    "FROM app_users WHERE role='boss' AND COALESCE(feishu_open_id,'')<>'' LIMIT 5")
            except Exception:  # noqa: BLE001 - 老库无 feishu_bind_app_id 列
                rows = await conn.fetch(
                    "SELECT feishu_open_id, '' AS bind_app FROM app_users "
                    "WHERE role='boss' AND COALESCE(feishu_open_id,'')<>'' LIMIT 5")
        return [(str(r["feishu_open_id"]), str(r["bind_app"] or "")) for r in rows]
    except Exception:  # noqa: BLE001
        return []


async def _add_members(headers: dict[str, str], chat_id: str,
                       creds: dict[str, Any], creator_role: str) -> tuple[int, int, bool, list[str]]:
    """把其余 bot + 已绑飞书的老板拉进群（加已在群的成员飞书直接忽略=天然幂等）。返回 (bots_added, boss_added, boss_bound,
    errors)——boss_bound=库里有没有已绑飞书的老板，用于区分「老板没绑飞书(进不了群)」vs「拉人 API 失败」（别再报喜误导）；
    errors=每次拉人失败的真实错误码（bug④：原先静默计 0，排障连 code 都拿不到）。老板按绑定来源应用分组拉（bug①）：
    open_id 是按应用的命名空间，绑定经谁就用谁的 token。"""
    from poc_pharma.feishu.client import FEISHU_BASE, FeishuClient
    from poc_pharma.shared.http_client import get_client

    errors: list[str] = []
    creator_app_id = str(creds[creator_role].get("app_id") or "")
    # Argus（安全值守·只私聊老板）不进 AI 团队群
    other_bots = [c["app_id"] for role, c in creds.items()
                  if role != creator_role and role != "argus" and c.get("app_id")]
    bots_added = 0
    if other_bots:
        resp = await get_client().post(
            f"{FEISHU_BASE}/im/v1/chats/{chat_id}/members?member_id_type=app_id",
            headers=headers, json={"id_list": other_bots[:20]}, timeout=15.0)
        _d = resp.json() or {}
        if _d.get("code") == 0:
            bots_added = len(other_bots)
        else:
            _log.warning("拉 bot 进群失败 code=%s msg=%s", _d.get("code"), _d.get("msg"))
            errors.append(f"bots_add:{_d.get('code')}")

    boss_added = 0
    boss_rows = await _boss_open_ids()
    boss_bound = bool(boss_rows)
    app_creds_by_id = {str(c.get("app_id") or ""): c for c in creds.values()}
    groups: dict[str, list[str]] = {}
    for oid, bapp in boss_rows:
        groups.setdefault(bapp, []).append(oid)
    for bapp, ids in groups.items():
        use_headers = headers
        if bapp and bapp != creator_app_id:
            c2 = app_creds_by_id.get(bapp)
            if not c2:
                _log.warning("拉老板跳过：绑定来源应用 %s 已不在当前配置（跨应用 open_id 不通），"
                             "请老板经中控重新发绑定码", bapp)
                errors.append(f"boss_bind_app_missing:{bapp}")
                continue
            try:
                fc2 = FeishuClient(app_id=c2["app_id"], app_secret=c2["app_secret"],
                                   mock_mode=False)
                t2 = await fc2.get_tenant_access_token()
                use_headers = {"Authorization": f"Bearer {t2}",
                               "Content-Type": "application/json"}
            except Exception as exc:  # noqa: BLE001
                _log.warning("拉老板失败：取绑定来源应用 %s token 失败 %s", bapp, exc)
                errors.append(f"boss_src_token:{type(exc).__name__}")
                continue
        resp = await get_client().post(
            f"{FEISHU_BASE}/im/v1/chats/{chat_id}/members?member_id_type=open_id",
            headers=use_headers, json={"id_list": ids}, timeout=15.0)
        _d = resp.json() or {}
        if _d.get("code") == 0:
            boss_added += len(ids)
        else:
            _log.warning("拉老板进群失败 code=%s msg=%s (via app=%s)",
                         _d.get("code"), _d.get("msg"), bapp or creator_app_id)
            errors.append(f"boss_add:{_d.get('code')}")
    return bots_added, boss_added, boss_bound, errors


async def ensure_team_chat() -> dict[str, Any]:
    """建好（或复用）AI 团队群：创建 → 拉其余 bot → 拉老板。全程 best-effort。
    复用路径也**补拉成员**——老板后来才绑飞书/后配的 bot 也能进群。"""
    from poc_pharma.shared import feishu_provision as fp

    try:
        r = await _get_redis()
        existing = await r.get(_CHAT_KEY)
    except Exception:  # noqa: BLE001 - Redis 不在 → 每次尝试新建有重复群风险，宁可不建
        return {"ok": False, "error": "redis_unavailable"}

    # #14 根治：与飞书状态判定同口径 all_configured(env∪面板)——原来只读 load_all(面板库),
    # 凭证在 .env 或面板读空时报 no_credentials(状态却显示"已接入"=自相矛盾)。
    creds = {r: c for r, c in (await fp.all_configured()).items() if r not in fp.NOT_PRIMARY}   # Argus 不建群不进群
    if not creds:
        return {"ok": False, "error": "no_credentials"}
    # 创建者：优先中控（群主），否则任一已配置应用
    creator_role = "orchestrator" if "orchestrator" in creds else sorted(creds)[0]
    creator = creds[creator_role]

    from poc_pharma.feishu.client import FEISHU_BASE, FeishuClient
    from poc_pharma.shared.http_client import get_client

    try:
        fc = FeishuClient(app_id=creator["app_id"], app_secret=creator["app_secret"],
                          mock_mode=False)
        token = await fc.get_tenant_access_token()
        headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

        if existing:   # 幂等复用 + 补拉缺的人
            cid = existing if isinstance(existing, str) else existing.decode("utf-8")
            bots_added, boss_added, boss_bound, errs = await _add_members(
                headers, cid, creds, creator_role)
            return {"ok": True, "chat_id": cid, "reused": True, "bots_added": bots_added,
                    "boss_added": boss_added, "boss_bound": boss_bound, "add_errors": errs}

        # bug②：新建前六凭证租户对账——明知不同租户还建群=必出孤儿群。
        ok_t, tk = await fp.tenant_consistency()
        if not ok_t:
            _log.warning("建群拦截：六应用不在同一飞书租户(%s)，请在配置助手统一后重试", tk)
            return {"ok": False, "error": f"tenant_mismatch:{tk}"}

        resp = await get_client().post(
            f"{FEISHU_BASE}/im/v1/chats?set_bot_manager=true",
            headers=headers,
            json={"name": _chat_name(),
                  "description": "AI 同事工作群：@任意同事直接派活；系统自动建好"},
            timeout=15.0)
        data = resp.json()
        chat_id = (data.get("data") or {}).get("chat_id", "")
        if not chat_id:
            return {"ok": False, "error": f"create_failed:{data.get('msg', resp.status_code)}"}

        bots_added, boss_added, boss_bound, errs = await _add_members(
            headers, chat_id, creds, creator_role)
        try:
            await r.set(_CHAT_KEY, chat_id)
        except Exception:  # noqa: BLE001
            pass
        return {"ok": True, "chat_id": chat_id, "bots_added": bots_added,
                "boss_added": boss_added, "boss_bound": boss_bound, "reused": False,
                "add_errors": errs}
    except Exception as exc:  # noqa: BLE001 - 建群失败绝不阻断凭证保存
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:200]}


async def team_chat_id() -> str:
    """已建的团队群 chat_id（给「飞书接入正常」状态展示用）；没有 → 空串。"""
    try:
        r = await _get_redis()
        v = await r.get(_CHAT_KEY)
        return (v if isinstance(v, str) else v.decode("utf-8")) if v else ""
    except Exception:  # noqa: BLE001
        return ""


async def report_chat_id() -> str:
    """定时汇报/提醒的**受控**收件群（第12轮红①·返修普查#2）。

    经营晨报/库存简报/销售总览含经营数字，——绝不能回退到 colleague 的「最近活跃群」（Redis feishu:agent_group:last 随
    任何群的任何发言漂移，等于把经营数据发给不受控收件人，今天进管理群、明天进全员群）。优先级：FEISHU_TEST_CHAT_ID（
    开发机）→ FEISHU_AGENT_GROUP_CHAT_ID（显式指定）→ AI 团队群（开箱自动建·bot+老板专属）。都没有 → 空串=调用方不发+
    留日志，宁可不发。
    """
    for env in ("FEISHU_TEST_CHAT_ID", "FEISHU_AGENT_GROUP_CHAT_ID"):
        v = os.getenv(env, "").strip()
        if v:
            return v
    return await team_chat_id()
