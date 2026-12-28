# ruff: noqa: N802
"""系统页第三版（八句话）行为锁。

① 唯一检查数据源：就绪检查 ∪ 上线三道闸按稳定 id 去重——同一 id 只出现一次、计数=列表长度；页顶/系统状态卡/系统上线页/
   健康报告全用 summarize()。
② 合规文档确定性：不再丢给 AI；内容=静态可核对事实，数据出境如实标「待法务确认」，不露内部词。
③ 渠道补 WhatsApp / Messenger / Instagram / Telegram，读 channels 健康端点；海外渠道「连接」= openChannelConnect。
④ 打开微信/企业微信：网页端不再 location.href 触发浏览器协议询问框；桌面端才走 openExternal。
⑤ 智能判断引擎
⑥ 三语 i18n：新界面文案 EN/MS 都有、无重复键；减少动效偏好全部静止。
"""
from __future__ import annotations

import json
import pathlib
import re
import shutil
import subprocess

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[3]
FE = ROOT / "frontend" / "src"


def _read(name: str) -> str:
    return (FE / name).read_text(encoding="utf-8")


def _code(name: str) -> str:
    """去掉整行 // 注释（只锁真正跑的代码）。"""
    return "\n".join(ln for ln in _read(name).splitlines() if not ln.lstrip().startswith("//"))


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


# ── ① 唯一检查数据源（node 原生跑 .ts 对拍）──────────────────────────────────────────
@pytest.mark.skipif(not _node_ok(), reason="需要 node ≥22.6（原生跑 .ts）")
def test_checklist_dedup_and_count_equals_list(tmp_path):
    script = tmp_path / "chk.mjs"
    script.write_text(
        f'import * as R from {json.dumps(str(FE / "systemReport.ts"))};\n'
        r'''
const out = {};
// Boss 场景：就绪检查里 资料处理/价格红线/自测 三项没过 + 三道闸同样三项没过（旧前端=列 6 条、报 3 项）
const checks = [
  { key: "kb", label: "知识库已建（有可检索资料）", ok: true, detail: "12 片" },
  { key: "redline", label: "价格红线已核对", ok: false, detail: "4 个品类不在价格红线内" },
  { key: "files", label: "上传的资料全部处理完", ok: false, detail: "2 份读不出字" },
  { key: "selftest", label: "知识库自测通过", ok: false, detail: "未命中 3 题" },
  { key: "jinnang", label: "公司口径已配", ok: false, detail: "填公司介绍" },
];
const gates = [
  { key: "files", pass: false, reason: "2 份资料读不出字" },
  { key: "redline", pass: false, reason: "4 个品类未核对" },
  { key: "selftest", pass: false, reason: "自测未满分" },
];
const rows = R.launchRows(checks, gates);
out.ids = rows.map((r) => r.id);
out.bad = R.summarize(rows).bad;
out.badList = rows.filter((r) => r.state === "bad").length;
out.required = rows.filter((r) => r.required).map((r) => r.id);
out.reasonRedline = rows.find((r) => r.id === "launch:redline").reason;
// 两边状态不一致（闸过了、检查没过）→ 宁严勿宽：算没过
out.strict = R.launchRows([{ key: "redline", ok: false, detail: "x" }], [{ key: "redline", pass: true }])[0].state;
// 旧后端：检查项没有 key → 按中文标签认（「知识库自测」不能被认成「知识库」）
out.legacy = R.launchRows([{ label: "知识库自测通过（未命中已处理）", ok: true }, { label: "知识库已就绪", ok: true }], null).map((r) => r.id);
// 全量：上线检查 + 服务 + 渠道，id 全站唯一；计数=列表
const all = R.allRows({ checks: R.DEMO_GO_LIVE.checks, gates: R.DEMO_LAUNCH_GATES.gates, st: R.DEMO_SYSTEM_STATUS,
  overseas: [{ key: "whatsapp", state: "ok" }, { key: "telegram", state: "error", reason: "令牌失效" }], online: true });
out.allIds = all.map((r) => r.id);
out.allBad = R.summarize(all).bad;
out.allBadList = all.filter((r) => r.state === "bad").map((r) => r.id);
out.channels = all.filter((r) => r.group === "channel").map((r) => `${r.channel}:${r.state}`);
out.loading = R.channelRows({}, undefined).map((r) => r.state);
out.oldBackend = R.channelRows({ redis_ok: true }, null).filter((r) => ["whatsapp","messenger","instagram","telegram"].includes(r.channel)).map((r) => r.state);
out.svcUnknown = R.serviceRows({}).map((r) => r.state);
console.log(JSON.stringify(out));
''', encoding="utf-8")
    r = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr[-800:]
    o = json.loads(r.stdout.strip().splitlines()[-1])
    assert len(o["ids"]) == len(set(o["ids"])), "同一检查项出现两次"
    assert o["ids"] == ["launch:kb", "launch:jinnang", "launch:redline", "launch:files", "launch:selftest"]
    assert o["bad"] == o["badList"] == 4, "计数与列表不一致（Boss：说 3 项、看着 5 项）"
    assert set(o["required"]) == {"launch:files", "launch:redline", "launch:selftest"}
    assert o["reasonRedline"] == "4 个品类未核对", "原因应优先取三道闸（更具体）"
    assert o["strict"] == "bad"
    assert o["legacy"] == ["launch:kb", "launch:selftest"]
    assert len(o["allIds"]) == len(set(o["allIds"])), "全站检查行 id 重复"
    assert o["allBad"] == len(o["allBadList"])
    assert set(o["allBadList"]) == {"launch:redline", "channel:telegram"}
    for k in ("whatsapp:ok", "messenger:off", "instagram:off", "telegram:bad", "workbuddy:na"):
        assert k in o["channels"]
    # 加载中：飞书/企微/微信 + 海外四个 + 新五个（钉钉 / LINE / Zalo / Slack / Teams）=检测中；网页客服按上线态；WorkBuddy
    # 恒中性（无状态信号）
    assert o["loading"].count("wait") == 12 and "ok" not in o["loading"] and "bad" not in o["loading"], "加载中要显示检测中，不谎报"
    assert o["oldBackend"] == ["off"] * 4, "旧后端没有渠道端点 → 未连接（不谎报接通）"
    assert o["svcUnknown"] == ["wait", "wait"]


