"""一键预建全部台账（部署完 18 张表就建好）契约锁。

**最关键的安全网**：seed 样本的列必须是各写入器实际写入列的**超集**——
少一列 → 该写入器真写时 飞书 FieldNameNotFound → 台账写崩入死信。本测试从写入器源码
提取真实列名，钉死「seed 样本 ⊇ 写入器列」，防我抽漏/写入器改列后 seed 没跟上。
"""
from __future__ import annotations

import re
from pathlib import Path

from poc_pharma.feishu import ledger_tables as lt

_REPO = Path(__file__).resolve().parents[3]

# slug → 写入器源码路径（从这里提真实列名）
_WRITERS = {
    "quotation": "poc_pharma/agents/sales/capabilities/quotation_to_bitable.py",
    "contract": "poc_pharma/agents/sales/capabilities/contract_to_bitable.py",
    "follow_up": "poc_pharma/agents/client/capabilities/follow_up_to_bitable.py",
    "combo": "poc_pharma/agents/sales/capabilities/combo_proposal_to_bitable.py",
    "product_image": "poc_pharma/agents/sales/capabilities/product_image_to_bitable.py",
    "marketing_ppt": "poc_pharma/agents/sales/capabilities/marketing_ppt_to_bitable.py",
    "enterprise_visual": "poc_pharma/agents/sales/capabilities/enterprise_visual_to_bitable.py",
    "inventory": "poc_pharma/agents/cockpit/capabilities/inventory_advice_to_bitable.py",
    "periodic_report": "poc_pharma/agents/cockpit/capabilities/periodic_report_to_bitable.py",
    "management_advice": "poc_pharma/agents/cockpit/capabilities/management_advice_to_bitable.py",
    "analytics": "poc_pharma/agents/client/capabilities/analytics_to_bitable.py",
    "sales_order": "poc_pharma/agents/cockpit/capabilities/sales_order_to_bitable.py",
    "customer_agreement": "poc_pharma/agents/client/capabilities/customer_agreement_to_bitable.py",
    # 内容工厂的写入器不是独立 *_to_bitable，就在能力文件里（_log_ledger）
    "content_factory": "poc_pharma/agents/sales/capabilities/content_factory.py",
    # 价格台账（价格补充）：写入器在 feishu/price_ledger.py（build_record）
    "price": "poc_pharma/feishu/price_ledger.py",
}

_HAS_CJK = re.compile(r"[一-鿿]")
# record 字段键的两种写法：  "中文字段": value    和    record["中文字段"] = value
_KEY_PATTERNS = [
    re.compile(r'"([^"]*[一-鿿][^"]*)"\s*:'),        # 字典字面量键
    re.compile(r'\[\s*"([^"]*[一-鿿][^"]*)"\s*\]\s*='),  # record["键"]=
]
# 这些中文串是台账名/日志/提示·不是写入列——排除，免误判
_NOT_COLUMNS = ("台账", "PDF附件", "附件上传", "失败", "错误", "报价单PDF上传",
                "上传失败", "写入", "合规", "留痕", "跳过")


def _writer_columns(src_path: str) -> set[str]:
    """从写入器源码提取真实写入的中文列名（近似·宁多勿少）。"""
    text = (_REPO / src_path).read_text(encoding="utf-8")
    cols: set[str] = set()
    for pat in _KEY_PATTERNS:
        for m in pat.findall(text):
            k = m.strip()
            if _HAS_CJK.search(k) and not any(bad in k for bad in _NOT_COLUMNS):
                cols.add(k)
    return cols


def test_seed_covers_all_13_slugs():
    """13 张业务台账每张都要有 seed 样本（少一张=部署时那张建不出）。"""
    seed = set(lt._SEED_SAMPLES)
    names = set(lt._NAMES)
    assert seed == names, f"seed 样本与台账清单不一致：缺 {names - seed}、多 {seed - names}"


# slug → 该源文件里「长得像列名但不是列」的中文键（只对该 slug 生效·不弱化别的表）。
# 内容工厂：_CHANNEL_STYLES 的渠道键是配置字典，被列正则误判成写入列。
_PER_SLUG_NOT_COLUMNS = {"content_factory": {"公众号", "朋友圈", "海报"}}


def test_seed_sample_is_superset_of_writer_columns():
    """**命脉**：每个 seed 样本的列 ⊇ 该写入器真实写入列——否则真写会崩入死信。"""
    problems = []
    for slug, src in _WRITERS.items():
        writer_cols = _writer_columns(src) - _PER_SLUG_NOT_COLUMNS.get(slug, set())
        seed_cols = set(lt._SEED_SAMPLES.get(slug, {}))
        missing = writer_cols - seed_cols
        if missing:
            problems.append(f"{slug}: seed 漏了写入器会写的列 {missing}")
    assert not problems, "预建样本漏列（会导致该台账真写崩）：\n" + "\n".join(problems)


def test_seed_values_infer_correct_types():
    """样本值类型正确：数字→2、日期→5、人员→11、附件→17、文本→1。"""
    infer = lt._infer_field
    assert infer("金额", 1)["type"] == 2                  # 数字
    assert infer("报价时间", lt._DATE)["type"] == 5        # 日期
    assert infer("操作者", lt._PERSON)["type"] == 11       # 人员
    assert infer("报价单PDF", lt._ATTACH)["type"] == 17    # 附件
    assert infer("客户", "示例")["type"] == 1              # 文本
