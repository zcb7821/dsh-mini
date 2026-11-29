# dsh-mini

一个最小可用的**插件式 agent harness**（Python 版）。

它把 `deepseek-harness`（TypeScript + Cordis）的核心思想压缩成几百行 Python：
**一切都是插件**，内核只提供「插件管理器 + 工具注册表 + agent 循环 + 会话管理」，
能力（内置工具、联网搜索、网页抓取）全部以插件形式接入，用 preset 组合。

`web_search` / `web_fetch` 就是纯插件扩展：**core 一行没改**。

## 目录结构

```
dsh-mini/
├── pyproject.toml              # src 布局 + pytest pythonpath=src
├── README.md
├── .env.example                # DEEPSEEK_API_KEY / TAVILY_API_KEY
├── docs/screenshots/           # lab3-tui.png（终端界面截图）
├── scripts/demo_lab3.py        # 离线录制 TUI → HTML/SVG → 截图
├── src/dsh_mini/
│   ├── __main__.py             # python -m dsh_mini
│   ├── cli.py                  # typer 命令行：presets / plugins / tools / call / chat
│   ├── tui.py                  # rich + prompt_toolkit 终端界面
│   ├── presets.py              # minimal / web / research
│   ├── core/                   # ← 内核，加能力零改动
│   │   ├── plugin.py           # Plugin / Context / Runtime
│   │   ├── agent/
│   │   │   ├── agent.py        # Agent 本体：模型 / 会话 / 工具 / 预算配置
│   │   │   └── known_event_types.py  # 事件协议常量
│   │   ├── agent_loop/
│   │   │   └── loop.py         # 主循环：LLM → tool_call → 执行 → 回灌 → 收尾
│   │   ├── llm/
│   │   │   ├── chat.py         # ChatModel 协议 / LLMResponse / ToolCall
│   │   │   ├── deepseek.py     # DeepSeek 客户端（重试 + 错误归一化）
│   │   │   └── offline.py      # OfflineModel（无 key 也能演示工具链路）
│   │   ├── scope/
│   │   │   └── scope.py        # 单轮对话的步数预算 / 事件总线 / 耗时
│   │   ├── session/            # 会话按职责拆分（对照参考实现）
│   │   │   ├── types.py            # Message / SessionState
│   │   │   ├── surface.py          # 投影成 API 消息列表
│   │   │   ├── tool_history.py     # tool_call ↔ tool 结果配对
│   │   │   ├── preparation.py      # PreparationPipeline（可插拔）
│   │   │   ├── prepare.py          # 修剪 / 补全 / 关闭未完成调用
│   │   │   ├── fork.py             # 分支会话
│   │   │   ├── ref.py              # 会话引用
│   │   │   └── request_header.py   # 请求头拼装
│   │   ├── system_prompt/__init__.py   # DEFAULT_SYSTEM_PROMPT + build_system_prompt
│   │   └── tools/
│   │       ├── base.py         # Tool 协议 + JSON Schema 参数
│   │       ├── registry.py     # ToolRegistry（register / names / describe / call）
│   │       └── builtin.py      # echo / now / calculator
│   └── plugins/                # ← 加能力只动这里
│       ├── __init__.py         # PLUGIN_CATALOG
│       ├── session.py          # 把 Session 注册成 session 服务
│       ├── web_search.py       # 免 key 搜索（Bing 优先，DDG html/lite 兜底，可选 Tavily）
│       └── web_fetch.py        # httpx + bs4 抓正文，按字符截断
├── scripts/                    # 演示 / 自检 / 截图脚本
│   ├── demo_lab3.py            # 离线录制 TUI，导出 HTML/SVG 截图
│   ├── demo_lab4.py            # 联网自检：agent 真的会调 web_search / web_fetch
│   ├── md_to_docx.py           # 报告 Markdown → docx（封面 + 1×1 表格截图框）
│   └── fill_report_template.py # 直接在报告模板上按章节填写（可各出一份）
├── run-chat.cmd                # 双击启动聊天界面（桌面快捷方式指向它）
├── docs/实验报告.md            # 实验报告源文件（docx 由上面脚本生成）
└── tests/                      # 62 个用例，全部离线
```

## 和参考实现（dsh）的对应关系

