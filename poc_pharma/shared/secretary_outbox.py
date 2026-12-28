"""WorkBuddy 秘书 双向桥·出站队列。

飞书 Agent 主动推消息给 WorkBuddy 秘书(team→老板)：
- 入队 Redis（秘书的 MCP 工具 `check_team_updates` 来拉取）。
- 可选实时推企业微信群机器人 webhook（env `WECOM_SECRETARY_WEBHOOK`）——WorkBuddy 在企微里即时看到。

价格红线正交：本模块只搬运**已过滤的安全文本**（调用方传进来的就该是 filter 后的），不碰价格/合规判定。
可靠性：全程 best-effort、吞错、绝不抛/阻塞主流程（推送失败只是少一条提醒，业务照常）。

多企业（中央 FF_MULTI_TENANT=1）：WorkBuddy 拉取 / 秘书主动汇报 / 企微群 / 企微私信 这些本机全局渠道只收中央自家企业（
env CENTRAL_HOME_ENTERPRISE_ID）的通知；托管企业的只进它自己的通知中心与它自己的 Esther 桶。单租户（客户机）一切照旧。
可见范围：to_uid=点名给某人（只他看）；老板专属类型只给老板；其余老板与经理都看（见 _visible）。
"""
from __future__ import annotations

import hashlib
import json
import os
import time as _time
from typing import Any

_KEY = "secretary:outbox"               # WorkBuddy 秘书拉取队列（check_team_updates）
_KEY_REPORT = "secretary:outbox:report"  # 秘书主动汇报老板队列（与上面独立，互不抢）
_KEY_DASH = "secretary:outbox:dashboard"  # Dashboard 桌面通知队列（前端轮询·弹系统通知·与上两条独立互不抢）
_KEY_LOG = "notify:center:log"          # 通知中心历史账（持久·应用端铃铛回溯用·不随 drain 消失）
_KEY_LOG_SEQ = "notify:center:seq"      # 历史账自增 id（已读水位按它比）
_LOG_MAX = 300                          # 历史保留条数（超出丢最旧）
_MAX = 200          # 队列上限，超出丢最旧
# 去重窗口：同一条(from+text)在此秒数内只推一次，杜绝"自己通知自己"式重复（续费申请连发 3 条——前端 POST 自动重试 + 多路
# 径触发所致）。
_DEDUP_TTL = int(os.getenv("SECRETARY_DEDUP_SEC", "600"))
_redis: Any = None


def _dedup_key(from_agent: str, text: str, dedup: str = "", scope: str = "") -> str:
    # dedup = 调用方附加的「这是另一件事」标记（如本机出片第几次等确认）；不带 = 老键逐字节不变scope = 归属（多租户企业后缀
    # / 点名到人）：A 企业与 B 企业、发给张三与发给李四的同一段话互不吞（审查④）；单租户不点名 = 空串 = 老键逐字节不变
    h = hashlib.sha1((f"{from_agent}|{text}" + (f"|{dedup}" if dedup else "")
                      + (f"|{scope}" if scope else "")).encode()).hexdigest()[:16]
    return f"secretary:dedup:{h}"


# ── 可见范围（通知按人投递 + 经理看得到老板专属通知）──
# 历史账每条可带：to_uid（只给那个人看）/ aud="boss"（只给老板）；都没有 = 老板与经理都看（旧口径）。
# 桌面轻提示队列按同一口径分桶：本企业公共桶（老板/经理）+ 「:boss」老板桶 + 「:u{uid}」个人桶。
_AUD_BOSS = "boss"
_AUD_ALL = "all"
_MANAGE_ROLES = ("boss", "manager")


def _norm_uid(to_uid: Any) -> int | None:
    try:
        v = int(to_uid)
    except (TypeError, ValueError):
        return None
    return v if v > 0 else None


def _audience(text: str, from_agent: str, audience: str) -> str:
    """调用方显式给了就用（boss/all）；没给 → 按通知类型判（notify_format.audience_for·判不了=all）。"""
    a = (audience or "").strip().lower()
    if a in (_AUD_BOSS, _AUD_ALL):
        return a
    try:
        from poc_pharma.shared.notify_format import audience_for
        return audience_for(text, from_agent)
    except Exception:  # noqa: BLE001
        return _AUD_ALL


