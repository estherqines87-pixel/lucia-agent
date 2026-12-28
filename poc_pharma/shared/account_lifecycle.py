"""删除账户（员工可申请删除自己的账户·PIPL 删除权·流程走老板确认）。

流程：员工在「个人资料 › 账户」申请（输入账户名二次确认）→ 落一张**审批单**（复用 approval_gate：
老板在「待我审批」/通知中心/飞书「批准 N」都能批，零新 UI）→ 老板批准 → approval_gate.decide 钩子回调本模块
→ 执行删除。员工可在待批期间撤回。

老板账户：企业服务有效期间一律不可删（同 Claude「先取消订阅」）——需先联系服务商处理企业服务。
厂商/旧共享令牌账号：不在此处理。

删除执行（一个事务）：
  · 个人资料、个人指令、头像（user_profile.wipe_personal_data）、设备登记、聊天记录云同步快照 → 删除；
  · 账号行**不物理删**而是去标识：账户名改为 deleted-<id>-<随机>、姓名「已删除成员」、密码作废、
    飞书/企业微信/海外通道绑定与身份证脱敏信息清空、状态 disabled——业务记录（报价/台账/审计链）按企业留存
    规则保留，但与本人的映射被切断（审计哈希链不可改写，留痕仍可证明「有人做过」但不再能对上是谁）；
  · 全部登录会话作废、确认请求与安全提示清空（account_security.forget_user）；
  · 对话里上传后加密留存的原件全部删除（upload_vault.forget_user·磁盘文件删掉、登记标删除时间）；
  · 对话中枢的整段对话记录与前情摘要全部删除（hub_transcript.forget_user）；批准后续办结果「待并入原会话」的条目一并删
    （chat_inbox.forget_user·E7-3）；
  · 老底账（conversation_store·老板「历史会话」看的那份）里这个人自己的会话整段删、他在飞书 / 企业微信等渠道里说的轮次
    删（群里别人的轮次留着）、时间上覆盖到的摘要清掉（conversation_store.wipe_user）；
  · 上面几样（对话记录 / 原件 / 计算记录 / 老底账 / 个人记忆）当时连带删失败的，main 每天补删一遍（已去标识＝账户名
    deleted- 开头的账号·compensate_loop）；
  · 计算沙箱的运行记录（含加密的程序原文）全部删除（compute_runs.forget_user）；
  · 组织架构里的这个人：显示名改「已删除成员」、导入认人用的 HMAC 清空、标离开（org.forget_user）；
  · 业务视图：他作为客户负责人的关系删掉、他点过的客户身份确认去掉署名（omni_link.forget_user）；
  · 业务全景：老板 / 经理把他指定成负责人的客户清掉指定（bizview.forget_user）；他被手动对上的 CRM 负责人对应一起删（
    biz_store.forget_owner·bv_ownermap 属个人单据）；
  · CRM 回写留痕：留痕里他的经办人编号与会话号去掉、没确认的卡作废；企业级留痕本身保留（crm_store.forget_user）；
  · 组织架构：这个人的个人额度行删除、他下发给别人的能力 / 额度删除、代批（当委托人 / 代批人）标收回、临时破例（被破例
    / 授予）收回、管理员授权收回（org_grants.forget_user）；收回后告诉失去的人、给老板与他们此刻的上级一条汇总并提醒「
    如还需要，请重新开一遍」（shared/grant_notice）。
"""
from __future__ import annotations

import json
import secrets
from typing import Any

AGENT = "account"   # 审批单 agent 字段：标识「账户删除」类单据（decide 钩子按它分流）
BOSS_BLOCK = "需先联系服务商处理企业服务"
DELETED_NAME = "已删除成员"


def _chat_id(uid: int, eid: Any) -> str:
    return f"dash:{int(eid)}:acctdel-{int(uid)}" if eid is not None else f"acctdel:{int(uid)}"


def delete_block_reason(user: dict[str, Any]) -> str:
    """不能删的原因（空串=可以申请）。"""
    if user.get("legacy") or user.get("user_id") is None:
        return "请使用个人账号登录后再操作"
    role = str(user.get("role") or "")
    if role == "boss":
        return BOSS_BLOCK
    if role == "vendor":
        return "服务商账号不在此处理"
    return ""


