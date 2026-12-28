"""业务流程地图——「状态」落在流程哪一步、每一步该在多久之内出现什么凭证。

为什么要有它（讨论「信息不一致怎么判断」「有更好的方案吗」）：
- 判一致：ERP 写「项目完成」、客户说「还没验收」——两句话放到同一条流程上看，一个在「交付」、一个在「验收」，
  前后相接，**不矛盾**；只有同一步骤两种说法（ERP「已验收」·客户「没验收」）才算真矛盾。这里把各家的说法
  （中 / 英 / 马）映射到流程步骤 + 「做完了 / 还没做完」。
- 流程预期：每一步有预期天数和所需凭证（交付后 7 天没收到验收确认、开票后 30 天没回款）——「信息不一致」变成
  「该有的东西没出现」，这是确定的，不用猜谁对谁错。到期没出现 → 自动追（见 bizview_conflicts.flow_sweep）。

出厂带一份通用流程地图（签约 → 交付 → 验收 → 开票 → 回款）；行业包（知识包行业层 yaml）可以带 `flow_map:` 一节覆盖
（同形：steps 列表·每步 key / name / voucher / expect_days / done / not）。读不到行业包 / 格式不对 → 用通用那份。
纯数据 + 纯函数（行业包读取除外·有缓存），不碰价格、不碰价格红线。
"""
from __future__ import annotations

import re
import time
import unicodedata
from typing import Any

from poc_pharma.shared import bizview_flows as bvf

# 通用流程地图：流程地图只在 bizview_flows（C1）一处定义——步骤名 / 凭证 / 预期天数 / 「做完了·没做完」说法都在那边，这
# 里由它生成（原来两边各抄一份，改一边另一边不跟）。kinds 沿用 C2 原来的（项目 / 订单 / 合同）。
GENERIC_FLOW: dict[str, Any] = {**bvf.status_flow(bvf.FLOWS["b2b"]), "kinds": ["project", "order", "contract"]}

# 只有这些步骤牵涉钱（状态冲突落在这里 = 高风险·交负责人确认）
MONEY_STEPS = ("invoiced", "paid")
CONTRACT_STEPS = ("signed",)
FLOW_CACHE_SEC = 3600
_CACHE: dict[str, Any] = {"at": 0.0, "flow": None}


def _norm(s: Any) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", str(s or "")).lower()).strip()


def _valid(flow: Any) -> bool:
    if not isinstance(flow, dict):
        return False
    steps = flow.get("steps")
    if not isinstance(steps, list) or not 2 <= len(steps) <= 12:
        return False
    keys: set[str] = set()
    for st in steps:
        if not isinstance(st, dict) or not isinstance(st.get("key"), str) or not st["key"]:
            return False
        if st["key"] in keys:
            return False
        keys.add(st["key"])
        for k in ("done", "not"):
            if not isinstance(st.get(k, []), list):
                return False
        ed = st.get("expect_days")
        if ed is not None and (not isinstance(ed, (int, float)) or isinstance(ed, bool) or not 0 < ed <= 365):
            return False
    return True


def _industry_flow() -> dict[str, Any] | None:
    """行业包（知识包行业层）里的 flow_map；读不到 / 不合格 → None。"""
    try:
        from poc_pharma.jinnang.jinnang_loader import load_jinnang
        fm = (load_jinnang() or {}).get("flow_map")
    except Exception:  # noqa: BLE001 - 行业包读不到就用通用那份
        return None
    return fm if _valid(fm) else None


def _c1_industry_flow() -> dict[str, Any] | None:
    """C1 那边给当前行业登记了自己的 b2b 流程（register_industry_flow）→ 转成这里的形状；没有 → None（用通用那份）。"""
    try:
        cur = bvf.flows_for_industry().get("b2b")
    except Exception:  # noqa: BLE001
        return None
    if not cur or cur is bvf.FLOWS.get("b2b"):
        return None
    fm = bvf.status_flow(cur, key="industry", name="行业流程")
    return fm if _valid(fm) else None


def flow_map(*, refresh: bool = False) -> dict[str, Any]:
    """当前生效的流程地图（行业包 > C1 的行业覆盖 > 通用）。缓存一小时。"""
    now = time.monotonic()
    if refresh or _CACHE["flow"] is None or now - float(_CACHE["at"]) > FLOW_CACHE_SEC:
        _CACHE["flow"] = _industry_flow() or _c1_industry_flow() or GENERIC_FLOW
        _CACHE["at"] = now
    flow = _CACHE["flow"]
    return flow if isinstance(flow, dict) else GENERIC_FLOW


def set_flow_for_tests(flow: dict[str, Any] | None) -> None:
    _CACHE["flow"] = flow
    _CACHE["at"] = time.monotonic() if flow is not None else 0.0


