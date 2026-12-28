// 隔离与演练 ›「渠道试运行」（只老板）。试运行＝只接待测试名单，真客户的消息先不回（只计数）。新接的渠道进不进试运行看
// 后端 on_connect_default（CHANNEL_TRIAL_ON_CONNECT·出厂关＝接通即对真客户回复）——说明按它分两种写法；从没试运行过的渠
// 道（没有 started_at）按钮叫「开始试运行」、标签不写「已正式上线」。进测试名单：在这个渠道里把测试码发给我们的账号即可。
// 确认没问题点「正式上线」（要再验身）。确认一律 uiConfirm。
import { useCallback, useEffect, useState } from "react";
import { copyText } from "./copyText";
import { uiConfirm } from "./confirm";
import { t, td, useLang, tn } from "./i18n";
import { iso } from "./isolationApi";
import { LoadFail, loadErrMsg } from "./panelState";
import { QsBtn, QsCard, QsDot, QsPill, QsRow, QsSkelRow } from "./SysUI";

export default function ChannelTrialPanel({ demo, notify }: { demo?: boolean; notify: (m: string) => void }) {
  useLang();
  const [d, setD] = useState<any>(null);
  const [ls, setLs] = useState<"loading" | "ok" | "old" | "err">(demo ? "ok" : "loading");
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState("");
  const load = useCallback(async () => {
    if (demo) { setD({ items: [{ channel: "telegram", name: "Telegram", configured: false, on: false, testers: 0, ignored: 0 }], code_hours: 24 }); setLs("ok"); return; }
    try { setD(await iso.channelTrial()); setLs("ok"); } catch (e: any) { setLs(e?.status === 404 ? "old" : "err"); setErr(loadErrMsg(e)); }
  }, [demo]);
  useEffect(() => { load(); }, [load]);
  const act = async (ch: string, kind: "start" | "code" | "live", first = false) => {
    if (busy || demo) { if (demo) notify(t("演示模式下不会真的执行")); return; }
    if (kind === "live" && !(await uiConfirm(t("正式上线后，所有人发来的消息都会由 AI 接待。确定吗？")))) return;
    // 重新试运行＝真客户发来的消息从这一刻起先不回（只计数）——写清后果再确认；后端要再验身（isolationApi 包 withReauth）
    if (kind === "start" && first) { if (!(await uiConfirm(t("开始试运行后，真客户在这个渠道发来的消息会先不回（只计数），只有测试名单里的对话由 AI 接待，直到你点「正式上线」。确定吗？")))) return; }
    else if (kind === "start" && !(await uiConfirm(t("重新试运行后，真客户在这个渠道发来的消息会先不回（只计数），只有测试名单里的对话由 AI 接待，直到你再点「正式上线」。确定吗？")))) return;
    setBusy(ch + kind);
    try {
      if (kind === "start") await iso.channelTrialStart(ch);
      else if (kind === "code") await iso.channelTrialCode(ch);
      else await iso.channelGoLive(ch);
      await load();
    } catch (e: any) { if (!e?.cancelled) notify(td(String(e?.detail || "")) || t("操作没成功，请稍后再试")); }
    finally { setBusy(""); }
  };
  const copy = async (s: string) => { if (await copyText(s)) notify(t("已复制")); };
  // 只有后端明说「新接的渠道自动进试运行」才写「先只接待测试名单」；没读到 / 关着 → 照实写「接通即对真客户回复」（宁可少说，不许说成有保护）
  const autoTrial = d?.on_connect_default === true;
  const pill = (x: any) => (!x.configured ? "未接通" : x.on ? "试运行中" : x.started_at ? "已正式上线" : "接待中");
  const desc = (x: any) => (x.on ? `${t("测试名单")} ${x.testers} ${t("个对话")} · ${t("试运行期间没回的真实消息")} ${tn(x.ignored, "条")}${x.code ? ` · ${t("测试码")} ${x.code}` : ""}`
    : x.unknown ? t("试运行状态暂时读不到，这期间照常接待真客户")
    : x.configured && !x.started_at ? t("没试运行过：接通后就对真客户回复")
    : undefined);
  return (
    <QsCard title={t("渠道试运行")} sub={autoTrial ? t("新接的渠道先只接待测试名单，真客户的消息先不回；确认没问题再正式上线")
      : t("新接的渠道接通即对真客户回复；要先试一遍请点「开始试运行」")}>
      {ls === "loading" ? [0, 1].map((i) => <QsSkelRow key={i} i={i} />)
        : ls === "old" ? <div className="qs-note">{t("需要升级服务端后才能使用这个功能")}</div>
        : ls === "err" ? <LoadFail msg={err} onRetry={() => { setLs("loading"); void load(); }} color="var(--qs-warn)" />
        : (<>
          <div className="qs-note">{`${t("进测试名单：在这个渠道里把测试码发给我们的账号即可（测试码")} ${d?.code_hours || 24} ${t("小时内有效）。")}`}</div>
          {(d?.items || []).map((x: any, i: number) => (
            <QsRow key={x.channel} i={i} first={i === 0} lead={<QsDot state={!x.configured ? "off" : x.on ? "wait" : "ok"} />}
              title={<>{x.name}<span style={{ marginLeft: 8 }}><QsPill tone={!x.configured ? "off" : x.on ? "acc" : "ok"}>{t(pill(x))}</QsPill></span></>}
              desc={desc(x)}
              right={<div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                {x.on && x.code && <QsBtn sm onClick={() => copy(x.code)}>{t("复制测试码")}</QsBtn>}
                {x.on && <QsBtn sm disabled={!!busy} onClick={() => act(x.channel, "code")}>{t("换测试码")}</QsBtn>}
                {x.on && <QsBtn sm kind="pri" disabled={!!busy} onClick={() => act(x.channel, "live")}>{t("正式上线")}</QsBtn>}
                {!x.on && x.configured && <QsBtn sm disabled={!!busy} onClick={() => act(x.channel, "start", !x.started_at)}>{t(x.started_at ? "重新试运行" : "开始试运行")}</QsBtn>}
              </div>} />
          ))}
        </>)}
    </QsCard>
  );
}