| dsh（TypeScript / Cordis） | dsh-mini（Python） | 说明 |
| --- | --- | --- |
| `src/core/agent` | `core/agent/agent.py` | Agent 本体：持有模型 / 会话 / 工具 / 预算配置 |
| `src/core/agent-loop` | `core/agent_loop/loop.py` | 一轮对话的状态机，事件通过回调抛给前端 |
| `src/core/llm` | `core/llm/` | 模型协议 + DeepSeek 适配 + 离线演示模型 |
| `src/core/scope` | `core/scope/scope.py` | 步数预算、事件总线、耗时统计 |
| `src/core/session/*` | `core/session/*` | 会话按职责拆分：surface / tool-history / preparation / fork / ref / request-header |
| `src/core/system-prompt` | `core/system_prompt/` | 默认提示词 + 按当前工具动态拼装 |
| `src/core/tools` | `core/tools/` | Tool 协议 + 注册表 + 内置实现 |
| Cordis 的 `ctx.plugin(...)` | `core/plugin.py` 的 `Context.plugin()` / `Runtime.load()` | 插件装载、依赖 `inject`、逆序卸载 |
| preset（dsh 的插件组合配置） | `presets.py` | 一份插件清单 + 每插件配置 |
| `src/attachment`、`interaction`、`typer` | 未实现 | 本项目范围外的能力，README 末尾有说明 |

## 快速开始

```bash
# 1) 安装（src 布局，必须 -e；否则 python -m dsh_mini 找不到包）
python -m pip install -e .

# 2) 配置密钥（可选；不配也能跑，会自动退化到离线模型 / 免 key 搜索）
cp .env.example .env    # Windows: copy .env.example .env

# 3) 看看有什么
dsh-mini presets                 # minimal / web / research
dsh-mini plugins                 # 插件目录（含版本与依赖）
dsh-mini tools -p web            # 某预设下注册的工具 + JSON Schema

# 4) 不经过模型，直接调工具（最快验证联网是否通）
dsh-mini call web_search '{"query": "deepseek harness"}'
dsh-mini call web_fetch '{"url": "https://example.com", "max_chars": 500}'

# Windows PowerShell 会把 JSON 里的双引号吞掉，改用 - 从标准输入读：
# '{"query": "deepseek harness"}' | dsh-mini call web_search - -p web

# 5) 进聊天界面
dsh-mini chat -p web             # 有 DEEPSEEK_API_KEY 时用真实模型
dsh-mini chat -p minimal --offline   # 无 key：离线模型演示工具链路

# 6) 一条命令自检联网链路（不需要 key，工具走真实网络）
python scripts/demo_lab4.py
```

三种打开界面的方式（效果一样）：

| 方式 | 操作 |
| --- | --- |
| 命令行 | `python -m dsh_mini chat -p web` |
| 双击 | 仓库根目录的 `run-chat.cmd`（自动找 Python、没有就提示一键装、首次自动装依赖） |
| VS Code | 打开本项目后按 `Ctrl+Shift+B`（默认任务，见 `.vscode/tasks.json`） |

**换了台电脑 / 从 GitHub 下载 ZIP 解压后**：右键「全部解压缩」到任意目录（路径别带中文和空格最省事），
双击解压出来的 `dsh-mini-main` 文件夹里的 `run-chat.cmd` 即可 —— 它会自己找 Python（`python` / `py -3` /
`python3` / 常见安装目录），一个都没装时会问你要不要自动下载安装 3.12（按下 `Y` 回车，装到当前用户、不需要管理员）；
缺依赖时自动 `pip install -e .`；没有 key 就用离线模型。**任何一步失败窗口都会停住等你按键**，
全过程记在同目录的 `run-chat.log` 里，出问题只看这个文件。逐步说明见 [docs/使用指南.md](docs/使用指南.md)。

TUI 里支持 `/help`、`/tools`、`/plugins`、`/preset`、`/clear`、`/exit`。
非交互终端（管道 / 无控制台）时自动退化成逐行读取，方便脚本化自检。

实验报告源码在 `docs/实验报告.md`，改完重新生成 docx（成品放 D 盘，不占 C 盘空间）：

```bash
python scripts/md_to_docx.py docs/实验报告.md -o "D:/202408384242-张呈博-实验报告.docx"
```

`![图 x 说明]()` 这种空路径会生成「此处插入截图」的 1×1 表格占位，贴图即可。

## 内核：拆成「插件 + 工具 + agent + 会话 + 提示词」

目标是把一开始那坨平铺代码，重构成和参考实现同构的分层结构，并且**核心可脱离插件单测**：

1. `core/plugin.py`：`Plugin` / `Context` / `Runtime` 三角色。
   - `inject` 声明依赖服务，装载前检查；
   - `ctx.provide()` 暴露服务、`ctx.require()` 取用；
   - 同一个插件只装一次，卸载按注册逆序执行；
   - `ctx.on_dispose()` 登记资源回收（httpx client 就靠它关）。
