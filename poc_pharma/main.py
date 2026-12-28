"""Lucia PoC - FastAPI 主入口

开工骨架版本。
加飞书 Webhook 入口（第 1 步：接收 + 打印，暂不接 4 Agent）。后续 Step 实施 4 Agent + 飞书 + 协同。
"""

from __future__ import annotations

import asyncio
import json
import os
import re

from dotenv import load_dotenv

load_dotenv()
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import BackgroundTasks, FastAPI, Request
from fastapi.responses import JSONResponse, PlainTextResponse

from poc_pharma.feishu.card_render import rich_card_content  # noqa: E402
from poc_pharma.feishu.client import FeishuClient
from poc_pharma.feishu.ingest import build_multimodal_input, estimate_input_tokens  # noqa: E402
from poc_pharma.feishu.webhook import FeishuWebhook
from poc_pharma.shared import brain_tiers as _bt
from poc_pharma.shared.content_pack import text as content_text
from poc_pharma.shared.http_client import get_client  # noqa: E402


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """应用启动/关闭生命周期"""
    # Startup
    from poc_pharma.shared.observability import init_sentry, setup_logging
    setup_logging()
    init_sentry()
    print("[Lucia AI 中控] 启动中...")
    # S-A-07：本进程 PR_SET_DUMPABLE=0——同 uid 的子进程（ffmpeg / exiftool 等）读不到 /proc/<本进程>/environ 与 mem
    try:
        from poc_pharma.shared import media_subprocess as _msp
        _msp.protect_process()
    except Exception as e:  # noqa: BLE001 设不上不影响启动
        print(f"[Lucia AI 中控] 进程自保跳过: {type(e).__name__}")

    # 大文件安全：把进程默认临时目录钉到真磁盘（上传框架在端点执行前就会往这里落整个请求体，
    # 落内存盘=直接吃容器内存上限）。没配 compose 的存量部署也能靠镜像内目录兜住。
    try:
        from poc_pharma.shared import kb_media as _kbm
        _td = _kbm.install_tempdir()
        if _kbm.spill_is_ram_disk():
            print(f"[Lucia AI 中控] ⚠ 大文件暂存落在内存盘({_td})，已自动收紧上传上限")
    except Exception as e:  # noqa: BLE001 设不上不影响启动
        print(f"[Lucia AI 中控] 暂存目录初始化跳过: {type(e).__name__}")

    # 默认线程池按 CPU 数只有 6~8 线程，模型下载/语音识别/老格式转换这类小时级长活会把知识库检索（每次 embed 都走线程）排队
    # 拖慢；加大到 max(16, cpu×4)，长活仍只占其中几条
    try:
        from concurrent.futures import ThreadPoolExecutor
        asyncio.get_running_loop().set_default_executor(ThreadPoolExecutor(max_workers=max(16, (os.cpu_count() or 2) * 4)))
    except Exception as e:  # noqa: BLE001
        print(f"[Lucia AI 中控] 线程池设置跳过: {type(e).__name__}")
    # P1-e：网关进程也周期刷新「注册员工 open_id→角色」缓存（绑定即时 + 每 5 分钟兜底，供将来群聊「员工聊天边界」按发起人角
    # 色判定用）。失败不影响 webhook。
    async def _rbac_refresh_loop() -> None:
        from poc_pharma.shared import rbac
        while True:
            # 每步 10s 硬上限——任一步慢(网络抖)不再拖住后面的停用闸/上线开关
            async def _step(coro):
                try:
                    await asyncio.wait_for(coro, timeout=10)
                except Exception as e:  # noqa: BLE001
                    print(f"[Lucia AI 中控] 刷新步骤异常(忽略): {type(e).__name__}")
            from poc_pharma.shared import (
                go_live,
                instance_gate,
                points,
                runtime_flags,
                rx_categories,
            )

            async def _redline_alert() -> None:
                # import 必须放进 _step 保护范围内——模块级 env 解析写坏会抛在 import 时，裸 import 会把整条刷新循环(RBAC/停用闸/上线开
                # 关/价格红线名单同步)一起静默打死。
                from poc_pharma.shared import redline_health
                await redline_health.alert_if_needed()

            from poc_pharma.shared import synthetic as _syn
            await _step(_syn.refresh())            # 巡检测试企业名单（不进任何统计与活跃度）
            await _step(rbac.refresh_roles_from_app_users())
            await _step(runtime_flags.refresh())   # 老板后台开关(FF_RBAC/边界)同步
            from poc_pharma.shared import governance as _gov
            await _step(_gov.refresh())            # 企业规矩：大额线 / 动作分级 / 审批规则 / 熔断
            await _step(instance_gate.refresh())   # vendor 远程停用标志同步(4A)
            await _step(go_live.refresh())         # 上线开关同步(默认在线·现网不受影响)
            await _step(rx_categories.refresh_extra())  # 价格红线企业叠加名单同步
            # 红线覆盖体检提醒：库里品类没进红线 → 提醒老板一句(默认 30 天一次·体检本身 6 小时一次)。只提醒不代劳，红线仍只能老板手
            # 点。
            await _step(_redline_alert())

            async def _sweep_spool() -> None:
                # 大文件暂存的孤儿回收（上传中断/进程被杀留下的）——不清的话 2 倍磁盘占用会累积
                from poc_pharma.shared import kb_media
                # 用带保护名单的那个：纯按年龄删会把还在排队的文件删掉（第7轮审计）
                await kb_media.sweep_spill_safe()
                # 转写任务的孤儿清点原来**只在"再传一个音视频"时懒触发**，于是重启中断的那一份永远停在"转写中"、上线闸① 永久红、界面上
                # 无处可点。挂进这条 60s 循环 = 重启后最多一分钟就翻成诚实的失败，老板能重传或忽略。
                await kb_media.sweep_orphans()
            await _step(_sweep_spool())
            await _step(_refresh_bot_routes())     # 开箱凭证(Redis)→bot 路由/验签 token 热加载
            await _step(points.refresh_billing_from_central())  # T1 F2：main 也拉计费真值(群分诊计费·中央 env 有值自动跳过)
            await asyncio.sleep(60)   # 改角色 ≤1 分钟自动同步

    # 凭证保存端点触发 notify_change → 路由立即热加载（60s 循环仍兜底）
    from poc_pharma.shared import feishu_provision as _fp
    _fp.on_change(_refresh_bot_routes)
    # 跨进程凭证热生效（容器化）：常态Agent 容器里存了飞书凭证→经 Redis 广播→main 立即热刷 bot 路由。
    _fp_listen_task = asyncio.create_task(_fp.listen_changes(_refresh_bot_routes))

    _rbac_task = asyncio.create_task(_rbac_refresh_loop())

    # #154 数据回传中央可靠化（仅投射客户端·中央/开发机 no-op）：
    # 人设配置必达重发（10 分钟一趟·中央 200 收下才清）+ 聊天/知识库加密封存回流（每小时·密文托管）。
    _relay_tasks: list[asyncio.Task] = []
    from poc_pharma.shared import soul_builder, soul_relay
    if soul_builder.is_projection():   # 社区版恒为否（源码里也没有数据托管模块）；客户实例缺了它照旧起不来
        _relay_tasks.append(asyncio.create_task(soul_relay.loop()))
    # 价格新列（0013 之外代码自愈的 7 列 2 表）原只在改价/晨报等路径顺手补——升级后先开「价格管理」页会 500。启动时补一次（
    # fail-soft·补不上不影响启动，各写入口照旧自愈）。
    try:
        from poc_pharma.db.db_client import ensure_price_schema as _eps
        await asyncio.wait_for(_eps(), timeout=20)
    except Exception as e:  # noqa: BLE001
        print(f"[Lucia AI 中控] 价格表结构自愈跳过: {type(e).__name__}")
    # 交付方案 B：本机识别模型首次启动从中央下载（断点续传·只下本机档位·签名清单）
    from poc_pharma.shared import model_fetch as _mf
    if _mf.enabled():
        _relay_tasks.append(asyncio.create_task(_mf.loop()))
    # 巡检修复 Agent：①运维自愈内部令牌（宿主机哨兵从本机 Redis 取·SET NX 只生成一次）；
    # ②错误签名增量上报（只在客户实例跑·函数内自判；只报类型+仓库帧+版本与计数，绝不含原文）
    try:
        from poc_pharma.shared import error_signatures as _es
        from poc_pharma.shared import selfheal as _sh
        await asyncio.wait_for(_sh.ensure_token(), timeout=5)
        _relay_tasks.append(asyncio.create_task(_es.report_loop()))
    except Exception as e:  # noqa: BLE001 自愈/上报起不来绝不拖垮 main 启动
        print(f"[Lucia AI 中控] 巡检自愈初始化跳过: {type(e).__name__}")
    # 价格页审批单补偿：已批准但没执行的单（命令行批复/批准后进程重启）——没开始过就补跑，执行到一半被打断的不重跑，标记中断
    # 并通知核对。每 5 分钟一趟，只扫 agent=price_page。
    try:
        from poc_pharma.shared import price_page_approval as _ppa
        _relay_tasks.append(asyncio.create_task(_ppa.sweep_loop()))
    except Exception as e:  # noqa: BLE001
        print(f"[Lucia AI 中控] 价格审批补偿循环跳过: {type(e).__name__}")
    # 内容中心：①对外发布单补偿（已批准没执行的补跑、执行到一半的只通知不重跑=发帖绝不重复）
    # ②成片队列（Aria 在销售容器里只写「排队」，这里认领执行；main 挂着素材持久卷）。
    try:
        from poc_pharma.shared import content_jobs as _cj
        from poc_pharma.shared import publish_approval as _pubapp
        _relay_tasks.append(asyncio.create_task(_pubapp.sweep_loop()))
        _relay_tasks.append(asyncio.create_task(_cj.render_loop()))
    except Exception as e:  # noqa: BLE001
        print(f"[Lucia AI 中控] 内容中心后台循环跳过: {type(e).__name__}")
    # 素材自动识别（专业视频）：扫还没识别的素材，一次一个跑 ffprobe/EXIF + 缩略图，带条件写回（不动草稿状态/内容指纹/更新
    # 时间）；成片中让路、失败退避、只读本机文件不出网。MEDIA_INDEX=0 关掉。商业化与客户成功：月度报告推送等后台循环（逻辑
    # 在 shared/commerce_bg.py·各自兜底）
    try:
        from poc_pharma.shared import commerce_bg as _cbg
        _relay_tasks.extend(_cbg.start())
    except Exception as e:  # noqa: BLE001
        print(f"[Lucia AI 中控] 商业化后台循环跳过: {type(e).__name__}")
    # AI 工作日志：每周一推上一周的价值报告（只有计数与估算）+ 每天清一次过期日志（逻辑在 shared/ai_worklog.py）
    try:
        from poc_pharma.shared import ai_worklog as _awl
        _relay_tasks.append(asyncio.create_task(_awl.loop()))
    except Exception as e:  # noqa: BLE001
        print(f"[Lucia AI 中控] AI 工作日志循环跳过: {type(e).__name__}")
    try:
        from poc_pharma.shared import media_library as _ml
        _relay_tasks.append(asyncio.create_task(_ml.index_loop()))
    except Exception as e:  # noqa: BLE001
        print(f"[Lucia AI 中控] 素材识别循环跳过: {type(e).__name__}")
    # 素材整理 P1+P2（镜头切分 / 废片 / 重复指纹 + 本机识别容器里的画面标签与讲话转写）：识别过的素材一个一个整理，带条件写
    # 回（不动草稿状态/内容指纹/更新时间）；成片与剪辑预览时让路、按内存降档、永不上云。MEDIA_SIFT=0 关掉、MEDIA_AI=off 只
    # 关 P2。
    try:
        from poc_pharma.shared import media_organize as _mo
        _relay_tasks.append(asyncio.create_task(_mo.loop()))
    except Exception as e:  # noqa: BLE001
        print(f"[Lucia AI 中控] 素材整理循环跳过: {type(e).__name__}")
    # 素材代理文件（专业视频 后半）：4K 及以上 / 高码率 / 只有渲染容器能解的视频，后台生成低码率 H.264 代理（草稿预览 / 素
    # 材库播放用·终版回原片·不写库不进内容指纹）；成片时让路、磁盘不够不生成。MEDIA_PROXY=0 关掉。
    try:
        from poc_pharma.shared import media_proxy as _mpx
        _relay_tasks.append(asyncio.create_task(_mpx.loop()))
    except Exception as e:  # noqa: BLE001
        print(f"[Lucia AI 中控] 素材代理循环跳过: {type(e).__name__}")
    # 本机出片：派给应用端的成片——领单超时换人 / 断开后等待再改派 /等电脑上线 / 最长等待到点标失败（每 15 秒·没有应用端任务
    # 时只是一条只读查询）。
    try:
        from poc_pharma.shared import local_render as _lrender
        _relay_tasks.append(asyncio.create_task(_lrender.reap_loop()))
    except Exception as e:  # noqa: BLE001
        print(f"[Lucia AI 中控] 本机出片收回循环跳过: {type(e).__name__}")
    # 海外通道一键开通：已授权连接解密进内存（重启自动点亮）+ 中继事件拉取 + 到期/失效提醒。没有任何授权连接时只是每 15 秒
    # 看一眼本机 Redis，不碰中央。
    try:
        from poc_pharma.channels import connect as _chc
        _relay_tasks.append(asyncio.create_task(_chc.background_loop()))
    except Exception as e:  # noqa: BLE001
        print(f"[Lucia AI 中控] 海外通道授权循环跳过: {type(e).__name__}")
    # 钉钉 Stream 长连接等新增通道的后台循环（没配齐凭证时只每 30 秒看一眼·不碰网络）
    try:
        from poc_pharma.channels import webhooks_extra as _chx
        _relay_tasks.append(asyncio.create_task(_chx.background_loop()))
    except Exception as e:  # noqa: BLE001
        print(f"[Lucia AI 中控] 新增通道后台循环跳过: {type(e).__name__}")
    # CRM 增量同步（没连任何一家时只每分钟看一眼本机缓存库·不碰网络；首次全量分批后台跑·可暂停续跑）
    try:
        from poc_pharma.shared import crm_sync as _crms
        _relay_tasks.append(asyncio.create_task(_crms.background_loop()))
    except Exception as e:  # noqa: BLE001
        print(f"[Lucia AI 中控] CRM 同步循环跳过: {type(e).__name__}")
    # 自动发布连接 6 小时体检 + Threads 令牌本机刷新 + 撤销指令。没有任何发布连接时只是每 10 分钟看一眼本机 Redis，不碰中央
    # 也不碰平台。
    try:
        from poc_pharma.channels import publish_connect as _pubc
        _relay_tasks.append(asyncio.create_task(_pubc.background_loop()))
    except Exception as e:  # noqa: BLE001
        print(f"[Lucia AI 中控] 自动发布连接循环跳过: {type(e).__name__}")
    # 进销存 / 财务软件官方接口：已连上的每 ERP_SYNC_EVERY_MIN 分钟（默认 60）增量同步一次 + 授权快过期提醒老板。一家都没连
    # = 只看一眼本机缓存库；托管（中央多租户）不跑；ERP_SYNC_EVERY_MIN=0 关。
    try:
        from poc_pharma.shared import erp_connect as _erpc
        _relay_tasks.append(asyncio.create_task(_erpc.background_loop()))
    except Exception as e:  # noqa: BLE001
        print(f"[Lucia AI 中控] 进销存接口同步循环跳过: {type(e).__name__}")
    # 台账死信自动补写（给老板那句「会在后台自动补写」要成真）：每小时补最近 7 天、试过不到 5 次的；没开死信 / 没配飞书凭证
    # 什么都不做；BITABLE_DLQ_AUTO_SEC=0 关掉。更旧的或一直失败的留给人工补录脚本。
    try:
        from poc_pharma.feishu import bitable_dlq as _dlq
        _relay_tasks.append(asyncio.create_task(_dlq.replay_loop()))
    except Exception as e:  # noqa: BLE001
        print(f"[Lucia AI 中控] 台账自动补写循环跳过: {type(e).__name__}")
    # Argus 安全与隐私值守：确定性规则巡查（不用大模型·不扣积分）——每 20 秒收外部事件、每 5 分钟一轮检查，只把问题告诉老板
    # （去重·恢复说一句）。不起新容器；ARGUS_ENABLED=0 整个关。
    try:
        from poc_pharma.shared import argus as _argus
        _relay_tasks.append(asyncio.create_task(_argus.loop()))
    except Exception as e:  # noqa: BLE001
        print(f"[Lucia AI 中控] 安全值守循环跳过: {type(e).__name__}")
    # 对话上传原件加密留存 7 天：每小时一趟——到期的删、磁盘上没登记的孤儿文件删、删了满 30 天的登记行清掉。不碰中央、不用大
    # 模型；UPLOAD_VAULT_SWEEP_SEC=0 关（关了到期文件就不会自动删，别关）。
    try:
        from poc_pharma.shared import upload_vault as _uv
        _relay_tasks.append(asyncio.create_task(_uv.loop()))
    except Exception as e:  # noqa: BLE001
        print(f"[Lucia AI 中控] 上传原件清理循环跳过: {type(e).__name__}")
    # 对话中枢大文件分片续传：每 10 分钟一趟——没传完超 24 小时的、读完 1 小时没取走的整目录删（CHAT_UPLOAD_SWEEP_SEC=0 关）。
    try:
        from poc_pharma.shared import chat_upload as _chatup
        _relay_tasks.append(asyncio.create_task(_chatup.loop()))
    except Exception as e:  # noqa: BLE001
        print(f"[Lucia AI 中控] 对话大文件清理循环跳过: {type(e).__name__}")
    # 删除账户时事务外连带删的几样（对话记录 / 原件 / 计算记录 / 老底账）当时失败的，每天补删一遍（只认已去标识的 deleted-
    # 账号·幂等）。在 main 里跑：原件文件只在 main 的卷上。ACCOUNT_DELETE_COMPENSATE=0 关。
    try:
        from poc_pharma.shared import account_lifecycle as _acl
        _relay_tasks.append(asyncio.create_task(_acl.compensate_loop()))
    except Exception as e:  # noqa: BLE001
        print(f"[Lucia AI 中控] 删除账户补删循环跳过: {type(e).__name__}")
    # 计算沙箱运行记录：每小时一趟——满 30 天（COMPUTE_CODE_DAYS）的记录整行删（程序原文随之删掉）。
    try:
        from poc_pharma.shared import compute_runs as _crun
        _relay_tasks.append(asyncio.create_task(_crun.loop()))
    except Exception as e:  # noqa: BLE001
        print(f"[Lucia AI 中控] 计算记录清理循环跳过: {type(e).__name__}")
    # 定期数据快照每 30 分钟看一趟（每天凌晨存一份·开关 FF_DATA_SNAPSHOTS 出厂关）
    try:
        from poc_pharma.shared import data_snapshots as _dsnap
        _relay_tasks.append(asyncio.create_task(_dsnap.loop()))
    except Exception as e:  # noqa: BLE001
        print(f"[Lucia AI 中控] 数据快照循环跳过: {type(e).__name__}")
    # 定时重算每分钟一趟（按发起人身份跑到点的·不调 AI）
    try:
        from poc_pharma.shared import compute_schedules as _csch
        _relay_tasks.append(asyncio.create_task(_csch.loop()))
    except Exception as e:  # noqa: BLE001
        print(f"[Lucia AI 中控] 定时重算循环跳过: {type(e).__name__}")
    # 组织架构导入：每小时一趟——预览满 24 小时清空、生效前快照满 7 天清空（ORG_IMPORT_SWEEP_SEC=0 关·别关）。
    try:
        from poc_pharma.shared import org_import as _orgimp
        _relay_tasks.append(asyncio.create_task(_orgimp.loop()))
    except Exception as e:  # noqa: BLE001
        print(f"[Lucia AI 中控] 组织导入清理循环跳过: {type(e).__name__}")
    # 知识库段落背景：串行后台循环——非机密资料请云端 AI 给每段写一句背景再重算向量（新上传优先·存量每企业每天封顶）；开关
    # FF_KB_CONTEXT 关了就把已写的向量改回原样。机密 / AI 沉淀件一个字不上云。KB_CONTEXT=0 整个不起。
    try:
        from poc_pharma.shared import kb_contextual as _kbctx
        _relay_tasks.append(asyncio.create_task(_kbctx.loop()))
    except Exception as e:  # noqa: BLE001
        print(f"[Lucia AI 中控] 段落背景循环跳过: {type(e).__name__}")
    # 客户对话事实整理：客户在各渠道说的话（话题预筛命中才进缓冲）静下来后整段整理一次 → 业务视图断言（按积分扣·每企业每天
    # 封顶·开关 FF_BIZ_FACTS 出厂开·应急 BIZ_FACTS=0 不起·地基不在什么都不做）
    try:
        from poc_pharma.shared import biz_facts as _bfacts
        _relay_tasks.append(asyncio.create_task(_bfacts.loop()))
    except Exception as e:  # noqa: BLE001
        print(f"[Lucia AI 中控] 客户对话事实整理循环跳过: {type(e).__name__}")
    # 意见反馈送到服务方：客户机上当时没发出去、存在本机待发队列里的反馈，每 10 分钟补发一次（中央收下才清·7 天过期）。只在
    # 客户实例（配了中央地址）上干活；托管 / 开发机直接返回。FEEDBACK_RETRY_SEC=0 关。
    try:
        from poc_pharma.shared import feedback_relay as _fbr
        _relay_tasks.append(asyncio.create_task(_fbr.loop()))
    except Exception as e:  # noqa: BLE001
        print(f"[Lucia AI 中控] 反馈补发循环跳过: {type(e).__name__}")
    # 字段映射：每 6 小时扫一遍业务视图里企业自建的字段并出 AI 建议（FF_FIELD_MAP_SUGGEST·每天封顶·老板确认才生效）；业务视
    # 图不在 / 关着就什么都不做。FIELD_MAP_TICK_SEC=0 关。
    try:
        from poc_pharma.shared import field_mapping as _fmap
        _relay_tasks.append(asyncio.create_task(_fmap.loop()))
    except Exception as e:  # noqa: BLE001
        print(f"[Lucia AI 中控] 字段映射循环跳过: {type(e).__name__}")
    # 数据质量体检：每天一次（DATA_HEALTH_HOUR 点后·FF_DATA_HEALTH·不花积分·只读不改任何数据）+ 每周一次通知中心周报；同一
    # 趟扫描顺带出报表用的统计。DATA_HEALTH_TICK_SEC=0 关。
    try:
        from poc_pharma.shared import data_health as _dhealth
        _relay_tasks.append(asyncio.create_task(_dhealth.loop()))
    except Exception as e:  # noqa: BLE001
        print(f"[Lucia AI 中控] 数据体检循环跳过: {type(e).__name__}")
    # 存量客户升级后第一次启动的一次性判定与提醒——飞书 / 企业微信里还有人没认领账号时权限管控先保持关（和升级前一样·老板可
    # 改回）并提醒老板；本版新开的自动功能与大致积分消耗给老板发一条（各自去哪关）。全新装机 / 中央多租户什么都不做；每件事
    # 只做一次（缓存库 settings:upgrade_decided）。UPGRADE_NOTICES=0 关。同时补建早年只有迁移文件建、代码从不自愈的两组表（
    # 红线词 sensitive_terms / 简历筛选两张表·shared/legacy_schema）。
    try:
        from poc_pharma.shared import legacy_schema as _lsc
        from poc_pharma.shared import upgrade_notices as _upn
        _relay_tasks.append(asyncio.create_task(_lsc.ensure_once()))
        _relay_tasks.append(asyncio.create_task(_upn.run_once()))
    except Exception as e:  # noqa: BLE001
        print(f"[Lucia AI 中控] 升级判定跳过: {type(e).__name__}")
    # 经营提醒：每 15 分钟看哪家企业到点了（每家至少隔 check_hours·确定性检测·AI 只讲解且每天封顶）。INSIGHTS_LOOP_SEC=0 关。
    try:
        from poc_pharma.shared import insights as _insights
        _relay_tasks.append(asyncio.create_task(_insights.loop()))
    except Exception as e:  # noqa: BLE001
        print(f"[Lucia AI 中控] 经营提醒循环跳过: {type(e).__name__}")
    # 功能的后台循环（询盘跟进提醒 / 自动触发规则 / 预约提醒等·各自判开关、各自吞错）
    try:
        from poc_pharma import biz_extras as _bx
        for _coro in _bx.loops():
            _relay_tasks.append(asyncio.create_task(_coro))
    except Exception as e:  # noqa: BLE001
        print(f"[Lucia AI 中控] 竞品对照新增后台循环跳过: {type(e).__name__}")
    # 业务全景：每 BIZVIEW_SYNC_SEC（默认 900 秒·0 = 不跑）把本机订单 / 客户 / 现行价 / 电商订单 / 已配对流水 /人确认过的单
    # 据整理成断言（记录没变就跳过·只在单租户客户实例上跑·不调 AI·不扣积分·开关 FF_BIZVIEW）
    try:
        from poc_pharma.shared import bizview_sources as _bvs
        _relay_tasks.append(asyncio.create_task(_bvs.loop()))
    except Exception as e:  # noqa: BLE001
        print(f"[Lucia AI 中控] 业务全景同步循环跳过: {type(e).__name__}")
    # GPL 隔离自检：HEIC 与音视频解码在独立的媒体解码助手进程，本进程不应加载 pillow_heif / PyAV
    try:
        from poc_pharma.media_worker import guard as _mw_guard
        _mw_guard.report("Lucia AI 中控")
    except Exception as e:  # noqa: BLE001
        print(f"[Lucia AI 中控] 媒体解码隔离自检跳过: {type(e).__name__}")
    yield
    # Shutdown
    for _t in _relay_tasks:
        _t.cancel()
    _rbac_task.cancel()
    _fp_listen_task.cancel()
    from poc_pharma.shared.http_client import aclose
    await aclose()  # 优雅释放共享连接池
    print("[Lucia AI 中控] 关闭中...")


