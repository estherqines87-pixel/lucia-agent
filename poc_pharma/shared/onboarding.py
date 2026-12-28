"""开箱上线引导（流程）：CDK 激活后由**秘书 Agent（Esther）**主持一段就绪引导。

流程（秘书全程主动说话，落在 Dashboard 对话框里、自动展开）：
1. 兑 CDK 激活成功 → `start(eid)`，秘书说「正在检索识别、分类归档，过程有点久请耐心等待」。
2. 后台**真实杂活 + 一道保险**（`_scan_kb`，绝不表演）：
   - ensure KB schema；按 scope **分类**清点（对内 internal / 对外 concierge_kb）；
   - **核实**每份都成功索引（chunk_count>0），坏片单独计数；
   - 有资料且核实过 → `ready`，秘书报「已分类归档并核实无误：对内 X 份、对外 Y 份」；
   - **本地端没知识库** → `needs_upload`，秘书说「没检测到，请手动上传」。
3. 客户上传后点「我已全部上传完成」→ `confirm_uploaded(eid)` **再真扫描一次**：
   - 数到了 → `ready`；仍为空 → `still_empty`，请确认上传成功。

「真实做完」＝真扫 `kb_sources`（私有化单实例下即该客户自己的库）+ 真核实 chunk_count，
绝不假装。资料本就按 scope 归到该放的地方（对内 internal / 对外 concierge_kb）。
价格红线正交：本模块只清点份数 + 出话术，绝不碰价格/工具权限。全程 fail-open。
"""
from __future__ import annotations

import json
import os
from typing import Any

_TTL = int(os.getenv("ONBOARD_TTL_SEC", str(30 * 24 * 3600)))  # 状态留 30 天足够走完引导


def _key(eid: int) -> str:
    return f"onboarding:{eid}"


def _skip_key(eid: int) -> str:
    return f"onboarding:{eid}:feishu_skipped"


async def _mark_feishu_skipped(eid: int, on: bool) -> None:
    """记下 / 清掉「老板选了暂不用飞书」。不设过期：引导状态 30 天后会过期，这个选择不该跟着消失（否则「智能引导」与「快速开
    始」30 天后又把接入飞书算成没做）。存不上不影响主流程。"""
    try:
        from poc_pharma.shared.webauth import _get_redis
        r = await _get_redis()
        if on:
            await r.set(_skip_key(int(eid)), "1")
        else:
            await r.delete(_skip_key(int(eid)))
    except Exception:  # noqa: BLE001
        pass


async def _feishu_skipped(eid: int) -> bool:
    try:
        from poc_pharma.shared.webauth import _get_redis
        r = await _get_redis()
        return bool(await r.get(_skip_key(int(eid))))
    except Exception:  # noqa: BLE001 - 读不到 = 不知道（前端按引导状态推断）
        return False


async def _scan_kb() -> dict[str, int]:
    """真扫描本地知识库：按 scope 分类清点 + 核实每份已成功索引（chunk_count>0）。

    这份「杂活」归**常态Agent**（隐形设备代理）干——onboarding 只是把结果讲给客户（Esther 当脸）。
    委托 constant_agent.run_task('kb_onboarding')；拿不到就退回本地直扫（永不因归属而少功能）。
    返回 {total, internal, concierge, bad}；任何异常 → 全 0（fail-open）。"""
    try:
        from poc_pharma.shared import constant_agent
        r = await constant_agent.dispatch("kb_onboarding")   # 走独立容器·失败回退本地(容器化)
        res = (r or {}).get("result") or {}
        if r and r.get("ok"):
            return {k: int(res.get(k, 0)) for k in ("total", "internal", "concierge", "bad")}
    except Exception:  # noqa: BLE001 - 常态Agent 不可用 → 本地直扫兜底
        pass
    return await _scan_kb_local()


async def _scan_kb_local() -> dict[str, int]:
    """本地直扫兜底（与常态Agent 的 kb_onboarding 同逻辑，防归属层不可用时少功能）。"""
    out = {"total": 0, "internal": 0, "concierge": 0, "bad": 0}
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
                    if int(r.get("chunk_count") or 0) <= 0:   # 核实：没切片=没真正入库
                        out["bad"] += 1
            except Exception:  # noqa: BLE001 - 单个 scope 失败不影响整体
                continue
    except Exception:  # noqa: BLE001
        return {"total": 0, "internal": 0, "concierge": 0, "bad": 0}
    return out


