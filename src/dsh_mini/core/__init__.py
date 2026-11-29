"""dsh-mini 内核层（对照 dsh 的 src/core）。

- ``plugin``        插件内核：Plugin / Context / Runtime
- ``tools``         工具层：Tool / ToolRegistry / 内置工具插件
- ``agent``         agent 本体：模型 / 会话 / 工具 / 预算配置
- ``agent_loop``    主循环：模型 ↔ 工具，直到给出最终回答
- ``llm``           模型适配：协议 / DeepSeek / 离线演示模型
- ``scope``         一次 run() 的步数预算与事件总线
- ``session``       会话状态、视图、工具配对、准备流水线与分叉
- ``system_prompt`` 系统提示词组装

依赖方向：agent_loop → agent → {llm, scope, session}；session → system_prompt。
core 不 import plugins，插件只做装配，所以核心可以脱离插件单独测试。
"""

from .plugin import Context, Plugin, PluginError, Runtime

__all__ = ["Context", "Plugin", "PluginError", "Runtime"]
