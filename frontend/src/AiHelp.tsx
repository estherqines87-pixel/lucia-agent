// 「AI 回答不准怎么办」产品内说明（B：「AI 可能出错」每一处都带「了解更多」，像主流 AI 助手那样）。所有声明行（对话框下
// 面四处 + 深度研究 / 简历筛选 / 内容中心三个 AI 产出页）点「了解更多」都打开这一份：为什么会答错 / 怎么核对 / 系统已经
// 替你兜住的几件事 / 发现答错了怎么办（含直接发给服务方的反馈框）。内容照客户手册第 9 节的口径，兜底那几条逐条对过代码
// （锁 test_ai_help_1113）。规矩：①客户可见面——只说「AI 同事」「Lucia 服务方」，绝不出现任何 AI 产品名 / 厂商名，也不外
// 链到任何第三方网站；
// ②确定性渲染、不调 AI、不发请求（只有用户自己点「发给服务方」才发那一条反馈）；③三语全部走词典。
import { useState } from "react";
import { getLang, t, useLang } from "./i18n";
import { QsBtn, QsIcon, QsModal, QsX, mountOverlay } from "./SysUI";
import { useCommunity } from "./edition";   // 社区版没有服务方收反馈
import { FEEDBACK_MAX, FEEDBACK_MSG, FEEDBACK_NOTE, FEEDBACK_PRIVACY, sendFeedback, type FeedbackKind } from "./feedback";

type Item = { b: string; d: string };
type Sec = { icon: string; title: string; items: Item[]; warn?: string };

export const AI_HELP_TITLE = "AI 回答不准怎么办";
export const AI_HELP_SUB = "为什么会答错 · 怎么核对 · 系统兜住了什么 · 答错了怎么办";
export const AI_HELP_INTRO = "AI 同事能替你干很多活，但它说的话不一定都对。「AI 同事可能会出错」这行字不是客套话，请当真。";
export const AI_HELP_SECTIONS: Sec[] = [
  { icon: "sparkle", title: "为什么会答错", items: [
    { b: "不确定的也说得很像真的", d: "AI 说话的语气总是很肯定，哪怕它其实是在猜。听起来越笃定，越要看它有没有依据。" },
    { b: "资料里没有的，它可能会猜", d: "公司资料和系统里查不到的东西，它有时会按常理补一个说法，而不是直接说不知道。" },
    { b: "最新的情况它可能不知道", d: "刚改的规定、刚谈下的条件、刚发生的事，如果还没写进系统或知识库，它会照旧的说。" },
    { b: "理解偏了", d: "问题说得含糊、或者有名字相近的客户和产品时，它可能理解成另一件事。" },
  ] },
  { icon: "check", title: "怎么核对", items: [
    { b: "有出处的说法才算数", d: "让它一并说明是从哪份资料、系统哪里、哪个网页查到的；说不出出处的，按「没核实」对待。" },
    { b: "回到原始资料看一眼", d: "合同条款、制度原文、台账记录、系统里的那条数据——以原件为准。" },
    { b: "重要决定人工再确认", d: "涉及钱（报价、折扣、付款、退款）、合同、对外发布、人事的，AI 给的是草稿和建议，拍板前请人再看一遍。" },
    { b: "价格以系统和正式报价为准", d: "AI 说的价格和系统价格表、公司正式报价对不上时，一律以系统和正式报价为准。" },
  ] },
  { icon: "shield", title: "系统已经替你兜住的几件事", items: [
    { b: "受管制或敏感品类不报价", d: "对话、报价单、合同、演示文稿、台账里，这类品类一律不出现单价；由程序强制执行，关不掉。" },
    { b: "价格只认系统里现查的", d: "报价要当场查系统里的价格表，不凭记忆、不凭以前的报价单；自动记忆不记具体价格数字，改价之后旧价格不会被它记着再说出来。" },
    { b: "没真办，不能说办好了", d: "改价这类操作，如果同事嘴上说「已改好」「已生效」，这一轮系统里却一个操作都没有真的执行，回复末尾会自动加一行「系统核对：……不作数」提醒你。" },
    { b: "改数据、对外发布要有人点头", d: "改价：老板说的直接生效，其他人说的要先审批、审批通过后才生效（老板给设了额度的，额度以内可以直接办）；涉及大额、返点、特批的事先走审批；在对话里让同事改影响全公司的设置（功能开关、员工角色、对外客服每日预算等），先弹一张确认卡，你点「确认」才执行；对外发布的图文和视频谁发都要先过审批，老板在内容中心预览里确认后才发出，发之前还会自动检查受管制品价格、内部用语和绝对化用语。" },
  ], warn: "这些兜底能拦住最要紧的几类错，但拦不住所有错——比如把客户名字记混、把资料里的条款理解偏。重要的事，还是请按上面的办法核对一遍。" },
  { icon: "report", title: "发现答错了怎么办", items: [
    { b: "当场指出来", d: "在同一个对话里直接说「不对，应该是……」，同事会以你在这个对话里最新说的为准（受管制品不报价、权限这类规矩除外，说了也不会变）。" },
    { b: "把错的来源改掉", d: "答错是因为资料过时，就到「知识库」删掉旧资料、传上新版；是它记错了，就到「设置」页的「自动记忆」里改掉或删掉那一条；价格不对，以系统价格为准，需要改就照常走改价。" },
    { b: "告诉服务方", d: "在下面写清楚是哪位同事、大概什么时候、哪类问题答得不对，我们据此排查和改进（不用写客户名字、手机号这些具体资料）；也可以在「设置」里的「意见反馈」写。" },
  ] },
];