# 上线收口：生产关交互式 API 文档（公网隧道上 /docs /openapi.json = 全部端点图纸裸奔）。默认按 prod 处理（未配=最安全口
# 径）；本地调试设 APP_ENV=dev 即恢复 /docs。
_IS_PROD = os.environ.get("APP_ENV", "prod").lower() != "dev"

app = FastAPI(
    title="企业 AI 中控系统",
    description="企业 AI 中控系统 - 单企业内部",
    version="0.1.0",
    lifespan=lifespan,
    docs_url=None if _IS_PROD else "/docs",
    redoc_url=None if _IS_PROD else "/redoc",
    openapi_url=None if _IS_PROD else "/openapi.json",
)

from poc_pharma.shared.observability import install_observability  # noqa: E402

install_observability(app, "main")  # trace_id + 指标 + /metrics


def _install_access_log_redaction() -> None:
    """访问日志脱敏（CWE-598）：更新通行证以路径段形式出现在 URL 里（/updates/d/<token>/…），uvicorn 访问日志会原样打印，日志
    又被采集进集中日志系统 →任何看得到日志的人都能捞到一张仍在有效期内的通行证（无绑定 bearer，可转发给已停用客户）。

    这里在进程内给 uvicorn.access 装过滤器把证抹掉（不依赖启动方式/log_config，客户机同样生效）。
    只改日志文本，不影响路由与鉴权。"""
    import logging as _logging

    token_in_path = re.compile(r"(/updates/d/)[^/\s\"]+")

    class _Redact(_logging.Filter):
        def filter(self, record: _logging.LogRecord) -> bool:  # noqa: D401
            try:
                if record.args:
                    record.args = tuple(
                        token_in_path.sub(r"\1***", a) if isinstance(a, str) else a
                        for a in (record.args if isinstance(record.args, tuple) else (record.args,))
                    )
                if isinstance(record.msg, str) and "/updates/d/" in record.msg:
                    record.msg = token_in_path.sub(r"\1***", record.msg)
            except Exception:  # noqa: BLE001 日志脱敏绝不能反噬服务
                pass
            return True

    for name in ("uvicorn.access", "uvicorn.error", "uvicorn"):
        lg = _logging.getLogger(name)
        if not any(isinstance(f, _Redact) for f in lg.filters):
            lg.addFilter(_Redact())


_install_access_log_redaction()


# 请求体大小上限（DoS 防护）。飞书事件正常几 KB（图片走 message_id 引用、不在 body），2MB 极宽松。超限直接 413，不进
# await request.json()（防内存耗尽向量）。上传类路由（对话附件/语音转写/简历/对话带多模态块）单独给大额度：视频/批量文
# 件远超 2MB。
_MAX_BODY_BYTES = int(os.getenv("MAX_REQUEST_BYTES", str(2 * 1024 * 1024)))
# 视频多大的都能传 → 上传路由放到 6GB（上传端点已改流式落盘，内存与大小无关）
_MAX_UPLOAD_BODY_BYTES = int(os.getenv("MAX_UPLOAD_REQUEST_BYTES", str(6 * 1024 * 1024 * 1024)))
_UPLOAD_PATHS = ("/api/dashboard/upload", "/api/dashboard/transcribe",
                 "/api/hr/screen",
                 "/api/dashboard/kb/upload",
                 # 今天新增的两个多模态入口若不进名单,2MB 全局上限直接 413 拦死 =出厂即废(与 自查 同一个坑,新端点必须同步登记)。
                 "/api/dashboard/experience/extract-file",
                 "/api/dashboard/redline/extract-file",
                 # 线下面谈录音（端点里边写边数·FACE_MEETING_MAX_MB 默认 200MB 再卡一次）
                 "/api/dashboard/face-meetings/upload")
# 普查#4：ask/ask-multi 是纯 JSON Body(...) 端点——Starlette 会**整段缓冲**+json.loads，
# 「流式落盘所以内存与大小无关」的 6GB 理由对它们完全不成立（实测 10 份 30MB 扫描件回程
# body 419MB → 解析后 rss 880MB → 1600m 容器 exit 137，main=飞书接入+后台+调度器一起断）。
# 单独一档：默认 64MB（够 worker 侧 42MiB 体闸之上的合法载荷+余量），超了在 content-length 就拒。
_MAX_ASK_BODY_BYTES = int(os.getenv("MAX_ASK_REQUEST_BYTES", str(64 * 1024 * 1024)))
_ASK_PATHS = ("/api/dashboard/ask", "/api/dashboard/ask-multi")
# 头像上传：原文件上限 10MB + multipart 余量——不登记会被 2MB 全局上限 413 拦死（同坑）
_MAX_AVATAR_BODY_BYTES = int(os.getenv("MAX_AVATAR_REQUEST_BYTES", str(11 * 1024 * 1024)))
_AVATAR_PATHS = ("/api/dashboard/me/avatar",)
# 内容中心素材上传：路径中间带草稿号，前缀表登记不了 → 单独正则；上限=视频单文件上限+multipart 余量（端点里边写边数、按
# 类型再卡一次）。不登记会被 2MB 全局上限 413 拦死（同坑）。
_CONTENT_MEDIA_PATH = re.compile(r"^/api/content/drafts/\d+/media$")
# 单请求上传只留给旧版页面/小文件（CONTENT_SINGLE_UPLOAD_MB·默认 300）；视频单文件上限改大后这里不再跟它走
_MAX_CONTENT_BODY_BYTES = int(os.getenv("MAX_CONTENT_UPLOAD_REQUEST_BYTES",
                                        str((int(os.getenv("CONTENT_SINGLE_UPLOAD_MB", "300")) + 2) * 1024 * 1024)))
# 大文件分片续传的每一片（≤ 90MB·过 Cloudflare 单请求 100MB）——端点里边收边数、多一个字节都不要
_CONTENT_CHUNK_PATH = re.compile(r"^/api/content/drafts/\d+/uploads/u_[0-9a-f]{24}/chunks/\d+$")
_MAX_CONTENT_CHUNK_BYTES = 91 * 1024 * 1024
# （同坑第三次）：本机出片的终版分片回传（每片 ≤ 90MB·local_render.CHUNK_MAX）与素材本地优先的代理分片上传——路径中间带
# 草稿号 / 任务号 / 素材号，前缀表登记不了 → 正则；与 G1 分片同一个上限（端点里边收边数、多一个字节都不要）。不登记 =
# 每一片都被 2MB 全局上限 413 拦死，应用端永远交不了卷。
_LOCAL_RENDER_CHUNK_PATH = re.compile(
    r"^/api/local-render/drafts/\d+/jobs/rj_[0-9a-f]{20}/out/(enc_[a-z0-9_]{1,16}\.mp4|cover\.jpg|subs\.srt)/\d+$")
_LOCAL_PROXY_CHUNK_PATH = re.compile(r"^/api/content/drafts/\d+/local-media/m_[0-9a-f]{12}/proxy/\d+$")
# 对话中枢大文件分片续传的每一片（≤ 90MB·与 G1 分片同一个上限·端点里边收边数）。不登记 = 2MB 全局上限 413。
_CHAT_CHUNK_PATH = re.compile(r"^/api/dashboard/chat-uploads/cu_[0-9a-f]{24}/chunks/\d+$")
# （同坑第四次）：单请求上传接口按各自上限 + multipart 余量（1MB）单设一档（精确路径·不按前缀），端点里边读边卡、多一个
# 字节就回人话 413。不登记 = 2MB 全局上限 413（英文报错、原图直传的照片 / 扫描件全被拦）。锁 test_r2_upload_limits：凡
# 带 UploadFile 的路由都必须登记（这里 / _UPLOAD_PATHS / 头像 / 素材 / LUT），且不低于端点自己的上限。
_UPLOAD_SLACK = 1 * 1024 * 1024
_SIZED_UPLOAD_PATHS: dict[str, int] = {
    "/api/dashboard/doc/extract": 40 * 1024 * 1024 + _UPLOAD_SLACK,          # 单据识别（doc_api.MAX_INPUT）
    "/api/dashboard/visual/similar": 20 * 1024 * 1024 + _UPLOAD_SLACK,       # 以图搜图（recognition_api.MAX_IMG）
    "/api/dashboard/visual/product": 20 * 1024 * 1024 + _UPLOAD_SLACK,       # 拍照认商品
    "/api/dashboard/visual/site-check": 20 * 1024 * 1024 + _UPLOAD_SLACK,    # 现场照片检查
    "/api/dashboard/erp/preview": 95 * 1024 * 1024 + _UPLOAD_SLACK,          # 进销存导出预览（C4·边收边写盘·recognition_api.ERP_MAX_UPLOAD）
    "/api/dashboard/ecom/import/preview": 10 * 1024 * 1024 + _UPLOAD_SLACK,  # 电商订单导入（tabular.MAX_BYTES）
    "/api/dashboard/recon/import": 10 * 1024 * 1024 + _UPLOAD_SLACK,         # 银行流水对账导入（tabular.MAX_BYTES）
    "/api/dashboard/prices/import/preview": 5 * 1024 * 1024 + _UPLOAD_SLACK,  # 价格导入（price_api._MAX_UPLOAD_BYTES）
    "/api/dashboard/org/import/upload": 5 * 1024 * 1024 + _UPLOAD_SLACK,     # 组织架构导入（org_import.MAX_BYTES）
    "/api/dashboard/insights/import": 10 * 1024 * 1024 + _UPLOAD_SLACK,      # C8 经营提醒导入导出文件（insights_api.MAX_IMPORT）
    "/v1/doc/extract": 40 * 1024 * 1024 + _UPLOAD_SLACK,                     # 开放接口单据识别（open_api.DOC_MAX）
    "/v1/transcribe": 90 * 1024 * 1024 + _UPLOAD_SLACK,                      # 开放接口音视频转写（open_api.TRANSCRIBE_MAX）
    "/api/dashboard/callqa/upload": 200 * 1024 * 1024 + _UPLOAD_SLACK,       # C10-3 通话质检录音（call_qa.MAX_BYTES）
}
# 内容中心 LUT（.cube·video_lut.MAX_BYTES 16MB）：路径中间带草稿号 → 正则
_CONTENT_LUT_PATH = re.compile(r"^/api/content/drafts/\d+/lut$")
_MAX_CONTENT_LUT_BYTES = 16 * 1024 * 1024 + _UPLOAD_SLACK


def _main_cap_for(path: str) -> int:
    """main 的请求体上限表——**唯一定义处**（content-length 预检与分块边收边数共用）。
    读模块级变量而不是闭包常量：单测按路径 monkeypatch 各档上限。"""
    if path.startswith(_ASK_PATHS):
        return _MAX_ASK_BODY_BYTES
    if path.startswith(_AVATAR_PATHS):
        return _MAX_AVATAR_BODY_BYTES
    if _CONTENT_MEDIA_PATH.match(path):
        return _MAX_CONTENT_BODY_BYTES
    if _CONTENT_CHUNK_PATH.match(path) or _LOCAL_RENDER_CHUNK_PATH.match(path) \
            or _LOCAL_PROXY_CHUNK_PATH.match(path) or _CHAT_CHUNK_PATH.match(path):
        return _MAX_CONTENT_CHUNK_BYTES
    if path in _SIZED_UPLOAD_PATHS:
        return _SIZED_UPLOAD_PATHS[path]
    if _CONTENT_LUT_PATH.match(path):
        return _MAX_CONTENT_LUT_BYTES
    if path.startswith(_UPLOAD_PATHS):
        return _MAX_UPLOAD_BODY_BYTES
    return _MAX_BODY_BYTES


def _main_413_detail(path: str) -> str:
    return ("附件内容太大，这条消息没有发出去——请减少附件数量或分批发送"
            if path.startswith(_ASK_PATHS) else "request body too large")


@app.middleware("http")
async def _limit_body_size(request: Request, call_next):  # type: ignore[no-untyped-def]
    """content-length 预检（发了长度头就在缓冲前拒）。不带长度头的分块传输由下面的 _BodyLimit 边收边数。"""
    if request.method == "POST":
        cl = request.headers.get("content-length")
        path = request.url.path
        if cl and cl.isdigit() and int(cl) > _main_cap_for(path):
            return JSONResponse({"detail": _main_413_detail(path)}, status_code=413)
    return await call_next(request)


# 上面只看 content-length——`Transfer-Encoding: chunked` 不带长度头，整段 body 照样进内存（经 Cloudflare 单请求可到
# 100MB，几十条并发分块 POST 就把 main 打 OOM=飞书/企微/面板/后台循环全断）。挂上与对外客服/中央网关/六位同事同一个分块
# 感知中间件（边收边数·超限即 413），上限表仍只有 _main_cap_for 一处。
from poc_pharma.shared.body_limit import add_body_limit as _add_body_limit  # noqa: E402

_add_body_limit(app, default_bytes=_MAX_BODY_BYTES, cap_fn=_main_cap_for, detail_fn=_main_413_detail,
                innermost=True)   # 紧贴路由：超限异常在端点任务里抛 → 异常处理层回 413（外侧会被任务组包成 ExceptionGroup）


# 安全巡检 S3：被临时封禁的来源 IP 直接 429（到点自动解封）；公网来的扫描式请求（不存在的路径 404 / 敏感前缀 401·403）
# 计数，超阈值自动临时封。只数带 cf-connecting-ip 的公网流量——容器之间的内部调用永不计、永不封；普通员工会话过期的 401
# （/api/dashboard/*）不算扫描，防误封。
_SCAN_PREFIXES = ("/api/vendor", "/api/internal", "/admin", "/docs", "/openapi", "/.env", "/.git")


@app.middleware("http")
async def _abuse_guard_mw(request: Request, call_next):  # type: ignore[no-untyped-def]
    from poc_pharma.shared import abuse_guard
    ip = abuse_guard.client_ip(request)
    if await abuse_guard.is_banned(ip=ip):
        return JSONResponse({"detail": "访问过于频繁，请稍后再试"}, status_code=429)
    resp = await call_next(request)
    try:
        # 带着会话凭证/浏览器 cookie 的请求不算扫描——新网页先于后端上线时会对旧后端打一串 404，全公司经同一出口 IP，80 次就把老
        # 板面板也封 30 分钟；扫描器不会带我们的会话头T-10：旧共享口令 x-dashboard-token 已删，不再把它当「带凭证」——否则扫描器
        # 加个空头就不计数
        _cred = bool(request.headers.get("x-session-token") or getattr(request, "cookies", None))
        if request.headers.get("cf-connecting-ip") and not _cred and (
                resp.status_code == 404
                or (resp.status_code in (401, 403) and request.url.path.startswith(_SCAN_PREFIXES))):
            abuse_guard.note_nowait("unauth_scan", ip=ip)
    except Exception:  # noqa: BLE001 计数绝不反噬响应
        pass
    return resp


# 应用层安全响应头。原来后端一个都没有，且实测**边缘也没补**（CF 只回它自己的 nel/report-to），所以这层不是锦上添花＝唯
# 一一层。取舍：本服务主要吐 JSON，CSP 只给 frame-ancestors/base-uri/form-action/object-src——刻意**不写
# default-src/connect-src**（下游还 serve 更新源静态文件，且客户端后端地址可配，写死会误伤）。Server 头由 uvicorn 发（
# `--no-server-header` 才关得掉），这里直接改写掉，不外泄「uvicorn」与版本。HSTS 只在 https 请求上加（私有化客户可能走
# 内网 http，给 http 打 HSTS 会把浏览器锁死在他们没有的 https 上）。
_SEC_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "Content-Security-Policy": (
        "frame-ancestors 'none'; base-uri 'self'; form-action 'self'; object-src 'none'"
    ),
}


@app.middleware("http")
async def _security_headers(request: Request, call_next):  # type: ignore[no-untyped-def]
    resp = await call_next(request)
    for k, v in _SEC_HEADERS.items():
        resp.headers.setdefault(k, v)     # setdefault：绝不覆盖路由已显式设的头
    resp.headers["Server"] = "qk"
    if request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https":
        resp.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
    return resp

# ===== Dashboard 只读聚合 API（前端接真数据）=====
# 鉴权在路由内（DASHBOARD_TOKEN，未配=403 默认拒绝）。CORS 只为浏览器前端跨域读，
# 允许的源从 env 来（默认 Vercel 演示域 + 本地 dev），仅 GET。
from fastapi.middleware.cors import CORSMiddleware  # noqa: E402

from poc_pharma.dashboard_api import router as dashboard_router  # noqa: E402

# fastapi 0.137.x 的 app.include_router 失效(路由静默不挂，实测确认)——直接把 router 的路由塞进 app.router.routes(验证可
# 正常响应)。这样不依赖 include_router，得以升到无 CVE 的starlette 。dashboard_router 无 prefix/依赖，extend 等价。
app.router.routes.extend(dashboard_router.routes)

# 价格管理 API（价格补充 组）：dashboard_api 文件头明文「绝不查 prices」且有源码锁，价格面板单独成模块 price_api，同款
# 挂法（鉴权复用 dashboard_api.current_user/_biz_viewer）。
from poc_pharma.price_api import router as price_router  # noqa: E402

app.router.routes.extend(price_router.routes)

# 个人资料 + 账户安全（Claude 式个人资料/账户/设备与会话/动态头像）：同款挂法，鉴权复用 current_user。
from poc_pharma.profile_api import router as profile_router  # noqa: E402

app.router.routes.extend(profile_router.routes)

# 内容中心（草稿库/发布安全闸/发布审批/成片/工程包/素材包）：同款挂法，鉴权复用 current_user。
from poc_pharma.content_api import router as content_router  # noqa: E402

app.router.routes.extend(content_router.routes)

# 素材库 + 素材自动识别（专业视频）：同款挂法，鉴权与可见范围沿用内容中心。
from poc_pharma.media_library_api import router as media_library_router  # noqa: E402

app.router.routes.extend(media_library_router.routes)

