"""交付包客户可见文件三重回归锁。

一：交付脚本/文档注释里写满内部安全架构与术语（拆包截图揪出）。二：清洗时把 install.sh 的 Python 段空括号 全删掉——安装
第 3/6 步必崩，差点把装不起来的包发给客户（1574 个 pytest 全绿也拦不住，因为没人测交付脚本）。

三道锁：
1) 术语锁：客户可见文件里内部叫法/开发史/加固工艺零残留。
2) 语法锁：所有交付 .sh 过 bash -n；install.sh 内嵌 Python heredoc 真 compile。
3) 泄密锁：客户 compose 不得含 build 段/加固参数（客户机永不 build）。
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
CUSTOMER_DIR = REPO / "deploy" / "customer"

# 内部叫法/开发史/加固工艺——客户可见处必须零命中。
# 注意：SOUL_*/FF_ATTEST 等【功能性环境变量名】不在此列（代码读它们，且二进制里本就有）。
_BANNED = [
    "价格红线", "人设配置", "知识包", "后台", "复核", "巡查", "Lucia架构",
    "安全测试", "模拟中央", "完整性证明", "硬件指纹", "掐停", "投射",
    "WorkBuddy", "秘书接入", "客户不可见", "我们这边",
    "STRIP_SOUL", "STRIP_INTERNAL", "Nuitka", "nuitka", "Cython", "cython",
    "Claude", "claude", "Anthropic 官方", "Boss", "Lucia内部",
    # 泄露面深审补收：计费内幕/防克隆机制/模型池/内部拼音 零残留
    "真实成本", "差价", "利润", "TOFU", "克隆", "mengmen", "去混淆",
    "顾客不可见", "1.25×", "×1.4", "烧 token", "分销商",
    "opus", "sonnet", "haiku", "deepseek",
    # 全新空架子·真实药企连锁名零残留（演示数据/mock 一律用虚构占位）
    "示例连锁药店B", "成都安康", "示例连锁药店J", "济世堂",
    # 默认通用·客户可见交付文件里不留通用药企词（真药企的行业包在镜像内、不在这些文件）
    "处方药", "医药", "药企", "药房", "连锁药店", "执业药师", "医药代表", "GSP",
]
_BANNED_RE = [
    re.compile(r"Day\s?\d{1,3}"),        # 工程日志编号
    re.compile(r"审计"),                  # 内部审计痕迹
    re.compile(r"F-[A-F]\b"),            # 整改编号
    re.compile(r"审计\s*(BUG|F)\d"),
    re.compile(r"[·(（]\s*F\d\b"),       # 「·F3」这类整改残号
    re.compile(r"\bPoC\b"),
]


def _texts(p: Path) -> list[str]:
    raw = p.read_bytes()
    outs = [raw.decode("utf-8", errors="ignore")]
    try:
        outs.append(raw.decode("gbk", errors="ignore"))  # Windows .bat 可能是 GBK
    except Exception:  # noqa: BLE001
        pass
    return outs


def test_mac_zip_signed_and_symlinked():
    """第四道锁：当前版本的 mac zip 必须签名+保留符号链接。

    Apple 芯片 macOS 拒载无签名应用（弹「已损坏」）——Linux 构建线出的包必须经
    scripts/sign_mac_desktop.py 补签重打。只查【当前 package.json 版本】的 zip
    （历史旧包不追溯）；本机没构建产物（如 CI）则跳过。
    """
    import json
    import stat as stat_
    import zipfile

    rel = REPO / "frontend" / "release"
    ver = json.loads((REPO / "frontend" / "package.json").read_text())["version"]
    # 品牌改名后产物是 LuciaAI-*（旧名 glob=永远 skip=「已损坏」防线静默失效）
    zips = [p for p in (rel.glob(f"LuciaAI-{ver}-*-mac.zip") if rel.is_dir() else [])]
    if not zips:
        pytest.skip("本机无当前版本 mac zip 构建产物")
    for zp in zips:
        with zipfile.ZipFile(zp) as z:
            names = z.namelist()
            assert any("_CodeSignature/CodeResources" in n for n in names), \
                f"{zp.name} 未签名——Mac 客户装上就是「已损坏」，用 scripts/sign_mac_desktop.py 重打"
            links = sum(1 for i in z.infolist()
                        if (i.external_attr >> 16) & 0o170000 == stat_.S_IFLNK)
            assert links > 0, f"{zp.name} 符号链接被压平——用 scripts/sign_mac_desktop.py 重打"


# 镜像里的编排覆盖片段（deploy_requirements._OVERRIDE 及拼进去的各段）会被更新器原样写到客户宿主机的
# docker-compose.override.yml——它是 Python 字符串，注释剥离器不碰，交付包里也没有这个文件，原来三道锁都扫不到它。
_SNIPPET_EXTRA_RE = [
    re.compile(r"(?<![0-9A-Za-z_./:-])(?:0?[1-9]|1[0-2])-(?:0[1-9]|[12][0-9]|3[01])(?![0-9/:-])"),
    re.compile(r"20\d\d-[01]\d-[0-3]\d"),
    re.compile(r"\b1\.3\.\d+\b"),
    re.compile(r"\b[A-Z]{1,2}-[A-Z]?-?\d{1,3}\b"),
    re.compile(r"判例|拍板|\btest_\w+"),
]
