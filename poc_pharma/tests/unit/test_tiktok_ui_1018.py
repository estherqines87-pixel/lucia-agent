"""TikTok 前端行为锁。

静态锁 + node 原生跑前端纯函数与后端对拍（不跑浏览器、不调后端、绝不真调 TikTok）：
① TikTok 在四处名单里：系统状态发布渠道（systemReport）/ 连接向导（ChannelConnect）/ 内容中心（ContentCenter）/ 演示数据；
   向导用 TikTok 自己的黑色「用 TikTok 继续」、没有选主页一步、说明一步与已连接页都显示美国账号说明与素材中转说明；
② 草稿 TikTok 选项：可见范围没有默认值（只能人选）、互动默认不勾且账号关掉的置灰、商业披露默认关（打开后至少一项·
   品牌合作与「仅自己」互斥）、AI 生成标注默认开、可发草稿箱——默认值与后端 norm_tiktok_opts 逐字段一致；
   前端规整/问题清单与后端 option_problems 逐条对拍（node 原生跑 .ts）；问题原文与后端 MSG 逐字一致；
③ 老板确认面板：每次打开都现调 creator-info；勾了同意才能点「确认发布」；decide 带 tiktok + tiktok_consent；当场改当场
   生效（确认直接带改后选项 + 同意·没有重新提交路径）、账号信息现查失败时「这次 TikTok 先手动发」（tiktok_skip·其它平
   台照发）；409（含 tt_rebind）/400 原文给人看；头像不为它放宽 CSP；
④ 片尾品牌卡：选了 TikTok 时提前说明 + 确定性按钮「去掉片尾卡重新成片」（end_card: null）；选了 TikTok 生成视频不加片尾卡；
⑤ 发布区：下一步动作表覆盖 diagnose.KINDS 全部类别（含 support=联系服务台·确定性说明）；note/warn 原样显示；
   素材包/标记已发布只看 can；guard_blocked 只给「回去修改」；
⑥ 两壳一致；三语齐全、词典无重复键；演示中性；客户可见面不出现模型名/厂商名/内部计量；鼠标经过不弹东西。
"""
from __future__ import annotations

import collections
import json
import pathlib
import re
import shutil
import subprocess

from poc_pharma.channels import diagnose
from poc_pharma.channels import publish_tiktok as ptt
from poc_pharma.shared import content_store as cs

ROOT = pathlib.Path(__file__).resolve().parents[3]
FE = ROOT / "frontend" / "src"


def _read(name: str) -> str:
    return (FE / name).read_text(encoding="utf-8")


def _seg(src: str, start: str, end: str) -> str:
    i = src.index(start)
    return src[i:src.index(end, i)]


def _keys(name: str) -> set[str]:
    out: set[str] = set()
    for m in re.finditer(r'("(?:[^"\\]|\\.)*")\s*:\s*"', _read(name)):
        try:
            out.add(json.loads(m.group(1)))
        except ValueError:
            pass
    return out


def _node_ok() -> bool:
    node = shutil.which("node")
    if not node:
        return False
    try:
        v = subprocess.run([node, "--version"], capture_output=True, text=True, timeout=10).stdout.strip().lstrip("v")
        major, minor = (int(x) for x in v.split(".")[:2])
        return (major, minor) >= (22, 6)
    except Exception:  # noqa: BLE001
        return False


def _ts_obj(src: str, head: str) -> dict[str, str]:
    """把 `const X = { k: "v", ... };` 这种前端固定表读成 dict（只认字符串值）。"""
    blk = _seg(src, head, "};")
    return {k: json.loads(v) for k, v in re.findall(r'(\w+):\s*("(?:[^"\\]|\\.)*")', blk)}


CC_TT_START, CC_TT_END = "// ── TikTok（第三期）：选项规整", "// 演示：发布渠道与系统状态演示一致"


