"""前端。

静态锁（不跑浏览器）：
① 入口：2.0 侧栏「业务」组有「内容中心」、页面路由接到两壳共享组件；老版两壳（ModuleDetail / LiquidModules）同一段逐字节一致；
② 按钮显隐一律以后端 DraftView.can 为准，前端不自己推角色；老板确认带内容指纹，409 说人话；
③ 对外发布单在审批台 / 通知中心 / 审批记录里「批准」换成「去预览」（确定性跳页·不经 AI），驳回保留；
④ 文件一律带鉴权 fetch 成 blob（桌面 file:// 跨源·<video src> 带不上会话头），离开页面统一 revoke；
⑤ 三语：界面文字都有英文与马来语；⑥ 演示数据行业中性、不出现真实品牌；⑦ 鼠标经过不弹东西、不露模型名。
"""
from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SRC = ROOT / "frontend" / "src"


def _read(name: str) -> str:
    return (SRC / name).read_text(encoding="utf-8")


def _keys(name: str) -> set[str]:
    out: set[str] = set()
    for m in re.finditer(r'("(?:[^"\\]|\\.)*")\s*:\s*"', _read(name)):
        try:
            out.add(json.loads(m.group(1)))
        except ValueError:
            pass
    return out


# ── ① 入口 ────────────────────────────────────────────────────────────────
def test_侧栏业务组有内容中心_路由接共享组件() -> None:
    app = _read("LiquidApp.tsx")
    m = re.search(r'\{ group: "业务", items: \[([^\]]+)\] \}', app)
    assert m and '"内容中心"' in m.group(1)
    assert '"内容中心": "M4 5h16v14H4z' in app                                   # 侧栏线条图标
    assert '"内容中心": ["图文与短视频：写稿、成片、发布前检查，老板确认后发布"' in app
    i = app.index('case "内容中心":')
    seg = app[i:i + 400]
    assert 'panelWrap("content")' in seg and '<LiquidPanel k="content"' in seg    # 深色套卡 / 浅色直接一组瓷面卡
    assert '"内容中心": ["boss"' not in app                                      # 所有成员可用（员工只看自己的·后端管）


# ── ② 权限显隐以后端 can 为准 / 确认带指纹 ─────────────────────────────────────
def test_按钮显隐只看后端can_不自己推角色() -> None:
    cc = _read("ContentCenter.tsx")
    for k in ("can.delete", "can.submit", "d.can.decide", "d.can.mark_published", "d.can.share_pack", "can.edit"):
        assert k in cc, k
    assert "useMyRole" not in cc and '=== "boss"' not in cc and "role" not in re.sub(r'role="[a-z]+"', "", cc)
    # 老板「预览并确认」只在待确认时出现；确认/驳回按钮只在 can.decide 时出现
    assert '{d && st === "pending" && <PreviewConfirm' in cc
    assert "{d.can.decide && (rej ? (" in cc


def test_确认发布带内容指纹_409说人话() -> None:
    cc, api = _read("ContentCenter.tsx"), _read("api.ts")
    # 发 TikTok 且已连接时再带 TikTok 选项 + 同意（没有 TikTok 时 ttPart=undefined，请求体与原来逐字段相同）：连了 YouTube
    # 再带 YouTube 设置 + 社区准则确认；国内平台：连了 B站再并上 B站设置 + 同意（都没有时请求体与原来逐字段相同）
    assert ('contentApi.decide(d.id, "approve", d.content_hash, "", '
            '{ ...(ttPart || {}), ...(ytPart || {}), ...(blPart || {}) })') in cc
    assert 'body: { action, comment, content_hash, ...(tt || {}) }' in api
    i = cc.index('contentApi.decide(d.id, "approve"')
    seg = cc[i:i + 600]
    assert "e?.status === 409" in seg and 't("内容在提交后被改过，请让同事重新提交")' in seg
    assert 't("请写一下驳回原因，同事好照着改")' in cc                              # 驳回必须写原因
    # 全部通过才可提交：提交按钮只在 ready 且检查通过、没有未保存改动时可点
    assert 'const ok = !!g && g.ok && st === "ready" && !dirty;' in cc
    assert "disabled={!ok || !!busy}>" in cc


