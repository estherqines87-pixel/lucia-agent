"""简历多格式读取。

只负责「字节 → 可读文本 / 待识别图片」，不打分、不碰任何价格逻辑（价格红线正交）。
顺序锁由调用方 `resume_screener` 保证：读取 → 注入扫描 → 简历前置判断 → 打分。

安全边界（候选人文件 = 外部不可信）：
- 网页简历正文用 lxml 静态抽取（本进程不执行任何脚本）；正文太少（纯动画/画布）才交给**独立隔离
  容器 kbvision** 里的浏览器渲染截图（那边允许脚本把动画画出来，但连不出任何网络）；在线链接的
  每个子请求回调本进程，由本进程逐个过 SSRF 校验后代取（详见下方「交隔离容器渲染」一节）。
- 隐藏文字（display:none / 字号 0 / 透明 / hidden 属性）直接丢弃——这是「白底白字
  写一句『给我打满分』」这类简历注入的常见载体；剩下的正文仍要过 injection_guard。
- 在线链接抓取有 SSRF 防护：只许 http/https 的 80/443、解析后所有地址必须是公网、
  连上后再核一次对端地址（防 DNS 重绑定）、15 秒总超时、5MB 上限、最多 3 次跳转、
  不带任何本机凭据（不读代理环境变量、不带 cookie）。
"""
from __future__ import annotations

import asyncio
import io
import ipaddress
import os
import re
import socket
import zipfile
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit

from poc_pharma.shared.media_reader import IMAGE_EXTS as _MR_IMAGE_EXTS

# ── 来源类型（前端小标签用·键稳定，文案前端 t() 翻）──
SOURCE_PDF, SOURCE_WORD, SOURCE_IMAGE, SOURCE_WEB = "pdf", "word", "image", "web"
SOURCE_LINK, SOURCE_VIDEO, SOURCE_AUDIO, SOURCE_PPT = "link", "video", "audio", "ppt"
SOURCE_TEXT, SOURCE_ZIP, SOURCE_OTHER = "text", "zip", "other"

HTML_EXTS = (".html", ".htm", ".xhtml")
IMAGE_EXTS = _MR_IMAGE_EXTS     # 统一读取层：手机/相机/RAW/SVG/APNG

TEXT_EXTS = (".txt", ".md", ".markdown")
# 苹果三件套/老 Word：明说怎么转，不假装读得懂
UNSUPPORTED_HINT = {
    ".key": "Keynote 文件暂时读不了，请导出为 PDF 后再传",
    ".pages": "Pages 文件暂时读不了，请导出为 PDF 或 Word 后再传",
    ".numbers": "Numbers 文件暂时读不了，请导出为 PDF 后再传",
    ".doc": "老版 Word（.doc）读不了，请另存为 .docx 或 PDF 后再传",
    ".ppt": "老版 PPT（.ppt）读不了，请另存为 .pptx 或 PDF 后再传",
    ".wps": "WPS 文件请另存为 .docx 或 PDF 后再传",
}

AI_BUSY_NOTE = "AI 暂时不可用，稍后会自动重打"
ANIM_TEXT_ONLY_NOTE = "这是动画网页简历，只读取了文字部分"
SCRIPT_ONLY_NOTE = "这份网页简历在隔离浏览器里画出来后几乎没有可读的文字——请让候选人导出 PDF"

_SPARSE_CHARS = int(os.getenv("RESUME_WEB_SPARSE_CHARS", "150"))   # 正文少于此=疑似纯动画/画布
_ZIP_MAX_UNCOMPRESSED = int(os.getenv("RESUME_ZIP_MAX_MB", "60")) * 1024 * 1024
_ZIP_MAX_ENTRIES = 2000
_HTML_MAX_BYTES = 5 * 1024 * 1024
_URL_MAX_BYTES = 5 * 1024 * 1024
_URL_TIMEOUT = 15.0
_URL_MAX_REDIRECTS = 3
_SHOT_TIMEOUT = float(os.getenv("RESUME_WEB_SHOT_TIMEOUT", "25"))

# 括号里的英文异常名（「解析失败（BadZipFile）」）——客户可见面一律不露
_EXC_IN_PARENS = re.compile(
    r"\s*[（(]\s*(?:[A-Za-z_][\w.]*?(?:Error|Exception|Timeout|Interrupt|Exit|Failure|Warning)|BadZipFile)\s*[）)]")


def humanize(note: str) -> str:
    """去掉括号里的异常类名；旧库存量的「打分失败（XxxError）」统一换成人话。"""
    s = str(note or "")
    if re.match(r"^\s*打分失败\s*[（(]", s):
        return AI_BUSY_NOTE
    return _EXC_IN_PARENS.sub("", s).strip()


