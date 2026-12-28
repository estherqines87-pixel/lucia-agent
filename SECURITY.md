# 安全问题报告 · Security policy

## 中文

**请不要用公开的 Issue 报告漏洞。** 发邮件到 **aiden0225richaiden@gmail.com**，标题写「安全问题」。请写明：影响的版本或提交号、怎么复现、能造成什么后果；请用虚构数据演示，不要附真实客户资料。

- 我们会在 3 个工作日内回复收到，10 个工作日内给出初步判断。
- 修好并发布前请先不要公开细节；一般不超过 90 天，需要更久会和你商量。
- 善意研究我们不追究：只测自己搭的环境，不碰别人的数据，不影响别人的服务。
- 愿意的话，修复说明里会写上你的名字。

**特别想知道的**：受管制品类的价格从任何出口漏出来；绕过审批、额度或权限；提示注入让 AI 做了不该做的事；一家企业看到另一家的数据；计算环境逃逸；钥匙或个人信息进了日志。

**只维护最新发布的版本。** 部署前请看 README，务必设置自己的 `CONVO_ENC_KEY` 与数据库密码，不要把数据库、缓存端口暴露到公网。

## English

**Please do not report vulnerabilities in public issues.** E-mail **aiden0225richaiden@gmail.com** with the subject "Security". Include the affected version or commit, steps to reproduce and the impact. Use fictional data; do not attach real customer information.

- We acknowledge reports within 3 working days and give a first assessment within 10.
- Please keep details private until a fix is released, normally within 90 days. We will talk to you if we need longer.
- We will not pursue good-faith research: test only your own installation, leave other people's data and services alone.
- We credit you in the release notes if you wish.

**Of particular interest**: any path that reveals the price of a restricted category; bypassing approvals, quotas or permissions; prompt injection that causes a real action; one company seeing another's data; escaping the analysis environment; keys or personal data in logs.

**Only the latest release is maintained.** Set your own `CONVO_ENC_KEY` and database password, and never expose the database or cache ports to the internet.
