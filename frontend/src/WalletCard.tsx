// 侧栏积分卡·原地展开充值（样板「原地展开」落地）：点「充值积分」卡片原地长高，内容依次浮现；计费只按积分：原来卡头右侧
// 的月费随服务费取消，卡头改「AI 积分 · 按用量扣」。兑换码走真接口 redeemCdk（兑完重拉订阅）；没有兑换码 → renewRequest
// 通知服务台；✕ 收起（先淡出再收高）。积分像素格：余额下一条两行方块量表 + 「约可用 N 天」（父组件用真实余额与近 30 天
// 用量算好传入；算不出不显示）。兑换码 / 通知服务台两个接口都只给老板（员工点了只会 403）→ canRedeem=false 时不出「充值
// 积分」入口，只看余额。
import { useLayoutEffect, useRef, useState } from "react";
import { api } from "./api";
import { t, td } from "./i18n";
import { demoUnavailable } from "./publicDemo";   // 公开演示版：兑换 / 通知服务台都不提供（只在 __PUBLIC_DEMO__ 里用）
import { useCommunity } from "./edition";
import Morph from "./Morph";
import { PxMeter, PxSpin } from "./PixelKit";

export default function WalletCard({ pointsTxt, fuel, demo, canRedeem = true, ping, onRedeemed }: {
  pointsTxt: string; fuel?: { frac: number; low: boolean; txt: string } | null; demo: boolean; canRedeem?: boolean; ping: (m: string) => void; onRedeemed: () => void;
}) {
  const [open, setOpen] = useState(false);
  const [shown, setShown] = useState(false);
  const [code, setCode] = useState("");
  const [st, setSt] = useState<"idle" | "busy" | "ok">("idle");
  const [okTxt, setOkTxt] = useState("");
  const card = useRef<HTMLDivElement>(null);
  const inp = useRef<HTMLInputElement>(null);
  const h0 = useRef(0);
  const animate = (change: () => void) => {
    const el = card.current; if (!el) { change(); return; }
    h0.current = el.getBoundingClientRect().height;
    change();
  };
  useLayoutEffect(() => {   // 高度弹簧：旧高度 → 新高度
    const el = card.current; if (!el || !h0.current) return;
    const h1 = el.getBoundingClientRect().height;
    el.style.height = `${h0.current}px`; void el.offsetHeight; el.style.height = `${h1}px`;
    const id = window.setTimeout(() => { el.style.height = ""; }, 560);
    h0.current = 0;
    return () => window.clearTimeout(id);
  }, [open]);
  const expand = () => {
    animate(() => setOpen(true));
    requestAnimationFrame(() => requestAnimationFrame(() => setShown(true)));
    window.setTimeout(() => inp.current?.focus({ preventScroll: true }), 380);
  };
  const collapse = () => {
    setShown(false);
    window.setTimeout(() => { animate(() => setOpen(false)); setSt("idle"); setCode(""); }, 170);
  };
  const redeem = async () => {
    const c = code.trim();
    if (!c) { inp.current?.focus(); ping(t("先输入兑换码")); return; }
    if (__PUBLIC_DEMO__) { demoUnavailable(); return; }
    if (demo) { ping(t("兑换成功示意（演示）")); return; }
    if (st === "busy") return;
    setSt("busy");
    try {
      const r: any = await api.redeemCdk(c);
      const pN = Number(r?.points_granted ?? r?.points ?? 0);
      setOkTxt(pN ? `${t("已到账")} +${pN.toLocaleString()}` : t("兑换成功"));
      setSt("ok"); onRedeemed();
      window.setTimeout(collapse, 1600);
    } catch (e: any) {
      setSt("idle"); ping(e?.detail ? td(e.detail) : t("兑换码无效或已使用"));
    }
  };
  const community = useCommunity();
  const askDesk = async () => {
    if (__PUBLIC_DEMO__) { demoUnavailable(); return; }
    if (demo) { ping(t("演示模式 · 登录后可用")); return; }
    try { await api.renewRequest(12, "recharge"); ping(t("已通知服务台安排充值")); } catch (e: any) { ping(e?.detail || t("操作失败，请重试")); }
  };
  if (community) return null;   // 社区版不收积分
  return (
    <div ref={card} className={`qk-wallet${open ? " open" : ""}${shown ? " shown" : ""}`}>
      {/* 马来语「Mata AI · Bayar ikut penggunaan」放不下——标题不拆行，右侧说明换到下一行（中文一行放得下＝与原来一样） */}
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", fontSize: 13, flexWrap: "wrap", columnGap: 8 }}>
        <span style={{ fontWeight: 600, whiteSpace: "nowrap" }}>{t("AI 积分")}</span>
        {open ? <button type="button" className="qk-wallet-x" aria-label={t("收起")} onClick={collapse}>✕</button>
          : <span style={{ color: "#8b8996" }}>{t("按用量扣")}</span>}
      </div>
      <div style={{ fontSize: 12, color: "#8b8996", margin: "7px 0 0" }}>{t("积分")} <b style={{ color: "#18171d", fontWeight: 600, fontVariantNumeric: "tabular-nums" }}>{pointsTxt}</b></div>
      {fuel && <div className={`qk-fuel${fuel.low ? " low" : ""}`} style={{ marginTop: 8 }}>
        <PxMeter frac={fuel.frac} tone={fuel.low ? "warn" : "acc"} title={fuel.txt} />
        <div className="cap" style={{ justifyContent: "flex-end" }}><b>{fuel.txt}</b></div>
      </div>}
      {open && canRedeem && (
        <div className="qk-wallet-body">
          <div className="qk-wallet-row" style={{ ["--i" as any]: 0 }}>
            <input ref={inp} id="qk-wallet-cdk" value={code} onChange={(e) => setCode(e.target.value)} onKeyDown={(e) => { if (e.key === "Enter") void redeem(); }}
              placeholder={t("输入积分兑换码")} aria-label={t("积分兑换码")} autoComplete="off" />
          </div>
          <div className="qk-wallet-row" style={{ ["--i" as any]: 1 }}>
            <button type="button" className="qk-pri" onClick={() => void redeem()} style={{ width: "100%", height: 32, fontSize: 12.5, fontFamily: "inherit", cursor: "pointer", display: "flex", justifyContent: "center", alignItems: "center" }}>
              <Morph k={st}>{st === "busy" ? <span style={{ display: "inline-flex", alignItems: "center", gap: 7 }}><PxSpin />{t("兑换中")}</span> : st === "ok" ? <>✓ {okTxt}</> : t("兑换")}</Morph>
            </button>
          </div>
          <div className="qk-wallet-row" style={{ ["--i" as any]: 2, fontSize: 12, color: "#8b8996", textAlign: "center" }}>
            {t("没有兑换码？")}<span className="qk-link" role="button" tabIndex={0} onClick={() => void askDesk()} style={{ color: "#6d28d9", cursor: "pointer" }}>{t("通知服务台")}</span>
          </div>
        </div>
      )}
      {!open && canRedeem && (
        <button type="button" className="qk-obtn" onClick={expand} style={{ width: "100%", marginTop: 10, height: 32, fontSize: 12.5, fontWeight: 600, fontFamily: "inherit", cursor: "pointer" }}>{t("充值积分")}</button>
      )}
    </div>
  );
}