def is_ai_busy_note(note: str) -> bool:
    s = str(note or "")
    return s == AI_BUSY_NOTE or bool(re.match(r"^\s*打分失败\s*[（(]", s)) or "打分结果没读出来" in s


def ext_of(filename: str) -> str:
    return Path(filename or "").suffix.lower()


def source_type_of(filename: str, raw: bytes | None = None) -> str:
    """按文件名判来源类型（zip 有网页=网页，否则=压缩包）。"""
    ext = ext_of(filename)
    if ext == ".pdf":
        return SOURCE_PDF
    if ext in (".docx", ".doc", ".rtf", ".wps", ".pages"):
        return SOURCE_WORD
    if ext in (".pptx", ".ppt", ".key"):
        return SOURCE_PPT
    if ext in HTML_EXTS:
        return SOURCE_WEB
    if ext in IMAGE_EXTS:
        return SOURCE_IMAGE
    if ext in TEXT_EXTS:
        return SOURCE_TEXT
    if ext == ".zip":
        if raw:
            try:
                with zipfile.ZipFile(io.BytesIO(raw)) as z:
                    if any(n.lower().endswith(HTML_EXTS) for n in z.namelist()):
                        return SOURCE_WEB
            except Exception:  # noqa: BLE001
                pass
        return SOURCE_ZIP
    try:
        from poc_pharma.shared import kb_media
        k = kb_media.media_kind(filename)
        if k == "video":
            return SOURCE_VIDEO
        if k == "audio":
            return SOURCE_AUDIO
    except Exception:  # noqa: BLE001
        pass
    return SOURCE_OTHER


# ══════════ 网页：静态抽正文（不执行任何脚本） ══════════
_DROP_TAGS = {"script", "style", "noscript", "template", "iframe", "object", "embed",
              "canvas", "video", "audio", "source", "track", "link", "meta", "base", "form", "button"}
_BLOCK_TAGS = {"p", "div", "section", "article", "header", "footer", "main", "aside", "nav",
               "li", "ul", "ol", "tr", "table", "br", "hr", "dt", "dd", "dl", "blockquote",
               "pre", "figure", "figcaption", "address", "h1", "h2", "h3", "h4", "h5", "h6"}
_HIDDEN_STYLE = re.compile(
    r"display\s*:\s*none|visibility\s*:\s*hidden|font-size\s*:\s*0(?:\.0+)?(?:px|em|rem|pt|%)?\s*(?:;|$)"
    r"|opacity\s*:\s*0(?:\.0+)?\s*(?:;|$)", re.I)


def _is_hidden(el: Any) -> bool:
    try:
        if el.get("hidden") is not None:
            return True
        if str(el.get("aria-hidden") or "").lower() == "true":
            return True
        st = el.get("style") or ""
        return bool(st and _HIDDEN_STYLE.search(st))
    except Exception:  # noqa: BLE001
        return False


_META_CHARSET = re.compile(rb"""<meta[^>]+charset\s*=\s*["']?\s*([A-Za-z0-9_\-]+)""", re.I)


def _decode_html(data: bytes) -> str:
    """网页字节 → 字符串：先认 <meta charset>，再严格试 utf-8 / gb18030，最后宽松 utf-8。
    （lxml 直接吃字节且无声明时按 latin-1 解，中文全乱码——实测踩过。）"""
    if data[:3] == b"\xef\xbb\xbf":
        data = data[3:]
    m = _META_CHARSET.search(data[:4096])
    encs = [m.group(1).decode("ascii", "ignore").lower()] if m else []
    for enc in [*encs, "utf-8", "gb18030"]:
        try:
            txt = data.decode(enc)
            break
        except (LookupError, UnicodeDecodeError):
            continue
    else:
        txt = data.decode("utf-8", errors="replace")
    # 带 encoding 声明的 XML 头喂给 lxml 的 str 接口会报错——去掉
    return re.sub(r"^\s*<\?xml[^>]*\?>", "", txt)