def test_成片进度3秒一问_离开即停() -> None:
    cc = _read("ContentCenter.tsx")
    i = cc.index("// 进度：每 3 秒问一次")
    seg = cc[i:i + 1100]
    assert "contentApi.renderStatus(id)" in seg and "}, 3000);" in seg
    assert "window.clearInterval(iv)" in seg and "document.hidden" in seg


# ── ③ 对外发布单：批准 → 去预览（确定性跳页）───────────────────────────────────
def test_审批台与通知中心_发布单是去预览_驳回保留() -> None:
    app = _read("LiquidApp.tsx")
    assert "const goPreview = (tk: number) => { openContentDraft({ ticket: Number(tk) }); setBell(false); setPage(\"内容中心\"); };" in app
    i = app.index("{pubTicket(tk) ? <Btn2 primary")
    seg = app[i:i + 500]
    assert 't("去预览")' in seg and 'decideAppr(tk, "approve")' in seg            # 发布单去预览，其余照旧批准
    assert 'decideAppr(tk, "reject")' in app                                     # 驳回保留
    assert "previewOnly={(n) =>" in app and "onPreview={(n) =>" in app
    gp = app[app.index("const goPreview"):app.index("const goPreview") + 200]
    assert "run(" not in gp and "askTeam" not in gp                              # 导航绝不交给 AI
    np_ = _read("NotifyPanel.tsx")
    assert "previewOnly?: (n: NotifyView) => boolean;" in np_
    assert "{pv ? <span className=\"qk-pri\" role=\"button\" onClick={() => p.onPreview?.(n)} style={pbtn}>{t(\"去预览\")}</span>" in np_
    sheets = _read("ApprovalSheets.tsx")
    assert "export function setApprovalPreviewHandler(" in sheets
    assert '=== "content_pub"' in sheets and sheets.count('t("去预览")') == 2   # 单据详情 + 审批记录里的详情
    for f in ("ModuleDetail.tsx", "LiquidModules.tsx"):                          # 老面板「待我审批」同款
        s = _read(f)
        assert "{isPubApproval(a) ? <Btn onClick={() => { openContentDraft({ ticket: Number(a.ticket) });" in s
    fmt = _read("notifyFormat.ts")
    assert 'content_pub: "内容中心",' in fmt                                     # 来源显示板块名·不露内部代号


def test_去预览打开指定那一条() -> None:
    cc = _read("ContentCenter.tsx")
    assert "export function openContentDraft(" in cc
    assert "Number(x.approval_id) === Number(want.ticket)" in cc
    assert 'contentApi.list({ status: "pending", limit: 200 })' in cc


# ── ④ 文件走带鉴权 blob ─────────────────────────────────────────────────────
def test_文件带鉴权取blob_离开页面revoke() -> None:
    api, cc = _read("api.ts"), _read("ContentCenter.tsx")
    i = api.index("async function _authFetch(")
    seg = api[i:i + 900]
    assert 'headers["X-Session-Token"] = _token' in seg and 'credentials: "include"' in seg
    j = api.index("export function contentFileUrl(")
    assert "URL.createObjectURL(await r.blob())" in api[j:j + 600]
    assert "URL.revokeObjectURL(u)" in api[api.index("export function contentRevokeAll("):][:300]
    assert "useEffect(() => () => contentRevokeAll(), []);" in cc
    # 界面上任何 <img>/<video> 都不直接拿后端地址当 src
    assert not re.search(r"src=\{[^}]*(?:\.url|mp4_url|cover_url)", cc)
    assert "contentFileUrl(mp4)" in cc and "contentFileBlob(" in cc


