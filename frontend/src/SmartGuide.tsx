// 智能引导按真实进度画开箱四步：接入飞书 / 上传资料建知识库 / 核对价格红线 / 一键上线。数据只读不判：就绪检查 checks、
// 三道闸 gates、飞书通道 feishuOn、开箱引导状态 onb 都由系统上线页传入（页面已取到·不重复请求）。每一步「算不算完成」不
// 在这里算——由页面用 systemReport.guideSteps() 算好传进来（steps），与页面上的「快速开始」卡是同一份结果；这里只负责把
// 没完成的那一步「还差什么」写清楚。第一个没完成的步骤展开高亮写清「还差什么」+ 直达按钮（导航·不发对话）；其余未完成收
// 起一行。唯一真交给 AI 的动作是底部「让 Esther 带我一步步走」。
import { useEffect } from "react";
import { t, td, useLang } from "./i18n";
import type { GuideStep } from "./systemReport";
import { overlayStyle, boxStyle, primaryBtn, linkStyle, CheckDot } from "./MemoryCompactModal";

const INK = "#18171d", INK2 = "#55535f", INK3 = "#8d8a99", LINE = "#ebe9f1", ACC = "#6d28d9";

type Check = [string, string, boolean];
type Step = { key: string; title: string; done: boolean; doneText: string; missing: string[]; goLbl: string; go: () => void };

