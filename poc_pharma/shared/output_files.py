"""对话产出物收集。

背景：生成的报价单/合同/PPT/产品图落在各 agent 【自己的 tmpfs】（不共享给 main），飞书路径由
agent 自己上传给飞书；Dashboard/网页/桌面走 HTTP，main 读不到 agent 的文件。解法=agent 在
【自己进程内】把生成物 base64 打包，随 /ask 响应带回，main 原样转发，前端内联渲染（图片直接显、
文档给下载）。**无需共享卷**。

用法（都在 agent 进程内、同一请求 task）：
- 能力/agent 产出文件后 `record(path)`；
- service_base /ask 处理器在 agent.ask() 后 `pack()` 取回 [{name,mime,b64,size}]，塞进响应；
- contextvar 天然 task 隔离：每个请求独立、绝不串到别人的对话。

价格红线正交：只搬运【已生成的价格红线安全文件】(生成器已按 rx_excluded 跳过处方药价)；本模块不碰价格、
不做任何生成。体积硬上限（默认单文件 8MB、总 24MB）防 JSON 爆；超限只丢该文件+留一行日志，绝不抛。
"""
from __future__ import annotations

import base64
import contextvars
import os
from pathlib import Path

_FILES: contextvars.ContextVar[list[str] | None] = contextvars.ContextVar("qk_output_files", default=None)

_MAX_ONE = int(os.getenv("OUTPUT_FILE_MAX_BYTES", str(8 * 1024 * 1024)))     # 单文件上限
_MAX_TOTAL = int(os.getenv("OUTPUT_FILES_TOTAL_BYTES", str(24 * 1024 * 1024)))  # 一轮总上限

_MIME = {
    ".pdf": "application/pdf", ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".webp": "image/webp", ".gif": "image/gif",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".txt": "text/plain",
}


def record(path: str | None) -> None:
    """登记一个本轮产出的文件路径（去重·同一 task 内累加）。空/异常静默。"""
    if not path:
        return
    try:
        cur = _FILES.get()
        if cur is None:
            cur = []
            _FILES.set(cur)
        p = str(path)
        if p not in cur:
            cur.append(p)
    except Exception:  # noqa: BLE001
        pass


def reset() -> None:
    _FILES.set(None)


def pack() -> list[dict[str, object]]:
    """把本轮登记的文件读成 [{name,mime,b64,size}]（base64）。

    体积超限的文件跳过（只留元信息提示前端"过大未内联"）；任何异常 → 跳过该文件，绝不抛、绝不影响回复。
    """
    paths = _FILES.get() or []
    out: list[dict[str, object]] = []
    total = 0
    for p in paths:
        try:
            fp = Path(p)
            if not fp.is_file():
                continue
            size = fp.stat().st_size
            name = fp.name
            mime = _MIME.get(fp.suffix.lower(), "application/octet-stream")
            if size > _MAX_ONE or total + size > _MAX_TOTAL:
                out.append({"name": name, "mime": mime, "size": size, "b64": "", "too_large": True})
                continue
            data = fp.read_bytes()
            out.append({"name": name, "mime": mime, "size": size,
                        "b64": base64.b64encode(data).decode("ascii")})
            total += size
        except Exception:  # noqa: BLE001 - 单个文件出错不影响其它/不影响回复
            continue
    return out


# ── 生成文件统一落盘目录────────────────────────────
# 背景：报价单/合同/PPT/产品图/周报都默认写 `poc_pharma/generated_outputs/`（相对 cwd），
# 该目录在 read_only 容器里由 compose 挂 tmpfs——Docker 会继承镜像内目录的属主/权限，
# 镜像里它是 root:0755 时 uid 10001 写不进 → **所有文件生成 PermissionError**（实测：AI 只能
# 跟老板说"出文件的权限没放开"）。镜像侧已预建 app 属主根治；这里是代码兜底：探测不可写就
# 回落 /tmp（tmpfs·恒可写），文件照出。探测结果缓存（每进程一次）。
_OUT_DIR_CACHE: Path | None = None


def writable_output_dir() -> Path:
    """返回可写的生成文件目录：generated_outputs 可写→用它；不可写→回落 /tmp/qk_outputs。"""
    global _OUT_DIR_CACHE
    if _OUT_DIR_CACHE is not None:
        return _OUT_DIR_CACHE
    primary = Path("poc_pharma/generated_outputs")
    try:
        primary.mkdir(parents=True, exist_ok=True)
        probe = primary / ".wprobe"
        probe.write_bytes(b"")
        probe.unlink()
        _OUT_DIR_CACHE = primary
    except OSError:
        fallback = Path("/tmp/qk_outputs")
        try:
            fallback.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        _OUT_DIR_CACHE = fallback
    return _OUT_DIR_CACHE
