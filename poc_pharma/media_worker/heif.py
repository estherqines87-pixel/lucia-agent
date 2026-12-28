"""主服务进程里的 HEIC / HEIF 读取插件——行为照 pillow_heif 1.8 的 Pillow 插件，解码交给独立的媒体解码助手进程。

原来各处 `pillow_heif.register_heif_opener()` 之后直接 `Image.open(...)` 读 HEIC；现在改调本模块的
`register_heif_opener()`：同样在 Pillow 里登记一个名为 "HEIF" 的读取插件（同样的文件头判定、同样的扩展名与 MIME），
各处 `Image.open` / `formats=[..., "HEIF"]` / `ImageOps.exif_transpose` / `n_frames` / `seek` / `draft` 的写法一个字不用改。
区别只在于：读文件头与解码像素都由助手进程里的 pillow_heif 完成，本进程只拿回尺寸 / 模式 / 元数据（JSON）与像素字节，
再用 Pillow 自己的 frombytes 装进图像——像素逐个相同（见 tests/unit/test_v1020_gpl_isolation_parity.py）。

与 pillow_heif 插件逐项对照：
- 文件头：ftyp 后 4 字节是 heic/heix/heim/heis/hevc/hevx/hevm/hevs/mif1/msf1 才接（同 `_is_supported_heif`）；
- 打开：读出容器里每张顶层图像的尺寸 / 模式 / info（EXIF 已按 pillow_heif 规则把方向复位为 1、原方向记在
  info["original_orientation"]）；打不开 → SyntaxError（Pillow 接着试别的插件，与原来一致）；
- 解码：load() 时才解（懒加载）；LOAD_TRUNCATED_IMAGES 照传；非连拍图解完即丢掉原文件字节（n_frames 回到 1）；
- seek / tell / n_frames / is_animated / draft（取内嵌缩略图）同原插件；同一帧第二次 seek 回来 original_orientation=None
  （原插件对同一个 info 再调一次 set_orientation 的结果）；
- 不登记 HEIC 编码（原插件会登记用 x265 编码保存 HEIC——全项目没有任何地方保存 HEIC）；
- info 里 pillow_heif 自己的对象（depth_images 里的深度图对象）不跨进程，列表里换成 None。
"""
from __future__ import annotations

from typing import IO, Any

from PIL import Image, ImageFile

from poc_pharma.media_worker import client

FORMAT = "HEIF"
EXTENSIONS = [".heic", ".heics", ".heif", ".heifs", ".hif"]
_BRANDS = (b"heic", b"heix", b"heim", b"heis", b"hevc", b"hevx", b"hevm", b"hevs", b"mif1", b"msf1")
_OPEN_FAIL = ("OSError", "ValueError", "SyntaxError", "RuntimeError", "EOFError")


def _core_new(mode: str, size: tuple[int, int]) -> Any:
    """Image.core.new（Pillow 的 C 模块·类型存根没导出它）。"""
    core: Any = Image.core  # type: ignore[attr-defined]
    return core.new(mode, size)


def accept(prefix: bytes) -> bool:
    """同 pillow_heif `_is_supported_heif`。"""
    head = bytes(prefix[:12])
    return head[4:8] == b"ftyp" and head[8:12] in _BRANDS