# ── ① 四处名单 + 向导 ────────────────────────────────────────────────────────
def test_TikTok在四处名单里() -> None:
    rep = _read("systemReport.ts")
    # 起名单里还有 YouTube（test_v1020_youtube 另锁）；国内四家（B站 / 快手 / 公众号 / 企业微信客户朋友圈）接在 YouTube 后
    # 面（test_v1020_cn_platforms 另锁）
    pk = ('"facebook", "instagram", "threads", "tiktok", "youtube", "bilibili", "kuaishou", "wechat_mp", "wecom_moments"')
    assert f"export const PUBLISH_KEYS = [{pk}] as const;" in rep
    assert 'tiktok: "TikTok",' in _seg(rep, "export const PUBLISH_NAMES", "\n")
    cc = _read("ChannelConnect.tsx")
    assert ('export type PublishKey = "facebook" | "instagram" | "threads" | "tiktok" | "youtube" | "bilibili" | "kuaishou" '
            '| "wechat_mp" | "wecom_moments";') in cc
    assert 'tiktok: "TikTok",' in _seg(cc, "const PUB_NAMES", "\n")
    assert "tiktok: [" in _seg(cc, "const PUB_NEEDS", "};")
    assert 'method: "facebook" | "token" | "threads" | "tiktok"' in cc
    assert ('type GlyphKey = ChannelKey | "facebook" | "threads" | "tiktok" | "youtube" | "bilibili" | "kuaishou" '
            '| "wechat_mp" | "wecom_moments";') in cc
    content = _read("ContentCenter.tsx")
    assert f"const PUB_KEYS = new Set([{pk}]);" in content
    assert 'tiktok: { state: "auto", label: "自动发布可用", reason: "", account: "@demo.store" },' in content
    assert "  tiktok: <><path " in _read("SysUI.tsx")                                # 发布渠道卡里的线条图标


def test_向导_黑色用TikTok继续_无选主页_两句说明() -> None:
    cc = _read("ChannelConnect.tsx")
    assert '<Btn kind="tiktok" full onClick={startMeta} disabled={!avail || busy}>' in cc
    assert 't("用 TikTok 继续")' in cc
    assert 'tiktok: { ...base, height: 42, fontSize: 15, fontWeight: 600, color: "#fff", background: "#000", border: "1px solid #000" },' in cc
    # 授权的就是一个账号：演示模拟与后端同口径，Threads / TikTok 都不出选主页
    assert 'k === "threads" || k === "tiktok" || k === "youtube" || k === "bilibili" || k === "kuaishou" ? demoDone(k)' in cc
    # 美国账号说明 + 素材中转说明：后端原话（opt.note / opt.media_note），说明一步与已连接页都显示
    assert "[opt?.note, opt?.media_note, opt?.quota_note, opt?.public_note].filter(Boolean)" in cc   # YouTube 多两句
    # 公众号 / 企业微信客户朋友圈两张本机设置页的说明一步不重复显示（后端原话与三条要求同义）——授权类平台照常显示
    intro = _seg(cc, '} else if (phase === "intro") {', '} else if (phase === "authorizing") {')
    conn = _seg(cc, '} else if (phase === "connected") {', "  return (\n    <div className=\"qkcc-root")
    assert "{!isForm && ttNotes}" in intro and "{ttNotes}" in conn
    assert cc.count("{ttNotes}") == 1 and cc.count("{!isForm && ttNotes}") == 1
    # TikTok 访问令牌 1 天、用前自动续 → 「授权到期」看刷新令牌那一年
    assert 'conn?.method === "tiktok" ? Number(conn?.assets?.refresh_expires_at || 0)' in cc
    # 演示：不发请求、不开窗口（与同一个 DEMO_PUB_OPS）
    assert "if (!desktop && !demo) { try { w = window.open(" in cc
    rep = _read("systemReport.ts")
    demo = _seg(rep, "export const DEMO_PUBLISH = {", "export const DEMO_JUDGE")
    t = _seg(demo, '{ key: "tiktok"', "} } },")
    assert f'note: "{ptt.MSG["us_note"]}"' in t
    from poc_pharma.channels import publish_connect
    assert f'media_note: "{publish_connect.MSG["tt_relay_only"]}"' in t           # 与后端原话逐字一致


