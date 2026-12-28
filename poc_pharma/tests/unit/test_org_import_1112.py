"""组织架构·表格导入（第 14 节 测试清单）。

锁：①三家预设猜列（自造样表·各两种表头写法）+「其他」全靠同义词 + 表头不在第一行 + CSV GBK；
②部门路径拆级 / 去公司名 / 多部门取主部门 / 改名认同一部门；③上级四种写法；对不上 / 两上级 / 同名 / 一账号多行 /
上级是自己 / 循环 → 需处理，未处理完不能确认；④对人：HMAC 对上账号、上次导入认人、姓名只作建议；不存手机邮箱明文；
⑤重导只显示变化、同一文件回到原预览、撤销恢复快照、撤销后又改过则拒；⑥不建 / 停用账号、不改角色；
⑦解析安全：宏、公式、超大、压缩炸弹、5000 行上限、导出 CSV 防公式注入；⑧多租户。数据全是自造的。
"""
from __future__ import annotations

import copy
import csv
import io
import zipfile
from datetime import timedelta

import pytest

from poc_pharma.shared import org
from poc_pharma.shared import org_import as oi
from poc_pharma.tests.unit import _org_fakedb as fk

BOSS = {"user_id": 1, "account": "13900000001", "role": "boss", "enterprise_id": 1, "name": "老王"}
PLAIN = ("13900000001", "13800000003", "138-0000-0004", "13800000004", "zhangmin@corp.com", "13700000005",
         "sunli@corp.com", "18600000099")


_XLSX_CACHE: dict[str, bytes] = {}


def _xlsx(rows: list[list[object]]) -> bytes:
    """同样的行 → 同一份字节（openpyxl 把生成时刻写进文件属性与压缩包条目，两次生成跨过整秒就成了「另一个文件」——「同一文件回
    到原预览」那条测试在发版推送时偶发失败·真实场景里同一文件本来就是同一份字节）。"""
    key = repr(rows)
    if key in _XLSX_CACHE:
        return _XLSX_CACHE[key]
    _XLSX_CACHE[key] = data = _xlsx_build(rows)
    return data


def _xlsx_build(rows: list[list[object]]) -> bytes:
    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    for r in rows:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _csv(rows: list[list[object]], enc: str = "utf-8") -> bytes:
    buf = io.StringIO()
    csv.writer(buf).writerows(rows)
    return buf.getvalue().encode(enc)


FEISHU = [
    ["说明：本表由管理后台导出，请勿修改表头"],
    ["姓名", "用户ID", "联系手机", "工作邮箱", "部门", "直属上级", "职务"],
    ["老王", "u001", 13900000001, "", "明日科技有限公司", "", "总经理"],
    ["张敏", "u002", "", "zhangmin@corp.com", "明日科技有限公司/销售部", "老王", "销售总监"],
    ["李伟", "u003", "13800000003", "", "明日科技有限公司/销售部/华南组", "张敏（u002）", "组长"],
    ["王芳", "u004", "138-0000-0004", "", "明日科技有限公司/销售部/华南组;明日科技有限公司/市场部",
     "张敏<zhangmin@corp.com>", "销售"],
    ["赵强", "u005", "13700000005", "", "明日科技有限公司/市场部", "zhangmin@corp.com", "专员"],
    ["孙丽", "u006", "", "", "明日科技有限公司/市场部", "赵强", "实习生"],
]


@pytest.fixture
def fdb(monkeypatch):
    monkeypatch.delenv("CONVO_ENC_KEY", raising=False)
    from poc_pharma.shared import field_crypto
    field_crypto._reset_for_test()
    db, _r = fk.install(monkeypatch)
    db.enterprises[1] = "明日科技有限公司"
    db.enterprises[2] = "别家公司"
    db.add_user(1, 1, "13900000001", "老王", role="boss")
    db.add_user(2, 1, "ZhangMin@corp.com", "张敏", role="manager")
    db.add_user(3, 1, "13800000003", "李伟")
    db.add_user(4, 1, "13800000004", "王芳")
    db.add_user(6, 1, "sunli@corp.com", "孙丽")
    db.add_user(9, 2, "18600000099", "别家老板", role="boss")
    yield db
    field_crypto._reset_for_test()


