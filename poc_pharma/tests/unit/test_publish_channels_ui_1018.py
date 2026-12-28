"""前端（Facebook 主页 / Instagram / Threads 自动发布）行为锁。

静态锁 + node 原生跑 systemReport.ts 对拍（不跑浏览器、不调后端）：
① 系统状态「发布渠道」区：两壳（ModuleDetail / LiquidModules）系统状态卡片版段逐字节一致、都接了；系统上线页同一张卡；
   计数与列表同一个 summarize()（连接异常=需要处理）；健康报告多一组「发布渠道」。
② 未开放 = 「即将开放」胶囊 + 原因人话（去掉后端前缀「即将开放：」），不给连接按钮；向导说明一步同样如实。
③ 「去连接 / 检查连接 / 重新连接」= 确定性打开发布渠道向导（openPublishConnect），绝不交给 AI；
   向导复用消息渠道那套结构（阶段/轮询/选主页/自检/断开），发布渠道走 /api/dashboard/channels/publish/* 端点。
④ 发布区：失败类别 → 下一步动作与后端 channels/diagnose.KINDS 第三列逐项一致；edit/manual_pack/check_platform/platform_app
   各有按钮；失败的平台也能「标记已发布」（与后端 _MARKABLE 一致）；全部失败（failed）也显示发布区。
⑤ 发布中每 5 秒问一次最新状态，离开页面（组件卸载）即停、后台标签页跳过。
⑥ 三语：新界面文字英文/马来语都有；演示数据中性（一个已连接 + 两个即将开放；一条部分已发布）。
"""
from __future__ import annotations

import json
import pathlib
import re
import shutil
import subprocess

import pytest

from poc_pharma.channels import diagnose

ROOT = pathlib.Path(__file__).resolve().parents[3]
FE = ROOT / "frontend" / "src"


def _read(name: str) -> str:
    return (FE / name).read_text(encoding="utf-8")


def _keys(name: str) -> set[str]:
    out: set[str] = set()
    for m in re.finditer(r'("(?:[^"\\]|\\.)*")\s*:\s*"', _read(name)):
        try:
            out.add(json.loads(m.group(1)))
        except ValueError:
            pass
    return out


def _seg(src: str, start: str, end: str) -> str:
    return src[src.index(start):src.index(end)]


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


SYS_START, SYS_END = "// ── 系统状态卡片版（", "// ── 系统状态卡片版 结束 ──"


# ── ① 系统状态「发布渠道」区：两壳都在 ─────────────────────────────────────────
def test_系统上线页与健康报告也列发布渠道_同一份数据() -> None:
    la = _read("LiquidApp.tsx")
    case = la[la.index('      case "系统上线": {'):la.index("      default: {\n        const fontNow")]
    assert "useApiData<any>(api.publishConnectOptions, DEMO_PUBLISH)" in la
    assert "allRows({ checks: glChecks, gates: lgates?.gates, st: st0, overseas, online: onlineNow, publish, connections })" in case
    assert "api.publishConnectOptions().catch(() => null)" in case and "if (p0) putPubs(p0);" in case   # 重新检查也重拉
    assert '<PublishChannelsCard rows={reportRows.filter((r) => r.group === "publish")}' in case
    assert 'r.group === "publish" && (PUBLISH_KEYS as readonly string[]).includes(k) && !r.soon' in case  # 健康报告动作=向导
    assert 'openPublishConnect(k as PublishKey, { demo, onChange:' in case
    # instagram 两边都有：消息渠道动作只认 channel 组，不会把发布行当成私信连接
    assert '(OVERSEAS_KEYS as readonly string[]).includes(k) && r.group === "channel"' in case
    hr = _read("HealthReportModal.tsx")
    assert '["publish", "发布渠道"]' in hr and 'r.soon ? "即将开放"' in hr
    api = _read("api.ts")
    for ep in ('"/api/dashboard/channels/publish"', "/api/dashboard/channels/publish/${encodeURIComponent(key)}/start",
               "/progress", "/choose", "/selftest", "/disconnect"):
        assert ep in api, ep


