"""上线激活编排（落地方案 ch12）：建库完成+验收 → 老板点「上线」→ AI 团队接活。

为什么要它：新企业接入时知识库还没建好就对客=拿半成品糊弄客户。这层在"没就绪/没上线"时
让运营 Agent 先不接活、回一句"系统建设中"，避免半成品对客。

**默认在线**（向后兼容：现网/老实例照常服务）。新企业接入时由 vendor/老板把它设成"未上线"，
建库+验收通过后点「上线」才放行。`readiness()` 给出四项就绪检查供 Dashboard 展示。
存 Redis(跨进程)+进程缓存(refresh 循环每 60s 拉)，与 instance_gate 同款。价格红线正交。
"""
from __future__ import annotations

import os
from typing import Any

_ONLINE_KEY = "settings:go_live_online"
_OFFLINE_MSG = "系统正在建设中，马上就好，请稍后再来～"
_CACHE: dict[str, object] = {"online": True}   # 默认在线(向后兼容)
# 多企业（中央 FF_MULTI_TENANT=1）：上线开关按企业存 `settings:go_live_online:{eid}`——原来一个全局键，任一托管企业点「
# 下线」= 中央所有企业（连中央自己的飞书 bot/公网客服）一起下线。进程缓存 _CACHE 管的是「本机全局渠道」（飞书 bot/企微/
# 公网客服）→ 多租户下对应中央自家企业那一个键。单租户：沿用原来的全局键，一字不变。


async def _redis() -> Any:
    import redis.asyncio as aioredis
    return aioredis.from_url(os.getenv("REDIS_URL", "redis://poc_pharma_redis:6379/0"),
                            decode_responses=True, socket_connect_timeout=2, socket_timeout=2)


def _multi() -> bool:
    from poc_pharma.shared import tenant
    return tenant.is_multi_tenant_sync()


def _key_for(eid: Any) -> str | None:
    """这家企业的上线键：单租户 = 原全局键；多租户 = 按企业的键；多租户归属不明 → None。"""
    if not _multi():
        return _ONLINE_KEY
    try:
        return f"{_ONLINE_KEY}:{int(eid)}" if eid is not None and int(eid) > 0 else None
    except (TypeError, ValueError):
        return None


def _home_key() -> str | None:
    """本机全局渠道（进程缓存）对应的键：单租户原键；多租户中央自家企业的键（没配 → None·缓存保持默认在线）。"""
    if not _multi():
        return _ONLINE_KEY
    from poc_pharma.shared import tenant
    return _key_for(tenant.home_eid_sync())


def is_online() -> bool:
    return bool(_CACHE.get("online", True))


async def online_for(eid: Any) -> bool:
    """某家企业现在是不是在线（给老板面板/系统状态看）。单租户 = is_online()（原口径一字不变）；
    多租户按企业读键：键不存在 / 读不到 / 归属不明 = 在线（默认在线·向后兼容）。"""
    if not _multi():
        return is_online()
    key = _key_for(eid)
    if key is None:
        return True
    try:
        r = await _redis()
        v = await r.get(key)
        return v != "0"
    except Exception:  # noqa: BLE001
        return True


async def online_for_session(session_id: str | None) -> bool:
    """对外客服判在线：单租户 = is_online()；多租户按会话归属的企业读——`dash:{eid}:…` 会话归那家企业，
    公网访客会话（pub:…·不带企业）归中央自家企业（公网客服是中央自己的）。"""
    if not _multi():
        return is_online()
    from poc_pharma.shared import tenant
    eid = tenant.eid_from_chat_id(session_id)
    if eid is None:
        eid = tenant.home_eid_sync()
    return await online_for(eid)


def offline_message() -> str:
    return _OFFLINE_MSG


async def refresh() -> None:
    """从 Redis 拉上线标志进缓存。失败保留旧值（绝不误停误放）。键不存在=默认在线。"""
    key = _home_key()
    if key is None:
        return
    try:
        r = await _redis()
        v = await r.get(key)
        if v is not None:
            _CACHE["online"] = (v != "0")   # 只有显式 "0" 才是未上线
    except Exception:  # noqa: BLE001
        pass


_BOOTSTRAP_KEY = "settings:go_live_bootstrapped"   # 一次性引导闸标记（无 TTL）