async def _upload_map(db, rows=FEISHU, platform="feishu", fmt="xlsx", eid=1, **opts):
    raw = _xlsx(rows) if fmt == "xlsx" else _csv(rows)
    up = await oi.upload(eid, 1, platform, f"org.{fmt}", raw)
    m = await oi.map_columns(eid, 1, up["batch_id"], up["guess"], opts)
    return up, m


def _people_by_name(db, eid=1):
    return {p["display_name"]: p for p in db.people.values() if p["enterprise_id"] == eid}


# ── ① 猜列 / 表头 / 编码 ─────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("platform,header,want", [
    ("feishu", ["姓名", "用户ID", "联系手机", "工作邮箱", "部门", "直属上级", "职务"],
     {"name": "姓名", "key": "用户ID", "mobile": "联系手机", "email": "工作邮箱", "dept": "部门", "manager": "直属上级",
      "title": "职务"}),
    ("feishu", ["姓名*", "User ID", "手机号码", "企业邮箱", "部门（必填）", "直接上级", "职位"],
     {"name": "姓名*", "key": "User ID", "mobile": "手机号码", "email": "企业邮箱", "dept": "部门（必填）",
      "manager": "直接上级", "title": "职位"}),
    ("wecom", ["姓名", "账号", "别名", "职务", "部门", "性别", "手机", "座机", "个人邮箱"],
     {"name": "姓名", "key": "账号", "title": "职务", "dept": "部门", "mobile": "手机", "email": "个人邮箱"}),
    ("wecom", ["姓名", "帐号", "部门", "手机号", "邮箱", "直属上级", "账号状态"],
     {"name": "姓名", "key": "帐号", "dept": "部门", "mobile": "手机号", "email": "邮箱", "manager": "直属上级",
      "status": "账号状态"}),
    ("dingtalk", ["姓名", "工号", "手机号", "部门", "职位", "邮箱", "部门主管"],
     {"name": "姓名", "key": "工号", "mobile": "手机号", "dept": "部门", "title": "职位", "email": "邮箱",
      "dept_head": "部门主管"}),
    ("dingtalk", ["员工姓名", "工号", "手机", "所属部门", "岗位", "主管", "主部门"],
     {"name": "员工姓名", "key": "工号", "mobile": "手机", "dept": "所属部门", "title": "岗位", "dept_head": "主管",
      "main_dept": "主部门"}),
    ("other", ["Name", "Employee ID", "Email", "Department", "Manager", "Title"],
     {"name": "Name", "key": "Employee ID", "email": "Email", "dept": "Department", "manager": "Manager",
      "title": "Title"}),
])
def test_三家预设与其他_两种表头写法都猜得对(platform, header, want):
    assert oi.guess_columns(header, platform) == want


def test_表头不在第一行_CSV认GBK():
    rows = [["本表说明：姓名必填"], [], ["姓名", "工号", "部门"], ["张三", "A1", "研发部"]]
    hm = oi.make_hm("p", 1)
    for enc in ("gbk", "utf-8"):
        raw = _csv(rows, enc)
        got, _w = oi.read_rows(raw, "x.csv")
        t = oi.build_table(got, hm)
        assert t["header_row"] == 3 and t["columns"] == ["姓名", "工号", "部门"]
        assert t["rows"] == [{"n": 4, "c": ["张三", "A1", "研发部"]}]
    with pytest.raises(oi.OrgImportError) as e:
        oi.build_table([["a", "b"]] * 12, hm)
    assert e.value.key == "no_header"


def test_xls旧格式友好拒收_不新增依赖():
    with pytest.raises(oi.OrgImportError) as e:
        oi.read_rows(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 100, "a.xls")
    assert e.value.key == "xls" and "另存为 .xlsx" in e.value.message
    import pathlib
    req = (pathlib.Path(oi.__file__).parents[2] / "requirements.txt").read_text(encoding="utf-8")
    assert "xlrd" not in req


