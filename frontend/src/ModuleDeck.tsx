// ============================================================
// 左侧模块卡组触发在 ImmersiveHome(左缘 hover/click → open)；本组件 onMouseLeave → 收回。4 张小卡(经营/销售/客户/简历筛
// 选)从上到下，一屏放下无滚动条；C.Lab 暖白磨砂风。
// ============================================================
import { useState } from "react";
import { useResponsive } from "./useResponsive";
import { hasBackend, isLoggedIn, useMyRole } from "./api";
import { t, useLang } from "./i18n";
import { curText } from "./money";   // E4-2：演示卡里写死的「¥」跟企业本币（人民币 = 原样）

// 演示态判定（与 ModuleDetail 同口径）：未连后端/未登录=演示版(显丰富预览)；已登录连后端=真实租户，卡片不显任何编造数字
// （真数据在点开的模态里），只给一句提示——杜绝「滑出的小卡显 12单/¥95万，点进去却 0单/¥0」的假真不一致。
const DECK_DEMO = () => !hasBackend() || !isLoggedIn();
function Hint({ text }: any) {
  useLang();
  return <div style={{ fontSize: 12, color: INK3, marginTop: 4, lineHeight: 1.5 }}>{t(text)} · <span style={{ color: GOLD }}>{t("点击查看实时数据 →")}</span></div>;
}

const INK = "#2b241d", INK2 = "rgba(43,36,29,0.62)", INK3 = "rgba(43,36,29,0.42)";
const GOLD = "#c2613f", LINE = "rgba(43,36,29,0.1)";
const SERIF = "'Fraunces', serif", SANS = "'Hanken Grotesk', sans-serif", MONO = "'IBM Plex Mono', monospace";
const EASE = "cubic-bezier(.16,1,.3,1)";

function Stat({ label, value, sub, accent }: any) {
  useLang();
  return (
    <div style={{ flex: 1, minWidth: 0 }}>
      <div style={{ fontSize: 11, color: INK2, marginBottom: 4 }}>{label}</div>
      <div style={{ fontFamily: SERIF, fontSize: 21, fontWeight: 600, color: accent || INK, lineHeight: 1 }}>{value}</div>
      {sub && <div style={{ fontSize: 10.5, color: INK3, marginTop: 3 }}>{sub}</div>}
    </div>
  );
}

