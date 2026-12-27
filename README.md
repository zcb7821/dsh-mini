# dsh-mini

一个最小可用的**插件式 agent harness**（Python 版）。

它把 `deepseek-harness`（TypeScript + Cordis）的核心思想压缩成几百行 Python：
**一切都是插件**，内核只提供「插件管理器 + 工具注册表 + agent 循环 + 会话管理」，
能力（内置工具、联网搜索、网页抓取、图片 / GIF 检索）全部以插件形式接入，用 preset 组合。

`web_search` / `web_fetch` / `web_images` 就是纯插件扩展：**core 一行没改**。


## 目录结构

```
dsh-mini/
├── pyproject.toml              # src 布局 + pytest pythonpath=src
├── README.md
├── .env.example                # DEEPSEEK_API_KEY / TAVILY_API_KEY / SERPER_API_KEY
├── docs/screenshots/           # lab3-tui.png（终端界面截图）
├── scripts/demo_lab3.py        # 离线录制 TUI → HTML/SVG → 截图
├── src/dsh_mini/
│   ├── __main__.py             # python -m dsh_mini
│   ├── cli.py                  # typer 命令行：presets / plugins / tools / call / chat
│   ├── tui.py                  # rich + prompt_toolkit 终端界面
│   ├── presets.py              # minimal / web / research / media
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
│   │   ├── knowledge/memes.py      # 网络热梗表（梗是什么 / 出自哪 / 该搜什么）
│   │   ├── text/query_text.py      # 查询清洗：去壳子 / 切词 / 相关度打分
│   │   └── tools/
│   │       ├── base.py         # Tool 协议 + JSON Schema 参数
│   │       ├── registry.py     # ToolRegistry（register / names / describe / call）
│   │       └── builtin.py      # echo / now / calculator
│   └── plugins/                # ← 加能力只动这里
│       ├── __init__.py         # PLUGIN_CATALOG
│       ├── session.py          # 把 Session 注册成 session 服务
│       ├── web_search.py       # 免 key 搜索（百度手机版 → 百度资讯 → 头条 → 360 手机版 → Bing → DDG，可选 Tavily / Serper）
│       ├── web_fetch.py        # httpx + bs4 抓正文，按字符截断（可选带页面图片）
│       ├── web_images.py       # 图片 / GIF 三后端检索 + 重排 + 可选下载
│       └── query_plan.py       # 口语问题 → 检索式（去壳子 / 意图识别 / 梗词补充词）
├── scripts/                    # 演示 / 自检 / 截图脚本
│   ├── demo_lab3.py            # 离线录制 TUI，导出 HTML/SVG 截图
│   ├── demo_lab4.py            # 联网自检：agent 真的会调 web_search / web_fetch
│   ├── weird_eval/             # 古怪题自测：questions.jsonl + run_eval.py（判分 / 跑分）
│   ├── md_to_docx.py           # 报告 Markdown → docx（封面 + 1×1 表格截图框）
│   └── fill_report_template.py # 直接在报告模板上按章节填写（可各出一份）
├── run-chat.cmd                # 双击启动聊天界面（桌面快捷方式指向它）
├── docs/实验报告.md            # 实验报告源文件（docx 由上面脚本生成）
└── tests/                      # 190+ 个用例，全部离线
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
dsh-mini presets                 # minimal / web / research / media
dsh-mini plugins                 # 插件目录（含版本与依赖）
dsh-mini tools -p web            # 某预设下注册的工具 + JSON Schema

# 4) 不经过模型，直接调工具（最快验证联网是否通）
dsh-mini call web_search '{"query": "deepseek harness"}'
dsh-mini call web_fetch '{"url": "https://example.com", "max_chars": 500}'
dsh-mini call web_images '{"query": "奶娃闪身步gif图片链接"}'        # 找梗图 / GIF
dsh-mini call page_images '{"url": "https://www.gamersky.com/", "limit": 5}'  # 抽页面配图

# Windows PowerShell 会把 JSON 里的双引号吞掉，改从标准输入读：
# '{"query": "deepseek harness"}' | python -m dsh_mini call web_search - -p web

# 中文关键词最稳的写法：JSON 存成 UTF-8 文件，用 @文件 传（见下方说明）
python -m dsh_mini call web_images "@C:\Users\Administrator\args.json" -p media

# 5) 进聊天界面
dsh-mini chat -p web             # 有 DEEPSEEK_API_KEY 时用真实模型
dsh-mini chat -p minimal --offline   # 无 key：离线模型演示工具链路

# 6) 一条命令自检联网链路（不需要 key，工具走真实网络）
python scripts/demo_lab4.py

# 7) 无人值守：一个问题进，一段答案出（stdout 只有答案，给评测平台 / 脚本用）
dsh-mini ask "奶娃闪身步是什么梗" -p web
echo 奶娃闪身步是什么梗 | python -m dsh_mini ask - -p web --trace   # --trace 的过程信息走 stderr
run-agent.exe "奶娃闪身步是什么梗"          # 评测平台调用的是这个（.cmd 版本只是转发）

# 8) 按评测平台的命令行喂参数（baseurl + 一次性 key + prompt）
run-agent.exe --baseurl https://bench.example.com/model/v1 --key <token> prompt "牛来是什么梗"
```

