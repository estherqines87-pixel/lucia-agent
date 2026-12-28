"""H 路「隐私与个人数据」修复 行为锁。

H-01 / H-02 发布与素材包原图直传（精确 GPS / 机型 / 拍摄时间随原图送到 Meta / TikTok / 公众号、打进手机素材包）
      → 一律像素重建（image_privacy）：同格式、同分辨率、色彩配置带回，EXIF / GPS / XMP / 注释全无；视频流拷贝去标签。
H-03 Pillow 13 的 convert()+save() 会照抄 JPEG COM 注释段 → 截图 / 读图转码改走 frombytes 重建。
H-04 删除账户 / 注销电脑后真名残留 → 登记不再存姓名、注销清登记信息、删账户连带去标识内容中心各处署名。
H-07 删素材 / 删草稿后 media_sift_marks / media_probe_choices(file) 残留 → 连带删 + 6 小时清扫兜底。
H-06 合规文档补托管 / 发布送平台（含境外）/ 员工电脑登记三句（三语）。"""
from __future__ import annotations

import io
import json
import re
import shutil
import subprocess
import zipfile
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from PIL import Image, ImageSequence, PngImagePlugin
from PIL.TiffImagePlugin import IFDRational

from poc_pharma.shared import image_privacy as ip
from poc_pharma.tests.unit import test_content_center_1018 as cc

mem = cc.mem
EMP = cc.EMP
ROOT = Path(__file__).resolve().parents[3]

ICC = b"\x00" * 128 + b"acspAPPL" + b"\x00" * 200
XMP = b'<?xpacket begin=""?><x:xmpmeta xmlns:x="adobe:ns:meta/">GPS 31.2304,121.4737</x:xmpmeta><?xpacket end="w"?>'
COMMENT = b"shot at home by Zhang San"


def _exif(orientation: int = 1) -> bytes:
    ex = Image.Exif()
    ex[0x010F] = "SecretCam"
    ex[0x0110] = "Model X"
    ex[0x0112] = orientation
    ex[0x0132] = "2026:10:27 10:00:00"
    ex[0x8825] = {1: "N", 2: (IFDRational(31, 1), IFDRational(13, 1), IFDRational(49, 1)),
                  3: "E", 4: (IFDRational(121, 1), IFDRational(28, 1), IFDRational(25, 1))}
    return ex.tobytes()


def _jpeg(path: Path, size: tuple[int, int] = (1080, 1080), orientation: int = 1,
          color: tuple[int, int, int] = (200, 40, 40)) -> Path:
    Image.new("RGB", size, color).save(path, "JPEG", quality=92, exif=_exif(orientation), icc_profile=ICC, xmp=XMP,
                                       comment=COMMENT)
    return path


def _meta(p: Path | bytes) -> dict[str, bool]:
    with Image.open(io.BytesIO(p) if isinstance(p, bytes) else p) as im:
        ex = im.getexif()
        return {"exif": bool(ex), "gps": bool(ex.get_ifd(0x8825)), "xmp": "xmp" in im.info,
                "comment": "comment" in im.info, "icc": "icc_profile" in im.info}


def _dirty(p: Path | bytes) -> bool:
    m = _meta(p)
    return m["exif"] or m["gps"] or m["xmp"] or m["comment"]


def _no_secrets(data: bytes) -> bool:
    return COMMENT not in data and b"xmpmeta" not in data and b"SecretCam" not in data and b"Model X" not in data


