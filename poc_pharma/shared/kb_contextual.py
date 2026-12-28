"""知识库「段落背景」。

做法（公开的 Contextual Retrieval）：请云端 AI 读整份资料，给每一小段写一句背景（属于哪份资料、谁和谁、第几条、讲什么），
拼在段落前面再算向量——检索时「这一段在讲什么」更清楚，召回更准。**原文一个字不动**：存给 AI 读的 `kb_chunks.text`
照旧是原段落，变的只是这一段的向量。

流程：
- 上传照旧当场入库（knowledge_base.ingest_document·前缀=【来源名】〔标题〕·立刻能搜到）——**本模块不碰入库那条路**；
- main 生命周期里的后台循环（`loop()`·串行·一次一份）从库里挑「还没写背景 / 内容变了」的资料：
  按段号把入库时的切片还原成整份文字（`recover_prefixes`：重切一遍逐段核对，核对不上的资料不写、一个字不送出）→
  整份（太长则分窗）放进带缓存断点的块、每次一批（默认 20 段）请云端写背景 → 过注入中和 + 价格清洗 + 去换行 + 截长 →
  这些段的向量换成 `【来源名】〔标题〕〔背景：…〕原文` 重算；
- 状态记在 `kb_contextual`（迁移 0034·三保险）：内容指纹没变就不再写（同内容重传直接复用、不花积分）；
  失败 / 超时 / 开关关着 → 保持入库时的前缀，检索不受影响。

绝不上云：`confidential`（含被红线词自动升机密的、写之前再对一遍当下的机密红线词）、AI 沉淀件（research / experience）
与自动生成的客户画像（icp）——这些资料的内容一个字都不进请求。多租户中央栈认不出归属企业的资料也不碰。审计加固：①**每一
批发出前**再核一遍（资料没换版本 / 没转机密 / 同系列各卷都不是机密 / 企业开关仍开 /当下机密红线词没命中·红线名单读不到
当有），不满足立刻停、这一份不改向量；②超长资料分卷后，同系列任何一卷是机密 =整份不写；③新上传等 10 分钟（
`KB_CTX_DELAY_SEC`）再处理，给老板改密级留时间；④修复前入库的音视频转写稿（当时上传选「机密」也会按「内部」入库）默认
不写背景（`KB_CTX_LEGACY_MEDIA=1` 才放开·排查脚本 poc_pharma/scripts/kb_media_sensitivity_audit）；⑤已写好的批次随写随
落库，重启后接着写、不重扣；⑥关掉再打开 / 换向量模型引起的「复用背景重算」与「改回原样」按每天段数封顶（
`KB_CTX_DAILY_REEMBED`）+ 每轮时间预算分批铺开，不堵新上传。

开关：企业级 `FF_KB_CONTEXT`（runtime_flags·出厂开·老板在知识库页 / 成本与用量里可关）。关了 = 不再写；已写过背景的
资料后台把向量改回入库时的样子（背景留着，再打开时免费复用）。运维应急总闸 env `KB_CONTEXT=0`（整个循环不起）。

计费：按积分记到资料所属企业——客户机经中央（请求头 X-QK-Purpose 白名单值·积分明细写「知识库整理」）；
中央托管企业本机直扣（usage_tracker 按 dash:{企业} 归属）。新上传优先；存量资料每企业每天封顶慢慢补。

写背景的调用是**可替换的出口**：`ContextWriter`（available() + write()）——现在是 `CloudWriter`，以后换成自家模型
另写一个同样的类、`set_writer()` 换上即可，调用方一行不动。明文不写任何型号名（取 brain_tiers 档位常量）。
"""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import os
import re
import time
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

from poc_pharma.shared import brain_tiers as _bt
from poc_pharma.shared import knowledge_base as kb
from poc_pharma.shared.content_pack import text as content_text

FLAG = "FF_KB_CONTEXT"
AGENT = "kb_context"          # 用量表的用途代号 = 经中央时的请求头用途（积分明细显示「知识库整理」）
GEN_VERSION = "v1"            # 提示词 / 输出格式的版本（只记账；换版本不自动重写，内容变了才重写）
# 不送云端的资料种类：AI 自己沉淀的（深度研究 / 经验）+ 自动生成的客户画像
SKIP_KINDS: tuple[str, ...] = (*kb.AI_DEPOSIT_KINDS, "icp")
NOTE_MAX_WIDE = 80            # 中文（全角）一句话最多 80 字
NOTE_MAX_NARROW = 200         # 英文 / 马来语一句话最多 200 个字符（约 30~40 个词）

# 三保险同一份 DDL：本模块首次用前自愈 / db/migrations/0034_kb_contextual.sql / db/schema.sql
DDL = """CREATE TABLE IF NOT EXISTS kb_contextual (
    chat_id      VARCHAR(80)  NOT NULL,
    source_name  VARCHAR(300) NOT NULL,
    source_id    INTEGER,
    content_hash VARCHAR(64)  NOT NULL DEFAULT '',
    notes        TEXT         NOT NULL DEFAULT '',
    state        VARCHAR(16)  NOT NULL DEFAULT 'waiting',
    applied      BOOLEAN      NOT NULL DEFAULT FALSE,
    embed_model  VARCHAR(120) NOT NULL DEFAULT '',
    gen_version  VARCHAR(16)  NOT NULL DEFAULT '',
    tries        INTEGER      NOT NULL DEFAULT 0,
    next_try_at  TIMESTAMPTZ,
    reason       VARCHAR(40)  NOT NULL DEFAULT '',
    updated_at   TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    PRIMARY KEY (chat_id, source_name)
);
CREATE INDEX IF NOT EXISTS idx_kb_contextual_applied ON kb_contextual(applied) WHERE applied;"""


# ════════════════════════ 参数（env 可调·每次现读） ════════════════════════
def _int_env(name: str, default: int, lo: int = 0) -> int:
    try:
        return max(lo, int(os.getenv(name, str(default)) or default))
    except ValueError:
        return default


def _float_env(name: str, default: float, lo: float = 0.0) -> float:
    try:
        return max(lo, float(os.getenv(name, str(default)) or default))
    except ValueError:
        return default


def model() -> str:
    """写背景用的型号（brain_tiers 档位常量·env KB_CTX_MODEL 可换）。"""
    return os.getenv("KB_CTX_MODEL", "").strip() or _bt.LITE55


def worker_enabled() -> bool:
    """运维应急总闸（env KB_CONTEXT=0 → 后台循环整个不起·已写的背景原样留着）。"""
    return (os.getenv("KB_CONTEXT", "1") or "1").strip().lower() not in ("0", "off", "false", "no")


# ════════════════════════ 纯函数：还原整份资料 / 入库前缀 ════════════════════════
def content_hash(source_name: str, raws: list[str]) -> str:
    """这份资料这一版内容的指纹（资料名 + 各段原文·与入库切片一一对应）。"""
    h = hashlib.sha256((source_name or "").encode("utf-8"))
    for r in raws:
        h.update(b"\x1e")
        h.update((r or "").encode("utf-8"))
    return h.hexdigest()


def _overlap_cut(prev: str, cur: str, overlap: int) -> tuple[int, str]:
    """相邻两段的重叠：返回 (k, w)——cur 开头 k 个字是上一段尾巴的重复；w=上一段末行被 strip 掉的尾部空白。

    入库切片时下一段 = (上一段缓冲区最后 overlap 个字 + 新内容).strip()，上一段缓冲区以「上一段原文 + w + 换行」结尾，
    所以重叠部分可以精确算出来、逐字核对（对不上 = 0·不猜）。"""
    if overlap <= 0 or not cur:
        return 0, ""
    for j in sorted({i + 1 for i, ch in enumerate(cur[:overlap]) if ch == "\n"}, reverse=True):
        head = cur[:j - 1]
        w = head[len(head.rstrip()):]
        if cur[:j] == (prev + w + "\n")[-overlap:].lstrip():
            return j, w
    return 0, ""


