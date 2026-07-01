"""ui 包公开 API。

app.py 在模块顶层构建 Gradio Blocks（有副作用），因此这里采用惰性导入，
仅在真正访问 main / demo 时才触发构建，避免 `import travel_assistant.ui`
就启动整个 UI。
"""

__all__ = ["main", "demo"]


def __getattr__(name):
    if name in ("main", "demo"):
        from travel_assistant.ui import app

        return getattr(app, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
