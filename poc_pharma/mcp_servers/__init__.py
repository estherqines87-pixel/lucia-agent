"""Lucia 自带的只读 MCP 服务器（MCP 接入首批）。

每个服务器都是**单文件、只用 Python 标准库**的脚本：由 MCP 网关以 `python -I -S <文件>` 拉起
（隔离模式·不读环境里的 Python 路径·不加载第三方包），经标准输入输出说 MCP（JSON-RPC 一行一条）。
文件指纹登记在 `shared/mcp_registry.py`，改了代码不改登记 = 网关拒绝启动它。
"""