def _dechunk(raws: list[str], overlap: int, size: int) -> tuple[str, list[str]]:
    """各段原文 → (能重切出同样各段的整份文字, 每段去掉重叠后的新内容)。

    切片单元按行；一行超长无标点会被硬切成正好 size 字的几块——还原时把这几块拼回一行（下一块以 # 开头的不拼：那是标题行）。"""
    units: list[str] = []
    rests: list[str] = []
    for i, cur in enumerate(raws):
        if i == 0:
            rest = cur
        else:
            k, w = _overlap_cut(raws[i - 1], cur, overlap)
            if w and units:
                units[-1] += w
            rest = cur[k:]
        rests.append(rest)
        if rest:
            units.extend(rest.split("\n"))
    merged: list[str] = []
    carry: str | None = None
    for u in units:
        if carry is not None and u.startswith("#"):
            merged.append(carry)
            carry = None
        if carry is not None:
            carry += u
            if len(u) != size:
                merged.append(carry)
                carry = None
            continue
        if len(u) == size:
            carry = u
        else:
            merged.append(u)
    if carry is not None:
        merged.append(carry)
    return "\n".join(merged), rests


def recover_prefixes(raws: list[str], source_name: str) -> list[str] | None:
    """各段入库时算向量用的前缀（【来源名】〔标题〕）——把整份文字还原后按入库同一个切片函数重切一遍、逐段核对原文。

    核对不上（切片参数改过 / 极少见的排版）→ None：这份资料不写背景（一个字不送出），保持入库原样。"""
    if not raws:
        return None
    full, _ = _dechunk(list(raws), kb.CHUNK_OVERLAP, kb.CHUNK_SIZE)
    again = kb.chunk_text(full, source_name, chunk_size=kb.CHUNK_SIZE, overlap=kb.CHUNK_OVERLAP)
    if [c["raw"] for c in again] != list(raws):
        return None
    out: list[str] = []
    for c in again:
        ctx, raw = str(c["contextual"]), str(c["raw"])
        if not ctx.endswith(raw):
            return None
        out.append(ctx[:len(ctx) - len(raw)])
    return out


def contextual_text(prefix: str, note: str, raw: str) -> str:
    """拿去算向量的文字：有背景 = 【来源名】〔标题〕〔背景：…〕原文；没有 = 入库时原样。"""
    return f"{prefix}〔背景：{note}〕{raw}" if note else f"{prefix}{raw}"


# ── 分窗与分批（每次请求的提示总长压在长提示档门槛以下·见 model_registry.LONG_PROMPT_TIER） ──
def _wide(ch: str) -> bool:
    o = ord(ch)
    return (0x2E80 <= o <= 0x9FFF or 0xAC00 <= o <= 0xD7AF or 0xF900 <= o <= 0xFAFF
            or 0xFF00 <= o <= 0xFFEF or 0x3000 <= o <= 0x303F)


def est_tokens(text: str) -> int:
    """保守估一段文字的 token 数（中文按每字 1.6、其余每字 0.35·宁多不少）。只用来分窗，计费按真实用量。"""
    s = text or ""
    w = sum(1 for ch in s if _wide(ch))
    return int(w * 1.6 + (len(s) - w) * 0.35) + 1


@dataclass
class Window:
    text: str                               # 放进缓存块的资料文字（整份 / 开头 + 这一窗）
    batches: list[list[int]] = field(default_factory=list)


def plan_windows(raws: list[str], rests: list[str], todo: list[int]) -> list[Window]:
    """要写背景的段号 → 几个窗口（每窗一份缓存块）× 每窗几批。整份估算放得下 = 一窗。"""
    want = sorted({i for i in todo if 0 <= i < len(raws)})
    if not want:
        return []
    window_tokens = _int_env("KB_CTX_WINDOW_TOKENS", 70000, 2000)
    head_chars = _int_env("KB_CTX_HEAD_CHARS", 2000, 0)
    whole = "\n".join(r for r in rests if r)
    groups: list[tuple[str, list[int]]] = []
    if est_tokens(whole) <= window_tokens:
        groups.append((whole, list(range(len(raws)))))
    else:
        head = whole[:head_chars]
        base = est_tokens(head) + 30
        spans: list[list[int]] = []
        cur: list[int] = []
        tok = base
        for i, r in enumerate(rests):
            t = est_tokens(r) + 1
            if cur and tok + t > window_tokens:
                spans.append(cur)
                cur, tok = [], base
            cur.append(i)
            tok += t
        if cur:
            spans.append(cur)
        for n, sp in enumerate(spans):
            body = "\n".join(rests[i] for i in sp if rests[i])
            text = body if sp[0] == 0 else f"{head}\n……（中间省略）……\n{body}"
            if n < len(spans) - 1:
                text += "\n……（后面还有）……"
            groups.append((text, sp))
    batch = _int_env("KB_CTX_BATCH", 20, 1)
    seg_tokens = _int_env("KB_CTX_SEG_TOKENS", 16000, 500)
    out: list[Window] = []
    for text, idxs in groups:
        pick = [i for i in idxs if i in set(want)]
        if not pick:
            continue
        win = Window(text=text)
        cur_b: list[int] = []
        tok_b = 0
        for i in pick:
            t = est_tokens(raws[i])
            if cur_b and (len(cur_b) >= batch or tok_b + t > seg_tokens):
                win.batches.append(cur_b)
                cur_b, tok_b = [], 0
            cur_b.append(i)
            tok_b += t
        if cur_b:
            win.batches.append(cur_b)
        out.append(win)
    return out


# ════════════════════════ 提示词 / 解析 / 清洗 ════════════════════════
SYSTEM = content_text("knowledge.context_sys")


def _attr(s: str) -> str:
    return (s or "").replace('"', "＂").replace("<", "＜").replace(">", "＞")


def _body(s: str) -> str:
    """资料正文原样给，只把会提前闭合外层标记的写法拆开（资料是数据不是指令）。"""
    return (s or "").replace("</资料>", "</ 资料>").replace("</段>", "</ 段>").replace("</段落>", "</ 段落>")


@dataclass
class WriteRequest:
    source_name: str
    document: str                                     # 放进缓存块的整份（或分窗）资料文字
    segments: list[tuple[int, str]]                   # (段号, 这段原文)


@dataclass
class WriteResult:
    notes: dict[int, str] = field(default_factory=dict)
    refused: bool = False                             # 云端拒写（安全分类）→ 这一版内容不再试


def build_messages(req: WriteRequest) -> list[dict[str, Any]]:
    """缓存块 = 系统要求 + 整份资料；每批只换后面的段落。

    资料与段落都用纯文本「文件」块交出去，文字块里只有一句要求：经中央时网关的对话快照只记文字块，
    客户资料原文不进服务方后台的对话监视（资料名放在文件块的标题里，也不进文字块）。"""
    doc = {"type": "document", "title": _attr(req.source_name)[:200] or "资料",
           "source": {"type": "text", "media_type": "text/plain",
                      "data": f'<资料 名称="{_attr(req.source_name)}">\n{_body(req.document)}\n</资料>'},
           "cache_control": {"type": "ephemeral"}}              # 5 分钟缓存（同一份资料的批次几分钟内跑完）
    segs = "\n".join(f'<段 号="{i}">\n{_body(raw)}\n</段>' for i, raw in req.segments)
    seg_doc = {"type": "document", "title": "要写背景的段落",
               "source": {"type": "text", "media_type": "text/plain", "data": f"<段落>\n{segs}\n</段落>"}}
    ask = {"type": "text", "text": (f"第一份文件是整份资料，第二份文件是要写背景的 {len(req.segments)} 段（每段带段号）。"
                                    "请按要求为这些段各写一句背景，只输出 JSON 数组。")}
    return [{"role": "user", "content": [doc, seg_doc, ask]}]


