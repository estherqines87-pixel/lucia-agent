"""企业微信「发表到客户朋友圈」任务（内容中心国内平台）。

官方接口（externalcontact/add_moment_task）只**创建发表任务**：企业微信把任务推给成员，**成员在企业微信里确认后才发表**到
客户朋友圈——半自动，不是直接发出。本模块只是这几个接口的薄封装（复用本机已接入的企业微信自建应用的调用凭证·client._access_token），
编排（审批、安全闸、幂等、结果）在 channels/publish_wecom_moments.py。

前提（官方「权限说明」）：企业要把本应用配置到「客户联系 → 可调用接口的应用」里（自建应用 secret 换的凭证才能调）；
上传附件资源也要这个配置（或有「企业客户」权限）。没配好 → 平台回无权限 → 诊断里说人话、告诉管理员去哪里加。
限制（官方）：图片最多 9 张 / 或 1 个视频（≤30 秒·≤10MB·MP4）/ 或 1 个链接，三选一；文字 ≤2000 字；
企业每月最多建 10 万条、每分钟最多 10 条；附件 media_id 三天有效。
令牌只放网址参数 access_token（官方要求）·网址不打日志。全部 best-effort：异常一律变成 (0, {})，绝不抛。
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

API = "https://qyapi.weixin.qq.com/cgi-bin"


def configured() -> bool:
    """建发表任务只要企业编号 + 自建应用 secret（不需要回调那几项）。"""
    return bool(os.getenv("WECOM_CORP_ID", "").strip() and os.getenv("WECOM_APP_SECRET", "").strip())


async def token() -> str:
    from poc_pharma.wecom import client
    return await client._access_token()


def drop_token() -> None:
    """平台说凭证失效（40014/42001）→ 清掉缓存，下次重新换（与私信发送同一个缓存）。"""
    from poc_pharma.wecom import client
    client._token_cache["token"], client._token_cache["exp"] = "", 0.0


async def _req(method: str, path: str, tok: str, *, params: dict[str, Any] | None = None,
               json_body: dict[str, Any] | None = None, files: dict[str, Any] | None = None,
               timeout: float = 30.0) -> tuple[int, dict[str, Any]]:
    from poc_pharma.channels import base
    try:
        async with base.http_client(timeout=timeout) as c:
            r = await c.request(method, f"{API}/{path}", params={**(params or {}), "access_token": tok},
                                json=json_body, files=files)
            try:
                body = r.json() or {}
            except ValueError:
                body = {}
            return r.status_code, body if isinstance(body, dict) else {}
    except Exception as exc:  # noqa: BLE001 - 只打类型名（异常文本可能带含凭证的网址）
        print(f"[wecom] 客户朋友圈请求失败: {type(exc).__name__}")
        return 0, {}


async def upload_attachment(tok: str, path: Path, media_type: str, mime: str) -> tuple[int, dict[str, Any]]:
    """上传附件资源（attachment_type=1 = 朋友圈）→ {media_id}。media_type: image / video。"""
    return await _req("POST", "media/upload_attachment", tok,
                      params={"media_type": media_type, "attachment_type": 1},
                      files={"media": (path.name, path.read_bytes(), mime)}, timeout=300.0)


async def add_moment_task(tok: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    """创建发表任务 → {jobid}（异步·24 小时有效）。"""
    return await _req("POST", "externalcontact/add_moment_task", tok, json_body=body, timeout=60.0)


async def moment_task_result(tok: str, jobid: str) -> tuple[int, dict[str, Any]]:
    """任务创建结果：status 1 开始 / 2 进行中 / 3 完成（result.errcode / moment_id / invalid_sender_list）。"""
    return await _req("GET", "externalcontact/get_moment_task_result", tok, params={"jobid": jobid})


async def follow_users(tok: str) -> tuple[int, dict[str, Any]]:
    """配置了客户联系功能的成员列表——连通自检用来确认本应用确实有客户联系的接口权限。"""
    return await _req("GET", "externalcontact/get_follow_user_list", tok)
