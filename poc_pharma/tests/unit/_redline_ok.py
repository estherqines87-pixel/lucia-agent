"""价格红线文件「一个字没改」类锁的共同口径（单独点头的两样价格红线改动之后）。

各批原来拿自己的基线提交比价格红线文件、要求一个字没改。E6 点头只改了 rx_filter.py / rx_scrub.py 两样（替换句 / 占位按
本轮语种出中英马；认价格的写法补币种·只加备选分支·原有分支与判定逻辑一行没动）——这两份改比对这里登记的内容指纹（= 点头
后的样子），别的价格红线文件照旧比各锁自己的基线。行为与源码的逐条锁在 test_e6_redline_lang / test_e6_ccy_redline。**
再动这两份：先要 点头，再在这里换指纹。**
按点头又改了一次：认价格的写法补全（只加备选分支·原有分支与判定逻辑一行没动），指纹换成 E11 改完的样子（合并时又在同一
段价格用语里补了「批量价 / 渠道价 / 定金 / 尾款」等 14 个说法·同一授权）；逐条锁在 test_e11_price_formats（含「去掉新
段与接法后与改前逐字节相同」）。risk_control.py 也比登记指纹——补认 7 种外币（只加币种 / 写法 / 动词·「10万円」按日元算
是唯一原话放宽的一处）+ 给上下文理解那一层用的只读小函数（hard_check / keyword_hits / loose_amount / 两个原因句）+ 安
静模式（只管留痕）。第一行（受管制品类 → 要资质）判定一字未动；risk_check 本身照旧（其它调用方行为只因多认了币种而更严）。
逐条锁在 test_e12_fx_currencies / test_e12_risk_context。
"""
from __future__ import annotations

import hashlib
from collections.abc import Iterable
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]

APPROVED: dict[str, str] = {
    "poc_pharma/shared/rx_filter.py": "fdaa18cbfacf499505fbb2647e8cfb0133fed024d1b6c7f2e8637df86917a220",
    "poc_pharma/shared/rx_scrub.py": "d1eac40a58ce8764d318155987c4b62b93107c93d0a1821c66d7b924f0e83735",
    "poc_pharma/shared/risk_control.py": "87c1d99a25d36d91780b8fb0f80cb1a464a7aab3030550c29a9478987ceeb3b0",
}


def sha(rel: str) -> str:
    return hashlib.sha256((ROOT / rel).read_bytes()).hexdigest()


def split(files: Iterable[str]) -> tuple[list[str], list[str]]:
    """(照旧比基线的, 比登记指纹的)。"""
    rest, ok = [], []
    for f in files:
        (ok if f in APPROVED else rest).append(f)
    return rest, ok


def drifted(files: Iterable[str]) -> list[str]:
    """登记过指纹、但此刻内容和登记的不一样的文件（空 = 都是点头后的样子）。"""
    return [f for f in files if f in APPROVED and sha(f) != APPROVED[f]]
