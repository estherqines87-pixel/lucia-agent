// 「助手与自动化 › 预约」。后端 poc_pharma/booking_api.py（shared/booking）。老板 / 经理设好能约什么、哪几天几点、约好
// 通知谁 → 打开后，对外客服 Ann 才会在网页客服 / 海外渠道里帮客户直接约时间。约好的单子在这里看（老板、经理、通知名单里
// 的人），可标完成 / 取消；设了就同时建飞书日程。
import { useCallback, useEffect, useState } from "react";
import { bizApi } from "./bizApi";
import { uiConfirm } from "./confirm";
import { t, td, useLang } from "./i18n";
import { LoadFail, loadErrMsg } from "./panelState";
import { QsBtn, QsCard, QsPill, QsRow, QsSkelRow, QsSwitch } from "./SysUI";
import type { PanelProps } from "./BizHub";

type Kind = { key: string; label: string; minutes: number; capacity: number };
type Item = { id: number; status: string; kind: string; when: string; name: string; contact: string; note: string; calendar: boolean; pruned?: boolean };
const WD = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"];
const ST: Record<string, [string, "ok" | "acc" | "off"]> = { booked: ["已约", "acc"], done: ["已完成", "ok"], cancelled: ["已取消", "off"] };
const DEMO = { enabled: true, can_manage: true, feishu: false, items: [{ id: 1, status: "booked", kind: "上门拜访", when: "2026-11-20 15:00", name: "Lucas Grant",
  contact: "138****78", note: "想看样品", calendar: false }], members: [{ user_id: 5, name: "Olivia Hayes" }],
  config: { enabled: true, kinds: [{ key: "visit", label: "上门拜访", minutes: 60, capacity: 1 }], weekdays: [1, 2, 3, 4, 5], start: "09:00", end: "18:00",
    days_ahead: 14, notify: [5], calendar: false, address: "" } };

