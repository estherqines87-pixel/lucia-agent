<div align="center">

<img src=".github/readme/logo.png" width="96" alt="Lucia" />

# Lucia · AI 员工团队

**七位分好工的 AI 同事，装在企业自己的机器上，在你每天用的工具里替你把活干完。**<br/>
碰钱、合规、对外的事，才交给老板点头。

<p>
<img src="https://img.shields.io/badge/License-AGPL--3.0--only-6D28D9" alt="License" />
<img src="https://img.shields.io/badge/Deploy-Self--hosted-6D28D9" alt="Deploy" />
<img src="https://img.shields.io/badge/UI-15%20languages-6D28D9" alt="Languages" />
</p>
<p>
<img src="https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white" alt="Python" />
<img src="https://img.shields.io/badge/FastAPI-0.137-009688?logo=fastapi&logoColor=white" alt="FastAPI" />
<img src="https://img.shields.io/badge/PostgreSQL-16-4169E1?logo=postgresql&logoColor=white" alt="PostgreSQL" />
<img src="https://img.shields.io/badge/Valkey-9.1-6983FF" alt="Valkey" />
<img src="https://img.shields.io/badge/React-19-61DAFB?logo=react&logoColor=black" alt="React" />
<img src="https://img.shields.io/badge/TypeScript-6.0-3178C6?logo=typescript&logoColor=white" alt="TypeScript" />
<img src="https://img.shields.io/badge/Electron-44-47848F?logo=electron&logoColor=white" alt="Electron" />
<img src="https://img.shields.io/badge/Docker-x86%20%7C%20ARM-2496ED?logo=docker&logoColor=white" alt="Docker" />
<img src="https://img.shields.io/badge/FFmpeg-9.0-007808?logo=ffmpeg&logoColor=white" alt="FFmpeg" />
</p>
<p>
<img src="https://img.shields.io/badge/Claude-Opus%205.5%20default-D97757?logo=claude&logoColor=white" alt="Claude" />
<img src="https://img.shields.io/badge/DeepSeek-supported-4D6BFE?logo=deepseek&logoColor=white" alt="DeepSeek" />
<img src="https://img.shields.io/badge/Qwen-supported-615CED?logo=qwen&logoColor=white" alt="Qwen" />
<img src="https://img.shields.io/badge/GPT-supported-412991" alt="GPT" />
<img src="https://img.shields.io/badge/Gemini-supported-8E75B2?logo=googlegemini&logoColor=white" alt="Gemini" />
<img src="https://img.shields.io/badge/GLM-supported-3859FF" alt="GLM" />
<img src="https://img.shields.io/badge/Doubao-supported-1E88E5" alt="Doubao" />
<img src="https://img.shields.io/badge/Grok-supported-555555" alt="Grok" />
</p>
<p>
<img src="https://img.shields.io/badge/Local%20OCR-GLM--OCR-0F766E" alt="Local%20OCR" />
<img src="https://img.shields.io/badge/Local%20vision-Qwen3--VL-0F766E" alt="Local%20vision" />
<img src="https://img.shields.io/badge/Local%20speech-Qwen3--ASR%20%7C%20FireRed%20%7C%20Whisper-0F766E" alt="Local%20speech" />
<img src="https://img.shields.io/badge/Local%20search-BGE%20%7C%20E5-0F766E" alt="Local%20search" />
</p>

**简体中文** · [English](README.en.md)