def _mask(account: str) -> str:
    a = account or ""
    if "@" in a:
        head, _, dom = a.partition("@")
        return (head[:2] + "***@" + dom) if head else a
    return (a[:3] + "****" + a[-4:]) if len(a) >= 8 else a


async def pending_request(user: dict[str, Any]) -> dict[str, Any] | None:
    uid, eid = user.get("user_id"), user.get("enterprise_id")
    if uid is None:
        return None
    from poc_pharma.db.db_client import get_connection
    from poc_pharma.shared import approval_gate
    try:
        await approval_gate._ensure_schema()
        async with get_connection() as conn:
            row = await conn.fetchrow(
                "SELECT ticket_id, created_at FROM approval_requests WHERE agent=$1 AND chat_id=$2 "
                "AND status='PENDING' ORDER BY ticket_id DESC LIMIT 1", AGENT, _chat_id(int(uid), eid))
    except Exception:  # noqa: BLE001
        return None
    if not row:
        return None
    from poc_pharma.shared.account_security import _iso
    return {"status": "pending", "ticket": int(row["ticket_id"]), "requested_at": _iso(row["created_at"])}


async def request_deletion(user: dict[str, Any], confirm_account: str) -> int:
    """建删除申请单。不允许 → PermissionError(人话)；账户名不符 → ValueError(人话)。返回工单号。"""
    why = delete_block_reason(user)
    if why:
        raise PermissionError(why)
    acc = str(user.get("account") or "")
    if str(confirm_account or "").strip() != acc:
        raise ValueError("输入的账户名与当前账户不一致")
    uid, eid = int(user["user_id"]), user.get("enterprise_id")
    from poc_pharma.shared import approval_gate
    name = str(user.get("name") or "") or "成员"
    task = (f"删除账户申请：{name}（{_mask(acc)}）本人申请删除自己的账户（个人信息删除权）。"
            "批准后：个人资料、个人指令、头像、登录会话与设备记录、本人的聊天记录与对话里保存的上传文件删除；业务记录按企业留存规则保留，但不再关联到本人。")
    return await approval_gate.submit(_chat_id(uid, eid), AGENT, task, "员工申请删除账户")


async def cancel_request(user: dict[str, Any]) -> bool:
    cur = await pending_request(user)
    if not cur:
        return False
    from poc_pharma.shared import approval_gate, tenant
    eid = user.get("enterprise_id") if await tenant.is_multi_tenant() else None
    row = await approval_gate.decide(int(cur["ticket"]), approved=False, by="本人撤回",
                                     comment="申请人已撤回删除申请", eid=eid)
    return row is not None


async def _existing_cols(conn: Any) -> set[str]:
    rows = await conn.fetch(
        "SELECT column_name FROM information_schema.columns WHERE table_name='app_users'")
    return {str(r["column_name"]) for r in rows}


