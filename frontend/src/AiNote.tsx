// 「AI 可能出错」声明——照主流 AI 助手的做法，放在员工和 AI 同事对话的每个输入框下面：2.0 对话中枢（欢迎页与对话中两处）
// /旧版对话中枢 / 安全值守「和 Argus 说」；又加到三个 AI 产出页下面：深度研究报告 / 简历打分结果 / 内容中心（深度研究与
// 简历两壳同一处·内容中心两壳共用一份）。桌面端是同一份前端，不另做。规矩：①客户可见面——只说「AI 同事」，绝不出现任何
// AI 产品名 / 厂商名（锁 test_ai_disclaimer_1112·整份文件扫）；
// ②克制——浅灰小字、不加图标、不随主题抢眼（颜色由调用方传各自的弱文字色）；（B「要有链接，像那样」）：句末带一个「了解
//    更多」——同色下划线，点开产品内的「AI 回答不准怎么办」说明（AiHelp·不外链到任何第三方网站）；
// ③手机宽度——译文按句拆成 inline-block：放不下时在句与句之间换行，不在半句中间断开（中文一句本来就放得下）；
//    text-wrap: balance 让万一要折的那行也左右均匀（老浏览器不认就照常折行，不影响）。
import { Fragment, type CSSProperties } from "react";
import { t, useLang } from "./i18n";
import { showAiHelp } from "./AiHelp";

const MORE: CSSProperties = {
  display: "inline-block", padding: 0, margin: 0, border: 0, background: "none", font: "inherit", color: "inherit",
  textDecoration: "underline", textUnderlineOffset: 2, cursor: "pointer", whiteSpace: "nowrap",
};

export default function AiNote({ color, style }: { color: string; style?: CSSProperties }) {
  useLang();
  const parts = t("AI 同事可能会出错，重要信息请核对。").split(/(?<=[.!?])\s+/);
  return (
    <div role="note" style={{ fontSize: 12, lineHeight: 1.5, color, textAlign: "center", textWrap: "balance", ...style }}>
      {parts.map((p, i) => (
        <Fragment key={i}>{i > 0 ? " " : ""}<span style={{ display: "inline-block" }}>{p}</span></Fragment>
      ))}
      {" "}<button type="button" onClick={showAiHelp} style={MORE}>{t("了解更多")}</button>
    </div>
  );
}