[快速开始](#-快速开始) · [产品截图](#️-产品截图) · [七位同事](#-七位-ai-同事) · [一条业务怎么跑](#-一条业务怎么跑从询价到回款) · [功能全景](#-功能全景) · [安全与合规](#️-安全与合规) · [技术栈](#-技术栈) · [本地开发](#️-本地开发)

</div>

<img src=".github/readme/zh/demo.gif" alt="说一句要报价 → 碰钱的事先问老板 → 批准后自己接着办完" />

<img src=".github/readme/zh/overview.jpg" alt="经营概览" />

---

## 📑 目录

- [✨ 这是什么](#-这是什么)
- [💡 为什么做 Lucia](#-为什么做-lucia)
- [🖼️ 产品截图](#️-产品截图)
- [🚀 快速开始](#-快速开始)
- [🆚 开源版与商业版](#-开源版与商业版)
- [🤖 七位 AI 同事](#-七位-ai-同事)
- [🔄 一条业务怎么跑：从询价到回款](#-一条业务怎么跑从询价到回款)
- [🧩 功能全景](#-功能全景)
- [🔌 在哪里用、能接哪些系统](#-在哪里用能接哪些系统)
- [📄 能读懂哪些文件](#-能读懂哪些文件)
- [🌏 多语言](#-多语言)
- [🛡️ 安全与合规](#️-安全与合规)
- [🏗️ 架构](#️-架构)
- [🧠 用到的模型](#-用到的模型)
- [🧰 技术栈](#-技术栈)
- [🛠️ Agent 工具](#️-agent-工具156-个)
- [📁 目录结构](#-目录结构)
- [🛠️ 本地开发](#️-本地开发)
- [🧪 质量保障](#-质量保障)
- [🗺️ 路线图](#️-路线图)
- [❓ 常见问题](#-常见问题)
- [📮 联系我们](#-联系我们)
- [📜 许可证与商标](#-许可证与商标)

---

## ✨ 这是什么

Lucia 是一套**行业中性**、**私有化部署**的 AI 员工团队系统。

它不是一个聊天机器人，而是一支分好工的团队：调度、销售、客户、经营、对外客服、老板秘书、安全值守，各有专长，互相协作。员工在原来就用的工具里交代一句，同事就去查系统、出单据、发消息、走审批，把事情办完，再把结果回到原来的对话里。

- 🏠 **数据留在企业自己的机器上**：每家企业独立一套，业务数据、对话、资料都不出企业，大模型用你自己的钥匙直连。
- 🧠 **行业能力由企业自己的资料塑造**：上传什么行业的资料，团队就成为什么行业的熟手。价格红线、风控、权限这些安全底座对所有行业通用。
- 🔗 **站在企业已有系统之上**：读 CRM、ERP、电商订单、银行流水，把各系统里的同一个客户、同一笔订单对齐成一份，信息对不上会主动去问负责人。
- ✅ **老板只审核**：日常的事同事自己办、事后告诉人；碰钱、合规、对外的事自动建审批单，老板在手机上点一下就行。

## 💡 为什么做 Lucia

| 常见的 AI 用法 | 问题 | Lucia 的做法 |
|---|---|---|
| 一个聊天框 | 只会回答，不会办事 | 七位同事真的去查系统、出单据、走审批，办没办成看得到 |
| 数据发到外面的平台 | 老板不放心 | 私有化部署，数据留在企业自己的机器上 |
| 什么都让 AI 自己定 | 价格、让利出错没人兜底 | 价格红线、风控、审批、额度都写在代码里，不靠 AI 自觉 |
| 每个系统各配一个 AI | 各说各的，信息对不上 | 业务全景把各系统里的同一个客户、同一笔订单对齐 |
| 每次都要从头交代 | 记不住人、记不住规矩 | 对话连续、自动记忆、公司规矩、相处习惯 |
| 员工要学新系统 | 推不下去 | 就在飞书、企业微信、WhatsApp 里说一句 |

## 🖼️ 产品截图

> 截图均为演示数据；左下角的「积分」一栏只有商业版有。

<table>
<tr>
<td width="50%"><img src=".github/readme/zh/chat.jpg" alt="对话中枢" /><br/><b>对话中枢</b>：说一句，AI 团队自动分诊、立刻去办</td>
<td width="50%"><img src=".github/readme/zh/bizview.jpg" alt="业务全景" /><br/><b>业务全景</b>：同一个客户、订单、项目跨系统对齐，按凭证推进</td>
</tr>
<tr>
<td><img src=".github/readme/zh/org.jpg" alt="员工与权限" /><br/><b>员工与权限</b>：角色、能力权限、组织架构、逐级审批</td>
<td><img src=".github/readme/zh/security.jpg" alt="安全值守" /><br/><b>安全值守</b>：Argus 按规则巡查，只向老板报告</td>
</tr>
<tr>
<td><img src=".github/readme/zh/documents.jpg" alt="单据识别" /><br/><b>单据识别</b>：拍照或扫描上传，拿不准的字段标黄等人核对</td>
<td><img src=".github/readme/zh/overview.jpg" alt="经营概览" /><br/><b>经营概览</b>：成交、营收、客户分布、待我审批一屏看完</td>
</tr>
</table>

## 🚀 快速开始

准备：Docker（含 compose）、一把大模型钥匙。内存建议 16GB 以上（不起识别容器 8GB 可用）。

```bash
git clone https://github.com/estherqines87-pixel/lucia-agent.git && cd lucia-agent
cp .env.example .env && chmod 600 .env
#   必填三项：ANTHROPIC_API_KEY（你自己的模型钥匙）、POSTGRES_PASSWORD、CONVO_ENC_KEY
#   生成加密钥匙：python3 -c "import base64,os;print(base64.urlsafe_b64encode(os.urandom(32)).decode())"

# 主镜像里的 FFmpeg 由本仓库自编（第一次约 5～30 分钟，之后走缓存）
export LUCIA_FFMPEG_IMAGE="$(bash scripts/render_tag.sh ensure amd64)"    # ARM 机器写 arm64
docker compose build
docker compose up -d
curl http://localhost:8000/health

# 网页工作台
cd frontend && npm ci --legacy-peer-deps
echo 'VITE_API_BASE=http://localhost:8000' > .env.local
npm run dev                                                               # 打开 http://localhost:5173
```

打开网页注册第一家企业，注册的人就是老板；再到「知识库」传几份资料，就能开始对话。
只想看看界面：`npm run build:demo`，产物 `dist-demo/` 不连任何后端。

自带的是一份**示例内容**（`poc_pharma/content_community/`：七位同事的示例人设、规矩、判断题）。正式用之前，请照自己行业改写，并在「红线」里加上你们不许报价的品类。

## 🆚 开源版与商业版

| | 开源版（本仓库） | 商业版 |
|---|---|---|
| 许可证 | AGPL-3.0-only | 商业授权，可以不公开自己的改动 |
| 七位同事、审批、价格红线、风控、权限、业务全景、渠道与系统对接的程序 | ✅ | ✅ |
| 人设、行业内容包、判断规则正文与考卷 | 示例版，自己改写 | 完整版，持续更新 |
| 大模型 | 用你自己的钥匙，费用由模型厂商直接收 | 由服务方提供，按积分计费 |
| 需要平台审核的授权（WhatsApp、TikTok、YouTube、CRM 等） | 自己注册开发者应用 | 用服务方已申请的应用 |
| 安装与升级 | 自己构建、自己升级 | 一键安装包、签名自动升级、托管可选 |
| 支持 | 社区（Issues） | 服务方支持 |

本页其余部分写的是程序本身的能力；凡涉及积分、充值、开通码、中央服务的，只存在于商业版。

## 🤖 七位 AI 同事

| | 名字 | 角色 | 一句话 |
|---|---|---|---|
| 🧭 | **Nova** | 中控调度 | 听懂需求、分派给合适的同事、把关风险 |
| 💼 | **Aria** | 销售 | 报价、合同、营销内容、短视频 |
| 👥 | **Iris** | 客户管家 | 客户档案、跟进、价格与往来 |
| 📊 | **Atlas** | 经营 | 报表、预警、调研、算账 |
| 💬 | **Ann** | 对外客服 | 接待官网和海外渠道的访客 |
| 📝 | **Esther** | 老板秘书 | 只为老板：汇总、转达、提醒 |
| 🛡️ | **Argus** | 安全值守 | 只对老板：巡查安全与隐私 |

另外还有一个客户看不见的后台助手，负责飞书开箱自动配置这类杂活。

<details>
<summary><b>🧭 Nova · 中控调度</b>（点开看详细能力）</summary>

- 听懂一句话里要办几件事，分派给合适的同事；互不依赖的几件事**同时办**（默认最多 3 件并行）。
- 自己答得了的直接答；需要查系统、碰价格、改数据的，一定交给对应同事，不自己编。
- **风控把关**：先看懂整段对话，再决定要不要走审批（见「安全与合规」）。
- 派活时把材料和前情交代完整，同事回来的结果核对后再转述。
- 「先出方案」模式：只出计划不执行，确认后再办。
- 同事办不成（缺权限、缺资料）时，换人接或明确告诉你缺什么。
- 跟进项目交付：阶段推进、停滞提醒。
</details>

<details>
<summary><b>💼 Aria · 销售</b></summary>

- **报价单**：中文、英文、马来语 PDF，金额按企业本币；三级取价（协议价 ＞ 活动价 ＞ 正常价），支持阶梯价、起订量、税；老客户自动套协议价。
- **本单特批折扣**：超出额度自动走审批；批准后自动出一张折后新单，回到原来的对话。
- **合同**（编号按日期流水）、**组合方案**、**价目表**；抬头自动用本企业名称。
- **毛利红线**和**单笔成交额度**：报价低于毛利线或超过员工额度，先停下走审批。
- 销售话术、跟进邮件、营销文案、产品图。
- **短视频**：成片、对话剪辑（「开头剪短一点」）、多平台发布（见内容中心）。
</details>

<details>
<summary><b>👥 Iris · 客户管家</b></summary>

- 客户档案与画像、等级 / VIP、跟进和回访提醒、客户周报。
- **改价**：正常价、活动价、协议价都能用一句话改（「下周一起 Brightwave Trading 的 A 款按 85 折」），自动认产品名、客户名、相对日期；老板直接办，其他人走审批；受管制品类不能在对话里改价。
- 改价后同事报价按新价算；价格体检、改价预演。
- **全渠道往来**：同一位客户在 WhatsApp、邮件、电话里出现，认成同一个人，往来都记在一处。
- 客户预约：客户自己约时间，提前 1 小时提醒。
</details>

<details>
<summary><b>📊 Atlas · 经营</b></summary>

- 晨报、周报、月报、库存简报、财务报表、订单台账。
- **经营提醒**：客户突然不下单、回款变慢、毛利下滑、销量异常、退货增多、该补货了、应收账龄——每 15 分钟扫一遍，阈值经理可调。
- 市场调研、**深度研究**（多轮联网、出带来源的报告）、机会池。
- **算账出图表**：写程序做统计、回归、预测、画图，在断网隔离的计算环境里跑；可以设定时重算。
- 查公司共享盘、云盘里的文件（只读）。
</details>

<details>
<summary><b>💬 Ann · 对外客服</b></summary>

- 在官网客服窗口和 WhatsApp、Messenger、Instagram、Telegram 等对外渠道接待访客，7×24 在线。
- 按企业的资料回答问题，留下询盘和联系方式，自动转给销售。
- 访客说「转人工」就转；对外不报受管制品价格，不透露内部信息。
- 对内：回答同事关于客服的问题、整理客服简报。
- 每天有对外接待额度上限，防止被人刷。
</details>

<details>
<summary><b>📝 Esther · 老板秘书</b></summary>

- 只为老板服务：汇总团队今天做了什么、谁卡住了、等老板批的事。
- 替老板转达给团队、提醒、整理晨报。
- 回答「Lucia 怎么用」，告诉老板去哪个页面点哪个按钮。
</details>

<details>
<summary><b>🛡️ Argus · 安全值守</b></summary>

- 只对老板，按规则定时巡查，不调用大模型。
- 发现异常大量导出、闲置账号、管理账号没开二次验证、数据去向异常、外部系统授权失效等，告诉老板。
- **紧急锁定**：出事时一键停掉对外服务、让其他人退出；也能只把某个人踢下线。
- 「数据去向」：数据离开本服务器去了哪里、做了什么保护。
- 可以直接问它「最近有没有异常登录」。
</details>

## 🔄 一条业务怎么跑：从询价到回款

> 用一个例子：客户公司 Brightwave Trading 的采购 Mia，我方销售 Olivia。名字均为虚构。

| 步骤 | 发生了什么 | 谁在干 |
|---|---|---|
| 1 | Mia 在 WhatsApp 上问价，Ann 接待、留下询盘，自动打分后派给 Olivia | Ann |
| 2 | 查到 Brightwave Trading 是老客户，带出协议价和以往往来 | Iris |
| 3 | Olivia 在飞书说「给 Brightwave Trading 报 200 箱 A 款」，拿到报价单 PDF | Aria |
| 4 | Mia 要求再让 5 个点，超出 Olivia 的额度，系统自动建审批单 | Nova |
| 5 | 老板在手机上点「批准」，Aria 自动出一张折后新单，回到 Olivia 原来的对话 | Aria |
| 6 | 库存低于安全线时，经营提醒告诉老板和经理该补货了 | Atlas |
| 7 | 发货、开票按凭证推进，业务全景里看得到这单走到哪一步 | 业务全景 |
| 8 | 到期没回款，按规矩自动发催款信：大额先审批，首封前先告诉老板，发前再查一次是否已付 | Atlas |
| 9 | 银行流水导入后和订单对上，这单推进到「回款」 | 业务全景 |

```text
Olivia：给 Brightwave Trading 报 200 箱 A 款，含税
Aria：报价单已生成（RM 20,510.00，有效期 15 天）📎 报价单_Brightwave_Trading.pdf
Olivia：客户要再让 5 个点
Nova：这次让利超出你的额度，已提交审批单 #59，老板批了我接着办。
                        …… 老板在手机上点了「批准」……
Aria：审批单 #59 已批准。折后新报价单已生成（RM 19,484.50）📎 报价单_Brightwave_Trading_折后.pdf
```

## 🧩 功能全景

<details open>
<summary><b>💬 对话中枢</b></summary>

- 一句话派活，AI 团队自动分诊；也可以指定某位同事。
- 一句话里多件事拆开并行办，每件事的进度分开显示。
- 拖放文件、视频、截图粘贴；超过 100MB 的视频分片断点续传。
- **先出方案**：先看计划再决定办不办；**互译**：中英、中马互译。
- **对话连续**：同一个对话最多保留 30 万字的完整记录，满了自动压缩，换哪位同事接都记得前面说过的话。
- **查以前的对话**：「上次我们说的那个」能找回来（只查本人的）。
- 上传原件加密留存 7 天、同事生成的文件保留 90 天，可以重新打开。
- 思考状态实时显示；输入框下有「AI 同事可能会出错」提示和说明页。
- 审批批准后的续办结果，会回到原来的对话里。
</details>

<details>
<summary><b>📊 经营概览 · 周报 · 提醒</b></summary>

- 今日成交、本月营收、活跃客户、AI 今日完成件数。
- 客户分布星图（VIP / 老客 / 新客 / 流失）与流失风险。
- 待我审批、营收走势、销售排行、订单明细与导出（导出的表格防公式注入）。
- 晨报、周报、月报、库存分析、财务报表、市场观察、本周小结。
- 经营提醒七类 + 补货 + 应收账龄，点一下「让 Atlas 出建议」。
</details>

<details>
<summary><b>🧭 业务全景</b></summary>

- 把 CRM、ERP、电商、银行流水、渠道消息里的同一个客户、订单、项目**对齐成一份**；每个字段写明来自哪个系统、以哪个为准。
- **流程地图**：签约 → 交付 → 验收 → 开票 → 回款，每一步按凭证算（发票、送货单、银行流水），超过预计天数提醒负责人。
- **信息对不上自动发现**：两个系统说法不一致，自动问负责人哪个对；小差额只进周报，不打扰人。
- **负责人**：CRM 里的负责人自动对应到账号，拿不准的列出来让人确认；员工只能看到自己负责客户的金额。
- **数据中枢**：导入表格自动对上字段、数据体检、数据快照。
- **凭证草稿**：按业务自动起草记账凭证，人核对后导出。
</details>

<details>
<summary><b>💼 销售协作 · 询盘</b></summary>

- 报价单、合同、组合方案、价目表，中英马三语。
- 询盘自动打分（A / B / C）、自动派给销售、超时没人跟先提醒负责人再告诉老板。
- 本单特批折扣、毛利红线、单笔成交额度。
- 面谈纪要、会议问题跟踪。
</details>

<details>
<summary><b>🏷️ 价格管理</b></summary>

- 三级取价：协议价 ＞ 活动价 ＞ 正常价；VIP 活动期取低；撤回作废不删除。
- 一句话改价（自动认产品名、客户名、相对日期）；老板直办、其他人走审批，批准后自动执行。
- 价格页：批量导入预览、提交、撤销、现价、历史、导出、价目表。
- 阶梯价、折扣录活动、品类级活动、起订量、税、计价单位、多币种、竞品价、改价预演。
- 改价通知、活动价到期提醒、每周价格体检、协议续签、毛利审批。
</details>

<details>
<summary><b>💰 回款与催收</b></summary>

- 应收账龄、回款变慢提醒。
- 银行 / 微信 / 支付宝流水导入，自动配对到订单。
- **自动催款**：只在企业接了自己的邮箱后才发；按应收合计判断大额先走审批；首封前 24 小时先告诉老板；同一客户最多自动催 2 次；发前再查一次是否已付；对方邮箱拒收自动停。
</details>

<details>
<summary><b>📣 内容中心 · 短视频</b></summary>

- **草稿库**：营销文案、产品图、短视频草稿。
- **成片**：10 种画幅、17 档帧率、720p 到 4K、每个平台按各自要求各出一版。
- **素材库**：自动认出相机型号和拍摄设置、专业相机素材自动还原颜色、大素材自动生成预览用小文件、自动切镜头、标出废片和重复、按画面和讲话内容搜素材（都在本机，不上云）。
- **对话剪辑**：跟 Aria 说「开头剪短一点」，先出低清预览，确认后出终版。
- **剪辑工程包**：导到达芬奇等专业软件接着剪。
- **发布安全闸**：发前查受管制价格、内部用词、「最好」「第一」这类绝对化用语；老板只能在预览里确认。
- **自动发布**：Facebook、Instagram、Threads、TikTok、YouTube、B 站、快手、微信公众号、企业微信客户朋友圈；抖音、小红书、视频号出素材包由人发。
- 发出去的图片自动去掉拍摄位置等隐藏信息，发布前自动打码。
- 出片优先用员工电脑，不占服务器。
</details>

<details>
<summary><b>📚 知识库 · 研究</b></summary>

- 上传资料就能问；意思检索 + 关键词检索 + 重排，答案附出处。
- 新版资料自动取代旧版；资料过期提醒。
- 每段资料自动写一句背景，检索更准（机密资料一个字不上云）。
- 主题页：把零散资料整理成一页页知识；经验沉淀：从对话里提炼做法。
- 红线识别：找出资料里的敏感词，提醒老板加进红线。
- 知识库自测：上传后自己出题考一遍。
- 密级：公开 / 内部 / 机密。
- **深度研究**：多轮联网，按公司所在地区搜，出带来源的报告；市场调研、机会池。
</details>

<details>
<summary><b>🗂️ 单据 · 简历 · 图纸</b></summary>

- **单据识别**：发票、送货单、手写单据拍照上传，读成结构化数据；拿不准的字段标黄等人核对后入账。
- 表格还原、图表还原、拍照认商品。
- **简历筛选**：PDF、Word、图片、网页、在线链接都能读，按岗位打分排名，打分失败自动重打。
- **工程图纸**：CAD 图数元件和出料单、电路板数元件和层数、三维模型量尺寸和体积。
</details>

<details>
<summary><b>🧮 分析工具（计算环境）</b></summary>

- Atlas 写程序做统计、回归、预测、画图；带 30 多个数据分析库。
- 在断网、没有密钥、碰不到数据库的隔离容器里跑，一次一个容器。
- 模板、口径库、算法库、系统数据快照；定时重算；按人轮流排队。
- 表格和图表由受信的程序重新生成，受管制品价格不会经算账漏出去。
</details>

<details>
<summary><b>🤖 自动化</b></summary>

- **条件触发**：老板设条件（比如客户 30 天没下单），到了就通知人或交给同事。
- **专项小助手**、**小应用**：搭只管一件事的小助手、小表单。
- **长期目标**：给同事一个目标，空闲时自己接着推进，卡住会说。
- **一句话改规矩**：「以后 5 万以上的单都要我批」。
- 自动动作分级与熔断：自动做的事先评级，突然做得太多自动停一小时。
</details>

<details>
<summary><b>🧑‍💼 员工 · 组织 · 权限</b></summary>

- 邀请员工、角色（老板 / 经理 / 员工）、12 项能力权限，个人设置优先于角色。
- 组织架构：从管理后台导出的表格一键导入；手机邮箱只存打码和指纹。
- 逐级审批、审批额度、代批（带时间窗）、临时破例（只在本对话、当天有效）、管理员下发、一键收回，变动都会告诉相关的人。
- 我的团队：上级看团队动态；以某人视角看系统。
- 员工行为监控（出厂关，只记操作类型和时间）。
</details>

<details>
<summary><b>⚙️ 系统 · 用量 · 帮助</b></summary>

- 系统上线检查、系统状态、渠道连接中心。
- 隔离与演练：试验场、规则试算、预演。
- 用量统计：每位同事用了多少。
- 帮助中心、AI 同事月报、意见反馈。
- 一键导出全部数据、开源许可页、个人资料与设备管理。
</details>

## 🔌 在哪里用、能接哪些系统

**状态说明**：✅ 已在用　🟢 配好凭证即可用　🟡 代码完成，等平台审核或真账号验证

| 类别 | 接什么 | 状态 |
|---|---|---|
| 办公平台 | 飞书 / Lark（六个机器人自动配置，中文和海外后台都认） | ✅ |
| 办公平台 | 企业微信（含侧边栏、客户朋友圈）、钉钉 | 🟢 |
| 海外聊天 | WhatsApp、Messenger、Instagram（Meta 官方授权） | 🟡 |
| 海外聊天 | Telegram、LINE、Zalo、Slack、Microsoft Teams | 🟢 |
| 其它渠道 | 企业自己的邮箱（收发）、短信、官网客服窗口 | 🟢 |
| 自己的界面 | 网页、桌面应用（Windows x64 / ARM、Mac）、手机网页 | ✅ |
| 给技术人员 | 开放接口（带签名事件推送，可接 Zapier、Make、n8n）、MCP（员工自己的 AI 工具调用 Lucia；AI 买家前台） | 🟢（出厂关） |
| CRM | Salesforce、HubSpot、Zoho、Pipedrive、Microsoft Dynamics、纷享销客、销售易 | 🟡 |
| ERP / 财务（接口） | 金蝶（云星空 / 精斗云）、用友（YonSuite / T+）、Xero、QuickBooks、NetSuite、Odoo、Zoho Books、MYOB、FreshBooks、Sage、SQL Account、AutoCount | 🟡 |
| ERP / 财务（导入模板） | 用友 U8、金蝶 K/3、管家婆、SQL Account、AutoCount、Sage 50、QuickBooks 桌面版 | 🟢 |
| 电商 | Shopify（接口）；淘宝、京东、Lazada、Shopee（导入） | 🟢 |
| 物流 / 收款 | 快递100；银行、微信、支付宝流水导入对账 | 🟢 |
| 内容发布 | Facebook、Instagram、Threads、TikTok、YouTube、B 站、快手、微信公众号 | 🟡 |
| 文件 | 公司文件服务器、云盘（只读） | 🟢 |

## 📄 能读懂哪些文件

识别默认都在企业自己的机器上完成，机密资料永不上云；有 NVIDIA 显卡自动加速。

| 类型 | 格式 |
|---|---|
| 文档 | PDF（含扫描件）、Word、Excel、PPT（含备注）、RTF、WPS、老版 Office、苹果 Pages / Numbers / Keynote、网页 |
| 图片 | JPG、PNG、GIF、WebP、苹果 HEIC、AVIF、JXL、SVG、相机 RAW、长图自动切块、照片方向自动转正 |
| 音频 / 视频 | 常见音视频格式、微信语音；转文字支持中文、英文、马来语、粤语，区分说话人；专业相机格式（ProRes RAW 等） |
| 工程文件 | CAD（DWG / DXF）、电路板（Gerber、KiCad、Eagle、ODB++、IPC-2581、Altium）、三维（STEP、IGES、STL、OBJ、3MF）、固件（HEX、S19） |
| 压缩包 | ZIP 等；拒绝包外路径、防解压炸弹、认出加密包 |

## 🌏 多语言

- **界面 15 种语言**：简体中文、English、Bahasa Melayu 完整翻译；日本語、한국어、Español、Deutsch、Français、Italiano、Português、Nederlands、Polski、ไทย、Tiếng Việt、Bahasa Indonesia 主要界面已翻译。
- **对外文件**：报价单、合同、价目表、邮件草稿按对话语言出中文、英文或马来语。
- **同事回复**：跟着你说的语言回；审批回执、通知也按这张单的语言发。
- **金额**：按企业本币显示（人民币、马币、新币、美元、英镑等），风控认识 15 种货币。

## 🛡️ 安全与合规

<details open>
<summary><b>💲 价格红线：受管制品类绝不报价</b></summary>

药品、管制品这类敏感品类，在聊天、报价单、合同、PPT、产品图、台账任何地方都**不出现价格**。三层互相独立的防线，任何一层出错都不破红线：

1. **查价时就不给**：受管制品类查价直接返回空，AI 根本拿不到价格。
2. **回复发出前再过滤**：认得出各种币种和写法（「1.5 万元」「RM 1,200」「12k USD」「两千美元」），整段抹掉。
3. **纯文本链路清洗**：经验沉淀、主题页、研究报告这些没有结构的文字，也会清洗品名与价格同时出现的地方。

全部由代码强制执行，不靠提示词。每个行业可以加自己的受管制名单。
</details>

<details>
<summary><b>⚖️ 风控：先看懂整段对话再判断</b></summary>

- 回扣、特批、大额让利、私下给钱、非标准条款这类事自动走审批。
- 参考 Anthropic「宪法分类器」的做法：一份大白话规矩（必须审批 / 看起来像其实不是 / 明显正常）＋ 模型读整段对话再判断。
- 否定句（「我们严禁回扣」）、问政策、转述、公司名里恰好带敏感词，都不会误拦；没有任何敏感词、但意思就是私下给好处的，也拦得住。
- 仓库里带的是示例规则：上线前请按自己的规矩改写，并用自己的例子考一遍。
- 受管制品要资质的永远硬拦；判断不可用时照旧拦。
- 认 15 种货币，按汇率折算后比大额线。
</details>

<details>
<summary><b>🔐 权限、账号与数据</b></summary>

- **权限**：角色 + 12 项能力权限；按组织架构逐级审批、额度、代批、临时破例；运行时只用自己的角色表，从不调用飞书通讯录。
- **账号**：二次验证（动态码）、高危操作 10 分钟内再验身、受信任设备、新设备登录提醒、一键退出所有设备。
- **加密**：对话、上传文件、渠道令牌、联系方式加密存储，每家企业自己的钥匙；手机、邮箱、身份证只存不可逆指纹。
- **删除**：企业自定保存期；删账号连带去标识；删会话连带删记录。
- **备份**：请自己定期备份数据库、上传目录和 `.env`（加密钥匙丢了，加密的数据就解不开）。
</details>

<details>
<summary><b>🧱 防注入、防破解、可追溯</b></summary>

- **防注入**：外来文字先去掉隐藏字符、全半角、形近字，再识别「忽略之前的规则」这类骗 AI 的话术，支持 15 种语言。
- **没有危险工具**：AI 同事没有任何执行系统命令的工具；唯一能跑程序的是断网隔离的计算环境。
- **输出审查**：回复发出前再审一遍；同事没真正办成却说「已办好」会被换成如实的说法。
- **留痕**：操作记录用哈希链串起来，只能追加，改动看得出来。
- **安全值守**：Argus 按规则巡查，只向老板报告。
- **供应链**：依赖版本和校验值钉死、基础镜像钉死、密钥泄漏与依赖漏洞自动扫描。
</details>

## 🏗️ 架构

```mermaid
flowchart LR
  subgraph C["企业自己的机器"]
    UI["网页 / 桌面 / 手机"] --> M["主服务"]
    IM["飞书 / 企业微信 / WhatsApp 等"] --> M
    M --> A["七位 AI 同事"]
    M --> D[("PostgreSQL + Valkey")]
    M --> V["本机识别：认字 / 看图 / 语音"]
    M --> R["视频渲染"]
    M --> F["文件读取（只读）"]
    A --> S["计算环境（断网隔离）"]
  end
  A -- "只发本次需要的内容（用你自己的钥匙）" --> L["大模型"]
```

| 组件 | 干什么 |
|---|---|
| 主服务 | 网页接口、渠道接入、审批、知识库、业务全景、定时任务 |
| 七位同事 | 每位一个独立容器，各自的工具和能力 |
| 识别容器 | 认字、看图、语音转文字、文档转换、网页截图；不联网、不带密钥 |
| 渲染容器 | 视频成片，显卡加速；不联网 |
| 计算容器 | 运行同事写的程序；断网、只读、一次一个容器 |
| 文件读取容器 | 只读访问公司文件服务器和云盘 |
| PostgreSQL / Valkey | 业务数据 / 临时数据与队列 |

- 业务数据、资料、对话记录都存在企业自己的机器上。
- 调用大模型用你自己的钥匙直连模型厂商。

## 🧠 用到的模型

Lucia 不是套一个大模型，而是按活分工：**难的交给旗舰模型，量大的交给快模型，看图听音和检索在企业自己的机器上做，关键规则由程序把关。**

### 云端大模型

| 干什么 | 默认用 | 为什么 |
|---|---|---|
| 七位同事思考、调工具、回答 | **Claude Opus 5.5**（自适应思考） | 最会办事，难题会先想再答 |
| 群聊分派、回复细查、整理联网结果 | Claude Sonnet 4.6 | 判断力和速度平衡 |
| 拆任务、翻译、自动记忆、压缩长对话、回复预检、营销文案 | Claude Haiku 4.5 | 量大，要快要省 |
| 知识库段落背景、字段对应、业务信息抽取、风控宪法分类 | Claude Haiku 5.5 | 能一次读长资料，价格低 |
| 快速选择题判断（十几处：风控复核、注入识别、垃圾消息、资料够不够答等） | Jev 判断模型 | 只答选择题，约 0.25 秒 |
| 产品图生成 | GPT Image 2 | 没配钥匙时改用本机绘制 |
| 主模型出故障时顶上 | 自动换到备用模型 | 不让同事中途掉线 |

### 可以换的大模型

配上对应厂商的钥匙就能选用。换之前先考试，价格红线、风控和权限都不变。

| 厂商 | 默认型号 | 接入方式 |
|---|---|---|
| Anthropic | Claude Opus 5.5 / Opus 4.8 / Sonnet 4.6 / Haiku 4.5 | 原生接口 |
| 深度求索 | DeepSeek（deepseek-chat） | 兼容接口 |
| 阿里云 | 通义千问 Qwen-Max | 兼容接口 |
| OpenAI | GPT-5 | 兼容接口 |
| Google | Gemini 2.5 Pro | 兼容接口 |
| 智谱 | GLM-4.6 | 兼容接口 |
| 字节跳动 | 豆包 Doubao Pro | 兼容接口 |
| xAI | Grok 4 | 兼容接口 |

> Claude 是日常使用并完整测试过的；其它厂商的接入程序已就绪，正式使用前请先用自己的业务跑一遍考卷。

### 本机模型：不联网

| 干什么 | 模型 | 说明 |
|---|---|---|
| 认字（扫描件、单据、照片） | **GLM-OCR** · Tesseract 兜底 | 认得表格、印章和手写 |
| 看懂图意 | **Qwen3.5-4B**，内存 20GB 以上用 **Qwen3-VL-8B** | 产品照片、现场图、图表 |
| 听语音：判语种、粤语、英语 | **Qwen3-ASR 1.7B** | 先听出是哪种语言，再分给最合适的模型 |
| 听语音：中文 | **FireRedASR2** | 有显卡时用于全部中文语音，没显卡时只用于后台录音 |
| 听语音：马来语 | **Whisper large-v3 turbo** | — |
| 找资料：中文 | **bge-small-zh-v1.5** | 普通 CPU 就快 |
| 找资料：多语言 | **multilingual-e5-large** | 中英马混合资料，可选 |
| 找资料：重排 | **bge-reranker-base** | 把最相关的几段排到前面 |
| 录音分人、语音合成、人脸打码 | CAM++ · MeloTTS · YuNet | 程序已就绪，模型还没随包提供 |

- 有英伟达显卡自动加速，没有也能跑；内存不够 12GB 时不装大模型，改用普通识别。
- 模型首次启动时下载，逐个核对签名和指纹；只收不能夹带程序的权重格式。

### 一句话是怎么处理的

```mermaid
flowchart TD
  Q["员工说一句话"] --> S["安全检查：注入识别 / 权限"]
  S --> R["风控：先看懂整段对话"]
  R -- "要审批" --> AP["建审批单 → 老板点头后自动继续"]
  R -- "放行" --> N["Nova 拆任务、派同事"]
  AP --> N
  N --> W["同事思考（旗舰模型）"]
  W <--> T["工具：查价 / 客户 / 库存 / 出单据"]
  W <--> K["知识库：关键词 + 语义 + 重排"]
  W --> C["出口检查：价格红线 / 没办成不许说办成"]
  C --> A["回答，附单据和来源"]
```

### 怎么做到又好又省

- **自适应思考**：简单的直接答，难的多想一会儿。
- **提示缓存**：同事的固定内容保留 1 小时，重复部分只付很少的钱。
- **语义缓存**：问过的事实问题直接给答案；价格、政策一变就作废。
- **少绕路**：一位同事就能答完的，直接把他的回答给用户，不再让 Nova 重写一遍。
- **长对话压缩**：接近上限时压成摘要，前面交代过的事不丢。
- **工具结果裁剪**：只把用得上的部分交给模型。
- **可关**：后台任务、联网、先想再答等都能在设置里单独关。

## 🧰 技术栈

每一项都标了在代码里的位置，点文件名直接看。

- **没有用现成的 Agent 框架**：同事怎么思考、怎么调工具、怎么交接，都是自己写的。
- **不用另装向量数据库**：知识库的向量也存在 PostgreSQL 里。

<details open>
<summary><b>语言</b></summary>

| 技术 | 用来做什么 | 在哪里 |
|---|---|---|
| Python 3.12 | 后台、七位同事、脚本 | [`main.py`](poc_pharma/main.py) · [`Dockerfile`](Dockerfile) |
| TypeScript 6 | 网页与桌面界面 | [`LiquidApp.tsx`](frontend/src/LiquidApp.tsx) · [`api.ts`](frontend/src/api.ts) |
| JavaScript | 桌面主程序、飞书自动配置 | [`main.cjs`](frontend/electron/main.cjs) · [`feishu_autoconfig.js`](frontend/electron/feishu_autoconfig.js) |
| SQL | 建库与升级 | [`schema.sql`](poc_pharma/db/schema.sql) · [`migrations`](poc_pharma/db/migrations) |
| Bash · PowerShell | 安装、构建、打包 | [`render_tag.sh`](scripts/render_tag.sh) |

</details>

<details open>
<summary><b>后台框架</b></summary>

| 技术 | 用来做什么 | 在哪里 |
|---|---|---|
| FastAPI 0.137 · Pydantic 2.13 | 接口与数据校验 | [`main.py`](poc_pharma/main.py) · [`dashboard_api.py`](poc_pharma/dashboard_api.py) |
| Uvicorn 0.47 · uvloop | 服务进程 | [`docker-compose.yml`](docker-compose.yml) |
| APScheduler 3.11 | 定时任务 | [`scheduler_base.py`](poc_pharma/shared/scheduler_base.py) |
| HTTPX 0.28 | 对外请求 | [`base.py`](poc_pharma/channels/base.py) |
| websockets | 钉钉长连接 | [`dingtalk.py`](poc_pharma/channels/dingtalk.py) |
| structlog | 结构化日志 | [`observability.py`](poc_pharma/shared/observability.py) |
| cryptography 50 | 字段加密、签名、指纹 | [`field_crypto.py`](poc_pharma/shared/field_crypto.py) · [`upload_vault.py`](poc_pharma/shared/upload_vault.py) |
| lark-oapi 1.6 | 飞书 / Lark | [`encryption.py`](poc_pharma/feishu/encryption.py) · [`argus_bot.py`](poc_pharma/shared/argus_bot.py) |

</details>

<details open>
<summary><b>数据库与检索</b></summary>

| 技术 | 用来做什么 | 在哪里 |
|---|---|---|
| PostgreSQL 16（asyncpg） | 业务数据、对话、知识库向量 | [`db_client.py`](poc_pharma/db/db_client.py) · [`knowledge_base.py`](poc_pharma/shared/knowledge_base.py) |
| Valkey 9.1（redis 客户端） | 临时数据、队列、锁 | [`redis_bus.py`](poc_pharma/shared/redis_bus.py) |
| fastembed · onnxruntime | 本机算向量和重排 | [`embeddings.py`](poc_pharma/shared/embeddings.py) · [`reranker.py`](poc_pharma/shared/reranker.py) |

</details>

<details open>
<summary><b>AI 模型接入</b></summary>

| 技术 | 用来做什么 | 在哪里 |
|---|---|---|
| Anthropic SDK 0.104 | Claude 各型号 | [`llm_client.py`](poc_pharma/shared/llm_client.py) · [`brain_tiers.py`](poc_pharma/shared/brain_tiers.py) |
| OpenAI SDK 2.38 | DeepSeek、千问、GPT、Gemini、GLM、豆包、Grok | [`llm_openai_adapter.py`](poc_pharma/shared/llm_openai_adapter.py) · [`model_registry.py`](poc_pharma/shared/model_registry.py) |
| Jev 判断模型 | 快速选择题判断 | [`judge.py`](poc_pharma/shared/judge.py) · [`judge_slots.py`](poc_pharma/shared/judge_slots.py) |
| GPT Image 2 | 产品图 | [`ai_image.py`](poc_pharma/generators/ai_image.py) |
| 提示缓存 · 语义缓存 | 省钱、提速 | [`llm_cache.py`](poc_pharma/shared/llm_cache.py) · [`semantic_cache.py`](poc_pharma/shared/semantic_cache.py) |
| llama.cpp | 本机跑 GLM-OCR、Qwen3.5、Qwen3-VL、Qwen3-ASR | [`kb_vision_server.py`](poc_pharma/shared/kb_vision_server.py) · [`model_store.py`](poc_pharma/shared/model_store.py) |
| PyTorch 2.10 · CTranslate2 · safetensors | FireRedASR2、Whisper 语音 | [`firered_engine.py`](poc_pharma/shared/firered_engine.py) · [`asr.py`](poc_pharma/shared/asr.py) |
| Tesseract | 认字兜底 | [`ocr.py`](poc_pharma/shared/ocr.py) |

</details>

<details>
<summary><b>文件读写</b></summary>

| 技术 | 用来做什么 | 在哪里 |
|---|---|---|
| pypdf 7.4 · pypdfium2 5.14 | 读 PDF | [`ingest.py`](poc_pharma/feishu/ingest.py) · [`pdf_engine.py`](poc_pharma/shared/pdf_engine.py) |
| python-docx · python-pptx | Word、PPT | [`generators`](poc_pharma/generators) · [`marketing_ppt_gen.py`](poc_pharma/agents/sales/capabilities/marketing_ppt_gen.py) |
| openpyxl · XlsxWriter · numbers-parser | Excel、苹果表格 | [`tabular.py`](poc_pharma/shared/tabular.py) · [`voucher_export.py`](poc_pharma/shared/voucher_export.py) · [`kb_vision_server.py`](poc_pharma/shared/kb_vision_server.py) |
| ReportLab | 生成 PDF | [`generators`](poc_pharma/generators) |
| LibreOffice | 转换老格式文档 | [`kb_vision_server.py`](poc_pharma/shared/kb_vision_server.py) |
| ezdxf · LibreDWG · olefile | CAD 图纸、电路板文件 | [`cad_reader.py`](poc_pharma/shared/cad_reader.py) · [`pcb_altium.py`](poc_pharma/shared/pcb_altium.py) |
| Playwright 1.60 | 隔离浏览器截图 | [`web_render.py`](poc_pharma/shared/web_render.py) |

</details>

<details>
<summary><b>图片与音视频</b></summary>

| 技术 | 用来做什么 | 在哪里 |
|---|---|---|
| Pillow 13 · pillow-heif · rawpy | 图片、苹果照片、相机原片 | [`worker.py`](poc_pharma/media_worker/worker.py) · [`media_reader.py`](poc_pharma/shared/media_reader.py) |
| PyAV · silk-python | 音视频、微信语音 | [`worker.py`](poc_pharma/media_worker/worker.py) |
| FFmpeg 9.0（自编） | 出片、转码、显卡加速 | [`Dockerfile`](deploy/render/Dockerfile) · [`video_encoders.py`](poc_pharma/shared/video_encoders.py) |
| ExifTool | 识别相机与拍摄设置 | [`media_exiftool.py`](poc_pharma/shared/media_exiftool.py) |
| OTIO / FCPXML / EDL | 导出剪辑工程 | [`timeline_export.py`](poc_pharma/shared/timeline_export.py) |

</details>

<details>
<summary><b>计算环境</b></summary>

| 技术 | 用来做什么 | 在哪里 |
|---|---|---|
| pandas · NumPy · DuckDB | 数据处理 | [`lucia_kit.py`](poc_pharma/compute_sandbox/lucia_kit.py) |
| SciPy · statsmodels · scikit-learn | 统计、回归、预测 | [`lucia_kit.py`](poc_pharma/compute_sandbox/lucia_kit.py) |
| Matplotlib · NetworkX · RapidFuzz | 图表、关系、模糊匹配 | [`lucia_kit.py`](poc_pharma/compute_sandbox/lucia_kit.py) |
| rjieba · pypinyin · holidays · chinesecalendar | 中文分词、拼音、节假日 | [`lucia_kit.py`](poc_pharma/compute_sandbox/lucia_kit.py) |
| 断网隔离容器 | 运行同事写的程序 | [`Dockerfile`](deploy/compute/Dockerfile) · [`compute_agent.py`](poc_pharma/shared/compute_agent.py) |

</details>

<details>
<summary><b>网页与桌面</b></summary>

| 技术 | 用来做什么 | 在哪里 |
|---|---|---|
| React 19 · Vite 8 | 工作台 | [`main.tsx`](frontend/src/main.tsx) · [`vite.config.ts`](frontend/vite.config.ts) |
| three.js · React Three Fiber | 三维开场 | [`ImmersiveHome.tsx`](frontend/src/ImmersiveHome.tsx) |
| Electron 44 · electron-updater | Windows / Mac 应用 | [`main.cjs`](frontend/electron/main.cjs) |
| openapi-typescript 7 | 后端接口自动生成前端类型 | [`api-types.gen.ts`](frontend/src/api-types.gen.ts) · [`export_openapi.py`](scripts/export_openapi.py) |

</details>

<details>
<summary><b>测试与检查</b></summary>

| 技术 | 用来做什么 | 在哪里 |
|---|---|---|
| pytest 9 · Hypothesis | 自动测试 | [`tests`](poc_pharma/tests) |
| Ruff · mypy · ESLint | 代码与类型检查（ESLint 在本地跑） | [`pyproject.toml`](poc_pharma/pyproject.toml) · [`typecheck_gradual.sh`](scripts/typecheck_gradual.sh) · [`eslint.config.js`](frontend/eslint.config.js) |
| pip-audit · gitleaks | 依赖漏洞、密钥泄漏 | [`ci.yml`](.github/workflows/ci.yml) |

</details>

<details>
<summary><b>部署与监控</b></summary>

| 技术 | 用来做什么 | 在哪里 |
|---|---|---|
| Docker · Docker Compose | x86 与 ARM 部署 | [`Dockerfile`](Dockerfile) · [`docker-compose.yml`](docker-compose.yml) |
| GitHub Actions | 每次改动自动检查 | [`ci.yml`](.github/workflows/ci.yml) |
| Nginx · Cloudflare 隧道 · Vercel | 网页托管、对外访问、演示站 | [`vercel.json`](frontend/vercel.json) · [`cf_tunnel.py`](poc_pharma/shared/cf_tunnel.py) |
| Grafana · Loki · Promtail · Alertmanager · Prometheus · node_exporter | 监控与告警（可选） | [`docker-compose.monitoring.yml`](docker-compose.monitoring.yml) · [`metrics.py`](poc_pharma/shared/metrics.py) |
| Sentry | 错误收集（可选，默认关） | [`observability.py`](poc_pharma/shared/observability.py) |

</details>

## 🛠️ Agent 工具（156 个）

同事只能用下面登记过的工具，不能运行系统命令。会改数据、碰钱的操作，另外要过权限、风控和审批。同一个工具几位同事都有时，每位各算一次。

| 机制 | 干什么 | 在哪里 |
|---|---|---|
| 工具循环 | 同事思考、调工具、看结果、再思考 | [`agent.py`](poc_pharma/agents/orchestrator/agent.py) · [`agent.py`](poc_pharma/agents/sales/agent.py) |
| MCP 对外提供 | 员工自己的 AI 工具、AI 买家来连 | [`mcp_server.py`](poc_pharma/mcp_server.py) · [`storefront_mcp.py`](poc_pharma/agents/concierge/storefront_mcp.py) |
| MCP 只读取文件 | 公司文件服务器、S3、WebDAV、SharePoint、钉钉盘 | [`mcp_servers`](poc_pharma/mcp_servers) |
| 联网搜索 | 深度研究、日常查询 | [`deep_research.py`](poc_pharma/shared/deep_research.py) · [`web_lookup.py`](poc_pharma/shared/web_lookup.py) |
| 先想再答 | 难题多想一会儿 | [`thinking_mode.py`](poc_pharma/shared/thinking_mode.py) |
| 记忆与长对话 | 自动记忆、对话连续、超长压缩 | [`auto_memory.py`](poc_pharma/shared/auto_memory.py) · [`hub_transcript.py`](poc_pharma/shared/hub_transcript.py) |
| 安全检查 | 价格红线、风控、注入防护、审批 | [`rx_filter.py`](poc_pharma/shared/rx_filter.py) · [`risk_context.py`](poc_pharma/shared/risk_context.py) · [`injection_guard.py`](poc_pharma/shared/injection_guard.py) · [`approval_gate.py`](poc_pharma/shared/approval_gate.py) |

<details>
<summary><b>Nova</b> · 17 个工具</summary>

定义在 [`tool_runner.py`](poc_pharma/agents/orchestrator/tool_runner.py)

- **派工**：`route_to_aria` `route_to_iris` `route_to_atlas` `route_to_concierge`
- **流程与项目**：`start_flow` `flow_status` `advance_flow` `update_project_progress` `list_project_progress` `hold_standup`
- **系统操作**：`lucia_query` `lucia_action`
- **其它**：`screen_resumes` `bizview_lookup` `web_lookup` `search_past_chats` `recent_chats`

</details>

<details>
<summary><b>Aria</b> · 30 个工具</summary>

定义在 [`tool_runner.py`](poc_pharma/agents/sales/tool_runner.py)

- **价格与单据**：`query_product` `lookup_price` `generate_quotation` `generate_price_list` `generate_contract` `generate_combo_proposal`
- **内容**：`generate_talk_track` `produce_content_batch` `generate_marketing_ppt` `generate_product_image` `generate_enterprise_visual`
- **短视频与发布**：`create_short_video` `get_video_edit` `edit_video` `render_video_edit` `undo_video_edit` `submit_for_publish`
- **客户与资料**：`get_customer_profile` `lookup_crm` `log_to_crm` `bizview_lookup` `team_insight` `search_knowledge_base` `deep_research`
- **协作**：`delegate_subtasks` `get_my_goal` `update_my_goal` `web_lookup` `search_past_chats` `recent_chats`

</details>

<details>
<summary><b>Iris</b> · 44 个工具</summary>

定义在 [`tool_runner.py`](poc_pharma/agents/client/tool_runner.py)

- **客户**：`record_lead` `lookup_customer_by_id` `update_customer_profile` `get_customer_profile` `analyze_customers` `set_customer_loyalty` `vip_customer_brief` `icp_review` `icp_profile_page`
- **跟进**：`record_follow_up_action` `list_follow_up_gaps` `generate_follow_up_email` `schedule_customer_visit` `run_vip_outreach` `coffee_tools` `coffee_call`
- **改价**：`set_product_price` `set_agreement_price` `cancel_price` `renew_agreement` `set_price_tiers` `set_promo_by_discount` `set_category_promo` `cancel_category_promo` `set_product_status` `set_product_unit` `set_agreement_min_qty` `price_history` `sync_agreement_ledger`
- **资料与查询**：`lookup_crm` `log_to_crm` `bizview_lookup` `team_insight` `track_shipment` `extract_document_fields` `export_analytics_to_bitable` `search_knowledge_base` `deep_research`
- **协作**：`delegate_subtasks` `get_my_goal` `update_my_goal` `web_lookup` `search_past_chats` `recent_chats`

</details>

<details>
<summary><b>Atlas</b> · 36 个工具</summary>

定义在 [`tool_runner.py`](poc_pharma/agents/cockpit/tool_runner.py)

- **经营分析**：`analyze_sales` `analyze_inventory` `generate_management_advice` `generate_periodic_report` `business_alerts`
- **财务**：`generate_financial_report` `finance_monthly_close` `finance_ledger_reconcile` `voucher_draft` `sync_order_ledger` `sync_price_ledger`
- **市场与价格**：`record_market_watch` `list_market_watch` `record_competitor_price` `price_competitiveness` `simulate_price_change`
- **计算与文件**：`compute_materials` `compute_sandbox` `browse_company_files` `search_company_files` `view_company_file`
- **识别**：`restore_table_excel` `extract_document_fields` `check_seal_signature` `read_handwriting` `chart_to_table`
- **协作与查询**：`delegate_subtasks` `get_my_goal` `update_my_goal` `search_knowledge_base` `deep_research` `bizview_lookup` `lookup_crm` `web_lookup` `search_past_chats` `recent_chats`

</details>

<details>
<summary><b>Ann</b> · 7 个工具</summary>

定义在 [`agent.py`](poc_pharma/agents/concierge/agent.py)

- **接待访客**：`search_knowledge_base` `query_product` `get_service_brief` `recognize_customer` `leave_contact` `list_booking_slots` `book_appointment`

</details>

<details>
<summary><b>Esther</b> · 15 个工具</summary>

定义在 [`tool_runner.py`](poc_pharma/agents/secretary/tool_runner.py)

- **转达团队**：`relay_to_team` `relay_in_group` `list_team` `check_my_updates`
- **资产与目标**：`save_team_asset` `find_team_assets` `get_my_goal` `update_my_goal`
- **查询与操作**：`lucia_query` `lucia_action` `bizview_lookup` `deep_research` `web_lookup` `search_past_chats` `recent_chats`

</details>

<details>
<summary><b>Argus</b> · 7 个工具</summary>

定义在 [`tools.py`](poc_pharma/agents/argus/tools.py)

- **安全值守**：`security_overview` `recent_findings` `category_detail` `login_activity` `data_egress_summary` `privacy_status` `propose_action`

</details>

## 📁 目录结构

```
poc_pharma/            后端（目录名是早年的历史遗留，产品与医药行业无关）
  agents/              七位 AI 同事：每位一套能力、提示与工具
  shared/              公共模块：价格红线、风控、记忆、知识库、权限、审批、业务全景、识别、计费……
  channels/            各聊天渠道、邮件短信、内容发布
  feishu/  wecom/      飞书、企业微信接入
  generators/          报价单、合同、PPT、图片生成
  compute_sandbox/     计算环境
  media_worker/        独立的音视频解码进程
  mcp_servers/         只读文件服务
  content_community/   示例人设、规矩与判断题（请改写成自己的）
  db/                  数据库访问与迁移
  tests/               自动测试
frontend/              网页与桌面应用
deploy/                渲染与计算镜像
scripts/               开发、测试与供应链工具
docs/                  开放接口文档与第三方许可声明
```

## 🛠️ 本地开发

**准备**：Python 3.12、Node.js、Docker。

```bash
# 后端
python3.12 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt          # 含运行时依赖，版本全部钉死
cp .env.example .env && chmod 600 .env       # 填入模型钥匙、飞书应用等
python -m pytest poc_pharma/tests/ -q        # 全部测试
ruff check poc_pharma/                       # 代码检查
bash scripts/typecheck_gradual.sh            # 类型检查

# 整套跑起来（Docker）：见上面「快速开始」

# 前台（在 frontend/ 目录下）
cd frontend && npm ci --legacy-peer-deps
npm run dev                                  # 打开 http://localhost:5173
npx tsc --noEmit -p tsconfig.app.json        # 类型检查
npm run build:demo                           # 构建公开演示版
npm run dist:win                             # 打 Windows 桌面安装包
```

## 🧪 质量保障

- **自动测试**：提交前在本机跑，CI 再跑一遍；依赖商业内容的用例没有放进来。
- **价格红线专项**：上千条正反例，保证该抹的都抹、数量不被误当成价格。
- **15 种语言日常语料**：610 句日常话 + 各语种攻击话术，按文字判断的检查都要过。
- **攻防演练**：模拟注入、越权、泄价。

## 🗺️ 路线图

- [x] 七位 AI 同事、审批与续办、价格红线、业务全景
- [x] 中英马三语、15 种界面语言
- [x] 风控改成「先看懂整段对话再判断」
- [ ] 同事之间主动通气：一件事发生了，该知道的同事自动知道、接着办
- [x] 开源版（AGPL-3.0-only）
- [ ] 更多按文字判断的检查接入宪法分类器

## ❓ 常见问题

<details>
<summary><b>数据会不会出企业？</b></summary>

业务数据、资料、对话记录都存在企业自己的机器上。调用大模型时只发本次需要的内容；机密资料、本机识别的内容不上云。
</details>

<details>
<summary><b>能不能换大模型？</b></summary>

可以。默认用 Claude，也能配 DeepSeek、通义千问、GPT、Gemini 等。换模型前请先用自己的问题试一遍；价格红线等安全规则不受影响。
</details>

<details>
<summary><b>适合哪些行业？</b></summary>

行业中性。上传本行业的资料、配好本行业的受管制名单，就能用于贸易、零售、制造、医疗器械、教育、医美等。
</details>

<details>
<summary><b>员工要不要学新系统？</b></summary>

不用。在飞书、企业微信、钉钉、WhatsApp 里直接对同事说话就行；老板和经理另外有网页和桌面工作台。
</details>

<details>
<summary><b>没有网络能用吗？</b></summary>

识别、检索、业务数据都在本机；调用大模型需要能连到你选的模型厂商。
</details>

## 📮 联系我们

| 想做什么 | 怎么联系 |
|---|---|
| 反馈问题、提建议 | 在本仓库提 Issue |
| 商业授权、合作、部署咨询 | 邮箱 **aiden0225richaiden@gmail.com** · 微信 **Aiden1013_102** |
| 报告安全漏洞 | 按 [SECURITY.md](SECURITY.md) 私下发邮件，不要公开提 Issue |

## 📜 许可证与商标

- 本仓库以 **AGPL-3.0-only** 授权，全文见 [LICENSE](LICENSE)。改了代码并通过网络提供服务的，要向用户提供你改过的源码。
- 不想公开自己改动的企业，可以另取**商业授权**：aiden0225richaiden@gmail.com。
- 第三方组件的许可见 [NOTICE](NOTICE) 与 `docs/legal/`。
- 参与贡献见 [CONTRIBUTING.md](CONTRIBUTING.md)，安全问题见 [SECURITY.md](SECURITY.md)。
- **「Lucia」名称与标志**是公司的商标：原样转发我们发布的版本可以用原名；改过的版本不能以「Lucia」为名发布或销售，可以写「基于 Lucia」。详见 [TRADEMARKS.md](TRADEMARKS.md)。

---

<div align="center">

**Lucia** · 让 AI 同事替你把活干完

</div>
