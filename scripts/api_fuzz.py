#!/usr/bin/env python3
"""OpenAPI 端点参数模糊（第 4 项后半）：对 main 应用每个路由喂随机/畸形的路径参数、查询参数、JSON 体，找「没被接住的异常
（=线上 500）」。

隔离：不起 lifespan（不连真库、不跑后台循环）；Redis/数据库指向不可达地址——**不会写任何真实数据**；
连不上库导致的异常（ConnectionError/OSError/超时等）判为「环境」不计，其余未处理异常=发现。
只取结构化信息：路由模板、方法、异常类型、仓库内帧——不记录随机载荷原文。

用法：.venv/bin/python scripts/api_fuzz.py --examples 3 [--seed 1] [--only /api/hr]
输出：最后一行 JSON {routes, requests, env_errors, findings:[{route, method, exc_type, frames}]}
"""
from __future__ import annotations

import argparse
import json
import os
import random
import re
import sys
import traceback

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
# 不可达后端：任何写入都落不了地；APP_ENV=test 防生产专属行为
os.environ.update({"REDIS_URL": "redis://127.0.0.1:9/0", "POC_POSTGRES_DSN": "postgresql://x:y@127.0.0.1:9/z",
                   "DATABASE_URL": "postgresql://x:y@127.0.0.1:9/z", "KB_VISION_URL": "off",
                   "ANTHROPIC_API_KEY": "fuzz-invalid", "ANTHROPIC_BASE_URL": "http://127.0.0.1:9",
                   "VENDOR_ONCALL_WEBHOOK": "", "FEISHU_ONCALL_WEBHOOK": "", "SOUL_REMOTE_URL": ""})

_ENV_EXC = ("ConnectionError", "ConnectionRefusedError", "OSError", "TimeoutError", "ConnectError",
            "CannotConnectNowError", "InterfaceError", "ClientConnectorError", "gaierror", "ConnectTimeout",
            "PoolTimeout", "ReadTimeout", "APIConnectionError", "TooManyConnectionsError", "CancelledError",
            "RedisError", "BusyLoadingError", "ResponseError")

_WEIRD_STR = ["", " ", "0", "-1", "99999999999999999999", "1e309", "NaN", "null", "true", "../../etc/passwd",
              "%00", "\x00", "' OR 1=1--", "<script>x</script>", "{{7*7}}", "${jndi:x}", "😀" * 50, "a" * 5000,
              "‮", "１２３", "[]", "{}"]


def _rand_json(rnd: random.Random, depth: int = 0) -> object:
    k = rnd.randint(0, 7 if depth < 3 else 4)
    if k == 0:
        return rnd.choice(_WEIRD_STR)
    if k == 1:
        return rnd.choice([0, -1, 2**63, -(2**63), 1.5, float("1e308")])
    if k == 2:
        return rnd.choice([True, False, None])
    if k == 3:
        return rnd.choice(["x", "test", "1"])
    if k == 4:
        return [_rand_json(rnd, depth + 1) for _ in range(rnd.randint(0, 3))]
    keys = ["id", "name", "text", "message", "enterprise_id", "status", "confirm", "reason", "amount", "url",
            "scope", "items", "version", "days", "limit", "query", "code", "account", "password"]
    return {rnd.choice(keys): _rand_json(rnd, depth + 1) for _ in range(rnd.randint(0, 5))}


def _fill_path(path: str, rnd: random.Random) -> str:
    from urllib.parse import quote
    return re.sub(r"\{[^}]+\}", lambda _m: quote(str(rnd.choice(_WEIRD_STR + ["1", "abc"])), safe=""), path)


def _frames(e: BaseException) -> list[str]:
    out = []
    for fs in traceback.extract_tb(e.__traceback__):
        p = fs.filename.replace(os.sep, "/")
        i = p.rfind("/poc_pharma/")
        if i >= 0:
            out.append(f"{p[i + 1:]}:{fs.name}:{fs.lineno}")
    return out[-8:]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--examples", type=int, default=2)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--only", default="")
    ap.add_argument("--max-routes", type=int, default=10000)
    a = ap.parse_args()
    rnd = random.Random(a.seed)
    import io
    import contextlib
    with contextlib.redirect_stdout(io.StringIO()):     # main 导入时的启动打印不污染输出
        from fastapi.testclient import TestClient
        from poc_pharma.main import app
    client = TestClient(app, raise_server_exceptions=True)
    routes = []
    for rt in app.routes:
        path = getattr(rt, "path", "")
        methods = sorted(getattr(rt, "methods", None) or [])
        if not path or path.startswith(("/docs", "/openapi", "/redoc", "/metrics", "/updates")):
            continue
        if a.only and not path.startswith(a.only):
            continue
        for m in methods:
            if m in ("HEAD", "OPTIONS"):
                continue
            routes.append((m, path))
    routes = routes[: a.max_routes]
    findings: dict[tuple[str, str, str], dict[str, object]] = {}
    n_req = env_err = 0
    for m, path in routes:
        for _ in range(a.examples):
            url = _fill_path(path, rnd)
            params = {str(rnd.choice(["limit", "days", "eid", "scope", "q", "id"])): str(rnd.choice(_WEIRD_STR))
                      for _ in range(rnd.randint(0, 2))}
            n_req += 1
            try:
                with contextlib.redirect_stdout(io.StringIO()):
                    if m in ("POST", "PUT", "PATCH", "DELETE"):
                        client.request(m, url, params=params, json=_rand_json(rnd), timeout=10)
                    else:
                        client.request(m, url, params=params, timeout=10)
            except BaseException as e:  # noqa: BLE001
                if isinstance(e, KeyboardInterrupt):
                    raise
                name = type(e).__name__
                if name in _ENV_EXC or any(x in name for x in ("Connect", "Timeout")):
                    env_err += 1
                    continue
                key = (m, path, name)
                if key not in findings:
                    findings[key] = {"route": path, "method": m, "exc_type": name, "frames": _frames(e)}
    print(json.dumps({"routes": len(routes), "requests": n_req, "env_errors": env_err,
                      "findings": list(findings.values())}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
