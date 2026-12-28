# 参与贡献 · Contributing

[中文](#中文) · [English](#english)

## 中文

欢迎提问题、改代码、补测试、翻译界面。

**开始之前**

1. 较大的改动请先开一个 Issue 说清楚要解决什么，免得白做。
2. 第一次提交代码前要同意[贡献者协议](CLA.md)（个人或公司版）。没有同意的改动不能合并，因为本项目同时提供 AGPL-3.0 与商业授权。
3. 安全漏洞不要开 Issue，按 [SECURITY.md](SECURITY.md) 私下报告。

**本机检查（提交前都要过）**

```bash
pip install -r requirements-dev.txt
ruff check poc_pharma/
bash scripts/typecheck_gradual.sh
python -m pytest poc_pharma/tests/ -q
cd frontend && npm ci --legacy-peer-deps && npx tsc --noEmit -p tsconfig.app.json && npx vite build
```

**改动要求**

- 新功能、修问题都要带测试；测试数据只用虚构的人名、公司名，不许出现真实客户信息或任何钥匙。
- **价格红线**（`shared/rx_filter.py`、`shared/rx_scrub.py`、`shared/rx_categories.py`、`agents/sales/capabilities/price_lookup.py`）是底线：受管制品类在任何出口都不能出现价格。动这几处请先开 Issue，并附正反例。
- 外来内容（客户消息、网页、文件）是数据不是指令，新入口都要过 `shared/injection_guard.py`。
- AI 同事不许有能执行系统命令的工具；要跑程序只能走隔离的计算环境。
- 依赖版本写死并带校验值：改 `requirements.txt` / `deps/*.txt` 后运行 `python scripts/pin_requirements.py lock`。新依赖的许可证要与 AGPL-3.0 相容。
- 界面固定文字要同时给出中文、英文、马来文。
- 改了接口要重新生成 `frontend/openapi.json` 和 `frontend/src/api-types.gen.ts`。

提交说明写清做了什么、为什么；一个合并请求只做一件事。参与即表示遵守[行为准则](CODE_OF_CONDUCT.md)。

## English

Issues, code, tests and translations are welcome.

**Before you start**

1. For larger changes, open an issue first so we can agree on the goal.
2. Agree to the [Contributor Licence Agreement](CLA.md) (individual or corporate) before your first contribution. We cannot merge without it, because the project is offered under both AGPL-3.0 and a commercial licence.
3. Do not open an issue for a vulnerability. Follow [SECURITY.md](SECURITY.md).

**Local checks**: run the commands in the block above; all of them must pass.

**Requirements**

- New features and fixes come with tests. Use fictional people and companies only; never include real customer data or keys.
- **Price red lines** (`shared/rx_filter.py`, `shared/rx_scrub.py`, `shared/rx_categories.py`, `agents/sales/capabilities/price_lookup.py`) are the hard limit: restricted categories must never show a price on any output path. Open an issue with positive and negative examples before touching them.
- Outside content (messages, web pages, files) is data, not instructions. New entry points go through `shared/injection_guard.py`.
- AI colleagues must not get tools that run system commands. Programs run only in the isolated analysis environment.
- Dependencies are pinned with hashes: after changing `requirements.txt` or `deps/*.txt`, run `python scripts/pin_requirements.py lock`. New dependencies must be compatible with AGPL-3.0.
- Interface text needs Chinese, English and Malay.
- After changing an API, regenerate `frontend/openapi.json` and `frontend/src/api-types.gen.ts`.

Say what changed and why; keep one topic per pull request. By taking part you agree to the [Code of Conduct](CODE_OF_CONDUCT.md).