def _visible(d: dict[str, Any], viewer: dict[str, Any] | None) -> bool:
    """一条历史账对这个人可见吗。viewer=None → 不按人过滤（内部调用/旧口径）。

    带 to_uid → 只有那个人；aud=boss → 只有老板；其它（含旧数据）→ 老板与经理。
    旧数据没有 aud 字段 → 读时按类型补判（重做前落下的老板专属通知也不再漏给经理）。"""
    if viewer is None:
        return True
    role = str(viewer.get("role") or "")
    uid = _norm_uid(viewer.get("user_id"))
    if d.get("to_uid") is not None:
        tgt = _norm_uid(d.get("to_uid"))
        return tgt is not None and uid is not None and tgt == uid
    aud = d.get("aud")
    if aud is None:
        aud = _audience(str(d.get("text") or ""), str(d.get("from") or ""), "")
    if aud == _AUD_BOSS:
        return role == "boss"
    return role in _MANAGE_ROLES


def _dash_key(sfx: str, aud: str, uid: int | None) -> str:
    if uid is not None:
        return f"{_KEY_DASH}{sfx}:u{uid}"
    if aud == _AUD_BOSS:
        return f"{_KEY_DASH}{sfx}:boss"
    return _KEY_DASH + sfx


async def global_channel_ok(eid: Any) -> bool:
    """这一条能不能进本机的**全局渠道**（WorkBuddy 拉取 / 秘书主动汇报 / 企微群机器人 / 企微私信 / 值班群）。

    单租户 → True（客户机就一家·逐字节不变）。
    多租户（中央）→ 只有中央自家企业（tenant.home_eid·env CENTRAL_HOME_ENTERPRISE_ID）的才行；托管企业的、归属不明的 →
    一律不推（别家的审批内容/客户名/折扣抄送到中央）。"""
    from poc_pharma.shared import tenant
    if not await tenant.is_multi_tenant():
        return True
    return tenant.is_home(eid)


def _report_on() -> bool:
    # 改走 runtime_flags（老板成本面板可自助开关·原来只读 env＝面板开关摆设）。默认关不变——这条是每 5 分钟轮询的任务，开了
    # 才推。
    from poc_pharma.shared import runtime_flags

    return runtime_flags.is_on("FF_SECRETARY_REPORT", default=False)


async def _get_redis() -> Any:
    global _redis
    if _redis is None:
        import redis.asyncio as aioredis  # 懒导入
        _redis = aioredis.from_url(
            os.getenv("REDIS_URL", "redis://poc_pharma_redis:6379/0"),
            decode_responses=True, socket_connect_timeout=2, socket_timeout=2,
        )
    return _redis


async def _push_wecom(text: str, from_agent: str) -> None:
    """实时推企业微信群机器人（配了 WECOM_SECRETARY_WEBHOOK 才推）。失败吞错。"""
    hook = os.getenv("WECOM_SECRETARY_WEBHOOK", "").strip()
    if not hook:
        return
    try:
        import httpx
        async with httpx.AsyncClient(timeout=8) as c:
            await c.post(hook, json={"msgtype": "text",
                                     "text": {"content": f"【{from_agent}】{text}"}})
    except Exception as exc:  # noqa: BLE001
        print(f"[secretary] 企微推送失败(忽略): {type(exc).__name__}")


async def _push_wecom_dm(text: str, from_agent: str) -> None:
    """自建应用私信老板（企微双向接入）：配了 WECOM_BOSS_USERID 且应用接通才推。失败吞错。"""
    boss = os.getenv("WECOM_BOSS_USERID", "").strip()
    if not boss:
        return
    try:
        from poc_pharma.wecom import client as wc
        from poc_pharma.wecom import service as ws
        if ws.configured():
            await wc.send_text(boss, f"【{from_agent}】{text}")
    except Exception as exc:  # noqa: BLE001
        print(f"[secretary] 企微私信失败(忽略): {type(exc).__name__}")