# 内容中心大文件素材（专业视频全做）：分片断点续传 / 桌面直读 / 服务器文件夹导入，同款挂法。
from poc_pharma.content_upload_api import router as content_upload_router  # noqa: E402

app.router.routes.extend(content_upload_router.routes)

# 对话中枢大文件分片续传（手机拍的大视频）：建上传 / 收片 / 收尾 / 进度 / 取消，同款挂法。
from poc_pharma.chat_upload_api import router as chat_upload_router  # noqa: E402

app.router.routes.extend(chat_upload_router.routes)

# 对话剪辑路 A v1（专业视频）：成片区「剪辑描述」直接点改 + 草稿预览 / 出终版 / 撤回，同款挂法。
from poc_pharma.video_edit_api import router as video_edit_router  # noqa: E402

app.router.routes.extend(video_edit_router.routes)

# 本机出片 + 素材本地优先：员工电脑上的应用端登记 / 心跳 / 领单 / 回传终版；原片留在员工电脑、服务器只收代理与截图。同
# 款挂法，鉴权复用 current_user + 电脑密钥。
from poc_pharma.local_render_api import router as local_render_router  # noqa: E402

app.router.routes.extend(local_render_router.routes)

# MCP 接入首批（只读：公司文件服务器 / 云存储）：设置页「已接入的 MCP」——看 / 停用 / 填云存储连接信息，全部老板专属；新
# 增服务器只能厂商随版本登记（shared/mcp_registry），这里没有添加端点。同款挂法。
from poc_pharma.mcp_api import router as mcp_router  # noqa: E402

app.router.routes.extend(mcp_router.routes)

# Argus 安全与隐私值守（只老板）：总览/动态/问答/设置/体检报告 + 紧急锁定与定点下线（确认卡）+ 数据去向 + 个人信息。同款挂法。
from poc_pharma.argus_actions_api import router as argus_actions_router  # noqa: E402
from poc_pharma.argus_api import router as argus_router  # noqa: E402
from poc_pharma.argus_egress_api import router as argus_egress_router  # noqa: E402
from poc_pharma.argus_privacy_api import router as argus_privacy_router  # noqa: E402

app.router.routes.extend(argus_router.routes)
app.router.routes.extend(argus_actions_router.routes)
app.router.routes.extend(argus_egress_router.routes)
app.router.routes.extend(argus_privacy_router.routes)

# 对话里控制系统（三档：直接办/确认卡/本人办）
from poc_pharma.sys_actions_api import router as sys_actions_router  # noqa: E402

app.router.routes.extend(sys_actions_router.routes)
# 查以前的对话（照 Claude 的 conversation_search / recent_chats·同事工具 → 内部接口·只查会话本人的对话中枢）
from poc_pharma.past_chats_api import router as past_chats_router  # noqa: E402

app.router.routes.extend(past_chats_router.routes)
# 单据 / 表格 / 图表识别（表格还原成 Excel、票据拆字段确认后入台账等·逻辑在 doc_api）。同款挂法。
from poc_pharma.doc_api import router as doc_router  # noqa: E402

app.router.routes.extend(doc_router.routes)
# AI 用语音回答（本机合成·没有本机声音时前端用设备自带朗读）。同款挂法。
from poc_pharma.voice_api import router as voice_router  # noqa: E402

app.router.routes.extend(voice_router.routes)
# 权限设置（c：老板按角色、按人勾选能用哪些功能）
from poc_pharma.capability_api import router as capability_router  # noqa: E402

app.router.routes.extend(capability_router.routes)
# 组织架构（只是数据，不改任何判定）：部门树 / 设上级 / 表格导入。同款挂法。
from poc_pharma.org_api import router as org_router  # noqa: E402

app.router.routes.extend(org_router.routes)
# （118–127·115：专项小助手 / 面谈纪要 / 询盘分配 / 自动触发 / 小应用 / 会议问题 / 潜在客户 / 客服预约 / 手机版）：路由
# 与后台循环都由 poc_pharma/biz_extras 统一给出（逻辑在各自模块）。同款挂法。
from poc_pharma import biz_extras as _biz_extras  # noqa: E402

app.router.routes.extend(_biz_extras.routes())
# 组织架构：上级看自己团队的工作元数据（只读 audit_log·绝不读聊天原文）。同款挂法。
from poc_pharma.team_api import router as team_router  # noqa: E402

app.router.routes.extend(team_router.routes)
# 组织架构：额度设置（角色级 + 个人级·只老板·再验身）。同款挂法。
from poc_pharma.quota_api import router as quota_router  # noqa: E402

app.router.routes.extend(quota_router.routes)
# 组织架构：上级 / 管理员下发、管理员、一键收回、代批、临时破例清单。同款挂法。
from poc_pharma.grant_api import router as grant_router  # noqa: E402

app.router.routes.extend(grant_router.routes)
# 自动化分级 / 熔断 / 大额线 / 审批规则积木 / AI 工作日志与可撤销的自动操作。同款挂法。
from poc_pharma.governance_api import router as governance_router  # noqa: E402

app.router.routes.extend(governance_router.routes)
# 同事性格养成：设置页「同事性格」（老板）+ 个人资料「同事记住的你的习惯」（本人）。同款挂法。
from poc_pharma.colleague_habits_api import router as colleague_habits_router  # noqa: E402

app.router.routes.extend(colleague_habits_router.routes)
# 记忆把关：设置页「待你处理的业务做法」「与公司规矩冲突的记忆」（只老板）。同款挂法。
from poc_pharma.memory_guard_api import router as memory_guard_router  # noqa: E402

app.router.routes.extend(memory_guard_router.routes)
# 同事写的程序只在隔离的计算容器里跑——内部接口 + 老板「计算记录」。同款挂法。
from poc_pharma.compute_api import router as compute_router  # noqa: E402

app.router.routes.extend(compute_router.routes)
# 一句话搜所有东西：资料 / 图片 / 录音 / 视频片段 / 素材库 / 以前的对话一起搜（本机检索·按人过滤）。同款挂法。
from poc_pharma.unified_search_api import router as unified_search_router  # noqa: E402

app.router.routes.extend(unified_search_router.routes)
# 改过就越用越准：按企业记住人纠正过的识别结果。同款挂法。
from poc_pharma.recognition_api import router as recognition_router  # noqa: E402

app.router.routes.extend(recognition_router.routes)
# 进销存 / 财务软件对接（只读）：导入预览之后的改列对应 / 确认导入 / 批次撤销续跑 + 官方接口连接与同步。同款挂法。
from poc_pharma.erp_api import router as erp_router  # noqa: E402

app.router.routes.extend(erp_router.routes)
# 计算沙箱的模板 / 口径 / 算法库 / 我的计算记录 / 定时重算 / 数据快照（界面接口·全部过角色判定）。同款挂法。
from poc_pharma.compute_lib_api import router as compute_lib_router  # noqa: E402

app.router.routes.extend(compute_lib_router.routes)
# 商业化：在线充值 / 充值记录 / 申请开票（只老板·金额以中央档位表为准）。同款挂法。
from poc_pharma.commerce_api import router as commerce_router  # noqa: E402

app.router.routes.extend(commerce_router.routes)
# AI 同事月度表现报告（老板 / 经理·只读·只有次数与积分）。同款挂法。
from poc_pharma.ai_report_api import router as ai_report_router  # noqa: E402

app.router.routes.extend(ai_report_router.routes)
# 工单（人人可提·老板看全公司）与帮助中心。同款挂法。
from poc_pharma.support_api import router as support_router  # noqa: E402

app.router.routes.extend(support_router.routes)
# 业务全景：时间线 / 当前状态与为什么 / 待确认对齐 / 企业规矩 / 集团主体与汇率 + 同事工具内部接口。同款挂法。
from poc_pharma.bizview_api import router as bizview_router  # noqa: E402

app.router.routes.extend(bizview_router.routes)

# 数据中枢：字段映射 / 企业自定义属性 / 跨系统报表 / 数据质量体检（建在业务视图 shared/bizview 上·只读）
from poc_pharma.datahub_api import router as datahub_router  # noqa: E402

app.router.routes.extend(datahub_router.routes)

# ERP 之上的经营增值：「经营提醒」四栏（异常 / 补货 / 应收 / 比价）+ 催收起草 + 「凭证草稿」（只起草不记账）。同款挂法。
from poc_pharma.insights_api import router as insights_router  # noqa: E402

app.router.routes.extend(insights_router.routes)
# 开放接口：「设置 → 开放接口」钥匙管理（只老板·建 / 作废 / 轮换要再验身）+ 企业系统拿钥匙调的 /v1（每个接口都是现有函
# 数的薄封装·权限 / 价格红线 / 审批 / 积分 / 注入防护照旧）。同款挂法。
from poc_pharma.open_api import router as open_api_router  # noqa: E402
from poc_pharma.open_api_admin import router as open_api_admin_router  # noqa: E402

app.router.routes.extend(open_api_admin_router.routes)
app.router.routes.extend(open_api_router.routes)
# 员工自己的 AI 工具接入用的远程 MCP 入口（/mcp·个人接入令牌·权限 = 本人）+ 个人资料里的令牌管理。同款挂法。
from poc_pharma.mcp_server import router as mcp_server_router  # noqa: E402

app.router.routes.extend(mcp_server_router.routes)

# 使用情况上报预览 / 真凭证上线验收自检（只老板·只读·不发任何对外消息）。同款挂法。
from poc_pharma.c10_api import router as c10_router  # noqa: E402

app.router.routes.extend(c10_router.routes)

# 界面出错时把出错的位置与类型发给服务方（只有页面名 / 组件名 / 错误类型 / 版本号·老板可关）。同款挂法。
from poc_pharma.ui_error_api import router as ui_error_router  # noqa: E402

app.router.routes.extend(ui_error_router.routes)

# CRM 连接（HubSpot / Salesforce / Zoho / Pipedrive / Dynamics 365 / 纷享销客 / 销售易）——系统页「CRM」一组 +同事起草回
# 写的内部接口（只出确认卡）。凭证没配 = 即将开放·一个请求都不发给对方。同款挂法。
from poc_pharma.crm_api import router as crm_router  # noqa: E402

app.router.routes.extend(crm_router.routes)

# 连接中心——聊天渠道 / 发布平台 / CRM / 进销存财务 / 邮件短信一页看状态（只调各模块原有状态接口·只老板）。
from poc_pharma.connections_api import router as connections_router  # noqa: E402

app.router.routes.extend(connections_router.routes)

# a：Pydantic 校验失败默认吐 errors.pydantic.dev 结构——前端会原样弹给老板（泄技术栈）。统一转成人话；细节进日志。随端点
# Pydantic 化推进，这层兜底是前置条件。
from fastapi.exceptions import RequestValidationError  # noqa: E402


@app.exception_handler(RequestValidationError)
async def _friendly_422(request, exc):  # noqa: ANN001, ANN202
    print(f"[422] {request.url.path}: {exc.errors()[:3]!r}")
    if str(request.url.path).startswith("/v1/"):   # 开放接口：回包结构稳定（与 open_api 的错误同一个形状）
        return JSONResponse(status_code=422, content={"ok": False, "error": {
            "code": "bad_request", "message": "请求参数格式不正确，请对照接口文档检查字段"}})
    return JSONResponse(status_code=422, content={"detail": "请求参数格式不正确，请刷新页面后重试"})

# 桌面端自动更新源（electron-updater generic）：托管 /updates/latest.yml + 安装包 + .blockmap。目录由宿主挂载（
# docker-compose 把 ./updates → /app/updates）；不存在则不挂（向后兼容·不报错）。StaticFiles 支持 Range 请求 →
# electron-updater 差量下载(.blockmap)可用。桌面更新闸：FF_UPDATES_GATE=1 时公开路径拒发桌面件（403），只走
# /updates/d/{签名token}/ 短时通行证（App 登录后向后端换取·停用客户拿不到）。
# server/* 服务端镜像包**同样进闸**（原来匿名可下=整套产品镜像任何人离线逆向、停用企业照拿）——走 /updates/d/{服务端取货
# 证}/server/<文件名>（网关发清单时附给已验身份的实例·与桌面证不同签名域）；deploy/* 装机引导（第三方安装器）仍公开。详
# 见 shared/server_feed.py。
from fastapi.responses import FileResponse as _FileResponse  # noqa: E402
from fastapi.staticfiles import StaticFiles  # noqa: E402

from poc_pharma.shared import server_feed as _server_feed  # noqa: E402
from poc_pharma.shared import update_feed as _update_feed  # noqa: E402

_updates_dir = os.environ.get("UPDATES_DIR", "/app/updates")
_SERVER_OPEN_TASKS: set = set()


def _server_open_window_alarm(rel: str) -> None:
    """过渡放行窗口内的裸下载：每次都记（服务方后台告警自带节流）——窗口是给旧更新器留的后门，不能静默。"""
    try:
        from poc_pharma.shared import alert_notify
        t = asyncio.create_task(alert_notify.alert(
            "⚠️ 服务端镜像走了过渡放行窗口（裸下载）",
            f"公开路径 {rel[:120]} 在 UPDATES_SERVER_OPEN_UNTIL 窗口内被不带取货证地下载。"
            "全部客户机升到 1.3.72 后请清掉该窗口。",
            key="updates:server_open", throttle_sec=600))
        _SERVER_OPEN_TASKS.add(t)
        t.add_done_callback(_SERVER_OPEN_TASKS.discard)
    except Exception:  # noqa: BLE001 告警失败不影响发文件
        pass


class _GatedUpdates(StaticFiles):
    """闸开时桌面件与 server/* 镜像包都走签名通道，公开路径 403；其余（deploy/* 等）照旧直发。"""

    async def __call__(self, scope, receive, send):  # noqa: ANN001
        # starlette 1.3.x：mount 后 scope["path"] 是全路径、前缀在 root_path——取相对路径再判
        path = scope.get("path", "") or ""
        root = scope.get("root_path", "") or ""
        rel = path[len(root):] if root and path.startswith(root) else path
        # 审计红级(两轮):**别自己拼归一化**——第一次修用绝对路径 normpath,而 StaticFiles 用相对路径(POSIX 绝对路径会吃掉开头的
        # `..`,相对路径不会)→ `/updates/../updates/latest.yml`在闸里被抹成「带子目录」放行、在 StaticFiles 那儿 realpath 又走回
        # 目录内正常发文件,洞还在。根治:**按它最终要发的那个文件判**——用与 lookup_path 完全相同的解析(相对 normpath →
        # join(directory) → realpath),只要落点是 updates 根目录下的桌面件就 403。任何 ./ ../ 双斜杠组合都不可能再产生解释差;
        # deploy/ 子目录天然不受影响。T-06：server/ 子目录按同一套解析判（落点在 <root>/server/ 之下即镜像包面），闸开 403。
        desktop_gate = _update_feed.gate_on()
        server_gate = _server_feed.gate_on()
        if scope.get("type") == "http" and (desktop_gate or server_gate):
            gated = ""
            try:
                _p = os.path.normpath(os.path.join(*rel.split("/"))) if rel.strip("/") else ""
                _dirs = getattr(self, "all_directories", None) or [getattr(self, "directory", "")]
                for _d in _dirs:
                    if not _d:
                        continue
                    _root = os.path.realpath(str(_d))
                    _full = os.path.realpath(os.path.join(str(_d), _p))
                    if (desktop_gate and os.path.dirname(_full) == _root
                            and _update_feed.is_desktop_asset(os.path.basename(_full))):
                        gated = "desktop"
                        break
                    if server_gate and _full.startswith(os.path.join(_root, "server") + os.sep):
                        gated = "server"
                        break
            except Exception:  # noqa: BLE001 解析异常 → 退回保守判定(按原始相对路径)
                if desktop_gate and _update_feed.is_desktop_asset(rel):
                    gated = "desktop"
                elif server_gate and rel.strip("/").startswith("server/"):
                    gated = "server"
            if gated == "server" and _server_feed.open_window_active():
                _server_open_window_alarm(rel)       # 过渡窗口：放行但必须留痕
                gated = ""
            if gated:
                resp = JSONResponse({"detail": "该资源需通过签名更新通道获取"}, status_code=403)
                await resp(scope, receive, send)
                return
        await super().__call__(scope, receive, send)


# include_in_schema=False：GET+HEAD 双注册共用 operationId → 生成 TS 重复标识符；本路由是签名下载通道非前端类型面，不进
# OpenAPI。
@app.api_route("/updates/d/{token}/{fname}", methods=["GET", "HEAD"], include_in_schema=False)
async def gated_desktop_asset(token: str, fname: str):  # noqa: ANN201
    """签名通道：验短时通行证后发桌面件（GET+HEAD·FileResponse 原生支持 Range 断点续传，
    electron-updater 差量/续传可用；部分客户端下载前会先 HEAD 探测，故一并接）。"""
    if not _update_feed.verify_token(token):
        return JSONResponse({"detail": "通行证无效或已过期"}, status_code=403)
    # 只发 updates 根目录的桌面件；basename 化 + 白名单双保险（无路径穿越面）
    safe = os.path.basename(fname)
    if safe != fname or not _update_feed.is_desktop_asset(safe):
        return JSONResponse({"detail": "不支持的文件"}, status_code=404)
    fpath = os.path.join(_updates_dir, safe)
    if not os.path.isfile(fpath):
        return JSONResponse({"detail": "文件不存在"}, status_code=404)
    return _FileResponse(fpath)


@app.api_route("/updates/d/{token}/server/{fname}", methods=["GET", "HEAD"], include_in_schema=False)
async def gated_server_asset(token: str, fname: str):  # noqa: ANN201
    """服务端镜像签名通道：验服务端取货证（与桌面证不同签名域）后发 updates/server/ 下的白名单镜像包。GET+HEAD·FileResponse
    原生 Range → 更新器 `curl -C -` 跨轮续传可用。"""
    if not _server_feed.verify_token(token):
        return JSONResponse({"detail": "通行证无效或已过期"}, status_code=403)
    safe = os.path.basename(fname)
    if safe != fname or not _server_feed.is_server_asset(safe):
        return JSONResponse({"detail": "不支持的文件"}, status_code=404)
    fpath = os.path.join(_updates_dir, "server", safe)
    if not os.path.isfile(fpath):
        return JSONResponse({"detail": "文件不存在"}, status_code=404)
    return _FileResponse(fpath)


if os.path.isdir(_updates_dir):
    app.mount("/updates", _GatedUpdates(directory=_updates_dir), name="updates")

from poc_pharma.shared import edition as _edition  # noqa: E402

_cors_origins = [
    o.strip()
    for o in os.environ.get(
        "DASHBOARD_CORS_ORIGINS",
        # 社区版不信任我方的任何域名：默认只放本机开发页，自己的域名自己写
        "http://localhost:5173" if _edition.is_community()
        else "http://localhost:5173",
    ).split(",")
    if o.strip()
]
# 需要按规则放行一批域名时配 DASHBOARD_CORS_REGEX；不配 = 只认上面的精确名单
_cors_regex = os.environ.get("DASHBOARD_CORS_REGEX") or None if not _edition.is_community() else (os.environ.get("DASHBOARD_CORS_REGEX") or None)
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_origin_regex=_cors_regex,
    # 只放 GET/POST → 浏览器对网页版（web. → app. 跨域）的 PUT/DELETE 预检直接 400，前端只看到「连不上服务器」——删对话/删资
    # 料/改资料/二次验证与受信任设备开关/内容中心改稿删稿等 18 处网页上全坏（桌面版 webSecurity 关着所以没事）。来源仍是精
    # 确白名单 + 正则，放开方法不放宽来源。
    allow_methods=["GET", "POST", "PUT", "DELETE", "PATCH"],
    # 分片续传的逐片校验头 X-Chunk-Sha256、流式失败兜底重发的 X-Ask-Retry 原来没登记 → 网页版（跨域）预检被拒= 内容中心 /
    # 对话中枢的分片上传与「兜底重发」在网页上发不出去（桌面版 webSecurity 关着所以没事）
    allow_headers=["X-Dashboard-Token", "X-Session-Token", "Content-Type", "X-Chunk-Sha256", "X-Ask-Retry"],
    allow_credentials=True,  # 允许跨域带 session cookie（前端主要用 X-Session-Token header 带回）
    # 跨站前端（Vercel 演示）也要读得到「第二步 / 再验身 / 断供分型」这几个结构化头；同源入口本就能读
    expose_headers=["X-QK-402", "X-QK-Device-Verify", "X-QK-2FA", "X-QK-2FA-Setup", "X-QK-Reauth", "X-QK-Reauth-Mode"],
)


# ===== 飞书 Webhook 入口（第 1 步：接收 + 打印）=====
# 复用现成 FeishuWebhook（已含 url_verification 验证回调 + 事件路由）。
# 本步只验证「飞书消息能进来」，暂不接 4 Agent（留待联调步）。
feishu_webhook = FeishuWebhook()

ORCHESTRATOR_URL = os.environ.get("ORCHESTRATOR_URL", "http://localhost:8104/ask")
_feishu_client = FeishuClient(mock_mode=False)