# ── ② 未开放：即将开放 + 原因人话（node 原生跑 .ts 对拍）────────────────────────────
@pytest.mark.skipif(not _node_ok(), reason="需要 node ≥22.6（原生跑 .ts）")
def test_publishRows状态与计数(tmp_path) -> None:
    script = tmp_path / "pub.mjs"
    script.write_text(
        f'import * as R from {json.dumps(str(FE / "systemReport.ts"))};\n'
        r'''
const out = {};
out.demo = R.publishRows(R.DEMO_PUBLISH.platforms).map((r) => [r.channel, r.state, r.detail, r.reason, !!r.soon, r.account || ""]);
out.loading = R.publishRows(undefined).map((r) => r.state);
out.oldBackend = R.publishRows(null).map((r) => `${r.state}:${r.detail}`);
const broken = [{ key: "facebook", available: true, coming_soon: false, connection: { label: "Shop A", status: "error" },
  auto: { state: "not_connected", reason: "授权已失效或已被撤销" } },
  { key: "instagram", available: false, coming_soon: false, unavailable_reason: "本机没有连接服务商中心，暂时不能连接自动发布", connection: null },
  { key: "threads", available: true, coming_soon: false, connection: null }];
const rows = R.publishRows(broken);
out.broken = rows.map((r) => `${r.state}|${r.detail}|${r.reason}`);
out.badCount = R.summarize(rows).bad;
const all = R.allRows({ checks: [], gates: [], st: R.DEMO_SYSTEM_STATUS, overseas: [], online: true, publish: broken });
out.allPub = all.filter((r) => r.group === "publish").length;
out.noKey = R.allRows({ checks: [], gates: [], st: R.DEMO_SYSTEM_STATUS, overseas: [], online: true }).filter((r) => r.group === "publish").length;
out.ids = all.map((r) => r.id);
console.log(JSON.stringify(out));
''', encoding="utf-8")
    r = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr[-800:]
    o = json.loads(r.stdout.strip().splitlines()[-1])
    # 演示：Facebook 主页已连接 + 两个即将开放（原因去掉「即将开放：」前缀，胶囊另写）+ TikTok 已连接（四家）
    assert o["demo"][0] == ["facebook", "ok", "已连接", "", False, "Demo Store"]
    for row in o["demo"][1:3]:
        assert row[1:5] == ["off", "即将开放", "服务商正在完成平台审核", True]
    assert o["demo"][3] == ["tiktok", "ok", "已连接", "", False, "@demo.store"]
    assert o["demo"][4] == ["youtube", "ok", "已连接", "", False, "Demo Store"]       # 五家
    # 国内平台：B站已连接 / 快手即将开放 / 公众号与企业微信客户朋友圈未连接 → 发布渠道共九家
    assert o["demo"][5] == ["bilibili", "ok", "已连接", "", False, "Demo Store"]
    assert o["demo"][6][:5] == ["kuaishou", "off", "即将开放", "服务商正在完成平台审核", True]
    assert [row[:3] for row in o["demo"][7:]] == [["wechat_mp", "off", "未连接"], ["wecom_moments", "off", "未连接"]]
    assert o["loading"] == ["wait"] * 9, "加载中=检测中，不谎报"
    assert o["oldBackend"] == ["off:未连接"] * 9, "旧后端/非老板拿不到=未连接，不谎报接通"
    assert o["broken"] == ["bad|连接异常|授权已失效或已被撤销", "off|暂不可用|本机没有连接服务商中心，暂时不能连接自动发布",
                           "off|未连接|", "off|未连接|", "off|未连接|", "off|未连接|", "off|未连接|", "off|未连接|", "off|未连接|"]
    assert o["badCount"] == 1, "只有「已连接但授权失效」算需要处理；即将开放/未连接是可选"
    assert o["allPub"] == 9 and o["noKey"] == 0, "旧调用方不传 publish 时不多出行"
    assert len(o["ids"]) == len(set(o["ids"])), "instagram 两组共存时 id 不能撞（channel:/publish: 前缀）"