async def execute_deletion(user_id: int) -> bool:
    """真删（老板批准后由 decide 钩子调用）。老板账号二次拦截。返回是否执行。"""
    from poc_pharma.db.db_client import get_connection
    from poc_pharma.shared import account_security, user_profile
    uid = int(user_id)
    async with get_connection() as conn:
        await user_profile.ensure_columns(conn)
        await account_security.ensure_tables(conn)
        cols = await _existing_cols(conn)
        async with conn.transaction():
            row = await conn.fetchrow("SELECT user_id, role FROM app_users WHERE user_id=$1 FOR UPDATE", uid)
            if not row or str(row["role"]) in ("boss", "vendor"):
                return False
            ident = await _identity(conn, uid, cols)   # 去标识前先记下账号 / 姓名 / open_id：下面要拿它们找内容中心的署名
            await user_profile.wipe_personal_data(conn, uid)
            # （记忆分人）：自动记忆里记的「这个人」的个人条目（称呼/喜好/生日/联系方式）一并删；公司级不动。表/列可能还不存在（从
            # 没开过自动记忆）——子事务隔离，失败不影响删除本身。
            mem_keys = [f"u:{uid}"]
            try:
                if str(ident.get("feishu_open_id") or "").strip():
                    mem_keys.append(f"o:{str(ident['feishu_open_id']).strip()}")
                if "wecom_userid" in cols:
                    wcid = await conn.fetchval("SELECT wecom_userid FROM app_users WHERE user_id=$1", uid)
                    if str(wcid or "").strip():
                        mem_keys.append(f"w:{str(wcid).strip()}")
                from poc_pharma.shared import auto_memory
                async with conn.transaction():
                    await auto_memory.wipe_owner(conn, mem_keys, eid=ident.get("enterprise_id"))
            except Exception:  # noqa: BLE001
                pass
            # 同事性格养成：同事记住的「这个人」的相处习惯（个人级）+ 首次提示记录一并删；公司级不动。表可能还不存在（老库）——子事
            # 务隔离，失败不影响删除本身。
            try:
                from poc_pharma.shared import colleague_habits
                async with conn.transaction():
                    await colleague_habits.wipe_owner(conn, mem_keys, uid, eid=ident.get("enterprise_id"))
            except Exception:  # noqa: BLE001
                pass
            # D1（记忆把关）：这个人说过的「待老板处理的业务做法」与他名下的「记忆与公司规矩冲突」记录一并删。表可能还不存在（老库）
            # ——子事务隔离，失败不影响删除本身。
            try:
                from poc_pharma.shared import memory_guard
                async with conn.transaction():
                    await memory_guard.wipe_owner(conn, mem_keys, uid, eid=ident.get("enterprise_id"))
            except Exception:  # noqa: BLE001
                pass
            # 老底账（conversation_store）里这个人的会话、他在渠道里说的轮次、覆盖到的摘要一并删——原来只删了对话中枢的新记录，老底
            # 账原文全留着、老板「历史会话」照样点得开。子事务隔离（wipe_user 内部每步再隔一层）。
            try:
                from poc_pharma.db import conversation_store
                async with conn.transaction():
                    await conversation_store.wipe_user(conn, uid, ident.get("enterprise_id"),
                                                       str(ident.get("feishu_open_id") or ""))
            except Exception:  # noqa: BLE001
                pass
            await conn.execute("DELETE FROM user_devices WHERE user_id=$1", uid)
            try:
                async with conn.transaction():   # 表可能不存在（从没同步过）——子事务隔离
                    await conn.execute("DELETE FROM user_conversations WHERE user_id=$1", uid)
            except Exception:  # noqa: BLE001
                pass
            sets = ["account=$2", f"name='{DELETED_NAME}'", "password_hash=$3", "status='disabled'"]
            for c in ("feishu_open_id", "feishu_union_id", "feishu_bind_app_id", "wecom_userid", "whatsapp_id",
                      "telegram_id", "messenger_psid", "instagram_igsid", "position", "id_card_masked",
                      "id_card_hash"):   # union_id=这个人在本企业所有飞书应用里共用的标识·去标识一并清
                if c in cols:
                    sets.append(f"{c}=''")
            if "verified" in cols:
                sets.append("verified=FALSE")
            new_account = f"deleted-{uid}-{secrets.token_hex(4)}"
            await conn.execute(
                f"UPDATE app_users SET {', '.join(sets)} WHERE user_id=$1",
                uid, new_account, "!deleted!" + secrets.token_hex(16))
            await _scrub_content_names(conn, uid, ident, new_account)
    await account_security.forget_user(uid)
    try:   # 二次验证密钥与恢复码一并清掉（fail-soft）
        from poc_pharma.shared import second_factor
        await second_factor.forget_user(uid)
    except Exception:  # noqa: BLE001
        pass
    try:   # 对话里上传后加密留存的原件一并删（磁盘文件 + 登记标删除·fail-soft·漏了的满 7 天自动删）
        from poc_pharma.shared import upload_vault
        await upload_vault.forget_user(uid)
    except Exception:  # noqa: BLE001
        pass
    try:   # 对话里正在分片上传 / 刚读完没取走的大文件一并删（fail-soft·漏了的 24 小时内自动清）
        from poc_pharma.shared import chat_upload
        await chat_upload.forget_user(uid)
    except Exception:  # noqa: BLE001
        pass
    try:   # 对话中枢的整段对话记录（含前情摘要）一并删（fail-soft）
        from poc_pharma.shared import hub_transcript
        await hub_transcript.forget_user(uid)
    except Exception:  # noqa: BLE001
        pass
    try:   # 批准后续办结果「待并入原会话」的条目一并删（fail-soft·补删循环兜底·满 30 天也自动清）
        from poc_pharma.shared import chat_inbox
        await chat_inbox.forget_user(uid)
    except Exception:  # noqa: BLE001
        pass
    try:   # 钉钉 / LINE / Zalo / Slack / Teams 上的绑定（channel_bindings 表）一并删（fail-soft）
        from poc_pharma.channels import bindings as _chb
        await _chb.forget_user(uid)
    except Exception:  # noqa: BLE001
        pass
    try:   # 单据识别记录（加密的识别内容与预览图）一并删（fail-soft·待确认的满 30 天自动放弃）
        from poc_pharma.shared import doc_records
        await doc_records.forget_user(uid)
    except Exception:  # noqa: BLE001
        pass
    try:   # 计算沙箱运行记录（含加密的程序原文）一并删（fail-soft·漏了的满 30 天自动删）
        from poc_pharma.shared import compute_runs
        await compute_runs.forget_user(uid)
    except Exception:  # noqa: BLE001
        pass
    try:   # 这个人存的算法与他设的定时重算一并删（fail-soft·补删循环兜底）。他共享给
        # 全公司、还在用的算法不删，改挂到老板名下继续用（compute_algos.forget_user 里办）；私有的 / 停用的照旧删
        from poc_pharma.shared import compute_algos, compute_schedules
        await compute_algos.forget_user(uid)
        await compute_schedules.forget_user(uid)
    except Exception:  # noqa: BLE001
        pass
    try:   # 查毒记录里这个人的 user_id 置空、文件名换打码名（记录本身是企业的安全台账·留着）
        from poc_pharma.shared import file_guard
        await file_guard.forget_user(uid)
    except Exception:  # noqa: BLE001
        pass
    try:   # 组织架构里这个人的显示名去标识、导入认人用的 HMAC 清掉、标离开（fail-soft）
        from poc_pharma.shared import org
        await org.forget_user(uid)
    except Exception:  # noqa: BLE001
        pass
    try:   # AI 工作日志里这个人「改个人资料」那几条的撤销参数（旧资料原文·加密）清空
        # 不再可撤销——否则密文留到日志保存期满，老板点「撤销」还会把旧资料写回这个已去标识的账号（fail-soft·补删循环兜底）
        from poc_pharma.shared import ai_worklog
        await ai_worklog.forget_user(uid)
    except Exception:  # noqa: BLE001
        pass
    try:   # 组织架构：个人额度行删掉、他给别人下发的删掉、代批（委托人 / 代批人）标收回、临时破例收回、管理员授权收回
        # 收回后告诉失去的人 + 老板 / 此刻的上级汇总（「某某的账户已删除…如还需要，请重新开一遍」）——姓名用去标识之前记下的那一
        # 个（账号行此刻已是「已删除成员」）
        from poc_pharma.shared import org_grants
        await org_grants.forget_user(uid, name=str(ident.get("name") or ""))
    except Exception:  # noqa: BLE001
        pass
    try:   # 业务视图里他作为客户负责人的关系删掉、他点过的客户身份确认去掉署名（fail-soft·补删循环会再来）
        from poc_pharma.shared import omni_link
        await omni_link.forget_user(uid)
    except Exception:  # noqa: BLE001
        pass
    try:   # 业务全景里老板 / 经理把他指定成负责人的客户，把指定清掉（否则「指定的优先」让这位客户一直挂在不存在的人名下）
        from poc_pharma.shared import bizview
        await bizview.forget_user(uid)
    except Exception:  # noqa: BLE001
        pass
    try:   # CRM 回写留痕里他的经办人编号与会话号去掉（企业级留痕本身保留·fail-soft·补删循环会再来）
        from poc_pharma.shared import crm_store
        await crm_store.forget_user(uid)
    except Exception:  # noqa: BLE001
        pass
    try:   # 他本人的线下面谈纪要（含分人转写）整条删；派给他的询盘 / 会议问题等工作单据不删（fail-soft）
        from poc_pharma.shared import biz_store
        await biz_store.store().forget_owner(ident.get("enterprise_id"), uid)
    except Exception:  # noqa: BLE001
        pass
    try:   # 组织架构：他名下还在等他审批的那一级当场改派给再上一级（只在设了组织架构时·fail-soft）
        from poc_pharma.shared import approval_chain, org_route
        if org_route.any_org():
            await approval_chain.reconcile_all()
    except Exception:  # noqa: BLE001
        pass
    try:
        from poc_pharma.shared import rbac
        await rbac.refresh_roles_from_app_users()
    except Exception:  # noqa: BLE001
        pass
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision("account_deleted", user_id=uid)
    except Exception:  # noqa: BLE001
        pass
    return True