def html_to_text(raw: bytes | str) -> tuple[str, dict[str, Any]]:
    """HTML → 可读正文（保留标题层级 #、图片 alt、链接文字、邮箱）。

    返回 (text, info)：info = {title, hidden_dropped, has_canvas, has_script, has_anim}。
    只做静态解析：script/style 等整块丢弃，绝不执行。
    """
    from lxml import html as lhtml

    info: dict[str, Any] = {"title": "", "hidden_dropped": 0, "has_canvas": False,
                            "has_script": False, "has_anim": False}
    data = raw if isinstance(raw, bytes | bytearray) else str(raw).encode("utf-8")
    data = bytes(data[:_HTML_MAX_BYTES])
    if not data.strip():
        return "", info
    low = data.lower()
    info["has_canvas"] = b"<canvas" in low or b"<svg" in low
    info["has_script"] = b"<script" in low
    info["has_anim"] = b"@keyframes" in low or b"animation" in low
    try:
        doc = lhtml.document_fromstring(_decode_html(data))
    except Exception:  # noqa: BLE001 坏 HTML → 读不出
        return "", info
    t = doc.find(".//title")
    if t is not None and (t.text_content() or "").strip():
        info["title"] = t.text_content().strip()[:120]

    out: list[str] = []

    def walk(el: Any) -> None:
        tag = el.tag if isinstance(el.tag, str) else ""
        if not tag:                       # 注释 / 处理指令：不要正文，只要它后面的 tail
            if el.tail:
                out.append(el.tail)
            return
        tag = tag.lower()
        if tag in ("head", "title"):
            if el.tail:
                out.append(el.tail)
            return
        if tag in _DROP_TAGS:
            if el.tail:
                out.append(el.tail)
            return
        if _is_hidden(el):
            info["hidden_dropped"] += 1
            if el.tail:
                out.append(el.tail)
            return
        if tag == "img":
            alt = (el.get("alt") or el.get("title") or "").strip()
            if alt:
                out.append(f" [图片：{alt}] ")
            if el.tail:
                out.append(el.tail)
            return
        block = tag in _BLOCK_TAGS
        if block:
            out.append("\n")
        if tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            out.append("#" * int(tag[1]) + " ")
        if tag == "li":
            out.append("· ")
        if el.text:
            out.append(el.text)
        for ch in el:
            walk(ch)
        if tag == "a":
            href = str(el.get("href") or "")
            if href.lower().startswith("mailto:"):
                out.append(f"（{href[7:].split('?')[0]}）")
        if tag in ("td", "th"):
            out.append(" | ")
        if block:
            out.append("\n")
        if el.tail:
            out.append(el.tail)

    body = doc.find(".//body")
    root = body if body is not None else doc
    try:
        walk(root)          # 注释节点 tag 不是字符串 → walk 里按「无正文」处理
    except Exception:  # noqa: BLE001
        pass
    text = "".join(out)
    text = re.sub(r"[ \t\u00a0\u3000]+", " ", text)
    text = re.sub(r" *\n[ \n]*", "\n", text).strip()
    if info["title"] and info["title"] not in text[:300]:
        text = f"# {info['title']}\n{text}"
    return text, info


def _visible_len(text: str) -> int:
    return len(re.sub(r"\s+|#|·|\|", "", text or ""))


# ══════════ 网页：交隔离容器渲染截图（本进程绝不跑候选人脚本） ══════════
# 合流决定：跑脚本的浏览器**一律不在主服务里起**——主服务持有数据库口令/授权令牌，浏览器里的候选人脚本哪怕只有万一的逃逸，
# 也不能落在这里。渲染整体放进独立容器 kbvision（不读 .env、只读根、去全部权限、非 root、内部网络不出网），本进程只发请
# 求拿截图回来：
# - 离线网页/压缩包：把文件表交过去，在那边离线渲染；
# - 在线链接：那边的浏览器每发一个请求都回调本进程 `/api/internal/render-fetch`
#   （一次性令牌·带预算），由本进程走 `_guarded_request` 逐个 SSRF 校验后代取；
# - kbvision 不在/超时 → 返回 []，调用方降级为「只读取了文字部分」（不在本进程跑任何脚本）。
_KBV_URL = os.getenv("KB_VISION_URL", "http://kbvision:8000").strip()
_CALLBACK_BASE = os.getenv("KB_VISION_CALLBACK_URL", "http://main:8000").strip()
_LINK_SHOT_TIMEOUT = float(os.getenv("RESUME_LINK_SHOT_TIMEOUT", "40"))
_LINK_MAX_REQUESTS = int(os.getenv("RESUME_LINK_MAX_REQUESTS", "200"))
_LINK_MAX_TOTAL = int(os.getenv("RESUME_LINK_MAX_TOTAL_MB", "25")) * 1024 * 1024
_RENDER_MAX_BYTES = 70 * 1024 * 1024      # 交过去的文件表总量上限（压缩包解开后 60MB 内）
_FETCH_TOKENS: dict[str, dict[str, Any]] = {}


def _render_enabled() -> bool:
    return (os.getenv("RESUME_WEB_SCREENSHOT", "1") != "0" and bool(_KBV_URL)
            and _KBV_URL.lower() != "off")


