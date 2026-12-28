"""媒体解码助手的管道协议（只用标准库·主服务与助手两端共用·不含任何解码库）。

一条消息 = 12 字节头 + JSON 元数据 + 载荷字节：
  头：魔数 b"LMW1" + JSON 长度（u32）+ 载荷长度（u32），大端；
  JSON：UTF-8，只放参数 / 元数据；
  载荷：文件字节（请求）或解码结果（像素 / PCM 字节）。

「保持距离」：两端只交换字节与 JSON，不共享任何内存对象。JSON 里放不下的类型这样表示——
  bytes → {"$b": base64}；tuple → {"$t": [...]}；键不是字符串的 dict → {"$d": [[k, v], ...]}；
  其它对象（例如解码库自己的类实例）不传：在列表里换成 null，在字典里丢掉这个键。
"""
from __future__ import annotations

import base64
import json
import os
import struct
from typing import Any

MAGIC = b"LMW1"
HEAD = struct.Struct(">4sII")
MAX_META = 8 << 20            # 单条 JSON 上限 8MB（HEIF 的 EXIF/XMP/ICC 元数据也远小于它）
_DROP = object()


class WireError(ValueError):
    """消息格式不对（魔数 / 长度 / JSON）。"""


def _enc(obj: Any) -> Any:
    if obj is None or isinstance(obj, (bool, int, float, str)):
        return obj
    if isinstance(obj, (bytes, bytearray, memoryview)):
        return {"$b": base64.b64encode(bytes(obj)).decode("ascii")}
    if isinstance(obj, tuple):
        return {"$t": [None if (v := _enc(x)) is _DROP else v for x in obj]}
    if isinstance(obj, list):
        return [None if (v := _enc(x)) is _DROP else v for x in obj]
    if isinstance(obj, dict):
        if all(isinstance(k, str) for k in obj):
            out: dict[str, Any] = {}
            for k, x in obj.items():
                v = _enc(x)
                if v is not _DROP:
                    out[k] = v
            return out
        pairs = []
        for k, x in obj.items():
            ek, ev = _enc(k), _enc(x)
            if ek is not _DROP and ev is not _DROP:
                pairs.append([ek, ev])
        return {"$d": pairs}
    return _DROP


def to_json(obj: Any) -> Any:
    """Python 值 → 可 JSON 化的值（见模块说明的标记规则）。"""
    v = _enc(obj)
    return None if v is _DROP else v


def _key(k: Any) -> Any:
    return tuple(k) if isinstance(k, list) else k


def from_json(obj: Any) -> Any:
    """to_json 的逆运算。"""
    if isinstance(obj, list):
        return [from_json(x) for x in obj]
    if isinstance(obj, dict):
        if len(obj) == 1:
            ((tag, val),) = obj.items()
            if tag == "$b" and isinstance(val, str):
                return base64.b64decode(val.encode("ascii"), validate=True)
            if tag == "$t" and isinstance(val, list):
                return tuple(from_json(x) for x in val)
            if tag == "$d" and isinstance(val, list):
                return {_key(from_json(p[0])): from_json(p[1]) for p in val
                        if isinstance(p, list) and len(p) == 2}
        return {str(k): from_json(x) for k, x in obj.items()}
    return obj


def pack(meta: dict[str, Any], payload: bytes | bytearray | memoryview = b"") -> list[bytes | memoryview]:
    """一条消息的各段（头 + JSON + 载荷）。载荷不拷贝，交给调用方逐段写出。"""
    js = json.dumps(meta, ensure_ascii=True, separators=(",", ":")).encode("ascii")
    if len(js) > MAX_META:
        raise WireError("meta too large")
    n = len(payload)
    if n > 0xFFFFFFFF:
        raise WireError("payload too large")
    return [HEAD.pack(MAGIC, len(js), n), js, memoryview(payload)]


def parse_head(head: bytes) -> tuple[int, int]:
    """头 → (JSON 长度, 载荷长度)。魔数不对 / JSON 过大 → WireError。"""
    if len(head) != HEAD.size:
        raise WireError("short head")
    magic, jn, pn = HEAD.unpack(head)
    if magic != MAGIC:
        raise WireError("bad magic")
    if jn > MAX_META:
        raise WireError("meta too large")
    return int(jn), int(pn)


def parse_meta(raw: bytes) -> dict[str, Any]:
    try:
        meta = json.loads(raw.decode("ascii"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise WireError("bad json") from exc
    if not isinstance(meta, dict):
        raise WireError("meta must be an object")
    return meta


# ── 阻塞读写（助手进程那一端用；主服务那端带期限，见 client.py）──────────────────
def read_exact(fd: int, n: int) -> bytearray | None:
    """读满 n 字节；对端关闭（一个字节都没读到）→ None；读到一半断开 → WireError。"""
    buf = bytearray(n)
    mv = memoryview(buf)
    got = 0
    while got < n:
        k = os.readv(fd, [mv[got:]])
        if k == 0:
            if got == 0:
                return None
            raise WireError("truncated message")
        got += k
    return buf


def write_all(fd: int, parts: list[bytes | memoryview]) -> None:
    for part in parts:
        mv = memoryview(part).cast("B")
        off = 0
        while off < len(mv):
            off += os.write(fd, mv[off:off + (1 << 20)])