def test_即将开放只显示胶囊与原因_不给连接按钮() -> None:
    card = _seg(_read("ModuleDetail.tsx"), "export function PublishChannelsCard(", "// 智能判断引擎（原「快速判断」")
    i = card.index("const act = (r: ReportRow): any => {")
    act = card[i:card.index("};", i)]
    assert 'if (r.soon) return <QsPill tone="off">{t("即将开放")}</QsPill>;' in act
    assert act.index("r.soon") < act.index('icon="plug"'), "即将开放必须先于「连接」按钮判断"
    assert 'if (r.detail === "暂不可用") return null;' in act
    cc = _read("ChannelConnect.tsx")
    assert 'replace(/^即将开放[:：]\\s*/, "")' in cc and 't("开放前，内容中心照常可用：发布时下载素材包手动发。")' in cc
    assert '<Btn kind="threads" full onClick={startMeta} disabled={!avail || busy}>' in cc   # 未开放按钮禁用
    rep = _read("systemReport.ts")
    assert 'replace(/^即将开放[:：]\\s*/, "")' in rep


# ── ③ 去连接 = 确定性打开向导；向导复用同一结构、走发布端点 ─────────────────────────────
def test_去连接是确定性跳转_向导复用结构() -> None:
    cc = _read("ContentCenter.tsx")
    assert 'import { openPublishConnect, type PublishKey } from "./ChannelConnect";' in cc
    note = _seg(cc, "function PubNote(", "// 演示：发布中的平台几秒后")
    assert '<QsLink onClick={() => openPublishConnect(k as PublishKey, { demo, onClose: onChanged })}>{t("去连接")}</QsLink>' in note
    assert "run(" not in note and "askTeam" not in note and "ask(" not in note
    assert "askTeam" not in cc                                                   # 内容中心整页没有转交 AI 的导航
    assert '(k === "douyin" || k === "xiaohongshu" ? t("发布时在手机 App 里点发布")' in cc
    assert ': pubOf(meta, k) ? <PubNote k={k} p={pubOf(meta, k) as PubState} demo={demo} onChanged={onMetaChange} />' in cc
    assert "}, [demo, metaGen]);" in cc                                          # 连接完回来重拉 meta
    w = _read("ChannelConnect.tsx")
    assert "export function openPublishConnect(platform: PublishKey" in w
    assert '<PublishConnectModal platform={platform}' in w and 'host.setAttribute("data-qk-publish-connect", platform);' in w
    assert '<ConnectWizard mode="dm" ch={channel}' in w and '<ConnectWizard mode="pub" ch={platform}' in w
    pub_ops = _seg(w, "const PUB_OPS: Ops = {", "// 演示模式（没连后端）")
    for fn in ("publishConnectOptions", "publishConnectStart", "publishConnectProgress", "publishConnectChoose",
               "publishSelftest", "publishDisconnect"):
        assert f"api.{fn}(" in pub_ops, fn
    dm_ops = _seg(w, "const DM_OPS: Ops = {", "const PUB_OPS: Ops = {")
    assert "api.channelConnectStart(" in dm_ops and "publish" not in dm_ops      # 消息渠道仍走原端点
    # 同一套阶段与轮询（2 秒一问）；演示模式不开任何窗口、不发请求
    assert '"loading" | "intro" | "authorizing" | "choose" | "checking" | "done" | "failed" | "connected"' in w
    assert "timer.current = window.setTimeout(poll, 2000)" in w
    assert "if (!desktop && !demo) { try { w = window.open(\"about:blank\"" in w
    assert "const ops: Ops = pub ? (demo ? DEMO_PUB_OPS : PUB_OPS) : DM_OPS;" in w
    assert "if (!pub && !adv) loadManual();" in w and "const advanced = !pub && (" in w   # 发布渠道没有手动填写
    # 内容中心「检查连接」：打开即做一次连通检查
    assert "if (o?.connection && checkOnOpen.current) { checkOnOpen.current = false; selftest(false); }" in w


