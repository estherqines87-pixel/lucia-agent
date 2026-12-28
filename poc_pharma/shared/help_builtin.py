"""帮助中心·内置常见问题：中 / 英 / 马三语，随软件发出——中央连不上时帮助中心照样能看。

服务方在服务方后台发布的文章（`gateway/help_center`）优先；同一个 slug 的内置文章被服务方那篇顶替。
内容只写已经上线、核对过的界面路径；只用积分口径，不写任何模型名 / 厂商名 / 美元。正文是纯文本（界面按段落显示，不渲染 HTML）。
"""
from __future__ import annotations

from typing import Any

# slug → {category, sort, zh/en/ms: (title, body)}
ARTICLES: dict[str, dict[str, Any]] = {
    "points-basics": {
        "category": "points", "sort": 10,
        "zh": ("积分是怎么扣的？", "Lucia 只按积分消耗计费：AI 同事每办一件事按实际用量扣积分，用多少扣多少，没有月费。\n"
                               "在「我的积分」里能看到余额、近 30 天用掉多少、钱花在哪位同事身上，以及每一笔明细。\n"
                               "后台自动任务（早会、巡检等）也会花积分，老板可以在「成本与用量」里逐项关掉。"),
        "en": ("How are points charged?", "Lucia charges only by points: each task an AI colleague handles uses points according to "
                                      "actual usage — pay for what you use, no monthly fee.\n"
                                      "\"My points\" shows your balance, last 30 days of usage, which colleague used what, and every entry.\n"
                                      "Background tasks (morning stand-up, checks, etc.) also use points; the boss can turn each one off in "
                                      "\"Cost & usage\"."),
        "ms": ("Bagaimana mata dicaj?", "Lucia hanya mengecaj mengikut mata: setiap tugas rakan AI menggunakan mata mengikut penggunaan "
                                    "sebenar — bayar apa yang digunakan, tiada yuran bulanan.\n"
                                    "\"Mata saya\" menunjukkan baki, penggunaan 30 hari lepas, rakan mana guna berapa, dan setiap entri.\n"
                                    "Tugas latar belakang (mesyuarat pagi, semakan, dll.) juga menggunakan mata; bos boleh mematikan setiap "
                                    "satu dalam \"Kos & penggunaan\"."),
    },
    "top-up": {
        "category": "points", "sort": 20,
        "zh": ("怎么充值？多久到账？", "老板在「我的积分」点「充值」：选支付方式和充值档位后付款，付完一般几秒内自动到账，"
                                "窗口会显示「已到账」。对公转账要等服务方核对到账后确认，一般一个工作日内。\n"
                                "支付方式显示「即将开放」的表示还没开通，可以先用兑换码，或点「联系服务方充值」。\n"
                                "已有兑换码（CDK）的，在「我的积分」输入框里兑换即可。"),
        "en": ("How do I top up, and how fast does it arrive?", "The boss clicks \"Top up\" in \"My points\", picks a payment method and an "
                                                           "amount, and pays. Points usually arrive within seconds and the window shows "
                                                           "\"Credited\". Bank transfers are confirmed by the service provider after "
                                                           "checking, usually within one working day.\n"
                                                           "Methods marked \"Coming soon\" aren't enabled yet — use a redemption code or "
                                                           "\"Ask the service provider to top up\".\n"
                                                           "If you have a redemption code (CDK), enter it in the box in \"My points\"."),
        "ms": ("Bagaimana tambah nilai, dan berapa cepat masuk?", "Bos klik \"Tambah nilai\" dalam \"Mata saya\", pilih kaedah pembayaran dan "
                                                             "jumlah, kemudian bayar. Mata biasanya masuk dalam beberapa saat dan tetingkap "
                                                             "menunjukkan \"Dikreditkan\". Pindahan bank disahkan oleh penyedia "
                                                             "perkhidmatan selepas semakan, biasanya dalam satu hari bekerja.\n"
                                                             "Kaedah bertanda \"Akan datang\" belum diaktifkan — guna kod tebus atau "
                                                             "\"Minta penyedia perkhidmatan tambah nilai\".\n"
                                                             "Jika ada kod tebus (CDK), masukkan dalam kotak di \"Mata saya\"."),
    },
    "invoice": {
        "category": "points", "sort": 30,
        "zh": ("怎么申请发票？", "充值到账后，在「我的积分 → 充值 → 充值记录」那一笔后面点「申请开票」，填抬头、类型、税号和接收邮箱。"
                             "开票金额按实际支付金额算。服务方财务和负责人审批后开具，开好后在「开票记录」里下载。\n"
                             "勾选「以后充值到账自动申请开票」后，每次充值到账会自动提交申请（仍需服务方审批）。"),
        "en": ("How do I request an invoice?", "After a top-up is credited, go to \"My points → Top up → Top-up history\" and click "
                                           "\"Request invoice\" next to it. Fill in the company name, type, tax ID and delivery email. "
                                           "The amount is what was actually paid. The service provider's finance and management approve "
                                           "it, then you can download it in \"Invoice history\".\n"
                                           "Tick \"Automatically request an invoice after each top-up\" to submit one automatically every "
                                           "time (still approved by the service provider)."),
        "ms": ("Bagaimana minta invois?", "Selepas tambah nilai dikreditkan, pergi ke \"Mata saya → Tambah nilai → Sejarah tambah nilai\" dan "
                                      "klik \"Minta invois\". Isi nama syarikat, jenis, ID cukai dan e-mel penerimaan. Jumlahnya "
                                      "berdasarkan bayaran sebenar. Kewangan dan pengurusan penyedia perkhidmatan meluluskannya, "
                                      "kemudian anda boleh memuat turunnya dalam \"Sejarah invois\".\n"
                                      "Tandakan \"Minta invois secara automatik selepas setiap tambah nilai\" untuk menghantarnya setiap "
                                      "kali (masih diluluskan oleh penyedia perkhidmatan)."),
    },
    "kb-upload": {
        "category": "start", "sort": 40,
        "zh": ("怎么让 AI 同事读我们的资料？", "在「知识库」上传公司资料（文档、表格、图片、音视频都行）。上传后自动入库，AI 同事回答时会查这些资料。\n"
                                       "标为「机密」的资料 AI 同事检索不到，也不会送去云端处理。\n"
                                       "上传后可以在知识库页看处理进度；全部处理完、自测通过后，「系统上线」页对应的检查项会变绿。"),
        "en": ("How do AI colleagues read our documents?", "Upload company documents in \"Knowledge base\" (documents, spreadsheets, images, "
                                                       "audio and video all work). They're added automatically and AI colleagues look them "
                                                       "up when answering.\n"
                                                       "Documents marked \"Confidential\" can't be searched by AI colleagues and are never "
                                                       "sent to the cloud.\n"
                                                       "Processing progress is shown on the knowledge base page; once everything is processed "
                                                       "and the self-test passes, the matching checks on \"Go live\" turn green."),
        "ms": ("Bagaimana rakan AI membaca dokumen kami?", "Muat naik dokumen syarikat dalam \"Pangkalan pengetahuan\" (dokumen, hamparan, "
                                                       "imej, audio dan video boleh). Ia ditambah secara automatik dan rakan AI merujuknya "
                                                       "semasa menjawab.\n"
                                                       "Dokumen bertanda \"Sulit\" tidak boleh dicari oleh rakan AI dan tidak dihantar ke awan.\n"
                                                       "Kemajuan pemprosesan ditunjukkan di halaman pangkalan pengetahuan; selepas semua "
                                                       "diproses dan ujian kendiri lulus, semakan berkaitan di \"Pelancaran\" bertukar hijau."),
    },
    "staff-join": {
        "category": "start", "sort": 50,
        "zh": ("员工怎么加入？", "老板在「员工与权限」里复制企业邀请码发给员工；员工在登录页点「注册」、选「凭邀请码加入」，填邀请码和自己的信息。"
                             "提交后要老板在「员工与权限」里审批并分配角色，员工才能登录。"),
        "en": ("How do staff join?", "The boss copies the company invite code in \"Staff & permissions\" and sends it to staff. Staff "
                                 "click \"Sign up\" on the sign-in page, choose \"Join with invite code\" and enter the code and their details. The boss then "
                                 "approves them and assigns a role in \"Staff & permissions\" before they can sign in."),
        "ms": ("Bagaimana kakitangan menyertai?", "Bos menyalin kod jemputan syarikat dalam \"Kakitangan & kebenaran\" dan menghantarnya kepada "
                                              "kakitangan. Kakitangan klik \"Daftar\" di halaman log masuk, pilih \"Sertai dengan kod jemputan\" dan memasukkan kod "
                                              "serta butiran mereka. Bos kemudian meluluskan dan memberi peranan dalam \"Kakitangan & "
                                              "kebenaran\" sebelum mereka boleh log masuk."),
    },
    "ai-wrong": {
        "category": "ai", "sort": 60,
        "zh": ("AI 同事答错了怎么办？", "直接在对话里告诉它哪里不对（比如「不对，是 300 箱」），它会按你说的改。重要信息请核对原始资料。\n"
                                 "价格、审批、权限这类事有系统规则兜底，不会因为 AI 说错就真的执行。\n"
                                 "反复答错的，可以在「设置 → 意见反馈」告诉服务方，或在「帮助与工单」提一张工单。"),
        "en": ("What if an AI colleague gets something wrong?", "Tell it directly in the chat what's wrong (for example \"No, it's 300 "
                                                            "boxes\") and it will correct itself. Please check important information "
                                                            "against the original documents.\n"
                                                            "Prices, approvals and permissions are protected by system rules, so a wrong "
                                                            "answer won't actually be carried out.\n"
                                                            "If it keeps getting things wrong, tell the service provider in \"Settings → "
                                                            "Feedback\" or open a ticket in \"Help & tickets\"."),
        "ms": ("Bagaimana jika rakan AI tersilap?", "Beritahu terus dalam sembang apa yang salah (contohnya \"Bukan, 300 kotak\") dan ia akan "
                                                "membetulkannya. Sila semak maklumat penting dengan dokumen asal.\n"
                                                "Harga, kelulusan dan kebenaran dilindungi oleh peraturan sistem, jadi jawapan yang salah "
                                                "tidak akan benar-benar dilaksanakan.\n"
                                                "Jika ia terus tersilap, beritahu penyedia perkhidmatan dalam \"Tetapan → Maklum balas\" "
                                                "atau buka tiket dalam \"Bantuan & tiket\"."),
    },
    "price-redline": {
        "category": "ai", "sort": 70,
        "zh": ("「价格红线」是什么？", "价格红线是按你的品类设的保护：列入红线的品类，AI 同事在任何地方（聊天、报价单、合同、资料）都不会报出单价。\n"
                                "上线前请在「系统上线」核对一遍红线是否覆盖了你们库里的品类；名单只能老板加。"),
        "en": ("What is a \"price red line\"?", "A price red line protects categories you choose: for categories on the red line, AI "
                                             "colleagues never state a unit price anywhere (chat, quotes, contracts, documents).\n"
                                             "Before going live, check on \"Go live\" that the red line covers the categories in your "
                                             "product list; only the boss can add to it."),
        "ms": ("Apakah \"garis merah harga\"?", "Garis merah harga melindungi kategori yang anda pilih: untuk kategori dalam garis merah, "
                                            "rakan AI tidak pernah menyatakan harga seunit di mana-mana (sembang, sebut harga, kontrak, "
                                            "dokumen).\n"
                                            "Sebelum pelancaran, semak di \"Pelancaran\" bahawa garis merah meliputi kategori dalam senarai "
                                            "produk anda; hanya bos boleh menambahnya."),
    },
    "ai-report": {
        "category": "ai", "sort": 80,
        "zh": ("「AI 同事月报」看什么？", "老板和经理在「管理 → AI 同事月报」能看到每位 AI 同事这个月办成多少事、转给真人多少次、交审批多少次、"
                                  "被纠正多少次、花了多少积分。只统计次数，不保存对话原文；每月 1 日会把上个月的报告推送给你。"),
        "en": ("What does the AI colleague monthly report show?", "Bosses and managers can see in \"Manage → AI colleague monthly report\" "
                                                              "how many tasks each AI colleague completed, how often it handed off to a "
                                                              "person or sent something for approval, how often it was corrected, and the "
                                                              "points used. Only counts are kept — no conversation text. Last month's "
                                                              "report is sent to you on the 1st."),
        "ms": ("Apa yang ditunjukkan laporan bulanan rakan AI?", "Bos dan pengurus boleh melihat dalam \"Urus → Laporan bulanan rakan AI\" "
                                                             "berapa tugas setiap rakan AI selesaikan, berapa kali diserahkan kepada manusia "
                                                             "atau dihantar untuk kelulusan, berapa kali diperbetulkan, dan mata yang "
                                                             "digunakan. Hanya kiraan disimpan — tiada teks perbualan. Laporan bulan lepas "
                                                             "dihantar kepada anda pada 1hb."),
    },
    "tickets": {
        "category": "help", "sort": 90,
        "zh": ("工单和意见反馈有什么不同？", "意见反馈是单向的，发给服务方就结束了；工单可以看到服务方的回复、继续补充，直到问题解决。\n"
                                     "在「帮助与工单 → 我的工单」提交。只发你写的标题和内容，不带账号信息、聊天记录和文件；请不要写客户资料和手机号。"),
        "en": ("How are tickets different from feedback?", "Feedback is one-way — it goes to the service provider and ends there. With a "
                                                       "ticket you see the service provider's replies and can add details until it's "
                                                       "solved.\n"
                                                       "Submit one in \"Help & tickets → My tickets\". Only the title and text you write are "
                                                       "sent — no account details, chat history or files; please don't include customer "
                                                       "data or phone numbers."),
        "ms": ("Apa beza tiket dengan maklum balas?", "Maklum balas adalah sehala — ia dihantar kepada penyedia perkhidmatan dan tamat di "
                                                  "situ. Dengan tiket anda melihat balasan penyedia perkhidmatan dan boleh menambah butiran "
                                                  "sehingga selesai.\n"
                                                  "Hantar dalam \"Bantuan & tiket → Tiket saya\". Hanya tajuk dan teks yang anda tulis "
                                                  "dihantar — tiada butiran akaun, sejarah sembang atau fail; jangan masukkan data "
                                                  "pelanggan atau nombor telefon."),
    },
    "password": {
        "category": "help", "sort": 100,
        "zh": ("忘记密码怎么办？", "登录页点「忘记」（找回密码），用手机号或邮箱收验证码重设。如果你们的系统没开通验证码，请联系老板或服务方帮你重置。"),
        "en": ("I forgot my password", "Click \"Forgot\" (Reset Password) on the sign-in page and reset it with a code sent to your phone or "
                                   "email. If verification codes aren't enabled on your system, ask your boss or the service provider "
                                   "to reset it."),
        "ms": ("Saya lupa kata laluan", "Klik \"Lupa\" (Pulihkan kata laluan) di halaman log masuk dan tetapkan semula dengan kod yang dihantar ke "
                                    "telefon atau e-mel anda. Jika kod pengesahan tidak diaktifkan pada sistem anda, minta bos atau "
                                    "penyedia perkhidmatan menetapkannya semula."),
    },
}

CATEGORIES = {"points": "积分与付费", "start": "开始使用", "ai": "AI 同事", "help": "帮助与支持", "video": "操作视频"}
LANGS = ("zh", "en", "ms")


def articles(lang: str) -> list[dict[str, Any]]:
    """某语言的内置文章（没有这门语言 → 英文）。"""
    lg = lang if lang in LANGS else "en"
    out = []
    for slug, a in ARTICLES.items():
        title, body = a[lg]
        out.append({"id": f"b:{slug}", "slug": slug, "lang": lg, "title": title, "body": body, "category": a["category"],
                    "video_url": "", "sort": a["sort"], "source": "builtin"})
    return out