# ── 秘书话术（Esther 人设·无内部术语·不夸大）──
def _ledger_line(sc: dict[str, Any]) -> str:
    """业务台账的**真实**播报（每步引导必须真实）：建了几张/失败几张/因未接飞书跳过——如实说，绝不含糊带过。没跑过 seed → 空串。"""
    led = sc.get("ledgers")
    if not isinstance(led, dict):
        return ""
    if led.get("skipped"):
        return "\n（业务台账：尚未创建——需要先接入飞书，接入后会自动建齐并告诉您。）"
    created, existed, failed = int(led.get("created", 0)), int(led.get("existed", 0)), int(led.get("failed", 0))
    if failed:
        return (f"\n（业务台账：已建好 {created + existed} 张，**{failed} 张创建失败**——"
                "不影响先开工，稍后我会重试并向您汇报。）")
    if created or existed:
        return f"\n（业务台账已就绪：新建 {created} 张、已有 {existed} 张，均已真实创建核实。）"
    return ""


def _msg(state: str, sc: dict[str, int]) -> str:
    internal, conc, bad = sc.get("internal", 0), sc.get("concierge", 0), sc.get("bad", 0)
    if state == "feishu_setup":
        return ("您好，我是您的私人秘书 Esther。系统已激活 ✅ 正式开工前，需要先把贵公司的飞书接进来"
                "（各位 AI 同事在飞书里办公）。请按三步来：\n"
                "1. 打开 larksuite.com（Lark·飞书国际版，马来西亚/海外适用；中国大陆用 feishu.cn），注册贵公司的企业（免费，约 10 分钟）；\n"
                "2. 让同事们的电脑/手机装上飞书；\n"
                "3. 完成后点下方「飞书注册完成」，后面的配置交给我。")
    if state == "feishu_config":
        return ("收到 ✅ 接下来是把 AI 同事们接入贵司飞书。点下方「打开配置助手」——"
                "桌面端会打开飞书开放平台，您用管理员账号登录后，助手会替您创建应用、填好权限、"
                "自动收集凭证（全程您都看得见，随时可以自己接管；网页端则按指引粘贴即可）。"
                "收到凭证后我会**真实调用飞书接口校验**——校验通过才算接入完成、才进下一步，"
                "不走形式。配置完成后我马上继续为您检索归档知识库。")
    if state == "indexing":
        return ("您好，我是您的私人秘书 Esther。系统已激活，我正在为您检索识别本地知识库、"
                "逐项核对并分类归档资料。这个过程可能会有点久，请您耐心稍候片刻…")
    if state == "verifying":
        return "资料已就位，我正在为您分类归档、逐项核实无误，马上就好…"
    if state == "ready":
        # 措辞诚实（"感觉像演示的"）：内置对外客服资料是系统自带的，必须与"贵司资料"分开说，绝不把自带资料算成替客户归档的成果。
        detail = f"贵司资料 {internal} 份" if internal else "资料"
        if conc:
            detail += f"（另有系统内置对外客服资料 {conc} 份）"
        tail = (f"（其中 {bad} 份似未成功入库，建议到「知识库」重新上传）" if bad else "")
        known = str(sc.get("industry") or "")
        if known:   # 真识别回执带回的行业——有据可依才这么说（绝不表演）
            return (f"全部就绪 ✅ 资料已核实（{detail}{tail}），并已确认识别完成——"
                    f"贵司行业：{known}，各位 AI 同事已按贵司身份就位，现在正式开工！"
                    + _ledger_line(sc))
        return (f"全部就绪 ✅ 已为您分类归档并核实无误：{detail}{tail}，"
                "各位 AI 同事均已上线，您可以放心使用您的系统了。" + _ledger_line(sc))
    if state == "recognizing":
        tries = int(sc.get("tries") or 0)
        if tries:   # 自动重试中——诚实报次数，用户零操作，绝不假装完成
            return (f"资料已核实（贵司资料 {internal} 份）✅ 「认识贵司」还没有真正完成——"
                    f"我不会假装它完成了，正在自动重试（已第 {tries} 次），完成立刻向您报到；"
                    "您无需任何操作，期间各位 AI 同事先以通用身份照常为您服务。" + _ledger_line(sc))
        return (f"资料已核实（贵司资料 {internal} 份）✅ 我正在认识贵司——识别行业、"
                "为各位 AI 同事按贵司身份换装。这一步要真正完成核对才算数，"
                "大约十来分钟；确认无误后我马上向您报到开工。" + _ledger_line(sc))
    if state == "needs_upload":
        builtin = f"系统已内置对外客服资料 {conc} 份；" if conc else ""
        return (f"初步核对完成：{builtin}暂未检测到贵司自己的资料。"
                "请到「知识库」点「⇪ 上传资料」上传公司文件（可一次多选），"
                "传完后点一下下方的「我已全部上传完成」，我再为您做最后的分类归档与核实。"
                + _ledger_line(sc))
    if state == "still_empty":
        return ("我复核了一遍，仍未检测到资料，可能还在上传中。请确认上传成功后，再点一次"
                "「我已全部上传完成」，我为您分类归档并核实。")
    return ""


