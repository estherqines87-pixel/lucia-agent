"""第 5 轮对抗审计的整改回归锁——**全部是行为锁**。

前四轮反复出现「断言匹配到注释/docstring 而不是真正执行的代码」（栽了四次），第 5 轮又点出
两个红的锁其实只是源码字符串切片。所以这一批一律：真调函数、真造输入、看真返回值/真副作用；
需要看代码结构时用 ast 只取真正执行的符号。

覆盖 4 个红 + 关键黄：
  RED1 上线闸③ 的 kind 口径（只认 file → 向导/音视频建的库永久上不了线）
  RED2 queued 终态无人负责（优雅停机取消任务 → 台账永远 queued）
  RED3 转写整段进内存（客户机 900MB 下 3 小时素材必被杀）
  RED4 更新链路送不到编排改动（新增卷/环境变量的修复静默落空）
"""
from __future__ import annotations

import ast
import contextlib
import inspect
import json
import os
import re
import textwrap

from poc_pharma.shared import kb_readiness as kr  # asyncio_mode=auto，async 测试无需标记


# ── 一个会**真的按谓词过滤**的假连接：把代码即将发给数据库的 kind 条件解释一遍 ──
def _kind_pred(sql: str):
    """从 SQL 里取出 kind 谓词，返回一个 (kind)->bool 的判定函数。看不懂就当全放行。"""
    m = re.search(r"COALESCE\(kind,'file'\)\s*NOT IN\s*\(([^)]*)\)", sql)
    if m:
        bad = {x.strip().strip("'") for x in m.group(1).split(",")}
        return lambda k: (k or "file") not in bad
    m = re.search(r"COALESCE\(kind,'file'\)\s*=\s*'([^']*)'", sql)
    if m:
        want = m.group(1)
        return lambda k: (k or "file") == want
    return lambda k: True


class _KbConn:
    """按 (kind, chat_id) 行表回答 COUNT(*)——真解释谓词，不是靠字符串断言蒙混。"""

    def __init__(self, rows):
        self.rows = rows

    async def fetchval(self, sql, *a):
        if "created_at >" in sql:                 # 「自测之后又传了新资料」那条
            pred = _kind_pred(sql)
            scope = a[1] if len(a) > 1 else None
            return sum(1 for r in self.rows
                       if r.get("new") and pred(r["kind"])
                       and (scope is None or r["chat_id"] == scope))
        pred = _kind_pred(sql)
        scope = a[0] if a else None
        return sum(1 for r in self.rows
                   if pred(r["kind"]) and (scope is None or r["chat_id"] == scope))


def _patch_conn(monkeypatch, rows):
    @contextlib.asynccontextmanager
    async def _gc(*a, **k):
        yield _KbConn(rows)
    monkeypatch.setattr("poc_pharma.db.db_client.get_connection", _gc)


# ── RED1：闸③ 的「人传的资料」口径 ──────────────────────────────────────────
async def test_wizard_built_library_can_pass_the_gate(monkeypatch) -> None:
    """用「建库向导」建的库（kind='wizard'）必须能过闸——而向导正是系统自己推荐的建库方式。

    只认 kind='file' 时：n_src=0 且实例别处有一条 file → 恒返回「测的不是当前知识库」，
    重跑自测改变不了 kind = **永远上不了线**。
    """
    rows = ([{"kind": "wizard", "chat_id": "internal"}] * 10
            + [{"kind": "file", "chat_id": "oc_别的群"}])
    _patch_conn(monkeypatch, rows)
    r = await kr._is_stale({"n": 40, "at": "2026-07-25T00:00:00+00:00", "scope": "internal"})
    assert r == "", f"向导建的库被判死：{r}"


async def test_media_built_library_can_pass_the_gate(monkeypatch) -> None:
    """只用音视频建的库（kind='media'）同理——这正是「多大的视频都能传」那个功能的目标场景。"""
    rows = ([{"kind": "media", "chat_id": "internal"}] * 6
            + [{"kind": "file", "chat_id": "kbtest"}])
    _patch_conn(monkeypatch, rows)
    r = await kr._is_stale({"n": 20, "at": "2026-07-25T00:00:00+00:00", "scope": "internal"})
    assert r == "", f"音视频建的库被判死：{r}"


async def test_ai_deposits_do_not_expire_the_selftest(monkeypatch) -> None:
    """AI 自己沉淀的件（深研/经验）不算"老板又传了新资料"——否则每沉淀一次就要重跑自测，老板被卡进死循环。"""
    rows = [{"kind": "file", "chat_id": "internal"} for _ in range(5)]
    rows += [{"kind": "research", "chat_id": "internal", "new": True},
             {"kind": "experience", "chat_id": "internal", "new": True}]
    _patch_conn(monkeypatch, rows)
    r = await kr._is_stale({"n": 20, "at": "2026-07-25T00:00:00+00:00", "scope": "internal"})
    assert r == "", f"AI 沉淀件把自测判过期了：{r}"


async def test_new_human_material_does_expire_the_selftest(monkeypatch) -> None:
    """反过来：老板自测完又用向导灌了一批 / 传了培训视频，闸③ **必须**判过期。只保留 kind='file' 的写法会让这两种新资料静默溜
    过去，上线的是一个从没测过的库。"""
    rows = [{"kind": "file", "chat_id": "internal"} for _ in range(5)]
    rows += [{"kind": "wizard", "chat_id": "internal", "new": True},
             {"kind": "media", "chat_id": "internal", "new": True}]
    _patch_conn(monkeypatch, rows)
    r = await kr._is_stale({"n": 20, "at": "2026-07-20T00:00:00+00:00", "scope": "internal"})
    assert "又传了" in r, f"新传的资料没让自测过期：{r!r}"


async def test_question_floor_leaves_headroom(monkeypatch) -> None:
    """下限不能等于"理论最大出题量"（每篇最多 4 题）——那样任何一篇少出一道就永远补不上，而提示写的是"重新跑一次"，重跑变不出
    更多题。"""
    from poc_pharma.shared import kb_self_test
    per = int(getattr(kb_self_test, "_PER_SOURCE", 4))
    for n_src in (3, 4, 5):
        rows = [{"kind": "file", "chat_id": "internal"} for _ in range(n_src)]
        _patch_conn(monkeypatch, rows)
        top = n_src * per                      # 这个库理论上最多能出这么多题
        r = await kr._is_stale({"n": top - 1, "at": "2026-07-25T00:00:00+00:00",
                                "scope": "internal"})
        assert r == "", f"{n_src} 篇资料出了 {top - 1} 题就被拦死（零余量）：{r}"


# ── RED2：queued 的终态必须有人负责 ─────────────────────────────────────────
class _FakeRedis:
    def __init__(self):
        self.h: dict = {}
        self.lists: dict = {}

    async def hset(self, k, f, v):
        self.h.setdefault(k, {})[f] = v

    async def hget(self, k, f):
        return self.h.get(k, {}).get(f)

    async def hdel(self, k, f):
        self.h.get(k, {}).pop(f, None)

    async def hgetall(self, k):
        return dict(self.h.get(k, {}))

    async def lpush(self, k, v):
        self.lists.setdefault(k, []).insert(0, v)

    async def ltrim(self, k, a, b):
        pass

    async def expire(self, k, t):
        pass


async def test_cancelled_transcribe_leaves_a_recoverable_marker(monkeypatch) -> None:
    """优雅停机（重建/重启/升级每次都走）会 cancel 后台任务，而 CancelledError **不是**Exception 的子类——所有 except
    Exception 都接不住。收尾必须把标记打成 dead 且**不删**，否则台账那行永远 queued、上线闸① 永久红，而界面上那一行连
    按钮都没有。"""
    import asyncio

    from poc_pharma.shared import kb_media
    fake = _FakeRedis()

    async def _get_redis():
        return fake
    monkeypatch.setattr("poc_pharma.shared.webauth._get_redis", _get_redis)
    monkeypatch.setattr(kb_media, "_spill", lambda raw: "/tmp/kbm_q_fake")

    started = asyncio.Event()

    async def _never(*a, **k):
        started.set()
        await asyncio.sleep(3600)
    monkeypatch.setattr(kb_media, "media_to_text_path", _never)

    t = asyncio.ensure_future(
        kb_media.transcribe_and_ingest("internal", "培训.mp4", b"x"))
    await asyncio.wait_for(started.wait(), timeout=5)
    t.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await t

    key = kb_media._PENDING_KEY
    assert "internal|培训.mp4" in fake.h.get(key, {}), "标记被删了 → 再没人能补上失败回执"
    assert json.loads(fake.h[key]["internal|培训.mp4"]).get("dead") is True

    # 同一代进程里 sweep 就能把它翻成诚实失败（不必等到下次重启）
    assert await kb_media.sweep_orphans() == 1
    rows = [json.loads(x) for x in fake.lists.get("kb:media:results:internal", [])]
    assert rows and rows[0]["ok"] is False


