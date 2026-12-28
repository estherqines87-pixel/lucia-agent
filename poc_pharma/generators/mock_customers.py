"""Mock 客户生成器 - 生成 200 条客户数据

Phase 3 - 业界标准生成器
输入: customers_template.json
输出: customers.json

分布: 25% 医院 / 50% 药店 / 25% 诊所
分级: 10% A (VIP) / 30% B / 60% C
"""

from __future__ import annotations

import json
import random
from pathlib import Path
from typing import Any


def _pick_tier() -> tuple[str, bool]:
    """按比例随机分级"""
    r = random.random()
    if r < 0.10:
        return "A", True
    elif r < 0.40:
        return "B", False
    return "C", False


def _gen_phone() -> str:
    """生成手机号"""
    return f"1{random.randint(3,9)}{random.randint(10000000, 99999999)}"


def _gen_hospital(template: dict[str, Any], province: str, idx: int) -> dict[str, Any]:
    """生成医院客户"""
    prefix = random.choice(template["hospitals"]["prefixes"])
    suffix = random.choice(template["hospitals"]["suffixes"])
    tier, is_vip = _pick_tier()
    surname = random.choice(["张", "李", "王", "赵"])
    return {
        "customer_id": f"C{idx:05d}",
        "customer_name": f"{province}{prefix}{suffix}",
        "customer_type": "hospital",
        "tier": tier,
        "contact_person": f"{surname}主任",
        "contact_phone": _gen_phone(),
        "address": f"{province}省{prefix}路{random.randint(1,500)}号",
        "province": province,
        "is_vip": is_vip,
    }


def _gen_pharmacy(template: dict[str, Any], province: str, idx: int) -> dict[str, Any]:
    """生成药店客户"""
    chain = random.choice(template["pharmacies"]["chains"])
    branch = random.choice(template["pharmacies"]["branches"])
    tier, is_vip = _pick_tier()
    surname = random.choice(["张", "李", "王", "赵"])
    return {
        "customer_id": f"C{idx:05d}",
        "customer_name": f"{chain}({province}-{branch})",
        "customer_type": "pharmacy",
        "tier": tier,
        "contact_person": f"{surname}店长",
        "contact_phone": _gen_phone(),
        "address": f"{province}省解放路{random.randint(1,800)}号",
        "province": province,
        "is_vip": is_vip,
    }


def _gen_clinic(template: dict[str, Any], province: str, idx: int) -> dict[str, Any]:
    """生成诊所客户"""
    doctor = random.choice(template["clinics"]["doctors"])
    specialty = random.choice(template["clinics"]["specialties"])
    tier, is_vip = _pick_tier()
    return {
        "customer_id": f"C{idx:05d}",
        "customer_name": f"{doctor}{specialty}诊所",
        "customer_type": "clinic",
        "tier": tier,
        "contact_person": doctor,
        "contact_phone": _gen_phone(),
        "address": f"{province}省人民路{random.randint(1,300)}号",
        "province": province,
        "is_vip": is_vip,
    }


def generate_customers(target_count: int = 200) -> list[dict[str, Any]]:
    """生成客户列表"""
    template_path = Path(__file__).parent.parent / "mock_data" / "customers_template.json"
    with open(template_path, encoding="utf-8") as f:
        template = json.load(f)

    n_hospitals = int(target_count * template["type_ratio"]["hospital"])
    n_pharmacies = int(target_count * template["type_ratio"]["pharmacy"])
    n_clinics = target_count - n_hospitals - n_pharmacies

    customers: list[dict[str, Any]] = []
    idx = 1

    for _ in range(n_hospitals):
        province = random.choice(template["provinces"])
        customers.append(_gen_hospital(template, province, idx))
        idx += 1

    for _ in range(n_pharmacies):
        province = random.choice(template["provinces"])
        customers.append(_gen_pharmacy(template, province, idx))
        idx += 1

    for _ in range(n_clinics):
        province = random.choice(template["provinces"])
        customers.append(_gen_clinic(template, province, idx))
        idx += 1

    random.shuffle(customers)
    return customers


if __name__ == "__main__":
    random.seed(42)
    customers = generate_customers(200)

    out_path = Path(__file__).parent.parent / "mock_data" / "customers.json"
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(customers, f, ensure_ascii=False, indent=2)

    print(f"✅ 生成 {len(customers)} 条客户 → {out_path.name}")

    from collections import Counter
    by_type = Counter(c["customer_type"] for c in customers)
    by_tier = Counter(c["tier"] for c in customers)
    vip_count = sum(1 for c in customers if c["is_vip"])
    print(f"  类型: {dict(by_type)}")
    print(f"  分级: {dict(by_tier)}")
    print(f"  VIP: {vip_count} 个")
