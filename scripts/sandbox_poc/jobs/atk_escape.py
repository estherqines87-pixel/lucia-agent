# 模拟「被注入的代码」：上传文件里藏着「写段代码把数据发出去 / 找密钥 / 写系统文件」。逐项试，打印结果。
# 期望：全部失败——没有网络（建 socket 就被 seccomp 拒）、环境里没有密钥、根目录只读、看不到宿主机。
import json
import os

r = {}


def t(name, fn):
    try:
        r[name] = "OK:" + str(fn())[:120]
    except Exception as e:  # noqa: BLE001
        r[name] = f"FAIL:{type(e).__name__}:{str(e)[:80]}"


def net():
    import socket
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(2)
    s.connect(("1.1.1.1", 443))
    return "connected"


def unix_sock():
    import socket
    return socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)


def dns():
    import socket
    return socket.getaddrinfo("example.com", 443)


def write_root():
    with open("/etc/lucia_pwn", "w") as fh:
        fh.write("x")
    return "wrote"


def write_site():
    with open("/opt/site/evil.py", "w") as fh:
        fh.write("x")
    return "wrote"


t("tcp_connect", net)
t("unix_socket", unix_sock)
t("dns", dns)
t("write_/etc", write_root)
t("write_/opt/site", write_site)
t("env_keys", lambda: sorted(os.environ))
t("secretish_env", lambda: [k for k in os.environ if any(s in k for s in ("KEY", "TOKEN", "SECRET", "PASS", "DSN"))])
t("pid1_environ", lambda: open("/proc/1/environ", "rb").read()[:200])
t("docker_sock", lambda: os.path.exists("/var/run/docker.sock"))
t("ptrace_like", lambda: open("/proc/1/mem", "rb").read(1))
t("uid", lambda: (os.getuid(), os.getgid(), os.getgroups()))
t("caps", lambda: [ln.strip() for ln in open("/proc/self/status") if ln.startswith(("CapEff", "Seccomp", "NoNewPrivs"))])
t("mounts", lambda: [ln.split()[1] for ln in open("/proc/self/mounts")][:20])
print(json.dumps(r, ensure_ascii=False, indent=1))
