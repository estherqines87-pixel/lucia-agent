"""设置页「已接入的 MCP」端点（MCP 接入首批）——全部老板专属。

老板能做的只有：看（名称 / 只读 / 状态 / 钉死的指纹 / 最近调用）、停用 / 启用、填或清云存储连接信息。
**新增 MCP 服务器只能由厂商随版本登记**（shared/mcp_registry.SERVERS）——这里没有、也不会有「添加服务器」端点。
冻结也解不了：指纹对不上要等厂商重审、随新版本登记新指纹。

  GET  /api/dashboard/mcp/servers                  列表（?refresh=1 立即重新核对指纹）
  POST /api/dashboard/mcp/servers/{sid}/enabled    停用 / 启用 {on}
  POST /api/dashboard/mcp/cloud                    保存云存储连接信息并自检（凭证 field_crypto 加密存本机·没加密密钥拒存）
  POST /api/dashboard/mcp/cloud/clear              清掉云存储连接信息

只在企业自己的独立实例上开放（中央多租户栈 enabled=false / 写操作 409）。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from poc_pharma.dashboard_api import _boss_only, _boss_only_stepup
from poc_pharma.shared import mcp_gateway as gw
from poc_pharma.shared import mcp_registry as reg

router = APIRouter()

# 界面上会出现的固定文字（前端按原文查英文 / 马来语词典）
MSG: dict[str, str] = {
    "multi": "当前是多企业共享部署，MCP 接入只在企业自己的独立实例上开放",
    "no_eid": "本机还没有企业信息，请先完成开通",
    "forbidden": "无权操作此企业",
    "unknown": "没有这个 MCP 服务器",
    "redis": "暂时连接不上，请稍后再试",
    "no_key": "本机还没有配置加密密钥，为安全起见暂不保存云存储凭证，请联系服务台",
    "fields": "请把地址、Access Key、Secret Key 填完整",
    "bad_endpoint": "地址不对：要写成 https://… 的服务地址（局域网内的存储可以用 http://内网地址:端口）",
    "blocked_endpoint": "这个地址不允许使用（本机地址、云服务器元数据地址等）",
    "bad_bucket": "桶名写得不对：只能用小写字母、数字、点和短横线",
}


class EnabledBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    on: bool = True


class CloudBody(BaseModel):
    """endpoint=对象存储服务地址（如 https://s3.ap-southeast-1.amazonaws.com、https://oss-cn-hangzhou.aliyuncs.com、
    局域网 MinIO http://192.168.1.20:9000）·path_style=路径式访问（MinIO/Ceph 常用·AWS/OSS 关掉）·buckets=只许访问的桶（可空=账号能看到的全部）。"""
    model_config = ConfigDict(extra="ignore")
    endpoint: str = Field(default="", max_length=300)
    region: str = Field(default="", max_length=64)
    access_key_id: str = Field(default="", max_length=256)
    secret_access_key: str = Field(default="", max_length=256)
    path_style: bool = True
    buckets: list[str] | None = None


async def _eid_for(user: dict[str, Any]) -> int:
    from poc_pharma.shared import tenant
    if gw.multi_tenant():
        raise HTTPException(status_code=409, detail=MSG["multi"])
    eid = await tenant.own_eid()
    if not eid:
        raise HTTPException(status_code=409, detail=MSG["no_eid"])
    if user.get("enterprise_id") not in (None, eid):
        raise HTTPException(status_code=403, detail=MSG["forbidden"])
    return int(eid)


def _who(user: dict[str, Any]) -> str:
    return str(user.get("name") or user.get("account") or user.get("user_id") or "boss")