function Row({ left, right }: any) {
  useLang();
  return (
    <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", padding: "7px 0", borderBottom: `1px solid ${LINE}` }}>
      <div style={{ fontSize: 12.5, color: INK, minWidth: 0, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{left}</div>
      {right && <div style={{ fontSize: 12, color: GOLD, fontWeight: 600, flex: "0 0 auto", marginLeft: 10 }}>{right}</div>}
    </div>
  );
}

const cap: any = {
  fontSize: 11, color: INK, background: "rgba(255,255,255,0.55)", border: "1px solid rgba(255,255,255,0.6)",
  borderRadius: 999, padding: "4px 10px",
};

// ⚠️ 卡片用函数包裹（mainCards()/moreCards()）：t() 必须在渲染时求值，不能在模块顶层常量里调
//    （顶层只在导入时求值一次 → 切换语言不更新，这是之前"中文模式仍显英文"的根因）。
const mainCards = (demo: boolean) => [
  {
    k: "biz", t: t("经营概览"), body: demo ? (
      <>
        <div style={{ display: "flex", gap: 12, marginTop: 2 }}>
          <Stat label={t("今日成交")} value={t("12 单")} sub={curText(t("¥8.6 万"))} accent={GOLD} />
          <Stat label={t("本月营收")} value={curText(t("¥95 万"))} sub={t("回款 85%")} />
        </div>
        <div style={{ display: "flex", gap: 12, marginTop: 12 }}>
          <Stat label={t("客户总数")} value="200" sub="VIP 18" />
          <Stat label={t("低库存")} value="7" sub={t("待补货")} accent="#c0492a" />
        </div>
      </>
    ) : <Hint text="营收 / 回款 / 客户 / 库存" />,
  },
  {
    k: "sales", t: t("销售"), body: demo ? (
      <>
        <div style={{ display: "flex", gap: 6, flexWrap: "wrap", marginTop: 2, marginBottom: 4 }}>
          {[t("报价单"), t("话术"), t("组合"), t("合同")].map((t) => <span key={t} style={cap}>{t}</span>)}
        </div>
        <Row left={t("样例 · 100 盒")} right={curText("¥15,328")} />
        <Row left={t("演示实业 · 主推款")} right={curText("¥8,500")} />
      </>
    ) : <Hint text="报价 / 话术 / 组合 / 合同" />,
  },
  {
    k: "client", t: t("客户"), body: demo ? (
      <>
        <div style={{ display: "flex", gap: 12, marginTop: 2, marginBottom: 4 }}>
          <Stat label={t("待跟进")} value="5" sub={t("超期 2")} accent={GOLD} />
          <Stat label={t("高潜")} value="86" sub={t("新增 12")} />
        </div>
        <Row left={t("样例 · 确认付款")} right={t("今天")} />
        <Row left={t("演示实业 · 复购")} right={t("2h 后")} />
      </>
    ) : <Hint text="客户分级 / 名册 / 跟进" />,
  },
  {
    k: "resume", t: t("简历筛选"), body: demo ? (
      <>
        <div style={{ display: "flex", gap: 12, marginTop: 2, marginBottom: 4 }}>
          <Stat label={t("本批")} value={t("12 份")} sub={t("已筛")} />
          <Stat label={t("建议面试")} value={t("5 人")} accent={GOLD} />
        </div>
        <Row left={t("① Ryan Cooper · 3 年区域销售")} right={t("92 分")} />
        <Row left={t("② Grace Miller · 连锁 BD")} right={t("88 分")} />
      </>
    ) : <Hint text="上传简历 · AI 打分排序" />,
  },
];

const moreCards = (demo: boolean, canAdmin: boolean) => (canAdmin ? [
  {
    k: "sub", t: t("我的积分"), body: demo ? (
      <>
        {/* 计费只按积分：只剩积分 */}
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "baseline", marginTop: 2, marginBottom: 4 }}>
          <Stat label={t("AI 积分余额")} value="11,631" sub={t("只按积分消耗")} accent={GOLD} />
          <span style={{ ...cap, background: "rgba(127,179,122,0.18)", color: "#3f7a3a", border: "none" }}>{t("约可用 40 天")}</span>
        </div>
        <Row left={t("近 30 天用掉")} right={t("8,420 分")} />
      </>
    ) : <Hint text="积分余额 / 用量 / 充值" />,
  },
  {
    k: "monitor", t: t("管理监控"), body: demo ? (
      <>
        <div style={{ display: "flex", gap: 12, marginTop: 2, marginBottom: 4 }}>
          <Stat label={t("涉险")} value={t("3 人")} sub={t("高危 0")} accent={GOLD} />
          <Stat label={t("团队资产")} value={t("17 份")} sub={t("可复用")} />
        </div>
        <Row left={t("员工效能 · AI 用量排行")} right={t("6 同事")} />
        <Row left={t("客户画像")} right={t("2 个")} />
      </>
    ) : <Hint text="员工监控 / 效能 / 客户画像 / 知识库" />,
  },
  {
    k: "staff", t: t("员工与权限"), body: demo ? (
      <>
        <div style={{ display: "flex", gap: 12, marginTop: 2, marginBottom: 4 }}>
          <Stat label={t("在职员工")} value={t("8 人")} />
          <Stat label={t("待审批")} value={t("2 人")} accent={GOLD} />
        </div>
        <Row left={t("权限管控")} right={t("已开")} />
        <Row left={t("员工聊天边界")} right={t("已开")} />
      </>
    ) : <Hint text="员工审批 / 角色权限 / 价格红线" />,
  },
  {
    k: "system", t: t("系统运行"), body: demo ? (
      <>
        <div style={{ display: "flex", gap: 12, marginTop: 2, marginBottom: 4 }}>
          <Stat label={t("定时任务")} value={t("6 项")} sub="24/7" />
          <Stat label={t("神经中枢")} value="LIVE" sub={t("实时互聊")} accent={GOLD} />
        </div>
        <Row left={t("Nova · 健康巡检广播")} right={t("4 分钟后")} />
        <Row left={t("飞书协同")} right={t("数据同源")} />
      </>
    ) : <Hint text="上线开关 / 系统健康 / 多 IM 接入" />,
  },
] : []);

