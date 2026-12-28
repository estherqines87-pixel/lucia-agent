// Lucia 桌面端 · 更新清单 Ed25519 验签（代码签名证书到手前的过渡·清单被换/被改一律不装）
// 纯 Node 内置 crypto，不依赖 electron——main.cjs 引用；锁测试直接 node 跑这一个文件。
//
// 契约：
//   · 被签字节 = 清单文本去掉所有 `x-lucia-sig:` 行（`x-lucia-signed-at:` 行留着=进签名）→ UTF-8；
//   · 签名 = 旁路文件 `<清单>.sig` 里的 base64 + 清单内 `x-lucia-sig:` 那一行里空格分开的各个 base64（64 字节 Ed25519）；
//     任一个被下面「认的钥匙」验过即通过（签名自证真伪，放在哪都一样；那一行本身不进签名）；
//   · 认的钥匙= RELEASE_KEYS：口令保护的离线发布钥匙（~/.lucia_release·线上任何进程里都没有它的私钥）。gateway 容器只读
//     挂着的那把明文私钥（公钥文件第 1 块·LEGACY）**不认**——只有 RELEASE_KEYS 为空（还没轮换时打的包）才退回认它，与 ≤
//     一样。边界：这里只管「清单是不是总部签的」+「解析出版本与文件表给 main.cjs 对照」；要不要升（不许降级）仍交
//     electron-updater（allowDowngrade 默认 false）——isUpgrade 只给 Mac 手动通道与界面显示用。
"use strict";
const crypto = require("crypto");

// 勿手改LEGACY：公钥文件第 1 块＝网关挂的那把（≤桌面端只认它）。RELEASE_KEYS 为空（还没轮换）时才拿它验。
const LEGACY_PUBLIC_KEY_PEM = [
  "-----BEGIN PUBLIC KEY-----",
  "",   // 自己发版时换成自己的 Ed25519 公钥
  "-----END PUBLIC KEY-----",
].join("\n");
// RELEASE_KEYS：公钥文件第 2 块起＝口令保护的离线发布钥匙（release_key.py rotate 追加）；notAfter 过了就不认。
const RELEASE_KEYS = [
];
// ⟦desktop-keys:end⟧

const SIG_LINE_RE = /^x-lucia-sig:[^\n]*\n?/gm;

/** 被签内容：去掉所有 x-lucia-sig 行（签名脚本在最后一行追加它·不进签名）。 */
function signedBody(text) {
  return String(text == null ? "" : text).replace(SIG_LINE_RE, "");
}

/** 一个签名 × 一把公钥。返回 {ok:true} 或 {ok:false, reason}；reason 是固定枚举（只上报它·不带清单内容）。 */
function verify(text, sigB64, pubPem) {
  if (typeof text !== "string" || !text.trim()) return { ok: false, reason: "manifest-empty" };
  const s = typeof sigB64 === "string" ? sigB64.trim() : "";
  if (!s) return { ok: false, reason: "sig-missing" };
  if (!/^[A-Za-z0-9+/]+={0,2}$/.test(s)) return { ok: false, reason: "sig-malformed" };
  const sig = Buffer.from(s, "base64");
  if (sig.length !== 64) return { ok: false, reason: "sig-malformed" };
  try {
    const key = crypto.createPublicKey(pubPem);
    if (key.asymmetricKeyType !== "ed25519") return { ok: false, reason: "key-type" };
    const good = crypto.verify(null, Buffer.from(signedBody(text), "utf8"), key, sig);
    return good ? { ok: true } : { ok: false, reason: "sig-invalid" };
  } catch {
    return { ok: false, reason: "sig-invalid" };
  }
}

/** not-after（`YYYY-MM-DD`=当天 UTC 结束 / 整数秒）此刻还认不认；没写=永远认；写坏=不认（与服务端 not_after_ts 同口径）。 */
function keyLive(notAfter, nowMs) {
  const v = String(notAfter == null ? "" : notAfter).trim();
  if (!v) return true;
  const d = v.match(/^(\d{4})-(\d{2})-(\d{2})$/);
  if (d) return nowMs < Date.UTC(+d[1], +d[2] - 1, +d[3]) + 86400000;
  if (/^\d{6,}$/.test(v)) return nowMs < parseInt(v, 10) * 1000;
  return false;
}

/** 此刻认的公钥：有离线发布钥匙 → 只认它们里没过期的（网关那把不认）；一把都没登记（还没轮换时打的包）→ 认 LEGACY。 */
function trustedKeys(nowMs) {
  if (!RELEASE_KEYS.length) return [LEGACY_PUBLIC_KEY_PEM];
  const now = typeof nowMs === "number" ? nowMs : Date.now();
  return RELEASE_KEYS.filter((k) => keyLive(k.notAfter, now)).map((k) => k.pem);
}

