"""Lucia架构接入桥 (Sovereign Bridge)
========================================
为商户主权零原则（第13条宪法）提供工程实现:
- 商户改不了知识包（数字签名校验）
- 数据回传是义务（必要数据强制上报）
- 单方面决定进化（知识包只能 签发）

使用:
    from poc_pharma.sovereign_bridge.factory import make_jinnang_provider
    provider = make_jinnang_provider()
    jinnang = await provider.get_latest_jinnang(shop_id="demo_company")
"""
