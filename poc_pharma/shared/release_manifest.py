"""发布清单签发 + 验签（远程自动更新的安全核心）。

自动更新 = 远程执行代码通道 → **必须**用 私钥 Ed25519 签死，否则"模拟中央"能推恶意镜像。本模块只做「清单 + 签名/验签 +
版本比较」，绝不 docker 应用（应用在主机脚本，容器不给 docker 权限）。

  · 发版机（宿主机·口令保护的离线钥匙）： sig, sigs} 存进发布记录；网关 `/update/manifest` 只原样下发，**线上任何进程
    都不再持有能签清单的私钥**（`build_signed_manifest()` 只剩测试/离线用途）。
  · 客户端（只内嵌公钥）：`verify_manifest()` 验签（防模拟中央）+ `is_upgrade()` 只升不降（防回滚攻击）。

公钥文件可以是**多把**（PEM 块依次拼接·轮换期间新旧并存）：块前一行 `# lucia-release-key: not-after=YYYY-MM-DD`
给旧钥匙一个截止日——过了就不再认它签的清单（标准 PEM 读取器会跳过这种注释行，第一块仍由人设配置/提示词验签照常用）。
`release-not-after=YYYY-MM-DD`（S8 发布钥匙分家·release_key.py rotate 写这个）只在**升级清单**上截止，模型清单照认。
清单可带 `sigs`（多把钥匙各签一次·签名区外）：任一签名被任一未过期公钥验过即通过；旧客户端只看 `sig`。

安全铁律：
  1. 无有效签名的清单一律拒绝（fail-closed）——伪造网关没私钥，签不出内嵌公钥能验过的签名。
  2. 版本单调：只接受【严格高于】当前版本的更新（防重放旧的合法签名把客户降级到有洞版本）。
  3. FF_AUTO_UPDATE 默认关：不开则整条链静默不动（向后兼容）。
正交价格红线/计费：本模块只管版本与签名，绝不碰价格/积分。
"""
from __future__ import annotations

import os
import re
from typing import Any

# 公钥文件里给某一块加说明的行（紧贴在那块 `-----BEGIN` 之前）：`# lucia-release-key: id=xxx not-after=2026-12-31`
KEY_META_PREFIX = "# lucia-release-key:"
# 发布钥匙分家：`release-not-after=` 只让这把钥匙在**升级清单**上到期——网关那把（公钥文件第 1 块）还要签模型清单 / 人设
# 配置 / 提示词，整把作废会让它们一起验不过；`not-after=` 仍是「这把钥匙什么都不认了」。
RELEASE_NOT_AFTER = "release-not-after"
PURPOSE_RELEASE = "release"      # 升级清单（服务端 OTA·桌面清单同口径）：not-after 与 release-not-after 都算
PURPOSE_MODELS = "models"        # 模型清单（网关在线签）：只认 not-after
_MAX_SIGS = 8   # 一份清单最多试几个签名（防止塞几千个签名拖慢验签）


def enabled() -> bool:
    """自动更新总开关（中央与客户端各读自己的 env·默认关）。"""
    return os.getenv("FF_AUTO_UPDATE", "0") == "1"


def parse_version(v: str) -> tuple[int, ...]:
    """'1.3.26' → (1,3,26)。非数字段落记 0；空/异常 → (0,)。用于严格比较，不做花哨 semver。"""
    nums = re.findall(r"\d+", str(v or ""))
    return tuple(int(n) for n in nums) or (0,)


def is_upgrade(current: str, target: str) -> bool:
    """target 是否【严格高于】current（等于/更低都不升·防降级回滚攻击）。"""
    return parse_version(target) > parse_version(current)


def _canonical(manifest: dict[str, Any]) -> str:
    """签名/验签两侧一字不差的规范串（复用配置下发同款，防序化分歧误拒）。"""
    from poc_pharma.sovereign_bridge.signing import canonical_jinnang
    return canonical_jinnang(manifest)


