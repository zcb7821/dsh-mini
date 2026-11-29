"""dsh-mini 内核层（对照 dsh 的 src/core）。

- ``plugin``       插件内核：Plugin / Context / Runtime
- ``tools``        工具层：Tool / ToolRegistry / 内置工具插件
- ``agent``        agent 运行时：agent_loop / llm / scope / session
- ``system_prompt`` 系统提示词组装
"""

from .plugin import Context, Plugin, PluginError, Runtime

__all__ = ["Context", "Plugin", "PluginError", "Runtime"]