# ── ② 合规文档确定性 ─────────────────────────────────────────────────────────────
def test_view_buttons_not_thrown_to_ai_approvals():
    """全站复扫：经营概览「历史记录」与点审批单一行=查看已有数据，原来交给 AI 现编 → 确定性直显。"""
    la = _read("LiquidApp.tsx")
    assert "把最近的审批记录汇总给我" not in la and "的详情讲给我听" not in la
    assert "openApprovalHistory(demo)" in la and "openApprovalDetail(it)" in la
    sh = _code("ApprovalSheets.tsx")
    assert "api.approvalsList(1)" in sh and "askTeam" not in sh and "run(" not in sh


# ── ③ 渠道：海外四个 + 同等按钮 ─────────────────────────────────────────────────────
def test_overseas_channels_listed_with_connect_buttons():
    rep = _read("systemReport.ts")
    for k in ("whatsapp", "messenger", "instagram", "telegram"):
        assert f'"{k}"' in rep
    md = _read("LiquidModules.tsx")
    card = md[md.index("export function ChannelsCard"):md.index("// 智能判断引擎（原「快速判断」")]
    assert "openChannelConnect(k" in card and 't("连接")' in card and 't("设置")' in card
    assert "怎么开通" not in card, "海外渠道只剩文字链「怎么开通」——要有同等的「连接」按钮"
    la = _read("LiquidApp.tsx")
    assert "useApiData<any>(api.channels" in la, "系统上线页没读渠道健康端点"
    assert "<ChannelsCard rows={chRows}" in la


# ── ④ 打开微信/企业微信不触发浏览器协议询问框 ─────────────────────────────────────────
def test_open_wechat_no_browser_protocol_prompt_on_web():
    for f in ("LiquidApp.tsx", "LiquidModules.tsx", "ModuleDetail.tsx", "ImOpen.tsx"):
        src = _read(f)
        assert not re.search(r"location\.href\s*=\s*scheme", src), f"{f} 仍用 location.href 触发自定义协议"
        assert 'location.href = "weixin' not in src and 'location.href = "wxwork' not in src
    im = _read("ImOpen.tsx")
    fn = im[im.index("export function openImApp"):]
    fn = fn[:fn.index("\n}\n")]
    assert "dk?.openExternal" in fn, "桌面端要走 shell.openExternal"
    assert "mountOverlay" in fn, "网页端要弹说明浮层"
    assert "在手机微信里找到 Lucia 助手即可直接对话" in im


# ── ⑤ 智能判断引擎 ─────────────────────────────────────────────────────────
def test_judge_engine_master_switch_and_renamed():
    md = _read("LiquidModules.tsx")
    seg = md[md.index("function JudgeBlock()"):md.index("function SystemDetail()")]
    assert 'api.setFlag("FF_JEV", next)' in seg, "总开关要能关"
    assert 'api.setFlag("FF_JEV_" + k.toUpperCase(), next)' in seg
    assert "JUDGE_ENGINE_NAME" in seg and 't("快速判断")' not in seg


# ── ⑥ i18n 三语 + 动效偏好 ───────────────────────────────────────────────────────
def _dict_keys(fname: str) -> list[str]:
    """词典所有键（含一行多个键的老写法——那种行最容易藏重复键·实踩 TS1117）。"""
    out = []
    for line in _read(fname).splitlines():
        if line.lstrip().startswith("//"):
            continue
        for m in re.finditer(r'("(?:[^"\\]|\\.)*")\s*:\s*"', line):
            try:
                out.append(json.loads(m.group(1)))
            except ValueError:
                pass
    return out


def test_motion_respects_reduced_motion_and_ai_ring_only_when_working():
    css = _read("sysui.css")
    assert "@media (prefers-reduced-motion: reduce)" in css
    red = css[css.index("@media (prefers-reduced-motion: reduce)"):]
    for cls in (".qs-in", ".qs-ai::before", ".qs-dot.live::after", ".qs-skel", ".qs-modal", ".qs-gl-page", ".qs-pulse::before"):
        assert cls in red, f"{cls} 没在减少动效偏好下静止"
    ui = _read("SysUI.tsx")
    ai = ui[ui.index("export function QsAi"):]
    assert "if (!on) return <>{children}</>;" in ai[:300], "光环必须只在 AI 做事时挂载"
    # 禁止项：大面积玻璃模糊 / 颗粒 / 满屏渐变（判过「乱」）
    assert "backdrop-filter" not in css and "blur(" not in css
