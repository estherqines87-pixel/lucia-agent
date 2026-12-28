"""受管制品类价格清洗器(单一真相)。

**为什么需要它**:承重门 `rx_filter.filter_rx_price(result, tool_results_text)` 认的是**结构化标记**
(工具返回体里的 compliance_note / is_prescription)。这在「Agent 调工具 → 工具带标记 → 出口过滤」
那条链上是对的、也是承重的,**本模块不碰它**。

但今天新增的几条链路(经验沉淀/主题页蒸馏/研究沉淀/收件箱改写)处理的是**纯自然语言文本**,
没有任何结构化标记 —— 调 `filter_rx_price(text, "")` 时 `has_rx` 恒为 False,**过滤是空转的**
(审计抓到:experience_engine 两处 + 我今天新写的一处都是这个写法,且回归测试只 grep 函数名 = 假锁)。

本模块补的是文本侧判定:**品名 + 价格同现 → 抹价格**(与 kb_tool 检索侧补标记、
topic_pages 写侧清洗同一思路,这里收敛成一份实现,避免三份本地副本各自漂移)。

边界(勿越界):
- 只做「抹价格数字」,不改判定语义、不碰 rx_filter/price_lookup/rx_categories 任何逻辑;
- 品类名单唯一来源仍是 `shared/rx_categories`(经 kb_tool._rx_product_names 取真实产品名);
- 名单取不到 → 返回原文(不误杀正常业务文本);承重门与数据层 null 仍在,本模块是防御纵深不是承重。
"""
from __future__ import annotations

import re

# 价格写法补全（只加备选分支：原有各条一字未动、判定逻辑一行没动；这一段接在 _CCY_MORE 最后，承重门第 6 条跟着认）——
# ① 中文量级与中文数字：「1.5万元」「5万美元」「3千块」「1.2亿元」「两万元」「一万二千元」「十二元」「三百块」「5毛钱」「12元5角」；
# ② 口语与缩写：「12块钱」「RM1.2k」「$12k」「$1.5m」「RM 1.5 juta」「5 ribu ringgit」「20 bucks」「12 yuan」「50 sen」「twenty dollars」；
# ③ 千分位 / 欧洲写法 / 空格分组 / 印度分组整段认：「¥1,200」「€1.500,00」「$1.500.000」「1 200 €」「₹1,20,000」「C$1,200」「CN¥1,200」；
# ④ 价格用语后面只写数字（中英马）：「单价 12」「价格：88」「报价 1200」「price 12」「unit price: 45.5」「harga 30」；
# ⑤ 全角：\d 本来就认全角数字（「１２００元」「￥８８」原来就认），这里补全角 ＄ 与全角逗号 / 点号分组。
# 取舍（防承重门把正常回复整段换掉·锁里逐条写了反例）：只写数字的只在价格用语后面算，而且数字后面跟的不能是量词 / 时间 /
# 百分号 / 日期时刻 / 加号乘号（「报价 3 份」「价格 3 档」「价格 5%」「price 3 times」「报价 11-27」「cost 1.25×」不算），
# 英马价格词要和数字隔开（「cost55」是变量名）；「块」不带「钱」时只认两位以上或带小数且后面跟「一盒 / 每 / 斜杠」、带小数或万千
# 且后面不是名词（「掰成 2 块」「电池 12 块」「两块蛋糕」「三百块砖」是数量）；光秃秃的「12K」「1.5m」「5 ribu」「1.2亿」不算
# （数量 / 长度 / 人数）；中文数字配「元」要带十百千万亿（「一元化」「三元催化」不算）、配「块」要带百千万亿；
# 「一分钱」「一毛钱」「一块钱」是习语（「一分钱都不多收」「一毛钱关系」）不算；
# 不认 INR / AED / CHF / CAD 这几个代码（医药里分别是化验值 / 除颤器 / 心衰 / 制图软件）。
# 同一段在 rx_filter / rx_scrub / shared/price_patterns 各放一份（价格红线文件不依赖别的模块·锁三份逐字相同）；rx_scrub 与主题页 /
# 对客资料守卫另把整段放在最前面——正则在同一位置先试前面的分支，原有分支认到「¥1」就停、留下「,200」，放前面才整段抹。
# 数字用原子组 (?>…)、从数字开头起认、连写的数词最多 8 个：长串数字 / 空格分组 / 数词不会让正则来回试到卡死（锁里有耗时上限）。
_FMT_N = r"(?>(?:\d{1,2}(?:,\d{2})+,\d{3}(?:\.\d+)?|\d+(?:[.,，．]\d{3})*(?:[.,．]\d+)?)(?!\d))"
_FMT_NS = r"(?<![\d.,])(?>\d{1,3}(?:[ \u00a0\u202f]\d{3}){1,6}(?:[.,]\d+)?(?!\d))"
_FMT_MAG = (r"(?:\s*(?:百万|千万|[万千亿])(?:\d+(?:\.\d+)?[千百十]?)?|[kKmM](?![A-Za-z])"
            r"|\s*(?i:mil|mn|bn|million|billion|thousand|juta|ribu|bilion)(?![A-Za-z]))")