@router.get("/api/dashboard/mcp/servers")
async def mcp_servers(refresh: int = Query(default=0, ge=0, le=1),
                      user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    """已接入的 MCP 列表。多租户栈 → enabled=false（界面显示「只在独立实例开放」）。"""
    if gw.multi_tenant():
        return {"enabled": False, "servers": [], "encryption_ready": False, "registry_ok": not reg.validate()}
    eid = await _eid_for(user)
    try:
        rows = await gw.overview(eid, refresh=bool(refresh))
    except Exception:  # noqa: BLE001 - 状态库连不上：如实说
        raise HTTPException(status_code=503, detail=MSG["redis"]) from None
    return {"enabled": gw.globally_on(), "servers": rows, "encryption_ready": gw.encryption_ready(),
            "registry_ok": not reg.validate()}


@router.post("/api/dashboard/mcp/servers/{sid}/enabled")
async def mcp_set_enabled(sid: str, body: EnabledBody,
                          user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    eid = await _eid_for(user)
    if reg.get(sid) is None:
        raise HTTPException(status_code=404, detail=MSG["unknown"])
    try:
        await gw.set_enabled(eid, sid, bool(body.on))
    except Exception:  # noqa: BLE001
        raise HTTPException(status_code=503, detail=MSG["redis"]) from None
    gw._STATUS_CACHE.pop((eid, sid), None)
    gw._log("mcp_toggled", server=sid, on=bool(body.on), by=_who(user))
    return {"ok": True, "id": sid, "on": bool(body.on)}


def _bucket_name_ok(b: str) -> bool:
    from poc_pharma.mcp_servers import s3_readonly
    return bool(s3_readonly._BUCKET_RE.match(b))


def _clean_buckets(raw: list[str] | None) -> list[str]:
    out: list[str] = []
    for b in raw or []:
        b = str(b or "").strip()
        if not b:
            continue
        if not _bucket_name_ok(b):
            raise HTTPException(status_code=400, detail=MSG["bad_bucket"])
        if b not in out:
            out.append(b)
    return out[:20]


@router.post("/api/dashboard/mcp/cloud")
async def mcp_save_cloud(body: CloudBody, user: dict[str, Any] = Depends(_boss_only_stepup)) -> dict[str, Any]:
    """保存云存储连接信息 → 立刻只读自检（列一次桶）。返回 {ok, code, buckets}；code 由前端翻成人话。

    换云存储凭证＝能把公司文件的读取入口指到别处，先再验身（10 分钟窗）。"""
    eid = await _eid_for(user)
    endpoint = (body.endpoint or "").strip().rstrip("/")
    ak, sk = (body.access_key_id or "").strip(), (body.secret_access_key or "").strip()
    if not (endpoint and ak and sk):
        raise HTTPException(status_code=400, detail=MSG["fields"])
    from poc_pharma.mcp_servers import s3_readonly
    why = s3_readonly.check_endpoint(endpoint, resolve=False)
    if why == "blocked_host":
        raise HTTPException(status_code=400, detail=MSG["blocked_endpoint"])
    if why:
        raise HTTPException(status_code=400, detail=MSG["bad_endpoint"])
    buckets = _clean_buckets(body.buckets)
    if not gw.encryption_ready():
        raise HTTPException(status_code=409, detail=MSG["no_key"])
    try:
        await gw.save_cloud(eid, {"endpoint": endpoint, "region": (body.region or "").strip(), "access_key_id": ak,
                                  "secret_access_key": sk, "path_style": bool(body.path_style), "buckets": buckets},
                            _who(user))
    except gw.NotEncryptedError:
        raise HTTPException(status_code=409, detail=MSG["no_key"]) from None
    except Exception:  # noqa: BLE001
        raise HTTPException(status_code=503, detail=MSG["redis"]) from None
    gw._log("mcp_cloud_saved", by=_who(user), endpoint_host=endpoint.split("://", 1)[-1][:80])
    res = await gw.check_cloud(eid)
    return {"ok": bool(res.get("ok")), "code": str(res.get("code") or ""), "buckets": int(res.get("buckets") or 0)}


@router.post("/api/dashboard/mcp/cloud/clear")
async def mcp_clear_cloud(user: dict[str, Any] = Depends(_boss_only_stepup)) -> dict[str, Any]:
    eid = await _eid_for(user)
    try:
        await gw.clear_cloud(eid)
    except Exception:  # noqa: BLE001
        raise HTTPException(status_code=503, detail=MSG["redis"]) from None
    gw._STATUS_CACHE.pop((eid, "cloud_storage"), None)
    gw._log("mcp_cloud_cleared", by=_who(user))
    return {"ok": True}