async def bootstrap_offline_if_fresh(eid: int | None = None) -> bool:
    """全新实例第一次引导时置「未上线」——**双保险，绝不误伤正在服务的客户**。

    这个函数存在的原因：原来直接在 onboarding.start() 里无条件下线，而 start()每次兑 CDK（老客户续费/买积分）都会被调，
    引导状态又只存 Redis 30 天 → 老客户续费一次、或平稳跑过 30 天后登录一次，整机（飞书 bot + 对外客服）就被打下线，还
    得跑完三道闸才能回来。

    两道各自独立的保险，缺一不下线：
    1. **一次性标记**（Redis SET NX，无 TTL）——这辈子只可能触发一次；
    2. **实例确实是空的**（知识库 0 片 且 产品 0 个）——老客户库里有货，天然不匹配。
    读不到库/Redis 挂 → 一律不动（保守：宁可不下线，也绝不误停正在服务的实例）。
    """
    try:
        r = await _redis()
        if not await r.set(_BOOTSTRAP_KEY, "1", nx=True):
            return False                       # 已经做过 → 永不再动
    except Exception:  # noqa: BLE001 Redis 挂 → 不动
        return False
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            kb = int(await conn.fetchval("SELECT COUNT(*) FROM kb_chunks") or 0)
            pr = int(await conn.fetchval("SELECT COUNT(*) FROM products") or 0)
    except Exception:  # noqa: BLE001 读不到 → 不动（绝不误下线）
        return False
    if kb or pr:
        return False                           # 库里有货 = 不是全新实例
    r2 = await set_online(False, eid)          # 多租户只动这家企业自己的键（归属不明=不动）
    return bool(r2.get("ok", True))


def system_notes() -> list[str]:
    """系统当前是不是在降级跑——**纯本地、不碰数据库**，随时可以问。

    这几句话原来只在 `launch_gates()` 里产出，而 `launch_gates` 只有「老板点上线开关」那一瞬会跑。而实例**默认就是在线
    的**，绝大多数老板根本不会去点那个开关 → 提示等于不存在；就算点过一次，刷新页面也没了。现在抽成独立函数，挂进
    `readiness()`（页面一加载就拉），并且 `set_online` 成功路径直接调它——不必为了一句本地磁盘提示把三道闸（DB 查询 +
    红线扫描）整个重跑一遍。
    """
    notes: list[str] = []
    try:
        from poc_pharma.shared import kb_media
        h = kb_media.spill_health()
        if not h.get("writable"):
            notes.append("大文件暂存目录当前写不进去，音视频上传会自动降级——请联系服务商检查")
        elif h.get("ram_disk"):
            notes.append(f"大文件暂存当前落在内存盘，单个音视频上限已自动收紧到 "
                         f"{kb_media.max_bytes() // (1024 * 1024)}MB（避免把系统内存吃满）")
        elif int(h.get("free_gb") or 0) < 5:
            notes.append(f"大文件暂存盘只剩约 {h.get('free_gb')}GB，建议清理后再传大视频")
    except Exception:  # noqa: BLE001 体检本身绝不反噬上线判定
        pass
    try:
        from poc_pharma.shared import asr
        d = asr.degraded_note()
        if d:
            notes.append(d)
    except Exception:  # noqa: BLE001
        pass
    try:   # 进销存 / 财务软件官方接口——平台改接口 / 授权失效（本进程记下的·纯本地）
        from poc_pharma.shared import erp_connect
        notes.extend(erp_connect.health_notes())
    except Exception:  # noqa: BLE001
        pass
    return notes


async def launch_gates(eid: int | None = None) -> dict[str, Any]:
    """上线硬闸三道，全绿才放行对客接活：

    ① 文件级零遗漏——交上来的每一份都处理完了（没有读不出字的、没有还在转写的）；
    ② 价格红线覆盖——库里每个品类都过了一遍（加红线 / 确认无需保护 / 无脏写法）；
    ③ 知识库自测——未命中逐条处理完 **且** 有效分数 100（"不适用"剔除分母，超 20% 警告）。

    为什么②做成硬闸而不是提示：靠"猜几个常见品类名"预置名单，永远只能保护猜中的那几个；
    让老板照着**他自己库里实际有的品类**过一遍，才是一个不漏，且代码里一个行业词都不用加。

    每一道各自 fail-open（闸本身坏了不锁死老板），但"没测过/没记录"不算通过。
    """
    gates: list[dict[str, Any]] = []

    async def _add(key: str, label: str, coro: Any) -> None:
        try:
            g = await coro
        except Exception:  # noqa: BLE001 闸自己炸 → 放行（提醒层绝不反噬）
            g = {"pass": True, "reason": ""}
        gates.append({"key": key, "label": label, "pass": bool(g.get("pass", True)),
                      "reason": str(g.get("reason", "")), **{k: v for k, v in g.items()
                                                             if k not in ("pass", "reason")}})

    from poc_pharma.shared import kb_intake_status, kb_readiness, redline_health

    async def _redline() -> dict[str, Any]:
        r = await redline_health.scan(eid)
        if r.get("ok", True):
            return {"pass": True}
        return {"pass": False, "reason": str(r.get("hint", "")),
                "pending": r.get("pending", []), "mismatch": r.get("mismatch", [])}

    await _add("files", "上传的资料全部处理完", kb_intake_status.all_clear(eid))
    await _add("redline", "价格红线已逐个品类过完", _redline())
    await _add("selftest", "知识库自测通过（未命中已处理完·满分）", kb_readiness.gate(eid))
    blocked = [g for g in gates if not g["pass"]]
    return {"pass": not blocked, "gates": gates,
            "notes": system_notes(),
            "blocked": [g["key"] for g in blocked],
            "reason": " / ".join(g["reason"] for g in blocked if g["reason"])}