_FMT_CP = (r"(?:(?:(?<![A-Za-z])(?:US|AU|A|SG|S|NZ|C|CA|R|MX|HK|NT))?[$＄]|(?:(?<![A-Za-z])(?:JP|CN|RMB))?[¥￥]"
           r"|[€£￡฿₫₱₩￦₹]"
           r"|(?<![A-Za-zÀ-ÖØ-öø-ɏḀ-ỿ])(?:(?i:RM|MYR|USD|EUR|CNY|RMB|AUD|SGD|GBP|THB|IDR|VND|VNĐ|KRW|JPY|HKD|TWD|NTD)"
           r"|Rp|rp|RP(?=[.\s])|Rs)\.?"
           r"|(?<![A-Za-zÀ-ÖØ-öø-ɏḀ-ỿ])(?i:PHP)\.?(?=\s*(?:\d{2}|\d{1,3}(?:[.,]\d{3})+|\d[.,]\d{2}(?![\d.]))))")
_FMT_CS = (r"(?:元钱|块钱|毛钱|角钱|分钱|元(?:\d[角毛分]钱?)?|圆(?![形柱周锥心环圈盘弧片点角满润滑桌规顶括号珠筒])"
           r"|美元|美金|欧元|澳元|澳币|马币|令吉|新加坡元|新币|新元|人民币|港币|港元|英镑|镑|日元(?!旦)|日圆(?!满)|日币|円|韩元|韩币|원"
           r"|泰铢|铢|印尼盾|越南盾|菲律宾比索|比索|披索|卢比|新台币|台币|บาท|[€$＄¥￥£￡฿₫₱₩￦₹¢]"
           r"|(?:(?i:USD|EUR|CNY|RMB|AUD|MYR|SGD|GBP|THB|IDR|VND|VNĐ|KRW|JPY|HKD|TWD|NTD|dollars?|bucks?|euros?|ringgit|yuan"
           r"|renminbi|kuai|rupees?|rupiah|baht|pesos?|yen|quid|francs?|dirhams?|riyals?|rubles?|roubles?|lira|zloty|kronor"
           r"|kroner|krona|krone|shekels?|naira|đồng|dong|đ)|cents?|sen)(?![A-Za-zÀ-ÖØ-öø-ɏḀ-ỿ]))")
_FMT_KUAI = (r"(?<![\d.])(?>\d+\.\d+|[1-9]\d+)(?!\d)\s*块(?:\d[角毛]钱?|(?=一[盒箱瓶包支袋件个片粒份套台斤桶罐条]|每|[/／]))"
             r"|(?<![\d.])(?>\d+\.\d+)(?!\d)\s*块(?=[^\w]|$|[一每左多])"
             r"|(?<![\d.])(?>\d+(?:\.\d+)?)\s*(?:百万|千万|[万千])\s*块(?=[^\w]|$|[一每左多])")
_FMT_CNA = r"(?<![零〇一二两三四五六七八九十百千万亿几])[一二两三四五六七八九十][零〇一二两三四五六七八九十百千万亿]*"
_FMT_CN = (r"(?<![零〇一二两三四五六七八九十百千万亿几])(?=[零〇一二两三四五六七八九十百千万亿]*[十百千万亿])"
           r"[一二两三四五六七八九十][零〇一二两三四五六七八九十百千万亿]*")
_FMT_CNB = (r"(?<![零〇一二两三四五六七八九十百千万亿几])(?=[零〇一二两三四五六七八九十百千万亿]*[百千万亿])"
            r"[一二两三四五六七八九十][零〇一二两三四五六七八九十百千万亿]*")
_FMT_YUAN_NOT = r"(?!旦|素|宵|首|帅|老|件|组|朝|代|史|曲|谋|凶|勋|配|胞|论|化|器|气|音)"
_FMT_EW = (r"(?:thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty|thirty|forty|fifty|sixty|seventy"
           r"|eighty|ninety|eleven|twelve|one|two|three|four|five|six|seven|eight|nine|ten|hundred|thousand|million|billion)")
