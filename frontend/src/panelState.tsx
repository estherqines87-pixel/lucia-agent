// 新面板共用的「读不到」状态（前端）。原来组织架构 / 能力 / 额度 / 代批 / 管理员 / 审批中心 / 我的团队 / 安全值守等面板
// 读接口失败时，要么一直「正在载入…」，要么当成「没有数据」——老板会以为真的没有。现在分三种如实说：旧后端没有这组接口（
// 404）→ 提示升级服务端（各面板自己判）；其它失败（网络 / 服务一时不可用 / 后端给了人话）→ 「暂时读不到」+ 后端说明 +
// 「重试」按钮；读到了 → 照常显示。
// 只做呈现与分型：不发请求、不改数据。
import type { CSSProperties } from "react";
import { t, td } from "./i18n";

/** 读接口失败（非 404）时给界面的后端说明：后端给了人话就用它，没有 / 是框架默认英文就空（界面用通用句）。
 *  404 由各面板自己判成「需要升级服务端」（旧后端没有这组接口）。 */
export function loadErrMsg(e: any): string {
  const d = typeof e?.detail === "string" ? e.detail.trim() : "";
  return d && !/^(Not Found|Internal Server Error|Bad Gateway|Service Unavailable|Gateway Timeout)$/i.test(d) ? d : "";
}

/** 「暂时读不到」一行：后端说明（没有就用通用句）+ 重试。color 默认用警示橙（与「需要升级」同色）。 */
export function LoadFail({ msg, onRetry, color, style }: {
  msg?: string; onRetry: () => void; color?: string; style?: CSSProperties;
}) {
  return (
    <div role="alert" data-qk-load-fail
      style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap", padding: "8px 4px", fontSize: 13.5, color: color || "#b45309", ...style }}>
      <span style={{ flex: "1 1 200px", minWidth: 0 }}>{msg ? td(msg) : t("暂时读不到，请稍后再试")}</span>
      <button type="button" className="qs-btn sm" onClick={onRetry}
        style={{ height: 28, padding: "0 10px", borderRadius: 8, fontSize: 13, cursor: "pointer", background: "#fff",
          border: "1px solid #d9d5e3", color: "#2a2733", fontFamily: "inherit", flex: "0 0 auto" }}>{t("重试")}</button>
    </div>
  );
}