export default function SmartGuide({ checks, gates, steps: judged, onb, feishuOn, demo, onClose, onFeishu, onKb, onRedline, onGoLive, onNav, onAskEsther }: {
  checks: Check[];
  gates: any[];
  steps: GuideStep[];          // 四步各自算不算完成（systemReport.guideSteps·与「快速开始」卡同一份）
  onb: any;                    // 开箱引导状态（页面读到的·读不到 = null·只用来写「还差什么」）
  feishuOn: boolean;
  demo?: boolean;
  onClose: () => void;
  onFeishu: () => void;        // 打开配置助手
  onKb: () => void;            // 去知识库
  onRedline: () => void;       // 去知识库的价格红线区
  onGoLive: () => void;        // 留在本页·滚到上线按钮
  onNav: (page: string) => void;
  onAskEsther: () => void;     // 真交给 AI：让 Esther 带着走
}) {
  useLang();
  useEffect(() => {
    const k = (e: KeyboardEvent) => { if (e.key === "Escape") onClose(); };
    window.addEventListener("keydown", k);
    return () => window.removeEventListener("keydown", k);
  }, [onClose]);

  const ck = (re: RegExp) => checks.find((c) => re.test(String(c[0])));
  const gate = (key: string) => gates.find((g: any) => g?.key === key);
  const known = checks.length > 0 || gates.length > 0;
  const ost = String(onb?.state || "none");
  const internal = Number(onb?.internal) || 0;
  const isDone = (k: GuideStep["key"]) => !!judged.find((x) => x.key === k)?.done;

  // ① 飞书：通道已接入=完成；老板选了「暂不用飞书」也算走完（判定在 systemReport.feishuSkipped）
  const s1: Step = {
    key: "feishu", title: t("接入飞书"), done: isDone("feishu"),
    doneText: feishuOn ? t("飞书已接入") : t("已选择暂不用飞书 · 以后随时可在配置助手补接"),
    missing: [ost === "feishu_setup" ? t("还没注册贵司的飞书企业（免费，约 10 分钟），注册好后配置助手会把 AI 同事接进去")
      : ost === "feishu_config" ? t("飞书已注册，还差把 AI 同事们接进飞书")
      : t("还没接入飞书：配置助手带你把 AI 同事们接进飞书")],
    goLbl: t("打开配置助手"), go: onFeishu,
  };

  // ② 知识库：有可检索资料 + 上传的都处理完 + 自测通过
  const kbC = ck(/知识库已建/), filesC = ck(/资料全部处理完/), selfC = ck(/知识库自测/);
  const filesG = gate("files"), selfG = gate("selftest");
  const kbOk = kbC ? kbC[2] : internal > 0 || ["ready", "recognizing"].includes(ost);   // 以下三项只用来写「还差什么」
  const filesOk = filesC ? filesC[2] : filesG ? !!filesG.pass : true;
  const selfOk = selfC ? selfC[2] : selfG ? !!selfG.pass : true;
  const m2: string[] = [];
  if (!kbOk) m2.push(t("知识库里还没有可检索的资料"));
  if (!filesOk) m2.push(`${t("有资料还没处理完")}${(filesC?.[1] || filesG?.reason) ? `：${td(String(filesC?.[1] || filesG?.reason))}` : ""}`);
  if (!selfOk) m2.push(`${t("知识库自测没通过")}${(selfC?.[1] || selfG?.reason) ? `：${td(String(selfC?.[1] || selfG?.reason))}` : ""}`);
  if (!known && !kbOk && !m2.length) m2.push(t("暂时读不到检查结果，打开知识库看一眼"));
  const s2: Step = {
    key: "kb", title: t("上传资料建知识库"), done: isDone("kb"),
    doneText: internal > 0 ? t("知识库有 {n} 份资料").replace("{n}", String(internal)) : t("知识库已建好，资料都处理完了"),
    missing: m2.length ? m2 : [t("知识库里还没有可检索的资料")], goLbl: t("去知识库"), go: onKb,
  };

  // ③ 价格红线：就绪检查里的红线项 + 三道闸里的红线闸都通过
  const rlC = ck(/价格红线/), rlG = gate("redline");
  const rlWhy = (rlC && !rlC[2] && rlC[1]) || (rlG && !rlG.pass && rlG.reason) || "";
  const s3: Step = {
    key: "redline", title: t("核对价格红线"), done: isDone("redline"),
    doneText: t("价格红线已覆盖所有品类"),
    missing: [rlWhy ? td(String(rlWhy)) : known ? t("还有品类没核对") : t("暂时读不到检查结果，打开知识库看一眼")],
    goLbl: t("去核对红线"), go: onRedline,
  };

  // ④ 上线：以真实上线状态为准；没上线时列出其余没通过的就绪项（产品/员工/公司口径等）
  const others = checks.filter((c) => !c[2] && !/知识库已建|资料全部处理完|知识库自测|价格红线/.test(String(c[0])));
  const s4: Step = {
    key: "live", title: t("一键上线"), done: isDone("live"),
    doneText: t("已上线，对外服务中"),
    missing: others.length
      ? [`${t("上线前还差")}：${others.map((c) => t(String(c[0]))).join("、")}`]
      : [t("准备好后点「一键上线」，AI 客服就正式对客接待")],
    goLbl: t("去上线"), go: onGoLive,
  };

  const steps = [s1, s2, s3, s4];
  const doneN = steps.filter((s) => s.done).length;
  const cur = steps.findIndex((s) => !s.done);
  const all = cur < 0;
  const next: Array<[string, string, string]> = [
    ["邀请员工", "把邀请码发给同事，注册后在员工页审批", "员工与权限"],
    ["设置每日晨会", "工作日早上团队自动汇报，可在成本与用量里开关", "成本与用量"],
    ["看经营概览", "成交、营收、待审批一页看全", "经营概览"],
  ];

  return (
    <div style={overlayStyle} onClick={onClose}>
      <div style={{ ...boxStyle, width: "min(580px, 100%)" }} onClick={(e) => e.stopPropagation()} role="dialog" aria-modal="true">
        <div style={{ display: "flex", alignItems: "flex-start", gap: 12, padding: "20px 22px 0" }}>
          <div style={{ flex: 1, minWidth: 0 }}>
            <div style={{ fontSize: 16, fontWeight: 650 }}>{all ? t("四步都已完成，团队已上岗") : t("智能引导")}
              {demo && <span style={{ fontSize: 12, fontWeight: 500, color: INK3, marginLeft: 8 }}>{t("演示")}</span>}</div>
            <div style={{ fontSize: 13, color: INK3, marginTop: 3 }}>{t("4 步完成 {n} 步").replace("{n}", String(doneN))}</div>
          </div>
          <span onClick={onClose} role="button" aria-label={t("关闭")} style={{ cursor: "pointer", color: INK3, fontSize: 16, lineHeight: "22px" }}>✕</span>
        </div>
        <div className={`qk-pxbar${all ? " ok" : ""}`} style={{ height: 4, borderRadius: 99, background: "#f1eff6", margin: "12px 22px 0", overflow: "hidden" }}>{/* 浅色外壳=像素条 */}
          <div style={{ height: "100%", width: `${(doneN / 4) * 100}%`, ["--pw" as any]: `${(doneN / 4) * 100}%`, background: all ? "#15803d" : ACC, borderRadius: 99, transition: "width .5s ease" }} />
        </div>

        <div style={{ padding: "14px 22px 8px", overflowY: "auto", minHeight: 0 }}>
          {steps.map((s, i) => {
            const isCur = i === cur;
            const last = i === steps.length - 1;
            return (
              <div key={s.key} style={{ display: "flex", gap: 12 }}>
                {/* 竖向时间线：圆点 + 连线 */}
                <div style={{ display: "flex", flexDirection: "column", alignItems: "center", width: 22, flex: "0 0 auto", paddingTop: isCur ? 10 : 8 }}>
                  {s.done ? <CheckDot size={20} />
                    : <span style={{ width: 20, height: 20, borderRadius: "50%", boxSizing: "border-box", display: "inline-flex", alignItems: "center",
                      justifyContent: "center", fontSize: 11.5, fontWeight: 650, flex: "0 0 auto",
                      border: `2px solid ${isCur ? ACC : LINE}`, color: isCur ? ACC : INK3, background: "#fff" }}>{i + 1}</span>}
                  {!last && <span style={{ flex: 1, width: 2, minHeight: 10, background: s.done ? "#cfe9d7" : LINE, marginTop: 4 }} />}
                </div>
                <div style={{ flex: 1, minWidth: 0, marginBottom: last ? 0 : 6, borderRadius: 10,
                  padding: isCur ? "10px 12px 12px" : "8px 0", background: isCur ? "#f6f2fd" : "transparent" }}>
                  <div style={{ fontSize: 14, fontWeight: s.done ? 500 : 600, color: s.done || isCur ? INK : INK2 }}>{s.title}</div>
                  {s.done && <div style={{ fontSize: 12.5, color: INK3, marginTop: 2 }}>{s.doneText}</div>}
                  {isCur && (<>
                    <div style={{ fontSize: 12.5, color: INK3, marginTop: 6 }}>{t("还差什么")}</div>
                    {s.missing.map((m, j) => <div key={j} style={{ fontSize: 13.5, color: INK2, lineHeight: 1.6, marginTop: 2 }}>{m}</div>)}
                    <button style={{ ...primaryBtn, marginTop: 10 }} onClick={() => { onClose(); s.go(); }}>{s.goLbl}</button>
                  </>)}
                </div>
              </div>
            );
          })}

          {all && (
            <div style={{ marginTop: 16, borderTop: `1px solid ${LINE}`, paddingTop: 12 }}>
              <div style={{ fontSize: 13, fontWeight: 600, color: INK2, marginBottom: 4 }}>{t("接下来可以")}</div>
              {next.map(([a, b, pg], i) => (
                <div key={a} style={{ display: "flex", alignItems: "center", gap: 12, padding: "9px 0", borderTop: i ? `1px solid ${LINE}` : "none" }}>
                  <div style={{ flex: 1, minWidth: 0 }}>
                    <div style={{ fontSize: 14, fontWeight: 600 }}>{t(a)}</div>
                    <div style={{ fontSize: 12.5, color: INK3, marginTop: 1 }}>{t(b)}</div>
                  </div>
                  <span className="qk-link" style={linkStyle} onClick={() => { onClose(); onNav(pg); }}>{t("去看看")} →</span>
                </div>
              ))}
            </div>
          )}
        </div>

        <div style={{ display: "flex", alignItems: "center", gap: 12, padding: "12px 22px 16px", borderTop: `1px solid ${LINE}`, marginTop: 8 }}>
          <span className="qk-link" style={{ ...linkStyle, color: INK2, fontWeight: 500 }} onClick={() => { onClose(); onAskEsther(); }}>{t("让 Esther 带我一步步走")}</span>
          <span style={{ flex: 1 }} />
          {all && <button style={primaryBtn} onClick={onClose}>{t("完成")}</button>}
          {!all && <span className="qk-link" style={{ ...linkStyle, color: INK3, fontWeight: 500 }} onClick={onClose}>{t("稍后再说")}</span>}
        </div>
      </div>
    </div>
  );
}