def build_manifest() -> dict[str, Any] | None:
    """中央：从 env 读目标发布。未配版本 → None（不发布=客户端保持现状）。

    env：RELEASE_VERSION（目标版本）/ RELEASE_IMAGE_URL_{AMD64,ARM64}（镜像 tar 下载地址）/
         RELEASE_SHA256_{AMD64,ARM64}（校验）/ RELEASE_NOTES / RELEASE_MIN_VERSION（强制更新地板）/
         RELEASE_ISSUED_AT（时间戳·由发布流程注入，避免用不确定时钟）。
    """
    version = os.getenv("RELEASE_VERSION", "").strip()
    if not version:
        return None
    out = {
        "version": version,
        "images": {
            "amd64": {"url": os.getenv("RELEASE_IMAGE_URL_AMD64", "").strip(),
                      "sha256": os.getenv("RELEASE_SHA256_AMD64", "").strip()},
            "arm64": {"url": os.getenv("RELEASE_IMAGE_URL_ARM64", "").strip(),
                      "sha256": os.getenv("RELEASE_SHA256_ARM64", "").strip()},
        },
        "min_version": os.getenv("RELEASE_MIN_VERSION", "").strip(),
        "notes": os.getenv("RELEASE_NOTES", "").strip(),
        "issued_at": os.getenv("RELEASE_ISSUED_AT", "").strip(),
    }
    # 拆镜像：识别镜像（kbvision）单独一个 tar。只在配了才进清单（旧清单签名串逐字节不变）。
    kbv = {a: {"url": os.getenv(f"RELEASE_KBV_URL_{a.upper()}", "").strip(),
               "sha256": os.getenv(f"RELEASE_KBV_SHA256_{a.upper()}", "").strip()} for a in ("amd64", "arm64")}
    kbv = {a: v for a, v in kbv.items() if v["url"] and v["sha256"]}
    if kbv:
        out["kbv_images"] = kbv
    # 渲染镜像（专业视频·自编 FFmpeg）：同 kbv 口径，配了才进清单——没配时签名串与旧版逐字节相同；
    # 旧客户端只认自己知道的键，多一项不影响验签与判定。
    rnd: dict[str, dict[str, Any]] = {
        a: {"url": os.getenv(f"RELEASE_RENDER_URL_{a.upper()}", "").strip(),
            "sha256": os.getenv(f"RELEASE_RENDER_SHA256_{a.upper()}", "").strip()} for a in ("amd64", "arm64")}
    rnd = {a: v for a, v in rnd.items() if v["url"] and v["sha256"]}
    # 全设备适配：AMD 变体（VA_DRIVERS=all·多带 Mesa 的 AMD 显卡驱动·约 +195MB·只有 amd64）挂在同架构那一项里（
    # render_images.amd64.amd = {url, sha256}）——同一份签名覆盖它；没配时签名串与上一版逐字节相同；旧客户端只取url / sha256
    # 两项，多一项不影响验签与判定。只有 AMD 机器的更新器会下载它。
    amd = {"url": os.getenv("RELEASE_RENDER_AMD_URL_AMD64", "").strip(),
           "sha256": os.getenv("RELEASE_RENDER_AMD_SHA256_AMD64", "").strip()}
    if "amd64" in rnd and amd["url"] and amd["sha256"]:
        rnd["amd64"]["amd"] = amd
    if rnd:
        out["render_images"] = rnd
    # 计算镜像（计算沙箱·客户机发布链）：同 kbv 口径，配了才进清单——没配时签名串与旧版逐字节相同。
    cmp_ = {a: {"url": os.getenv(f"RELEASE_COMPUTE_URL_{a.upper()}", "").strip(),
                "sha256": os.getenv(f"RELEASE_COMPUTE_SHA256_{a.upper()}", "").strip()} for a in ("amd64", "arm64")}
    cmp_ = {a: v for a, v in cmp_.items() if v["url"] and v["sha256"]}
    if cmp_:
        out["compute_images"] = cmp_
    return out


