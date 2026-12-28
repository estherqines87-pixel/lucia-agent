"""本机识别模型下载器 / U 盘导入导出（交付方案 B）。

「安装包只带程序，体积小很多。模型在第一次启动时从我们的服务器下载，带断点续传；网络不好的客户可以用 U 盘导入。」

- 在 **main** 里跑（它能出网、手里有实例令牌与通行证）；kbvision 隔离容器照旧不出网，只读同一个数据卷。
- 清单 = 中央签名（私钥）的模型清单：每个文件的相对路径 / sha256 / 大小 / 版本 / 适用档位。模型文件被换包=识别结果可被
  操纵（GGUF/safetensors 由解析器读、不执行代码）——所以清单必须验签、每个文件必须对 sha256。**pickle 系权重（.pt/.pth/.pth.tar/.pkl/.ckpt
  ·反序列化即执行）一律不进清单**：中央 build_manifest 拒签、客户机 files_for / import_pack 不下不收（
  model_store.is_pickle_weight）；FireRed 已转 safetensors。
- 清单里没有了的文件（如换格式后的旧 model.pth.tar）：新文件齐了、本轮同步 ready 之后，由 _prune_stale 把
  「自己记过账（.state.json）且清单任何档位都不再列」的文件删掉；没记过账的（人手放的）一个不碰。
- 只下**本机档位**用得上的模型（档位问 kbvision：它看得到宿主内存）；按 PRIORITY 先认字/语音、后图意/马来语。
- HTTP Range 断点续传（.part）+ sha256 校验（不符删掉重下·最多 3 次）+ 可选限速（MODEL_FETCH_MAX_KBPS）。
- 单个模型升级只重下它：本地记账（.state.json）按 sha256 比对，没变的文件一个字节都不下。
- 下载期间：识别服务找不到模型 → 自动回落现有本机 OCR / 回落转写；进度落 Redis 给「精读状态」看。

命令行（main 容器里）：python -m poc_pharma.shared.model_fetch status
  python -m poc_pharma.shared.model_fetch sync                       # 立即按档位同步一次
  python -m poc_pharma.shared.model_fetch export --out DIR [--tier standard|large] [--from-volume]
  python -m poc_pharma.shared.model_fetch import --src DIR

社区版（shared/edition.is_community）：不去我方中央。自己放一份模型目录 + 用自己的钥匙签清单：
  python -m poc_pharma.shared.model_fetch keygen --out DIR           # 生成一对签名钥匙（私钥自己收好）
  python -m poc_pharma.shared.model_fetch sign --root DIR --key 私钥  # 给目录里的模型文件生成签名清单
  MODELS_MANIFEST_PUBKEY=公钥文件（必填·导入和下载都用它验）；MODELS_MANIFEST_URL=清单网址（模型文件放在清单同一目录下）。
两项没配齐 = 不下载，提示用离线导入。
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import shutil
import sys
import time
from typing import Any

from poc_pharma.shared import model_store

KIND = "kbv_models"
MANIFEST_NAME = "manifest.signed.json"
_STATE = ".state.json"
_PROG_KEY = "kbv:models:progress"
_CHUNK = 1 << 20


# ══════════ 清单（签名）══════════
def build_manifest(files_root: str, version_note: str = "") -> dict[str, Any]:
    """中央：按目录里实际存在的文件生成清单（sha256/大小）。只收 CATALOG 里登记过的文件。"""
    models = []
    for m in model_store.CATALOG:
        entries = []
        for rel in m["files"]:
            if model_store.is_pickle_weight(rel):
                raise ValueError(f"拒绝上架可执行权重格式（pickle）：{rel}——先转成 safetensors "
                                 "（scripts/convert_firered_safetensors.py）")
            p = os.path.join(files_root, rel)
            if not os.path.isfile(p):
                entries = []
                break
            entries.append({"path": rel, "size": os.path.getsize(p), "sha256": sha256_file(p)})
        if entries:
            models.append({"id": m["id"], "version": m["version"], "tiers": m["tiers"], "role": m["role"],
                           "files": entries})
    return {"kind": KIND, "models": models, "note": version_note, "issued_at": str(int(time.time()))}


def sign_manifest(manifest: dict[str, Any], private_key_pem: bytes) -> dict[str, Any]:
    from poc_pharma.shared import release_manifest
    from poc_pharma.sovereign_bridge.signing import sign_content
    return {"manifest": manifest, "sig": sign_content(private_key_pem, release_manifest._canonical(manifest))}


def keygen(out: str) -> dict[str, str]:
    """生成一对清单签名钥匙（自己发模型清单用）。已有同名文件 → 拒绝，绝不覆盖私钥。"""
    from poc_pharma.sovereign_bridge.signing import generate_keypair
    os.makedirs(out, exist_ok=True)
    priv, pub = os.path.join(out, "models_private_key.pem"), os.path.join(out, "models_public_key.pem")
    if os.path.exists(priv) or os.path.exists(pub):
        raise FetchError("目录里已经有钥匙文件，没有覆盖")
    a, b = generate_keypair()
    fd = os.open(priv, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(a)
    with open(pub, "wb") as fh:
        fh.write(b)
    return {"private": priv, "public": pub}


def sign_dir(files_root: str, key_path: str) -> dict[str, Any]:
    """给一个模型目录生成签名清单（写到目录里的 manifest.signed.json）。"""
    m = build_manifest(files_root)
    if not m["models"]:
        raise FetchError("目录里没有认得的模型文件（相对路径要和模型登记表一致）")
    with open(key_path, "rb") as fh:
        payload = sign_manifest(m, fh.read())
    out = os.path.join(files_root, MANIFEST_NAME)
    with open(out, "w", encoding="utf-8") as fo:
        json.dump(payload, fo, ensure_ascii=False)
    return {"manifest": out, "models": [x["id"] for x in m["models"]]}


def verify(payload: dict[str, Any], public_key_pem: bytes | None = None) -> dict[str, Any] | None:
    """验签 + 类型检查（发布清单不能冒充模型清单）。失败 → None。"""
    from poc_pharma.shared import release_manifest
    if public_key_pem is None:
        from poc_pharma.shared import edition
        path = os.getenv("SOUL_VERIFY_PUBKEY", "keys/ceo_public_key.pem")
        if edition.is_community():     # 只认用户自己的公钥；没配 = 验不过
            path = _own_pubkey_path()
        try:
            with open(path, "rb") as fh:
                public_key_pem = fh.read()
        except OSError:
            return None
    # S8：模型清单仍由网关那把钥匙在线签——它在升级清单上退役（release-not-after）后这里照样认
    m = release_manifest.verify_manifest(payload, public_key_pem, purpose=release_manifest.PURPOSE_MODELS)
    if not m or m.get("kind") != KIND or not isinstance(m.get("models"), list):
        return None
    for mod in m["models"]:
        for f in mod.get("files") or []:
            rel = str(f.get("path", ""))
            if rel.startswith("/") or ".." in rel.split("/") or not rel:
                return None                       # 路径穿越 → 整份不信
    return m


def files_for(manifest: dict[str, Any], tier: str) -> list[dict[str, Any]]:
    """本档位要下的文件（按 PRIORITY 排）。清单里若仍有 pickle 系权重（旧中央 / 被改的清单）→ 跳过不下：
    kbvision 的加载器反正不认它，下了也是白占盘。"""
    order = {k: i for i, k in enumerate(model_store.PRIORITY)}
    mods = sorted((m for m in manifest["models"] if tier in (m.get("tiers") or [])),
                  key=lambda m: order.get(m["id"], 99))
    return [dict(f, model=m["id"], version=m["version"]) for m in mods for f in m["files"]
            if not model_store.is_pickle_weight(str(f.get("path", "")))]


def manifest_paths(manifest: dict[str, Any]) -> set[str]:
    """清单里（所有档位）登记的全部文件路径。"""
    return {str(f.get("path", "")) for m in manifest.get("models") or [] for f in m.get("files") or []}


def _prune_stale(root: str, manifest: dict[str, Any], st: dict[str, Any]) -> list[str]:
    """删掉「本下载器自己记过账、但清单任何档位都不再列」的文件（含其 .part），并从记账里去掉。
    只在新文件全部就位（同步 ready / 导入完成）之后调用——先补齐再清旧，识别服务不会出现两头都没有的窗口。
    记账里没有的文件（人手放进卷里的）绝不碰；路径仍按记账键相对 root，带 .. 的一律跳过。返回删掉的路径。"""
    keep = manifest_paths(manifest)
    gone: list[str] = []
    for rel in sorted(st):
        if rel in keep or not rel or rel.startswith("/") or ".." in rel.split("/"):
            continue
        p = os.path.join(root, rel)
        for q in (p, p + ".part"):
            try:
                if os.path.isfile(q):
                    os.remove(q)
            except OSError:
                continue
        st.pop(rel, None)
        gone.append(rel)
    if gone:
        _save_state(root, st)
        print(f"[model-fetch] 清掉清单里已不再列的旧模型文件 {len(gone)} 个: " + "、".join(gone))
    return gone


# ══════════ 本地记账 ══════════
def sha256_file(path: str, start: Any = None) -> str:
    h = start or hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            b = fh.read(_CHUNK)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def _state(root: str) -> dict[str, Any]:
    try:
        with open(os.path.join(root, _STATE), encoding="utf-8") as fh:
            return dict(json.load(fh))
    except Exception:  # noqa: BLE001
        return {}


def _save_state(root: str, st: dict[str, Any]) -> None:
    tmp = os.path.join(root, _STATE + ".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(st, fh, ensure_ascii=False)
    os.replace(tmp, os.path.join(root, _STATE))


def is_current(root: str, f: dict[str, Any], st: dict[str, Any]) -> bool:
    """这个文件本地已经是清单里那一版？（大小+修改时间命中记账就不重算 sha256·否则算一次并记账）"""
    p = os.path.join(root, f["path"])
    if not os.path.isfile(p) or os.path.getsize(p) != int(f["size"]):
        return False
    rec = st.get(f["path"]) or {}
    mt = int(os.path.getmtime(p))
    if rec.get("sha256") == f["sha256"] and rec.get("size") == int(f["size"]) and rec.get("mtime") == mt:
        return True
    ok = sha256_file(p) == f["sha256"]
    if ok:
        st[f["path"]] = {"sha256": f["sha256"], "size": int(f["size"]), "mtime": mt}
    return ok


# ══════════ 下载（断点续传）══════════
class FetchError(Exception):
    pass


NO_SOURCE_MSG = "没有配置识别模型的下载来源，请用离线导入"


def _own_pubkey_path() -> str:
    return (os.getenv("MODELS_MANIFEST_PUBKEY") or "").strip()


def _own_manifest_url() -> str:
    """社区版：用户自己的清单网址（https / 内网 http）；没配 → 空串。"""
    url = (os.getenv("MODELS_MANIFEST_URL") or "").strip()
    return url if url.startswith(("https://", "http://")) else ""


def _manifest_source() -> tuple[str, dict[str, str]]:
    """(清单网址, 请求头)。社区版 = 自己配的网址、不带任何钥匙；商业版 = 中央。"""
    from poc_pharma.shared import edition
    if edition.is_community():
        if not _own_manifest_url() or not _own_pubkey_path():
            raise FetchError(NO_SOURCE_MSG)
        return _own_manifest_url(), {}
    base, headers = _central()
    return f"{base}/models/manifest", headers


def _file_source(path: str) -> tuple[str, dict[str, str]]:
    """(某个模型文件的网址, 请求头)。社区版 = 清单所在目录 + 相对路径（export 出来的目录原样放上静态服务器即可）。"""
    from poc_pharma.shared import edition
    if edition.is_community():
        url, headers = _manifest_source()
        return f"{url.split('?', 1)[0].rsplit('/', 1)[0]}/{path}", headers
    base, headers = _central()
    return f"{base}/models/file/{path}", headers


def _central() -> tuple[str, dict[str, str]]:
    from poc_pharma.shared import edition
    if edition.is_community():
        raise FetchError(NO_SOURCE_MSG)
    url = (os.getenv("MODELS_REMOTE_URL") or os.getenv("SOUL_REMOTE_URL") or "").strip()   # 不回落直连地址
    token = (os.getenv("MODELS_TOKEN") or os.getenv("SOUL_TOKEN") or os.getenv("ANTHROPIC_API_KEY") or "").strip()
    if not url or not token:
        raise FetchError("未配中央地址/令牌")
    from poc_pharma.shared.central_headers import instance_headers
    return url.rstrip("/"), instance_headers(token)


def fetch_manifest(transport: Any = None) -> dict[str, Any]:
    import httpx
    url, headers = _manifest_source()
    with httpx.Client(timeout=30, transport=transport) as c:
        r = c.get(url, headers=headers)
    if r.status_code != 200:
        raise FetchError(f"中央没有模型清单(status={r.status_code})")
    payload = r.json()
    if verify(payload) is None:
        raise FetchError("模型清单验签未过（拒绝下载）")
    return dict(payload)


def download_file(f: dict[str, Any], root: str, *, transport: Any = None, on_bytes: Any = None,
                  max_kbps: int | None = None) -> None:
    """下一个文件到 root/path：先写 .part（续传：Range 从已有长度接着下），完整后校验 sha256 再换名。
    校验不符 → 删掉 .part 抛 FetchError（调用方重试会从头下）。"""
    import httpx
    url, headers = _file_source(f["path"])
    dst = os.path.join(root, f["path"])
    part = dst + ".part"
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    have = os.path.getsize(part) if os.path.isfile(part) else 0
    total = int(f["size"])
    if have > total:
        os.remove(part)
        have = 0
    h = hashlib.sha256()
    if have:
        sha256_file(part, h)
    kbps = max_kbps if max_kbps is not None else int(os.getenv("MODEL_FETCH_MAX_KBPS", "0") or 0)
    if have < total:
        hdr = dict(headers)
        if have:
            hdr["Range"] = f"bytes={have}-"
        with httpx.Client(timeout=httpx.Timeout(60, read=120), transport=transport, follow_redirects=True) as c, \
                c.stream("GET", url, headers=hdr) as r:
            if r.status_code == 200 and have:          # 服务端不认 Range → 从头来
                have = 0
                h = hashlib.sha256()
                open(part, "wb").close()
            elif r.status_code not in (200, 206):
                raise FetchError(f"下载失败(status={r.status_code})")
            t0, sent = time.time(), 0
            with open(part, "ab") as out:
                for chunk in r.iter_bytes(_CHUNK):
                    out.write(chunk)
                    h.update(chunk)
                    sent += len(chunk)
                    if on_bytes:
                        on_bytes(len(chunk))
                    if kbps > 0:                      # 带宽友好：超速就歇一会儿
                        ahead = sent / (kbps * 1024) - (time.time() - t0)
                        if ahead > 0:
                            time.sleep(ahead)
    if os.path.getsize(part) != total or h.hexdigest() != f["sha256"]:
        os.remove(part)
        raise FetchError(f"校验不符：{f['path']}")
    os.replace(part, dst)


# ══════════ 同步一次 ══════════
def local_tier() -> str:
    """问本机识别服务要档位（它看得到宿主内存与自己的上限）；问不到就按本容器看到的宿主内存估。"""
    url = os.getenv("KB_VISION_URL", "http://kbvision:8000").strip()
    try:
        import httpx
        with httpx.Client(timeout=5, trust_env=False) as c:
            t = str((c.get(f"{url}/status").json() or {}).get("tier") or "")
        if t in model_store.TIERS:
            return t
    except Exception:  # noqa: BLE001
        pass
    try:
        with open("/proc/meminfo", encoding="utf-8") as fh:
            mb = int(next(ln for ln in fh if ln.startswith("MemTotal:")).split()[1]) // 1024
    except Exception:  # noqa: BLE001
        mb = 0
    return model_store.tier_for(mb, -1)


def sync(root: str | None = None, tier: str | None = None, *, transport: Any = None,
         progress: Any = None, retries: int = 3) -> dict[str, Any]:
    """拉清单 → 算本档位缺哪些 → 逐个断点续传下载。返回进度摘要。"""
    root = root or model_store.ROOT
    os.makedirs(root, exist_ok=True)
    payload = fetch_manifest(transport)
    with open(os.path.join(root, MANIFEST_NAME + ".tmp"), "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False)
    os.replace(os.path.join(root, MANIFEST_NAME + ".tmp"), os.path.join(root, MANIFEST_NAME))
    manifest = payload["manifest"]
    tier = tier or local_tier()
    if tier == "off":   # 本机内存放不下识别模型——不下、如实说
        s_off: dict[str, Any] = {"tier": "off", "files": 0, "todo": 0, "total_bytes": 0, "done_bytes": 0,
                                 "state": "off", "current": "",
                                 "error": "本机内存不足（低于 12GB），识别模型不下载，图片/扫描件/语音按普通方式识别"}
        if progress:
            progress(s_off)
        return s_off
    st = _state(root)
    files = files_for(manifest, tier)
    todo = [f for f in files if not is_current(root, f, st)]
    _save_state(root, st)
    total = sum(int(f["size"]) for f in todo)
    done = 0
    summary: dict[str, Any] = {"tier": tier, "files": len(files), "todo": len(todo), "total_bytes": total,
                               "done_bytes": 0, "state": "downloading" if todo else "ready", "current": ""}
    # 清单里仍列着 pickle 系权重（中央还没上架新格式）：不下、如实记在进度里——识别服务那头只认 safetensors，
    # 否则「中央没换、客户机静静回落」谁也看不出来
    skipped = sorted(str(f.get("path", "")) for m in (manifest.get("models") or []) if tier in (m.get("tiers") or [])
                     for f in m.get("files") or [] if model_store.is_pickle_weight(str(f.get("path", ""))))
    if skipped:
        summary["skipped"] = skipped
        summary["note"] = "中央模型清单仍含旧格式（pickle）权重，已跳过不下载：" + "、".join(skipped)
    # 下载前看磁盘余量——standard 档 ≈14GB 直接写满小盘=数据库写失败整站 500。已下的 .part 不重复计；余量 < 还要下的 + 安全
    # 余量（MODEL_FETCH_MIN_FREE_GB·默认 5）→ 等（不删不下）。
    if todo:
        try:
            have = 0
            for f in todo:
                p0 = os.path.join(root, f["path"]) + ".part"
                if os.path.isfile(p0):
                    have += os.path.getsize(p0)
            free = shutil.disk_usage(root).free
            margin = int(float(os.getenv("MODEL_FETCH_MIN_FREE_GB", "5") or 5) * (1 << 30))
            need = max(0, total - have) + margin
            if free < need:
                summary.update(state="waiting",
                               error=f"磁盘空间不足：还需约 {(need - free) / (1 << 30):.1f} GB 空闲才能下载识别模型")
                if progress:
                    progress(summary)
                return summary
        except Exception:  # noqa: BLE001 查不到余量不拦（按原路下）
            pass

    last_push = [0.0, 0]   # 每 1MB 推一次=14GB 推 14000 次主循环协程；改为 ≥1 秒或 ≥64MB 才推

    def _tick(n: int) -> None:
        nonlocal done
        done += n
        summary["done_bytes"] = done
        if progress and (time.time() - last_push[0] >= 1.0 or done - last_push[1] >= 64 << 20):
            last_push[0], last_push[1] = time.time(), done
            progress(summary)
    if progress:
        progress(summary)
    for f in todo:
        summary["current"] = f["model"]
        for attempt in range(retries):
            base_done = done
            try:
                download_file(f, root, transport=transport, on_bytes=_tick)
                break
            except FetchError:
                done = base_done
                if attempt == retries - 1:
                    summary["state"] = "error"
                    summary["error"] = f"{f['model']} 下载/校验没过，稍后自动重试"
                    if progress:
                        progress(summary)
                    raise
                time.sleep(min(30, 2 ** attempt))
        p = os.path.join(root, f["path"])
        st[f["path"]] = {"sha256": f["sha256"], "size": int(f["size"]), "mtime": int(os.path.getmtime(p))}
        _save_state(root, st)
    summary["pruned"] = _prune_stale(root, manifest, st)     # 新文件齐了才清旧（如换格式前的 model.pth.tar）
    summary.update(state="ready", current="")
    if progress:
        progress(summary)
    return summary


# ══════════ U 盘：导出 / 导入 ══════════
def export(out: str, tier: str = "standard", *, from_volume: bool = False, root: str | None = None,
           transport: Any = None) -> dict[str, Any]:
    """打一个模型包：out/manifest.signed.json + out/<相对路径>。
    from_volume=True：从本机已装好的数据卷里拷（无需联网·清单用当初下载时缓存的那份签名清单）；
    否则在有网机器上从中央下（需实例令牌）。"""
    root = root or model_store.ROOT
    os.makedirs(out, exist_ok=True)
    if from_volume:
        with open(os.path.join(root, MANIFEST_NAME), encoding="utf-8") as fh:
            payload = json.load(fh)
        if verify(payload) is None:
            raise FetchError("本机缓存的模型清单验签未过")
        files = files_for(payload["manifest"], tier)
        for f in files:
            src = os.path.join(root, f["path"])
            if not os.path.isfile(src) or sha256_file(src) != f["sha256"]:
                raise FetchError(f"本机缺少或损坏：{f['path']}（先联网同步或换一台机器导出）")
            os.makedirs(os.path.dirname(os.path.join(out, f["path"])), exist_ok=True)
            shutil.copyfile(src, os.path.join(out, f["path"]))
    else:
        sync(out, tier, transport=transport)
        with open(os.path.join(out, MANIFEST_NAME), encoding="utf-8") as fh:
            payload = json.load(fh)
        files = files_for(payload["manifest"], tier)
    with open(os.path.join(out, MANIFEST_NAME), "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False)
    with open(os.path.join(out, "TIER.txt"), "w", encoding="utf-8") as fh:
        fh.write(tier + "\n")
    for junk in (_STATE,):
        try:
            os.remove(os.path.join(out, junk))
        except OSError:
            pass
    return {"tier": tier, "files": len(files), "bytes": sum(int(f["size"]) for f in files)}


def import_pack(src: str, root: str | None = None) -> dict[str, Any]:
    """U 盘导入：验清单签名 → 逐个对 sha256 → 拷进数据卷（先 .part 再换名）。任一不符整份拒收已拷部分保留。"""
    root = root or model_store.ROOT
    with open(os.path.join(src, MANIFEST_NAME), encoding="utf-8") as fh:
        payload = json.load(fh)
    manifest = verify(payload)
    if manifest is None:
        from poc_pharma.shared import edition
        if edition.is_community():
            raise FetchError("模型包清单验签未过：请用 MODELS_MANIFEST_PUBKEY 指到签这份清单的公钥文件（自己签清单用 keygen 和 sign 两个命令）")
        raise FetchError("模型包清单验签未过（不是我们发的包，或被改过）")
    st = _state(root)
    n = size = 0
    bad: list[str] = []
    for mod in manifest["models"]:
        for f in mod["files"]:
            if model_store.is_pickle_weight(str(f.get("path", ""))):
                continue                              # 可执行权重格式：不收（加载器也不认）
            p = os.path.join(src, f["path"])
            if not os.path.isfile(p):
                continue                              # 别的档位的模型可以不在包里
            if os.path.getsize(p) != int(f["size"]) or sha256_file(p) != f["sha256"]:
                bad.append(f["path"])
                continue
            dst = os.path.join(root, f["path"])
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copyfile(p, dst + ".part")
            os.replace(dst + ".part", dst)
            st[f["path"]] = {"sha256": f["sha256"], "size": int(f["size"]), "mtime": int(os.path.getmtime(dst))}
            n += 1
            size += int(f["size"])
    _save_state(root, st)
    with open(os.path.join(root, MANIFEST_NAME), "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False)
    if bad:
        raise FetchError("这些文件校验不符，没有导入：" + "、".join(bad))
    pruned = _prune_stale(root, manifest, st)
    return {"files": n, "bytes": size, "pruned": pruned}


# ══════════ main 里的后台循环 + 进度 ══════════
async def _set_progress(d: dict[str, Any]) -> None:
    try:
        from poc_pharma.shared.webauth import _get_redis
        r = await _get_redis()
        await r.set(_PROG_KEY, json.dumps(dict(d, ts=int(time.time())), ensure_ascii=False), ex=7 * 86400)
    except Exception:  # noqa: BLE001
        pass


async def progress() -> dict[str, Any]:
    from poc_pharma.shared import edition
    if edition.is_community() and not enabled():     # 没配来源：已经离线导入过就不提醒，否则如实说
        done = os.path.isfile(os.path.join(model_store.ROOT, MANIFEST_NAME))
        return {} if done else {"state": "waiting", "error": NO_SOURCE_MSG}
    try:
        from poc_pharma.shared.webauth import _get_redis
        r = await _get_redis()
        v = await r.get(_PROG_KEY)
        return dict(json.loads(v)) if v else {}
    except Exception:  # noqa: BLE001
        return {}


def enabled() -> bool:
    if (os.getenv("FF_MODEL_FETCH", "1") or "1").strip().lower() in ("0", "off", "false", "no"):
        return False
    from poc_pharma.shared import edition
    if edition.is_community():
        return bool(_own_manifest_url() and _own_pubkey_path())
    # 没配中央地址（演示/CI/非投射部署）→ 根本拉不到清单，别每 30 分钟报一次 error
    return bool((os.getenv("MODELS_REMOTE_URL") or os.getenv("SOUL_REMOTE_URL") or "").strip())


# 运维自愈：下载断了（waiting/error）或进度卡住时，不必等满 30 分钟——自愈端点唤醒循环立即续传。
_WAKE: asyncio.Event | None = None
SYNCING = False          # 正在同步（线程里跑 sync）——唤醒判据要排除它，免得误判「卡住」


def _wake_event() -> asyncio.Event:
    global _WAKE
    if _WAKE is None:
        _WAKE = asyncio.Event()
    return _WAKE


def kick() -> bool:
    """唤醒下载循环立即再同步一次（断点续传）。正在同步 → False（不打断）。"""
    if SYNCING or not enabled() or _wake_event().is_set():
        return False           # 已经叫醒过、循环还没来得及跑 → 不重复叫（幂等）
    _wake_event().set()
    return True


def needs_kick(prog: dict[str, Any], now: float | None = None, stall_sec: int = 900) -> bool:
    """判据：state=waiting/error；或 downloading 但 15 分钟没更新且当前没在同步。ready/空 → 不动。"""
    st = str((prog or {}).get("state") or "")
    if st in ("waiting", "error"):
        return not SYNCING
    if st == "downloading":
        t = float(now if now is not None else time.time())
        return (t - float(prog.get("ts") or 0)) > stall_sec and not SYNCING
    return False


async def loop() -> None:
    """main 启动后台：先等 30 秒（别和开机抢资源），之后每 30 分钟对一次清单（单个模型升级也靠它）。"""
    global SYNCING
    if not enabled():
        return
    await asyncio.sleep(float(os.getenv("MODEL_FETCH_START_DELAY", "30")))
    loop_ = asyncio.get_running_loop()
    while True:
        _wake_event().clear()
        SYNCING = True
        try:
            def _prog(d: dict[str, Any]) -> None:
                asyncio.run_coroutine_threadsafe(_set_progress(dict(d)), loop_)
            await asyncio.to_thread(sync, None, None, progress=_prog)
        except FetchError as exc:
            await _set_progress({"state": "waiting", "error": str(exc)})
        except Exception as exc:  # noqa: BLE001 下载器绝不拖垮 main
            print(f"[model-fetch] 同步失败: {type(exc).__name__}")
            await _set_progress({"state": "waiting", "error": "暂时连不上模型服务器，稍后自动重试"})
        finally:
            SYNCING = False
        try:   # 平时 30 分钟一趟；自愈端点 kick() 可提前叫醒
            await asyncio.wait_for(_wake_event().wait(),
                                   timeout=float(os.getenv("MODEL_FETCH_INTERVAL", "1800")))
        except TimeoutError:
            pass


def _cli(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="model_fetch")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    s = sub.add_parser("sync")
    s.add_argument("--tier", default="")
    e = sub.add_parser("export")
    e.add_argument("--out", required=True)
    e.add_argument("--tier", default="standard", choices=model_store.TIERS)
    e.add_argument("--from-volume", action="store_true")
    i = sub.add_parser("import")
    i.add_argument("--src", required=True)
    k = sub.add_parser("keygen")
    k.add_argument("--out", required=True)
    g = sub.add_parser("sign")
    g.add_argument("--root", required=True)
    g.add_argument("--key", required=True)
    a = ap.parse_args(argv)
    try:
        if a.cmd == "status":
            print(json.dumps({"tier": local_tier(), "root": model_store.ROOT,
                              "present": {m["id"]: all(model_store.find(f) for f in m["files"])
                                          for m in model_store.CATALOG}}, ensure_ascii=False, indent=1))
        elif a.cmd == "sync":
            print(json.dumps(sync(tier=a.tier or None), ensure_ascii=False))
        elif a.cmd == "export":
            print(json.dumps(export(a.out, a.tier, from_volume=a.from_volume), ensure_ascii=False))
        elif a.cmd == "import":
            print(json.dumps(import_pack(a.src), ensure_ascii=False))
        elif a.cmd == "keygen":
            print(json.dumps(keygen(a.out), ensure_ascii=False))
        elif a.cmd == "sign":
            print(json.dumps(sign_dir(a.root, a.key), ensure_ascii=False))
    except FetchError as exc:
        print(f"❌ {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli(sys.argv[1:]))
