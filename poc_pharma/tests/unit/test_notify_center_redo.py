"""通知中心重做行为锁。

铁律：
① 清洗：去 markdown / emoji / AI 客套与落款 / <UNKNOWN> / 操作说明；来源只出显示名（绝不露 orchestrator/client 代号）；
② 写入处（notify_secretary 落历史账+toast 队列）与读取处（center_history 兜历史脏数据）都结构化；
   WorkBuddy/企微队列仍收原文（纯文本渠道「回『批准 N』」对它们有用）；
③ 单条已读（不动水位）+ 每条带 unread；
④ 两个入口只剩一个：2.0 外壳（light）NotifyWatcher 不再渲染右下角铃铛、不再拉历史；铃铛只在 LiquidApp 顶栏；
⑤ 前端 notifyFormat.ts 与后端同规则（本机 node ≥22.6 时逐字段对拍）。
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from poc_pharma.shared import notify_format as nf
from poc_pharma.shared import secretary_outbox

ROOT = Path(__file__).resolve().parents[3]
FE = ROOT / "frontend" / "src"

# 复刻的脏原文（与 LiquidApp 演示 fallback 同款）
APPR_NEW = ("📋 新审批单 #39｜client｜改价须经老板审批\n内容：把华康连锁的钙尔奇钙片协议价改成 ¥42.00\n"
            "处理：后台「管理监控 → 待我审批」一键批/驳；或在飞书直接回「批准 39」/「驳回 39」。")
APPR_DONE = ("✅ 审批单 #38 老板已批准（签名：王总），Iris 已继续办：\n搞定啦！🎉 **改价已生效** 华康连锁 维C泡腾片 "
             "协议价 **¥16.80**，明天起执行。这下就齐活了哦~\n—— 客户管家 Iris")
PRICE = "💱 价格取消/撤回：维C泡腾片（P0012）——活动价 ¥18.00 已撤回，详情请到后台价格页核对。"
FLOW = "⏸️ 客户『<UNKNOWN>』的项目交付流程停在第 3 步「方案确认」已 9 天没动，要不要让对口同事跟进一下？"

CASES = [
    (APPR_NEW, "运维"), (APPR_DONE, "orchestrator"), (PRICE, "client"), (FLOW, "orchestrator"),
    ("⏰ 有 2 张审批单挂了超过一天没处理：\n#12 Aria·组合方案（挂了 2 天）\n#13 Iris·赠品（挂了 1 天）\n"
     "处理：后台「管理监控 → 待我审批」一键批/驳；或在飞书直接回「批准 12」/「驳回 12」。", "Nova"),
    ("积分余额剩 12,000，晨会/巡检等后台任务已自动让路（把积分留给正事）。充值后会自动恢复，无需任何操作。", "secretary"),
    ("Esther 的长期目标进展（第 5 轮）：**已整理** 3 家客户的回访记录 😊 有需要随时叫我~", "secretary"),
    ("### 晨报\n> 今日 [台账](https://x.feishu.cn/abc) 已更新 `3` 条", "cockpit"),
    ("改价已生效，有需要随时叫我", "client"),
    ("Aria刚完成报价单，已按流程记录。", "sales"),
    ("对外客服今天的咨询名额已用完（今日 30 次·约 900 积分），新来的客户只会收到「请留言或联系人工」。"
     "如需放宽，请到设置里调整对外客服每日预算。", "concierge"),   # 去上线页（带「积分」也不去充值页）
    # Argus（安全值守）：一律系统类、去安全值守页——正文里的「积分」「审批」字样不改去向；署名前缀去掉
    ("有人在反复试密码：近 1 小时登录失败 25 次，比平时多。系统会自动临时锁定可疑来源。", "argus"),
    ("【Argus · 安全值守】有员工申请删除账户：审批单 41 号：有员工申请删除自己的账户和个人资料，请在审批里处理。", "argus"),
    ("已恢复：积分余额偏低", "argus"),
    # 英文 / 马来语落款同样去掉（前后端同一条 SIGNOFF·对拍）
    ("Quote for Sample Trading is ready, 200 cartons reserved.\n— Aria, Sales Assistant", "sales"),
    ("Senarai pelanggan sudah dikemas kini.\n— Iris, Pengurus Pelanggan", "client"),
    ("草稿「新品短片」没能在员工电脑上接着出片：要改用服务器出片吗？大约扣 25 积分，请到内容中心打开这条草稿选择", "content_pub"),   # 去内容中心（带「积分」也不去充值页）
]

_DIRT = re.compile(r"\*\*|`|<UNKNOWN>|orchestrator|\bclient\b|\bsales\b|齐活|随时叫我|(?<!没)处理：|在飞书直接回|—— 客户管家"
                   r"|[\U0001F000-\U0001FAFF☀-➿]", re.I)


# ── ① 清洗 ──
@pytest.mark.parametrize("raw,frm", CASES)
def test_present_has_no_dirt(raw, frm):
    p = nf.present(raw, frm)
    for k in ("title", "summary", "body", "agent"):
        assert not _DIRT.search(p[k]), (k, p[k])
    assert p["agent"] in {"Nova", "Aria", "Iris", "Atlas", "Ann", "Esther", "Argus", "系统", "内容中心"}   # 第 7 位 Argus
    assert len(p["title"]) <= 40 and len(p["summary"]) <= 240


def test_new_approval_title_agent_actionable():
    p = nf.present(APPR_NEW, "运维")
    assert p["title"] == "审批单 #39 待您批复"
    assert p["ticket"] == 39 and p["actionable"] is True
    assert p["agent"] == "Iris"            # client → Iris（不是「运维」也不是 client）
    assert p["kind"] == "approval" and p["target"] == "approvals"
    assert "钙尔奇" in p["summary"] and "批准 39" not in p["body"]


def test_approved_receipt_drops_filler_and_signoff():
    p = nf.present(APPR_DONE, "orchestrator")
    assert p["title"] == "审批单 #38 已批准" and p["actionable"] is False
    assert p["agent"] == "Iris"
    assert p["summary"].startswith("改价已生效") and "¥16.80" in p["summary"]
    assert "搞定" not in p["summary"] and "齐活" not in p["summary"]


def test_unknown_customer_renamed():
    p = nf.present(FLOW, "orchestrator")
    assert "未命名客户" in p["summary"] and "『』" not in p["summary"]
    assert p["title"] == "客户流程停滞提醒" and p["target"] == "flows" and p["agent"] == "Nova"


def test_price_dash_body_not_treated_as_signoff():
    p = nf.present(PRICE, "Iris")
    assert p["title"] == "价格取消/撤回" and p["target"] == "prices"
    assert "¥18.00 已撤回" in p["summary"] and "详情请到后台" not in p["summary"]


def test_ascii_thousands_comma_not_split():
    p = nf.present(CASES[5][0], "secretary")
    assert p["title"] == "积分余额剩 12,000" and p["target"] == "billing"


def test_all_filler_never_empty():
    assert nf.clean_text("搞定啦！🎉") == "搞定啦！"


def test_internal_codename_mapping():
    for raw, want in [("orchestrator", "Nova"), ("sales", "Aria"), ("client", "Iris"), ("cockpit", "Atlas"),
                      ("concierge", "Ann"), ("secretary", "Esther"), ("运维", "系统"), ("constant", "系统"),
                      ("team", "系统"), ("", "系统"), ("客户管家 Iris", "Iris")]:
        assert nf.agent_display(raw) == want, raw


def test_present_never_raises():
    for bad in (None, 123, "", "\n\n", "**", "📋"):
        p = nf.present(bad, None)
        assert isinstance(p["title"], str)


# ── ② 写入处 / 读取处 ──
class _FakeRedis:
    def __init__(self):
        self.kv: dict = {}
        self.lists: dict = {}
        self.sets: dict = {}

    async def get(self, k):
        return self.kv.get(k)

    async def set(self, k, v, nx=False, ex=None):
        if nx and k in self.kv:
            return None
        self.kv[k] = str(v)
        return True

    async def incr(self, k):
        self.kv[k] = str(int(self.kv.get(k, 0)) + 1)
        return int(self.kv[k])

    async def lpush(self, k, v):
        self.lists.setdefault(k, []).insert(0, v)

    async def ltrim(self, k, a, b):
        self.lists[k] = self.lists.get(k, [])[a:b + 1]

    async def lrange(self, k, a, b):
        return self.lists.get(k, [])[a:b + 1]

    async def delete(self, k):
        self.kv.pop(k, None)
        self.lists.pop(k, None)
        self.sets.pop(k, None)
        return 1

    async def rpop(self, k):
        lst = self.lists.get(k, [])
        return lst.pop() if lst else None

    async def sadd(self, k, v):
        self.sets.setdefault(k, set()).add(str(v))

    async def smembers(self, k):
        return set(self.sets.get(k, set()))

    async def expire(self, k, s):
        return True


def _wire(monkeypatch):
    fr = _FakeRedis()

    async def _r():
        return fr

    async def _none(*a, **k):
        return None

    monkeypatch.setattr(secretary_outbox, "_get_redis", _r)
    monkeypatch.setattr(secretary_outbox, "_push_wecom", _none)
    monkeypatch.setattr(secretary_outbox, "_push_wecom_dm", _none)
    return fr


async def test_write_side_structured_workbuddy_raw(monkeypatch):
    fr = _wire(monkeypatch)
    await secretary_outbox.notify_secretary(APPR_NEW, "运维")
    hist = await secretary_outbox.center_history()
    assert hist[0]["title"] == "审批单 #39 待您批复" and hist[0]["agent"] == "Iris"
    assert "处理：" not in hist[0]["text"] and "📋" not in hist[0]["text"]
    toast = await secretary_outbox.drain_dashboard()
    assert toast[0]["title"] == "审批单 #39 待您批复" and toast[0]["actionable"] is True
    wb = json.loads(fr.lists[secretary_outbox._KEY][0])   # WorkBuddy 拉取队列：原文不动
    assert wb["text"] == APPR_NEW


async def test_read_side_enriches_legacy(monkeypatch):
    fr = _wire(monkeypatch)
    fr.lists[secretary_outbox._KEY_LOG] = [json.dumps(
        {"id": 7, "ts": 0, "from": "orchestrator", "text": APPR_DONE}, ensure_ascii=False)]
    hist = await secretary_outbox.center_history()
    assert hist[0]["title"] == "审批单 #38 已批准" and hist[0]["agent"] == "Iris"
    assert "**" not in hist[0]["text"] and "齐活" not in hist[0]["text"]


# ── ③ 单条已读 ──
async def test_mark_one_keeps_watermark(monkeypatch):
    _wire(monkeypatch)
    for i in range(3):
        await secretary_outbox.notify_secretary(f"第{i}条提醒", "Aria")
    assert await secretary_outbox.center_mark_one(1, 2)
    assert await secretary_outbox.center_read_ids(1) == {2}
    assert await secretary_outbox.center_read_mark(1) == 0          # 水位没动
    assert await secretary_outbox.center_mark_read(1)
    assert await secretary_outbox.center_read_mark(1) == 3
    assert await secretary_outbox.center_read_ids(1) == set()


def test_endpoint_read_optional_id_and_unread_flag():
    src = (ROOT / "poc_pharma" / "dashboard_api.py").read_text(encoding="utf-8")
    assert "class NotifyCenterReadBody" in src
    assert "center_mark_one(" in src and 'it["unread"] = bool(nid > mark and nid not in one)' in src


# ── ④ 两个入口只剩一个 ──
def test_single_entry_no_bottom_right_bell_in_v2():
    nw = (FE / "NotifyWatcher.tsx").read_text(encoding="utf-8")
    i0 = nw.index("\n  if (light) {\n")
    i1 = nw.index("  return (\n    <>", i0)
    light_branch = nw[i0:i1]
    assert "bottom:" not in light_branch and "notifyCenter" not in light_branch   # 轻提示在右上·不画铃铛
    assert "if (light) return;" in nw            # 2.0 不再拉历史（铃铛在顶栏自己拉）
    main = (FE / "main.tsx").read_text(encoding="utf-8")
    assert '<NotifyWatcher light={_view === "v2"} />' in main
    la = (FE / "LiquidApp.tsx").read_text(encoding="utf-8")
    assert la.count("<NotifyPanel") == 1 and "data-qk-bell" in la
    assert "qk-notify-open" in la and "qk-notify-new" in la


def test_panel_nav_not_ai_and_decide_confirms():
    la = (FE / "LiquidApp.tsx").read_text(encoding="utf-8")
    seg = la[la.index("<NotifyPanel"):la.index("{bell && dark && (")]
    on_go = seg[seg.index("onGo="):seg.index("onReadOne=")]
    assert "run(" not in on_go and "askTeam0(" not in on_go and "setPage(pg)" in on_go
    on_dec = seg[seg.index("onDecide="):seg.index("canGo=")]
    assert "uiConfirm(" in on_dec and "decideAppr(" in on_dec
    assert 'myRole !== "boss"' in seg


# ── ⑤ 前后端同规则对拍 ──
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


@pytest.mark.skipif(not _node_ok(), reason="需要 node ≥22.6（原生跑 .ts）")
def test_frontend_rules_match_backend(tmp_path):
    want = [{"in": [t, f], "out": nf.present(t, f)} for t, f in CASES]
    data = tmp_path / "cases.json"
    data.write_text(json.dumps(want, ensure_ascii=False), encoding="utf-8")
    script = tmp_path / "cmp.mjs"
    script.write_text(
        f'import {{ presentNotify }} from {json.dumps(str(FE / "notifyFormat.ts"))};\n'
        'import fs from "fs";\n'
        'const d = JSON.parse(fs.readFileSync(process.argv[2], "utf8")); const bad = [];\n'
        'for (const c of d) { const o = presentNotify(c.in[0], c.in[1]);\n'
        '  for (const k of Object.keys(c.out)) if (JSON.stringify(o[k]) !== JSON.stringify(c.out[k])) bad.push([k, o[k], c.out[k]]); }\n'
        'console.log(JSON.stringify(bad));\n', encoding="utf-8")
    r = subprocess.run(["node", str(script), str(data)], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr[-800:]
    assert json.loads(r.stdout.strip().splitlines()[-1]) == []


def test_local_render_confirm_notice_goes_to_content_center():   # 本机出片改用服务器的通知：点了去内容中心
    p = nf.present(CASES[-1][0], CASES[-1][1])
    assert p["target"] == "content" and p["agent"] == "内容中心" and p["title"] == "草稿「新品短片」没能在员工电脑上接着出片"



def test_argus_notices_go_to_security_watch_page():   # 安全值守的提醒一律去安全值守页（前端 notifyFormat.ts 同规则·对拍用例在 CASES）
    for raw, frm in CASES:
        if frm != "argus":
            continue
        p = nf.present(raw, frm)
        assert p["agent"] == "Argus" and p["kind"] == "system" and p["target"] == "argus" and not p["actionable"]
        assert "【Argus" not in p["body"]
