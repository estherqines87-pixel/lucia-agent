"""测试：脱敏零残留（属性级）/签名 license 真签真验/内外衔接桥。"""

from __future__ import annotations

import json

from hypothesis import given, settings
from hypothesis import strategies as st

from poc_pharma.shared.desensitize import (
    build_outbound_payload,
    classify_topic,
    residue_check,
    sanitize_text,
)

# ── 脱敏：红线「确认零隐私残留」用属性测试钉死 ──


@settings(max_examples=200, deadline=None)
@given(
    phone=st.from_regex(r"1[3-9]\d{9}", fullmatch=True),
    amount=st.integers(min_value=1, max_value=99_999_999),
    name=st.sampled_from(["王经理", "李店长", "张医生", "刘老板", "陈女士"]),
    org=st.sampled_from(["示例连锁药店B大药房", "仁济医院", "康德诊所", "国控医药公司"]),
    cond=st.sampled_from(["高血压", "糖尿病", "哮喘", "失眠"]),
)
def test_属性_任意组合敏感信息_脱敏后零残留(phone, amount, name, org, cond) -> None:
    raw = f"{org}的{name}（电话{phone}）想采购，预算¥{amount}，他有{cond}想咨询用药"
    clean = sanitize_text(raw)
    assert residue_check(clean) == []          # 机器自检零残留
    assert phone not in clean                  # 电话没了
    assert str(amount) not in clean            # 金额没了
    assert name not in clean and org not in clean and cond not in clean
    for mark in ("[电话]", "[金额]", "[称呼]", "[机构]", "[病情]"):
        assert mark in clean                   # 占位符齐


def test_分类标签_确定性() -> None:
    assert classify_topic("能给几个点返点") == "合规敏感"
    assert classify_topic("阿莫西林有货吗") == "处方药咨询"
    assert classify_topic("想长期采购合作") == "采购合作"
    assert classify_topic("维生素C片多少钱") == "价格咨询"
    assert classify_topic("今天天气不错") == "其它"


def test_出境产物_只有三类_有残留样本直接丢弃(monkeypatch) -> None:
    msgs = ["维生素C片多少钱", "13812345678 联系我", "想谈代理"]
    payload = build_outbound_payload("某药企", msgs, {"calls": 3})
    assert set(payload.keys()) == {"tenant", "kind", "metrics", "topic_distribution", "samples"}
    joined = json.dumps(payload, ensure_ascii=False)
    assert "13812345678" not in joined  # 电话绝不出境
    # 假设脱敏被破坏（残留检测兜底）：样本应被丢弃而不是带残留出境
    monkeypatch.setattr("poc_pharma.shared.desensitize.sanitize_text", lambda t: t)
    payload2 = build_outbound_payload("某药企", ["打 13812345678"], {})
    assert payload2["samples"] == []  # 宁可不出境


# ── 签名 license：真签真验（密钥临时生成，不碰真实 keys/）──


def test_license_真签真验_改一字即失效(tmp_path) -> None:
    from poc_pharma.agents.concierge.license import canonical_payload, verify_license_file
    from poc_pharma.sovereign_bridge.signing import generate_keypair, sign_content

    priv, pub = generate_keypair()
    pub_path = tmp_path / "pub.pem"
    pub_path.write_bytes(pub)
    payload = {"license_id": "LIC-test", "tenant": "测试药业", "expires": "2099-12-31"}
    doc = {"payload": payload, "signature": sign_content(priv, canonical_payload(payload))}
    lic = tmp_path / "license.json"
    lic.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    ok, reason = verify_license_file(str(lic), str(pub_path))
    assert ok is True and "2099-12-31" in reason
    # 篡改租户名（想把 license 挪给别家用）→ 验签失败
    doc2 = {"payload": {**payload, "tenant": "李鬼药业"}, "signature": doc["signature"]}
    lic.write_text(json.dumps(doc2, ensure_ascii=False), encoding="utf-8")
    ok2, reason2 = verify_license_file(str(lic), str(pub_path))
    assert ok2 is False and "签名校验失败" in reason2
    # 过期 license → 停用（停付停用的机制本体）
    payload3 = {"license_id": "LIC-old", "tenant": "测试药业", "expires": "2020-01-01"}
    doc3 = {"payload": payload3, "signature": sign_content(priv, canonical_payload(payload3))}
    lic.write_text(json.dumps(doc3, ensure_ascii=False), encoding="utf-8")
    ok3, reason3 = verify_license_file(str(lic), str(pub_path))
    assert ok3 is False and "到期" in reason3


# ── 内外衔接桥：上报双落地 ──


async def test_上报门_告警与台账双落地(monkeypatch) -> None:
    from poc_pharma.agents.concierge import external_gate

    calls = {"ledger": None}

    async def fake_lead(category, message, session_id, contact=""):
        calls["ledger"] = (category, contact)

    monkeypatch.setattr(
        "poc_pharma.agents.concierge.lead_bridge.record_external_lead", fake_lead
    )
    monkeypatch.delenv("FEISHU_ONCALL_WEBHOOK", raising=False)  # 告警路免网络
    await external_gate.report_inside("bulk", "想做你们的区域代理", "web_x", contact="13900001111")
    assert calls["ledger"] == ("bulk", "13900001111")  # 线索真实落进台账路径