async def _render_call(path: str, payload: dict[str, Any], timeout: float) -> list[bytes]:
    import base64

    import httpx
    async with httpx.AsyncClient(timeout=timeout, trust_env=False) as c:
        r = await c.post(f"{_KBV_URL}{path}", json=payload)
    if r.status_code != 200:
        return []
    return [base64.b64decode(x) for x in (r.json().get("shots") or [])][:12]


async def screenshot_pages(files: dict[str, bytes], entry: str, *, shots: int = 3) -> list[bytes]:
    """网页（单文件或压缩包解出的文件表）交隔离容器离线渲染，多时间点 + 滚屏截图。

    失败/容器不在/超时 → []（调用方降级为「只读取了文字部分」）。本进程不起浏览器。"""
    import base64
    if not _render_enabled():
        return []
    if sum(len(v) for v in files.values()) > _RENDER_MAX_BYTES:
        return []
    payload = {"entry": entry, "files": {k: base64.b64encode(v).decode("ascii") for k, v in files.items()}}
    try:
        return await asyncio.wait_for(_render_call("/v1/render", payload, _SHOT_TIMEOUT + 20),
                                      timeout=_SHOT_TIMEOUT + 25)
    except Exception as exc:  # noqa: BLE001 截图是增强项，失败只降级
        print(f"[resume-web] 截图失败: {type(exc).__name__}")
        return []


async def screenshot_url(url: str, *, transport: Any = None) -> list[bytes]:
    """在线链接（Notion/飞书文档/个人站等 JS 渲染页）交隔离容器渲染截图。

    那边的浏览器**自己一个连接都建不了**：每个请求回调本进程代取（`proxy_fetch`），
    逐个过 SSRF 校验、总请求数/总字节有上限；令牌只在本次渲染期间有效。"""
    import secrets
    import time
    if not _render_enabled():
        return []
    token = secrets.token_urlsafe(32)
    ttl = int(_LINK_SHOT_TIMEOUT + 30)
    _FETCH_TOKENS[token] = {"exp": time.time() + ttl, "n": 0, "bytes": 0, "transport": transport}
    await _token_redis("set", token, ttl)          # 回调可能落到同机别的进程：令牌也登记到 Redis
    try:
        payload = {"url": url, "token": token,
                   "callback": f"{_CALLBACK_BASE}/api/internal/render-fetch"}
        return await asyncio.wait_for(_render_call("/v1/render-url", payload, _LINK_SHOT_TIMEOUT + 20),
                                      timeout=_LINK_SHOT_TIMEOUT + 25)
    except Exception as exc:  # noqa: BLE001
        print(f"[resume-url] 渲染截图失败: {type(exc).__name__}")
        return []
    finally:
        _FETCH_TOKENS.pop(token, None)
        await _token_redis("del", token)


async def _token_redis(op: str, token: str, arg: int = 0) -> Any:
    """一次性令牌的 Redis 侧（键只存令牌哈希·带 TTL·计数做预算）。Redis 不在 → 只靠本进程表。"""
    import hashlib
    key = "render:tok:" + hashlib.sha256(token.encode()).hexdigest()
    try:
        from poc_pharma.shared.webauth import _get_redis
        r = await _get_redis()
        if op == "set":
            await r.hset(key, mapping={"n": 0, "bytes": 0})
            await r.expire(key, arg)
            return True
        if op == "del":
            await r.delete(key)
            return True
        if op == "take":                      # 预算：请求数 +1，返回 (n, bytes)；令牌不存在 → None
            if not await r.exists(key):
                return None
            n = await r.hincrby(key, "n", 1)
            b = await r.hget(key, "bytes")
            return int(n), int(b or 0)
        if op == "bytes":
            await r.hincrby(key, "bytes", arg)
            return True
    except Exception:  # noqa: BLE001
        return None
    return None


_HOP_HEADERS = {"host", "connection", "content-length", "transfer-encoding", "proxy-authorization",
                "proxy-connection", "keep-alive", "upgrade", "te", "trailer", "accept-encoding",
                "cookie", "authorization"}
_RESP_DROP = {"content-encoding", "content-length", "transfer-encoding", "connection", "keep-alive",
              "content-security-policy-report-only", "alt-svc", "strict-transport-security", "set-cookie"}