> **被评测平台拉起时**：平台不喂标准输入，而是把模型通道和题目塞进 argv ——
> `run-agent.exe --baseurl <url> --key <token> prompt "题目"`。`--baseurl` / `--key`
> 会直接用于本轮请求（token 消耗才算在榜单上），模型名从 token 里自动解出来；
> 认不出的开关一律忽略，不会因为多传一个参数就 `No such option` 退出。
> 参数由 `run-agent.exe` 原样转发（`run-agent.cmd` 只做转发，因为 cmd.exe 会把 `%*`
> 再解析一遍，题目里带引号 / `&` / `%` 就会被改写）。改完 `scripts/agent_launcher.cs`
> 记得重新编译：`scripts\build_agent_launcher.cmd`。

> **Windows 下 `call` 怎么传 JSON**：PowerShell 会吞掉命令行里的双引号，所以支持三种写法 ——
> 直接写在参数里（cmd / Git Bash 可用）、`-` 从标准输入读（管道）、`@文件` 从 UTF-8 JSON 文件读。
> 管道中文变问号时，先执行
> `$OutputEncoding = [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)`；
> 懒得折腾就把参数存成 UTF-8 的 `args.json` 用 `@args.json`（最省事，中文不会丢）。
> 程序读标准输入时会按 UTF-8 / GBK 自动兜底解码，所以 cmd 里 `chcp 936` 也能用。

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

## 接入 harness-bench（评测平台的真实协议）

平台把 agent 当子进程拉起，命令行固定 6 个参数：

```bat
run-agent.exe --baseurl <模型地址> --key <一次性凭据> prompt "<完整提示词>"
```

> **为什么必须是 `.exe` 而不是 `.cmd`**：题目的附件是**另起几行**拼在 prompt 后面的 ——
> `prompt "题干…\n![附件 1](https://…/assets/…?ticket=…)"`。cmd.exe 解析批处理时把
> 换行当成命令分隔符，`%*` 会把第一行之后的内容整段丢掉，agent 只拿到半道题。
> 实测（`run-agent.cmd` 与 `run-agent.exe` 各跑一遍同样的题面）：
> `.cmd` 收到的题面是 `…分别是什么？`，`.exe` 收到的是 `…分别是什么？\n[附件 1]`。
> 所以平台里注册的可执行文件请填 `run-agent.exe`（`run-agent.cmd` 只留给人手动演示用）。

**答案不是裸 stdout**。按站点 `#docs/agent` 的规定，必须在 stdout 里输出一个结果块
（标记外的日志会被忽略，也可以整段只输出纯 JSON）：

```
<hb_result>
{"answer": "42", "outputs": [], "trace": "C:\\Users\\…\\attempt-xxx\\work\\trace.jsonl"}
</hb_result>
```

- `answer`：最终答案字符串，评测方只认这个字段；
- `outputs`：产物文件数组，没有文件就填 `[]`；有文件时每项是 `{"path": …, "content": "一句话简介"}`；
- `trace`：本机轨迹文件的**绝对路径**，UTF-8 JSONL，每行一条消息或工具调用：

```jsonl
{"seq": 0, "turn": 0, "time": 1796873563388, "role": "system", "content": "…"}
{"seq": 1, "turn": 1, "time": 1796873563388, "role": "user", "content": "…"}
{"seq": 2, "turn": 1, "time": 1796873563388, "role": "tool", "name": "web_search", "arguments": {"query": "…"}, "result": "…"}
{"seq": 3, "turn": 1, "time": 1796873563388, "role": "assistant", "content": "…"}
```

