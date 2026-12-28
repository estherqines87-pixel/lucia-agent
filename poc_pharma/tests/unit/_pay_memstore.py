"""在线充值单测用的内存存储（与 gateway/pay_store.PgStore 同一套语义：入账 / 退款各自原子·事件号唯一·渠道 + 流水号唯一）。"""
from __future__ import annotations


class UniqueViolationError(Exception):
    """替身：与 asyncpg 撞唯一索引时同名同文字（pay_core.is_txn_conflict 认的是索引名）。"""
