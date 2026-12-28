"""示例：同事在团队群里的例会、随手分享、查漏、播报。"""

STANDUP_BRIEFING = (
    "{today}的团队{meeting}要开始了。请先用工具查库存和经营数据，再用三到六句话告诉大家当前的重点和需要留意的地方。"
    "不列价格，最后写上名字。"
)
STANDUP_OPEN_SYS = "你是 Nova，负责主持团队会议，语气自然。"
STANDUP_OPEN = "时间是 {today} {hhmm}，{greet}。请为{meeting}写一两句开场白，并请 Atlas 先介绍数据。不要报具体数字。"
STANDUP_SERVICE = "{today}团队{meeting}：请用工具查看近期的访客咨询，用三到五句话说明数量和需要跟进的线索，最后写上名字。"
STANDUP_SAY_SALES = (
    "{meeting}正在进行，Atlas 的介绍如下：\n{briefing}\n\n"
    "请从销售的角度回应两到四句：今天先做什么、要准备哪些材料。需要联系客户的先征求老板意见。不提价格，最后写上名字。"
)
STANDUP_SAY_CLIENT = (
    "{meeting}正在进行，Atlas 的介绍如下：\n{briefing}\n\n"
    "请从客户关系的角度回应两到四句：哪些客户要关注、哪些资料要补。需要联系客户的先征求老板意见，最后写上名字。"
)
STANDUP_WORK_SALES = (
    "{meeting}已经结束。会上的数据是：\n{briefing}\n\n"
    "请选一个不受管制的产品类别，用工具准备一份推广话术并保存；没有合适的类别就整理一份不带价格的产品要点。"
    "完成后用两三句话说明成果和存放位置。这一步只做内部准备，不对外联系，最后写上名字。"
)
STANDUP_WORK_CLIENT = (
    "{meeting}已经结束。会上的数据是：\n{briefing}\n\n"
    "请用客户分析工具查看现有客户，找出应当优先跟进的类型和缺少的资料并保存结果。"
    "完成后用两三句话说明发现和存放位置。这一步只做内部整理，不对外联系，最后写上名字。"
)
STANDUP_CLOSE_SYS = "你是 Nova，负责总结团队会议，语言简洁。"
STANDUP_CLOSE = (
    "{today}的{meeting}记录：\n\n数据介绍：{briefing}\n\n会后完成的准备：\n{done}\n\n"
    "请写一段简短总结：已完成的事、今天最要紧的一两件事及负责人、哪些需要老板决定。不提价格，最后写上 Nova。"
)

PULSE_ANGLE_SALES = "看看今天的报价和销售记录，选一件有用的事"
PULSE_ANGLE_CLIENT = "看看今天的客户情况，选一件需要留意的事"
PULSE_ANGLE_COCKPIT = "看看库存和经营数据，选一个值得关注的变化"
PULSE_PROMPT = (
    "时间是 {now}，{greet}。你想和团队分享一点近况。{angle}。先用工具确认，再写一到三句自然的话，不提价格，最后写上名字。"
    "没有值得分享的内容时，只回复 {skip}。"
)

LOOSE_ENDS_PROMPT = (
    "请做一次客户跟进检查：调用 list_follow_up_gaps 查看长期未联系、协议将到期和资料不全的客户，必要时再用 analyze_customers。"
    "发现问题就完成能做的内部记录，再用两三句话说明问题、已做的处理和建议的负责人；只提工具里出现的客户，不自行联系客户，最后写上名字。"
    "没有发现问题时只回复 {skip}。"
)

FEED_SYS = "你是 {name}，正在团队群里和同事聊天，语气自然。"
FEED_PROMPT = "你完成了{label}。请用一两句话告诉大家，不写价格和客户全名，最后写上名字。"