# ══ H-01 发布：原图合规也一律像素重建 ══════════════════════════════════════
@pytest.mark.parametrize("platform", ["facebook", "instagram", "threads"])
def test_h01_meta三平台_合规原图也重编码_无exif_gps_xmp_注释_尺寸与色彩不变(tmp_path: Path, platform: str) -> None:
    from poc_pharma.channels import publish_meta as pm
    from poc_pharma.shared import content_jobs as cj
    src = _jpeg(tmp_path / "m_000000000001.jpg")
    assert _meta(src)["gps"] and _meta(src)["comment"] and _meta(src)["xmp"], "样本本身带全套元数据"
    p, mime = pm._prep_image_sync(src, platform)
    assert p != src and mime == "image/jpeg" and cj._PUB_FILE.match(p.name), "不再 uses_original"
    data = p.read_bytes()
    assert not _dirty(p) and _no_secrets(data)
    assert _meta(p)["icc"], "色彩配置带回去（不是个人信息·丢了颜色会偏）"
    with Image.open(p) as im:
        assert im.size == (1080, 1080) and im.mode == "RGB"
        r, g, b = im.getpixel((10, 10))
        assert abs(r - 200) <= 3 and abs(g - 40) <= 3 and abs(b - 40) <= 3, "像素不变（质量 95 重编码）"


def test_h01_exif方向先转正再去元数据(tmp_path: Path) -> None:
    from poc_pharma.channels import publish_meta as pm
    src = _jpeg(tmp_path / "m_000000000009.jpg", size=(1200, 800), orientation=6)
    p, _ = pm._prep_image_sync(src, "facebook")
    with Image.open(p) as im:
        assert im.size == (800, 1200), "EXIF 丢之前先按方向转正，否则平台看到的是横躺的图"
    assert not _dirty(p)


def test_h01_png与gif同格式重建_透明与动图保留_文本块与注释不带(tmp_path: Path) -> None:
    from poc_pharma.channels import publish_meta as pm
    from poc_pharma.shared import content_jobs as cj
    png = tmp_path / "m_000000000002.png"
    pi = PngImagePlugin.PngInfo()
    pi.add_text("Comment", "lat 31.2304")
    pi.add_itxt("XML:com.adobe.xmp", "gps here")
    Image.new("RGBA", (640, 480), (10, 20, 30, 128)).save(png, "PNG", pnginfo=pi, exif=_exif(), icc_profile=ICC)
    p, mime = pm._prep_image_sync(png, "facebook")
    assert p.suffix == ".png" and mime == "image/png" and cj._PUB_FILE.match(p.name)
    with Image.open(p) as t:
        assert t.mode == "RGBA" and t.size == (640, 480) and t.getpixel((1, 1)) == (10, 20, 30, 128), "无损·透明保留"
        assert set(t.info) <= {"icc_profile"}, t.info
    data = p.read_bytes()
    assert b"lat 31" not in data and b"gps here" not in data and b"SecretCam" not in data
    gif = tmp_path / "m_000000000003.gif"
    frames = [Image.new("P", (64, 64), i) for i in range(3)]
    for f in frames:
        f.putpalette([v for i in range(256) for v in (i, 255 - i, 0)])
    frames[0].save(gif, "GIF", save_all=True, append_images=frames[1:], duration=[100, 200, 300], loop=0,
                   comment=b"gif gps 31.23")
    p, mime = pm._prep_image_sync(gif, "facebook")
    assert p.suffix == ".gif" and mime == "image/gif" and cj._PUB_FILE.match(p.name)
    with Image.open(p) as t:
        assert t.n_frames == 3 and "comment" not in t.info
        assert [fr.info.get("duration") for fr in ImageSequence.Iterator(t)] == [100, 200, 300]
        got = [fr.convert("RGB").tobytes() for fr in ImageSequence.Iterator(t)]
    with Image.open(gif) as g0:
        want = [fr.convert("RGB").tobytes() for fr in ImageSequence.Iterator(g0)]
    assert got == want, "逐帧像素一致"
    assert b"gif gps" not in p.read_bytes()


def test_h01_tiktok图集_合规原图也重编码(tmp_path: Path) -> None:
    from poc_pharma.channels import publish_tiktok as pt
    src = _jpeg(tmp_path / "m_000000000004.jpg", size=(1080, 1350))
    p = pt._prep_photo_sync(src)
    assert p != src and p.name.endswith("_tt.jpg") and not _dirty(p) and _no_secrets(p.read_bytes())
    with Image.open(p) as im:
        assert im.size == (1080, 1350)


