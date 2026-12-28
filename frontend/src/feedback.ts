// 意见反馈（A：私有化客户机上的反馈也真的发到服务方）。设置页两处（2.0 设置页底部 / 旧版「帮助与反馈」弹层）与「AI 回答
// 不准怎么办」说明里的反馈框共用这一份：后端 /api/dashboard/feedback 回 delivered（已送达）/ queued（客户机暂时连不上中
// 央，已存本机、后台自动重发）；当天到上限 429；既没发出也没存下 503。界面按这四种如实说，不再一律「已提交」。客户可见
// 面：只说「Lucia 服务方」，不出现任何 AI 产品名 / 厂商名。
import { api, hasBackend, isLoggedIn } from "./api";

export const FEEDBACK_MAX = 500;   // 与后端 feedback_relay.MAX_TEXT 同一个数
export const FEEDBACK_NOTE = "这条会发给 Lucia 服务方（只发你写的文字和软件版本号，不带聊天记录、文件和账号信息）。";
// 反馈原文照用户写的发给服务方（是否自动打码待定）——三处输入框下面都提醒一句。
export const FEEDBACK_PRIVACY = "请勿填写客户资料、手机号等个人信息";
// 意见反馈是单向的；要服务方回复和跟进的走工单（「帮助与工单」页）
export const FEEDBACK_TICKET_HINT = "意见反馈是单向的；需要服务方回复和跟进，请到「帮助与工单」提交工单。";

export type FeedbackKind = "sent" | "queued" | "submitted" | "limited" | "fail" | "demo";
export const FEEDBACK_MSG: Record<FeedbackKind, string> = {
  sent: "已发给 Lucia 服务方，谢谢你的反馈",
  queued: "暂时没发出去，已保存，稍后自动重发",
  submitted: "反馈已提交",   // 旧后端（之前）只回 {ok:true}：送没送到服务方它说不清，就只说提交了
  limited: "今天提交的反馈已经很多了，请明天再提交",
  fail: "提交失败，请重试",
  // 公开演示版：反馈发不到任何人那里，不能说「已提交」（正常构建折叠回原句）
  demo: __PUBLIC_DEMO__ ? "演示版不可用" : "反馈已提交（演示）",
};

/** 发一条反馈。返回结果种类；界面用 t(FEEDBACK_MSG[kind]) 显示（中文原文都在三语词典里）。 */
export async function sendFeedback(text: string, category = ""): Promise<FeedbackKind> {
  const txt = (text || "").trim().slice(0, FEEDBACK_MAX);
  if (!txt) return "fail";
  if (!hasBackend() || !isLoggedIn()) return "demo";
  try {
    const r: any = await api.feedback(txt, category);
    if (r && typeof r === "object" && "delivered" in r) return r.delivered ? "sent" : r.queued ? "queued" : "fail";
    return r?.ok ? "submitted" : "fail";
  } catch (e: any) {
    return Number(e?.status) === 429 ? "limited" : "fail";
  }
}
