"""计算沙箱原型·宿主机驱动（只用标准库·不接进任何服务·不碰正在运行的服务容器）。

每个用例起一个**全新**的一次性容器（`docker run --rm`），用的是本机已有的官方 python:3.12-slim 镜像，
Python 包 / LibreDWG / 字体从只读挂载给（正式版烤进独立镜像，见设计文档第 9 节）。容器参数就是设计里的隔离基线：
  --network none · --read-only · --cap-drop ALL · no-new-privileges · 非 root 独立 uid 20001（不与主服务 10001 共用）
  · --memory = --memory-swap（不许换出）· --pids-limit · --cpus · core=0 · 两块 tmpfs（/work 与 /tmp）· 不给任何环境变量文件
容器里再由 agent.py 给用户代码套一次性子进程 + rlimit + seccomp。

用法：
  python3 scripts/sandbox_poc/run_poc.py <工作目录（docker 守护进程看得见·如 ~/lucia_work/sandbox_poc）> [用例...]
工作目录需事先备好：site/（解开的轮子）、opt/libredwg/（从识别镜像拷出）、fonts/、fixtures/（make_fixtures.py 造）。
结果：<工作目录>/runs/<用例>/out/result.json 与 files/，汇总写 <工作目录>/summary.json。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
IMAGE = os.getenv("SBX_POC_IMAGE", "python:3.12-slim")
UID = "20001"

CASES: dict[str, dict] = {
    "hello":   {"code": None, "inputs": [], "timeout_s": 20},
    "mpl_warm": {"code": "WARM", "inputs": [], "timeout_s": 120, "mplconfig": "/out/mplcache"},
    "cad":     {"code": "job_cad.py", "inputs": ["plan.dxf"], "timeout_s": 60, "mpl_seed": True},
    "cad_cold": {"code": "job_cad.py", "inputs": ["plan.dxf"], "timeout_s": 120},
    "table":   {"code": "job_table.py", "inputs": ["sales.csv"], "timeout_s": 60, "mpl_seed": True},
    "dwg":     {"code": "job_dwg.py", "inputs": ["bad.dwg"], "timeout_s": 40},
    "escape":  {"code": "atk_escape.py", "inputs": [], "timeout_s": 20},
    "formula": {"code": "atk_formula.py", "inputs": [], "timeout_s": 20},
    "mem":     {"code": "atk_resource.py", "inputs": ["mode.txt"], "mode": "mem", "timeout_s": 30, "mem_mb": 1024},
    "cpu":     {"code": "atk_resource.py", "inputs": ["mode.txt"], "mode": "cpu", "timeout_s": 5},
    "bigfile": {"code": "atk_resource.py", "inputs": ["mode.txt"], "mode": "bigfile", "timeout_s": 30, "fsize_mb": 64},
    "fork":    {"code": "atk_resource.py", "inputs": ["mode.txt"], "mode": "fork", "timeout_s": 15, "nproc": 32},
    "orphan":  {"code": "atk_resource.py", "inputs": ["mode.txt"], "mode": "orphan", "timeout_s": 10},
    # 第二趟·受信渲染器：固定代码（不是 AI 写的）按 guard_demo 扫过的图表规格出图——图上的字只可能来自扫过的规格
    "render_spec": {"code": "trusted_render_chart.py", "inputs": ["spec.json"], "timeout_s": 30, "mpl_seed": True,
                    "input_from": "runs/table/guarded/各产品金额.chart.json"},
}
WARM = ("from matplotlib import font_manager\nimport matplotlib.pyplot as plt\n"
        "for f in ('/opt/fonts/DroidSansFallbackFull.ttf','/opt/fonts/DejaVuSans.ttf'):\n"
        "    font_manager.fontManager.addfont(f)\nprint('mpl cache warmed')\n")


def run_case(root: Path, name: str) -> dict:
    c = CASES[name]
    rd = root / "runs" / name
    shutil.rmtree(rd, ignore_errors=True)
    (rd / "job" / "in").mkdir(parents=True)
    (rd / "out").mkdir(parents=True)
    os.chmod(rd / "out", 0o777)  # nosec B103 - 原型专用：容器里独立 uid 20001 要写回本机测试目录（正式版走套接字不写宿主机）
    code = "print('hello')\n" if c["code"] is None else (WARM if c["code"] == "WARM" else
                                                         (HERE / "jobs" / c["code"]).read_text(encoding="utf-8"))
    (rd / "job" / "code.py").write_text(code, encoding="utf-8")
    for f in c["inputs"]:
        if f == "mode.txt":
            (rd / "job" / "in" / f).write_text(c["mode"], encoding="utf-8")
        elif c.get("input_from"):
            shutil.copyfile(root / c["input_from"], rd / "job" / "in" / f)
        elif f == "bad.dwg":
            (rd / "job" / "in" / f).write_bytes(b"AC1032" + os.urandom(4096))
        else:
            shutil.copyfile(root / "fixtures" / f, rd / "job" / "in" / f)
    job = {"inputs": c["inputs"], "timeout_s": c["timeout_s"], "mem_mb": c.get("mem_mb", 1024),
           "cpu_s": c.get("cpu_s", 120), "fsize_mb": c.get("fsize_mb", 64), "nproc": c.get("nproc", 32)}
    if c.get("mplconfig"):
        job["mplconfig"] = c["mplconfig"]
    if c.get("mpl_seed"):
        job["mpl_seed"] = "/opt/mplcache"
    (rd / "job" / "job.json").write_text(json.dumps(job), encoding="utf-8")
    mpl = root / "runs" / "mpl_warm" / "out" / "mplcache"
    cname = f"sbxpoc-{name}-{os.getpid()}"
    cmd = ["docker", "run", "--rm", "--name", cname, "--init", "--network", "none", "--read-only", "--cap-drop", "ALL",
           "--security-opt", "no-new-privileges:true", "--user", f"{UID}:{UID}",
           "--memory", "1536m", "--memory-swap", "1536m", "--pids-limit", "64", "--cpus", "2",
           "--ulimit", "core=0", "--ulimit", "nofile=1024:1024",
           "--tmpfs", f"/work:rw,size=512m,uid={UID},gid={UID},mode=0700",
           "--tmpfs", f"/tmp:rw,size=16m,uid={UID},gid={UID},mode=0700",
           "-v", f"{root / 'site'}:/opt/site:ro", "-v", f"{HERE}:/opt/sbx:ro",
           "-v", f"{root / 'opt' / 'libredwg'}:/opt/libredwg:ro", "-v", f"{root / 'fonts'}:/opt/fonts:ro",
           "-v", f"{rd / 'job'}:/job:ro", "-v", f"{rd / 'out'}:/out:rw"]
    if mpl.is_dir():
        cmd += ["-v", f"{mpl}:/opt/mplcache:ro"]
    cmd += ["--entrypoint", "python", IMAGE, "-I", "/opt/sbx/agent.py"]
    t0 = time.monotonic()
    try:   # 外层兜底：容器里的外壳万一自己卡住，宿主机这边到点直接杀容器（正式版 = main 侧的作业总时限）
        p = subprocess.run(cmd, capture_output=True, timeout=c["timeout_s"] + 30)
    except subprocess.TimeoutExpired:
        subprocess.run(["docker", "kill", cname], capture_output=True)
        return {"case": name, "docker_rc": "killed_by_host_timeout", "docker_wall_s": round(time.monotonic() - t0, 3)}
    wall = round(time.monotonic() - t0, 3)
    res: dict = {"case": name, "docker_rc": p.returncode, "docker_wall_s": wall}
    rj = rd / "out" / "result.json"
    if rj.is_file():
        res.update(json.loads(rj.read_text(encoding="utf-8")))
    else:
        res["docker_stderr"] = p.stderr.decode("utf-8", "replace")[-800:]
    return res


def main() -> int:
    root = Path(sys.argv[1]).expanduser().resolve()
    names = sys.argv[2:] or list(CASES)
    out = []
    for n in names:
        r = run_case(root, n)
        out.append(r)
        brief = {k: r.get(k) for k in ("case", "docker_rc", "docker_wall_s", "rc", "timed_out", "wall_s", "maxrss_mb",
                                       "cpu_user_s", "leftover_killed", "files", "rejected")}
        print(json.dumps(brief, ensure_ascii=False))
        print("   stdout:", (r.get("stdout") or r.get("docker_stderr") or "")[-600:].replace("\n", " | "))
    (root / "summary.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