# ===== 多机器人路由：按飞书 app_id 分发到对应内部 Agent + 用对应身份回复 =====
# 4 个内部 Agent 各有独立飞书 app（内部群/工作台用）。app_id → (该 Agent 的 /ask URL, 该 app 身份的 FeishuClient)。没配
# 的 app（还没建/没填 .env）自动不注册 → 落到兜底 Nova = 完全兼容现状(单 bot)。
def _build_agent_routes() -> dict[str, dict[str, Any]]:
    routes: dict[str, dict[str, Any]] = {}

    def _add(name: str, id_env: str, secret_env: str, url_env: str, url_default: str) -> None:
        app_id = os.environ.get(id_env, "").strip()
        secret = os.environ.get(secret_env, "").strip()
        if not (app_id and secret):
            return  # 未配置则不注册（优雅降级到兜底 Nova）
        routes[app_id] = {
            "name": name,
            "url": os.environ.get(url_env, url_default),
            "client": FeishuClient(app_id=app_id, app_secret=secret, mock_mode=False),
        }

    _add("sales", "FEISHU_SALES_APP_ID", "FEISHU_SALES_APP_SECRET", "SALES_URL", "http://sales:8000/ask")
    _add("client", "FEISHU_CLIENT_APP_ID", "FEISHU_CLIENT_APP_SECRET", "CLIENT_URL", "http://client:8000/ask")
    _add("cockpit", "FEISHU_COCKPIT_APP_ID", "FEISHU_COCKPIT_APP_SECRET", "COCKPIT_URL", "http://cockpit:8000/ask")
    _add("orchestrator", "FEISHU_ORCHESTRATOR_APP_ID", "FEISHU_ORCHESTRATOR_APP_SECRET", "ORCHESTRATOR_URL", ORCHESTRATOR_URL)
    # Ann 对内面：建好飞书应用填 env 后自动点亮——进群即是第 5 位同事
    _add("concierge", "FEISHU_CONCIERGE_APP_ID", "FEISHU_CONCIERGE_APP_SECRET", "CONCIERGE_URL", "http://concierge:8000/ask")
    # 小秘（第 6 位·老板私人秘书）：建好飞书应用填 env 后点亮——老板可在飞书 @小秘
    _add("secretary", "FEISHU_SECRETARY_APP_ID", "FEISHU_SECRETARY_APP_SECRET", "SECRETARY_AGENT_URL", "http://secretary:8000/ask")
    # Argus（第 7 位·安全值守）：问答在 main 里跑（不起新容器）——webhook 认出是它后直接交 argus_bot，url 不用
    _add("argus", "FEISHU_ARGUS_APP_ID", "FEISHU_ARGUS_APP_SECRET", "ARGUS_URL", "")
    # Nova 仍可能用原始 FEISHU_APP_ID(cli_aa9e...) → 映射到 orchestrator（复用兜底身份）
    orig = os.environ.get("FEISHU_APP_ID", "").strip()
    if orig and orig not in routes:
        routes[orig] = {"name": "orchestrator", "url": ORCHESTRATOR_URL, "client": _feishu_client}
    print(f"[Webhook] 多机器人路由已注册: {[(v['name'], k) for k, v in routes.items()]}")
    return routes


_AGENT_ROUTES = _build_agent_routes()

# 开箱自动化：客户配置助手回传的凭证（Redis）热加载成新路由——不用改 .env 重启。env 配置的路由恒在（只增不覆盖 env 来源）；
# 验签 token 同步追加。60s 循环兜底 + 保存即触发。
_ROLE_URL_ENV = {
    "sales": ("SALES_URL", "http://sales:8000/ask"),
    "client": ("CLIENT_URL", "http://client:8000/ask"),
    "cockpit": ("COCKPIT_URL", "http://cockpit:8000/ask"),
    "orchestrator": ("ORCHESTRATOR_URL", ORCHESTRATOR_URL),
    "concierge": ("CONCIERGE_URL", "http://concierge:8000/ask"),
    "secretary": ("SECRETARY_AGENT_URL", "http://secretary:8000/ask"),
    "argus": ("ARGUS_URL", ""),   # 安全值守：webhook 里直接交 argus_bot（不转发到任何 /ask）
}


async def _refresh_bot_routes() -> None:
    from poc_pharma.shared import feishu_provision
    creds = await feishu_provision.load_all()
    if not creds:
        return
    tokens: set[str] = set()
    for role, c in creds.items():
        url_env, url_default = _ROLE_URL_ENV.get(role, ("ORCHESTRATOR_URL", ORCHESTRATOR_URL))
        app_id, secret = c["app_id"], c["app_secret"]
        if c.get("verify_token"):
            tokens.add(c["verify_token"])
        existing = _AGENT_ROUTES.get(app_id)
        if existing is not None and getattr(existing.get("client"), "app_secret", None) == secret:
            continue   # 已注册且凭证没变
        _AGENT_ROUTES[app_id] = {
            "name": role,
            "url": os.environ.get(url_env, url_default),
            "client": FeishuClient(app_id=app_id, app_secret=secret, mock_mode=False),
        }
        print(f"[Webhook] 开箱凭证热加载: {role} → {app_id}")
    if tokens:
        feishu_webhook.add_runtime_tokens(tokens)


def _route_for(app_id: str) -> dict[str, Any]:
    """按 app_id 取路由；未知/未注册 → 兜底 Nova(有输出过滤=价格红线安全)。"""
    route = _AGENT_ROUTES.get(app_id)
    if route is None:
        if app_id:
            print(f"[Webhook] 未知 app_id={app_id!r}，兜底 Nova")
        return {"name": "orchestrator-fallback", "url": ORCHESTRATOR_URL, "client": _feishu_client}
    return route


async def _ask_agent(
    url: str, text: str, chat_id: str = "", content: list[dict[str, Any]] | None = None,
    operator: str = "",
) -> str:
    """把用户输入交给指定 Agent 的 /ask，拿回回复文字。

    chat_id 透传给 Agent 作 session_id：反问后记住原始意图，下一轮历史回放（修「答品名丢意图」bug）。content：多模态内
    容块（图片/PDF/视频帧等）；text 是 derived_text（转写/抽取文字，价格红线靠它过风控）。operator：发起人 open_id（操
    作归因），下游写台账「操作者」字段。
    """
    try:
        # 共享连接池复用到下游 Agent 的连接；LLM 可能慢，单次给 180s。透传 x-trace-id，让 main→orchestrator 跨服务串成同一条
        # trace（observability 中间件已支持接收 x-trace-id；原来不发，两段 trace 断开）。
        from poc_pharma.shared import internal_auth
        from poc_pharma.shared.observability import current_trace_id
        _tid = current_trace_id()
        _headers = dict(await internal_auth.headers())   # 内部服务令牌
        if _tid:
            _headers["x-trace-id"] = _tid
        resp = await get_client().post(
            url,
            json={"message": text, "chat_id": chat_id, "content": content, "operator": operator},
            timeout=180.0, headers=_headers or None,
        )
        resp.raise_for_status()
        data = resp.json()
        return str(data.get("reply", "")) or "（助理暂时没有返回内容）"
    except Exception as exc:
        print(f"[Webhook] 调用 Agent 失败 {url}: {exc!r}")
        return "抱歉，助理暂时无法响应，请稍后再试。"


async def _send_reply(
    fc: FeishuClient, chat_id: str, text: str, *, as_card: bool = False
) -> str | None:
    """用指定身份(fc)把回复发回飞书。失败只记录，不让 webhook 崩。

    as_card=True 走富卡片(JSON 2.0,card_render)：**加粗**/表格/高亮提示块/署名脚注
    真正渲染;卡片被拒时回退纯文本,保证回复不丢。ACK 等短文案用纯文本即可。
    返回 message_id（流式 A2 用来后续 PATCH 同一张卡片）；失败返回 None。
    """
    if not chat_id or not text:
        return None

    async def _post(msg_type: str, content: str) -> dict[str, Any]:
        return await fc.call_api(
            "POST",
            "/im/v1/messages?receive_id_type=chat_id",
            {"receive_id": chat_id, "msg_type": msg_type, "content": content},
        )

    try:
        if as_card:
            result = await _post("interactive", rich_card_content(text))
            if result.get("code") != 0:  # 卡片被拒 → 回退纯文本,别丢回复
                print(f"[Webhook] 卡片失败 {result.get('code')} {result.get('msg')}，回退纯文本")
                result = await _post("text", json.dumps({"text": text}, ensure_ascii=False))
        else:
            result = await _post("text", json.dumps({"text": text}, ensure_ascii=False))
        if result.get("code") == 0:
            print(f"[Webhook] 已发回飞书 | chat_id={chat_id}")
            return str((result.get("data") or {}).get("message_id") or "") or None
        print(f"[Webhook] 发飞书失败 | {result.get('code')} {result.get('msg')}")
    except Exception as exc:
        print(f"[Webhook] 发飞书异常: {exc!r}")
    return None


async def _update_card(fc: FeishuClient, message_id: str, text: str) -> bool:
    """PATCH 更新已发卡片的内容（流式 A2：打字机效果靠反复更新同一张卡）。"""
    try:
        result = await fc.call_api(
            "PATCH", f"/im/v1/messages/{message_id}", {"content": rich_card_content(text)}
        )
        return result.get("code") == 0
    except Exception as exc:
        print(f"[Webhook] 卡片更新异常: {exc!r}")
        return False


async def _ask_agent_stream(
    url: str, text: str, chat_id: str, content: list[dict[str, Any]] | None,
    fc: FeishuClient, card_msg_id: str, operator: str = "",
) -> str | None:
    """流式问 Agent（/ask_stream SSE），边收安全快照边节流 PATCH 卡片。

    成功返回最终全文（卡片已更新为终稿）；任何失败返回 None → 调用方回退整段路径。
    快照在 Agent 内已帧帧过 filter_rx_price（价格红线），这里只管展示与节流（≥0.7s/次）。
    operator：发起人 open_id（操作归因），随 body 透传到下游写台账。
    """
    import time as _time

    stream_url = url.replace("/ask", "/ask_stream")
    last = 0.0
    full: str | None = None
    try:
        from poc_pharma.shared import internal_auth
        async with get_client().stream(
            "POST", stream_url,
            json={"message": text, "chat_id": chat_id, "content": content, "operator": operator},
            timeout=180.0, headers=await internal_auth.headers(),   # 内部服务令牌
        ) as resp:
            resp.raise_for_status()
            async for line in resp.aiter_lines():
                if not line.startswith("data: "):
                    continue
                evt = json.loads(line[6:])
                if evt.get("done"):
                    full = str(evt.get("full") or "")
                    break
                snap = str(evt.get("snapshot") or "")
                now = _time.monotonic()
                if snap and now - last >= 0.7:
                    last = now
                    await _update_card(fc, card_msg_id, snap)
        if full:
            # 终稿（Agent 末轮已过滤）。PATCH 失败（如卡片被拒/ACK 降级成了文本）→
            # 改发新消息兜底，绝不让回复丢；_send_reply 自身还有卡片→纯文本的再回退。
            if not await _update_card(fc, card_msg_id, full):
                await _send_reply(fc, chat_id, full, as_card=True)
            return full
        return None
    except Exception as exc:
        print(f"[Webhook] 流式失败将回退整段 {stream_url}: {exc!r}")
        return None

# 去重/幂等键：Redis SETNX 24h——进程重启不丢（重启窗口内飞书重发不再被重复处理）、多副本天然共享（HA 就绪）。Redis 不可
# 用 → 进程内兜底（原行为）。兜底从 set+clear() 改 deque 滚动——原来第 1001 条 clear() 一次清空前 1000 条，飞书重发窗口
# 内的事件会被重复处理。deque(maxlen) FIFO 淘汰最老的，永远保留最近 N 条。
from collections import deque  # noqa: E402

_DEDUP_MEM_MAX = 2000
_processed_event_ids: set[str] = set()
_processed_event_order: deque[str] = deque()
_dedup_redis_box: dict[str, Any] = {}


async def _get_dedup_redis() -> Any:
    if "r" not in _dedup_redis_box:
        import redis.asyncio as aioredis  # 懒导入

        _dedup_redis_box["r"] = aioredis.from_url(
            os.getenv("REDIS_URL", "redis://poc_pharma_redis:6379/0"),
            decode_responses=True, socket_connect_timeout=1, socket_timeout=1,
        )
    return _dedup_redis_box["r"]


def _memory_already_processed(event_id: str) -> bool:
    """进程内兜底去重（Redis 不可用时）。deque 滚动淘汰最老，保留最近 _DEDUP_MEM_MAX 条。"""
    if event_id in _processed_event_ids:
        return True
    _processed_event_ids.add(event_id)
    _processed_event_order.append(event_id)
    if len(_processed_event_order) > _DEDUP_MEM_MAX:
        _processed_event_ids.discard(_processed_event_order.popleft())
    return False


async def _already_processed(event_id: str) -> bool:
    """该 event_id 处理过返回 True（应跳过）。空 id 不去重。

    幂等键 = feishu:evt:{app_id}:{message_id}，SETNX 原子判重 + 24h TTL（飞书重发窗口
    远小于此）。超时 1s 快速失败走内存兜底，不拖慢 webhook 秒回。
    """
    if not event_id:
        return False
    try:
        r = await _get_dedup_redis()
        fresh = await r.set(f"feishu:evt:{event_id}", "1", nx=True, ex=86400)
        return not bool(fresh)
    except Exception:
        return _memory_already_processed(event_id)


async def _claim_bind_once(msg_id: str) -> bool:
    """飞书「绑定 <码>」跨 5 个 bot 只处理一次（按 msg_id，**不带 app_id**=跨 app 共享）。

    群里 5 个 bot 各收一份同一条消息，若都去消费一次性认领码会 race（头几个成功、其余报"已过期"
    刷屏）。这里 SETNX 抢锁，只第一个抢到的 bot 绑定+回执，其余静默。Redis 不可用→放行(单 bot 场景)。
    """
    if not msg_id:
        return True
    try:
        r = await _get_dedup_redis()
        return bool(await r.set(f"feishu:bind:{msg_id}", "1", nx=True, ex=120))
    except Exception:
        return True


# 即时回执：用户发来消息后子秒内先回这句，让人立刻看到「在处理了」，再补上完整答案（感觉快）。
# 价格红线安全：这是固定文案、无数字无产品名，不可能泄价；真实答案仍走 Agent 的 filter_rx_price 过滤后整段发。
_ACK_TEXT = "在的，我想想哈…💭"
# 慢类型（要本地 whisper/ffmpeg 预处理）的专属回执，像人那样说「在听/在看」。
_ACK_BY_KIND = {
    "audio": "好嘞，我听听您说啥…🎧",
    "media": "行，我看下这视频哈…🎬",
    "video": "行，我看下这视频哈…🎬",
}
# 慢任务用 create_task fire-and-forget；存一份引用防被 GC（同 enterprise_visual_gen 模式）。
_BG_TASKS: set[asyncio.Task] = set()
# 并发闸：限制同时跑的「本地 whisper/ffmpeg 重处理」数量，防多人同时发语音/视频把 GPU/CPU 打爆。超出的排队（用户已先收
# 到 ACK），不丢不崩。env MEDIA_CONCURRENCY 可调。默认 3→6（按 100 人公司调高·GPU 显存够则可再升；纯 CPU 回退时别设太高）。
_MEDIA_SEM = asyncio.Semaphore(int(os.getenv("MEDIA_CONCURRENCY", "6")))
# 知识库自动入库阈值：上传文档正文够长才存（小片段是噪声，不入库）。
_KB_MIN_INGEST_CHARS = int(os.getenv("KB_MIN_INGEST_CHARS", "120"))


async def _kb_ingest(chat_id: str, name: str, text: str, bot: str) -> None:
    """后台把上传文档存进知识库（切片+本地嵌入+入库），供以后反复检索。失败只记录。"""
    try:
        # ①走 whole 版才有超长自动分卷（新加的完整性校验会让撞上限的长文档整篇零入库，原来至少入前 400 片，用户侧毫无提示）；②
        # 飞书上传的文件以前完全不进文件台账 → 上线闸①对它全盲，直接违反铁律「一份都不许静默消失」。
        from poc_pharma.shared.knowledge_base import ingest_document_whole  # 懒加载（嵌入重依赖）

        res = await ingest_document_whole(chat_id, name, text, kind="file")
        ok = not res.get("skipped") and int(res.get("chunks") or 0) > 0
        try:
            from poc_pharma.shared import kb_intake_status
            await kb_intake_status.record(
                [{"name": name, "status": "ok" if ok else "failed",
                  "chunks": int(res.get("chunks") or 0),
                  "note": "；".join(str(x) for x in (res.get("issues") or []))
                          or str(res.get("note") or "")}],
                scope=chat_id, by=f"飞书:{bot}")
        except Exception:  # noqa: BLE001 记台账失败不反噬入库
            pass
        print(f"[KB] 入库 | bot={bot} chat_id={chat_id} src={name!r} chunks={res.get('chunks')}")
        # （B）：飞书发文件入库也触发行业自动识别（非投射端 no-op）。
        from poc_pharma.shared import soul_builder
        soul_builder.fire_and_forget([text[:2000]])
    except Exception as exc:
        print(f"[KB] 入库失败 | src={name!r}: {exc!r}")


def _spawn_kb_ingest(chat_id: str, name: str, text: str, bot: str) -> None:
    """fire-and-forget 入库（存引用防 GC），不阻塞给用户的回复。"""
    task = asyncio.create_task(_kb_ingest(chat_id, name, text, bot))
    _BG_TASKS.add(task)
    task.add_done_callback(_BG_TASKS.discard)


async def _process_message_bg(
    chat_id: str, route: dict[str, Any], message: dict[str, Any], *, send_ack: bool = True,
    operator: str = "",
) -> None:
    """后台处理：即时回执 → 多模态摄取 → 调 Agent（带内容块）拿过滤后回复 → 用该 Agent 身份发回飞书。

    一条路径吃所有类型：文字直接走；图片/PDF 转成 content blocks；语音/Office/视频转成文字/帧。
    价格红线不变：derived_text 过 risk_check，输出过 filter_rx_price（都在 agent 里）。
    send_ack=False：慢类型已在入队前先发过 ACK，这里不重复发。
    """
    mtype = message.get("message_type", "")
    print(f"[Webhook] 后台任务开始 | bot={route['name']} chat_id={chat_id} type={mtype}")
    # 私聊里也能「写程序算数」——登记这一轮是谁在问（只认私聊·按本系统绑定表认人·企业开了才登记·永不抛）
    if message.get("chat_type") == "p2p" and operator:
        from poc_pharma.shared import compute_im as _cim
        await _cim.note_turn_from("feishu", chat_id, operator, route["name"])
    # 4A 软停门：实例被远程停用(欠费)/license 到期 → bot 不干活，回一句暂停话术。价格红线正交。
    from poc_pharma.shared import instance_gate
    if not instance_gate.is_active():
        await _send_reply(route["client"], chat_id, instance_gate.suspend_message())
        return
    # 上线编排：建库未完成/老板没点上线 → 先不接活，回"建设中"。默认在线→现网不受影响。
    from poc_pharma.shared import go_live
    if not go_live.is_online():
        await _send_reply(route["client"], chat_id, go_live.offline_message())
        return
    # P3 积分闸：该企业积分耗尽且缓冲已过 → 停。fail-open(系统/查不到/异常一律放行，绝不误伤)。
    # 投射部署：中央网关是唯一计费权威（余额不足时中央 402），本地库是幽灵钱包——绝不用它拦人，
    # 否则员工绑飞书后本地闸误停 bot（中央还有额度）。自托管(无 SOUL_REMOTE_URL)保持原样。
    from poc_pharma.shared import points
    if (operator and not points.is_projection_client()
            and not (await points.operator_state(operator)).get("ok", True)):
        await _send_reply(route["client"], chat_id,
                          "本企业 AI 额度（积分）已用尽，请联系管理员充值后继续使用。")
        return
    try:
        from poc_pharma.shared.feature_flags import ff

        # 流式（A2）：文本消息 + 开关开 → ACK 直接发成卡片，后续打字机式 PATCH 这张卡
        want_stream = send_ack and mtype == "text" and ff("STREAMING", default=True)
        ack_msg_id: str | None = None
        # 1) 即时回执（慢类型用「在听/在看」文案）
        if send_ack:
            ack_msg_id = await _send_reply(
                route["client"], chat_id, _ACK_BY_KIND.get(mtype, _ACK_TEXT),
                as_card=want_stream,
            )
        # 2) 摄取：飞书消息 → content_blocks + derived_text（永不抛）
        built = await build_multimodal_input(route["client"], message)
        derived, blocks, notes = built["derived_text"], built["content_blocks"], built["notes"]
        # 注入防护（防线4·飞书入站+多模态提取文本面）：飞书=内部群，按"不误伤老板正常说话"原则
        # 只扫+告警（可见性：有人往群里转投毒文档/截图注入→你能看见），不中和（enforce_for 内部=False）。价格红线正交。
        if derived:
            try:
                from poc_pharma.shared import injection_guard
                # 带 chat_id → 命中即给会话打污染标记（沉淀/蒸馏跳过该会话）
                await injection_guard.inspect(derived, source="feishu_internal", chat_id=chat_id)
            except Exception:  # noqa: BLE001 防护绝不反噬消息主链路
                pass
        # 成本可观测（评测闭环地基）：粗估这条给 Claude 的 input token，便于盯成本/验证优化
        _imgs = sum(1 for b in (blocks or []) if b.get("type") == "image")
        print(f"[Cost] kind={mtype} imgs={_imgs} ~est={estimate_input_tokens(blocks, derived)} tok")
        # 3) 既无文字也无内容块 = 纯提示/失败 → 直接把提示发给用户，不调 agent
        if not derived and not blocks:
            tip = "；".join(notes) or "这条消息我暂时没接住，麻烦换文字 / 语音 / 图片 / 文件 / 视频发我。"
            await _send_reply(route["client"], chat_id, tip)
            return
        # 4) 真实答复（含 filter_rx_price 过滤，走 Markdown 卡片）
        #    流式优先（A2）：边生成边更新 ACK 卡片；任何失败回退整段路径，回复绝不丢。
        reply = ""
        streamed = False
        if want_stream and ack_msg_id:
            full = await _ask_agent_stream(
                route["url"], derived, chat_id, blocks, route["client"], ack_msg_id,
                operator=operator,
            )
            if full:
                reply, streamed = full, True
        if not streamed:
            reply = await _ask_agent(route["url"], derived, chat_id, content=blocks, operator=operator)
        if notes:  # 把压缩/降采样/截断等提示附在末尾（不静默截断）
            reply = f"{reply}\n\n（备注：{'；'.join(notes)}）"
        # 日志收敛：不再打回复原文（含 OTC 价/客户名，SOC2 保密性）——只记长度
        print(f"[Webhook] {route['name']} 回复 | len={len(reply)}")
        if streamed:
            if notes and not await _update_card(route["client"], ack_msg_id, reply):
                # 流式终稿已 PATCH，带备注时再补一次；补失败改发新消息（不静默吞备注）
                await _send_reply(route["client"], chat_id, reply, as_card=True)
        else:
            await _send_reply(route["client"], chat_id, reply, as_card=True)
        # 员工发的是语音 → 文字照发，再补一条本机合成的语音（后台·没有本机声音就不发）
        from poc_pharma.feishu import voice_reply
        voice_reply.spawn_after_text(route["client"], chat_id, reply, message_type=mtype,
                                     operator=operator)   # 修复R2：按发起人那家企业的开关（后台里反查）
        # 【同行复核·】合规雷达（零 LLM）：群里同事的回复若踩了绝对化用语，Nova 像同事一样出来轻提醒（claim_guard 词表扫描，确
        # 定性、极少触发）。
        try:
            if message.get("chat_type") == "group" and not route["name"].startswith("orchestrator"):
                from poc_pharma.shared.claim_guard import scan_absolute_claims
                _hits = scan_absolute_claims(reply)
                if _hits:
                    _who = {"sales": "Aria", "client": "Iris", "cockpit": "Atlas"}.get(
                        route["name"].split("-")[0], "同事")
                    await _send_reply(
                        _feishu_client, chat_id,
                        f"小提醒：{_who}刚才那句提到「{_hits[0]}」，按合规咱们不作"
                        "绝对化承诺/疗效保证，对外口径以核实资料为准哈～\n\n—— 中控调度 Nova",
                    )
        except Exception:
            pass
        # 5) 知识库自动入库：上传的文档(有足够正文)异步存进 KB，供以后反复检索（不阻塞回复）。
        #    杀开关 FF_KB_AUTO_INGEST：嵌入/DB 出问题时单独关入库，问答主链路不受影响。
        from poc_pharma.shared.feature_flags import ff
        kb_text, kb_name = built.get("kb_text"), built.get("kb_name")
        if (kb_text and kb_name and chat_id and len(kb_text) >= _KB_MIN_INGEST_CHARS
                and ff("KB_AUTO_INGEST")):
            _spawn_kb_ingest(chat_id, kb_name, kb_text, route["name"])
        print(f"[Webhook] 后台任务完成 | chat_id={chat_id}")
    except Exception as exc:
        print(f"[Webhook] 后台任务异常: {exc!r}")
        try:
            await _send_reply(route["client"], chat_id, "抱歉，处理这条消息时出了点问题，麻烦再试一次。")
        except Exception:
            pass