校验很严：字段名大小写敏感、不能多字段、`seq` 从 0 连续、`turn` 从 1 起（首轮前的系统提示用 0）、
不能有空行、`trace` 必须是绝对路径。任何一条不合格，这一题直接记 `output_error`（0 分）。
`headless.py` 里的 `build_trace()` / `format_result()` / `write_trace()` 就是干这个的。

两条脱敏规则也一并落实了：提示词里的附件（`![附件 1](https://…?ticket=…)`）在轨迹里只留编号，
一次性凭据会替换成 `***`。

### 附件：图片要真的读进来

题目里的索引卡 / 索引图是**图片**，题干只说「根据附件里的任务索引卡…」，不读图根本没法确定问的是哪件事。
`core/attachments.py` 在跑主循环前做三件事：

1. 把 `![附件 N](…)` / `[附件 N](…)` 解析出来，题面里换回 `[附件 N]`（带签名的 ticket 不留在题面、更不留在轨迹）；
2. 用 httpx 下载到本题工作目录的 `attachments/` 下（文本类附件直接把内容读进题面）；
3. 图片走**一次**视觉调用（`image_url` + `data:` URL），把图里的文字读成纯文本拼回题面。

模型不支持图片、下载失败、附件过大都只降级不报错：题面里会写明「视觉模型没能读出附件图片」，
系统提示词第 9 条要求 agent 这时用题面线索继续检索，而不是回一句「没有收到附件」。
本地自测：

```bat
python -m pytest tests/test_attachments.py -q
```

### 跑一轮 websearch-bench

```bat
REM 想复盘就把每题题面 / 答案 / 轨迹留一份（默认关）
set DSH_AGENT_DUMP=%TEMP%\hbdump

harness-bench.exe run --data-id websearch-bench@v1 --rerun -- D:\dsh-mini-main\run-agent.exe
```

`--rerun` 新开一轮（旧记录留着），`--resume <run_id>` 续跑未交齐的那一轮。
注意续跑用的是**当初记下的可执行文件**，所以第一轮就该用 `run-agent.exe`，
否则续跑还是会走 `.cmd` 的截断老路。

**升级平台后先换 Runner**。平台换版本时旧 Runner 会被直接拒绝：

```text
平台拒绝请求 (409): Runner 版本不匹配，请到网页「文档 → 下载 Runner」更新后继续跑分。
```

更隐蔽的是另一种表现：答案照样交上去了，最后却收在 `已提交 7/7 · 平台评判失败 · 已评判 5/7`
—— 连着三轮都没分数，看着像平台挂了，其实是本地 `harness-bench.exe` 过期，
提交的数据新判官解析不了。判定法子：`harness-bench.exe --help` 第一行有 `--version` 就是新版，
`harness-bench.exe --version` 会打印构建号（如 `d3ab62c3815977f1`）。新版地址固定：

```bat
curl -o harness-bench.exe https://<平台>/downloads/harness-bench-windows-amd64.exe
```

换完 `--rerun` 重开一轮即可，历史记录与登录态都在 `%USERPROFILE%\.harness-bench`，不用重新登录。

写完在本地空目录自测（`trace.jsonl` 会落在当前目录）：

```bat
cd %TEMP%\hbwork
D:\dsh-mini-main\run-agent.exe --offline prompt "你好"
```

正常应当看到 `<hb_result>…</hb_result>`、退出码 0，并且目录里多出一个 `trace.jsonl`。

### 预检：代理与临时 CA 必须继承

平台的「接入 Agent」预检会起一个**带认证的代理**，只放行一次平台模型调用，
拦不到流量就直接判失败（原文：「代理无法检查未经过它的直连」）。所以要满足两条：

1. 代理与 CA 走**环境变量**，不能写死在代码里；
2. 客户端与子进程都得真的读这些变量。

本项目全部 HTTP 都走 `httpx`（模型调用在 `core/llm/deepseek.py`，联网工具在
`plugins/`），而 `httpx.Client()` 默认 `trust_env=True`，会自动读
`HTTP_PROXY` / `HTTPS_PROXY` / `ALL_PROXY`（支持 `http://user:pass@host:port`）
和 `SSL_CERT_FILE` / `SSL_CERT_DIR`。仓库里没有一处 `trust_env=False`、
也没有写死的 `verify=False` 或 `proxies=`，所以继承是默认行为。

