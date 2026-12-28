// 内容中心两壳共享组件（GoalsPanel 同款惯例）：ModuleDetail / LiquidModules 各自只传色令牌（QS_VARS）与 toast，功能一比
// 一只换外观。页面：列表（按天分组·状态胶囊·筛选）→ 一条内容（编辑 / 素材 / 成片 / 发布前检查 / 老板「预览并确认」/ 发
// 布）。铁律：
// · 按钮显隐一律以后端 DraftView.can 为准（前端不自己推权限）；后端再兜一道 403/409。
// · 谁发都要过审批：老板自己写的也一样「提交审批」→「待老板确认」→ 在同一页「预览并确认」里点「确认发布」（带内容指纹）。
// · 抖音/小红书没有给普通企业的自动发布接口：只出素材包，人在手机 App 里点发布；「分享到 App」=系统官方分享面板，不是自动化。
// · 文件一律带鉴权 fetch 成 blob（桌面端 file:// 跨源·<img>/<video src> 带不上会话头），离开内容中心统一 revoke。
// · 导航/查看类按钮全是前端确定性动作，绝不交给 AI；鼠标经过只高亮，绝不弹东西；客户可见面只许积分口径（不出现模型名、厂商名与内部计量）。
// · 演示模式（未连后端/未登录）：5 条行业中性的演示内容，所有动作只改本地状态，不发请求。Facebook 主页 / Instagram /
// Threads 走官方接口自动发布——目标平台旁按 /api/content/meta 的 publish 显示「自动发布可用 / 未连接（去连接=直接打开发
// 布渠道向导）/ 即将开放」；批准后发布区每个平台一行状态（发布中 / 已发布+打开帖子 /失败+人话原因+下一步按钮）；发布中
// 每 5 秒刷新一次，离开这一页即停。没自动发成的平台照样能下载素材包手动发、标记已发布。TikTok：TikTok 发布界面规范（
// https://developers.tiktok.com/doc/content-sharing-guidelines）逐条落在界面上
// · 草稿里选了 TikTok 才出现「TikTok 发布选项」：可见范围下拉没有默认值（只能人选·视频只有「所有人」）、互动默认不勾且账号关掉的置灰、
//   商业内容披露默认关（打开后至少一项·品牌合作不能「仅自己」）、AI 生成标注默认开、可选发到 TikTok 草稿箱；
// · 老板「预览并确认」里多一块 TikTok 确认：每次打开都现调 creator-info（发到哪个账号/可选项/账号设置），选项可最后调整
//   ——：改了不用重新提交，「确认发布」直接带改后的选项 + 同意（后端重算问题、换审批单指纹、按新选项发；并发冲突回 409
//   tt_rebind 原文·重新拉草稿与账号信息）；账号信息现查失败时可选「这次 TikTok 先手动发」（decide 带 tiktok_skip·TikTok
//   一行变待手动 tt_skipped·其它平台照常）；发布声明 + 政策链接放在确认按钮前（《音乐使用确认》一直有，《品牌内容政策》
//   只在勾了品牌合作时出现·与声明文字一致），勾了同意才能点「确认发布」，确认时带上看到的那份选项 + 同意（后端逐字段核
//   对）；
// · 成片带片尾品牌卡 = 规范不允许的品牌标识 → 选了 TikTok 时提前说明，并给确定性按钮「去掉片尾卡重新成片」（end_card: null）；
//   选了 TikTok 时生成视频直接不加片尾卡。
// 国内平台：
// · B站 / 快手 / 微信公众号 / 企业微信客户朋友圈接进同一套「自动发布可用 / 未连接（去连接）/ 即将开放」；视频号永远手动（素材包）；
// · B站投稿设置（分区 / 自制或转载 / 转载来源 / 禁止转载）照 TikTok 做法：分区与版权类型没有默认值、只能人选；
//   老板「预览并确认」里多一块 B站确认：每次打开现查账号与分区表，可最后调整，勾选投稿声明才能确认（改了随确认一起生效）；
// · 企业微信客户朋友圈是半自动：任务推给成员、成员确认后才发表——发布区那一行显示「等成员确认」，成员发完回来标记已发布。
// · 头像是 TikTok 的临时地址：不为它放宽任何 CSP（网页/桌面本来就没限制图片来源才显示；演示站 CSP 只许本站图片 → 退回首字母），
//   不带来源页（referrerPolicy=no-referrer）。
// YouTube：YouTube 开发者政策逐条落在界面上
// · 草稿里选了 YouTube 才出现「YouTube 发布设置」：隐私（公开/不公开/私享）**没有默认值**、是否面向儿童与 AI 合成内容披露也必须人选；
//   定时公开（先私享上传到点自动公开）、类别与语言（选项来自 YouTube 现查）、缩略图（封面图·Shorts 不设）、通知订阅者（默认开）；
//   设置项名称/取值/说明只在后端规则表 settings 定义一次。服务商接口审核前（中央没放行公开）「公开」置灰并说明。
// · 老板「预览并确认」里多一块 YouTube 确认：显示发到哪个频道、今天还能发几条（全体客户共用名额·按企业分配）、设置可最后调整
//   （当场改当场生效）、勾「符合 YouTube 社区准则并同意按这些设置发布到这个频道」才能点「确认发布」；附服务条款与社区准则链接。
// · 发布区：YouTube 结果未知 / 还在处理 →「打开 YouTube Studio」核对（确定性跳转）。
import { HoverGuide } from "./HoverGuide";
import { useEffect, useId, useMemo, useRef, useState, useSyncExternalStore, type ComponentType, type CSSProperties, type DragEvent, type ReactNode } from "react";
import { contentApi, contentChunkDeps, contentFileBlob, contentFileUrl, contentRevokeAll, contentUploadMedia, contentUploads, hasBackend } from "./api";
import { desktopSource, uploadChunked, webSource, type UpSource, type UpView } from "./chunkUpload";
import { ScanLine } from "./ScanBadge";   // C10-1：素材上传查毒结果
import { getLang, t, td, tf, tKnown, useLang } from "./i18n";
import { dayLabel, hm, person, QsKind, RecList, toDate } from "./listKit";
import { mountOverlay, QsBtn, QsCard, QsIcon, QsLink, QsModal, QsPill, QsRow, QsSkelRow, QsSwitch, QsX } from "./SysUI";
import SegSlide from "./SegSlide";
import { PxMeter, PxSpin } from "./PixelKit";
import { uiConfirm } from "./confirm";
import { openPublishConnect, type PublishKey } from "./ChannelConnect";
import { PLATFORM_RULES } from "./platformRules.gen";
import MediaLibrary, { DraftProbeChip, ProbeEditor, useDraftProbes } from "./MediaLibrary";   // 素材库 + 素材识别（G2）
import { type EncoderInfo, type OutForm, outFromSpec, outToBody, type RenderEngineInfo, RenderSpecPanel, type SourceHints } from "./RenderSpec";
import { vpRatio } from "./videoPlan";
import VideoEditPanel, { renderWaitLine } from "./VideoEdit";   // 对话剪辑路 A v1：成片区的剪辑描述 + 草稿预览 / 出终版 / 版本回退；本机出片三种等待态那一句
import AiNote from "./AiNote";   // 「AI 可能出错」+「了解更多」（一条内容页最下面）
import "./contentcenter.css";

// ── 类型（以后端 content_api.view 为准）──────────────────────────────────────
type Can = { edit: boolean; delete: boolean; submit: boolean; decide: boolean; mark_published: boolean; share_pack: boolean };
// kind 多一种 transcode=收下了但暂时剪不了（视频 RAW/私有编码/全景原片）→ transcode 里是按格式写的做法；fmt/fmt_label=
// 格式（如 Canon CR3·MXF）；original=照片 RAW 等另冲了 JPEG 给成片用时的原文件
type Media = { id: string; kind: string; name?: string; label?: string; mime?: string; size?: number; w?: number | null; h?: number | null;
  dur?: number | null; url?: string | null; src?: string; fmt?: string; fmt_label?: string; source?: string;
  transcode?: { key?: string; label?: string; guide?: string } | null; original?: { url?: string; size?: number; fmt?: string } | null };
type Hit = { field?: string; rule: string; label: string; snippet?: string; detail?: string; suggestion?: string };
type Guard = { ok: boolean; blocked: Hit[]; warnings: Hit[]; review?: { state: string; suggestion?: string }; checked_at?: string; body_hash?: string };
// 每个平台的发布结果（以后端 publish_approval 为准）：manual 待手动 / publishing 发布中 / published 已发布 / failed 自动发布没成功
// note=平台给的补充说明（如 TikTok「发布后需要几分钟处理」/选项问题原文）·warn=提醒（如一稿多发）——都是后端固定表原文
type ChanRes = { state: string; by?: string; at?: string; link?: string; manual?: boolean;
  post_id?: string; error?: string; next?: string; kind?: string; code?: string; action?: string; note?: string; warn?: string };
// TikTok 每帖选项（以后端 content_store.norm_tiktok_opts 为准）：privacy_level null = 还没选（没有默认值·只能人选）
type TtOpts = { privacy_level: string | null; allow_comment: boolean; allow_duet: boolean; allow_stitch: boolean;
  commercial: boolean; your_brand: boolean; branded_content: boolean; ai_generated: boolean; to_draft: boolean };
// 草稿视图里的 TikTok 部分（不发 TikTok 为 null）：problems=结构性问题（不现查平台）·consent=老板确认的就是这一份
type TtView = { options: TtOpts | null; problems: string[]; consent: boolean; declaration?: string; post_type?: string };
type TtDiag = { kind: string; title: string; next: string; action: string; code?: string };
// 每帖确认面板现查的账号信息（GET /api/content/drafts/{id}/tiktok/creator-info·每次打开都调）
type TtInfo = { connected: boolean; post_type: string; options: TtOpts; options_saved?: boolean;
  account: { display_name: string; username: string; avatar_url: string };
  privacy_options: Array<{ key: string; label: string }>; interactions: Array<{ key: string; label: string; available: boolean }>;
  max_video_duration_s: number | null; video_duration_s: number | null; draft_supported: boolean; ai_label_supported: boolean;
  ai_note: string; commercial?: { your_brand: string; branded_content: string; hint: string; branded_private: string };
  declaration: string; links: { music_usage: string; branded_content_policy: string };
  processing_note: string; draft_note: string; us_note: string; privacy_labels?: Record<string, string>;
  consent: boolean; problems: string[]; settings_ok: boolean; error: TtDiag | null; fetched_at?: string };
type TtMeta = { privacy_labels: Record<string, string>; labels: Record<string, string>; defaults: TtOpts; us_note: string;
  links: { music_usage: string; branded_content_policy: string } };
// YouTube 每帖设置（以后端 content_store.norm_youtube_opts 为准）：privacy / made_for_kids / synthetic 为 null = 还没选（没有默认值·只能人选）；
// publish_at = 定时公开（UTC·只配「公开」）；category / language 取值来自 YouTube 现查（可不选）
type YtOpts = { privacy: string | null; publish_at: string | null; made_for_kids: boolean | null; synthetic: boolean | null;
  category: string | null; language: string | null; thumbnail: string; notify: boolean };
// 草稿视图里的 YouTube 部分（不发 YouTube 为 null）：problems=结构性问题 + 设置问题（不现查平台）·consent=老板确认的就是这一份
type YtView = { options: YtOpts | null; problems: string[]; consent: boolean; shorts?: boolean; scheduled?: boolean };
// 确认面板现查的频道信息（GET /api/content/drafts/{id}/youtube/channel-info·每次打开都调）
type YtInfo = { connected: boolean; options: YtOpts; options_saved?: boolean;
  channel: { title: string; custom_url: string; thumb_url: string; channel_id?: string };
  problems: string[]; consent: boolean; allow_public: boolean | null; shorts: boolean; scheduled?: boolean;
  categories: Array<{ id: string; title: string }>; languages: Array<{ hl: string; name: string }>;
  quota: { left: number; used: number; share: number; reset_at: number } | null;
  certify: string; shorts_hint: string; quota_hint: string; kids_note?: string;
  links: { terms: string; guidelines: string; studio: string }; error: TtDiag | null; fetched_at?: string };
// 规则表里 YouTube 的每帖设置定义（后端 platform_rules RULES["youtube"]["settings"]·required + default null = 必须人选）
type YtSetting = { key: string; type: string; required?: boolean; default: any; label: string; help?: string;
  only_if?: Record<string, string>; values?: ReadonlyArray<{ v: string; label: string }> };
type YtMeta = { settings?: readonly YtSetting[]; certify?: string; shorts_hint?: string; quota_hint?: string;
  links?: { terms: string; guidelines: string; studio: string } };
// 自动发布状态（/api/content/meta 的 publish·不含任何令牌）：auto=自动发布可用 / coming_soon=即将开放 / not_connected=未连接
type PubState = { state: string; label?: string; reason?: string; account?: string };
// out = 主版本实际规格；variants = 按平台各出的那一版；hints = 素材识别出的 Log / HDR / 高帧率 / 变形；lut = 用着的 LUT
type VideoOut = { w?: number; h?: number; fps?: string; codec?: string; bit_depth?: number; hdr?: string; mp4_size?: number; bit_rate?: number; encoder?: string };
type Video = { spec?: any; render?: { state?: string; mode?: string; progress?: number; error?: string; skipped?: string[];
    // 本机出片：where=wait + wait_reason=confirm = 停在「要改用服务器出片吗」（est_points=大约扣几分·confirm_why=offline 断
    // 开 / other 没接单）：where=desktop（agent_label=在谁的电脑上出）/ wait+offline（prev_label=在等谁的电脑）/
    // wait+no_agent（holder_label=原片在谁的电脑上）
    where?: string | null; wait_reason?: string | null; est_points?: number; confirm_why?: string; confirm_wait?: boolean;
    agent_label?: string; holder_label?: string; prev_label?: string;
    // 终版在员工电脑上出、服务器没有参照预览可比画面 → 老板预览确认页提醒一句（verify=none|self|server）
    verify?: string; desktop_unverified?: boolean }; duration?: number | null; mp4_url?: string | null;
  cover_url?: string | null; srt_url?: string | null; has_timeline?: boolean; package_ready?: boolean;
  out?: VideoOut | null; variants?: Array<VideoOut & { platform: string; url: string }> | null; hints?: SourceHints | null;
  lut?: { name: string; label: string } | null;
  // 对话剪辑：剪辑描述的版本号 / 低清草稿预览（不能发布）/ 终版和现在的剪辑对不上
  edit_rev?: number; preview?: { url?: string | null; cover_url?: string | null; duration?: number | null; rev?: number | null; fresh?: boolean } | null;
  final_stale?: boolean };
export type ContentDraft = {
  id: number; kind: string; kind_label?: string; title: string; body: string; hashtags: string[]; lang: string; channels: string[];
  status: string; status_label?: string; created_by_name?: string; mine?: boolean; created_at?: string | null; updated_at?: string | null;
  media: Media[]; video: Video; guard?: Guard | null; approval_id?: number | null; content_hash: string;
  results: { channels?: Record<string, ChanRes>; approved_by?: string; approved_at?: string; rejected_by?: string; rejected_at?: string;
    reject_note?: string; publishing?: boolean };
  share_pack_ready?: boolean; can: Can; tiktok?: TtView | null; youtube?: YtView | null; bilibili?: BlView | null;
  // 每个已勾选平台一块（后端 platform_rules 判定·mode=这家企业走自动还是手动）+ TikTok 之外各平台已存的每帖设置（只存非默认项）
  platforms?: Array<{ key: string; mode: string }> | null; platform_opts?: Record<string, Record<string, any>> | null;
};
type Meta = { channels: Array<{ key: string; label: string; manual: boolean; auto?: boolean }>; statuses: Array<{ key: string; label: string }>;
  aspects: string[]; langs: string[];
  // image_mb/video_mb/audio_mb=一个请求一次传完的上限；file_mb=各类单文件上限·chunk_mb=分片大小（有它=后端支持分片续传）·
  // free_mb=服务器还能放多少·quota_left_mb=企业素材配额还剩多少（没设=null）
  limits: { image_mb: number; video_mb: number; audio_mb: number; media_per_draft: number;
    file_mb?: { image: number; raw_photo: number; video: number; audio: number }; chunk_mb?: number; single_mb?: number;
    free_mb?: number | null; quota_left_mb?: number | null };
  import?: { enabled: boolean };
  // 中央托管（多租户栈）= 自动发布通道暂不开放，只能下载素材包手动发（后端按部署形态给·旧后端没有 = 不显示）
  hosted_manual_only?: boolean;
  render_ready: boolean; package_ready: boolean; publish?: Record<string, PubState>; tiktok?: TtMeta; youtube?: YtMeta; bilibili?: BlMeta;
  rules?: PlRules; modes?: Record<string, string>; encoder?: EncoderInfo | null;
  // 视频引擎（增强版 = 渲染服务在）+ Log 还原观感（旧后端没有 = 按以前的提示）
  render_engine?: RenderEngineInfo | null; log_restore?: { look?: string; looks?: Array<{ key: string; label: string }> } };
// opts = TikTok 之外各平台的每帖设置（默认值补齐·按规则表 options）
type Form = { kind: string; title: string; body: string; hashtags: string[]; lang: string; channels: string[]; tiktok: TtOpts | null;
  opts: Record<string, Record<string, any>>; youtube: YtOpts | null; bilibili: BlOpts | null };
type ApplyFn = (nd: ContentDraft | null | undefined, reset?: boolean) => void;
type SetDFn = (fn: (x: ContentDraft | null) => ContentDraft | null) => void;
type Toast = (m: string) => void;

// ── 「去预览」：审批台 / 通知中心点了 → 打开内容中心并直接打开那一条（确定性导航·不经 AI）──
let _want: { ticket?: number; id?: number } | null = null;
const _wantSubs = new Set<() => void>();
/** 打开内容中心里的某一条（按审批单号或草稿编号）。调用方随后切到「内容中心」页即可。 */
export function openContentDraft(w: { ticket?: number; id?: number }): void { _want = w; _wantSubs.forEach((f) => f()); }
/** 对外发布审批单（只能在内容中心预览里批准；通用审批台的「批准」要换成「去预览」）。 */
export const PUB_AGENT = "content_pub";
export const isPubApproval = (it: any): boolean => String(it?.agent || "") === PUB_AGENT;

// ── 枚举兜底（后端 meta 拿不到时用·显示名经词典三语）─────────────────────────
const CH_ZH: Record<string, string> = { douyin: "抖音", xiaohongshu: "小红书", facebook: "Facebook", instagram: "Instagram",
  threads: "Threads", tiktok: "TikTok", youtube: "YouTube", wechat_mp: "微信公众号", moments: "朋友圈",
  bilibili: "B站", kuaishou: "快手", wechat_channels: "视频号", wecom_moments: "企业微信客户朋友圈" };
const ST_ZH: Record<string, string> = { draft: "草稿", checking: "检查中", blocked: "未通过检查", ready: "可提交", pending: "待老板确认",
  approved: "已批准待发布", rejected: "已驳回", published: "已发布", partially_published: "部分已发布", failed: "发布失败" };
const TONE: Record<string, "ok" | "bad" | "off" | "wait" | "acc"> = { draft: "off", checking: "wait", blocked: "bad", ready: "acc",
  pending: "acc", approved: "ok", rejected: "bad", published: "ok", partially_published: "ok", failed: "bad" };
const FIELD_ZH: Record<string, string> = { title: "标题", body: "正文", hashtags: "话题", captions: "字幕", shots: "镜头字", end_card: "片尾字" };
const AUTO_LATER = new Set(["facebook", "instagram", "threads", "tiktok", "youtube", "bilibili", "kuaishou"]);   // 第二/三/四期 + 国内平台接官方接口
const PUBLISHED = new Set(["approved", "partially_published", "published"]);
// Facebook 主页 / Instagram / Threads + TikTok + YouTube + 国内四家：走官方接口自动发布（其余仍只出素材包）
const PUB_KEYS = new Set(["facebook", "instagram", "threads", "tiktok", "youtube", "bilibili", "kuaishou", "wechat_mp", "wecom_moments"]);
const pubOf = (meta: Meta | null, k: string): PubState | null => (PUB_KEYS.has(k) ? meta?.publish?.[k] || null : null);
// 自动发布没成功的类别 → 下一步按钮（与后端 channels/diagnose.py KINDS 第三列逐项一致·test_publish_channels_ui_1018 对
// 拍）。平台结果里只带 kind；edit=回去修改 / manual_pack=下载素材包 / check_platform=检查连接（TikTok=打开 TikTok 主页
// 核对）/platform_app=在平台 App 里处理 / reauth=重新连接 / retry=重新提交（发布那一步绝不自动重试，只给人点）/support=
// 联系服务台（确定性说明·不交给 AI）/ ig_settings=在 App 里设好后重新连接 / wa_manager=发布场景不会出现，退回检查连接。
// 起覆盖 KINDS 全部类别（TikTok 刷新令牌/取账号信息失败也会带回连接类的类别，如 app_not_approved）。
const PUB_ACTION: Record<string, string> = {
  content_rejected: "edit", media_invalid: "edit", media_fetch_failed: "retry", quota_exceeded: "manual_pack",
  duplicate: "edit", account_restricted: "platform_app", text_too_long: "edit", result_unknown: "check_platform",
  in_progress: "check_platform", not_connected: "manual_pack", review_pending: "manual_pack", guard_blocked: "edit",
  media_missing: "edit", too_many_media: "edit", mixed_media: "edit", text_only: "edit", processing_timeout: "retry",
  token_invalid: "reauth", permission_missing: "reauth", rate_limited: "retry", network: "retry", other: "retry",
  // TikTok（后端 diagnose.KINDS 同表·test_publish_channels_ui_1018 逐项锁）
  tt_options: "manual_pack", tt_settings_changed: "edit", tt_processing: "check_platform", url_unverified: "manual_pack",
  platform_error: "retry", region_blocked: "support", tt_skipped: "manual_pack",
  relay_too_large: "manual_pack", relay_busy: "retry",
  // YouTube（后端 diagnose.KINDS 同表·test_v1020_youtube 逐项锁）
  yt_options: "manual_pack", yt_quota: "manual_pack", yt_public_locked: "edit", yt_metadata: "edit", yt_copyright: "edit",
  yt_no_channel: "reauth",
  // 连接/授权类（与 KINDS 同表·test_tiktok_ui_1018 锁全表一致）
  number_unverified: "wa_manager", ig_not_linked: "ig_settings", app_not_approved: "support", payment_missing: "wa_manager",
  webhook_failed: "retry", cancelled: "reauth", expired: "reauth", asset_in_use: "support",
  // 国内平台（后端 diagnose.KINDS 同表）
  text_missing: "edit", video_required: "edit", bl_options: "manual_pack", ks_limited: "manual_pack",
  wx_bad_credentials: "reauth", wx_ip_whitelist: "retry", wx_unverified: "manual_pack", wx_video_needs_mass: "manual_pack",
  wecom_no_contact: "retry", wecom_ip: "retry", publishing_pending: "check_platform", moment_task_sent: "check_platform",
};
const MARKABLE = new Set(["manual", "failed"]);   // 与后端 content_api._MARKABLE 一致：手动渠道 + 自动发布没成功的（员工在 App 里补发后标记）
const isPublishing = (d: ContentDraft | null): boolean =>
  !!d && (!!d.results?.publishing || Object.values(d.results?.channels || {}).some((x) => x?.state === "publishing"));
const goCard = (id: string) => {
  const el = typeof document !== "undefined" ? document.getElementById(id) : null;
  const calm = typeof matchMedia === "function" && matchMedia("(prefers-reduced-motion: reduce)").matches;
  el?.scrollIntoView({ behavior: calm ? "auto" : "smooth", block: "start" });
};
const openExt = (url: string) => {   // 外部链接（政策页 / TikTok 主页）：桌面端交给系统浏览器，网页端新标签页
  const dk: any = typeof window !== "undefined" ? (window as any).qkDesktop : null;
  if (dk?.openExternal) dk.openExternal(url); else window.open(url, "_blank", "noopener,noreferrer");
};

// ── TikTok：选项规整 / 帖子类型 / 问题清单——与后端 publish_tiktok 同口径 ─────────────────────
const TT_PRIV = ["PUBLIC_TO_EVERYONE", "MUTUAL_FOLLOW_FRIENDS", "FOLLOWER_OF_CREATOR", "SELF_ONLY"];
const TT_PRIV_ZH: Record<string, string> = { PUBLIC_TO_EVERYONE: "所有人", MUTUAL_FOLLOW_FRIENDS: "互关好友", FOLLOWER_OF_CREATOR: "粉丝", SELF_ONLY: "仅自己" };
// 默认值（与后端 TIKTOK_FLAGS 一致）：可见范围没有默认值；互动都不勾；商业披露关；AI 生成标注开；不发草稿箱
const TT_DEFAULTS: TtOpts = { privacy_level: null, allow_comment: false, allow_duet: false, allow_stitch: false,
  commercial: false, your_brand: false, branded_content: false, ai_generated: true, to_draft: false };
const TT_INTER: Record<string, string> = { allow_comment: "允许评论", allow_duet: "允许合拍", allow_stitch: "允许拼接" };
// 后端 publish_tiktok.MSG 同文（演示态 / 改了还没保存时的即时提示 / 后端没给时的兜底）；英马译文在词典（test_tiktok_ui_1018 逐条对拍后端原文）
const TT_TXT = {
  text_only: "TikTok 不能只发文字，请加图片或视频",
  mixed: "TikTok 一帖不能同时放图片和视频",
  watermark: "TikTok 不允许在内容里加品牌名、标志、水印或链接：请把成片的片尾品牌卡设为「不要」后重新成片",
  no_opts: "还没有设置 TikTok 发布选项（可见范围、互动、商业内容披露）",
  privacy_missing: "请选择 TikTok 可见范围（必须由人手动选择，没有默认值）",
  video_public_only: "TikTok 企业接口发视频只能设为「所有人」可见；不想公开可以改选「发到 TikTok 草稿箱」，在 TikTok App 里自己选可见范围",
  commercial_pick: "已打开「商业内容披露」：请至少勾选「你的品牌」或「品牌合作」中的一项",
  branded_private: "品牌合作内容的可见范围不能设为「仅自己」",
  privacy_unavailable: "所选的可见范围这个 TikTok 账号现在不能用，请重新选择",
  comment_off: "这个 TikTok 账号在 App 里关闭了评论，不能打开「允许评论」",
  duet_off: "这个 TikTok 账号在 App 里关闭了合拍，不能打开「允许合拍」",
  stitch_off: "这个 TikTok 账号在 App 里关闭了拼接，不能打开「允许拼接」",
  draft_scope: "这个 TikTok 授权没有「上传到草稿箱」权限：请重新连接 TikTok 并同意该权限，或改为直接发布",
  decl_music: "发布即表示你同意 TikTok 的《音乐使用确认》",
  decl_branded: "发布即表示你同意 TikTok 的《品牌内容政策》和《音乐使用确认》",
  label_your_brand: "你的内容会被标注为「推广内容」",
  label_branded: "你的内容会被标注为「付费合作」",
  commercial_hint: "需要说明这条内容是推广你自己、第三方，还是两者都有",
  ai_note: "打开后，TikTok 会把这条标注为「创作者标注为 AI 生成」，发出后不能再改",
  ai_photo_na: "TikTok 图集接口没有 AI 生成标注项",
  draft_note: "发到 TikTok 草稿箱时，可见范围、互动、商业披露和 AI 标注由创作者在 TikTok App 里设置后发布；视频的正文也要在 App 里填写",
  note_processing: "TikTok 发布后需要几分钟处理，之后才会出现在账号主页",
  warn_multi: "这条内容同时发到了多个平台：TikTok 不鼓励直接搬运其他平台的内容，下次最好为各平台微调文案",
  us_note: "首期暂不支持美国地区的 TikTok 账号：TikTok 接口不提供账号所在地区，系统无法自动识别，请不要连接美国地区的账号",
  // 结构性问题（规则表判定·TikTok 原文）——草稿改了还没保存时即时提示；与后端 MSG 逐字一致（test_platform_rules_1020）
  multi_video: "TikTok 一帖只能发一个视频",
  too_many_photos: "TikTok 图集一帖最多 35 张图片",
  photo_too_small: "TikTok 图片的长和宽都要至少 360 像素",
  video_caption_long: "TikTok 视频正文（含标题和话题）最多 2200 字，请精简",
  photo_title_long: "TikTok 图集标题最多 90 字，请精简",
  photo_caption_long: "TikTok 图集正文（含话题）最多 4000 字，请精简",
  too_short: "TikTok 视频至少要 3 秒",
  fps_range: "TikTok 视频帧率要在 23～60 帧之间：请重新生成视频（会自动按 TikTok 的范围出一版）",
};
const TT_MSG: Record<string, string> = TT_TXT;   // 规则表 TikTok 检查项的 msg 键 → 原文
const TT_LINKS = { music_usage: "https://www.tiktok.com/legal/page/global/music-usage-confirmation/en",
  branded_content_policy: "https://www.tiktok.com/legal/page/global/bc-policy/en" };
/** 规整（与后端 norm_tiktok_opts 同规则·键序固定好比较）：可见范围只认四个值、不给=null；商业披露关着时两项一律视为没勾。 */
function normTt(o: Partial<TtOpts> | null | undefined): TtOpts {
  const x = { ...TT_DEFAULTS, ...(o || {}) };
  const lv = x.privacy_level ? String(x.privacy_level).toUpperCase() : "";
  const commercial = !!x.commercial;
  return { privacy_level: TT_PRIV.includes(lv) ? lv : null, allow_comment: !!x.allow_comment, allow_duet: !!x.allow_duet,
    allow_stitch: !!x.allow_stitch, commercial, your_brand: commercial && !!x.your_brand, branded_content: commercial && !!x.branded_content,
    ai_generated: x.ai_generated == null ? true : !!x.ai_generated, to_draft: !!x.to_draft };
}
/** video / photo / mixed（图片视频混着）/ ""（只有文字）——与后端 post_type 同口径：短视频看成片，图文看素材。 */
function ttPostType(kind: string, d: ContentDraft | null): string {
  if (kind === "video") return d?.video?.mp4_url ? "video" : "";
  let i = 0, v = 0;
  for (const m of d?.media || []) { if (m.kind === "image") i += 1; else if (m.kind === "video") v += 1; }
  return i && v ? "mixed" : v ? "video" : i ? "photo" : "";
}
const ttEndCard = (kind: string, d: ContentDraft | null): boolean => kind === "video" && !!d?.video?.mp4_url && !!d?.video?.spec?.end_card;
const ttDecl = (o: TtOpts | null): string => (o?.commercial && o?.branded_content ? TT_TXT.decl_branded : TT_TXT.decl_music);
const ttBrandLabel = (o: TtOpts): string => (o.branded_content ? TT_TXT.label_branded : o.your_brand ? TT_TXT.label_your_brand : "");
/** 本地问题清单（后端 option_problems 的选项部分同文）：演示态 / 改了还没保存时即时提示；保存后以后端返回为准。 */
function ttProblems(o: TtOpts | null, pt: string, x: { endCard?: boolean; info?: TtInfo | null } = {}): string[] {
  const out: string[] = [];
  if (!pt) out.push(TT_TXT.text_only); else if (pt === "mixed") out.push(TT_TXT.mixed);
  if (x.endCard) out.push(TT_TXT.watermark);
  if (!o) { out.push(TT_TXT.no_opts); return out; }
  const vDraft = o.to_draft && pt === "video";
  if (o.privacy_level == null && !vDraft) out.push(TT_TXT.privacy_missing);
  else if (pt === "video" && !o.to_draft && o.privacy_level !== "PUBLIC_TO_EVERYONE") out.push(TT_TXT.video_public_only);
  if (o.commercial && !(o.your_brand || o.branded_content)) out.push(TT_TXT.commercial_pick);
  if (o.commercial && o.branded_content && o.privacy_level === "SELF_ONLY" && !vDraft) out.push(TT_TXT.branded_private);
  const info = x.info;
  if (info?.connected && info.settings_ok) {
    if (pt === "photo" && info.post_type === "photo" && o.privacy_level && !info.privacy_options.some((p) => p.key === o.privacy_level)) out.push(TT_TXT.privacy_unavailable);
    const off = (k: string) => info.interactions.some((i) => i.key === k && !i.available);
    if (o.allow_comment && off("allow_comment")) out.push(TT_TXT.comment_off);
    if (pt === "video" && o.allow_duet && off("allow_duet")) out.push(TT_TXT.duet_off);
    if (pt === "video" && o.allow_stitch && off("allow_stitch")) out.push(TT_TXT.stitch_off);
  }
  if (o.to_draft && info?.connected && !info.draft_supported) out.push(TT_TXT.draft_scope);
  return [...new Set(out)];
}
// TikTok 主页（「到平台上核对」用）：只认 @用户名 形状（与后端 _USERNAME 同规则）
const ttProfile = (account?: string): string => {
  const m = /^@?([A-Za-z0-9._]{1,64})$/.exec(String(account || "").trim());
  return m ? `https://www.tiktok.com/@${m[1]}` : "";
};

// ── B站（国内平台）：投稿设置规整 / 问题清单——与后端 content_store.norm_bilibili_opts、publish_bilibili.settings_problems 同口径 ──
type BlOpts = { tid: number | null; copyright: number | null; source: string; no_reprint: boolean };
type BlView = { options: BlOpts | null; problems: string[]; consent: boolean; declaration?: string; auto?: boolean };
type BlPart = { id: number; name: string; children: Array<{ id: number; name: string; desc?: string }> };
// 投稿设置面板现查的账号与分区表（GET /api/content/drafts/{id}/bilibili/info·每次打开都调）
type BlInfo = { connected: boolean; options: BlOpts; options_saved?: boolean; account: { name: string }; partitions: BlPart[];
  copyright_labels?: Record<string, string>; labels?: Record<string, string>; declaration: string; no_api_fields?: string;
  source_hint?: string; consent: boolean; problems: string[]; error: TtDiag | null; fetched_at?: string };
type BlMeta = { copyright_labels: Record<string, string>; labels: Record<string, string>; defaults: BlOpts; declaration: string;
  no_api_fields: string; source_hint: string };