/** 纯文本版（测试与「复制」用）。 */
export function aiHelpText(): string {
  const sep = getLang() === "zh" ? "：" : ": ";
  const lines = [t(AI_HELP_TITLE), "", t(AI_HELP_INTRO), ""];
  for (const s of AI_HELP_SECTIONS) {
    lines.push(t(s.title));
    for (const it of s.items) lines.push(`  · ${t(it.b)}${sep}${t(it.d)}`);
    if (s.warn) lines.push(`  ${t(s.warn)}`);
    lines.push("");
  }
  return lines.join("\n");
}

function FeedbackBox() {
  useLang();
  const [txt, setTxt] = useState("");
  const [busy, setBusy] = useState(false);
  const [res, setRes] = useState<FeedbackKind | "">("");
  const community = useCommunity();
  const send = async () => {
    if (busy || !txt.trim()) return;
    setBusy(true);
    const k = await sendFeedback(txt, "ai_answer");
    setBusy(false); setRes(k);
    if (k === "sent" || k === "queued" || k === "submitted" || k === "demo") setTxt("");
  };
  const tone = res === "limited" || res === "fail" ? "var(--qs-warn)" : "var(--qs-ink3)";
  if (community) return null;
  return (
    <div style={{ marginTop: 10, padding: "12px 14px", borderRadius: 12, border: "1px solid var(--qs-line)", background: "#fbfaff" }}>
      <textarea className="qs-input" value={txt} maxLength={FEEDBACK_MAX} onChange={(e) => { setTxt(e.target.value); if (res) setRes(""); }}
        placeholder={t("例：今天上午问销售助理某产品的起订量，它说 10 件，系统里写的是 20 件")} aria-label={t("告诉服务方")}
        style={{ width: "100%", height: 84, padding: "8px 12px", resize: "vertical", boxSizing: "border-box", lineHeight: 1.6, display: "block" }} />
      <div style={{ fontSize: 12.5, color: "var(--qs-ink2)", lineHeight: 1.6, marginTop: 6 }}>{t(FEEDBACK_PRIVACY)}</div>
      <div style={{ fontSize: 12.5, color: "var(--qs-ink3)", lineHeight: 1.6, marginTop: 2 }}>{t(FEEDBACK_NOTE)}</div>
      <div style={{ display: "flex", alignItems: "center", gap: 10, marginTop: 8, flexWrap: "wrap" }}>
        <QsBtn kind="pri" sm onClick={send} disabled={busy || !txt.trim()}>{busy ? t("提交中…") : t("发给服务方")}</QsBtn>
        <span role="status" style={{ fontSize: 12.5, color: tone }}>{res ? t(FEEDBACK_MSG[res]) : `${txt.length}/${FEEDBACK_MAX}`}</span>
      </div>
    </div>
  );
}

function AiHelpSheet({ onClose }: { onClose: () => void }) {
  useLang();
  const sep = getLang() === "zh" ? "：" : ": ";
  return (
    <QsModal onClose={onClose} width={640} label={t(AI_HELP_TITLE)}>
      <div className="qs-modal-hd" style={{ borderBottom: "1px solid var(--qs-line)" }}>
        <span className="qs-glyph" style={{ width: 40, height: 40, borderRadius: 10 }}><QsIcon name="ask" size={20} /></span>
        <div style={{ flex: 1, minWidth: 0 }}>
          <div style={{ fontSize: 17, fontWeight: 600, lineHeight: "24px" }}>{t(AI_HELP_TITLE)}</div>
          <div style={{ fontSize: 13, color: "var(--qs-ink3)", marginTop: 2 }}>{t(AI_HELP_SUB)}</div>
        </div>
        <QsX onClick={onClose} />
      </div>
      <div className="qs-modal-bd qs-doc">
        <div style={{ fontSize: 13.5, color: "var(--qs-ink2)", lineHeight: 1.7, marginTop: 12 }}>{t(AI_HELP_INTRO)}</div>
        {AI_HELP_SECTIONS.map((s, i) => (
          <div key={s.title} className="qs-in" style={{ ["--i" as any]: i }}>
            <h3><QsIcon name={s.icon} />{t(s.title)}</h3>
            <ul>{s.items.map((it) => <li key={it.b}><b style={{ color: "var(--qs-ink)", fontWeight: 600 }}>{t(it.b)}</b>{sep}{t(it.d)}</li>)}</ul>
            {s.warn && <div style={{ fontSize: 13, color: "var(--qs-warn)", lineHeight: 1.7, marginTop: 8 }}>{t(s.warn)}</div>}
            {i === AI_HELP_SECTIONS.length - 1 && <FeedbackBox />}
          </div>
        ))}
        <div style={{ height: 8 }} />
      </div>
      <div className="qs-modal-ft">
        <span style={{ flex: 1 }} />
        <QsBtn kind="pri" onClick={onClose}>{t("完成")}</QsBtn>
      </div>
    </QsModal>
  );
}

/** 打开「AI 回答不准怎么办」（确定性·不调 AI）。所有「AI 可能出错」声明的「了解更多」都调它。 */
export function showAiHelp(): void {
  mountOverlay((close) => <AiHelpSheet onClose={close} />);
}