def steps(flow: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    return list((flow or flow_map()).get("steps") or [])


def step_index(key: str, flow: dict[str, Any] | None = None) -> int:
    for i, st in enumerate(steps(flow)):
        if st.get("key") == key:
            return i
    return -1


def parse_status(text: Any, flow: dict[str, Any] | None = None) -> set[tuple[int, bool]] | None:
    """一句状态说法 → {(步骤序号, 做完了?)}；一句里可以有几条（「已交付，还没验收」）。认不出 → None。

    做法：所有说法按长度从长到短找，找到的那一段挖掉再找（「未验收」不会再被「验收」类短说法咬一口）；
    同一步骤既说做完又说没做完 → None（自相矛盾 = 认不出·交后面按文字判 / 待确认）。"""
    s = _norm(text)
    if not s:
        return None
    phrases: list[tuple[str, int, bool]] = []
    for i, st in enumerate(steps(flow)):
        for p in st.get("done") or []:
            if _norm(p):
                phrases.append((_norm(p), i, True))
        for p in st.get("not") or []:
            if _norm(p):
                phrases.append((_norm(p), i, False))
    phrases.sort(key=lambda x: len(x[0]), reverse=True)
    found: set[tuple[int, bool]] = set()
    rest = s
    for p, i, done in phrases:
        ascii_word = p.isascii()
        pat = re.compile(r"(?<![a-z])" + re.escape(p) + r"(?![a-z])") if ascii_word else re.compile(re.escape(p))
        if pat.search(rest):
            found.add((i, done))
            rest = pat.sub(" \x00 ", rest)
    if not found:
        return None
    for i, _d in found:
        if (i, True) in found and (i, False) in found:
            return None
    return found


def position(claims: set[tuple[int, bool]]) -> tuple[int, int]:
    """(做完到第几步·-1=没说, 从第几步起没做完·大数=没说)。做完第 k 步 = 前面各步都做完；第 k 步没做完 = 后面各步都没做完。"""
    done = max((i for i, d in claims if d), default=-1)
    not_from = min((i for i, d in claims if not d), default=10_000)
    return done, not_from


def reached_step(text: Any, flow: dict[str, Any] | None = None) -> int:
    """这句状态说法做完到第几步（-1 = 认不出 / 一步都没做完）。"""
    c = parse_status(text, flow)
    if not c:
        return -1
    d, n = position(c)
    return d if d < n else -1


# ── C2-4 流程预期：到期没出现凭证 → 自动追（只在内部问负责人 + 待办·不对外）──────────────────────────────
# 节流与条件触发（auto_triggers）同一套口径：同一对象同一步骤 BIZVIEW_FLOW_COOLDOWN_DAYS（默认 7）天内只追一次；每家企业每天最多
# BIZVIEW_FLOW_DAILY_CAP（默认 20）次；Argus 紧急锁定期间不追；后台在钉好企业的系统会话里跑（dash:{企业}:sys·后台口径）。
# 追的记录存 biz_docs（kind bv_flow·ref e{对象}）：acted = 每步最近一次追的时间；log = 最近 50 次（周报「自动追凭证 N 次」用）。
FLOW_DOC = "bv_flow"
# · 基线：流程预期在这家企业**第一次开始检查的时刻**记一笔（同一个 kind·ref = BASE_REF·只记一次）。在这之前就已经走到的
#   步骤是「老账」——升级 / 首次导入时带进来的历史订单，早就过了预期天数，不追（原来升级当天每天 20 条刷给老板、没完没了）；
#   之后才走到的步骤照常追。基线读不到 → 这一轮不追（判断不了是不是老账）。
# · 逐条推送另设更低的上限 BIZVIEW_FLOW_PUSH_DAILY（默认 5·不超过当天总名额）：超出的只记进负责人的「我的待办」
#   （不设到期提醒），每人每天只并成一条「其余的不再逐条提醒」。当天总名额 BIZVIEW_FLOW_DAILY_CAP 不变。
BASE_REF = "base"
_BASE: dict[int, float] = {}
MERGED_TEXT = ("今天到期还没收到凭证的对象比较多，其余的不再逐条提醒：都已放进你的「我的待办」，请在那里统一跟进"
               "（拿到凭证后在 Lucia 里记一笔或上传单据）。")


def _env_int(name: str, default: int) -> int:
    import os
    try:
        return int(os.getenv(name, str(default)))
    except ValueError:
        return default


def push_daily() -> int:
    """每家企业每天最多逐条推送几次追凭证（默认 5·0 = 都只记待办·不超过当天总名额）。"""
    import os
    cap = max(0, _env_int("BIZVIEW_FLOW_DAILY_CAP", 20))
    try:
        n = int(os.getenv("BIZVIEW_FLOW_PUSH_DAILY", "5"))
    except ValueError:
        n = 5
    return max(0, min(n if n >= 0 else 5, cap))


async def _baseline_real(eid: int) -> float:
    """流程预期在这家企业第一次开始检查的时刻（epoch 秒·只记一次·进程内记住）。"""
    from poc_pharma.shared import biz_store
    e = int(eid)
    if e in _BASE:
        return _BASE[e]
    st = biz_store.store()
    rows = await st.list(FLOW_DOC, e, ref=BASE_REF, limit=1)
    since = float(((rows[0].get("data") or {}).get("since")) or 0) if rows else 0.0
    if not rows or since <= 0:
        since = time.time()
        if rows:
            await st.update(FLOW_DOC, e, rows[0]["id"], {"data": {"since": since}})
        else:
            await st.insert(FLOW_DOC, e, {"since": since}, status="base", ref=BASE_REF)
    _BASE[e] = since
    return since


async def baseline(eid: int) -> float:
    return await _baseline_real(eid)


def chat_id_for(eid: int, uid: int, entity_id: int) -> str:
    """以后要把追凭证交给同事办时用的系统会话号（与条件触发 dash:{企业}:{人}:sys:trg{规则} 同口径：不进对话中枢记录、
    习惯不学、自动记忆不记、用量按后台记）。本批只在内部问人，不派同事。"""
    return f"dash:{int(eid)}:{int(uid)}:sys:bvf{int(entity_id)}"


def reached(claims: list[Any], state_status: Any = None, flow: dict[str, Any] | None = None) -> tuple[int, float]:
    """(做完到第几步, 最早说到这一步的时间)。先认 C1 算出的当前状态（权威顺序已在 C1 那边定好）；没有就用内部来源（外来的
    只当信号）里走得最远的；再没有才看全部。认不出 → (-1, 0)。"""
    from poc_pharma.shared import bizview_compare as bc
    flow = flow or flow_map()
    idx = reached_step(state_status, flow) if state_status is not None else -1
    if idx < 0:
        inner = [c for c in claims if not c.tainted and str(c.source).split(":", 1)[0] not in ("chat", "ecom")]
        for pool in (inner, claims):
            idx = max((reached_step(bc._text(c.value), flow) for c in pool), default=-1)
            if idx >= 0:
                break
    if idx < 0:
        return -1, 0.0
    times = [c.as_of for c in claims if c.as_of and reached_step(bc._text(c.value), flow) >= idx]
    return idx, (min(times) if times else 0.0)


async def check_and_chase(eid: int, entity_id: int) -> bool:
    """看一个对象的流程走到哪了：下一步该在多少天内出现、到期没出现就追。返回「还要不要定时再看」（走完了 / 没有状态 → False）。"""
    from poc_pharma.shared import bizview_compare as bc
    from poc_pharma.shared import bizview_conflicts as bvc
    if not bvc.enabled(eid):
        return False
    try:        # Y-1：第一次检查就把基线记下（不等到第一次要追的时候——那时再记，眼前这一个会被当成老账）
        base: float | None = await baseline(eid)
    except Exception:  # noqa: BLE001
        base = None
    flow = flow_map()
    facts = await bvc._facts(eid, entity_id)
    if not facts:
        return False
    state = await bvc._state(eid, entity_id)
    info = bvc.entity_info(entity_id, state, facts)
    if info["kind"] and info["kind"] not in (flow.get("kinds") or GENERIC_FLOW["kinds"]):
        return False
    claims = [c for f in facts if bc.field_kind(str(f.get("field") or "")) == bc.STATUS
              for c in [bc.claim_from_fact(f)] if c is not None]
    if not claims:
        return False
    fields = bvc.state_fields(state)
    st_val = next((v.get("value") for k, v in fields.items() if bc.field_kind(k) == bc.STATUS), None)
    idx, at = reached(claims, st_val, flow)
    all_steps = steps(flow)
    if idx >= len(all_steps) - 1:
        return False                                          # 走完了
    nxt = all_steps[idx + 1]
    days = nxt.get("expect_days")
    if not days or not at or idx < 0:
        return True
    if any((idx + 1, True) in (parse_status(bc._text(c.value), flow) or set()) for c in claims):
        return True                                           # 有人说下一步已经做了（是不是一致交冲突识别）
    over = (time.time() - at) / 86400.0
    if over < float(days):
        return True
    if base is None:
        return True                                           # 基线读不到：判断不了是不是老账，这一轮不追、下次再看
    if at < base:
        return False                                          # 功能启用之前就已经走到这一步的老账：不追、也不再定时回来看
    info["owner_uid"] = await bvc._responsible(eid, entity_id, info.get("owner_uid"))   # 负责人按真业务全景认
    await _chase(eid, info, all_steps[idx], nxt, int(over))
    return True


async def _chase(eid: int, info: dict[str, Any], prev: dict[str, Any], nxt: dict[str, Any], over_days: int) -> bool:
    from datetime import UTC, datetime, timedelta

    from poc_pharma.shared import biz_store
    from poc_pharma.shared import bizview_actions as bva
    from poc_pharma.shared import bizview_conflicts as bvc
    st = biz_store.store()
    ref = f"e{int(info['entity_id'])}"
    rows = await st.list(FLOW_DOC, eid, ref=ref, limit=1)
    doc = rows[0] if rows else None
    data = dict((doc or {}).get("data") or {})
    acted = dict(data.get("acted") or {})
    now = datetime.now(UTC)
    last = acted.get(str(nxt.get("key")))
    cool = timedelta(days=max(1, _env_int("BIZVIEW_FLOW_COOLDOWN_DAYS", 7)))
    if last and str(last) > (now - cool).isoformat():
        return False
    if await bva._locked(eid) or not await bva.cap_ok(eid, "flow", _env_int("BIZVIEW_FLOW_DAILY_CAP", 20)):
        return False
    if not (await bva.gov_begin(eid, "chase_evidence"))[0]:     # C6：企业调严 / 熔断 / 判不了 → 不自动追
        return False
    owner = info.get("owner_uid")
    targets = sorted(await bva._active(eid, {int(owner)})) if owner else []
    if not targets:
        targets = (await bva._bosses(eid))[:1]
    names = await bvc.names_now()
    label = str(info.get("label") or "")[:40]
    voucher = str(nxt.get("voucher") or "凭证")
    text, todo = bvc.guard([
        f"「{label}」{prev.get('name')}已经 {over_days} 天了，还没收到{nxt.get('name')}的凭证（需要：{voucher}）。"
        "请跟进一下，拿到后在 Lucia 里记一笔或上传单据。",
        f"追{nxt.get('name')}：「{label}」——{voucher}"], names)
    # Y-1：逐条推送有更低的上限；超出的只记待办（不设到期提醒），每人每天并成一条
    quota = push_daily()
    single = bool(quota > 0 and await bva.cap_ok(eid, "flowpush", quota))
    for uid in targets:
        if single:
            await bva._push(eid, uid, text)
        elif await bva.cap_ok(eid, f"flowmerge:{int(uid)}", 1):
            await bva._push(eid, uid, MERGED_TEXT)
    if targets:
        try:
            await st.insert(bva.TODO, eid, {"text": todo, "customer": label, "due": "", "source": "bizview_flow",
                                            "entity_id": int(info["entity_id"]), "step": nxt.get("key")},
                            status="open", owner_uid=int(targets[0]), ref=f"bvf{int(info['entity_id'])}",
                            due_at=(now + timedelta(days=2)) if single else None)
        except Exception:  # noqa: BLE001
            pass
    acted[str(nxt.get("key"))] = now.isoformat()
    data.update({"entity_id": int(info["entity_id"]), "acted": acted,
                 "log": (list(data.get("log") or []) + [now.isoformat()])[-50:]})
    if doc:
        await st.update(FLOW_DOC, eid, doc["id"], {"data": data})
    else:
        await st.insert(FLOW_DOC, eid, data, status="active", ref=ref)
    bvc._audit("bizview_flow_chase", eid=eid, entity=int(info["entity_id"]), step=nxt.get("key"), days=over_days,
               people=len(targets))
    if targets:
        await bva.gov_log(eid, "chase_evidence", owner_uid=int(targets[0]),
                          summary=f"「{label}」{prev.get('name')}已 {over_days} 天，"
                                  + (f"提醒负责人跟进{nxt.get('name')}的凭证" if single
                                     else f"把跟进{nxt.get('name')}的凭证记进负责人的待办（今天逐条提醒已满）"),
                          why=f"按流程这一步该有「{voucher}」，到期还没出现",
                          basis="平台规则：流程预期——到期没出现凭证就主动追")
    return True


async def chases_since(eid: Any, since: Any) -> int:
    """这段时间自动追了几次凭证（周报用）。"""
    from poc_pharma.shared import biz_store
    iso = since.isoformat() if hasattr(since, "isoformat") else str(since)
    n = 0
    for r in await biz_store.store().list(FLOW_DOC, eid, limit=2000):
        n += sum(1 for t in ((r.get("data") or {}).get("log") or []) if str(t) >= iso)
    return n
