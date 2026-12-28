"""#3 知识库台账去重（根治）。

镜像 upsert：同名多行(历史/竞态遗留)→更新第一行 + 删除其余=自愈去重，台账每份资料恒一行。
价格红线正交：只动镜像行，不碰本地权威库/价格。
"""
from __future__ import annotations

import pytest

from poc_pharma.feishu import kb_board


class _Resp:
    status_code = 200

    def raise_for_status(self):
        pass

    def json(self):
        return {"data": {"items": []}}


class _FakeClient:
    def __init__(self):
        self.puts: list[str] = []
        self.deletes: list[str] = []
        self.posts: list[str] = []

    async def put(self, url, **k):
        self.puts.append(url)
        return _Resp()

    async def delete(self, url, **k):
        self.deletes.append(url)
        return _Resp()

    async def post(self, url, **k):
        self.posts.append(url)
        return _Resp()


class _FC:
    async def get_tenant_access_token(self):
        return "t"

    async def write_bitable_records(self, *a):
        return None


def _wire(monkeypatch, fake, rids):
    monkeypatch.setattr(kb_board._ws, "ledger_app_token", lambda: "app_tok")
    monkeypatch.setattr(kb_board, "_client", lambda: _FC())

    async def _ens(fc, at):
        return "tid"

    async def _find(fc, at, tid, name, scope):
        return list(rids)

    monkeypatch.setattr(kb_board, "_ensure_table", _ens)
    monkeypatch.setattr(kb_board, "_find_records", _find)
    monkeypatch.setattr("poc_pharma.shared.http_client.get_client", lambda: fake)


async def test_upsert_self_heals_duplicate_rows(monkeypatch):
    """台账已有同名 3 行 → 更新第 1 行 + 删掉多余 2 行（收敛成一行）。"""
    fake = _FakeClient()
    _wire(monkeypatch, fake, ["r1", "r2", "r3"])
    ok = await kb_board._upsert({"资料名": "A", "状态": "已入库"}, "A", "公司知识库")
    assert ok
    assert len(fake.puts) == 1                       # 只更新第一行
    assert len(fake.deletes) == 2                    # r2 r3 去重删除
    assert len(fake.posts) == 0                      # 绝不再新建


async def test_upsert_single_row_no_delete(monkeypatch):
    """正常情况只 1 行 → 更新它，不删不建。"""
    fake = _FakeClient()
    _wire(monkeypatch, fake, ["only"])
    await kb_board._upsert({"资料名": "A"}, "A", "公司知识库")
    assert len(fake.puts) == 1 and len(fake.deletes) == 0


async def test_upsert_no_row_creates_one(monkeypatch):
    """无匹配行 → 新建一行（write_bitable_records）。"""
    fake = _FakeClient()
    created = {"n": 0}

    class _FC2(_FC):
        async def write_bitable_records(self, *a):
            created["n"] += 1

    monkeypatch.setattr(kb_board._ws, "ledger_app_token", lambda: "app_tok")
    monkeypatch.setattr(kb_board, "_client", lambda: _FC2())

    async def _ens(fc, at):
        return "tid"

    async def _find(fc, at, tid, name, scope):
        return []

    monkeypatch.setattr(kb_board, "_ensure_table", _ens)
    monkeypatch.setattr(kb_board, "_find_records", _find)
    monkeypatch.setattr("poc_pharma.shared.http_client.get_client", lambda: fake)
    await kb_board._upsert({"资料名": "A"}, "A", "公司知识库")
    assert created["n"] == 1 and len(fake.puts) == 0


async def test_find_records_raises_on_feishu_code_error(monkeypatch):
    """飞书 200+code≠0（token 过期/限流）→抛异常，绝不当"查到空"→盲建重复行。"""
    class _CodeResp:
        status_code = 200

        def raise_for_status(self):
            pass

        def json(self):
            return {"code": 99991663, "msg": "token invalid", "data": {}}

    class _Cli:
        async def get(self, url, **k):
            return _CodeResp()

    monkeypatch.setattr("poc_pharma.shared.http_client.get_client", lambda: _Cli())
    fc = _FC()
    with pytest.raises(RuntimeError):
        await kb_board._find_records(fc, "app_tok", "tid", "资料A", "公司知识库")


if __name__ == "__main__":
    pytest.main([__file__, "-q"])
