"""飞书 SDK 基类 - Mock 版本

飞书组件 1/18
业界对照: 类似 Anthropic SDK 的 base client

PoC 用 Mock 模式（不调真飞书）
切换到 lark-oapi SDK
"""

from __future__ import annotations

import os
from datetime import datetime, timedelta
from typing import Any

from poc_pharma.shared.feishu_domain import open_api_base
from poc_pharma.shared.http_client import DEFAULT_TIMEOUT, DOWNLOAD_TIMEOUT, get_client

# 飞书/Lark 开放平台 API 基址——按 env FEISHU_DOMAIN 切（大陆 feishu.cn / 海外 larksuite.com）。硬编码 feishu.cn 会让海
# 外(如马来西亚)客户的 Lark 租户凭证校验/建表/发消息全部失败（HIGH）。
FEISHU_BASE = open_api_base()


def _im_count(kind: str, channel: str = "feishu") -> None:
    """接口健康计数（通道无关口径）：只计数·固定种类·不存任何原文；绝不影响调用本身。channel 为空 = 不计（只给厂商自己用的独
    立应用：它的报错不该算进客户「飞书」通道的健康）。"""
    if not channel:
        return
    try:
        from poc_pharma.shared import im_health
        im_health.note(channel, kind)
    except Exception:  # noqa: BLE001
        pass


