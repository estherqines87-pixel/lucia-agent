// 经营概览·客户主角卡（样板「高级感」落地）：超大细数字结论 + 客户分布条 + 客户星图。原来是整页唯一的深紫色大卡，与「工
// 作台只用白色瓷面、不做深色」冲突 → 改成浅色瓷面版：卡面与旁边的卡同一套（buttons.css / porcelain.css 的 .qk-hero）；
// 星图画在卡里的浅凹槽上，颜色全部换成浅底上的墨色与紫：四档 = 由深到浅的紫（VIP 最深）+ 流失一档粉；轨道点阵 / 分界细
// 圈 = 墨色极淡；不画任何发光圈（高亮 = 细方框）、不加颗粒。数据全部来自真实客户名册 /api/dashboard/vip-customers（VIP
// / 老客 / 新客 / 流失）：一个点 = 一位客户，流失风险的点亮粉色；没有客户时出空状态，不画假点。演示态用演示名册。宽屏中
// 间大片空白：
// - 星图常动：每位客户沿自己圈层的轨道流动（内圈快外圈慢）、轻微呼吸闪烁；轨道点阵慢转；经过圈层名字时淡出不压字；
// - 名牌轮播：流失风险客户（没有则 VIP）每 3.4 秒点亮一位，挂真实客户名；鼠标指到哪个点就看哪位客户，附近的点会轻轻让开；
// - 中间=客户分布条（数字滚动 + 占比条弹出），指到哪一档，星图只亮那一档；
// - 卡片不在屏幕上/页面切走时停画（省电）；系统设了「减少动态效果」=静止图，指上去仍能看名字。客户点与轨道点阵改成小方
// 块像素点（发紫色看板录屏「粒子可以参考这种」）。
import { useEffect, useRef, useState } from "react";
import { api } from "./api";
import { t, td } from "./i18n";
import { CountUp } from "./fx";

type Cust = { customer_name: string; loyalty: string };
// r=该档的轨道半径（占星图半径的比例）；w=流动角速度（弧度/秒·内圈快外圈慢，线速度都在每秒 9px 上下）；c=分布条上的色点
// 浅色版：c 同时是星图里这一档客户点的颜色（由深到浅的紫 = 关系由近到远；流失 = 粉）
const TIERS = [
  { k: "VIP", r: [.25, .32], w: .2, c: "#6d28d9" },
  { k: "老客", r: [.42, .49, .56], w: .14, c: "#8b5cf6" },
  { k: "新客", r: [.66, .73], w: .1, c: "#b8a6f7" },
  { k: "流失", r: [.83, .9], w: .075, c: "#db2777" },
];
const INK = "24,23,29";   // 浅底上的墨色（rgb·配透明度用）
const DEMO: Cust[] = [
  ...Array.from({ length: 12 }, (_, i) => ({ customer_name: `VIP客户${i + 1}`, loyalty: "VIP" })),
  ...Array.from({ length: 21 }, (_, i) => ({ customer_name: `老客户${i + 1}`, loyalty: "老客" })),
  ...Array.from({ length: 11 }, (_, i) => ({ customer_name: `新客户${i + 1}`, loyalty: "新客" })),
  { customer_name: "Harbor Mart", loyalty: "流失" }, { customer_name: "Daily Fresh", loyalty: "流失" }, { customer_name: "演示电器", loyalty: "流失" },
];

