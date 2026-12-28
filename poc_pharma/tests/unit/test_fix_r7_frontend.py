"""「前端与界面」。

能用 node 直接跑的纯逻辑（systemReport / isoNav / speakLogic / approvalView …）真跑一遍；界面接线（React 组件）按源码
锁关键几行——修复前这些断言都是红的（交接里写了反跑结果）。"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
SRC = ROOT / "frontend" / "src"


def _r(name: str) -> str:
    return (SRC / name).read_text(encoding="utf-8")


def _node(tmp_path: Path, script: str) -> list:
    node = shutil.which("node")
    if not node:
        pytest.skip("本机没有 node")
    js = tmp_path / "t.mjs"
    js.write_text(script.replace("@SRC@", SRC.as_uri()), encoding="utf-8")
    run = subprocess.run([node, str(js)], capture_output=True, text=True, timeout=60)
    assert run.returncode == 0, run.stderr[-2000:]
    return json.loads(run.stdout.strip().splitlines()[-1])


# ── 渠道试运行：渠道行与接入成功页写明「试运行中·真客户暂不回复」+ 直达「隔离与演练 › 渠道试运行」 ─────────────
_T1 = r"""
const m = await import("@SRC@/systemReport.ts");
const n = await import("@SRC@/isoNav.ts");
const rows = m.channelRows({ redis_ok: true }, [
  { key: "telegram", state: "ok", trial: { on: true } }, { key: "whatsapp", state: "ok" },
  { key: "messenger", state: "ok", trial: { on: false } }, { key: "instagram", state: "error", reason: "x", trial: { on: true } }]);