2. `core/tools/`：`Tool` 协议 + `ToolRegistry`（注册 / 重名保护 / JSON Schema / 统一异常包装）。
3. `core/agent/agent.py` + `core/agent_loop/loop.py`：Agent 只持有模型 / 会话 / 工具 / 预算，
   循环本体是状态机
   `LLM 请求 → 解析 tool_calls → 执行 → 结果回灌 → 再请求 → 无 tool_call 则收尾`，
   通过 `on_event` 把 `tool_call` / `tool_result` / `assistant` / `request` 抛给界面
   （拆两层是为了能脱离 TUI 单测循环，也能脱离循环构造 agent）。
4. `core/llm/`：`chat`（协议与数据结构）、`deepseek`（真实模型 + 重试 + 错误归一化）、
   `offline`（无 key 演示模型）；再配 `core/scope/`（步数预算与事件总线）。
5. `core/session/`：会话按职责拆成
   `types`（数据结构）、`surface`（投影成 API 消息）、`tool_history`（配对与去孤儿）、
   `preparation`（可插拔的预处理管线）、`prepare`（修剪 / 补全 / 关闭未完成调用）、
   `fork`、`ref`、`request_header`。
6. `core/system_prompt/`：默认提示词 + 按当前注册工具动态拼装（所以 `SessionPlugin`
   传的是**工厂函数**，等工具注册完再取名字）。
7. `plugins/session.py`：只做装配（按配置构造 `Session` 并 `provide`），实现留在 core。

配套：`presets.py`（插件清单 + 每插件配置）、`cli.py`（typer）、`tui.py`（rich + prompt_toolkit）。
界面截图：`docs/screenshots/lab3-tui.png`（由 `scripts/demo_lab3.py` 离线录制生成）。

## 联网能力：web_search / web_fetch —— 纯插件接入，core 零改动

新增能力只动了三处，全在插件层：

- `plugins/web_search.py`：后端按顺序尝试
  `tavily（配了 key 才用）→ cn.bing.com → html.duckduckgo.com → lite.duckduckgo.com`，
  任一后端拿到结果就返回，全失败才抛 `RuntimeError`，且错误信息带上每个后端的原因。
  免 key 可用；解析逻辑是纯函数（`parse_bing` / `parse_ddg_html` / `parse_ddg_lite`）。
  Bing 排在最前是因为国内可直连（实测 DuckDuckGo 连接超时），连接阶段只等 5s 就换下一个。
- `plugins/web_fetch.py`：httpx 抓页（跟随跳转、超时、可选代理）→ bs4 去掉
  `script/style/nav/footer/...` → 抽取标题 + 正文 → 按 `max_chars` 截断（附原始长度提示）。
  非 `http(s)` 协议、二进制 content-type 直接报可读错误。
- `plugins/__init__.py`：`PLUGIN_CATALOG` 里登记两个类；`presets.py` 里加 `web` / `research`。

设计要点：

- 两个插件都遵守「工具失败不炸 agent」：异常被 `ToolRegistry` 包装成错误文本回灌给模型，
  模型可以换个关键词或换个 URL 重试（这比整轮崩掉更实用）。
- `search()` / `fetch_page()` 都接受外部传入的 `httpx.Client`，所以测试可以注入
  `httpx.MockTransport`，**62 个用例全程不联网**。
- 搜索关键词通过 `params` 交给 httpx 编码：中文、空格、`&` 都不会把 URL 里的查询拆坏
  （早期版本直接拼 `?q={q}`，带空格的句子会被后端截断成第一个词）。
- 代理：`DSH_MIN_PROXY`（或 preset 里的 `proxy` 配置）透传给 httpx。

## 测试

```bash
python -m pytest -q     # 62 passed
```

覆盖点：插件装载 / 依赖检查 / 幂等 / 逆序卸载、工具注册与异常包装、agent 循环与事件、
会话配对与修剪、预设装配、搜索解析与多后端降级、正文抽取与截断、fetch 的错误分支。

## 已知限制

- `web_search` 依赖搜索引擎的 HTML 结构，对方改版会导致解析失效（已做多后端兜底）；
  国内网络访问 DuckDuckGo 不稳时，配 `DSH_MIN_PROXY` 或只用 Bing 后端。
- `web_fetch` 不做 JS 渲染，也不解析 PDF / 图片。
- 参考实现里的 `attachment`（附件）、`interaction`（富交互）、`typer`（类型化 RPC）
  属于本项目范围外，未实现。
- 离线模型 `OfflineModel` 是规则模拟，只用于演示链路，不做语义理解。