async def _identity(conn: Any, uid: int, cols: set[str]) -> dict[str, Any]:
    """去标识前记下这个人的账号 / 姓名 / 飞书 open_id / 企业（只取 app_users 里真有的列）。读不到就空。"""
    want = [c for c in ("account", "name", "feishu_open_id", "enterprise_id") if c in cols]
    if not want:
        return {}
    try:
        r = await conn.fetchrow(f"SELECT {', '.join(want)} FROM app_users WHERE user_id=$1", uid)
    except Exception:  # noqa: BLE001
        return {}
    return dict(r) if r else {}


async def _scrub_content_names(conn: Any, uid: int, ident: dict[str, Any], new_account: str) -> None:
    """账号去标识后，内容中心各处留下的真名 / 账号一并换掉（表可能不存在——每步子事务隔离，失败不影响删除本身）：
      · render_agents（本机出片登记的电脑）：注销 + 清登记信息与状态（只留归属 id 与密钥哈希）；
      · media_sift_marks / media_probe_choices（人工判断 / 人工点选的署名）：set_by 换成去标识后的账号、姓名换「已删除成员」；
      · content_drafts：created_by / created_by_name 同上；video.edit 当前版与历史版的 by（真名或账号）换「已删除成员」。"""
    keys = [k for k in (str(ident.get(c) or "").strip() for c in ("account", "feishu_open_id")) if k]
    name = str(ident.get("name") or "").strip()
    eid = int(ident["enterprise_id"]) if ident.get("enterprise_id") is not None else None
    steps: list[tuple[str, tuple[Any, ...]]] = [
        ("UPDATE render_agents SET revoked=TRUE, info='{}'::jsonb, state='{}'::jsonb WHERE user_id=$1", (uid,))]
    if keys:
        for table in ("media_sift_marks", "media_probe_choices"):
            steps.append((f"UPDATE {table} SET set_by=$4, set_by_name=$2 WHERE set_by = ANY($1::text[]) "
                          "AND ($3::int IS NULL OR eid=$3)", (keys, DELETED_NAME, eid, new_account)))
        steps.append(("UPDATE content_drafts SET created_by=$4, created_by_name=$2 WHERE created_by = ANY($1::text[]) "
                      "AND ($3::int IS NULL OR eid=$3)", (keys, DELETED_NAME, eid, new_account)))
    for sql, args in steps:
        try:
            async with conn.transaction():
                await conn.execute(sql, *args)
        except Exception:  # noqa: BLE001 表 / 列不存在：跳过这一步
            pass
    who = [w for w in (name, *keys) if w and w != DELETED_NAME]
    if who:
        await _scrub_edit_by(conn, who, eid)


