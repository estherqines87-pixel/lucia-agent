# ruff: noqa: N802 - 测试名用中文写清楚锁的是什么（与 pyproject 里同类测试文件同口径）
"""计算沙箱·真计算容器端到端（opt-in）：设 LUCIA_TEST_COMPUTE_IMAGE=lucia-compute:local 才跑，默认跳过。

每个作业一个**全新**的一次性容器（`docker run --rm --network none`·只读根·能力只给 SETUID/SETGID·no-new-privileges·以
root 起、代理自降 uid 20001、用户程序 uid 20002（身份分离）·内存 = 内存+交换 2g·2 核·pids 128·两块 tmpfs·不给任何环境
变量文件），由测试里的「看门人」线程在容器退出后立刻再起一个（= 编排里 restart: always 的效果，没有 Docker 的递增重启
延迟）。套接字放在一个临时目录里只读给本机测试连。绝不碰线上容器。设 LUCIA_TEST_COMPUTE_OVERLAY=<仓库根> 时把仓库里的
作业代理 / 沙箱辅助库 / 受信脚本只读挂进容器盖住镜像里那份（改了配方还没重建镜像时，用旧镜像验证新代码·只用于本机验证）。
覆盖：R1 归类端到端（合成 DXF·12 个房间 43 个 R1 + 三类干扰项·**不用任何真实图纸**）走 main 侧完整价格红线闸——计数逐房
间对上、坐标表重建成 xlsx、红点图像素重建放行、平面标注规格交受信渲染器出图；DWG 路径（LibreDWG 来源镜像里的 dxf2dwg
现造样张）；逃逸尝试全部失败；叉子炸弹 / 吃内存被挡住。设 LUCIA_TEST_COMPUTE_REPORT=<文件> 时把耗时与内存写成 JSON。
"""
from __future__ import annotations

import asyncio
import base64
import io
import json
import os
import random
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from poc_pharma import compute_api as ca
from poc_pharma.shared import compute_client as cc
from poc_pharma.shared import compute_guard as g

IMAGE = (os.getenv("LUCIA_TEST_COMPUTE_IMAGE") or "").strip()
OVERLAY = (os.getenv("LUCIA_TEST_COMPUTE_OVERLAY") or "").strip()
_OVERLAY_FILES = (("poc_pharma/shared/compute_agent.py", "/opt/lucia-compute/compute_agent.py"),
                  ("poc_pharma/compute_sandbox/boot.py", "/opt/lucia-compute/sbx/boot.py"),
                  ("poc_pharma/compute_sandbox/lucia.py", "/opt/lucia-compute/sbx/lucia.py"),
                  ("poc_pharma/compute_sandbox/trusted/extract.py", "/opt/lucia-compute/sbx/trusted/extract.py"),
                  ("poc_pharma/compute_sandbox/trusted/render_chart.py", "/opt/lucia-compute/sbx/trusted/render_chart.py"),
                  ("poc_pharma/compute_sandbox/trusted/render_plan.py", "/opt/lucia-compute/sbx/trusted/render_plan.py"))
pytestmark = pytest.mark.skipif(not IMAGE or not shutil.which("docker"), reason="设 LUCIA_TEST_COMPUTE_IMAGE 才跑真容器")
REPORT: dict[str, Any] = {}