async def set_online(on: bool, eid: int | None = None) -> dict[str, Any]:
    """老板/vendor 设上线/下线：写 Redis + 即时更新本进程缓存。

    上线前过三道硬闸（下线永远放行——任何时候都得能踩刹车）。
    多租户：只写这家企业自己的键（归属不明 → 拒绝·绝不落到全局键把整个中央带下线）；
    只有中央自家企业的开关才同步本进程缓存（本机飞书 bot/企微/公网客服跟它走）。
    """
    key = _key_for(eid)
    if key is None:
        return {"ok": False, "online": True, "error": "无法确认所属企业，未改动上线状态"}
    if on:
        g = await launch_gates(eid)
        if not g["pass"]:
            # notes（暂存盘降级等）必须跟着一起回去——否则它就是第二层死代码：
            # 函数有人调了，但产出的话没有任何界面会读（第6轮审计）。
            return {"ok": False, "online": await online_for(eid), "blocked": g["blocked"],
                    "reason": g["reason"], "gates": g["gates"],
                    "notes": g.get("notes") or []}
    try:
        r = await _redis()
        await r.set(key, "1" if on else "0")
    except Exception:  # noqa: BLE001
        pass
    if key == _home_key():
        _CACHE["online"] = on
    # 只取本地体检那一句，不为了一句提示把三道闸（DB 查询 + 红线扫描）整个重跑一遍
    return {"ok": True, "online": on, "notes": system_notes()}