def _extra_images(manifest: dict[str, Any], arch: str) -> dict[str, str]:
    """清单里本架构的识别 / 渲染 / 计算镜像（url 与 sha256 都有才给）→ {kbv_url, kbv_sha256, render_url, render_sha256,
    compute_url, compute_sha256}；渲染镜像带 AMD 变体时另给 render_amd_url / render_amd_sha256（更新器只在 AMD 机器上用）。"""
    out: dict[str, str] = {}
    for key, pre in (("kbv_images", "kbv"), ("render_images", "render"), ("compute_images", "compute")):
        grp = manifest.get(key)
        img = grp.get(arch) if isinstance(grp, dict) else None
        if not isinstance(img, dict):
            continue
        url, sha = str(img.get("url", "")).strip(), str(img.get("sha256", "")).strip()
        if url and sha:
            out[f"{pre}_url"], out[f"{pre}_sha256"] = url, sha
            var = img.get("amd") if pre == "render" else None
            if isinstance(var, dict):
                vu, vs = str(var.get("url", "")).strip(), str(var.get("sha256", "")).strip()
                if vu and vs:
                    out["render_amd_url"], out["render_amd_sha256"] = vu, vs
    return out


def build_signed_manifest(private_key_pem: bytes) -> dict[str, Any] | None:
    """离线/测试用：env 里的目标版本 → 清单 + Ed25519 签名。无目标版本/签名失败 → None。

    网关**不再**调它（线上没有私钥）；发版机签清单走 `sign_payload()`（多把钥匙）。"""
    manifest = build_manifest()
    if not manifest:
        return None
    try:
        return sign_payload(manifest, [private_key_pem])
    except Exception:  # noqa: BLE001 - 签不出（私钥缺/权限）→ 不发布（客户端保持现状，绝不发无签名清单）
        return None


def sign_payload(manifest: dict[str, Any], private_keys_pem: list[bytes],
                 compat_index: int = 0) -> dict[str, Any]:
    """发版机：同一份清单用每把钥匙各签一次 → {manifest, sig, sigs}。

    `sig` = 第 compat_index 把钥匙的签名（旧客户端只看这一项——轮换期间放**旧**钥匙，老机器才认）；
    `sigs` = 全部签名（新客户端任一验过即可）。签名都在清单之外，清单本身逐字节不变。"""
    from poc_pharma.sovereign_bridge.signing import sign_content
    if not private_keys_pem:
        raise ValueError("no private key")
    canon = _canonical(manifest)
    sigs = [sign_content(k, canon) for k in private_keys_pem]
    out: dict[str, Any] = {"manifest": manifest, "sig": sigs[compat_index]}
    if len(sigs) > 1:
        out["sigs"] = sigs
    return out


def _meta_of(line: str) -> dict[str, str]:
    """`# lucia-release-key: id=abc not-after=2026-12-31` → {"id": "abc", "not-after": "2026-12-31"}。"""
    out: dict[str, str] = {}
    for tok in line[len(KEY_META_PREFIX):].split():
        if "=" in tok:
            k, v = tok.split("=", 1)
            out[k.strip().lower()] = v.strip()
    return out


def pem_blocks(bundle: bytes | str) -> list[tuple[dict[str, str], bytes]]:
    """公钥文件 → [(说明, PEM 块字节)]。单把钥匙的普通 PEM 文件 = 一块、说明为空（与以前逐字节同义）。
    块外其它文字一律忽略（标准 PEM 读取器也是这么做的）。"""
    text = bundle.decode("utf-8", "replace") if isinstance(bundle, bytes) else bundle
    out: list[tuple[dict[str, str], bytes]] = []
    meta: dict[str, str] = {}
    cur: list[str] | None = None
    for raw in text.splitlines():
        line = raw.strip()
        if cur is None:
            if line.startswith("-----BEGIN "):
                cur = [line]
            elif line.startswith(KEY_META_PREFIX):
                meta = _meta_of(line)
            continue
        cur.append(line)
        if line.startswith("-----END "):
            out.append((meta, ("\n".join(cur) + "\n").encode("ascii", "replace")))
            cur, meta = None, {}
    return out