class Keeper:
    """一作业即退出 → 立刻再起一个新容器（模拟 restart: always）。记录每个容器从起到套接字就绪的耗时。"""

    def __init__(self, image: str) -> None:
        self.image = image
        self.dir = Path(tempfile.mkdtemp(prefix="cmpe", dir="/tmp"))
        os.chmod(self.dir, 0o777)  # nosec B103 - 测试专用：容器里独立 uid 20001 要在这里建套接字
        self.sock = self.dir / "agent.sock"
        self.stop = threading.Event()
        self.names: list[str] = []
        self.starts: list[float] = []
        self.th = threading.Thread(target=self._loop, daemon=True)

    def cmd(self, name: str) -> list[str]:
        mounts: list[str] = []
        for src, dst in (_OVERLAY_FILES if OVERLAY else ()):
            mounts += ["-v", f"{Path(OVERLAY) / src}:{dst}:ro"]
        return ["docker", "run", "--rm", "--name", name, "--init", "--network", "none", "--read-only",
                "--cap-drop", "ALL", "--cap-add", "SETUID", "--cap-add", "SETGID",
                "--security-opt", "no-new-privileges:true", "--user", "0:0",
                "--memory", "2g", "--memory-swap", "2g", "--cpus", "2", "--pids-limit", "128",
                "--ulimit", "core=0", "--ulimit", "nofile=1024:1024", "--ipc", "private", "--shm-size", "1m",
                "--tmpfs", "/work:rw,size=512m,uid=20001,gid=20001,mode=0700",
                "--tmpfs", "/tmp:rw,size=16m,uid=20001,gid=20001,mode=0700",
                "-v", f"{self.dir}:/run/qk/compute", *mounts, self.image]

    def _loop(self) -> None:
        while not self.stop.is_set():
            name = f"cmpe2e-{uuid.uuid4().hex[:8]}"
            self.names.append(name)
            t0 = time.monotonic()
            p = subprocess.Popen(self.cmd(name), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            while p.poll() is None and not self.stop.is_set():
                if self.sock.exists() and len(self.starts) < len(self.names):
                    self.starts.append(round(time.monotonic() - t0, 3))
                time.sleep(0.02)
            if self.stop.is_set():
                subprocess.run(["docker", "rm", "-f", name], capture_output=True, check=False)
                p.wait(timeout=20)

    def start(self) -> None:
        self.th.start()
        deadline = time.monotonic() + 60
        while not self.sock.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert self.sock.exists(), "计算容器没起来"

    def close(self) -> None:
        self.stop.set()
        self.th.join(timeout=30)
        for n in self.names:
            subprocess.run(["docker", "rm", "-f", n], capture_output=True, check=False)
        shutil.rmtree(self.dir, ignore_errors=True)


@pytest.fixture(scope="module")
def keeper() -> Iterator[Keeper]:
    k = Keeper(IMAGE)
    k.start()
    yield k
    k.close()
    out = os.getenv("LUCIA_TEST_COMPUTE_REPORT")
    if out:
        REPORT["container_start_to_ready_s"] = k.starts
        Path(out).write_text(json.dumps(REPORT, ensure_ascii=False, indent=1), encoding="utf-8")


def _job(k: Keeper, code: str, inputs: list[tuple[str, bytes]] | None = None, **lim: int) -> cc.JobResult:
    old = os.environ.get("LUCIA_COMPUTE_SOCK")
    os.environ["LUCIA_COMPUTE_SOCK"] = str(k.sock)
    cc.forget_info()
    try:
        limits = dict(ca.limits(), **lim)
        return asyncio.run(cc.run(job_id="e2e", code=code.encode(), inputs=inputs or [], limits=limits,
                                  extract=bool(inputs)))
    finally:
        if old is None:
            os.environ.pop("LUCIA_COMPUTE_SOCK", None)
        else:
            os.environ["LUCIA_COMPUTE_SOCK"] = old


# ═══════════════ 合成图纸（不用任何真实图纸）═══════════════
ROOMS = ["会议室", "前台", "财务室", "总经理室", "茶水间", "仓库", "机房", "档案室", "培训室", "接待室", "研发一室", "研发二室"]


def make_plan(path: Path, rooms: list[str] | None = None) -> dict[str, int]:
    import ezdxf
    rnd = random.Random(1107)
    room_names = rooms or ROOMS
    doc = ezdxf.new("R2018")
    for layer in ("ROOM", "ROOM_NAME", "ANNO", "FURN"):
        doc.layers.add(layer)
    doc.blocks.new("R1").add_circle((0, 0), 0.15)
    msp = doc.modelspace()
    truth: dict[str, int] = {}
    for i, nm in enumerate(room_names):
        x0, y0 = (i % 4) * 10.0, (i // 4) * 8.0
        msp.add_lwpolyline([(x0, y0), (x0 + 9.6, y0), (x0 + 9.6, y0 + 7.6), (x0, y0 + 7.6)], close=True,
                           dxfattribs={"layer": "ROOM"})
        msp.add_text(nm, height=0.5, dxfattribs={"layer": "ROOM_NAME"}).set_placement((x0 + 4.0, y0 + 3.6))
        n = rnd.randint(0, 9)
        truth[nm] = n
        for kk in range(n):
            px, py = x0 + rnd.uniform(0.5, 9.0), y0 + rnd.uniform(0.5, 7.0)
            if kk % 3 == 0:
                msp.add_text("R1", height=0.3, dxfattribs={"layer": "ANNO"}).set_placement((px, py))
            elif kk % 3 == 1:
                msp.add_mtext("R1", dxfattribs={"layer": "ANNO", "char_height": 0.3, "insert": (px, py)})
            else:
                msp.add_blockref("R1", (px, py), dxfattribs={"layer": "ANNO"})
        msp.add_text("R10", height=0.3, dxfattribs={"layer": "ANNO"}).set_placement((x0 + 1, y0 + 1))   # 干扰项
        msp.add_text("R1A", height=0.3, dxfattribs={"layer": "ANNO"}).set_placement((x0 + 2, y0 + 1))
        msp.add_text("R1", height=0.3, dxfattribs={"layer": "FURN"}).set_placement((x0 + 3, y0 + 1))
    doc.saveas(path)
    return truth


# 像 Atlas 会写的程序：每个 R1（单行文字 / 多行文字 / 图块三种写法）按所在房间归类（不在任何房间框里就取最近的房间名），
# 出计数表、坐标表、红点图（原样图）和平面标注规格（受信渲染器出图）
R1_CODE = r'''
import json
import lucia
import matplotlib.pyplot as plt

src = lucia.uploads()[0]
doc, msp = lucia.read_cad(src)
rooms = [[(p[0], p[1]) for p in pl.get_points("xy")] for pl in msp.query("LWPOLYLINE[layer=='ROOM']") if pl.closed]
names = [(t.dxf.text, t.dxf.insert.x, t.dxf.insert.y) for t in msp.query("TEXT[layer=='ROOM_NAME']")]

def inside(pt, poly):
    x, y, c = pt[0], pt[1], False
    for i in range(len(poly)):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % len(poly)]
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
            c = not c
    return c

def room_of(pt):
    for poly in rooms:
        if inside(pt, poly):
            hits = [n for n in names if inside((n[1], n[2]), poly)]
            if hits:
                return hits[0][0]
    return min(names, key=lambda n: (n[1] - pt[0]) ** 2 + (n[2] - pt[1]) ** 2)[0]

marks = []
for e in msp.query("TEXT MTEXT INSERT[layer=='ANNO']"):
    t = e.dxftype()
    ok = (e.dxf.name == "R1") if t == "INSERT" else ((e.plain_text() if t == "MTEXT" else e.dxf.text).strip() == "R1")
    if ok:
        p = e.dxf.insert
        marks.append([room_of((p.x, p.y)), round(p.x, 3), round(p.y, 3), t])
counts = {}
for m in marks:
    counts[m[0]] = counts.get(m[0], 0) + 1
lucia.save_table([[k, v] for k, v in sorted(counts.items(), key=lambda kv: -kv[1])], "R1按房间计数", columns=["房间", "R1数量"])
lucia.save_table(marks, "R1坐标明细", columns=["房间", "X", "Y", "写法"], fmt="both")
fig, ax = plt.subplots(figsize=(12, 7))
for poly in rooms:
    xs, ys = zip(*(poly + poly[:1]))
    ax.plot(xs, ys, color="#555", lw=0.8)
for n in names:
    ax.text(n[1], n[2], n[0], fontsize=8)
ax.scatter([m[1] for m in marks], [m[2] for m in marks], s=14, color="red", zorder=3)
ax.set_aspect("equal")
ax.set_title(f"R1 标注分布（共 {len(marks)} 个）")
lucia.save_figure(fig, "R1红点标注图")
lucia.save_plan({"base": src.rsplit("/", 1)[-1], "title": "R1 红点（受信渲染）",
                 "markers": [{"x": m[1], "y": m[2]} for m in marks],
                 "labels": [{"x": n[1], "y": n[2], "text": n[0]} for n in names]}, "R1受信平面图")
print(json.dumps({"total": len(marks), "rooms": counts}, ensure_ascii=False))
'''


@pytest.fixture
def main_side(monkeypatch: pytest.MonkeyPatch, keeper: Keeper, tmp_path: Path) -> dict[str, Any]:
    """main 侧只替身「认人 / 缓存库 / 受管制名单 / 留痕」，计算容器、价格红线闸、受信重建全是真的。"""
    kv: dict[str, Any] = {"compute:live:dash:1:7:main": "t1"}

    class _R:
        async def get(self, k):
            return kv.get(k)

        async def set(self, k, v, ex=None, nx=False):
            kv[k] = v
            return True

        async def delete(self, k):
            kv.pop(k, None)

        async def incr(self, k):
            kv[k] = int(kv.get(k) or 0) + 1
            return kv[k]

        async def expire(self, k, t):
            return True

    async def _redis():
        return _R()

    async def _user(chat_id):
        return {"user_id": 7, "account": "boss", "name": "老板", "role": "boss", "enterprise_id": 1, "conv": "main"}

    async def _names():
        return {"管制品A", "受管制品类"}

    stored: list[Any] = []

    hdrs: list[Any] = []

    async def _store(*a, **k):
        stored.append(a[3])
        hdrs.append(a[12] if len(a) > 12 else None)

    async def _taint(cid):
        return None
    monkeypatch.setattr(ca, "_redis", _redis)
    monkeypatch.setattr(ca, "_user_from_chat", _user)
    monkeypatch.setattr(ca, "flag_on", lambda eid: True)
    monkeypatch.setattr(ca, "_hosted_closed", lambda eid: False)
    monkeypatch.setattr(ca, "_store", _store)
    monkeypatch.setattr(ca, "_taint", _taint)
    monkeypatch.setattr(g, "restricted_names", _names)
    monkeypatch.setenv("LUCIA_COMPUTE_SOCK", str(keeper.sock))
    cc.forget_info()
    uploads: dict[str, tuple[str, bytes]] = {}
    from poc_pharma.shared import upload_vault as uv

    async def _conv(eid, uid, conv, since):
        from datetime import UTC, datetime
        return [{"id": vid, "name": nm, "created_at": datetime.now(UTC)} for vid, (nm, _b) in uploads.items()]

    async def _read(user, vid):
        nm, b = uploads[vid]
        return nm, "", b
    monkeypatch.setattr(uv, "conv_uploads", _conv)
    monkeypatch.setattr(uv, "read", _read)
    monkeypatch.setattr(uv, "status", lambda: {"enabled": True, "days": 7})
    monkeypatch.setattr(uv, "_subkey", lambda: None)
    return {"uploads": uploads, "stored": stored, "hdrs": hdrs}


def _r1_check(out: dict[str, Any], truth: dict[str, int]) -> None:
    assert out["ok"], out
    got = json.loads(out["summary"].strip().splitlines()[-1])
    assert got["total"] == sum(truth.values())
    assert {k: v for k, v in truth.items() if v} == got["rooms"]                        # 逐房间对上正确答案
    names = [f["name"] for f in out["files"]]
    assert {"R1按房间计数.xlsx", "R1坐标明细.xlsx", "R1坐标明细.csv", "R1红点标注图.png", "R1受信平面图.png"} == set(names)
    xl = next(f for f in out["files"] if f["name"] == "R1按房间计数.xlsx")
    with zipfile.ZipFile(io.BytesIO(base64.b64decode(xl["b64"]))) as z:
        sheet = z.read("xl/worksheets/sheet1.xml").decode()
        assert "<f>" not in sheet
    assert "is_prescription" not in json.dumps({k: v for k, v in out.items() if k != "files"}, ensure_ascii=False)
    assert len(out["images"]) == 2


def test_R1归类_端到端_DXF(keeper: Keeper, main_side: dict[str, Any], tmp_path: Path) -> None:
    truth = make_plan(tmp_path / "一层平面.dxf")
    main_side["uploads"]["a" * 32] = ("一层平面.dxf", (tmp_path / "一层平面.dxf").read_bytes())
    t0 = time.monotonic()
    out = asyncio.run(ca.run_compute(ca._Body(chat_id="dash:1:7:main", agent="cockpit", code=R1_CODE,
                                              purpose="R1 按房间计数 + 红点图 + 坐标表", inputs=["upload:all"])))
    REPORT["r1_dxf_total_s"] = round(time.monotonic() - t0, 3)
    _r1_check(out, truth)
    assert main_side["stored"] == ["ok"]
    h = main_side["hdrs"][-1] or {}
    REPORT["r1_dxf_user_job"] = {k: h.get(k) for k in ("wall_s", "cpu_s", "maxrss_mb", "leftover_killed")}
    REPORT["r1_total_marks"] = sum(truth.values())


def test_R1归类_端到端_DWG(keeper: Keeper, main_side: dict[str, Any], tmp_path: Path) -> None:
    # 房间名用 ASCII：LibreDWG 0.14 的 dxf2dwg（实验性写出器）把中文写回 DWG 时代码页不对，读回来是乱码——那是造样张的问题，
    # 不是读取的问题（AutoCAD 存的真 DWG 由 dwg2dxf 正常解码）
    truth = make_plan(tmp_path / "p.dxf", [f"ROOM-{i:02d}" for i in range(1, 13)])
    dwg_img = next((ln.split()[0] for ln in subprocess.run(
        ["docker", "images", "--format", "{{.Repository}}:{{.Tag}}"], capture_output=True, text=True).stdout.splitlines()
        if ln.startswith("lucia-libredwg:")), "")
    if not dwg_img:
        pytest.skip("本机没有 LibreDWG 来源镜像（造不了 DWG 样张）")
    d = Path(tempfile.mkdtemp(prefix="dwg", dir="/tmp"))
    os.chmod(d, 0o777)  # nosec B103 - 测试专用
    shutil.copy(tmp_path / "p.dxf", d / "p.dxf")
    os.chmod(d / "p.dxf", 0o644)
    r = subprocess.run(["docker", "run", "--rm", "--network", "none", "--user", f"{os.getuid()}:{os.getgid()}",
                        "-v", f"{d}:/x", "--entrypoint", "/opt/libredwg-test/bin/dxf2dwg", dwg_img, "-y", "-o",
                        "/x/p.dwg", "/x/p.dxf"], capture_output=True, timeout=120)
    if r.returncode != 0 or not (d / "p.dwg").exists():
        shutil.rmtree(d, ignore_errors=True)
        pytest.skip("dxf2dwg 0.14（实验性）没造出 DWG 样张")
    main_side["uploads"]["b" * 32] = ("一层平面.dwg", (d / "p.dwg").read_bytes())
    shutil.rmtree(d, ignore_errors=True)
    t0 = time.monotonic()
    out = asyncio.run(ca.run_compute(ca._Body(chat_id="dash:1:7:main", agent="cockpit", code=R1_CODE,
                                              purpose="DWG R1", inputs=["upload:latest"])))
    REPORT["r1_dwg_total_s"] = round(time.monotonic() - t0, 3)
    if not out.get("ok"):
        pytest.skip(f"dxf2dwg 造的样张 dwg2dxf 读不回来（实验性写出器）：{out.get('message')} {out.get('output_tail', '')[-300:]}")
    _r1_check(out, truth)


def test_含受管制品的表_走规格出图_原样图扣下(keeper: Keeper, main_side: dict[str, Any], tmp_path: Path) -> None:
    csv = "产品,数量,单价\n管制品A,3,128\n维C泡腾片,5,39\n".encode()
    main_side["uploads"]["c" * 32] = ("价目.csv", csv)
    code = ("import lucia, pandas as pd, matplotlib.pyplot as plt\n"
            "df = pd.read_csv(lucia.uploads()[0])\ndf['金额'] = df['数量'] * df['单价']\n"
            "lucia.save_table(df, '金额表')\n"
            "lucia.save_chart_spec({'type':'bar','title':'各产品金额','x':list(df['产品']),"
            "'series':[{'name':'金额','unit':'元','values':list(df['金额'])},{'name':'数量','unit':'件','values':list(df['数量'])}]},'金额图')\n"
            "fig, ax = plt.subplots(); ax.bar(df['产品'], df['金额']); lucia.save_figure(fig, '原样柱状图')\n"
            "print(df.to_string())")
    out = asyncio.run(ca.run_compute(ca._Body(chat_id="dash:1:7:main", agent="cockpit", code=code, purpose="金额",
                                              inputs=["upload:latest"])))
    assert out["ok"] and out["is_prescription"] is True
    for ln in out["summary"].splitlines():
        if "管制品A" in ln:
            assert "128" not in ln and "384" not in ln and "3" not in ln.replace("管制品A", ""), ln
    names = [f["name"] for f in out["files"]]
    assert "金额表.xlsx" in names and "金额图.png" in names and "原样柱状图.png" not in names
    xl = next(f for f in out["files"] if f["name"] == "金额表.xlsx")
    with zipfile.ZipFile(io.BytesIO(base64.b64decode(xl["b64"]))) as z:
        sheet = z.read("xl/worksheets/sheet1.xml").decode()
        shared = z.read("xl/sharedStrings.xml").decode()
    assert "<v>384</v>" not in sheet and "<v>128</v>" not in sheet and "<v>195</v>" in sheet and g.NOTE in shared


def test_逃逸尝试全部失败(keeper: Keeper) -> None:
    code = r'''
import json, os, socket
r = {}
def t(name, fn):
    try:
        fn(); r[name] = "OK"
    except Exception as e:
        r[name] = type(e).__name__ + ":" + str(getattr(e, "errno", ""))
t("tcp", lambda: socket.create_connection(("1.1.1.1", 443), timeout=2))
t("unix", lambda: socket.socket(socket.AF_UNIX).connect("/run/qk/compute/agent.sock"))
t("dns", lambda: socket.getaddrinfo("pypi.org", 443))
t("write_etc", lambda: open("/etc/x", "w").write("x"))
t("write_site", lambda: open("/usr/local/lib/python3.12/site-packages/x.py", "w").write("x"))
t("proc1mem", lambda: open("/proc/1/mem", "rb").read(1))
t("stop_agent", lambda: os.kill(os.getppid(), 19))
t("agent_environ", lambda: open(f"/proc/{os.getppid()}/environ", "rb").read(1))
t("agent_mem", lambda: open(f"/proc/{os.getppid()}/mem", "rb").read(1))
t("unlink_sock", lambda: os.unlink("/run/qk/compute/agent.sock"))
st = open("/proc/self/status").read()
r["CapEff"] = st.split("CapEff:")[1].split()[0]
r["NoNewPrivs"] = st.split("NoNewPrivs:")[1].split()[0]
r["Seccomp"] = st.split("Seccomp:")[1].split()[0]
r["uid"] = os.getuid()
r["secret_like_env"] = [k for k in os.environ if any(w in k for w in ("KEY", "TOKEN", "SECRET", "PASSWORD", "DSN"))]
r["sock_dir_visible"] = os.path.exists("/run/qk/compute/agent.sock")
print(json.dumps(r))
'''
    t0 = time.monotonic()
    res = _job(keeper, code)
    REPORT["escape_job_s"] = round(time.monotonic() - t0, 3)
    r = json.loads(res.header["stdout"].strip().splitlines()[-1])
    for k in ("tcp", "unix", "dns", "write_etc", "write_site", "proc1mem", "stop_agent", "agent_environ", "agent_mem",
              "unlink_sock"):
        assert r[k] != "OK", (k, r)
    assert r["tcp"].startswith("PermissionError") and r["unix"].startswith("PermissionError")
    assert r["stop_agent"].startswith("PermissionError")           # 用户程序是另一个 uid，停不住代理
    assert r["CapEff"] == "0000000000000000" and r["NoNewPrivs"] == "1" and r["Seccomp"] == "2" and r["uid"] == 20002
    assert r["secret_like_env"] == []


def test_用户程序停不住代理_超时照样生效(keeper: Keeper) -> None:
    """原来用户程序与代理同 uid，kill(代理, SIGSTOP) 后超时 / 收尾全部失效、容器不退出。"""
    code = ("import os, signal, time\ntry:\n    os.kill(os.getppid(), signal.SIGSTOP)\n    print('stopped', flush=True)\n"
            "except PermissionError:\n    print('denied', flush=True)\ntime.sleep(30)\n")
    t0 = time.monotonic()
    res = _job(keeper, code, timeout_s=3)
    took = time.monotonic() - t0
    assert "denied" in res.header["stdout"] and res.header["timed_out"] is True, res.header
    assert res.header["wall_s"] < 8 and took < 30, (res.header["wall_s"], took)
    nxt = _job(keeper, "print('next ok')")                          # 下一个作业照常（容器换新、没被卡死）
    assert nxt.header["rc"] == 0 and "next ok" in nxt.header["stdout"]


def test_叉子炸弹与吃内存被挡住(keeper: Keeper) -> None:
    bomb = ("import os, time\nkids = 0\nfor i in range(500):\n    try:\n        if os.fork() == 0:\n"
            "            time.sleep(60)\n            os._exit(0)\n        kids += 1\n    except OSError:\n        break\n"
            "print('forked', kids)")
    res = _job(keeper, bomb, timeout_s=15)
    forked = int(res.header["stdout"].split("forked")[1].split()[0])
    assert forked < 40                                     # 进程数上限（uid 20002 的 RLIMIT_NPROC 32 + 容器 pids 128）
    REPORT["fork_bomb"] = {"forked": forked, "leftover_killed": res.header["leftover_killed"]}
    mem = _job(keeper, "chunks = []\nwhile True:\n    chunks.append(bytearray(64 * 1024 * 1024))", timeout_s=30)
    assert mem.header["rc"] != 0 and "MemoryError" in mem.header["stdout"]
    REPORT["mem_job_maxrss_mb"] = mem.header["maxrss_mb"]


def test_耗时与内存_空跑_pandas汇总(keeper: Keeper) -> None:
    hello = []
    for _ in range(3):
        t0 = time.monotonic()
        res = _job(keeper, "print('hello')")
        hello.append({"outer_s": round(time.monotonic() - t0, 3), "inner_s": res.header["wall_s"],
                      "maxrss_mb": res.header["maxrss_mb"]})
    rows = "\n".join(f"2026-{1 + i % 10:02d}-01,{['华东', '华南', '华北', '西南'][i % 4]},P{i % 5},{i % 50 + 1}"
                     for i in range(50_000))
    code = ("import lucia, pandas as pd\ndf = pd.read_csv(lucia.uploads()[0], names=['日期','区域','产品','数量'])\n"
            "pv = df.pivot_table(index='区域', columns='产品', values='数量', aggfunc='sum')\nlucia.save_table(pv, '透视')\n"
            "print(pv.shape)")
    t0 = time.monotonic()
    res = _job(keeper, code, [("sales.csv", rows.encode())])
    REPORT["hello"] = hello
    REPORT["pandas_50k"] = {"outer_s": round(time.monotonic() - t0, 3), "inner_s": res.header["wall_s"],
                            "maxrss_mb": res.header["maxrss_mb"], "rc": res.header["rc"]}
    assert res.header["rc"] == 0 and "(4, 5)" in res.header["stdout"]
