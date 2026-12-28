"""真渲染容器（opt-in）：设 LUCIA_TEST_RENDER_IMAGE=lucia-render:9.0.2-gpl-amd64 才起，默认这些用例跳过。

起一个独立名字的临时容器（--rm·不联网·只读根·当前用户身份），素材根目录以**相同路径**挂进去（与生产一样：
main 与渲染容器看到同一路径），套接字放在素材根目录的 _render/ 里；用完 docker rm -f。绝不碰线上容器。
"""
from __future__ import annotations

import os
import shutil
import socket
import subprocess
import tempfile
import time
import uuid
from pathlib import Path

IMAGE = (os.getenv("LUCIA_TEST_RENDER_IMAGE") or "").strip()


class Container:
    def __init__(self, name: str, root: Path, content: Path, sock: Path) -> None:
        self.name, self.root, self.content, self.sock = name, root, content, sock

    def stop(self) -> None:
        subprocess.run(["docker", "rm", "-f", self.name], capture_output=True, check=False)
        shutil.rmtree(self.root, ignore_errors=True)


def _ready(sock: Path) -> bool:
    if not sock.exists():
        return False
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(2)
            s.connect(str(sock))
            s.sendall(b'{"v": 1, "op": "info"}\n')
            return b'"ok": true' in s.recv(65536)
    except OSError:
        return False


def start(image: str = IMAGE) -> Container:
    root = Path(tempfile.mkdtemp(prefix="lrc", dir="/tmp"))        # Unix 套接字路径 ≤108 字节
    content = root / "content"
    content.mkdir()
    sock = content / "_render" / "agent.sock"
    name = f"lucia-test-render-{uuid.uuid4().hex[:10]}"
    subprocess.run(["docker", "run", "-d", "--rm", "--name", name, "--network", "none",
                    "--user", f"{os.getuid()}:{os.getgid()}", "--read-only", "--tmpfs", "/tmp",
                    "-e", f"RENDER_AGENT_SOCK={sock}", "-e", f"RENDER_AGENT_ROOTS={content}",
                    "-v", f"{content}:{content}", image], check=True, capture_output=True)
    c = Container(name, root, content, sock)
    for _ in range(100):
        if _ready(sock):
            return c
        time.sleep(0.2)
    c.stop()
    raise RuntimeError("render container did not come up")
