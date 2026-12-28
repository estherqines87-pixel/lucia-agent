// 系统页「视频引擎」（专业视频 后半）：增强版（显卡加速）/ 增强版 / 标准版 + 能处理哪些专业素材。全设备适配：所有客户机
// 都有渲染容器 → 增强版（NVIDIA 显卡加速 / Intel 加速 / AMD 加速 / CPU），说明行 = 人话 + 专业名词（NVENC / Quick Sync
// Video / VA-API / libx264·libx265）+ 显卡型号。旧后端没有 accel → 按 hw 推（显卡加速 / CPU）。数据 = GET
// /api/content/video-engine（后端 render_remote.status → content_api.engine_view·只在真实探测通过后才列能力）。两壳（
// ModuleDetail / LiquidModules）共用这一个组件（同 ContentCenter 做法），颜色走 SysUI 的 qs 令牌；旧后端没有这个端点 →
// 不显示。只出人话与专业名词（编码名 / 色彩标准名 / 显卡型号），不出内部叫法。ProRes RAW 开放，界面出现 ProRes 字样处要
// 能看到商标归属说明 → 本卡片底部放完整一句（法务定稿后替换·中文原文与后端 render_remote.PRORES_TRADEMARK_NOTICE 逐字相
// 同·英 / 马在词典）。将来的「开源许可」页复用这个常量。
import { api, useApiData } from "./api";
import { t, td, tf, useLang } from "./i18n";
import { QsCard, QsIcon, QsPill, QsRow, QsStatus } from "./SysUI";

type Cap = { key: string; label: string };
export type VideoEngineInfo = {
  engine?: string; key?: string; label?: string; hw?: boolean; gpu?: string; pro?: Cap[]; closed?: Cap[];
  accel?: string; tech?: string;
  log_restore?: { look?: string; looks?: Cap[] };
};

export const PRORES_TM_NOTICE = "Apple ProRes 和 ProRes RAW 是 Apple Inc. 的商标；本产品与 Apple 无关联、未获 Apple 认可。";

// 演示模式：展示增强版的样子（真实租户一律以后端探测为准）
export const DEMO_VIDEO_ENGINE: VideoEngineInfo = {
  engine: "render", key: "render_nvidia", label: "增强版（NVIDIA 显卡加速）", hw: true, gpu: "NVIDIA GeForce RTX 4070",
  accel: "nvidia", tech: "NVENC",
  pro: [{ key: "log_restore", label: "Log 自动还原（S-Log3 / V-Log / D-Log / Canon Log 2·3 / Apple Log / Blackmagic Film）" },
    { key: "apv", label: "三星 APV" }, { key: "prores_raw", label: "Apple ProRes RAW" }],
  closed: [],
  log_restore: { look: "soft709", looks: [{ key: "soft709", label: "Rec.709（柔和高光）" }] },
};

// 谁在加速 → 一句人话（专业名词 tech 由后端给·不翻译）
function accelDesc(accel: string): string {
  if (accel === "nvidia") return t("成片用 NVIDIA 显卡编码");
  if (accel === "intel") return t("成片用 Intel 核显编码");
  if (accel === "amd") return t("成片用 AMD 显卡编码");
  if (accel === "gpu") return t("成片用显卡编码");
  return t("成片在独立的渲染服务里用处理器（CPU）编码");
}

export default function VideoEngineCard() {
  useLang();
  const { data } = useApiData<VideoEngineInfo>(api.videoEngine, DEMO_VIDEO_ENGINE);
  const v = data || {};
  if (!v.label) return null;                       // 旧后端（没有这个端点）/ 还在拉：不显示
  const on = v.engine === "render";
  const look = (v.log_restore?.looks || []).find((x) => x.key === v.log_restore?.look)?.label || "";
  const pro = on ? v.pro || [] : [];
  const closed = on ? v.closed || [] : [];
  const accel = v.accel || (v.hw ? "gpu" : "cpu");
  const desc = on ? [accelDesc(accel), v.tech || "", v.hw ? v.gpu || "" : ""].filter(Boolean).join(" · ")
    : t("成片用本机处理器处理");
  return (
    <QsCard title={t("视频引擎")} sub={td(v.label)}>
      <QsRow i={0} first lead={<span className="qs-glyph"><QsIcon name={v.hw ? "bolt" : "server"} /></span>}
        title={td(v.label)} desc={desc} right={<QsPill tone={on ? "ok" : "na"}>{on ? t("已开启") : t("未开启")}</QsPill>} />
      {pro.map((p, i) => (
        <QsRow key={p.key} i={i + 1} lead={<QsStatus state="ok" />} title={td(p.label)}
          desc={p.key === "log_restore" && look ? tf("成片观感：{x}", { x: td(look) }) : undefined} />
      ))}
      {closed.map((p, i) => (
        <QsRow key={p.key} i={pro.length + i + 1} lead={<QsStatus state="off" />} title={td(p.label)}
          desc={t("引擎能处理，这台服务器的设置里没有开放")} />
      ))}
      <div className="qs-note" style={{ padding: "6px 0 2px" }}>
        {on ? t("能处理的专业素材以实际检测为准。")
          : t("标准版能处理常见的相机与手机视频（H.264 / H.265 / ProRes / DNxHR）。Log 自动还原、三星 APV 等专业素材需要开启增强版，请联系服务商。")}
      </div>
      <div className="qs-note" style={{ padding: "0 0 6px" }}>
        {t("4K 及以上或高码率的素材会自动生成代理文件：预览和素材库播放更快，成片仍用原片。")}
      </div>
      <div className="qs-note" style={{ padding: "0 0 10px", fontSize: 12 }}>{t(PRORES_TM_NOTICE)}</div>
    </QsCard>
  );
}