export default function BookingPanel({ demo, notify, role }: PanelProps) {
  useLang();
  const [d, setD] = useState<any>(null);
  const [ls, setLs] = useState<"loading" | "ok" | "old" | "err">(demo ? "ok" : "loading");
  const [err, setErr] = useState("");
  const [cfg, setCfg] = useState<any>(null);
  const [busy, setBusy] = useState(false);
  const load = useCallback(async () => {
    if (demo) { setD(DEMO); setCfg(DEMO.config); setLs("ok"); return; }
    try { const r: any = await bizApi.booking(); setD(r); setCfg(r?.config || null); setLs("ok"); }
    catch (e: any) { setD(null); setLs(e?.status === 404 ? "old" : "err"); setErr(loadErrMsg(e)); }
  }, [demo]);
  useEffect(() => { void load(); }, [load]);
  const act = async (fn: () => Promise<any>, ok?: string) => {
    if (demo) { notify(t("演示模式下不会真的执行")); return; }
    if (busy) return;
    setBusy(true);
    try { await fn(); if (ok) notify(t(ok)); await load(); }
    catch (e: any) { notify(td(String(e?.detail || "")) || t("操作没成功，请稍后再试")); }
    finally { setBusy(false); }
  };
  const items: Item[] = d?.items || [];
  const kinds: Kind[] = cfg?.kinds || [];
  const setKind = (i: number, k: Partial<Kind>) => setCfg({ ...cfg, kinds: kinds.map((x, j) => (j === i ? { ...x, ...k } : x)) });
  return (<>
    <QsCard title={t("预约")} sub={t("对外客服帮客户直接约上门、到店、试用的时间；只记时间和联系方式，不报价")}>
      {ls === "loading" ? [0, 1].map((i) => <QsSkelRow key={i} i={i} />)
        : ls === "old" ? <div className="qs-note">{t("需要升级服务端后才能使用预约")}</div>
        : ls === "err" ? <LoadFail msg={err} onRetry={() => { setLs("loading"); void load(); }} color="var(--qs-warn)" />
        : !d?.enabled ? <div className="qs-note">{t("预约功能已关闭（老板可在「助手与自动化」页打开）")}</div>
        : !items.length ? <div className="qs-note">{t("还没有预约。")}</div>
        : items.map((x, i) => (
          <QsRow key={x.id} i={i} first={i === 0} title={`${td(x.kind)} · ${x.when}`}
            tag={<>{" "}<QsPill tone={(ST[x.status] || ST.booked)[1]}>{t((ST[x.status] || ST.booked)[0])}</QsPill>{x.calendar && <>{" "}<QsPill tone="off">{t("已建飞书日程")}</QsPill></>}</>}
            desc={x.pruned ? t("（客户的联系方式和需求已过保留期，已清掉）") : [x.name, x.contact, td(x.note)].filter(Boolean).join(" · ")}
            right={x.status === "booked" || role === "boss" ? <span style={{ display: "inline-flex", gap: 6 }}>
              {x.status === "booked" && <>
                <QsBtn sm disabled={busy} onClick={() => act(() => bizApi.bookingStatus(x.id, "done"), "已更新")}>{t("完成")}</QsBtn>
                <QsBtn sm kind="danger" disabled={busy} onClick={() => act(() => bizApi.bookingStatus(x.id, "cancelled"), "已更新")}>{t("取消预约")}</QsBtn>
              </>}
              {role === "boss" && <QsBtn sm kind="danger" disabled={busy} onClick={async () => { if (await uiConfirm(t("删除这条预约？客户的联系方式和需求会一起删掉，删了找不回来。"))) await act(() => bizApi.bookingDelete(x.id), "已删除"); }}>{t("删除")}</QsBtn>}
            </span> : undefined} />))}
    </QsCard>
    {ls === "ok" && d?.enabled && d?.can_manage && cfg && (
      <QsCard title={t("预约设置")} sub={t("设好并打开后，对外客服才会帮客户约时间")}>
        <div style={{ display: "grid", gap: 10, fontSize: 13 }}>
          <label style={{ display: "inline-flex", gap: 8, alignItems: "center" }}>
            <QsSwitch on={!!cfg.enabled} onChange={() => setCfg({ ...cfg, enabled: !cfg.enabled })} label={t("开放在线预约")} />{t("开放在线预约")}
          </label>
          <b>{t("能约什么")}</b>
          {kinds.map((k, i) => (
            <div key={i} style={{ display: "flex", gap: 6, flexWrap: "wrap", alignItems: "center" }}>
              <input className="qs-input" style={{ width: 140 }} maxLength={20} placeholder={t("名字，例如：上门拜访")} value={k.label} onChange={(e) => setKind(i, { label: e.target.value })} />
              <span>{t("每次")}</span><input className="qs-input" style={{ width: 70 }} type="number" min={15} max={480} value={k.minutes} onChange={(e) => setKind(i, { minutes: Number(e.target.value) })} /><span>{t("分钟")}</span>
              <span>{t("同一时段最多")}</span><input className="qs-input" style={{ width: 60 }} type="number" min={1} max={50} value={k.capacity} onChange={(e) => setKind(i, { capacity: Number(e.target.value) })} /><span>{t("位")}</span>
              <QsBtn sm kind="danger" onClick={() => setCfg({ ...cfg, kinds: kinds.filter((_x, j) => j !== i) })}>{t("删除")}</QsBtn>
            </div>))}
          <div><QsBtn sm disabled={kinds.length >= 6} onClick={() => setCfg({ ...cfg, kinds: [...kinds, { key: `k${Date.now().toString(36)}`, label: "", minutes: 60, capacity: 1 }] })}>{t("加一种")}</QsBtn></div>
          <b>{t("营业时间")}</b>
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center" }}>
            {WD.map((w, i) => (
              <label key={i} style={{ display: "inline-flex", gap: 3 }}><input type="checkbox" checked={(cfg.weekdays || []).includes(i + 1)}
                onChange={() => setCfg({ ...cfg, weekdays: (cfg.weekdays || []).includes(i + 1) ? cfg.weekdays.filter((x: number) => x !== i + 1) : [...(cfg.weekdays || []), i + 1] })} />{t(w)}</label>))}
            <input className="qs-input" style={{ width: 90 }} type="time" value={cfg.start} onChange={(e) => setCfg({ ...cfg, start: e.target.value })} />
            <span>–</span>
            <input className="qs-input" style={{ width: 90 }} type="time" value={cfg.end} onChange={(e) => setCfg({ ...cfg, end: e.target.value })} />
          </div>
          <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
            <span>{t("最多提前几天约")}</span>
            <input className="qs-input" style={{ width: 70 }} type="number" min={1} max={90} value={cfg.days_ahead} onChange={(e) => setCfg({ ...cfg, days_ahead: Number(e.target.value) })} />
          </div>
          <input className="qs-input" maxLength={200} placeholder={t("到店地址（可不填，约好后告诉客户）")} value={cfg.address || ""} onChange={(e) => setCfg({ ...cfg, address: e.target.value })} />
          <b>{t("约好了通知谁")}</b>
          <div style={{ display: "flex", gap: 10, flexWrap: "wrap" }}>
            {(d.members || []).map((m: { user_id: number; name: string }) => (
              <label key={m.user_id} style={{ display: "inline-flex", gap: 4 }}><input type="checkbox" checked={(cfg.notify || []).includes(m.user_id)}
                onChange={() => setCfg({ ...cfg, notify: (cfg.notify || []).includes(m.user_id) ? cfg.notify.filter((u: number) => u !== m.user_id) : [...(cfg.notify || []), m.user_id] })} />{m.name}</label>))}
          </div>
          <label style={{ display: "inline-flex", gap: 6, alignItems: "center" }}>
            <input type="checkbox" disabled={!d.feishu} checked={!!cfg.calendar} onChange={() => setCfg({ ...cfg, calendar: !cfg.calendar })} />
            {t("同时建飞书日程")}{!d.feishu && <span className="qs-note">（{t("还没接飞书")}）</span>}
          </label>
          <div><QsBtn kind="pri" disabled={busy} onClick={() => act(() => bizApi.bookingConfig(cfg), "已保存")}>{t("保存")}</QsBtn></div>
        </div>
      </QsCard>)}
  </>);
}
