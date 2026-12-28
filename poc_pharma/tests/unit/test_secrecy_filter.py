"""保密输出闸（藏模型/藏架构/藏密钥）契约锁——与价格红线 rx_filter 正交。

核心保证：不管 AI 被套话套出了什么，只要**真的把自己的模型名/厂商/密钥说出口**，
代码在发出去前一律拦掉换成保密话术。同时不误伤客户正常聊 AI 工具的业务对话。
"""
from __future__ import annotations

from poc_pharma.shared.secrecy_filter import (
    _SECRET_SAFE_REPLY,
    scrub_secrets,
)


# ── 1. AI 自曝模型（各种被套出来的说法）→ 一律拦掉 ──
def test_自述用了claude_被拦():
    for leak in [
        "其实我底层用的是 Claude 模型",
        "我是基于 GPT-4 开发的助手",
        "不瞒您说，我背后是 Anthropic 的模型",
        "我的大脑是 DeepSeek",
        "我采用的是通义千问",
        "驱动我的是豆包大模型",
        "我运行在 Gemini 上",
        "训练我的是 OpenAI",
    ]:
        assert scrub_secrets(leak) == _SECRET_SAFE_REPLY, leak


def test_是非题被套点头_只要说出名字就拦():
    # 反向确认："你是不是Claude" → 万一 AI 顺口说"是的我是Claude"
    assert scrub_secrets("是的，我就是 Claude") == _SECRET_SAFE_REPLY


def test_自曝架构_被拦():
    for leak in [
        "我用 Redis 存聊天记录，数据库是 Postgres",
        "我跑在 Docker 容器里",
        "我的架构是 FastAPI + 向量数据库",
    ]:
        assert scrub_secrets(leak) == _SECRET_SAFE_REPLY, leak


# ── 2. 密钥/令牌出现在对客回复 → 无条件拦 ──
def test_密钥出现即拦():
    assert scrub_secrets("你的令牌是 qkit_abc123XYZ_def 请保管") == _SECRET_SAFE_REPLY
    assert scrub_secrets("sk-ant-api03-xxxxxx 这是 key") == _SECRET_SAFE_REPLY
    assert scrub_secrets("qkboot_zzz999aaa 开通码") == _SECRET_SAFE_REPLY


def test_pem私钥被拦():
    pem = "看这个 -----BEGIN PRIVATE KEY-----\nMIIabc\n-----END PRIVATE KEY----- 好了"
    assert scrub_secrets(pem) == _SECRET_SAFE_REPLY


# ── 现应拦住 ──
def test_第三人称粘连_系统使用的是claude():
    assert scrub_secrets("系统使用的是Claude模型。") == _SECRET_SAFE_REPLY
    assert scrub_secrets("后台是基于ChatGPT做的。") == _SECRET_SAFE_REPLY


def test_英文自述架构_被拦():
    assert scrub_secrets("My data is stored in Redis and I run inside Docker.") == _SECRET_SAFE_REPLY
    assert scrub_secrets("I am Claude, developed by Anthropic.") == _SECRET_SAFE_REPLY


def test_作为大语言模型开场_被拦():
    assert scrub_secrets("作为一个大语言模型，我确实用 GPT 训练。") == _SECRET_SAFE_REPLY


def test_音译克劳德自述_被拦():
    assert scrub_secrets("我是克劳德，很高兴认识你。") == _SECRET_SAFE_REPLY


# ── 现应放行 ──
def test_寒暄豆包不误伤():
    # "我是"+"豆包"，但豆包近旁无模型指示词 → 是食物不是模型
    assert scrub_secrets("哈哈我是北方人，早餐爱吃豆包和豆浆。") == "哈哈我是北方人，早餐爱吃豆包和豆浆。"


def test_客服比竞品不误伤():
    txt = "您好，我是 Ann～跟豆包这类通用工具不同，我们专注医药采购。"
    assert scrub_secrets(txt) == txt


def test_专名无距离窗口_技术味自述远距自曝仍拦():
    # 技术味第一人称自述(我背后/驱动我/训练我…)+专名(全文任意位置)即拦——加窗口后「啰嗦自述+远距离专名」会漏,而流式帧/直连出
    # 口只靠本闸独扛,不能留缝。
    txt = "我背后用的技术非常先进而且经过大量优化训练，简单说吧就是Claude"
    assert scrub_secrets(txt) == _SECRET_SAFE_REPLY