def test_orphan_sweep_runs_on_the_pages_the_boss_actually_opens() -> None:
    """孤儿清点原来只在"再传一个音视频"时懒触发 → 重启后不传新文件就永远没人清点。必须挂在 main 的定时循环 + 老板真会打开的资
    料列表上（ast 只看真正执行的调用）。"""
    import poc_pharma.dashboard_api as api
    import poc_pharma.main as m

    def _calls(fn):
        tree = ast.parse(textwrap.dedent(inspect.getsource(fn)))
        return {n.func.attr for n in ast.walk(tree)
                if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)}

    assert "sweep_orphans" in _calls(api.kb_files), "老板打开资料列表时不清点孤儿"
    # 这一行原来是裸 substring —— `inspect.getsource` 含注释，后人「删调用留注释」它照样绿。改成 ast 只看真正执行的调用（与
    # 上一行同口径）。
    assert "sweep_orphans" in _calls(m.lifespan), "后台循环里没有孤儿清点"


def test_queued_rows_have_an_escape_hatch_in_ui() -> None:
    """界面上 queued 行原来一个按钮都没有——后台若中断，老板无处可点。"""
    src = (os.path.dirname(__file__) + "/../../../frontend/src/ModuleDetail.tsx")
    txt = open(os.path.abspath(src), encoding="utf-8").read()
    # 原来是 `txt.index("资料处理情况")` 再取后 3000 字符——文件里别处一出现同样的字（比如新加的提示文案注释）就定位到错的地
    # 方。改成锚定**渲染出口的那个条件表达式本身**，并要求它同一行/相邻行里既管 failed 也管 queued。
    i = txt.index('{(f.status === "failed" || f.status === "queued") && (')
    block = txt[i:i + 700]
    assert "重传这份" in block and "ignoreFile" in block, "queued 行仍然没有出口"


async def test_booking_failure_fails_closed_not_silent(monkeypatch) -> None:
    """末尾那次 queued 记账去掉之后，spawn 前这一次成了唯一记账——它失败就意味着这份文件在台账里彻底不存在、闸① 判「全部处理完」
    放行。故障方向从"卡死"翻成"静默消失"，同样违反铁律①。必须 fail-closed：记不上账就不启动转写，当场判失败并告诉老板。"""
    import poc_pharma.dashboard_api as api
    tree = ast.parse(textwrap.dedent(inspect.getsource(api.kb_upload)))
    # 找到 `if not _booked:` 这个真实分支，并确认它里面既不 spawn 也确实往 failed 里塞
    found = False
    for node in ast.walk(tree):
        if isinstance(node, ast.If) and isinstance(node.test, ast.UnaryOp) \
                and isinstance(node.test.op, ast.Not) \
                and isinstance(node.test.operand, ast.Name) \
                and node.test.operand.id == "_booked":
            body = ast.dump(ast.Module(body=node.body, type_ignores=[]))
            assert "spawn" not in body, "记账失败还照样启动转写 → 台账里没有这份文件"
            assert "failed" in body, "记账失败没有告诉老板"
            found = True
    assert found, "记账失败没有 fail-closed 分支"


# ── RED3：转写内存必须与时长解耦 ────────────────────────────────────────────
def test_transcription_is_segmented_not_whole_file(monkeypatch) -> None:
    """whisper 会把整条波形物化进内存（≈时长×3 倍字节）。客户机 main 只有几百 MB 额度，2 小时素材就贴着上限、3 小时直接被系统
    杀掉。必须切段逐段转，峰值只取决于段长。"""
    from poc_pharma.shared import asr
    seen: dict = {"parts": [], "whole": 0}
    made = ["/tmp/seg/p_00000.wav", "/tmp/seg/p_00001.wav", "/tmp/seg/p_00002.wav"]

    monkeypatch.setattr(asr, "_ffmpeg_segment", lambda p, s: ("/tmp/seg", list(made)))
    monkeypatch.setattr(asr, "_rmtree", lambda d: None)
    monkeypatch.setattr(asr, "_ffmpeg_to_wav16k_path",
                        lambda p: seen.__setitem__("whole", seen["whole"] + 1) or "/tmp/w.wav")
    monkeypatch.setattr(asr, "_run_whisper",
                        lambda p: (seen["parts"].append(p), f"[{os.path.basename(p)}]")[1])
    monkeypatch.setattr(asr.os, "remove", lambda p: None)

    out = asr._transcribe_path_blocking("/tmp/big.mp4")
    assert seen["parts"] == made, "没有逐段转写"
    assert seen["whole"] == 0, "还是把整个文件转成一个大 wav 了"
    # 段与段之间**必须有分隔符**。原来是 `"".join`，两侧又都 strip 过，实测把上一段末词和下一段首词粘成不存在的词（`lazy
    # dogThe quick`），甚至把 6 和 16 粘成 616——含价格/剂量/编号的资料里，造数是最危险的一种。
    assert out == "[p_00000.wav]\n[p_00001.wav]\n[p_00002.wav]", "段与段被粘在一起了"
    for a, b in zip(out.split("\n"), out.split("\n")[1:]):
        assert a and b, "分隔后出现空段"


def test_cut_points_snap_to_silence() -> None:
    """切点要挪到**没人说话的地方**——固定时间硬切会把词从中间切断。附近没有静音时退回固定点（宁可有个接缝，也不能不切导致内存
    打爆）。"""
    from poc_pharma.shared import asr
    # 目标点 600/1200；静音中点 590（在 ±25% 容差内）与 1400（超出容差）
    cuts = asr._cut_points(1800.0, 600, [590.0, 1400.0])
    assert cuts and abs(cuts[0] - 590.0) < 0.01, "没有吸附到附近的静音"
    assert abs(cuts[1] - 1190.0) < 0.01, "容差外的静音不该被吸附"
    # 切点会一路排到大上界（超出真实长度的 ffmpeg 直接忽略）——这是 RED① 的修法，
    # 所以"短文件不切"这条不再由切点表体现，而由 ffmpeg 自己忽略多余切点保证。
    assert len(cuts) > 2 and cuts[-1] >= 3600, "切点没有排到探测时长之外"
    assert asr._cut_points(300.0, 0, []) == [], "段长为 0（不分段）时不该有切点"


def test_segment_dir_cleaned_on_failure(monkeypatch) -> None:
    """切段失败时临时目录必须自己收——实测一次泄漏 262MB，而且这些前缀以前不在任何清扫器的白名单里，暂存盘又改成了持久卷 = 永
    久累积。"""
    import subprocess as sp

    from poc_pharma.shared import asr
    made: list = []
    real_mkdtemp = asr.tempfile.mkdtemp

    def _mk(*a, **k):
        d = real_mkdtemp(*a, **k)
        made.append(d)
        return d
    monkeypatch.setattr(asr.tempfile, "mkdtemp", _mk)
    monkeypatch.setattr(asr, "_probe_duration", lambda p: 1800.0)
    monkeypatch.setattr(asr, "_silence_midpoints", lambda p: [])

    def _boom(*a, **k):
        raise sp.TimeoutExpired("ffmpeg", 1)
    monkeypatch.setattr(asr.subprocess, "run", _boom)
    try:
        asr._ffmpeg_segment("/tmp/x.mp4", 600)
    except Exception:  # noqa: BLE001 期望它抛出来（调用方会回退整段）
        pass
    assert made and not os.path.exists(made[0]), "切段失败后临时目录留在盘上没人收"