async def _set(eid: int, state: str, sc: dict[str, int]) -> None:
    payload = {"state": state, "scan": sc}
    try:
        from poc_pharma.shared.webauth import _get_redis
        r = await _get_redis()
        await r.set(_key(eid), json.dumps(payload), ex=_TTL)
    except Exception:  # noqa: BLE001 - 存不上不影响激活；下次轮询按需重算
        pass


def _resp(state: str, sc: dict[str, int]) -> dict[str, Any]:
    return {"state": state, "kb_count": sc.get("total", 0),
            "internal": sc.get("internal", 0), "concierge": sc.get("concierge", 0),
            "bad": sc.get("bad", 0), "speaker": "mi", "message": _msg(state, sc)}


async def _feishu_stage_needed() -> bool:
    """要不要插「飞书接入」前置步骤（开箱自动化）：
    FF_FEISHU_ONBOARD 开（默认关=行为完全不变）+ 本机没配任何飞书应用（env 没配主 app、
    Redis 里也没有配置助手回传的凭证）。已接好飞书的老部署永远跳过。"""
    from poc_pharma.shared.feature_flags import ff
    if not ff("FEISHU_ONBOARD", True):   # 默认开（状态机幂等·已配置客户扫描即快进不打扰）
        return False
    if os.getenv("FEISHU_APP_ID", "").strip():
        return False
    try:
        from poc_pharma.shared import feishu_provision
        return not await feishu_provision.configured_roles()
    except Exception:  # noqa: BLE001 - 判不出来→不插步骤（宁可少打扰）
        return False


async def seed_ledgers() -> dict[str, Any]:
    """把全部业务台账 + 看板表**预先建齐**（部署完全部台账就都在）。

    部署审计 后的完整链路：①确保业务 base 在（env/Redis 有→用，没有→用配置助手存的主凭证**自动建一个**）；②凭证取真值
    （env 优先→配置助手 Redis 回退）；③mock凭证/无 base → 诚实 skip。老板一键端点与开箱流程共用本函数。"""
    from poc_pharma.feishu import ledger_tables
    from poc_pharma.feishu.client import FeishuClient
    from poc_pharma.shared import feishu_provision as fp
    base_tok = await fp.ensure_ledger_base()
    app_id = (os.getenv("FEISHU_APP_ID") or "").strip()
    secret = (os.getenv("FEISHU_APP_SECRET") or "").strip()
    if not app_id or app_id == "cli_mock_app":
        cred = await fp.primary_credentials()
        if cred:
            app_id, secret = cred
    if not base_tok or not app_id:
        return {"ok": False, "skipped": True, "created": [], "existed": [], "failed": [],
                "reason": "未接飞书（先在配置助手里完成接入）"}
    fc = FeishuClient(app_id=app_id, app_secret=secret, mock_mode=False)
    r = await ledger_tables.seed_all_tables(fc)
    try:
        # 建完自动补可见性（租户内链接可读+老板协作者），失败如实带回、不阻断
        r["share"] = await fp.share_ledger_base()
    except Exception:  # noqa: BLE001
        pass
    return r