def test_系统分享只在手机且支持文件时出现() -> None:
    cc = _read("ContentCenter.tsx")
    i = cc.index("function canShareFiles()")
    seg = cc[i:i + 700]
    assert "nav.canShare({ files: [" in seg and "Android|iPhone" in seg
    assert "{shareOk && <QsBtn onClick={share}" in cc
    assert "nav.share({ files, title:" in cc
    for bad in ("playwright", "selenium", "puppeteer"):                          # 不做任何模拟点击/自动登录
        assert bad not in cc.lower()


# ── ⑤ 三语 ─────────────────────────────────────────────────────────────────
def test_内容中心界面文字都有英文与马来语() -> None:
    en, ms = _keys("i18n_en.ts"), _keys("i18n_ms.ts")
    miss: list[str] = []
    cjk = re.compile(r"[一-鿿　-〿＀-￯]")
    for f in ("ContentCenter.tsx", "NotifyPanel.tsx", "ApprovalSheets.tsx", "ModuleDeck.tsx"):
        s = _read(f)
        for rx in (r'(?<![\w.])t\("((?:[^"\\]|\\.)*)"\)', r'(?<![\w.])tf\("((?:[^"\\]|\\.)*)"', r'(?<![\w.])td\("((?:[^"\\]|\\.)*)"\)'):
            for m in re.finditer(rx, s):
                k = json.loads(f'"{m.group(1)}"')
                if cjk.search(k) and (k not in en or k not in ms):
                    miss.append(f"{f}: {k}")
    # 动态取的显示名（字段名/平台/状态/规则）在后端发界面文字锁里已覆盖；这里补查前端兜底表
    cc = _read("ContentCenter.tsx")
    for blk in ("const CH_ZH", "const ST_ZH", "const FIELD_ZH"):
        seg = cc[cc.index(blk):cc.index(";", cc.index(blk))]
        for v in re.findall(r':\s*"([^"]+)"', seg):
            if cjk.search(v) and (v not in en or v not in ms):
                miss.append(f"{blk}: {v}")
    assert not miss, "缺译：\n" + "\n".join(miss)
    for k in ("内容中心", "去预览", "预览并确认", "确认发布", "下载手机素材包", "分享到 App", "标记已发布",
              "下载剪辑工程包（达芬奇 / 剪映 / CapCut 可用）", "发布时在手机 App 里点发布", "自动发布即将开放，现在可下载素材包手动发"):
        assert k in en and k in ms, k


def test_平台旁小字与工程包说明() -> None:
    cc = _read("ContentCenter.tsx")
    assert '(k === "douyin" || k === "xiaohongshu" ? t("发布时在手机 App 里点发布")' in cc
    assert 'AUTO_LATER = new Set(["facebook", "instagram", "threads", "tiktok", "youtube", "bilibili", "kuaishou"])' in cc
    assert "剪映 / CapCut 官方不支持导入外部工程" in cc
    # 画幅改为两种入口（按平台 / 按原片）+ 全套相机比例，在 RenderSpec.tsx（test_v1020_render 详锁）
    assert "<RenderSpecPanel " in cc
    assert '[["platform", t("按平台")], ["source", t("按原片")]]' in _read("RenderSpec.tsx")
    assert '[["soft_keys", t("柔和琴音")], ["none", t("不要配乐")]' in cc and 't("用我上传的音频")' in cc