class FeishuClient:
    """飞书 SDK 基类

    PoC 用 Mock 模式（所有 API 调用返回模拟数据）
    替换为 lark-oapi.Client
    """

    def __init__(
        self,
        app_id: str | None = None,
        app_secret: str | None = None,
        mock_mode: bool = True,
        health_channel: str = "feishu",
    ) -> None:
        self.app_id = app_id or os.environ.get("FEISHU_APP_ID", "cli_mock_app")
        self.health_channel = health_channel   # 接口健康计数记到哪条通道（空串=不计）
        self.app_secret = app_secret or os.environ.get("FEISHU_APP_SECRET", "mock_secret")
        self.mock_mode = mock_mode
        self.tenant_access_token: str | None = None
        self._token_expires_at: datetime | None = None
        self._token_lock: Any = None   # 懒建 asyncio.Lock（构造时可能还没事件循环）

    async def _resolve_credentials(self) -> None:
        """凭证回退（部署审计）：无参构造 + env 没配时，落到的是 mock 占位凭证——真调飞书必鉴权失败。这里回退到配置助手存的凭证（
        13 个台账写入器/日历等全是无参构造，修这一处全部救活）。env 配了真值 → 不动。失败静默（后续报错如实）。"""
        if self.app_id and self.app_id != "cli_mock_app" \
                and self.app_secret and self.app_secret != "mock_secret":
            return
        try:
            from poc_pharma.shared import feishu_provision
            cred = await feishu_provision.primary_credentials()
            if cred:
                self.app_id, self.app_secret = cred
        except Exception:  # noqa: BLE001 - Redis 不可用等 → 保持原值，后续鉴权错误如实抛
            pass

    async def get_tenant_access_token(self) -> str:
        """获取 tenant_access_token（飞书企业级 token）。

        按 expire 缓存 + Lock 单飞取号——原先**每次 call_api 都真取一次**，每条回复白多一跳网络（数百 ms）且高峰打飞书
        token 端点（有频控）。飞书 token 有效期 2h，提前 5 分钟过期换新。
        """
        if self.mock_mode:
            self.tenant_access_token = "t-mock-tenant-access-token-xxxxxx"
            return self.tenant_access_token
        await self._resolve_credentials()   # env 没配时回退配置助手存的凭证（部署审计）
        now = datetime.now()
        if self.tenant_access_token and self._token_expires_at and now < self._token_expires_at:
            return self.tenant_access_token
        import asyncio as _aio
        if self._token_lock is None:
            self._token_lock = _aio.Lock()
        async with self._token_lock:
            # 双检：等锁期间别的协程可能已换好
            if self.tenant_access_token and self._token_expires_at \
                    and datetime.now() < self._token_expires_at:
                return self.tenant_access_token
            try:
                resp = await get_client().post(
                    f"{FEISHU_BASE}/auth/v3/tenant_access_token/internal",
                    json={"app_id": self.app_id, "app_secret": self.app_secret},
                    timeout=DEFAULT_TIMEOUT,
                )
                data = resp.json()
            except Exception:
                _im_count("token_fail", getattr(self, "health_channel", "feishu"))
                raise
            if data.get("code") != 0:
                _im_count("token_fail", getattr(self, "health_channel", "feishu"))
                raise RuntimeError(f"飞书 token 获取失败: {data.get('code')} {data.get('msg')}")
            self.tenant_access_token = data["tenant_access_token"]
            ttl = int(data.get("expire", 7200) or 7200)
            self._token_expires_at = datetime.now() + timedelta(seconds=max(60, ttl - 300))
            return self.tenant_access_token

    async def call_api(
        self,
        method: str,
        path: str,
        data: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """通用 API 调用"""
        if self.mock_mode:
            return {
                "code": 0,
                "msg": "success",
                "data": data or {},
                "_mock": True,
                "_method": method,
                "_path": path,
                "_timestamp": datetime.now().isoformat(),
            }
        # 真飞书调用
        token = await self.get_tenant_access_token()
        try:
            resp = await get_client().request(
                method,
                f"{FEISHU_BASE}{path}",
                headers={"Authorization": f"Bearer {token}"},
                json=data,
                timeout=DEFAULT_TIMEOUT,
            )
            out = dict(resp.json())
        except Exception:
            _im_count("api_error", getattr(self, "health_channel", "feishu"))
            raise
        # 接口健康计数：业务码非 0 = 报错（只记种类，不记码/消息）
        _im_count("ok_call" if out.get("code") == 0 else "api_error", getattr(self, "health_channel", "feishu"))
        return out

    async def download_resource(
        self, message_id: str, file_key: str, kind: str = "file"
    ) -> bytes:
        """下载一条消息里的资源（图片/文件/语音/视频），返回原始字节。

        飞书：GET /im/v1/messages/{message_id}/resources/{file_key}?type=image|file
        - 图片 / 表情贴纸：kind="image"（消息 content 里是 image_key）
        - 文件 / 语音 / 视频：kind="file"（消息 content 里是 file_key）
        需 bot 权限 im:resource。与 call_api 不同：返回 resp.content（二进制），不 JSON 解析。
        """
        if self.mock_mode:
            return b""
        token = await self.get_tenant_access_token()
        url = (
            f"{FEISHU_BASE}/im/v1/messages/{message_id}"
            f"/resources/{file_key}?type={kind}"
        )
        # 防炸弹 + 普查#18：下载字节上限（恶意/超大文件防 main 容器 OOM）。原来的 get() 是非流式——httpx 在返回前就把**整个响应
        # 体**缓冲进内存了（实测 300MB body → RSS 31→711MB），60MB 上限在读完之后才查，挡不住它自己声称要挡的东西。改成流式：
        # Content-Length 有则预检，无则边读边计数，超限当场断连，绝不整份进内存。
        _max = int(os.getenv("MAX_DOWNLOAD_BYTES", "60000000"))  # 60MB(>PDF 上限 32MB,留余量)
        async with get_client().stream(
            "GET", url, headers={"Authorization": f"Bearer {token}"}, timeout=DOWNLOAD_TIMEOUT
        ) as resp:
            # 失败时飞书返回 JSON 错误体而非二进制：给出可读报错（handler 会优雅兜底）
            ctype = resp.headers.get("content-type", "")
            if resp.status_code != 200 or ctype.startswith("application/json"):
                err = (await resp.aread())[:200]
                raise RuntimeError(
                    f"飞书资源下载失败: HTTP {resp.status_code} "
                    f"{err.decode('utf-8', errors='replace')}"
                )
            _clen = resp.headers.get("content-length", "")
            if _clen.isdigit() and int(_clen) > _max:
                raise RuntimeError(f"飞书资源过大（{int(_clen) // 1_000_000}MB > {_max // 1_000_000}MB），拒绝下载")
            chunks: list[bytes] = []
            got = 0
            async for chunk in resp.aiter_bytes(1024 * 1024):
                got += len(chunk)
                if got > _max:
                    raise RuntimeError(f"飞书资源过大（>{_max // 1_000_000}MB），拒绝处理")
                chunks.append(chunk)
        return b"".join(chunks)

    def info(self) -> dict[str, Any]:
        """SDK 信息"""
        return {
            "app_id": self.app_id,
            "mock_mode": self.mock_mode,
            "tenant_name": "演示企业",  # 与知识包企业品牌一致(原误填留学公司,§4#15 收尾)
            "tenant_key": "FBMNVBLZOYE",
        }

    async def upload_file(self, file_path: str, file_name: str) -> str:
        """上传文件到飞书，返回 file_key（multipart，不走 call_api）。"""
        if self.mock_mode:
            return f"file_mock_{file_name}"
        token = await self.get_tenant_access_token()
        with open(file_path, "rb") as fh:
            files = {
                "file_type": (None, "stream"),
                "file_name": (None, file_name),
                "file": (file_name, fh, "application/octet-stream"),
            }
            resp = await get_client().post(
                f"{FEISHU_BASE}/im/v1/files",
                headers={"Authorization": f"Bearer {token}"},
                files=files,
                timeout=DOWNLOAD_TIMEOUT,
            )
        data = resp.json()
        if data.get("code") != 0:
            raise RuntimeError(f"飞书文件上传失败: {data.get('code')} {data.get('msg')}")
        return str(data["data"]["file_key"])

    async def upload_to_drive(
        self,
        file_path: str,
        file_name: str,
        parent_node: str,
        parent_type: str = "bitable_file",
    ) -> str:
        """上传文件到飞书云空间，返回 file_token（供多维表格附件字段使用）。

        与 upload_file 的区别：
        - upload_file → /im/v1/files → 给【消息】用的（返回 file_key）
        - upload_to_drive → /drive/v1/medias/upload_all → 给【多维表格附件字段】用的（返回 file_token）
        """
        if self.mock_mode:
            return f"drive_token_mock_{file_name}"
        token = await self.get_tenant_access_token()
        with open(file_path, "rb") as fh:
            size = str(os.fstat(fh.fileno()).st_size)
            fh.seek(0)
            files = {
                "file_name": (None, file_name),
                "parent_type": (None, parent_type),
                "parent_node": (None, parent_node),
                "size": (None, size),
                "file": (file_name, fh, "application/octet-stream"),
            }
            resp = await get_client().post(
                f"{FEISHU_BASE}/drive/v1/medias/upload_all",
                headers={"Authorization": f"Bearer {token}"},
                files=files,
                timeout=DOWNLOAD_TIMEOUT,
            )
        data = resp.json()
        if data.get("code") != 0:
            raise RuntimeError(
                f"飞书云空间文件上传失败: {data.get('code')} {data.get('msg')}"
            )
        return str(data["data"]["file_token"])

    async def write_bitable_records(
        self, app_token: str, table_id: str, records: list[dict[str, str]]
    ) -> dict:
        """批量写记录到多维表格。records: [{"字段名": "值", ...}, ...]，值都用字符串。

        本方法是全部 11+ 台账写入器的唯一咽喉——失败时 records 先落死信队列（bitable_dlq，Postgres 耐久+on-call 提醒）
        再抛，根治「写失败=静默蒸发」。
        """
        if self.mock_mode:
            return {"code": 0, "mock": True, "written": len(records)}
        try:
            token = await self.get_tenant_access_token()
            url = (
                f"{FEISHU_BASE}/bitable/v1/apps/{app_token}"
                f"/tables/{table_id}/records/batch_create"
            )
            body = {"records": [{"fields": r} for r in records]}
            resp = await get_client().post(
                url,
                headers={"Authorization": f"Bearer {token}",
                         "Content-Type": "application/json"},
                json=body,
                timeout=DEFAULT_TIMEOUT,
            )
            data = resp.json()
        except Exception as exc:
            await self._bitable_dlq(app_token, table_id, records, repr(exc))
            raise
        if data.get("code") != 0:
            err = f"多维表格写入失败: {data.get('code')} {data.get('msg')}"
            await self._bitable_dlq(app_token, table_id, records, err)
            raise RuntimeError(err)
        # 写成功=不可逆副作用——通知重试层"失败也别整体重跑"（防重复台账行）
        try:
            from poc_pharma.shared.llm_retry import mark_side_effect

            mark_side_effect()
        except Exception:  # noqa: BLE001
            pass
        return data

    @staticmethod
    async def _bitable_dlq(
        app_token: str, table_id: str, records: list[dict[str, str]], error: str
    ) -> None:
        """写失败 → 死信兜底（懒导入+吞错：死信层自己绝不能成为新故障源）。"""
        try:
            from poc_pharma.feishu import bitable_dlq

            await bitable_dlq.capture(app_token, table_id, records, error)
        except Exception as exc:  # noqa: BLE001
            print(f"[bitable-dlq] 兜底调用失败(忽略): {type(exc).__name__}: {exc}")