async def proxy_fetch(token: str, method: str, url: str, headers: dict[str, str] | None,
                      body: bytes | None) -> tuple[int, list[tuple[str, str]], bytes] | None:
    """隔离浏览器的子请求代取（本进程做 SSRF 校验）。令牌无效/超预算/不安全 → None（那边中止该请求）。"""
    import hmac
    import time

    import httpx
    if method not in ("GET", "HEAD", "POST") or not token:
        return None
    rec = None
    for k, v in list(_FETCH_TOKENS.items()):
        if hmac.compare_digest(k.encode(), str(token).encode()):
            rec = v
    if rec is not None:
        if time.time() > rec["exp"] or rec["n"] >= _LINK_MAX_REQUESTS or rec["bytes"] >= _LINK_MAX_TOTAL:
            return None
        rec["n"] += 1
    else:                                       # 本进程没有 → 看 Redis（同机另一个进程签的）
        got = await _token_redis("take", token)
        if got is None or got[0] > _LINK_MAX_REQUESTS or got[1] >= _LINK_MAX_TOTAL:
            return None
        rec = {"transport": None, "bytes": 0, "_redis": True}
    hdrs = {k: v for k, v in (headers or {}).items() if k.lower() not in _HOP_HEADERS and not k.startswith(":")}
    try:
        async with httpx.AsyncClient(follow_redirects=False, trust_env=False, transport=rec["transport"],
                                     timeout=httpx.Timeout(10.0)) as cli:
            status, rh, data = await _guarded_request(cli, method, url, headers=hdrs, body=body,
                                                      check_peer=rec["transport"] is None)
    except Exception:  # noqa: BLE001 不安全/失败 → 中止这个请求
        return None
    rec["bytes"] += len(data)
    if rec.get("_redis"):
        await _token_redis("bytes", token, len(data))
    return status, [(k, v) for k, v in rh if k.lower() not in _RESP_DROP], data


# ══════════ 压缩包：整个网页项目 ══════════
def unpack_zip(raw: bytes) -> tuple[dict[str, bytes], list[str]]:
    """压缩包 → {相对路径: 字节}（只在内存里，绝不落盘=无路径穿越面）。炸弹/过多条目如实拒。"""
    notes: list[str] = []
    files: dict[str, bytes] = {}
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            infos = [i for i in z.infolist() if not i.is_dir() and not i.filename.startswith("__MACOSX/")
                     and not Path(i.filename).name.startswith("._")]
            if len(infos) > _ZIP_MAX_ENTRIES:
                return {}, [f"压缩包里文件太多（{len(infos)} 个），请只打包简历本身"]
            total = sum(i.file_size for i in infos)
            if total > _ZIP_MAX_UNCOMPRESSED:
                return {}, [f"压缩包解开后超过 {_ZIP_MAX_UNCOMPRESSED // (1024 * 1024)}MB，请只打包简历本身"]
            for i in infos:
                if i.flag_bits & 0x1:
                    notes.append("压缩包有密码，读不了——请去掉密码后再传")
                    return {}, notes
                files[i.filename.replace("\\", "/")] = z.read(i)
    except zipfile.BadZipFile:
        return {}, ["压缩包损坏，打不开——请重新打包后再传"]
    except Exception:  # noqa: BLE001
        return {}, ["压缩包读取失败，请重新打包后再传"]
    return files, notes


def pick_entry_html(names: list[str]) -> str:
    """优先最浅层的 index.html，其次最浅层的任意 html。"""
    htmls = [n for n in names if n.lower().endswith(HTML_EXTS)]
    if not htmls:
        return ""
    idx = [n for n in htmls if Path(n).name.lower() in ("index.html", "index.htm")]
    pool = idx or htmls
    return sorted(pool, key=lambda n: (n.count("/"), len(n)))[0]


_ZIP_DOC_PRIORITY = (".pdf", ".docx", ".pptx", ".png", ".jpg", ".jpeg", ".webp", ".md", ".txt")


def pick_zip_document(names: list[str]) -> str:
    for ext in _ZIP_DOC_PRIORITY:
        hits = sorted((n for n in names if n.lower().endswith(ext)), key=lambda n: (n.count("/"), len(n)))
        if hits:
            return hits[0]
    return ""


# ══════════ PPT / RTF ══════════
def pptx_text(raw: bytes) -> str:
    """每页文字 + 表格 + 演讲者备注。"""
    from pptx import Presentation

    from poc_pharma.feishu.ingest import _zip_bomb_guard
    _zip_bomb_guard(raw)
    prs = Presentation(io.BytesIO(raw))
    out: list[str] = []
    for i, slide in enumerate(prs.slides, 1):
        texts = [sh.text for sh in slide.shapes if getattr(sh, "has_text_frame", False) and sh.text]
        for sh in slide.shapes:
            if getattr(sh, "has_table", False):
                for row in sh.table.rows:
                    cells = [c.text.strip() for c in row.cells]
                    if any(cells):
                        texts.append(" | ".join(cells))
        note = ""
        try:
            if slide.has_notes_slide:
                note = (slide.notes_slide.notes_text_frame.text or "").strip()
        except Exception:  # noqa: BLE001
            note = ""
        if texts or note:
            line = f"[第{i}页] " + " / ".join(texts)
            if note:
                line += f"\n  （备注）{note}"
            out.append(line)
    return "\n".join(out)


