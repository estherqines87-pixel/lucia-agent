"""8/9 自动化平台连接器（Zapier / Make / n8n）定义（不发布）。

锁住：① 连接器里用到的每个 `/v1` 路径都是真实存在的开放接口（接口改名 / 删了连接器没跟上就红）；② 触发器只用 /v1/hooks 订阅；
③ 文件里不出现任何模型名 / 厂商名；④ 有 node 时顺带跑 Zapier / n8n 的离线单测；⑤ Make 的定义文件都是合法 JSON。"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from poc_pharma import open_api

ROOT = Path(__file__).resolve().parents[3]
INTEG = ROOT / "integrations"
BANNED = re.compile(r"(?i)claude|anthropic|openai|\bgpt|gemini|haiku|sonnet|\bopus\b")
_PATH_RE = re.compile(r"/v1/[a-z][a-z0-9/_.-]*")


def _files(sub: str) -> list[Path]:
    d = INTEG / sub
    return [p for p in d.rglob("*") if p.is_file() and "node_modules" not in p.parts and p.suffix in
            (".js", ".ts", ".json", ".imljson", ".md")]


def _real_paths() -> list[re.Pattern[str]]:
    pats = []
    for r in open_api.router.routes:
        p = getattr(r, "path", "")
        pats.append(re.compile("^" + re.sub(r"\{[^}]+\}", r"[^/]+", p) + "$"))
    return pats


@pytest.mark.parametrize("sub", ["zapier", "make", "n8n"])
def test_用到的v1路径都真实存在_不出现模型名厂商名(sub: str) -> None:
    files = _files(sub)
    if not files:
        pytest.skip(f"integrations/{sub} 还没有")
    pats = _real_paths()
    seen: set[str] = set()
    for f in files:
        txt = f.read_text(encoding="utf-8")
        assert not BANNED.search(txt), f
        for m in _PATH_RE.findall(txt):
            p = m.rstrip("/.").split("?")[0]
            if p.endswith("/v1") or p.count("/") < 2:
                continue
            seen.add(p)
    assert seen, sub
    bad = []
    for p in sorted(seen):
        cand = [p, p + "/x"] if p.endswith(("/approvals", "/jobs", "/hooks")) else [p]
        if not any(pt.match(c) for c in cand for pt in pats):
            bad.append(p)
    assert not bad, f"{sub} 用到了不存在的接口：{bad}"


@pytest.mark.parametrize("sub", ["zapier", "n8n"])
def test_离线单测_有node时顺带跑(sub: str) -> None:
    node = shutil.which("node")
    tests = sorted((INTEG / sub / "test").glob("*.test.*")) if (INTEG / sub / "test").exists() else []
    if not node or not tests:
        pytest.skip("没有 node 或还没有单测")
    r = subprocess.run([node, "--test", *[str(t) for t in tests]], cwd=INTEG / sub, capture_output=True, text=True,
                       timeout=120)
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-2000:]


def test_Make定义文件都是合法JSON() -> None:
    d = INTEG / "make"
    if not d.exists():
        pytest.skip("integrations/make 还没有")
    n = 0
    for f in d.rglob("*"):
        if f.suffix in (".json", ".imljson"):
            json.loads(f.read_text(encoding="utf-8"))
            n += 1
    assert n >= 5


def test_触发器只用hooks订阅_Zapier() -> None:
    src = (INTEG / "zapier" / "triggers" / "index.js").read_text(encoding="utf-8")
    assert "'/v1/hooks'" in src and "performUnsubscribe" in src and "verifySignature" in src


def test_Make清单里的代码文件都在_订阅走hooks_钥匙不进日志() -> None:
    d = INTEG / "make"
    man = json.loads((d / "makecomapp.json").read_text(encoding="utf-8"))
    comps = man["components"]
    files = [man["generalCodeFiles"]["base"]]
    for kind in ("connection", "module", "webhook"):
        for c in comps[kind].values():
            files += list(c["codeFiles"].values())
    assert all((d / f).exists() for f in files), [f for f in files if not (d / f).exists()]
    assert {"ask", "kb_search", "doc_extract", "translate", "approval_create"} <= set(comps["module"])
    assert set(comps["webhook"]) == {"job_finished", "approval_decided", "inquiry_created"}
    for k in comps["webhook"]:
        att = json.loads((d / f"webhooks/{k}/attach.imljson").read_text(encoding="utf-8"))
        det = json.loads((d / f"webhooks/{k}/detach.imljson").read_text(encoding="utf-8"))
        assert att["url"] == "/v1/hooks" and att["method"] == "POST" and det["method"] == "DELETE"
    base = json.loads((d / "general/base.imljson").read_text(encoding="utf-8"))
    assert base["headers"]["Authorization"].startswith("Bearer ") and "request.headers.authorization" in base["log"]["sanitize"]