def not_after_ts(value: str) -> float | None:
    """`not-after` 的值 → 截止时刻（秒）。认 `YYYY-MM-DD`（当天 UTC 结束）或整数秒；认不出 → None（调用方按已过期处理）。"""
    v = str(value or "").strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", v):
        import calendar
        import time as _t
        try:
            st = _t.strptime(v, "%Y-%m-%d")
        except ValueError:
            return None
        return float(calendar.timegm(st)) + 86400.0
    if re.fullmatch(r"\d{6,}", v):
        return float(int(v))
    return None


def block_cutoff(meta: dict[str, str], purpose: str = PURPOSE_RELEASE) -> float | None:
    """这一块钥匙（对这种用途）的截止时刻：None = 不截止；写坏的 = 0.0（当已过期·宁可少认）。
    升级清单看 not-after 与 release-not-after 里早的那个；其它用途只看 not-after。"""
    keys = ("not-after", RELEASE_NOT_AFTER) if purpose == PURPOSE_RELEASE else ("not-after",)
    cut: float | None = None
    for k in keys:
        v = meta.get(k)
        if not v:
            continue
        ts = not_after_ts(v)
        ts = 0.0 if ts is None else ts
        cut = ts if cut is None else min(cut, ts)
    return cut


def live_public_keys(bundle: bytes, now_ts: float | None = None, purpose: str = PURPOSE_RELEASE) -> list[bytes]:
    """公钥文件里**此刻还认**的那些块：没写截止的永远认；写了的过期即剔除；写坏的当已过期（宁可少认）。
    purpose=release（默认·升级清单）连 release-not-after 一起算；purpose=models 只看 not-after。"""
    import time as _t
    now = _t.time() if now_ts is None else now_ts
    out: list[bytes] = []
    for meta, block in pem_blocks(bundle):
        cut = block_cutoff(meta, purpose)
        if cut is not None and now >= cut:
            continue
        out.append(block)
    return out


def split_stage(bundle: bytes, offline_pub: bytes | None = None, now_ts: float | None = None) -> dict[str, Any]:
    """发布钥匙分家到哪一步（S8）。公钥文件第 1 块 = 网关挂着的那把（人设配置 / 提示词 / 模型清单在线签名用）：
      not_started = 它在升级清单上没有截止（或正在用的离线钥匙就是它）→ 进得了网关的人能签出客户机认的升级清单；
      grace       = 已轮换，宽限期内它签的升级清单还认（老机器靠它升到轮换那一版）；
      done        = 宽限期过了：装了轮换那一版及以后的客户机，只认离线钥匙签的升级清单。"""
    import time as _t
    now = _t.time() if now_ts is None else now_ts
    blocks = pem_blocks(bundle)
    if not blocks:
        return {"stage": "unknown", "why": "公钥文件里一块公钥都没有"}
    meta0 = blocks[0][0]
    cut = block_cutoff(meta0, PURPOSE_RELEASE)
    same = False
    if offline_pub:
        try:
            from cryptography.hazmat.primitives.serialization import load_pem_public_key
            same = (load_pem_public_key(offline_pub).public_bytes_raw()        # type: ignore[union-attr]
                    == load_pem_public_key(blocks[0][1]).public_bytes_raw())   # type: ignore[union-attr]
        except Exception:  # noqa: BLE001
            same = False
    until = meta0.get(RELEASE_NOT_AFTER) or meta0.get("not-after") or ""
    if cut is None or same:
        return {"stage": "not_started", "until": "", "offline_is_gateway": same, "blocks": len(blocks)}
    return {"stage": "grace" if now < cut else "done", "until": until, "offline_is_gateway": False,
            "blocks": len(blocks)}