# ── ⑦ 解析安全 ───────────────────────────────────────────────────────────────────────────
def test_宏忽略_公式不计算():
    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["姓名", "工号", "备注"])
    ws.append(["张三", "A1", "=1+1"])
    ws.append(["李四", "A2", '=HYPERLINK("http://evil.example","点我")'])
    buf = io.BytesIO()
    wb.save(buf)
    src = zipfile.ZipFile(io.BytesIO(buf.getvalue()))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for i in src.infolist():
            z.writestr(i, src.read(i.filename))
        z.writestr("xl/vbaProject.bin", b"Attribute VB_Name = \"evil\"\nShell \"calc\"")
    rows, warns = oi.read_rows(out.getvalue(), "a.xlsm")
    assert "macro" in warns
    assert rows[1] == ["张三", "A1", ""] and rows[2] == ["李四", "A2", ""]     # 只取存好的结果；没有就是空，绝不计算


def test_超大_压缩炸弹_5000行上限():
    with pytest.raises(oi.OrgImportError) as e:
        oi.read_rows(b"x" * (oi.MAX_BYTES + 1), "a.csv")
    assert e.value.key == "too_big"
    bomb = io.BytesIO()
    with zipfile.ZipFile(bomb, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("xl/worksheets/sheet1.xml", b"\0" * (20 * 1024 * 1024))
    assert len(bomb.getvalue()) < oi.MAX_BYTES
    with pytest.raises(oi.OrgImportError) as e:
        oi.read_rows(bomb.getvalue(), "a.xlsx")
    assert e.value.key == "zip_bomb"
    evil = io.BytesIO()
    with zipfile.ZipFile(evil, "w") as z:
        z.writestr("../../etc/passwd", b"x")
    with pytest.raises(oi.OrgImportError) as e:
        oi.read_rows(evil.getvalue(), "a.xlsx")
    assert e.value.key == "zip_bomb"
    big = [["姓名", "工号"]] + [[f"人{i}", f"A{i}"] for i in range(oi.MAX_ROWS + 1)]
    rows, _w = oi.read_rows(_csv(big), "a.csv")
    with pytest.raises(oi.OrgImportError) as e:
        oi.build_table(rows, oi.make_hm("p", 1))
    assert e.value.key == "too_many_rows"
    ok = [["姓名", "工号"]] + [[f"人{i}", f"A{i}"] for i in range(oi.MAX_ROWS)]
    rows, _w = oi.read_rows(_csv(ok), "a.csv")
    assert len(oi.build_table(rows, oi.make_hm("p", 1))["rows"]) == oi.MAX_ROWS


def test_手机邮箱一进来就换成记号_不管在哪一列():
    hm = oi.make_hm("pep", 1)
    s = oi.tokenize("张敏<ZhangMin@corp.com> 138-0000-0004 +60 12-345 6789、010-12345678 工号A1 工号20230001", hm)
    for raw in ("ZhangMin@corp.com", "138-0000-0004", "13800000004", "12-345 6789", "12345678"):
        assert raw not in s
    assert "工号A1" in s and "张敏<" in s and "工号20230001" in s      # 8 位以内的工号不动
    assert oi.display(s).startswith("张敏<Z***@corp.com> 138****0004 601****6789、010****5678 ")
    kinds = [k for k, _h in oi.tokens_of(s)]
    assert kinds == ["e", "m", "p", "p"]
    # 与账号表同一口径：大小写 / 横线 / +86 都对得上
    assert oi.tokens_of(oi.tokenize("+86 138 0000 0004", hm))[0][1] == hm(*oi.account_canon("13800000004"))
    assert len(oi.tokens_of(oi.tokenize("+60 12-345 6789 010-12345678", hm))) == 1   # 连在一起分不开 → 整段一个记号
    assert oi.tokens_of(oi.tokenize("zhangmin@CORP.com", hm))[0][1] == hm(*oi.account_canon("ZhangMin@corp.com"))
    # 不同企业同一个号码 → 不同 HMAC（按企业分域）
    assert oi.make_hm("pep", 2)("m", "13800000004") != hm("m", "13800000004")


def test_导出差异CSV防公式注入():
    assert oi._csv_cell("=HYPERLINK(1)") == "'=HYPERLINK(1)" and oi._csv_cell("+1") == "'+1"
    assert oi._csv_cell("-2") == "'-2" and oi._csv_cell("@x") == "'@x" and oi._csv_cell("张三") == "张三"


# ── ② ③ ④ 主流程：部门 / 上级 / 对人 ───────────────────────────────────────────────────────
async def test_部门拆级_去公司名_多部门取主部门_上级四种写法_对人(fdb):
    up, m = await _upload_map(fdb)
    assert up["header_row"] == 2 and up["rows"] == 6 and up["stage"] == "uploaded"
    assert up["sample"][0]["联系手机"] == "139****0001"                 # 前 5 行预览：手机打码
    plan = m["plan"]
    assert plan["options"]["strip_root"] is True and plan["options"]["root_candidate"] == "明日科技有限公司"
    assert plan["summary"]["unresolved"] == 0 and plan["summary"]["new"] == 6
    new = {x["name"]: x for x in plan["groups"]["new"]}
    assert new["王芳"]["dept"] == "销售部 / 华南组"                      # 多部门：第一个是主部门
    assert new["李伟"]["manager"] == "张敏"                             # ②「姓名（工号）」
    assert new["王芳"]["manager"] == "张敏"                             # ②「姓名<邮箱>」
    assert new["赵强"]["manager"] == "张敏"                             # ① 邮箱
    assert new["张敏"]["manager"] == "老王" and new["孙丽"]["manager"] == "赵强"   # ③ 姓名
    assert new["老王"]["account"] == "linked" and new["张敏"]["account"] == "linked"   # 手机 / 邮箱 HMAC 对上账号
    assert new["王芳"]["account"] == "linked"                           # 138-0000-0004 规范化后也对上
    assert new["赵强"]["account"] == "placeholder"
    assert new["孙丽"]["account"] == "suggest" and new["孙丽"]["suggest"] == "孙丽"   # 姓名只作建议·默认不对上
    deps = sorted(x["path"] for x in plan["groups"]["departments"])
    assert deps == ["市场部", "销售部", "销售部 / 华南组"]
    out = await oi.apply(1, 1, up["batch_id"], [], [])
    assert out["applied"]["new_people"] == 6 and out["applied"]["new_depts"] == 3
    ppl = _people_by_name(fdb)
    assert ppl["孙丽"]["user_id"] is None                               # 建议没确认 = 占位
    assert ppl["老王"]["user_id"] == 1 and ppl["老王"]["manager_person_id"] is None
    assert ppl["李伟"]["manager_person_id"] == ppl["张敏"]["person_id"]
    assert ppl["张敏"]["manager_person_id"] == ppl["老王"]["person_id"]
    d = {x["name"]: x for x in fdb.depts.values()}
    assert d["华南组"]["parent_id"] == d["销售部"]["dept_id"] and d["销售部"]["parent_id"] is None
    assert ppl["王芳"]["dept_id"] == d["华南组"]["dept_id"] and ppl["王芳"]["extra_dept_ids"] == [d["市场部"]["dept_id"]]
    assert ppl["李伟"]["title"] == "组长"
    assert all(len(h) == 64 for p in ppl.values() for h in p["match_hashes"])
    assert {b["status"] for b in fdb.batches.values()} == {"applied"}
    assert fdb.templates[(1, "feishu")]                                 # 列对应存成模板


async def test_确认姓名建议才对上账号(fdb):
    up, m = await _upload_map(fdb)
    row = next(x["row"] for x in m["plan"]["groups"]["new"] if x["name"] == "孙丽")
    r = await oi.resolve(1, 1, up["batch_id"], f"link:{row}", "link")
    assert next(x for x in r["plan"]["groups"]["new"] if x["name"] == "孙丽")["account"] == "linked"
    with pytest.raises(oi.OrgImportError):
        await oi.resolve(1, 1, up["batch_id"], f"link:{row}", "瞎选")
    await oi.apply(1, 1, up["batch_id"], [], [])
    assert _people_by_name(fdb)["孙丽"]["user_id"] == 6


CONFLICT_ROWS = [
    ["Name", "Employee ID", "Email", "Department", "Manager"],
    ["Amy", "E1", "amy@x.com", "R&D", "Nobody Here"],             # 对不上
    ["Bob", "E2", "bob@x.com", "R&D", "Cat;Dan"],                  # 两上级
    ["Cat", "E3", "", "R&D", ""],
    ["Dan", "E4", "", "R&D", ""],
    ["Eve", "E5", "", "R&D", "Dup"],                               # 同名多人
    ["Dup", "E6", "", "R&D", ""],
    ["Dup", "E7", "", "Ops", ""],
    ["Fay", "E8", "", "R&D", "E8"],                                # 上级是自己
    ["Gus", "E9", "same@x.com", "R&D", ""],                        # 一个账号对上两行
    ["Hal", "E10", "same@x.com", "R&D", ""],
    ["Ivy", "E11", "", "R&D", "Jon"],                              # 循环
    ["Jon", "E12", "", "R&D", "Ivy"],
]


async def test_需处理_未处理完不能确认_逐条处理后可确认(fdb):
    fdb.add_user(20, 1, "same@x.com", "共用账号")
    up, m = await _upload_map(fdb, CONFLICT_ROWS, platform="other", fmt="csv")
    kinds = sorted(c["kind"] for c in m["plan"]["conflicts"] if not c["auto"])
    assert kinds == ["acct", "cycle", "cycle", "dupname", "missing", "self", "two"]
    assert m["plan"]["summary"]["unresolved"] == 7
    before = copy.deepcopy((fdb.people, fdb.depts))
    with pytest.raises(oi.OrgImportError) as e:
        await oi.apply(1, 1, up["batch_id"], [], [])
    assert e.value.key == "unresolved" and (fdb.people, fdb.depts) == before
    rows = {x[1]: x[0] for x in m["plan"]["rows_index"]}
    cid = {c["kind"] + (str(c["row"]) if c["kind"] == "cycle" else ""): c["id"] for c in m["plan"]["conflicts"]}
    plan = (await oi.resolve(1, 1, up["batch_id"], cid["missing"], "none"))["plan"]
    plan = (await oi.resolve(1, 1, up["batch_id"], cid["two"], f"row:{rows['Cat']}"))["plan"]
    dup_rows = [o["row"] for o in next(c for c in plan["conflicts"] if c["kind"] == "dupname")["options"] if "row" in o]
    plan = (await oi.resolve(1, 1, up["batch_id"], cid["dupname"], f"row:{dup_rows[0]}"))["plan"]
    plan = (await oi.resolve(1, 1, up["batch_id"], cid["self"], "none"))["plan"]
    plan = (await oi.resolve(1, 1, up["batch_id"], cid["acct"], f"row:{rows['Gus']}"))["plan"]
    cyc = [c for c in plan["conflicts"] if c["kind"] == "cycle"]
    plan = (await oi.resolve(1, 1, up["batch_id"], cyc[0]["id"], "none"))["plan"]
    assert plan["summary"]["unresolved"] == 0, [c for c in plan["conflicts"] if c["choice"] is None]
    with pytest.raises(oi.OrgImportError):
        await oi.resolve(1, 1, up["batch_id"], "c:mgr:999", "none")
    await oi.apply(1, 1, up["batch_id"], [], [])
    ppl = _people_by_name(fdb)
    assert ppl["Bob"]["manager_person_id"] == ppl["Cat"]["person_id"]
    assert ppl["Bob"]["dotted_person_id"] == ppl["Dan"]["person_id"]          # 另一个记第二上级
    assert ppl["Amy"]["manager_person_id"] is None and ppl["Fay"]["manager_person_id"] is None
    assert ppl["Gus"]["user_id"] == 20 and ppl["Hal"]["user_id"] is None
    assert {ppl["Ivy"]["manager_person_id"], ppl["Jon"]["manager_person_id"]} - {None} != set() and \
        None in {ppl["Ivy"]["manager_person_id"], ppl["Jon"]["manager_person_id"]}


async def test_老板被写了上级_提示并忽略_不挡确认(fdb):
    rows = [["姓名", "工号", "手机", "直属上级"], ["老王", "u1", "13900000001", "李伟"], ["李伟", "u3", "13800000003", "老王"]]
    up, m = await _upload_map(fdb, rows, platform="dingtalk", fmt="csv")
    c = next(c for c in m["plan"]["conflicts"] if c["kind"] == "boss")
    assert c["auto"] and c["choice"] == "ignore" and m["plan"]["summary"]["unresolved"] == 0
    await oi.apply(1, 1, up["batch_id"], [], [])
    ppl = _people_by_name(fdb)
    assert ppl["老王"]["manager_person_id"] is None and ppl["李伟"]["manager_person_id"] == ppl["老王"]["person_id"]


async def test_按部门主管推上级_默认不勾_勾了逐条列出(fdb):
    rows = [["姓名", "工号", "部门", "部门主管"], ["甲", "1", "销售部", "甲"], ["乙", "2", "销售部", "甲"],
            ["丙", "3", "销售部/华南组", "乙"], ["丁", "4", "销售部/华南组", "乙"]]
    up, m = await _upload_map(fdb, rows, platform="dingtalk", fmt="csv")
    assert all(x["manager"] == "" for x in m["plan"]["groups"]["new"])     # 默认不推
    m2 = await oi.map_columns(1, 1, up["batch_id"], up["guess"], {"infer_from_dept_head": True})
    new = {x["name"]: x for x in m2["plan"]["groups"]["new"]}
    assert new["乙"]["manager"] == "甲" and new["乙"]["inferred"]
    assert new["丙"]["manager"] == "乙" and new["丁"]["manager"] == "乙"
    assert new["甲"]["manager"] == ""                                      # 主管本人：上一级没有主管 → 向老板汇报


async def test_改名认同一部门_重导只显示变化_同一文件回到原预览(fdb):
    up, _m = await _upload_map(fdb)
    await oi.apply(1, 1, up["batch_id"], [], [])
    rows2 = copy.deepcopy(FEISHU)
    rows2[4][4] = "明日科技有限公司/销售部/华南大区"                            # 华南组改名
    rows2[5][4] = "明日科技有限公司/销售部/华南大区;明日科技有限公司/市场部"
    rows2[4][6] = "高级组长"                                               # 李伟职务变化
    del rows2[7]                                                           # 孙丽不在了 → 离开
    rows2.append(["周涛", "u007", "18600000007", "", "明日科技有限公司/市场部", "老王", "专员"])
    up2, m2 = await _upload_map(fdb, rows2)
    g = m2["plan"]["groups"]
    assert [x["kind"] for x in g["departments"]] == ["rename"] and g["departments"][0]["to"] == "华南大区"
    assert [x["name"] for x in g["title"]] == ["李伟"] and g["title"][0]["to"] == "高级组长"
    assert [x["name"] for x in g["leave"]] == ["孙丽"] and g["leave"][0]["reason"] == "missing"
    assert [x["name"] for x in g["new"]] == ["周涛"]
    assert g["manager"] == [] and g["dept"] == []                          # 改名不算换部门
    assert m2["plan"]["summary"]["unchanged"] == 4 and m2["plan"]["summary"]["unresolved"] == 0   # 老王 / 张敏 / 王芳 / 赵强没变
    again = await oi.upload(1, 1, "feishu", "org.xlsx", _xlsx(rows2))
    assert again["resumed"] and again["batch_id"] == up2["batch_id"] and again["stage"] == "mapped"
    dept_id = next(d for d in fdb.depts.values() if d["name"] == "华南组")["dept_id"]
    await oi.apply(1, 1, up2["batch_id"], [], [])
    assert fdb.depts[dept_id]["name"] == "华南大区"                          # 同一个部门（编号不变）
    assert _people_by_name(fdb)["孙丽"]["status"] == "left"


async def test_排除条目_只动勾上的(fdb):
    up, m = await _upload_map(fdb)
    ex = [x["id"] for x in m["plan"]["groups"]["new"] if x["name"] in ("孙丽",)]
    ex += [x["id"] for x in m["plan"]["groups"]["departments"] if x["path"] == "市场部"]
    with pytest.raises(oi.OrgImportError) as e:
        await oi.apply(1, 1, up["batch_id"], ["new:999"], [])
    assert e.value.key == "bad_item"
    await oi.apply(1, 1, up["batch_id"], ex, [])
    ppl = _people_by_name(fdb)
    assert "孙丽" not in ppl and "市场部" not in {d["name"] for d in fdb.depts.values()}
    assert ppl["赵强"]["dept_id"] is None and ppl["王芳"]["extra_dept_ids"] == []


async def test_撤销恢复快照_之后又改过则拒_超7天拒(fdb):
    up, _m = await _upload_map(fdb)
    await oi.apply(1, 1, up["batch_id"], [], [])
    after1 = copy.deepcopy((fdb.people, fdb.depts))
    rows2 = copy.deepcopy(FEISHU)
    rows2[4][4] = "明日科技有限公司/销售部/华南大区"
    rows2[4][5] = "老王"
    del rows2[7]
    rows2.append(["周涛", "u007", "18600000007", "", "明日科技有限公司/研发部", "老王", "专员"])
    up2, _m2 = await _upload_map(fdb, rows2)
    await oi.apply(1, 1, up2["batch_id"], [], [])
    assert (fdb.people, fdb.depts) != after1
    batches = await oi.list_batches(1)
    assert [b["can_undo"] for b in batches] == [True, False]
    await oi.undo(1, 1, up2["batch_id"])

    def strip(state):
        ppl, deps = state
        return ({k: {c: v for c, v in p.items() if c not in ("updated_at", "updated_by", "left_at")} for k, p in ppl.items()},
                {k: {c: v for c, v in d.items() if c not in ("updated_at",)} for k, d in deps.items()})
    assert strip((fdb.people, fdb.depts)) == strip(after1)
    with pytest.raises(oi.OrgImportError) as e:
        await oi.undo(1, 1, up2["batch_id"])
    assert e.value.key == "undo_not_applied"
    up3, _ = await _upload_map(fdb, rows2)
    await oi.apply(1, 1, up3["batch_id"], [], [])
    zhou = _people_by_name(fdb)["周涛"]["person_id"]
    await org.save_person(1, 1, {"title": "改过了"}, person_id=zhou)       # 之后有新改动
    with pytest.raises(oi.OrgImportError) as e:
        await oi.undo(1, 1, up3["batch_id"])
    assert e.value.key == "undo_changed"
    assert [b["can_undo"] for b in await oi.list_batches(1)][0] is False
    b = fdb.batches[up3["batch_id"]]
    b["applied_at"] = b["applied_at"] - timedelta(days=8)
    with pytest.raises(oi.OrgImportError) as e:
        await oi.undo(1, 1, up3["batch_id"])
    assert e.value.key == "undo_expired"


async def test_预览24小时过期清空_快照7天清空(fdb):
    up, _m = await _upload_map(fdb)
    fdb.batches[up["batch_id"]]["created_at"] -= timedelta(hours=25)
    assert await oi.purge() == 1
    b = fdb.batches[up["batch_id"]]
    assert b["status"] == "expired" and b["preview_enc"] == ""
    with pytest.raises(oi.OrgImportError) as e:
        await oi.map_columns(1, 1, up["batch_id"], up["guess"], {})
    assert e.value.key == "expired"
    up2, _ = await _upload_map(fdb, FEISHU[:4])
    await oi.apply(1, 1, up2["batch_id"], [], [])
    fdb.batches[up2["batch_id"]]["applied_at"] -= timedelta(days=8)
    await oi.purge()
    assert fdb.batches[up2["batch_id"]]["before_enc"] == ""


# ── ④ 隐私：库里没有手机 / 邮箱明文；⑥ 不碰账号 ─────────────────────────────────────────────
async def _full_cycle(db):
    up, _m = await _upload_map(db)
    await oi.apply(1, 1, up["batch_id"], [], [])
    rows2 = copy.deepcopy(FEISHU)
    rows2.append(["周涛", "u007", "18600000099", "", "明日科技有限公司/市场部", "老王", "专员"])
    up2, m2 = await _upload_map(db, rows2)
    await oi.diff_csv(1, up2["batch_id"])
    await oi.apply(1, 1, up2["batch_id"], [], [])
    await oi.undo(1, 1, up2["batch_id"])
    up3, _ = await _upload_map(db, rows2)
    await oi.discard(1, 1, up3["batch_id"])


@pytest.mark.parametrize("with_key", [False, True])
async def test_库里写入的值里没有手机邮箱明文(fdb, monkeypatch, with_key):
    from poc_pharma.shared import field_crypto
    if with_key:
        from cryptography.fernet import Fernet
        monkeypatch.setenv("CONVO_ENC_KEY", Fernet.generate_key().decode())
    field_crypto._reset_for_test()
    await _full_cycle(fdb)
    blob = repr(fdb.writes) + repr(fdb.people) + repr(fdb.depts) + repr(fdb.batches) + repr(fdb.templates) \
        + repr(fdb.audit)
    for raw in PLAIN:
        assert raw not in blob, raw
    assert raw.lower() not in blob.lower()
    if with_key:
        assert all(b["preview_enc"] == "" or b["preview_enc"].startswith("enc:") for b in fdb.batches.values())


async def test_导入前后账号表逐行不变_不建不停不改角色(fdb):
    before = copy.deepcopy(fdb.users)
    await _full_cycle(fdb)
    assert fdb.users == before
    for sql in set(fdb.all_sql):
        s = " ".join(sql.split()).upper()
        assert not any(w in s for w in ("UPDATE APP_USERS", "INSERT INTO APP_USERS", "DELETE FROM APP_USERS")), sql
    import pathlib
    for mod in (oi, org):
        src = pathlib.Path(mod.__file__).read_text(encoding="utf-8").upper()
        assert "UPDATE APP_USERS" not in src and "INSERT INTO APP_USERS" not in src and "DELETE FROM APP_USERS" not in src


async def test_一并停用只停勾上的离开者_走停用员工同一函数(fdb, monkeypatch):
    from poc_pharma import dashboard_api, org_api
    up, _m = await _upload_map(fdb)
    await oi.apply(1, 1, up["batch_id"], [], [])
    rows2 = [r for r in FEISHU if not (len(r) > 1 and r[1] == "u003")]   # 李伟不在了
    up2, m2 = await _upload_map(fdb, rows2)
    assert [x["user_id"] for x in m2["plan"]["groups"]["leave"]] == [3]
    called = []

    async def _disable(body, user):
        called.append((int(body.user_id), user["user_id"]))
        return {"ok": True}
    monkeypatch.setattr(dashboard_api, "disable_employee", _disable)
    with pytest.raises(Exception) as e:
        await org_api.org_import_apply(up2["batch_id"], org_api.ImportApplyBody(also_disable_uids=[4]), BOSS)
    assert getattr(e.value, "status_code", 0) == 400 and called == []    # 王芳不在离开名单里 → 拒，一个都不停
    out = await org_api.org_import_apply(up2["batch_id"], org_api.ImportApplyBody(also_disable_uids=[3]), BOSS)
    assert called == [(3, 1)] and out["disabled"] == [3]
    assert fdb.users[3]["status"] == "active"                            # 账号表本身导入从来不碰（停用是那个函数的事）


# ── ⑧ 多租户 ─────────────────────────────────────────────────────────────────────────────
async def test_多租户_别家企业看不到也改不了导入批次(fdb):
    up, _m = await _upload_map(fdb)
    for call in (oi.map_columns(2, 9, up["batch_id"], up["guess"], {}), oi.apply(2, 9, up["batch_id"], [], []),
                 oi.discard(2, 9, up["batch_id"]), oi.get_batch(2, up["batch_id"]), oi.undo(2, 9, up["batch_id"])):
        with pytest.raises(oi.OrgImportError) as e:
            await call
        assert e.value.status == 404
    assert await oi.list_batches(2) == []
    # 别家企业上传同一份文件：不会回到 1 号企业的预览，账号也只按自己企业对
    up2 = await oi.upload(2, 9, "feishu", "org.xlsx", _xlsx(FEISHU))
    assert up2["batch_id"] != up["batch_id"] and not up2["resumed"]
    m2 = await oi.map_columns(2, 9, up2["batch_id"], up2["guess"], {})
    assert all(x["account"] != "linked" for x in m2["plan"]["groups"]["new"])