async def _scrub_edit_by(conn: Any, who: list[str], eid: int | None) -> None:
    """对话剪辑的版本署名（video.edit.by + history[].by·video_edit._who 记的是姓名、没姓名记账号）→「已删除成员」。
    只改 edit 这一个键（jsonb_set）：不动 updated_at / 内容指纹 / 审批。"""
    sql = ("SELECT id, eid, video FROM content_drafts WHERE ($2::int IS NULL OR eid=$2) AND video ? 'edit' AND ("
           "video->'edit'->>'by' = ANY($1::text[]) OR EXISTS (SELECT 1 FROM jsonb_array_elements("
           "CASE WHEN jsonb_typeof(video->'edit'->'history') = 'array' THEN video->'edit'->'history' "
           "ELSE '[]'::jsonb END) AS h WHERE h->>'by' = ANY($1::text[])))")
    try:
        async with conn.transaction():
            rows = await conn.fetch(sql, who, eid)
            for r in rows:
                if "video" not in r or "id" not in r:
                    continue
                v = r["video"]
                if isinstance(v, str):
                    v = json.loads(v)
                edit = v.get("edit") if isinstance(v, dict) else None
                if not isinstance(edit, dict):
                    continue
                if str(edit.get("by") or "") in who:
                    edit["by"] = DELETED_NAME
                for h in edit.get("history") or []:
                    if isinstance(h, dict) and str(h.get("by") or "") in who:
                        h["by"] = DELETED_NAME
                await conn.execute("UPDATE content_drafts SET video = jsonb_set(video, '{edit}', $3::jsonb) "
                                   "WHERE id=$1 AND eid=$2", int(r["id"]), int(r["eid"]),
                                   json.dumps(edit, ensure_ascii=False))
    except Exception:  # noqa: BLE001 表 / 列不存在
        pass