const pick = (k) => rows.find((r) => r.channel === k);
const before = [n.canGoIsolation(), n.goIsolationTab("channel")];
let went = ""; const un = n.registerPageNav((p) => { went = p; });
const after = [n.canGoIsolation(), n.goIsolationTab("channel"), went, n.takeIsolationTab(), n.takeIsolationTab()];
un();
console.log(JSON.stringify([pick("telegram"), pick("whatsapp"), pick("messenger"), pick("instagram"), before, after, n.canGoIsolation()]));
"""


def test_a8_1_channel_rows_trial_state(tmp_path: Path) -> None:
    tg, wa, ms, ig, before, after, end = _node(tmp_path, _T1)
    assert tg["state"] == "ok" and tg["trial"] is True and tg["detail"] == "试运行中 · 真客户暂不回复"
    assert wa == {"id": "channel:whatsapp", "group": "channel", "channel": "whatsapp", "name": "WhatsApp",
                  "state": "ok", "detail": "已连接", "reason": ""}             # 没有 trial 字段（旧后端）＝逐字段同原来
    assert ms["detail"] == "已连接" and "trial" not in ms
    assert ig["state"] == "bad" and "trial" not in ig                         # 连接异常照旧算「需要处理」，不被试运行盖掉
    assert before == [False, False]                                          # 没登记跳页（老版外壳 / 非老板）→ 不跳
    assert after == [True, True, "隔离与演练", "channel", None] and end is False


def test_a8_1_channels_card_and_connect_page_link() -> None:
    for f in ("ModuleDetail.tsx", "LiquidModules.tsx"):
        s = _r(f)
        assert 'import { canGoIsolation, goIsolationTab } from "./isoNav";' in s, f
        assert 'r.trial ? trialDesc(r) : td(r.detail)' in s and 'goIsolationTab("channel")' in s, f
    a = _r("ModuleDetail.tsx")
    b = _r("LiquidModules.tsx")
    seg = lambda s: s[s.index("export function ChannelsCard"):s.index("export function PublishChannelsCard")]  # noqa: E731
    assert seg(a) == seg(b)                                                   # 铁律：两壳同一段逻辑
    cc = _r("ChannelConnect.tsx")
    assert "if (alive.current) setTrialOn(x?.trial?.on === true);" in cc
    assert "{allDone && trialNote}" in cc and "{trialNote}" in cc and "if (pub || demo) return;" in cc
    assert 'onClick={() => { onClose(); goIsolationTab("channel"); }}' in cc
    iso = _r("IsolationCenter.tsx")
    assert "useState(() => pickTab(takeIsolationTab()) || TABS[0].key)" in iso and '"qk-iso-tab"' in iso
    app = _r("LiquidApp.tsx")
    assert 'useEffect(() => ((MENU_ROLES["隔离与演练"] || ["boss"]).includes(myRole) ? registerPageNav(setPage) : undefined), [myRole, setPage]);' in app


# ── 「重新试运行」先确认写清后果 + 再验身 ─────────────────────────────────────────────────────
def test_a8_2_restart_trial_confirm_and_reauth() -> None:
    p = _r("ChannelTrialPanel.tsx")
    i = p.index('if (kind === "start" && !(await uiConfirm(t("重新试运行后，真客户在这个渠道发来的消息会先不回')
    assert i < p.index("await iso.channelTrialStart(ch)")                 # 先确认、再发请求
    assert "if (!e?.cancelled) notify(" in p                                 # 再验身被取消不报错
    iso = _r("isolationApi.ts")
    assert 'channelTrialStart: (channel: string) => withReauth(() => apiReq("/api/dashboard/channel-trial", { method: "POST", body: { channel, on: true } })),' in iso
    assert "window.confirm" not in p and "confirm(" not in p.replace("uiConfirm(", "")


# ── 手机版：批 / 驳失败要说 · 会话过期回登录 · 角色读不到给重试 · 价格类单子能看明细 ──────────────
def _seg(src: str, start: str, end: str) -> str:
    i = src.index(start)
    return src[i:src.index(end, i + len(start))]


def test_a8_3_mobile_decide_failure_shown() -> None:
    m = _r("MobileApp.tsx")
    ap = _seg(m, "function MApprovals(", "function isPriceItem(")
    assert '{actErr && <div role="alert"' in ap
    assert ap.count("catch (e: any) { if (!e?.cancelled) { alertLine(setActErr, e); await load(); } }") == 2   # 普通审批 + 小应用审批
    assert "alertLine(setErr, e)" not in ap                                   # 原来写进只有整卡读失败才显示的 err＝静默


def test_a8_4_mobile_auth_expired_and_role_retry() -> None:
    m = _r("MobileApp.tsx")
    assert "useEffect(() => { setAuthExpiredHandler(() => setLogged(false)); }, []);" in m
    assert "= useMyRole(" not in m and "useMyRole }" not in m                # 原来读不到角色返回 "" → 永远载入中
    home = _seg(m, "function MobileHome(", "function MobileLogin(")
    assert ': me.st === "err" ? <QsCard><LoadFail msg={me.err} onRetry={me.retry} /></QsCard>' in home
    assert "if (!alive || e?.status === 401) return;" in m


def test_a8_9_mobile_approval_details() -> None:
    m = _r("MobileApp.tsx")
    assert 'import { PayloadView, StepsTimeline } from "./ApprovalSheets";' in m
    d = _seg(m, "function MApprovalDetail(", "function alertLine(")
    assert "await api.approvalDetail(ticket)" in d and "<PayloadView d={d?.detail} />" in d
    assert 'st === "old"' in d and "<LoadFail" in d                         # 读不到分三态，不显示成没有明细
    assert "<MApprovalDetail ticket=" in m and 't("看明细")' in m
    assert "\nexport function PayloadView({ d }: { d: any }) {" in _r("ApprovalSheets.tsx")


# ── 全局搜索的视频预览先带鉴权取成 blob 再放（照素材库） ───────────────────────────────────────────────
def test_a8_5_search_video_blob() -> None:
    u = _r("UnifiedSearch.tsx")
    assert "<video src={`${play.url}" not in u                                # 原来直接用相对路径（跨站 / file:// / 不带会话头）
    pv = _seg(u, "function SeekPreview(", "export default function UnifiedSearch(")
    assert "contentFileBlob(url).then((b) => {" in pv and "made = URL.createObjectURL(b);" in pv
    assert "return () => { alive = false; if (made) URL.revokeObjectURL(made); };" in pv
    assert "el.currentTime = Math.max(0, Math.floor(at));" in pv and "<LoadFail" in pv
    assert "<SeekPreview key={`${play.url}|${play.t}`} url={play.url} at={play.t} />" in u


# ── 开车模式只念新出现的写完的回复 · + 设备朗读只用本机声音、按界面语言挑 ────────────────────────────
_T6 = r"""
const m = await import("@SRC@/speakLogic.ts");
const out = [];
let st = null, r;
const A = [{ role: "user", text: "你好" }, { role: "ai", text: "旧回答" }];
r = m.nextAuto(st, "c1", A); st = r.state; out.push(r.speak);                                  // 打开会话：已有的不念
const B = [...A, { role: "user", text: "再问一句" }];
r = m.nextAuto(st, "c1", B); st = r.state; out.push(r.speak);                                  // 用户发一句：不重念上一条
const C = [...B, { role: "ai", text: "写到一半", tid: "x1s" }];
r = m.nextAuto(st, "c1", C); st = r.state; out.push(r.speak);                                  // 流式中间稿：不念
const D = [...B, { role: "ai", text: "", kind: "tasks", tid: "x1" }, { role: "ai", text: "写完的新回答" }];
r = m.nextAuto(st, "c1", D); st = r.state; out.push(r.speak);                                  // 写完：念新的这一条
r = m.nextAuto(st, "c1", D); st = r.state; out.push(r.speak);                                  // 没变化：不再念
const E = [{ role: "ai", text: "别的会话里的老回答" }, { role: "ai", text: "老回答二" }];
r = m.nextAuto(st, "c2", E); st = r.state; out.push(r.speak);                                  // 切会话：不念旧回答
r = m.nextAuto(st, "c2", [...E, { role: "ai", text: "c2 新回答" }]); out.push(r.speak);
const V = [{ lang: "zh-CN", localService: false, name: "在线中文" }, { lang: "en-US", localService: true, name: "Local EN" },
  { lang: "zh_TW", localService: true, name: "本机台湾" }, { lang: "id-ID", localService: true, name: "Local ID" },
  { lang: "ja-JP", localService: true, name: "Local JA" }, { lang: "en-GB", localService: true, default: true, name: "Local GB" }];