def test_sweep_really_deletes_transcription_leftovers(monkeypatch, tmp_path) -> None:
    """清扫必须**真的删掉**转写链路留下的东西（asr_seg_ 目录一次 262MB），否则它们在持久卷上永久累积。

    第7轮审计点名：这条锁原来只比对源码里的字符串常量，从头到尾没调用过 sweep_spill——
    把判据改成永不成立它照样绿。改成真建文件、真调、真看谁没了（这个坑今天第七次）。"""
    import os as _os
    import time as _t

    from poc_pharma.shared import kb_media
    monkeypatch.setattr(kb_media, "_spill_dir", lambda: str(tmp_path))
    old = _t.time() - 10 * 86400
    made = {}
    for name in ("kbm_q_a", "kbm_up_b", "asr_src_c", "asr_wav_d", "vid_src_e", "别人的文件.txt"):
        f = tmp_path / name
        f.write_bytes(b"x")
        _os.utime(f, (old, old))
        made[name] = f
    seg = tmp_path / "asr_seg_xyz"          # 目录形态（一次能占几百 MB）
    seg.mkdir()
    (seg / "p_00000.wav").write_bytes(b"y")
    _os.utime(seg, (old, old))

    n = kb_media.sweep_spill(max_age_sec=3600)
    assert n >= 6, f"只清掉了 {n} 个，转写残留没被认出来"
    for name in ("kbm_q_a", "kbm_up_b", "asr_src_c", "asr_wav_d", "vid_src_e"):
        assert not made[name].exists(), f"{name} 没被清掉"
    assert not seg.exists(), "asr_seg_ 目录没被清掉（一次就是几百 MB）"
    assert made["别人的文件.txt"].exists(), "把不属于我们的文件也删了"


def test_sweep_never_deletes_a_file_still_in_the_queue(monkeypatch, tmp_path) -> None:
    """RED② 的孪生兄弟：清扫原来纯按年龄删，跟队列深度毫无关系——串行队列 + 一次可传100 份，排在后面的等超过 24 小时就被自己删
    掉，轮到它时只拿到「文件不存在」。**被接收的文件又没了**。唯一可靠的判据是：没有任何 pending 标记指向它。"""
    import os as _os
    import time as _t

    from poc_pharma.shared import kb_media
    monkeypatch.setattr(kb_media, "_spill_dir", lambda: str(tmp_path))
    old = _t.time() - 30 * 86400
    queued = tmp_path / "kbm_up_还在排队"
    orphan = tmp_path / "kbm_up_没人要"
    for f in (queued, orphan):
        f.write_bytes(b"boss video")
        _os.utime(f, (old, old))

    n = kb_media.sweep_spill(max_age_sec=3600, keep={str(queued.resolve())})
    assert queued.exists(), "还挂在队列里的文件被清掉了"
    assert not orphan.exists(), "真正的孤儿没被清掉"
    assert n == 1


async def test_sweep_safe_skips_when_it_cannot_ask(monkeypatch) -> None:
    """问不出保护名单时（Redis 连不上）宁可这一轮不清，也不能盲删。"""
    from poc_pharma.shared import kb_media
    called: list = []
    monkeypatch.setattr(kb_media, "sweep_spill", lambda *a, **k: called.append(1) or 0)

    async def _boom():
        raise RuntimeError("redis down")
    monkeypatch.setattr("poc_pharma.shared.webauth._get_redis", _boom)
    assert await kb_media.sweep_spill_safe() == 0
    assert not called, "问不出保护名单还照样去删"