// 默认值（与后端 norm_bilibili_opts({}) 一致）：分区、自制或转载都没有默认值；禁止转载默认关
const BL_DEFAULTS: BlOpts = { tid: null, copyright: null, source: "", no_reprint: false };
// 后端 publish_bilibili.MSG 同文（演示态 / 改了还没保存时的即时提示）；英马译文在词典（test_v1020_cn_platforms 逐条对拍后端原文）
const BL_TXT = {
  no_opts: "还没有设置 B站投稿设置（分区、自制或转载）",
  tid_missing: "请选择 B站分区（必须由人选择，没有默认值）",
  copyright_missing: "请选择「自制」或「转载」（必须由人选择，没有默认值）",
  source_missing: "选了「转载」时要填写转载来源",
  tid_invalid: "所选的 B站分区现在不能用，请重新选择",
  decl: "投稿即表示你确认这条视频由本企业原创或已获得转载授权，并遵守 B站社区规范",
  no_api_fields: "B站接口没有定时发布、AI 生成声明和商业推广声明：需要时请在 B站创作中心补充",
  source_hint: "例如原视频的链接或作者",
  note_review: "已投稿到 B站，审核通过后才对外公开",
};
const BL_CR: Record<string, string> = { "1": "自制", "2": "转载" };
/** 规整（与后端 norm_bilibili_opts 同规则·键序固定好比较）：分区只认正整数、版权类型只认 1/2，不给 = null（绝不替人选）；自制时清空转载来源。 */
function normBl(o: Partial<BlOpts> | null | undefined): BlOpts {
  const x = { ...BL_DEFAULTS, ...(o || {}) };
  const tid = Number(x.tid), cr = Number(x.copyright);
  const copyright = cr === 1 || cr === 2 ? cr : null;
  return { tid: Number.isInteger(tid) && tid > 0 ? tid : null, copyright,
    source: copyright === 2 ? String(x.source || "").replace(/\n/g, " ").trim().slice(0, 200) : "", no_reprint: !!x.no_reprint };
}
/** 投稿设置还差什么（后端 settings_problems 同文同序）；parts=现查到的二级分区编号（连了才有）。 */
function blProblems(o: BlOpts | null, parts?: Set<number> | null): string[] {
  if (!o) return [BL_TXT.no_opts];
  const out: string[] = [];
  if (!o.tid) out.push(BL_TXT.tid_missing); else if (parts && !parts.has(o.tid)) out.push(BL_TXT.tid_invalid);
  if (o.copyright !== 1 && o.copyright !== 2) out.push(BL_TXT.copyright_missing);
  else if (o.copyright === 2 && !o.source.trim()) out.push(BL_TXT.source_missing);
  return out;
}
const blPartIds = (parts: BlPart[] | undefined): Set<number> => new Set((parts || []).flatMap((p) => p.children.map((k) => k.id)));
// 演示分区（取自 B站「分区查询」官方文档的响应样例）
const BL_DEMO_PARTS: BlPart[] = [
  { id: 160, name: "生活", children: [{ id: 21, name: "日常" }, { id: 250, name: "出行" }, { id: 239, name: "家居房产" }, { id: 161, name: "手工" }] },
  { id: 211, name: "美食", children: [{ id: 76, name: "美食制作" }, { id: 212, name: "美食侦探" }, { id: 213, name: "美食测评" }, { id: 215, name: "美食记录" }] },
];
function demoBlInfo(d: ContentDraft): BlInfo {
  const o = d.bilibili?.options ? normBl(d.bilibili.options) : BL_DEFAULTS;
  return { connected: true, options: o, options_saved: !!d.bilibili?.options, account: { name: "Demo Store" }, partitions: BL_DEMO_PARTS,
    copyright_labels: BL_CR, declaration: BL_TXT.decl, no_api_fields: BL_TXT.no_api_fields, source_hint: BL_TXT.source_hint,
    consent: false, problems: blProblems(d.bilibili?.options ? o : null, blPartIds(BL_DEMO_PARTS)), error: null };
}

// 演示：发布渠道与系统状态演示一致（Facebook 主页、TikTok、YouTube、B站已连接 / Instagram、Threads、快手即将开放 / 公众号与企业微信未连接）
const DEMO_PUB: Record<string, PubState> = {
  youtube: { state: "auto", label: "自动发布可用", reason: "", account: "Demo Store" },
  facebook: { state: "auto", label: "自动发布可用", reason: "", account: "Demo Store" },
  instagram: { state: "coming_soon", label: "即将开放", reason: "即将开放：服务商正在完成平台审核", account: "" },
  threads: { state: "coming_soon", label: "即将开放", reason: "即将开放：服务商正在完成平台审核", account: "" },
  tiktok: { state: "auto", label: "自动发布可用", reason: "", account: "@demo.store" },
  bilibili: { state: "auto", label: "自动发布可用", reason: "", account: "Demo Store" },
  kuaishou: { state: "coming_soon", label: "即将开放", reason: "即将开放：服务商正在完成平台审核", account: "" },
  wechat_mp: { state: "not_connected", label: "未连接", reason: "", account: "" },
  wecom_moments: { state: "not_connected", label: "未连接", reason: "", account: "" },
};
const DEMO_META: Meta = {
  channels: Object.keys(CH_ZH).map((k) => ({ key: k, label: CH_ZH[k], manual: DEMO_PUB[k]?.state !== "auto", auto: DEMO_PUB[k]?.state === "auto" })),
  statuses: Object.keys(ST_ZH).map((k) => ({ key: k, label: ST_ZH[k] })),
  aspects: ["9:16", "16:9", "1:1"], langs: ["zh", "en", "ms"],
  limits: { image_mb: 100, video_mb: 300, audio_mb: 300, media_per_draft: 30, file_mb: { image: 100, raw_photo: 1024, video: 512 * 1024, audio: 4096 },
    chunk_mb: 32, single_mb: 300, free_mb: 1.8 * 1024 * 1024, quota_left_mb: null }, render_ready: true, package_ready: true,
  publish: DEMO_PUB, encoder: { family: "cpu", label: "CPU 软件编码", hw: false },
  render_engine: { engine: "render", key: "render_nvidia", label: "增强版（NVIDIA 显卡加速）", pro: [{ key: "log_restore", label: "Log 自动还原" }] },
  log_restore: { look: "soft709", looks: [{ key: "soft709", label: "Rec.709（柔和高光）" }] },
  tiktok: { privacy_labels: TT_PRIV_ZH, defaults: TT_DEFAULTS, us_note: TT_TXT.us_note, links: TT_LINKS,
    labels: { privacy_level: "谁可以看这条", ...TT_INTER, commercial: "商业内容披露", your_brand: "你的品牌", branded_content: "品牌合作",
      ai_generated: "AI 生成标注", to_draft: "发到 TikTok 草稿箱" } },
  youtube: { links: { terms: "https://www.youtube.com/t/terms", guidelines: "https://www.youtube.com/howyoutubeworks/policies/community-guidelines/",
    studio: "https://studio.youtube.com" } },
};
// 演示：需要转码的素材（原文一致·test_v1020_upload 锁）+ 一条没传完、可以接着传的大文件
const DEMO_GUIDE_BRAW = "Blackmagic RAW 暂时不能直接剪辑。相机同时录了 H.264 代理文件的（如 PYXIS、URSA Cine），请传代理文件；"
  + "否则请在 DaVinci Resolve 里导出 ProRes 422 HQ 或 H.265 后再传。";
const DEMO_UPS: Record<number, UpView[]> = {
  106: [{ id: "u_demo000000000000000000a1", label: "C0047_FX6_XAVC-I.MXF", size: 18.4 * 1024 ** 3, chunk_size: 32 * 1024 ** 2, n_chunks: 589,
    received_ranges: [[0, 252]], received_bytes: 253 * 32 * 1024 ** 2, state: "receiving", source: "web", fmt_label: "MXF" }],
};
// 演示：草稿视图里的 TikTok 部分（真实环境由后端 content_api.view 给）
function demoTtView(d: ContentDraft, o?: TtOpts | null): TtView {
  const opts = o !== undefined ? (o ? normTt(o) : null) : (d.tiktok?.options ? normTt(d.tiktok.options) : null);
  const pt = ttPostType(d.kind, d);
  return { options: opts, problems: ttProblems(opts, pt, { endCard: ttEndCard(d.kind, d) }), consent: false, declaration: ttDecl(opts), post_type: pt };
}
// 演示：这几条草稿的 TikTok 账号信息现查失败（授权失效）——走「这次 TikTok 先手动发、其它平台照发」那条路
const DEMO_TT_FAIL = new Set([107]);
// 演示：确认面板现查的账号信息（这个演示账号在 App 里关掉了「拼接」→ 界面置灰）
function demoTtInfo(d: ContentDraft): TtInfo {
  const pt = ttPostType(d.kind, d);
  const opts = d.tiktok?.options ? normTt(d.tiktok.options) : TT_DEFAULTS;
  const inter = [{ key: "allow_comment", label: "允许评论", available: true }, ...(pt === "video"
    ? [{ key: "allow_duet", label: "允许合拍", available: true }, { key: "allow_stitch", label: "允许拼接", available: false }] : [])];
  const base: TtInfo = { connected: true, post_type: pt, options: opts, options_saved: !!d.tiktok?.options,
    account: { display_name: "Demo Store", username: "demo.store", avatar_url: "" },
    privacy_options: (pt === "video" ? ["PUBLIC_TO_EVERYONE"] : TT_PRIV).map((k) => ({ key: k, label: TT_PRIV_ZH[k] })),
    interactions: inter, max_video_duration_s: 600, video_duration_s: pt === "video" ? (d.video?.duration ?? null) : null,
    draft_supported: true, ai_label_supported: pt === "video", ai_note: pt === "video" ? TT_TXT.ai_note : TT_TXT.ai_photo_na,
    commercial: { your_brand: TT_TXT.label_your_brand, branded_content: TT_TXT.label_branded, hint: TT_TXT.commercial_hint, branded_private: TT_TXT.branded_private },
    declaration: ttDecl(opts), links: TT_LINKS, processing_note: TT_TXT.note_processing, draft_note: TT_TXT.draft_note, us_note: TT_TXT.us_note,
    privacy_labels: TT_PRIV_ZH, consent: false, problems: [], settings_ok: true, error: null };
  if (DEMO_TT_FAIL.has(d.id)) {   // 与后端 creator_info 同形：连着，但令牌失效 → 设置没读到、带诊断（文案=发布渠道固定表原文）
    return { ...base, settings_ok: false, privacy_options: [], interactions: [], account: { display_name: "", username: "demo.store", avatar_url: "" },
      problems: d.tiktok?.problems || [], error: { kind: "token_invalid", title: "授权已失效或已被撤销", action: "reauth", code: "40105",
        next: "可能是改过账号密码、在平台上移除了本应用的授权，或授权已过期。请重新授权" } };
  }
  return { ...base, problems: ttProblems(d.tiktok?.options ? opts : null, pt, { endCard: ttEndCard(d.kind, d), info: base }) };
}

// ── 各平台发布要求：判定纯函数——与后端 shared/platform_rules 同口径（test_platform_rules_1020 用 node 逐条对拍）──
// 规则表本身不在前端写：真实环境用 /api/content/meta 的 rules，演示 / 旧后端用生成的副本 platformRules.gen.ts（锁逐字节一致）。
// 这里只把「草稿 → 事实 → 逐条判定 → 说法」照后端实现一遍，好让要求清单随正文 / 素材实时变化（不用每敲一个字问一次后端）。
type PlCheck = { type: string; hard: boolean; n?: number; lo?: number; part?: string; count?: string; when?: string; fmt?: readonly string[];
  msg?: string; must: string; advise: string; vars: Record<string, string | number>; cur?: string; auto_only?: boolean };
type PlOpt = { key: string; type: string; default: any; label: string; help?: string; when?: string;
  values?: ReadonlyArray<{ v: string; label: string }> };
type PlRule = { key: string; name: string; auto_capable: boolean; checks: readonly PlCheck[]; tips: readonly string[]; options: readonly PlOpt[];
  settings?: readonly YtSetting[] };   // settings：只有 YouTube 有（专用组件渲染）