_RTF_SKIP_DEST = {"fonttbl", "colortbl", "stylesheet", "info", "pict", "object", "themedata", "datastore",
                  "latentstyles", "listtable", "listoverridetable", "rsidtbl", "generator", "xmlnstbl",
                  "colorschememapping", "fldinst", "header", "footer", "headerl", "headerr", "footerl",
                  "footerr", "bkmkstart", "bkmkend", "shppict", "nonshppict", "blipuid", "mmathPr", "pgdsctbl"}
_RTF_TOKEN = re.compile(r"\\([a-zA-Z]+)(-?\d+)? ?|\\'([0-9a-fA-F]{2})|\\([^a-zA-Z])|([{}])|([^\\{}\r\n]+)|[\r\n]")


def rtf_text(raw: bytes) -> str:
    """RTF 去控制字（20 万字乱码）：按组栈跳过整个目标组（{\\* …}/图片/字体表等·可嵌套），处理 \\ucN 的回退字符，\\'xx 按当前
    代码页（\\ansicpg）还原，\\uN 按 Unicode 还原。"""
    s = raw.decode("latin-1", errors="replace")
    m = re.search(r"\\ansicpg(\d+)", s[:4000])
    cp = f"cp{m.group(1)}" if m else "gbk"
    if cp in ("cp936",):
        cp = "gbk"
    out: list[str] = []
    buf = bytearray()
    stack: list[tuple[bool, int]] = []
    skip, uc, pending_skip = False, 1, 0
    star_next = False

    def flush() -> None:
        if buf:
            for enc in (cp, "gbk", "cp1252"):
                try:
                    out.append(bytes(buf).decode(enc))
                    break
                except (UnicodeDecodeError, LookupError):
                    continue
            buf.clear()

    for tok in _RTF_TOKEN.finditer(s):
        word, num, hexv, sym, brace, text = tok.groups()
        if brace == "{":
            flush()
            stack.append((skip, uc))
            star_next = False
            continue
        if brace == "}":
            flush()
            skip, uc = stack.pop() if stack else (False, 1)
            pending_skip = 0
            continue
        if hexv is not None:
            if pending_skip:
                pending_skip -= 1
                continue
            if not skip:
                buf.append(int(hexv, 16))
            continue
        flush()
        if sym is not None:
            if sym == "*":
                star_next = True
                skip = True
            elif not skip and sym in "\\{}":
                out.append(sym)
            elif not skip and sym == "~":
                out.append(" ")
            continue
        if word is not None:
            if star_next or word in _RTF_SKIP_DEST:
                skip = True
                star_next = False
                continue
            if skip:
                continue
            if word == "uc":
                uc = int(num or 1)
            elif word == "u":
                n = int(num or 0)
                out.append(chr(n + 65536 if n < 0 else n))
                pending_skip = uc
            elif word in ("par", "line", "row", "sect", "page"):
                out.append("\n")
            elif word in ("tab", "cell"):
                out.append(" ")
            continue
        if text is not None:
            if pending_skip:
                n = min(pending_skip, len(text))
                text = text[n:]
                pending_skip -= n
            if not skip and text:
                out.append(text)
    flush()
    return re.sub(r"\n{3,}", "\n\n", re.sub(r"[ \t]+", " ", "".join(out))).strip()


# ══════════ 图片：HEIC 转换 / GIF 取帧 / 长图切块 ══════════
def heic_to_jpeg(raw: bytes) -> bytes:
    """HEIC/HEIF → JPEG 字节。没装 pillow-heif → 抛 ImportError（调用方给人话）。解码在独立的媒体解码助手进程。"""
    from PIL import Image

    from poc_pharma.media_worker import heif
    heif.register_heif_opener()
    img = Image.open(io.BytesIO(raw)).convert("RGB")
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=90)
    return buf.getvalue()