async def _process_slow_media(
    chat_id: str, route: dict[str, Any], message: dict[str, Any], operator: str = ""
) -> None:
    """慢类型（语音/视频）专用：先立刻发 ACK（不占闸），再过并发闸排队做重处理。

    多人同时发 → 都秒收 ACK，重处理按 _MEDIA_SEM 上限排队，GPU/CPU 不被打爆。
    operator：发起人 open_id（操作归因），透传给 _process_message_bg。
    """
    try:
        await _send_reply(route["client"], chat_id, _ACK_BY_KIND.get(message.get("message_type", ""), _ACK_TEXT))
    except Exception:
        pass
    async with _MEDIA_SEM:  # 排队点：超过并发上限的在这等
        await _process_message_bg(chat_id, route, message, send_ack=False, operator=operator)


def _extract_message_text(message: dict[str, Any]) -> str:
    """从飞书消息里取出用户发的文字。

    飞书把文字放在 message.content 里，是一段 JSON 字符串，如 {"text": "查XX产品价格"}。
    """
    content = message.get("content", "")
    if not content:
        return ""
    try:
        parsed = json.loads(content)
    except (json.JSONDecodeError, TypeError):
        return ""
    text = parsed.get("text", "") if isinstance(parsed, dict) else ""
    return str(text)


# P1-e 飞书认领绑定：识别「绑定 <认领码>」并执行绑定
_BIND_RE = re.compile(r"^(?:绑定|绑定码|bind)\s*[:：]?\s*([A-Za-z0-9]{4,12})$")
# 裸码：整条消息就是一个 6 位认领码（issue_claim_code 用 gen_invite_code(6)）。
# 仅当它确实是有效认领码(peek Redis)时才当绑定 → 否则当普通聊天，绝不误判/误报错。
_BARE_CODE_RE = re.compile(r"^[A-Za-z0-9]{6}$")


def _parse_bind_code(message: dict[str, Any]) -> str | None:
    """从文本消息里抽**显式**认领码（带「绑定」前缀）。不是绑定指令 → None。"""
    from poc_pharma.feishu import colleague
    text = colleague.strip_mentions(_extract_message_text(message)).strip()
    m = _BIND_RE.match(text)
    return m.group(1) if m else None


async def _detect_bind_code(message: dict[str, Any]) -> str | None:
    """检测绑定意图：①「绑定 <码>」显式 → 直接返回；②整条就是个 6 位码且确为有效认领码
    (peek)→ 也当绑定(免输「绑定」二字)；其余 → None(走正常聊天)。"""
    explicit = _parse_bind_code(message)
    if explicit:
        return explicit
    from poc_pharma.feishu import colleague
    text = colleague.strip_mentions(_extract_message_text(message)).strip()
    if _BARE_CODE_RE.match(text):
        from poc_pharma.shared import webauth
        if await webauth.claim_code_valid(text):
            return text
    return None


# 飞书一键审批（老板在飞书回「批准 32」就能批·消息里不许出现命令行）。原正则把「同意 5 个点的方案」「通过 2 号方案」当
# 成批准 #5 / #2——改用 approval_gate 的严格口令（只认整句「批准 N」「驳回 N」·批注要用标点或空格隔开·「同意 / 通过 / 拒
# 绝」必须带 #·企业微信同一套）。


def _parse_approval_cmd(message: dict[str, Any]) -> tuple[bool, int, str] | None:
    """识别审批指令 → (是否批准, 单号, 备注)；不是审批指令 → None（走正常聊天）。"""
    from poc_pharma.feishu import colleague
    from poc_pharma.shared import approval_gate
    text = colleague.strip_mentions(_extract_message_text(message)).strip()
    return approval_gate.parse_decision_text(text)


def _approval_cmd_lang(message: dict[str, Any]) -> str:
    """E9-6：这句审批口令的语种（approve / reject → en·lulus / luluskan / tolak → ms·其余 zh）——回给批复人的那一句按它。"""
    from poc_pharma.feishu import colleague
    from poc_pharma.shared import approval_gate
    return approval_gate.decision_lang(colleague.strip_mentions(_extract_message_text(message)).strip())


def _approval_cmd_hint(message: dict[str, Any]) -> str:
    """像审批口令却没认出来 → 那句格式提示（与企业微信同一套·approval_gate.decision_hint）；不像 → ""。"""
    from poc_pharma.feishu import colleague
    from poc_pharma.shared import approval_gate
    text = colleague.strip_mentions(_extract_message_text(message)).strip()
    return approval_gate.decision_hint(text)


def _role_is_boss(open_id: str) -> bool:
    try:
        from poc_pharma.shared import rbac
        return bool(open_id) and rbac.role_of(open_id) == "boss"
    except Exception:  # noqa: BLE001
        return False


async def _do_feishu_approval(route: dict[str, Any], chat_id: str, open_id: str,
                              approved: bool, ticket: int, comment: str) -> None:
    """执行飞书审批：老板（按已绑定的角色表判定·绝不调通讯录）；组织架构 起，设了组织架构的企业里上级也能批**派给他、轮到他**
    的那一张（与网页同一个 can_decide）。失败给友好提示，绝不抛。"""
    from poc_pharma.shared import approval_gate, rbac

    def _loc(text: str) -> str:   # E9-6：回给批复人的那一句按口令的语种（中文口令 → 原句一字不变）
        return approval_gate.cmd_reply(text, str(route.get("cmd_lang") or "zh"))
    try:
        if rbac.role_of(open_id or "") != "boss":
            if await _feishu_chain_decide(route, chat_id, open_id, approved, ticket, comment):
                return
            await _send_reply(route["client"], chat_id,
                              _loc("审批需要老板本人来哦——如果你就是老板，先在后台「绑飞书」把账号绑上再回我。"))
            return
        by = rbac.name_of(open_id) or "老板"
        # 企业归因：多租户下按老板 open_id 派生 eid，绝不跨企业批别家单（单租户 None=不限）。
        from poc_pharma.shared import tenant
        _eid = await tenant.current_eid(operator=open_id or None)
        if approved:
            # 查不到单子类型 → 拒批（fail-closed）；对外发布单只能在内容中心预览里确认
            _kind = await approval_gate.agent_of(ticket, eid=_eid)
            if _kind is None:
                await _send_reply(route["client"], chat_id, _loc(f"审批单 #{ticket}：{approval_gate.LOOKUP_FAILED}。"))
                return
            _pv = approval_gate.PREVIEW_ONLY_AGENTS.get(_kind)
            if _pv:
                await _send_reply(route["client"], chat_id, _loc(f"审批单 #{ticket}：{_pv}"))
                return
        row = await approval_gate.decide(ticket, approved=approved, by=by, comment=comment, eid=_eid)
        if row is None:
            await _send_reply(route["client"], chat_id,
                              _loc(f"没找到待批的审批单 #{ticket}（可能已被处理过，后台「待我审批」可查全部）。"))
            return
        verdict = "✅ 已批准" if approved else "⛔ 已驳回"
        tail = ("我这就让经办同事继续办，办完在原会话里回。" if approved
                else "这单就不办了，我会如实回复经办同事。")
        await _send_reply(route["client"], chat_id, _loc(f"{verdict}审批单 #{ticket}（签名：{by}）。{tail}"))
        # 审批闭环：结果回执发给发起会话（原话术承诺「如实回复经办同事」但此前无实现）。自动续办：批准=系统替经办人重发原请求（
        # 含同群发起的单）·可能跑一两分钟 → 后台任务。
        if str(row.get("chat_id") or "") and (approved or str(row.get("chat_id")) != chat_id):
            _by_uid = await approval_gate.uid_of_open_id(open_id)   # 老板那一句结果按企业的老板名单给（找不到名单=批复人）

            async def _boss_back(line: str) -> bool:
                # 「结果没能送达经办人，请当面告知」原来只进网页通知中心——老板在飞书里批的就回到飞书：私聊里批的回这个私聊；群里批的先
                # 私信老板（Nova），私信不了再回这个群。
                if route.get("chat_type") == "group":
                    try:
                        from poc_pharma.feishu.group_post import dm_user
                        if open_id and await dm_user(open_id, line):   # 用老板绑定所经的那个机器人发
                            return True
                    except Exception:  # noqa: BLE001
                        pass
                return bool(await _send_reply(route["client"], chat_id, line))
            _bg = asyncio.get_running_loop().create_task(
                approval_gate.notify_requester(row, approved=approved, by=by, by_uid=_by_uid,
                                               boss_reply=_boss_back))
            _BG_TASKS.add(_bg)
            _bg.add_done_callback(_BG_TASKS.discard)
    except Exception as e:  # noqa: BLE001 - 审批异常给提示，不让 webhook 崩
        print(f"[Webhook] 飞书审批异常(忽略): {type(e).__name__}")
        await _send_reply(route["client"], chat_id, _loc("审批处理出了点小问题，请稍后再试或用后台「待我审批」。"))


async def _feishu_chain_decide(route: dict[str, Any], chat_id: str, open_id: str,
                               approved: bool, ticket: int, comment: str) -> bool:
    """非老板在飞书里回「批准 N」/「驳回 N」（组织架构）：只在本企业有组织架构时接手——按绑定关系认回账号（本地账号表·不调通讯
    录），与网页同一个判定，只能批轮到他的那一张。没有组织架构 / 认不出账号 → False（调用方照原来回「审批需要老板本人」
    ·逐字相同）。"""
    from poc_pharma.shared import approval_chain, approval_gate, org_route, rbac, tenant
    try:
        await org_route.refresh()
        from poc_pharma.shared import delegation, org_grants
        if not org_route.any_org() and not org_grants._S["deleg"]:   # 哪家都没设组织架构、也没有代批：一句库都不查，照原来回
            return False
        eid = await tenant.current_eid(operator=open_id or None)
        if not org_route.has_org(eid):
            # 组织架构：老板的代批人（企业没设组织架构也能有）——只认此刻有效的代批行
            uid0 = await approval_gate.uid_of_open_id(open_id or "") if org_grants._S["deleg"] else None
            if not uid0 or delegation.boss_acting(eid, int(uid0)) is None:
                return False
        uid = await approval_gate.uid_of_open_id(open_id or "")
        if not uid:
            return False
        by = rbac.name_of(open_id) or "审批人"
        reply, row = await approval_chain.decide_by_text(uid=int(uid), eid=eid, approved=approved, ticket=ticket,
                                                         comment=comment, by=by)
        await _send_reply(route["client"], chat_id,
                          approval_gate.cmd_reply(reply, str(route.get("cmd_lang") or "zh")))   # E9-6：按口令的语种
        if row is not None and str(row.get("chat_id") or ""):
            _bg = asyncio.get_running_loop().create_task(
                approval_gate.notify_requester(row, approved=approved, by=by, by_uid=int(uid)))
            _BG_TASKS.add(_bg)
            _bg.add_done_callback(_BG_TASKS.discard)
        return True
    except Exception as e:  # noqa: BLE001 - 判不了 = 照原来只认老板
        print(f"[Webhook] 飞书上级审批异常(按只老板): {type(e).__name__}")
        return False


# （多端审批同步借鉴）：飞书侧原来只认「批准 N」却查不了待批清单——问「有哪些待批」会掉进普通聊天分诊。审批命令确定性化
# （数据命令绝不丢给 AI）。
_APPROVAL_LIST_RE = re.compile(r"^(待审批|审批列表|待我审批|有(哪些|什么)(待批|待审批|要批)的?)$")


def _parse_approval_list_cmd(message: dict[str, Any]) -> bool:
    from poc_pharma.feishu import colleague
    text = colleague.strip_mentions(_extract_message_text(message)).strip()
    return bool(_APPROVAL_LIST_RE.match(text))


async def _do_feishu_approval_list(route: dict[str, Any], chat_id: str, open_id: str) -> None:
    """飞书回「待审批」→ 确定性列出未决审批单（仅 boss·零 LLM）。失败给友好提示，绝不抛。"""
    from poc_pharma.shared import approval_gate, rbac
    try:
        if rbac.role_of(open_id or "") != "boss":
            await _send_reply(route["client"], chat_id,
                              "审批清单只有老板本人能看哦——如果你就是老板，先在后台「绑飞书」把账号绑上再回我。")
            return
        from poc_pharma.shared import tenant
        _eid = await tenant.current_eid(operator=open_id or None)
        rows = await approval_gate.list_requests("PENDING", eid=_eid)
        if not rows:
            await _send_reply(route["client"], chat_id, "当前没有待批的审批单，都处理完啦。")
            return
        lines = ["📋 待您审批的单子："]
        for r0 in rows[:10]:
            t0 = str(r0.get("task_text") or "").replace("\n", " ")[:40]
            lines.append(f"#{r0.get('ticket_id')}｜{r0.get('reason') or ''}｜{t0}")
        if len(rows) > 10:
            lines.append(f"……还有 {len(rows) - 10} 张，后台「待我审批」可看全部。")
        lines.append("回「批准 单号」或「驳回 单号」即可处理。")
        text = "\n".join(lines)
        try:   # 价格红线文本侧兜底：任务原文若有人手打了品名+价格同现，出口抹价（非承重双保险）
            from poc_pharma.shared.rx_scrub import scrub_text
            text = await scrub_text(text)
        except Exception:  # noqa: BLE001
            pass
        await _send_reply(route["client"], chat_id, text)
    except Exception as e:  # noqa: BLE001
        print(f"[Webhook] 审批清单异常(忽略): {type(e).__name__}")
        await _send_reply(route["client"], chat_id, "清单没取出来，请稍后再试或用后台「待我审批」。")


async def _claim_bind_task(route: dict[str, Any], chat_id: str, open_id: str, code: str,
                           source_app_id: str, msg_id: str, union_id: str = "") -> None:
    """跨 bot 绑定单次执行 + 中控优先偏置（bug① 根：原先谁抢到锁谁绑，open_id 落进哪个应用的命名空间全凭 race 运气·建群拉老板
    /台账分享默认用中控 token，跨应用 open_id直接 cross app 被吞成 +0）。非中控 bot 等 1.5s 再抢锁：群里六 bot 同收一
    条绑定码时中控先到先得；私聊单 bot 场景只是多等 1.5s，绑定来源照实入库、下游按来源用对 token。"""
    if route.get("name") != "orchestrator":
        await asyncio.sleep(1.5)
    if await _claim_bind_once(msg_id):
        await _do_feishu_bind(route, chat_id, open_id, code, source_app_id, union_id=union_id)


async def _do_feishu_bind(route: dict[str, Any], chat_id: str, open_id: str, code: str,
                          source_app_id: str = "", *, union_id: str = "") -> None:
    """执行绑定：认领码→账号→绑 open_id（记录经手应用）→刷新 RBAC→飞书回执。失败也给友好提示，绝不抛。"""
    from poc_pharma.shared import rbac, webauth
    try:
        r = await webauth.bind_feishu_by_code(code, open_id, source_app_id)
        if "error" in r:
            await _send_reply(route["client"], chat_id, f"绑定失败：{r['error']}")
            return
        await _record_union_id(open_id, union_id)   # 绑定当场记下 union_id：别的机器人马上认得出（不用等回填）
        await rbac.refresh_roles_from_app_users()  # 本进程即时生效（chat 边界/判定用）
        try:   # 其它进程（各同事容器）几秒内跟上——回聘重绑的人别再被旧停用名单拦最长 60 秒
            from poc_pharma.shared import capability_policy
            await capability_policy.bump_roles()
        except Exception:  # noqa: BLE001
            pass
        _feishu_status_cache.pop(open_id, None)     # 账号状态缓存即时失效（停用的人重新绑了新账号）
        _feishu_canon_cache.clear()                 # 跨机器人认人的缓存也清（换绑后按新账号认）
        u = r["user"]
        role_cn = {"boss": "老板", "manager": "经理", "sales": "销售",
                   "ops": "运营", "default": "普通成员", "vendor": "厂商"}.get(u.get("role"), u.get("role"))
        tail = "" if u.get("status") == "active" else "（账号待审批/开通，通过后权限即生效）"
        # 老板绑定成功 → 顺手把他补拉进 AI 团队群（群建了但老板没绑=进不去，绑完自动进）。幂等·best-effort：群没建/无凭证静默
        # ok=False，绝不拖垮绑定回执。
        if u.get("role") == "boss":
            try:
                from poc_pharma.feishu import team_chat
                g = await team_chat.ensure_team_chat()
                if g.get("ok") and g.get("boss_added"):
                    tail += " 已把你拉进「Lucia AI 团队」群，去群里@任意同事就能派活。"
            except Exception:  # noqa: BLE001
                pass
        await _send_reply(
            route["client"], chat_id,
            f"✅ 已把你的飞书和账号 {u.get('account')} 绑定，身份：{role_cn}{tail}",
        )
    except Exception as e:  # noqa: BLE001 - 绑定异常给提示，不让 webhook 崩
        print(f"[Webhook] 飞书绑定异常(忽略): {type(e).__name__}")
        await _send_reply(route["client"], chat_id, "绑定出了点小问题，请稍后在中控台重试。")


@feishu_webhook.on("im.message.receive_v1")
async def _handle_message(event: dict[str, Any]) -> dict[str, Any]:
    """收到飞书消息：取出 chat_id + 消息类型 + 原始消息（实际处理在 /webhook 里派后台任务）。"""
    message = event.get("event", {}).get("message", {})
    chat_id = message.get("chat_id", "")
    mtype = message.get("message_type", "")
    print(f"[Webhook] 收到飞书消息 | chat_id={chat_id} | type={mtype}")
    return {
        "received": True,
        "chat_id": chat_id,
        "message_type": mtype,
        "message": message,
        "text": _extract_message_text(message),  # 文本类保留，向后兼容
    }

# 扫描器扫描器常扫的地址：本产品从没有这些东西，只有扫描器/入侵者会来——照常 404，同时记一次安全计数（同一 IP 扫多了临时
# 限流）；中央另立按天聚合的安全事件。见 shared/decoy_paths.py。
async def _decoy_path(request: Request) -> JSONResponse:
    try:
        from poc_pharma.shared import decoy_paths
        await decoy_paths.hit(request)
    except Exception:  # noqa: BLE001
        pass
    return JSONResponse({"detail": "Not Found"}, status_code=404)


def _register_decoy_paths() -> None:
    try:
        from poc_pharma.shared import decoy_paths
        for _p in decoy_paths.PATHS:
            app.add_api_route(_p, _decoy_path, methods=["GET", "POST", "HEAD"], include_in_schema=False)
    except Exception:  # noqa: BLE001
        pass


_register_decoy_paths()


@app.get("/")
async def root() -> JSONResponse:
    """根路径 - Hello World"""
    return JSONResponse({
        "name": "企业 AI 中控系统",
        "version": "0.1.0",
        "status": "running",
        "agents": [
            "sales", "client", "cockpit", "orchestrator",
        ],
    })


@app.get("/health")
async def health() -> JSONResponse:
    """健康检查"""
    return JSONResponse({"status": "ok"})


@app.get("/live")
async def live() -> JSONResponse:
    """存活探针：webhook 网关进程在就 200（判断要不要重启容器）。"""
    return JSONResponse({"status": "alive", "service": "main"})


@app.get("/ready")
async def ready() -> JSONResponse:
    """就绪探针：网关本身无状态、进程在即可收飞书回调（下游 Agent 各有自己的 /ready）。"""
    return JSONResponse({"status": "ready", "service": "main"})


_DEEP_LLM_TIMES: deque = deque()   # llm 探测限频(运营层#14:公网可达+每次烧真钱,防刷)
_DEEP_LLM_MAX = int(os.getenv("HEALTH_LLM_PROBE_MAX_PER_MIN", "6"))