// 第三页：成本与用量——老板看得见积分花在哪、后台任务能不能关。价格管理（价格补充 组）只对老板/经理显示（canPrice）；演
// 示态照显。
const extraCards = (demo: boolean, canPrice: boolean) => [
  {
    k: "cost", t: t("成本与用量"), body: demo ? (
      <>
        <div style={{ display: "flex", gap: 12, marginTop: 2, marginBottom: 4 }}>
          <Stat label={t("剩余积分")} value={t("11,631 分")} />
          <Stat label={t("下月预估")} value={t("14,033 分")} accent={GOLD} />
        </div>
        <Row left={t("后台自动任务")} right={t("5 项 · 4 开")} />
        <Row left={t("早会互聊")} right={t("花得多")} />
      </>
    ) : <Hint text="积分花在哪 / 后台任务开关 / 下月预估" />,
  },
  ...(canPrice ? [{
    k: "prices", t: t("价格管理"), body: demo ? (
      <>
        <div style={{ display: "flex", gap: 12, marginTop: 2, marginBottom: 4 }}>
          <Stat label={t("在售产品")} value="128" sub={t("临时下架 3")} />
          <Stat label={t("活动中")} value="6" sub={t("本月到期 2")} accent={GOLD} />
        </div>
        <Row left={t("标品 A-01 · 活动价")} right={curText("¥36.00")} />
        <Row left={t("耗材 B-02 · 批发")} right={curText("¥78.00")} />
      </>
    ) : <Hint text="现价表 / 临时下架 / 导入 / 价目表" />,
  }] : []),
  // 内容中心：所有成员可用（员工只看自己的·后端管）
  {
    k: "content", t: t("内容中心"), body: demo ? (
      <>
        <div style={{ display: "flex", gap: 12, marginTop: 2, marginBottom: 4 }}>
          <Stat label={t("待确认")} value="1" />
          <Stat label={t("已发布")} value="1" accent={GOLD} />
        </div>
        <Row left={t("新品上架 · 短视频")} right={t("待老板确认")} />
        <Row left={t("周末店庆 · 图文")} right={t("未通过检查")} />
      </>
    ) : <Hint text="图文与短视频 / 发布前检查 / 老板确认后发布" />,
  },
];

function ModCard({ title, children, delay, onClick }: any) {
  useLang();
  const [h, setH] = useState(false);
  return (
    <div onClick={onClick} onMouseEnter={() => setH(true)} onMouseLeave={() => setH(false)} style={{
      width: "100%", flex: "0 0 auto", boxSizing: "border-box", padding: "15px 18px 13px", cursor: "pointer",
      background: h ? "rgba(249,243,235,0.76)" : "rgba(244,238,230,0.62)",
      backdropFilter: "blur(30px) saturate(1.4)", WebkitBackdropFilter: "blur(30px) saturate(1.4)",
      border: "1px solid rgba(255,255,255,0.5)", borderRadius: 18,
      boxShadow: h
        ? "0 22px 56px rgba(0,0,0,.42), inset 0 1px 0 rgba(255,255,255,0.7), 0 0 0 1.5px rgba(194,97,63,.35)"
        : "0 16px 44px rgba(0,0,0,.34), inset 0 1px 0 rgba(255,255,255,0.6)",
      transform: h ? "translateX(7px)" : "none",
      transition: `background .25s ${EASE}, box-shadow .25s ${EASE}, transform .25s ${EASE}`,
      animation: `cardUp .45s ${EASE} ${delay}s both`,
    }}>
      <div style={{ display: "flex", alignItems: "baseline", gap: 8, marginBottom: 8 }}>
        <span style={{ fontFamily: SERIF, fontSize: 17, fontWeight: 600, color: INK }}>{title}</span>
        <span style={{ fontFamily: SERIF, fontSize: 11, letterSpacing: 2, color: INK3 }}>{t("Lucia")}</span>
        <span style={{ marginLeft: "auto", fontSize: 10.5, color: GOLD, opacity: h ? 1 : 0, transition: "opacity .2s" }}>{t("查看全部 →")}</span>
      </div>
      {children}
    </div>
  );
}