def test_h01_公众号与youtube封面也不再原图直传(tmp_path: Path) -> None:
    from poc_pharma.channels import publish_wechat_mp as wx
    from poc_pharma.channels import publish_youtube as yt
    src = _jpeg(tmp_path / "m_000000000005.jpg", size=(800, 600))
    p = wx._prep_image_sync(src)
    assert p != src and p.name.endswith("_wx.jpg") and not _dirty(p) and _no_secrets(p.read_bytes())
    with Image.open(p) as im:
        assert im.size == (800, 600)
    got = yt._thumb_bytes(src)
    assert got is not None
    data, mime = got
    assert mime == "image/jpeg" and not _dirty(data) and _no_secrets(data)
    png = tmp_path / "cover.png"
    pi = PngImagePlugin.PngInfo()
    pi.add_text("Comment", "lat 31.2304")
    Image.new("RGB", (100, 80), (1, 2, 3)).save(png, "PNG", pnginfo=pi, exif=_exif())
    got = yt._thumb_bytes(png)
    assert got is not None
    data, mime = got
    assert mime == "image/png" and not _dirty(data) and b"lat 31" not in data and b"SecretCam" not in data


def test_h01_发布转码图登记规则认png_gif_媒体服务mime带gif() -> None:
    from poc_pharma.channels import publish_media as pmedia
    from poc_pharma.shared import content_jobs as cj
    for n in ("pub_0123456789_fa.png", "pub_0123456789_fa.gif", "pub_0123456789_in.jpg", "pub_0123456789_wx.png",
              "pub_abcdefabcd_tt.jpg"):
        assert cj._PUB_FILE.match(n), n
    assert not cj._PUB_FILE.match("pub_0123456789_fa.webp") and not cj._PUB_FILE.match("m_000000000001.png")
    assert pmedia.MIME["gif"] == "image/gif"


# ══ H-02 手机素材包 ═════════════════════════════════════════════════════
async def test_h02_素材包_图文原图像素重建_原片流拷贝去gps(mem: cc.MemBackend, tmp_path: Path) -> None:
    from poc_pharma.shared import content_jobs as cj
    from poc_pharma.shared import content_store as cs
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("no ffmpeg")
    d = await cc._new(EMP)
    ddir = cs.media_dir(7, d["id"])
    _jpeg(ddir / "m_000000000001.jpg", size=(640, 480))
    mov = ddir / "m_000000000002.mov"
    subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
                    "-i", "testsrc=size=160x120:rate=10", "-t", "0.5", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    "-metadata", "location=+31.2304+121.4737/",
                    "-metadata", "com.apple.quicktime.location.ISO6709=+31.2304+121.4737/", str(mov)],
                   check=True, capture_output=True)
    assert b"+31.2304" in mov.read_bytes(), "原片带 GPS 标签"
    media = [{"id": "m_000000000001", "kind": "image", "name": "m_000000000001.jpg", "label": "IMG_0001.jpg",
              "rel_path": cs.rel_path(7, d["id"], "m_000000000001.jpg"), "sha256": "a" * 64, "size": 1},
             {"id": "m_000000000002", "kind": "video", "name": "m_000000000002.mov", "label": "IMG_0002.MOV",
              "rel_path": cs.rel_path(7, d["id"], "m_000000000002.mov"), "sha256": "b" * 64, "size": 1}]
    await cs.update(7, d["id"], {}, media=media)
    mem.rows[d["id"]]["status"] = "approved"
    zp = await cj.build_share_pack(mem.rows[d["id"]])
    with zipfile.ZipFile(zp) as z:
        names = z.namelist()
        assert "01.jpg" in names and "02.mov" in names, names
        img = z.read("01.jpg")
        vid = z.read("02.mov")
        readme = z.read("README.txt").decode("utf-8")
    assert not _dirty(img) and _no_secrets(img)
    with Image.open(io.BytesIO(img)) as im:
        assert im.size == (640, 480)
    assert b"+31.2304" not in vid and b"ISO6709" not in vid, "视频去掉了 GPS 标签"
    out = tmp_path / "v.mov"
    out.write_bytes(vid)
    pr = subprocess.run(["ffprobe", "-v", "error", "-show_format", "-show_streams", str(out)],
                        capture_output=True, text=True, check=True)
    assert "TAG:location" not in pr.stdout and "codec_name=h264" in pr.stdout, "流拷贝：画面没重编码、标签没了"
    assert "去除拍摄位置" in readme and "metadata" in readme and "Nota:" in readme, "三语说明写明已去元数据"