def verify_manifest(payload: dict[str, Any], public_key_pem: bytes,
                    now_ts: float | None = None, purpose: str = PURPOSE_RELEASE) -> dict[str, Any] | None:
    """客户端：验签（防模拟中央）。任一签名（`sig` 或 `sigs` 里的）被任一未过期公钥验过 → 返回 manifest；
    无签名/全验不过 → None（fail-closed）。单钥匙单签名的旧清单与旧公钥文件走的还是同一条路。
    purpose：升级清单（默认）连 release-not-after 一起算；模型清单传 PURPOSE_MODELS（网关那把在升级清单上退役后照样认）。"""
    if not isinstance(payload, dict):
        return None
    manifest = payload.get("manifest")
    sig = payload.get("sig")
    if not isinstance(manifest, dict) or not sig:
        return None
    sigs: list[str] = [str(sig)]
    extra = payload.get("sigs")
    if isinstance(extra, list):
        for s in extra:
            if isinstance(s, str) and s and s not in sigs:
                sigs.append(s)
    sigs = sigs[:_MAX_SIGS]
    keys = live_public_keys(public_key_pem, now_ts, purpose)
    if not keys:
        return None
    from poc_pharma.sovereign_bridge.signing import verify_signature
    canon = _canonical(manifest)
    for key in keys:
        for s in sigs:
            if verify_signature(key, canon, s):
                return manifest
    return None


def _max_age_sec() -> int:
    """清单最大接受年龄（秒）。默认 30 天；<=0 关闭新鲜度检查。防重放很旧的合法签名清单。"""
    try:
        return int(os.getenv("RELEASE_MAX_AGE_SEC", str(30 * 24 * 3600)))
    except ValueError:
        return 30 * 24 * 3600


def decide_update(current_version: str, payload: dict[str, Any], public_key_pem: bytes,
                  arch: str, now_ts: float | None = None) -> dict[str, Any]:
    """客户端综合判定：验签 + 新鲜度 + 只升不降(或低于强制地板) + 取本架构镜像。

    返回 {update, reason, version?, url?, sha256?, notes?, critical?}。任一环不过 → update=False。
    now_ts 显式传入（可测·不硬编时钟）；缺省用当前时间。
    """
    manifest = verify_manifest(payload, public_key_pem)
    if manifest is None:
        return {"update": False, "reason": "验签未过（疑似冒充者/无签名）"}

    # 新鲜度：签名清单太旧 → 拒绝（防重放数月前的合法签名清单，即便版本更高）。issued_at 缺省则跳过。
    max_age = _max_age_sec()
    issued = str(manifest.get("issued_at", "")).strip()
    if max_age > 0 and issued:
        try:
            import time as _t
            age = (now_ts if now_ts is not None else _t.time()) - float(issued)
            if age > max_age:
                return {"update": False, "reason": f"清单过期（签发于 {int(age)}s 前 > {max_age}s）"}
        except (ValueError, TypeError):
            pass  # issued_at 非数字 → 不因它误拒（签名已保真，只是少一层新鲜度）

    target = str(manifest.get("version", ""))
    min_v = str(manifest.get("min_version", "")).strip()
    # 强制地板：当前低于 min_version = 关键安全更新，必须升（哪怕客户平时不想动）。
    critical = bool(min_v and is_upgrade(current_version, min_v))
    if not is_upgrade(current_version, target):
        out0: dict[str, Any] = {"update": False, "reason": f"非升级（当前 {current_version} ≥ 目标 {target}）"}
        # 已是当前版本时仍把**本版**识别镜像地址给出去——存量客户升级时没拿到识别镜像（老更新器不认 kbv），宿主脚本自更新后下一
        # 轮靠这两项补装；版本不等绝不给（镜像与主程序必须同版）。渲染镜像同理（老更新器不认 render·下一轮新更新器按本机有没有
        # 显卡决定补不补）。
        if target == str(current_version):
            out0.update(_extra_images(manifest, arch))
            out0["version"] = target    # 更新器据此判断装着的识别镜像是不是比主程序旧（_kbv_stale）
        return out0
    img = (manifest.get("images") or {}).get(arch) or {}
    url, sha = str(img.get("url", "")).strip(), str(img.get("sha256", "")).strip()
    if not url or not sha:
        return {"update": False, "reason": f"清单缺 {arch} 架构镜像地址/校验"}
    out = {"update": True, "reason": "ok", "version": target, "url": url,
           "sha256": sha, "notes": str(manifest.get("notes", "")), "critical": critical}
    out.update(_extra_images(manifest, arch))
    return out