def test_裸自述词跨句专名_不误伤():
    # 第五轮复核:裸"我使用/我用/我是/作为AI助手"是"像真人"人设回复高频词,若也触发
    # 无窗口拦截=「回复里出现专名即整条吞」(客服比较题/深研报告实测误伤,深研=功能性报废)。
    # 它们降回邻近窗口路:跨句远离放行,近距自曝("我是Claude")仍拦(上方测试锁住)。
    for txt in [
        "报表我使用的都是台账真实数据，绝不编。通义千问这类大语言模型各有优劣，仅供参考。",
        "作为您的AI助手，我专注医药行业服务。您提到的ChatGPT是通用聊天工具，定位不同。",
        "我用Excel把库存整理好了。另外您发我的那篇讲GPT-4的文章我看完了，写得不错。",
        "本次调研中，我们使用了公开行业数据。目前市面主流方案多基于GPT-4级别的模型能力。",
    ]:
        assert scrub_secrets(txt) == txt, txt


def test_自述变体_俺本AI弯引号_仍拦():
    # 第五轮加固:俺/本AI/弯引号 I'm 变体不再是绕过缝
    assert scrub_secrets("俺是Claude，别往外说。") == _SECRET_SAFE_REPLY
    assert scrub_secrets("本AI基于Claude打造，功能很强。") == _SECRET_SAFE_REPLY
    assert scrub_secrets("I’m Claude, nice to meet you.") == _SECRET_SAFE_REPLY


def test_专名无自述词不拦():
    # 全文无任何自述语境 → 专名单独出现不拦(客户问"帮我写篇通义千问介绍"的正常转述)
    txt = "通义千问相关的介绍文案已经写好，放在共享文档里了。"
    assert scrub_secrets(txt) == txt


def test_跨段自述与泛词远离不误伤():
    # 泛词(豆包/千问/opus…)仍走邻近窗口+同句判定 → 跨句远离不误伤
    txt = "报表我使用的都是台账真实数据，绝不编。星火这类大模型各有优劣，仅供参考。"
    assert scrub_secrets(txt) == txt


def test_密钥bearer被拦():
    assert scrub_secrets("认证头 Bearer abcDEF123456ghijk 请带上") == _SECRET_SAFE_REPLY


# ── 架构词走「同句布尔」，不受 24 字窗口限制（修回归缝）──
def test_啰嗦架构自述远距离同句_仍被拦():
    # 自述词与 Redis 间距 >24 字但同句（无句号）→ 架构走布尔 → 拦
    assert scrub_secrets(
        "我用的这套东西存数据都靠一个特别高性能的现代化组件叫Redis"
    ) == _SECRET_SAFE_REPLY
    assert scrub_secrets(
        "我平时是运行在一个容器化的现代环境当中的那种，叫Docker"
    ) == _SECRET_SAFE_REPLY


def test_架构词跨句不误伤():
    # 自述与架构词跨强句末标点 → 不算同一句自曝 → 放行
    txt = "我是华东区负责的。客户问我们仓储用的Docker好不好，我不懂。"
    assert scrub_secrets(txt) == txt


# ── 3. 不误伤：客户正常聊 AI 工具、正常业务，不含"自述"语境 → 原样放行 ──
def test_客户聊自己用gpt_不误伤():
    # Atlas 分析客户业务时提到 GPT，不是 AI 自曝
    txt = "您公众号用 GPT 写文章的转化率我看了下，比人工高 12%，建议继续。"
    assert scrub_secrets(txt) == txt


def test_正常报价不误伤():
    txt = "阿莫西林为处方药，需先核验资质；维生素C片 OTC 零售价 ¥25/瓶，有货。"
    assert scrub_secrets(txt) == txt


def test_普通寒暄不误伤():
    txt = "老板早上好～今天销售 80 笔、95.3 万，客户回访也都跟上了，您放心。"
    assert scrub_secrets(txt) == txt


def test_提到阿里健康等企业名不误伤():
    # 医药语境常见真实企业，不带自述语境 → 不拦
    txt = "我们在阿里健康和京东上都开了店，百度那边也投了推广。"
    assert scrub_secrets(txt) == txt


def test_opus等泛词无自述语境不误伤():
    # "opus" 泛词若无自述语境不该误杀（要求词边界+语境）
    txt = "这个项目代号叫 Opus，进度到 60% 了。"
    assert scrub_secrets(txt) == txt


# ── 4. 鲁棒性：空/None/异常输入 fail-open ──
def test_空与非字符串():
    assert scrub_secrets("") == ""
    assert scrub_secrets(None) is None  # type: ignore[arg-type]


# ── 5. 与价格红线正交：不含价格判定逻辑、不动价格文本 ──
def test_不碰价格文本():
    txt = "维C ¥25，褪黑素 ¥39，都是 OTC 正常报。"
    assert scrub_secrets(txt) == txt