def test_h02_视频流拷贝_旋转矩阵保留(tmp_path: Path) -> None:
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("no ffmpeg")
    base = tmp_path / "base.mp4"
    subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
                    "-i", "testsrc=size=160x120:rate=10", "-t", "0.3", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    str(base)], check=True, capture_output=True)
    rot = tmp_path / "rot.mov"
    subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-display_rotation", "90",
                    "-i", str(base), "-c", "copy", "-metadata", "location=+31.2304+121.4737/", str(rot)],
                   check=True, capture_output=True)
    out = tmp_path / "out.mov"
    assert ip.strip_video_copy(rot, out)
    pr = subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-show_format", str(out)],
                        capture_output=True, text=True, check=True)
    assert "rotation=90" in pr.stdout or "rotation=-90" in pr.stdout, "旋转在显示矩阵里·流拷贝保留"
    assert "TAG:location" not in pr.stdout


# ══ H-03 截图 / 读图转码：COM 注释段不再照抄 ═════════════════════════════════
def test_h03_截图与读图转码不再照抄jpeg注释与xmp() -> None:
    from poc_pharma.shared import local_media as lm
    from poc_pharma.shared import media_reader as mr
    buf = io.BytesIO()
    Image.new("RGB", (1280, 720), (10, 200, 30)).save(buf, "JPEG", exif=_exif(), xmp=XMP, comment=COMMENT,
                                                       icc_profile=ICC)
    raw = buf.getvalue()
    assert _meta(raw)["comment"]
    t = lm._thumb_jpeg(raw)
    assert not _dirty(t) and _no_secrets(t)
    j = mr.to_jpeg("a.jpg", raw)
    assert not _dirty(j) and _no_secrets(j) and _meta(j)["icc"]
    j2 = mr.to_jpeg("a.jpg", raw, max_side=200)
    assert not _dirty(j2) and _no_secrets(j2)
    with Image.open(io.BytesIO(j2)) as im:
        assert max(im.size) <= 200


# ══ H-04 去标识 ═════════════════════════════════════════════════════════
class _Ctx:
    def __init__(self, conn: Any) -> None:
        self.conn = conn

    async def __aenter__(self) -> Any:
        return self.conn

    async def __aexit__(self, *e: Any) -> bool:
        return False


class _SqlConn:
    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[Any, ...]]] = []

    async def execute(self, q: str, *a: Any) -> str:
        self.calls.append((q, a))
        return "DELETE 2"

    async def fetchval(self, q: str, *a: Any) -> Any:
        self.calls.append((q, a))
        return None

    def transaction(self) -> Any:
        return _Ctx(None)


async def test_h04_电脑登记不存姓名_注销清登记信息() -> None:
    from poc_pharma.shared import local_render as lr
    f = lr._user_fields({**EMP, "name": "小陈"})
    assert "name" not in f and f["owner_keys"] == ["emp@x", "ou_emp"] and f["role"] == "sales"
    assert "小陈" not in json.dumps(f, ensure_ascii=False)
    c = _SqlConn()

    class _B(lr._PgBackend):
        def _conn(self) -> Any:
            return _Ctx(c)

        async def _ensure(self, conn: Any) -> None:
            return None

    await _B().revoke_agent("ra_x")
    q, a = c.calls[-1]
    assert "revoked=TRUE" in q and "info='{}'::jsonb" in q and "state='{}'::jsonb" in q and a == ("ra_x",)
    assert "key_hash" not in q, "密钥哈希与归属 id 留着（旧密钥回来只会被拒）"


