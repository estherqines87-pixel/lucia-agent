"""导出后端 OpenAPI 规格（前后端类型闸）。

用法：python scripts/export_openapi.py frontend/openapi.json（直接写目标文件——import main 时的启动 print 会进 stdout，
重定向法会污染产物）配套：cd frontend && npm run gen:api-types 生成 src/api-types.gen.ts（提交进 git）；CI 里重新生成
后 git diff --exit-code——后端改了接口忘了同步前端类型即红。

注意：当前多数端点用裸 dict 出入参，schemas 覆盖有限——类型闸先锁「路径/方法/参数存在性」；端点 Pydantic 化逐步补，补一
个闸就多锁一段。
"""
from __future__ import annotations

import json
import os
import sys
import warnings

# a：`python scripts/x.py` 的 sys.path[0]=scripts/，仓库根不在 path——本机被.venv 的 _pharma_root.pth 救着、CI 干净环境
# 必 ModuleNotFoundError（scripts/ 其余 11 个脚本全有这行，本脚本是唯一漏掉的）。
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

warnings.filterwarnings("ignore")  # 导出场景不需要 FastAPI 的 operation-id 警告

from poc_pharma.main import app  # noqa: E402

out_path = sys.argv[1] if len(sys.argv) > 1 else "frontend/openapi.json"
spec = app.openapi()
spec.get("info", {})["description"] = "GENERATED — do not edit. See scripts/export_openapi.py"
with open(out_path, "w", encoding="utf-8") as f:
    json.dump(spec, f, ensure_ascii=False, indent=1, sort_keys=True)
    f.write("\n")
print(f"[export_openapi] wrote {out_path}: paths={len(spec.get('paths', {}))}", file=sys.stderr)
