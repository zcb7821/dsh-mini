"""dsh-mini：最小形态的插件式 agent harness。

本包是课程实验三 / 实验四的实现，结构对照 deepseek-harness (dsh) 的
"everything is a plugin" 设计：

- :mod:`dsh_mini.plugin`   Context / Plugin / Runtime —— 插件内核
- :mod:`dsh_mini.presets`   preset 预设（插件清单 + 每插件配置）
- :mod:`dsh_mini.tools`     工具抽象、注册表与具体工具
- :mod:`dsh_mini.llm`       DeepSeek（OpenAI 兼容）适配 + 离线演示模型
- :mod:`dsh_mini.agent`     agent 主循环（LLM → tool_calls → 执行 → 回灌）
- :mod:`dsh_mini.tui`       rich + prompt_toolkit 命令行聊天界面
- :mod:`dsh_mini.cli`       typer 命令行入口
"""

__version__ = "0.1.0"
__all__ = ["__version__"]