def _uid_from_chat(chat_id: str) -> int | None:
    tail = str(chat_id or "").rsplit(":", 1)[-1]
    if tail.startswith("acctdel-"):
        tail = tail[len("acctdel-"):]
    return int(tail) if tail.isdigit() else None


async def on_decided(row: dict[str, Any], *, approved: bool, by: str) -> None:
    """approval_gate.decide 钩子：账户删除单被批 → 执行删除；驳回/撤回 → 什么都不删。绝不抛。"""
    try:
        if str(row.get("agent") or "") != AGENT or not approved:
            return
        uid = _uid_from_chat(str(row.get("chat_id") or ""))
        if uid is None:
            return
        done = await execute_deletion(uid)
        try:
            from poc_pharma.shared.secretary_outbox import notify_secretary
            t = int(row.get("ticket_id") or 0)
            text = (f"✅ 审批单 #{t} 已批准：该成员的账户已删除（个人资料与登录信息已清除，业务记录保留）。"
                    if done else f"审批单 #{t} 已批准，但该账户无法删除（可能已删除或为管理员账户）。")
            await notify_secretary(text, from_agent="orchestrator", eid=row.get("enterprise_id"))
        except Exception:  # noqa: BLE001
            pass
    except Exception as exc:  # noqa: BLE001
        print(f"[account_lifecycle] 执行删除失败: {type(exc).__name__}")


# ── 连带删除的补偿──────────────────────────────
# execute_deletion 里对话记录 / 原件 / 计算记录这几样是「事务外·fail-soft」：库抖一下、磁盘挂了，那一样就漏了，
# 原来没有任何地方再补。现在 main 每天扫一遍已去标识的账号（账户名 deleted- 开头），把这几样再删一遍
# （都是按账号号的幂等删除·没有残留就什么都不动）。只认去标识过的账号——在职的人一条都不碰。
COMPENSATE_EVERY = 86400
COMPENSATE_BATCH = 500


async def deleted_accounts(limit: int = COMPENSATE_BATCH) -> list[tuple[int, Any]]:
    """已去标识的账号 [(账号号, 企业)]（新删的在前）。读不出来 → 空。"""
    try:
        from poc_pharma.db.db_client import get_connection
        async with get_connection() as conn:
            rows = await conn.fetch(
                "SELECT user_id, enterprise_id FROM app_users WHERE account LIKE 'deleted-%' "
                "AND COALESCE(role, 'default') NOT IN ('boss', 'vendor') ORDER BY user_id DESC LIMIT $1", int(limit))
        return [(int(r["user_id"]), r["enterprise_id"]) for r in rows]
    except Exception:  # noqa: BLE001
        return []


# 补删的各样（键, 模块, 函数）：都是按账号号的幂等删除 / 去标识（没有残留就什么都不动）。
# 原来只补了对话记录 / 原件 / 计算记录——execute_deletion 里同样是事务外 fail-soft 的单据识别记录（doc_records）、新增通
# 道上的绑定（channels.bindings）、查毒记录里的人名（file_guard）、他本人的面谈纪要与待办（biz_store.forget_owner）漏了
# 没人再补。
# 模块名不带点 = poc_pharma.shared 下的模块。
_COMPENSATE_STEPS: tuple[tuple[str, str, str], ...] = (
    ("hub", "hub_transcript", "forget_user"), ("vault", "upload_vault", "forget_user"),
    ("compute", "compute_runs", "forget_user"), ("compute", "compute_algos", "forget_user"),
    ("compute", "compute_schedules", "forget_user"),
    ("docs", "doc_records", "forget_user"), ("bindings", "poc_pharma.channels.bindings", "forget_user"),
    ("files", "file_guard", "forget_user"),
    ("omni", "omni_link", "forget_user"),   # 客户负责人关系 / 身份确认署名
    ("crm", "crm_store", "forget_user"),    # CRM 回写留痕里的经办人编号 / 会话号
    ("bizview", "bizview", "forget_user"),  # 业务全景里指定给他的负责人关系
    ("worklog", "ai_worklog", "forget_user"),   # AI 工作日志里他改个人资料那几条的撤销参数（旧资料原文）
    ("inbox", "chat_inbox", "forget_user"),     # 批准后续办结果「待并入原会话」的条目
)