_FMT_MW = (r"(?:sembilan|sepuluh|sebelas|seratus|seribu|sejuta|satu|dua|tiga|empat|lima|enam|tujuh|lapan|puluh|belas"
           r"|ratus|ribu|juta|bilion)")
_FMT_PW = (r"(?:(?:价格|价钱|价位|售价|报价|单价|定价|标价|现价|原价|特价|优惠价|促销价|活动价|会员价|成交价|折后价|折扣价"
           r"|含税价|出厂价|批发价|零售价|协议价|VIP\s*价|底价|进价|采购价|供货价|结算价|指导价|市场价|成本价|团购价"
           r"|到手价|一口价|总价|金额|费用|收费|运费|成本|货款|价款|批量价|阶梯价|内部价|员工价|渠道价|代理价|经销价|分销价|中标价|挂牌价|出口价|定金|订金|尾款)(?:\s*(?:[:：=]|是|为))?(?:\s*(?:约|大约|大概|才|只要|仅|只需|在))?"
           r"|(?<![A-Za-z])(?i:(?:unit|list|retail|wholesale|selling|sale|net|regular|special|promo)\s+price|prices?|priced"
           r"|costs?|fees?|charges?|msrp|rrp|quot(?:e|ed|ation)(?=\s*(?:[:=]|at(?![A-Za-z]))))(?![A-Za-z\d])"
           r"(?:\s*(?:[:：=~]|(?i:is|was|are|were|at|from|around|about|approx\.?|approximately|only|just|starts?\s+at"
           r"|starting\s+at)(?![A-Za-z]))){0,2}"
           r"|(?<![A-Za-z])(?i:sebut\s+harga|harga(?:nya)?(?:\s+(?:seunit|unit|runcit|borong|jualan|asal|promosi|khas|kontrak"
           r"|pukal|kos))?|kos|yuran|bayaran|caj)(?![A-Za-z\d])"
           r"(?:\s*(?:[:：=]|(?i:ialah|adalah|sebanyak|sekitar|lebih\s+kurang|hanya|cuma|dari|daripada|bermula|serendah)"
           r"(?![A-Za-z]))){0,2})")
_FMT_OK = (r"(?=[ \t\u00a0\u3000]*(?:$|[\r\n]|[^\w\s%％‰/／:：.\-+＋×]|[:：.\-](?!\d)|[/／](?![\dA-Za-z])"
           r"|[/／](?=(?i:box|boxes|pcs?|pieces?|units?|each|kg|bottles?|packs?|cartons?|tins?|kotak|botol|biji|pek|month|year)(?![A-Za-z]))|[元块圆角毛每多起整的]"
           r"|一(?![零〇一二两三四五六七八九十百千万亿\d])|左右|上下|以上|以下|以内|出头|含税|不含税|包邮"
           r"|美元|美金|欧元|澳元|澳币|马币|令吉|新加坡元|新币|新元|人民币|港币|港元|英镑|日元|韩元|泰铢|印尼盾|越南盾|比索|卢比|台币"
           r"|(?i:per|each|a|an|for|only|net|nett|incl|excl|inclusive|exclusive|including|excluding|plus|tax|vat|gst|sst"
           r"|setiap|seunit|sahaja|untuk|bagi|termasuk|usd|eur|cny|rmb|aud|myr|sgd|gbp|thb|idr|vnd|krw|jpy|hkd|twd"
           r"|dollars?|bucks?|euros?|ringgit|yuan|rupees?|cents?|sen)(?![A-Za-z])))")