async def _seed_ledgers_best_effort() -> dict[str, Any] | None:
    """开箱主流程里的 best-effort 包装：任何异常吞掉，绝不拖垮开箱。

    （每一步引导必须真实）：返回真实结果供 Esther**如实播报**——建了几张、失败几张、还是因为没接飞书而跳过，用户必须知
    道真相。"""
    try:
        r = await seed_ledgers()
        if not r.get("skipped"):
            print(f"[onboarding] 预建台账：新建 {len(r['created'])}、已有 {len(r['existed'])}、"
                  f"失败 {len(r['failed'])}")
            return {"created": len(r["created"]), "existed": len(r["existed"]),
                    "failed": len(r["failed"])}
        print(f"[onboarding] 预建台账跳过：{r.get('reason', '')}")
        return {"skipped": str(r.get("reason") or "未接飞书")}
    except Exception as e:  # noqa: BLE001
        print(f"[onboarding] 预建台账跳过：{type(e).__name__}")
        return None


_RETRY_TASKS: set = set()   # 强引用后台重试任务，防 GC


def _spawn_ledger_retry(eid: int) -> None:
    """台账建库失败 → 后台自动重试到建齐（失败必须想尽一切办法完成，不允许失败）。

    seed_all_tables 幂等（已有的跳过），重试安全。指数退避 10min→最长 1h，不设次数上限；
    每次结果如实更新引导状态（Esther 播报跟着变真相）。进程重启后 _begin_indexing/手动一键
    建表仍可再触发——不留死角。"""
    async def _loop() -> None:
        import asyncio as _aio
        delay = 600.0
        while True:
            await _aio.sleep(delay)
            led = await _seed_ledgers_best_effort()
            try:                                # 把最新真相写回引导状态（播报同步更新）
                from poc_pharma.shared.webauth import _get_redis
                r = await _get_redis()
                raw = await r.get(_key(eid))
                if raw and led is not None:
                    d = json.loads(raw)
                    d.setdefault("scan", {})["ledgers"] = led
                    await r.set(_key(eid), json.dumps(d), ex=_TTL)
            except Exception:  # noqa: BLE001
                pass
            if led is not None and not led.get("skipped") and int(led.get("failed", 0)) == 0:
                print(f"[onboarding] 台账重试成功，全部建齐（eid={eid}）")
                return
            delay = min(delay * 1.5, 3600.0)
    try:
        import asyncio as _aio
        t = _aio.get_running_loop().create_task(_loop())
        _RETRY_TASKS.add(t)
        t.add_done_callback(_RETRY_TASKS.discard)
    except Exception:  # noqa: BLE001
        pass


async def _indexing_work(eid: int) -> None:
    """开箱重活（建 18 张台账 + 扫库分类核实）——**放后台任务**跑，别阻塞 HTTP 请求（M3：串行建 17 表可达数十秒，端点同步
    await 会撞前端 60s 超时报"提交失败"）。"""
    led = await _seed_ledgers_best_effort()    # 部署完/激活后 18 张台账一次性建齐
    sc = await _scan_kb()
    if led is not None:
        sc["ledgers"] = led                    # 真结果进状态 → Esther 如实播报
        if int(led.get("failed", 0)) > 0:      # 有失败 → 后台重试到建齐（不允许失败）
            _spawn_ledger_retry(int(eid))
    # 就绪门只看 internal（贵司自己的资料）——预装对外客服资料凑数会把全新客户直接演成"全部就绪"，跳过上传引导。
    await _set(int(eid), "ready" if sc["internal"] > 0 else "needs_upload", sc)


async def _begin_indexing(eid: int) -> None:
    """置「indexing」态 + 跑重活（建表/扫库）。**可 await**——HTTP 路径的调用方(start_if_fresh/feishu_config_done) 负责把它
    spawn 到后台不阻塞请求。"""
    await _set(int(eid), "indexing", {"total": 0})
    await _indexing_work(int(eid))