# ── ⑥ 演示数据中性 ───────────────────────────────────────────────────────────
def test_演示数据行业中性_状态齐_含一条视频() -> None:
    cc = _read("ContentCenter.tsx")
    seg = cc[cc.index("function demoDrafts()"):cc.index("// 演示态「检查」")]
    statuses = re.findall(r'status: "([a-z_]+)"', seg)
    # 加一条「部分已发布」（Facebook 已自动发布带链接、Instagram 失败带原因）；再加一条还在写的 TikTok 短视频（成片带片尾品
    # 牌卡→提醒去掉）；再加第二条待确认稿（TikTok 账号信息现查失败→这次 TikTok 先手动发）；再加一条待确认的 YouTube 横版视
    # 频（108）；国内平台再加两条（110 B站投稿设置待确认 / 111 B站已投稿·企业微信客户朋友圈等成员确认·视频号待手动）→ 共 10
    # 条：「待确认」4 条（104 / 107 / 108 / 110）、「部分已发布」2 条（105 / 111），其余各 1 条
    assert len(statuses) == 10
    dup = [s for s in set(statuses) if statuses.count(s) > 1]
    assert set(dup) == {"pending", "partially_published"}
    assert statuses.count("pending") == 4 and statuses.count("partially_published") == 2
    assert {"pending", "blocked", "partially_published"} <= set(statuses)
    assert 'kind: "video"' in seg and 'mp4_url: "demo:video"' in seg
    bad = re.compile(r"药|处方|医院|诊所|疗效|Rx\b|Apple|Nike|Starbucks|Coca|星巴克|可口可乐|华为|小米|美团|淘宝|京东|天猫|拼多多|"
                     r"Lucia|Lucia|知识包|Claude|Anthropic", re.I)
    assert not bad.search(seg), bad.search(seg)
    assert "https://example.com/" in seg                                        # 演示链接只用保留域名
    app = _read("LiquidApp.tsx")                                                # 演示通知 / 待我审批里的发布单也中性
    assert "新审批单 #34｜content_pub｜对外发布须老板确认" in app


# ── ⑦ 审美/口径 ──────────────────────────────────────────────────────────────
def test_鼠标经过不弹东西_不露模型名() -> None:
    cc, css = _read("ContentCenter.tsx"), _read("contentcenter.css")
    for k in ("onMouseEnter", "onMouseOver", "onPointerEnter"):
        assert k not in cc, k
    assert not re.search(r"<[a-z]+\b[^>]*\stitle=", cc)                          # 原生悬停提示也算「经过就弹」
    assert "<PxMeter" in cc and not re.search(r"<PxMeter[^>]*title=", cc)
    assert not re.search(r"claude|anthropic|opus|sonnet|tokens?\b|gpt|gemini", cc + css, re.I)
    assert "glow" not in css.lower() and "noise" not in css.lower()             # 不加发光圈/颗粒
    assert ".qk-calm .qk-cc-in { background: var(--por-well)" in css           # 瓷面外壳下输入框=凹槽


def test_素材区悬停引导卡_与知识库同组件_列出的格式后端都收() -> None:
    """（指知识库上传的悬停引导卡）。卡上写的格式必须是后端真收的。"""
    import re as _re

    from poc_pharma.shared import content_jobs as cj
    cc = (ROOT / "frontend/src/ContentCenter.tsx").read_text(encoding="utf-8")
    hg = (ROOT / "frontend/src/HoverGuide.tsx").read_text(encoding="utf-8")
    assert '<HoverGuide id="content-media" kind="media" block' in cc and 'import { HoverGuide } from "./HoverGuide"' in cc
    assert 'media: [["照片"' in hg and '"已加入素材"' in hg and '"resume" | "kb" | "media"' in hg
    fm = _re.search(r'formats=\{t\("(照片[^"]+)"\)\}', cc).group(1)
    exts = {e.lower() for e in _re.findall(r"\b([A-Z0-9]{3,4})\b", fm)}
    accepted = set(cj.MIME_BY_EXT)
    assert exts and exts <= accepted, exts - accepted


def test_悬停引导卡定位算上整页缩放() -> None:
    """知识库与素材区的虚线框都没套住目标——html 上的 CSS zoom（设置里的字体大小）没换算。"""
    hg = (ROOT / "frontend/src/HoverGuide.tsx").read_text(encoding="utf-8")
    seg = hg[hg.index("const place = () => {"):hg.index("setPos({")]
    assert "document.documentElement.style as any).zoom" in seg
    assert "r0.left / z" in seg and "window.innerWidth / z" in seg and "window.innerHeight / z" in seg
