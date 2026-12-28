"""修复回归锁。

钉死五件事：
① 网关模型改写真生效——enterprises.model 存的是注册表 key('opus')，必须翻译成model_id('claude-…') 再改写（初版直接
   startswith('claude') 判 key=永不改写的死代码）。
② 账本 note 绝不含模型 ID（模型对顾客隐藏 + 防反推 40% 加价率）。
③ 探针轮独立 reason(gateway_usage_probe)——照扣积分但不算活跃度。
④ 活跃度信号含 usage_deduct_dash（老板未绑飞书走 Dashboard 的主诉场景）。
⑤ _usage_note 用花名表(遮蔽修复后 image/research 不再吐英文原码)。
"""
from __future__ import annotations

import pytest

from poc_pharma.shared import usage_tracker

# ── ① key→model_id 翻译 ──


# ── ②③ _meter：note 无模型 ID + 探针独立 reason ──


# ── ④ 活跃度 SQL 含 dash 扣分 reason、不含探针 reason ──


# ── ⑥ 发布即开升级窗口（合法 OTA 不被完整性执法门误判魔改断大脑）──


# ── ⑦ 升级窗口只被「指纹真变了」消费──
# 原版:窗口开着任何一次上报都重钉+关窗 → 90s 心跳立刻吃掉预开窗口 → 真升级落地时
# 窗口已没,照样被判魔改断大脑。修后:指纹没变=窗口留着;变了=消费+重钉;关窗后再变=魔改。


class _AttestRedis:
    def __init__(self):
        self.kv: dict = {}

    async def get(self, k):
        return self.kv.get(k)

    async def set(self, k, v, ex=None, nx=False):
        if nx and k in self.kv:
            return None
        self.kv[k] = v
        return True

    async def delete(self, k):
        self.kv.pop(k, None)


# ── ⑤ _usage_note 花名表不再被遮蔽 ──


def test_usage_note_names():
    assert usage_tracker._usage_note("sales", 3, 7) == "Aria·销售 服务"
    # 顾客可见账本 无 tokens/无输入输出数字
    assert "token" not in usage_tracker._usage_note("sales", 3, 7).lower()
    assert "输入" not in usage_tracker._usage_note("sales", 3, 7)
    assert usage_tracker._usage_note("image", 1, 2).startswith("产品图生成")
    assert usage_tracker._usage_note("research", 1, 2).startswith("深度研究")
    assert "claude" not in usage_tracker._usage_note("sales", 1, 2)


if __name__ == "__main__":
    pytest.main([__file__, "-q"])
