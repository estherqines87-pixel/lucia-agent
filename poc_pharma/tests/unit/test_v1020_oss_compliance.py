"""开源许可合规（视频引擎带 GPL、ProRes RAW 解码开放，前提「法律条文得弄好」）。

锁住：① 清单从镜像实际安装的组件自动生成（dpkg / Debian copyright / Python 元数据 / 轮子自带库），分类与标红正确；
② 已提交的清单里主镜像有 Debian 的 ffmpeg 与 pillow-heif（按名称）；③ 书面要约必备要素（有效期 / 任何第三方 /只收实际
分发成本 / 索取方式）；④ 清单版本与镜像不一致、声明手改或过期 → 出厂闸拦；⑤ 闸接在出厂打包与渲染镜像闸里。不跑 docker
（CI 干净环境）：镜像取数用合成的取数结果"""
from __future__ import annotations

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
LEGAL = REPO / "docs" / "legal"
sys.path.insert(0, str(REPO / "scripts"))
# ═══════════════ 合成的镜像取数结果 ═══════════════
_STATUS = """Package: ffmpeg
Status: install ok installed
Version: 7:7.1.5-0+deb13u1
Architecture: amd64

Package: libx265-215
Status: install ok installed
Source: x265 (4.1-2)
Version: 4.1-2
Architecture: amd64

Package: libsqlite3-0
Status: install ok installed
Source: sqlite3
Version: 3.46.1-7
Architecture: amd64

Package: libimage-exiftool-perl
Status: install ok installed
Version: 13.25+dfsg-1
Architecture: all

Package: removed-thing
Status: deinstall ok config-files
Version: 1.0
"""
def _by_name(rows: list[dict], name: str, parent: str = "") -> dict:
    hit = [r for r in rows if r["name"] == name and (not parent or r.get("parent") == parent)]
    assert hit, f"清单里没有 {name}"
    return hit[0]


def test_渲染容器SOURCE说明指向书面要约():
    s = (REPO / "deploy" / "render" / "SOURCE.md").read_text(encoding="utf-8")
    assert "书面要约" in s and "Written Offer" in s and "至少三年" in s and "any" in s and "third party" in s