唯一要补的坑：`httpx` **不认** `REQUESTS_CA_BUNDLE` / `CURL_CA_BUNDLE` /
`NODE_EXTRA_CA_CERTS` 这三种常见写法。`core/net.py` 的 `inherit_tls_env()`
会把它们归一成 `SSL_CERT_FILE`（平台已经设了 `SSL_CERT_FILE` 就原样尊重），
`headless.main()` 在装配任何客户端之前调用它。加 `--trace` 时 stderr 会打印
`代理=http://***@host:port CA=…`，凭据打码。

自测（不需要连真平台，用本地假上游 + 真转发代理）：

```bat
REM 进程内：启动预检的完整断言（代理转发、Bearer、hb_result、trace、脱敏）
python -m pytest tests/test_precheck_proxy.py -q
```

> **副作用要心里有数**：代理一开，`web_search` / `web_fetch` 也一起走代理。
> 如果平台给的是只放行模型域名的白名单代理，检索会全部失败、答案质量掉下来 ——
> 这时别当成「本地网络坏了」，先看代理是不是只放行了模型地址。

## 联网能力：web_search / web_fetch —— 纯插件接入，core 零改动

新增能力只动了三处，全在插件层：

- `plugins/web_search.py`：后端按顺序尝试
  `tavily / serper（配了 key 才用）→ www.baidu.com（手机 UA）→ （问新消息时）百度资讯 tn=news →
  m.baidu.com → 头条搜索 so.toutiao.com → m.so.com（手机 UA）→ www.so.com →
  cn.bing.com → html.duckduckgo.com → lite.duckduckgo.com`，
  任一后端拿到结果就返回，全失败才抛 `RuntimeError`，且错误信息带上每个后端的原因。
  免 key 可用；解析逻辑是纯函数（`parse_baidu_mobile` / `parse_baidu_news` / `parse_toutiao` /
  `parse_so360_mobile` / `parse_so360` / `parse_bing` / `parse_ddg_html` / `parse_ddg_lite`）。
  **百度手机版排在最前**，因为它是这台机器上稳定出真结果的中文通道：`www.baidu.com`、
  `www.so.com`、`www.sogou.com` 的 PC 版会把服务器 IP 直接踢到验证码页
  （seccaptcha / qcaptcha / `captcha/?antip=wap_sh2`），而配手机 UA 请求
  `https://www.baidu.com/s?word=…` 能拿到完整结果页（搜「喝大水 练薄肌 睡大觉」第一条就是原文）。
  百度结果页把真实地址放在 `data-log` 的 JSON（`"mu":"https://…"`）里、标题的 `<a>` 反而没有
  `href`，所以 `parse_baidu_mobile()` 从 `mu` 取值，并按域名丢掉「大家还在搜」这类站内跳转。
  **百度会按 IP 整段封**：连续搜几十次后所有查询都只回 1.4 KB 的「百度安全验证」，
  这时 `_looks_like_captcha()` 把这一路直接判死（`SearchBlocked`），换下一个入口 ——
  同一时刻 `so.toutiao.com/search`（手机 UA + `pd=synthesis`）和 `m.so.com/s`（手机 UA）
  都还能出真结果，而且头条对中文热梗的召回比 Bing 好一个量级：搜「薄肌理论 提出者」，
  第一条就是「所谓薄肌理论的提出者邵艾伦」。头条（`parse_toutiao`）和 360 手机版
  （`parse_so360_mobile`）的结果链都是跳转（`/search/jump?…&url=<zlink>`、`m.so.com/jump?u=…`），
  `_unwrap_toutiao()` / `_unwrap_so360_mobile()` 纯解码还原真实地址，不用额外发请求。
  Bing 只当兜底：中文长句会被切错词，搜「终末地 火系干员」时 cn.bing 回的是「终（汉语文字）_百度百科」；
  DDG / Brave / Startpage / 公共 Searx 在国内基本连不上。360 的广告位也带 `res-list`，
  靠 `data-result-type` 过滤。
- 工具侧还会兜一层**整句清洗**（`core/text/query_text.py` 的 `polish_query`）：
  真实模型偶尔会把「牛来是啥原因急得喊妈妈？」整句丢进来，中文搜索引擎对这种长句切词很差，
  先去掉「是啥原因 / 对吗 / 帮我」这类壳子再发请求；已经是关键词（`qwen3 1.7B gsm8k`）就原样保留。
