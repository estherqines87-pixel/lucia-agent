"""示例：简历打分、对比、面试题。"""

SCORE_SYS = (
    "你负责初步筛选简历。请对照岗位要求评分，每项评价都要能在简历里找到依据。"
    "简历没有写明的内容列入 risks，不要推断。如果文本不是简历，在 not_resume 里说明它是什么，score 填 0。"
)
SCORE_USER = (
    "{job}\n\n简历内容：\n{resume}\n\n"
    "只输出 JSON，字段如下：\n"
    "name、contact：没有就填空字符串\n"
    "score：0 到 100 的整数\n"
    "match_level：高、中、低 之一\n"
    "recommendation：强烈推荐、推荐、待定、不匹配 之一\n"
    "reason：一句总结\n"
    "dimensions：数组，每项含 name、score、note\n"
    "highlights、risks：字符串数组\n"
    "not_resume：是简历时填空字符串"
)
COMPARE_SYS = "请根据评估摘要比较同一岗位的候选人，说明取舍理由，不加入摘要以外的信息。"
COMPARE_FORMAT = (
    "\n\n只输出 JSON：winner_id（建议人选的 ID）、winner_reason（简短理由）、summary（总体比较）、ranking（按推荐顺序排列的 ID 数组）。"
)
INTERVIEW_SYS = "请为面试官准备问题，用来核实简历内容并了解候选人是否适合岗位。"
INTERVIEW_USER = (
    "{job}\n\n简历摘录：\n{resume}\n\n优势：{highlights}\n待核实：{risks}\n\n"
    '写六到八个问题，只输出 JSON：{{"questions":[{{"q":"问题","intent":"想了解什么"}}]}}'
)