def _spawn_bg(coro) -> None:
    """把开箱重活丢后台任务（端点秒回·前端轮询推进）；无事件循环则原地 await 不了→交调用方。"""
    import asyncio
    t = asyncio.get_running_loop().create_task(coro)
    _RETRY_TASKS.add(t)
    t.add_done_callback(_RETRY_TASKS.discard)


async def start(eid: int | None) -> None:
    """CDK 激活成功后调用：需要接飞书 → 先进 feishu_setup 引导；否则照旧真扫描。
    fire-and-forget 语义——任何异常都吞掉，绝不拖垮兑码主流程。"""
    if not eid:
        return
    try:
        # 全新实例先置「未上线」（B）：装完得先把库里的东西过一遍才放行对客接活。原来在这里无条件 set_online(False) 是**严重错
        # 误**——start() 并不是「全新企业首次」专用：①每次兑 CDK（续费/买积分是老客户常规操作）都会调它；
        # ②引导状态只存 Redis 且 30 天 TTL，过期/Redis 重建后老板一登录就回到 none 再走一遍。
        # 而 go_live 是**实例级**开关，会把正在服务的飞书 bot 和对外客服整机打下线。
        # 改成 go_live 里的一次性引导闸（永久标记 + 实例确实为空 双保险）。
        try:
            from poc_pharma.shared import go_live
            await go_live.bootstrap_offline_if_fresh(eid)
        except Exception:  # noqa: BLE001 置不上也不拦引导（默认在线=向后兼容）
            pass
        if await _feishu_stage_needed():
            await _set(int(eid), "feishu_setup", {"total": 0})
            return
        await _begin_indexing(int(eid))
    except Exception:  # noqa: BLE001
        pass


async def start_if_fresh(eid: int | None) -> None:
    """老板首次登录触发（部署审计）：私有部署下激活码兑在服务商账本，本机「兑码成功」这个唯一触发点永不发生 → 首登补触发。幂
    等：已有引导状态（哪怕已完成）绝不重置。

    自愈：旧版就绪门被预装对外资料骗过，把 0 上传客户记成了「ready」——状态存 30 天，升级装上新代码也不会回头引导。故：
    状态=ready 但真扫贵司资料仍为 0→ 退回 needs_upload 重新引导上传（只降级这一种假就绪，真就绪/其他状态绝不动）。"""
    if not eid:
        return
    try:
        st = await state(int(eid))
        cur = str((st or {}).get("state") or "none")
        if cur == "none":
            await start(int(eid))
            return
        if cur == "ready" and int((st or {}).get("internal") or 0) == 0:
            sc = await _scan_kb()
            if sc["internal"] == 0:                 # 复扫确认仍无贵司资料 → 假就绪,自愈
                await _set(int(eid), "needs_upload", sc)
    except Exception:  # noqa: BLE001 - 引导失败绝不影响登录
        pass


async def skip_feishu(eid: int | None) -> dict[str, Any]:
    """暂不用飞书·直接开工（不用飞书的客户不被卡在飞书步骤）→ 跳到检索归档主流程。
    以后随时可在设置里补接飞书。"""
    if not eid:
        return _resp("indexing", {"total": 0})
    await _mark_feishu_skipped(int(eid), True)   # 明确记下这个选择（界面两处引导都按它算「已处理」）
    try:
        await _begin_indexing(int(eid))
    except Exception:  # noqa: BLE001
        pass
    return await state(int(eid))


async def confirm_feishu_registered(eid: int | None) -> dict[str, Any]:
    """客户点「飞书注册完成」→ 进入配置助手阶段。"""
    if not eid:
        return _resp("feishu_config", {"total": 0})
    await _set(int(eid), "feishu_config", {"total": 0})
    return _resp("feishu_config", {"total": 0})


async def feishu_config_done(eid: int | None) -> None:
    """配置助手回传凭证校验通过后调用：继续原有开箱主流程（检索归档知识库）。"""
    if not eid:
        return
    await _mark_feishu_skipped(int(eid), False)  # 飞书真接上了：之前选过「暂不用」也不再算
    try:
        await _begin_indexing(int(eid))
    except Exception:  # noqa: BLE001
        pass


