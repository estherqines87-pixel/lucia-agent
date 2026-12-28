// GENERATED — do not edit. 来源 poc_pharma/shared/video_presets.py（python scripts/export_video_presets.py）
// 成片画幅 / 帧率 / 分辨率 / 编码 / 码率预设与各平台输出规格：前端实时预览与演示用；真实环境以 /api/content/meta 的
// video_presets 为准（同一份）。选路纯函数在 videoPlan.ts（与后端 plan_outputs 用 node 逐条对拍）。
export const VIDEO_PRESETS = {
 "aspects": [
  {
   "key": "9:16",
   "w": 9,
   "h": 16,
   "hint": "抖音、快手、TikTok、Reels、Shorts、视频号、小红书"
  },
  {
   "key": "4:5",
   "w": 4,
   "h": 5,
   "hint": "Instagram / Facebook 信息流"
  },
  {
   "key": "3:4",
   "w": 3,
   "h": 4,
   "hint": "小红书、抖音图文"
  },
  {
   "key": "1:1",
   "w": 1,
   "h": 1,
   "hint": "朋友圈、信息流方图"
  },
  {
   "key": "16:9",
   "w": 16,
   "h": 9,
   "hint": "YouTube、B 站、官网、公众号"
  },
  {
   "key": "17:9",
   "w": 256,
   "h": 135,
   "hint": "电影机 DCI 4K（4096×2160）"
  },
  {
   "key": "2.39:1",
   "w": 239,
   "h": 100,
   "hint": "宽银幕电影感"
  },
  {
   "key": "3:2",
   "w": 3,
   "h": 2,
   "hint": "全画幅开闸"
  },
  {
   "key": "4:3",
   "w": 4,
   "h": 3,
   "hint": "运动相机 / 无人机 4:3"
  },
  {
   "key": "6:5",
   "w": 6,
   "h": 5,
   "hint": "变形镜头开闸"
  }
 ],
 "source_fits": [
  "original",
  "desqueeze",
  "scope_matte",
  "scope_crop"
 ],
 "matte_containers": [
  "16:9",
  "9:16"
 ],
 "scope": "2.39:1",
 "anamorphic": [
  1.0,
  1.25,
  1.33,
  1.5,
  1.6,
  1.8,
  2.0
 ],
 "fps": [
  {
   "key": "12",
   "num": 12,
   "den": 1
  },
  {
   "key": "15",
   "num": 15,
   "den": 1
  },
  {
   "key": "20",
   "num": 20,
   "den": 1
  },
  {
   "key": "23.976",
   "num": 24000,
   "den": 1001
  },
  {
   "key": "24",
   "num": 24,
   "den": 1
  },
  {
   "key": "25",
   "num": 25,
   "den": 1
  },
  {
   "key": "29.97",
   "num": 30000,
   "den": 1001
  },
  {
   "key": "30",
   "num": 30,
   "den": 1
  },
  {
   "key": "47.952",
   "num": 48000,
   "den": 1001
  },
  {
   "key": "48",
   "num": 48,
   "den": 1
  },
  {
   "key": "50",
   "num": 50,
   "den": 1
  },
  {
   "key": "59.94",
   "num": 60000,
   "den": 1001
  },
  {
   "key": "60",
   "num": 60,
   "den": 1
  },
  {
   "key": "95.904",
   "num": 96000,
   "den": 1001
  },
  {
   "key": "100",
   "num": 100,
   "den": 1
  },
  {
   "key": "119.88",
   "num": 120000,
   "den": 1001
  },
  {
   "key": "120",
   "num": 120,
   "den": 1
  }
 ],
 "fps_modes": [
  "auto",
  "source"
 ],
 "fps_groups": [
  {
   "key": "common",
   "keys": [
    "24",
    "25",
    "30",
    "60"
   ]
  },
  {
   "key": "cine",
   "keys": [
    "23.976",
    "29.97",
    "47.952",
    "48",
    "50",
    "59.94"
   ]
  },
  {
   "key": "hfr",
   "keys": [
    "95.904",
    "100",
    "119.88",
    "120"
   ]
  },
  {
   "key": "low",
   "keys": [
    "12",
    "15",
    "20"
   ]
  }
 ],
 "fps_range": [
  1,
  240
 ],
 "fps_source_max": 120,
 "drop_frame": [
  [
   30000,
   1001
  ],
  [
   60000,
   1001
  ]
 ],
 "h264_l52": [
  2073600,
  36864
 ],
 "res": [
  {
   "key": "720p",
   "short": 720,
   "label": "720p 高清"
  },
  {
   "key": "1080p",
   "short": 1080,
   "label": "1080p 全高清"
  },
  {
   "key": "1440p",
   "short": 1440,
   "label": "1440p（2K）"
  },
  {
   "key": "2160p",
   "short": 2160,
   "label": "2160p（4K）"
  }
 ],
 "default_res": "1080p",
 "codecs": [
  "h264",
  "hevc"
 ],
 "hdr": [
  "sdr",
  "hlg",
  "pq"
 ],
 "quality": [
  "standard",
  "high",
  "max"
 ],
 "rate_modes": [
  "auto",
  "quality",
  "bitrate"
 ],
 "outputs": [
  "per_platform",
  "single"
 ],
 "conform": [
  "auto",
  "off",
  "all"
 ],
 "lut_scopes": [
  "log",
  "all"
 ],
 "mbps_range": [
  0.2,
  400.0
 ],
 "yt_sdr": {
  "720": [
   5.0,
   7.5
  ],
  "1080": [
   8.0,
   12.0
  ],
  "1440": [
   16.0,
   24.0
  ],
  "2160": [
   45.0,
   68.0
  ]
 },
 "yt_hdr": {
  "720": [
   6.5,
   9.5
  ],
  "1080": [
   10.0,
   15.0
  ],
  "1440": [
   20.0,
   30.0
  ],
  "2160": [
   56.0,
   85.0
  ]
 },
 "cap_factor": 1.5,
 "buf_factor": 2.0,
 "platforms": {
  "tiktok": {
   "label": "TikTok",
   "aspect": "9:16",
   "max_res": 1080,
   "vertical_max_res": null,
   "codecs": [
    "h264"
   ],
   "hdr": [],
   "cap_mbps": null,
   "fps_min": 23,
   "fps_max": 60,
   "audio_kbps": 192,
   "note": "1080×1920·23～60 帧·H.264（推荐）；码率官方没给，按 YouTube 1080p 推荐值【推断】",
   "src": "https://developers.tiktok.com/doc/content-posting-api-media-transfer-guide",
   "fps_src": "https://developers.tiktok.com/doc/content-posting-api-media-transfer-guide",
   "fps_inferred": false,
   "fps_play": null
  },
  "instagram": {
   "label": "Instagram",
   "aspect": "9:16",
   "max_res": 1080,
   "vertical_max_res": null,
   "codecs": [
    "h264",
    "hevc"
   ],
   "hdr": [],
   "cap_mbps": 25.0,
   "fps_min": 23,
   "fps_max": 60,
   "audio_kbps": 192,
   "note": "H.264/HEVC 4:2:0·closed GOP·≤25Mbps·宽 ≤1920·moov 在前·无 edit list",
   "src": "https://developers.facebook.com/docs/instagram-platform/instagram-graph-api/reference/ig-user/media",
   "fps_src": "https://developers.facebook.com/docs/instagram-platform/instagram-graph-api/reference/ig-user/media",
   "fps_inferred": false,
   "fps_play": null
  },
  "facebook": {
   "label": "Facebook",
   "aspect": "9:16",
   "max_res": 1080,
   "vertical_max_res": null,
   "codecs": [
    "h264",
    "hevc"
   ],
   "hdr": [],
   "cap_mbps": null,
   "fps_min": 24,
   "fps_max": 60,
   "audio_kbps": 192,
   "note": "Reels 1080×1920·24～60 固定帧率·AAC-LC 48kHz ≥128k；码率官方没给【推断】",
   "src": "https://developers.facebook.com/documentation/video-api/guides/reels-publishing",
   "fps_src": "https://developers.facebook.com/documentation/video-api/guides/reels-publishing",
   "fps_inferred": false,
   "fps_play": null
  },
  "threads": {
   "label": "Threads",
   "aspect": "9:16",
   "max_res": 1080,
   "vertical_max_res": null,
   "codecs": [
    "h264",
    "hevc"
   ],
   "hdr": [],
   "cap_mbps": 100.0,
   "fps_min": 23,
   "fps_max": 60,
   "audio_kbps": 192,
   "note": "同 Instagram·≤100Mbps·≤5 分钟·≤1GB",
   "src": "https://developers.facebook.com/docs/threads/overview",
   "fps_src": "https://developers.facebook.com/docs/threads/overview",
   "fps_inferred": false,
   "fps_play": null
  },
  "douyin": {
   "label": "抖音",
   "aspect": "9:16",
   "max_res": 2160,
   "vertical_max_res": null,
   "codecs": [
    "h264",
    "hevc"
   ],
   "hdr": [
    "hlg",
    "pq"
   ],
   "cap_mbps": null,
   "fps_min": 23,
   "fps_max": 60,
   "audio_kbps": 192,
   "note": "竖版 1080×1920；高质量素材可上 2160×3840·2K/4K 可 60 帧；App 自动识别 HDR",
   "src": "https://lf-fe-creator.douyinstatic.com/obj/douyn-creator-scm-cdn/douyin-creator-content-new/micro/static/js/async/6714.1b5322e6.js",
   "fps_src": "https://creator.douyin.com/creator-micro/content/quality_statement",
   "fps_inferred": true,
   "fps_play": [
    1440,
    30
   ]
  },
  "xiaohongshu": {
   "label": "小红书",
   "aspect": "9:16",
   "max_res": 2160,
   "vertical_max_res": null,
   "codecs": [
    "h264"
   ],
   "hdr": [],
   "cap_mbps": null,
   "fps_min": 23,
   "fps_max": 60,
   "audio_kbps": 192,
   "note": "≥1080P·网页端可传 4K；编码/码率官方未写【推断 H.264】",
   "src": "https://fe-static.xhscdn.com/formula-static/ugc/public/resource/js/project-publish-vue.8c29a95f.js",
   "fps_src": "",
   "fps_inferred": true,
   "fps_play": null
  },
  "wechat_mp": {
   "label": "微信公众号",
   "aspect": "16:9",
   "max_res": 1080,
   "vertical_max_res": null,
   "codecs": [
    "h264"
   ],
   "hdr": [],
   "cap_mbps": null,
   "fps_min": 23,
   "fps_max": 60,
   "audio_kbps": 192,
   "note": "素材库视频最高 1080p",
   "src": "https://kf.qq.com/faq/1612213uum2I161221aU3yeq.html",
   "fps_src": "",
   "fps_inferred": true,
   "fps_play": null
  },
  "moments": {
   "label": "朋友圈",
   "aspect": "9:16",
   "max_res": 1080,
   "vertical_max_res": null,
   "codecs": [
    "h264"
   ],
   "hdr": [],
   "cap_mbps": null,
   "fps_min": 23,
   "fps_max": 60,
   "audio_kbps": 192,
   "note": "个人朋友圈没有官方规格，按通用 1080p H.264【推断】",
   "src": "",
   "fps_src": "",
   "fps_inferred": true,
   "fps_play": null
  },
  "youtube": {
   "label": "YouTube",
   "aspect": "16:9",
   "max_res": 2160,
   "vertical_max_res": 1080,
   "codecs": [
    "h264",
    "hevc"
   ],
   "hdr": [
    "hlg",
    "pq"
   ],
   "cap_mbps": null,
   "fps_min": 1,
   "fps_max": 60,
   "audio_kbps": 384,
   "note": "H.264 High·2 个 B 帧·closed GOP·BT.709·faststart；HDR = PQ/HLG + BT.2020 10bit（10bit SDR 会被转成 8bit）；Shorts 最高 1080p",
   "src": "https://support.google.com/youtube/answer/1722171",
   "fps_src": "https://support.google.com/youtube/answer/6124459",
   "fps_inferred": true,
   "fps_play": null
  },
  "wechat_channels": {
   "label": "视频号",
   "aspect": "9:16",
   "max_res": 1080,
   "vertical_max_res": null,
   "codecs": [
    "h264"
   ],
   "hdr": [],
   "cap_mbps": 10.0,
   "fps_min": 23,
   "fps_max": 60,
   "audio_kbps": 192,
   "note": "MP4/H.264·≤60 帧（建议 30）·≤10Mbps（建议 6～8）·不支持 HDR",
   "src": "https://res.wx.qq.com/t/wx_fed/finder/helper/finder-helper-web/res/static/js/chunk-common.7dbff146.js",
   "fps_src": "https://res.wx.qq.com/t/wx_fed/finder/helper/finder-helper-web/res/static/js/chunk-common.7dbff146.js",
   "fps_inferred": true,
   "fps_play": null
  },
  "bilibili": {
   "label": "B站",
   "aspect": "16:9",
   "max_res": 2160,
   "vertical_max_res": null,
   "codecs": [
    "h264",
    "hevc"
   ],
   "hdr": [],
   "cap_mbps": 60.0,
   "fps_min": 23,
   "fps_max": 120,
   "audio_kbps": 192,
   "note": "开放平台「文件上传预处理」：分辨率 ≤4096×2160、峰值码率 ≤60Mbps、帧率 ≤120fps、关键帧间隔 ≤10 秒、≤4GB·<5 小时；编码 / HDR 没写：按 H.264/HEVC SDR【推断】",
   "src": "https://open.bilibili.com/doc/4/0c532c6a-e6fb-0aff-8021-905ae2409095",
   "fps_src": "https://open.bilibili.com/doc/4/0c532c6a-e6fb-0aff-8021-905ae2409095",
   "fps_inferred": true,
   "fps_play": null
  },
  "kuaishou": {
   "label": "快手",
   "aspect": "9:16",
   "max_res": 1080,
   "vertical_max_res": null,
   "codecs": [
    "h264"
   ],
   "hdr": [],
   "cap_mbps": null,
   "fps_min": 23,
   "fps_max": 60,
   "audio_kbps": 192,
   "note": "官方没写格式 / 时长 / 大小：按竖版 1080×1920 MP4/H.264【推断】",
   "src": "https://open.kuaishou.com/platform/openApi?group=GROUP_OPEN_PLATFORM&menu=20",
   "fps_src": "https://www.kuaishou.com/help/feedback/4000?categoryId=hot",
   "fps_inferred": true,
   "fps_play": null
  },
  "wecom_moments": {
   "label": "企业微信客户朋友圈",
   "aspect": "9:16",
   "max_res": 720,
   "vertical_max_res": null,
   "codecs": [
    "h264"
   ],
   "hdr": [],
   "cap_mbps": 2.0,
   "fps_min": 23,
   "fps_max": 30,
   "audio_kbps": 128,
   "note": "视频 ≤30 秒·≤10MB·MP4：按 30 秒装进 10MB 反推码率封顶 2Mbps、720p【推断】",
   "src": "https://developer.work.weixin.qq.com/document/path/95094",
   "fps_src": "",
   "fps_inferred": true,
   "fps_play": null
  },
  "_default": {
   "label": "通用",
   "aspect": "9:16",
   "max_res": 2160,
   "vertical_max_res": null,
   "codecs": [
    "h264",
    "hevc"
   ],
   "hdr": [
    "hlg",
    "pq"
   ],
   "cap_mbps": null,
   "fps_min": 1,
   "fps_max": 240,
   "audio_kbps": 192,
   "note": "没选平台：按 YouTube 推荐值",
   "src": "https://support.google.com/youtube/answer/1722171",
   "fps_src": "",
   "fps_inferred": false,
   "fps_play": null
  }
 }
} as const;