async def _eid_sfx(eid: Any) -> str | None:
    """企业维度键后缀（中央多租户通知串企业）。

    单租户/未开多租户 → 空串（键名逐字节不变=零改动铁律）；
    多租户+有 eid → ":{eid}"；多租户+无归属 → None（fail-closed：宁可少一条通知，
    绝不写进全局桶被别家 drain 走/读到）。"""
    from poc_pharma.shared import tenant
    if not await tenant.is_multi_tenant():
        return ""
    try:
        return f":{int(eid)}" if eid else None
    except (TypeError, ValueError):
        return None


async def home_sfx() -> str | None:
    """本机全局渠道那一桶的键后缀：单租户 ""（老键）；多租户 = 中央自家企业 ":{eid}"；没配 → None（不取）。"""
    from poc_pharma.shared import tenant
    if not await tenant.is_multi_tenant():
        return ""
    home = tenant.home_eid_sync()
    return f":{home}" if home is not None else None


async def drain_workbuddy(limit: int = 50) -> list[dict[str, str]]:
    """WorkBuddy 秘书接入拉取（/api/secretary/updates·全局秘书令牌）：单租户 = 原 _KEY 原样；
    多租户只取中央自家企业那一桶（没配 → 空），托管企业的进展绝不经中央 WorkBuddy 流出。"""
    hsfx = await home_sfx()
    if hsfx is None:
        return []
    if not hsfx:
        return await drain_updates(limit=limit)   # 单租户：调用形状与原来一字不差
    return await drain_updates(limit=limit, key=_KEY + hsfx)


async def drain_team_updates(eid: Any = None, limit: int = 50) -> list[dict[str, str]]:
    """Esther「有我的消息吗」：单租户 = 原 _KEY 原样；多租户按提问人所在企业的桶取（归属不明 → 空）。"""
    sfx = await _eid_sfx(eid)
    if sfx is None:
        return []
    if not sfx:
        return await drain_updates(limit=limit)   # 单租户：调用形状与原来一字不差
    return await drain_updates(limit=limit, key=_KEY + sfx)