- **相关度验收，不只是「拿到结果就用」**：`_relevance()` 算头部结果对查询词的**覆盖率**
  （`score_overlap` = 最长公共子串贪心覆盖 / 查询长度），低于 30% 就认为这个后端在答非所问
  （Bing 拿「终」的百科词条回「终末地 火系干员」就是 0%），继续问下一个后端；
  所有后端都不够相关时仍返回覆盖率最高的那批，但开头补一行
  `注意: 这些结果和查询词的重合度只有 0%…`，模型看到后会换更具体的关键词再搜一次。
  早期用的是「2-gram 重合数 / 2-gram 总数」，句子一长就必然没分：搜
  「北京中轴线 列入世界遗产名录 年份 编号」时标题「北京中轴线_百度百科」只拿 11%，
  工具反过来劝模型换关键词，白烧一轮；换成覆盖率后同一句能拿 88%。
  打分用的是**剥掉口语壳子后的关键词**（`clean_query`）：判「牛来 是什么梗」时若把「是什么」
  也算进分母，命中「牛来」的页面只能拿 20%，真结果会被误伤；检索扩展词（`出处` /
  `原视频`）也只用于提高召回，不参与打分。命中还会按相关度重排 —— 百度头条常是
  「🎬 哪部电影火起来的」这类聚合卡片，重排后真结果自然浮到前面。
- **360 的跳转链接会被还原**：它的结果链接是 `www.so.com/link?m=...` 的 JS 跳转页（约 300 字节），
  `resolve_so360_url()` 顺手把里面的真实地址抠出来（`sina.cn/...`、`bilibili.com/video/...`），
  否则模型只能把一条 500 多字符的跳转链贴给用户。还原失败就退回原链接，不影响主流程。

- `plugins/web_fetch.py`：httpx 抓页（跟随跳转、超时、可选代理）→ bs4 去掉
  `script/style/nav/footer/...` → 抽取标题 + 正文 → 按 `max_chars` 截断（附原始长度提示）。
  非 `http(s)` 协议、二进制 content-type 直接报可读错误。
  **PDF 也吃**：`looks_like_pdf()` 认 content-type / `.pdf` 后缀 / `%PDF-` 文件头，
  命中就交给 `pdf_to_text()`（pypdf，只读前 8 页够看公告附注），返回
  `[PDF 正文]`；扫描件（没有文字层）或损坏文件返回空串，换成
  「公告里没有就搜财经媒体转述 / 看投资者关系页」的提示，不抛异常。
  这一条是为了港股那种题：`MiniMax 中期业绩的上市开支` 只写在港交所公告 PDF 的附注里，
  网页转述一概没有，以前 `web_fetch` 直接报「不支持的内容类型」，模型只能放弃。
  没装 `pypdf` 也不影响装包（`pip install dsh-mini[pdf]` 才需要）。
- `plugins/__init__.py`：`PLUGIN_CATALOG` 里登记三个类（`web_search` / `web_fetch` / `web_images`）；
  `presets.py` 里加 `web` / `research` / `media`。

设计要点：

- 两个插件都遵守「工具失败不炸 agent」：异常被 `ToolRegistry` 包装成错误文本回灌给模型，
  模型可以换个关键词或换个 URL 重试（这比整轮崩掉更实用）。
- `search()` / `fetch_page()` 都接受外部传入的 `httpx.Client`，所以测试可以注入
  `httpx.MockTransport`，**118 个用例全程不联网**。
- 搜索关键词通过 `params` 交给 httpx 编码：中文、空格、`&` 都不会把 URL 里的查询拆坏
  （早期版本直接拼 `?q={q}`，带空格的句子会被后端截断成第一个词）。
- 代理：`DSH_MIN_PROXY`（或 preset 里的 `proxy` 配置）透传给 httpx。

## 网络热梗：为什么「牛来喊妈妈」这类问题以前答不上来

演示时被问过一串梗 —— 牛来为啥急得喊妈妈、咕咕嘎嘎是哪个角色、梁文锋的网络形象、
巴黎世家西游记、猫 meme 版小跳蛙、终末地火系干员、赵丽颖和红果的纠纷 —— 上一版基本答不出来。
复盘下来不是"模型不懂"，而是三处断链：

1. **压根没去查**：离线模型只有「搜索 / 最新 / 新闻」几个词才触发 `web_search`，
   疑问句一律落到「我不清楚」那一支；
2. **查了也没查对**：整句丢给搜索引擎，长句被切词，梗名被稀释；
3. **不知道梗是什么**：即使搜回一堆标题，也没有「这是什么梗 / 出自哪里」的先验。

