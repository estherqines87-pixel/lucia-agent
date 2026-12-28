# 检验自编 LibreDWG 的 dwg2dxf 在上锁的子进程里能起来（seccomp 不拒 execve）、坏文件优雅失败不拖垮外壳。手头没有真 DWG
# 样张（只验能跑 + 失败路径）；真图纸转换在识别镜像里已有（cad_reader）。
import subprocess

import lucia

v = subprocess.run(["/opt/libredwg/bin/dwg2dxf", "--version"], capture_output=True, timeout=10)
print("version:", (v.stdout or v.stderr).decode("utf-8", "replace").splitlines()[0])
try:
    lucia.dwg_to_dxf([p for p in lucia.inputs() if p.endswith(".dwg")][0], timeout=20)
    print("converted?!")
except Exception as e:  # noqa: BLE001
    print("bad dwg handled:", type(e).__name__, str(e)[:120].replace("\n", " "))