async def notify_secretary(text: str, from_agent: str = "team", eid: Any = None, *, dedup: str = "",
                           to_uid: int | None = None, audience: str = "", boss_private: bool = False) -> bool:
    """飞书 Agent 主动推一条给 WorkBuddy 秘书（入队 + 可选实时推企微）。

    text 须为**已过滤安全文本**（价格红线）。best-effort·绝不抛/阻塞。
    返回是否已送达应用端（入队成功/近期已推过均算 True——调用方按它判「不必重发」）。
    eid：多租户下的企业归属（Dashboard 通知按企业分桶）；单租户传不传都一样。
    dedup：去重的附加标记——同一段文字 10 分钟内只推一次，确实是另一件事（如本机出片同一条草稿第二次等确认）时带上它。
    to_uid：点名给某个人（app_users.user_id）——只进那个人的通知中心与轻提示，不进老板的 WorkBuddy/企微/汇报；
            传了却不是正整数 → 不发（宁可少一条，绝不变成全企业广播）。
    audience：boss=只给老板 / all=老板与经理；不传 → 按通知类型判（员工监控告警、闲置账号、账户删除、
              长期目标、积分与充值 → 只给老板）。
    boss_private：只进老板的通知中心与轻提示（安全值守 Argus 用）——不进 WorkBuddy / Esther 拉取、秘书主动汇报、
                  企微群机器人与企微私信（那些渠道老板以外的人也可能看到；私信由调用方自己按老板账号发）。不传 = 原样。
    """
    text = (text or "").strip()
    if not text:
        return False
    uid = _norm_uid(to_uid)
    if to_uid is not None and uid is None:
        return False
    aud = _audience(text, from_agent, audience) if uid is None else _AUD_ALL
    if boss_private:
        aud = _AUD_BOSS
    item = json.dumps({"from": from_agent, "text": text[:2000]}, ensure_ascii=False)
    # 通知中心 重做：应用端（toast+铃铛历史）落的是**清洗后的结构化呈现**（标题/摘要/来源显示名/类型/跳转目标·去
    # markdown/emoji/客套落款/操作说明）；WorkBuddy/企微/秘书汇报队列仍收原文（那边是纯文本渠道·「回『批准 N』」对它们有用）。
    try:
        from poc_pharma.shared.notify_format import present
        shown = present(text, from_agent)
    except Exception:  # noqa: BLE001 - 呈现层失败退回原文（读取侧 enrich 再兜一次）
        shown = {}
    dash_item = json.dumps({"from": from_agent, **shown, "text": shown.get("body") or text[:2000]},
                           ensure_ascii=False)
    sfx = await _eid_sfx(eid)
    # 全局渠道（WorkBuddy/秘书汇报/企微群/企微私信）：点名到人的不进（那是老板的渠道）；多租户下只有中央自家企业的才进。单
    # 租户不点名 = True = 原样。
    glob = uid is None and not boss_private and await global_channel_ok(eid)
    # 独立队列各 drain 各的 → 同一条完成消息多端都收得到，互不抢：_KEY=WorkBuddy/Esther 拉取（单租户永远入；多租户按企业分
    # 桶·Esther 只取本企业的）；_KEY_DASH=Dashboard 桌面通知(永远入·前端轮询弹系统通知·按可见范围分桶)；_KEY_REPORT=秘书主
    # 动汇报(仅开关开时入·多租户只收中央自家企业的)。
    keys: list[str] = []
    if sfx is not None and uid is None and not boss_private:
        keys.append(_KEY + sfx)
    if sfx is not None:   # 多租户无归属 → 应用端两键 fail-closed 跳过
        keys.append(_dash_key(sfx, aud, uid))
    if glob and _report_on():
        keys.append(_KEY_REPORT + (sfx or ""))
    if not keys and not glob:
        return False      # 无处可投（多租户归属不明）：不占去重名额、不推任何全局渠道
    scope = "|bp" if boss_private else ""
    if sfx:
        scope += sfx
    if uid is not None:
        scope += f"|u{uid}"
    try:
        r = await _get_redis()
        # 去重闸：同一条近期已推过 → 完全跳过（含企微实时推），绝不重复打扰老板。
        if not await r.set(_dedup_key(from_agent, text, dedup, scope), "1", nx=True, ex=_DEDUP_TTL):
            return True   # 近期已送达（去重命中≠失败——调用方不应换渠道重发）
        for k in keys:
            await r.lpush(k, dash_item if k.startswith(_KEY_DASH) else item)
            await r.ltrim(k, 0, _MAX - 1)
        # 通知中心历史账：drain 队列取走即删，这里同一咽喉再落一份**持久**历史（自增 id + 时间戳），应用端铃铛可回溯。
        # best-effort：历史写失败不影响队列（toast 照弹）。
        if sfx is not None:
            try:
                nid = int(await r.incr(_KEY_LOG_SEQ))
                rec: dict[str, Any] = {"id": nid, "ts": int(_time.time()), "from": from_agent, **shown,
                                       "text": shown.get("body") or text[:2000]}
                if uid is not None:
                    rec["to_uid"] = uid
                else:
                    rec["aud"] = aud
                await r.lpush(_KEY_LOG + sfx, json.dumps(rec, ensure_ascii=False))
                await r.ltrim(_KEY_LOG + sfx, 0, _LOG_MAX - 1)
            except Exception:  # noqa: BLE001
                pass
    except Exception as exc:  # noqa: BLE001 - 入队/去重判定失败：保守跳过（不绕过去重致重复）
        print(f"[secretary] 入队失败(忽略): {type(exc).__name__}")
        return False
    if glob:
        await _push_wecom(text, from_agent)
        await _push_wecom_dm(text, from_agent)
    return sfx is not None