_FMT_MORE = (
    _FMT_CP + r"\s*(?:" + _FMT_NS + "|" + _FMT_N + ")(?:" + _FMT_MAG + ")?"
    + r"|(?<!\d)(?:" + _FMT_NS + "|" + _FMT_N + ")(?:" + _FMT_MAG + r")?\s*" + _FMT_CS
    + "|" + _FMT_KUAI
    + r"|(?!一(?:元钱|块钱|毛钱|角钱|分钱))" + _FMT_CNA + r"\s*(?:元钱|块钱|毛钱|角钱|分钱|美元|美金|欧元|澳元|澳币|马币|令吉|新加坡元|新币|新元|人民币|港币|港元|英镑"
    r"|日元|日圆|日币|韩元|韩币|泰铢|印尼盾|越南盾|菲律宾比索|比索|披索|卢比|新台币|台币)(?!旦)"
    + "|" + _FMT_CN + r"\s*元" + _FMT_YUAN_NOT + r"(?:[一二两三四五六七八九][角毛分]钱?)?"
    + r"|(?<![零〇一二两三四五六七八九十百千万亿几])两元" + _FMT_YUAN_NOT
    + "|" + _FMT_CN + r"\s*块(?:[一二两三四五六七八九][角毛]钱?|(?=一[盒箱瓶包支袋件个片粒份套台斤桶罐条]|每))"
    + "|" + _FMT_CNB + r"\s*块(?=[^\w]|$|[一每左多])"
    + r"|(?<![A-Za-z])(?i:" + _FMT_EW + r"(?:(?:[\s-]+|\s+and\s+)" + _FMT_EW + r"){0,7}\s+(?:dollars?|bucks?|euros?|ringgit|yuan"
    r"|rupees?|pesos?|baht|yen|quid))(?![A-Za-z])"
    + r"|(?<![A-Za-z])(?i:" + _FMT_MW + r"(?:\s+" + _FMT_MW + r"){0,7}\s+(?:ringgit|sen))(?![A-Za-z])"
    + r"|(?:出厂价|批发价|零售价|协议价|VIP\s*价|单价|底价|进价)\s*[:：]?\s*" + _FMT_N + "(?:" + _FMT_MAG
    + r")?(?:\s*(?:元钱|块钱|元|块|圆))?"
    + "|" + _FMT_PW + r"\s*(?:" + _FMT_N + "|" + _FMT_CN + ")(?:" + _FMT_MAG
    + r")?(?:\s*(?:元钱|块钱|元|块|圆|毛钱|毛|角钱|角))?" + _FMT_OK
)
# 本轮补的币种写法（点头·只加备选分支：原有各条一字未动，这一段用「|」接在原有各条最后）——英镑 £ GBP / 泰铢 ฿ THB baht
# / 印尼盾 Rp IDR rupiah / 越南盾 ₫ VND đồng / 菲律宾比索 ₱ PHP peso / 韩元 ₩ KRW / 日元 JP¥ JPY yen /港币 HKD / 新台币
# TWD NTD（HK$ NT$ 原来靠「$」认到，这里整段抹）+ 各家数字在前的写法与中文 / 泰文 / 韩文叫法。千分位按各币习惯：逗号或
# 点号分组都认（印尼 / 越南「150.000」）。代码前后用「不是拉丁字母（含越南文字母）」而不是 \b。取舍（锁里逐条写了正反例）：
# PHP 只认两位以上整数 / 千分位 / 两位小数（「PHP 8.3」是编程语言版本）·不认数字在后的 PHP；won 只认千分位或五位以上的
# 数在前（「2015 won the award」不算）·不认 won 在数字前；大写 RP 后面要有空格或点（「RP2040」是芯片）；不认 pounds（英
# 文里多半是重量）。同一段在 rx_filter / rx_scrub / shared/price_patterns 各放一份（价格红线文件不依赖别的模块·锁三份逐
# 字相同）。
_CCY_MORE = (
    r"(?:JP¥|HK\$|NT\$|£|￡|฿|₫|₱|₩|￦)\s*\d+(?:[.,]\d{3})*(?:[.,]\d+)?"
    r"|(?<![A-Za-zÀ-ÖØ-öø-ɏḀ-ỿ])(?:Rp|rp|RP(?=[.\s]))\.?\s*\d+(?:[.,]\d{3})*(?:[.,]\d+)?"
    r"|(?<![A-Za-zÀ-ÖØ-öø-ɏḀ-ỿ])(?i:GBP|THB|IDR|VND|VNĐ|KRW|JPY|HKD|TWD|NTD)\s*\d+(?:[.,]\d{3})*(?:[.,]\d+)?"
    r"|(?<![A-Za-zÀ-ÖØ-öø-ɏḀ-ỿ])(?i:PHP)\.?\s*(?=\d{2}|\d{1,3}(?:[.,]\d{3})+|\d[.,]\d{2}(?![\d.]))\d+(?:[.,]\d{3})*(?:[.,]\d+)?"
    r"|\d+(?:[.,]\d{3})*(?:[.,]\d+)?\s*(?i:GBP|THB|IDR|VND|VNĐ|KRW|JPY|HKD|TWD|NTD|baht|rupiah|đồng|dong|đ|pesos?|yen)(?![A-Za-zÀ-ÖØ-öø-ɏḀ-ỿ])"
    r"|(?:\d{1,3}(?:[.,]\d{3})+|\d{5,})\s*(?i:won)(?![A-Za-zÀ-ÖØ-öø-ɏḀ-ỿ])"
    r"|\d+(?:[.,]\d{3})*(?:[.,]\d+)?\s*(?:£|￡|฿|₫|₱|₩|￦|€|\$|¥|￥)"
    r"|\d+(?:[.,]\d{3})*(?:[.,]\d+)?\s*(?:[万千亿]|百万|千万)?\s*(?:英镑|镑|泰铢|铢|印尼盾|越南盾|菲律宾比索|比索|披索|日元|日圆|日币|円|韩元|韩币|원|港币|港元|新台币|台币|บาท)"
    + "|" + _FMT_MORE   # 价格写法补全接在最后（见上面那一段·不带捕获组）
)
# 与 kb_tool._PRICE_PAT / topic_pages._PRICE_PAT 同口径,收敛为唯一一份
_PRICE_PAT = re.compile(
    _FMT_MORE + "|"   # 价格写法补全放最前：同一位置先试前面的分支，才能整段抹（见 _FMT_MORE 上面的说明）
    r"[¥￥]\s*\d+(?:\.\d+)?"
    r"|\d+(?:\.\d+)?\s*元"
    r"|(?:出厂价|批发价|零售价|协议价|VIP\s*价|单价|底价|进价)\s*[:：]?\s*\d+(?:\.\d+)?"
    # 多币种（美元/欧元/人民币/澳币/马币/新币都认·只加不减·上面三条一字未动）
    r"|(?:US\$|AU?\$|SG?\$|\$|€)\s*\d+(?:,\d{3})*(?:\.\d+)?"
    # 币种代码前后用「不是拉丁字母」而不是 \b：中文里汉字也算单词字符，「售价RM120」「99USD一盒」用 \b 会漏
    r"|(?<![A-Za-z])(?i:RM|MYR|USD|EUR|CNY|RMB|AUD|SGD)\s*\d+(?:,\d{3})*(?:\.\d+)?"
    r"|\d{1,3}(?:,\d{3})+(?:\.\d+)?\s*元"
    r"|\d+(?:,\d{3})*(?:\.\d+)?\s*(?:美元|美金|欧元|澳元|澳币|马币|令吉|新币|新元|新加坡元|人民币)"
    r"|\d+(?:,\d{3})*(?:\.\d+)?\s*(?i:USD|EUR|CNY|RMB|AUD|MYR|SGD|dollars?|euros?|ringgit)(?![A-Za-z])"
    + "|" + _CCY_MORE   # 本轮补的币种写法接在最后
)
_PLACEHOLDER = "【依规不显示】"
# 占位按本轮用户原话的语种出英 / 马（shared/turn_lang 登记的本轮语种）；中文 / 没登记 / 出错 = 上面原样逐字节不变。
# 非价格红线文件要认「这里被抹过」时三种写法都要认（shared/price_patterns.MASK_MARKS·锁对上这里的文字）。
_PLACEHOLDER_I18N = {
    "en": "[not shown per policy]",
    "ms": "[tidak dipaparkan mengikut peraturan]",
}