@app.get("/health/deep")
async def health_deep(llm: int = 0) -> JSONResponse:
    """深度健康探测：真摸 DB+Redis（+?llm=1 再真调一次 Claude）。本机不通→503。外部监控/watchdog 拉它发现「容器活着但哑了」。
    llm 探测限频:超每分钟上限→本轮跳过 llm 腿并如实标注(不硬 429,免得误伤监控;省的是真钱)。"""
    import time as _t

    from poc_pharma.shared import health_probe
    want_llm = bool(llm)
    if want_llm:
        now = _t.monotonic()
        while _DEEP_LLM_TIMES and now - _DEEP_LLM_TIMES[0] > 60:
            _DEEP_LLM_TIMES.popleft()
        if len(_DEEP_LLM_TIMES) >= _DEEP_LLM_MAX:
            want_llm = False
        else:
            _DEEP_LLM_TIMES.append(now)
    res = await health_probe.deep_check(check_llm=want_llm)
    if bool(llm) and not want_llm:
        res["llm"] = None
        res.setdefault("detail", {})["llm"] = "rate_limited"
    res["service"] = "main"
    return JSONResponse(res, status_code=200 if res.get("ok") else 503)


@app.post("/alert_bridge")
async def alert_bridge_entry(request: Request) -> JSONResponse:
    """Alertmanager → 飞书 on-call 群 告警桥。

    公网可达，默认拒绝：ALERT_BRIDGE_TOKEN 未配=403；?token= 比对失败=401。
    最坏滥用面=往 on-call 群发文本，不碰业务数据。
    """
    import secrets as _secrets

    expected = os.environ.get("ALERT_BRIDGE_TOKEN", "")
    if not expected:
        return JSONResponse(
            {"detail": "alert bridge disabled (ALERT_BRIDGE_TOKEN unset)"}, status_code=403
        )
    provided = request.query_params.get("token", "")
    if not provided or not _secrets.compare_digest(provided, expected):
        return JSONResponse({"detail": "invalid token"}, status_code=401)
    try:
        payload: dict[str, Any] = await request.json()
    except Exception:
        return JSONResponse({"detail": "bad json"}, status_code=400)
    from poc_pharma.shared.alert_bridge import forward_to_feishu

    result = await forward_to_feishu(payload)
    if result.get("reason") == "FEISHU_ONCALL_WEBHOOK unset":
        return JSONResponse(result, status_code=503)
    return JSONResponse(result)


def _im_count(channel: str, kind: str) -> None:
    """IM 通道接口健康计数（通道无关）：回调验签失败只计数·不存任何请求内容。"""
    try:
        from poc_pharma.shared import im_health
        im_health.note(channel, kind)
    except Exception:  # noqa: BLE001
        pass


# ── 飞书入口的身份口径（与海外通道 channels/router 同口径）──
# ①停用账号：app_users.status='disabled' 的人在飞书里照常能用、还按原角色/原企业算（RBAC 虽滤了在职，但企业归属、
#   个人资料、审批口令等按 open_id 反查 app_users 的地方都不看状态）→ 按「未绑定」处理：身份改写成带冒号的哈希，
#   任何按 open_id 反查账号的地方都认不出他（默认角色·不归属企业·不注入个人资料/个人记忆·审批口令不认）。
# ②外部租户：外部群里别家公司的人发的消息（event.sender.tenant_key ≠ 事件头 tenant_key）→ 不按本企业员工处理，直接不接。
_FEISHU_CANON_TTL = 60.0
_FEISHU_CANON_MISS_TTL = 10.0   # 没认出来的只缓存 10 秒：回填 / 绑定后其它机器人很快就认得出
_feishu_canon_cache: dict[str, tuple[float, str, bool]] = {}
_union_col_ready = False


async def _record_union_id(open_id: str, union_id: str) -> None:
    """认领绑定当场记下 union_id，并从别的账号上摘掉同一个 union_id（同一个人先后经不同机器人绑过两个账号时，
    按 union_id 只认最新绑的这一个）。缺任一个 / 出错 → 静默（下次经绑定机器人说话还会回填）。"""
    oid, uni = (open_id or "").strip(), (union_id or "").strip()
    if not oid or not uni:
        return
    global _union_col_ready
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            if not _union_col_ready:
                await conn.execute(
                    "ALTER TABLE app_users ADD COLUMN IF NOT EXISTS feishu_union_id VARCHAR(120) DEFAULT ''")
                _union_col_ready = True
            await conn.execute(
                "UPDATE app_users SET feishu_union_id='' WHERE feishu_union_id=$1 AND feishu_open_id<>$2", uni, oid)
            await conn.execute("UPDATE app_users SET feishu_union_id=$1 WHERE feishu_open_id=$2", uni, oid)
    except Exception as exc:  # noqa: BLE001
        print(f"[Webhook] 记 union_id 失败(忽略): {type(exc).__name__}")


async def _canonical_open_id(open_id: str, union_id: str) -> str:
    """跨机器人认人：飞书 open_id 按应用分命名空间——同一个人在 6 个 AI 同事的机器人里各是一个 open_id，账号表只记了认领绑定时
    经过的那一个（一般是 Nova）。权限管控一开，老板私聊 Atlas、群里派给 Aria 时都认不出是老板（按只读拦）；停用名单、
    积分归属同理。事件里自带 union_id（同一企业的自建应用之间相同·事件就带·**不调通讯录**）→ 换成账号表里那个 open_id。
    顺手回填：这条消息的 open_id 正是账号表里那个、但还没记 union_id → 记上（老绑定升级后经绑定那个机器人说一句就补齐）。
    没有 union_id / 查不到 / 出错 → 原样返回（=原来的口径）。"""
    import time as _time
    oid, uni = (open_id or "").strip(), (union_id or "").strip()
    if not oid or not uni:
        return oid
    ck = f"{oid}|{uni}"
    now = _time.monotonic()
    hit = _feishu_canon_cache.get(ck)
    if hit is not None and now - hit[0] < (_FEISHU_CANON_TTL if hit[2] else _FEISHU_CANON_MISS_TTL):
        return hit[1]
    global _union_col_ready
    canon, found = oid, False
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            if not _union_col_ready:
                await conn.execute(
                    "ALTER TABLE app_users ADD COLUMN IF NOT EXISTS feishu_union_id VARCHAR(120) DEFAULT ''")
                _union_col_ready = True
            row = await conn.fetchrow(
                "SELECT feishu_open_id, COALESCE(status,'active') AS st FROM app_users "
                "WHERE feishu_union_id=$1 AND COALESCE(feishu_open_id,'')<>'' "
                "ORDER BY (COALESCE(status,'active')='active') DESC, user_id DESC LIMIT 1", uni)
            if row and row["feishu_open_id"]:
                canon, found = str(row["feishu_open_id"]), True
                if row["st"] == "disabled" and canon != oid:
                    # 同一个人：旧账号停用、新账号经别的机器人绑——这个机器人上的 open_id 自己就对着在职账号 → 用它
                    if await conn.fetchval(
                            "SELECT 1 FROM app_users WHERE feishu_open_id=$1 "
                            "AND COALESCE(status,'active')<>'disabled' LIMIT 1", oid):
                        canon = oid
            else:
                # 回填只写在职 / 待审批的账号（写到停用的旧账号上，这个人经任何机器人都会被拒）
                await conn.execute(
                    "UPDATE app_users SET feishu_union_id=$1 WHERE feishu_open_id=$2 "
                    "AND COALESCE(feishu_union_id,'')='' AND COALESCE(status,'active')<>'disabled'", uni, oid)
    except Exception:  # noqa: BLE001 - 库抖动：按原 open_id 走（与原来一致）·不缓存
        return oid
    if len(_feishu_canon_cache) > 4000:
        _feishu_canon_cache.clear()
    _feishu_canon_cache[ck] = (now, canon, found)
    return canon


_FEISHU_STATUS_TTL = 30.0
_feishu_status_cache: dict[str, tuple[float, str]] = {}


async def _feishu_account_status(open_id: str) -> str:
    """这个飞书 open_id 绑定的账号状态（active/pending/disabled）；没绑 → ""。30 秒缓存；查库失败 → ""（=原来的口径）。"""
    import time as _time
    oid = (open_id or "").strip()
    if not oid:
        return ""
    now = _time.monotonic()
    hit = _feishu_status_cache.get(oid)
    if hit is not None and now - hit[0] < _FEISHU_STATUS_TTL:
        return hit[1]
    status = ""
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            row = await conn.fetchrow(
                "SELECT status FROM app_users WHERE feishu_open_id=$1 "
                "ORDER BY (COALESCE(status,'active')='active') DESC LIMIT 1", oid)
        status = str((row["status"] if row else "") or ("active" if row else ""))
    except Exception:  # noqa: BLE001 - 库抖动不拦人（与原来一致）
        return ""
    if len(_feishu_status_cache) > 2000:
        _feishu_status_cache.clear()
    _feishu_status_cache[oid] = (now, status)
    return status


_DISABLED_ACCOUNT_REPLY = "你的账号已被停用，暂时不能使用 AI 同事。如有疑问请联系老板。"


def _unbound_operator(open_id: str, kind: str = "feishu") -> str:
    """把飞书身份改写成「未绑定」口径的身份（同海外通道 `{渠道}:{哈希}`）：非空=绝不会被当成系统调用；
    带冒号=个人资料/个人记忆/账号反查一律认不出。"""
    import hashlib
    return f"{kind}:" + hashlib.sha256(f"{kind}|{open_id}".encode()).hexdigest()[:16]


def _is_external_tenant(body: dict[str, Any]) -> bool:
    """发送人是不是别家公司（外部群里的外部成员）。

    本企业租户 = 事件头 header.tenant_key（企业自建应用只装在本企业一家，事件头就是本企业）；
    发送人租户 = event.sender.tenant_key。两个都有且不同 → 外部。缺任一个 → 判不出，按原来口径放行。"""
    try:
        hdr_tk = str((body.get("header") or {}).get("tenant_key") or "").strip()
        snd_tk = str(((body.get("event") or {}).get("sender") or {}).get("tenant_key") or "").strip()
    except Exception:  # noqa: BLE001
        return False
    return bool(hdr_tk and snd_tk and hdr_tk != snd_tk)


# 回调签名里的时间戳新鲜度（±WEBHOOK_SIG_MAX_SKEW 秒·默认 300）——签名对但时间戳是旧的=重放。
_WEBHOOK_SIG_MAX_SKEW = int(os.getenv("WEBHOOK_SIG_MAX_SKEW", "300"))
_unverified_webhook_warned = {"done": False}


def _webhook_ts_fresh(ts: str) -> bool:
    import time as _time
    s = str(ts or "").strip()
    # '²'.isdigit() 为真、int('²') 却抛错 → 公网未鉴权就能打出 500。只认 ASCII 数字、长度封顶。
    if not (s.isascii() and s.isdigit()) or len(s) > 16:
        return False
    v = int(s)
    if v > 10_000_000_000:   # 毫秒制 → 秒
        v //= 1000
    return abs(int(_time.time()) - v) <= _WEBHOOK_SIG_MAX_SKEW


def _warn_unverified_webhook_once() -> None:
    if _unverified_webhook_warned["done"]:
        return
    _unverified_webhook_warned["done"] = True
    print("[Webhook] ⚠️ 未配置 FEISHU_VERIFICATION_TOKEN / FEISHU_ENCRYPT_KEYS：只接受 url_verification 握手，"
          "其余事件按 fail-closed 拒收——请尽快在配置助手里同步飞书凭证")


# ── 企业微信自建应用回调：第二个 IM 通道 ──
# 与飞书并列：收消息→验签解密→立即 200→后台转 Nova→主动发送回复（LLM 慢于官方 5s 被动窗口）。
# 未配 env(五件) → 404（通道不存在，向后兼容默认关）。价格红线/RBAC 经 /ask 正交照旧。


@app.get("/wecom/webhook")
async def wecom_verify(msg_signature: str = "", timestamp: str = "",
                       nonce: str = "", echostr: str = "") -> PlainTextResponse:
    """企业微信回调 URL 验证（配置回调时官方 GET 一次）：验签 → 解密 echostr → 回明文。"""
    from poc_pharma.wecom import crypto as wcrypto
    from poc_pharma.wecom import service as wsvc
    if not wsvc.configured():
        return PlainTextResponse("wecom not configured", status_code=404)
    token = os.getenv("WECOM_CB_TOKEN", "").strip()
    aeskey = os.getenv("WECOM_CB_AESKEY", "").strip()
    corp_id = os.getenv("WECOM_CORP_ID", "").strip()
    try:
        if not wcrypto.verify_signature(token, timestamp, nonce, echostr, msg_signature):
            _im_count("wecom", "verify_fail")
            return PlainTextResponse("bad signature", status_code=403)
        return PlainTextResponse(wcrypto.decrypt(echostr, aeskey, corp_id))
    except Exception:  # noqa: BLE001 - 验签/解密失败统一拒收，不给攻击者细节
        return PlainTextResponse("bad request", status_code=400)


@app.post("/wecom/webhook")
async def wecom_receive(request: Request, msg_signature: str = "",
                        timestamp: str = "", nonce: str = "") -> PlainTextResponse:
    """企业微信收消息：验签 → 解密 → 秒回空 200（官方要求）→ 后台处理+主动回复。"""
    from poc_pharma.wecom import crypto as wcrypto
    from poc_pharma.wecom import service as wsvc
    if not wsvc.configured():
        return PlainTextResponse("wecom not configured", status_code=404)
    token = os.getenv("WECOM_CB_TOKEN", "").strip()
    aeskey = os.getenv("WECOM_CB_AESKEY", "").strip()
    corp_id = os.getenv("WECOM_CORP_ID", "").strip()
    try:
        body = (await request.body()).decode("utf-8", errors="replace")
        # 外层 XML 只取 <Encrypt>（正则抽取，不解析不可信 XML）
        m = re.search(r"<Encrypt><!\[CDATA\[(.+?)\]\]></Encrypt>", body) or \
            re.search(r"<Encrypt>([^<]+)</Encrypt>", body)
        if not m:
            return PlainTextResponse("bad request", status_code=400)
        encrypt = m.group(1)
        if not wcrypto.verify_signature(token, timestamp, nonce, encrypt, msg_signature):
            _im_count("wecom", "verify_fail")
            return PlainTextResponse("bad signature", status_code=403)
        # 签名覆盖的 timestamp 超出 ±5 分钟 = 抓包重放旧回调 → 拒（官方 5 秒内重试的时间戳总是新鲜的）
        if not _webhook_ts_fresh(timestamp):
            _im_count("wecom", "verify_fail")
            return PlainTextResponse("stale", status_code=403)
        plain = wcrypto.decrypt(encrypt, aeskey, corp_id)
    except Exception:  # noqa: BLE001
        return PlainTextResponse("bad request", status_code=400)
    # MsgId 去重 24h（与飞书 message_id 同一把 SETNX）——同一条合法回调原来可无限重放，每次烧一次大模型
    _mid = re.search(r"<MsgId>(?:<!\[CDATA\[)?([\w-]{1,64})(?:\]\]>)?</MsgId>", plain)
    if _mid and await _already_processed(f"wecom:{_mid.group(1)}"):
        return PlainTextResponse("")
    msg = wsvc.parse_incoming_xml(plain)
    if msg.get("msg_type") == "text" and msg.get("userid") and msg.get("content"):
        print(f"[wecom] 收到消息 | userid={msg['userid']} len={len(msg['content'])}")
        _tt = asyncio.create_task(wsvc.handle_text(msg["userid"], msg["content"]))
        _BG_TASKS.add(_tt)   # 持引用：几十秒的大模型任务不被 GC
        _tt.add_done_callback(_BG_TASKS.discard)
    elif msg.get("msg_type") in ("image", "voice", "video", "file") and msg.get("userid") and msg.get("media_id"):
        # 图片/语音/视频/文件走统一读取层（与知识库/简历/对话中枢同一套能力）
        print(f"[wecom] 收到{msg['msg_type']} | userid={msg['userid']}")
        async def _media_safe(uid: str, mtype: str, mid: str, fmt: str, fname: str) -> None:
            try:
                await wsvc.handle_media(uid, mtype, mid, fmt, fname)
            except Exception as exc:  # noqa: BLE001 原来异常只进「never retrieved」，员工毫无回音
                print(f"[wecom] 媒体处理失败: {type(exc).__name__}")
                try:
                    from poc_pharma.wecom import client as _wc
                    await _wc.send_text(uid, "这个文件处理时出了点问题，麻烦再发一次~")
                except Exception:  # noqa: BLE001
                    pass
        _mt = asyncio.create_task(_media_safe(msg["userid"], msg["msg_type"], msg["media_id"],
                                              msg.get("format", ""), msg.get("file_name", "")))
        _BG_TASKS.add(_mt)   # 持引用：数十秒的识别任务不被 GC
        _mt.add_done_callback(_BG_TASKS.discard)
    # 事件等其余类型静默忽略；官方收到空串即不被动回复
    return PlainTextResponse("")


# ── 海外 IM 通道──
# 统一通道层 poc_pharma/channels/：验签→去重→按模式分流（staff→Nova / public→Ann 对外面）→回复。
# 本块只是三条回调路由的一行转发；逻辑/测试全在 channels 包。未配齐凭证 → 404（同企业微信·通道不存在）。
# 平台要求 5 秒内应答：验签后立即 200，处理在后台。webhook 不进 OpenAPI（前端用不到）。


@app.get("/meta/webhook", include_in_schema=False)
async def meta_webhook_verify(request: Request) -> PlainTextResponse:
    """Meta（WhatsApp/Messenger/Instagram 共用）回调地址验证：hub.verify_token 对上 → 回 hub.challenge。"""
    from poc_pharma.channels import meta as _chm
    if not _chm.any_configured():
        return PlainTextResponse("not configured", status_code=404)
    q = request.query_params
    status, text = _chm.handle_verify(q.get("hub.mode", ""), q.get("hub.verify_token", ""),
                                      q.get("hub.challenge", ""))
    return PlainTextResponse(text, status_code=status)


@app.post("/meta/webhook", include_in_schema=False)
async def meta_webhook_receive(request: Request) -> PlainTextResponse:
    """Meta 事件：X-Hub-Signature-256（App Secret）验签 → 按 object 分发到后台 → 立即 200。"""
    from poc_pharma.channels import meta as _chm
    if not _chm.any_configured():
        return PlainTextResponse("not configured", status_code=404)
    status, text = await _chm.handle_webhook(await request.body(),
                                             request.headers.get("x-hub-signature-256", ""))
    return PlainTextResponse(text, status_code=status)


@app.post("/telegram/webhook", include_in_schema=False)
async def telegram_webhook_receive(request: Request) -> JSONResponse:
    """Telegram 更新：X-Telegram-Bot-Api-Secret-Token 校验 → 后台处理 → 立即 200。"""
    from poc_pharma.channels import router as _chr
    from poc_pharma.channels import telegram as _cht
    if not _cht.configured():
        return JSONResponse({"detail": "not configured"}, status_code=404)
    status, text = await _chr.handle_telegram(await request.body(),
                                              request.headers.get("x-telegram-bot-api-secret-token", ""))
    return JSONResponse({"ok": status == 200, "detail": text}, status_code=status)


# 老板面板「接入通道」状态 + 一键登记回调（与 price_api 同款挂法）
from poc_pharma.channels.api import router as _channels_router  # noqa: E402

app.router.routes.extend(_channels_router.routes)
# 钉钉 / LINE / Zalo / Slack / Teams 回调 + 粘贴凭证接入 + 邮件 + 企业微信侧边栏（逻辑全在新文件）
from poc_pharma.channels.connect_creds import router as _channels_creds_router  # noqa: E402
from poc_pharma.channels.ecom_api import router as _ecom_router  # noqa: E402
from poc_pharma.channels.email_api import router as _email_router  # noqa: E402
from poc_pharma.channels.recon_api import router as _recon_router  # noqa: E402
from poc_pharma.channels.sms_api import router as _sms_router  # noqa: E402
from poc_pharma.channels.webhooks_extra import router as _channels_extra_router  # noqa: E402
from poc_pharma.wecom.sidebar import router as _wecom_sidebar_router  # noqa: E402

app.router.routes.extend(_channels_extra_router.routes)
app.router.routes.extend(_channels_creds_router.routes)
app.router.routes.extend(_email_router.routes)
app.router.routes.extend(_sms_router.routes)
app.router.routes.extend(_ecom_router.routes)
app.router.routes.extend(_recon_router.routes)
app.router.routes.extend(_wecom_sidebar_router.routes)
# 全渠道客户身份：「渠道与数据 → 客户身份」待确认列表 / 认与不认（逻辑在 shared/omni_link）
from poc_pharma.omni_api import router as _omni_router  # noqa: E402

app.router.routes.extend(_omni_router.routes)
# 老板面板「对外客服每日预算」：看今日用量、改本企业每日积分/次数上限
from poc_pharma.kefu_budget_api import router as _kefu_budget_router  # noqa: E402

app.router.routes.extend(_kefu_budget_router.routes)
# 一键开通：Facebook 官方授权 / Telegram 粘贴令牌·连通自检·断开（逻辑全在 channels/connect.py）
from poc_pharma.channels.connect import router as _channels_connect_router  # noqa: E402

app.router.routes.extend(_channels_connect_router.routes)
# 自动发布渠道的连接（Facebook 主页 / Instagram / Threads·与私信通道分开登记）+ 平台来拉图片视频的签名地址 /pubmedia/*
# （公开·15 分钟过期·只放行已批准草稿的已登记文件）
from poc_pharma.channels.publish_connect import router as _publish_connect_router  # noqa: E402
from poc_pharma.channels.publish_media import router as _publish_media_router  # noqa: E402