const MAX_SIGS = 8;   // 最多试几个签名（防塞几千个拖慢验签）
/** 候选签名：旁路文件那个在前，再加清单内 x-lucia-sig 行里的（去重·最多 MAX_SIGS 个）。 */
function candidates(text, sigB64) {
  const out = [];
  const add = (s) => { const v = String(s || "").trim(); if (v && !out.includes(v) && out.length < MAX_SIGS) out.push(v); };
  add(typeof sigB64 === "string" ? sigB64 : "");
  const re = /^x-lucia-sig:([^\n]*)$/gm;
  let m;
  while ((m = re.exec(String(text == null ? "" : text))) !== null) m[1].trim().split(/\s+/).forEach(add);
  return out;
}

/** 任一候选签名 × 任一认的公钥验过即通过。pubPem 给了只认它（测试用）。 */
function verifyAny(text, sigB64, pubPem, nowMs) {
  if (typeof text !== "string" || !text.trim()) return { ok: false, reason: "manifest-empty" };
  const keys = pubPem ? [pubPem] : trustedKeys(nowMs);
  if (!keys.length) return { ok: false, reason: "no-trusted-key" };
  const sigs = candidates(text, sigB64);
  if (!sigs.length) return { ok: false, reason: "sig-missing" };
  let reason = "sig-malformed";
  for (const s of sigs) {
    for (const k of keys) {
      const v = verify(text, s, k);
      if (v.ok) return v;
      if (v.reason !== "sig-malformed") reason = "sig-invalid";
    }
  }
  return { ok: false, reason };
}

/** 版本比较：target 是否严格高于 current（与服务端 release_manifest.is_upgrade 同口径·非数字段记 0）。 */
function isUpgrade(current, target) {
  const nums = (v) => (String(v || "").match(/\d+/g) || []).map((n) => parseInt(n, 10));
  const a = nums(current), b = nums(target);
  const n = Math.max(a.length, b.length);
  for (let i = 0; i < n; i++) {
    const d = (b[i] || 0) - (a[i] || 0);
    if (d) return d > 0;
  }
  return false;
}

/** 从清单文本解析 version / files[{url,sha512,size}] / signedAt（只认 electron-builder 这种扁平 yml·不引 yaml 库）。 */
function parse(text) {
  const t = String(text == null ? "" : text);
  const version = (t.match(/^version:\s*['"]?([0-9A-Za-z.+-]+)/m) || [])[1] || "";
  const files = [];
  let cur = null, inFiles = false;
  for (const raw of t.split("\n")) {
    const line = raw.replace(/\r$/, "");
    if (/^files:\s*$/.test(line)) { inFiles = true; cur = null; continue; }
    if (inFiles && /^\S/.test(line)) { inFiles = false; cur = null; }   // 回到顶层键（path/sha512/…）
    if (!inFiles) continue;
    let m = line.match(/^\s*-\s*url:\s*(\S+)/);
    if (m) { cur = { url: m[1] }; files.push(cur); continue; }
    if (cur && (m = line.match(/^\s+sha512:\s*(\S+)/))) cur.sha512 = m[1];
    else if (cur && (m = line.match(/^\s+size:\s*(\d+)/))) cur.size = parseInt(m[1], 10);
  }
  const signedAt = (t.match(/^x-lucia-signed-at:\s*(\S+)/m) || [])[1] || "";
  return { version, files, signedAt };
}

/** 一步到位：验签 → 解析 → 标记是否升级。不过 → {ok:false, reason}。pubPem/nowMs 只给测试用（main.cjs 不传）。 */
function evaluate(text, sigB64, currentVersion, pubPem, nowMs) {
  const v = verifyAny(text, sigB64, pubPem, nowMs);
  if (!v.ok) return v;
  const p = parse(text);
  if (!p.version) return { ok: false, reason: "manifest-no-version" };
  if (!p.files.length) return { ok: false, reason: "manifest-no-files" };
  return { ok: true, version: p.version, files: p.files, signedAt: p.signedAt,
           upgrade: isUpgrade(currentVersion, p.version) };
}

/** electron-updater 自己拉到并解析的 UpdateInfo 是否与验过签的清单一致（版本 + 每个文件的 url/sha512 都对上）。
 *  它拉清单是另一次 HTTP——两次之间被换了清单（竞态/中间人）就在这里被挡住、不下载。 */
function infoMatches(info, verified) {
  if (!info || !verified || !Array.isArray(verified.files)) return false;
  if (String(info.version || "") !== String(verified.version || "")) return false;
  const want = new Set(verified.files.map((f) => `${f.url}|${f.sha512 || ""}`));
  const got = Array.isArray(info.files) ? info.files : [];
  if (!got.length || got.length !== verified.files.length) return false;
  return got.every((f) => f && want.has(`${f.url}|${f.sha512 || ""}`));
}

module.exports = { LEGACY_PUBLIC_KEY_PEM, RELEASE_KEYS, trustedKeys, keyLive, candidates, signedBody, verify,
                   verifyAny, parse, isUpgrade, evaluate, infoMatches };