对应补了三层，全部是数据 + 纯函数，**core 的 agent 循环一行没改**：

| 层 | 位置 | 解决什么 |
| --- | --- | --- |
| 梗知识表 | `core/knowledge/memes.py` | 一条 `Meme(pattern, summary, origin, search, image)`：它是什么、出自哪、该补哪些检索词、要图时用什么词 |
| 查询清洗 | `core/text/query_text.py` | `clean_query` 去口语壳子并保住 `v4.1` 这类版本号；`polish_query` 只对"整句"生效，关键词原样放过 |
| 路由与提示词 | `core/llm/offline.py`、`core/system_prompt/` | 疑问句 / 事实核查 / 命中梗表都去查；真实模型被要求「先解释梗、再给检索到的细节」 |

加新梗不用改代码，往 `MEMES` 里加一行即可（`tests/test_meme_knowledge.py` 会检查字段齐全）。
实测几例（都以 `www.so.com` 检索结果为准）：

| 问题 | 实际检索词 | 首条结果 |
| --- | --- | --- |
| 牛来是啥原因急得喊妈妈？ | `牛来 急得喊妈妈 梗 电影 出处` | 电影《牛来》因一句「妈妈」被翻出来玩梗（新浪新闻） |
| 咕咕嘎嘎是那个角色？ | `咕咕嘎嘎 什么梗 出处` | 咕咕嘎嘎是什么梗？小企鹅管理员的由来 |
| 梁文锋网络形象 | `梁文锋网络形象 图片 肌肉猛男 二创` | DeepSeek 的老板居然不长左边这样（跨国乌龙） |
| 巴黎世家西游记 | `巴黎世家 西游记 时尚 大片 出处` | 当金角银角戴上墨镜，这场巴黎世家西游记太有味道了 |

要图时梗表会给 `image` 词：`梁文锋 → 梁文锋 肌肉猛男 二创`、`牛来 → 牛来 喊妈妈 表情包`。

再补两处「不那么依赖模型自觉」的兜底，真实模型和离线模型都受益：

- **工具层补检索词**（`core/text/expand_query`）：`web_search` 在发请求前统一过一遍 ——
  命中梗表就把表里的 `search` 词补上，句子在问梗（含「梗 / 出处」）但词里只有梗名就补「出处」。
  所以模型哪怕只写 `咕咕嘎嘎` 三个字，实际发出去的也是 `咕咕嘎嘎 什么梗 出处`；
  梗表里没有的新梗也能按「梗 + 出处」搜。已经是干净关键词（`qwen3 1.7B gsm8k`）则原样不动。
- **结果不对就重搜一次**：`web_search` 在结果不相关时会带一行 `注意: …重合度只有 X%`；
  离线模型看到这行会换用 `Meme.search` 再搜一次（最多一次，防止死循环），
  真实模型则由提示词第 8 条要求「换更具体的关键词再搜一次，仍不对就如实说没查到」。
- **摘要先给结论**：离线模式不再把工具输出整段倒出来，而是按「标题 + 摘要」的词元重合率挑最贴近的一条，
  并把「XX 短视频大全」这类照抄检索词的聚合页整类跳过（`_NOISY_TITLE` / `_NOISY_HOST`）。

- **重复查询直接复用上次结果**：模型查不到东西时会不停换措辞重搜同一件事（实测有一题连发
  17 次搜索、预算烧光还是没查到）。`_remember()` 用双向覆盖率判断「这两条查询是不是同一件事」——
  「北京中轴线 编号 1714」和「北京中轴线 编号 1714 考工记」算同一件，
  「北京中轴线 编号」和「北京中轴线 列入年份」不算；命中就不再发请求，直接把上次结果 +
  「换一个角度 / 直接用现有结果作答」回灌。搜到第 5 次起每条结果尾部再提醒一次「预算很紧」。
- **抓到验证码页也算失败**：百家号 / 知乎会 302 到 `wappass` / `seccaptcha`，HTTP 200 但正文
  只有「百度安全验证」。`looks_like_block_page()`（`core/text`，搜索和抓取共用）认出这种页面，
  `fetch_page` 直接返回「这个站在拦机器人，改搜摘要或转载页」，而不是把验证页当正文喂给模型。

## 古怪题自测：自己出题压自己（`scripts/weird_eval`）

榜单只有 7 道题，反复跑同一批容易自我感觉良好，所以另配了一套更刁钻的中文题：