type PlRules = { platforms: readonly PlRule[]; ui: Record<string, string>; cur: Record<string, string> };
type PlItem = { w?: number | null; h?: number | null; size?: number | null; ext: string; dur?: number | null; fps?: number | null };
type PlFacts = { kind: string; title: string; body: string; hashtags: string[]; images: PlItem[]; videos: PlItem[]; end_card: boolean };
type PlRow = { i: number; type: string; ok: boolean; hard: boolean; cur: number | null; msg: string };
const plTags = (tags: readonly string[] | undefined): string => (tags || []).filter((x) => String(x).trim()).map((x) => `#${x}`).join(" ");
const plPart = (f: { title?: string; body?: string; hashtags?: readonly string[] }, part: string): string => {
  const title = String(f.title || "").trim(), body = String(f.body || "").trim(), tags = plTags(f.hashtags);
  if (part === "title") return title;
  if (part === "body") return body;
  if (part === "body_tags") return [body, tags].filter(Boolean).join("\n\n");
  return [title, body, tags].filter(Boolean).join("\n\n");
};
function plTextLen(s: string, how: string): number {
  if (how === "utf16") return s.length;                       // JS 字符串长度本来就是 UTF-16 编码单元
  if (how === "utf8") return new TextEncoder().encode(s).length;   // YouTube 描述按 UTF-8 字节计
  let n = 0, units = 0;
  for (const ch of s) {                                         // 按码位走（与后端 len() 一致）
    const cp = ch.codePointAt(0) || 0;
    if (how === "threads") n += cp >= 0x1f000 || (cp >= 0x2600 && cp <= 0x27bf) || /\p{So}/u.test(ch) ? new TextEncoder().encode(ch).length : 1;
    else if (how === "half_ascii") units += cp < 128 ? 1 : 2;
    else n += 1;
  }
  return how === "half_ascii" ? Math.floor((units + 1) / 2) : n;
}
const plCount = (s: string, type: string): number => (type === "tags_max" ? (s.match(/#[^\s#]+/g) || []).length
  : type === "mentions_max" ? (s.match(/(?<![A-Za-z0-9._@])@[A-Za-z0-9._]+/g) || []).length
    : new Set(s.match(/https?:\/\/[^\s<>"'）)】]+/g) || []).size);
const plNum = (v: any): number | null => { if (v == null || v === "" || typeof v === "boolean") return null; const f = Number(v); return isFinite(f) && f > 0 ? f : null; };
/** 成片帧率（ffprobe 的「60000/1001」或数字）→ 帧/秒；没有 / 认不出 → null（与后端 platform_rules.fps_num 同口径）。 */
const plFps = (v: any): number | null => {
  if (typeof v === "string" && v.includes("/")) { const [a, b] = v.split("/", 2).map(Number); return a > 0 && b > 0 && isFinite(a / b) ? a / b : null; }
  return plNum(v);
};
const plExt = (name: any): string => { const s = String(name || "").split("/").pop() || ""; return s.includes(".") ? (s.split(".").pop() || "").toLowerCase() : ""; };
/** 草稿（后端形状或界面形状）→ 判定事实：短视频只算成片（没成片 = 没有素材）；图文 = 素材里的图片 / 视频（音频不算）。
 *  platform = 按哪个平台算：短视频取这个平台那一版成片（视图 video.variants）的真实宽高 / 大小，没分版本 = 主版本（
 *  video.out）；之前的老成片没记宽高 → 按规格画幅的比例（只用来判横竖·与后端 content_jobs.video_for 同口径：认不出 = 不
 *  判）。 */
function plFacts(d: { kind?: string; title?: string; body?: string; hashtags?: readonly string[]; media?: readonly any[]; video?: any },
  platform?: string): PlFacts {
  const kind = String(d.kind || "post"), v = d.video || {}, spec = v.spec && typeof v.spec === "object" ? v.spec : {};
  const images: PlItem[] = [], videos: PlItem[] = [];
  if (kind === "video") {
    const mp4 = v.mp4_url || v.mp4;
    if (mp4) {
      const vv = platform && Array.isArray(v.variants) ? v.variants.find((x: any) => x && x.platform === platform && x.url) : null;
      const o = vv || (v.out && typeof v.out === "object" ? v.out : null);
      let w = plNum(o?.w), h = plNum(o?.h);
      if (!w || !h) {
        const m = /^(\d{1,5}(?:\.\d{1,3})?):(\d{1,5}(?:\.\d{1,3})?)$/.exec(String(o?.aspect || spec.aspect || "9:16"));
        [w, h] = m && Number(m[1]) > 0 && Number(m[2]) > 0 ? [Number(m[1]), Number(m[2])] : [null, null];
      }
      videos.push({ w, h, dur: plNum(v.duration), size: plNum(vv ? vv.mp4_size : v.mp4_size), ext: plExt(vv ? vv.url : mp4), fps: plFps(o?.fps) });
    }
  } else {
    for (const m of d.media || []) {
      if (!m || (m.kind !== "image" && m.kind !== "video")) continue;
      const it: PlItem = { w: plNum(m.w), h: plNum(m.h), size: plNum(m.size), ext: plExt(m.name) };
      if (m.kind === "image") images.push(it); else videos.push({ ...it, dur: plNum(m.dur) });
    }
  }
  return { kind, title: String(d.title || ""), body: String(d.body || ""), hashtags: [...(d.hashtags || [])].map(String), images, videos,
    end_card: kind === "video" && !!spec.end_card };
}
const plPostType = (f: PlFacts): string => (f.images.length && f.videos.length ? "mixed" : f.videos.length ? "video" : f.images.length ? "photo" : "");
const PL_WHEN: Record<string, (f: PlFacts) => boolean> = {
  "": () => true, video_post: (f) => plPostType(f) === "video", photo_post: (f) => plPostType(f) === "photo",
  single_video: (f) => f.videos.length === 1 && !f.images.length, carousel: (f) => f.images.length + f.videos.length >= 2,
};
const plVals = (xs: PlItem[], k: "dur" | "size"): number[] => xs.map((x) => x[k]).filter((x): x is number => !!x).map(Number);
/** 逐条判定（只列适用的项·按规则表顺序）：与后端 evaluate() 同口径。 */
function plEval(rule: PlRule, f: PlFacts): PlRow[] {
  const out: PlRow[] = [];
  rule.checks.forEach((c, i) => {
    if (!(PL_WHEN[c.when || ""] || PL_WHEN[""])(f)) return;
    const n = Number(c.n || 0), media = f.images.length + f.videos.length;
    let applies = true, ok = true, cur: number | null = null;
    switch (c.type) {
      case "need_media": ok = media >= 1; break;
      case "no_mixed": ok = plPostType(f) !== "mixed"; break;
      case "media_max": cur = media; ok = cur <= n; break;
      case "photo_max": cur = f.images.length; ok = cur <= n; break;
      case "video_max": cur = f.videos.length; ok = cur <= n; break;
      case "text_max": cur = plTextLen(plPart(f, c.part || "caption"), c.count || "chars"); ok = cur <= n; break;
      case "tags_max": case "mentions_max": case "links_max": cur = plCount(plPart(f, c.part || "caption"), c.type); ok = cur <= n; break;
      case "video_min_s": { const ds = plVals(f.videos, "dur"); applies = !!f.videos.length; ok = ds.every((x) => x >= n); cur = ds.length ? Math.round(Math.min(...ds)) : null; break; }
      case "video_max_s": { const ds = plVals(f.videos, "dur"); applies = !!f.videos.length; ok = ds.every((x) => x <= n); cur = ds.length ? Math.round(Math.max(...ds)) : null; break; }
      case "video_max_mb": applies = !!f.videos.length; ok = plVals(f.videos, "size").every((x) => x <= n * 1024 * 1024); break;
      case "video_format": applies = !!f.videos.length; ok = f.videos.every((x) => (c.fmt || []).map((y) => String(y).toLowerCase()).includes(x.ext)); break;
      case "image_min_side": applies = !!f.images.length; ok = !f.images.some((x) => !!x.w && !!x.h && Math.min(x.w, x.h) < n); break;
      case "no_end_card": applies = f.kind === "video"; ok = !f.end_card; break;
      // 各种帧率：成片帧率在平台官方范围内（lo 没写 = 只有上限）
      case "video_fps": { const rs = f.videos.map((x) => x.fps).filter((x): x is number => !!x); applies = !!rs.length;
        ok = rs.every((r) => r >= Number(c.lo || 0) - 0.001 && r <= n + 0.001); break; }
      // YouTube：只发视频 / 标题必填 / 标题描述不能有 < > / 标签合计（逗号也算·带空格的按加引号计）
      case "need_video": ok = f.videos.length >= 1; break;
      case "need_title": ok = !!plPart(f, "title"); break;
      case "no_angle": ok = !/[<>]/.test(plPart(f, "title")) && !/[<>]/.test(plPart(f, "body_tags")); break;
      case "tags_total": {
        const tg = f.hashtags.filter((x) => String(x).trim());
        cur = tg.reduce((a, x) => a + [...x].length + (x.includes(" ") ? 2 : 0), 0) + Math.max(0, tg.length - 1); ok = cur <= n; break;
      }
      // 国内平台：必填文字 / 只收视频 / 至少 N 个话题 / 话题合计字数（B站 tag 用英文逗号拼成一段）
      case "need_text": ok = !!plPart(f, c.part || "caption"); break;
      case "video_only": ok = f.videos.length >= 1 && !f.images.length; break;
      case "tags_min": { const tg = f.hashtags.filter((x) => String(x).trim()); cur = tg.length; ok = cur >= n; break; }
      case "tags_chars": { const tg = f.hashtags.filter((x) => String(x).trim()); cur = [...tg.join(",")].length; ok = cur <= n; break; }
      default: applies = false;
    }
    if (applies) out.push({ i, type: c.type, ok, hard: !!c.hard, cur, msg: c.msg || "" });
  });
  return out;
}
/** block = 会自动发布 + 官方硬性要求（拦提交）；其余 warn（只提示）——与后端 level() 同口径。 */
const plLevel = (rule: PlRule, c: PlCheck, auto: boolean): "block" | "warn" => (auto && c.hard && rule.auto_capable ? "block" : "warn");
/** 要求清单那一行的说法：官方硬性 + 能自动发布的平台 = 硬性说法；手动平台 / 建议项 = 建议口吻（返回模板，界面再 tf 三语）。 */
const plRowTpl = (rule: PlRule, c: PlCheck): string => (c.hard && rule.auto_capable ? c.must : c.advise);
/** 没满足的那条（问题提示）的说法：要拦的（block）用硬性说法，只提示的（warn）用建议口吻——与后端 problem_text 同口径（块里不带平台名）。 */
const plProblemTpl = (c: PlCheck, lv: string): string => (lv === "block" ? c.must : c.advise);
/** 每帖设置规整（与后端 norm_options 同口径）：只认登记的键与取值，跟默认值相同的不留（全是默认 = 空）。 */
function plNormOpts(rule: PlRule, raw: Record<string, any> | null | undefined): Record<string, any> {
  const out: Record<string, any> = {};
  for (const o of rule.options) {
    const v0 = raw ? raw[o.key] : undefined;
    if (v0 == null) continue;
    const v = o.type === "bool" ? !!v0 : String(v0).trim();
    if (o.type !== "bool" && !(o.values || []).some((x) => x.v === v)) continue;
    if (v !== o.default) out[o.key] = v;
  }
  return out;
}
function plFullOpts(rule: PlRule, stored: Record<string, any> | null | undefined): Record<string, any> {
  const got = plNormOpts(rule, stored);
  return Object.fromEntries(rule.options.map((o) => [o.key, o.key in got ? got[o.key] : o.default]));
}
// ── 各平台发布要求 判定纯函数 结束 ──

const PL_RULES = PLATFORM_RULES as unknown as PlRules;
const plRules = (meta: Meta | null): PlRules => (meta?.rules?.platforms?.length ? meta.rules : PL_RULES);
const plRule = (meta: Meta | null, k: string): PlRule | undefined => plRules(meta).platforms.find((r) => r.key === k);

// 只判 meta 不判字段——旧后端 / 中转残缺 JSON 的 meta 没有 channels/statuses 时整页崩到错误边界；CH_ZH/ST_ZH 本就是兜底
const chLabel = (meta: Meta | null, k: string) => td(meta?.channels?.find((c) => c.key === k)?.label || CH_ZH[k] || k);
const stLabel = (meta: Meta | null, d: ContentDraft) =>
  td(d.status_label || meta?.statuses?.find((s) => s.key === d.status)?.label || ST_ZH[d.status] || d.status);
const fieldLabel = (f?: string): string => {
  const m = /^([a-z_]+)(?:\[(\d+)\])?/.exec(String(f || ""));
  if (!m || !FIELD_ZH[m[1]]) return "";
  return m[2] != null ? `${t(FIELD_ZH[m[1]])} ${Number(m[2]) + 1}` : t(FIELD_ZH[m[1]]);
};
const listSep = () => (getLang() === "zh" ? "、" : ", ");   // 平台名并列：中文顿号 / 英马逗号
const durTxt = (s?: number | null) => {
  if (s == null || !isFinite(Number(s))) return "";
  const n = Math.max(0, Math.round(Number(s)));
  return `${Math.floor(n / 60)}:${String(n % 60).padStart(2, "0")}`;
};
const captionOf = (d: { title?: string; body?: string; hashtags?: string[] }) =>
  [String(d.title || "").trim(), String(d.body || "").trim(), (d.hashtags || []).map((x) => `#${x}`).join(" ")].filter(Boolean).join("\n\n");
const formOf = (d: ContentDraft | null): Form => ({
  kind: d?.kind || "post", title: d?.title || "", body: d?.body || "", hashtags: [...(d?.hashtags || [])],
  lang: d?.lang || "zh", channels: [...(d?.channels || [])], tiktok: d?.tiktok?.options ? normTt(d.tiktok.options) : null,
  bilibili: d?.bilibili?.options ? normBl(d.bilibili.options) : null,
  opts: Object.fromEntries(PL_RULES.platforms.filter((r) => r.options.length).map((r) => [r.key, plFullOpts(r, d?.platform_opts?.[r.key])])),
  youtube: d?.youtube?.options ? normYt(d.youtube.options) : null,
});
// 各平台每帖设置（TikTok 之外）：只有勾选了的平台才算进「有没有改动」、才发给后端（取消勾选时原样留着）；比较用「只留非默认项」的形状
const plOptsOf = (f: Form): Record<string, Record<string, any>> => Object.fromEntries(f.channels
  .map((k) => PL_RULES.platforms.find((r) => r.key === k)).filter((r): r is PlRule => !!r && r.options.length > 0)
  .map((r) => [r.key, plNormOpts(r, f.opts[r.key])]));
// TikTok 选项只在选了 TikTok 时算进「有没有改动」（取消勾选 TikTok 时选项原样留着、不发给后端）
const formKey = (f: Form) => JSON.stringify({ ...f, tiktok: f.channels.includes("tiktok") && f.tiktok ? normTt(f.tiktok) : null, opts: plOptsOf(f),
  youtube: f.channels.includes("youtube") && f.youtube ? normYt(f.youtube) : null,   // YouTube 设置同理：选了才算进改动
  bilibili: f.channels.includes("bilibili") && f.bilibili ? normBl(f.bilibili) : null });   // B站投稿设置同理
const sameForm = (a: Form, b: Form) => formKey(a) === formKey(b);
/** 保存时发给后端的 TikTok 选项：选了 TikTok 且有选项才发（整份替换）；没选 TikTok 不动库里的。 */
const ttBody = (f: Form): { tiktok?: TtOpts } => (f.channels.includes("tiktok") && f.tiktok ? { tiktok: normTt(f.tiktok) } : {});
/** 保存时发给后端的 B站投稿设置：选了 B站且有设置才发（整份替换）；没选 B站不动库里的。 */
const blBody = (f: Form): { bilibili?: BlOpts } => (f.channels.includes("bilibili") && f.bilibili ? { bilibili: normBl(f.bilibili) } : {});
/** 演示：草稿视图里的 B站部分（真实环境由后端 content_api.view 给）。 */
const demoBlView = (o: BlOpts | null): BlView => ({ options: o ? normBl(o) : null, problems: blProblems(o ? normBl(o) : null, blPartIds(BL_DEMO_PARTS)),
  consent: false, declaration: BL_TXT.decl, auto: true });
/** 保存时发给后端的各平台每帖设置：勾选了、且规则表里有设置项的平台整份发（全是默认 = 后端清掉该平台）。 */
const plBody = (f: Form): { platform_opts?: Record<string, Record<string, any>> } => {
  const po = plOptsOf(f);
  const out: Record<string, Record<string, any>> = Object.fromEntries(Object.keys(po).map((k) => [k, { ...f.opts[k] }]));
  // YouTube 设置走同一个 platform_opts（整份替换·后端 norm_youtube_opts 规整）：选了 YouTube 且有设置才发
  if (f.channels.includes("youtube") && f.youtube) out.youtube = { ...normYt(f.youtube) };
  return Object.keys(out).length ? { platform_opts: out } : {};
};
// 照片 RAW / 专业视频容器 / 视频 RAW 与私有格式也收（真正的判型以后端按文件头为准·这里只做初筛与大小预检）
const RAW_PHOTO_EXT = new Set(["dng", "cr2", "cr3", "crw", "nef", "nrw", "arw", "srf", "sr2", "raf", "orf", "rw2", "rwl", "pef", "srw",
  "x3f", "3fr", "fff", "iiq", "mos", "mrw", "erf", "kdc", "dcr", "mef", "gpr"]);
const IMAGE_EXT = new Set(["jpg", "jpeg", "png", "gif", "webp", "bmp", "heic", "heif", "hif", "avif", "jxl", "tif", "tiff", "psd", "exr", "dpx", ...RAW_PHOTO_EXT]);
const VIDEO_EXT = new Set(["mp4", "mov", "webm", "m4v", "3gp", "mxf", "mts", "m2ts", "m2t", "ts", "mkv", "avi", "mpg", "mpeg", "vob", "mod", "tod",
  "wmv", "flv", "lrv", "braw", "r3d", "nev", "crm", "ari", "insv", "osv", "360"]);
const AUDIO_EXT = new Set(["mp3", "m4a", "wav", "ogg", "oga", "aac", "flac", "aif", "aiff", "caf", "wma", "ac3", "dts", "amr"]);
const extOf = (name: string) => (String(name || "").includes(".") ? (String(name).split(".").pop() || "").toLowerCase() : "");
const kindByName = (name: string): "image" | "video" | "audio" | "" => {
  const ext = extOf(name);
  return IMAGE_EXT.has(ext) ? "image" : VIDEO_EXT.has(ext) ? "video" : AUDIO_EXT.has(ext) ? "audio" : "";
};
const fileKind = (f: File): "image" | "video" | "audio" | "" => {
  const byName = kindByName(f.name);
  if (byName) return byName;
  const ty = String(f.type || "");
  if (/^image\//.test(ty)) return "image";
  if (/^video\//.test(ty)) return "video";
  if (/^audio\//.test(ty)) return "audio";
  return "";
};
const ACCEPT = "image/*,video/*,audio/*," + [...IMAGE_EXT, ...VIDEO_EXT, ...AUDIO_EXT].map((x) => "." + x).join(",");
const _num = (x: number): string => (Math.abs(x - Math.round(x)) < 0.05 ? String(Math.round(x)) : x.toFixed(1));
const fmtSize = (b: number): string => (b >= 1024 ** 4 ? `${_num(b / 1024 ** 4)} TB` : b >= 1024 ** 3 ? `${_num(b / 1024 ** 3)} GB`
  : `${Math.max(0, Math.round(b / 1024 ** 2))} MB`);
const fmtMb = (mb: number): string => fmtSize(mb * 1024 * 1024);
// 格子左下角写格式名的（常见格式不写）
const COMMON_FMT = new Set(["jpg", "png", "gif", "webp", "heic", "mp4", "mov", "webm", "mp3", "m4a", "wav", "aac", "ogg", "flac"]);

// 手机浏览器 + 支持系统分享文件 → 才给「分享到 App」（桌面端/不支持的浏览器不显示）
function canShareFiles(): boolean {
  try {
    const nav: any = typeof navigator !== "undefined" ? navigator : null;
    if (!nav || typeof nav.canShare !== "function" || typeof nav.share !== "function") return false;
    const mobile = /Android|iPhone|iPad|iPod|HarmonyOS|Mobile/i.test(String(nav.userAgent || ""))
      || (typeof matchMedia === "function" && matchMedia("(pointer: coarse)").matches);
    return !!mobile && !!nav.canShare({ files: [new File(["x"], "check.mp4", { type: "video/mp4" })] });
  } catch { return false; }
}

async function copyText(s: string, toast: Toast) {
  try { await navigator.clipboard.writeText(s); toast(t("已复制")); return; } catch { /* 老浏览器/非安全上下文：退回选区复制 */ }
  try {
    const ta = document.createElement("textarea");
    ta.value = s; ta.style.position = "fixed"; ta.style.opacity = "0";
    document.body.appendChild(ta); ta.select(); document.execCommand("copy"); ta.remove();
    toast(t("已复制"));
  } catch { toast(t("复制没成功，请长按手动复制")); }
}

// 需要会话的文件 → objectURL（data: 演示图直接用）
function useBlob(path?: string | null): string {
  const [u, setU] = useState("");
  useEffect(() => {
    if (!path) { setU(""); return; }
    if (path.startsWith("data:")) { setU(path); return; }
    if (path.startsWith("demo:")) { setU(""); return; }
    let alive = true;
    contentFileUrl(path).then((x) => { if (alive) setU(x); }).catch(() => { if (alive) setU(""); });
    return () => { alive = false; };
  }, [path]);
  return u;
}

// ── 小图标（线性·与侧栏同粗细）────────────────────────────────────────────
const IC: Record<string, ReactNode> = {
  image: <><rect x="3.5" y="4.5" width="17" height="15" rx="2.5" /><circle cx="9" cy="10" r="1.6" /><path d="m20.5 16-4.5-4.5-8.5 8" /></>,
  video: <><rect x="3" y="5" width="13" height="14" rx="2.5" /><path d="m16 10 5-3v10l-5-3" /></>,
  audio: <><path d="M9 18V6l11-2v12" /><circle cx="6.5" cy="18" r="2.5" /><circle cx="17.5" cy="16" r="2.5" /></>,
  post: <><rect x="4" y="3.5" width="16" height="17" rx="2.5" /><path d="M8 8.5h8M8 12h8M8 15.5h5" /></>,
  play: <path d="M7 4.5v15l12-7.5z" fill="currentColor" stroke="none" />,
  upload: <><path d="M12 16V4M7 9l5-5 5 5" /><path d="M4 16v3a1.5 1.5 0 0 0 1.5 1.5h13A1.5 1.5 0 0 0 20 19v-3" /></>,
  share: <><circle cx="18" cy="5.5" r="2.5" /><circle cx="6" cy="12" r="2.5" /><circle cx="18" cy="18.5" r="2.5" /><path d="m8.2 10.8 7.6-4.1M8.2 13.2l7.6 4.1" /></>,
  swap: <><path d="M4 8h13l-3.5-3.5M20 16H7l3.5 3.5" /></>,
  folder: <><path d="M3.5 7.5a2 2 0 0 1 2-2h4l2 2.5h7a2 2 0 0 1 2 2v7.5a2 2 0 0 1-2 2h-13a2 2 0 0 1-2-2z" /></>,
};
const Ico = ({ k }: { k: string }) => (
  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">{IC[k] || IC.post}</svg>
);

// ── 演示数据（行业中性·无真实品牌；图片是纯色几何占位图）─────────────────────
const svgTile = (a: string, b: string, inner: string, w = 300, h = 300) => "data:image/svg+xml;utf8," + encodeURIComponent(
  `<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 ${w} ${h}'><defs><linearGradient id='g' x1='0' y1='0' x2='1' y2='1'>`
  + `<stop offset='0' stop-color='${a}'/><stop offset='1' stop-color='${b}'/></linearGradient></defs>`
  + `<rect width='${w}' height='${h}' fill='url(#g)'/>${inner}</svg>`);
const DEMO_IMG = [
  svgTile("#efeaf8", "#ddd3f1", "<rect x='112' y='78' width='76' height='150' rx='22' fill='#fff' opacity='.92'/><rect x='130' y='58' width='40' height='26' rx='8' fill='#c9bdea'/>"),
  svgTile("#e8f0ee", "#d2e3de", "<rect x='80' y='96' width='140' height='110' rx='14' fill='#fff' opacity='.92'/><path d='M80 128h140' stroke='#bcd5ce' stroke-width='6'/>"),
  svgTile("#f4eee6", "#e9dccb", "<circle cx='150' cy='150' r='62' fill='#fff' opacity='.92'/><circle cx='150' cy='150' r='30' fill='#e6d5bf'/>"),
  svgTile("#eef0f6", "#d9deeb", "<path d='M70 212V122l80-50 80 50v90z' fill='#fff' opacity='.92'/><rect x='132' y='162' width='36' height='50' rx='4' fill='#cfd6e6'/>"),
];
const DEMO_COVER = svgTile("#ece6f8", "#d6cbef", "<rect x='96' y='150' width='78' height='156' rx='24' fill='#fff' opacity='.94'/>"
  + "<rect x='114' y='128' width='42' height='28' rx='9' fill='#c4b5ea'/><rect x='40' y='372' width='190' height='14' rx='7' fill='#fff' opacity='.8'/>"
  + "<rect x='70' y='396' width='130' height='12' rx='6' fill='#fff' opacity='.6'/>", 270, 480);
const DEMO_COVER2 = svgTile("#e7eef0", "#cfdfe3", "<rect x='70' y='170' width='130' height='104' rx='14' fill='#fff' opacity='.94'/>"
  + "<path d='M70 200h130' stroke='#b9d2d8' stroke-width='6'/><rect x='40' y='372' width='190' height='14' rx='7' fill='#fff' opacity='.8'/>", 270, 480);
const DEMO_COVER_WIDE = svgTile("#eef0f6", "#d9deeb", "<rect x='150' y='70' width='180' height='130' rx='16' fill='#fff' opacity='.94'/>"
  + "<path d='M150 110h180M210 110v90' stroke='#cfd6e6' stroke-width='6'/><rect x='60' y='224' width='240' height='14' rx='7' fill='#fff' opacity='.8'/>", 480, 270);
const _ago = (min: number) => new Date(Date.now() - min * 60000).toISOString();
const _can = (o: Partial<Can>): Can => ({ edit: true, delete: false, submit: false, decide: false, mark_published: false, share_pack: false, ...o });
// 演示稿跟界面语言——demoDrafts 只在演示态调用（没有后端地址 / 公开演示版），真实草稿不经过这里。只查词典、不送 AI（公开
// 演示版没有后端）；话题按「话题｜话题」词条取（话题不能带空格·与界面同名词分开）；中文界面 L / H / LG 都原样返回＝与原
// 来一字不差。稿子被译成外文时 lang 跟着标成那种语言（编辑页「语言」与正文一致）。
const _demoL = (s: string): string => tKnown(s);
const _demoH = (xs: string[]): string[] => xs.map((x) => { const k = `${x}｜话题`, v = tKnown(k); return v === k ? x : v; });
const _demoLg = (lang: string, title: string): string =>
  getLang() === "zh" || lang !== "zh" || tKnown(title) === title ? lang : getLang() === "ms" ? "ms" : "en";
function demoDrafts(): ContentDraft[] {
  const L = _demoL, H = _demoH, LG = _demoLg;
  const img = (i: number, id: string): Media => ({ id, kind: "image", label: `photo_${i + 1}.jpg`, w: 1080, h: 1080, src: DEMO_IMG[i % DEMO_IMG.length] });
  return [
    { id: 105, kind: "post", title: "Three new colours this week", lang: "en", channels: ["facebook", "instagram", "tiktok"],
      body: "Three new colours just arrived this week. Drop by and take a look!", hashtags: ["NewArrivals"], status: "partially_published",
      created_by_name: L("老板"), mine: true, created_at: _ago(60 * 3), updated_at: _ago(40),
      media: [img(0, "m_demo0000e1"), img(2, "m_demo0000e2")], video: {}, guard: { ok: true, blocked: [], warnings: [], review: { state: "pass" } },
      approval_id: 36, content_hash: "demo-105", share_pack_ready: true,
      results: { channels: {
        facebook: { state: "published", at: _ago(42), post_id: "100000000000001_200000000000002", link: "https://example.com/p/105" },
        instagram: { state: "failed", at: _ago(42), kind: "media_invalid", code: "9004/2207026",
          error: L("图片或视频不符合平台要求（格式、大小、比例或时长）"), next: L("请换一张图片或重新成片后再提交") },
        tiktok: { state: "failed", at: _ago(42), kind: "region_blocked", code: "41000",
          error: L("平台拒绝了本机所在网络地区的请求"), next: L("请联系服务台") } },
        publishing: false, approved_by: L("老板"), approved_at: _ago(43) },
      tiktok: { options: { ...TT_DEFAULTS, privacy_level: "PUBLIC_TO_EVERYONE", allow_comment: true }, problems: [], consent: true,
        declaration: TT_TXT.decl_music, post_type: "photo" },
      can: _can({ edit: false, share_pack: true, mark_published: true }) },
    // 111：国内平台已批准——B站自动投稿成功（审核中）/ 企业微信客户朋友圈任务已推给成员（等确认）/ 视频号待手动（素材包）
    { id: 111, kind: "video", title: L("工作室一日：从打样到出货"), lang: LG("zh", "工作室一日：从打样到出货"), channels: ["bilibili", "wecom_moments", "wechat_channels"],
      body: L("一分钟看我们的一天：打样、检验、打包、出货。"), hashtags: H(["工作室日常", "幕后"]), status: "partially_published",
      created_by_name: L("Mia Foster"), mine: false, created_at: _ago(60 * 5), updated_at: _ago(12),
      media: [img(1, "m_demo0000j1"), { id: "m_demo0000j2", kind: "video", label: "studio_day.mp4", dur: 18.2 }],
      video: { spec: { aspect: "16:9", music: "soft_keys" }, render: { state: "done", progress: 100 }, duration: 26, mp4_url: "demo:video.mp4",
        cover_url: DEMO_COVER2, has_timeline: true, package_ready: true },
      guard: { ok: true, blocked: [], warnings: [], review: { state: "pass" } }, approval_id: 41, content_hash: "demo-111", share_pack_ready: true,
      results: { channels: {
        bilibili: { state: "published", at: _ago(14), post_id: "BV1Xx411c7mD", link: "https://example.com/p/111", note: BL_TXT.note_review },
        wecom_moments: { state: "manual", at: _ago(14), kind: "moment_task_sent", post_id: "demo_moment_111",
          error: L("已推给企业微信成员，等成员确认后才发到客户朋友圈"), next: L("成员在企业微信里确认发表后，回到这里点「标记已发布」") },
        wechat_channels: { state: "manual" } },
        publishing: false, approved_by: L("老板"), approved_at: _ago(15) },
      bilibili: { options: { tid: 21, copyright: 1, source: "", no_reprint: true }, problems: [], consent: true, declaration: BL_TXT.decl, auto: true },
      can: _can({ edit: false, share_pack: true, mark_published: true }) },
    // 110：国内平台待确认——B站投稿设置待老板确认（分区已选、类型没选）/ 快手即将开放 / 视频号手动
    { id: 110, kind: "video", title: L("新品开箱：三分钟看懂收纳盒"), lang: LG("zh", "新品开箱：三分钟看懂收纳盒"), channels: ["bilibili", "kuaishou", "wechat_channels"],
      body: L("开箱、组装、收纳演示，一次讲清楚。\n三种尺寸，叠放不占地方。"), hashtags: H(["开箱", "收纳"]), status: "pending",
      created_by_name: L("Olivia Hayes"), mine: false, created_at: _ago(70), updated_at: _ago(6),
      media: [img(3, "m_demo0000k1"), img(0, "m_demo0000k2"), { id: "m_demo0000k3", kind: "video", label: "unbox_01.mp4", dur: 12.6 }],
      video: { spec: { aspect: "9:16", music: "soft_keys" }, render: { state: "done", progress: 100 }, duration: 31, mp4_url: "demo:video.mp4",
        cover_url: DEMO_COVER, has_timeline: true, package_ready: true },
      guard: { ok: true, blocked: [], warnings: [], review: { state: "pass" } }, approval_id: 40, content_hash: "demo-110", results: {},
      bilibili: { options: { tid: 239, copyright: null, source: "", no_reprint: false }, problems: [BL_TXT.copyright_missing], consent: false,
        declaration: BL_TXT.decl, auto: true },
      can: _can({ decide: true }) },
    { id: 104, kind: "video", title: L("新品上架：30 秒看懂使用方法"), lang: LG("zh", "新品上架：30 秒看懂使用方法"), channels: ["douyin", "xiaohongshu", "tiktok"],
      body: L("新品今天正式上架！\n一步打开，两步调好，三步就能用。\n首发价 ¥99，到店扫码还送收纳袋。"),
      hashtags: H(["新品上架", "使用教程"]), status: "pending", created_by_name: L("Olivia Hayes"), mine: false, created_at: _ago(130), updated_at: _ago(16),
      media: [img(0, "m_demo0000a1"), img(1, "m_demo0000a2"), img(2, "m_demo0000a3"), { id: "m_demo0000a4", kind: "video", label: "clip_01.mp4", dur: 8.4 }],
      video: { spec: { aspect: "9:16", music: "soft_keys" }, render: { state: "done", progress: 100 }, duration: 28, mp4_url: "demo:video",
        cover_url: DEMO_COVER, has_timeline: true, package_ready: true,
        // 演示：Sony S-Log3（同机型记忆）→ 增强版引擎成片时自动还原
        hints: { log: ["m_demo0000a4"], hdr: [], hfr: [], anamorphic: [], vfr: [], log_auto: ["m_demo0000a4"], log_need_lut: [],
          log_confirm: [], log_suspect: [] } },
      guard: { ok: true, blocked: [], review: { state: "revised", suggestion: L("新品今天上架！\n三步上手：打开、调好、开用。\n首发价 ¥99，到店扫码另有小礼品。") },
        warnings: [
          { rule: "price_notice", label: "含价格：请确认是对外公开价", field: "body", snippet: L("三步就能用。\n首发价 ¥99，到店扫码还送收纳袋"),
            detail: "内容里写了价格。请确认这是可以对外公开的价格（不是协议价、底价），价格一旦发出去就收不回。" },
          { rule: "reviewer_suggest", label: "审查员建议修改", detail: "审查员认为表述还可以更好，参考建议后可修改再提交，也可以直接提交由老板定夺。",
            suggestion: L("新品今天上架！\n三步上手：打开、调好、开用。\n首发价 ¥99，到店扫码另有小礼品。") },
        ] },
      approval_id: 34, content_hash: "demo-104", results: {}, can: _can({ decide: true }),
      tiktok: { options: { ...TT_DEFAULTS }, problems: [TT_TXT.privacy_missing], consent: false, declaration: TT_TXT.decl_music, post_type: "video" } },
    // 108：待确认的横版视频发 YouTube——AI 合成内容披露还没选（没有默认值·老板在确认面板里选好、勾社区准则确认后才能发）
    { id: 108, kind: "video", title: L("三分钟带你看新品收纳柜怎么装"), lang: LG("zh", "三分钟带你看新品收纳柜怎么装"), channels: ["youtube"],
      body: L("从开箱到装好只要三分钟。\n三种尺寸，叠放不占地方，周末到店可以现场试装。"), hashtags: H(["新品", "收纳"]), status: "pending",
      created_by_name: L("Olivia Hayes"), mine: false, created_at: _ago(70), updated_at: _ago(12),
      media: [img(3, "m_demo0000h1"), img(1, "m_demo0000h2"), { id: "m_demo0000h3", kind: "video", label: "install_01.mp4", dur: 42.0 }],
      video: { spec: { aspect: "16:9", music: "soft_keys" }, render: { state: "done", progress: 100 }, duration: 64, mp4_url: "demo:video",
        cover_url: DEMO_COVER_WIDE, has_timeline: true, package_ready: true },
      guard: { ok: true, blocked: [], warnings: [], review: { state: "pass" } }, approval_id: 38, content_hash: "demo-108", results: {},
      youtube: { options: normYt({ privacy: "unlisted", made_for_kids: false, category: "26", thumbnail: "cover" }),
        problems: [YT_TXT.synthetic_missing], consent: false, shorts: false, scheduled: false },
      can: _can({ decide: true }) },
    // 107：第二条带 TikTok 的待确认稿——TikTok 账号信息现查失败（授权失效）→「这次 TikTok 先手动发」，Facebook 主页照常自动发
    { id: 107, kind: "post", title: L("秋季新款：三款帆布包到店"), lang: LG("zh", "秋季新款：三款帆布包到店"), channels: ["facebook", "tiktok"],
      body: L("三款帆布包今天到店，颜色有米白、墨绿和燕麦色。\n周末到店可以试背。"), hashtags: H(["新品到店", "帆布包"]), status: "pending",
      created_by_name: L("Noah Bennett"), mine: false, created_at: _ago(95), updated_at: _ago(30),
      media: [img(2, "m_demo0000g1"), img(1, "m_demo0000g2"), img(3, "m_demo0000g3")], video: {},
      guard: { ok: true, blocked: [], warnings: [], review: { state: "pass" } }, approval_id: 37, content_hash: "demo-107", results: {},
      tiktok: { options: { ...TT_DEFAULTS, privacy_level: "PUBLIC_TO_EVERYONE", allow_comment: true }, problems: [], consent: false,
        declaration: TT_TXT.decl_music, post_type: "photo" },
      can: _can({ decide: true }) },
    { id: 106, kind: "video", title: L("门店一角：新到的收纳系列"), lang: LG("zh", "门店一角：新到的收纳系列"), channels: ["tiktok"],
      body: L("新到的收纳系列，三种尺寸，叠放不占地方。\n周末到店可以现场试一试。"), hashtags: H(["收纳", "新到货"]), status: "draft",
      created_by_name: L("Olivia Hayes"), mine: false, created_at: _ago(50), updated_at: _ago(8),
      media: [img(3, "m_demo0000f1"), img(0, "m_demo0000f2"), { id: "m_demo0000f3", kind: "video", label: "shelf_03.mp4", dur: 9.2 },
        { id: "m_demo0000f4", kind: "image", label: "DSC_0412.NEF", w: 4128, h: 2752, src: DEMO_IMG[1], fmt: "nef", fmt_label: "Nikon NEF" },
        { id: "m_demo0000f5", kind: "transcode", label: "A001_C014_0920.braw", size: 41.6 * 1024 ** 3, fmt: "braw", fmt_label: "Blackmagic RAW",
          transcode: { key: "braw", label: "Blackmagic RAW", guide: DEMO_GUIDE_BRAW } }],
      video: { spec: { aspect: "9:16", music: "soft_keys", end_card: { title: "Demo Store", subtitle: "" } }, render: { state: "done", progress: 100 },
        duration: 22, mp4_url: "demo:video", cover_url: DEMO_COVER, has_timeline: true, package_ready: true,
        hints: { log: [], hdr: [], hfr: [], anamorphic: [], vfr: [], log_auto: [], log_need_lut: [], log_confirm: [],
          log_suspect: ["m_demo0000f3"] } },   // 演示：识别出一段疑似 Log 素材（色彩待确认·确认后自动还原）
      guard: null, content_hash: "demo-106", results: {}, can: _can({ delete: true, submit: true }),
      tiktok: { options: { ...TT_DEFAULTS, privacy_level: "PUBLIC_TO_EVERYONE", allow_comment: true }, problems: [TT_TXT.watermark], consent: false,
        declaration: TT_TXT.decl_music, post_type: "video" } },
    { id: 103, kind: "post", title: L("周末店庆活动预告"), lang: LG("zh", "周末店庆活动预告"), channels: ["xiaohongshu", "instagram"],
      body: L("本周六、周日店庆两天，全场满 200 减 30。\n全网最低，错过再等一年！"), hashtags: H(["店庆", "周末去哪儿"]), status: "blocked",
      created_by_name: L("Noah Bennett"), mine: false, created_at: _ago(300), updated_at: _ago(52),
      media: [img(2, "m_demo0000b1"), img(1, "m_demo0000b2"), img(3, "m_demo0000b3")], video: {},
      guard: { ok: false, warnings: [], review: { state: "skipped" },
        blocked: [{ field: "body", rule: "absolute_claim", label: "绝对化用语", snippet: L("满 200 减 30。\n全网最低，错过再等一年！") }] },
      content_hash: "demo-103", results: {}, can: _can({ delete: true, submit: true }) },
    { id: 102, kind: "post", title: "Store hours update", lang: "en", channels: ["facebook", "moments"],
      body: "From 1 November we open 9am to 9pm every day. See you soon!", hashtags: ["StoreUpdate"], status: "approved",
      created_by_name: L("老板"), mine: true, created_at: _ago(60 * 26), updated_at: _ago(60 * 25),
      media: [img(3, "m_demo0000c1")], video: {}, guard: { ok: true, blocked: [], warnings: [], review: { state: "pass" } },
      approval_id: 31, content_hash: "demo-102", share_pack_ready: true,
      results: { channels: { facebook: { state: "manual" }, moments: { state: "manual" } }, approved_by: L("老板"), approved_at: _ago(60 * 25) },
      can: _can({ mark_published: true, share_pack: true }) },
    { id: 101, kind: "video", title: L("幕后花絮：一分钟看我们怎么打包发货"), lang: LG("zh", "幕后花絮：一分钟看我们怎么打包发货"), channels: ["douyin", "tiktok"],
      body: L("每一单都是这样一件件检查、打包、贴单发出的。\n谢谢每一位等待的你。"), hashtags: H(["幕后", "发货日常"]), status: "published",
      created_by_name: L("Mia Foster"), mine: false, created_at: _ago(60 * 74), updated_at: _ago(60 * 50),
      media: [img(1, "m_demo0000d1"), { id: "m_demo0000d2", kind: "video", label: "pack_02.mov", dur: 21.6 }],
      video: { spec: { aspect: "9:16", music: "soft_keys" }, render: { state: "done", progress: 100 }, duration: 54, mp4_url: "demo:video",
        cover_url: DEMO_COVER2, has_timeline: true, package_ready: true },
      guard: { ok: true, blocked: [], warnings: [], review: { state: "pass" } }, approval_id: 29, content_hash: "demo-101", share_pack_ready: true,
      results: { channels: { douyin: { state: "published", by: L("Mia Foster"), at: _ago(60 * 50), link: "https://example.com/p/101" },
        tiktok: { state: "published", by: L("Mia Foster"), at: _ago(60 * 50) } }, approved_by: L("老板"), approved_at: _ago(60 * 52) },
      can: _can({ edit: false, share_pack: true }) },
  ];
}
// 演示态「检查」：几条确定性规则（真实环境由后端发布安全闸逐条判定）
const _DEMO_ABS = ["全网最低", "最好的", "最强", "第一品牌", "100%", "绝对", "零风险", "无副作用", "best in the world", "cheapest", "terbaik di dunia"];
function demoGuard(f: Form): Guard {
  const texts: Array<[string, string]> = [["title", f.title], ["body", f.body], ["hashtags", f.hashtags.map((x) => `#${x}`).join(" ")]];
  const blocked: Hit[] = [], warnings: Hit[] = [];
  for (const [field, s] of texts) {
    for (const w of _DEMO_ABS) {
      const i = s.toLowerCase().indexOf(w.toLowerCase());
      if (i >= 0) blocked.push({ field, rule: "absolute_claim", label: "绝对化用语", snippet: s.slice(Math.max(0, i - 12), i + w.length + 12) });
    }
    const m = /(?:[¥￥$€]|\bRM)\s?\d[\d,.]*|\d[\d,.]*\s?元/.exec(s);   // E4-2 / E5-3：马币「RM99」（英 / 马演示稿写 RM）也算写了价格
    if (m) warnings.push({ field, rule: "price_notice", label: "含价格：请确认是对外公开价", snippet: s.slice(Math.max(0, m.index - 12), m.index + m[0].length + 12),
      detail: "内容里写了价格。请确认这是可以对外公开的价格（不是协议价、底价），价格一旦发出去就收不回。" });
  }
  if (!texts.some(([, s]) => s.trim())) blocked.push({ field: "", rule: "empty", label: "内容是空的" });
  return { ok: !blocked.length, blocked, warnings, review: { state: blocked.length ? "skipped" : "pass" } };
}

// ── 根组件 ────────────────────────────────────────────────────────────────
export default function ContentCenter({ vars, accent, toast, demo }: { vars: CSSProperties | Record<string, string>; accent?: string; toast: Toast; demo: boolean }) {
  const lang = useLang();
  const box = useRef<HTMLDivElement>(null);
  const [w, setW] = useState(1200);
  useEffect(() => {
    const el = box.current; if (!el || typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver(() => setW(el.clientWidth || 1200));
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  useEffect(() => () => contentRevokeAll(), []);   // 离开内容中心：释放全部预览用的 objectURL

  const [meta, setMeta] = useState<Meta | null>(demo ? DEMO_META : null);
  const [err, setErr] = useState("");   // "" | old | 后端人话
  const [items, setItems] = useState<ContentDraft[] | null>(demo ? demoDrafts() : null);
  const [listErr, setListErr] = useState(false);
  const [open, setOpen] = useState<ContentDraft | "new" | null>(null);
  const [flt, setFlt] = useState("all");
  const [lib, setLib] = useState(false);   // 素材库（按日期/机型/项目/横竖/色彩/帧率自动整理）
  const [gen, setGen] = useState(0);
  const [metaGen, setMetaGen] = useState(0);   // 连接/断开发布渠道后重拉一次 meta（目标平台旁的自动发布状态跟着变）
  const itemsRef = useRef(items); itemsRef.current = items;
  // 演示态切换界面语言 → 演示稿换成那种语言（打开着的那一条一并换掉、编辑页随之重开）·真实数据不走这里
  const demoLang = useRef(lang);
  useEffect(() => {
    if (!demo || demoLang.current === lang) return;
    demoLang.current = lang;
    const fresh = demoDrafts();
    setItems(fresh);
    setOpen((o) => (o && o !== "new" ? fresh.find((x) => x.id === o.id) ?? null : o));
  }, [demo, lang]);

  useEffect(() => {
    if (demo || !hasBackend()) return;
    let alive = true;
    contentApi.meta().then((m: any) => { if (alive) { setMeta(m); setErr(""); } }).catch((e: any) => {
      if (!alive) return;
      const s = Number(e?.status || 0);
      setErr(s === 404 || s === 405 ? "old" : td(e?.detail || "") || "net");
    });
    return () => { alive = false; };
  }, [demo, metaGen]);
  useEffect(() => {
    if (demo || !hasBackend()) return;
    let alive = true;
    contentApi.list({ limit: 100 }).then((r: any) => { if (alive) { setItems(Array.isArray(r?.items) ? r.items : []); setListErr(false); } })
      .catch(() => { if (alive) { setListErr(true); setItems((x) => x || []); } });
    return () => { alive = false; };
  }, [demo, gen]);

  // 「去预览」：按审批单号/草稿编号找到那一条并直接打开（找不到=那张单已处理）
  useEffect(() => {
    const consume = async () => {
      const want = _want; if (!want) return;
      _want = null;
      const match = (x: ContentDraft) => (!!want.id && x.id === want.id) || (!!want.ticket && Number(x.approval_id) === Number(want.ticket));
      let hit: ContentDraft | undefined = (itemsRef.current || []).find(match);
      if (!hit && !demo && hasBackend()) {
        try {
          if (want.id) hit = await contentApi.get(want.id);
          else { const r: any = await contentApi.list({ status: "pending", limit: 200 }); hit = (r?.items || []).find(match); }
        } catch { /* 找不到按下面提示 */ }
      }
      if (hit) setOpen(hit); else toast(t("没找到这条发布单，可能已经处理过了"));
    };
    _wantSubs.add(consume);
    consume();
    return () => { _wantSubs.delete(consume); };
  }, [demo]);   // eslint-disable-line react-hooks/exhaustive-deps

  const one = w < 1000;
  const upsert = (d: ContentDraft) => setItems((xs) => {
    const arr = xs || [];
    return arr.some((x) => x.id === d.id) ? arr.map((x) => (x.id === d.id ? d : x)) : [d, ...arr];
  });
  const body = () => {
    if (err === "old") return <QsCard flat><div className="qs-note">{t("内容中心需要系统升级到最新版本后使用")}</div></QsCard>;
    if (err && err !== "net") return <QsCard flat><div className="qs-note">{err}</div></QsCard>;
    if (lib && !open) return <MediaLibrary demo={demo} toast={toast} accent={accent} onBack={() => setLib(false)} />;
    if (open) {
      return <DraftView key={open === "new" ? "new" : demo ? `${open.id}:${lang}` : open.id} init={open === "new" ? null : open} meta={meta} demo={demo} toast={toast}
        one={one} accent={accent} nextId={Math.max(100, ...(items || []).map((x) => x.id)) + 1} onMetaChange={() => setMetaGen((g) => g + 1)}
        onBack={() => { setOpen(null); setGen((g) => g + 1); }} onSaved={upsert}
        onDeleted={(id) => { setItems((xs) => (xs || []).filter((x) => x.id !== id)); setOpen(null); }} />;
    }
    return <ListView items={items} err={listErr} meta={meta} flt={flt} setFlt={setFlt} accent={accent}
      onOpen={(d) => setOpen(d)} onNew={() => setOpen("new")} onLib={() => setLib(true)} />;
  };
  return (
    <div ref={box} className={`qs qs-page${one ? " qs-one" : ""}`} style={vars as CSSProperties}>
      {body()}
    </div>
  );
}

// ── 列表 ──────────────────────────────────────────────────────────────────
function ListView({ items, err, meta, flt, setFlt, accent, onOpen, onNew, onLib }: {
  items: ContentDraft[] | null; err: boolean; meta: Meta | null; flt: string; setFlt: (k: string) => void; accent?: string;
  onOpen: (d: ContentDraft) => void; onNew: () => void; onLib: () => void;
}) {
  useLang();
  const all = items || [];
  const test: Record<string, (d: ContentDraft) => boolean> = {
    all: () => true, mine: (d) => !!d.mine, pending: (d) => d.status === "pending", approved: (d) => d.status === "approved",
    published: (d) => d.status === "published" || d.status === "partially_published",
    blocked: (d) => d.status === "blocked" || d.status === "rejected" || d.status === "failed",
  };
  const n = (k: string) => all.filter(test[k]).length;
  const opts = ([["all", t("全部")], ["mine", t("我的")], ["pending", t("待确认")], ["approved", t("已批准")], ["published", t("已发布")], ["blocked", t("未通过")]] as Array<[string, string]>)
    .filter(([k]) => k === "all" || (n(k) > 0 && n(k) < all.length) || k === flt)
    .map(([k, lb]): [string, string] => [k, `${lb} ${n(k)}`]);
  const shown = all.filter(test[flt] || test.all);
  return (
    <QsCard flat title={t("全部内容")} sub={t("图文与短视频 · 老板在预览里确认后才发布")}
      action={<span style={{ display: "inline-flex", gap: 8 }}><QsBtn onClick={onLib}>{t("素材库")}</QsBtn><QsBtn kind="pri" onClick={onNew}>{t("新建内容")}</QsBtn></span>}>
      {opts.length > 2 && <div style={{ padding: "6px 0 2px" }}><SegSlide size="sm" value={flt} options={opts} onChange={setFlt} label={t("按状态筛选")} accent={accent} /></div>}
      {items == null ? [0, 1, 2, 3].map((i) => <QsSkelRow key={i} i={i} />)
        : !shown.length ? <div className="qs-note" style={{ padding: "18px 0" }}>{err ? t("暂时取不到，稍后再看")
          : all.length ? t("这一类暂时没有内容") : t("还没有内容 · 点「新建内容」开始写，也可以让 Aria 先写一批文案")}</div>
          : <RecList items={shown} ts={(d) => d.updated_at || d.created_at}
            row={(d, i, first) => (
              <QsRow key={d.id} i={i} first={first} go onClick={() => onOpen(d)} lead={<ListThumb d={d} />}
                title={<span className="qs-ap-tt"><QsKind>{td(d.kind_label || (d.kind === "video" ? "短视频" : "图文"))}</QsKind> <span>{d.title || t("未命名内容")}</span></span>}
                desc={[d.channels.map((c) => chLabel(meta, c)).join(listSep()), person(d.created_by_name) ? td(person(d.created_by_name)) : "",
                  hm(toDate(d.updated_at || d.created_at))].filter(Boolean).join(" · ")}
                right={<QsPill tone={TONE[d.status] || "off"}>{stLabel(meta, d)}</QsPill>} />
            )} />}
      <div style={{ height: 6 }} />
    </QsCard>
  );
}

function ListThumb({ d }: { d: ContentDraft }) {
  const firstImg = (d.media || []).find((m) => m.kind === "image");
  const u = useBlob(d.video?.cover_url || firstImg?.src || firstImg?.url || null);
  return <span className="qk-cc-thumb" aria-hidden="true">{u ? <img src={u} alt="" /> : <Ico k={d.kind === "video" ? "video" : "post"} />}</span>;
}

// ── 一条内容 ──────────────────────────────────────────────────────────────
function DraftView({ init, meta, demo, toast, one, accent, nextId, onBack, onSaved, onDeleted, onMetaChange }: {
  init: ContentDraft | null; meta: Meta | null; demo: boolean; toast: Toast; one: boolean; accent?: string; nextId: number;
  onBack: () => void; onSaved: (d: ContentDraft) => void; onDeleted: (id: number) => void; onMetaChange: () => void;
}) {
  useLang();
  const [d, setD] = useState<ContentDraft | null>(init);
  const [f, setF] = useState<Form>(formOf(init));
  const [busy, setBusy] = useState("");
  const dRef = useRef(d); dRef.current = d;
  const fRef = useRef(f); fRef.current = f;
  const dirty = d ? !sameForm(f, formOf(d)) : !!(f.title.trim() || f.body.trim() || f.hashtags.length || f.channels.length);
  const [ecBusy, setEcBusy] = useState(false);
  const apply = (nd: ContentDraft | null | undefined, resetForm = false) => {
    if (!nd || typeof nd !== "object" || !("id" in nd)) return;
    const wasDirty = dRef.current ? !sameForm(fRef.current, formOf(dRef.current)) : false;
    setD(nd); onSaved(nd);
    if (resetForm || !wasDirty) setF(formOf(nd));
  };
  // 打开时拉一次最新（老板确认要用最新的内容指纹）
  useEffect(() => {
    if (demo || !init) return;
    let alive = true;
    contentApi.get(init.id).then((nd: any) => { if (alive) apply(nd); }).catch(() => { /* 用列表里那份 */ });
    return () => { alive = false; };
  }, []);   // eslint-disable-line react-hooks/exhaustive-deps

  // 发布中：每 5 秒问一次最新状态（自动发布在后台逐个平台跑；离开这一页=组件卸载即停；窗口切到后台时跳过）
  const publishing = isPublishing(d);
  useEffect(() => {
    if (!d || !publishing) return;
    const id = d.id;
    if (demo) {   // 演示：几秒后按「已连接的平台发成功」收尾（真实环境由后端逐个平台调用官方接口）
      const tm = window.setTimeout(() => { const cur = dRef.current; if (cur && cur.id === id) apply(demoFinish(cur), true); }, 3600);
      return () => window.clearTimeout(tm);
    }
    let alive = true;
    const iv = window.setInterval(async () => {
      if (typeof document !== "undefined" && document.hidden) return;
      try { const nd = await contentApi.get(id); if (alive) apply(nd); } catch { /* 网络抖动：下一拍再问 */ }
    }, 5000);
    return () => { alive = false; window.clearInterval(iv); };
  }, [d?.id, publishing, demo]);   // eslint-disable-line react-hooks/exhaustive-deps

  const can: Can = d?.can || _can({});
  const canEdit = !d || can.edit;
  const st = d?.status || "draft";
  const errText = (e: any, fb: string) => td(e?.detail || "") || fb;

  // 审批中/已批准的内容：任何改动（正文/素材/顺序/成片）都会让审批作废、要重新提交——先问一句；其余情况按需确认 msg
  const confirmChange = async (msg?: string): Promise<boolean> => {
    const cur = dRef.current;
    if (cur && (cur.status === "pending" || cur.status === "approved")) return uiConfirm(t("改动后需要重新提交审批，继续吗？"));
    return msg ? uiConfirm(msg) : true;
  };
  // 保存（新建=落库）
  const save = async (quiet = false, confirmed = false): Promise<ContentDraft | null> => {
    const cur = dRef.current, form = fRef.current;
    if (cur && !dirty) return cur;
    if (cur && !confirmed && !(await confirmChange())) return null;
    if (demo) {
      const { tiktok: fo, opts: _o, youtube: yo, bilibili: fb, ...rest } = form;
      const po = { ...(cur?.platform_opts || {}), ...plOptsOf(form) };
      const nd0: ContentDraft = cur
        ? { ...cur, ...rest, platform_opts: po, status: "draft", guard: null, can: _can({ delete: true, submit: true }) }
        : { id: nextId, ...rest, platform_opts: po, status: "draft", created_by_name: "老板", mine: true, created_at: new Date().toISOString(), updated_at: new Date().toISOString(),
            media: [], video: {}, guard: null, content_hash: `demo-${nextId}`, results: {}, can: _can({ delete: true, submit: true }) };
      const keepTt = form.channels.includes("tiktok") ? fo : (cur?.tiktok?.options ?? null);
      const keepYt = form.channels.includes("youtube") ? yo : (cur?.youtube?.options ?? null);
      const keepBl = form.channels.includes("bilibili") ? fb : (cur?.bilibili?.options ?? null);
      const nd: ContentDraft = { ...nd0, tiktok: form.channels.includes("tiktok") || keepTt ? demoTtView(nd0, keepTt) : null,
        youtube: form.channels.includes("youtube") || keepYt ? demoYtView(nd0, keepYt) : null,
        bilibili: form.channels.includes("bilibili") || keepBl ? demoBlView(keepBl) : null };
      apply({ ...nd, updated_at: new Date().toISOString() }, true);
      if (!quiet) toast(t("已保存"));
      return nd;
    }
    setBusy("save");
    try {
      const body = { kind: form.kind, title: form.title, body: form.body, hashtags: form.hashtags, lang: form.lang, channels: form.channels, ...ttBody(form), ...blBody(form), ...plBody(form) };
      const nd: ContentDraft = cur ? await contentApi.update(cur.id, body) : await contentApi.create(body);
      apply(nd, true);
      if (!quiet) toast(t("已保存"));
      return nd;
    } catch (e: any) { toast(errText(e, t("没保存成功，请重试"))); return null; } finally { setBusy(""); }
  };
  const ensureSaved = async (confirmed = false): Promise<ContentDraft | null> => (dRef.current && !dirty ? dRef.current : save(true, confirmed));

  // 去掉片尾品牌卡重新成片（TikTok 发布规范不允许在发到 TikTok 的内容里加品牌名/标志/水印）：确定性动作——
  // 只改成片规格 end_card=null（后端 RenderBody：显式 null = 不要片尾卡）再排队成片；审批中的内容后端不许重新成片（按钮不出现）
  const dropEndCard = async () => {
    if (!(await confirmChange(t("去掉片尾品牌卡后会重新生成视频，继续吗？")))) return;
    const cur = await ensureSaved(true); if (!cur) return;
    if (demo) { demoRender(cur, { ...(cur.video?.spec || {}), end_card: null }, apply, setD); return; }
    setEcBusy(true);
    try { const r: any = await contentApi.render(cur.id, { end_card: null }); apply(r?.draft); toast(t("正在重新成片（不带片尾品牌卡）")); }
    catch (e: any) { toast(errText(e, t("没能开始生成，请稍后再试"))); } finally { setEcBusy(false); }
  };

  const doDelete = async () => {
    if (!d || !(await uiConfirm(t("删除这条内容？删除后不能恢复。")))) return;
    if (demo) { onDeleted(d.id); toast(t("已删除")); return; }
    setBusy("del");
    try { await contentApi.remove(d.id); onDeleted(d.id); toast(t("已删除")); }
    catch (e: any) { toast(errText(e, t("没删掉，请稍后再试"))); } finally { setBusy(""); }
  };

  const hero = (
    <section className="qs-hero qs-in">
      <div className="qs-hero-main">
        <span className="qs-glyph" style={{ width: 40, height: 40, borderRadius: 10 }}><Ico k={f.kind === "video" ? "video" : "post"} /></span>
        <div style={{ minWidth: 0 }}>
          <div style={{ marginBottom: 2 }}><QsLink onClick={onBack}>{t("← 返回内容列表")}</QsLink></div>
          <div className="qs-hero-tt" style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{f.title.trim() || t("未命名内容")}</div>
          <div className="qs-hero-sub">
            {d ? [d.kind === "video" ? t("短视频") : t("图文"), person(d.created_by_name) ? td(person(d.created_by_name)) : "",
              d.updated_at ? `${t("更新于")} ${dayLabel(toDate(d.updated_at))} ${hm(toDate(d.updated_at))}` : ""].filter(Boolean).join(" · ") : t("新内容 · 保存或上传素材后自动建档")}
          </div>
        </div>
      </div>
      <div className="qs-hero-side">
        {d && <QsPill tone={TONE[st] || "off"}>{stLabel(meta, d)}</QsPill>}
        {d && can.delete && <QsBtn kind="danger" sm onClick={doDelete} disabled={!!busy}>{t("删除")}</QsBtn>}
      </div>
      {d && st === "rejected" && (d.results?.reject_note || d.results?.rejected_by) && (
        <div style={{ flexBasis: "100%", borderTop: "1px solid var(--qs-line)", paddingTop: 10 }}>
          <div className="qs-row-why">{t("老板已驳回")}{d.results?.reject_note ? `：${d.results.reject_note}` : ""}</div>
          <div className="qk-cc-sub">{t("按意见修改后重新检查，再提交审批。")}</div>
        </div>
      )}
    </section>
  );

  return (
    <>
      {hero}
      {d && st === "pending" && <PreviewConfirm d={d} meta={meta} demo={demo} toast={toast} one={one} apply={apply} />}
      {/* 发布区：批准后 + 自动发布全部没成功（failed）也要看到每个平台的原因与下一步 */}
      {d && (PUBLISHED.has(st) || st === "failed") && <PublishPanel d={d} meta={meta} demo={demo} toast={toast} apply={apply} onMetaChange={onMetaChange} />}
      <div className="qs-cols">
        <div className="qs-stack">
          <EditCard f={f} setF={setF} d={d} meta={meta} canEdit={canEdit} dirty={dirty} busy={busy} accent={accent} onSave={() => save(false)}
            demo={demo} onMetaChange={onMetaChange} onDropEndCard={dropEndCard} ecBusy={ecBusy} />
          <MediaCard d={d} meta={meta} demo={demo} toast={toast} canEdit={canEdit} ensureSaved={ensureSaved} apply={apply} setD={setD} confirmChange={confirmChange} />
        </div>
        <div className="qs-stack">
          <RenderCard d={d} f={f} meta={meta} demo={demo} toast={toast} canEdit={canEdit} accent={accent} ensureSaved={ensureSaved} apply={apply} setD={setD}
            confirmChange={confirmChange} onDropEndCard={dropEndCard} ecBusy={ecBusy} />
          <CheckCard d={d} demo={demo} toast={toast} dirty={dirty} ensureSaved={ensureSaved} apply={apply} />
        </div>
      </div>
      {/* 「AI 可能出错」+「了解更多」：草稿与成片预览都在这一页（两壳共用这一份） */}
      <AiNote color="var(--qs-ink3)" style={{ marginTop: 14 }} />
    </>
  );
}

// ── 编辑：标题 / 正文 / 话题 / 语言 / 目标平台 ─────────────────────────────
function EditCard({ f, setF, d, meta, canEdit, dirty, busy, accent, onSave, demo, onMetaChange, onDropEndCard, ecBusy }: {
  f: Form; setF: (fn: (x: Form) => Form) => void; d: ContentDraft | null; meta: Meta | null; canEdit: boolean; dirty: boolean; busy: string;
  accent?: string; onSave: () => void; demo: boolean; onMetaChange: () => void; onDropEndCard: () => void; ecBusy: boolean;
}) {
  useLang();
  const [tag, setTag] = useState("");
  const set = (k: keyof Form, v: any) => setF((x) => ({ ...x, [k]: v }));
  const addTags = (raw: string) => {
    const parts = raw.split(/[,，、\s]+/).map((x) => x.replace(/^[#＃]+/, "").trim()).filter(Boolean);
    if (!parts.length) return;
    setF((x) => ({ ...x, hashtags: [...x.hashtags, ...parts.filter((p) => !x.hashtags.includes(p))].slice(0, 30) }));
    setTag("");
  };
  const chans = meta?.channels?.length ? meta.channels.map((c) => c.key) : Object.keys(CH_ZH);
  // 三家 + TikTok 按后端 publish 显示；后端没给（旧后端）照说法
  const platNote = (k: string): ReactNode => (k === "douyin" || k === "xiaohongshu" ? t("发布时在手机 App 里点发布")
    : k === "wechat_channels" ? t("发布时在视频号助手网页或手机微信里发")
    // 托管模式：自动发布通道暂不开放、连接向导也不开放 → 不出「未连接 · 去连接」，一律素材包手动发
    : meta?.hosted_manual_only ? t("下载素材包后手动发布")
    : pubOf(meta, k) ? <PubNote k={k} p={pubOf(meta, k) as PubState} demo={demo} onChanged={onMetaChange} />
    : AUTO_LATER.has(k) ? t("自动发布即将开放，现在可下载素材包手动发") : t("下载素材包后手动发布"));
  const st = d?.status || "draft";
  return (
    <QsCard flat id="qk-cc-edit" title={t("内容")} sub={!canEdit ? t("已发布的内容不能再修改") : (st === "pending" || st === "approved") ? t("修改后需要重新提交审批") : undefined}
      action={<SegSlide size="sm" value={f.kind} label={t("内容类型")} accent={accent}
        options={[["post", t("图文")], ["video", t("短视频")]]} onChange={(k) => canEdit && set("kind", k)} />}>
      <label className="qk-cc-field"><span className="qk-cc-lb">{t("标题")}</span>
        <input className="qk-cc-in" value={f.title} maxLength={200} disabled={!canEdit} placeholder={t("一句话说清这条内容")}
          onChange={(e) => set("title", e.target.value)} /></label>
      <label className="qk-cc-field"><span className="qk-cc-lb">{t("正文")}<small>{f.body.length ? `${f.body.length} ${t("字")}` : ""}</small></span>
        <textarea className="qk-cc-in" value={f.body} rows={7} maxLength={20000} disabled={!canEdit} placeholder={t("写下要发布的正文；做短视频时会自动按句排成字幕")}
          onChange={(e) => set("body", e.target.value)} /></label>
      <div className="qk-cc-field"><span className="qk-cc-lb">{t("话题")}<small>{t("回车或逗号分隔")}</small></span>
        <div className="qk-cc-in qk-cc-tags" onClick={(e) => (e.currentTarget.querySelector("input") as HTMLInputElement | null)?.focus()}>
          {f.hashtags.map((h) => (
            <span key={h} className="qk-cc-tag">#{h}{canEdit && <button type="button" aria-label={t("删除")} onClick={() => set("hashtags", f.hashtags.filter((x) => x !== h))}>×</button>}</span>
          ))}
          {canEdit && <input value={tag} placeholder={f.hashtags.length ? "" : t("例如：新品上架")} aria-label={t("话题")}
            onChange={(e) => { const v = e.target.value; if (/[,，、]/.test(v)) addTags(v); else setTag(v); }}
            onKeyDown={(e) => {
              if (e.key === "Enter") { e.preventDefault(); addTags(tag); }
              else if (e.key === "Backspace" && !tag && f.hashtags.length) set("hashtags", f.hashtags.slice(0, -1));
            }}
            onBlur={() => addTags(tag)} />}
        </div></div>
      <div className="qk-cc-field"><span className="qk-cc-lb">{t("语言")}</span>
        <div><SegSlide size="sm" value={f.lang} label={t("语言")} accent={accent}
          options={[["zh", t("中文")], ["en", "English"], ["ms", "Bahasa Melayu"]]} onChange={(k) => canEdit && set("lang", k)} /></div></div>
      <div className="qk-cc-field"><span className="qk-cc-lb">{t("目标平台")}<small>{t("可多选")}</small></span>
        <div className="qk-cc-plats">
          {chans.map((k) => {
            const on = f.channels.includes(k);
            return (
              <div key={k} className="qk-cc-plat">
                <button type="button" className={`qk-cc-chip${on ? " on" : ""}`} disabled={!canEdit} aria-pressed={on}
                  onClick={() => setF((x) => ({ ...x, channels: on ? x.channels.filter((y) => y !== k) : [...x.channels, k],
                    // 第一次选 TikTok：带上默认选项（可见范围仍是「没选」——没有默认值，要人选）
                    tiktok: k === "tiktok" && !on && !x.tiktok ? { ...TT_DEFAULTS } : x.tiktok,
                    // 第一次选 YouTube：带上默认设置（隐私、是否面向儿童、AI 披露仍是「没选」——没有默认值，要人选）
                    youtube: k === "youtube" && !on && !x.youtube ? normYt(null) : x.youtube,
                    // 第一次选 B站：带上默认设置（分区、自制或转载仍是「没选」——没有默认值，要人选）
                    bilibili: k === "bilibili" && !on && !x.bilibili ? { ...BL_DEFAULTS } : x.bilibili }))}>
                  {on && <QsIcon name="check" />}{chLabel(meta, k)}
                </button>
                <span className="qk-cc-note">{platNote(k)}</span>
              </div>
            );
          })}
        </div></div>
      {/* （审计 G-Y6）：托管模式如实说一句（只加状态行·不改布局） */}
      {meta?.hosted_manual_only && <div className="qk-cc-sub" id="qk-cc-hosted-manual" style={{ padding: "0 0 8px" }}>{t("托管模式暂只支持下载素材包手动发布，自动发布下一版开放")}</div>}
      {/* 每个勾选的平台一块「发布要求与设置」（TikTok 那块＝ TikTok 发布选项，装进同一个外壳） */}
      <PlatBlocks f={f} setF={setF} d={d} meta={meta} canEdit={canEdit} dirty={dirty} demo={demo} onDropEndCard={onDropEndCard} ecBusy={ecBusy} />
      {canEdit && (
        <div className="qk-cc-acts">
          <QsBtn kind="pri" onClick={onSave} disabled={!dirty || !!busy}>{busy === "save" ? t("保存中…") : t("保存")}</QsBtn>
          <span className="qk-cc-sub">{dirty ? t("有未保存的修改") : d ? t("已保存") : ""}</span>
        </div>
      )}
    </QsCard>
  );
}

// 目标平台旁小字（三家）：自动发布可用（带主页/账号名）/ 未连接（「去连接」=直接打开发布渠道向导·确定性跳转·不经 AI）/
// 即将开放（服务商的平台审核还没过·发布时下载素材包手动发）
function PubNote({ k, p, demo, onChanged }: { k: string; p: PubState; demo: boolean; onChanged: () => void }) {
  useLang();
  if (p.state === "auto") return <>{t("自动发布可用")}{p.account ? ` · ${p.account}` : ""}</>;
  if (p.state === "coming_soon") return <>{t("即将开放 · 发布时下载素材包手动发")}</>;
  return <>{t("未连接 · 发布时下载素材包手动发")}{" "}
    <QsLink onClick={() => openPublishConnect(k as PublishKey, { demo, onClose: onChanged })}>{t("去连接")}</QsLink></>;
}

// 演示：发布中的平台几秒后「发成功」（收尾规则与后端 publish_approval 一致：有手动平台=部分已发布，否则=已发布）
function demoFinish(d: ContentDraft): ContentDraft {
  const chs: Record<string, ChanRes> = { ...(d.results?.channels || {}) };
  for (const c of Object.keys(chs)) {
    // TikTok 与后端同款：发成功也带一句「需要几分钟处理」，一稿多发再带一句提醒（不拦）
    if (chs[c]?.state === "publishing") chs[c] = { state: "published", at: new Date().toISOString(), post_id: `demo_${d.id}_${c}`, link: `https://example.com/p/${d.id}`,
      ...(c === "tiktok" ? { note: TT_TXT.note_processing, ...(d.channels.length > 1 ? { warn: TT_TXT.warn_multi } : {}) } : {}),
      ...(c === "youtube" ? { link: "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        note: d.youtube?.scheduled ? YT_NOTE.scheduled : YT_NOTE.processing } : {}),
      ...(c === "bilibili" ? { note: BL_TXT.note_review } : {}) };
  }
  const left = d.channels.filter((c) => MARKABLE.has((chs[c] || {}).state));
  return { ...d, status: left.length ? "partially_published" : "published", results: { ...d.results, channels: chs, publishing: false },
    can: _can({ edit: false, share_pack: true, mark_published: !!left.length }) };
}

// 演示：成片进度条走一遍（真实环境由后端排队成片、每 3 秒问一次进度）；做完按新规格重算 TikTok 部分。
// 内容指纹跟着变（与后端一致：成片规格/成片文件进指纹）——TikTok 账号信息按指纹重新现查，问题清单才会更新
function demoRender(cur: ContentDraft, spec: any, apply: ApplyFn, setD: SetDFn) {
  const hash = `${String(cur.content_hash).split("~")[0]}~r${Date.now() % 100000}`;
  apply({ ...cur, kind: "video", status: "draft", guard: null, content_hash: hash, video: { ...cur.video, spec, render: { state: "running", progress: 8 } } });
  let p = 8;
  const iv = window.setInterval(() => {
    p += 14;
    setD((x) => {
      if (!x) return x;
      if (p >= 100) {
        window.clearInterval(iv);
        const nx: ContentDraft = { ...x, content_hash: `${hash}d`, video: { ...x.video, render: { state: "done", progress: 100 }, duration: x.video.duration || 24,
          mp4_url: "demo:video", cover_url: x.video.cover_url || DEMO_COVER, has_timeline: true } };
        return nx.tiktok || nx.channels.includes("tiktok") ? { ...nx, tiktok: demoTtView(nx) } : nx;
      }
      return { ...x, video: { ...x.video, render: { state: "running", progress: p } } };
    });
  }, 700);
}

// ── TikTok 选项与确认（TikTok 发布界面规范）────────────────────────────────────
/** 现查 TikTok 账号信息（creator-info）。on=要不要查；草稿编号或内容指纹变了（如重新提交后）就再查一次——确认面板每次打开都是新查的。 */
function useTtInfo(d: ContentDraft | null, on: boolean, demo: boolean): { info: TtInfo | null; err: string; loading: boolean; reload: () => void } {
  const [info, setInfo] = useState<TtInfo | null>(null);
  const [err, setErr] = useState("");
  const [loading, setLoading] = useState(false);
  const [gen, setGen] = useState(0);
  const dRef = useRef(d); dRef.current = d;
  useEffect(() => {
    const cur = dRef.current;
    if (!on || !cur) { setInfo(null); setErr(""); setLoading(false); return; }
    if (demo) { setInfo(demoTtInfo(cur)); setErr(""); setLoading(false); return; }
    let alive = true;
    setLoading(true); setErr("");
    contentApi.tiktokCreatorInfo(cur.id)
      .then((r: any) => { if (alive) setInfo(r && typeof r === "object" ? r as TtInfo : null); })
      .catch((e: any) => { if (alive) { setInfo(null); setErr(td(e?.detail || "") || t("TikTok 账号信息暂时取不到，请稍后重试")); } })
      .finally(() => { if (alive) setLoading(false); });
    return () => { alive = false; };
  }, [d?.id, d?.content_hash, on, demo, gen]);   // eslint-disable-line react-hooks/exhaustive-deps
  return { info, err, loading, reload: () => setGen((g) => g + 1) };
}

/** TikTok 每帖选项（草稿编辑与老板确认面板共用）。规则：可见范围没有默认值、只能从可选项里人选（视频只有「所有人」）；
 *  互动默认不勾、账号在 App 里关掉的置灰；商业内容披露默认关，打开后至少一项，勾了品牌合作「仅自己」不可选；
 *  AI 生成标注默认开（图集接口没有这一项）；发到 TikTok 草稿箱时视频的可见范围/互动/披露由创作者在 App 里设置。 */
function TtOptions({ o, pt, info, meta, disabled, onChange }: {
  o: TtOpts; pt: string; info: TtInfo | null; meta: Meta | null; disabled: boolean; onChange: (o: TtOpts) => void;
}) {
  useLang();
  const set = (k: keyof TtOpts, v: any) => onChange(normTt({ ...o, [k]: v }));
  const vDraft = o.to_draft && pt === "video";
  const labels: Record<string, string> = { ...TT_PRIV_ZH, ...(meta?.tiktok?.privacy_labels || {}), ...(info?.privacy_labels || {}) };
  // 可选的可见范围：视频接口只发公开视频；图集=账号现查的可选项（没现查到时四项都列，发布前后端还会按账号设置核对）
  const base = pt === "video" ? ["PUBLIC_TO_EVERYONE"]
    : info?.connected && info.settings_ok && info.post_type === "photo" ? info.privacy_options.map((p) => p.key) : TT_PRIV;
  const priv = o.privacy_level && !base.includes(o.privacy_level) ? [...base, o.privacy_level] : base;   // 库里存的值不在可选项里也显示出来（下面会提示）
  const avail = (k: string) => !(info?.interactions || []).some((x) => x.key === k && !x.available);
  const inter = pt === "video" ? ["allow_comment", "allow_duet", "allow_stitch"] : ["allow_comment"];
  const draftOk = !(info?.connected && !info.draft_supported);
  const brand = ttBrandLabel(o);
  const aiNote = td(info?.ai_note || (pt === "video" || !pt ? TT_TXT.ai_note : TT_TXT.ai_photo_na));
  return (
    <div className="qk-cc-tt">
      <div className="qk-cc-ttrow">
        <div className="qk-cc-ttk">{t("谁可以看这条")}<small>{vDraft ? t("发到草稿箱时，在 TikTok App 里选择") : t("必须手动选择，没有默认值")}</small></div>
        <div className="qk-cc-ttv">
          <select className="qk-cc-in" value={vDraft ? "" : o.privacy_level || ""} disabled={disabled || vDraft} aria-label={t("谁可以看这条")}
            onChange={(e) => set("privacy_level", e.target.value || null)}>
            <option value="" disabled>{vDraft ? t("在 TikTok App 里选择") : t("请选择")}</option>
            {priv.map((k) => (
              <option key={k} value={k} disabled={(k === "SELF_ONLY" && o.commercial && o.branded_content) || !base.includes(k)}>{td(labels[k] || k)}</option>
            ))}
          </select>
          {pt === "video" && !o.to_draft && <span className="qk-cc-note">{t("视频只能设为「所有人」可见；不想公开可以选「发到 TikTok 草稿箱」")}</span>}
          {o.commercial && o.branded_content && !vDraft && <span className="qk-cc-note">{td(TT_TXT.branded_private)}</span>}
        </div>
      </div>
      <div className="qk-cc-ttrow">
        <div className="qk-cc-ttk">{t("互动")}<small>{t("默认都不勾，需要的自己勾上")}</small></div>
        <div className="qk-cc-ttv qk-cc-cks">
          {inter.map((k) => {
            const ok = avail(k);
            const on = !!o[k as keyof TtOpts];
            return (
              <label key={k} className={`qk-cc-ck${!ok || vDraft ? " off" : ""}`}>
                {/* 账号在 App 里关掉的：置灰不能勾（库里已经勾了的允许取消，好把问题改掉） */}
                <input type="checkbox" checked={on} disabled={disabled || vDraft || (!ok && !on)} onChange={(e) => set(k as keyof TtOpts, e.target.checked)} />
                <span>{t(TT_INTER[k])}{!ok && <small>{t("这个账号在 TikTok App 里关闭了这一项")}</small>}</span>
              </label>
            );
          })}
        </div>
      </div>
      <div className="qk-cc-ttrow">
        <div className="qk-cc-ttk">{t("商业内容披露")}<small>{td(info?.commercial?.hint || TT_TXT.commercial_hint)}</small></div>
        <QsSwitch on={o.commercial} onChange={() => set("commercial", !o.commercial)} disabled={disabled || vDraft} label={t("商业内容披露")} />
      </div>
      {o.commercial && !vDraft && (
        <div className="qk-cc-ttsub">
          <label className="qk-cc-ck">
            <input type="checkbox" checked={o.your_brand} disabled={disabled} onChange={(e) => set("your_brand", e.target.checked)} />
            <span>{t("你的品牌")}<small>{t("推广你自己或你自己的生意")}</small></span>
          </label>
          <label className={`qk-cc-ck${o.privacy_level === "SELF_ONLY" && !o.branded_content ? " off" : ""}`}>
            <input type="checkbox" checked={o.branded_content} disabled={disabled || (o.privacy_level === "SELF_ONLY" && !o.branded_content)}
              onChange={(e) => set("branded_content", e.target.checked)} />
            <span>{t("品牌合作")}<small>{o.privacy_level === "SELF_ONLY" ? td(TT_TXT.branded_private) : t("推广其他品牌或第三方")}</small></span>
          </label>
          {/* 勾了哪项就说清会被怎么标注；一项都没勾的提醒在下方问题清单里（不重复显示） */}
          {brand ? <div className="qk-cc-note">{td(brand)}</div> : null}
        </div>
      )}
      <div className="qk-cc-ttrow">
        <div className="qk-cc-ttk">{t("AI 生成标注")}<small>{aiNote}</small></div>
        {pt !== "photo" ? <QsSwitch on={o.ai_generated} onChange={() => set("ai_generated", !o.ai_generated)} disabled={disabled || vDraft} label={t("AI 生成标注")} /> : null}
      </div>
      <div className="qk-cc-ttrow">
        <div className="qk-cc-ttk">{t("发到 TikTok 草稿箱")}
          <small>{o.to_draft ? td(info?.draft_note || TT_TXT.draft_note) : t("不直接公开：先发到 TikTok 草稿箱，在 App 里设置好再发布")}</small>
          {!draftOk && <small>{td(TT_TXT.draft_scope)}</small>}</div>
        <QsSwitch on={o.to_draft} onChange={() => set("to_draft", !o.to_draft)} disabled={disabled || (!draftOk && !o.to_draft)} label={t("发到 TikTok 草稿箱")} />
      </div>
    </div>
  );
}

/** TikTok 还差什么（后端原文·经词典三语）。strong=连了自动发布（提交/确认会被拦）→ 红；没连 → 黄（只是提醒）。
 *  片尾品牌卡那一条带确定性按钮「去掉片尾卡重新成片」。 */
function TtProblemList({ list, strong, onDropEndCard, ecBusy }: { list: string[]; strong: boolean; onDropEndCard?: () => void; ecBusy?: boolean }) {
  useLang();
  if (!list.length) return <div className="qk-cc-grp ok"><i />{t("TikTok 选项已设置齐全")}</div>;
  return (
    <div className="qk-cc-hits">
      {list.map((p) => (
        <div key={p} className={`qk-cc-hit ${strong ? "red" : "amber"}`}>
          <b>{td(p)}</b>
          {p === TT_TXT.watermark && onDropEndCard ? (
            <div style={{ marginTop: 6 }}><QsBtn sm onClick={onDropEndCard} disabled={ecBusy}>{ecBusy ? t("处理中…") : t("去掉片尾卡重新成片")}</QsBtn></div>
          ) : null}
        </div>
      ))}
    </div>
  );
}

// ── 每个平台一块「发布要求与设置」────────────
// 勾上一个平台就在「目标平台」下面出现它的一块（按勾选顺序），没勾的不显示。块头一行：平台名 + 自动/手动 + 摘要（「2 项要处理」）；
// 默认收起，有必须改的问题（block）默认展开。展开：要求清单逐条 ✓/✗（随正文 / 素材实时变化·没满足的那条用 TikTok 同款红/黄条）、
// 平台提示、这个平台的每帖设置。判定规则只有一份（后端 shared/platform_rules·前端用 meta.rules 或生成副本）。
// 新增平台 = 规则表加一项；设置是单选/开关的走通用组件 PlOptions（不用写代码），复杂的（像 TikTok）在 PL_BLOCKS 注册一个组件。
type PlBlockProps = { k: string; rule: PlRule; rules: PlRules; mode: "auto" | "manual"; facts: PlFacts; f: Form;
  setF: (fn: (x: Form) => Form) => void; d: ContentDraft | null; meta: Meta | null; canEdit: boolean; dirty: boolean; demo: boolean;
  open: boolean; onToggle: () => void; onDropEndCard: () => void; ecBusy: boolean };
type PlProb = { level: "block" | "warn"; text: string };

/** 这家企业这个平台走自动还是手动：meta.modes（后端与适配器同口径）→ 草稿视图 → 发布渠道状态；规则表说不能自动发布的一律手动。 */
function plMode(meta: Meta | null, d: ContentDraft | null, rule: PlRule): "auto" | "manual" {
  if (!rule.auto_capable) return "manual";
  const m = meta?.modes?.[rule.key] || d?.platforms?.find((x) => x.key === rule.key)?.mode
    || (pubOf(meta, rule.key)?.state === "auto" ? "auto" : "manual");
  return m === "auto" ? "auto" : "manual";
}

/** 块的外壳：块头（点一下展开/收起·鼠标经过只高亮）+ 要求清单 + 提示 + 设置（children）。rows：要求清单；failStyled=没满
 *  足的那条直接用红/黄条（通用平台）；TikTok 的问题条由它自己的 TtProblemList 出（沿用原文）。 */
function PlShell({ rule, rules, mode, rows, probs, failStyled, open, onToggle, children }: {
  rule: PlRule; rules: PlRules; mode: "auto" | "manual"; rows: PlRow[]; probs: PlProb[]; failStyled: boolean; open: boolean;
  onToggle: () => void; children?: ReactNode;
}) {
  useLang();
  const ui = rules.ui || PL_RULES.ui, cur = rules.cur || PL_RULES.cur;
  const nb = probs.filter((p) => p.level === "block").length;
  const [sum, tone] = !probs.length ? [td(ui.ok), "ok"]
    : nb ? [tf(ui.todo, { n: probs.length }), "red"] : [tf(ui.todo_soft, { n: probs.length }), "amber"];
  return (
    <div className={`qk-cc-plb${open ? " open" : ""}`} data-plat={rule.key}>
      <button type="button" className="qk-cc-plh" aria-expanded={open} onClick={onToggle}>
        <b>{td(rule.name)}</b>
        <QsPill tone={mode === "auto" ? "acc" : "off"}>{td(mode === "auto" ? ui.auto : ui.manual)}</QsPill>
        <span className={`qk-cc-pls ${tone}`}><i />{sum}</span>
        <span className="qk-cc-plc" aria-hidden="true"><QsIcon name="chevron" /></span>
      </button>
      {open && (
        <div className="qk-cc-plbd">
          {!!rows.length && (
            <div className="qk-cc-plreq">
              {rows.map((r) => {
                const c = rule.checks[r.i];
                const lv = plLevel(rule, c, mode === "auto");
                const hit = !r.ok && failStyled;
                const over = c.type === "text_max" && r.cur != null && c.n ? r.cur / c.n : null;
                return (
                  <div key={r.i} className={`qk-cc-plr ${r.ok ? "ok" : lv === "block" ? "red" : "amber"}${hit ? " qk-cc-hit" : ""}`}>
                    <span className="ic"><QsIcon name={r.ok ? "check" : "x"} /></span>
                    <span className="tx">{tf(hit ? plProblemTpl(c, lv) : plRowTpl(rule, c), c.vars)}</span>
                    {over != null && <span className="mt"><PxMeter frac={Math.min(1, over)} tone={over > 1 ? "warn" : "acc"} rows={1} /></span>}
                    {r.cur != null && c.cur && cur[c.cur] ? <span className="cv">{tf(cur[c.cur], { d: r.cur })}</span> : null}
                  </div>
                );
              })}
            </div>
          )}
          {children}
          {!!rule.tips.length && <div className="qk-cc-pltips">{rule.tips.map((x) => <div key={x}>{td(x)}</div>)}</div>}
        </div>
      )}
    </div>
  );
}

/** 通用每帖设置（规则表 options：开关 / 单选）。只显示对这条内容适用的项（如 Instagram「Reels 同时出现在主页动态」只对单个视频）。 */
function PlOptions({ rule, facts, value, disabled, onChange }: {
  rule: PlRule; facts: PlFacts; value: Record<string, any>; disabled: boolean; onChange: (v: Record<string, any>) => void;
}) {
  useLang();
  const shown = rule.options.filter((o) => (PL_WHEN[o.when || ""] || PL_WHEN[""])(facts));
  if (!shown.length) return null;
  const set = (k: string, v: any) => onChange({ ...value, [k]: v });
  return (
    <div className="qk-cc-tt qk-cc-plset">
      {shown.map((o) => (
        <div key={o.key} className="qk-cc-ttrow">
          <div className="qk-cc-ttk">{td(o.label)}{o.help ? <small>{td(o.help)}</small> : null}</div>
          {o.type === "bool"
            ? <QsSwitch on={!!value[o.key]} onChange={() => set(o.key, !value[o.key])} disabled={disabled} label={td(o.label)} />
            : <div className="qk-cc-ttv"><select className="qk-cc-in" value={String(value[o.key] ?? o.default)} disabled={disabled} aria-label={td(o.label)}
                onChange={(e) => set(o.key, e.target.value)}>
                {(o.values || []).map((v) => <option key={v.v} value={v.v}>{td(v.label)}</option>)}
              </select></div>}
        </div>
      ))}
    </div>
  );
}

/** 手动发（没连接 / 平台没有接口）时不列 auto_only 的检查——那是官方接口那条路的限制（与后端 platform_view 同口径）。 */
const plVisible = (rule: PlRule, rows: PlRow[], mode: "auto" | "manual"): PlRow[] =>
  rows.filter((r) => mode === "auto" || !rule.checks[r.i].auto_only);

/** 通用平台块：没满足的要求就是问题（与后端 platform_view 同口径），设置走规则表。 */
function PlGenericBlock({ rule, rules, mode, facts, f, setF, canEdit, open, onToggle }: PlBlockProps) {
  const rows = plVisible(rule, plEval(rule, facts), mode);
  const probs: PlProb[] = rows.filter((r) => !r.ok).map((r) => {
    const c = rule.checks[r.i], level = plLevel(rule, c, mode === "auto");
    return { level, text: tf(plProblemTpl(c, level), c.vars) };
  });
  return (
    <PlShell rule={rule} rules={rules} mode={mode} rows={rows} probs={probs} failStyled open={open} onToggle={onToggle}>
      {rule.options.length > 0 && (
        <PlOptions rule={rule} facts={facts} value={f.opts[rule.key] || plFullOpts(rule, null)} disabled={!canEdit}
          onChange={(v) => setF((x) => ({ ...x, opts: { ...x.opts, [rule.key]: v } }))} />
      )}
    </PlShell>
  );
}

// 草稿编辑里的 TikTok 发布选项 = TikTok 那块（选项与问题原文不变·只是装进统一外壳·选了 TikTok 才出现）。连了 TikTok 自
// 动发布时现查一次账号设置（好把账号关掉的互动置灰）。问题清单 = 规则表判定出的结构性问题（TikTok 原文）+ 选项问题（
// ttProblems）——顺序与后端 option_problems 一致。
function TtEditBlock({ rule, rules, mode, facts, f, setF, d, meta, canEdit, dirty, demo, open, onToggle, onDropEndCard, ecBusy }: PlBlockProps) {
  useLang();
  const auto = mode === "auto";
  const { info } = useTtInfo(d, !!d && auto && canEdit, demo);
  const pt = ttPostType(f.kind, d);
  const pending = d?.status === "pending";
  const rows = plEval(rule, facts);
  // 改了还没保存=本地即时核对；保存后以后端为准（现查到账号设置时用现查后的那份）
  const probs = !d || dirty
    ? [...new Set([...rows.filter((r) => !r.ok && r.msg && TT_MSG[r.msg]).map((r) => TT_MSG[r.msg]),
      ...ttProblems(f.tiktok, pt, { endCard: ttEndCard(f.kind, d), info })])]
    : (info?.problems || d.tiktok?.problems || []);
  return (
    <PlShell rule={rule} rules={rules} mode={mode} rows={rows} probs={probs.map((p) => ({ level: auto ? "block" : "warn", text: p }))}
      failStyled={false} open={open} onToggle={onToggle}>
      <TtProblemList list={probs} strong={auto} onDropEndCard={canEdit && !pending ? onDropEndCard : undefined} ecBusy={ecBusy} />
      <div className="qk-cc-field" id="qk-cc-tt">
        <span className="qk-cc-lb">{t("TikTok 发布选项")}
          <small>{auto ? t("每一项都要人来选；老板在预览里确认后才会发出") : t("TikTok 还没连接自动发布：选项先存着，发 TikTok 时可下载素材包在 App 里发")}</small></span>
        <TtOptions o={f.tiktok || TT_DEFAULTS} pt={pt} info={info} meta={meta} disabled={!canEdit}
          onChange={(n) => setF((x) => ({ ...x, tiktok: n }))} />
      </div>
    </PlShell>
  );
}

// ── B站：投稿设置（分区现查·无默认值 / 自制或转载 / 转载来源 / 未经授权禁止转载）──────────────────────────
/** 现查 B站账号与分区表（bilibili/info）。on=要不要查；草稿编号或内容指纹变了就再查一次——确认面板每次打开都是新查的。 */
function useBlInfo(d: ContentDraft | null, on: boolean, demo: boolean): { info: BlInfo | null; err: string; loading: boolean; reload: () => void } {
  const [info, setInfo] = useState<BlInfo | null>(null);
  const [err, setErr] = useState("");
  const [loading, setLoading] = useState(false);
  const [gen, setGen] = useState(0);
  const dRef = useRef(d); dRef.current = d;
  useEffect(() => {
    const cur = dRef.current;
    if (!on || !cur) { setInfo(null); setErr(""); setLoading(false); return; }
    if (demo) { setInfo(demoBlInfo(cur)); setErr(""); setLoading(false); return; }
    let alive = true;
    setLoading(true); setErr("");
    contentApi.bilibiliInfo(cur.id)
      .then((r: any) => { if (alive) setInfo(r && typeof r === "object" ? r as BlInfo : null); })
      .catch((e: any) => { if (alive) { setInfo(null); setErr(td(e?.detail || "") || t("B站账号信息暂时取不到，请稍后重试")); } })
      .finally(() => { if (alive) setLoading(false); });
    return () => { alive = false; };
  }, [d?.id, d?.content_hash, on, demo, gen]);   // eslint-disable-line react-hooks/exhaustive-deps
  return { info, err, loading, reload: () => setGen((g) => g + 1) };
}

/** B站投稿设置（草稿编辑与老板确认面板共用）：分区只能从现查到的二级分区里人选（没有默认值）；自制 / 转载人选（没有默认值），
 *  转载要写来源；未经授权禁止转载默认关。接口没有的定时 / AI 声明 / 商业声明如实写明。 */
function BlOptions({ o, parts, loading, err, disabled, onChange, apiNote = true }: {
  o: BlOpts; parts?: BlPart[]; loading?: boolean; err?: string; disabled: boolean; onChange: (o: BlOpts) => void;
  apiNote?: boolean;   // 「接口没有定时/AI/商业声明」那句：草稿编辑块下方的平台提示里已有，只在老板确认面板里显示
}) {
  useLang();
  const nm = useId();
  const set = (k: keyof BlOpts, v: any) => onChange(normBl({ ...o, [k]: v }));
  const known = blPartIds(parts);
  return (
    <div className="qk-cc-tt">
      <div className="qk-cc-ttrow">
        <div className="qk-cc-ttk">{t("分区")}<small>{t("必须手动选择，没有默认值")}</small></div>
        <div className="qk-cc-ttv">
          <select className="qk-cc-in" value={o.tid ? String(o.tid) : ""} disabled={disabled || !parts?.length} aria-label={t("分区")}
            onChange={(e) => set("tid", e.target.value ? Number(e.target.value) : null)}>
            <option value="" disabled>{loading ? t("正在向 B站现查分区…") : parts?.length ? t("请选择") : t("连上 B站后才能选分区")}</option>
            {o.tid && !known.has(o.tid) ? <option value={String(o.tid)}>{tf("分区 {n}", { n: o.tid })}</option> : null}
            {(parts || []).map((g) => (
              <optgroup key={g.id} label={g.name}>{g.children.map((k) => <option key={k.id} value={String(k.id)}>{k.name}</option>)}</optgroup>
            ))}
          </select>
          {err ? <span className="qk-cc-note">{err}</span> : null}
        </div>
      </div>
      <div className="qk-cc-ttrow">
        <div className="qk-cc-ttk">{t("类型")}<small>{t("必须手动选择，没有默认值")}</small></div>
        <div className="qk-cc-ttv qk-cc-cks">
          {[1, 2].map((v) => (
            <label key={v} className="qk-cc-ck">
              <input type="radio" name={`qk-cc-bl-cr-${nm}`} checked={o.copyright === v} disabled={disabled} onChange={() => set("copyright", v)} />
              <span>{t(BL_CR[String(v)])}<small>{v === 1 ? t("本企业自己拍摄制作的视频") : t("转载别人的视频，要写明来源")}</small></span>
            </label>
          ))}
        </div>
      </div>
      {o.copyright === 2 && (
        <div className="qk-cc-ttrow">
          <div className="qk-cc-ttk">{t("转载来源")}<small>{td(BL_TXT.source_hint)}</small></div>
          <div className="qk-cc-ttv"><input className="qk-cc-in" value={o.source} maxLength={200} disabled={disabled} aria-label={t("转载来源")}
            onChange={(e) => onChange({ ...o, source: e.target.value })} /></div>
        </div>
      )}
      <div className="qk-cc-ttrow">
        <div className="qk-cc-ttk">{t("未经授权禁止转载")}<small>{t("打开后，别人转载这条视频要先得到你的授权")}</small></div>
        <QsSwitch on={o.no_reprint} onChange={() => set("no_reprint", !o.no_reprint)} disabled={disabled} label={t("未经授权禁止转载")} />
      </div>
      {apiNote && <div className="qk-cc-note">{td(BL_TXT.no_api_fields)}</div>}
    </div>
  );
}

/** 草稿编辑里的 B站那块：结构性要求（规则表）逐条 ✓/✗；连了 B站自动发布才出投稿设置（分区现查一次）；没连 = 在 B站 App 或网页投稿时选。 */
function BlEditBlock({ rule, rules, mode, facts, f, setF, d, canEdit, demo, open, onToggle }: PlBlockProps) {
  useLang();
  const auto = mode === "auto";
  const bl = useBlInfo(d, !!d && auto && canEdit, demo);
  const rows = plVisible(rule, plEval(rule, facts), mode);
  const parts = bl.info?.connected ? bl.info.partitions : undefined;
  const sets = auto ? blProblems(f.bilibili ? normBl(f.bilibili) : null, parts?.length ? blPartIds(parts) : null) : [];
  const probs: PlProb[] = [...rows.filter((r) => !r.ok).map((r) => {
    const c = rule.checks[r.i], level = plLevel(rule, c, auto);
    return { level, text: tf(plProblemTpl(c, level), c.vars) };
  }), ...sets.map((p): PlProb => ({ level: "block", text: td(p) }))];
  return (
    <PlShell rule={rule} rules={rules} mode={mode} rows={rows} probs={probs} failStyled open={open} onToggle={onToggle}>
      {auto ? (
        <div className="qk-cc-field" id="qk-cc-bl">
          <span className="qk-cc-lb">{t("B站投稿设置")}<small>{t("分区和「自制 / 转载」要人来选；老板在预览里确认后才会投稿")}</small></span>
          {!!sets.length && <div className="qk-cc-hits">{sets.map((p) => <div key={p} className="qk-cc-hit red"><b>{td(p)}</b></div>)}</div>}
          <BlOptions o={f.bilibili ? normBl(f.bilibili) : BL_DEFAULTS} parts={parts} loading={bl.loading}
            err={bl.err || (bl.info?.error ? td(bl.info.error.title) : "")} disabled={!canEdit} apiNote={false}
            onChange={(n) => setF((x) => ({ ...x, bilibili: n }))} />
        </div>
      ) : <div className="qs-note" style={{ padding: "4px 0" }}>{t("B站还没连接自动发布：分区和「自制 / 转载」在 B站 App 或网页投稿时选")}</div>}
    </PlShell>
  );
}

// 需要专门界面的平台在这里注册（其余平台用通用块：规则表 + 通用设置）
const PL_BLOCKS: Record<string, ComponentType<PlBlockProps>> = { tiktok: TtEditBlock, youtube: YtEditBlock, bilibili: BlEditBlock };

/** 这一块有没有必须改的问题（block·只有自动发布的平台才有）：决定块默认展开。TikTok 另算选项问题（与 TtEditBlock 同一套函数）。 */
function plHasBlock(rule: PlRule, mode: "auto" | "manual", facts: PlFacts, f: Form, d: ContentDraft | null): boolean {
  if (mode !== "auto") return false;
  if (plEval(rule, facts).some((r) => !r.ok && plLevel(rule, rule.checks[r.i], true) === "block")) return true;
  if (rule.key === "youtube") return ytProblems(f.youtube, null).length > 0;
  if (rule.key === "bilibili") return blProblems(f.bilibili ? normBl(f.bilibili) : null).length > 0;
  return rule.key === "tiktok" && ttProblems(f.tiktok, ttPostType(f.kind, d), { endCard: ttEndCard(f.kind, d) }).length > 0;
}

/** 「目标平台」下面：每个勾选的平台一块（按勾选顺序）。收起/展开按平台记住；没手动点过的，出现必须改的问题时自动展开
 *  （展开后就留着——改好了也不会在手底下突然收起）。 */
function PlatBlocks(p: Omit<PlBlockProps, "k" | "rule" | "rules" | "mode" | "facts" | "open" | "onToggle">) {
  useLang();
  const [opened, setOpened] = useState<Record<string, boolean>>({});
  const rules = plRules(p.meta);
  // 每个平台按自己那一版成片算（按平台各出一版时宽高 / 大小各不相同）
  const factsOf = (k: string) => plFacts({ kind: p.f.kind, title: p.f.title, body: p.f.body, hashtags: p.f.hashtags, media: p.d?.media, video: p.d?.video }, k);
  const list = p.f.channels.map((k) => rules.platforms.find((r) => r.key === k)).filter((r): r is PlRule => !!r);
  const items = list.map((rule) => {
    const mode = plMode(p.meta, p.d, rule), facts = factsOf(rule.key);
    return { rule, mode, facts, hasBlock: plHasBlock(rule, mode, facts, p.f, p.d) };
  });
  const latch = items.filter((x) => x.hasBlock && opened[x.rule.key] === undefined).map((x) => x.rule.key).join(",");
  useEffect(() => { if (latch) setOpened((o) => ({ ...o, ...Object.fromEntries(latch.split(",").map((k) => [k, true])) })); }, [latch]);
  if (!items.length) return null;
  return (
    <div className="qk-cc-field">
      <span className="qk-cc-lb">{t("各平台的发布要求与设置")}<small>{t("按勾选顺序 · 点平台名展开或收起")}</small></span>
      <div className="qk-cc-plbs">
        {items.map(({ rule, mode, facts, hasBlock }) => {
          const open = opened[rule.key] ?? hasBlock;
          const Block = PL_BLOCKS[rule.key] || PlGenericBlock;
          return <Block key={rule.key} {...p} k={rule.key} rule={rule} rules={rules} mode={mode} facts={facts} open={open}
            onToggle={() => setOpened((o) => ({ ...o, [rule.key]: !open }))} />;
        })}
      </div>
    </div>
  );
}

// 账号头像：TikTok 给的是带过期参数的临时地址——只认 https、不带来源页；加载不了（演示站 CSP 只许本站图片 / 地址过期）→ 首字母
function TtAvatar({ url, name }: { url: string; name: string }) {
  const [bad, setBad] = useState(false);
  const av = /^https:\/\//.test(url || "") && !bad ? url : "";
  const ch = (String(name || "").replace(/^@/, "").trim()[0] || "T").toUpperCase();
  return <span className="qk-cc-ttav" aria-hidden="true">{av ? <img src={av} alt="" referrerPolicy="no-referrer" onError={() => setBad(true)} /> : <span>{ch}</span>}</span>;
}

/** 老板「预览并确认」里的 TikTok 一块：发到哪个账号（现查）/ 处理需要几分钟 / 美国账号说明 / 选项最后调整（确认时一起生效）/
 *  问题 / 发布声明 + 链接 + 同意。账号信息现查失败时：原因 + 「这次 TikTok 先手动发」（跳过模式只留说明与撤销）。 */
function TtConfirmBox({ d, meta, demo, tt, o, setO, probs, dirty, agree, setAgree, editable, failed, skip, setSkip }: {
  d: ContentDraft; meta: Meta | null; demo: boolean; tt: { info: TtInfo | null; err: string; loading: boolean; reload: () => void };
  o: TtOpts; setO: (o: TtOpts) => void; probs: string[]; dirty: boolean; agree: boolean; setAgree: (v: boolean) => void; editable: boolean;
  failed: boolean; skip: boolean; setSkip: (v: boolean) => void;
}) {
  useLang();
  const [help, setHelp] = useState(false);
  const info = tt.info;
  const pt = info?.post_type ?? d.tiktok?.post_type ?? ttPostType(d.kind, d);
  const links = info?.links || meta?.tiktok?.links || TT_LINKS;
  const head = (
    <div className="qk-cc-tthd">
      <span className="qs-glyph"><QsIcon name="tiktok" /></span>
      <div><b>{t("TikTok 发布确认")}</b><small>{t("TikTok 发布规范要求：每次发布前确认发到哪个账号、谁可以看、互动与披露，并同意发布声明")}</small></div>
    </div>
  );
  // 只有已连 TikTok、账号信息现查失败时才出现（确定性动作·不交给 AI）
  const skipBtn = failed && editable
    ? <QsBtn sm onClick={() => setSkip(true)}>{t("这次 TikTok 先手动发")}</QsBtn> : null;
  // 跳过模式：不显示 TikTok 选项与同意要求，只留说明 + 撤销
  if (skip) {
    return (
      <div className="qk-cc-ttbox">{head}
        <div className="qs-note" style={{ padding: "4px 0 2px" }}>{t("这次 TikTok 不自动发，确认后可下载素材包在 TikTok App 里发")}</div>
        <div className="qk-cc-sub">{t("其它平台照常按确认结果发布。")}</div>
        <div className="qk-cc-acts"><QsBtn sm onClick={() => setSkip(false)}>{t("还是等 TikTok 修好")}</QsBtn></div>
      </div>
    );
  }
  // 不是老板：只看这一份选项（确认面板只给老板现查账号信息）
  if (!d.can.decide) {
    return (
      <div className="qk-cc-ttbox">{head}
        <TtOptions o={normTt(d.tiktok?.options || null)} pt={pt} info={null} meta={meta} disabled onChange={() => { /* 只读 */ }} />
        <div className="qk-cc-sub">{t("老板会在预览里逐项确认这些 TikTok 选项")}</div>
      </div>
    );
  }
  if (tt.loading && !info) return <div className="qk-cc-ttbox">{head}<div className="qk-cc-sub qk-cc-ttload"><PxSpin />{t("正在向 TikTok 现查账号信息…")}</div></div>;
  if (!info) {
    return (
      <div className="qk-cc-ttbox">{head}
        <div className="qs-row-why">{tt.err || t("TikTok 账号信息暂时取不到，请稍后重试")}</div>
        <div className="qk-cc-acts"><QsBtn sm icon="refresh" onClick={tt.reload}>{t("重新获取")}</QsBtn>{skipBtn}</div>
      </div>
    );
  }
  if (!info.connected) {
    return <div className="qk-cc-ttbox">{head}<div className="qs-note">{t("TikTok 还没有连接自动发布：确认后在「发布」区下载素材包，在 TikTok App 里手动发布。")}</div></div>;
  }
  const e = info.error;
  const acct = info.account || { display_name: "", username: "", avatar_url: "" };
  const reconnect = e && (e.action === "reauth" || e.action === "ig_settings");
  return (
    <div className="qk-cc-ttbox">
      {head}
      <div className="qk-cc-ttacct">
        <TtAvatar key={acct.avatar_url || "x"} url={acct.avatar_url} name={acct.display_name || acct.username} />
        <div className="nm"><b>{acct.display_name || (acct.username ? `@${acct.username}` : t("TikTok 账号"))}</b>
          {acct.username && acct.display_name ? <small>@{acct.username}</small> : null}</div>
        <span className="qk-cc-sub">{t("发到这个账号")}</span>
        {tt.loading ? <PxSpin /> : <QsLink onClick={tt.reload}>{t("重新获取")}</QsLink>}
      </div>
      {e ? (
        <div style={{ padding: "4px 0 8px" }}>
          <div className="qs-row-why">{td(e.title)}</div>
          <div className="qs-row-desc">{td(e.next)}{e.code ? ` · ${t("错误码")} ${e.code}` : ""}</div>
          <div className="qk-cc-acts">
            {reconnect && <QsBtn sm onClick={() => openPublishConnect("tiktok", { demo, onClose: tt.reload })}>{t("重新连接")}</QsBtn>}
            {e.action === "support" && <QsBtn sm onClick={() => setHelp((h) => !h)}>{t("联系服务台")}</QsBtn>}
            {skipBtn}
          </div>
          {help && <div className="qs-row-desc">{t("这一项需要服务台处理：请联系服务台，并提供上面的错误码。")}</div>}
        </div>
      ) : null}
      <div className="qk-cc-ttnotes">
        <div>{td(info.processing_note || TT_TXT.note_processing)}</div>
        {pt === "video" && info.video_duration_s != null && info.max_video_duration_s ? (
          <div>{tf("视频时长 {x}，这个账号最长可发 {y}", { x: durTxt(info.video_duration_s), y: durTxt(info.max_video_duration_s) })}</div>
        ) : null}
        <div>{td(info.us_note || TT_TXT.us_note)}</div>
      </div>
      {/* 账号信息没取到但没有错误详情（如设置读不到）：同样给「这次 TikTok 先手动发」 */}
      {!e && failed ? <div className="qk-cc-acts">{skipBtn}</div> : null}
      <TtOptions o={o} pt={pt} info={info} meta={meta} disabled={!editable} onChange={setO} />
      <TtProblemList list={probs} strong />
      <div className="qk-cc-sub" style={{ paddingTop: 6 }}>{dirty ? t("已调整 TikTok 选项：改动会在确认发布时一起生效，不用重新提交。")
        : t("可以在这里最后调整 TikTok 选项：改动会在确认发布时一起生效，不用重新提交。")}</div>
      <div className="qk-cc-decl">
        <div className="tx">{td(ttDecl(o))}</div>
        <div className="lk">
          {/* 与声明文字一致（TikTok 发布规范）：《音乐使用确认》一直有；《品牌内容政策》只在勾了「品牌合作」时出现 */}
          <QsLink arrow onClick={() => openExt(links.music_usage)}>{t("音乐使用确认")}</QsLink>
          {o.commercial && o.branded_content ? (
            <QsLink arrow onClick={() => openExt(links.branded_content_policy)}>{t("品牌内容政策")}</QsLink>
          ) : null}
        </div>
        {/* 改了选项照样可勾：声明按改后的选项实时变化，同意的就是这一份 */}
        <label className="qk-cc-ck">
          <input type="checkbox" checked={agree} disabled={!editable} onChange={(ev) => setAgree(ev.target.checked)} />
          <span>{t("我已阅读并同意上面的 TikTok 发布声明")}</span>
        </label>
      </div>
    </div>
  );
}

// ── YouTube──────────────────────────────────────────
// YouTube 开发者政策逐条落在界面上：发到哪个频道要显示；隐私（公开 / 不公开 / 私享）**没有默认值**、必须人选；是否面向儿童、
// AI 合成内容披露也必须人选；标题 / 描述 / 隐私由老板最终确认（预览里可最后调整·当场改当场生效）；每次上传前勾「符合社区准则并同意」；
// 不替人加任何文字。设置项的名称 / 取值 / 说明只在后端规则表 settings 定义一次（真实环境 meta.rules，演示 / 旧后端用生成副本）。
// 类别与语言选项来自 YouTube 现查（连接后才有）；今天还能发几条来自服务商中心的名额账本（全体客户共用·按企业分配）。
// 鼠标经过只高亮，绝不弹东西；外部链接（服务条款 / 社区准则 / YouTube Studio）一律确定性打开，不交给 AI。

// ── YouTube 纯函数（与后端同口径）·test_v1020_youtube 用 node 与后端 norm_youtube_opts / option_problems 逐条对拍 ──
const YT_TXT = {
  no_opts: "还没有设置 YouTube 发布选项（隐私设置、是否面向儿童、AI 合成内容披露）",
  privacy_missing: "请选择 YouTube 隐私设置（公开 / 不公开 / 私享·必须由人选择，没有默认值）",
  kids_missing: "请选择这条视频是否面向儿童（YouTube 要求每条视频都声明）",
  synthetic_missing: "请选择这条视频是否含有逼真的 AI 合成或改动内容（YouTube 要求披露）",
  schedule_past: "定时公开的时间已经过了，请重新选择",
  public_locked: "服务商的 YouTube 接口审核完成前，暂时只能选「不公开」或「私享」",
};
const YT_PRIVACY = ["public", "unlisted", "private"];
const YT_THUMB = ["auto", "cover"];
const ytYesNo = (v: any): boolean | null => {
  if (v == null || v === "") return null;
  if (typeof v === "boolean") return v;
  const s = String(v).trim().toLowerCase();
  return s === "yes" || s === "true" ? true : s === "no" || s === "false" ? false : null;
};
/** 时间 → UTC「YYYY-MM-DDTHH:MM:SSZ」（与后端 norm_publish_at 同形）；认不出 → null。 */
const ytUtc = (v: any): string | null => {
  if (!v) return null;
  const d = new Date(String(v));
  return isNaN(d.getTime()) ? null : d.toISOString().replace(/\.\d{3}Z$/, "Z");
};
/** 规整（与后端 norm_youtube_opts 同规则·键序固定好比较）：隐私 / 儿童 / AI 披露不给 = null（绝不替人选默认值）；定时只配「公开」。 */
function normYt(o: Partial<YtOpts> | Record<string, any> | null | undefined): YtOpts {
  const x: Record<string, any> = { ...(o || {}) };
  const pv = x.privacy == null || x.privacy === "" ? null : String(x.privacy).trim().toLowerCase();
  const privacy = pv && YT_PRIVACY.includes(pv) ? pv : null;
  const th = x.thumbnail == null || x.thumbnail === "" ? "auto" : String(x.thumbnail).trim().toLowerCase();
  const str = (v: any): string | null => (v == null || String(v).trim() === "" ? null : String(v).trim());
  return { privacy, publish_at: privacy === "public" ? ytUtc(x.publish_at) : null, made_for_kids: ytYesNo(x.made_for_kids),
    synthetic: ytYesNo(x.synthetic), category: str(x.category), language: str(x.language),
    thumbnail: YT_THUMB.includes(th) ? th : "auto", notify: x.notify == null ? true : !!x.notify };
}
/** 设置问题（后端 option_problems 设置部分同文·同顺序）。allowPublic=中央说现在能不能直接公开（null=不知道·不提）。 */
function ytProblems(o: YtOpts | null, allowPublic: boolean | null, now: number = Date.now()): string[] {
  if (!o) return [YT_TXT.no_opts];
  const out: string[] = [];
  if (o.privacy == null) out.push(YT_TXT.privacy_missing);
  if (o.made_for_kids == null) out.push(YT_TXT.kids_missing);
  if (o.synthetic == null) out.push(YT_TXT.synthetic_missing);
  if (o.privacy === "public" && o.publish_at) {
    const ts = new Date(o.publish_at).getTime();
    if (!isNaN(ts) && ts <= now + 60000) out.push(YT_TXT.schedule_past);
  }
  if (allowPublic === false && o.privacy === "public") out.push(YT_TXT.public_locked);
  return [...new Set(out)];
}
// ── YouTube 纯函数 结束 ──

const YT_STUDIO = "https://studio.youtube.com";
const YT_LINKS = { terms: "https://www.youtube.com/t/terms", guidelines: "https://www.youtube.com/howyoutubeworks/policies/community-guidelines/",
  studio: YT_STUDIO };
// 后端 publish_youtube.MSG 同文（演示态 / 后端没给时的兜底·英马译文在词典）
const YT_NOTE = {
  certify: "我确认这条视频符合 YouTube 社区准则，并同意按上面的设置发布到这个频道",
  processing: "YouTube 还要处理一会儿，处理完才能观看；如果被判重复或涉及版权，会在 YouTube Studio 里显示",
  scheduled: "已上传为「私享」，到定时时间由 YouTube 自动公开",
  shorts_hint: "竖版或方形、3 分钟以内：YouTube 可能会把这条归为 Shorts（以 YouTube 现行规则为准）",
  quota_hint: "服务商所有客户共用 YouTube 每天的发布名额，按企业公平分配；太平洋时间每天 0 点（北京时间 15 点或 16 点）重置",
  kids_note: "面向儿童的视频会关闭评论、个性化广告等功能（以 YouTube 规则为准）",
};
const ytSettings = (meta: Meta | null): readonly YtSetting[] =>
  plRule(meta, "youtube")?.settings || PL_RULES.platforms.find((r) => r.key === "youtube")?.settings || [];
/** 竖版或方形、≤3 分钟（帮助中心判定规则·只是提示）。 */
const ytShortsOf = (f: PlFacts): boolean =>
  f.videos.length === 1 && !!f.videos[0].w && !!f.videos[0].h && Number(f.videos[0].w) <= Number(f.videos[0].h)
  && !!f.videos[0].dur && Number(f.videos[0].dur) <= 180;
const ytLocalInput = (iso: string | null): string => {     // UTC → <input type="datetime-local"> 的本地时间
  if (!iso) return "";
  const d = new Date(iso);
  if (isNaN(d.getTime())) return "";
  const p = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}T${p(d.getHours())}:${p(d.getMinutes())}`;
};
const ytWhen = (iso: string | null): string => {
  if (!iso) return "";
  try { return new Date(iso).toLocaleString(getLang() === "zh" ? "zh-CN" : getLang() === "ms" ? "ms-MY" : "en-GB", { dateStyle: "medium", timeStyle: "short" }); }
  catch { return iso; }
};

// 演示：草稿视图里的 YouTube 部分（真实环境由后端 content_api.view 给）
function demoYtView(d: ContentDraft, o?: YtOpts | null): YtView {
  const opts = o !== undefined ? (o ? normYt(o) : null) : (d.youtube?.options ? normYt(d.youtube.options) : null);
  return { options: opts, problems: ytProblems(opts, false), consent: false, shorts: ytShortsOf(plFacts(d, "youtube")),
    scheduled: !!(opts?.privacy === "public" && opts?.publish_at) };
}
// 演示：确认面板现查的频道信息（审核前只能不公开 / 私享 → 「公开」置灰）
function demoYtInfo(d: ContentDraft): YtInfo {
  const opts = d.youtube?.options ? normYt(d.youtube.options) : normYt(null);
  return { connected: true, options: opts, options_saved: !!d.youtube?.options,
    channel: { title: "Demo Store", custom_url: "@demostore", thumb_url: "", channel_id: "UCdemo000000000000000000" },
    problems: ytProblems(d.youtube?.options ? opts : null, false), consent: false, allow_public: false, shorts: ytShortsOf(plFacts(d, "youtube")),
    categories: [{ id: "22", title: "人物和博客" }, { id: "26", title: "DIY 和生活百科" }, { id: "28", title: "科学和技术" }],
    languages: [{ hl: "zh-CN", name: "中文（简体）" }, { hl: "en", name: "English" }, { hl: "ms", name: "Bahasa Melayu" }],
    quota: { left: 4, used: 1, share: 5, reset_at: Math.floor(Date.now() / 1000) + 9 * 3600 },
    certify: YT_NOTE.certify, shorts_hint: YT_NOTE.shorts_hint, quota_hint: YT_NOTE.quota_hint, kids_note: YT_NOTE.kids_note,
    links: YT_LINKS, error: null };
}

/** 现查 YouTube 频道信息（channel-info）。on=要不要查；草稿编号或内容指纹变了就再查一次——确认面板每次打开都是新查的。 */
function useYtInfo(d: ContentDraft | null, on: boolean, demo: boolean): { info: YtInfo | null; err: string; loading: boolean; reload: () => void } {
  const [info, setInfo] = useState<YtInfo | null>(null);
  const [err, setErr] = useState("");
  const [loading, setLoading] = useState(false);
  const [gen, setGen] = useState(0);
  const dRef = useRef(d); dRef.current = d;
  useEffect(() => {
    const cur = dRef.current;
    if (!on || !cur) { setInfo(null); setErr(""); setLoading(false); return; }
    if (demo) { setInfo(demoYtInfo(cur)); setErr(""); setLoading(false); return; }
    let alive = true;
    setLoading(true); setErr("");
    contentApi.youtubeChannelInfo(cur.id, getLang())
      .then((r: any) => { if (alive) setInfo(r && typeof r === "object" ? r as YtInfo : null); })
      .catch((e: any) => { if (alive) { setInfo(null); setErr(td(e?.detail || "") || t("YouTube 频道信息暂时取不到，请稍后重试")); } })
      .finally(() => { if (alive) setLoading(false); });
    return () => { alive = false; };
  }, [d?.id, d?.content_hash, on, demo, gen]);   // eslint-disable-line react-hooks/exhaustive-deps
  return { info, err, loading, reload: () => setGen((g) => g + 1) };
}

/** YouTube 每帖设置（草稿编辑与老板确认面板共用）：设置项按规则表 settings 渲染。隐私 / 儿童 / AI 披露是单选、一个都不预选；
 *  审核前「公开」置灰（已存的「公开」允许改掉）；选「公开」才有「定时公开」；类别 / 语言来自 YouTube 现查（没连接时不可选）。 */
function YtOptions({ o, meta, info, shorts, disabled, onChange }: {
  o: YtOpts; meta: Meta | null; info: YtInfo | null; shorts: boolean; disabled: boolean; onChange: (o: YtOpts) => void;
}) {
  useLang();
  const uid = useId();
  const S = (k: string) => ytSettings(meta).find((s) => s.key === k);
  const set = (k: keyof YtOpts, v: any) => onChange(normYt({ ...o, [k]: v }));
  const choice = (key: "privacy" | "made_for_kids" | "synthetic") => {
    const s = S(key);
    if (!s) return null;
    const cur = key === "privacy" ? o.privacy : o[key] == null ? null : o[key] ? "yes" : "no";
    return (
      <div className="qk-cc-ttrow" key={key}>
        <div className="qk-cc-ttk">{td(s.label)}<small>{td(s.help || "")}</small>
          {key === "made_for_kids" && o.made_for_kids ? <small>{td(info?.kids_note || YT_NOTE.kids_note)}</small> : null}</div>
        <div className="qk-cc-ttv qk-cc-cks" role="radiogroup" aria-label={td(s.label)}>
          {(s.values || []).map((v) => {
            const locked = key === "privacy" && v.v === "public" && info?.allow_public === false;
            return (
              <label key={v.v} className={`qk-cc-ck${locked ? " off" : ""}`}>
                <input type="radio" name={`yt-${key}-${uid}`} checked={cur === v.v} disabled={disabled || (locked && o.privacy !== "public")}
                  onChange={() => set(key, key === "privacy" ? v.v : v.v === "yes")} />
                <span>{td(v.label)}{locked ? <small>{td(YT_TXT.public_locked)}</small> : null}</span>
              </label>
            );
          })}
        </div>
      </div>
    );
  };
  const sch = S("publish_at"), cat = S("category"), lang = S("language"), thumb = S("thumbnail"), notify = S("notify");
  const cats = info?.categories || [], langs = info?.languages || [];
  const tomorrow = () => { const x = new Date(Date.now() + 86400000); x.setMinutes(0, 0, 0); return ytUtc(x.toISOString()); };
  return (
    <div className="qk-cc-tt">
      {choice("privacy")}
      {o.privacy === "public" && sch ? (
        <div className="qk-cc-ttrow">
          <div className="qk-cc-ttk">{td(sch.label)}<small>{td(sch.help || "")}</small></div>
          <div className="qk-cc-ttv" style={{ display: "flex", gap: 10, alignItems: "center", flexWrap: "wrap" }}>
            <QsSwitch on={!!o.publish_at} onChange={() => set("publish_at", o.publish_at ? null : tomorrow())} disabled={disabled} label={td(sch.label)} />
            {o.publish_at ? <input type="datetime-local" className="qk-cc-in" style={{ maxWidth: 220 }} value={ytLocalInput(o.publish_at)} disabled={disabled}
              aria-label={td(sch.label)} onChange={(e) => set("publish_at", e.target.value ? ytUtc(new Date(e.target.value).toISOString()) : null)} /> : null}
          </div>
        </div>
      ) : null}
      {choice("made_for_kids")}
      {choice("synthetic")}
      {cat ? (
        <div className="qk-cc-ttrow">
          <div className="qk-cc-ttk">{td(cat.label)}<small>{td(cat.help || "")}</small></div>
          <div className="qk-cc-ttv">
            <select className="qk-cc-in" value={o.category || ""} disabled={disabled || (!cats.length && !o.category)} aria-label={td(cat.label)}
              onChange={(e) => set("category", e.target.value || null)}>
              <option value="">{cats.length ? t("不选（由 YouTube 决定）") : t("连接 YouTube 后可选")}</option>
              {cats.map((c) => <option key={c.id} value={c.id}>{c.title}</option>)}
              {o.category && !cats.some((c) => c.id === o.category) ? <option value={o.category}>{o.category}</option> : null}
            </select>
          </div>
        </div>
      ) : null}
      {lang ? (
        <div className="qk-cc-ttrow">
          <div className="qk-cc-ttk">{td(lang.label)}<small>{td(lang.help || "")}</small></div>
          <div className="qk-cc-ttv">
            <select className="qk-cc-in" value={o.language || ""} disabled={disabled || (!langs.length && !o.language)} aria-label={td(lang.label)}
              onChange={(e) => set("language", e.target.value || null)}>
              <option value="">{langs.length ? t("不选") : t("连接 YouTube 后可选")}</option>
              {langs.map((l) => <option key={l.hl} value={l.hl}>{l.name}</option>)}
              {o.language && !langs.some((l) => l.hl === o.language) ? <option value={o.language}>{o.language}</option> : null}
            </select>
          </div>
        </div>
      ) : null}
      {thumb ? (
        <div className="qk-cc-ttrow">
          <div className="qk-cc-ttk">{td(thumb.label)}<small>{td(thumb.help || "")}</small></div>
          <div className="qk-cc-ttv">
            <select className="qk-cc-in" value={o.thumbnail} disabled={disabled} aria-label={td(thumb.label)} onChange={(e) => set("thumbnail", e.target.value)}>
              {(thumb.values || []).map((v) => <option key={v.v} value={v.v}>{td(v.label)}</option>)}
            </select>
            {shorts && o.thumbnail === "cover" ? <span className="qk-cc-note">{t("这条可能会被归为 Shorts：Shorts 的缩略图只能在电脑版 YouTube Studio 里设置，发布时不会设置缩略图")}</span> : null}
          </div>
        </div>
      ) : null}
      {notify ? (
        <div className="qk-cc-ttrow">
          <div className="qk-cc-ttk">{td(notify.label)}<small>{td(notify.help || "")}</small></div>
          <QsSwitch on={o.notify} onChange={() => set("notify", !o.notify)} disabled={disabled} label={td(notify.label)} />
        </div>
      ) : null}
    </div>
  );
}

/** YouTube 设置还差什么（后端原文·经词典三语）。strong=连了自动发布（提交 / 确认会被拦）→ 红；没连 → 黄（只是提醒）。 */
function YtProblemList({ list, strong }: { list: string[]; strong: boolean }) {
  useLang();
  if (!list.length) return <div className="qk-cc-grp ok"><i />{t("YouTube 设置已齐全")}</div>;
  return (
    <div className="qk-cc-hits">
      {list.map((p) => <div key={p} className={`qk-cc-hit ${strong ? "red" : "amber"}`}><b>{td(p)}</b></div>)}
    </div>
  );
}

// 草稿编辑里的 YouTube 那块：规则表结构性要求（标题 / 描述字节 / 尖括号 / 话题合计 / 只发视频）逐条 ✓/✗ + 设置问题 + 设置。
// 连了 YouTube 自动发布时现查一次频道信息（好拿到类别 / 语言选项、知道现在能不能直接公开）。
function YtEditBlock({ rule, rules, mode, facts, f, setF, d, meta, canEdit, demo, open, onToggle }: PlBlockProps) {
  useLang();
  const auto = mode === "auto";
  const { info } = useYtInfo(d, !!d && auto && canEdit, demo);
  const rows = plEval(rule, facts);
  const structural: PlProb[] = rows.filter((r) => !r.ok).map((r) => {
    const c = rule.checks[r.i], level = plLevel(rule, c, auto);
    return { level, text: tf(plProblemTpl(c, level), c.vars) };
  });
  const optProbs = ytProblems(f.youtube, info ? info.allow_public : null);
  const shorts = ytShortsOf(facts);
  return (
    <PlShell rule={rule} rules={rules} mode={mode} rows={rows} failStyled open={open} onToggle={onToggle}
      probs={[...structural, ...optProbs.map((p): PlProb => ({ level: auto ? "block" : "warn", text: td(p) }))]}>
      <YtProblemList list={optProbs} strong={auto} />
      <div className="qk-cc-field" id="qk-cc-yt">
        <span className="qk-cc-lb">{t("YouTube 发布设置")}
          <small>{auto ? t("隐私、是否面向儿童、AI 合成内容披露都要人来选；老板在预览里确认后才会上传")
            : t("YouTube 还没连接自动发布：设置先存着，发 YouTube 时可下载素材包在 YouTube Studio 里上传")}</small></span>
        <YtOptions o={f.youtube || normYt(null)} meta={meta} info={info} shorts={shorts} disabled={!canEdit}
          onChange={(n) => setF((x) => ({ ...x, youtube: n }))} />
        {shorts ? <span className="qk-cc-note">{td(YT_NOTE.shorts_hint)}</span> : null}
      </div>
    </PlShell>
  );
}

/** 老板「预览并确认」里的 YouTube 一块：发到哪个频道 / 今天还能发几条 / Shorts 提示 / 设置最后调整（确认时一起生效）/ 问题 /
 *  服务条款与社区准则链接 + 确认勾选。频道信息读不到时只给「重新获取」（频道用连接时存下的名称，不挡老板确认）。 */
function YtConfirmBox({ d, meta, demo, yt, o, setO, probs, dirty, agree, setAgree, editable }: {
  d: ContentDraft; meta: Meta | null; demo: boolean; yt: { info: YtInfo | null; err: string; loading: boolean; reload: () => void };
  o: YtOpts; setO: (o: YtOpts) => void; probs: string[]; dirty: boolean; agree: boolean; setAgree: (v: boolean) => void; editable: boolean;
}) {
  useLang();
  const info = yt.info;
  const shorts = info?.shorts ?? d.youtube?.shorts ?? false;
  const links = info?.links || meta?.youtube?.links || YT_LINKS;
  const head = (
    <div className="qk-cc-tthd">
      <span className="qs-glyph"><QsIcon name="youtube" /></span>
      <div><b>{t("YouTube 发布确认")}</b><small>{t("YouTube 开发者政策要求：每次上传前确认发到哪个频道、谁可以看、是否面向儿童与 AI 内容披露，并确认符合社区准则")}</small></div>
    </div>
  );
  if (!d.can.decide) {
    return (
      <div className="qk-cc-ttbox">{head}
        <YtOptions o={normYt(d.youtube?.options || null)} meta={meta} info={null} shorts={shorts} disabled onChange={() => { /* 只读 */ }} />
        <div className="qk-cc-sub">{t("老板会在预览里逐项确认这些 YouTube 设置")}</div>
      </div>
    );
  }
  if (yt.loading && !info) return <div className="qk-cc-ttbox">{head}<div className="qk-cc-sub qk-cc-ttload"><PxSpin />{t("正在读取 YouTube 频道信息…")}</div></div>;
  if (!info) {
    return (
      <div className="qk-cc-ttbox">{head}
        <div className="qs-row-why">{yt.err || t("YouTube 频道信息暂时取不到，请稍后重试")}</div>
        <div className="qk-cc-acts"><QsBtn sm icon="refresh" onClick={yt.reload}>{t("重新获取")}</QsBtn></div>
      </div>
    );
  }
  if (!info.connected) {
    return <div className="qk-cc-ttbox">{head}<div className="qs-note">{t("YouTube 还没有连接自动发布：确认后在「发布」区下载素材包，在 YouTube Studio 里手动上传。")}</div></div>;
  }
  const e = info.error;
  const ch = info.channel || { title: "", custom_url: "", thumb_url: "" };
  const q = info.quota;
  return (
    <div className="qk-cc-ttbox">
      {head}
      <div className="qk-cc-ttacct">
        <TtAvatar key={ch.thumb_url || "y"} url={ch.thumb_url} name={ch.title || ch.custom_url} />
        <div className="nm"><b>{ch.title || ch.custom_url || t("YouTube 频道")}</b>{ch.custom_url && ch.title ? <small>{ch.custom_url}</small> : null}</div>
        <span className="qk-cc-sub">{t("发到这个频道")}</span>
        {yt.loading ? <PxSpin /> : <QsLink onClick={yt.reload}>{t("重新获取")}</QsLink>}
      </div>
      {e ? (
        <div style={{ padding: "4px 0 8px" }}>
          <div className="qs-row-why">{td(e.title)}</div>
          <div className="qs-row-desc">{td(e.next)}{e.code ? ` · ${t("错误码")} ${e.code}` : ""}</div>
          {e.action === "reauth" ? <div className="qk-cc-acts"><QsBtn sm onClick={() => openPublishConnect("youtube", { demo, onClose: yt.reload })}>{t("重新连接")}</QsBtn></div> : null}
        </div>
      ) : null}
      <div className="qk-cc-ttnotes">
        {q ? <div>{tf("今天还能发 {n} 条", { n: q.left })}</div> : null}
        <div>{td(info.quota_hint || YT_NOTE.quota_hint)}</div>
        {shorts ? <div>{td(info.shorts_hint || YT_NOTE.shorts_hint)}</div> : null}
        {o.privacy === "public" && o.publish_at ? <div>{tf("定时公开：{x}（之前是私享）", { x: ytWhen(o.publish_at) })}</div> : null}
      </div>
      <YtOptions o={o} meta={meta} info={info} shorts={shorts} disabled={!editable} onChange={setO} />
      <YtProblemList list={probs} strong />
      <div className="qk-cc-sub" style={{ paddingTop: 6 }}>{dirty ? t("已调整 YouTube 设置：改动会在确认发布时一起生效，不用重新提交。")
        : t("可以在这里最后调整 YouTube 设置：改动会在确认发布时一起生效，不用重新提交。")}</div>
      <div className="qk-cc-decl">
        <div className="lk">
          <QsLink arrow onClick={() => openExt(links.terms)}>{t("YouTube 服务条款")}</QsLink>
          <QsLink arrow onClick={() => openExt(links.guidelines)}>{t("YouTube 社区准则")}</QsLink>
        </div>
        <label className="qk-cc-ck">
          <input type="checkbox" checked={agree} disabled={!editable} onChange={(ev) => setAgree(ev.target.checked)} />
          <span>{td(info.certify || YT_NOTE.certify)}</span>
        </label>
      </div>
    </div>
  );
}
// ── YouTube 结束 ──

/** 老板「预览并确认」里的 B站一块（照 TikTok 做法）：投到哪个账号（现查）/ 审核说明 / 投稿设置最后调整（确认时一起生效）
 *  /问题 / 投稿声明 + 同意。不是老板：只读。账号信息现查失败：原因 + 重新连接（B站这次可以驳回或先处理好再确认）。 */
function BlConfirmBox({ d, demo, bl, o, setO, probs, dirty, agree, setAgree, editable }: {
  d: ContentDraft; demo: boolean; bl: { info: BlInfo | null; err: string; loading: boolean; reload: () => void };
  o: BlOpts; setO: (o: BlOpts) => void; probs: string[]; dirty: boolean; agree: boolean; setAgree: (v: boolean) => void; editable: boolean;
}) {
  useLang();
  const head = (
    <div className="qk-cc-tthd">
      <span className="qs-glyph"><QsIcon name="bilibili" /></span>
      <div><b>{t("B站投稿确认")}</b><small>{t("投稿前确认投到哪个账号、分区与「自制 / 转载」，并同意投稿声明；投稿后要过 B站审核才公开")}</small></div>
    </div>
  );
  if (!d.can.decide) {
    return (
      <div className="qk-cc-ttbox">{head}
        <BlOptions o={normBl(d.bilibili?.options || null)} disabled onChange={() => { /* 只读 */ }} />
        <div className="qk-cc-sub">{t("老板会在预览里逐项确认这些 B站投稿设置")}</div>
      </div>
    );
  }
  const info = bl.info;
  if (bl.loading && !info) return <div className="qk-cc-ttbox">{head}<div className="qk-cc-sub qk-cc-ttload"><PxSpin />{t("正在向 B站现查账号与分区…")}</div></div>;
  if (!info) {
    return (
      <div className="qk-cc-ttbox">{head}
        <div className="qs-row-why">{bl.err || t("B站账号信息暂时取不到，请稍后重试")}</div>
        <div className="qk-cc-acts"><QsBtn sm icon="refresh" onClick={bl.reload}>{t("重新获取")}</QsBtn></div>
      </div>
    );
  }
  if (!info.connected) {
    return <div className="qk-cc-ttbox">{head}<div className="qs-note">{t("B站还没有连接自动发布：确认后在「发布」区下载素材包，在 B站 App 或网页投稿。")}</div></div>;
  }
  const e = info.error;
  const nm = String(info.account?.name || "");
  return (
    <div className="qk-cc-ttbox">
      {head}
      <div className="qk-cc-ttacct">
        <span className="qk-cc-ttav" aria-hidden="true"><span>{(nm.trim()[0] || "B").toUpperCase()}</span></span>
        <div className="nm"><b>{nm || t("B站账号")}</b></div>
        <span className="qk-cc-sub">{t("投到这个账号")}</span>
        {bl.loading ? <PxSpin /> : <QsLink onClick={bl.reload}>{t("重新获取")}</QsLink>}
      </div>
      {e ? (
        <div style={{ padding: "4px 0 8px" }}>
          <div className="qs-row-why">{td(e.title)}</div>
          <div className="qs-row-desc">{td(e.next)}{e.code ? ` · ${t("错误码")} ${e.code}` : ""}</div>
          {(e.action === "reauth" || e.action === "ig_settings") && (
            <div className="qk-cc-acts"><QsBtn sm onClick={() => openPublishConnect("bilibili", { demo, onClose: bl.reload })}>{t("重新连接")}</QsBtn></div>
          )}
        </div>
      ) : null}
      <div className="qk-cc-ttnotes"><div>{t("投稿后要过 B站审核，审核通过才对外公开")}</div></div>
      <BlOptions o={o} parts={info.partitions} disabled={!editable} onChange={setO} />
      {probs.length ? <div className="qk-cc-hits">{probs.map((p) => <div key={p} className="qk-cc-hit red"><b>{td(p)}</b></div>)}</div>
        : <div className="qk-cc-grp ok"><i />{t("B站投稿设置已齐全")}</div>}
      <div className="qk-cc-sub" style={{ paddingTop: 6 }}>{dirty ? t("已调整 B站投稿设置：改动会在确认发布时一起生效，不用重新提交。")
        : t("可以在这里最后调整 B站投稿设置：改动会在确认发布时一起生效，不用重新提交。")}</div>
      <div className="qk-cc-decl">
        <div className="tx">{td(info.declaration || BL_TXT.decl)}</div>
        <label className="qk-cc-ck">
          <input type="checkbox" checked={agree} disabled={!editable} onChange={(ev) => setAgree(ev.target.checked)} />
          <span>{t("我已阅读并同意上面的 B站投稿声明")}</span>
        </label>
      </div>
    </div>
  );
}

// ── 素材：拖放/点选上传 · 缩略图格 · 删除 · 拖动排序 ─────────────────────────
// （专业视频全做·素材进来）：
// · 大文件（超过一片·默认 32MB）自动分片续传：每片 ≤ 90MB 过 Cloudflare、断网自动重试、关了页面再选同一个文件接着传；
// · 桌面端多「从电脑选大文件 / 选整个文件夹」：主进程按凭证读用户选中的文件（界面给不了任意路径）；拖进来的大文件也走这条；
// · 后端开了服务器文件夹导入、且是老板或经理才显示「从服务器文件夹导入」；
// · 收下但暂时剪不了的（视频 RAW/私有编码/全景原片）格子上标「需要转码」，点开看按格式写的具体做法。
type Up = { k: string; name: string; size: number; frac: number; phase: "single" | "send" | "verify" | "paused" | "error";
  bps?: number; err?: string; src?: UpSource; sid?: string; ctrl?: AbortController };
// 进行中的上传放在模块级、按草稿分开：离开这条内容再回来，进度还在（大文件在后台照传）；切到别的内容也不会被它「带回去」
const _UPS = new Map<number, Up[]>();
const _upSubs = new Set<() => void>();
const NO_UPS: Up[] = [];
const setUpsOf = (did: number, fn: (u: Up[]) => Up[]) => { _UPS.set(did, fn(_UPS.get(did) || NO_UPS)); _upSubs.forEach((f) => f()); };
const updOf = (did: number, k: string, patch: Partial<Up>) => setUpsOf(did, (u) => u.map((x) => (x.k === k ? { ...x, ...patch } : x)));
function useUps(did: number): Up[] {
  return useSyncExternalStore((cb) => { _upSubs.add(cb); return () => { _upSubs.delete(cb); }; }, () => _UPS.get(did) || NO_UPS, () => NO_UPS);
}

function MediaThumb({ m }: { m: Media }) {
  const u = useBlob(m.kind === "image" ? (m.src || m.url || null) : null);
  const [broken, setBroken] = useState(false);   // 浏览器画不出的格式（如 HEIC）→ 退回图标，不留空白
  if (m.kind === "image" && u && !broken) return <img src={u} alt="" onError={() => setBroken(true)} />;
  const ic = m.kind === "transcode" ? "swap" : m.kind === "video" ? "video" : m.kind === "audio" ? "audio" : "image";
  return <span className="gl"><Ico k={ic} />{m.kind !== "image" && <span>{m.label || ""}</span>}</span>;
}

/** 「需要转码」说明（点格子打开）：格式 + 按格式写的具体做法 + 删除。 */
function TranscodeSheet({ m, onClose, onRemove }: { m: Media; onClose: () => void; onRemove?: () => void }) {
  useLang();
  const tc = m.transcode || {};
  const sub = [m.label || "", tc.label || m.fmt_label || "", m.size ? fmtSize(m.size) : ""].filter(Boolean).join(" · ");
  return (
    <QsModal onClose={onClose} width={500} label={t("需要转码")}>
      <div className="qs-modal-hd qk-cc-sheet">
        <span className="qs-glyph" style={{ width: 40, height: 40, borderRadius: 10 }}><Ico k="swap" /></span>
        <div className="tx"><div className="tt">{t("需要转码")}</div><div className="sb">{sub}</div></div>
        <QsX onClick={onClose} />
      </div>
      <div className="qs-modal-bd qk-cc-sheet">
        <p className="gd">{td(tc.guide || "")}</p>
        <p className="nt">{t("原文件已经存好，不会丢。转好后把新文件传上来，再删掉这一个即可。")}</p>
      </div>
      <div className="qs-modal-ft" style={{ justifyContent: "flex-end" }}>
        {onRemove && <QsBtn kind="danger" onClick={() => { onClose(); onRemove(); }}>{t("删除这个素材")}</QsBtn>}
        <QsBtn kind="pri" onClick={onClose}>{t("知道了")}</QsBtn>
      </div>
    </QsModal>
  );
}

/** 服务器文件夹导入：一层一层点进去，勾选文件后导入（后台拷进素材库再入库·进度在素材卡片里）。 */
function ImportSheet({ draftId, room, onClose, onDone, toast }: { draftId: number; room: number; onClose: () => void; onDone: () => void; toast: Toast }) {
  useLang();
  const [path, setPath] = useState("");
  const [data, setData] = useState<any>(null);
  const [err, setErr] = useState("");
  const [sel, setSel] = useState<Record<string, { path: string; size: number }>>({});
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    let alive = true;
    setData(null); setErr("");
    contentUploads.importBrowse(path).then((r: any) => { if (alive) setData(r); })
      .catch((e: any) => { if (alive) setErr(td(e?.detail || "") || t("读不到服务器文件夹，请稍后再试")); });
    return () => { alive = false; };
  }, [path]);
  const picked = Object.values(sel);
  const total = picked.reduce((a, x) => a + (x.size || 0), 0);
  const toggle = (f: { path: string; size: number }) => setSel((x) => {
    const n = { ...x };
    if (n[f.path]) delete n[f.path];
    else if (Object.keys(n).length < room) n[f.path] = f;
    else toast(tf("素材太多了，一条最多 {n} 个", { n: 30 }));
    return n;
  });
  const go = async () => {
    if (!picked.length) return;
    setBusy(true);
    try {
      const r: any = await contentUploads.importFiles(draftId, picked.map((x) => x.path));
      for (const e of r?.errors || []) toast(`${e.path}：${td(e.error)}`);
      onDone(); onClose();
    } catch (e: any) { toast(td(e?.detail || "") || t("导入没成功，请稍后再试")); }
    finally { setBusy(false); }
  };
  const crumbs = path ? path.split("/") : [];
  return (
    <QsModal onClose={onClose} width={560} label={t("从服务器文件夹导入")}>
      <div className="qs-modal-hd qk-cc-sheet">
        <span className="qs-glyph" style={{ width: 40, height: 40, borderRadius: 10 }}><Ico k="folder" /></span>
        <div className="tx"><div className="tt">{t("从服务器文件夹导入")}</div>
          <div className="sb">{t("服务器文件夹")}{crumbs.map((c, i) => <span key={i}> / {c}</span>)}</div></div>
        <QsX onClick={onClose} />
      </div>
      <div className="qs-modal-bd">
        <div className="qk-cc-imp">
          {data?.parent != null && <button type="button" className="row dir" onClick={() => setPath(data.parent || "")}><Ico k="folder" /><span>{t("上一级")}</span></button>}
          {!data && !err && <div className="qs-note"><PxSpin /></div>}
          {err && <div className="qs-note">{err}</div>}
          {(data?.dirs || []).map((x: any) => (
            <button type="button" key={"d" + x.path} className="row dir" onClick={() => setPath(x.path)}><Ico k="folder" /><span>{x.name}</span></button>))}
          {(data?.files || []).map((f: any) => (
            <label key={"f" + f.path} className={`row${sel[f.path] ? " on" : ""}`}>
              <input type="checkbox" checked={!!sel[f.path]} onChange={() => toggle(f)} />
              <span className="nm">{f.name}</span><span className="mt">{f.fmt_label} · {fmtSize(f.size)}</span>
            </label>))}
          {data && !(data.dirs || []).length && !(data.files || []).length && <div className="qs-note">{t("这个文件夹里没有可以导入的素材")}</div>}
        </div>
      </div>
      <div className="qs-modal-ft">
        <span className="qk-cc-note" style={{ marginRight: "auto" }}>{picked.length ? tf("已选 {n} 个 · {x}", { n: picked.length, x: fmtSize(total) }) : ""}</span>
        <QsBtn onClick={onClose}>{t("取消")}</QsBtn>
        <QsBtn kind="pri" disabled={!picked.length || busy} onClick={go}>{busy ? <PxSpin /> : null}{t("导入所选")}</QsBtn>
      </div>
    </QsModal>
  );
}

function MediaCard({ d, meta, demo, toast, canEdit, ensureSaved, apply, setD, confirmChange }: {
  d: ContentDraft | null; meta: Meta | null; demo: boolean; toast: Toast; canEdit: boolean;
  ensureSaved: (confirmed?: boolean) => Promise<ContentDraft | null>; apply: (nd: ContentDraft | null | undefined, reset?: boolean) => void;
  setD: (fn: (x: ContentDraft | null) => ContentDraft | null) => void; confirmChange: (msg?: string) => Promise<boolean>;
}) {
  useLang();
  const lim = (meta || DEMO_META).limits;
  const media = d?.media || [];
  const did = d?.id || 0;
  const fileRef = useRef<HTMLInputElement>(null);
  const [over, setOver] = useState(false);
  const [drag, setDrag] = useState<string | null>(null);
  const [dragOver, setDragOver] = useState<string | null>(null);
  const [pe, setPe] = useState<string | null>(null);
  const [peRev, setPeRev] = useState(0);
  const probes = useDraftProbes(d?.id, `${media.map((m) => m.id).join(",")}#${peRev}`, demo);   // 素材识别小标签（后台识别·点开可手动改）
  const ups = useUps(did);
  const dRef = useRef(d);
  dRef.current = d;
  // 素材入库前先查毒——最近一批上传的查毒结果汇总成一行（「已查毒·安全」/「未启用查毒」·旧后端没有 scan 不显示）
  const [scans, setScans] = useState<any[]>([]);
  const [pend, setPend] = useState<UpView[]>([]);
  const pendRef = useRef<UpView[]>([]);
  pendRef.current = pend;
  const dk: any = typeof window !== "undefined" ? (window as any).qkDesktop : null;
  const chunkOk = !!lim.chunk_mb;                                  // 旧后端没有分片接口 → 只走一次传完
  const chunkAt = (lim.chunk_mb || 32) * 1024 * 1024;
  const desk = chunkOk && !!dk?.files?.pick;
  // 服务器文件夹导入只给老板、经理：后端对其他人回 enabled=false（入口不显示）、端点也 403
  const impOn = !!meta?.import?.enabled && !demo;

  // 服务器上这条内容里我的上传：没传完的（选同一个文件接着传）/ 后台核对与服务器导入的进度
  const refreshPend = async () => {
    if (demo) { setPend(DEMO_UPS[did] || []); return; }
    if (!did || !chunkOk || !hasBackend()) return;
    try { const r: any = await contentUploads.list(did); setPend(r?.items || []); } catch { /* 拿不到就不显示 */ }
  };
  useEffect(() => { refreshPend(); }, [did, demo, chunkOk]);   // eslint-disable-line react-hooks/exhaustive-deps
  const serverBusy = pend.some((p) => p.state === "processing" || (p.state === "receiving" && p.source === "import"));
  useEffect(() => {
    if (!serverBusy || demo || !did) return;
    const iv = window.setInterval(async () => {
      try {
        const r: any = await contentUploads.list(did);
        const items: UpView[] = r?.items || [];
        const doneNow = items.some((x) => x.state === "done" && pendRef.current.some((p) => p.id === x.id && p.state !== "done"));
        if (dRef.current?.id !== did) return;
        setPend(items);
        if (doneNow) { const fresh = await contentApi.get(did); if (dRef.current?.id === did) apply(fresh); }
      } catch { /* 下次再试 */ }
    }, 2000);
    return () => window.clearInterval(iv);
  }, [serverBusy, did, demo]);   // eslint-disable-line react-hooks/exhaustive-deps

  const kindName = (k: string) => (k === "image" ? t("图片") : k === "video" ? t("视频") : t("音频"));
  const limitMb = (name: string, k: string): number => {
    const fm = lim.file_mb;
    if (!fm) return k === "image" ? lim.image_mb : k === "video" ? lim.video_mb : k === "audio" ? lim.audio_mb : 0;
    return k === "image" ? (RAW_PHOTO_EXT.has(extOf(name)) ? fm.raw_photo : fm.image) : k === "video" ? fm.video : k === "audio" ? fm.audio : 0;
  };
  const precheck = (name: string, size: number, k: string): boolean => {
    if (!k) { toast(tf("「{x}」不是图片、视频或音频，没有上传", { x: name })); return false; }
    const mb = limitMb(name, k);
    if (size > mb * 1024 * 1024) { toast(tf("「{x}」太大了：{y}最大 {z}", { x: name, y: kindName(k), z: fmtMb(mb) })); return false; }
    if (lim.free_mb != null && size > lim.free_mb * 1024 * 1024) { toast(tf("「{x}」放不下了：服务器还能放约 {y}", { x: name, y: fmtMb(lim.free_mb) })); return false; }
    return true;
  };
  const room = () => Math.max(0, lim.media_per_draft - media.length - pend.filter((p) => p.state === "receiving" || p.state === "processing").length);

  // 一个大文件：分片续传（新建或接着上次）。断网/暂停 → 留在列表里可「继续」；业务错误 → 显示原因
  const runChunked = async (cur: ContentDraft, src: UpSource, existing?: UpView | null, key0?: string) => {
    const D = cur.id;
    const k = key0 || `${src.name}:${src.size}:${Math.random()}`;
    const ctrl = new AbortController();
    if (key0) updOf(D, k, { phase: "send", err: "", ctrl, src });
    else setUpsOf(D, (u) => [...u, { k, name: src.name, size: src.size, frac: 0, phase: "send", src, ctrl }]);
    try {
      const r = await uploadChunked(src, contentChunkDeps(D, (sid) => updOf(D, k, { sid })), {
        existing, signal: ctrl.signal,
        onProgress: (p) => updOf(D, k, { frac: p.total ? p.sent / p.total : 0, phase: p.phase, bps: p.bps }),
      });
      const fresh = r.draft || await contentApi.get(D);
      if ((r.upload as any)?.scan) setScans((x) => [...x, (r.upload as any).scan].slice(-20));
      if (dRef.current?.id === D) apply(fresh);           // 用户已经切到别的内容：不把页面拽回来（回来时会重新读）
      setUpsOf(D, (u) => u.filter((x) => x.k !== k));
    } catch (e: any) {
      const st = Number(e?.status || 0);
      if (e?.name === "AbortError") updOf(D, k, { phase: "paused", err: "", ctrl: undefined });
      else if (st === 0 || (st >= 500 && st !== 507)) updOf(D, k, { phase: "paused", err: t("网络中断，已暂停"), ctrl: undefined });
      else updOf(D, k, { phase: "error", err: td(e?.detail || "") || tf("「{x}」没传上去，请重试", { x: src.name }), ctrl: undefined });
    }
    if (dRef.current?.id === D) refreshPend();
  };
  const resume = async (u: Up) => {
    if (!u.src || !d) return;
    const cur = await ensureSaved(true); if (!cur) return;
    runChunked(cur, u.src, u.sid ? ({ id: u.sid } as UpView) : null, u.k);
  };
  const drop = async (u: Up) => {
    u.ctrl?.abort();
    setUpsOf(did, (x) => x.filter((y) => y.k !== u.k));
    if (u.sid && did && !demo) { try { await contentUploads.cancel(did, u.sid); } catch { /* 过期了也没关系 */ } }
    refreshPend();
  };
  const dropPend = async (p: UpView) => {
    if (demo) { setPend((x) => x.filter((y) => y.id !== p.id)); return; }
    try { await contentUploads.cancel(did, p.id); } catch (e: any) { if (e?.detail) toast(td(e.detail)); }
    refreshPend();
  };
  // 拖进/选中的文件 → 上传源：桌面端能拿到本地路径的大文件交给主进程读（更快、整文件校验在主进程算）
  const sourceOf = async (f: File): Promise<UpSource> => {
    if (dk?.files?.fromDropped) {
      try { const it = await dk.files.fromDropped(f); if (it?.fid) return desktopSource(dk, it); } catch { /* 退回网页读法 */ }
    }
    return webSource(f);
  };
  // 演示：大文件按分片续传的样子走一遍进度（不发任何请求），结束提示连接后端
  const demoChunk = (f: { name: string; size: number }) => {
    const D = did, k = `demo:${f.name}:${Math.random()}`;
    setUpsOf(D, (u) => [...u, { k, name: f.name, size: f.size, frac: 0, phase: "send", bps: 46 * 1024 * 1024 }]);
    let fr = 0;
    const iv = window.setInterval(() => {
      fr = Math.min(1, fr + 0.07);
      updOf(D, k, { frac: fr, phase: fr >= 1 ? "verify" : "send" });
      if (fr >= 1) { window.clearInterval(iv); window.setTimeout(() => { setUpsOf(D, (u) => u.filter((x) => x.k !== k)); toast(t("演示模式 · 连接后端后可上传")); }, 1400); }
    }, 600);
  };

  const addFiles = async (list: FileList | File[] | null) => {
    const files = Array.from(list || []);
    if (fileRef.current) fileRef.current.value = "";
    if (!files.length || !canEdit) return;
    const ok: File[] = files.filter((file) => precheck(file.name, file.size, fileKind(file)));
    const left = room();
    if (ok.length > left) { toast(tf("素材太多了，一条最多 {n} 个", { n: lim.media_per_draft })); ok.splice(left); }
    if (!ok.length) return;
    if (demo) {
      const big = ok.filter((f) => f.size > chunkAt);
      if (big.length) big.forEach(demoChunk); else toast(t("演示模式 · 连接后端后可上传"));
      return;
    }
    if (!(await confirmChange())) return;
    const cur = await ensureSaved(true); if (!cur) return;
    setScans([]);
    const big = ok.filter((f) => chunkOk && f.size > chunkAt);
    for (const file of ok.filter((f) => !big.includes(f))) {
      const key = `${file.name}:${file.size}:${Math.random()}`;
      setUpsOf(cur.id, (u) => [...u, { k: key, name: file.name, size: file.size, frac: 0, phase: "single" }]);
      try {
        const r = await contentUploadMedia(cur.id, file, (fr) => updOf(cur.id, key, { frac: fr }));
        if (r?.scan) setScans((x) => [...x, r.scan].slice(-20));
        if (dRef.current?.id === cur.id) apply(r?.draft);
      } catch (e: any) { toast(td(e?.detail || "") || tf("「{x}」没传上去，请重试", { x: file.name })); }
      finally { setUpsOf(cur.id, (u) => u.filter((x) => x.k !== key)); }
    }
    for (const file of big) await runChunked(cur, await sourceOf(file));   // 大文件一个一个传（每个文件内部 3 片并行）
  };
  const pickDesktop = async (folder: boolean) => {
    if (!canEdit || !desk) return;
    if (demo) { toast(t("演示模式 · 连接后端后可上传")); return; }
    let items: any[] = [];
    try { items = (await dk.files.pick({ folder })) || []; } catch { items = []; }
    const ok = items.filter((it) => it?.fid && precheck(it.name, it.size, kindByName(it.name)));
    const left = room();
    if (ok.length > left) { toast(tf("素材太多了，一条最多 {n} 个", { n: lim.media_per_draft })); ok.splice(left); }
    if (!ok.length) return;
    if (!(await confirmChange())) return;
    const cur = await ensureSaved(true); if (!cur) return;
    for (const it of ok) await runChunked(cur, desktopSource(dk, it));
  };
  const openImport = async () => {
    if (!canEdit || !impOn) return;
    if (!(await confirmChange())) return;
    const cur = await ensureSaved(true); if (!cur) return;
    mountOverlay((close) => <ImportSheet draftId={cur.id} room={room()} onClose={close} onDone={refreshPend} toast={toast} />);
  };
  const remove = async (m: Media) => {
    if (!d || !(await confirmChange(t("删除这个素材？")))) return;
    if (demo) { setD((x) => (x ? { ...x, media: x.media.filter((y) => y.id !== m.id) } : x)); return; }
    try { const r: any = await contentApi.removeMedia(d.id, m.id); apply(r?.draft); }
    catch (e: any) { toast(td(e?.detail || "") || t("没删掉，请稍后再试")); }
  };
  const openTranscode = (m: Media) => mountOverlay((close) => <TranscodeSheet m={m} onClose={close} onRemove={canEdit ? () => remove(m) : undefined} />);
  const reorder = async (from: string, to: string) => {
    if (!d || from === to || !(await confirmChange())) return;
    const ids = media.map((m) => m.id);
    const a = ids.indexOf(from), b = ids.indexOf(to);
    if (a < 0 || b < 0) return;
    ids.splice(b, 0, ids.splice(a, 1)[0]);
    const byId = new Map(media.map((m) => [m.id, m]));
    setD((x) => (x ? { ...x, media: ids.map((i) => byId.get(i)!).filter(Boolean) } : x));   // 先在界面上排好（乐观）
    if (demo) return;
    try { const nd: any = await contentApi.update(d.id, { media_order: ids }); apply(nd); }
    catch (e: any) { toast(td(e?.detail || "") || t("顺序没保存上，请重试")); try { apply(await contentApi.get(d.id)); } catch { /* ignore */ } }
  };
  const onDropZone = (e: DragEvent) => {
    e.preventDefault(); setOver(false);
    if (drag) return;   // 格子之间拖动排序不是上传
    addFiles(e.dataTransfer?.files || null);
  };
  const pct = (f: number) => `${Math.floor(Math.max(0, Math.min(1, f)) * 100)}%`;
  const localSids = new Set(ups.map((u) => u.sid).filter(Boolean));
  const pendRows = pend.filter((p) => !localSids.has(p.id) && p.state !== "done");
  const fm = lim.file_mb;
  return (
    <QsCard flat title={t("素材")} sub={media.length ? tf("{n} 个 · 拖动可调整顺序（成片按这个顺序）", { n: media.length }) : t("产品图、门店照片、短视频片段、配乐")}>
      <input ref={fileRef} type="file" multiple accept={ACCEPT} style={{ display: "none" }} onChange={(e) => addFiles(e.target.files)} />
      {canEdit && (
        // 悬停引导（与知识库上传同一个组件：停约 350ms 出示意卡·不拦点击/拖入·可「不再提示」）
        <HoverGuide id="content-media" kind="media" block title={t("传素材，AI 帮您剪成片")}
          desc={t("选中文件就加进素材，按顺序排好后点「生成视频」，也可以直接让 Aria 用这些素材做视频。")}
          formats={t("照片 JPG · PNG · HEIC · DNG · CR3 · NEF · ARW · 视频 MP4 · MOV · MXF · MTS · AVI · MKV · 音频 MP3 · WAV · M4A")}>
        <div className={`qk-cc-drop${over ? " over" : ""}`} role="button" tabIndex={0}
          onClick={() => fileRef.current?.click()} onKeyDown={(e) => { if (e.key === "Enter") fileRef.current?.click(); }}
          onDragOver={(e) => { if (drag) return; e.preventDefault(); setOver(true); }} onDragLeave={() => setOver(false)} onDrop={onDropZone}>
          <span style={{ display: "inline-flex", width: 20, height: 20, verticalAlign: "-4px", marginRight: 6 }}><Ico k="upload" /></span>
          {t("把图片、视频或音频拖到这里，或点这里选择")}
          {fm ? <>
            <small>{tf("图片 ≤ {a} · 相机 RAW ≤ {r} · 视频 ≤ {b} · 音频 ≤ {c} · 每条最多 {n} 个", { a: fmtMb(fm.image), r: fmtMb(fm.raw_photo), b: fmtMb(fm.video), c: fmtMb(fm.audio), n: lim.media_per_draft })}</small>
            <small>{t("大文件自动分片上传，断网后可以接着传")}{lim.free_mb != null ? " · " + tf("服务器还能放约 {x}", { x: fmtMb(lim.free_mb) }) : ""}</small>
          </> : <small>{tf("图片 ≤ {a} MB · 视频 ≤ {b} MB · 音频 ≤ {c} MB · 每条最多 {n} 个", { a: lim.image_mb, b: lim.video_mb, c: lim.audio_mb, n: lim.media_per_draft })}</small>}
        </div>
        </HoverGuide>
      )}
      {canEdit && (desk || impOn) && (
        <div className="qk-cc-src">
          {desk && <QsBtn sm onClick={() => pickDesktop(false)}>{t("从电脑选大文件")}</QsBtn>}
          {desk && <QsBtn sm onClick={() => pickDesktop(true)}>{t("选整个文件夹")}</QsBtn>}
          {impOn && <QsBtn sm onClick={openImport}>{t("从服务器文件夹导入")}</QsBtn>}
        </div>
      )}
      {scans.length ? <ScanLine items={scans} style={{ margin: "6px 0" }} /> : null}
      {ups.map((u) => (
        <div key={u.k} className={`qk-cc-upr${u.phase === "error" ? " bad" : ""}`}>
          <div className="l1">
            <span className="nm">{u.name}</span>
            <span className="st">
              {u.phase === "single" && (u.frac >= 1 ? t("处理中…") : pct(u.frac))}
              {u.phase === "send" && <>{pct(u.frac)} · {fmtSize(u.size)}{u.bps ? ` · ${fmtSize(u.bps)}/s` : ""}</>}
              {u.phase === "verify" && t("正在核对与入库…")}
              {u.phase === "paused" && <>{u.err || t("已暂停")} · {tf("已传 {x}", { x: pct(u.frac) })}</>}
              {u.phase === "error" && <span className="er">{u.err}</span>}
            </span>
            <span className="qk-cc-upact">
              {u.phase === "send" && u.ctrl && <QsLink onClick={() => u.ctrl?.abort()}>{t("暂停")}</QsLink>}
              {u.phase === "paused" && u.src && <QsLink onClick={() => resume(u)}>{t("继续")}</QsLink>}
              {(u.phase === "paused" || u.phase === "error") && <QsLink onClick={() => drop(u)}>{t("放弃")}</QsLink>}
            </span>
          </div>
          {u.phase !== "error" && <PxMeter frac={u.frac} tone={u.phase === "paused" ? "warn" : "acc"} />}
        </div>
      ))}
      {pendRows.map((p) => {
        const fr = p.size ? (p.state === "receiving" && p.source !== "import" ? p.received_bytes : Number(p.progress || 0)) / p.size : 0;
        return (
          <div key={p.id} className={`qk-cc-upr${p.state === "failed" ? " bad" : ""}`}>
            <div className="l1">
              <span className="nm">{p.label || ""}</span>
              <span className="st">
                {p.state === "receiving" && p.source !== "import" && tf("已传 {x} · 选同一个文件即可接着传", { x: pct(fr) })}
                {p.state === "receiving" && p.source === "import" && tf("从服务器文件夹拷贝中 {x}", { x: pct(fr) })}
                {p.state === "processing" && t("正在核对与入库…")}
                {p.state === "failed" && <span className="er">{td(p.error || "")}</span>}
              </span>
              <span className="qk-cc-upact">
                {p.state === "receiving" && p.source !== "import" && canEdit && <QsLink onClick={() => fileRef.current?.click()}>{t("选文件")}</QsLink>}
                {(p.state === "receiving" || p.state === "failed") && <QsLink onClick={() => dropPend(p)}>{p.state === "failed" ? t("知道了") : t("放弃")}</QsLink>}
              </span>
            </div>
            {p.state !== "failed" && <PxMeter frac={fr} tone={p.state === "receiving" && p.source !== "import" ? "warn" : "acc"} />}
          </div>
        );
      })}
      {!!media.length && (
        <div className="qk-cc-grid">
          {media.map((m, i) => (
            <div key={m.id} className={`qk-cc-tile${drag === m.id ? " drag" : ""}${dragOver === m.id && drag && drag !== m.id ? " over" : ""}`}
              draggable={canEdit} aria-label={`${i + 1}. ${m.label || ""}`}
              onDragStart={(e) => { setDrag(m.id); try { e.dataTransfer.effectAllowed = "move"; e.dataTransfer.setData("text/plain", m.id); } catch { /* ignore */ } }}
              onDragEnd={() => { setDrag(null); setDragOver(null); }}
              onDragOver={(e) => { if (!drag) return; e.preventDefault(); setDragOver(m.id); }}
              onDrop={(e) => { if (!drag) return; e.preventDefault(); e.stopPropagation(); const from = drag; setDrag(null); setDragOver(null); reorder(from, m.id); }}>
              <MediaThumb m={m} />
              <span className="ix">{i + 1}</span>
              {m.kind === "transcode" && (   // 整格是一个按钮：点开看按格式写的转码做法（删除键在它上面·各管各的）
                <button type="button" className="tcb" aria-label={`${t("需要转码")} · ${m.label || ""}`}
                  onClick={(e) => { e.stopPropagation(); openTranscode(m); }}><span className="tc">{t("需要转码")}</span></button>)}
              {/* 格式小标（NEF/MXF/MTS…）：素材识别出了机型标签就让给它（同一个角落·识别结果信息更多） */}
              {!probes[m.id] && m.kind !== "transcode" && m.fmt && !COMMON_FMT.has(String(m.fmt)) && <span className="fm">{String(m.fmt).toUpperCase()}</span>}
              {(m.kind === "video" || m.kind === "audio") && m.dur != null && <span className="du">{durTxt(m.dur)}</span>}
              {/* 需要转码的素材只显示「需要转码」角标，不出识别小标（后台仍会识别它·素材库里能看到结论），免得和「需要转码」叠在同一角 */}
              {m.kind !== "transcode" && <>{probes[m.id] && <DraftProbeChip it={probes[m.id]} onOpen={() => setPe(m.id)} />}</>}
              {canEdit && <button type="button" className="rm" aria-label={t("删除")} onClick={(e) => { e.stopPropagation(); remove(m); }}><QsIcon name="x" /></button>}
            </div>
          ))}
        </div>
      )}
      {!media.length && !canEdit && <div className="qs-note">{t("没有素材")}</div>}
      {pe && d && <ProbeEditor draftId={d.id} mediaId={pe} demo={demo} demoItem={demo ? probes[pe] : undefined} meta={null} toast={toast}
        onClose={() => setPe(null)} onSaved={() => { setPe(null); setPeRev((v) => v + 1); }} />}
      <div style={{ height: 6 }} />
    </QsCard>
  );
}

// ── 成片：画幅 · 配乐 · 生成 · 进度 · 预览 · 剪辑工程包 ────────────────────────
/** 播放器宽高比：成片实际宽高 > 规格里的画幅 > 竖版 9:16（「跟随原片」成片前不知道比例）。 */
function playerRatio(aspect?: string, out?: VideoOut | null): number {
  if (out?.w && out?.h) return out.w / out.h;
  return vpRatio(aspect) ?? 9 / 16;
}

function Player({ mp4, cover, dur, aspect, out, demo, toast, maxW }: { mp4?: string | null; cover?: string | null; dur?: number | null; aspect?: string; out?: VideoOut | null; demo: boolean; toast: Toast; maxW?: number }) {
  useLang();
  const coverU = useBlob(cover || null);
  const [src, setSrc] = useState("");
  const [loading, setLoading] = useState(false);
  const r = playerRatio(aspect, out);
  const ratio = `${Math.round(r * 1000)} / 1000`;
  const w = maxW || (r > 1.2 ? 520 : r >= 0.8 ? 300 : 240);
  const play = async () => {
    if (demo || !mp4 || String(mp4).startsWith("demo:")) { toast(t("演示模式 · 连接后端后可播放成片")); return; }
    setLoading(true);
    try { setSrc(await contentFileUrl(mp4)); } catch { toast(t("成片读取失败，请稍后再试")); } finally { setLoading(false); }
  };
  return (
    <div className="qk-cc-player" style={{ width: "100%", maxWidth: w, aspectRatio: ratio }}>
      {src ? <video src={src} poster={coverU || undefined} controls autoPlay playsInline preload="metadata" />
        : <div className="qk-cc-poster" role="button" tabIndex={0} aria-label={t("播放成片")} onClick={play} onKeyDown={(e) => { if (e.key === "Enter") play(); }}>
          {coverU && <img src={coverU} alt="" />}
          <span className="qk-cc-play">{loading ? <PxSpin /> : <Ico k="play" />}</span>
          {dur != null && <span className="du">{durTxt(dur)}</span>}
        </div>}
    </div>
  );
}

/** ffprobe 的 r_frame_rate（30000/1001）→ 29.97 fps。 */
function fpsTxt(fr?: string): string {
  const m = /^(\d+)\/(\d+)$/.exec(String(fr || ""));
  if (!m) return fr ? `${fr} fps` : "";
  const v = Number(m[1]) / Number(m[2]);
  return `${Number.isInteger(v) ? v : v.toFixed(3).replace(/0+$/, "")} fps`;
}

function RenderCard({ d, f, meta, demo, toast, canEdit, accent, ensureSaved, apply, setD, confirmChange, onDropEndCard, ecBusy }: {
  d: ContentDraft | null; f: Form; meta: Meta | null; demo: boolean; toast: Toast; canEdit: boolean; accent?: string;
  ensureSaved: (confirmed?: boolean) => Promise<ContentDraft | null>; apply: ApplyFn;
  setD: SetDFn; confirmChange: (msg?: string) => Promise<boolean>; onDropEndCard: () => void; ecBusy: boolean;
}) {
  useLang();
  const v = d?.video || {};
  const spec = v.spec || {};
  const audios = (d?.media || []).filter((m) => m.kind === "audio");
  const visual = (d?.media || []).filter((m) => m.kind === "image" || m.kind === "video");
  const [out, setOut] = useState<OutForm>(() => outFromSpec(spec));
  const [varSel, setVarSel] = useState<string>("");
  const specMusic = String(spec.music || "soft_keys");
  const [music, setMusic] = useState<string>(specMusic.startsWith("media:") ? "media" : specMusic === "none" ? "none" : "soft_keys");
  const [musicId, setMusicId] = useState<string>(specMusic.startsWith("media:") ? specMusic.slice(6) : "");
  const [busy, setBusy] = useState(false);
  const rs = v.render?.state || "";
  const rmode = v.render?.mode === "preview" ? "preview" : "final";   // 草稿预览也走同一条成片队列（进度在剪辑描述里显示）
  const anyRunning = rs === "queued" || rs === "running";
  // 出片的电脑断开 / 没接单、服务器能出 → 停在这里等员工选（没选绝不交服务器、绝不扣分）
  const askServer = anyRunning && v.render?.where === "wait" && v.render?.wait_reason === "confirm";
  const [askBusy, setAskBusy] = useState(false);
  const answerServer = async (choice: "server" | "wait") => {
    if (!d || askBusy) return;
    if (demo) { toast(t("演示模式 · 连接后端后可用")); return; }
    setAskBusy(true);
    try {
      const r: any = await contentApi.renderServer(d.id, choice);
      if (r?.draft) apply(r.draft);
      toast(choice === "server" ? t("已改用服务器出片，出好后这里会自动更新")
        : v.render?.confirm_why === "no_agent" ? t("好的，打开 Lucia 应用端后会自动接着出片") : t("好的，继续等电脑重新上线"));
    } catch (e: any) {
      toast(td(e?.detail || "") || t("暂时连不上，请稍后再试"));
      try { const nd = await contentApi.get(d.id); apply(nd); } catch { /* 下一拍轮询再刷 */ }
    } finally { setAskBusy(false); }
  };
  const running = anyRunning && rmode === "final";
  const pending = d?.status === "pending";   // 审批中：后端不许重新成片（要先改内容）
  const ready = meta ? meta.render_ready : true;
  const ttOn = f.channels.includes("tiktok");   // 选了 TikTok：成片不加片尾品牌卡（规范不允许品牌标识）
  useEffect(() => { if (music === "media" && !audios.some((a) => a.id === musicId)) { if (audios[0]) setMusicId(audios[0].id); else setMusic("soft_keys"); } });
  // 对话里 / 别的标签页改了剪辑描述（新的一版）：成片设置面板跟着库里的规格走
  const editRev = v.edit_rev ?? 0;
  useEffect(() => {
    if (!editRev) return;
    setOut(outFromSpec(spec));
    const sm = String(spec.music || "soft_keys");
    setMusic(sm.startsWith("media:") ? "media" : sm === "none" ? "none" : "soft_keys");
    if (sm.startsWith("media:")) setMusicId(sm.slice(6));
  }, [editRev]);   // eslint-disable-line react-hooks/exhaustive-deps

  // 进度：每 3 秒问一次（离开这一页=组件卸载即停；窗口切到后台时跳过）——终版与草稿预览都看这一处
  useEffect(() => {
    if (!d || demo || !anyRunning) return;
    let alive = true;
    const id = d.id;
    const iv = window.setInterval(async () => {
      if (typeof document !== "undefined" && document.hidden) return;
      try {
        const r: any = await contentApi.renderStatus(id);
        if (!alive) return;
        const s = r?.render?.state;
        if (s === "queued" || s === "running") setD((x) => (x && x.id === id ? { ...x, video: { ...x.video, render: r.render } } : x));
        else { const nd = await contentApi.get(id); if (alive) apply(nd); }
      } catch { /* 网络抖动：下一拍再问 */ }
    }, 3000);
    return () => { alive = false; window.clearInterval(iv); };
  }, [d?.id, anyRunning, demo]);   // eslint-disable-line react-hooks/exhaustive-deps

  // 成片设置面板 + 配乐 → 剪辑描述的「改成片设置」（草稿预览前一并存成这一版·和库里一样就不起新版本）
  const fmtBody = (): Record<string, any> => {
    const m = music === "media" && musicId ? `media:${musicId}` : music === "media" ? "soft_keys" : music;
    const body: any = { ...outToBody(out), music: m };   // 画幅 / 帧率 / 分辨率 / 编码 / 码率 / 出片方式 / 变形 / 慢动作 / LUT
    if (ttOn) body.end_card = null;   // 显式 null = 不要片尾卡（不传时后端默认加公司名片尾卡）
    return body;
  };
  const pkg = async () => {
    if (!d) return;
    if (demo) { toast(t("演示模式 · 连接后端后可下载")); return; }
    setBusy(true);
    toast(t("正在打包剪辑工程…"));
    try { await contentApi.downloadPackage(d.id); } catch (e: any) { toast(td(e?.detail || "") || t("打包没成功，请稍后再试")); } finally { setBusy(false); }
  };
  if (!ready && !v.mp4_url && f.kind !== "video") return null;
  const finalFailed = rs === "failed" && rmode === "final";
  const hasVideo = !!v.mp4_url && !finalFailed && !running;
  const frac = Math.max(0, Math.min(1, Number(v.render?.progress || 0) / 100));
  return (
    <QsCard flat title={t("成片")} sub={t("素材加正文，自动剪成带字幕和配乐的短视频")}>
      <RenderSpecPanel o={out} setO={setOut} channels={f.channels} hints={v.hints} encoder={meta?.encoder} demo={demo}
        engine={meta?.render_engine} logLook={(meta?.log_restore?.looks || []).find((x) => x.key === meta?.log_restore?.look)?.label}
        draftId={d?.id ?? null} canEdit={canEdit && !pending && !running} toast={toast} accent={accent} />
      <div className="qk-cc-field"><span className="qk-cc-lb">{t("配乐")}</span>
        <div><SegSlide size="sm" value={music} label={t("配乐")} accent={accent} onChange={(k) => setMusic(k)}
          options={[["soft_keys", t("柔和琴音")], ["none", t("不要配乐")], ...(audios.length ? [["media", t("用我上传的音频")] as [string, string]] : [])]} /></div>
        {music === "media" && audios.length > 1 && (
          <select className="qk-cc-in" value={musicId} onChange={(e) => setMusicId(e.target.value)} style={{ maxWidth: 320 }}>
            {audios.map((a) => <option key={a.id} value={a.id}>{a.label || a.id}</option>)}
          </select>
        )}
        <span className="qk-cc-note">{music === "soft_keys" ? t("系统合成的轻音乐，不涉及任何版权") : music === "none" ? t("成片只有画面和字幕") : t("用你上传到素材里的音频做背景音乐")}</span></div>
      {!ready && <div className="qs-note">{t("成片模块未就绪")}</div>}
      {running && !askServer && (
        <div style={{ padding: "12px 0 6px" }}>
          <PxMeter frac={rs === "queued" ? 0.02 : frac} />
          <div className="qk-cc-sub" style={{ marginTop: 6 }}>{rs === "queued" ? t("排队中，马上开始…") : renderWaitLine(v.render) || tf("正在生成 {n}%，可以先去做别的，做好了这里会自动更新", { n: Math.round(frac * 100) })}</div>
        </div>
      )}
      {askServer && (
        <div className="qk-cc-hit amber" id="qk-cc-askserver" style={{ margin: "8px 0" }}>
          {/* （G 路 Y1）：confirm_why=no_agent = 首派时登记过电脑但没有合格的在线——「我去开电脑」= 继续等 */}
          <b>{v.render?.confirm_wait
            ? (v.render?.confirm_why === "no_agent"
              ? tf("正在等电脑上线，打开 Lucia 应用端后会自动接着出片；也可以改用服务器出片（大约扣 {n} 积分）", { n: v.render?.est_points ?? 0 })
              : tf("正在等电脑重新上线，有电脑上线会自动接着出片；也可以改用服务器出片（大约扣 {n} 积分）", { n: v.render?.est_points ?? 0 }))
            : v.render?.confirm_why === "offline"
              ? tf("出片的电脑断开了，要改用服务器出片吗？大约扣 {n} 积分", { n: v.render?.est_points ?? 0 })
              : v.render?.confirm_why === "no_agent"
                ? tf("没有可用电脑，要改用服务器出片吗？大约扣 {n} 积分", { n: v.render?.est_points ?? 0 })
                : tf("电脑上没能接着出这条视频，要改用服务器出片吗？大约扣 {n} 积分", { n: v.render?.est_points ?? 0 })}</b>
          <div style={{ display: "flex", gap: 8, marginTop: 8, flexWrap: "wrap" }}>
            <QsBtn sm kind="pri" onClick={() => answerServer("server")} disabled={askBusy}>{askBusy ? t("处理中…") : t("用服务器出片")}</QsBtn>
            {!v.render?.confirm_wait && <QsBtn sm onClick={() => answerServer("wait")} disabled={askBusy}>{v.render?.confirm_why === "no_agent" ? t("我去开电脑") : t("继续等")}</QsBtn>}
          </div>
        </div>
      )}
      {pending && <div className="qk-cc-sub" style={{ padding: "8px 0" }}>{t("审批中的内容不能重新成片，请先修改内容")}</div>}
      {canEdit && ready && !pending && !visual.length && <div className="qk-cc-sub" style={{ padding: "8px 0" }}>{t("先在「素材」里上传图片或视频")}</div>}
      {/* 对话剪辑路 A v1：剪辑描述（镜头 / 入出点 / 字幕 / 速度 / 转场）+ 草稿预览 → 出终版 + 版本回退审批中也能改：面板里点改
          先弹确认框「这条正在等老板确认…」，确定后才改并撤回审批 */}
      {ready && !!d && visual.length > 0 && (
        <VideoEditPanel d={d} demo={demo} toast={toast} canEdit={canEdit} ensureSaved={ensureSaved} apply={apply}
          confirmChange={confirmChange} formatBody={fmtBody} settingsLocked={running}
          renderThumb={(mid) => { const m = d.media.find((x) => x.id === mid); return m ? <MediaThumb m={m} /> : null; }}
          renderPlayer={(p) => <Player mp4={p.mp4} cover={demo ? DEMO_COVER : p.cover} dur={p.dur} aspect={p.aspect} demo={demo} toast={toast} maxW={200} />} />
      )}
      {ttOn && canEdit && ready && !pending && !running && !(hasVideo && spec.end_card) && (
        <div className="qk-cc-sub" style={{ paddingBottom: 6 }}>{t("已选 TikTok：生成的视频不加片尾品牌卡（TikTok 不允许在发出的内容里加品牌名、标志或水印）")}</div>
      )}
      {ttOn && hasVideo && !!spec.end_card && (
        <div className="qk-cc-hit amber" id="qk-cc-endcard" style={{ margin: "2px 0 8px" }}>
          <b>{t("这条成片带片尾品牌卡，不能发到 TikTok")}</b>
          <span className="det">{t("TikTok 发布规范不允许在发到 TikTok 的内容里加品牌名、标志、水印或其他推广标识，片尾品牌卡也算。去掉后重新成片即可，其他平台照常用新成片。")}</span>
          {canEdit && !pending && ready && (
            <div style={{ marginTop: 8 }}><QsBtn sm onClick={onDropEndCard} disabled={ecBusy || busy}>{ecBusy ? t("处理中…") : t("去掉片尾卡重新成片")}</QsBtn></div>
          )}
        </div>
      )}
      {finalFailed && <div className="qs-row-why" style={{ paddingBottom: 6 }}>{td(v.render?.error || "") || t("成片失败，请稍后重试")}</div>}
      {rs === "done" && rmode === "final" && !!v.render?.skipped?.length && (
        <div className="qk-cc-note" style={{ paddingBottom: 6 }}>{tf("有 {n} 个原片素材（如 RAW）要先转码，这次成片没用上：{x}", { n: v.render.skipped.length, x: v.render.skipped.join("、") })}</div>
      )}
      {hasVideo && (
        <div style={{ display: "flex", flexDirection: "column", gap: 10, padding: "8px 0 4px" }}>
          <div className="qk-cc-lb">{t("终版")}</div>
          {v.final_stale && <div className="qk-cc-hit amber"><b>{t("这是改剪辑之前出的终版")}</b><span className="det">{t("剪辑描述改过了，成片和它对不上：先出草稿预览，看过没问题再出终版，之后才能提交发布。")}</span></div>}
          {(v.variants?.length || 0) > 1 && (
            <div className="qk-rs-vars" role="radiogroup" aria-label={t("各平台的版本")}>
              {(v.variants || []).map((x) => (
                <button key={x.platform} type="button" role="radio" aria-checked={(varSel || v.variants![0].platform) === x.platform}
                  className={`qk-cc-chip${(varSel || v.variants![0].platform) === x.platform ? " on" : ""}`} onClick={() => setVarSel(x.platform)}>
                  {t(CH_ZH[x.platform] || x.platform)}</button>
              ))}
            </div>
          )}
          {(() => {
            const vs = (v.variants || []).find((x) => x.platform === (varSel || v.variants?.[0]?.platform));
            const cur = vs || v.out || null;
            const url = vs?.url || v.mp4_url;
            return (
              <>
                <Player key={url || ""} mp4={url} cover={v.cover_url} dur={v.duration} aspect={spec.aspect || out.aspect} out={cur} demo={demo} toast={toast} />
                {cur?.w ? <span className="qk-rs-varline">{`${cur.w}×${cur.h} · ${fpsTxt(cur.fps)} · ${String(cur.codec || "").toUpperCase()} ${cur.bit_depth || 8}bit`
                  + `${cur.hdr && cur.hdr !== "sdr" ? ` · HDR ${String(cur.hdr).toUpperCase()}` : ""}${cur.bit_rate ? ` · ${(cur.bit_rate / 1e6).toFixed(1)} Mbps` : ""}`}</span> : null}
              </>
            );
          })()}
          {v.has_timeline && (!meta || meta.package_ready) && (
            <div>
              <QsBtn icon="download" onClick={pkg} disabled={busy}>{t("下载剪辑工程包（达芬奇 / 剪映 / CapCut 可用）")}</QsBtn>
              <div className="qk-cc-sub" style={{ marginTop: 6 }}>{t("达芬奇可直接导入时间线继续剪；剪映 / CapCut 官方不支持导入外部工程，包里给了全部素材和字幕文件，导入后照着粗剪参考摆一下即可。")}</div>
            </div>
          )}
        </div>
      )}
      <div style={{ height: 6 }} />
    </QsCard>
  );
}

// ── 发布前检查：红=必须修改 · 黄=请留意 · 全部通过才可提交审批 ───────────────────
function GuardList({ g, toast }: { g: Guard; toast: Toast }) {
  useLang();
  const [sug, setSug] = useState(false);
  const blocked = g.blocked || [], warnings = g.warnings || [];
  return (
    <div>
      {!!blocked.length && <>
        <div className="qk-cc-grp red"><i />{t("必须修改")} · {blocked.length}</div>
        <div className="qk-cc-hits">
          {blocked.map((h, i) => (
            <div key={`b${i}`} className="qk-cc-hit red">
              {fieldLabel(h.field) && <span className="meta">{fieldLabel(h.field)}</span>}<b>{td(h.label)}</b>
              {h.snippet ? <span className="snip">{h.snippet}</span> : null}
            </div>
          ))}
        </div>
      </>}
      {!!warnings.length && <>
        <div className="qk-cc-grp amber"><i />{t("请留意")} · {warnings.length}</div>
        <div className="qk-cc-hits">
          {warnings.map((h, i) => (
            <div key={`w${i}`} className="qk-cc-hit amber">
              {fieldLabel(h.field) && <span className="meta">{fieldLabel(h.field)}</span>}<b>{td(h.label)}</b>
              {h.detail ? <span className="det">{td(h.detail)}</span> : null}
              {h.snippet ? <span className="snip">{h.snippet}</span> : null}
              {h.rule === "reviewer_suggest" && !!h.suggestion && (<>
                <div style={{ marginTop: 4, display: "flex", gap: 12 }}>
                  <QsLink onClick={() => setSug((x) => !x)}>{sug ? t("收起建议稿") : t("查看建议稿")}</QsLink>
                  {sug && <QsLink onClick={() => copyText(String(h.suggestion || ""), toast)}>{t("复制建议稿")}</QsLink>}
                </div>
                {sug && <div className="qk-cc-sug">{h.suggestion}</div>}
              </>)}
            </div>
          ))}
        </div>
      </>}
      {!blocked.length && <div className="qk-cc-grp ok"><i />{t("必须修改的问题：没有")}</div>}
    </div>
  );
}

function CheckCard({ d, demo, toast, dirty, ensureSaved, apply }: {
  d: ContentDraft | null; demo: boolean; toast: Toast; dirty: boolean;
  ensureSaved: () => Promise<ContentDraft | null>; apply: (nd: ContentDraft | null | undefined, reset?: boolean) => void;
}) {
  useLang();
  const [busy, setBusy] = useState("");
  const st = d?.status || "draft";
  const can = d?.can || _can({});
  const g = d?.guard || null;
  const checkable = !d || ["draft", "checking", "blocked", "ready", "rejected", "failed"].includes(st);
  const doCheck = async () => {
    const cur = await ensureSaved(); if (!cur) return;
    if (demo) {
      const rep = demoGuard(formOf(cur));
      apply({ ...cur, guard: rep, status: rep.ok ? "ready" : "blocked", can: _can({ delete: !rep.ok, submit: true }) });
      return;
    }
    setBusy("check");
    try { const r: any = await contentApi.check(cur.id); apply(r?.draft); }
    catch (e: any) { toast(td(e?.detail || "") || t("检查没完成，请稍后再试")); } finally { setBusy(""); }
  };
  const doSubmit = async () => {
    if (!d) return;
    if (!d.channels.length) { toast(t("请先选择要发布到哪些平台")); return; }
    if (d.kind === "video" && !d.video?.mp4_url) { toast(t("这条短视频还没有成片，请先成片再提交")); return; }
    if (demo) {
      // 与后端 check_tiktok_ready 同口径：连了 TikTok（演示里是连着的）时选项不齐不许提交（400 原文）
      if (d.channels.includes("tiktok") && d.tiktok?.problems?.length) { toast(td(d.tiktok.problems[0])); return; }
      apply({ ...d, status: "pending", approval_id: 90 + d.id, can: _can({ decide: true }) });
      toast(tf("已提交审批（单号 {n}），老板在预览里确认后即可发布", { n: 90 + d.id }));
      return;
    }
    setBusy("submit");
    try {
      const r: any = await contentApi.submit(d.id);
      apply(r?.draft);
      toast(td(r?.message || "") || (r?.ok ? t("已提交审批") : t("没有通过发布检查，请按提示修改后再提交")));
    } catch (e: any) { toast(td(e?.detail || "") || t("提交没成功，请稍后再试")); } finally { setBusy(""); }
  };
  const ok = !!g && g.ok && st === "ready" && !dirty;
  return (
    <QsCard flat id="qk-cc-check" title={t("发布前检查")} sub={t("逐条检查价格、用语与密钥，再请审查员复核")}>
      {/* 检查结果只出现一处：待确认/已批准时由上方「预览并确认」「发布」区展示，这里只说状态 */}
      {g && !dirty && checkable ? <GuardList g={g} toast={toast} />
        : <div className="qs-note">{st === "pending" ? t("已提交审批，等老板在预览里确认")
          : PUBLISHED.has(st) ? t("老板已确认发布") : st === "failed" && !g ? t("自动发布没有成功：改好后点「检查」，再重新提交审批") : dirty ? t("内容有改动，保存后重新检查") : t("还没检查过：写好内容、做好成片后点「检查」")}</div>}
      {checkable && (
        <div className="qk-cc-acts">
          <QsBtn onClick={doCheck} disabled={!!busy || (!d && !dirty)} icon="shield">{busy === "check" ? t("检查中…") : t("检查")}</QsBtn>
          {(!d || can.submit) && <QsBtn kind="pri" onClick={doSubmit} disabled={!ok || !!busy}>{busy === "submit" ? t("提交中…") : t("提交审批")}</QsBtn>}
          {!ok && !!g && !g.ok && !dirty && <span className="qk-cc-sub">{t("改掉红色的问题后再检查一次")}</span>}
        </div>
      )}
      {st === "pending" && <div className="qk-cc-sub" style={{ paddingBottom: 10 }}>{t("老板自己写的内容也一样要在预览里确认一次。")}</div>}
      <div style={{ height: 6 }} />
    </QsCard>
  );
}

// ── 老板「预览并确认」：看到的=批的（批准带内容指纹）─────────────────────────────
function PreviewConfirm({ d, meta, demo, toast, one, apply }: {
  d: ContentDraft; meta: Meta | null; demo: boolean; toast: Toast; one: boolean; apply: (nd: ContentDraft | null | undefined, reset?: boolean) => void;
}) {
  useLang();
  const [rej, setRej] = useState(false);
  const [why, setWhy] = useState("");
  const [busy, setBusy] = useState("");
  const g = d.guard;
  const imgs = d.media.filter((m) => m.kind === "image");
  const chans = d.channels.map((c) => chLabel(meta, c)).join(listSep());
  const autoCh = d.channels.filter((c) => pubOf(meta, c)?.state === "auto");   // 已连接自动发布的平台：确认后立即自动发
  const reload = async () => { try { apply(await contentApi.get(d.id), true); } catch { /* ignore */ } };
  // ── TikTok 确认（TikTok 发布规范 + ）：每次打开都现查账号信息；选项=库里那份，可在这里最后调整 ──
  // ①「当场改当场生效」——老板在这里改了选项不用重新提交，确认发布时带上改后的选项一起生效（后端按新选项重算问题、换审批单
  // 指纹、按新选项发）；②「其它平台照发」——账号信息现查失败时可选「这次 TikTok 先手动发」。
  const hasTt = d.channels.includes("tiktok");
  const tt = useTtInfo(d, hasTt && d.can.decide, demo);
  const savedTt = normTt(d.tiktok?.options || null);
  const [ttO, setTtO] = useState<TtOpts>(savedTt);
  const [agree, setAgree] = useState(false);
  const [skip, setSkip] = useState(false);       // 「这次 TikTok 先手动发」（只在账号信息现查失败时可选）
  const [ttErr, setTtErr] = useState("");        // 确认时后端 409 的原文（如 tt_rebind / 按新选项算出的问题）——留在按钮上方
  useEffect(() => { setTtO(normTt(d.tiktok?.options || null)); setAgree(false); setSkip(false); }, [d.id, d.content_hash]);   // eslint-disable-line react-hooks/exhaustive-deps
  // 连了 TikTok 自动发布才需要逐项确认 + 同意（没连 = TikTok 走素材包手动发，后端不要求）
  const ttAuto = hasTt && (tt.info ? !!tt.info.connected : pubOf(meta, "tiktok")?.state === "auto");
  // 调整了 = 带回的选项和库里不同：确认发布时一起生效（后端当作老板当场改了），不用重新提交
  const ttDirty = hasTt && JSON.stringify(normTt(ttO)) !== JSON.stringify(savedTt);
  const ttPt = tt.info?.post_type ?? d.tiktok?.post_type ?? ttPostType(d.kind, d);
  const ttProbs = !hasTt ? [] : ttDirty ? ttProblems(normTt(ttO), ttPt, { endCard: ttEndCard(d.kind, d), info: tt.info })
    : (tt.info?.problems ?? d.tiktok?.problems ?? []);
  const ttInfoOk = !!tt.info && !!tt.info.connected && !!tt.info.settings_ok && !tt.info.error;
  // 已连 TikTok 但账号信息现查失败（接口报错 / 返回错误）→ 才给「这次 TikTok 先手动发」
  const ttFailed = ttAuto && d.can.decide && !tt.loading && (tt.info ? !ttInfoOk : !!tt.err);
  useEffect(() => { if (!ttFailed && skip) setSkip(false); }, [ttFailed]);   // eslint-disable-line react-hooks/exhaustive-deps
  const ttSkip = skip && ttFailed;
  // 跳过=只看其它平台的条件；不跳过=现查到账号信息、选项没问题、勾了同意
  const ttReady = !ttAuto || ttSkip || (ttInfoOk && !ttProbs.length && agree);
  const ttHint = !ttAuto || !d.can.decide || ttSkip ? ""
    : tt.loading && !tt.info ? t("正在向 TikTok 现查账号信息…")
      : !ttInfoOk ? t("TikTok 账号信息没取到：可以选「这次 TikTok 先手动发」，或处理好上面的问题后再确认")
        : ttProbs.length ? t("先处理上面 TikTok 的问题，或驳回让同事修改")
          : !agree ? t("勾选同意 TikTok 的发布声明后才能确认发布") : "";
  // 改选项：声明文字跟着变（勾/取消品牌合作）→ 同意要按新声明重新勾
  const changeTt = (n: TtOpts) => { if (ttDecl(n) !== ttDecl(ttO)) setAgree(false); setTtO(n); setTtErr(""); };
  // ── YouTube 确认（YouTube 开发者政策 + ）：每次打开都现查频道信息；设置 = 库里那份，可在这里最后调整
  // （当场改当场生效·确认发布时带上改后的设置）；勾「符合社区准则、同意按这些设置发布到这个频道」才能确认 ──
  const hasYt = d.channels.includes("youtube");
  const yt = useYtInfo(d, hasYt && d.can.decide, demo);
  const savedYt = normYt(d.youtube?.options || null);
  const [ytO, setYtO] = useState<YtOpts>(savedYt);
  const [ytAgree, setYtAgree] = useState(false);
  useEffect(() => { setYtO(normYt(d.youtube?.options || null)); setYtAgree(false); }, [d.id, d.content_hash]);   // eslint-disable-line react-hooks/exhaustive-deps
  const ytAuto = hasYt && (yt.info ? !!yt.info.connected : pubOf(meta, "youtube")?.state === "auto");
  const ytDirty = hasYt && JSON.stringify(normYt(ytO)) !== JSON.stringify(savedYt);
  const ytRule = plRule(meta, "youtube");
  const ytStruct = !hasYt || !ytRule ? [] : plEval(ytRule, plFacts(d, "youtube")).filter((r) => !r.ok && r.hard)
    .map((r) => tf(PL_RULES.ui.prefix + ytRule.checks[r.i].must, { ...ytRule.checks[r.i].vars, p: ytRule.name }));
  const ytProbs = !hasYt ? [] : [...ytStruct, ...ytProblems(normYt(ytO), yt.info ? yt.info.allow_public : null).map((p) => td(p))];
  const ytReady = !ytAuto || (!!yt.info && !!yt.info.connected && !ytProbs.length && ytAgree);
  const ytHint = !ytAuto || !d.can.decide ? ""
    : yt.loading && !yt.info ? t("正在读取 YouTube 频道信息…")
      : !yt.info ? t("YouTube 频道信息没取到：请点「重新获取」，或驳回让同事修改")
        : ytProbs.length ? t("先处理上面 YouTube 的问题，或驳回让同事修改")
          : !ytAgree ? t("勾选确认符合 YouTube 社区准则后才能确认发布") : "";
  const changeYt = (n: YtOpts) => { setYtO(n); setTtErr(""); };
  // ── B站确认（照 TikTok 做法）：每次打开现查账号与分区；投稿设置=库里那份，可在这里最后调整（确认时一起生效·不用重新提交）──
  const hasBl = d.channels.includes("bilibili");
  const bl = useBlInfo(d, hasBl && d.can.decide, demo);
  const savedBl = normBl(d.bilibili?.options || null);
  const [blO, setBlO] = useState<BlOpts>(savedBl);
  const [blAgree, setBlAgree] = useState(false);
  useEffect(() => { setBlO(normBl(d.bilibili?.options || null)); setBlAgree(false); }, [d.id, d.content_hash]);   // eslint-disable-line react-hooks/exhaustive-deps
  const blAuto = hasBl && (bl.info ? !!bl.info.connected : pubOf(meta, "bilibili")?.state === "auto");
  const blDirty = hasBl && JSON.stringify(normBl(blO)) !== JSON.stringify(savedBl);
  const blInfoOk = !!bl.info && !!bl.info.connected && !bl.info.error;
  // 结构性问题（后端草稿视图给的·不含投稿设置）+ 投稿设置问题（按当前调整、按现查到的分区实时算）
  const blSetTxt = new Set<string>(Object.values(BL_TXT));
  const blProbs = !blAuto ? [] : [...(d.bilibili?.problems || []).filter((p) => !blSetTxt.has(p)),
    ...blProblems(normBl(blO), blInfoOk ? blPartIds(bl.info?.partitions) : null)];
  const blReady = !blAuto || (blInfoOk && !blProbs.length && blAgree);
  const blHint = !blAuto || !d.can.decide ? ""
    : bl.loading && !bl.info ? t("正在向 B站现查账号与分区…")
      : !blInfoOk ? t("B站账号信息没取到：处理好上面的问题后再确认，或驳回让同事改发别的平台")
        : blProbs.length ? t("先处理上面 B站的问题，或驳回让同事修改")
          : !blAgree ? t("勾选同意 B站投稿声明后才能确认发布") : "";
  const changeBl = (n: BlOpts) => { setBlO(n); setTtErr(""); };
  const approve = async () => {
    if (!ttReady) { if (ttHint) toast(ttHint); return; }
    if (!ytReady) { if (ytHint) toast(ytHint); return; }
    if (!blReady) { if (blHint) toast(blHint); return; }
    const ask = !autoCh.length ? tf("确认发布到 {x}？确认后即可下载素材包去发布。", { x: chans })
      : autoCh.length === d.channels.length ? tf("确认发布到 {x}？确认后会立即自动发布。", { x: chans })
        : tf("确认发布到 {x}？确认后会自动发布到 {y}，其余平台下载素材包手动发布。", { x: chans, y: autoCh.map((c) => chLabel(meta, c)).join(listSep()) });
    if (!(await uiConfirm(ask))) return;
    if (demo) {
      // 与后端一致：已连接的平台=发布中（几秒后出结果）；三家没连上的=待手动（带原因）；其余=待手动；选了「这次 TikTok 先手动
      // 发」= TikTok 待手动（tt_skipped）；当场改了选项 = 按改后的选项发（演示里同样换指纹）
      const tt0 = ttSkip ? { state: "manual", kind: "tt_skipped", error: "老板这次选择 TikTok 手动发布",
        next: "请下载素材包，在 TikTok App 里发布；发完回来点「标记已发布」" } as ChanRes : null;
      const auto2 = autoCh.filter((c) => !(c === "tiktok" && tt0));
      const chs = Object.fromEntries(d.channels.map((c): [string, ChanRes] => [c, c === "tiktok" && tt0 ? tt0 : auto2.includes(c) ? { state: "publishing" }
        : PUB_KEYS.has(c) ? { state: "manual", kind: "not_connected", error: "未连接，可下载素材包手动发布", next: "老板在「系统状态 → 发布渠道」里连接后，以后就能自动发布" }
          : { state: "manual" }]));
      const moved = {
        ...(hasTt && ttDirty && !ttSkip ? { content_hash: `${String(d.content_hash).split("~")[0]}~t${Date.now() % 100000}`, tiktok: demoTtView(d, ttO) } : {}),
        ...(hasYt && ytDirty ? { content_hash: `${String(d.content_hash).split("~")[0]}~y${Date.now() % 100000}`, youtube: demoYtView(d, ytO) } : {}),
        ...(blAuto && blDirty ? { content_hash: `${String(d.content_hash).split("~")[0]}~b${Date.now() % 100000}`, bilibili: demoBlView(blO) } : {}) };
      apply({ ...d, ...moved, status: "approved", share_pack_ready: true, can: _can({ edit: !auto2.length, mark_published: auto2.length < d.channels.length, share_pack: true }),
        results: { channels: chs, publishing: !!auto2.length, approved_by: "老板", approved_at: new Date().toISOString() } }, true);
      toast(t("已确认发布"));
      return;
    }
    setBusy("ok"); setTtErr("");
    try {
      // 连了 TikTok：带上改后的选项 + 勾选同意（和库里不同 = 老板当场改了·后端换指纹按新选项发）；
      // 这次 TikTok 先手动发：只带 tiktok_skip（不带选项与同意）
      const ttPart = !ttAuto ? undefined : ttSkip ? { tiktok_skip: true } : { tiktok: normTt(ttO), tiktok_consent: true };
      // 连了 YouTube：带上（可能改过的）设置 + 勾选确认（和库里不同 = 老板当场改了·后端换指纹按新设置发）
      const ytPart = !ytAuto ? undefined : { youtube: normYt(ytO), youtube_consent: true };
      // 连了 B站：带上投稿设置（和库里不同 = 老板当场改了·与 TikTok 一起一次换指纹）+ 勾选同意投稿声明
      const blPart = blAuto ? { bilibili: normBl(blO), bilibili_consent: true } : undefined;
      const r: any = await contentApi.decide(d.id, "approve", d.content_hash, "", { ...(ttPart || {}), ...(ytPart || {}), ...(blPart || {}) });
      apply(r?.draft, true); toast(td(r?.message || "") || t("已确认发布"));
    } catch (e: any) {
      // 409：确认时内容刚被别人改动过（tt_rebind）/ 按新选项算出的问题 / 内容改过——后端原文给人看（经词典三语），
      // 重新拉草稿与 TikTok 账号信息；老板改了没生效的选项留着（指纹没变时），可以再点一次
      if (e?.status === 409) {
        const msg = td(e?.detail || "") || t("内容在提交后被改过，请让同事重新提交");
        toast(msg); setTtErr(msg); reload(); tt.reload(); yt.reload(); if (hasBl) bl.reload();
      } else toast(td(e?.detail || "") || t("操作失败，请重试"));
    } finally { setBusy(""); }
  };
  const reject = async () => {
    const note = why.trim();
    if (!note) { toast(t("请写一下驳回原因，同事好照着改")); return; }
    if (demo) {
      apply({ ...d, status: "rejected", can: _can({ delete: true, submit: true }), results: { ...d.results, rejected_by: "老板", reject_note: note } }, true);
      toast(t("已驳回")); return;
    }
    setBusy("no");
    try { const r: any = await contentApi.decide(d.id, "reject", d.content_hash, note); apply(r?.draft, true); toast(td(r?.message || "") || t("已驳回")); }
    catch (e: any) { if (e?.status === 409) reload(); toast(td(e?.detail || "") || t("操作失败，请重试")); } finally { setBusy(""); }
  };
  const priceWarn = (g?.warnings || []).filter((x) => x.rule === "price_notice");
  // TikTok 之外各平台的每帖设置（如 Threads 谁可以回复）——进内容指纹，老板在这里看到的就是批的
  const plOptLines = d.channels.flatMap((k) => {
    const r = plRule(meta, k);
    if (!r || !r.options.length) return [];
    const v = plFullOpts(r, d.platform_opts?.[k]);
    const pf = plFacts(d, k);
    return r.options.filter((o) => (PL_WHEN[o.when || ""] || PL_WHEN[""])(pf)).map((o) => `${chLabel(meta, k)} · ${td(o.label)}${getLang() === "zh" ? "：" : ": "}${
      o.type === "bool" ? (v[o.key] ? t("开") : t("关")) : td((o.values || []).find((x) => x.v === v[o.key])?.label || String(v[o.key]))}`);
  });
  return (
    <QsCard flat title={t("预览并确认")} sub={d.can?.decide ? t("这就是将要发出去的样子：看过成片、正文和提醒后再确认") : t("已提交审批，等老板在预览里确认")}>
      <div className={`qk-cc-pv${one ? " one" : ""}`}>
        <div>
          {d.kind === "video" && d.video?.mp4_url ? <Player mp4={d.video.mp4_url} cover={d.video.cover_url} dur={d.video.duration} aspect={d.video.spec?.aspect} out={d.video.out} demo={demo} toast={toast} maxW={260} />
            : imgs.length ? <div className="qk-cc-imgs">{imgs.slice(0, 9).map((m) => <div key={m.id} className="qk-cc-tile"><MediaThumb m={m} /></div>)}</div>
              : <div className="qs-note">{t("这条内容没有图片，只发文字")}</div>}
          {/* 终版由员工电脑出、服务器没有新鲜参照预览可比画面——服务器只核过规格与时长，画面要老板亲眼看 */}
          {d.kind === "video" && !!d.video?.mp4_url && d.video?.render?.where === "desktop" && !!d.video?.render?.desktop_unverified && (
            <div className="qk-cc-sub" style={{ color: "#a16207", marginTop: 8, maxWidth: 260 }}>{t("这条成片是在员工电脑上出的，服务器没有参照预览可比对画面：请在预览里完整看一遍再确认")}</div>
          )}
        </div>
        <div>
          <div className="qk-cc-kv"><div className="k">{t("标题")}</div><div className="v">{d.title || "—"}</div></div>
          <div className="qk-cc-kv"><div className="k">{t("正文")}</div><div className="v body">{d.body || "—"}</div></div>
          <div className="qk-cc-kv"><div className="k">{t("话题")}</div><div className="v">{d.hashtags.length ? d.hashtags.map((h) => `#${h}`).join("  ") : "—"}</div></div>
          <div className="qk-cc-kv"><div className="k">{t("目标平台")}</div><div className="v">{chans || "—"}</div></div>
          {!!plOptLines.length && <div className="qk-cc-kv"><div className="k">{t("平台设置")}</div><div className="v">{plOptLines.map((x) => <div key={x}>{x}</div>)}</div></div>}
          <div className="qk-cc-kv"><div className="k">{t("检查提醒")}</div>
            {g ? (g.warnings || []).length ? <GuardList g={g} toast={toast} /> : <div className="v">{t("发布检查全部通过，没有提醒")}</div>
              : <div className="v">—</div>}
          </div>
          <div className="qk-cc-kv"><div className="k">{t("提交人")}</div><div className="v">{person(d.created_by_name) ? td(person(d.created_by_name)) : "—"}</div></div>
        </div>
      </div>
      {hasTt && <TtConfirmBox d={d} meta={meta} demo={demo} tt={tt} o={ttO} setO={changeTt} probs={ttProbs} dirty={ttDirty}
        agree={agree} setAgree={setAgree} editable={d.can.decide && !busy} failed={ttFailed} skip={ttSkip} setSkip={setSkip} />}
      {hasYt && <YtConfirmBox d={d} meta={meta} demo={demo} yt={yt} o={ytO} setO={changeYt} probs={ytProbs} dirty={ytDirty}
        agree={ytAgree} setAgree={setYtAgree} editable={d.can.decide && !busy} />}
      {hasBl && <BlConfirmBox d={d} demo={demo} bl={bl} o={blO} setO={changeBl} probs={blProbs} dirty={blDirty}
        agree={blAgree} setAgree={setBlAgree} editable={d.can.decide && !busy} />}
      {d.can.decide && (rej ? (
        <div style={{ padding: "6px 0 2px" }}>
          <textarea className="qk-cc-in" rows={3} style={{ minHeight: 84 }} value={why} autoFocus maxLength={500} placeholder={t("驳回原因（必填）：哪里要改、怎么改")} onChange={(e) => setWhy(e.target.value)} />
          <div className="qk-cc-acts end">
            <QsBtn onClick={() => { setRej(false); setWhy(""); }} disabled={!!busy}>{t("取消")}</QsBtn>
            <QsBtn kind="danger" onClick={reject} disabled={!!busy || !why.trim()}>{busy === "no" ? t("提交中…") : t("确认驳回")}</QsBtn>
          </div>
        </div>
      ) : (
        <div className="qk-cc-acts end">
          {(!!priceWarn.length || !!ttHint || !!ttErr || !!ytHint || !!blHint) && (
            <div style={{ marginRight: "auto", display: "flex", flexDirection: "column", gap: 2 }}>
              {!!ttErr && <span className="qs-row-why">{ttErr}</span>}
              {!!priceWarn.length && <span className="qk-cc-sub" style={{ color: "#a16207" }}>{t("这条内容写了价格：确认前请核对是对外公开价。")}</span>}
              {!!ttHint && <span className="qk-cc-sub">{ttHint}</span>}
              {!!ytHint && <span className="qk-cc-sub">{ytHint}</span>}
              {!!blHint && <span className="qk-cc-sub">{blHint}</span>}
            </div>
          )}
          {((ttDirty && !ttSkip) || ytDirty || blDirty) && <QsBtn onClick={() => {
            if (ttDirty) changeTt(savedTt); if (ytDirty) changeYt(savedYt); if (blDirty) changeBl(savedBl); }} disabled={!!busy}>{t("撤销调整")}</QsBtn>}
          <QsBtn kind="danger" onClick={() => setRej(true)} disabled={!!busy}>{t("驳回")}</QsBtn>
          {/* 连了 TikTok：现查到账号信息、选项没问题、勾了同意才能点（改过的选项随确认一起生效）；跳过 TikTok 时只看其它平台 */}
          <QsBtn kind="pri" onClick={approve} disabled={!!busy || !ttReady || !ytReady || !blReady}>{busy === "ok" ? t("确认中…") : t("确认发布")}</QsBtn>
        </div>
      ))}
      <div style={{ height: 6 }} />
    </QsCard>
  );
}

// ── 批准后：每个平台一行发布状态 · 手机素材包 · 系统分享到 App · 复制文案 · 标记已发布 ─────────────────────
// 已连接的平台由后端走官方接口自动发布——发布中（克制的像素转圈）/ 已发布（打开帖子）/ 失败（人话原因 + 下一步按钮）；失
// 败与待手动的平台都能在 App 里补发后「标记已发布」。下一步按钮全是确定性动作（滚到编辑区 / 下载素材包 / 打开发布渠道向
// 导 /打开 TikTok 主页 / 服务台说明），绝不交给 AI。素材包与「标记已发布」一律按后端 can.share_pack /
// can.mark_published 决定（自动平台全失败 failed 也能下载、补发后标记；任一平台复查没过 guard_blocked 两样都不给——只给
// 「回去修改」）。平台结果可能带 note（如 TikTok「发布后需要几分钟处理」/ 选项问题原文）与 warn（一稿多发提醒），原样显
// 示。
function PublishPanel({ d, meta, demo, toast, apply, onMetaChange }: {
  d: ContentDraft; meta: Meta | null; demo: boolean; toast: Toast; apply: (nd: ContentDraft | null | undefined, reset?: boolean) => void;
  onMetaChange: () => void;
}) {
  useLang();
  const shareOk = useMemo(() => canShareFiles(), []);
  const [files, setFiles] = useState<File[] | null>(null);
  const [busy, setBusy] = useState("");
  const [sel, setSel] = useState<string[]>([]);
  const [link, setLink] = useState("");
  const [help, setHelp] = useState("");   // 「联系服务台」展开说明的那个平台
  const res = d.results?.channels || {};
  const guardBad = d.channels.some((c) => (res[c] || {}).kind === "guard_blocked");
  const manualLeft = d.channels.filter((c) => MARKABLE.has((res[c] || {}).state));
  const pubNow = d.channels.filter((c) => (res[c] || {}).state === "publishing");
  const failedN = d.channels.filter((c) => (res[c] || {}).state === "failed").length;
  useEffect(() => { setSel((s) => s.filter((c) => manualLeft.includes(c))); }, [manualLeft.join(",")]);   // eslint-disable-line react-hooks/exhaustive-deps

  // 手机上先把要分享的文件取好（系统分享面板要在点击的那一下立刻弹出，等下载会被浏览器拦）
  useEffect(() => {
    if (!shareOk || demo || !d.can.share_pack) return;
    let alive = true;
    (async () => {
      try {
        const out: File[] = [];
        if (d.kind === "video" && d.video?.mp4_url) {
          const b = await contentFileBlob(d.video.mp4_url);
          out.push(new File([b], `lucia_${d.id}.mp4`, { type: b.type || "video/mp4" }));
        } else {
          for (const m of d.media.filter((x) => x.kind === "image" && x.url).slice(0, 9)) {
            const b = await contentFileBlob(String(m.url));
            out.push(new File([b], m.name || `${m.id}.jpg`, { type: b.type || m.mime || "image/jpeg" }));
          }
        }
        if (alive) setFiles(out);
      } catch { if (alive) setFiles([]); }
    })();
    return () => { alive = false; };
  }, [d.id, d.can.share_pack, d.video?.mp4_url, shareOk, demo]);   // eslint-disable-line react-hooks/exhaustive-deps

  const pack = async () => {
    if (demo) { toast(t("演示模式 · 连接后端后可下载")); return; }
    setBusy("pack");
    try { await contentApi.downloadSharePack(d.id); } catch (e: any) { toast(td(e?.detail || "") || t("素材包没下载成功，请稍后再试")); } finally { setBusy(""); }
  };
  const share = async () => {
    const nav: any = navigator;
    if (!files || !files.length) { toast(t("素材还在准备，请稍等几秒再点")); return; }
    try { await nav.share({ files, title: d.title || "", text: captionOf(d) }); }
    catch (e: any) { if (e?.name !== "AbortError") toast(t("这台手机暂时分享不了，请下载素材包")); }
  };
  const mark = async () => {
    if (!sel.length) { toast(t("先选已经发出去的平台")); return; }
    const lk = link.trim();
    if (lk && !/^https?:\/\//i.test(lk)) { toast(t("链接只能是 http 或 https 开头")); return; }
    if (demo) {
      const chs = { ...res };
      sel.forEach((c) => { chs[c] = { state: "published", manual: true, by: "老板", at: new Date().toISOString(), ...(lk ? { link: lk } : {}) }; });
      const left = d.channels.filter((c) => (chs[c] || {}).state !== "published");
      apply({ ...d, status: left.length ? "partially_published" : "published", results: { ...d.results, channels: chs },
        can: _can({ edit: false, share_pack: true, mark_published: !!left.length }) }, true);
      setSel([]); setLink(""); toast(t("已标记为已发布")); return;
    }
    setBusy("mark");
    try { const r: any = await contentApi.markPublished(d.id, sel, lk); apply(r?.draft, true); setSel([]); setLink(""); toast(td(r?.message || "") || t("已标记为已发布")); }
    catch (e: any) { toast(td(e?.detail || "") || t("没标记上，请稍后再试")); } finally { setBusy(""); }
  };
  const openConn = (c: string, autoCheck = false) => openPublishConnect(c as PublishKey, { demo, autoCheck, onClose: onMetaChange });
  // 失败 / 待手动的平台 → 一个下一步按钮。动作来自平台结果的 kind（后端诊断固定表）；当前做不了的动作换成能做的：
  // 已有平台发出去了（不能再改）→ 回去修改换成下载素材包；素材包不可用 → 回去重新提交。
  const nextAct = (c: string, x: ChanRes): [string, () => void] | null => {
    let a = x.action || PUB_ACTION[x.kind || ""] || "";
    // 发布前复查没过（内容本身不合规）：只给「回去修改」——素材包与手动标记后端都拒，绝不退回「下载素材包」
    if (x.kind === "guard_blocked") return d.can.edit ? [t("回去修改"), () => goCard("qk-cc-edit")] : null;
    if (a === "ig_settings") a = "reauth";            // 主页没关联 Instagram 专业账号：在 App 里设好后重新授权
    if (a === "wa_manager") a = "check_platform";     // WhatsApp 管理器只管收消息，发布场景不会出现：退回检查连接
    if (a === "retry") a = d.can.edit ? "resubmit" : "manual_pack";
    if (a === "edit" && !d.can.edit) a = "manual_pack";
    if (a === "manual_pack" && !d.can.share_pack) a = d.can.edit ? "edit" : "";
    if (a === "edit") return [t("回去修改"), () => goCard("qk-cc-edit")];
    if (a === "resubmit") return [t("重新提交"), () => goCard("qk-cc-check")];
    if (a === "manual_pack") return [t("下载素材包"), pack];
    // TikTok「结果未知 / 还在处理」：到 TikTok 主页核对（账号名来自发布渠道连接记录·只认 @用户名 形状）
    if (a === "check_platform" && c === "tiktok" && ttProfile(pubOf(meta, "tiktok")?.account)) return [t("打开 TikTok 主页"), () => openExt(ttProfile(pubOf(meta, "tiktok")?.account))];
    // YouTube「结果未知 / 还在处理」：到 YouTube Studio 核对（确定性跳转·不经 AI）
    if (a === "check_platform" && c === "youtube") return [t("打开 YouTube Studio"), () => openExt(meta?.youtube?.links?.studio || YT_STUDIO)];
    if (a === "check_platform") return [t("检查连接"), () => openConn(c, true)];
    if (a === "support") return [t("联系服务台"), () => setHelp((h) => (h === c ? "" : c))];
    if (a === "reauth") return [t("重新连接"), () => openConn(c)];
    if (a === "platform_app") return [t("在 App 里处理"), () => toast(tf("请在手机上打开 {x} App，按平台提示处理后再回来标记已发布或重新提交", { x: chLabel(meta, c) }))];
    return null;
  };
  const stTxt = (c: string) => {
    const x = res[c] || {};
    return x.state === "published" ? [t("已发布"), "ok"] as const : x.state === "failed" ? [t("发布失败"), "bad"] as const
      : x.state === "publishing" ? [t("发布中"), "wait"] as const
        : x.kind === "moment_task_sent" ? [t("等成员确认"), "acc"] as const : [t("待手动发布"), "acc"] as const;
  };
  const manualDesc = (c: string, x: ChanRes): string => (x.error ? td(x.error)
    : c === "douyin" || c === "xiaohongshu" ? t("在手机 App 里点发布，从相册选素材包里的视频或图片")
      : c === "wechat_channels" ? t("视频号没有给企业的发布接口：在视频号助手网页（channels.weixin.qq.com）或手机微信里发表，从素材包里选视频或图片")
      : c === "wecom_moments" ? t("在企业微信「客户朋友圈」里发表，从素材包里选图片或视频")
      : AUTO_LATER.has(c) && !pubOf(meta, c) ? t("自动发布即将开放，现在可下载素材包手动发") : t("下载素材包后手动发布"));
  const sub = pubNow.length ? tf("正在自动发布到 {x}，完成后这里会自动更新", { x: pubNow.map((c) => chLabel(meta, c)).join(listSep()) })
    : d.status === "published" ? t("所有平台都已发布")
      : guardBad ? t("发布前复查没有通过，请修改内容后重新提交")
        : d.status === "partially_published" ? t("部分平台已发布：其余平台按下面的提示处理")
          : d.status === "failed" ? (d.can.share_pack ? t("自动发布没有成功：原因和下一步见下方，也可以下载素材包手动发") : t("自动发布没有成功：原因和下一步见下方"))
            : failedN ? (d.can.share_pack ? t("有平台自动发布没有成功：原因和下一步见下方，也可以下载素材包手动发") : t("有平台自动发布没有成功：原因和下一步见下方"))
              : d.can.share_pack ? t("老板已确认：下载素材包，在手机 App 里发布，发完回来标记一下") : t("老板已确认");
  return (
    <QsCard flat title={t("发布")} sub={sub}>
      {/* （审计 G-Y6）：托管模式自动发布暂不开放——发布面板如实说一句 */}
      {meta?.hosted_manual_only && <div className="qk-cc-sub" style={{ padding: "0 0 8px" }}>{t("托管模式暂只支持下载素材包手动发布，自动发布下一版开放")}</div>}
      {d.channels.map((c, i) => {
        const [lb, tone] = stTxt(c);
        const x = res[c] || {};
        const st = x.state || "manual";
        // 下一步按钮只给「自动发布没成功」的平台；待手动的平台下面就有「下载手机素材包」，只在没连接时多给一个「去连接」
        const act = st === "failed" ? nextAct(c, x) : null;
        const auto = !!x.post_id || (st === "published" && !x.manual && !x.by);
        const desc = st === "published" ? [auto ? t("自动发布") : (person(x.by) ? td(person(x.by)) : ""), hm(toDate(x.at))].filter(Boolean).join(" · ") || undefined
          : st === "publishing" ? t("正在通过平台官方接口发布")
            : st === "failed" ? undefined                    // 失败：先说原因（下方红字），再说下一步
              : manualDesc(c, x);
        const connectLink = st === "manual" && x.kind === "not_connected" && pubOf(meta, c)?.state === "not_connected";
        return (
          <QsRow key={c} i={i} first={i === 0} title={<span>{chLabel(meta, c)}</span>} desc={desc}
            why={st === "failed" ? td(x.error || "") || t("自动发布没有成功") : null}
            right={<>{x.link ? <QsLink arrow onClick={() => window.open(String(x.link), "_blank", "noopener")}>{auto ? t("打开帖子") : t("打开链接")}</QsLink> : null}
              <QsPill tone={tone}>{st === "publishing" ? <PxSpin /> : null}{lb}</QsPill></>}>
            {(st === "failed" || (st === "manual" && x.kind)) && x.next ? <div className="qs-row-desc">{td(x.next)}</div> : null}
            {x.note ? <div className="qs-row-desc">{td(x.note)}</div> : null}
            {x.warn ? <div className="qs-row-desc" style={{ color: "#a16207" }}>{td(x.warn)}</div> : null}
            {help === c && st === "failed" ? <div className="qs-row-desc">{d.can.share_pack
              ? t("这一项需要服务台处理：请联系服务台，并提供下面的错误码。处理好之前，可以先下载素材包在 App 里手动发布。")
              : t("这一项需要服务台处理：请联系服务台，并提供下面的错误码。")}</div> : null}
            {(act || connectLink || (st === "failed" && x.code)) && (
              <div className="qk-cc-acts" style={{ paddingTop: 6 }}>
                {act && <QsBtn sm onClick={act[1]} disabled={!!busy}>{act[0]}</QsBtn>}
                {connectLink && <QsLink onClick={() => openConn(c)}>{t("去连接")}</QsLink>}
                {st === "failed" && x.code ? <span className="qk-cc-sub">{t("错误码")} {x.code}</span> : null}
              </div>
            )}
          </QsRow>
        );
      })}
      {d.can.share_pack && (
        <div className="qk-cc-acts">
          <QsBtn kind="pri" icon="download" onClick={pack} disabled={!!busy}>{busy === "pack" ? t("打包中…") : t("下载手机素材包")}</QsBtn>
          {shareOk && <QsBtn onClick={share} disabled={!!busy || (!files && !demo)}>
            <span style={{ display: "inline-flex", width: 14, height: 14 }}><Ico k="share" /></span>{files || demo ? t("分享到 App") : t("准备中…")}</QsBtn>}
          <QsBtn icon="copy" onClick={() => copyText(captionOf(d), toast)}>{t("复制文案")}</QsBtn>
        </div>
      )}
      {d.can.share_pack && <div className="qk-cc-sub">{t("素材包里有成片（或图片）、文案 caption.txt 和发布说明。")}
        {shareOk ? ` ${t("「分享到 App」用的是手机系统自带的分享，选抖音、小红书等 App 后在 App 里点发布。")}` : ""}</div>}
      {d.can.mark_published && !!manualLeft.length && (
        <div className="qk-cc-field" style={{ borderTop: "1px solid var(--qs-line)", marginTop: 12, paddingTop: 12 }}>
          <span className="qk-cc-lb">{t("标记已发布")}<small>{failedN ? t("自动发布没成功的平台，在 App 里补发后也在这里标记") : t("选已经发出去的平台，可以附上帖子链接")}</small></span>
          <div style={{ display: "flex", flexWrap: "wrap", gap: 8 }}>
            {manualLeft.map((c) => {
              const on = sel.includes(c);
              return <button key={c} type="button" className={`qk-cc-chip${on ? " on" : ""}`} aria-pressed={on}
                onClick={() => setSel(on ? sel.filter((x) => x !== c) : [...sel, c])}>{on && <QsIcon name="check" />}{chLabel(meta, c)}</button>;
            })}
          </div>
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center" }}>
            <input className="qk-cc-in" style={{ flex: "1 1 260px", minWidth: 0 }} value={link} maxLength={500} placeholder={t("帖子链接（可不填）")} onChange={(e) => setLink(e.target.value)} />
            <QsBtn onClick={mark} disabled={!!busy || !sel.length} icon="check">{busy === "mark" ? t("提交中…") : t("标记已发布")}</QsBtn>
          </div>
        </div>
      )}
      <div style={{ height: 8 }} />
    </QsCard>
  );
}