# ── ② 草稿 TikTok 选项 ──────────────────────────────────────────────────────
def test_默认值与后端逐字段一致_可见范围没有默认值() -> None:
    cc = _read("ContentCenter.tsx")
    blk = _seg(cc, "const TT_DEFAULTS: TtOpts = {", "};")
    fe = {k: json.loads(v) for k, v in re.findall(r"(\w+): (null|true|false)", blk)}
    assert fe == cs.norm_tiktok_opts({}), fe
    assert fe["privacy_level"] is None and fe["ai_generated"] is True
    assert not any(fe[k] for k in ("allow_comment", "allow_duet", "allow_stitch", "commercial", "to_draft"))
    opts = _seg(cc, "function TtOptions(", "/** TikTok 还差什么")
    # 下拉：空值占位且不可选回、没有任何默认选中值；视频只有「所有人」
    assert '<option value="" disabled>{vDraft ? t("在 TikTok App 里选择") : t("请选择")}</option>' in opts
    assert 'value={vDraft ? "" : o.privacy_level || ""}' in opts
    assert 'const base = pt === "video" ? ["PUBLIC_TO_EVERYONE"]' in opts
    # 账号在 App 里关掉的互动：置灰（库里已勾的允许取消）
    assert "disabled={disabled || vDraft || (!ok && !on)}" in opts
    assert 't("这个账号在 TikTok App 里关闭了这一项")' in opts
    # 品牌合作 ⇄ 「仅自己」互斥：勾了品牌合作「仅自己」不可选；选了「仅自己」品牌合作不可勾
    assert 'disabled={(k === "SELF_ONLY" && o.commercial && o.branded_content) || !base.includes(k)}' in opts
    assert 'disabled={disabled || (o.privacy_level === "SELF_ONLY" && !o.branded_content)}' in opts
    # 商业内容披露 / AI 生成标注 / 草稿箱 都在
    for k in ('t("商业内容披露")', 't("你的品牌")', 't("品牌合作")', 't("AI 生成标注")', 't("发到 TikTok 草稿箱")'):
        assert k in opts, k
    # 选了 TikTok 才出现（装进「每个平台一块」：只渲染勾选了的平台·TikTok 那块登记为 TtEditBlock）；第一次选上时带默认选项
    assert ("const PL_BLOCKS: Record<string, ComponentType<PlBlockProps>> = "
            "{ tiktok: TtEditBlock, youtube: YtEditBlock, bilibili: BlEditBlock };") in cc
    assert "const list = p.f.channels.map((k) => rules.platforms.find((r) => r.key === k))" in cc
    assert 'tiktok: k === "tiktok" && !on && !x.tiktok ? { ...TT_DEFAULTS } : x.tiktok' in cc
    # 保存/新建把选项一起发（选了 TikTok 才发·整份替换）
    assert "channels: form.channels, ...ttBody(form), ...blBody(form), ...plBody(form) };" in cc   # B站投稿设置


def test_前端问题原文与后端MSG逐字一致() -> None:
    cc = _read("ContentCenter.tsx")
    tt = _ts_obj(cc, "const TT_TXT = {")
    same = {"text_only": "text_only", "mixed": "mixed", "watermark": "watermark", "no_opts": "no_opts",
            "privacy_missing": "privacy_missing", "video_public_only": "video_public_only",
            "commercial_pick": "commercial_pick", "branded_private": "branded_private",
            "privacy_unavailable": "privacy_unavailable", "comment_off": "comment_off", "duet_off": "duet_off",
            "stitch_off": "stitch_off", "draft_scope": "draft_scope", "decl_music": "decl_music",
            "decl_branded": "decl_branded", "label_your_brand": "label_your_brand", "label_branded": "label_branded",
            "commercial_hint": "commercial_hint", "ai_note": "ai_note", "ai_photo_na": "ai_photo_na",
            "draft_note": "draft_note", "note_processing": "note_processing", "warn_multi": "warn_multi",
            "us_note": "us_note"}
    for fe_k, be_k in same.items():
        assert tt[fe_k] == ptt.MSG[be_k], fe_k
    assert _ts_obj(cc, "const TT_PRIV_ZH: Record<string, string> = {") == ptt.PRIVACY_LABELS
    links = _ts_obj(cc, "const TT_LINKS = {")
    assert links == {"music_usage": ptt.MUSIC_USAGE_URL, "branded_content_policy": ptt.BC_POLICY_URL}