def test_确认框压在向导之上() -> None:
    """演示截图实测：向导(100500)里点「断开连接」，确认框(原 100000)被盖住点不到。"""
    z_wiz = int(re.search(r"zIndex: (\d+), display: \"flex\", alignItems: \"center\", justifyContent: \"center\",\n\s*padding: 24, background: \"rgba\(20,18,30,.28\)\", fontFamily: FONT",
                          _read("ChannelConnect.tsx")).group(1))
    z_cfm = int(re.search(r"position: \"fixed\", inset: 0, zIndex: (\d+)", _read("confirm.tsx")).group(1))
    assert z_cfm > z_wiz, (z_cfm, z_wiz)


# ── ④ 发布区：诊断动作映射 / 失败可标记 / failed 也显示 ─────────────────────────────
def test_发布区诊断动作与后端固定表逐项一致() -> None:
    cc = _read("ContentCenter.tsx")
    blk = _seg(cc, "const PUB_ACTION: Record<string, string> = {", "};\nconst MARKABLE")
    fe = dict(re.findall(r"(\w+): \"(\w+)\"", blk))
    for kind in diagnose.PUBLISH_KINDS:
        assert fe.get(kind) == diagnose.KINDS[kind][2], f"{kind}: 前端 {fe.get(kind)} ≠ 后端 {diagnose.KINDS[kind][2]}"
    for kind in ("token_invalid", "permission_missing", "rate_limited", "network", "other"):   # publish_kind 也会给的通用类
        assert fe.get(kind) == diagnose.KINDS[kind][2], kind
    nx = _seg(cc, "const nextAct = (c: string, x: ChanRes)", "const stTxt = (c: string)")
    for a, label in (("edit", "回去修改"), ("manual_pack", "下载素材包"), ("check_platform", "检查连接"),
                     ("platform_app", "在 App 里处理"), ("reauth", "重新连接"), ("resubmit", "重新提交")):
        assert f'if (a === "{a}") return [t("{label}")' in nx, a
    assert 'goCard("qk-cc-edit")' in nx and 'openConn(c, true)' in nx and "[t(\"下载素材包\"), pack]" in nx
    assert 'if (a === "edit" && !d.can.edit) a = "manual_pack";' in nx                # 已有平台发出去了=不能改→手动发
    assert 'id="qk-cc-edit"' in cc and 'id="qk-cc-check"' in cc
    assert "const act = st === \"failed\" ? nextAct(c, x) : null;" in cc
    assert "x.post_id" in cc and 't("打开帖子")' in cc and "<PxSpin />" in cc        # 已发布带帖子链接·发布中克制像素转圈


def test_失败平台可标记已发布_全部失败也显示发布区() -> None:
    from poc_pharma import content_api
    cc = _read("ContentCenter.tsx")
    m = re.search(r"const MARKABLE = new Set\(\[([^\]]+)\]\)", cc)
    fe = {json.loads(x.strip()) for x in m.group(1).split(",")}
    assert fe == set(content_api._MARKABLE)
    assert "const manualLeft = d.channels.filter((c) => MARKABLE.has((res[c] || {}).state));" in cc
    assert '{d && (PUBLISHED.has(st) || st === "failed") && <PublishPanel' in cc
    assert 'd.status === "partially_published" ? t("部分平台已发布：其余平台按下面的提示处理")' in cc


