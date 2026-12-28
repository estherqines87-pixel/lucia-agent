// 「隔离与演练」页顶部的三个企业开关（只老板）：只读工具（试算 / 预演 / 以某人视角 / 成本估算 / 隔离区状态·不扣积分）、
// 试验场（试问按积分扣·只读工具闸）、常设攻防演练（出厂关·只用规则探针·不扣积分）。读 / 写都走原有的功能开关接口（改开
// 关要再验身）。打开会用积分的开关前先说每月大约多用多少（confirmFlagCost·读不到估算不挡）。读不到开关状态 → 如实说，不
// 显示成「已关」。
import { useCallback, useEffect, useState } from "react";
import { api } from "./api";
import { confirmFlagCost } from "./CostEstimatePanel";
import { t, useLang } from "./i18n";
import { loadErrMsg } from "./panelState";
import { QsCard, QsRow, QsSkelRow, QsSwitch } from "./SysUI";

const DEFS: Array<[string, string, string]> = [
  ["FF_ISOLATION_CENTER", "隔离与演练（试算 / 预演 / 以某人视角）", "改设置、群发、传资料之前先在这里试算、预演一遍——只读，不改真实数据、不扣积分"],
  ["FF_TRIAL_BENCH", "AI 同事调教试验场", "改个人指令、说话方式、资料之前先试问几句，对比「现在」和「改完」的回答；试问只放行查询，按积分扣（每次问两遍）"],
  ["FF_ATTACK_DRILL", "常设攻防演练", "每周用固定的攻击手法试一遍自己的系统（越权、注入、价格红线），结果只给老板看——只用规则探针，不扣积分"],
];

export default function IsolationSwitches({ demo, notify }: { demo?: boolean; notify: (m: string) => void }) {
  useLang();
  const [flags, setFlags] = useState<Record<string, boolean> | null>(demo ? { FF_ISOLATION_CENTER: true, FF_TRIAL_BENCH: true, FF_ATTACK_DRILL: false } : null);
  const [err, setErr] = useState("");
  const load = useCallback(async () => {
    if (demo) return;
    try { const r = await api.flags(); setFlags(r?.flags || {}); setErr(""); } catch (e: any) { setErr(loadErrMsg(e) || t("暂时读不到，请稍后再试")); }
  }, [demo]);
  useEffect(() => { load(); }, [load]);
  const flip = async (k: string, label: string) => {
    if (!flags) return;
    if (demo) { notify(t("演示模式下不会真的执行")); return; }
    const next = !flags[k];
    if (next && !(await confirmFlagCost(k, label))) return;
    setFlags({ ...flags, [k]: next });
    try { await api.setFlag(k, next); notify(`「${t(label)}」${t(next ? "已开启" : "已关闭")}`); }
    catch (e: any) { setFlags({ ...flags, [k]: !next }); if (!e?.cancelled) notify(t("切换失败，请重试")); }
  };
  return (
    <QsCard title={t("开关")} flat>
      {err ? <div className="qs-note">{err}</div> : !flags ? <QsSkelRow i={0} />
        : DEFS.map(([k, label, desc], i) => (
          <QsRow key={k} i={i} first={i === 0} title={t(label)} desc={t(desc)}
            right={k in flags ? <QsSwitch on={!!flags[k]} label={t(label)} onChange={() => flip(k, label)} />
              : <span style={{ fontSize: 12.5, color: "var(--qs-ink3)" }}>{t("需要升级服务端")}</span>} />
        ))}
    </QsCard>
  );
}