# ── ③ 老板确认面板 ────────────────────────────────────────────────────────────
def test_确认面板_每次打开现调_勾同意才能确认_decide带tiktok_consent() -> None:
    cc, api = _read("ContentCenter.tsx"), _read("api.ts")
    assert "tiktokCreatorInfo: (id: number) => req(`/api/content/drafts/${_cid(id)}/tiktok/creator-info`" in api
    hook = _seg(cc, "function useTtInfo(", "/** TikTok 每帖选项")
    assert "contentApi.tiktokCreatorInfo(cur.id)" in hook
    assert "}, [d?.id, d?.content_hash, on, demo, gen]);" in hook                   # 打开（挂载）即查；指纹变了（当场改生效后）再查
    pc = _seg(cc, "function PreviewConfirm(", "// ── 批准后：每个平台一行发布状态")
    assert "const tt = useTtInfo(d, hasTt && d.can.decide, demo);" in pc
    # 不跳过时：现查到账号信息、选项没问题、勾了同意才能点（改过选项不再挡确认）
    assert "const ttReady = !ttAuto || ttSkip || (ttInfoOk && !ttProbs.length && agree);" in pc
    # YouTube 同样要确认；国内平台：B站同样要齐
    assert '<QsBtn kind="pri" onClick={approve} disabled={!!busy || !ttReady || !ytReady || !blReady}>' in pc
    assert "if (!ttReady) { if (ttHint) toast(ttHint); return; }" in pc             # 双保险：按钮外也拦
    assert 't("勾选同意 TikTok 的发布声明后才能确认发布")' in pc
    assert ('contentApi.decide(d.id, "approve", d.content_hash, "", '
            '{ ...(ttPart || {}), ...(ytPart || {}), ...(blPart || {}) })') in pc
    assert "body: { action, comment, content_hash, ...(tt || {}) }" in api
    assert ('export type ContentTikTokDecide = Partial<Pick<_CS["DecideBody"], "tiktok" | "tiktok_consent" | "tiktok_skip" | "bilibili" | "bilibili_consent">>;'
            in api)
    assert "tiktok_skip: boolean;" in _read("api-types.gen.ts")                    # OpenAPI 产物已随后端再生成
    # 409（tt_rebind「确认时内容刚被别人改动过…」/ 按新选项算出的问题 / 内容改过）：原文给人看 + 重新拉草稿与账号信息
    i = pc.index("if (e?.status === 409) {")
    seg = pc[i:i + 300]
    assert 'const msg = td(e?.detail || "") || t("内容在提交后被改过，请让同事重新提交");' in seg
    assert "toast(msg); setTtErr(msg); reload(); tt.reload();" in seg
    assert "{!!ttErr && <span className=\"qs-row-why\">{ttErr}</span>}" in pc       # 留在确认按钮上方，不只一闪而过
    box = _seg(cc, "function TtConfirmBox(", "// ── 素材：拖放/点选上传")
    # 发到哪个账号（昵称 + @用户名）/ 处理需要几分钟 / 美国账号说明 / 发布声明 + 链接 + 同意勾选（改了选项照样可勾）
    for k in ("acct.display_name", "@{acct.username}", "info.processing_note", "info.us_note", "td(ttDecl(o))",
              "openExt(links.music_usage)", 't("我已阅读并同意上面的 TikTok 发布声明")',
              '<input type="checkbox" checked={agree} disabled={!editable}'):
        assert k in box, k
    # 不是老板：只读、不现查
    assert "if (!d.can.decide) {" in box


