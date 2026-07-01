"""tools 包公开 API。

注意：具体工具模块（weather/transport/hotel/budget/amap）通过 @mcp.tool
装饰器注册，由入口 app.py 显式 import 触发注册，这里不做副作用式导入。
"""
from travel_assistant.tools.registry import MCPToolManager, mcp

__all__ = [
    "MCPToolManager",
    "mcp",
]