export default function OverviewHero({ demo, onDetail, onAsk }: { demo: boolean; onDetail: () => void; onAsk: (q: string) => void }) {
  const [rows, setRows] = useState<Cust[] | null>(demo ? DEMO : null);
  const [focus, setFocus] = useState(-1);   // 分布条指到第几档 → 星图只亮这一档
  const focusRef = useRef(-1);
  focusRef.current = focus;
  useEffect(() => {
    if (demo) return;
    let alive = true;
    api.vipCustomers().then((r: any) => { if (alive) setRows(Array.isArray(r?.customers) ? r.customers : []); }).catch(() => { if (alive) setRows([]); });
    return () => { alive = false; };
  }, [demo]);
  const cnt: Record<string, number> = { VIP: 0, 老客: 0, 新客: 0, 流失: 0 };
  (rows || []).forEach((c) => { if (cnt[c.loyalty] != null) cnt[c.loyalty] += 1; });
  const total = (rows || []).length;
  const riskN = cnt["流失"];

  const host = useRef<HTMLDivElement>(null), cv = useRef<HTMLCanvasElement>(null);
  const tagRef = useRef<HTMLSpanElement>(null), tagName = useRef<HTMLSpanElement>(null), tagMeta = useRef<HTMLElement>(null);
  useEffect(() => {
    const el = host.current, c = cv.current, tg = tagRef.current; if (!el || !c || !tg || !rows || !rows.length) return;
    const ctx = c.getContext("2d"); if (!ctx) return;
    let reduce = false;
    try { reduce = window.matchMedia("(prefers-reduced-motion: reduce)").matches; } catch { /* 忽略 */ }
    let seed = 13; const rnd = () => (seed = (seed * 16807) % 2147483647) / 2147483647;
    const GAP = .3;
    const toTop = (a: number) => Math.abs(Math.atan2(Math.sin(a + Math.PI / 2), Math.cos(a + Math.PI / 2)));   // 与正上方（圈层名字处）的角距
    const ORB = TIERS.flatMap((tr, ti) => tr.r.map((r, j) => ({ r, ti, top: j === tr.r.length - 1 })));
    type P = { ti: number; r: number; top: boolean; a: number; v: number; ph: number; d: number; name: string; x: number; y: number; ox: number; oy: number };
    const pts: P[] = [];
    TIERS.forEach((tr, ti) => {
      rows.filter((x) => x.loyalty === tr.k).slice(0, 60).forEach((x, j) => {   // 每档最多画 60 个点
        const oi = j % tr.r.length;
        pts.push({ ti, r: tr.r[oi], top: oi === tr.r.length - 1, a: rnd() * Math.PI * 2, v: 1 + (rnd() - .5) * .1, ph: rnd() * Math.PI * 2, d: rnd(),
          name: x.customer_name, x: 0, y: 0, ox: 0, oy: 0 });
      });
    });
    const risk = pts.filter((p) => TIERS[p.ti].k === "流失");
    const spot = risk.length ? risk : pts.filter((p) => p.ti === 0);
    let W = 0, H = 0; const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const size = () => { W = el.clientWidth; H = el.clientHeight; c.width = W * dpr; c.height = H * dpr; ctx.setTransform(dpr, 0, 0, dpr, 0, 0); };
    size();
    let mx = -1e4, my = -1e4;
    const ease = (x: number) => 1 - Math.pow(1 - Math.min(1, Math.max(0, x)), 3);
    // （紫色看板录屏的点阵）：客户点由圆点改成小方块像素点，颜色与分档不变
    const sq = (x: number, y: number, d: number, fill: string) => { ctx.fillStyle = fill; ctx.fillRect(x - d / 2, y - d / 2, d, d); };
    let clock = 0, last = performance.now(), raf = 0, onScreen = true, tagFor: P | null = null, tagA = 0, spotI = -1, spotT = 0;
    const frame = (now: number) => {
      raf = 0;
      clock += Math.min(.05, (now - last) / 1000); last = now;
      const s = reduce ? 99 : clock;
      // 经营概览改翻页后，翻到别的页时本卡 display:none → 宽高为 0 → 半径为负 arc() 直接抛错。太小就不画（重新显示时
      // ResizeObserver 会量尺寸并 kick 重画）
      if (W < 24 || H < 24) return;
      const cx = W / 2, cy = H / 2, R = Math.min(W, H) / 2 - 8;
      const F = focusRef.current;
      ctx.clearRect(0, 0, W, H);
      [.375, .615, .78, .965].forEach((b, i) => {   // 四档分界细圈
        ctx.beginPath(); ctx.arc(cx, cy, b * R, 0, Math.PI * 2);
        ctx.strokeStyle = `rgba(${INK},${.075 * ease((s - .1 - i * .08) / .6)})`; ctx.lineWidth = 1; ctx.stroke();
      });
      ORB.forEach((o, i) => {   // 轨道点阵：入场顺时针画出，之后跟着本档慢转
        const p = ease((s - .15 - i * .07) / .9);
        const rr = o.r * R, n = Math.max(24, Math.round((2 * Math.PI * rr) / 9)), off = (i % 2) * Math.PI / n, rot = s * TIERS[o.ti].w * .3;
        ctx.fillStyle = `rgba(${INK},${F >= 0 && F !== o.ti ? .06 : .15})`;
        for (let j = 0; j < n; j++) {
          if (j / n > p) break;
          const a = -Math.PI / 2 + off + (j / n) * Math.PI * 2 + rot;
          if (o.top && toTop(a) < GAP) continue;
          ctx.fillRect(cx + Math.cos(a) * rr - .8, cy + Math.sin(a) * rr - .8, 1.6, 1.6);   // 像素点（录屏点阵粒子）
        }
      });
      ctx.font = "500 10px Inter, PingFang SC, Microsoft YaHei, sans-serif"; ctx.textAlign = "center"; ctx.textBaseline = "middle";
      TIERS.forEach((tr, i) => {
        ctx.fillStyle = `rgba(${INK},${(F === i ? .85 : F >= 0 ? .22 : .5) * ease((s - .5 - i * .08) / .5)})`;
        ctx.fillText(t(tr.k), cx, cy - tr.r[tr.r.length - 1] * R);
      });
      ctx.textBaseline = "alphabetic";
      let near: P | null = null, best = 15;
      for (const p of pts) {
        const k = ease((s - .9 - p.ti * .12 - p.d * .4) / .45); if (k <= 0) continue;
        const a = p.a + s * TIERS[p.ti].w * p.v * (reduce ? 0 : 1);
        const rr = p.r * R + (reduce ? 0 : Math.sin(s * .9 + p.ph) * 1.3);
        let x = cx + Math.cos(a) * rr, y = cy + Math.sin(a) * rr;
        const dx = x - mx, dy = y - my, dd = Math.hypot(dx, dy);
        const push = dd < 54 && dd > .01 ? (1 - dd / 54) * 8 : 0;   // 鼠标附近的点轻轻让开
        p.ox += ((push ? (dx / dd) * push : 0) - p.ox) * .14; p.oy += ((push ? (dy / dd) * push : 0) - p.oy) * .14;
        x += p.ox; y += p.oy; p.x = x; p.y = y;
        if (dd < best) { best = dd; near = p; }
        let al = k;
        if (p.top) { const g = toTop(a); if (g < GAP) al *= Math.max(.1, (g - GAP * .4) / (GAP * .6)); }   // 经过圈层名字时淡出
        if (F >= 0 && F !== p.ti) al *= .18;
        const big = F === p.ti ? 1.25 : 1;
        ctx.globalAlpha = Math.max(0, al);
        if (TIERS[p.ti].k === "流失") {   // 流失风险：粉色实心方块 + 一圈细方框（方框轻轻呼吸·是描边不是光晕）
          sq(x, y, 5.6 * k * big, TIERS[p.ti].c);
          ctx.strokeStyle = `rgba(219,39,119,${.3 + .16 * Math.sin(s * 1.8 + p.ph)})`; ctx.lineWidth = 1;
          const o = 5.4 * k * big; ctx.strokeRect(x - o, y - o, o * 2, o * 2);
        } else if (p.ti === 0) {
          sq(x, y, 4.8 * k * big, TIERS[0].c);
          ctx.strokeStyle = "rgba(109,40,217,.3)"; ctx.lineWidth = 1; const o = 4.6 * k * big; ctx.strokeRect(x - o, y - o, o * 2, o * 2);
        } else {
          const tw = reduce ? 1 : .72 + .28 * Math.sin(s * 1.6 + p.ph);   // 轻微闪烁
          ctx.globalAlpha = Math.max(0, al) * tw;
          sq(x, y, 4.4 * k * big, TIERS[p.ti].c);
        }
        ctx.globalAlpha = 1;
      }
      // 名牌：鼠标指着的点优先；否则流失风险客户轮播（每 3.4 秒一位，淡入→停留→淡出）
      const PER = 3.4;
      let who: P | null = near, want = near ? 1 : 0;
      if (!who && spot.length && s > 2 && F < 0) {
        if (spotI < 0 || s - spotT >= PER) {   // 换下一位：跳过正处在顶部圈层名字附近的点（名牌会压住名字）
          for (let n = 0; n < spot.length; n++) {
            spotI = (spotI + 1) % spot.length;
            const q = spot[spotI];
            if (toTop(q.a + s * TIERS[q.ti].w * q.v * (reduce ? 0 : 1)) > .75) break;
          }
          spotT = s;
        }
        const ph = (s - spotT) / PER;
        who = spot[spotI]; want = reduce ? 1 : Math.max(0, Math.min(1, ph / .12, (1 - ph) / .14));
      }
      if (who !== tagFor) {
        tagA = near ? tagA : 0; tagFor = who;
        if (who && tagName.current && tagMeta.current) {
          tagName.current.textContent = td(who.name);
          tagMeta.current.textContent = TIERS[who.ti].k === "流失" ? t("流失风险") : t(TIERS[who.ti].k);
          tagMeta.current.style.color = TIERS[who.ti].k === "流失" ? "#db2777" : "#6d28d9";
        }
      }
      tagA += (want - tagA) * (near ? .3 : 1);
      if (who && tagA > .01) {
        ctx.globalAlpha = tagA;
        // 高亮的那位客户：一圈墨色细方框（像素语言·不是发光圈）
        const hl = 8.5 + (reduce ? 0 : Math.sin(s * 2.2) * 1);
        ctx.strokeStyle = `rgba(${INK},.72)`; ctx.lineWidth = 1.2; ctx.strokeRect(who.x - hl, who.y - hl, hl * 2, hl * 2);
        ctx.globalAlpha = 1;
        const tw = tg.offsetWidth, th = tg.offsetHeight;
        const tx = Math.min(W - tw - 4, Math.max(4, who.x - tw / 2));
        const ty = Math.min(H - th - 2, Math.max(2, who.y < cy ? who.y - 16 - th : who.y + 16));   // 上半圈的点名牌放上方、下半圈放下方=始终朝外，不压中心
        tg.style.opacity = String(tagA);
        tg.style.transform = `translate(${tx}px, ${ty}px)`;
      } else tg.style.opacity = "0";
      const kc = ease((s - .05) / .5);
      ctx.globalAlpha = kc;
      // 中心：白瓷小圆盘（细边）+ 墨色总数。半径不超过最内圈轨道（.25R）减去客户点的外框——深色版圆盘与底色同色、压住内圈的点看不出来，
      // 浅色版是白盘，压住就露馅 → 按星图大小收（最大 28）
      const cr = Math.max(18, Math.min(28, TIERS[0].r[0] * R - 7));
      ctx.beginPath(); ctx.arc(cx, cy, cr, 0, Math.PI * 2); ctx.fillStyle = "#fff"; ctx.fill();
      ctx.strokeStyle = `rgba(${INK},.1)`; ctx.lineWidth = 1; ctx.stroke();
      ctx.fillStyle = "#18171d"; ctx.font = "500 17px Inter, sans-serif"; ctx.textAlign = "center";
      ctx.fillText(String(Math.round(total * ease((s - .1) / 1.1))), cx, cy + 2);
      ctx.fillStyle = "#8d8a99"; ctx.font = "400 9.5px Inter, PingFang SC, Microsoft YaHei, sans-serif"; ctx.fillText(t("家客户"), cx, cy + 14);
      ctx.globalAlpha = 1;
      if (onScreen && !document.hidden && !reduce) raf = requestAnimationFrame(frame);   // 静止模式只在指针移动/换档时重画
    };
    const kick = () => { if (!raf) { last = performance.now(); raf = requestAnimationFrame(frame); } };
    const onMove = (e: PointerEvent) => { if (e.pointerType === "touch") return; const b = c.getBoundingClientRect(); mx = e.clientX - b.left; my = e.clientY - b.top; kick(); };
    const onLeave = () => { mx = -1e4; my = -1e4; kick(); };
    el.addEventListener("pointermove", onMove); el.addEventListener("pointerleave", onLeave);
    const ro = typeof ResizeObserver !== "undefined" ? new ResizeObserver(() => { size(); kick(); }) : null;
    ro?.observe(el);
    const io = typeof IntersectionObserver !== "undefined" ? new IntersectionObserver(([en]) => { onScreen = !!en?.isIntersecting; if (onScreen) kick(); }) : null;
    io?.observe(el);
    const onVis = () => { if (!document.hidden) kick(); };
    document.addEventListener("visibilitychange", onVis);
    kick();
    const unFocus = reduce ? window.setInterval(kick, 400) : 0;   // 静止模式下分布条换档也要重画一次
    return () => {
      cancelAnimationFrame(raf); clearInterval(unFocus);
      el.removeEventListener("pointermove", onMove); el.removeEventListener("pointerleave", onLeave);
      ro?.disconnect(); io?.disconnect(); document.removeEventListener("visibilitychange", onVis);
    };
  }, [rows]);   // eslint-disable-line react-hooks/exhaustive-deps

  const lead = riskN ? "流失" : "VIP";
  const big = cnt[lead];
  const pct = (n: number) => (total ? (n / total) * 100 : 0);
  const pctTxt = (n: number) => { const v = pct(n); return n && v < 1 ? "<1" : String(Math.round(v)); };
  return (
    <div className="qk-hero">
      <div className="qk-hero-in">
        <div className="qk-hero-l">
          <div className="qk-hero-tag"><span className="mk"><i /></span>{t("Iris · 客户管家 · 实时")}</div>
          {total > 0 ? (
            <div className="qk-hero-big"><span className="n"><CountUp text={String(big)} ms={1000} /></span>
              <span className="cap"><b>{riskN ? t("位客户有流失风险") : t("位 VIP 客户")}</b>
                {`${t("在管客户")} ${total} · ${t("占比")} ${pctTxt(big)}%`}</span></div>
          ) : (<>
            <div className="qk-hero-h">{rows ? t("还没有客户数据") : t("读取中…")}</div>
            <div className="qk-hero-p">{t("导入客户后，这里会按关系远近显示每一位客户")}</div>
          </>)}
          <div className="qk-hero-acts">
            <button type="button" className="qk-obtn" onClick={onDetail} style={{ height: 30, padding: "0 12px", fontSize: 12.5, cursor: "pointer", fontFamily: "inherit" }}>{t("客户明细")}</button>
            {riskN > 0 && <span className="qk-hero-link" role="button" tabIndex={0} onClick={() => onAsk(t("让 Iris 针对流失风险客户给出挽回方案"))}
              onKeyDown={(e) => { if (e.key === "Enter") onAsk(t("让 Iris 针对流失风险客户给出挽回方案")); }}>{t("让 Iris 出挽回方案 →")}</span>}
          </div>
        </div>
        {total > 0 && (
          <div className="qk-hero-m" onMouseLeave={() => setFocus(-1)}>
            <div className="qk-hero-cap">{t("客户分布 · 按关系远近")}</div>
            <div className="qk-hero-strip">
              {TIERS.map((tr, i) => (
                <div key={tr.k} className={`qk-tier${focus === i ? " on" : ""}${focus >= 0 && focus !== i ? " dim" : ""}`} onMouseEnter={() => setFocus(i)}
                  style={{ ["--i" as any]: i, ["--c" as any]: tr.c, ["--p" as any]: `${cnt[tr.k] ? Math.max(2, pct(cnt[tr.k])) : 0}%` }}>
                  <span className="lb"><i />{t(tr.k)}</span>
                  <span className="n"><CountUp text={String(cnt[tr.k])} ms={900} /></span>
                  <span className="bar"><b /></span>
                  <span className="pc">{pctTxt(cnt[tr.k])}%</span>
                </div>
              ))}
            </div>
          </div>
        )}
        <div className="qk-hero-r" ref={host}>
          {rows && rows.length > 0 ? <canvas ref={cv} /> : <div className="qk-hero-empty">{rows ? t("暂无客户数据") : t("读取中…")}</div>}
          <span ref={tagRef} className="qk-hero-tagx" aria-hidden="true"><span ref={tagName} /><em ref={tagMeta} /></span>
        </div>
      </div>
    </div>
  );
}