# ── ⑤ 发布中 5 秒刷新·离开页面停 ─────────────────────────────────────────────────
def test_发布中每5秒刷新_离开页面停() -> None:
    cc = _read("ContentCenter.tsx")
    i = cc.index("// 发布中：每 5 秒问一次最新状态")
    seg = cc[i:i + 1300]
    assert "const publishing = isPublishing(d);" in seg
    assert "contentApi.get(id)" in seg and "}, 5000);" in seg
    assert "window.clearInterval(iv)" in seg and "alive = false" in seg and "document.hidden" in seg
    assert "if (!d || !publishing) return;" in seg                                # 不在发布中不轮询
    assert "window.clearTimeout(tm)" in seg                                      # 演示的收尾计时也随离开清掉
    assert 'Object.values(d.results?.channels || {}).some((x) => x?.state === "publishing")' in cc


# ── ⑥ 三语 / 演示数据 ─────────────────────────────────────────────────────────
def test_新界面文字三语齐全() -> None:
    en, ms = _keys("i18n_en.ts"), _keys("i18n_ms.ts")
    cjk = re.compile(r"[一-鿿　-〿＀-￯]")
    want: set[str] = set()
    for f in ("ChannelConnect.tsx", "ContentCenter.tsx", "HealthReportModal.tsx"):
        s = _read(f)
        for rx in (r'(?<![\w.])t\("((?:[^"\\]|\\.)*)"\)', r'(?<![\w.])tf\("((?:[^"\\]|\\.)*)"'):
            want |= {json.loads(f'"{m.group(1)}"') for m in re.finditer(rx, s)}
    card = _seg(_read("ModuleDetail.tsx"), "export function PublishChannelsCard(", "// 智能判断引擎（原「快速判断」")
    want |= {json.loads(f'"{m.group(1)}"') for m in re.finditer(r'(?<![\w.])t\("((?:[^"\\]|\\.)*)"\)', card)}
    w = _read("ChannelConnect.tsx")
    for blk in ("const PUB_NAMES", "const PUB_NEEDS", "const PUB_DONE_HINT"):         # 经 t(变量) 显示的固定表
        seg = w[w.index(blk):w.index(";", w.index(blk))]
        want |= set(re.findall(r'"([^"]*[一-鿿][^"]*)"', seg))
    # 前端自己产出、经 td() 显示的原因（publishRows / 向导兜底）
    want |= {"服务商正在完成平台审核", "只有老板可以连接发布渠道", "暂不可用", "最近一次检查没有通过", "连接异常", "即将开放"}
    miss = sorted(k for k in want if cjk.search(k) and (k not in en or k not in ms))
    assert not miss, "缺译：\n" + "\n".join(miss)


def test_演示数据中性_一个已连接两个即将开放_一条部分已发布() -> None:
    rep = _read("systemReport.ts")
    demo = _seg(rep, "export const DEMO_PUBLISH = {", "export const DEMO_JUDGE")
    # TikTok 演示也是已连接；YouTube 也是；国内平台：B站已连接、快手即将开放、公众号与企业微信未连接 → 四个已连接（Facebook
    # 主页 / TikTok / YouTube / B站）+ 三个即将开放（Instagram / Threads / 快手）
    assert demo.count('coming_soon: true') == 3 and demo.count('status: "ok"') == 4
    cc = _read("ContentCenter.tsx")
    seg = _seg(cc, "function demoDrafts()", "// 演示态「检查」")
    i = seg.index('status: "partially_published"')
    d105 = seg[seg.rindex("{ id:", 0, i):seg.index("can: _can(", i)]
    assert 'facebook: { state: "published"' in d105 and 'link: "https://example.com/' in d105 and "post_id:" in d105
    # 演示稿的平台回执包在 L(…) 里（跟界面语言·中文界面原样）
    assert 'instagram: { state: "failed"' in d105 and 'error: L("图片或视频不符合平台要求' in d105 and 'kind: "media_invalid"' in d105
    bad = re.compile(r"药|处方|医院|Apple|Nike|Starbucks|星巴克|华为|小米|Lucia|Lucia|Claude|Anthropic", re.I)
    assert not bad.search(demo + d105)
    w = _read("ChannelConnect.tsx")
    dm = _seg(w, "const DEMO_PAGES: Page[] = [", "const demoChecks")
    assert "Demo Store" in dm and not bad.search(dm)