_IDX_KEYS = ("i", "idx", "index", "id", "n", "段号", "号")
_TXT_KEYS = ("c", "context", "背景", "text", "note", "bg", "background")
_LINE = re.compile(r"^\s*[\[(（【]?\s*(\d{1,4})\s*[\])）】]?\s*[:：.、．\-]\s*(.+?)\s*$")


def _item(obj: Any) -> tuple[int, str] | None:
    if not isinstance(obj, dict):
        return None
    idx: Any = next((obj[k] for k in _IDX_KEYS if k in obj), None)
    txt: Any = next((obj[k] for k in _TXT_KEYS if k in obj), None)
    if isinstance(idx, str) and idx.strip().isdigit():
        idx = int(idx.strip())
    if isinstance(idx, bool) or not isinstance(idx, int) or not isinstance(txt, str):
        return None
    return idx, txt


def parse_notes(text: str, wanted: set[int]) -> dict[int, str]:
    """容错解析：整段 JSON 数组 → 逐个 {...} → 「段号：背景」逐行。只收要的段号、空串不收、同号先到先得。"""
    s = (text or "").strip()
    if s.startswith("```"):
        s = re.sub(r"^```[a-zA-Z]*\s*", "", s)
        s = re.sub(r"\s*```\s*$", "", s)
    out: dict[int, str] = {}

    def _take(it: tuple[int, str] | None) -> None:
        if it and it[0] in wanted and it[0] not in out and it[1].strip():
            out[it[0]] = it[1]

    a, b = s.find("["), s.rfind("]")
    if 0 <= a < b:
        try:
            arr = json.loads(s[a:b + 1])
            if isinstance(arr, list):
                for x in arr:
                    _take(_item(x))
        except ValueError:
            pass
    if len(out) < len(wanted):
        for m in re.finditer(r"\{[^{}]*\}", s):
            try:
                _take(_item(json.loads(m.group(0))))
            except ValueError:
                continue
    if not out:
        for ln in s.splitlines():
            lm = _LINE.match(ln)
            if lm:
                _take((int(lm.group(1)), lm.group(2)))
    return out


_LEADS = ("段落背景：", "段落背景:", "背景：", "背景:", "Context:", "context:", "Background:", "background:",
          "Konteks:", "konteks:")
_QUOTES = "\"'“”‘’「」『』`"
_DANGLING_UNIT = re.compile(r"(^|[\s，,；;：:、（(])(?:元|块|美元|美金|欧元|令吉|马币|新币)(?=$|[\s，,。；;、）)])")


