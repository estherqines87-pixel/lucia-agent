# ruff: noqa: N802 - 测试名用中文写清楚锁的是什么（与 pyproject 里同类测试文件同口径）
"""对话框拖放文件和视频——前端纯逻辑 node 对拍 + 前端 / 桌面端静态锁。

① 整个窗口兜底：文件拖到放置区以外松手不让窗口去打开它（网页 window 接管 + 桌面主进程 will-navigate 只放行自己的界面页）。
② 对话中枢拖放 / 粘贴 / 大文件分片（见下面各节）。
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
FE = ROOT / "frontend"
SRC = FE / "src"


def _read(rel: str) -> str:
    return (FE / rel).read_text(encoding="utf-8")


def _node_ok() -> bool:
    node = shutil.which("node")
    if not node:
        return False
    try:
        v = subprocess.run([node, "--version"], capture_output=True, text=True, timeout=10).stdout.strip().lstrip("v")
        major, minor = (int(x) for x in v.split(".")[:2])
        return (major, minor) >= (22, 6)
    except Exception:  # noqa: BLE001
        return False


def _run_node(tmp_path: Path, mods: dict[str, str], body: str) -> dict:
    """把若干 .ts 模块（去掉 import 行·按给的顺序拼成一个文件）放进临时目录，跑一段 node 脚本，取最后一行 JSON。"""
    src = "\n".join(re.sub(r"^import .*$", "", _read(f"src/{m}"), flags=re.M) for m in mods)
    mod = tmp_path / "m.ts"
    mod.write_text(src + "\n", encoding="utf-8")
    script = tmp_path / "run.mjs"
    script.write_text(f"import * as M from {json.dumps(str(mod))};\n" + body, encoding="utf-8")
    r = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr[-2000:]
    return json.loads(r.stdout.strip().splitlines()[-1])


# ═══ ① 整个窗口兜底 ═══════════════════════════════════════════════════════
@pytest.mark.skipif(not _node_ok(), reason="需要 node ≥22.6（原生跑 .ts）")
def test_窗口兜底_别处的文件拖放被拦_放置区与文字拖动与原生文件框照旧(tmp_path: Path) -> None:
    got = _run_node(tmp_path, {"dropGuard.ts": ""}, r'''
const ev = (types, o = {}) => { const e = { dataTransfer: { types, dropEffect: "copy" }, defaultPrevented: !!o.prevented,
  target: o.target || null, prevented: 0, preventDefault() { this.prevented++; this.defaultPrevented = true; } }; return e; };
const out = {};
let e = ev(["Files"]); out.over = [M.guardOver(e), e.prevented, e.dataTransfer.dropEffect];
e = ev(["Files"]); out.drop = [M.guardDrop(e), e.prevented];
e = ev(["Files"], { prevented: true }); out.zoneOver = [M.guardOver(e), e.dataTransfer.dropEffect];   // 放置区先处理了
e = ev(["Files"], { prevented: true }); out.zoneDrop = [M.guardDrop(e)];
e = ev(["text/plain"]); out.text = [M.guardOver(e), M.guardDrop(e), e.prevented];                    // 拖文字：照旧
e = ev(["Files"], { target: { tagName: "input", type: "FILE" } }); out.native = [M.guardOver(e), M.guardDrop(e), e.prevented];
out.dsl = M.hasFiles({ types: { length: 2, 0: "text/uri-list", 1: "Files" } });                       // 老 Safari 的 DOMStringList
out.none = [M.hasFiles(null), M.hasFiles({}), M.hasFiles({ types: [] })];
// 安装：同一个 window 只装一次；卸载后能再装
const calls = []; const w = { addEventListener: (n) => calls.push("+" + n), removeEventListener: (n) => calls.push("-" + n) };
const off = M.installDropGuard(w); M.installDropGuard(w); off(); M.installDropGuard(w);
out.calls = calls;
console.log(JSON.stringify(out));
''')
    assert got["over"] == [True, 1, "none"], "别处：拦下默认动作，光标「不能放」"
    assert got["drop"] == [True, 1]
    assert got["zoneOver"] == [False, "copy"] and got["zoneDrop"] == [False], "放置区自己处理过的不碰（光标仍是 copy）"
    assert got["text"] == [False, False, 0], "拖一段文字进输入框照旧"
    assert got["native"] == [False, False, 0], "看得见的原生文件选择框照旧能直接放"
    assert got["dsl"] is True and got["none"] == [False, False, False]
    assert got["calls"] == ["+dragenter", "+dragover", "+drop", "-dragenter", "-dragover", "-drop",
                            "+dragenter", "+dragover", "+drop"]


def test_窗口兜底_入口装上() -> None:
    main = _read("src/main.tsx")
    assert 'import { installDropGuard } from "./dropGuard";' in main
    assert "try { installDropGuard(); } catch { /* ignore */ }" in main


def _own_page_fn() -> str:
    main = _read("electron/main.cjs")
    i = main.index("function _isOwnPage(u) {")
    j = main.index("\n}\n", i)
    return main[i:j + 2]


def test_桌面端_导航守卫_file只放行自己的界面页_远程源照旧拦() -> None:
    main = _read("electron/main.cjs")
    seg = main[main.index('win.webContents.on("will-navigate"'):][:400]
    assert "_isOwnPage(url)" in seg and 'url.startsWith("file://")' not in seg, "不能再放行一切 file://"
    assert 'url.startsWith("http://localhost") || url.startsWith("http://127.0.0.1")' in seg
    assert "if (!ok) { e.preventDefault(); }" in seg
    fn = _own_page_fn()
    assert 'path.join(__dirname, "..", "dist", "index.html")' in fn and "isDev ||" in fn
    assert "fileURLToPath" in fn and "split(/[?#]/)" in fn


@pytest.mark.skipif(not _node_ok(), reason="需要 node ≥22.6")
@pytest.mark.parametrize("plat", ["linux", "win32"])
def test_桌面端_导航守卫_真跑判定(tmp_path: Path, plat: str) -> None:
    fn = _own_page_fn()
    app = tmp_path / "app" / "electron"
    app.mkdir(parents=True)
    script = tmp_path / "g.cjs"
    script.write_text(
        "const path = require('path'); const { pathToFileURL } = require('url');\n"
        f"const __dirname_ = {json.dumps(str(app))};\n"
        f"const isMac = false; let isDev = false;\n"
        f"Object.defineProperty(process, 'platform', {{ value: {json.dumps(plat)} }});\n"
        + fn.replace("__dirname", "__dirname_") + "\n"
        "const page = pathToFileURL(path.join(__dirname_, '..', 'dist', 'index.html')).href;\n"
        "const drop = pathToFileURL(path.join(__dirname_, '..', '..', 'Desktop', '旅行 视频.mp4')).href;\n"
        "const out = [_isOwnPage(page), _isOwnPage(page + '?classic'), _isOwnPage(page + '#x'),\n"
        "  _isOwnPage(drop), _isOwnPage(page.replace('index.html', 'legal/notices.zh.md')),\n"
        "  _isOwnPage('https://evil.example/'), _isOwnPage('file:///etc/passwd'), _isOwnPage(''), _isOwnPage(null),\n"
        "  _isOwnPage(page.replace('index.html', 'INDEX.HTML'))];\n"
        "isDev = true; out.push(_isOwnPage(page));\n"
        "console.log(JSON.stringify(out));\n", encoding="utf-8")
    r = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr[-1500:]
    got = json.loads(r.stdout.strip().splitlines()[-1])
    assert got[:9] == [True, True, True, False, False, False, False, False, False]
    assert got[9] is (plat == "win32"), "Windows 文件名不分大小写；Linux 区分"
    assert got[10] is False, "开发时界面在 localhost，没有可放行的 file:// 页"


# ═══ ② 对话中枢拖放（10-1）═══════════════════════════════════════════════
@pytest.mark.skipif(not _node_ok(), reason="需要 node ≥22.6（原生跑 .ts）")
def test_拖放_认出文件夹_多个文件_老浏览器退回files_分批(tmp_path: Path) -> None:
    got = _run_node(tmp_path, {"chatDrop.ts": ""}, r'''
const F = (name, size) => ({ name, size });
const item = (f, dir) => ({ kind: "file", getAsFile: () => f, webkitGetAsEntry: () => (dir ? { isDirectory: true, name: dir } : { isDirectory: false, name: f.name }) });
const out = {};
let p = M.readDrop({ items: [item(F("a.mp4", 5)), item(null, "旅行照片"), { kind: "string" }, item(F("b.pdf", 3))] });
out.mixed = [p.files.map((f) => f.name), p.folders];
p = M.readDrop({ items: [{ kind: "file", getAsFile: () => F("c.png", 1) }] });          // 没有 webkitGetAsEntry
out.noEntry = p.files.map((f) => f.name);
p = M.readDrop({ items: [{ kind: "file", getAsFile: () => F("d.png", 1), webkitGetAsEntry: () => { throw new Error("x"); } }] });
out.entryThrows = p.files.map((f) => f.name);
p = M.readDrop({ files: [F("e.txt", 1), F("f.txt", 2)] });                              // 老浏览器：只有 files
out.old = p.files.map((f) => f.name);
out.nul = M.readDrop(null);
const MB = 1024 * 1024;
const o = { batchFiles: 3, batchBytes: 10 * MB, singleMax: 100 * MB, bigAt: 0, bigMax: 0 };
let pl = M.planUploads([F("1", 4 * MB), F("2", 4 * MB), F("3", 4 * MB), F("4", 1), F("5", 1), F("6", 1), F("7", 1), F("空", 0), F("大", 101 * MB)], o);
out.plan = [pl.batches.map((b) => b.map((f) => f.name)), pl.big.map((f) => f.name), pl.tooBig.map((f) => f.name), pl.empty.map((f) => f.name)];
pl = M.planUploads([F("v1", 70 * MB), F("v2", 3000 * MB), F("v3", 9000 * MB), F("s", 2 * MB)], { ...o, bigAt: 64 * MB, bigMax: 5000 * MB });
out.big = [pl.batches.map((b) => b.map((f) => f.name)), pl.big.map((f) => f.name), pl.tooBig.map((f) => f.name)];
pl = M.planUploads([F("one", 50 * MB)], { ...o, batchBytes: 10 * MB });                  // 单个超过批量上限：自己一批
out.solo = pl.batches.map((b) => b.map((f) => f.name));
out.size = [M.fmtSize(0), M.fmtSize(500), M.fmtSize(100 * MB), M.fmtSize(1.5 * 1024 * MB), M.fmtSize(2 * 1024 * MB), M.fmtSize(3 * 1024 ** 4)];
console.log(JSON.stringify(out));
''')
    assert got["mixed"] == [["a.mp4", "b.pdf"], ["旅行照片"]], "文件夹单列出来（提示），文件照收"
    assert got["noEntry"] == ["c.png"] and got["entryThrows"] == ["d.png"]
    assert got["old"] == ["e.txt", "f.txt"] and got["nul"] == {"files": [], "folders": []}
    assert got["plan"] == [[["1", "2"], ["3", "4", "5"], ["6", "7"]], [], ["大"], ["空"]], "每批 ≤3 个且 ≤10MB；空文件与超限的单列"
    assert got["big"] == [[["s"]], ["v1", "v2"], ["v3"]], "超过分片门槛的走分片；超过磁盘 / 配额上限的如实拒"
    assert got["solo"] == [["one"]]
    assert got["size"] == ["1 KB", "1 KB", "100 MB", "1.5 GB", "2 GB", "3 TB"]


def test_2_0对话中枢_整块对话区是放置区_两种状态同一处_同一条上传路() -> None:
    lc = _read("src/LiquidChat.tsx")
    assert re.search(r"import \{ (BigUploads, )?DropVeil, useChatAttach \} from \"\./chatAttach\";", lc)
    root = lc[lc.index("  return (\n    <div style={{ flex: 1, display: \"flex\", minHeight: 0, position: \"relative\" }}"):][:600]
    assert "{...dropBind}" in root and "<DropVeil show={dragging} dark={dark} />" in root, "根容器=放置区（欢迎页与对话中都在它里面）"
    assert lc.count("{inChat ? (") == 1 and lc.index("{...dropBind}") < lc.index("{inChat ? ("), "两种状态都在放置区里"
    assert "useChatAttach({" in lc and "addFiles: doUpload" in lc
    assert "onChange={(e) => { doUpload(e.target.files); e.target.value = \"\"; }}" in lc, "「+」选文件与拖放同一条 doUpload"
    assert "const UP_MAX_MB" not in lc and "api.upload(" not in lc, "上传逻辑只在 chatAttach 一处"


def test_拖放钩子_放置区先接管_必须同步读DataTransfer_文件夹提示不静默丢() -> None:
    ca = _read("src/chatAttach.tsx")
    assert '"data-qk-dropzone": "chat"' in ca
    for h in ("onDragEnter", "onDragOver", "onDrop"):
        seg = ca[ca.index(f"    {h}: "):][:260]
        assert "if (!hasFiles(e.dataTransfer)) return;" in seg and "e.preventDefault();" in seg, h
    drop = ca[ca.index("    onDrop: "):][:400]
    assert drop.index("readDrop(e.dataTransfer)") < drop.index("void addFiles("), "放下时同步读（事件过后读不到）"
    assert 'e.dataTransfer.dropEffect = "copy"' in ca
    assert "「{x}」是文件夹——对话框只收文件" in ca and "「{x}」是空文件，没有发送" in ca
    assert "演示模式暂不支持发文件，请登录后使用" in ca
    # 放置提示：白色平面卡 + 紫色虚线 + 像素图标；不做立体感（无投影）、无吉祥物
    veil = ca[ca.index("export function DropVeil"):]
    assert "dashed" in veil and "boxShadow" not in veil and "pointerEvents: \"none\"" in veil
    assert "prefers-reduced-motion" in veil


def test_粘贴_两种状态的输入框都接上_只在有文件时拦() -> None:
    lc = _read("src/LiquidChat.tsx")
    assert lc.count("onPaste={onPaste}") == 2, "欢迎页的 textarea 与对话中的 input 都要接"
    assert "<textarea value={q} onChange={(e) => setQ(e.target.value)} rows={2} onPaste={onPaste}" in lc
    assert "<input ref={convInput} value={q} onChange={(e) => setQ(e.target.value)} onPaste={onPaste}" in lc
    ca = _read("src/chatAttach.tsx")
    seg = ca[ca.index("  const onPaste = "):][:260]
    assert seg.index("if (!fs.length) return;") < seg.index("e.preventDefault();") < seg.index("void addFiles(fs);")


# ═══ ④ 大文件分片续传·前端（10-4）══════════════════════════════════════════
@pytest.mark.skipif(not _node_ok(), reason="需要 node ≥22.6（原生跑 .ts）")
def test_续传引擎_对话中枢读完的附件随结果带回_接着上次读完的也能拿(tmp_path: Path) -> None:
    got = _run_node(tmp_path, {"sha256.ts": "", "chunkUpload.ts": ""}, r'''
const data = new Uint8Array(40); for (let i = 0; i < 40; i++) data[i] = i;
const src = { name: "v.mp4", size: 40, lastModified: 1, kind: "web", read: async (o, l) => data.slice(o, o + l) };
let state = "receiving", polls = 0; const got = new Set();
const view = () => ({ id: "cu_1", size: 40, chunk_size: 16, n_chunks: 3, received_ranges: [...got].map((i) => [i, i]), received_bytes: 0,
  state, stage: state === "processing" ? (polls > 1 ? "read" : "verify") : "", progress: 40 });
const deps = { create: async () => view(),
  get: async () => { polls++; if (state === "processing" && polls > 2) state = "done"; return state === "done" ? { upload: view(), item: { name: "v.mp4", kind: "video" } } : { upload: view() }; },
  chunk: async (id, i) => { got.add(i); }, complete: async () => { state = "processing"; return { upload: view() }; }, sleep: async () => {} };
const phases = [];
const r = await M.uploadChunked(src, deps, { onProgress: (p) => phases.push(p.phase) });
const out = { item: r.item, state: r.upload.state, sawVerify: phases.includes("verify") };
// 上次已经读完（建上传直接回 done）：引擎直接返回 → 没有 item（界面再 GET 一次取）
const r2 = await M.uploadChunked(src, { ...deps, create: async () => ({ ...view(), state: "done" }) }, {});
out.doneNoItem = [r2.upload.state, r2.item === undefined];
console.log(JSON.stringify(out));
''')
    assert got["item"] == {"name": "v.mp4", "kind": "video"} and got["state"] == "done" and got["sawVerify"] is True
    assert got["doneNoItem"] == ["done", True]


def test_对话中枢大文件_网络层_协议同G1_逐片校验头_会话令牌() -> None:
    api = _read("src/api.ts")
    seg = api[api.index("export function chatUploadChunk("):api.index("export const chatUploads = {")]
    assert "/api/dashboard/chat-uploads/${encodeURIComponent(id)}/chunks/${index}" in seg
    assert 'xhr.setRequestHeader("Content-Type", "application/octet-stream")' in seg and '"X-Chunk-Sha256"' in seg
    assert 'xhr.setRequestHeader("X-Session-Token", _token)' in seg and 'fail(0, "", "AbortError")' in seg
    cu_ = api[api.index("export const chatUploads = {"):api.index("export const contentApi = {")]
    for k in ('"/api/dashboard/chat-uploads/limits"', '"/api/dashboard/chat-uploads", { method: "POST"', '/complete`, { method: "POST"',
              '{ method: "DELETE" }', "export function chatChunkDeps("):
        assert k in cu_, k
    up = _read("src/chunkUpload.ts")
    assert "item?: any" in up and "stage?: string;" in up


def test_对话中枢大文件_钩子_桌面直读_取消删服务端那次_离开停下_暂停可继续() -> None:
    ca = _read("src/chatAttach.tsx")
    assert "dk.files.fromDropped(f)" in ca and "desktopSource(dk, it)" in ca and "webSource(f)" in ca, "桌面端本机直读、网页按需切片读"
    assert "qkDesktop?.files?.forget?.(fid)" in ca, "用完放掉桌面端文件凭证"
    cancel = ca[ca.index("  const cancelBig = "):][:520]
    assert "ctrls.current.get(k)?.abort()" in cancel and "chatUploads.cancel(sid)" in cancel and "sids.current.get(k)" in cancel
    unmount = ca[ca.index("    return () => {\n      alive.current = false;"):][:400]
    assert "c.abort()" in unmount
    assert 'upd(k, { phase: "paused", err: t("网络中断，已暂停") })' in ca
    assert "void runBig(k, row.phase === \"paused\" ? (sids.current.get(k) || row.sid) : undefined)" in ca
    catch = ca[ca.index("      let why = String(e?.detail || \"\");"):][:700]
    assert "(st === 404 || st === 409) && sid" in catch and "v.upload.error" in catch, "并行片撞上服务端已标失败：取服务端写下的原因"
    add = ca[ca.index("  const addFiles = "):ca.index("  // 放置区：")]
    assert "await chatLimits()" in add and "bigMax: bigOn ?" in add
    assert "服务器现在最多能收 {z}" in add, "放不下就如实说现在最多能收多大，不假装收下"
    assert "uploading: busy > 0 || bigActive" in ca, "大文件还在传 / 读时不让发送（发了附件也不会跟着走）"
    # 大文件进度：像素格进度条 + 取消；暂停 / 出错可继续 / 重试；无投影
    rows = ca[ca.index("export function BigUploads"):]
    assert "PxBar" in rows and 't("取消")' in rows and 't("继续")' in rows and "boxShadow" not in rows
    lc = _read("src/LiquidChat.tsx")
    assert lc.count("<BigUploads list={bigs} onCancel={cancelBig} onResume={resumeBig} dark={dark} />") == 2, "欢迎页与对话中都看得见进度"


# ═══ ⑤ 旧版对话中枢 ChatHub 对齐（10-5）═══════════════════════════════════
def test_旧版对话中枢_同一个钩子_拖进窗口就武装成整块放置区_粘贴与大文件进度一样() -> None:
    ch = _read("src/ChatHub.tsx")
    assert 'import { BigUploads, DropVeil, useChatAttach } from "./chatAttach";' in ch
    assert "useChatAttach({\n    demo, arm: true, conv: () => activeId || inflightId.current || undefined," in ch
    assert "api.upload(" not in ch and "setDragOver" not in ch and "dragOver" not in ch, "上传与拖放只在钩子一处"
    root = ch[ch.index("  return (\n    <div style={{ position: \"absolute\", inset: 0"):][:900]
    assert 'pointerEvents: armed ? "auto" : "none" }} {...dropBind}>' in root and "<DropVeil show={dragging} dark />" in root
    assert "onPaste={onPaste}" in ch and "e.clipboardData?.files" not in ch
    assert "<BigUploads list={bigs} onCancel={cancelBig} onResume={resumeBig} dark />" in ch
    assert "{smallBusy && (" in ch, "小文件那批的转圈只给小文件；大文件有自己的进度行"
    assert "onChange={(e) => { void doUpload(e.target.files); e.target.value = \"\"; }}" in ch
    ca = _read("src/chatAttach.tsx")
    arm = ca[ca.index("    if (!o.arm) return;"):][:900]
    for ev in ("dragenter", "dragover", "drop", "dragend"):
        assert f'window.addEventListener("{ev}"' in arm and f'window.removeEventListener("{ev}"' in arm, ev
    assert "if (!hasFiles(e.dataTransfer)) return;" in arm, "只有带文件的拖动才武装（拖文字不影响沉浸首页）"


def test_老面板铁律_拖放改动没碰ModuleDetail与LiquidModules() -> None:
    # 合主线后改写：原来比对基线 2be627ac 的 git diff——别的批合进来正常改老面板就误报。真正的承诺＝拖放 / 粘贴 / 大文件逻辑
    # 只在共用钩子里，老面板（真身与拷贝）不引用它们。
    for name in ("ModuleDetail.tsx", "LiquidModules.tsx"):
        src = (ROOT / "frontend/src" / name).read_text(encoding="utf-8")
        for hook in ("chatDrop", "chatAttach", "dropGuard", "chunkUpload"):
            assert hook not in src, (name, hook)
