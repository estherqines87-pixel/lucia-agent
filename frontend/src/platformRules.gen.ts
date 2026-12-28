// GENERATED — do not edit. 来源 poc_pharma/shared/platform_rules.py（python scripts/export_platform_rules.py）
// 各平台发布要求与每帖设置：演示 / 旧后端兜底用；真实环境以 /api/content/meta 的 rules 为准（同一份）。
export const PLATFORM_RULES = {
 "platforms": [
  {
   "key": "douyin",
   "name": "抖音",
   "auto_capable": false,
   "checks": [
    {
     "type": "need_media",
     "hard": false,
     "must": "至少要有 1 张图片或 1 个视频",
     "advise": "建议至少放 1 张图片或 1 个视频",
     "vars": {}
    },
    {
     "type": "photo_max",
     "hard": true,
     "n": 35,
     "must": "图片最多 {n} 张",
     "advise": "建议图片不超过 {n} 张",
     "vars": {
      "n": 35
     },
     "cur": "photos"
    },
    {
     "type": "text_max",
     "hard": false,
     "n": 1000,
     "part": "caption",
     "count": "chars",
     "must": "正文（含标题和话题）最多 {n} 字",
     "advise": "建议正文（含标题和话题）不超过 {n} 字",
     "vars": {
      "n": 1000
     },
     "cur": "chars"
    },
    {
     "type": "video_fps",
     "hard": true,
     "n": 60,
     "must": "视频帧率最高 {n} 帧",
     "advise": "建议视频帧率不超过 {n} 帧",
     "vars": {
      "n": 60
     }
    }
   ],
   "tips": [
    "竖版 9:16 视频观看体验最好",
    "图文作品的图片建议 3:4 或 4:3，不支持 GIF"
   ],
   "options": []
  },
  {
   "key": "xiaohongshu",
   "name": "小红书",
   "auto_capable": false,
   "checks": [
    {
     "type": "text_max",
     "hard": true,
     "n": 20,
     "part": "title",
     "count": "half_ascii",
     "must": "标题最多 {n} 字",
     "advise": "建议标题不超过 {n} 字",
     "vars": {
      "n": 20
     },
     "cur": "chars"
    },
    {
     "type": "text_max",
     "hard": true,
     "n": 1000,
     "part": "body_tags",
     "count": "chars",
     "must": "正文（含话题）最多 {n} 字",
     "advise": "建议正文（含话题）不超过 {n} 字",
     "vars": {
      "n": 1000
     },
     "cur": "chars"
    },
    {
     "type": "tags_max",
     "hard": true,
     "n": 10,
     "part": "body_tags",
     "must": "话题最多 {n} 个",
     "advise": "建议话题不超过 {n} 个",
     "vars": {
      "n": 10
     },
     "cur": "count"
    },
    {
     "type": "no_mixed",
     "hard": true,
     "must": "图片和视频不能放在同一帖",
     "advise": "建议图片和视频不要放在同一帖",
     "vars": {}
    },
    {
     "type": "photo_max",
     "hard": true,
     "n": 18,
     "must": "图片最多 {n} 张",
     "advise": "建议图片不超过 {n} 张",
     "vars": {
      "n": 18
     },
     "cur": "photos"
    },
    {
     "type": "video_max",
     "hard": true,
     "n": 1,
     "must": "一帖最多 {n} 个视频",
     "advise": "建议一帖不超过 {n} 个视频",
     "vars": {
      "n": 1
     },
     "cur": "videos"
    },
    {
     "type": "video_fps",
     "hard": false,
     "n": 60,
     "must": "视频帧率最高 {n} 帧",
     "advise": "建议视频帧率不超过 {n} 帧",
     "vars": {
      "n": 60
     }
    }
   ],
   "tips": [
    "图片推荐 3:4 至 2:1、不低于 720×960，不支持 GIF",
    "只有文字时，可以在 App 里用「文字配图」生成图片"
   ],
   "options": []
  },
  {
   "key": "facebook",
   "name": "Facebook",
   "auto_capable": true,
   "checks": [
    {
     "type": "no_mixed",
     "hard": true,
     "must": "图片和视频不能放在同一帖",
     "advise": "建议图片和视频不要放在同一帖",
     "vars": {}
    },
    {
     "type": "video_max",
     "hard": true,
     "n": 1,
     "must": "一帖最多 {n} 个视频",
     "advise": "建议一帖不超过 {n} 个视频",
     "vars": {
      "n": 1
     },
     "cur": "videos"
    },
    {
     "type": "video_fps",
     "hard": true,
     "n": 60,
     "lo": 24,
     "must": "视频帧率要在 {lo}～{n} 帧之间",
     "advise": "建议视频帧率在 {lo}～{n} 帧之间",
     "vars": {
      "n": 60,
      "lo": 24
     }
    }
   ],
   "tips": [
    "竖版 3～90 秒的视频会发成 Reels（推荐 1080×1920），其它视频发成主页视频",
    "图片单张不超过 10MB，会自动转成平台支持的格式"
   ],
   "options": []
  },
  {
   "key": "instagram",
   "name": "Instagram",
   "auto_capable": true,
   "checks": [
    {
     "type": "need_media",
     "hard": true,
     "must": "至少要有 1 张图片或 1 个视频",
     "advise": "建议至少放 1 张图片或 1 个视频",
     "vars": {}
    },
    {
     "type": "media_max",
     "hard": true,
     "n": 20,
     "must": "图片和视频合计最多 {n} 个",
     "advise": "建议图片和视频合计不超过 {n} 个",
     "vars": {
      "n": 20
     },
     "cur": "count"
    },
    {
     "type": "text_max",
     "hard": true,
     "n": 2200,
     "part": "caption",
     "count": "chars",
     "must": "正文（含标题和话题）最多 {n} 字",
     "advise": "建议正文（含标题和话题）不超过 {n} 字",
     "vars": {
      "n": 2200
     },
     "cur": "chars"
    },
    {
     "type": "tags_max",
     "hard": true,
     "n": 30,
     "part": "caption",
     "must": "话题最多 {n} 个",
     "advise": "建议话题不超过 {n} 个",
     "vars": {
      "n": 30
     },
     "cur": "count"
    },
    {
     "type": "mentions_max",
     "hard": true,
     "n": 20,
     "part": "caption",
     "must": "@ 提及最多 {n} 个",
     "advise": "建议 @ 提及不超过 {n} 个",
     "vars": {
      "n": 20
     },
     "cur": "count"
    },
    {
     "type": "video_format",
     "hard": true,
     "fmt": [
      "mp4",
      "mov"
     ],
     "must": "视频格式只能是 {x}",
     "advise": "建议视频用 {x} 格式",
     "vars": {
      "x": "MP4 / MOV"
     }
    },
    {
     "type": "video_max_mb",
     "hard": true,
     "n": 300,
     "must": "视频文件最大 {n} MB",
     "advise": "建议视频文件不超过 {n} MB",
     "vars": {
      "n": 300
     }
    },
    {
     "type": "video_min_s",
     "hard": true,
     "n": 3,
     "when": "single_video",
     "must": "视频至少 {n} 秒",
     "advise": "建议视频不短于 {n} 秒",
     "vars": {
      "n": 3
     },
     "cur": "seconds"
    },
    {
     "type": "video_max_s",
     "hard": true,
     "n": 900,
     "when": "single_video",
     "must": "视频最长 {n} 分钟",
     "advise": "建议视频不超过 {n} 分钟",
     "vars": {
      "n": 15
     },
     "cur": "seconds"
    },
    {
     "type": "video_fps",
     "hard": true,
     "n": 60,
     "lo": 23,
     "must": "视频帧率要在 {lo}～{n} 帧之间",
     "advise": "建议视频帧率在 {lo}～{n} 帧之间",
     "vars": {
      "n": 60,
      "lo": 23
     }
    }
   ],
   "tips": [
    "图片会自动转成 JPEG，比例超出 4:5～1.91:1 时自动补白边",
    "多张图片或视频发成轮播，轮播里的图片按第一张的比例统一裁切",
    "单个视频发成 Reels，建议竖版 9:16"
   ],
   "options": [
    {
     "key": "share_to_feed",
     "type": "bool",
     "default": true,
     "when": "single_video",
     "label": "Reels 同时出现在主页动态",
     "help": "关掉后这条 Reels 只出现在 Reels 栏目；能不能被推荐由平台决定"
    }
   ]
  },
  {
   "key": "threads",
   "name": "Threads",
   "auto_capable": true,
   "checks": [
    {
     "type": "text_max",
     "hard": true,
     "n": 500,
     "part": "caption",
     "count": "threads",
     "must": "正文（含标题和话题）最多 {n} 字",
     "advise": "建议正文（含标题和话题）不超过 {n} 字",
     "vars": {
      "n": 500
     },
     "cur": "chars"
    },
    {
     "type": "links_max",
     "hard": true,
     "n": 5,
     "part": "caption",
     "must": "正文里的链接最多 {n} 个",
     "advise": "建议正文里的链接不超过 {n} 个",
     "vars": {
      "n": 5
     },
     "cur": "count"
    },
    {
     "type": "media_max",
     "hard": true,
     "n": 20,
     "must": "图片和视频合计最多 {n} 个",
     "advise": "建议图片和视频合计不超过 {n} 个",
     "vars": {
      "n": 20
     },
     "cur": "count"
    },
    {
     "type": "video_format",
     "hard": true,
     "fmt": [
      "mp4",
      "mov"
     ],
     "must": "视频格式只能是 {x}",
     "advise": "建议视频用 {x} 格式",
     "vars": {
      "x": "MP4 / MOV"
     }
    },
    {
     "type": "video_max_mb",
     "hard": true,
     "n": 1024,
     "must": "视频文件最大 {n} GB",
     "advise": "建议视频文件不超过 {n} GB",
     "vars": {
      "n": 1
     }
    },
    {
     "type": "video_max_s",
     "hard": true,
     "n": 300,
     "must": "视频最长 {n} 分钟",
     "advise": "建议视频不超过 {n} 分钟",
     "vars": {
      "n": 5
     },
     "cur": "seconds"
    },
    {
     "type": "video_fps",
     "hard": true,
     "n": 60,
     "lo": 23,
     "must": "视频帧率要在 {lo}～{n} 帧之间",
     "advise": "建议视频帧率在 {lo}～{n} 帧之间",
     "vars": {
      "n": 60,
      "lo": 23
     }
    }
   ],
   "tips": [
    "每帖只认第一个话题标签（#），其余的按普通文字显示",
    "图片会自动转成 JPEG 或 PNG，宽度缩放到 320～1440"
   ],
   "options": [
    {
     "key": "reply_control",
     "type": "enum",
     "default": "everyone",
     "label": "谁可以回复",
     "values": [
      {
       "v": "everyone",
       "label": "所有人"
      },
      {
       "v": "accounts_you_follow",
       "label": "你关注的账号"
      },
      {
       "v": "followers_only",
       "label": "只有粉丝"
      },
      {
       "v": "mentioned_only",
       "label": "只有提到的账号"
      }
     ]
    }
   ]
  },
  {
   "key": "tiktok",
   "name": "TikTok",
   "auto_capable": true,
   "checks": [
    {
     "type": "need_media",
     "hard": true,
     "msg": "text_only",
     "must": "至少要有 1 张图片或 1 个视频",
     "advise": "建议至少放 1 张图片或 1 个视频",
     "vars": {}
    },
    {
     "type": "no_mixed",
     "hard": true,
     "msg": "mixed",
     "must": "图片和视频不能放在同一帖",
     "advise": "建议图片和视频不要放在同一帖",
     "vars": {}
    },
    {
     "type": "video_max",
     "hard": true,
     "n": 1,
     "msg": "multi_video",
     "must": "一帖最多 {n} 个视频",
     "advise": "建议一帖不超过 {n} 个视频",
     "vars": {
      "n": 1
     },
     "cur": "videos"
    },
    {
     "type": "photo_max",
     "hard": true,
     "n": 35,
     "msg": "too_many_photos",
     "must": "图片最多 {n} 张",
     "advise": "建议图片不超过 {n} 张",
     "vars": {
      "n": 35
     },
     "cur": "photos"
    },
    {
     "type": "image_min_side",
     "hard": true,
     "n": 360,
     "when": "photo_post",
     "msg": "photo_too_small",
     "must": "图片的长和宽都要至少 {n} 像素",
     "advise": "建议图片的长和宽都不小于 {n} 像素",
     "vars": {
      "n": 360
     }
    },
    {
     "type": "no_end_card",
     "hard": true,
     "msg": "watermark",
     "must": "成片不能带片尾品牌卡",
     "advise": "建议成片不带片尾品牌卡",
     "vars": {}
    },
    {
     "type": "text_max",
     "hard": true,
     "n": 2200,
     "part": "caption",
     "count": "utf16",
     "when": "video_post",
     "msg": "video_caption_long",
     "must": "正文（含标题和话题）最多 {n} 字",
     "advise": "建议正文（含标题和话题）不超过 {n} 字",
     "vars": {
      "n": 2200
     },
     "cur": "chars"
    },
    {
     "type": "text_max",
     "hard": true,
     "n": 90,
     "part": "title",
     "count": "utf16",
     "when": "photo_post",
     "msg": "photo_title_long",
     "must": "标题最多 {n} 字",
     "advise": "建议标题不超过 {n} 字",
     "vars": {
      "n": 90
     },
     "cur": "chars"
    },
    {
     "type": "text_max",
     "hard": true,
     "n": 4000,
     "part": "body_tags",
     "count": "utf16",
     "when": "photo_post",
     "msg": "photo_caption_long",
     "must": "正文（含话题）最多 {n} 字",
     "advise": "建议正文（含话题）不超过 {n} 字",
     "vars": {
      "n": 4000
     },
     "cur": "chars"
    },
    {
     "type": "video_min_s",
     "hard": true,
     "n": 3,
     "when": "video_post",
     "msg": "too_short",
     "must": "视频至少 {n} 秒",
     "advise": "建议视频不短于 {n} 秒",
     "vars": {
      "n": 3
     },
     "cur": "seconds"
    },
    {
     "type": "video_fps",
     "hard": true,
     "n": 60,
     "lo": 23,
     "msg": "fps_range",
     "must": "视频帧率要在 {lo}～{n} 帧之间",
     "advise": "建议视频帧率在 {lo}～{n} 帧之间",
     "vars": {
      "n": 60,
      "lo": 23
     }
    }
   ],
   "tips": [
    "视频最长 10 分钟，以这个账号允许的最长时长为准",
    "图片会自动转成 JPEG，并缩到 1080×1920 以内"
   ],
   "options": []
  },
  {
   "key": "youtube",
   "name": "YouTube",
   "auto_capable": true,
   "checks": [
    {
     "type": "need_video",
     "hard": true,
     "must": "必须有 1 个视频（这个平台只发视频）",
     "advise": "建议放 1 个视频",
     "vars": {}
    },
    {
     "type": "video_max",
     "hard": true,
     "n": 1,
     "must": "一帖最多 {n} 个视频",
     "advise": "建议一帖不超过 {n} 个视频",
     "vars": {
      "n": 1
     },
     "cur": "videos"
    },
    {
     "type": "need_title",
     "hard": true,
     "must": "标题不能为空",
     "advise": "建议填写标题",
     "vars": {}
    },
    {
     "type": "text_max",
     "hard": true,
     "n": 100,
     "part": "title",
     "count": "chars",
     "must": "标题最多 {n} 字",
     "advise": "建议标题不超过 {n} 字",
     "vars": {
      "n": 100
     },
     "cur": "chars"
    },
    {
     "type": "text_max",
     "hard": true,
     "n": 5000,
     "part": "body_tags",
     "count": "utf8",
     "must": "描述（正文和话题）最多 {n} 字节（一个汉字约占 3 字节）",
     "advise": "建议描述（正文和话题）不超过 {n} 字节",
     "vars": {
      "n": 5000
     },
     "cur": "bytes"
    },
    {
     "type": "no_angle",
     "hard": true,
     "must": "标题和描述里不能有 < 或 >",
     "advise": "建议标题和描述里不用 < 或 >",
     "vars": {}
    },
    {
     "type": "tags_total",
     "hard": true,
     "n": 500,
     "must": "话题合计最多 {n} 个字符（话题之间的逗号也算）",
     "advise": "建议话题合计不超过 {n} 个字符",
     "vars": {
      "n": 500
     },
     "cur": "chars"
    },
    {
     "type": "video_max_mb",
     "hard": true,
     "n": 262144,
     "must": "视频文件最大 {n} GB",
     "advise": "建议视频文件不超过 {n} GB",
     "vars": {
      "n": 256
     }
    },
    {
     "type": "video_fps",
     "hard": false,
     "n": 60,
     "must": "视频帧率最高 {n} 帧",
     "advise": "建议视频帧率不超过 {n} 帧",
     "vars": {
      "n": 60
     }
    }
   ],
   "tips": [
    "竖版或方形、3 分钟以内的视频会被 YouTube 归为 Shorts（以 YouTube 现行规则为准；经接口上传是否一定归为 Shorts，官方没有写明）",
    "超过 15 分钟的视频，需要频道先在 YouTube 完成验证",
    "视频由本机直接上传到 YouTube，网络中断会从断点接着传，不经过服务商中心",
    "服务商所有客户共用 YouTube 每天的发布名额（太平洋时间每天 0 点重置）",
    "图片不会发到 YouTube；横版视频可以用封面图做缩略图"
   ],
   "options": [],
   "settings": [
    {
     "key": "privacy",
     "type": "enum",
     "required": true,
     "default": null,
     "label": "隐私设置",
     "help": "必须由人选择，没有默认值",
     "values": [
      {
       "v": "public",
       "label": "公开"
      },
      {
       "v": "unlisted",
       "label": "不公开（知道链接的人可以看）"
      },
      {
       "v": "private",
       "label": "私享（只有你和你邀请的人可以看）"
      }
     ]
    },
    {
     "key": "publish_at",
     "type": "datetime",
     "default": null,
     "only_if": {
      "privacy": "public"
     },
     "label": "定时公开",
     "help": "不选就是上传处理完立即公开；选了时间会先以「私享」上传，到点由 YouTube 自动公开"
    },
    {
     "key": "made_for_kids",
     "type": "yesno",
     "required": true,
     "default": null,
     "label": "是否面向儿童",
     "help": "YouTube 要求每条视频都声明是不是专为儿童制作的内容",
     "values": [
      {
       "v": "yes",
       "label": "是，面向儿童"
      },
      {
       "v": "no",
       "label": "不是面向儿童"
      }
     ]
    },
    {
     "key": "synthetic",
     "type": "yesno",
     "required": true,
     "default": null,
     "label": "AI 合成内容披露",
     "help": "含有逼真的 AI 合成或改动内容（让真人说没说过的话、改动真实事件或地点、生成看起来真实的场景）要选「含有」；只用 AI 写文案、做字幕或美化画面不用披露",
     "values": [
      {
       "v": "yes",
       "label": "含有，需要披露"
      },
      {
       "v": "no",
       "label": "不含有"
      }
     ]
    },
    {
     "key": "category",
     "type": "category",
     "default": null,
     "label": "类别",
     "help": "可不选；选项来自 YouTube，连接后显示"
    },
    {
     "key": "language",
     "type": "language",
     "default": null,
     "label": "标题和描述的语言",
     "help": "可不选；选项来自 YouTube，连接后显示"
    },
    {
     "key": "thumbnail",
     "type": "enum",
     "default": "auto",
     "label": "缩略图",
     "help": "自定义缩略图需要频道先验证手机号；Shorts 的缩略图只能在电脑版 YouTube Studio 里设置",
     "values": [
      {
       "v": "auto",
       "label": "由 YouTube 自动选"
      },
      {
       "v": "cover",
       "label": "用封面图"
      }
     ]
    },
    {
     "key": "notify",
     "type": "bool",
     "default": true,
     "label": "通知订阅者",
     "help": "一次发很多条时可以关掉，免得打扰订阅者"
    }
   ]
  },
  {
   "key": "wechat_mp",
   "name": "微信公众号",
   "auto_capable": true,
   "checks": [
    {
     "type": "need_text",
     "hard": true,
     "part": "title",
     "must": "要填写标题",
     "advise": "建议填写标题",
     "vars": {}
    },
    {
     "type": "text_max",
     "hard": true,
     "n": 32,
     "part": "title",
     "count": "chars",
     "must": "标题最多 {n} 字",
     "advise": "建议标题不超过 {n} 字",
     "vars": {
      "n": 32
     },
     "cur": "chars"
    },
    {
     "type": "photo_max",
     "hard": true,
     "n": 20,
     "must": "图片最多 {n} 张",
     "advise": "建议图片不超过 {n} 张",
     "vars": {
      "n": 20
     },
     "cur": "photos"
    },
    {
     "type": "need_media",
     "hard": true,
     "auto_only": true,
     "must": "至少要有 1 张图片或 1 个视频",
     "advise": "建议至少放 1 张图片或 1 个视频",
     "vars": {}
    },
    {
     "type": "no_mixed",
     "hard": true,
     "auto_only": true,
     "must": "图片和视频不能放在同一帖",
     "advise": "建议图片和视频不要放在同一帖",
     "vars": {}
    },
    {
     "type": "video_max",
     "hard": true,
     "n": 1,
     "auto_only": true,
     "must": "一帖最多 {n} 个视频",
     "advise": "建议一帖不超过 {n} 个视频",
     "vars": {
      "n": 1
     },
     "cur": "videos"
    },
    {
     "type": "video_format",
     "hard": true,
     "fmt": [
      "mp4"
     ],
     "auto_only": true,
     "must": "视频格式只能是 {x}",
     "advise": "建议视频用 {x} 格式",
     "vars": {
      "x": "MP4"
     }
    },
    {
     "type": "video_max_mb",
     "hard": true,
     "n": 10,
     "auto_only": true,
     "must": "视频文件最大 {n} MB",
     "advise": "建议视频文件不超过 {n} MB",
     "vars": {
      "n": 10
     }
    },
    {
     "type": "video_fps",
     "hard": false,
     "n": 60,
     "must": "视频帧率最高 {n} 帧",
     "advise": "建议视频帧率不超过 {n} 帧",
     "vars": {
      "n": 60
     }
    }
   ],
   "tips": [
    "摘要不超过 120 字，不填时默认取正文前 54 字",
    "视频要先传到素材库：1 秒～30 分钟，最高 1080p",
    "自动发布时，图片发成「图片消息」（1～20 张图配文字，第一张是封面）",
    "视频只能用「群发给全部关注者」自动发；没打开群发时，这条视频请在公众号后台手动发"
   ],
   "options": [
    {
     "key": "mass_send",
     "type": "bool",
     "default": false,
     "label": "群发给全部关注者",
     "help": "打开后会推送到关注者的消息列表（订阅号每天只能群发 1 次，服务号每位关注者每月最多收 4 条）；关闭则只发布到公众号主页、不推送。视频只能用群发方式自动发"
    }
   ]
  },
  {
   "key": "moments",
   "name": "朋友圈",
   "auto_capable": false,
   "checks": [
    {
     "type": "photo_max",
     "hard": true,
     "n": 9,
     "must": "图片最多 {n} 张",
     "advise": "建议图片不超过 {n} 张",
     "vars": {
      "n": 9
     },
     "cur": "photos"
    },
    {
     "type": "text_max",
     "hard": false,
     "n": 1500,
     "part": "caption",
     "count": "half_ascii",
     "must": "正文（含标题和话题）最多 {n} 字",
     "advise": "建议正文（含标题和话题）不超过 {n} 字",
     "vars": {
      "n": 1500
     },
     "cur": "chars"
    },
    {
     "type": "video_max_s",
     "hard": false,
     "n": 300,
     "must": "视频最长 {n} 分钟",
     "advise": "建议视频不超过 {n} 分钟",
     "vars": {
      "n": 5
     },
     "cur": "seconds"
    },
    {
     "type": "video_fps",
     "hard": false,
     "n": 60,
     "must": "视频帧率最高 {n} 帧",
     "advise": "建议视频帧率不超过 {n} 帧",
     "vars": {
      "n": 60
     }
    }
   ],
   "tips": [
    "从相册选素材包里的图片或视频，文字从 caption.txt 复制"
   ],
   "options": []
  },
  {
   "key": "bilibili",
   "name": "B站",
   "auto_capable": true,
   "checks": [
    {
     "type": "video_only",
     "hard": true,
     "must": "只能发视频，不能只发文字或图片",
     "advise": "建议发视频，这个平台以视频为主",
     "vars": {}
    },
    {
     "type": "video_max",
     "hard": true,
     "n": 1,
     "must": "一帖最多 {n} 个视频",
     "advise": "建议一帖不超过 {n} 个视频",
     "vars": {
      "n": 1
     },
     "cur": "videos"
    },
    {
     "type": "need_text",
     "hard": true,
     "part": "title",
     "must": "要填写标题",
     "advise": "建议填写标题",
     "vars": {}
    },
    {
     "type": "text_max",
     "hard": true,
     "n": 79,
     "part": "title",
     "count": "chars",
     "must": "标题最多 {n} 字",
     "advise": "建议标题不超过 {n} 字",
     "vars": {
      "n": 79
     },
     "cur": "chars"
    },
    {
     "type": "text_max",
     "hard": true,
     "n": 249,
     "part": "body",
     "count": "chars",
     "must": "正文最多 {n} 字",
     "advise": "建议正文不超过 {n} 字",
     "vars": {
      "n": 249
     },
     "cur": "chars"
    },
    {
     "type": "tags_min",
     "hard": true,
     "n": 1,
     "must": "至少要有 {n} 个话题",
     "advise": "建议至少写 {n} 个话题",
     "vars": {
      "n": 1
     },
     "cur": "count"
    },
    {
     "type": "tags_chars",
     "hard": true,
     "n": 199,
     "must": "话题合计最多 {n} 字",
     "advise": "建议话题合计不超过 {n} 字",
     "vars": {
      "n": 199
     },
     "cur": "chars"
    },
    {
     "type": "video_max_mb",
     "hard": true,
     "n": 4096,
     "must": "视频文件最大 {n} GB",
     "advise": "建议视频文件不超过 {n} GB",
     "vars": {
      "n": 4
     }
    },
    {
     "type": "video_max_s",
     "hard": true,
     "n": 18000,
     "must": "视频最长 {n} 分钟",
     "advise": "建议视频不超过 {n} 分钟",
     "vars": {
      "n": 300
     },
     "cur": "seconds"
    },
    {
     "type": "video_fps",
     "hard": true,
     "n": 120,
     "must": "视频帧率最高 {n} 帧",
     "advise": "建议视频帧率不超过 {n} 帧",
     "vars": {
      "n": 120
     }
    }
   ],
   "tips": [
    "投稿后进入 B站审核，审核通过后才对外公开",
    "B站接口没有定时发布、AI 生成声明和商业推广声明：需要时请在 B站创作中心补充",
    "非正式会员每天最多投 5 个稿件（在 B站答题转为正式会员可解除）",
    "封面用成片封面（JPG 或 PNG，至少 960×600，不超过 5MB）"
   ],
   "options": []
  },
  {
   "key": "kuaishou",
   "name": "快手",
   "auto_capable": true,
   "checks": [
    {
     "type": "video_only",
     "hard": true,
     "must": "只能发视频，不能只发文字或图片",
     "advise": "建议发视频，这个平台以视频为主",
     "vars": {}
    },
    {
     "type": "video_max",
     "hard": true,
     "n": 1,
     "must": "一帖最多 {n} 个视频",
     "advise": "建议一帖不超过 {n} 个视频",
     "vars": {
      "n": 1
     },
     "cur": "videos"
    },
    {
     "type": "need_text",
     "hard": true,
     "part": "caption",
     "must": "要写一段文字（标题、正文或话题）",
     "advise": "建议写一段文字（标题、正文或话题）",
     "vars": {}
    },
    {
     "type": "video_fps",
     "hard": false,
     "n": 60,
     "must": "视频帧率最高 {n} 帧",
     "advise": "建议视频帧率不超过 {n} 帧",
     "vars": {
      "n": 60
     }
    }
   ],
   "tips": [
    "快手官方文档没有写标题字数，也没有写视频格式、时长和大小上限：建议竖版 1080×1920 的 MP4",
    "快手说明「用户被封禁通常是因为发布非原创视频」：请只发本企业原创的内容",
    "封面用成片封面；没有封面时取视频第一帧"
   ],
   "options": []
  },
  {
   "key": "wechat_channels",
   "name": "视频号",
   "auto_capable": false,
   "checks": [
    {
     "type": "video_format",
     "hard": true,
     "fmt": [
      "mp4"
     ],
     "must": "视频格式只能是 {x}",
     "advise": "建议视频用 {x} 格式",
     "vars": {
      "x": "MP4"
     }
    },
    {
     "type": "video_max_mb",
     "hard": true,
     "n": 4096,
     "must": "视频文件最大 {n} GB",
     "advise": "建议视频文件不超过 {n} GB",
     "vars": {
      "n": 4
     }
    },
    {
     "type": "video_max_s",
     "hard": true,
     "n": 7200,
     "must": "视频最长 {n} 分钟",
     "advise": "建议视频不超过 {n} 分钟",
     "vars": {
      "n": 120
     },
     "cur": "seconds"
    },
    {
     "type": "video_fps",
     "hard": true,
     "n": 60,
     "must": "视频帧率最高 {n} 帧",
     "advise": "建议视频帧率不超过 {n} 帧",
     "vars": {
      "n": 60
     }
    }
   ],
   "tips": [
    "视频号没有给企业的发布接口：下载素材包，在视频号助手网页（channels.weixin.qq.com）或手机微信里发表",
    "建议竖版 1080×1920、30 帧、码率不超过 10Mbps；视频号不支持 HDR 视频和 GIF 图片",
    "画面比例要在 1:3 到 3:1 之间"
   ],
   "options": []
  },
  {
   "key": "wecom_moments",
   "name": "企业微信客户朋友圈",
   "auto_capable": true,
   "checks": [
    {
     "type": "no_mixed",
     "hard": true,
     "must": "图片和视频不能放在同一帖",
     "advise": "建议图片和视频不要放在同一帖",
     "vars": {}
    },
    {
     "type": "photo_max",
     "hard": true,
     "n": 9,
     "must": "图片最多 {n} 张",
     "advise": "建议图片不超过 {n} 张",
     "vars": {
      "n": 9
     },
     "cur": "photos"
    },
    {
     "type": "video_max",
     "hard": true,
     "n": 1,
     "must": "一帖最多 {n} 个视频",
     "advise": "建议一帖不超过 {n} 个视频",
     "vars": {
      "n": 1
     },
     "cur": "videos"
    },
    {
     "type": "text_max",
     "hard": true,
     "n": 2000,
     "part": "caption",
     "count": "chars",
     "must": "正文（含标题和话题）最多 {n} 字",
     "advise": "建议正文（含标题和话题）不超过 {n} 字",
     "vars": {
      "n": 2000
     },
     "cur": "chars"
    },
    {
     "type": "video_max_s",
     "hard": true,
     "n": 30,
     "must": "视频最长 {n} 秒",
     "advise": "建议视频不超过 {n} 秒",
     "vars": {
      "n": 30
     },
     "cur": "seconds"
    },
    {
     "type": "video_max_mb",
     "hard": true,
     "n": 10,
     "must": "视频文件最大 {n} MB",
     "advise": "建议视频文件不超过 {n} MB",
     "vars": {
      "n": 10
     }
    },
    {
     "type": "video_format",
     "hard": true,
     "fmt": [
      "mp4"
     ],
     "must": "视频格式只能是 {x}",
     "advise": "建议视频用 {x} 格式",
     "vars": {
      "x": "MP4"
     }
    },
    {
     "type": "video_fps",
     "hard": false,
     "n": 30,
     "must": "视频帧率最高 {n} 帧",
     "advise": "建议视频帧率不超过 {n} 帧",
     "vars": {
      "n": 30
     }
    }
   ],
   "tips": [
    "不是直接发出：企业微信把发表任务推给成员，成员在企业微信里确认后才发到客户朋友圈",
    "没指定发表成员和客户标签时，任务推给应用可见范围内的全部成员，客户朋友圈对他们的客户公开",
    "成员确认发表后，回到这里点「标记已发布」"
   ],
   "options": []
  }
 ],
 "ui": {
  "auto": "将自动发布",
  "manual": "需手动发布",
  "ok": "要求都满足",
  "todo": "{n} 项要处理",
  "todo_soft": "{n} 条建议",
  "prefix": "{p}："
 },
 "cur": {
  "chars": "现在 {d} 字",
  "count": "现在 {d} 个",
  "photos": "现在 {d} 张",
  "seconds": "现在 {d} 秒",
  "videos": "现在 {d} 个",
  "bytes": "现在 {d} 字节"
 }
} as const;