async def confirm_uploaded(eid: int | None) -> dict[str, Any]:
    """客户点「我已全部上传完成」→ 真复核一次：有 → ready；仍空 → still_empty。"""
    if not eid:
        return _resp("ready", {"total": 0})
    sc = await _scan_kb()
    if sc["internal"] > 0:                        # 同就绪门：只认贵司自己的资料
        # （识别完才算真正传完、真确认才开工）——投射客户端进「识别中」，只有识别真完成回执（soul:recognized·中央 200+行业落库后
        # 才写）才转 ready。
        from poc_pharma.shared import soul_builder
        if soul_builder.is_projection():
            import time as _time
            rec = await _recognized_receipt()
            since = int(_time.time())
            if rec and since - int(rec.get("t") or 0) < 900:   # 15min 内已有真回执→直接就绪
                sc["industry"] = str(rec.get("industry") or "")
                await _set(int(eid), "ready", sc)
                return _resp("ready", sc)
            sc["since"] = since
            await _set(int(eid), "recognizing", sc)
            soul_builder.fire_from_kb()           # 从库里补触发识别（覆盖升级前已传的场景）
            return _resp("recognizing", sc)
        await _set(int(eid), "ready", sc)         # 非投射端（开发/中央）无识别环节，行为不变
        return _resp("ready", sc)
    await _set(int(eid), "needs_upload", sc)      # 仍空 → 底层回 needs_upload 常态（按钮还在）
    return _resp("still_empty", sc)


async def _recognized_receipt() -> dict[str, Any] | None:
    """读识别完成回执（soul_builder 只在中央真收下+行业真落库后才写）。"""
    try:
        from poc_pharma.shared.webauth import _get_redis
        r = await _get_redis()
        raw = await r.get("soul:recognized")
        return json.loads(raw) if raw else None
    except Exception:  # noqa: BLE001
        return None


async def state(eid: int | None) -> dict[str, Any]:
    """给前端轮询：{state, kb_count, internal, concierge, bad, speaker:'mi', message}。
    未开始/读失败 → state='none'（不打扰）。
    老板选过「暂不用飞书」→ 多带 `feishu_skipped: True`（只在选过时带·引导状态过期回到 none 之后也带）。"""
    out = await _state_core(eid)
    if eid and await _feishu_skipped(int(eid)):
        out["feishu_skipped"] = True
    return out


async def _state_core(eid: int | None) -> dict[str, Any]:
    if not eid:
        return {"state": "none", "speaker": "mi", "message": ""}
    try:
        from poc_pharma.shared.webauth import _get_redis
        r = await _get_redis()
        raw = await r.get(_key(int(eid)))
        if not raw:
            return {"state": "none", "speaker": "mi", "message": ""}
        d = json.loads(raw)
        cur, sc = str(d.get("state") or "none"), d.get("scan") or {"total": 0}
        if cur == "recognizing":
            # 只认真回执，绝不计时假装完成（真的确认没问题了才算开始工作）
            import time as _time
            rec = await _recognized_receipt()
            since = int(sc.get("since") or 0)
            if rec and int(rec.get("t") or 0) >= since:
                sc["industry"] = str(rec.get("industry") or "")
                await _set(int(eid), "ready", sc)
                return _resp("ready", sc)
            # 没回执 → **系统自动重试**（失败必须想尽一切办法完成，不允许失败）。每 ≥10 分钟自动补触发一次识别（soul_builder 自带
            # 10min 锁防打爆），诚实计次进话术；绝不假装完成、也绝不甩给用户手动重试。
            now = int(_time.time())
            last_try = int(sc.get("last_try") or since)
            if now - last_try >= 600:
                sc["last_try"] = now
                sc["tries"] = int(sc.get("tries") or 0) + 1
                await _set(int(eid), "recognizing", sc)
                from poc_pharma.shared import soul_builder
                soul_builder.fire_from_kb()
        return _resp(cur, sc)
    except Exception:  # noqa: BLE001
        return {"state": "none", "speaker": "mi", "message": ""}