class HeifImageFile(ImageFile.ImageFile):
    """Pillow 读取插件：HEIF 容器（解码在媒体解码助手进程里）。"""

    format = FORMAT
    format_description = "HEIF container"
    _close_exclusive_fp_after_loading = True

    def __init__(self, fp: Any = None, filename: Any = None) -> None:
        self._lw_frame = 0
        self._lw_loaded = False
        self._lw_draft: tuple[str | None, tuple[int, int]] | None = None
        self._lw_data: bytes | None = None
        self._lw_frames: list[dict[str, Any]] = []
        self._lw_seen: set[int] = set()
        super().__init__(fp, filename)

    def _open(self) -> None:
        fp: Any = self.fp
        pos = None
        try:
            pos = fp.tell()
        except (AttributeError, OSError):
            pos = None
        data = bytes(fp.read())
        if pos is not None:
            try:
                fp.seek(pos)
            except (AttributeError, OSError):
                pass
        try:
            meta = client.heif_open(data)
        except client.RemoteError as exc:
            if exc.kind in _OPEN_FAIL:
                raise SyntaxError(exc.msg) from None
            raise exc.as_exception() from None
        except client.MediaWorkerError as exc:
            raise SyntaxError(f"HEIF decoder unavailable ({exc.code})") from None
        self.custom_mimetype = meta["mimetype"]
        self._lw_data = data
        self._lw_frames = meta["frames"]
        self._lw_frame = int(meta["primary"])
        self._init_frame(self._lw_frame)
        self.tile = []

    def _init_frame(self, index: int) -> None:
        f = self._lw_frames[index]
        self._lw_draft = None
        self._lw_loaded = False
        self._size = f["size"]
        self._mode = f["mode"]
        if index in self._lw_seen:          # 同一个 info 再走一遍 set_orientation：方向早已复位 → None
            f["info"]["original_orientation"] = None
        self._lw_seen.add(index)
        self.info = f["info"]

    def load(self) -> Any:
        if self._lw_data is not None and not self._lw_loaded:
            try:
                mode, size, px = client.heif_decode(self._lw_data, frame=self.tell(), draft=self._lw_draft,
                                                    truncated=bool(ImageFile.LOAD_TRUNCATED_IMAGES))
            except client.RemoteError as exc:
                raise exc.as_exception() from None
            except client.MediaWorkerError as exc:
                raise OSError(f"HEIF decode failed ({exc.code})") from None
            self._size = size
            self.load_prepare()
            self.frombytes(bytes(px) if not isinstance(px, (bytes, bytearray)) else px, "raw", mode)
            self._lw_loaded = True
            if self.fp and getattr(self, "_exclusive_fp", False) and hasattr(self.fp, "close"):
                self.fp.close()
            self.fp = None
            if not self.is_animated:
                self._lw_data = None
                self._lw_draft = None
        return super().load()

    def load_prepare(self) -> None:
        if self._im is not None and (self.im.size != self.size or self.im.mode != self.mode):
            self.im = _core_new(self.mode, self.size)
        super().load_prepare()

    def draft(self, mode: str | None, size: tuple[int, int] | None) -> Any:
        if not size or self._lw_data is None or self._lw_loaded or self._lw_draft:
            return None
        try:
            res = client.heif_draft(self._lw_data, frame=self.tell(), mode=mode, size=(int(size[0]), int(size[1])))
        except (client.RemoteError, client.MediaWorkerError):
            return None
        if res is None:
            return None
        self._lw_draft = (mode, (int(size[0]), int(size[1])))
        self._size = res[1]
        self._mode = res[0]
        return self.mode, (0, 0, *res[1])

    def seek(self, frame: int) -> None:
        if not self._seek_check(frame):
            return
        self._lw_frame = frame
        self._init_frame(frame)
        self.im = _core_new(self._mode, self._size)
        exif = getattr(self, "_exif", None)
        if exif is not None and getattr(exif, "_loaded", None):
            exif._loaded = False

    def tell(self) -> int:
        return self._lw_frame

    def verify(self) -> None:
        pass

    @property
    def n_frames(self) -> int:
        return len(self._lw_frames) if self._lw_data is not None else 1

    @property
    def is_animated(self) -> bool:
        return self.n_frames > 1

    def _seek_check(self, frame: int) -> bool:
        if frame < 0 or frame >= self.n_frames:
            raise EOFError("attempt to seek outside sequence")
        return self.tell() != frame


def available() -> bool:
    """镜像里装了 pillow_heif（助手进程才读得了 HEIC）。"""
    return client.available("pillow_heif")


def register_heif_opener(**kwargs: Any) -> None:
    """取代 `pillow_heif.register_heif_opener()`：登记本模块的读取插件。没装 pillow_heif → ImportError（与原来一致）。"""
    if kwargs:
        raise TypeError("options are not supported (the decoder runs in a separate process with default options)")
    if not available():
        raise ImportError("pillow_heif is not installed")
    Image.register_open(FORMAT, HeifImageFile, accept)
    Image.register_mime(FORMAT, "image/heif")
    Image.register_extensions(FORMAT, EXTENSIONS)


def open_heif(fp: IO[bytes]) -> Image.Image:
    """直接按 HEIF 打开（测试 / 对照用）。"""
    register_heif_opener()
    return Image.open(fp, formats=[FORMAT])
