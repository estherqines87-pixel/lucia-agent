"""① 镜像明文残留开发史（迁移 .sql 注释 / pyproject.toml / 根 requirements 注释）
② hostsync 新落地脚本属主=root ③ 更新器自更新与 host_sync 排除口径不一致。"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
_DEV_HISTORY = re.compile(r"Boss|Day[0-9]+|第五章|价格红线|知识包|Lucia")


def _strip_sql(text: str) -> str:
    """与 Dockerfile builder 阶段同一规则：整行 -- 注释删除、行内第一个 -- 起到行尾删除（含前面的空白）。原来行尾只认「空白
    -- 空白」，`0,-- 注释` 这种 -- 前没空白的漏剥（schema.sql 曾残留一行）。"""
    out = []
    for line in text.splitlines():
        if re.match(r"^\s*--", line):
            continue
        out.append(re.sub(r"\s*--.*$", "", line))
    return "\n".join(out)


def test_根requirements注释无开发史() -> None:
    txt = (ROOT / "requirements.txt").read_text(encoding="utf-8")
    assert not _DEV_HISTORY.search(txt), "rtdeps 阶段原样 COPY 进最终镜像层·注释不经剥离"


# ── 「升级兼容与交付」一路的加固──
def test_拉丁字体显式进镜像_不靠间接依赖() -> None:
    df = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    stage = df[df.index("FROM ${PY_BASE} AS cjkfont"):df.index("FROM ${PY_BASE} AS rtdeps")]
    assert "fonts-dejavu-core" in stage and "test -s /usr/share/fonts/truetype/dejavu/DejaVuSans.ttf" in stage
    app = df[df.index("FROM rtdeps AS app_code"):df.index("FROM kbvision_deps AS kbvision")]
    assert "COPY --from=cjkfont /usr/share/fonts/truetype/dejavu/DejaVuSans.ttf" in app
    assert "/usr/share/doc/fonts-dejavu-core/copyright" in app, "许可声明随字体一起"
    from poc_pharma.shared import short_video
    assert "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf" in Path(short_video.__file__).read_text(encoding="utf-8")


def test_成片直接依赖钉版() -> None:
    req = (ROOT / "requirements.txt").read_text(encoding="utf-8")
    assert re.search(r"^numpy==\d+\.\d+\.\d+", req, re.M) and re.search(r"^pillow==", req, re.M)