const nm = (v) => (v ? v.name : null);
out.push(nm(m.pickLocalVoice(V, m.langTag("zh"))), nm(m.pickLocalVoice(V.slice(0, 2), m.langTag("zh"))),
  nm(m.pickLocalVoice(V, m.langTag("ms"))), nm(m.pickLocalVoice(V, m.langTag("ja"))), nm(m.pickLocalVoice(V, m.langTag("en"))),
  nm(m.pickLocalVoice(V.slice(5), m.langTag("en"))), m.langTag("ko"), m.langTag("th"));
console.log(JSON.stringify(out));
"""


def test_a8_6_drive_mode_only_new_final_replies(tmp_path: Path) -> None:
    out = _node(tmp_path, _T6)
    assert out[:7] == [None, None, None, "写完的新回答", None, None, "c2 新回答"]


def test_a8_11_a4_13_local_voice_only(tmp_path: Path) -> None:
    out = _node(tmp_path, _T6)[7:]
    # 中文：在线（远程）中文声音不用 → 用本机 zh_TW；只有在线中文 + 本机英文 → 不读；马来语没有本机声音 → 不读（不拿印尼语顶）
    assert out == ["本机台湾", None, None, "Local JA", "Local EN", "Local GB", "ko-KR", "th-TH"]
    sb = _r("SpeakButton.tsx")
    assert "const v = pickLocalVoice(await deviceVoices(), langTag(getLang()));" in sb
    assert "u.voice = v;" in sb and 'return "novoice";' in sb
    assert "deviceLang()" not in sb and 'u.lang = deviceLang();' not in sb   # 原来新语言一律 zh-CN、不挑声音（浏览器默认可能是远程声音）
    assert 'r === "none" || r === "novoice"' in sb and "{t(why)}" in sb and "{t(miss)}" in sb   # 没读成要说明
    assert "useAutoSpeak(msgs, activeId);" in _r("LiquidChat.tsx")
    assert "${msgs.length}:${text.length}" not in sb


# ── 线下面谈录音中切走页签：停录音（录到的照常上传）+ 关麦克风 ──────────────────────────────────────────
def test_a8_7_meeting_recording_cleanup() -> None:
    f = _r("FaceMeetingPanel.tsx")
    cleanup = _seg(f, "useEffect(() => () => {", "}, []);")
    assert 'if (r && r.state !== "inactive")' in cleanup and "r.stop();" in cleanup
    assert "streamRef.current?.getTracks().forEach((tr) => { try { tr.stop(); } catch" in cleanup
    assert "streamRef.current = stream;" in f and "r.start(1000); recRef.current = r; setRec(r);" in f
    assert "customerRef.current.trim()" in f and "customer.trim()" not in f   # 录音开始后再填的客户名也带上
    assert "if (chunks.current.length) void upload(" in f


# ── 充值：浮层关了照查单（到账刷新余额）· 网页先开窗再填地址（不被拦、没开成如实说） ──────────────────────────
def test_a8_8_recharge_poll_outside_and_preopen() -> None:
    r = _r("Recharge.tsx")
    w = _seg(r, "function watchOrder(", "function unwatch(")
    assert "onPaid?.();" in w and "if (!w.open) toast?.(" in w and "window.setTimeout(tick, POLL_MS);" in w
    dlg = _seg(r, "function RechargeDialog(", "function OrderHistory(")
    assert "return () => { w.subs.delete(sub); w.open = false; };" in dlg       # 关浮层只退订，不停查单
    assert "return () => { stop = true; clearTimeout(tm); };" not in dlg        # 原来关浮层即停
    pay = _seg(dlg, "const pay = async () => {", "const head = (")
    i_open, i_create = pay.index('win = window.open("", "_blank")'), pay.index("await commerceApi.payCreate(")
    assert i_open < i_create                                                   # 点击当下先开窗，下单回来再填地址
    assert "win.location.href = url;" in pay and "else setOpened(false);" in pay and "win.close()" in pay
    assert 'opened ? t("已在浏览器打开支付页面，付完回到这里，几秒内自动到账。") : t("支付页面没能自动打开' in dlg
    assert "unwatch(order.order_no); setOrder(null);" in dlg


# ── 询盘：经理改派名单不再恒空 · 分配规则读失败给 LoadFail（不再整块消失） ─────────────────────────────────
def test_a8_10_inquiry_members_and_cfg_states() -> None:
    q = _r("InquiryPanel.tsx")
    assert "if (boss) { try { setCfg(await bizApi.inquiryConfig()); } catch { setCfg(null); } }" not in q   # 原来静默吞掉
    assert 'catch (e: any) { setCfg(null); setCfgSt(e?.status === 404 ? "old" : "err"); setCfgErr(loadErrMsg(e)); }' in q
    assert "const members: Member[] = Array.isArray(d?.members) ? d.members : (cfg?.members || team || []);" in q
    assert "const members: Member[] = cfg?.members || [];" not in q            # 原来只从只给老板的 config 取＝经理恒空
    assert "await api.teamOverview(1)" in q and "list?.can_assign && !Array.isArray(list?.members)" in q
    assert '{ls === "ok" && boss && !demo && cfgSt !== "ok" && (' in q and "<LoadFail msg={cfgErr}" in q


# ── 关掉「工单与帮助中心」后侧栏不再显示入口 · 侧栏说明三语齐 ──────────────────────────────────────
_T12 = r"""
const g = await import("@SRC@/supportGate.ts");
const out = [g.supportHidden("boss", { FF_SUPPORT: false }, false), g.supportHidden("boss", { FF_SUPPORT: true }, false),
  g.supportHidden("boss", null, false), g.supportHidden("sales", { FF_SUPPORT: false }, false), g.supportOffSeen()];