def test_当场改当场生效_直接decide带改后选项_没有重新提交路径() -> None:
    """改了选项不用重新提交，确认发布直接带改后的选项 + tiktok_consent:true。"""
    cc = _read("ContentCenter.tsx")
    pc = _seg(cc, "function PreviewConfirm(", "// ── 批准后：每个平台一行发布状态")
    assert "const ttPart = !ttAuto ? undefined : ttSkip ? { tiktok_skip: true } : { tiktok: normTt(ttO), tiktok_consent: true };" in pc
    # 重新提交路径整个删掉：不再 PUT 选项、不再从确认面板提交审批、不再有那句确认框/按钮
    for k in ("resubmit", "contentApi.update(", "contentApi.submit(", "保存选项并重新提交", "原审批单自动撤回", "已按新选项重新提交审批"):
        assert k not in pc, k
    box = _seg(cc, "function TtConfirmBox(", "// ── 素材：拖放/点选上传")
    assert "保存选项并重新提交" not in box and "重新提交审批，然后在这里再确认一次" not in box
    # 保留「撤销调整」+ 面板里一句说明：改动会在确认发布时一起生效
    assert "{((ttDirty && !ttSkip) || ytDirty || blDirty) && <QsBtn onClick={() => {" in pc
    assert ("if (ttDirty) changeTt(savedTt); if (ytDirty) changeYt(savedYt); if (blDirty) changeBl(savedBl); }} "
            'disabled={!!busy}>{t("撤销调整")}</QsBtn>}') in pc
    assert 't("已调整 TikTok 选项：改动会在确认发布时一起生效，不用重新提交。")' in box
    # 同意的是改后的那份声明：声明随选项实时变（同一套已和后端对拍的 ttDecl），声明变了同意要重勾
    assert "const changeTt = (n: TtOpts) => { if (ttDecl(n) !== ttDecl(ttO)) setAgree(false); setTtO(n); setTtErr(\"\"); };" in pc
    assert "setO={changeTt}" in pc
    # 演示与后端同口径：当场改 → 换指纹、按改后的选项发
    assert "tiktok: demoTtView(d, ttO) }" in pc


def test_其它平台照发_跳过按钮只在现查失败时出现_带tiktok_skip() -> None:
    """已连 TikTok 但账号信息现查失败 → 「这次 TikTok 先手动发」；跳过时不要 TikTok 选项与同意。"""
    cc = _read("ContentCenter.tsx")
    pc = _seg(cc, "function PreviewConfirm(", "// ── 批准后：每个平台一行发布状态")
    assert "const ttFailed = ttAuto && d.can.decide && !tt.loading && (tt.info ? !ttInfoOk : !!tt.err);" in pc
    assert "const ttSkip = skip && ttFailed;" in pc                                # 现查成功了，跳过自动失效
    assert "{ tiktok_skip: true }" in pc
    assert pc.count("tiktok_skip: true") == 1                                    # 只有跳过分支带它，且不和选项/同意同时带
    box = _seg(cc, "function TtConfirmBox(", "// ── 素材：拖放/点选上传")
    assert 'const skipBtn = failed && editable\n    ? <QsBtn sm onClick={() => setSkip(true)}>{t("这次 TikTok 先手动发")}</QsBtn> : null;' in box
    assert box.count('t("这次 TikTok 先手动发")') == 1
    # 只挂在失败分支：请求本身失败 / 现查回来带错误 / 设置没读到；正常分支（选项+同意）不挂
    uses = [m.start() for m in re.finditer(r"\{skipBtn\}", box)]
    assert len(uses) == 3
    no_info = _seg(box, "  if (!info) {", "  if (!info.connected) {")
    err_blk = _seg(box, "      {e ? (", "      ) : null}")
    assert "{skipBtn}" in no_info and "{skipBtn}" in err_blk
    assert "{!e && failed ? <div className=\"qk-cc-acts\">{skipBtn}</div> : null}" in box
    # 跳过模式：不显示 TikTok 选项与同意要求，只留说明 + 撤销
    sk = _seg(box, "  if (skip) {", "  if (!d.can.decide) {")
    assert 't("这次 TikTok 不自动发，确认后可下载素材包在 TikTok App 里发")' in sk and 't("还是等 TikTok 修好")' in sk
    assert "setSkip(false)" in sk and "TtOptions" not in sk and "agree" not in sk
    # 发布区：tt_skipped=待手动（下载素材包·按 can 走），并显示后端给的下一步
    assert 'tt_skipped: "manual_pack"' in cc
    assert '{(st === "failed" || (st === "manual" && x.kind)) && x.next ? <div className="qs-row-desc">{td(x.next)}</div> : null}' in cc
    # 演示：跳过=TikTok 一行 tt_skipped，其它已连平台照常发布中
    assert 'kind: "tt_skipped", error: "老板这次选择 TikTok 手动发布"' in pc
    assert diagnose.KINDS["tt_skipped"][0] == "老板这次选择 TikTok 手动发布"