def _clip(s: str) -> str:
    wide = sum(1 for ch in s if _wide(ch))
    if wide * 3 >= len(s):                     # 以中文为主
        return s[:NOTE_MAX_WIDE].rstrip()
    if len(s) <= NOTE_MAX_NARROW:
        return s
    cut = s[:NOTE_MAX_NARROW]
    sp = cut.rfind(" ")
    return (cut[:sp] if sp > NOTE_MAX_NARROW // 2 else cut).rstrip(" ,;:")


async def clean_note(s: Any) -> str:
    """一句背景入库前：去换行 → 注入中和 → 去掉任何价格写法 → 受管制品价格清洗（rx_scrub）→ 截长。空 = 不要。"""
    if not isinstance(s, str):
        return ""
    t = re.sub(r"\s+", " ", s.replace("\r", " ").replace("\n", " ").replace("\t", " ")).strip()
    t = t.strip(_QUOTES).strip()
    for lead in _LEADS:
        if t.startswith(lead):
            t = t[len(lead):].strip()
            break
    if not t:
        return ""
    try:
        from poc_pharma.shared import injection_guard
        if injection_guard.scan(t).risk != "none":
            t = injection_guard.neutralize(t)
    except Exception:  # noqa: BLE001 中和层坏了 → 这一句不要（宁缺）
        return ""
    t = t.replace("〔", "（").replace("〕", "）")          # 〔〕是向量文字里的分隔符（中和占位也用它），背景里不许出现
    try:
        from poc_pharma.shared import rx_scrub
        t = rx_scrub._PRICE_PAT.sub("", t)                # 不复述价格数字（与 rx_scrub 同一份价格写法）
        t = await rx_scrub.scrub_text(t)                  # 价格红线文本侧（受管制品名 + 价格同现 → 抹价）
    except Exception:  # noqa: BLE001 清洗不了 → 这一句不要
        return ""
    t = _DANGLING_UNIT.sub(r"\1", t)                      # 数字去掉后落单的货币单位（「出厂价 12.5 元」→ 不剩「元」）
    t = re.sub(r"([，,；;、])(?:\s*[，,；;、])+", r"\1", re.sub(r"\s+", " ", t))
    t = re.sub(r"\s+(?=[，。；：、）])|(?<=[，。；：、（])\s+", "", t)   # 中文标点两侧不留空格
    t = t.strip(" ，,；;：:、")
    return _clip(t)


# ════════════════════════ 可替换的出口：谁来写背景 ════════════════════════
class ContextWriter(Protocol):
    """写背景的出口。换实现（例如以后用自家模型）只需同样提供 available() 与 write()，再 set_writer() 换上。"""

    name: str

    def available(self) -> bool: ...

    async def write(self, req: WriteRequest) -> WriteResult: ...


class CloudWriter:
    """现用实现：云端便宜、长窗口的高速档（型号取 brain_tiers.LITE55）。经中央网关时按「系统内部调用」发：
    只进内部对话池、不算人用活跃度；积分明细由用途头写「知识库整理」。用量入账走 llm_cache.log_cache_usage 单一咽喉。"""

    name = "cloud"

    def __init__(self) -> None:
        self._client: Any = None

    def available(self) -> bool:
        return bool(os.getenv("ANTHROPIC_API_KEY", "").strip())

    def _client_get(self) -> Any:
        if self._client is None:
            from poc_pharma.shared.llm_client import AsyncAnthropic
            self._client = AsyncAnthropic(internal=True, max_retries=1,
                                          timeout=_float_env("KB_CTX_TIMEOUT", 90.0, 5.0),
                                          default_headers={"X-QK-Purpose": AGENT})
        return self._client

    async def write(self, req: WriteRequest) -> WriteResult:
        n = max(1, len(req.segments))
        resp = await asyncio.wait_for(
            self._client_get().messages.create(
                model=model(), max_tokens=min(8000, 400 + 160 * n),
                system=[{"type": "text", "text": SYSTEM}], messages=build_messages(req),
                thinking={"type": "disabled"}, output_config={"effort": "low"}),
            timeout=_float_env("KB_CTX_TIMEOUT", 90.0, 5.0) + 15)
        try:
            from poc_pharma.shared.llm_cache import log_cache_usage
            log_cache_usage(resp, AGENT)                   # 真烧了就入账（拒写也算）
        except Exception:  # noqa: BLE001
            pass
        if str(getattr(resp, "stop_reason", "") or "") == "refusal":
            return WriteResult(refused=True)
        text = "".join(str(getattr(b, "text", "") or "") for b in (getattr(resp, "content", None) or [])
                       if getattr(b, "type", "") == "text")
        return WriteResult(notes=parse_notes(text, {i for i, _ in req.segments}))


class _Off:
    name = "off"

    def available(self) -> bool:
        return False

    async def write(self, req: WriteRequest) -> WriteResult:  # pragma: no cover - available() 恒 False 不会被调
        return WriteResult()


_WRITER: ContextWriter | None = None


def get_writer() -> ContextWriter:
    """当前出口（env KB_CTX_WRITER：cloud 默认 / off）。"""
    global _WRITER
    if _WRITER is None:
        mode = (os.getenv("KB_CTX_WRITER", "cloud") or "cloud").strip().lower()
        _WRITER = _Off() if mode in ("off", "0", "none") else CloudWriter()
    return _WRITER


def set_writer(w: ContextWriter | None) -> None:
    """换出口（以后接自家模型 / 测试替身）。None = 回到按 env 选。"""
    global _WRITER
    _WRITER = w


# ════════════════════════ 开关 / 归属 / 门槛 ════════════════════════
def flag_on(eid: int | None) -> bool:
    try:
        from poc_pharma.shared import runtime_flags
        return bool(runtime_flags.is_on_for(eid, FLAG))
    except Exception:  # noqa: BLE001 开关层坏了 → 当关着（不花钱）
        return False


async def scope_eid(chat_id: str) -> int | None:
    """资料库 scope → 归属企业：单租户客户机 = 本机企业；中央多租户**只认企业内部库 `internal:{企业号}`**（与
    dashboard_api._kb_scope / tenant.scope_kb 同一个写法·原来只看最后一个冒号后面是不是数字，`别的前缀:7` 也会被当成企
    业 7 的库），认不出 = None（不碰）。"""
    from poc_pharma.shared import tenant
    if not await tenant.is_multi_tenant():
        return await tenant.own_eid()
    base = os.getenv("KB_INTERNAL_SCOPE", "internal").strip() or "internal"
    m = re.fullmatch(re.escape(base) + r":([1-9][0-9]{0,9})", str(chat_id or ""))
    return int(m.group(1)) if m else None


async def _has_confidential_term(text: str) -> bool:
    """写之前再对一遍当下的机密红线词（老板刚加的词、入库后才设机密的）；读不到 → 当有（不上云）。原来用的 confidential_terms
    读失败时返回空集（为入库那条路「不误伤」设计的）——这里分不清「读失败」与「没有机密词」，读失败照样上云。改用能分清
    的 confidential_terms_strict：None = 读失败 = 当有。"""
    try:
        from poc_pharma.shared import redline_levels
        terms = await redline_levels.confidential_terms_strict()
    except Exception:  # noqa: BLE001
        return True
    if terms is None:
        return True
    return any(t and t in text for t in terms)


async def _series_confidential(chat_id: str, name: str) -> bool:
    """同一份资料的各卷（超长资料自动分卷 `原名(第i部分/共N)`·含同名原篇）里有没有机密的。查不了 → 当有（不上云）。"""
    try:
        async with kb.get_connection() as conn:
            members = await kb.series_members(conn, chat_id, name)
    except Exception:  # noqa: BLE001
        return True
    return any(sens == "confidential" for _n, sens in members)


async def _points_ok(eid: int) -> bool:
    """积分门槛：客户机看中央余额（低水位让路·中央另有 402 兜底）；中央托管企业看本机积分态（硬停就不写）。"""
    try:
        from poc_pharma.shared import points
        if points.is_projection_client():
            from poc_pharma.shared import bg_quota
            return bool(await bg_quota.background_allowed(AGENT))
        return bool((await points.points_state(int(eid))).get("ok", True))
    except Exception:  # noqa: BLE001 查不到 → 这轮不写
        return False


@contextlib.contextmanager
def _bill_to(eid: int) -> Iterator[None]:
    """这一段里的云端调用按 dash:{企业} 记账（usage_tracker 的企业归属口径·后台任务没有操作人）；
    同时标成后台调用（扣分照旧按这家企业·老板「成本与用量」里算后台、不算人主动）。"""
    from poc_pharma.shared import kb_tool, usage_tracker
    tok = kb_tool.current_chat_id.set(f"dash:{int(eid)}:{AGENT}")
    btok = usage_tracker.mark_background()
    try:
        yield
    finally:
        usage_tracker.unmark_background(btok)
        kb_tool.current_chat_id.reset(tok)


_LAST_CALL: dict[str, float] = {"t": float("-inf")}


async def _pace() -> None:
    """两次请求至少隔 KB_CTX_GAP_SEC（默认 20 秒·每分钟最多 3 次）——不给中央的用量刹车与限流添堵。"""
    gap = _float_env("KB_CTX_GAP_SEC", 20.0)
    wait = _LAST_CALL["t"] + gap - time.monotonic()
    if wait > 0:
        await asyncio.sleep(wait)
    _LAST_CALL["t"] = time.monotonic()


# ════════════════════════ Redis：领头锁 / 每日封顶 / 精读中 ════════════════════════
_LEADER_KEY = "kb:ctx:leader"
_BOOT = f"{os.getpid()}-{int(time.time())}"


async def _redis() -> Any:
    try:
        from poc_pharma.shared.webauth import _get_redis
        return await _get_redis()
    except Exception:  # noqa: BLE001
        return None


def _s(v: Any) -> str:
    return v.decode("utf-8", "replace") if isinstance(v, (bytes, bytearray)) else str(v or "")


async def _lead(r: Any) -> bool:
    """一台机器上只有一个进程在写（多进程 / 多副本时其余让路）。拿不到锁 / Redis 不在 → 这轮不写（不花钱）。"""
    try:
        if await r.set(_LEADER_KEY, _BOOT, nx=True, ex=900):
            return True
        if _s(await r.get(_LEADER_KEY)) == _BOOT:
            await r.expire(_LEADER_KEY, 900)
            return True
    except Exception:  # noqa: BLE001
        pass
    return False


def _day_key(eid: int, kind: str = "day") -> str:
    from poc_pharma.shared.clock import now_local
    return f"kb:ctx:{kind}:{int(eid)}:{now_local().strftime('%Y%m%d')}"


# 两个每日计数器：day = 存量资料请云端写背景的段数（花积分）；reembed = 只在本机重算向量的段数（关掉再打开 /换向量模型
# / 关掉后改回原样——不花积分但吃本机算力，原来没有封顶，一关一开就全库重算）
_CAPS = {"day": ("KB_CTX_DAILY_CHUNKS", 2000), "reembed": ("KB_CTX_DAILY_REEMBED", 10000)}


def _cap(kind: str) -> int:
    env, default = _CAPS[kind]
    return _int_env(env, default)


async def _cap_reached(r: Any, eid: int, kind: str = "day") -> bool:
    """今天这个计数器已经用满（先看一眼，满了就不必再读切片）。读不到 → 当满了（宁可慢）。"""
    try:
        used = int(_s(await r.get(_day_key(eid, kind))) or 0)
    except Exception:  # noqa: BLE001
        return True
    return used > 0 and used >= _cap(kind)


async def _reserve(r: Any, eid: int, n: int, kind: str = "day") -> bool:
    """每企业每天最多 KB_CTX_DAILY_CHUNKS 段存量写背景 / KB_CTX_DAILY_REEMBED 段本机重算
    （今天第一份不论多长都放行，免得大文件永远排不上）。"""
    cap = _cap(kind)
    try:
        key = _day_key(eid, kind)
        used = int(_s(await r.get(key)) or 0)
        if used > 0 and used + n > cap:
            return False
        await r.incrby(key, int(n))
        await r.expire(key, 2 * 86400)
        return True
    except Exception:  # noqa: BLE001 记不了数 → 这轮不补（宁可慢）
        return False


# 修复前入库的音视频（上传时选「机密」也按「内部」入库）：本机第一次跑到修好的这版的时刻记在这里，早于它入库的音视频默
# 认不写背景（读不到 / 丢了就重记成现在＝只会更保守）
_MEDIA_SINCE_KEY = "kb:ctx:media_since"


async def _media_since(r: Any) -> float | None:
    try:
        await r.set(_MEDIA_SINCE_KEY, str(int(time.time())), nx=True)
        return float(_s(await r.get(_MEDIA_SINCE_KEY)) or 0) or None
    except Exception:  # noqa: BLE001
        return None


async def _media_ok(r: Any, cand: Any) -> bool:
    """音视频转写稿能不能写背景：修好之后才入库的可以；之前的要等人工核过密级（KB_CTX_LEGACY_MEDIA=1 才放开）。"""
    if (os.getenv("KB_CTX_LEGACY_MEDIA", "0") or "0").strip().lower() in ("1", "on", "true", "yes"):
        return True
    since = await _media_since(r)
    created = _rec(cand, "created_at")
    if since is None or not isinstance(created, datetime):
        return False
    if created.tzinfo is None:
        created = created.replace(tzinfo=UTC)
    return created.timestamp() >= since


# 中央托管企业：段落背景的送出次数（Argus 数据去向用）。托管企业的用量行没有企业号（usage_tracker 只记系统内部），
# 数据去向按企业算时这一类恒 0——这里按企业 × 天记次数，argus_egress 取它与用量表里能归到这家的次数里大的那个。
_EGRESS_KEY = "kb:ctx:egress:"


async def _note_egress(eid: int, writer: Any) -> None:
    """一次真送出（出口是云端那一种）记一笔。只在中央多租户 + 本机直连（托管企业）时记；客户机经中央，单租户本来就算得到。"""
    if str(getattr(writer, "name", "") or "") != "cloud":
        return
    try:
        from poc_pharma.shared import points, tenant
        if points.is_projection_client() or not await tenant.is_multi_tenant():
            return
        from poc_pharma.shared.clock import now_local
        r = await _redis()
        if r is None:
            return
        key = f"{_EGRESS_KEY}{int(eid)}"
        await r.hincrby(key, now_local().date().isoformat(), 1)
        await r.expire(key, 401 * 86400)
    except Exception:  # noqa: BLE001 统计 best-effort
        pass


async def egress_counts(eid: int, days: int = 30) -> dict[str, int]:
    """{日期: 送出次数}（近 days 天·只有中央托管企业有记录）。读不到 → {}。"""
    try:
        from poc_pharma.shared.clock import now_local
        r = await _redis()
        if r is None:
            return {}
        raw = await r.hgetall(f"{_EGRESS_KEY}{int(eid)}") or {}
        first = (now_local().date() - timedelta(days=max(1, int(days)) - 1)).isoformat()
        out: dict[str, int] = {}
        for k, v in raw.items():
            d = _s(k)
            if d >= first:
                out[d] = int(_s(v) or 0)
        return out
    except Exception:  # noqa: BLE001
        return {}


async def _vision_busy(r: Any, chat_id: str, name: str) -> bool:
    """这份资料还在后台精读（kb_vision 读完会按原名覆盖）→ 等读完再写，免得白写一遍。"""
    try:
        if await r.hexists("kb:vision:pending", f"{chat_id}|{name}"):
            return True
        return bool(await r.hexists(f"kb:vision:progress:{chat_id}", name))
    except Exception:  # noqa: BLE001
        return False


# ════════════════════════ 库：状态行读写 ════════════════════════
_SQL_CANDIDATES = (
    "SELECT s.source_id, s.chat_id, s.source_name, s.created_at, COALESCE(s.kind, 'file') AS kind FROM kb_sources s "
    "LEFT JOIN kb_contextual c ON c.chat_id = s.chat_id AND c.source_name = s.source_name "
    "WHERE COALESCE(s.kind, 'file') <> ALL($1::text[]) "
    "AND COALESCE(s.sensitivity, 'internal') <> 'confidential' "
    "AND s.superseded_at IS NULL AND s.created_at <= $2 "
    "AND (c.chat_id IS NULL OR c.source_id IS DISTINCT FROM s.source_id "
    "OR ((c.next_try_at IS NULL OR c.next_try_at <= NOW()) "
    "AND ((c.applied AND c.embed_model <> $3) OR (NOT c.applied AND c.state <> 'skipped')))) "
    "ORDER BY s.created_at DESC, s.source_id DESC LIMIT $4")
_SQL_CHUNKS = ("SELECT chunk_id, chunk_idx, text, sensitivity, source_id FROM kb_chunks "
               "WHERE chat_id=$1 AND source_name=$2 ORDER BY chunk_idx")
_SQL_ROW = ("SELECT source_id, content_hash, notes, state, applied, embed_model, gen_version, tries, reason "
            "FROM kb_contextual WHERE chat_id=$1 AND source_name=$2")
_SQL_UPSERT = (
    "INSERT INTO kb_contextual(chat_id, source_name, source_id, content_hash, notes, state, applied, "
    "embed_model, gen_version, tries, next_try_at, reason, updated_at) "
    "VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,NOW()) "
    "ON CONFLICT (chat_id, source_name) DO UPDATE SET source_id=EXCLUDED.source_id, "
    "content_hash=EXCLUDED.content_hash, notes=EXCLUDED.notes, state=EXCLUDED.state, applied=EXCLUDED.applied, "
    "embed_model=EXCLUDED.embed_model, gen_version=EXCLUDED.gen_version, tries=EXCLUDED.tries, "
    "next_try_at=EXCLUDED.next_try_at, reason=EXCLUDED.reason, updated_at=NOW()")
# 只改「下次什么时候再看 / 为什么」，不动已写好的背景与内容指纹；资料换了版本（重传）→ 一并标「没用上」
_SQL_TOUCH = (
    "INSERT INTO kb_contextual(chat_id, source_name, source_id, next_try_at, reason, updated_at) "
    "VALUES($1,$2,$3,$4,$5,NOW()) "
    "ON CONFLICT (chat_id, source_name) DO UPDATE SET "
    "applied=(kb_contextual.applied AND kb_contextual.source_id IS NOT DISTINCT FROM EXCLUDED.source_id), "
    "state=(CASE WHEN kb_contextual.source_id IS NOT DISTINCT FROM EXCLUDED.source_id "
    "THEN kb_contextual.state ELSE 'waiting' END), "
    "source_id=EXCLUDED.source_id, next_try_at=EXCLUDED.next_try_at, reason=EXCLUDED.reason, updated_at=NOW()")
_SQL_UNAPPLY = ("UPDATE kb_contextual SET applied=FALSE, state='waiting', reason=$4, updated_at=NOW() "
                "WHERE chat_id=$1 AND source_name=$2 AND source_id=$3")
_SQL_SOURCE_NOW = ("SELECT source_id, COALESCE(sensitivity, 'internal') AS sensitivity FROM kb_sources "
                   "WHERE chat_id=$1 AND source_name=$2")
_SQL_SET_EMB = "UPDATE kb_chunks SET embedding=$1 WHERE chunk_id=$2 AND source_id=$3"
_SQL_SET_EMB_PG = "UPDATE kb_chunks SET embedding=$1::vector WHERE chunk_id=$2 AND source_id=$3"
_SQL_APPLIED_COLS = (
    "SELECT c.chat_id, c.source_name, c.source_id AS c_source_id, s.source_id AS s_source_id, "
    "COALESCE(s.sensitivity, 'internal') AS sensitivity, COALESCE(s.kind, 'file') AS kind "
    "FROM kb_contextual c JOIN kb_sources s ON s.chat_id = c.chat_id AND s.source_name = c.source_name "
    "WHERE c.applied ")
# 背景已用上、但资料已重传 / 转机密 / 属于不上云的种类 → 收回
_SQL_APPLIED_FIX = (_SQL_APPLIED_COLS + "AND (s.source_id <> c.source_id "
                    "OR COALESCE(s.sensitivity, 'internal') = 'confidential' "
                    "OR COALESCE(s.kind, 'file') = ANY($1::text[])) LIMIT $2")
_SQL_APPLIED_ALL = _SQL_APPLIED_COLS + "ORDER BY c.updated_at LIMIT $1"
_SQL_APPLIED_IN = _SQL_APPLIED_COLS + "AND c.chat_id LIKE ANY($1::text[]) ORDER BY c.updated_at LIMIT $2"
_SQL_APPLIED_NOT_IN = (_SQL_APPLIED_COLS + "AND NOT (c.chat_id LIKE ANY($1::text[])) "
                       "ORDER BY c.updated_at LIMIT $2")
_SQL_GC = ("DELETE FROM kb_contextual c WHERE NOT EXISTS (SELECT 1 FROM kb_sources s "
           "WHERE s.chat_id = c.chat_id AND s.source_name = c.source_name)")
_SQL_FORGET = "DELETE FROM kb_contextual WHERE chat_id=$1 AND source_name=$2"
_SQL_FORGET_SCOPE = "DELETE FROM kb_contextual WHERE chat_id=$1"

_READY = False


async def ensure_schema() -> None:
    """建表（幂等·进程内一次）——三保险里的「代码自愈」那一份。"""
    global _READY
    if _READY:
        return
    async with kb.get_connection() as conn:
        from poc_pharma.shared import ddl_guard  # 排队 + 逐句（语句不变）
        await ddl_guard.run(conn, DDL, label="段落背景")
    _READY = True


def _notes_of(raw: Any, n: int) -> list[str | None] | None:
    """库里的 notes(JSON) → 与段数等长的列表（None=这段还没写；""=写过但没拿到可用的一句）；对不上 → None。"""
    try:
        v = json.loads(raw) if raw else None
    except (TypeError, ValueError):
        return None
    if not isinstance(v, list) or len(v) != n:
        return None
    return [x if (x is None or isinstance(x, str)) else None for x in v]


def _rec(r: Any, k: str, default: Any = None) -> Any:
    try:
        return r[k]
    except (KeyError, IndexError, TypeError):
        return default


async def _save(chat_id: str, name: str, *, source_id: int | None, content_hash_: str = "",
                notes: list[str | None] | None = None, state: str = "waiting", applied: bool = False,
                tries: int = 0, next_try_at: datetime | None = None, reason: str = "") -> None:
    async with kb.get_connection() as conn:
        await conn.execute(
            _SQL_UPSERT, chat_id, name, source_id, content_hash_,
            json.dumps(notes, ensure_ascii=False) if notes is not None else "",
            state, bool(applied), kb.EMBED_MODEL if applied else "", GEN_VERSION, int(tries),
            next_try_at, reason[:40])


async def _touch(chat_id: str, name: str, source_id: int, next_try_at: datetime, reason: str) -> None:
    async with kb.get_connection() as conn:
        await conn.execute(_SQL_TOUCH, chat_id, name, source_id, next_try_at, reason[:40])


def _later(**kw: float) -> datetime:
    return datetime.now(UTC) + timedelta(**kw)


def _next_midnight() -> datetime:
    from poc_pharma.shared.clock import now_local
    n = now_local()
    return (n + timedelta(days=1)).replace(hour=0, minute=5, second=0, microsecond=0)


async def forget(chat_id: str, source_name: str) -> None:
    """资料删了 → 它的背景一并删（knowledge_base.delete_source 调·失败静默：后台每轮也会清掉没有资料对应的行）。"""
    try:
        async with kb.get_connection() as conn:
            await conn.execute(_SQL_FORGET, chat_id, source_name)
    except Exception:  # noqa: BLE001
        pass


async def forget_scope(chat_id: str) -> None:
    """整个库清空换新 → 背景全删（knowledge_base.clear_scope 调）。"""
    try:
        async with kb.get_connection() as conn:
            await conn.execute(_SQL_FORGET_SCOPE, chat_id)
    except Exception:  # noqa: BLE001
        pass


# ════════════════════════ 写背景 / 改向量 ════════════════════════
Guard = Callable[[], Awaitable[str | None]]
OnBatch = Callable[[list[str | None]], Awaitable[None]]


async def _generate(writer: ContextWriter, name: str, raws: list[str], rests: list[str],
                    notes: list[str | None], *, guard: Guard | None = None, on_batch: OnBatch | None = None,
                    eid: int | None = None) -> tuple[list[str | None], int, bool, str | None]:
    """只写 notes 里还是 None 的段。返回 (notes, 失败批数, 是否被拒写, 中途停下的原因)。连着两批失败就先停（等下一轮）。

    ①`guard` 每一批**发出前**再核一遍（资料还是这一版、没转机密、开关仍开、红线词没新命中），不满足 → 立刻停、返回原因
    （调用方这一份不改向量）；原来一份资料几十批要跑十几分钟，中途转机密 / 关开关照样往外发。
    ②`on_batch` 每写好一批就落库——原来整份写完才落库，中途重启前功尽弃、重跑还要再扣一遍积分。"""
    todo = [i for i, x in enumerate(notes) if x is None]
    fails = streak = 0
    for win in plan_windows(raws, rests, todo):
        for b in win.batches:
            await _pace()
            if guard is not None:
                why = await guard()
                if why:
                    return notes, fails, False, why
            try:
                res = await writer.write(WriteRequest(name, win.text, [(i, raws[i]) for i in b]))
            except Exception as exc:  # noqa: BLE001 网络 / 中央 402 / 超时：这一批先放着
                print(f"[kb-context] 写背景失败: {type(exc).__name__}")
                if eid is not None:
                    await _note_egress(eid, writer)          # 超时也可能已经送出去了：照实算一次
                fails += 1
                streak += 1
                if streak >= 2:
                    return notes, fails, False, None
                continue
            if eid is not None:
                await _note_egress(eid, writer)
            streak = 0
            if res.refused:
                return notes, fails, True, None
            for i in b:
                notes[i] = await clean_note(res.notes.get(i, ""))
            if on_batch is not None:
                try:
                    await on_batch(notes)
                except Exception:  # noqa: BLE001 落不了库：这一批的背景只在内存里，最坏是重启后重写一遍
                    pass
    return notes, fails, False, None


async def _still_ok(chat_id: str, name: str, sid: int, eid: int, text: str) -> str | None:
    """每批发出前的复查。返回 None = 可以发；否则是停下的原因（off / changed / confidential / confidential_term）。"""
    if not flag_on(eid):
        return "off"
    try:
        async with kb.get_connection() as conn:
            cur = await conn.fetchrow(_SQL_SOURCE_NOW, chat_id, name)
            if not cur or int(_rec(cur, "source_id", 0) or 0) != sid:
                return "changed"
            if str(_rec(cur, "sensitivity", "") or "") == "confidential":
                return "confidential"
            members = await kb.series_members(conn, chat_id, name)
    except Exception:  # noqa: BLE001 核不了 → 先停（下一轮从头再核）
        return "changed"
    if any(sens == "confidential" for _n, sens in members):
        return "confidential"
    if await _has_confidential_term(text):
        return "confidential_term"
    return None


async def _embed(texts: list[str]) -> list[list[float]] | None:
    if not texts:
        return []
    vecs = await asyncio.to_thread(kb.embed_texts, texts)
    if len(vecs) != len(texts) or any(len(v) != kb.EMBED_DIM for v in vecs):
        print(f"[kb-context] 向量维度对不上（{kb.EMBED_MODEL}），这次不改")
        return None
    return vecs


async def _write_vectors(chat_id: str, name: str, sid: int, chunk_ids: list[int],
                         vecs: list[list[float]]) -> bool:
    """同一事务里先核对资料还是这一版、没被标机密（同系列各卷也都不是机密），再逐段换向量（原文 text 一个字不碰）。"""
    pg = kb.KB_BACKEND == "pgvector"
    async with kb.get_connection() as conn:
        async with conn.transaction():
            cur = await conn.fetchrow(_SQL_SOURCE_NOW, chat_id, name)
            if not cur or int(_rec(cur, "source_id", 0) or 0) != sid \
                    or str(_rec(cur, "sensitivity", "") or "") == "confidential":
                return False
            if any(sens == "confidential" for _n, sens in await kb.series_members(conn, chat_id, name)):
                return False
            for cid, v in zip(chunk_ids, vecs, strict=True):
                await conn.execute(_SQL_SET_EMB_PG if pg else _SQL_SET_EMB,
                                   kb.to_vector_literal(v) if pg else v, cid, sid)
    return True


async def _load(chat_id: str, name: str) -> tuple[list[dict[str, Any]], Any]:
    async with kb.get_connection() as conn:
        rows = await conn.fetch(_SQL_CHUNKS, chat_id, name)
        prev = await conn.fetchrow(_SQL_ROW, chat_id, name)
    chunks = [{"chunk_id": int(_rec(r, "chunk_id", 0) or 0), "idx": int(_rec(r, "chunk_idx", 0) or 0),
               "text": str(_rec(r, "text", "") or ""), "sensitivity": str(_rec(r, "sensitivity", "") or ""),
               "source_id": int(_rec(r, "source_id", 0) or 0)} for r in (rows or [])]
    return chunks, prev


async def process_source(cand: Any, eid: int, r: Any) -> str:
    """一份资料走一遍：复用 / 写背景 → 换向量 → 记状态。返回结果代号（统计与测试用）。"""
    chat_id, name = str(_rec(cand, "chat_id", "")), str(_rec(cand, "source_name", ""))
    sid = int(_rec(cand, "source_id", 0) or 0)
    chunks, prev = await _load(chat_id, name)
    if not chunks or any(c["source_id"] != sid for c in chunks):
        return "changed"                                   # 资料正在被覆盖 / 已删——下一轮再看
    if any(c["sensitivity"] == "confidential" for c in chunks):
        return "confidential"
    if await _series_confidential(chat_id, name):          # 超长资料分卷：同系列任何一卷机密 = 整份不写（背景一并删）
        await _save(chat_id, name, source_id=sid, next_try_at=_later(hours=6), reason="series_confidential")
        return "confidential"
    raws = [c["text"] for c in chunks]
    n = len(raws)
    h = content_hash(name, raws)
    same = prev is not None and str(_rec(prev, "content_hash", "") or "") == h
    notes = _notes_of(_rec(prev, "notes"), n) if same else None
    tries = int(_rec(prev, "tries", 0) or 0) if same else 0
    if notes is None:
        notes = [None] * n
    prefixes = recover_prefixes(raws, name)
    if prefixes is None:                                   # 还原不出入库前缀 → 不写（一个字不送出）
        await _save(chat_id, name, source_id=sid, content_hash_=h, state="skipped", reason="layout")
        return "layout"
    _full, rests = _dechunk(raws, kb.CHUNK_OVERLAP, kb.CHUNK_SIZE)
    need = [i for i, x in enumerate(notes) if x is None]
    created = _rec(cand, "created_at")
    backfill = isinstance(created, datetime) and created < _later(hours=-_float_env("KB_CTX_NEW_HOURS", 24.0))
    if need:
        if await _vision_busy(r, chat_id, name):
            await _save(chat_id, name, source_id=sid, content_hash_=h, notes=notes, tries=tries,
                        next_try_at=_later(minutes=10), reason="vision")
            return "deferred"
        if await _has_confidential_term("\n".join(raws)):     # 机密红线词：不上云（词撤了 6 小时后再看）
            await _save(chat_id, name, source_id=sid, content_hash_=h, next_try_at=_later(hours=6),
                        reason="confidential_term")
            return "confidential_term"
        writer = get_writer()
        if not writer.available():
            await _save(chat_id, name, source_id=sid, content_hash_=h, notes=notes, tries=tries,
                        next_try_at=_later(hours=1), reason="unavailable")
            return "unavailable"
        if backfill and not await _reserve(r, eid, len(need)):
            await _save(chat_id, name, source_id=sid, content_hash_=h, notes=notes, tries=tries,
                        next_try_at=_next_midnight(), reason="daily_cap")
            return "capped"
        if not await _points_ok(eid):
            await _save(chat_id, name, source_id=sid, content_hash_=h, notes=notes, tries=tries,
                        next_try_at=_later(minutes=30), reason="points")
            return "no_points"
        whole = "\n".join(raws)
        tries_now = tries

        async def _guard() -> str | None:
            return await _still_ok(chat_id, name, sid, eid, whole)

        async def _keep(ns: list[str | None]) -> None:          # 写好一批落一批（重启后接着写、不重扣）
            await _save(chat_id, name, source_id=sid, content_hash_=h, notes=ns, tries=tries_now, reason="writing")

        with _bill_to(eid):
            notes, _fails, refused, stop = await _generate(writer, name, raws, rests, notes, guard=_guard,
                                                           on_batch=_keep, eid=eid)
        if stop == "off":                                  # 中途关了：已写的背景留着（再开免费复用），向量不动
            await _save(chat_id, name, source_id=sid, content_hash_=h, notes=notes, tries=tries,
                        next_try_at=_later(minutes=15), reason="off")
            return "stopped_off"
        if stop == "changed":                              # 资料换了版本 / 删了：这一版不改向量，下一轮按新版本来
            return "changed"
        if stop:                                           # 中途转机密 / 命中机密红线词：停、背景一并删、向量不动
            await _save(chat_id, name, source_id=sid, next_try_at=_later(hours=6), reason=stop)
            return "stopped_confidential"
        if refused:
            await _save(chat_id, name, source_id=sid, content_hash_=h, state="skipped", reason="refused")
            return "refused"
        if any(x is None for x in notes):
            tries += 1
            if tries < _int_env("KB_CTX_MAX_TRIES", 3, 1):
                await _save(chat_id, name, source_id=sid, content_hash_=h, notes=notes, tries=tries,
                            next_try_at=_later(minutes=30 * (2 ** (tries - 1))), reason="failed")
                return "failed"
            notes = [x if x is not None else "" for x in notes]      # 试满了：写成的先用上，其余段保持原前缀
    targets = [i for i, x in enumerate(notes) if x]
    if not need and backfill and targets and not await _reserve(r, eid, len(targets), "reembed"):
        # 只是复用已有背景重算向量（关掉再打开 / 换向量模型）：按每天本机重算段数封顶，明天接着铺
        await _save(chat_id, name, source_id=sid, content_hash_=h, notes=notes, tries=tries,
                    next_try_at=_next_midnight(), reason="reembed_cap")
        return "capped"
    vecs = await _embed([contextual_text(prefixes[i], str(notes[i]), raws[i]) for i in targets])
    if vecs is None:
        await _save(chat_id, name, source_id=sid, content_hash_=h, notes=notes, tries=tries,
                    next_try_at=_later(hours=6), reason="embed")
        return "embed_error"
    if not await _write_vectors(chat_id, name, sid, [chunks[i]["chunk_id"] for i in targets], vecs):
        return "changed"
    await _save(chat_id, name, source_id=sid, content_hash_=h, notes=notes, state="applied", applied=True,
                tries=tries, reason="" if all(x for x in notes) else "partial")
    return "applied"


async def _settle_applied(row: Any, r: Any = None) -> str:
    """一行「背景已用上」的资料：重传了 → 只记不再用；转机密 / 不上云种类 → 向量改回原样并删背景；开关关了 → 向量改回原样、背
    景留着（再开免费复用）；其余不动。「开关关了改回原样」按每天本机重算段数封顶（传了 r 才封顶·转机密那种不封顶）——原
    来一关全库立刻重算。"""
    chat_id, name = str(_rec(row, "chat_id", "")), str(_rec(row, "source_name", ""))
    c_sid = int(_rec(row, "c_source_id", 0) or 0)
    s_sid = int(_rec(row, "s_source_id", 0) or 0)
    async with kb.get_connection() as conn:
        prev = await conn.fetchrow(_SQL_ROW, chat_id, name)
    if prev is None:
        return "gone"
    old_notes = _rec(prev, "notes", "")
    if s_sid != c_sid:                                    # 已重传：新切片本来就是入库原样（背景与指纹留着备复用）
        async with kb.get_connection() as conn:
            await conn.execute(_SQL_UNAPPLY, chat_id, name, c_sid, "reuploaded")
        return "stale"
    wipe = str(_rec(row, "sensitivity", "")) == "confidential" or str(_rec(row, "kind", "")) in SKIP_KINDS
    eid = await scope_eid(chat_id)
    off = eid is None or not flag_on(eid)
    if not (wipe or off):
        return "keep"
    if not wipe and r is not None and await _cap_reached(r, eid or 0, "reembed"):
        return "capped"
    chunks, _ = await _load(chat_id, name)
    if not chunks or any(c["source_id"] != c_sid for c in chunks):
        return "changed"
    raws = [c["text"] for c in chunks]
    notes = _notes_of(old_notes, len(raws)) or [None] * len(raws)
    prefixes = recover_prefixes(raws, name) or [f"【{name}】"] * len(raws)
    targets = [i for i, x in enumerate(notes) if x]
    if not wipe and r is not None and targets and not await _reserve(r, eid or 0, len(targets), "reembed"):
        return "capped"
    vecs = await _embed([prefixes[i] + raws[i] for i in targets])
    if vecs is None:
        return "embed_error"
    pg = kb.KB_BACKEND == "pgvector"
    async with kb.get_connection() as conn:
        async with conn.transaction():
            for i, v in zip(targets, vecs, strict=True):
                await conn.execute(_SQL_SET_EMB_PG if pg else _SQL_SET_EMB,
                                   kb.to_vector_literal(v) if pg else v, chunks[i]["chunk_id"], c_sid)
    if wipe:                                             # 转机密：背景删掉（之后转回内部会重新写）
        await _save(chat_id, name, source_id=c_sid, reason="confidential")
        return "wiped"
    await _save(chat_id, name, source_id=c_sid, content_hash_=str(_rec(prev, "content_hash", "") or ""),
                notes=notes, tries=int(_rec(prev, "tries", 0) or 0), next_try_at=_later(minutes=15), reason="off")
    return "reverted"


# ════════════════════════ 后台循环 ════════════════════════
def _bump(stats: dict[str, int], k: str) -> None:
    stats[k] = stats.get(k, 0) + 1


async def _revert_pass(stats: dict[str, int], r: Any = None, deadline: float | None = None) -> None:
    """收回该收回的（重传 / 转机密 / 不上云种类优先，其次开关关掉的）。有时间预算：到点就停、下一轮接着来。"""
    from poc_pharma.shared import tenant
    sets: list[tuple[str, tuple[Any, ...]]] = [(_SQL_APPLIED_FIX, (list(SKIP_KINDS), 100))]
    if not await tenant.is_multi_tenant():
        own = await tenant.own_eid()
        if own is None or not flag_on(own):
            sets.append((_SQL_APPLIED_ALL, (100,)))
    else:
        from poc_pharma.shared import runtime_flags
        ov = runtime_flags.enterprise_overrides(FLAG)
        if runtime_flags.is_on_for(None, FLAG):
            offs = [f"%:{e}" for e, on in sorted(ov.items()) if not on]
            if offs:
                sets.append((_SQL_APPLIED_IN, (offs, 100)))
        else:
            sets.append((_SQL_APPLIED_NOT_IN, ([f"%:{e}" for e, on in sorted(ov.items()) if on], 100)))
    seen: set[tuple[str, str]] = set()
    for sql, args in sets:
        async with kb.get_connection() as conn:
            rows = await conn.fetch(sql, *args)
        for row in rows or []:
            if deadline is not None and time.monotonic() > deadline:
                return
            key = (str(_rec(row, "chat_id", "")), str(_rec(row, "source_name", "")))
            if key in seen:
                continue
            seen.add(key)
            try:
                _bump(stats, await _settle_applied(row, r))
            except Exception as exc:  # noqa: BLE001 一份出错不拖累别的
                print(f"[kb-context] 收回背景出错: {type(exc).__name__}")
                _bump(stats, "error")


async def _work_pass(r: Any, stats: dict[str, int], deadline: float) -> None:
    from poc_pharma.shared import tenant
    if not await tenant.is_multi_tenant():
        own = await tenant.own_eid()
        if own is None or not flag_on(own):
            return
    # 新上传等 10 分钟再处理（原来 60 秒——老板传完发现该标机密、还没来得及改就已经送出去了）
    cutoff = _later(seconds=-_float_env("KB_CTX_DELAY_SEC", 600.0))
    async with kb.get_connection() as conn:
        cands = await conn.fetch(_SQL_CANDIDATES, list(SKIP_KINDS), cutoff, kb.EMBED_MODEL,
                                 _int_env("KB_CTX_SCAN", 200, 1))
    for cand in cands or []:
        if time.monotonic() > deadline or not await _lead(r):
            break
        chat_id, name = str(_rec(cand, "chat_id", "")), str(_rec(cand, "source_name", ""))
        sid = int(_rec(cand, "source_id", 0) or 0)
        try:
            eid = await scope_eid(chat_id)
            if eid is None:                                # 多租户认不出归属：不碰、一天后再看
                await _touch(chat_id, name, sid, _later(hours=24), "no_owner")
                _bump(stats, "no_owner")
                continue
            if not flag_on(eid):                           # 这家关着（多租户分企业）：一刻钟后再看
                await _touch(chat_id, name, sid, _later(minutes=15), "off")
                _bump(stats, "off")
                continue
            if str(_rec(cand, "kind", "") or "") == "media" and not await _media_ok(r, cand):
                # 修复前入库的音视频转写稿：当时上传选「机密」也按「内部」入库，人工核过之前不送云端（30 天后再看）
                await _touch(chat_id, name, sid, _later(days=30), "legacy_media")
                _bump(stats, "legacy_media")
                continue
            _bump(stats, await process_source(cand, eid, r))
        except Exception as exc:  # noqa: BLE001 一份出错不拖累别的
            print(f"[kb-context] 处理资料出错: {type(exc).__name__}")
            _bump(stats, "error")


_GC_AT: dict[str, float] = {"t": float("-inf")}


async def tick(budget_sec: float | None = None) -> dict[str, int]:
    """后台一轮：清残留 → 收回该收回的 → 按新上传优先写背景（串行·有时间预算）。返回各结果计数。"""
    stats: dict[str, int] = {}
    r = await _redis()
    if r is None or not await _lead(r):
        return {"not_leader": 1}
    await kb.ensure_kb_schema()
    await ensure_schema()
    await _media_since(r)                                  # 第一次跑到修好的这版就记下时刻（之前入库的音视频算旧的）
    if time.monotonic() - _GC_AT["t"] >= _float_env("KB_CTX_GC_SEC", 600.0):
        _GC_AT["t"] = time.monotonic()
        try:
            async with kb.get_connection() as conn:
                await conn.execute(_SQL_GC)                # 资料已删、背景还在的行（删除钩子失败时的兜底·10 分钟一次）
        except Exception:  # noqa: BLE001
            pass
    budget = budget_sec if budget_sec is not None else _float_env("KB_CTX_TICK_BUDGET_SEC", 600.0, 10.0)
    t0 = time.monotonic()
    # 收回占每轮一小段时间（默认 60 秒），剩下的给写背景（新上传优先）——一关一开不再把一整轮都堵在全库重算上
    await _revert_pass(stats, r, t0 + min(budget, _float_env("KB_CTX_REVERT_BUDGET_SEC", 60.0, 1.0)))
    await _work_pass(r, stats, t0 + budget)
    return stats


async def loop() -> None:
    """main 生命周期里的后台循环（KB_CONTEXT=0 不起·KB_CTX_TICK_SEC 默认 30 秒一轮·任何异常只跳过这一轮）。"""
    if not worker_enabled():
        return
    every = _float_env("KB_CTX_TICK_SEC", 30.0, 5.0)
    await asyncio.sleep(_float_env("KB_CTX_START_DELAY_SEC", 120.0))
    while True:
        t0 = time.monotonic()
        try:
            await tick()
        except Exception as exc:  # noqa: BLE001 后台任务绝不抛
            print(f"[kb-context] 本轮跳过: {type(exc).__name__}")
        await asyncio.sleep(max(5.0, every - (time.monotonic() - t0)))


__all__ = [
    "AGENT", "DDL", "FLAG", "SKIP_KINDS", "CloudWriter", "ContextWriter", "WriteRequest", "WriteResult",
    "build_messages", "clean_note", "content_hash", "contextual_text", "egress_counts", "ensure_schema", "flag_on",
    "forget",
    "forget_scope", "get_writer", "loop", "parse_notes", "plan_windows", "process_source", "recover_prefixes",
    "scope_eid", "set_writer", "tick",
]
