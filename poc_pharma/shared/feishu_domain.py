"""飞书 / Lark 域名单一真相（HIGH·海外客户卡死根治）。

飞书大陆版(feishu.cn)与 Lark 国际版(larksuite.com)是两套独立域名——大陆企业用前者、
海外企业(如马来西亚)用后者。原代码全硬编码 open.feishu.cn，导致 Lark 租户的凭证校验、
建多维表格、发消息全部失败，客户永远卡在"接飞书"。

一处配置(env FEISHU_DOMAIN)决定全链路域名：
  FEISHU_DOMAIN=feishu.cn     → 大陆（默认，向后兼容）
  FEISHU_DOMAIN=larksuite.com → 海外 Lark

出厂按客户地区在 .env 设默认；也可让配置助手/Esther 按客户选择写入。
"""
from __future__ import annotations

import os


def _domain() -> str:
    d = (os.getenv("FEISHU_DOMAIN") or "").strip().lower().rstrip("/")
    # 容错：填了 open.feishu.cn / www.larksuite.com 之类也归一到根域
    for root in ("larksuite.com", "feishu.cn"):
        if root in d:
            return root
    return "feishu.cn"


def open_api_base() -> str:
    """开放平台 API 基址（换 token/建表/发消息用）。"""
    return f"https://open.{_domain()}/open-apis"


def console_url() -> str:
    """开发者后台（建应用/配权限）。"""
    return f"https://open.{_domain()}/app"


def download_url() -> str:
    """客户端下载页。"""
    return f"https://www.{_domain()}/download"


def register_url() -> str:
    """企业注册页。"""
    if _domain() == "larksuite.com":
        return "https://www.larksuite.com/product/messenger"
    return "https://www.feishu.cn/product/enterprise"


def brand() -> str:
    """展示名（引导话术用）。"""
    return "Lark" if _domain() == "larksuite.com" else "飞书"