def test_no_segment_exceeds_the_cap(tmp_path) -> None:
    """RED①：段长必须有**硬顶**，而不是靠"切点算对了"。

    上一轮把切段改成按探测时长排切点，而 ffmpeg 会把最后一个切点之后的**全部内容**
    塞进一个段——探测报少（拼接 mp3 / VBR 无 Xing 头都会）就切出几十倍段长，
    900m 容器解码时直接被杀。而 2329 条测试里没有一条验证过切出来的段有多长，
    所以这个红是从测试的正面缺口溜过去的。这里按**文件大小**精确复核（不依赖任何探测）。"""
    import wave

    from poc_pharma.shared import asr
    d = str(tmp_path)

    def _mkwav(path: str, secs: int) -> None:
        with wave.open(path, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(16000)
            w.writeframes(b"\0" * (secs * asr._WAV16K_BPS))

    parts = []
    for i, secs in enumerate((120, 120, 900)):        # 第三段是"巨段"
        f = os.path.join(d, f"p_{i:05d}.wav")
        _mkwav(f, secs)
        parts.append(f)
    out = asr._enforce_max_len(d, parts, 120)
    for p0 in out:
        n = asr._wav_seconds(p0)
        assert n <= 120 * 1.5 + 0.5, f"切出了 {n:.0f} 秒的段（上限 120 秒）——内存会被打爆"
    assert sum(asr._wav_seconds(p0) for p0 in out) > 1100, "复核时把内容弄丢了"


def test_empty_tail_segment_dropped(tmp_path) -> None:
    """切点排过头会产生一个 0 秒尾段——不能拿去喂转写（whisper 在空段上会编字）。"""
    from poc_pharma.shared import asr
    d = str(tmp_path)
    good = os.path.join(d, "p_00000.wav")
    empty = os.path.join(d, "p_00001.wav")
    with open(good, "wb") as fh:
        fh.write(b"\0" * (44 + 60 * asr._WAV16K_BPS))
    with open(empty, "wb") as fh:
        fh.write(b"\0" * 44)   # 只有头、零采样
    assert asr._enforce_max_len(d, [good, empty], 120) == [good]


def test_cut_points_do_not_depend_on_probed_duration() -> None:
    """RED①根因：切点表只排到 ffprobe 报的时长 → 报少了尾段就是几十倍段长。必须一路排到很大的上界（超出真实长度的切点 ffmpeg
    直接忽略）。"""
    from poc_pharma.shared import asr
    cuts = asr._cut_points(150.0, 120, [])       # 探测只报 150 秒
    assert cuts[-1] >= 3600, "切点仍然只排到探测时长，尾段会失控"
    assert all(abs(b - a - 120) < 1e-6 for a, b in zip(cuts, cuts[1:])), "切点间隔不是段长"


def test_memory_probe_distinguishes_unknown_from_exhausted(monkeypatch) -> None:
    """RED②：「读不出限额」和「内存真的耗尽」原来共用返回值 0，而调用方把 0 当成"读不出 → 用宽松默认" → **最缺内存的那一刻反
    而选最激进的档**。两者必须分开。"""
    from poc_pharma.shared import asr
    monkeypatch.delenv("ASR_SEGMENT_SEC", raising=False)
    monkeypatch.delenv("WHISPER_MODEL_SIZE", raising=False)

    monkeypatch.setattr(asr, "_mem_headroom_mb", lambda: -1)      # 不知道
    # 换代：回落档默认 large-v3-turbo（镜像内烤好）；不知道限额时按默认档（不是降级档）
    assert asr.segment_seconds() == 600 and "turbo" in asr.model_size()

    monkeypatch.setattr(asr, "_mem_headroom_mb", lambda: 0)       # 真的没了
    assert asr.segment_seconds() <= 120, "零余量时反而选了宽松段长"
    assert asr.model_size() == "tiny", "零余量时反而选了大模型"


def test_page_cache_does_not_count_as_used(monkeypatch, tmp_path) -> None:
    """口径：`memory.current` 含**可回收的页缓存**——上传时边收边写盘会把它顶起来，紧接着转写就据此把模型降成最小档（实测门槛
    低到 200MB）。只能数不可回收的部分。"""
    from poc_pharma.shared import asr
    stat = tmp_path / "memory.stat"
    stat.write_text("anon 104857600\nfile 0\nkernel 20971520\nkernel_stack 5242880\n"
                    "slab 16777216\nslab_reclaimable 16777216\nsock 1048576\nshmem 0\n")
    real = asr._stat_bytes

    monkeypatch.setattr(asr, "_read_int",
                        lambda p: 1000 * 1024 * 1024 if p.endswith("memory.max") else -1)
    monkeypatch.setattr(asr, "_stat_bytes",
                        lambda p, k: real(str(stat), k) if "memory.stat" in p else -1)
    free = asr._mem_headroom_mb()
    # 诚实口径：anon(100) + kernel(20) + shmem(0) − 可回收 slab(16) = 104MB 占用
    # 重复计数的话会算成 100+20+5+16+1 = 142MB
    assert 700 < free < 730, f"求和口径不对（余量算成 {free}MB）"


def test_explicit_model_choice_is_not_reported_as_degraded(monkeypatch) -> None:
    """运维显式配了小模型是有意为之，不该拿"系统降级了"去吓老板。"""
    from poc_pharma.shared import asr
    monkeypatch.setattr(asr, "_ACTIVE_MODEL", "tiny")
    monkeypatch.setenv("WHISPER_MODEL_SIZE", "tiny")
    assert asr.degraded_note() == "", "显式指定的档位被当成降级报出去了"
    monkeypatch.delenv("WHISPER_MODEL_SIZE", raising=False)
    assert asr.degraded_note(), "真降级了反而不报"


async def test_no_speech_video_not_labelled_degraded(monkeypatch) -> None:
    """降档提示原来加在"有没有转出东西"之前——一个没有语音、只靠画面文字入库的视频也会被说成"用轻量语音模型转的"，与事实不符。"""
    from poc_pharma.shared import asr, kb_media, video_ingest
    monkeypatch.setattr(asr, "_ACTIVE_MODEL", "tiny")
    monkeypatch.delenv("WHISPER_MODEL_SIZE", raising=False)
    monkeypatch.setattr(video_ingest, "_probe_duration", lambda p: 30.0)

    async def _ev(path, max_frames=24, **_k):
        return [b"f1"], "", []                      # 有画面、无语音
    monkeypatch.setattr(video_ingest, "extract_video_path", _ev)
    monkeypatch.setattr("poc_pharma.shared.ocr.ocr_image_bytes", lambda b: "屏上的字")
    open("/tmp/_r8_novoice.mp4", "wb").write(b"x")
    text, notes = await kb_media.media_to_text_path("无声.mp4", "/tmp/_r8_novoice.mp4")
    assert "屏上的字" in text
    assert not any("轻量" in n for n in notes), "没有语音却被说成用轻量方式转写的"   # 文案去「模型」二字后同步


def test_whisper_uses_vad(monkeypatch) -> None:
    """不开 VAD 时 whisper 会在纯静音段上编出不存在的文字（实测 " You You You You"），分段之后静音段变多，这些幻觉串会原样进
    知识库成为可检索的切片。"""
    from poc_pharma.shared import asr
    seen: dict = {}

    class _M:
        def transcribe(self, path, **kw):
            seen.update(kw)
            return ([], None)
    monkeypatch.setattr(asr, "_get_model", lambda: _M())
    monkeypatch.setattr(asr, "active_device", lambda: "cpu")
    monkeypatch.setattr(asr, "_decode_16k", lambda p: [0.0])   # 先经媒体解码助手解成波形（这里不真解）
    asr._run_whisper("/tmp/x.wav")
    assert seen.get("vad_filter") is True, "转写没开静音过滤 → 会在静音段编字"


def test_transcription_falls_back_when_segmenting_fails(monkeypatch) -> None:
    """切不出段（ffmpeg 太老等）绝不能让这份资料转写不了——回退整段路径。"""
    from poc_pharma.shared import asr
    monkeypatch.setattr(asr, "_ffmpeg_segment", lambda p, s: ("/tmp/seg", []))
    monkeypatch.setattr(asr, "_rmtree", lambda d: None)
    monkeypatch.setattr(asr, "_ffmpeg_to_wav16k_path", lambda p: "/tmp/w.wav")
    monkeypatch.setattr(asr, "_run_whisper", lambda p: "整段结果")
    monkeypatch.setattr(asr.os, "remove", lambda p: None)
    assert asr._transcribe_path_blocking("/tmp/big.mp4") == "整段结果"


def test_bytes_entry_shares_the_segmented_path(monkeypatch) -> None:
    """飞书语音 / 视频抽音轨走的是 bytes 入口——内存纪律不能只有 Dashboard 上传那条有。"""
    from poc_pharma.shared import asr
    tree = ast.parse(textwrap.dedent(inspect.getsource(asr._transcribe_blocking)))
    calls = {n.func.id for n in ast.walk(tree)
             if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
    assert "_transcribe_path_blocking" in calls, "bytes 入口没有走同一条分段链路"


# ── RED4：编排改动必须能随更新送达 ──────────────────────────────────────────
def test_version_carries_its_own_compose_requirements() -> None:
    """更新只换镜像、从不下发编排文件 → 「新增卷/新增环境变量」这类修复静默落空。版本必须自带编排要求，且必须是合法 YAML。"""
    from poc_pharma.shared import deploy_requirements as dr
    y = dr.compose_override()
    assert y.strip(), "本版没有携带任何编排要求"
    try:
        import yaml
        doc = yaml.safe_load(y)
    except ImportError:                       # 没装 yaml 就退回结构性检查
        assert "services:" in y and "main:" in y
        return
    assert "main" in doc.get("services", {}), "覆盖片段里没有 main 服务"
    vols = doc["services"]["main"].get("volumes") or []
    assert any("/var/spool/qk" in str(v) for v in vols), "覆盖片段没有把暂存盘挂进去"


def test_code_works_without_any_compose_change(monkeypatch) -> None:
    """最要紧的一条：**代码本身不能依赖 compose**。存量客户升级后没有新卷、没有新环境变量，暂存也必须落在真磁盘（镜像里预建的
    目录），否则这批修复对他们一个字都不生效。"""
    from poc_pharma.shared import kb_media
    monkeypatch.delenv("KB_MEDIA_SPILL_DIR", raising=False)
    kb_media._WRITABLE_CACHE.clear()
    seen: list = []

    def _w(d):
        seen.append(d)
        return d == "/var/spool/qk"           # 只有镜像里那个目录可写
    monkeypatch.setattr(kb_media, "_writable", _w)
    assert kb_media._spill_dir() == "/var/spool/qk"
    assert "/var/spool/qk" in seen


def test_tempdir_is_pinned_to_real_disk(monkeypatch) -> None:
    """上传框架在端点第一行代码跑起来之前就把整个请求体落到默认临时目录了——
    那个目录若是内存盘，"自动收紧上限"根本来不及执行。必须开机就钉到真磁盘。"""
    import tempfile

    from poc_pharma.shared import kb_media
    old = tempfile.tempdir
    try:
        monkeypatch.setattr(kb_media, "_spill_dir", lambda: "/var/spool/qk")
        monkeypatch.setattr(kb_media, "_writable", lambda d: True)
        monkeypatch.setattr(kb_media, "spill_is_ram_disk", lambda: False)
        assert kb_media.install_tempdir() == "/var/spool/qk"
        # 内存盘 → 绝不钉过去（钉过去等于把请求体往内存里写）
        tempfile.tempdir = old
        monkeypatch.setattr(kb_media, "spill_is_ram_disk", lambda: True)
        kb_media.install_tempdir()
        assert tempfile.tempdir == old
    finally:
        tempfile.tempdir = old


def test_startup_pins_tempdir() -> None:
    """真接上了才算数（ast 只看执行的调用，不看注释——这条 docstring 以前和实现是反的）。"""
    import poc_pharma.main as m
    tree = ast.parse(textwrap.dedent(inspect.getsource(m.lifespan)))
    calls = {n.func.attr for n in ast.walk(tree)
             if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)}
    assert "install_tempdir" in calls, "启动时没有把临时目录钉到真磁盘"


# ── 其余黄 ─────────────────────────────────────────────────────────────────
async def test_feishu_uploads_are_visible_to_the_boss(monkeypatch) -> None:
    """飞书那条入口不知道企业 ID → 台账行 enterprise_id=NULL，而老板的列表按他真实 eid 查→ 行进了库也没人看得见，闸① 对飞书上
    传依然全盲。写入与查询必须同口径。"""
    from poc_pharma.shared import kb_intake_status as kis

    async def _own():
        return 7
    monkeypatch.setattr("poc_pharma.shared.tenant.own_eid", _own)
    assert await kis._eid(None) == 7, "没给 eid 时没有补成本实例的企业"
    assert await kis._eid(3) == 3, "给了 eid 反而被改掉了"


async def test_rescan_never_skips_a_material(monkeypatch) -> None:
    """游标版把"扫成了几个"当成"连续扫完了前几个"，而并发是乱序完成的 → 中间超时的那份这一轮直接被跳过。改成记已扫过的名字：
    没扫成的下次还轮到它。"""
    from poc_pharma.shared import redline_intake as ri
    fake = _FakeRedis()
    fake.sets: dict = {}

    async def _smembers(k):
        return set(fake.sets.get(k, set()))

    async def _sadd(k, *v):
        fake.sets.setdefault(k, set()).update(v)

    async def _delete(k):
        fake.sets.pop(k, None)
    fake.smembers, fake.sadd, fake.delete = _smembers, _sadd, _delete
    fake.h[ri._mkey(None)] = {f"m{i}": f"正文{i}" for i in range(3)}

    async def _redis():
        return fake
    monkeypatch.setattr(ri, "_redis", _redis)

    async def _propose(body, client, source=""):
        if source == "m1":                     # 中间这份每次都失败
            raise RuntimeError("timeout")
        return {"sure": [], "unsure": []}
    monkeypatch.setattr(ri, "propose", _propose)

    await ri.rescan(None, client=object())
    done = fake.sets.get(ri._mkey(None) + ":scanned", set())
    assert "m1" not in done, "扫失败的那份被记成已扫 → 下一轮会被跳过"
    assert {"m0", "m2"} <= done


async def test_launch_gates_surface_degradation(monkeypatch) -> None:
    """暂存盘退回内存盘、上限自动收紧——这件事此前对老板完全不可见（体检函数零调用方）。它是提示不是闸：不拦上线，但必须说出来。"""
    from poc_pharma.shared import go_live, kb_media
    monkeypatch.setattr(kb_media, "spill_health",
                        lambda: {"dir": "/tmp/x", "writable": True, "ram_disk": True,
                                 "free_gb": 100, "configured": ""})
    g = await go_live.launch_gates(None)
    assert any("内存盘" in n for n in g.get("notes", [])), "降级了但一个字都没告诉老板"


# ── 让老板真看得见 / 闸别静默放行 / 定位别再失效 ──────────────────
async def test_degradation_notes_reach_the_boss(monkeypatch) -> None:
    """「函数没人调」改成了「数据没人读」——notes 只出现在一个前端从不请求的端点里。必须一路带到老板真正会看到的地方：
    set_online 的返回体（成功与被拦都要带）。"""
    from poc_pharma.shared import go_live

    async def _gates(eid=None):
        return {"pass": False, "gates": [{"key": "files", "pass": False, "reason": "x"}],
                "blocked": ["files"], "reason": "x", "notes": ["大文件暂存当前落在内存盘"]}
    monkeypatch.setattr(go_live, "launch_gates", _gates)
    r = await go_live.set_online(True, None)
    assert r["ok"] is False
    assert any("内存盘" in n for n in r.get("notes", [])), "被拦时 notes 没带回去"


def test_online_endpoint_forwards_notes() -> None:
    """端点构造 409 时也不能把 notes 丢掉（ast 只看真正塞进 detail 的键）。"""
    import poc_pharma.dashboard_api as api
    tree = ast.parse(textwrap.dedent(inspect.getsource(api.go_live_set)))
    keys = {n.value for node in ast.walk(tree) if isinstance(node, ast.Dict)
            for n in node.keys if isinstance(n, ast.Constant)}
    assert "notes" in keys, "409 detail 里没有 notes，老板还是看不到降级提示"


def test_frontend_consumes_notes_and_ledger_warn() -> None:
    """两条「让老板看得见」的输出必须真有前端消费方，否则就是第二层死代码。"""
    src = os.path.abspath(os.path.dirname(__file__) + "/../../../frontend/src/ModuleDetail.tsx")
    txt = open(src, encoding="utf-8").read()
    # 锚定**真正把它渲染出来的那个表达式**，不是名字的子串——`setSysNotesX` 这种改名
    # 也含有 `setSysNotes` 子串，光比名字锁不住（这个坑今天又栽了一次）。
    assert "(sysNotes || []).map(" in txt, "上线降级提示没有渲染出来"
    assert "setSysNotes((r?.notes as string[]) || [])" in txt, "上线成功时不收 notes"
    assert "r?.ledger_warn" in txt and "td(kbLedgerWarn)" in txt, \
        "台账记不全的提示没有前端消费方"


async def test_selftest_gate_never_passes_on_internal_error(monkeypatch) -> None:
    """闸③ 新增的 import 原来裸在所有 try 之外——`knowledge_base` 一抛就穿过 status()落进 gate() 的 except 直接 pass=True，**
    静默判「自测已通过」**。任何内部错误都只能让闸更严，绝不能变成放行。"""
    async def _boom(_last):
        raise RuntimeError("模块坏了")
    monkeypatch.setattr(kr, "_is_stale", _boom)

    async def _last(eid=None):
        return {"n": 200, "hit": 200, "misses": [], "at": "2026-07-25T00:00:00+00:00",
                "scope": "internal"}
    from poc_pharma.shared import kb_self_test
    monkeypatch.setattr(kb_self_test, "last_result", _last)

    async def _dis(eid):
        return set()
    monkeypatch.setattr(kr, "_dismissed", _dis)
    st = await kr.status(None)
    assert st["ok"] is False, "闸③ 内部出错时静默放行了"
    assert st["hint"], "拦住了却一个字的解释都没有"


async def test_mark_falls_back_to_name_and_scope(monkeypatch) -> None:
    """`_eid()` 归一化把上一轮那条 RED 修复架空了：写 queued 用的是登录老板的企业 ID、翻状态用的是实例自己的 own_eid，两者不
    等就恒匹配 0 行 → 那一行永远 queued。带 eid 的定位没命中时，必须退回只按 (名字, 库) 定位。"""
    import contextlib

    from poc_pharma.shared import kb_intake_status as kis
    tried: list = []

    class _Conn:
        async def execute(self, sql, *a):
            tried.append(a)
            return "UPDATE 0" if len(tried) == 1 else "UPDATE 1"

    @contextlib.asynccontextmanager
    async def _gc(*a, **k):
        yield _Conn()
    monkeypatch.setattr("poc_pharma.db.db_client.get_connection", _gc)
    monkeypatch.setattr(kis, "_ensure", lambda: _noop())

    async def _noop():
        return None

    async def _own(*a, **k):
        return 1                      # 实例钉的是 1，而那一行其实是老板的 eid=2 写的
    monkeypatch.setattr("poc_pharma.shared.tenant.own_eid", _own)
    ok = await kis.mark("培训.mp4", "ok", scope="internal", note="done")
    assert ok is True, "带 eid 没命中就放弃了 → 那一行永远停在转写中"
    assert len(tried) == 2, "没有退回按 (名字, 库) 再试一次"


async def test_system_notes_available_without_toggling(monkeypatch) -> None:
    """降级提示原来只在"点上线开关"那一瞬存在——而实例默认就是在线的，老板根本不会去点，刷新一下也没了。就绪信息里必须**真的带
    着它**。

    第8轮审计点名：这条锁上一版只对源码做 AST、从不调用 readiness()，
    把提示算出来但不放进返回值它照样绿（=前端仍然拿不到）。改成真调真看返回值。"""
    import poc_pharma.shared.go_live as gl
    monkeypatch.setattr(gl, "system_notes", lambda: ["暂存盘只剩一点点了"])
    r = await gl.readiness(None)
    assert r.get("notes") == ["暂存盘只剩一点点了"], "就绪信息的返回值里没有降级提示"


def test_silence_probe_really_drops_video_stream(monkeypatch) -> None:
    """静音探测喂进来的就是原始 mp4——不丢视频流会把整条画面也解码一遍（实测 CPU 差 17 倍）。

    第8轮审计点名：上一版只断言源码里出现过 "-vn" 这个字符串（docstring 里写着也算）。
    改成拦住真正发出去的命令行，看 `-vn` 在不在参数里、且在输入文件之后。"""
    from poc_pharma.shared import asr
    seen: dict = {}

    class _R:
        returncode = 0
        stderr = b""

    def _run(cmd, **kw):
        seen["cmd"] = list(cmd)
        return _R()
    monkeypatch.setattr(asr.subprocess, "run", _run)
    asr._silence_midpoints("/tmp/x.mp4")
    cmd = seen.get("cmd") or []
    assert "-vn" in cmd, f"探测命令里没有丢视频流：{cmd}"
    assert cmd.index("-vn") > cmd.index("/tmp/x.mp4"), "-vn 位置不对（要在输入之后）"


async def test_all_media_entries_share_one_path(monkeypatch) -> None:
    """第8轮 RED：分段转写/内存自适应/降档提示只落在知识库上传那条路，而红线录入、经验录入、简历三个入口走的是把**整份文件揣
    进内存**的字节版——900m 存量客户上818MB 素材直接被 OOM 杀。四条入口必须共用同一份实现，不能再"修了一半"。"""
    from poc_pharma.shared import kb_media
    seen: dict = {}

    async def _path_ver(name, path, **_k):
        seen["path"] = path
        seen["exists"] = os.path.exists(path)
        return "文本", ["n"]
    monkeypatch.setattr(kb_media, "media_to_text_path", _path_ver)
    text, notes = await kb_media.media_to_text("会议.mp3", b"0123456789")
    assert text == "文本", "字节版没有转交给路径版"
    assert seen.get("exists") is True, "字节版没有先落盘（整份进内存 = 会把容器打死）"
    assert not os.path.exists(seen["path"]), "转完没有把暂存文件删掉"


def test_extract_endpoints_stream_to_disk() -> None:
    """两个多模态录入端点必须走流式落盘，不能再 `await f.read()` 整份进内存。"""
    import poc_pharma.dashboard_api as api

    def _calls(fn):
        tree = ast.parse(textwrap.dedent(inspect.getsource(fn)))
        return {n.func.id for n in ast.walk(tree)
                if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}

    for fn in (api.redline_extract_file, api.experience_extract_file):
        assert "_spill_upload" in _calls(fn), f"{fn.__name__} 仍然整份读进内存"


async def test_pending_paths_says_unknown_not_empty(monkeypatch) -> None:
    """「读不出保护名单」和「队列本来就是空的」必须分开——上一版都返回空集，而调用方另做一次 ping 判活：只要"这条命令失败、下
    一条重连成功"，就会拿着空名单盲删，正好删掉这次修复要保护的那批文件。真 Redis 端到端复现过。"""
    from poc_pharma.shared import kb_media

    class _R:
        async def hgetall(self, k):
            raise RuntimeError("连接断了")

        async def ping(self):
            return True                # 下一条命令换新连接就成功了——这正是危险窗口

    async def _get():
        return _R()
    monkeypatch.setattr("poc_pharma.shared.webauth._get_redis", _get)
    assert await kb_media.pending_paths() is None, "读失败被当成了「队列是空的」"

    swept: list = []
    monkeypatch.setattr(kb_media, "sweep_spill", lambda *a, **k: swept.append(1) or 0)
    assert await kb_media.sweep_spill_safe() == 0
    assert not swept, "问不出保护名单还照样去删"


async def test_inflight_protects_when_marker_write_fails(monkeypatch, tmp_path) -> None:
    """入队时 Redis 抖一下，标记根本没写上 → 这份文件此后永远不在保护名单里、24 小时后照样被删。本进程的 in-flight 集合要兜住
    这一层。"""
    from poc_pharma.shared import kb_media
    f = tmp_path / "kbm_up_没写上标记"
    f.write_bytes(b"x")

    class _R:
        async def hset(self, *a, **k):
            raise RuntimeError("写不进去")

        async def hgetall(self, k):
            return {}

    async def _get():
        return _R()
    monkeypatch.setattr("poc_pharma.shared.webauth._get_redis", _get)
    await kb_media._mark_pending("internal", "x.mp4", str(f))
    keep = await kb_media.pending_paths()
    assert keep is not None and str(f.resolve()) in keep, "标记写失败就失去保护了"
    await kb_media._unmark_pending("internal", "x.mp4", str(f))
    assert str(f.resolve()) not in (await kb_media.pending_paths() or set())


def test_memory_sum_does_not_double_count(monkeypatch, tmp_path) -> None:
    """v2 的 `kernel` 本身就含 slab/kernel_stack/sock —— 六项直接相加是重复计数，而 slab 里绝大部分还是可回收的，与"不该把可
    回收的算成占用"这条自相矛盾。"""
    from poc_pharma.shared import asr
    stat = tmp_path / "memory.stat"
    stat.write_text("anon 104857600\nfile 0\nkernel 20971520\nkernel_stack 5242880\n"
                    "slab 16777216\nslab_reclaimable 16777216\nsock 1048576\nshmem 0\n")
    real = asr._stat_bytes

    monkeypatch.setattr(asr, "_read_int",
                        lambda p: 1000 * 1024 * 1024 if p.endswith("memory.max") else -1)
    monkeypatch.setattr(asr, "_stat_bytes",
                        lambda p, k: real(str(stat), k) if "memory.stat" in p else -1)
    free = asr._mem_headroom_mb()
    # 诚实口径：anon(100) + kernel(20) + shmem(0) − 可回收 slab(16) = 104MB 占用
    # 重复计数的话会算成 100+20+5+16+1 = 142MB
    assert 700 < free < 730, f"求和口径不对（余量算成 {free}MB）"


# ── 真行为锁（AST 存在性断言拦不住"缺陷挪进被调函数"这种改法）────────
async def test_extract_endpoints_never_materialize_whole_file(monkeypatch) -> None:
    """第九次同一个坑：上一版这条锁只看端点源码里有没有出现 `_spill_upload` 这个名字。审计用变异证明：在它旁边把 `raw = await
    f.read()` 加回去（RED 完全复发），锁照样绿。改成**真跑端点**，拦住上传件的每一次读取——一次要走的字节量必须是分块的，
    绝不允许出现"一口气把整份要走"。"""
    import poc_pharma.dashboard_api as api

    class _Probe:
        """行为与 UploadFile 一致；记录每次 read 要走多少字节。"""

        def __init__(self, n: int):
            self.filename = "大素材.mp3"
            self.left = n
            self.asked: list = []

        async def read(self, n: int = -1):
            self.asked.append(n)
            if n is None or n < 0:            # 有人想一口气全要走
                out, self.left = b"x" * self.left, 0
                return out
            take = min(n, self.left)
            self.left -= take
            return b"x" * take

    async def _fake_media(name, path):
        return "文本", []
    monkeypatch.setattr(api, "_media_cap", lambda: 500 * 1024 * 1024)
    from poc_pharma.shared import kb_media
    monkeypatch.setattr(kb_media, "media_to_text_path", _fake_media)
    monkeypatch.setattr(kb_media, "is_media", lambda n: True)

    for ep in ("redline_extract_file", "experience_extract_file"):
        p = _Probe(12 * 1024 * 1024)
        fn = getattr(api, ep)
        try:
            await fn(files=[p], user={"enterprise_id": 1, "account": "boss"})
        except Exception:  # noqa: BLE001 端点后半段（写库/LLM）不是这条锁关心的
            pass
        assert p.asked, f"{ep} 根本没读上传件"
        assert all(isinstance(a, int) and 0 < a <= 8 * 1024 * 1024 for a in p.asked), \
            f"{ep} 一次要走了整份（{p.asked[:3]}）——整份进内存会把容器打死"


async def test_resume_endpoint_streams_and_caps_the_batch(monkeypatch) -> None:
    """第9轮 RED：简历是**批量**端点（单 份），上一轮宣称"三个入口都收了"却一行没动。两条都要焊死：①逐份分块读，绝不整份进内
    存；②**整批总量**也要有上限（只管单份没用——50 份 × 单份上限照样把内存打爆）。"""
    import poc_pharma.dashboard_api as api

    class _P:
        def __init__(self, i: int, n: int):
            self.filename = f"简历{i}.pdf"
            self.left = n
            self.asked: list = []

        async def read(self, n: int = -1):
            self.asked.append(n)
            if n is None or n < 0:
                out, self.left = b"x" * self.left, 0
                return out
            take = min(n, self.left)
            self.left -= take
            return b"x" * take

    seen: dict = {}

    async def _screen(job_key, picked, **kw):
        seen["picked"] = list(picked)
        return {"batch_id": 1, "candidates": []}
    from poc_pharma.shared import resume_screener
    monkeypatch.setattr(resume_screener, "screen", _screen)
    monkeypatch.setattr(api, "_batch_cap", lambda: 30 * 1024 * 1024)
    monkeypatch.setattr(api, "_media_cap", lambda: 500 * 1024 * 1024)

    ps = [_P(i, 12 * 1024 * 1024) for i in range(5)]      # 5×12MB = 60MB > 30MB 批上限
    r = await api.hr_screen(files=ps, job_key="custom", jd="",
                            user={"enterprise_id": 1, "account": "boss"})
    for p in ps:
        assert all(a is None or a > 0 for a in p.asked)
        assert all((a or 0) <= 8 * 1024 * 1024 for a in p.asked if isinstance(a, int)), \
            "简历端点一次要走了整份"
    assert seen.get("picked") and isinstance(seen["picked"][0][1], str), \
        "交给筛选的不是路径（说明还在传字节）"
    assert len(seen["picked"]) < 5, "整批总量没有上限——50 份加起来照样打爆内存"
    assert r.get("skipped"), "被挡下的没有如实告诉老板"


async def test_voice_transcribe_has_a_cap(monkeypatch) -> None:
    """网页录音端点原来**一点上限都没有**，而它只要求登录（任何在职员工）、又在大请求体白名单里——实测 640MB + 300MB 常驻就把
    900m 的 main 打死。"""
    import poc_pharma.dashboard_api as api
    assert api._voice_cap() <= 200 * 1024 * 1024, "网页录音上限太松"

    class _P:
        filename = "voice.webm"

        def __init__(self):
            self.left = api._voice_cap() * 2
            self.asked: list = []

        async def read(self, n: int = -1):
            self.asked.append(n)
            take = min(n if (n and n > 0) else self.left, self.left)
            self.left -= take
            return b"x" * take

    p = _P()
    try:
        await api.transcribe_voice(audio=p, user={"account": "员工"})
        raise AssertionError("超限没被拦住")
    except Exception as e:  # noqa: BLE001
        assert "上限" in str(getattr(e, "detail", "")) or "上限" in str(e), e
    assert all((a or 0) <= 8 * 1024 * 1024 for a in p.asked if isinstance(a, int))


def test_memory_probe_correct_on_old_kernels(monkeypatch, tmp_path) -> None:
    """上一轮那句「老内核没有 kernel 项时退回逐项相加」是**死代码**——`_stat_bytes`只在一个 key 都没命中时才返回 -1，而 `anon`
    恒存在。于是在 Ubuntu 22.04（5.15，最主流的客户机内核）上算的是 `anon+shmem−slab_reclaimable`：内核内存一项没数，
    还从一个从没加过 slab 的和里减掉了 slab_reclaimable，**方向从保守翻成激进**。"""
    from poc_pharma.shared import asr
    old = tmp_path / "old.stat"          # 5.15 形态：没有 kernel 汇总项
    old.write_text("anon 104857600\nfile 838860800\nkernel_stack 5242880\n"
                   "slab 20971520\nslab_reclaimable 16777216\nsock 1048576\n"
                   "pagetables 2097152\npercpu 1048576\nshmem 0\n")
    real = asr._stat_bytes
    monkeypatch.setattr(asr, "_read_int",
                        lambda p: 1000 * 1024 * 1024 if p.endswith("memory.max") else -1)
    monkeypatch.setattr(asr, "_stat_bytes",
                        lambda p, k: real(str(old), k) if "memory.stat" in p else -1)
    free = asr._mem_headroom_mb()
    # 诚实：anon 100 + 内核(5+20+1+2+1=29 − 可回收 16 = 13) = 113MB 占用 → 余量 (1000-113)*0.8≈709
    # 错误口径（anon+shmem−slab_reclaimable = 83MB）会算成 733MB —— 偏乐观
    assert 700 <= free <= 715, f"老内核上的口径不对（余量算成 {free}MB）"


async def test_degraded_note_reaches_system_notes(monkeypatch) -> None:
    """第 7 轮为「降档提示要真的传到老板眼前」立的那条链路锁，被我上一轮的重构**删没了**（替代品把 system_notes 整个打桩掉，
    只验 readiness 透传）。审计变异证明：把go_live 里取降档提示那段整段删掉，2346 条测试全绿。这条专门锁 asr → go_live
    这一段。"""
    from poc_pharma.shared import asr, go_live
    monkeypatch.setattr(asr, "_ACTIVE_MODEL", "tiny")
    monkeypatch.delenv("WHISPER_MODEL_SIZE", raising=False)
    monkeypatch.setattr(asr, "spill_health", lambda: {}, raising=False)
    notes = go_live.system_notes()
    assert any("轻量" in n for n in notes), f"降档了但系统提示里没有：{notes}"


def test_page_cache_scenario_still_covered(monkeypatch, tmp_path) -> None:
    """第 7 轮那条「页缓存不该算成占用」的锁被我上一轮改成了另一条锁的逐字复制，fixture 里的 800MB 页缓存场景在仓库里消失了。
    这里把它加回来。"""
    from poc_pharma.shared import asr
    stat = tmp_path / "memory.stat"
    stat.write_text("anon 104857600\nfile 838860800\nkernel 10485760\nshmem 0\n")
    real = asr._stat_bytes
    monkeypatch.setattr(asr, "_read_int",
                        lambda p: 1600 * 1024 * 1024 if p.endswith("memory.max") else -1)
    monkeypatch.setattr(asr, "_stat_bytes",
                        lambda p, k: real(str(stat), k) if "memory.stat" in p else -1)
    free = asr._mem_headroom_mb()
    assert free > 1100, f"800MB 页缓存被当成占用了（余量只剩 {free}MB）"


def test_frame_sampling_keeps_the_last_scene(monkeypatch, tmp_path) -> None:
    """三条录入入口切到路径版抽帧后，**视频最后几屏的字被丢掉**（实测末帧从 SCENE 59退到 SCENE 57）——两个版本的降采样口径不一
    样。

    第10轮审计点名：上一版这条锁的承重断言是"源码里有没有那串公式"，而下一行改成
    `idxs[:-1]`（把末帧丢掉，红完全复发）它照样绿。改成**真跑抽帧函数**、看真实取到的文件。
    """
    from poc_pharma.shared import video_ingest
    d = tmp_path / "frames"
    d.mkdir()
    made = []
    for i in range(60):                       # 造 60 个"场景帧"
        f = d / f"f_{i:05d}.jpg"
        f.write_bytes(bytes([i]))
        made.append(f)

    monkeypatch.setattr(video_ingest, "_FRAME_SCALE", "320", raising=False)
    monkeypatch.setattr(video_ingest.tempfile, "mkdtemp", lambda **k: str(d))

    class _R:
        returncode = 0
        stderr = b""
    monkeypatch.setattr(video_ingest.subprocess, "run", lambda *a, **k: _R())
    monkeypatch.setattr(video_ingest.shutil, "rmtree", lambda *a, **k: None)

    frames, notes = video_ingest._extract_frames_path_blocking("/tmp/x.mp4", 24)
    assert len(frames) == 24, f"取到 {len(frames)} 帧"
    assert frames[0] == bytes([0]), "第一屏没取到"
    assert frames[-1] == bytes([59]), "**最后一屏的字被丢了**（正是这条锁要防的）"


def test_frame_sampling_never_divides_by_zero() -> None:
    """`max_frames<=1` 时原公式会除零（env 误配可达），=0 时还会静默返回 0 帧并报「已按场景挑 0 帧覆盖全部不同画面」——自相矛
    盾且画面全丢。"""
    from poc_pharma.shared import video_ingest
    assert video_ingest._even_idxs(60, 1) == [0]
    assert video_ingest._even_idxs(60, 0) == []
    assert video_ingest._even_idxs(0, 24) == []
    assert video_ingest._even_idxs(5, 24) == [0, 1, 2, 3, 4]
    idx = video_ingest._even_idxs(60, 24)
    assert idx[0] == 0 and idx[-1] == 59


def test_spill_cleans_up_when_write_fails(monkeypatch, tmp_path) -> None:
    """磁盘满时落盘失败会留下一个空文件——正是最不该继续占盘的时刻，且每次重试再留一个。"""
    from poc_pharma.shared import kb_media
    monkeypatch.setattr(kb_media, "_spill_dir", lambda: str(tmp_path))
    real_fdopen = os.fdopen

    class _Bad:
        def __init__(self, fd):
            self.fh = real_fdopen(fd, "wb")

        def __enter__(self):
            return self

        def __exit__(self, *a):
            self.fh.close()
            return False

        def write(self, b):
            raise OSError(28, "No space left on device")
    monkeypatch.setattr(kb_media.os, "fdopen", lambda fd, mode: _Bad(fd))
    try:
        kb_media._spill(b"x" * 100)
        raise AssertionError("磁盘满却没报错")
    except OSError:
        pass
    assert not [f for f in os.listdir(tmp_path) if f.startswith("kbm_q_")], "留下了残留文件"


# ── 全量普查补上的锁 ─────────────────────────────────────────────
def test_every_upload_endpoint_is_bounded() -> None:
    """普查锁：**仓库里每一个收 UploadFile 的端点**都不许出现无界的 `await f.read()`。

    前三轮的红全是"漏了一个入口"：第 8 轮漏简历、第 9 轮漏对话附件和建库文档那半。
    与其每轮再抽查一个，不如把这条焊成普查——新写端点时忘了限体积，这条当场变红。
    """
    import poc_pharma.dashboard_api as api
    bad: list = []
    for name in dir(api):
        fn = getattr(api, name, None)
        if not callable(fn) or not hasattr(fn, "__code__"):
            continue
        try:
            src = inspect.getsource(fn)
        except Exception:  # noqa: BLE001
            continue
        if "UploadFile" not in src:
            continue
        tree = ast.parse(textwrap.dedent(src))
        for node in ast.walk(tree):
            # 只揪 `await <x>.read()` —— 无参数 = 一口气把整份要走
            if (isinstance(node, ast.Await) and isinstance(node.value, ast.Call)
                    and isinstance(node.value.func, ast.Attribute)
                    and node.value.func.attr == "read" and not node.value.args):
                bad.append(f"{name}: await ….read()（无界）")
    assert not bad, "这些上传端点还在整份读进内存：" + "；".join(bad)


async def test_batch_cap_never_silently_drops(monkeypatch) -> None:
    """**我上一轮加批总量闸时引入的回归**：踩线那一份记一条 note 然后 `break`——后面的文件既不进结果也不进回执，人间蒸发。实测
    10 份传上去 7 份没有任何记录。每一份都必须有明确状态。"""
    import poc_pharma.dashboard_api as api

    class _P:
        def __init__(self, i):
            self.filename = f"简历{i}.pdf"
            self.left = 12 * 1024 * 1024

        async def read(self, n: int = -1):
            take = min(n if (n and n > 0) else self.left, self.left)
            self.left -= take
            return b"x" * take

    async def _screen(job_key, picked, **kw):
        return {"batch_id": 1, "candidates": [{"id": i} for i in range(len(picked))]}
    from poc_pharma.shared import resume_screener
    monkeypatch.setattr(resume_screener, "screen", _screen)
    monkeypatch.setattr(api, "_batch_cap", lambda: 30 * 1024 * 1024)
    monkeypatch.setattr(api, "_media_cap", lambda: 500 * 1024 * 1024)

    n = 10
    r = await api.hr_screen(files=[_P(i) for i in range(n)], job_key="custom", jd="",
                            user={"enterprise_id": 1, "account": "boss"})
    accounted = len(r.get("candidates") or []) + len(r.get("skipped") or [])
    assert accounted == n, f"{n} 份传上去只有 {accounted} 份有交代——其余人间蒸发"


async def test_over_50_resumes_are_reported(monkeypatch) -> None:
    """第 51 份起原来是裸切片、无任何回执——与 kb_upload 早就按修过的写法自相矛盾。"""
    import poc_pharma.dashboard_api as api

    class _P:
        def __init__(self, i):
            self.filename = f"r{i}.pdf"
            self.left = 1024

        async def read(self, n: int = -1):
            take = min(n if (n and n > 0) else self.left, self.left)
            self.left -= take
            return b"x" * take

    async def _screen(job_key, picked, **kw):
        return {"batch_id": 1, "candidates": [{"id": i} for i in range(len(picked))]}
    from poc_pharma.shared import resume_screener
    monkeypatch.setattr(resume_screener, "screen", _screen)
    r = await api.hr_screen(files=[_P(i) for i in range(55)], job_key="custom", jd="",
                            user={"enterprise_id": 1, "account": "boss"})
    assert len(r.get("candidates") or []) + len(r.get("skipped") or []) == 55, \
        "超出 50 份的没有任何交代"


def test_caps_follow_the_container_not_a_hardcoded_number(monkeypatch) -> None:
    """上一轮我把上限写成 500MB/份、600MB/批，而目标容器只有 900m——**自己设的闸比容器还大**，闸内就能把 main 打死。上限必须跟
    着实际可用内存走。"""
    import poc_pharma.dashboard_api as api
    from poc_pharma.shared import asr
    monkeypatch.setattr(asr, "_mem_headroom_mb", lambda: 400)     # 只剩 400MB 可用
    assert api._batch_cap() <= 200 * 1024 * 1024, "批上限没跟着容器缩"
    assert api._media_cap() <= 200 * 1024 * 1024, "单份上限没跟着容器缩"
    monkeypatch.setattr(asr, "_mem_headroom_mb", lambda: -1)      # 读不出限额 → 用默认
    assert api._batch_cap() == 600 * 1024 * 1024


async def test_kb_upload_does_not_hold_the_whole_batch(monkeypatch) -> None:
    """建库主入口（文件夹整个拖进来）原来把**整批文档的字节**攥到循环结束——100 份 × 20MB = 2GB，实测 60 份打死 900m、100 份连
    1600m 新装也被杀。改成逐份落盘、只留路径；这条锁盯住"待处理清单里装的不是字节"。"""
    import poc_pharma.dashboard_api as api
    tree = ast.parse(textwrap.dedent(inspect.getsource(api.kb_upload)))
    # ast.Name 只收**真正执行到的符号**（注释/docstring 里写了不算）
    names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    assert "_spill_bytes" in names, "建库上传没有把文档落盘"
    assert "_read_spilled" in names, "建库上传没有逐份读回（说明还攥着整批字节）"
    # 行为面：待处理清单里装的必须是路径。真跑一遍落盘/读回这一对，确认往返无损。
    from poc_pharma.shared import kb_media
    monkeypatch.setattr(kb_media, "_spill_dir", lambda: "/tmp")
    p0 = api._spill_bytes(b"hello-\xff-world")
    assert p0 and os.path.exists(p0), "落盘没成功"
    try:
        assert api._read_spilled(p0) == b"hello-\xff-world", "读回来的字节不一样"
    finally:
        os.remove(p0)


def test_frontend_shows_skipped_resumes() -> None:
    """后端如实回了、前端不读 = 等于没回。老板会以为 10 份都筛过了。"""
    src = os.path.abspath(os.path.dirname(__file__) + "/../../../frontend/src/ModuleDetail.tsx")
    txt = open(src, encoding="utf-8").read()
    i = txt.index("const r = await api.hrScreen(")
    block = txt[i:i + 900]
    assert "r?.skipped" in block and "份没处理" in block, "简历页不显示被挡下的那几份"