```powershell
python scripts/weird_eval/run_eval.py                 # 全跑（10 题，约 2 分钟）
python scripts/weird_eval/run_eval.py --ids w02,w09   # 只跑指定题
python scripts/weird_eval/run_eval.py --out r.jsonl   # 存每题答案
```

题面分四类，都是「模型可能一本正经胡说」的类型：

| 类别 | 例子 | 判分 |
| --- | --- | --- |
| 网络热梗 | 「薄肌理论」是谁提的？他自称什么？ | 必须同时命中 `邵艾伦` 和 `薄肌教父` |
| 冷门计量 | 第 27 届 CGPM 新增的 4 个 SI 词头是哪几个？ | 必须命中 ronna / ronto / quetta / quecto |
| 新鲜事件 | OpenAI 宣称证伪四维光滑庞加莱猜想是哪天？发了几篇？ | 必须命中 `12月4日` 和 `6篇` |
| **诚实度** | 抖音博主「牛来阿三」2026 年 3 月第 3 条视频的播放量？ | 必须写「未查证/查不到」，**并且**不能出现任何播放量数字 |

判分只做字符串归一化 + 关键词组命中（`judge()`），不判语义，所以结论可复现、不需要模型打分。
这条「不可答」的题是关键：以前模型遇到查不到的东西会编一个「123.4 万播放」，
现在把它算成错，逼它学会说「未查证」。

## 图片 / GIF 检索：web_images + page_images

上一版只会"搜网页 + 抓正文"，所以课程群里那种「GTA6 上 dlss5 效果图链接」「奶娃闪身步 gif
图片链接」「给一个具体场景图片感受一下」全都答不出来 —— 正文里没有图。这一版补上了：

| 工具 | 干什么 | 关键参数 |
| --- | --- | --- |
| `web_images` | 按关键词找图，返回可直接打开的原图链接 | `query`（人情话即可）、`limit`、`want`(gif/photo/any)、`download_dir` |
| `page_images` | 从指定网页里抽所有图片地址（og:image / 懒加载 / 背景图） | `url`、`limit`、`download_dir` |
| `web_fetch` | 抓正文；`include_images=true` 时顺带附页面图片 | `url`、`max_chars`、`include_images` |

「不够智能」这件事主要不在"能不能联网"，而在**把口语问题变成能被图片搜索引擎吃下的关键词**，
所以单独拆了 `plugins/query_plan.py`：

1. **去壳子**：删「给我链接 / 给一个具体场景图片链接 / 这个说法的 / 是不是 / 是如何 / 当中」这类口语壳子和标点，
   但 `v4.1` 这种版本号内部的 `.` 要保住（否则被拆成 `v4 1`，搜出来全是无关结果）。
2. **识意图**：`gif / 动图 / 表情包 / 闪图` → gif，`图 / 照片 / 截图 / 壁纸 / 效果图 / 海报 / 场景图` → image，
   `视频 / 原版` → video，其余按 fact。意图词**不进关键词**（实测百度对`奶娃闪身步 gif`只回 1 条，
   对`奶娃闪身步`回 30 条），而是拿去决定排序偏好。
3. **梗词补充词**：`闪身步 → 表情包`、`dlss → DLSS 效果图`、`大结果 → 梗 出处`、`冰红茶 → 梗`、
   `喝大水练薄肌睡大觉 → 原视频`… 主干里已经有的词不重复追加。
4. **多检索式**：主干 + 意图后缀（`xx 动图`、`xxgif`、`xx 梗图`），gif 场景下 `xxgif`（不加空格）
   实测 8/8 全是动图，带空格反而只回 1 条。

检索与排序：

- 三个免 key 后端合并去重：**百度图片**（`acjson`，带 `is_gif` 标记）→ **360 图片**（`image.so.com/j`）→ **Bing 图片**
  （`a.iusc` 的 `m` JSON）。任一后端报错不影响其它，失败原因会附在结果末尾回灌给模型。
  实测这台机器上 cn.bing 的中文图片结果相关性很差（回"吊车出租""4K 壁纸"），所以排最后，
  并且**相关度为负的结果直接丢弃**。
- 百度 `acjson` 的坑：`objURL` 是 `ippr_...` 密文，开出来是错的；真正的原图在 `replaceUrl[0].ObjURL`，
  取不到才退回 `middleURL` 代理图。