const pageBtn: any = { width: 30, height: 30, borderRadius: 999, border: "1px solid rgba(43,36,29,.16)",
  cursor: "pointer", background: "rgba(255,255,255,.4)", color: INK, fontSize: 16, display: "flex",
  alignItems: "center", justifyContent: "center", flex: "0 0 auto" };
export default function ModuleDeck({ open, onClose, onOpenDetail }: any) {
  useLang();
  const demo = DECK_DEMO();
  const role = useMyRole();
  const canPrice = demo || role === "boss" || role === "manager";   // 价格管理入口只给老板/经理
  // 我的积分/管理监控/员工与权限/系统运行四卡的端点全是老板专属（employees/flags/renew/employee-monitor/kb 都 _boss_only）
  // ——员工点进去只看到假的「全部已关」开关、「加载中…」邀请码和空名单。与 2.0 壳 MENU_ROLES 同口径：只给老板（演示态照显）。
  const canAdmin = demo || role === "boss";
  // 渲染时求值（含 t()）→ 切换语言即时更新；绝不在模块顶层常量里调 t()
  // 每页放 4 张（垂直居中刚好放下·不靠竖滚），多出来的开新页——加卡片时**必须**新开页，
  // 塞第 5 张会被 overflow:hidden 裁掉。
  const PAGES = [{ cards: mainCards(demo) }, { cards: moreCards(demo, canAdmin) }, { cards: extraCards(demo, canPrice) }]
    .filter((p) => p.cards.length);   // 员工没有第二页的四张卡 → 整页不出（不留空白页可翻）
  const { isMobile, hoverable } = useResponsive();
  const [page, setPage] = useState(0);
  const flip = (dir = 1) => setPage((p) => (p + dir + PAGES.length) % PAGES.length);
  return (
    <>
      {/* 移动端：没有 mouseleave，用半透遮罩点击关闭 */}
      {isMobile && open && (
        <div onClick={onClose} style={{ position: "fixed", inset: 0, zIndex: 5,
          background: "rgba(8,5,3,0.45)", backdropFilter: "blur(2px)", WebkitBackdropFilter: "blur(2px)",
          pointerEvents: "auto", animation: `deckFade .3s ${EASE} both` }} />
      )}
    <div
      onMouseLeave={hoverable ? onClose : undefined}
      style={{
        position: "fixed", left: 0, top: 0, bottom: 0, width: "min(330px, 90vw)", zIndex: 6,
        display: "flex", flexDirection: "column", justifyContent: "center", gap: 11,
        padding: isMobile
          ? "calc(20px + env(safe-area-inset-top)) 16px calc(20px + env(safe-area-inset-bottom)) calc(14px + env(safe-area-inset-left))"
          : "20px 18px",
        overflow: "hidden",   // 不要滚动条：4 卡垂直居中放下，更多模块靠翻页（不靠竖滚）
        transform: open ? "translateX(0)" : "translateX(-112%)",
        transition: `transform .5s ${EASE}`, pointerEvents: open ? "auto" : "none",
      }}>
      {PAGES[page].cards.map((c: any, i: number) => (
        <ModCard key={page + c.k} title={c.t} delay={open ? 0.04 + i * 0.06 : 0} onClick={() => onOpenDetail?.(c.k)}>{c.body}</ModCard>
      ))}
      {/* 翻页 */}
      <div style={{ display: "flex", alignItems: "center", justifyContent: "center", gap: 12, marginTop: 4 }}>
        <button onClick={() => flip(-1)} style={pageBtn} aria-label={t("上一页")}>‹</button>
        <div style={{ display: "flex", gap: 6 }}>
          {PAGES.map((_, d) => <span key={d} onClick={() => setPage(d)} style={{ width: d === page ? 16 : 6, height: 6, borderRadius: 999,
            cursor: "pointer", background: d === page ? GOLD : "rgba(43,36,29,.25)", transition: `all .3s ${EASE}` }} />)}
        </div>
        <button onClick={() => flip(1)} style={pageBtn} aria-label={t("下一页")}>›</button>
      </div>
      <style>{`@keyframes cardUp { from { opacity: 0 } to { opacity: 1 } } @keyframes deckFade { from { opacity: 0 } to { opacity: 1 } }`}</style>
    </div>
    </>
  );
}
