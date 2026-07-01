"""
工具注册中心 — 装饰器模式
优化：@tool 装饰器自动从函数签名 + docstring 生成 JSON Schema
所有工具函数统一通过 MCPToolManager 注册和调用
"""
import inspect
import json
import logging
import time
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger(__name__)

# Python type → JSON Schema type
_TYPE_MAP = {
    str: "string",
    int: "integer",
    float: "number",
    bool: "boolean",
    type(None): "null",
}


def _py_type_to_json_type(py_type) -> str:
    """将 Python 类型转为 JSON Schema type 字符串。"""
    origin = getattr(py_type, "__origin__", None)
    if origin is not None:
        # Optional[X] = Union[X, None] → 取第一个非 None 的
        args = [a for a in getattr(py_type, "__args__", ()) if a is not type(None)]
        if args:
            return _TYPE_MAP.get(args[0], "string")
    return _TYPE_MAP.get(py_type, "string")


class MCPToolManager:
    """工具注册与调用中心。"""

    def __init__(self):
        self._tools: Dict[str, Dict] = {}

    def register(
        self,
        name: str,
        description: str,
        parameters: dict,
        func: Callable,
    ):
        """注册一个工具。"""
        self._tools[name] = {
            "name": name,
            "description": description,
            "parameters": parameters,
            "function": func,
        }
        logger.info("工具已注册: %s", name)

    # ---------- 装饰器 API ----------
    def tool(
        self,
        name: Optional[str] = None,
        description: Optional[str] = None,
        params: Optional[Dict[str, str]] = None,
        enums: Optional[Dict[str, List]] = None,
    ):
        """
        装饰器：将普通函数注册为 MCP 工具。

        用法：
            @mcp.tool("get_weather", "查询天气预报", {"city": "城市名", "days": "天数"})
            def get_weather(city: str, days: int = 7) -> str: ...

        如果 params 未提供，则从函数签名自动推断类型。
        enums：为指定参数添加合法值枚举约束（写入 JSON Schema 的 enum），
               防止 LLM 传入非法值（如 calculate 的 op 只能是 add/subtract/...）。
        """

        def decorator(func: Callable) -> Callable:
            tool_name = name or func.__name__
            tool_desc = description or (func.__doc__ or "").strip().split("\n")[0]

            # 从函数签名生成 JSON Schema
            sig = inspect.signature(func)
            properties: Dict[str, dict] = {}
            required: List[str] = []

            for param_name, param in sig.parameters.items():
                # 跳过 self / cls
                if param_name in ("self", "cls"):
                    continue
                py_type = param.annotation
                if py_type is inspect.Parameter.empty:
                    json_type = "string"
                else:
                    json_type = _py_type_to_json_type(py_type)

                prop: dict = {"type": json_type}
                # 使用 params dict 中的描述（如果提供）
                if params and param_name in params:
                    prop["description"] = str(params[param_name])
                # 为参数添加合法值枚举约束（如果提供）
                if enums and param_name in enums:
                    prop["enum"] = list(enums[param_name])

                properties[param_name] = prop

                # 没有默认值 → required
                if param.default is inspect.Parameter.empty:
                    required.append(param_name)

            schema: dict = {"type": "object", "properties": properties}
            if required:
                schema["required"] = required

            self.register(tool_name, tool_desc, schema, func)
            return func

        return decorator

    # ---------- LLM function calling 格式 ----------
    def get_tool_definitions(self) -> List[Dict]:
        """返回 OpenAI function calling 格式的工具列表。"""
        return [
            {
                "type": "function",
                "function": {
                    "name": t["name"],
                    "description": t["description"],
                    "parameters": t["parameters"],
                },
            }
            for t in self._tools.values()
        ]

    def call_tool(self, name: str, parameters: dict) -> str:
        """执行工具调用。"""
        if name not in self._tools:
            logger.warning("工具未注册: %s", name)
            return f"错误：工具 {name} 未注册"

        tool = self._tools[name]
        start = time.time()
        try:
            result = tool["function"](**parameters)
            elapsed = time.time() - start
            logger.debug("工具 %s 执行成功，耗时 %.2fs", name, elapsed)
            return str(result) if not isinstance(result, str) else result
        except Exception as e:
            elapsed = time.time() - start
            logger.error("工具 %s 执行异常，耗时 %.2fs: %s", name, elapsed, e, exc_info=True)
            return f"工具执行异常：{str(e)}"


# 全局工具管理器
mcp = MCPToolManager()