app.router.routes.extend(_publish_connect_router.routes)
app.router.routes.extend(_publish_media_router.routes)
# 「隔离区与演练」（查毒记录 / 演示企业 / 规则试算 / 试验场 / 以某人视角 / 成本估算 / 各类预演）：统一挂载点
from poc_pharma.isolation_routes import routes as _isolation_routes  # noqa: E402

app.router.routes.extend(_isolation_routes)


# 群聊 @ 识别：飞书 mentions 里带的是 bot 显示名，按路由名映射本 bot 的可能称呼（中英都认）
_BOT_NAME_HINTS: dict[str, tuple[str, ...]] = {
    # 英文名为主(飞书应用统一英文名)·中文旧称保留兼容——喊哪个都能接到
    "orchestrator": ("Nova", "nova", "小赵"),
    "sales": ("Aria", "aria", "小王"),
    "client": ("Iris", "iris", "小李"),
    "cockpit": ("Atlas", "atlas", "老周"),
    "concierge": ("Ann", "ann", "小安"),
    "secretary": ("Esther", "esther", "小秘", "秘书"),
    "argus": ("Argus", "argus"),   # 安全值守：群里 @ 它时其他同事不抢答（它自己只私聊老板）
}


# ── 群分诊：AI 看懂意图判该谁接（替代关键词硬匹配）──
# 痛点：原靠 _QUESTION_MARKERS/_DOMAIN_KEYWORDS 关键词——「安排我明天去拜访XX」这类祈使指令
# 不含疑问词就被判成陈述句沉默。改 LLM 理解意图。main 是单进程处理所有 bot 的 webhook，
# 同一条群消息按 msg_id 内存缓存分类一次、5 个 app_id 复用 → 天然一致、只对口那位出来、省钱。
# LLM 不可用 fail-open 回退关键词 decide_group_responder（绝不因分类挂了全群哑火）。
_INTENT_ROLES = ("sales", "client", "cockpit", "concierge", "orchestrator", "secretary", "all", "none")
_intent_client_box: dict[str, Any] = {}
_intent_cache: dict[str, Any] = {}   # 值=终值角色 或 in-flight Future(single-flight)
_intent_cache_order: deque[str] = deque()
_INTENT_CACHE_MAX = 2000
_INTENT_MODEL = os.getenv("INTENT_MODEL") or _bt.STD  # 群分诊判断力（Haiku 误把"出来聊会儿"当纯闲聊→沉默）
_INTENT_PROMPT = content_text("dispatch.intent_prompt")


def _intent_client() -> Any:
    if "c" not in _intent_client_box:
        from poc_pharma.shared.llm_client import AsyncAnthropic
        _intent_client_box["c"] = AsyncAnthropic(
            api_key=os.getenv("ANTHROPIC_API_KEY", "sk-mock-for-poc"),
            internal=True,   # 群分诊是路由判定非对话——不标会与真实群聊 1:1 混进厂商观察窗
            # （「可以」）：服务方后台指派了模型也不改写，照旧用 _INTENT_MODEL；积分明细显示「群聊分派」
            default_headers={"X-QK-Purpose": "triage"},
            timeout=10.0, max_retries=1)
    return _intent_client_box["c"]


async def _classify_group_intent(text: str) -> str | None:
    """LLM 判断群消息该谁处理 → 角色标签；失败/判不出 → None（调用方 fail-open 回退关键词）。

    Jev 先判：这本来就是一道分类题——有把握（概率+confidence 都过门槛）直接定，拿不准才进下面的大模型分类。角色定义与
    _INTENT_PROMPT 同一份口径（judge_slots._ROLE_CRITERIA）。没接 key / 出错 → None → 原路逐字不变。
    """
    try:
        from poc_pharma.shared.judge_slots import group_role
        _r = await group_role(text)
        if _r in _INTENT_ROLES:
            return _r
    except Exception:  # noqa: BLE001 判断层非承重
        pass
    try:
        resp = await _intent_client().messages.create(
            model=_INTENT_MODEL, max_tokens=8, temperature=0,
            messages=[{"role": "user", "content": _INTENT_PROMPT.format(text=text[:300])}],
        )
        from poc_pharma.shared.llm_cache import log_cache_usage
        log_cache_usage(resp, "dispatch")   # 群分诊调用入账（原绕过计费）
        out = "".join(b.text for b in resp.content
                      if getattr(b, "type", "") == "text").strip().lower()
        return next((r for r in _INTENT_ROLES if r in out), None)
    except Exception as e:  # noqa: BLE001 - 分类失败回退关键词，绝不阻断 webhook
        print(f"[Webhook] 群意图分类失败(回退关键词): {type(e).__name__}")
        return None


async def _allhands_allowed(chat_id: str, msg_id: str) -> bool:
    """all-hands 限频：同群 60s 只放一轮「全员冒泡」。

    键值=触发那条 msg_id：同一条消息的 5 个 bot 都要放行（各自收各自的 webhook），
    60s 内的**另一条** all-hands 才拦。Redis 不可用 → 放行（fail-open·宁多答不哑火）。
    """
    try:
        r = await _get_dedup_redis()
        key = f"allhands:{chat_id}"
        ok = await r.set(key, msg_id, nx=True, ex=60)
        if ok:
            return True
        return (await r.get(key)) == msg_id      # 同一轮的其他 bot 放行
    except Exception:  # noqa: BLE001
        return True


async def _group_responder(
    msg_id: str, text: str, last_agent: str | None
) -> tuple[str | None, bool]:
    """不@群消息该谁接 → (路由名|None=沉默, 是否发ACK)。AI 理解为主、关键词 fail-open 兜底。

    - 紧急词：保留确定性快判（零 LLM，秒级提醒）。
    - 其余：LLM 分类（同 msg_id 进程内缓存一次，5 个 app_id 复用=一致+省钱）。
    - LLM 不可用：回退关键词 decide_group_responder（绝不全群哑火）。
    """
    from poc_pharma.feishu import colleague
    if colleague.is_urgent(text):
        return (colleague.classify_domain(text) or "cockpit", False)
    hit = _intent_cache.get(msg_id)
    if isinstance(hit, asyncio.Future):          # 别的 bot 正在分诊同一条 → 等同一个结果
        try:
            role = await asyncio.wait_for(asyncio.shield(hit), timeout=12)
        except Exception:  # noqa: BLE001 - 领跑者失败/超时 → 本 bot 自己兜底分类
            role = await _classify_group_intent(text)
    elif hit is not None:
        role = hit
    else:
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        _intent_cache[msg_id] = fut              # 占位是同步操作，无竞态窗口
        _intent_cache_order.append(msg_id)
        if len(_intent_cache_order) > _INTENT_CACHE_MAX:
            _intent_cache.pop(_intent_cache_order.popleft(), None)
        try:
            role = await _classify_group_intent(text)
        finally:
            if role is not None:
                _intent_cache[msg_id] = role     # Future→终值（后续直接命中）
            else:
                _intent_cache.pop(msg_id, None)  # 失败别把 Future 留在缓存里
            if not fut.done():
                fut.set_result(role)
    if role is None:                       # LLM 不可用 → 关键词兜底
        return colleague.decide_group_responder(text, last_agent)
    if role == "none":                     # AI 判定纯闲聊 → 沉默
        return (None, True)
    if role == "secretary":                # 小秘代办：不发"正在处理"ACK（它会先在群里开场，免双 小秘 刷屏）
        return (role, False)
    return (role, True)


# ── 消息聚合：人会把一个意思分几条发／打错改口，等 debounce 窗口合并成一个意图再处理 ──
# 只聚合文本（图片/语音/文件各自即时处理）；FF_MSG_AGGREGATE 默认开，关/异常→回退单条(fail-open)。
# 窗口内后续消息归第一条的 responder（跳过重新分诊，解决「明天3点」这种续打被单独判沉默）；
# 撤回的消息从缓冲移除（窗口内有效）。聚合状态在 main 单进程内存，不跨进程。
_AGG_WINDOW = float(os.getenv("MSG_AGGREGATE_WINDOW", "4"))
# 缓冲键 = (chat_id, 负责回复的同事, 发送人)。原来只按 chat_id——群里 4 秒内两个人说话会被拼成一条、按后一个人的身份去办
# （RBAC/审批/底价/归因全错人）；两位同事被同一条 @ 时也会挤进同一个缓冲。
_agg_pending: dict[tuple[str, str, str], dict[str, Any]] = {}  # key -> {responder,route,operator,msgs,send_ack,timer,seq}
_agg_seq = 0


def _agg_enabled() -> bool:
    return os.getenv("FF_MSG_AGGREGATE", "1") == "1"


def _agg_key(chat_id: str, responder: str, operator: str) -> tuple[str, str, str]:
    return (chat_id or "", responder or "", operator or "")


def _agg_claim(chat_id: str, operator: str) -> str | None:
    """这位发送人在这个会话里正开着的聚合窗口归哪位同事（有多个取最近开的）；没有 → None。
    只认**同一个发送人**：别人的消息绝不并进他的窗口。"""
    best: tuple[int, str] | None = None
    for (c, r, o), slot in _agg_pending.items():
        if c == (chat_id or "") and o == (operator or ""):
            seq = int(slot.get("seq") or 0)
            if best is None or seq > best[0]:
                best = (seq, r)
    return best[1] if best else None


# 锁定期间员工找 AI 同事的那句（三语·按员工这句话的语言选）。lockdown 模块给了三语表就用它的，没给用这里的。
_LOCKED_REPLIES: dict[str, str] = {
    "zh": "系统已临时锁定，请联系老板。",
    "en": "The system is temporarily locked. Please contact the owner.",
    "ms": "Sistem dikunci buat sementara. Sila hubungi pemilik.",
}


def _locked_reply_for(message: dict[str, Any]) -> str:
    try:
        from poc_pharma.shared import lockdown, reply_lang
        table = getattr(lockdown, "LOCKED_STAFF_REPLIES", None)
        table = table if isinstance(table, dict) and table.get("zh") else _LOCKED_REPLIES
        return reply_lang.pick(table, reply_lang.lang_of(_extract_message_text(message)))
    except Exception:  # noqa: BLE001
        return _LOCKED_REPLIES["zh"]


def _mentions_foreign_bot(mentions: Any) -> bool:
    """群消息 @ 了一个「不是本系统同事」的机器人吗（跨批配合）。机器人 / 应用被 @ 时事件里只有 open_id、没有 user_id 与
    union_id（真人都带 union_id）；名字又对不上本系统任何一位同事（_BOT_NAME_HINTS 含 Argus）→ 算别的机器人。@所有人不
    算。纯函数·绝不抛。"""
    try:
        for m in mentions or []:
            if not isinstance(m, dict) or str(m.get("key") or "") == "@_all":
                continue
            name = str(m.get("name") or "")
            if any(h in name for hs in _BOT_NAME_HINTS.values() for h in hs):
                continue
            ids = m.get("id") if isinstance(m.get("id"), dict) else {}
            if ids.get("open_id") and not ids.get("union_id") and not ids.get("user_id"):
                return True
    except Exception:  # noqa: BLE001
        return False
    return False


def _mentioned_bots(message: dict[str, Any]) -> set[str]:
    """这条消息 @ 了哪几位同事（按 bot 显示名认·中英都认）。"""
    mentions = message.get("mentions") or []
    return {n for n, hs in _BOT_NAME_HINTS.items()
            if any(h in (m.get("name") or "") for m in mentions for h in hs)}


def _agg_merge_message(msgs: list[dict[str, Any]]) -> dict[str, Any]:
    """多条文本消息合并成一条：content.text 换行拼接，保留最后一条的元数据(message_id 等)。"""
    base = dict(msgs[-1])
    texts = [t for m in msgs if (t := _extract_message_text(m).strip())]
    base["content"] = json.dumps({"text": "\n".join(texts)}, ensure_ascii=False)
    return base


async def _agg_flush_later(key: tuple[str, str, str]) -> None:
    """debounce：睡 _AGG_WINDOW 秒没被新消息打断 → 合并缓冲、一次性丢后台处理。"""
    try:
        await asyncio.sleep(_AGG_WINDOW)
    except asyncio.CancelledError:
        return  # 被新消息重置了定时器
    slot = _agg_pending.pop(key, None)
    if not slot or not slot["msgs"]:
        return
    chat_id = key[0]
    n = len(slot["msgs"])
    if n > 1:
        print(f"[Webhook] 聚合 {n} 条碎片消息 → 一个意图 | chat_id={chat_id}")
    merged = _agg_merge_message(slot["msgs"])
    await _process_message_bg(chat_id, slot["route"], merged,
                              send_ack=slot["send_ack"], operator=slot["operator"])


def _agg_schedule(chat_id: str, responder: str, route: dict[str, Any],
                  message: dict[str, Any], operator: str, send_ack: bool, *, sender: str = "") -> None:
    """把文本消息加入（这位发送人 × 这位同事）的聚合缓冲并(重)启 debounce 定时器。
    sender：认人的键（飞书 union_id·六个机器人之间相同）；不给 → 用 operator。"""
    global _agg_seq
    key = _agg_key(chat_id, responder, sender or operator)
    slot = _agg_pending.get(key)
    if slot is None:
        _agg_seq += 1
        slot = {"responder": responder, "route": route, "operator": operator or "",
                "msgs": [], "send_ack": send_ack, "timer": None, "seq": _agg_seq}
        _agg_pending[key] = slot
    slot["msgs"].append(message)
    slot["route"] = route   # 同一发送人·同一位同事：路由凭证用最新一条（operator 是键的一部分，不会被别人覆盖）
    if slot["timer"]:
        slot["timer"].cancel()
    slot["timer"] = asyncio.create_task(_agg_flush_later(key))


def _agg_remove(chat_id: str, msg_id: str) -> bool:
    """撤回：从聚合缓冲移除该消息(仅窗口内、未 flush 时有效)。返回是否移除了。"""
    removed = False
    for (c, _r, _o), slot in list(_agg_pending.items()):
        if c != chat_id:
            continue
        before = len(slot["msgs"])
        slot["msgs"] = [m for m in slot["msgs"] if m.get("message_id") != msg_id]
        removed = removed or len(slot["msgs"]) < before
    return removed


# ── 同事代班应答（找某个 Agent 没回复时，其他 Agent 出来说明并兜底）──
# 原理（确定性,零 LLM）：每个 bot 处理群消息时在 Redis 留痕(msg_seen:{msg_id}:{bot})；
# 当群消息点名/对口某个同事 X 时，值班代班者（花名册里除 X 外的第一位,通常 Nova）延迟
# 12s 核查留痕——X 没接到(飞书 app 掉线/事件没推过来) → 代班者出来说明「他可能掉线了,
# 运维哨兵在拉」，并提示先@谁顶上。X 的服务由哨兵负责真拉起,代班只管"群里不冷场"。
_COVER_DELAY = float(os.getenv("COVER_DELAY_SECONDS", "12"))
_COVER_ORDER = ("orchestrator", "cockpit", "sales", "client", "concierge")
_COVER_TEXTS = {
    "concierge": "看起来 Ann 这会儿没接上线（可能掉线了）🛠️ 运维哨兵正在紧急拉回。客服线索可以先看「外部客服线索台账」，急事@我来协调～",
    "sales": "Aria 这会儿没接上线（可能掉线了）🛠️ 运维哨兵正在紧急拉回。查价报价的急事先@我，我来协调～",
    "client": "Iris 这会儿没接上线（可能掉线了）🛠️ 运维哨兵正在紧急拉回。客户档案的急事先@我，我来协调～",
    "cockpit": "Atlas 这会儿没接上线（可能掉线了）🛠️ 运维哨兵正在紧急拉回。数据报表的急事先@我，我来协调～",
    "orchestrator": "Nova 这会儿没接上线（可能掉线了）🛠️ 运维哨兵正在紧急拉回。有急事先@对应的同事直接办～",
}


async def _mark_handled(msg_id: str, bot: str) -> None:
    """群消息处理留痕（代班核查用）。失败静默。"""
    try:
        r = await _get_dedup_redis()
        await r.set(f"msg_seen:{msg_id}:{bot}", "1", ex=120)
    except Exception:
        pass


def _cover_duty(target: str) -> str:
    """代班者=花名册里除目标外的第一位（确定性,全 bot 算同一结果→只有一人代班）。"""
    return next(n for n in _COVER_ORDER if n != target)


async def _cover_check(route: dict[str, Any], chat_id: str, msg_id: str, target: str) -> None:
    """延迟核查：目标同事没接到这条消息 → 以本 bot 身份出来代班说明。失败静默。"""
    try:
        await asyncio.sleep(_COVER_DELAY)
        r = await _get_dedup_redis()
        if await r.get(f"msg_seen:{msg_id}:{target}"):
            return  # 同事接到了,不打扰
        suffix = ""
        if await r.set(f"cover_said:{msg_id}", "1", nx=True, ex=300) is None:
            return  # 已有人代过班
        await _send_reply(route["client"], chat_id,
                          _COVER_TEXTS.get(target, "那位同事可能掉线了，运维哨兵正在紧急拉回～") + suffix)
        print(f"[Webhook] 代班应答 | target={target} by={route['name']}")
    except Exception as exc:
        print(f"[Webhook] 代班核查异常(忽略): {exc!r}")


async def _reply_group_greeting(route: dict[str, Any], chat_id: str, text: str) -> None:
    """群里有人打招呼 → 以本 bot 人设简短回应（同事感）。

    错峰延迟几秒（4 个 bot 一个接一个插话，不是同时炸四条）；纯模板零 LLM 零查库，
    回应是 bot 消息、上游 sender_type 防环已挡，绝无风暴可能。失败静默（寒暄不值得重试）。
    """
    from poc_pharma.feishu import colleague
    try:
        persona = route["name"].split("-")[0]
        await asyncio.sleep(colleague.STAGGER_SECONDS.get(persona, 1.0))
        await _send_reply(route["client"], chat_id, colleague.greeting_reply(route["name"], text))
    except Exception as exc:
        print(f"[Webhook] 寒暄回应失败(忽略): {exc!r}")


