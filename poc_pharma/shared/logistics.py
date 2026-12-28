"""物流查询：AI 同事直接查快递到哪了。

适配器框架 + 第一家：**快递100 实时查询接口**（国内快递聚合·客户自己在快递100 企业版开通、配齐两项凭证才点亮）：
  POST https://poll.kuaidi100.com/poll/query.do  表单 customer / sign / param
  param = {"com": 快递公司编码, "num": 单号, "phone": 收寄件人手机号后四位（顺丰等要求）, "resultv2": "4"}
  sign  = MD5(param + key + customer) 转大写
  不知道快递公司 → 先用单号识别接口 autonumber/auto 猜（取第一个）。
  state：0 在途 1 揽收 2 疑难 3 签收 4 退签 5 派件 6 退回 7 转投 8 清关 10 待清关 11 清关中 12 已清关 13 清关异常 14 拒签。
以后接别家（菜鸟裹裹、17TRACK 海外等）：实现同样的 `query(num, com, phone_tail)` → TrackResult 登记进 PROVIDERS 即可。

纪律：单号与手机号后四位**不进日志**（只记快递公司编码与结果状态）；一个单号 10 分钟内重复查直接用缓存（快递100 按次计费）；
每个企业每天最多查 `LOGISTICS_DAILY_CAP` 次（默认 500·防被刷）；物流轨迹文字是第三方内容 → 交给同事前过注入中和 + 打污染标记。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from dataclasses import dataclass, field
from typing import Any

STATE_CN = {"0": "运输中", "1": "已揽收", "2": "疑难件（需要联系快递）", "3": "已签收", "4": "退签", "5": "派件中",
            "6": "退回中", "7": "转投", "8": "清关中", "10": "待清关", "11": "清关中", "12": "已清关", "13": "清关异常",
            "14": "拒签"}
_NUM = re.compile(r"^[A-Za-z0-9-]{6,40}$")
_COM = re.compile(r"^[a-z0-9_]{2,40}$")
_cache: dict[str, tuple[float, Any]] = {}
_day: dict[str, int] = {}


@dataclass
class TrackResult:
    ok: bool
    carrier: str = ""
    state: str = ""
    state_text: str = ""
    signed: bool = False
    events: list[dict[str, str]] = field(default_factory=list)   # [{"time", "text"}]·最新在前
    error: str = ""          # not_configured / bad_number / not_found / need_phone / rate_limited / provider_error / daily_cap


def enabled() -> bool:
    try:
        from poc_pharma.shared import runtime_flags
        return runtime_flags.is_on("FF_LOGISTICS")
    except Exception:  # noqa: BLE001
        return True


# ── 快递100 ───────────────────────────────────────────────────────────────────
class Kuaidi100:
    name = "kuaidi100"
    QUERY = "https://poll.kuaidi100.com/poll/query.do"
    AUTO = "https://www.kuaidi100.com/autonumber/auto"

    def configured(self) -> bool:
        return bool(os.getenv("KUAIDI100_KEY", "").strip() and os.getenv("KUAIDI100_CUSTOMER", "").strip())

    @staticmethod
    def sign(param: str, key: str, customer: str) -> str:
        return hashlib.md5((param + key + customer).encode()).hexdigest().upper()  # nosec B324 - 平台规定的签名算法

    async def _client(self) -> Any:
        from poc_pharma.channels import base
        return base.http_client(timeout=12.0)

    async def detect(self, num: str) -> str:
        try:
            async with await self._client() as c:
                r = await c.get(self.AUTO, params={"num": num, "key": os.getenv("KUAIDI100_KEY", "").strip()})
                d = r.json() if r.status_code == 200 else []
        except Exception as exc:  # noqa: BLE001
            print(f"[logistics] 识别快递公司失败: {type(exc).__name__}")
            return ""
        if isinstance(d, list) and d and isinstance(d[0], dict):
            com = str(d[0].get("comCode") or "")
            return com if _COM.match(com) else ""
        return ""

    async def query(self, num: str, com: str, phone_tail: str = "") -> TrackResult:
        key = os.getenv("KUAIDI100_KEY", "").strip()
        customer = os.getenv("KUAIDI100_CUSTOMER", "").strip()
        param_d: dict[str, str] = {"com": com, "num": num, "resultv2": "4"}
        if phone_tail:
            param_d["phone"] = phone_tail
        param = json.dumps(param_d, ensure_ascii=False, separators=(",", ":"))
        try:
            async with await self._client() as c:
                r = await c.post(self.QUERY, data={"customer": customer, "sign": self.sign(param, key, customer),
                                                   "param": param})
                d = r.json() if r.content else {}
        except Exception as exc:  # noqa: BLE001
            print(f"[logistics] 查询失败: {type(exc).__name__}")
            return TrackResult(ok=False, carrier=com, error="provider_error")
        if not isinstance(d, dict):
            return TrackResult(ok=False, carrier=com, error="provider_error")
        if str(d.get("status") or "") != "200" or str(d.get("message") or "") != "ok":
            code = str(d.get("returnCode") or d.get("status") or "")
            msg = str(d.get("message") or "")
            err = ("need_phone" if "手机" in msg or "phone" in msg.lower() else
                   "rate_limited" if code in ("503", "601") else "not_found" if code in ("400", "500") else "provider_error")
            return TrackResult(ok=False, carrier=com, error=err)
        state = str(d.get("state") or "")
        events = [{"time": str(x.get("ftime") or x.get("time") or "")[:19], "text": str(x.get("context") or "")[:300]}
                  for x in (d.get("data") or []) if isinstance(x, dict)][:30]
        return TrackResult(ok=True, carrier=str(d.get("com") or com), state=state,
                           state_text=STATE_CN.get(state, "状态未知"), signed=state == "3", events=events)


PROVIDERS: dict[str, Any] = {"kuaidi100": Kuaidi100()}


def provider() -> Any | None:
    name = os.getenv("LOGISTICS_PROVIDER", "kuaidi100").strip() or "kuaidi100"
    p = PROVIDERS.get(name)
    return p if p is not None and p.configured() else None


def configured() -> bool:
    return provider() is not None


def _daily_ok(eid: Any) -> bool:
    cap = int(os.getenv("LOGISTICS_DAILY_CAP", "500") or 500)
    k = f"{eid}:{time.strftime('%Y%m%d')}"
    if len(_day) > 1000:
        _day.clear()
    _day[k] = _day.get(k, 0) + 1
    return _day[k] <= cap


async def track(num: str, carrier: str = "", phone_tail: str = "", *, eid: Any = None) -> TrackResult:
    """查一个单号。没配凭证 / 关着 → not_configured；单号格式不对 → bad_number。"""
    if not enabled() or provider() is None:
        return TrackResult(ok=False, error="not_configured")
    n = re.sub(r"\s+", "", str(num or "")).upper()
    if not _NUM.match(n):
        return TrackResult(ok=False, error="bad_number")
    tail = re.sub(r"\D", "", str(phone_tail or ""))[-4:]
    com = str(carrier or "").strip().lower()
    if com and not _COM.match(com):
        com = ""
    ck = hashlib.sha256(f"{eid}|{n}|{com}|{tail}".encode()).hexdigest()
    hit = _cache.get(ck)
    if hit and time.time() - hit[0] < 600:
        return hit[1]
    if not _daily_ok(eid):
        return TrackResult(ok=False, error="daily_cap")
    p = provider()
    if not com:
        com = await p.detect(n)
        if not com:
            return TrackResult(ok=False, error="not_found")
    res = await p.query(n, com, tail)
    if len(_cache) > 2000:
        _cache.clear()
    _cache[ck] = (time.time(), res)
    return res
