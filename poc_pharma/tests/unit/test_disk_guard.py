"""磁盘守护锁。"""
import os
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
SCRIPT = REPO / "scripts" / "disk_guard.sh"


def _run(*args: str, pct: str | None = None, state: Path) -> subprocess.CompletedProcess:
    # 宿主盘固定为宽裕（脚本也看 Windows C 盘·别让开发机真实 C 盘状态影响这些按 / 分级的用例）
    env = {**os.environ, "WATCHDOG_STATE_DIR": str(state), "DISK_GUARD_HOST_PCT": "50", "DISK_GUARD_HOST_FREE_GB": "500"}
    if pct is not None:
        env["DISK_GUARD_PCT"] = pct
    return subprocess.run(["bash", str(SCRIPT), *args], capture_output=True, text=True, env=env, timeout=120)


def test_dry_run_tiers(tmp_path):
    low = _run("--dry-run", pct="50", state=tmp_path).stdout
    assert "prune" not in low
    l1 = _run("--dry-run", pct="82", state=tmp_path).stdout
    assert "builder prune -f --filter until=72h" in l1 and "builder prune -f\n" not in l1
    l2 = _run("--dry-run", pct="90", state=tmp_path).stdout
    assert "docker builder prune -f" in l2


def test_never_touches_data():
    src = SCRIPT.read_text(encoding="utf-8")
    for forbidden in ("volume prune", "system prune", "pharma_backups/*.dump", "rm -rf", "updates/", "-delete", "tail -n"):
        if forbidden == "updates/":
            # 只允许出现在注释里
            assert all(forbidden not in ln for ln in src.splitlines() if not ln.lstrip().startswith("#"))
        else:
            assert forbidden not in src


def test_preflight_blocks_when_not_enough(tmp_path):
    assert _run("--preflight", "999999", state=tmp_path).returncode == 1
    assert _run("--preflight", "0", state=tmp_path).returncode == 0
    (tmp_path / "disk_critical").write_text("")
    assert _run("--preflight", "0", state=tmp_path).returncode == 1


def test_host_disk_full_triggers_cleanup_and_blocks_builds(tmp_path):
    """Linux 才 73% 而 Windows C 盘已 100%（WSL 虚拟盘 781G 只涨不缩）——只看 / 漏掉了。"""
    env = {**os.environ, "WATCHDOG_STATE_DIR": str(tmp_path), "DISK_GUARD_PCT": "50",
           "DISK_GUARD_HOST_PCT": "96", "DISK_GUARD_HOST_FREE_GB": "5"}
    out = subprocess.run(["bash", str(SCRIPT), "--dry-run"], capture_output=True, text=True, env=env, timeout=120).stdout
    assert "docker builder prune -f" in out, "C 盘吃紧也要做安全清理"
    pre = subprocess.run(["bash", str(SCRIPT), "--preflight", "0"], capture_output=True, text=True, env=env, timeout=120)
    assert pre.returncode == 1 and "C 盘" in pre.stderr, "C 盘剩不够就拒绝开工构建"
    ok = {**env, "DISK_GUARD_HOST_PCT": "60", "DISK_GUARD_HOST_FREE_GB": "300"}
    assert subprocess.run(["bash", str(SCRIPT), "--preflight", "0"], env=ok, timeout=120).returncode == 0


def test_local_stack_commit_images_pruned_keeping_latest_prev_and_two_newest():
    src = SCRIPT.read_text(encoding="utf-8")
    fn = src[src.index("_prune_old_local_stack_images() {"):src.index("_level1() {")]
    for repo in ("lucia-pharma_orchestrator", "lucia-pharma_kbvision"):
        assert repo in fn
    assert '$2 != "latest" && $2 != "prev"' in fn and "sed -n '3,$p'" in fn, "latest/prev 不删·最近两份提交号标签留着"
    assert "inuse_ids" in fn and "keep_ids" in fn, "与在用容器/latest/prev 同一镜像的不碰"
    lvl2 = src[src.index("_level2() {"):src.index("_log \"使用率")]
    assert "_prune_old_local_stack_images" in lvl2