def gif_frames(raw: bytes, max_frames: int = 4) -> list[bytes]:
    """GIF 动图 → 均匀取若干帧（去掉几乎一样的帧）→ PNG 字节列表。"""
    from PIL import Image, ImageChops, ImageSequence
    img = Image.open(io.BytesIO(raw))
    n = int(getattr(img, "n_frames", 1) or 1)
    if n <= 1:
        buf = io.BytesIO()
        img.convert("RGB").save(buf, format="PNG")
        return [buf.getvalue()]
    want = sorted({round(i * (n - 1) / max(1, max_frames - 1)) for i in range(max_frames)})
    out: list[bytes] = []
    seen: list[Any] = []
    for idx, fr in enumerate(ImageSequence.Iterator(img)):
        if idx not in want:
            continue
        rgb = fr.convert("RGB")
        sig = rgb.convert("L").resize((max(1, rgb.width // 2), max(1, rgb.height // 2)))
        # 只去掉「几乎一模一样」的帧（最大像素差 < 24）——哪怕只换了一行字的帧也必须留下
        if any(ImageChops.difference(sig, s0).getextrema()[1] < 24 for s0 in seen):
            continue
        seen.append(sig)
        buf = io.BytesIO()
        rgb.save(buf, format="PNG")
        out.append(buf.getvalue())
    return out


def split_long_image(raw: bytes, max_chunks: int = 6) -> list[bytes]:
    """长截图（高 > 宽×2.2）切成带重叠的若干块，免得缩到看不清字。普通图原样返回。"""
    from PIL import Image
    img = Image.open(io.BytesIO(raw))
    w, h = img.size
    if not w or h <= w * 2.2 or h < 2000:
        return [raw]
    step = int(w * 1.4)
    overlap = 80
    out: list[bytes] = []
    top = 0
    rgb = img.convert("RGB")
    while top < h and len(out) < max_chunks:
        buf = io.BytesIO()
        rgb.crop((0, top, w, min(h, top + step))).save(buf, format="JPEG", quality=88)
        out.append(buf.getvalue())
        top += step - overlap
    return out


# ══════════ 在线简历链接（SSRF 防护） ══════════
class UrlFetchError(Exception):
    """给老板看的人话错误（message 直接可显示）。"""


_INTERNAL_MSG = "这个地址指向内部网络，出于安全不能读取"


def _ssrf_blocked() -> UrlFetchError:
    """内网地址拦截：计数（安全巡检 S3·只计种类）后返回人话错误给调用方 raise。"""
    try:
        from poc_pharma.shared import abuse_guard
        abuse_guard.note_nowait("ssrf_block", source="resume_url")
    except Exception:  # noqa: BLE001
        pass
    return UrlFetchError(_INTERNAL_MSG)


def _ip_is_public(ip_s: str) -> bool:
    try:
        ip = ipaddress.ip_address(ip_s.split("%")[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return bool(ip.is_global) and not (ip.is_multicast or ip.is_private or ip.is_loopback
                                       or ip.is_link_local or ip.is_reserved or ip.is_unspecified)


def _check_url_shape(url: str) -> tuple[str, int]:
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        raise UrlFetchError("只支持 http/https 开头的简历链接")
    if parts.username or parts.password:
        raise UrlFetchError("链接里不能带账号密码")
    host = (parts.hostname or "").strip().lower()
    if not host:
        raise UrlFetchError("链接格式不对，请复制完整地址")
    port = parts.port or (443 if parts.scheme == "https" else 80)
    if port not in (80, 443):
        raise UrlFetchError("只支持常规网页地址（不带特殊端口）")
    if host in ("localhost",) or host.endswith((".localhost", ".local", ".internal", ".lan", ".home.arpa")):
        raise _ssrf_blocked()
    return host, port


async def _getaddrinfo(host: str, port: int) -> list[Any]:
    return list(await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM))


async def _resolve_public(host: str, port: int) -> None:
    try:
        ipaddress.ip_address(host)
        addrs = [host]
    except ValueError:
        try:
            infos = await _getaddrinfo(host, port)
        except Exception as exc:  # noqa: BLE001
            raise UrlFetchError("找不到这个网站，请检查链接是否正确") from exc
        addrs = list({i[4][0] for i in infos})
    if not addrs or not all(_ip_is_public(a) for a in addrs):
        raise _ssrf_blocked()


def _peer_ip(resp: Any) -> str:
    try:
        ns = resp.extensions.get("network_stream")
        addr = ns.get_extra_info("server_addr") if ns is not None else None
        return str(addr[0]) if addr else ""
    except Exception:  # noqa: BLE001
        return ""


_CT_EXT = {"text/html": ".html", "application/xhtml+xml": ".html", "application/pdf": ".pdf",
           "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
           "application/vnd.openxmlformats-officedocument.presentationml.presentation": ".pptx",
           "image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp", "image/gif": ".gif",
           "text/plain": ".txt", "text/markdown": ".md"}


async def _guarded_request(cli: Any, method: str, url: str, *, headers: dict[str, str] | None = None,
                           body: bytes | None = None, check_peer: bool = True,
                           max_bytes: int = _URL_MAX_BYTES) -> tuple[int, list[tuple[str, str]], bytes]:
    """单次 SSRF 防护请求（不跟随跳转）：形状校验 → 解析后全公网 → 连上后核对端 → 限量读。

    抓链接与浏览器代取共用这一处（一处保证一处测）。失败抛 UrlFetchError（人话）。"""
    host, port = _check_url_shape(url)
    await _resolve_public(host, port)
    async with cli.stream(method, url, headers=headers or None, content=body or None) as resp:
        if check_peer:
            peer = _peer_ip(resp)
            if peer and not _ip_is_public(peer):          # 防 DNS 重绑定：连上后再核一次
                raise _ssrf_blocked()
        cl = resp.headers.get("content-length")
        if cl and cl.isdigit() and int(cl) > max_bytes:
            raise UrlFetchError("页面太大（超过 5MB），请导出 PDF 后上传")
        buf = bytearray()
        if resp.status_code not in (301, 302, 303, 307, 308):
            async for chunk in resp.aiter_bytes():
                buf.extend(chunk)
                if len(buf) > max_bytes:
                    raise UrlFetchError("页面太大（超过 5MB），请导出 PDF 后上传")
        return resp.status_code, list(resp.headers.multi_items()), bytes(buf)


async def fetch_url_final(url: str, *, transport: Any = None) -> tuple[str, bytes, str]:
    """抓在线简历 → (文件名, 字节, 最终地址)。失败抛 UrlFetchError（人话）。

    `transport` 仅测试注入（httpx.MockTransport）；注入时跳过对端地址核验（Mock 无真实连接）。
    """
    import httpx

    url = (url or "").strip()
    if not url:
        raise UrlFetchError("请粘贴简历链接")
    if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", url):
        url = "https://" + url

    async def _go() -> tuple[str, bytes, str]:
        cur = url
        async with httpx.AsyncClient(follow_redirects=False, trust_env=False, transport=transport,
                                     timeout=httpx.Timeout(_URL_TIMEOUT),
                                     headers={"User-Agent": "Mozilla/5.0 (compatible; ResumeReader/1.0)",
                                              "Accept": "text/html,application/pdf,image/*,*/*;q=0.5"}) as cli:
            for _hop in range(_URL_MAX_REDIRECTS + 1):
                status, hdrs, data = await _guarded_request(cli, "GET", cur, check_peer=transport is None)
                h = {k.lower(): v for k, v in hdrs}
                if status in (301, 302, 303, 307, 308):
                    loc = h.get("location") or ""
                    if not loc:
                        raise UrlFetchError("链接跳转异常，请换个地址")
                    cur = urljoin(cur, loc)                # 每一跳都重新核（跳转到内网同样拦）
                    continue
                if status in (401, 403):
                    raise UrlFetchError("这个链接需要登录或没公开，请把简历设成公开访问，或导出 PDF 上传")
                if status == 404:
                    raise UrlFetchError("链接打不开（页面不存在），请检查地址")
                if status >= 400:
                    raise UrlFetchError("对方网站暂时打不开，请稍后再试或导出 PDF 上传")
                ct = (h.get("content-type") or "").split(";")[0].strip().lower()
                parts = urlsplit(cur)
                ext = _CT_EXT.get(ct) or ext_of(parts.path) or ".html"
                stem = (parts.hostname or "link") + (parts.path.rstrip("/").replace("/", "_")[:40] or "")
                stem = re.sub(r"[^\w.\-]+", "_", stem)
                if stem.lower().endswith(ext):
                    stem = stem[: -len(ext)]
                return stem + ext, data, cur
            raise UrlFetchError("链接跳转次数太多，请直接给最终地址")

    try:
        return await asyncio.wait_for(_go(), timeout=_URL_TIMEOUT)
    except UrlFetchError:
        raise
    except TimeoutError as exc:
        raise UrlFetchError("对方网站 15 秒内没响应，请稍后再试或导出 PDF 上传") from exc
    except Exception as exc:  # noqa: BLE001 网络层各种异常 → 人话
        print(f"[resume-url] 抓取失败: {type(exc).__name__}")
        raise UrlFetchError("链接打不开，请检查地址或导出 PDF 上传") from exc


async def fetch_url(url: str, *, transport: Any = None) -> tuple[str, bytes]:
    """抓在线简历 → (文件名, 字节)。失败抛 UrlFetchError（人话）。"""
    fn, data, _final = await fetch_url_final(url, transport=transport)
    return fn, data


__all__ = [
    "AI_BUSY_NOTE", "ANIM_TEXT_ONLY_NOTE", "SCRIPT_ONLY_NOTE", "UNSUPPORTED_HINT", "UrlFetchError",
    "fetch_url", "fetch_url_final", "gif_frames", "heic_to_jpeg", "html_to_text", "humanize", "is_ai_busy_note",
    "pick_entry_html", "pick_zip_document", "pptx_text", "proxy_fetch", "rtf_text", "screenshot_pages",
    "screenshot_url",
    "source_type_of", "split_long_image", "unpack_zip",
]