let hit = 0; const un = g.subscribeSupportOff(() => { hit += 1; });
g.markSupportOff(); g.markSupportOff(); un();
out.push(g.supportOffSeen(), hit, g.supportHidden("sales", null, g.supportOffSeen()));
console.log(JSON.stringify(out));
"""


def test_a8_12_support_off_hides_nav(tmp_path: Path) -> None:
    # 老板：开关明确是关才收（读不到开关表不收）；员工拿不到开关表（只给老板）→ 工单页收到「已关闭」后收起
    assert _node(tmp_path, _T12) == [True, False, False, False, False, True, 1, True]
    app = _r("LiquidApp.tsx")
    assert '&& !(it === "帮助与工单" && supportHidden(myRole, flagsData?.flags, supportSeenOff, demo ? undefined : me?.support))' in app   # 接上 me.support
    assert "useEffect(() => subscribeSupportOff(() => setSupportSeenOff(true)), []);" in app
    assert "{ setOff(String(e?.detail || \"\")); markSupportOff(); }" in _r("SupportPage.tsx")


def test_a8_14_nav_desc_translated() -> None:
    import sys
    sys.path.insert(0, str(Path(__file__).parent))
    from test_i18n_coverage_1013 import _keys
    en, ms = _keys("i18n_en.ts"), _keys("i18n_ms.ts")
    app = _r("LiquidApp.tsx")
    seg = _seg(app, "const NAV_DESC", "\n  };")
    vals = re.findall(r'"([^"]*[一-鿿][^"]*)"', seg)
    assert "常见问题、操作视频，以及提给服务方的工单" in vals and len(vals) > 30
    assert [v for v in vals if v not in en or v not in ms] == []


# ── 开关中文名补齐 · 短信 / 邮件「在设置里打开」改成真实入口（对话里开） ────────────────────────────────────
def test_a8_13_flag_names_and_sms_email_entry() -> None:
    from poc_pharma import sys_actions_api as sa
    from poc_pharma.shared import runtime_flags as rf
    g = _r("GoalsPanel.tsx")
    body = _seg(g, "const FLAG_CN: Record<string, string> = {", "\n};")
    have = set(re.findall(r"(FF_[A-Z0-9_]+):", body))
    miss = [f for f in rf.TOGGLEABLE if not f.startswith("FF_JEV_") and f not in have]
    assert miss == [], f"配置来源面板会显示「其它开关」：{miss}"
    # 与对话里改开关的叫法一致（同一个键两边名字一样）
    names = dict(re.findall(r'(FF_[A-Z0-9_]+): "([^"]+)"', body))
    for cn, key in sa.FLAG_NAMES.items():
        if key in ("FF_SMS", "FF_EMAIL_CHANNEL", "FF_THINKING", "FF_WEB_LOOKUP", "FF_COMPUTE_IM"):
            assert names.get(key) == cn, (key, cn)
    assert sa.FLAG_NAMES["短信渠道"] == "FF_SMS" and sa.FLAG_NAMES["邮件通道"] == "FF_EMAIL_CHANNEL"
    assert "FF_SMS" in rf.TOGGLEABLE and "FF_EMAIL_CHANNEL" in rf.TOGGLEABLE
    sms = _r("SmsPanel.tsx")
    assert "请先在设置里打开" not in sms and "说「打开短信渠道」" in sms
    em = _r("EmailInbox.tsx")
    assert "td(emailWhy(st.unavailable_reason))" in em and "说「打开邮件通道」" in em


# ── 真后端回空 ≠ 演示模式 · 月报统计不到的列显示「—」不当 0 ────────────────────────────────────────────
_T16 = r"""
const v = await import("@SRC@/aiReportView.ts");
const r = { corrected: 3, reviewer_fixed: 2, done: 10, failed: 1, handoff: 4, points: 500 };
console.log(JSON.stringify([
  v.cellText(r, "corrected", []), v.cellText(r, "corrected", ["approvals", "reviewer_fixed"]),
  v.cellText(r, "failed", ["done"]), v.cellText(r, "handoff", ["done"]), v.cellText(r, "approvals", []),
  v.pointsTotalText({ points: 0 }, ["points"]), v.pointsTotalText({ points: 1200 }, []), v.pointsTotalText({ points: null }, []),
  v.pointsTotalText({ points: 7 }, ["points_total"])]));
"""


def test_a8_16_ai_report_dash_not_zero(tmp_path: Path) -> None:
    out = _node(tmp_path, _T16)
    assert out == ["5", "—", "—", "4", "0", "—", "1,200", "—", "—"]
    a = _r("AiReport.tsx")
    assert "<QsStat value={cell(tot, \"corrected\")} label={t(\"被纠正\")} />" in a
    assert "Number((tot.corrected || 0) + (tot.reviewer_fixed || 0))" not in a   # 原来审查员改稿那一路读不到也加总
    assert "const ptsTxt = pointsTotalText(tot, un);" in a


def test_a8_16_empty_backend_not_demo() -> None:
    z = _r("ZonesCard.tsx")
    assert '{demo ? t("演示模式下不显示隔离区状态") : t("服务端这次没有返回任何隔离区的状态")}' in z
    e = _r("EcomKefu.tsx")
    assert '{demo ? t("演示模式不显示平台规则") : t("服务端这次没有返回任何电商平台")}' in e


# ── a8 末尾小毛病：uploadForm 不处理 401 · docApi 的 402 不弹停用全屏 · downloadAuthed 401 不回登录页 ──────────────────