def _placeholder() -> str:
    """本轮语种的占位：英 / 马给对方语言的一版；中文 / 没登记 / 出错 = _PLACEHOLDER（逐字节同改前）。永不抛。"""
    try:
        from poc_pharma.shared.turn_lang import current
        return _PLACEHOLDER_I18N.get(current(), _PLACEHOLDER)
    except Exception:  # noqa: BLE001 - 取不到本轮语种 = 中文占位
        return _PLACEHOLDER


async def scrub_text(text: str) -> str:
    """文本里若「受管制品名 + 价格」同现 → 价格数字抹成合规占位。

    OTC/普通商品的价格不动(只在命中受管制品名时才抹);名单取不到 → 原样返回。"""
    body = text or ""
    if not body or not _PRICE_PAT.search(body):
        return body
    try:
        from poc_pharma.shared.kb_tool import _rx_product_names
        names = await _rx_product_names()
    except Exception:  # noqa: BLE001 名单取不到不误杀(承重门与数据层 null 仍在)
        return body
    if not names or not any(n and n in body for n in names):
        return body
    return _PRICE_PAT.sub(_placeholder(), body)   # 占位按本轮语种（中文 = _PLACEHOLDER 原样）


async def scrub_items(items: list[dict], key: str = "content") -> list[dict]:
    """批量清洗条目列表的某个字段(经验条目/沉淀条目用)。"""
    out = []
    for it in items or []:
        try:
            out.append({**it, key: await scrub_text(str(it.get(key, "")))})
        except Exception:  # noqa: BLE001
            out.append(it)
    return out


__all__ = ["scrub_items", "scrub_text"]
