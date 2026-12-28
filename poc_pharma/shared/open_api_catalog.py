"""开放接口的产品内说明：「设置 → 开放接口」里看的接口清单、错误码与示例。

三语（zh / en / ms）写在这里（不靠界面词典与运行时翻译——AI 不可用时也照样能看）；文案只写积分口径，不出现任何模型名、
厂商名。示例里的钥匙是占位（`lk_你的钥匙`），地址用这台服务器自己的网址。
"""
from __future__ import annotations

from typing import Any

# (方法, 路径, 需要的能力范围, {语言: 一句说明}, 计费说明键)
ENDPOINTS: list[tuple[str, str, str, dict[str, str], str]] = [
    ("GET", "/v1/me", "", {"zh": "这把钥匙是谁、能用什么、上限多少（接入调试用）",
                           "en": "Who this key acts as, what it may do and its limits (for integration testing)",
                           "ms": "Siapa kunci ini mewakili, apa yang dibenarkan dan hadnya (untuk ujian integrasi)"}, "free"),
    ("POST", "/v1/ask", "ask", {"zh": "问 AI 同事：和在对话中枢里说一样（可 async）",
                                "en": "Ask an AI colleague, same as in the chat hub (supports async)",
                                "ms": "Tanya rakan sekerja AI, sama seperti di hab perbualan (boleh async)"}, "points"),
    ("POST", "/v1/kb/search", "kb.search", {"zh": "在公司知识库里找资料（机密资料不会出现）",
                                            "en": "Search the company knowledge base (confidential files never appear)",
                                            "ms": "Cari pangkalan pengetahuan syarikat (fail sulit tidak dipaparkan)"},
     "points"),
    ("GET", "/v1/doc/types", "doc.extract", {"zh": "能识别哪些单据类型", "en": "Which document types can be recognised",
                                             "ms": "Jenis dokumen yang boleh dikenal pasti"}, "free"),
    ("POST", "/v1/doc/extract", "doc.extract", {"zh": "单据识别：照片 / 扫描件 → 字段（存成待确认单据·超 5MB 用 async）",
                                                "en": "Document recognition: photo / scan → fields (saved for review; async above 5 MB)",
                                                "ms": "Pengecaman dokumen: foto / imbasan → medan (disimpan untuk semakan; async melebihi 5 MB)"},
     "points"),
    ("POST", "/v1/translate", "translate", {"zh": "中文与英文 / 马来语互译（短文本批量，或一段长文本）",
                                            "en": "Translate between Chinese and English / Malay (short batch or one long text)",
                                            "ms": "Terjemah antara bahasa Cina dan Inggeris / Melayu (kelompok pendek atau satu teks panjang)"},
     "points"),
    ("POST", "/v1/transcribe", "transcribe", {"zh": "音视频转写（异步·资料不出这台机器）",
                                              "en": "Audio / video transcription (async; files stay on this server)",
                                              "ms": "Transkripsi audio / video (async; fail kekal di pelayan ini)"}, "compute"),
    ("POST", "/v1/content/check", "content.check", {"zh": "对外发布前检查（受管制品价格、内部用语、绝对化用语等）",
                                                    "en": "Pre-publication check (restricted-product prices, internal terms, absolute claims…)",
                                                    "ms": "Semakan sebelum terbit (harga produk terkawal, istilah dalaman, dakwaan mutlak…)"},
     "review"),
    ("POST", "/v1/approvals", "approval.create", {"zh": "建一张审批单（只能建、不能批）",
                                                  "en": "Create an approval request (create only, never approve)",
                                                  "ms": "Cipta permohonan kelulusan (cipta sahaja, tidak boleh lulus)"}, "free"),
    ("GET", "/v1/approvals/{ticket_id}", "approval.create", {"zh": "查这把钥匙建的审批单结果",
                                                             "en": "Check an approval request created by this key",
                                                             "ms": "Semak permohonan kelulusan yang dicipta oleh kunci ini"},
     "free"),
    ("POST", "/v1/price/lookup", "price.lookup", {"zh": "按产品编号查价格档（受管制品类一律不出价）",
                                                  "en": "Look up price tiers by product ID (restricted products never show a price)",
                                                  "ms": "Semak tahap harga mengikut ID produk (produk terkawal tidak dipaparkan harga)"},
     "free"),
    ("GET", "/v1/biz/state", "bizview.read", {"zh": "业务全景：一个客户 / 订单 / 项目的当前状态与依据（只读）",
                                              "en": "Business view: current state of a customer / order / project, with sources (read-only)",
                                              "ms": "Paparan perniagaan: status semasa pelanggan / pesanan / projek beserta sumber (baca sahaja)"},
     "free"),
    ("GET", "/v1/jobs/{job_id}", "", {"zh": "查异步任务的状态与结果", "en": "Check an async job's status and result",
                                      "ms": "Semak status dan hasil tugas async"}, "free"),
    ("POST", "/v1/hooks", "", {"zh": "订阅事件（任务做完 / 审批有结果 / 新询盘·给自动化平台的触发器用）",
                               "en": "Subscribe to an event (job finished / approval decided / new inquiry · for automation triggers)",
                               "ms": "Langgan acara (tugas selesai / kelulusan diputuskan / pertanyaan baharu · untuk pencetus automasi)"},
     "free"),
    ("GET", "/v1/hooks", "", {"zh": "这把钥匙的订阅列表", "en": "This key's subscriptions", "ms": "Langganan kunci ini"}, "free"),
    ("DELETE", "/v1/hooks/{hook_id}", "", {"zh": "取消订阅", "en": "Unsubscribe", "ms": "Batal langganan"}, "free"),
    ("GET", "/v1/hooks/sample", "", {"zh": "事件回调的样例（固定示例数据）", "en": "Sample event payload (fixed example data)",
                                     "ms": "Contoh muatan acara (data contoh tetap)"}, "free"),
]