@app.post("/webhook")
async def feishu_webhook_entry(
    request: Request, background_tasks: BackgroundTasks
) -> JSONResponse:
    """飞书事件订阅入口：秒回 200，慢处理丢后台，避免飞书超时重发。"""
    raw = await request.body()
    try:
        body: dict[str, Any] = json.loads(raw) if raw else {}
    except Exception:
        return JSONResponse({"code": 1, "msg": "bad json"})

    # 运维值守应用（只在中央配·客户镜像里没有该模块 → 恒 None·下面逐字节照旧）：它的事件只走它自己的通道——只认用它自己的
    # Encrypt Key 签名且解得开的加密推送；不进六位同事的分诊 / 审批 / 记忆 / 对话历史。
    from poc_pharma.shared.ops_notify import _ops_bot
    _ops = _ops_bot()
    _ops_on = _ops is not None and _ops.configured()
    if _ops_on:
        try:
            _ops_resp = await _ops.intercept_webhook(raw, request.headers, body, background_tasks)
        except Exception as exc:  # noqa: BLE001 - 拦截出错 = 不是它的事件（交给原路照常验签·绝不打成 500）
            print(f"[Webhook] 运维值守拦截出错(按不是它的事件处理): {type(exc).__name__}")
            _ops_resp = None
        if _ops_resp is not None:
            return _ops_resp

    # Argus（安全值守）：用它**自己的** Encrypt Key 签名、解得开、token 也是它自己的加密推送 → 在这里处理（这类推送才算「签
    # 过名」，飞书里确认锁定 / 踢人只认它）；不是它的 → None，下面原路逐字节照旧。
    try:
        from poc_pharma.shared import argus_bot as _argus_pre
        _argus_resp = await _argus_pre.intercept_webhook(raw, request.headers, body, background_tasks)
    except Exception as exc:  # noqa: BLE001 - 拦截出错 = 不是它的事件（绝不打成 500）
        print(f"[Webhook] 安全值守拦截出错(按不是它的事件处理): {type(exc).__name__}")
        _argus_resp = None
    if _argus_resp is not None:
        return _argus_resp

    # 飞书加密+签名校验（配 FEISHU_ENCRYPT_KEY 才启用）。
    # 原来「不带 X-Lark-Signature 就跳过验签」——知道 VerificationToken 的人（后台协作者都看得到）发一条明文体就绕开签名、伪
    # 造老板 open_id 让 RBAC 放 boss 权限。现在配了 Encrypt Key：三个签名头缺一即 401、时间戳超出 ±5 分钟即 401、体不是加密
    # 体也 401——飞书开了加密后所有推送都是「加密体 + 三个头」，合法流量不受影响。
    from poc_pharma.feishu import encryption
    if encryption.enabled():
        sig = request.headers.get("X-Lark-Signature", "")
        ts = request.headers.get("X-Lark-Request-Timestamp", "")
        nonce = request.headers.get("X-Lark-Request-Nonce", "")
        if not (sig and ts and nonce):
            _im_count("feishu", "verify_fail")
            return JSONResponse({"code": 1, "msg": "signature required"}, status_code=401)
        if not _webhook_ts_fresh(ts):
            _im_count("feishu", "verify_fail")
            return JSONResponse({"code": 1, "msg": "stale timestamp"}, status_code=401)
        if not encryption.verify_signature(ts, nonce, raw, sig):
            print("[Webhook] ❌验签失败(加密事件·该 app 的 EncryptKey 不在 FEISHU_ENCRYPT_KEYS 里?)")
            _im_count("feishu", "verify_fail")
            return JSONResponse({"code": 1, "msg": "signature verification failed"}, status_code=401)
        if not isinstance(body, dict) or "encrypt" not in body:
            _im_count("feishu", "verify_fail")
            return JSONResponse({"code": 1, "msg": "encrypted body required"}, status_code=401)
        try:
            body = encryption.maybe_decrypt(body)  # 加密事件→解密成真 body（含 url_verification）
        except Exception as exc:
            print(f"[Webhook] 解密失败: {type(exc).__name__}")
            return JSONResponse({"code": 1, "msg": "decrypt failed"}, status_code=401)
    elif not feishu_webhook.verification_tokens:
        # 加密与 VerificationToken 都没配（装机当天凭证还没同步）：只接 url_verification 握手（无状态·只回 challenge），
        # 其余事件仍按 token_ok 口径（prod fail-closed）；记一次警告，不每条刷屏。
        if isinstance(body, dict) and body.get("type") == "url_verification":
            _warn_unverified_webhook_once()
            return JSONResponse({"challenge": str(body.get("challenge", ""))})

    # 巡检模糊测试抓到：公网入口收到数组/字符串等非对象 JSON，或 header/event 不是对象 → 后面 .get 直接 500。不可信输入一律
    # 先验形状，形状不对按坏请求拒绝（与 bad json 同口径）。
    if not isinstance(body, dict) or not isinstance(body.get("header") or {}, dict) \
            or not isinstance(body.get("event") or {}, dict):
        return JSONResponse({"code": 1, "msg": "bad json"})
    # 自称运维值守应用、却没走它自己的加密通道进来的（别的应用密钥加的密 / 明文）→ 拒收，绝不落到兜底 Nova
    if _ops_on and _ops.claims_ops_app(body):
        return JSONResponse({"code": 1, "msg": "encrypted push required"}, status_code=401)

    # url_verification 校验：原样回 challenge
    if body.get("type") == "url_verification":
        return JSONResponse(await feishu_webhook.receive(body))

    # 验签先于一切（原 SETNX 去重在验签之前——伪造 POST 可白写一次性 Redis key）
    if not feishu_webhook.token_ok(body):
        print(f"[Webhook] ❌验证token不匹配 app={body.get('header',{}).get('app_id','?')}(该 app 的 VerificationToken 不在 FEISHU_VERIFICATION_TOKEN 里?)")
        _im_count("feishu", "verify_fail")
        return JSONResponse({"code": 1, "msg": "invalid verification token"})

    # 撤回：用户撤回的消息若还在聚合窗口缓冲里（未处理）→ 移除，当它没发过（像人一样）
    if body.get("header", {}).get("event_type", "") == "im.message.recalled_v1":
        _ev = body.get("event", {})
        _rc, _rm = _ev.get("chat_id", ""), _ev.get("message_id", "")
        if _rc and _rm and _agg_remove(_rc, _rm):
            print(f"[Webhook] 撤回消息已从聚合缓冲移除 | {_rm}")
        return JSONResponse({"code": 0, "msg": "recall handled"})

    # 哪个机器人收到的（飞书事件 header.app_id）→ 决定路由到哪个 Agent + 用哪个身份回复
    app_id = body.get("header", {}).get("app_id", "")
    # bug② 地基：顺手采集事件头 tenant_key（零新增权限）——记下每个应用属于哪个飞书租户，建群/建台账前做「六凭证同租户」对账，
    # 防旧租户凭证建出孤儿群/孤儿 base。
    _tk = body.get("header", {}).get("tenant_key", "")
    if app_id and _tk:
        try:
            _r = await _get_dedup_redis()
            await _r.set(f"qk:feishu:tenant:{app_id}", _tk, ex=90 * 86400)
        except Exception:  # noqa: BLE001 - 采集失败不影响消息主链路
            pass
    # 去重按 (app_id, message_id)：群里多个 bot 各收一份、message_id 相同，不能当重复丢弃（否则串号/吞消息）
    msg_id = body.get("event", {}).get("message", {}).get("message_id", "")
    if msg_id and await _already_processed(f"{app_id}:{msg_id}"):
        print(f"[Webhook] 重复消息已跳过 | {app_id}:{msg_id}")
        return JSONResponse({"code": 0, "msg": "duplicate skipped"})

    # 取出消息，把慢处理（摄取 + 调对应 Agent + 用对应身份发飞书）丢后台，立刻回 200
    outer = await feishu_webhook.receive(body)
    inner = outer.get("result", {}) if isinstance(outer, dict) else {}
    chat_id = inner.get("chat_id", "")
    mtype = inner.get("message_type", "")
    message = inner.get("message", {})
    if not chat_id or not message:
        print(f"[Webhook] ⚠️无chat_id/message(非消息事件?) app={app_id} type={body.get('header',{}).get('event_type','?')}")
        return JSONResponse({"code": 0, "msg": "handled"})

    route = _route_for(app_id)
    print(f"[Webhook] ✅收到消息 app={app_id} route={route['name']} chat={chat_id[:12]}… type={mtype}")

    # ===== 防环 + 群聊@过滤（实战风暴修复：22 秒 32 条 bot 互回）=====
    # 1) 非真人发的消息（bot/app）绝不处理——4 bot 同群互相回复会指数级风暴烧 LLM。
    sender = body.get("event", {}).get("sender", {})
    sender_type = sender.get("sender_type", "")
    if sender_type and sender_type != "user":
        print(f"[Webhook] ⚠️非真人发送(bot/app)已忽略 sender_type={sender_type} app={app_id}")
        return JSONResponse({"code": 0, "msg": "non-user sender ignored"})
    # 操作归因：发起人 open_id，透传到台账写入器写「操作者」字段
    operator = sender.get("sender_id", {}).get("open_id", "") or ""
    # 外部租户的成员（外部群里别家公司的人）不按本企业员工处理——不接、不认领绑定、不认审批口令。
    if _is_external_tenant(body):
        print(f"[Webhook] ⚠️外部租户成员的消息不接 app={app_id} chat={chat_id[:12]}…")
        _im_count("feishu", "external_tenant")
        # 记下「这是外部群」——审批回执不往有别家公司的人的群里贴（改私信经办人）
        from poc_pharma.feishu import colleague as _colx
        background_tasks.add_task(_colx.mark_chat_external, chat_id)
        return JSONResponse({"code": 0, "msg": "external tenant ignored"})
    # 认领绑定仍用这个机器人收到的原 open_id（绑定经谁就落谁家）；其余一律用换算后的同一个人（跨机器人认得上）。
    raw_open_id = operator
    _union_id = str(sender.get("sender_id", {}).get("union_id", "") or "")
    operator = await _canonical_open_id(operator, _union_id)
    # 私聊也打一笔会话种类（当场写·最多等 0.5 秒·fail-open）——自动记忆 / 相处习惯对判不出种类的飞书会话（oc_ 开头）改按群处
    # 理，私聊要靠这笔标记才带得上本人的个人条目。群聊标记在下面群聊分支里打，原样不动。
    if message.get("chat_type") == "p2p" and chat_id:
        try:
            from poc_pharma.feishu import colleague as _colk
            await asyncio.wait_for(_colk.mark_chat_kind(chat_id, "p2p"), timeout=0.5)
        except Exception:  # noqa: BLE001
            pass
    # Argus（安全值守·只对老板）：它的消息不进六位同事的分诊/审批口令/认领绑定/记忆——交 argus_bot 认人后处理。token 必须是
    # Argus **自己的**（别的应用的 token 不能替它背书）；走到这里的都不是它自己签名的推送 → signed=False（飞书里只能发起锁
    # 定 / 踢人，确认到网页里点）。任何异常都不打成 500。
    if route["name"] == "argus":
        try:
            from poc_pharma.shared import argus_bot as _argus_bot
            if not await _argus_bot.event_token_ok(body):
                _im_count("feishu", "verify_fail")
                return JSONResponse({"code": 1, "msg": "invalid verification token"}, status_code=401)
            background_tasks.add_task(_argus_bot.handle_message, body, message, raw_open_id=raw_open_id,
                                      union_id=_union_id, signed=False)
        except Exception as exc:  # noqa: BLE001
            print(f"[Webhook] 安全值守消息分发出错(忽略): {type(exc).__name__}")
        return JSONResponse({"code": 0, "msg": "argus"})
    # Argus 紧急锁定：锁着时除老板以外一律回「系统已临时锁定」（私聊回一句·群里不出声·认领绑定与审批口令也不接）
    from poc_pharma.shared import lockdown as _lockdown
    if await _lockdown.home_locked() and not _role_is_boss(operator):
        if message.get("chat_type") != "group":
            background_tasks.add_task(_send_reply, route["client"], chat_id, _locked_reply_for(message))
        return JSONResponse({"code": 0, "msg": "locked"})
    _agg_sender = _union_id or operator   # 4 秒合并按「人」认：六个机器人收到的 open_id 各不相同，union_id 相同
    # 停用账号一律不接（见下）；审批口令用改写后的身份（认不出老板）。待审批（pending）的账号也不接——原来照常按只读用，企业
    # 微信和海外通道都回「等老板审批」，口径对齐。
    _acct_status = await _feishu_account_status(operator) if operator else ""
    _disabled = _acct_status == "disabled"
    _pending = _acct_status == "pending"
    if _disabled:
        operator = _unbound_operator(operator)
    # 记下「这个会话是哪个机器人在接」——审批回执要用会话所属机器人发（别的机器人不在这个私聊里）
    from poc_pharma.feishu import colleague as _colb
    background_tasks.add_task(_colb.mark_chat_bot, chat_id, route["name"])
    # P1-e 飞书认领绑定：员工发「绑定 <认领码>」→ 把飞书身份绑到其网页账号（任意 bot 都接、私聊群聊都行）。
    if mtype == "text" and operator:
        _bind_code = await _detect_bind_code(message)
        if _bind_code:
            # 群里 6 个 bot 同收一条 → 只一个处理+回执，其余静默；中控优先抢锁（bug①：open_id 是按应用的命名空间，绑定经谁就落谁家—
            # —尽量落中控家，建群拉人/台账分享才通）
            background_tasks.add_task(_claim_bind_task, route, chat_id, raw_open_id,
                                      _bind_code, app_id, msg_id, union_id=_union_id)
            return JSONResponse({"code": 0, "msg": "feishu bind"})
        # 飞书一键审批：老板直接回「批准 32」/「驳回 32」（老板不敲命令行·仅 boss）。
        _appr = _parse_approval_cmd(message)
        if _appr:
            # msg_id 为空时 f-string 前缀会绕过 _claim_bind_once 的空值守卫→抢全局键
            if msg_id and await _claim_bind_once(f"appr:{msg_id}"):   # 跨 bot 单次锁（防 5 bot 重复决/刷屏）
                # 会话类型随路由带进去（不改函数签名）：群里批的，「没能送达经办人」那句先私信老板
                _appr_route = {**route, "chat_type": message.get("chat_type") or ""}
                _appr_route["cmd_lang"] = _approval_cmd_lang(message)   # E9-6：回给批复人的那一句按口令的语种（中文口令 = zh = 原句）
                background_tasks.add_task(_do_feishu_approval, _appr_route, chat_id, operator, *_appr)
            return JSONResponse({"code": 0, "msg": "feishu approval"})
        # 「批准 12 号」「批准12号」「驳回 3 天内再提」「批准 12, 13」这类像口令却没认出来的——原来交给 AI 闲聊，AI 回一句「好的」
        # 老板就以为批了。确定性回一句格式提示（一次只批一张），不交给 AI。群里只对老板、或 @ 了某位同事的那条回（群里大家随口
        # 说「同意 2」不该招来一句审批提示）。
        _appr_hint = "" if _disabled else _approval_cmd_hint(message)   # 停用账号照下面统一回「已停用」
        if _appr_hint and (message.get("chat_type") != "group" or _mentioned_bots(message)
                           or _role_is_boss(operator)):
            if msg_id and await _claim_bind_once(f"apprhint:{msg_id}"):   # 群里几个机器人同收一条：只回一次
                background_tasks.add_task(_send_reply, route["client"], chat_id, _appr_hint)
            return JSONResponse({"code": 0, "msg": "feishu approval hint"})
        # 老板回「待审批」→ 确定性清单（零 LLM·数据命令绝不丢给 AI）。只在私聊答——群里贴审批标的（大额/客户名）=向全群泄露，且
        # 违背「没@不插话」。
        if message.get("chat_type") != "group" and _parse_approval_list_cmd(message):
            if msg_id and await _claim_bind_once(f"apprlist:{msg_id}"):
                background_tasks.add_task(_do_feishu_approval_list, route, chat_id, operator)
            return JSONResponse({"code": 0, "msg": "feishu approval list"})
    # 停用（离职）账号：上面的认领绑定照常（回聘可重绑）、审批口令按改写后的身份已被拒；其余一律不接——
    # 与企业微信、网页入口同口径（原来降成「未绑定」仍能用只读功能查公司资料）。私聊回一句，群里不出声。
    if _disabled:
        if message.get("chat_type") != "group":
            background_tasks.add_task(_send_reply, route["client"], chat_id, _DISABLED_ACCOUNT_REPLY)
        return JSONResponse({"code": 0, "msg": "disabled account"})
    # 待审批：认领绑定照常（上面已处理）；其余与企业微信、海外通道同一句——私聊回、群里不出声。
    if _pending:
        if message.get("chat_type") != "group":
            background_tasks.add_task(_send_reply, route["client"], chat_id,
                                      "你的账号还在等老板审批，审批通过后就能在这里派活了。")
        return JSONResponse({"code": 0, "msg": "pending account"})
    # 2) 群聊：@点名我的照常接；没 @ 的走「同事感」分流——寒暄 → 各 bot 人设化简短回应（纯模板零 LLM，风暴安全：bot 消息已在
    #    上面被丢）；业务 → 只由 Nova （总入口）接单派工，其余静默（有人接话又不四重复读）。杀开关 FF_GROUP_FREECHAT（默认
    #    开）；关掉即回到 「只认@」口径。
    send_ack = True
    if message.get("chat_type") == "group":
        from poc_pharma.feishu import colleague
        background_tasks.add_task(colleague.remember_group, chat_id)  # 互聊群地址自动记录(晨会用)
        background_tasks.add_task(colleague.mark_chat_kind, chat_id, "group")  # 群聊标记(改价工具据此拒绝·#37)
        # 聚合认领：窗口内该 chat 已在聚合 → 后续文本直接归同一 responder（跳过重新@/分诊，解决「安排拜访」后续补「明天3点」被
        # 单独判沉默的碎片问题）。①只认**同一个发送人**的窗口（别人的话绝不拼进来、绝不按别人的身份办）；
        # ②这条明确 @ 了别的同事（不是窗口的主人）→ 不吞，交给下面正常的 @ 判定，让被点名的那位自己接。
        if _agg_enabled() and mtype == "text":
            _claim = _agg_claim(chat_id, _agg_sender)
            if _claim is not None:
                _named = _mentioned_bots(message)
                if not _named or _named == {_claim}:
                    _my0 = route["name"].split("-")[0]
                    if _claim == _my0:
                        _agg_schedule(chat_id, _my0, route, message, operator, send_ack=False,
                                      sender=_agg_sender)
                    return JSONResponse({"code": 0, "msg": "aggregated to ongoing"})
        mentions = message.get("mentions") or []
        my_name = route["name"].split("-")[0]
        hints = _BOT_NAME_HINTS.get(my_name, ())
        if any(h in (m.get("name") or "") for m in mentions for h in hints):
            # @点名我 → 接单，并记下会话粘性（之后的「2」「它呢」继续跟我聊）+ 处理留痕（代班核查用）
            background_tasks.add_task(colleague.set_last_agent, chat_id, my_name)
            background_tasks.add_task(_mark_handled, msg_id, my_name)
        else:
            # 代班哨：消息@了某位同事但不是我 → 若我是值班代班者,延迟核查他接没接到
            _m_targets = [n for n, hs in _BOT_NAME_HINTS.items()
                          if any(h in (m.get("name") or "") for m in mentions for h in hs)]
            if len(_m_targets) == 1 and my_name == _cover_duty(_m_targets[0]):
                background_tasks.add_task(_cover_check, route, chat_id, msg_id, _m_targets[0])
            # @小秘 的群消息归小秘协调（它会把活派给对口同事在群里贴答案）——其余 bot 一律沉默，绝不各自再跑分诊去抢答（否则
            # Atlas/Aria 会和小秘协调的结果重答）。
            if "secretary" in _m_targets and my_name != "secretary":
                return JSONResponse({"code": 0, "msg": "@secretary handled by secretary"})
            # 明确 @ 了别的同事（不是我）→ 那条归被点名的人，我不再跑分诊去接（原来正开着聚合窗口的那位会把它并进自己的窗口「吞掉」；
            # 没窗口时也可能被分诊判给我、和被点名的那位重答）。代班哨照上面照常挂。
            if _m_targets:
                return JSONResponse({"code": 0, "msg": "group message not for this bot"})
            # @ 的是「非本系统的机器人」（别的应用·包括服务方自己的机器人）→ 那条是给它的，六位同事一律静默
            if _mentions_foreign_bot(mentions):
                return JSONResponse({"code": 0, "msg": "group message for another bot"})
            from poc_pharma.shared.feature_flags import ff
            if not ff("GROUP_FREECHAT", default=True):
                return JSONResponse({"code": 0, "msg": "group message not for this bot"})
            _text = ""
            if mtype == "text":
                try:
                    _text = colleague.strip_mentions(
                        json.loads(message.get("content") or "{}").get("text", "")
                    )
                except Exception:
                    _text = ""
            if _text and colleague.is_greeting(_text):
                # 寒暄点名（「在吗 Aria」「Atlas 早」）→ 只有被点名的回，其余沉默；
                # 没点名（「大家早上好」）→ 全员人设化回应。被点名者顺手记会话粘性。
                _targets = colleague.greeting_targets(_text)
                if _targets and my_name not in _targets:
                    # 代班哨：寒暄点名的那位若掉线没接到,值班者 12s 后出来说明
                    if len(_targets) == 1 and my_name == _cover_duty(_targets[0]):
                        background_tasks.add_task(_cover_check, route, chat_id, msg_id, _targets[0])
                    return JSONResponse({"code": 0, "msg": "greeting not for this bot"})
                if _targets:
                    background_tasks.add_task(colleague.set_last_agent, chat_id, my_name)
                    background_tasks.add_task(_mark_handled, msg_id, my_name)
                background_tasks.add_task(_reply_group_greeting, route, chat_id, _text)
                return JSONResponse({"code": 0, "msg": "greeting"})
            # 对口路由：不@时由「对口的那位」出来，其余沉默；人和人聊天不插话，紧急词才主动出来提醒（不发 ACK，是插话不是接单）。
            if not _text:
                # 非文本（图/文件等）不@就不接——员工互相发截图/文件是人聊人，
                # bot 凑上去回话很怪；要 bot 看图就@它（@路径全类型照常处理）。
                return JSONResponse({"code": 0, "msg": "group chitchat, staying quiet"})
            else:
                try:
                    _last = await asyncio.wait_for(colleague.get_last_agent(chat_id), timeout=0.8)
                except Exception:
                    _last = None
                # AI 理解意图判该谁接（替代关键词），LLM 不可用 fail-open 回退关键词
                responder, send_ack = await _group_responder(msg_id, _text, _last)
                if responder == "all":
                    # 问大家/点名全体 → 各 Agent 各自冒泡（自己身份回，像真团队各报近况）；Ann 也纳入——配了 FEISHU_CONCIERGE_APP_ID 才有它
                    # 的 bot 冒泡。各自直接处理、不发 ACK（免多个「正在处理」刷屏）。
                    # 一条 all-hands=5 bot 全跑(5×LLM+5×扣分)——同群 60s 只放一轮，防「大家出来聊聊」刷屏式放大。Redis 挂了放行(fail-open·宁
                    # 多答不哑火)。
                    if not await _allhands_allowed(chat_id, msg_id):
                        return JSONResponse({"code": 0, "msg": "all-hands throttled"})
                    if my_name in ("sales", "client", "cockpit", "orchestrator", "concierge"):
                        background_tasks.add_task(colleague.set_last_agent, chat_id, my_name)
                        background_tasks.add_task(
                            _process_message_bg, chat_id, route, message,
                            send_ack=False, operator=operator)
                    return JSONResponse({"code": 0, "msg": "all-hands"})
                if responder is None:
                    return JSONResponse({"code": 0, "msg": "group chitchat, staying quiet"})
                if my_name != responder:
                    # 代班哨：对口的那位若掉线没接到,值班者 12s 后出来说明
                    if my_name == _cover_duty(responder):
                        background_tasks.add_task(_cover_check, route, chat_id, msg_id, responder)
                    return JSONResponse({"code": 0, "msg": "group message not for this bot"})
                background_tasks.add_task(colleague.set_last_agent, chat_id, my_name)
                background_tasks.add_task(_mark_handled, msg_id, my_name)

    if mtype in ("audio", "media", "video"):
        # 杀开关(爆炸半径)：whisper/ffmpeg 出问题时 FF_MULTIMODAL_MEDIA=0 单独关掉重处理，文字/图片/文件主链路照常——不用回滚整
        # 版。
        from poc_pharma.shared.feature_flags import ff
        if not ff("MULTIMODAL_MEDIA"):
            background_tasks.add_task(
                _send_reply, route["client"], chat_id,
                "语音/视频处理暂时维护中，麻烦先发文字或截图给我～",
            )
            return JSONResponse({"code": 0, "msg": "media disabled"})
        # 慢类型（本地 whisper/ffmpeg 预处理）：fire-and-forget + 并发闸排队，防多人同发打爆 GPU/CPU。
        task = asyncio.create_task(_process_slow_media(chat_id, route, message, operator))
        _BG_TASKS.add(task)
        task.add_done_callback(_BG_TASKS.discard)
    elif _agg_enabled() and mtype == "text":
        # 文本走聚合窗口（人会分几条发/打错改口）——首次开窗，后续同 chat 合并成一个意图。
        _agg_schedule(chat_id, route["name"].split("-")[0], route, message, operator, send_ack,
                      sender=_agg_sender)
    else:
        # 图片/文件/表情/富文本（或聚合关）：下载快，丢 FastAPI 后台任务（200 返回后跑，不阻塞秒回）。
        # send_ack=False 的场景：群内紧急词主动插话提醒（不是接单，不发「正在处理」回执）。
        background_tasks.add_task(
            _process_message_bg, chat_id, route, message, send_ack=send_ack, operator=operator
        )

    return JSONResponse({"code": 0, "msg": "handled"})