def test_政策链接与声明一致_没勾品牌合作不渲染品牌内容政策() -> None:
    """TikTok 发布规范：没勾品牌合作 → 声明只提《音乐使用确认》、只挂这一条链接；勾了品牌合作 → 声明与链接都加《品牌内容政策》。"""
    cc = _read("ContentCenter.tsx")
    decl = _seg(cc, '<div className="qk-cc-decl">', "</label>")
    assert decl.count("openExt(links.music_usage)") == 1
    assert decl.count("openExt(links.branded_content_policy)") == 1
    music = decl.index("openExt(links.music_usage)")
    gate = decl.index("{o.commercial && o.branded_content ? (")
    bc = decl.index("openExt(links.branded_content_policy)")
    assert music < gate < bc, "品牌内容政策链接必须挂在「勾了品牌合作」的条件里，音乐使用确认不受条件限制"
    assert decl[gate:].index(") : null}") > decl[gate:].index("openExt(links.branded_content_policy)")
    # 门控条件与声明文字同一口径（ttDecl：commercial && branded_content → 品牌内容政策 + 音乐使用确认）
    assert "const ttDecl = (o: TtOpts | null): string => (o?.commercial && o?.branded_content ? TT_TXT.decl_branded : TT_TXT.decl_music);" in cc
    assert "《品牌内容政策》" in ptt.MSG["decl_branded"] and "《品牌内容政策》" not in ptt.MSG["decl_music"]
    # 整个前端只有这一处渲染品牌内容政策链接（草稿编辑里不挂政策链接）
    assert cc.count("links.branded_content_policy)") == 1


# ── ④ 片尾品牌卡 ──────────────────────────────────────────────────────────────
def test_片尾品牌卡_提前说明_确定性按钮_选TikTok生成不加() -> None:
    cc = _read("ContentCenter.tsx")
    rc = _seg(cc, "function RenderCard(", "// ── 发布前检查")
    assert 'const ttOn = f.channels.includes("tiktok");' in rc
    assert "if (ttOn) body.end_card = null;" in rc                                 # 显式 null = 不要片尾卡
    assert "{ttOn && hasVideo && !!spec.end_card && (" in rc
    assert 't("这条成片带片尾品牌卡，不能发到 TikTok")' in rc
    assert "TikTok 发布规范不允许在发到 TikTok 的内容里加品牌名、标志、水印或其他推广标识" in rc   # 一句人话 + 规范原因
    assert '<QsBtn sm onClick={onDropEndCard} disabled={ecBusy || busy}>{ecBusy ? t("处理中…") : t("去掉片尾卡重新成片")}</QsBtn>' in rc
    dv = _seg(cc, "function DraftView(", "// ── 编辑：标题")
    assert "const r: any = await contentApi.render(cur.id, { end_card: null });" in dv
    assert 'confirmChange(t("去掉片尾品牌卡后会重新生成视频，继续吗？"))' in dv
    # 问题清单里那一条也带同一个按钮（审批中的内容后端不许重新成片 → 不给）
    pl = _seg(cc, "function TtProblemList(", "// 草稿编辑里的 TikTok 发布选项")
    assert "p === TT_TXT.watermark && onDropEndCard ?" in pl
    assert "onDropEndCard={canEdit && !pending ? onDropEndCard : undefined}" in cc
    # 后端认显式 null（只给要改的键·end_card: null = 不要片尾卡）
    from poc_pharma import content_api
    assert "end_card 显式传 null = 不要片尾卡" in (content_api.RenderBody.__doc__ or "")


