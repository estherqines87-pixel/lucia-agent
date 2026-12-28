"""客户退订演练：数据导出和删除流程，先拿演示企业完整演练一遍。

两种：
- **完整演练**（只对演示 / 练习企业·服务方后台发起·再验身）：
    1. 导出：调用「数据一键导出」**同一个函数**（`dashboard_api.export_all_data`·以这家演示企业的老板身份）生成真实的导出包，清点里面有什么
       （知识库原件 / 文本、自动记忆、经验沉淀、主题页·README）——清点完立刻删掉临时文件；
    2. 删除前清单：`enterprise_wipe.plan`（按企业逐表计数·保留表单列）；
    3. 真删：`enterprise_wipe.execute`（只认登记过的演示企业）；
    4. 核对：再清点一遍，应删的表一行不剩才算「通过」；留着的表（积分流水 / 用量记账 / 审计链 / 查毒记录）列明为什么留；
    5. 默认演练完重建老板账号（新密码只给一次）并重新灌演示数据（`demo_enterprise.restore_after_drill`），演示企业还能接着用。
- **删除预演**（老板对自己的真实企业·只读）：只出删除前清单与保留说明，**绝不删除**。每次演练记一条演练记录（
drill_runs·kind=exit）。不碰任何价格、价格红线逻辑；清单只有表名与行数，不含客户原文。
"""
from __future__ import annotations

import os
import zipfile
from typing import Any

RETAIN_WHY: dict[str, str] = {
    "points_ledger": "积分流水（计费凭据）", "vendor_usage": "用量记录（对账用）", "audit_log": "审计记录（只追加·法定留存）",
    "audit_chain_head": "审计记录链头", "file_scan_log": "查毒记录（安全台账）", "enterprises": "企业行本身（改成停用，不删）",
    "demo_enterprises": "演示企业登记", "drill_runs": "演练记录", "incident_ledger": "事件台账",
    "data_snapshots": "数据快照（防改动的历史底稿·只有老板能删且每次删除都留记录·到期自动清）",
}
MSG: dict[str, str] = {
    "not_demo": "完整演练只能对演示或练习企业做（会真的删除数据）",
    "real_note": "这是删除预演：只列出会删哪些数据，不会删除任何东西。真实企业的退订删除流程还没定，定了以后才会开放。",
    "residual": "删完还有数据没清干净",
}


async def _export_inventory(eid: int) -> dict[str, Any]:
    """以这家（演示）企业老板身份调用导出函数，清点导出包。临时文件当场删。"""
    from poc_pharma import dashboard_api
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        boss = await conn.fetchrow("SELECT user_id, account FROM app_users WHERE enterprise_id=$1 AND role='boss' LIMIT 1", int(eid))
    user = {"enterprise_id": int(eid), "role": "boss", "user_id": int(boss["user_id"]) if boss else None,
            "account": f"exit-drill-{int(eid)}", "open_id": ""}
    resp = await dashboard_api.export_all_data(user=user)
    path = str(getattr(resp, "path", "") or "")
    out: dict[str, Any] = {"ok": False, "files": 0, "bytes": 0, "sections": {}}
    try:
        with zipfile.ZipFile(path) as z:
            names = z.namelist()
            out["files"] = len(names)
            out["bytes"] = sum(i.file_size for i in z.infolist())
            secs: dict[str, int] = {}
            for n in names:
                top = n.split("/", 1)[0] if "/" in n else n
                secs[top] = secs.get(top, 0) + 1
            out["sections"] = secs
            out["ok"] = "README.txt" in names
    finally:
        try:
            if path:
                os.unlink(path)
        except OSError:
            pass
    return out


def _retained() -> list[dict[str, str]]:
    from poc_pharma.shared import enterprise_wipe
    return [{"table": t, "why": RETAIN_WHY.get(t, "")} for t in sorted(enterprise_wipe.RETAIN)]


async def plan_only(eid: int, *, by: str = "") -> dict[str, Any]:
    """真实企业的删除预演（只读）。"""
    from poc_pharma.db import db_client
    from poc_pharma.shared import drill_runs, enterprise_wipe
    async with db_client.get_connection() as conn:
        plan = await enterprise_wipe.plan(conn, int(eid))
    rows = sum(int(p["rows"] or 0) for p in plan)
    summary = {"mode": "plan", "tables": len(plan), "rows": rows}
    await drill_runs.record(int(eid), "exit", "passed", summary, by=by)
    return {"mode": "plan", "plan": plan, "rows": rows, "retained": _retained(), "note": MSG["real_note"]}


async def rehearse(eid: int, *, by: str = "", reseed: bool = True) -> dict[str, Any]:
    """演示 / 练习企业的完整演练（导出 → 清单 → 真删 → 核对 → 重新灌演示数据）。"""
    from poc_pharma.db import db_client
    from poc_pharma.shared import drill_runs, enterprise_wipe
    async with db_client.get_connection() as conn:
        if not await enterprise_wipe.is_demo(conn, int(eid)):
            raise enterprise_wipe.NotDemoError(MSG["not_demo"])
    steps: list[dict[str, Any]] = []
    try:
        exp = await _export_inventory(int(eid))
        steps.append({"step": "export", "ok": bool(exp["ok"]), **exp})
    except Exception as exc:  # noqa: BLE001 导出失败：如实记下（删除照样演练）
        exp = {"ok": False}
        steps.append({"step": "export", "ok": False, "error": type(exc).__name__})
    async with db_client.get_connection() as conn:
        before = await enterprise_wipe.plan(conn, int(eid))
        removed = await enterprise_wipe.execute(conn, int(eid))
        after = await enterprise_wipe.plan(conn, int(eid))
    residual = [p for p in after if p.get("rows")]
    steps += [{"step": "plan", "ok": True, "tables": len(before), "rows": sum(int(p["rows"] or 0) for p in before)},
              {"step": "delete", "ok": True, "removed": removed},
              {"step": "verify", "ok": not residual, "residual": residual}]
    restored: dict[str, Any] = {}
    if reseed:
        try:
            from poc_pharma.shared import demo_enterprise
            restored = await demo_enterprise.restore_after_drill(int(eid), by=by or "exit-drill")
            steps.append({"step": "reseed", "ok": True})
        except Exception as exc:  # noqa: BLE001
            steps.append({"step": "reseed", "ok": False, "error": type(exc).__name__})
    ok_all = all(s.get("ok") for s in steps)
    status = "passed" if ok_all else ("failed" if residual else "partial")
    summary = {"mode": "full", "steps": [{k: v for k, v in s.items() if k != "removed"} for s in steps],
               "removed_rows": sum(int(r["rows"]) for r in removed)}
    await drill_runs.record(int(eid), "exit", status, summary, by=by)
    out = {"mode": "full", "status": status, "steps": steps, "retained": _retained(),
           "note": "" if not residual else MSG["residual"]}
    if restored.get("boss_account"):   # 账号也被删掉重建了：新账号密码只在这里给一次
        out["boss_account"], out["boss_password"] = restored["boss_account"], restored["boss_password"]
    return out


__all__ = ["MSG", "RETAIN_WHY", "plan_only", "rehearse"]