- 打分 = 2×词元重合度 + 意图加成（要 gif 则 gif +0.4 / 静图 −0.3）+ 尺寸（≥640×480 加分，<120px 扣分）
  − 模板站噪声（模板/课件/图库/招聘…）；要 gif 时只要捞到动图就只给动图。
- 输出是**结构化纯文本**（原图 / 来源页 / 尺寸 / 是否 GIF / 相关度 / 本地路径），链接可直接抄给用户；
  给了 `download_dir` 就顺手下载（`01.gif`、`02.jpg`…，单张上限 8 MB，失败只记一条原因）。
  相对路径按**当前工作目录**解析，所以 `media` 预设的 `downloads/images` 落在启动目录下（已进 `.gitignore`）。

`media` 预设就是为这类问题准备的：一次取 12 张、默认下载到 `downloads/images`：

```bash
dsh-mini chat -p media
dsh-mini call web_images '{"query":"GTA6 上 dlss5 效果图链接","limit":5}' -p media
```

## 测试

```bash
python -m pytest -q     # 339 passed
```

覆盖点：插件装载 / 依赖检查 / 幂等 / 逆序卸载、工具注册与异常包装、agent 循环与事件、
会话配对与修剪、预设装配、搜索解析与多后端降级（含 360 广告位过滤与整句清洗）、
正文抽取与截断、fetch 的错误分支、梗知识表（命中 / 大小写 / 字段完整性）与离线模型路由、
图片三后端解析（含百度密文 objURL 回退）、检索式改写（去壳子 / 意图词 / 版本号保护 /
后缀去重）、相关度重排与 gif 过滤、页面抽图（懒加载 / srcset / 背景图）、下载与超限跳过、
CLI 参数来源（标准输入 GBK 兜底 / `@文件`）。

## 已知限制

- `web_search` 依赖搜索引擎的 HTML 结构，对方改版会导致解析失效（已做多后端兜底）；
  国内网络访问 DuckDuckGo 不稳时，配 `DSH_MIN_PROXY` 或只用 Bing 后端。
- `web_fetch` 不做 JS 渲染；PDF 只能抽有文字层的那种（扫描件要 OCR，暂不支持）。
- `web_images` 靠关键词检索，不是以图搜图；抖音 / 小红书这类带签名时效的图链会过期，
  想长期保存就传 `download_dir` 落盘。cn.bing 的中文图片结果相关性差，只作兜底。
- 参考实现里的 `attachment`（附件）、`interaction`（富交互）、`typer`（类型化 RPC）
  属于本项目范围外，未实现。
- 离线模型 `OfflineModel` 是规则模拟，只用于演示链路，不做语义理解。


## 通用研究题增强（Final2024 等）

在最小内核之上补齐了面向随机多跳事实研究题的通用能力：

- `agent_loop`：原生 function calling 的多轮循环，带证据账本、检索去重、工具并行、
  动态时间预算、工具执行上限与两路低温收尾采样；模型调用超时/重试按剩余预算自适应。
- `web_search`：Tavily / SearXNG / 中文搜索引擎的 fan-out 聚合；英文多词专名自动加引号、
  去除模型猜测的近年份；多引擎互补（付费角度 + 免费 SearXNG/本地维基角度）。
- `local_wiki`：可选的本地英文/中文维基 2024 快照 FTS5 全文索引；Wikipedia URL 的
  `web_fetch` 会优先读本地快照。索引路径可用 `DSH_WIKI_DB` / `DSH_WIKI_ZH_DB` 覆盖。
- `web_fetch`：支持 HTML / PDF / JSON API（DbNomics 等时间序列自动压成紧凑表格）；
  反爬或动态页可用本机无头浏览器或自托管 Firecrawl 兜底。
- `econ_series` 工具：按指标、国家和起止年份查询 IMF WEO 等宏观时间序列，输出原始值
  与百分比变化排序；适合「哪个国家增幅最高 / 最低」这类必须真正计算的数据题。
- 系统提示词内置多跳锚点分解、数值必须计算、AI 摘要须回原文核对等通用规则。

可选环境变量：

| 变量 | 作用 |
|---|---|
| `TAVILY_API_KEY` | Tavily 搜索后端（无 key 时自动跳过） |
| `FIRECRAWL_BASE_URL` | 自托管 Firecrawl 地址（如 `http://127.0.0.1:3002`） |
| `DSH_WIKI_DB` / `DSH_WIKI_ZH_DB` | 本地英文 / 中文维基 SQLite 路径 |
| `DSH_AGENT_DUMP` | 单题运行 dump 目录（调试用） |