# ── ⑤ 发布区 ──────────────────────────────────────────────────────────────────
def test_动作表覆盖全部类别_含support_每个动作都有按钮() -> None:
    cc = _read("ContentCenter.tsx")
    blk = _seg(cc, "const PUB_ACTION: Record<string, string> = {", "};\nconst MARKABLE")
    fe = dict(re.findall(r"(\w+): \"(\w+)\"", blk))
    assert fe == {k: v[2] for k, v in diagnose.KINDS.items()}, "前端动作表须与后端 KINDS 全表一致"
    nx = _seg(cc, "const nextAct = (c: string, x: ChanRes)", "const stTxt = (c: string)")
    actions = {v[2] for v in diagnose.KINDS.values()}
    for a in actions:
        assert f'a === "{a}"' in nx, f"动作 {a} 没有对应的下一步按钮"
    assert 'if (a === "support") return [t("联系服务台"), () => setHelp((h) => (h === c ? "" : c))];' in nx
    assert 'if (a === "ig_settings") a = "reauth";' in nx and 'if (a === "wa_manager") a = "check_platform";' in nx
    # TikTok 结果未知 / 还在处理 → 打开 TikTok 主页核对（确定性跳转·不经 AI）
    assert '[t("打开 TikTok 主页"), () => openExt(ttProfile(pubOf(meta, "tiktok")?.account))]' in nx
    # 复查没过：只给「回去修改」，绝不退回下载素材包
    assert 'if (x.kind === "guard_blocked") return d.can.edit ? [t("回去修改"), () => goCard("qk-cc-edit")] : null;' in nx
    assert nx.index('x.kind === "guard_blocked"') < nx.index('if (a === "manual_pack" && !d.can.share_pack)')
    pp = _seg(cc, "function PublishPanel(", "\n}\n")
    for k in ("askTeam", "run(", ".ask("):
        assert k not in pp, k
    # 联系服务台 = 固定说明（不交给 AI）
    assert 't("这一项需要服务台处理：请联系服务台，并提供下面的错误码。")' in pp


def test_note_warn显示_按钮只看can() -> None:
    cc = _read("ContentCenter.tsx")
    pp = _seg(cc, "function PublishPanel(", "\n}\n")
    assert '{x.note ? <div className="qs-row-desc">{td(x.note)}</div> : null}' in pp
    assert '{x.warn ? <div className="qs-row-desc" style={{ color: "#a16207" }}>{td(x.warn)}</div> : null}' in pp
    assert "{d.can.share_pack && (" in pp and "{d.can.mark_published && !!manualLeft.length && (" in pp
    # 副标题里「也可以下载素材包」也跟 can 走（复查没过时不许下载）
    assert 'd.can.share_pack ? t("自动发布没有成功：原因和下一步见下方，也可以下载素材包手动发")' in pp
    assert 'guardBad ? t("发布前复查没有通过，请修改内容后重新提交")' in pp
    # 演示收尾与后端同款：TikTok 发成功带「几分钟处理」，一稿多发带提醒
    fin = _seg(cc, "function demoFinish(", "\n}\n")
    assert 'c === "tiktok" ? { note: TT_TXT.note_processing, ...(d.channels.length > 1 ? { warn: TT_TXT.warn_multi } : {}) }' in fin