async def compensate_once() -> dict[str, int]:
    """补删一趟：对话中枢记录、对话原件 / 生成的文件、计算记录、单据识别记录、新增通道绑定、查毒记录里的人名、
    他本人的面谈纪要与待办、老底账会话、个人记忆与相处习惯（u:{账号} 那一份）。永不抛。"""
    out = {"accounts": 0, "hub": 0, "vault": 0, "compute": 0, "convos": 0, "docs": 0, "bindings": 0, "files": 0,
           "biz": 0, "omni": 0, "crm": 0, "bizview": 0, "worklog": 0, "inbox": 0}
    pairs = await deleted_accounts()
    out["accounts"] = len(pairs)
    if not pairs:
        return out
    import importlib
    for uid, eid in pairs:
        for key, mod, fn in _COMPENSATE_STEPS:
            try:
                m = importlib.import_module(mod if "." in mod else f"poc_pharma.shared.{mod}")
                out[key] += int(await getattr(m, fn)(uid) or 0)
            except Exception:  # noqa: BLE001 - 一样删失败不影响别的
                continue
        try:
            from poc_pharma.shared import biz_store
            out["biz"] += int(await biz_store.store().forget_owner(eid, uid) or 0)
        except Exception:  # noqa: BLE001
            pass
    try:
        from poc_pharma.db import conversation_store
        out["convos"] = await conversation_store.forget_users(pairs)
    except Exception:  # noqa: BLE001
        pass
    try:
        from poc_pharma.db.db_client import get_connection
        from poc_pharma.shared import auto_memory, colleague_habits
        async with get_connection() as conn:
            for uid, eid in pairs:
                keys = [f"u:{uid}"]
                try:
                    async with conn.transaction():
                        await auto_memory.wipe_owner(conn, keys, eid=eid)
                except Exception:  # noqa: BLE001 - 表还没有（从没开过自动记忆）
                    pass
                try:
                    async with conn.transaction():
                        await colleague_habits.wipe_owner(conn, keys, None, eid=eid)
                except Exception:  # noqa: BLE001 - 表还没有（从没开过同事性格养成）
                    pass
                try:   # D1：待老板处理的业务做法 / 冲突记录的残留（同上补删）
                    from poc_pharma.shared import memory_guard
                    async with conn.transaction():
                        await memory_guard.wipe_owner(conn, keys, uid, eid=eid)
                except Exception:  # noqa: BLE001 - 表还没有
                    pass
    except Exception:  # noqa: BLE001
        pass
    if any(v for k, v in out.items() if k != "accounts"):
        try:
            from poc_pharma.shared.observability import log_decision
            log_decision("account_delete_compensated", **out)
        except Exception:  # noqa: BLE001
            pass
    return out


async def compensate_loop() -> None:
    """main 生命周期常驻：启动 15 分钟后第一趟，之后每天一趟。ACCOUNT_DELETE_COMPENSATE=0 关。"""
    import asyncio
    import os
    if (os.getenv("ACCOUNT_DELETE_COMPENSATE", "1") or "1").strip().lower() in ("0", "off", "false", "no"):
        return
    await asyncio.sleep(900)
    while True:
        try:
            got = await compensate_once()
            if any(v for k, v in got.items() if k != "accounts"):
                print(f"[account_lifecycle] 删除账户补删：{got}")
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - 循环永不退出
            print(f"[account_lifecycle] 补删异常(明天再试): {type(exc).__name__}")
        await asyncio.sleep(COMPENSATE_EVERY)