BILLING: dict[str, dict[str, str]] = {
    "points": {"zh": "按实际用量扣积分", "en": "Points by actual usage", "ms": "Mata mengikut penggunaan sebenar"},
    "review": {"zh": "不扣积分；选了 AI 审查才按用量扣", "en": "No points unless AI review is requested",
               "ms": "Tiada mata kecuali semakan AI diminta"},
    "compute": {"zh": "私有化部署不扣积分", "en": "No points on private deployments",
                "ms": "Tiada mata untuk penggunaan persendirian"},
    "free": {"zh": "不扣积分", "en": "No points", "ms": "Tiada mata"},
}

ERRORS: list[tuple[int, str, dict[str, str]]] = [
    (401, "no_key / bad_key / revoked / expired", {"zh": "钥匙没带、不对、已作废或已过期", "en": "Key missing, wrong, revoked or expired",
                                                   "ms": "Kunci tiada, salah, dibatalkan atau tamat tempoh"}),
    (402, "no_points / suspended", {"zh": "积分用尽或服务暂停", "en": "Points exhausted or service suspended",
                                    "ms": "Mata habis atau perkhidmatan digantung"}),
    (403, "off / scope / forbidden / ip", {"zh": "开放接口没开、钥匙没开通这项能力、账号没有这项权限或 IP 不在白名单",
                                           "en": "Open API off, scope not granted, account lacks permission, or IP not allowed",
                                           "ms": "API Terbuka dimatikan, skop tidak diberi, akaun tiada kebenaran atau IP tidak dibenarkan"}),
    (413, "too_big / use_async", {"zh": "文件太大，或要改用异步", "en": "File too large, or use async",
                                  "ms": "Fail terlalu besar, atau guna async"}),
    (422, "bad_request / empty / bad_callback", {"zh": "参数不对", "en": "Invalid parameters", "ms": "Parameter tidak sah"}),
    (423, "locked", {"zh": "系统紧急锁定中", "en": "System in emergency lockdown", "ms": "Sistem dalam kunci kecemasan"}),
    (429, "rate_min / rate_day / queue_full / busy",
     {"zh": "超过每分钟 / 每天上限，或排队中的任务太多（看 Retry-After）",
      "en": "Per-minute / per-day limit hit, or too many queued jobs (see Retry-After)",
      "ms": "Had seminit / sehari dicapai, atau terlalu banyak tugas dalam giliran (lihat Retry-After)"}),
    (502, "not_done", {"zh": "AI 同事这次没办成", "en": "The AI colleague could not finish this time",
                       "ms": "Rakan sekerja AI tidak dapat menyelesaikannya kali ini"}),
    (503, "approval_off / biz_off / no_space", {"zh": "这项能力暂不可用，或服务器暂存空间不足",
                                                "en": "Temporarily unavailable, or the server is out of spool space",
                                                "ms": "Tidak tersedia buat sementara, atau ruang simpanan sementara pelayan tidak mencukupi"}),
]


_ASK_SAMPLE = {"zh": "帮我查一下客户 C001 最近的订单", "en": "What are the latest orders of customer C001?",
               "ms": "Apakah pesanan terkini pelanggan C001?"}
_KB_SAMPLE = {"zh": "退货政策", "en": "return policy", "ms": "polisi pemulangan"}


def examples(base: str, lang: str = "zh") -> dict[str, str]:
    b = (base or "https://YOUR-LUCIA-HOST").rstrip("/")
    lg = lang if lang in _ASK_SAMPLE else "zh"
    curl = (f"curl -X POST {b}/v1/ask \\\n  -H \"Authorization: Bearer lk_YOUR_KEY\" \\\n"
            "  -H \"Content-Type: application/json\" \\\n"
            f"  -d '{{\"message\": \"{_ASK_SAMPLE[lg]}\", \"conversation\": \"erp-1\"}}'")
    py = ("import requests\n\n"
          f"BASE = \"{b}\"\nKEY = \"lk_YOUR_KEY\"\n\n"
          f"r = requests.post(f\"{{BASE}}/v1/kb/search\", json={{\"query\": \"{_KB_SAMPLE[lg]}\"}},\n"
          "                  headers={\"Authorization\": f\"Bearer {KEY}\"}, timeout=60)\n"
          "data = r.json()\n"
          "if data.get(\"ok\"):\n    for hit in data[\"hits\"]:\n        print(hit[\"source\"], hit[\"text\"][:80])\n"
          "else:\n    print(r.status_code, data[\"error\"][\"message\"])\n")
    verify = ("import hashlib, hmac\n\n"
              "def verify(secret: str, body: bytes, header: str) -> bool:\n"
              "    parts = dict(p.split(\"=\", 1) for p in header.split(\",\"))\n"
              "    mac = hmac.new(secret.encode(), f\"{parts['t']}.\".encode() + body, hashlib.sha256).hexdigest()\n"
              "    return hmac.compare_digest(mac, parts[\"v1\"])\n")
    return {"curl": curl, "python": py, "verify_callback": verify}


def view(lang: str = "zh", base: str = "") -> dict[str, Any]:
    lg = lang if lang in ("zh", "en", "ms") else "zh"
    return {"lang": lg, "auth": "Authorization: Bearer lk_…",
            "endpoints": [{"method": m, "path": p, "scope": s, "desc": d[lg], "billing": BILLING[b][lg]}
                          for m, p, s, d, b in ENDPOINTS],
            "errors": [{"status": st, "codes": c, "desc": d[lg]} for st, c, d in ERRORS],
            "examples": examples(base, lg)}


__all__ = ["BILLING", "ENDPOINTS", "ERRORS", "examples", "view"]