async def readiness(eid: int | None = None) -> dict[str, Any]:
    """四项就绪检查（建库/价格红线/知识包本店/权限）。供 Dashboard 展示 + 老板判断能不能上线。"""
    checks: list[dict[str, Any]] = []

    async def _count(sql: str, *a: Any) -> int:
        try:
            from poc_pharma.db import db_client
            async with db_client.get_connection() as conn:
                return int(await conn.fetchval(sql, *a) or 0)
        except Exception:  # noqa: BLE001
            return 0

    # 口径统一：三个计数原来数的是**全库**——多租户栈上会把别家的资料/产品/员工算进"你已就绪"，与知识库自测（按企业 scope）
    # 口径打架（16 片 vs 没资料）。
    from poc_pharma.shared import tenant as _tenant
    # 收窄：**只有多租户栈才按企业列过滤**。单租户新装机跑的是 schema.sql 基线（products 没有 enterprise_id 列——加列的迁移
    # 0010 不自动跑），按列查会 UndefinedColumn被 _count 吞成 0 → 「产品已导入」恒红 → 配合强制上线引导=老板被永久卡在上线
    # 页。单租户全库口径本就正确（本库=本企业）。裸 internal 回退同理只限单租户（多租户会把别家的旧库片算进本企业就绪）。
    _mt = await _tenant.is_multi_tenant()
    if eid is None and _mt:
        eid = await _tenant.own_eid()
    if _mt and eid is not None:
        kb = await _count(
            "SELECT COUNT(*) FROM kb_chunks WHERE chat_id = $1 AND NOT superseded",
            f"internal:{int(eid)}")
        prod = await _count("SELECT COUNT(*) FROM products WHERE enterprise_id = $1", int(eid))
        staff = await _count(
            "SELECT COUNT(*) FROM app_users WHERE status='active' AND enterprise_id = $1",
            int(eid))
    else:
        kb = await _count(
            "SELECT COUNT(*) FROM kb_chunks WHERE chat_id = $1 AND NOT superseded",
            f"internal:{int(eid)}") if eid is not None else 0
        if kb == 0:   # 单租户：企业 scope 没货再认全库（老实例迁移前的裸 internal 兼容）
            kb = await _count("SELECT COUNT(*) FROM kb_chunks")
        prod = await _count("SELECT COUNT(*) FROM products")
        staff = await _count("SELECT COUNT(*) FROM app_users WHERE status='active'")
    checks.append({"key": "kb", "label": "知识库已建（有可检索资料）", "ok": kb > 0,
                   "hint": "用「建库向导」喂资料入库" if kb == 0 else f"{kb} 片"})
    checks.append({"key": "product", "label": "产品已导入（按你的产品保护）", "ok": prod > 0,
                   "hint": "导入产品清单" if prod == 0 else f"{prod} 个产品"})
    checks.append({"key": "staff", "label": "员工已配置（权限分级）", "ok": staff > 0,
                   "hint": "在员工管理里审批/配角色" if staff == 0 else f"{staff} 名在职"})
    # 知识包本店层：Fix3——不能只看"有 yaml"(系统自带 demo/product_knowledge 会假阳性)，
    # 要看有没有"企业自定义"的文件(排除随系统出厂的 demo_company.yaml / product_knowledge.yaml)。
    try:
        from pathlib import Path
        store = Path(__file__).parent.parent / "jinnang" / "store"
        _shipped = {"demo_company.yaml", "product_knowledge.yaml"}
        jn = store.is_dir() and any(p.name not in _shipped for p in store.glob("*.yaml"))
    except Exception:  # noqa: BLE001
        jn = False
    checks.append({"key": "jinnang", "label": "公司口径已配（介绍·主营·话术风格）", "ok": bool(jn),
                   "hint": "填公司介绍、主营与话术风格（在「知识库 → 建库向导」里填）" if not jn else "已配"})
    # 价格红线覆盖体检：库里品类 vs 红线名单对一遍。纯提醒——读不到/空库一律 ok，绝不因为体检本身失败把老板卡在上线外面；也
    # 绝不自动改红线（只增不减仍只能老板点）。
    try:
        from poc_pharma.shared import redline_health
        rh = await redline_health.scan(eid)
    except Exception:  # noqa: BLE001
        rh = {"ok": True, "hint": "暂未体检"}
    # hint/detail 两个字段都给：前端就绪列表读的是 detail（历史字段名），只给 hint 会整条说明丢失
    checks.append({"key": "redline", "label": "价格红线已核对（按你的品类保护）",
                   "ok": bool(rh.get("ok", True)), "hint": str(rh.get("hint", "")),
                   "detail": str(rh.get("hint", ""))})

    # 上线三道硬闸的另外两道（红线那道上面已单列）：文件级零遗漏 + 自测通过
    try:
        from poc_pharma.shared import kb_intake_status, kb_readiness
        fg = await kb_intake_status.all_clear(eid)
        sg = await kb_readiness.gate(eid)
    except Exception:  # noqa: BLE001
        fg, sg = {"pass": True, "reason": ""}, {"pass": True, "reason": ""}
    checks.append({"key": "files", "label": "上传的资料全部处理完（一份不漏）",
                   "ok": bool(fg.get("pass", True)), "hint": str(fg.get("reason", "")) or "全部已处理"})
    checks.append({"key": "selftest", "label": "知识库自测通过（未命中已处理·满分）",
                   "ok": bool(sg.get("pass", True)), "hint": str(sg.get("reason", ""))})

    # 前端就绪列表读的是 c.detail（起字段名就对不上，hint 一直没显示出来）→ 统一镜像一份
    for c in checks:
        c.setdefault("detail", str(c.get("hint", "")))
    ready = all(c["ok"] for c in checks)
    notes = system_notes()
    # 交付方案 B：本机识别模型首次下载进度（不卡上线——下载完之前识别自动用普通方式）
    try:
        from poc_pharma.shared import model_fetch
        dl = await model_fetch.progress()
        if dl.get("state") == "downloading" and dl.get("total_bytes"):
            pct = int(100 * int(dl.get("done_bytes") or 0) / max(1, int(dl["total_bytes"])))
            notes.append(f"本机识别模型首次下载中（{pct}%）：完成前图片/扫描件/语音先用普通方式识别，"
                         "完成后自动切换；网络慢可以用 U 盘导入模型包")
        elif dl.get("state") in ("waiting", "error") and dl.get("error"):
            notes.append(f"本机识别模型还没下好：{dl['error']}（可以用 U 盘导入模型包）")
    except Exception:  # noqa: BLE001 体检本身绝不反噬上线判定
        pass
    # 客户机每日备份的结果（没配口令 → CONVO_ENC_KEY 没进备份 / 两天没备份 / 素材备份跳过）也在这里提醒老板
    try:
        from poc_pharma.shared import backup_status
        notes.extend(backup_status.notes(await backup_status.read()))
    except Exception:  # noqa: BLE001
        pass
    # notes 也在这里给：页面一加载就拉这个端点，老板不必去点开关才看得到降级提示
    return {"ready": ready, "online": await online_for(eid), "checks": checks, "notes": notes}


def status() -> dict[str, Any]:
    return {"online": is_online(), "offline_message": offline_message()}