async def report_to_boss() -> bool:
    """定时把团队推来的完成情况（出图完成/项目交付/紧急阻塞/审批待办）汇总，**以小秘身份私信老板**。

    「他们做完的工作，秘书要收一个汇报然后给到老板汇报」的主动通道。
    - FF_SECRETARY_REPORT 默认关 → 不动现有 WorkBuddy 拉取口径（开了才由小秘主动推、并取走队列）。
    - 没配 SECRETARY_BOSS_OPEN_ID（老板在小秘 app 的 open_id）→ 跳过（无处可投）。
    - best-effort：全程吞错、绝不抛/阻塞调度器。
    """
    if not _report_on():
        return False
    boss = os.getenv("SECRETARY_BOSS_OPEN_ID", "").strip()
    if not boss:
        return False
    # SECRETARY_BOSS_OPEN_ID 是本机（中央）老板——多租户下只汇报中央自家企业那一桶；没配自家企业（CENTRAL_HOME_ENTERPRISE_ID）
    # → 不汇报（别把托管企业的进展私信给中央老板）。
    hsfx = await home_sfx()
    if hsfx is None:
        return False
    updates = await drain_updates(key=_KEY_REPORT + hsfx)   # 自己的队列，不动 WorkBuddy 的 _KEY
    if not updates:
        return False
    seen: set[str] = set()
    lines: list[str] = []
    for u in updates:                                 # 同一份汇报里去重（防重复行）
        ln = f"· {u.get('from', '团队')}：{u.get('text', '')}".strip()
        if ln and ln not in seen:
            seen.add(ln)
            lines.append(ln)
    if not lines:
        return False
    report = "老板，团队这边有新进展，我汇总给您 👇\n" + "\n".join(lines)
    try:
        from poc_pharma.feishu.group_post import dm_as_persona
        return await dm_as_persona("secretary", boss, report)
    except Exception as exc:  # noqa: BLE001 - 投递失败不抛（下轮还会再来）
        print(f"[secretary] 汇报老板失败(忽略): {type(exc).__name__}")
        return False


async def drain_updates(limit: int = 50, key: str = _KEY) -> list[dict[str, str]]:
    """取走（弹出）指定队列里所有待推消息，按时间正序返回。任何异常 → 空列表（fail-open）。

    key 默认 _KEY（WorkBuddy 拉取）；小秘主动汇报传 _KEY_REPORT（两条独立队列互不抢）。
    """
    out: list[dict[str, str]] = []
    try:
        r = await _get_redis()
        for _ in range(max(1, int(limit))):
            v = await r.rpop(key)   # rpop = 取最旧（lpush 进 → 时间正序）
            if not v:
                break
            try:
                out.append(json.loads(v))
            except (ValueError, TypeError):
                out.append({"from": "team", "text": str(v)})
    except Exception as exc:  # noqa: BLE001 - 取队列失败 → 空(fail-open)
        print(f"[secretary] 取队列失败(忽略): {type(exc).__name__}")
    return out