# ── ⑥ 两壳 / 三语 / 演示 / 口径 ────────────────────────────────────────────────
def test_三语齐全_词典无重复键() -> None:
    en, ms = _keys("i18n_en.ts"), _keys("i18n_ms.ts")
    cjk = re.compile(r"[一-鿿　-〿＀-￯]")
    want: set[str] = set()
    for f in ("ContentCenter.tsx", "ChannelConnect.tsx"):
        s = _read(f)
        for rx in (r'(?<![\w.])t\("((?:[^"\\]|\\.)*)"\)', r'(?<![\w.])tf\("((?:[^"\\]|\\.)*)"',
                   r'(?<![\w.])td\("((?:[^"\\]|\\.)*)"\)'):
            want |= {json.loads(f'"{m.group(1)}"') for m in re.finditer(rx, s)}
    cc = _read("ContentCenter.tsx")
    want |= set(_ts_obj(cc, "const TT_TXT = {").values()) | set(_ts_obj(cc, "const TT_INTER").values())
    want |= set(_ts_obj(cc, "const TT_PRIV_ZH").values())
    w = _read("ChannelConnect.tsx")
    want |= set(re.findall(r'"([^"]*[一-鿿][^"]*)"', _seg(w, "const PUB_NEEDS", "};")))
    # 演示数据里会经 td() 显示的后端原话（TikTok 区域被拒 / 检查项）
    want |= {"平台拒绝了本机所在网络地区的请求", "请联系服务台", "账号发帖设置", "经服务商中心临时中转",
             "授权已失效或已被撤销", "可能是改过账号密码、在平台上移除了本应用的授权，或授权已过期。请重新授权",
             "老板这次选择 TikTok 手动发布", "请下载素材包，在 TikTok App 里发布；发完回来点「标记已发布」",
             "确认时内容刚被别人改动过，请刷新预览后再确认"}
    miss = sorted(k for k in want if cjk.search(k) and (k not in en or k not in ms))
    assert not miss, "缺译：\n" + "\n".join(miss)
    for name in ("i18n_en.ts", "i18n_ms.ts"):
        ks = [json.loads(m.group(1)) for m in re.finditer(r'^\s*("(?:[^"\\]|\\.)*")\s*:\s*"', _read(name), re.M)]
        dup = [k for k, n in collections.Counter(ks).items() if n > 1]
        assert not dup, (name, dup[:5])


def test_演示_能走完确认全流程_数据中性() -> None:
    cc = _read("ContentCenter.tsx")
    seg = _seg(cc, "function demoDrafts()", "// 演示态「检查」")
    # 待确认稿：多发 TikTok，可见范围还没人选（老板在确认面板里选 → 保存并重新提交 → 勾同意 → 确认 → 发布中 → 已发布）
    d104 = _seg(seg, "{ id: 104,", "{ id: 107,")
    assert '"tiktok"]' in d104 and "tiktok: { options: { ...TT_DEFAULTS }, problems: [TT_TXT.privacy_missing]" in d104
    assert "can: _can({ decide: true })" in d104
    # 片尾卡提醒（还在写的 TikTok 短视频）/ 区域被拒（联系服务台）
    d106 = _seg(seg, "{ id: 106,", "{ id: 103,")
    assert 'end_card: { title: "Demo Store", subtitle: "" }' in d106 and "problems: [TT_TXT.watermark]" in d106
    assert 'kind: "region_blocked", code: "41000"' in seg
    pc = _seg(cc, "function PreviewConfirm(", "// ── 批准后：每个平台一行发布状态")
    assert "if (demo) {" in pc and "contentApi.decide" in pc                           # 演示走本地模拟·真环境才发请求
    # 第二条待确认稿：TikTok 账号信息现查失败（授权失效）→ 这次 TikTok 先手动发、Facebook 主页照常
    d107 = _seg(seg, "{ id: 107,", "{ id: 106,")
    assert 'status: "pending"' in d107 and '"facebook", "tiktok"]' in d107
    assert "const DEMO_TT_FAIL = new Set([107]);" in cc and 'kind: "token_invalid", title: "授权已失效或已被撤销"' in cc
    bad = re.compile(r"药|处方|医院|诊所|Apple|Nike|Starbucks|星巴克|华为|小米|Lucia|Lucia|Claude|Anthropic", re.I)
    assert not bad.search(seg), bad.search(seg)
    assert "https://example.com/" in seg