async def test_h04_删除账户_内容中心署名一并去标识(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.db import db_client
    from poc_pharma.shared import account_lifecycle as al
    from poc_pharma.shared import account_security, user_profile

    class _Conn:
        def __init__(self) -> None:
            self.calls: list[tuple[str, tuple[Any, ...]]] = []

        async def execute(self, q: str, *a: Any) -> str:
            self.calls.append((q, a))
            return "UPDATE 1"

        async def fetch(self, q: str, *a: Any) -> list[dict[str, Any]]:
            self.calls.append((q, a))
            if "information_schema" in q:
                return [{"column_name": c} for c in ("account", "name", "feishu_open_id", "enterprise_id", "verified")]
            if "content_drafts" in q:
                return [{"id": 5, "eid": 7, "video": {"spec": {"aspect": "9:16"}, "edit": {
                    "v": 1, "rev": 3, "by": "小陈", "at": "t3", "ops": ["trim"],
                    "history": [{"rev": 2, "by": "小陈"}, {"rev": 1, "by": "王老板"}]}}}]
            return []

        async def fetchrow(self, q: str, *a: Any) -> dict[str, Any]:
            self.calls.append((q, a))
            if "FOR UPDATE" in q:
                return {"user_id": a[0], "role": "sales"}
            return {"account": "emp@x", "name": "小陈", "feishu_open_id": "ou_emp", "enterprise_id": 7}

        def transaction(self) -> Any:
            return _Ctx(None)

    c = _Conn()

    @asynccontextmanager
    async def fake_conn(dsn: Any = None):  # noqa: ANN202
        yield c
    monkeypatch.setattr(db_client, "get_connection", fake_conn)
    monkeypatch.setattr(user_profile, "_DDL_DONE", True)
    monkeypatch.setattr(account_security, "_DDL_DONE", True)
    monkeypatch.setattr(account_security, "forget_user", AsyncMock())
    assert await al.execute_deletion(3) is True
    ident_q = next(q for q, _ in c.calls if q.startswith("SELECT account, name, feishu_open_id, enterprise_id"))
    assert "FROM app_users" in ident_q
    ra = next((q, a) for q, a in c.calls if q.startswith("UPDATE render_agents"))
    assert ra[0] == "UPDATE render_agents SET revoked=TRUE, info='{}'::jsonb, state='{}'::jsonb WHERE user_id=$1"
    assert ra[1] == (3,)
    new_account = next(a[1] for q, a in c.calls if q.startswith("UPDATE app_users SET account=$2"))
    assert new_account.startswith("deleted-3-")
    for table in ("media_sift_marks", "media_probe_choices"):
        q, a = next((q, a) for q, a in c.calls if q.startswith(f"UPDATE {table} SET set_by=$4, set_by_name=$2"))
        assert "set_by = ANY($1::text[])" in q and "eid=$3" in q
        assert a == (["emp@x", "ou_emp"], "已删除成员", 7, new_account)
    q, a = next((q, a) for q, a in c.calls if q.startswith("UPDATE content_drafts SET created_by=$4, created_by_name=$2"))
    assert a == (["emp@x", "ou_emp"], "已删除成员", 7, new_account)
    sel = next((q, a) for q, a in c.calls if q.startswith("SELECT id, eid, video FROM content_drafts"))
    assert sel[1] == (["小陈", "emp@x", "ou_emp"], 7), "按真名 + 账号 + open_id 找署名·只在本企业"
    q, a = next((q, a) for q, a in c.calls if "jsonb_set(video, '{edit}'" in q)
    assert a[0] == 5 and a[1] == 7
    edit = json.loads(a[2])
    assert edit["by"] == "已删除成员" and [h["by"] for h in edit["history"]] == ["已删除成员", "王老板"]
    assert edit["ops"] == ["trim"] and edit["rev"] == 3 and edit["at"] == "t3", "只换署名·版本内容不动"
    assert "updated_at" not in q and "content_hash" not in q, "不动更新时间 / 内容指纹 / 审批"
    writes = [(q, a) for q, a in c.calls if q.startswith("UPDATE")]
    assert "小陈" not in json.dumps([a for _, a in writes], ensure_ascii=False), "写回去的参数里不再有真名"


async def test_h04_老假连接只给user_id与role_删除照常不崩(monkeypatch: pytest.MonkeyPatch) -> None:
    """现有 test_account_security 的假连接 fetchrow 只回 user_id/role、fetch 回列名——去标识扩展必须容得下。"""
    from poc_pharma.db import db_client
    from poc_pharma.shared import account_lifecycle as al
    from poc_pharma.shared import account_security, user_profile

    class _Conn:
        def __init__(self) -> None:
            self.sql: list[str] = []

        async def execute(self, q: str, *a: Any) -> str:
            self.sql.append(q)
            return "OK"

        async def fetch(self, q: str, *a: Any) -> list[dict[str, str]]:
            return [{"column_name": c} for c in ("account", "feishu_open_id", "verified")]

        async def fetchrow(self, q: str, *a: Any) -> dict[str, Any]:
            return {"user_id": a[0], "role": "sales"}

        def transaction(self) -> Any:
            return _Ctx(None)

    c = _Conn()

    @asynccontextmanager
    async def fake_conn(dsn: Any = None):  # noqa: ANN202
        yield c
    monkeypatch.setattr(db_client, "get_connection", fake_conn)
    monkeypatch.setattr(user_profile, "_DDL_DONE", True)
    monkeypatch.setattr(account_security, "_DDL_DONE", True)
    monkeypatch.setattr(account_security, "forget_user", AsyncMock())
    assert await al.execute_deletion(2) is True
    assert any(q.startswith("UPDATE render_agents SET revoked=TRUE, info='{}'::jsonb") for q in c.sql)
    assert not any(q.startswith("UPDATE media_sift_marks") for q in c.sql), "查不到账号 → 没有键可找·跳过"


# ══ H-07 残留表 ═════════════════════════════════════════════════════════
async def test_h07_删素材删草稿连带删判断与点选(mem: cc.MemBackend, monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma import content_api
    from poc_pharma.shared import content_store as cs
    from poc_pharma.shared import media_library as ml
    from poc_pharma.shared import media_organize as mo
    calls: list[tuple[Any, ...]] = []

    async def _f1(eid: int, did: int, media_id: str | None = None) -> None:
        calls.append(("marks", eid, did, media_id))

    async def _f2(eid: int, did: int, media_id: str | None = None) -> None:
        calls.append(("choices", eid, did, media_id))
    monkeypatch.setattr(mo, "forget", _f1)
    monkeypatch.setattr(ml, "forget", _f2)
    d = await cc._new(EMP)
    ddir = cs.media_dir(7, d["id"])
    (ddir / "m_000000000001.png").write_bytes(cc.PNG)
    await cs.update(7, d["id"], {}, media=[{"id": "m_000000000001", "kind": "image", "name": "m_000000000001.png",
                                           "rel_path": cs.rel_path(7, d["id"], "m_000000000001.png"),
                                           "sha256": "a" * 64, "size": 1}])
    await content_api.delete_media(d["id"], "m_000000000001", user=EMP)
    assert ("marks", 7, d["id"], "m_000000000001") in calls and ("choices", 7, d["id"], "m_000000000001") in calls
    await cs.delete(7, d["id"])
    assert ("marks", 7, d["id"], None) in calls and ("choices", 7, d["id"], None) in calls


async def test_h07_连带删的sql_整条草稿按前缀_单个素材含分段键_下划线转义() -> None:
    from poc_pharma.shared import media_library as ml
    from poc_pharma.shared import media_organize as mo
    c = _SqlConn()

    class _M(mo._PgBackend):
        def _conn(self) -> Any:
            return _Ctx(c)

    class _L(ml._PgBackend):
        def _conn(self) -> Any:
            return _Ctx(c)

    mo_done, ml_done = mo._DDL_DONE, ml._DDL_DONE
    mo._DDL_DONE = ml._DDL_DONE = True
    try:
        assert await _M().del_marks_for(7, 12, "m_000000000001") == 2
        q, a = c.calls[-1]
        assert "DELETE FROM media_sift_marks" in q and "ESCAPE" in q
        assert a == (7, "12:m_000000000001", "12:m\\_000000000001#%"), "精确键 + 分段键 LIKE（下划线转义）"
        await _M().del_marks_for(7, 12)
        q, a = c.calls[-1]
        assert a == (7, "12:%") and "LIKE" in q
        await _L().del_file_choices_for(7, 12, "m_000000000001")
        q, a = c.calls[-1]
        assert "DELETE FROM media_probe_choices" in q and "scope='file'" in q and a == (7, "12:m_000000000001")
        await _L().del_file_choices_for(7, 12)
        q, a = c.calls[-1]
        assert "scope='file'" in q and a == (7, "12:%"), "同机型记忆（preset）不动"
    finally:
        mo._DDL_DONE, ml._DDL_DONE = mo_done, ml_done


async def test_h07_清扫兜底_两张表都进sweep_sql与转写同款not_exists(mem: cc.MemBackend,
                                                               monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import media_library as ml
    from poc_pharma.shared import media_organize as mo
    for sql, table in ((mo._SWEEP_MARKS_SQL, "media_sift_marks"), (ml._SWEEP_FILE_CHOICES_SQL, "media_probe_choices")):
        assert f"DELETE FROM {table}" in sql and "NOT EXISTS" in sql and "interval '1 hour'" in sql
        assert "split_part" in sql and "jsonb_array_elements" in sql and "content_drafts d" in sql
    assert "scope = 'file'" in ml._SWEEP_FILE_CHOICES_SQL
    assert "split_part(split_part(k.key, ':', 2), '#', 1)" in mo._SWEEP_MARKS_SQL, "分段键「草稿:素材#段」也按素材对"

    class _S:
        async def sweep_transcripts(self) -> int:
            return 1

        async def sweep_marks(self) -> int:
            return 2

    class _L:
        async def sweep_file_choices(self) -> int:
            return 3
    monkeypatch.setattr(mo, "_backend", _S())
    monkeypatch.setattr(ml, "_backend", _L())
    await cc._new(EMP)      # 让内容目录存在
    assert await mo.sweep() == 6


# ══ H-06 合规文档 ═══════════════════════════════════════════════════════
def _dict_keys(name: str) -> set[str]:
    out: set[str] = set()
    for m in re.finditer(r'("(?:[^"\\]|\\.)*")\s*:\s*"', (ROOT / "frontend" / "src" / name).read_text(encoding="utf-8")):
        try:
            out.add(json.loads(m.group(1)))
        except ValueError:
            pass
    return out


def test_h06_素材包拒出的文案进了英马词典() -> None:
    from poc_pharma.shared import content_jobs as cj
    en, ms = _dict_keys("i18n_en.ts"), _dict_keys("i18n_ms.ts")
    assert cj.SHARE_STRIP_FAILED in en and cj.SHARE_STRIP_FAILED in ms
    assert "{x}" in cj.SHARE_STRIP_FAILED and cj.SHARE_STRIP_FAILED.format(x="IMG_0001.jpg").startswith("素材「IMG_0001.jpg」")