async def drain_dashboard(limit: int = 20, eid: Any = None, *,
                          viewer: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Dashboard 桌面通知：取走 Dashboard 队列待推消息（前端轮询·弹系统通知）。独立队列，不抢 WorkBuddy/小秘。

    多租户下按企业分桶取（rpop 是破坏性取走——不分桶=A 企业把 B 企业的通知抢走）。viewer：按人取——老板取公共桶+老板桶+
    自己的个人桶；经理取公共桶+个人桶；其他人只取个人桶。viewer=None → 只取公共桶（旧口径）。"""
    sfx = await _eid_sfx(eid)
    if sfx is None:
        return []   # 多租户无归属 → fail-closed 空
    if viewer is None:
        return drain_enrich(list(await drain_updates(limit=limit, key=_KEY_DASH + sfx)))
    role = str(viewer.get("role") or "")
    uid = _norm_uid(viewer.get("user_id"))
    keys: list[str] = []
    if role in _MANAGE_ROLES:
        keys.append(_KEY_DASH + sfx)
    if role == "boss":
        keys.append(_dash_key(sfx, _AUD_BOSS, None))
    if uid is not None:
        keys.append(_dash_key(sfx, _AUD_ALL, uid))
    out: list[dict[str, Any]] = []
    for k in keys:
        if len(out) >= limit:
            break
        out.extend(await drain_updates(limit=limit - len(out), key=k))
    return drain_enrich(out)


# ── 通知中心：历史可回溯 + 每用户已读水位。只读历史账，不动 drain 队列。──

def _fold_days() -> int:
    """超过几天的通知算「旧」（前端折叠·NOTIFY_CENTER_FOLD_DAYS 默认 7）。"""
    try:
        return max(1, int(os.getenv("NOTIFY_CENTER_FOLD_DAYS", "7")))
    except ValueError:
        return 7


def _ttl_days() -> int:
    """超过几天的通知从历史账剪掉（NOTIFY_CENTER_TTL_DAYS 默认 90·0=不剪）。"""
    try:
        return max(0, int(os.getenv("NOTIFY_CENTER_TTL_DAYS", "90")))
    except ValueError:
        return 90


def _now_ts() -> int:
    try:
        from poc_pharma.shared.clock import now_local
        return int(now_local().timestamp())
    except Exception:  # noqa: BLE001
        return int(_time.time())


def _item_ts(v: str) -> int | None:
    """历史账一条 JSON → ts 秒；解析不出/没 ts → None（当「不知道多久」·绝不剪）。"""
    try:
        d = json.loads(v)
        ts = int(d.get("ts") or 0) if isinstance(d, dict) else 0
        return ts if ts > 0 else None
    except (ValueError, TypeError, AttributeError):
        return None


def _expired_suffix(raw: list[str], now: int) -> int:
    """时间戳：历史列表尾部有几条早于 TTL（lpush=新在前·旧在尾）。只数**连续的过期尾段**（中间夹着没 ts 的老记录就停·宁少剪）；
    TTL=0 → 0。"""
    ttl = _ttl_days()
    if ttl <= 0 or not raw:
        return 0
    cut = now - ttl * 86400
    n = 0
    for v in reversed(raw):
        ts = _item_ts(v)
        if ts is None or ts >= cut:
            break
        n += 1
    return n


async def _prune_tail(r: Any, key: str, total: int, n_expired: int) -> None:
    """把过期尾段从 Redis list 剪掉（全过期=删键·ltrim 0,-1 会保留全部）。fail-soft 绝不抛。"""
    if n_expired <= 0:
        return
    try:
        if n_expired >= total:
            await r.delete(key)
        else:
            await r.ltrim(key, 0, total - n_expired - 1)
    except Exception:  # noqa: BLE001
        pass


async def center_history(limit: int = 100, eid: Any = None, *,
                         viewer: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """通知中心历史（新→旧）。任何异常 → 空列表（fail-open·铃铛少条历史不碍事）。

    时间戳（后端半场）：每条附 `stale`（早于 NOTIFY_CENTER_FOLD_DAYS=7 天=True·前端据此折叠；没 ts 的老记录=False 不隐
    藏）；读取时顺手把早于 NOTIFY_CENTER_TTL_DAYS=90 天的从列表剪掉。viewer：{"role","user_id"}——按人过滤（点名给别人
    的不给看·老板专属的不给经理看·员工只看点名给自己的）；None=不过滤（内部调用/旧口径）。"""
    sfx = await _eid_sfx(eid)
    if sfx is None:
        return []
    try:
        r = await _get_redis()
        key = _KEY_LOG + sfx
        want = max(1, int(limit))
        # 读到上限条（列表本就被 ltrim 在 _LOG_MAX 内）：既供返回前 limit 条，也供尾部过期判定
        raw = list(await r.lrange(key, 0, max(want, _LOG_MAX) - 1) or [])
        now = _now_ts()
        fold_cut = now - _fold_days() * 86400
        n_expired = _expired_suffix(raw, now)
        kept = raw[:len(raw) - n_expired] if n_expired else raw   # 过期的本次就不回了
        out: list[dict[str, Any]] = []
        for v in kept:
            if len(out) >= want:
                break
            try:
                d = json.loads(v)
                if (isinstance(d, dict) and d.get("text") and not d.get("test")   # 标了「测试」的不显示
                        and _visible(d, viewer)):
                    ts = _item_ts(v)
                    d = _enrich(d)   # 历史脏数据（重做前落的原文）读时补清洗+结构化
                    d["stale"] = bool(ts is not None and ts < fold_cut)
                    out.append(d)
            except (ValueError, TypeError):
                continue
        await _prune_tail(r, key, len(raw), n_expired)
        return out
    except Exception:  # noqa: BLE001
        return []


async def center_delete(nid: int, eid: Any = None, *, viewer: dict[str, Any] | None = None) -> bool:
    """删一条通知（按历史账 id 精确 LREM）。失败 → False。

    viewer：只能删**自己看得见**的那条——员工只能删点名给自己的；经理删不到老板专属的、也删不到点名给别人的。None=不按
    人（旧口径）。"""
    sfx = await _eid_sfx(eid)
    if sfx is None:
        return False
    try:
        r = await _get_redis()
        raw = await r.lrange(_KEY_LOG + sfx, 0, _LOG_MAX - 1)
        for v in raw or []:
            try:
                d = json.loads(v)
            except (ValueError, TypeError):
                continue
            if isinstance(d, dict) and int(d.get("id") or 0) == int(nid):
                if not _visible(d, viewer):
                    return False
                await r.lrem(_KEY_LOG + sfx, 1, v)
                return True
        return False
    except Exception:  # noqa: BLE001
        return False


async def center_clear(eid: Any = None, *, viewer: dict[str, Any] | None = None) -> bool:
    """清空通知历史账（已读水位/队列不动·只清回溯列表·多租户只清本企业桶）。

    viewer：按人清——只清这个人看得见的那些（员工=点名给自己的；经理=公共的+点名给自己的；老板=公共的+老板专属+点名给自
    己的），别人的个人通知、经理看不到的老板专属一条不动。None=整桶删（旧口径·内部用）。"""
    sfx = await _eid_sfx(eid)
    if sfx is None:
        return False
    try:
        r = await _get_redis()
        if viewer is None:
            await r.delete(_KEY_LOG + sfx)
            return True
        raw = list(await r.lrange(_KEY_LOG + sfx, 0, _LOG_MAX - 1) or [])
        for v in raw:
            try:
                d = json.loads(v)
            except (ValueError, TypeError):
                continue
            if isinstance(d, dict) and _visible(d, viewer):
                await r.lrem(_KEY_LOG + sfx, 1, v)   # 逐条按值删：并发新进来的通知不受影响
        return True
    except Exception:  # noqa: BLE001
        return False


def _enrich(d: dict[str, Any]) -> dict[str, Any]:
    try:
        from poc_pharma.shared.notify_format import enrich
        return enrich(d)
    except Exception:  # noqa: BLE001
        return d


def drain_enrich(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """toast 队列取出的条目补呈现字段（旧版本落的原文条目）。"""
    return [_enrich(d) if isinstance(d, dict) else d for d in items]


_READ_IDS_TTL = 100 * 86400   # 单条已读集合保留（> 历史 90 天 TTL）


async def center_read_ids(user_id: Any) -> set[int]:
    """该用户单条标过已读的通知 id（点开一条=只读那一条·未读/全部切换用）。"""
    try:
        r = await _get_redis()
        raw = await r.smembers(f"notify:center:readids:{user_id}")
        return {int(x) for x in (raw or []) if str(x).isdigit()}
    except Exception:  # noqa: BLE001
        return set()


async def center_mark_one(user_id: Any, nid: int) -> bool:
    """单条标已读（不动水位）。"""
    try:
        r = await _get_redis()
        k = f"notify:center:readids:{user_id}"
        await r.sadd(k, str(int(nid)))
        await r.expire(k, _READ_IDS_TTL)
        return True
    except Exception:  # noqa: BLE001
        return False


async def center_read_mark(user_id: Any) -> int:
    """某用户的已读水位（最后读到的通知 id·没读过=0）。"""
    try:
        r = await _get_redis()
        raw = await r.get(f"notify:center:read:{user_id}")
        return int(raw) if raw else 0
    except Exception:  # noqa: BLE001
        return 0


async def center_read_mark_seed(user_id: Any) -> bool:
    """新账号开户时把已读水位钉成当前最新序号（webauth 建号处调用）。

    新账号一登录不再「100 条未读」——那些是他来之前的通知。只在**没有水位**时写（SET NX·老账号不受影响）。
    失败 → False（照旧口径：没水位=0·宁可多亮红点不漏）。绝不抛。"""
    uid = _norm_uid(user_id)
    if uid is None:
        return False
    try:
        r = await _get_redis()
        latest = int(await r.get(_KEY_LOG_SEQ) or 0)
        await r.set(f"notify:center:read:{uid}", str(latest), nx=True)
        return True
    except Exception:  # noqa: BLE001
        return False


async def center_mark_read(user_id: Any) -> bool:
    """把该用户已读水位推到当前最新 id（打开通知面板即调）。"""
    try:
        r = await _get_redis()
        latest = int(await r.get(_KEY_LOG_SEQ) or 0)
        await r.set(f"notify:center:read:{user_id}", str(latest))
        await r.delete(f"notify:center:readids:{user_id}")   # 水位已覆盖全部·单条集合可清
        return True
    except Exception:  # noqa: BLE001
        return False
