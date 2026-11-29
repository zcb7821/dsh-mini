"""在课程实验报告模板上填写实验三 / 实验四的报告。

做法很保守：把模板复制一份，只做两件事——
1. 封面「实验项目」后面那串值换成实验三 / 实验四的题目；
2. 正文六章共用的那个大表格里，把每格「填写说明」段落删掉，换成自己的正文。
标题段落、表格边框、页眉页脚、页面设置一律不碰，所以版式和老师给的模板完全一致。

用法（默认两份都生成到 D 盘）::

    python scripts/fill_report_template.py            # 实验三 + 实验四
    python scripts/fill_report_template.py --lab 3    # 只生成实验三
"""

from __future__ import annotations

import argparse
import copy
from pathlib import Path

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt
from docx.text.paragraph import Paragraph

REPO = Path(__file__).resolve().parent.parent
TEMPLATE = Path.home() / "Downloads" / "课程实验报告模板 (1).docx"
OUT_DIR = Path("D:/")
TUI_PNG = REPO / "docs" / "screenshots" / "lab3-tui.png"

PROJECT_NAMES = {
    3: "dsh 最小 core 实现（实验三）",
    4: "联网工具插件 web_search / web_fetch（实验四）",
}
OUTPUTS = {
    3: OUT_DIR / "202408384242-张呈博-实验报告-实验三.docx",
    4: OUT_DIR / "202408384242-张呈博-实验报告-实验四.docx",
}

# ---------------------------------------------------------------- 基础工具


def _rpr_of(p_el):
    """取段落里第一个 run 的 rPr，用来让新段落继承模板字体（Courier New / 宋体）。"""
    for r in p_el.findall(qn("w:r")):
        rpr = r.find(qn("w:rPr"))
        if rpr is not None:
            return rpr
    return None


def _clone_empty_para(p_el):
    """复制一个段落骨架：保留 pPr，删掉所有文本内容。"""
    p = copy.deepcopy(p_el)
    for child in list(p):
        if child.tag in (qn("w:r"), qn("w:hyperlink"), qn("w:bookmarkStart"), qn("w:bookmarkEnd")):
            p.remove(child)
    return p


def _add_shot(cell, image: Path | None, caption: str = "") -> None:
    """按模板要求，用 1×1 表格把截图框起来（没有图时放占位文字）。"""
    tbl = cell.add_table(rows=1, cols=1)
    try:  # 模板自带的表格样式，用于画出边框
        tbl.style = "Table Grid"
    except KeyError:
        pass
    tcell = tbl.cell(0, 0)
    para = tcell.paragraphs[0]
    para.alignment = WD_ALIGN_PARAGRAPH.CENTER
    if image is not None and Path(image).exists():
        para.add_run().add_picture(str(image), width=Cm(14.5))
    else:
        run = para.add_run(caption or "（此处插入截图）")
        run.font.size = Pt(10.5)


def _add_code_box(cell, text: str, base_el) -> None:
    """代码放进 1×1 表格里（模板自己的示例代码就是这么排的），字体继承正文等宽字体。"""
    tbl = cell.add_table(rows=1, cols=1)
    try:
        tbl.style = "Table Grid"
    except KeyError:
        pass
    para = tbl.cell(0, 0).paragraphs[0]
    para.paragraph_format.line_spacing = 1.0
    para.paragraph_format.space_before = Pt(2)
    para.paragraph_format.space_after = Pt(2)
    run = para.add_run(text)
    rpr = _rpr_of(base_el)
    if rpr is not None:
        run._r.insert(0, copy.deepcopy(rpr))
    run.font.size = Pt(9)


def _write_para(cell, base_el, text: str, *, kind: str = "p") -> None:
    """按 kind 决定字号/间距：h=小节标题，code=代码，p=正文。"""
    p_el = _clone_empty_para(base_el)
    cell._tc.append(p_el)
    para = Paragraph(p_el, cell)
    run = para.add_run(text)
    rpr = _rpr_of(base_el)
    if rpr is not None:  # 继承模板正文字体，只调大小
        run._r.insert(0, copy.deepcopy(rpr))
    if kind == "h":
        run.bold = True
        run.font.size = Pt(10.5)
        para.paragraph_format.space_before = Pt(6)
        para.paragraph_format.space_after = Pt(2)
    elif kind == "code":
        run.font.size = Pt(9)
        para.paragraph_format.line_spacing = 1.0
        para.paragraph_format.space_before = Pt(2)
        para.paragraph_format.space_after = Pt(6)
    else:
        run.font.size = Pt(10.5)


def fill_chapter(cell, blocks) -> None:
    """保留格子里的章节标题（第一段），清掉模板自带的说明段和示例代码框，换上 blocks。"""
    for tbl in cell._tc.findall(qn("w:tbl")):  # 模板第 4/5 章的示例代码框、截图框
        cell._tc.remove(tbl)
    paragraphs = cell.paragraphs
    proto = paragraphs[1] if len(paragraphs) > 1 else paragraphs[0]
    base_el = copy.deepcopy(proto._p)
    for para in paragraphs[1:]:
        para._p.getparent().remove(para._p)
    for kind, text in blocks:
        if kind == "shot":
            _add_shot(cell, text or None)
        elif kind == "code":
            _add_code_box(cell, text, base_el)
        else:
            _write_para(cell, base_el, text, kind=kind)
    # Word 要求单元格最后是段落，截图表格放最后时补一个空段
    if len(cell._tc) and cell._tc[-1].tag == qn("w:tbl"):
        _write_para(cell, base_el, "")


def set_project(doc, value: str) -> bool:
    """把封面「实验项目」后面的值换掉（只改那串文字，不动其余 run 的空格）。"""
    for para in doc.paragraphs:
        if "实验项目" not in para.text:
            continue
        runs = para.runs
        label = next((i for i, r in enumerate(runs) if "实验项目" in r.text), None)
        if label is None:
            continue
        target = next((i for i in range(label + 1, len(runs)) if runs[i].text.strip()), None)
        if target is None:
            continue
        runs[target].text = value
        for run in runs[target + 1:]:
            if run.text.strip():
                run.text = ""
        run = runs[target]
        run.bold = False
        run.font.size = Pt(14)
        run.font.name = "仿宋"
        rfonts = run._r.get_or_add_rPr().find(qn("w:rFonts"))
        if rfonts is not None:
            rfonts.set(qn("w:eastAsia"), "仿宋")
        return True
    return False


# ============================================================ 实验三内容

LAB3: dict[int, list[tuple[str, str]]] = {
    0: [
        ("p", "1.目的是理解「agent harness 不等于直接调大模型」：要求用 Python 复刻参考实现 deepseek-harness 的最小 core，"
              "把请求组装、tool_call 解析、工具执行、结果回灌串成闭环，需要依赖 openai 兼容的 chat completions 接口与 httpx。"),
        ("p", "2.目的是把原先平铺的代码按职责拆开：要求 core 分成 agent / agent_loop / llm / scope / session / system_prompt / tools "
              "七个平行模块，且核心不装载任何插件也能单测，需要依赖 pytest。"),
        ("p", "3.目的是实现最小插件内核：要求插件能声明依赖 inject、暴露服务 provide / require、按逆序卸载，并可用 preset 一键装配，"
              "需要依赖 Python 3.10+ 的类型标注能力。"),
    ],
    1: [
        ("p", "大模型的 chat completions 接口是无状态的：调用方发一串 messages，模型回一段文本或一个 tool_calls，这次请求就结束了。"
              "所以「会调工具的 agent」不是模型自带的能力，而是调用方在循环里做出来的。一轮问答固定六步："),
        ("p", "① 用户消息写入会话；② 组装 system prompt（含当前工具清单）+ 历史消息 + 工具 JSON Schema；③ 调模型；"
              "④ 模型要调工具就按名字查注册表、执行、计时，再把结果作为 role=tool 消息回灌；⑤ 回到 ③，直到模型不再返回 tool_calls；"
              "⑥ 最后那条 content 就是回答。"),
        ("p", "两个必须处理的细节：assistant.tool_calls 里每个 id 都要有对应的 tool 消息，否则下一次请求会被 API 拒（400）；"
              "循环必须有步数上限，否则模型反复调工具会死循环。因此 core 按职责拆成七个平行模块："),
        ("code", "core/\n"
                 "├── agent/agent.py        Agent 本体：模型 + 会话 + 工具注册表 + 预算\n"
                 "├── agent_loop/loop.py    主循环状态机（唯一「像 agent」的地方）\n"
                 "├── llm/                  ChatModel 协议 / DeepSeek 客户端 / 离线演示模型\n"
                 "├── scope/scope.py        步数预算、事件发射、耗时统计\n"
                 "├── session/              消息类型、API 投影、准备流水线与历史裁剪\n"
                 "├── system_prompt/        默认提示词 + 按工具动态拼装\n"
                 "├── tools/                Tool 协议、注册表、内置工具\n"
                 "└── plugin.py             Plugin / Context / Runtime 插件内核"),
        ("p", "实验内容：按这个目录把代码搬过去、修好 import，让 62 个离线用例全绿，并能用 dsh-mini chat 演示工具调用。"),
    ],
    2: [
        ("p", "硬件：个人笔记本（x86_64，纯 CPU）。软件：Windows 11 + Windows PowerShell（UTF-8 代码页），"
              "Python 3.13.7，依赖 httpx / beautifulsoup4 / lxml / pytest。"),
        ("p", "项目用 src 布局，以可编辑方式安装，这样任何目录下都能直接用 dsh-mini 命令："),
        ("code", "# pyproject.toml\n"
                 "[project.scripts]\n"
                 "dsh-mini = \"dsh_mini.cli:main\"\n\n"
                 "# 安装 + 验证\n"
                 "pip install -e . --no-build-isolation\n"
                 "dsh-mini presets"),
        ("p", "没有 DEEPSEEK_API_KEY 时不必配置：cli 会提示并自动切到离线演示模型（offline-mock），"
              "工具链路照样能跑，方便在机房 / 答辩现场演示。"),
    ],
    3: [
        ("h", "4.1 基础配置：src 布局 + 可编辑安装"),
        ("p", "要解决的问题为「裸 python 找不到包、也没有 dsh-mini 命令」，需要使用 pip 的可编辑安装，"
              "得到可用的命令行入口和固定的依赖版本。"),
        ("code", "pip install -e . --no-build-isolation\n"
                 "dsh-mini presets        # 输出 minimal / research / web 三套预设\n"
                 "dsh-mini tools -p web   # 输出当前预设装载的工具清单"),
        ("h", "4.2 核心代码：插件内核（Plugin / Context / Runtime）"),
        ("p", "要解决的问题为「新增能力不能改核心」，需要插件能声明依赖并幂等装载。"
              "如下是 Runtime.load 核心代码，用于装载插件并检查依赖，依赖缺失时直接报错定位："),
        ("code", "def load(self, name, config=None):\n"
                 "    if name in self._plugins:            # 幂等：同名插件只装一次\n"
                 "        return self._plugins[name]\n"
                 "    cls = self.catalog.get(name)\n"
                 "    if cls is None:\n"
                 "        raise PluginError(f\"未知插件 {name!r}\")\n"
                 "    plugin = cls()\n"
                 "    missing = [d for d in plugin.inject if d not in self.services]\n"
                 "    if missing:                          # 依赖检查：缺服务直接报错，不半装载\n"
                 "        raise PluginError(f\"插件 {name!r} 缺少依赖服务: {', '.join(missing)}\")\n"
                 "    ctx = Context(self, name, config)\n"
                 "    plugin.apply(ctx)                    # 真正干活：注册工具 / provide 服务\n"
                 "    self._plugins[name] = plugin\n"
                 "    self._contexts[name] = ctx\n"
                 "    self._order.append(name)             # 记录顺序，卸载时逆序执行\n"
                 "    return plugin"),
        ("p", "卸载走 Runtime.dispose：按 self._order 倒序先跑 ctx.on_dispose 回调（关闭 httpx client），"
              "再调插件的 teardown，最后清空服务表和注册表。"),
        ("h", "4.3 核心代码：主循环（agent_loop/loop.py）"),
        ("p", "如下是 run_loop 核心代码（省略事件发射细节），用于实现「模型 ↔ 工具」闭环，得到最终回答："),
        ("code", "def run_loop(agent, user_text):\n"
                 "    text = (user_text or \"\").strip()\n"
                 "    session = agent.session\n"
                 "    session.add_user(text)\n"
                 "    scope = AgentScope(session_id=session.id, max_steps=agent.max_steps,\n"
                 "                       on_event=agent.forward_event)\n"
                 "    while True:\n"
                 "        try:\n"
                 "            step = scope.begin_step()      # 超出预算抛 ScopeExceeded\n"
                 "        except ScopeExceeded:\n"
                 "            return \"已达到最大工具调用步数，为避免死循环已停止。\"\n"
                 "        messages = session.build_request_messages(agent.tools.names())\n"
                 "        response = agent.model.chat(messages, tools=agent.tools.schemas() or None)\n"
                 "        session.add_assistant(response.content,\n"
                 "                              [c.to_api() for c in response.tool_calls] or None)\n"
                 "        if not response.tool_calls:        # 不再调工具 → 这条就是最终回答\n"
                 "            session.trim()\n"
                 "            return response.content or \"（模型返回了空内容）\"\n"
                 "        for call in response.tool_calls:\n"
                 "            result = agent.tools.execute(call.name, call.arguments)\n"
                 "            session.add_tool(call.id, agent.truncate_tool_output(result.content))\n"
                 "        session.trim()"),
        ("h", "4.4 核心代码：历史配对与裁剪（session/prepare.py）"),
        ("p", "要解决的问题为「工具结果和请求对不上会被 API 拒」，需要在每次请求前跑一遍准备流水线。"
              "如下是其中两级核心代码，用于补齐被中断的调用、裁剪过长历史且不拆散 tool_call 与结果："),
        ("code", "def close_pending_tools(payload):\n"
                 "    \"\"\"给没有结果的 tool_call 补一条占位消息（进程被杀 / Ctrl+C）。\"\"\"\n"
                 "    for call_id in ToolHistory.from_messages(payload.messages).unanswered:\n"
                 "        payload.messages.append(\n"
                 "            Message(role=\"tool\", content=INTERRUPTED_TOOL_CONTENT, tool_call_id=call_id)\n"
                 "        )\n\n"
                 "def trim_history(payload):\n"
                 "    \"\"\"超长就从头裁，且绝不把 tool_call 和它的结果拆开。\"\"\"\n"
                 "    messages = payload.messages\n"
                 "    while len(messages) > payload.max_messages:\n"
                 "        head = messages.pop(0)\n"
                 "        if head.role == \"assistant\" and head.tool_calls:\n"
                 "            ids = {call.get(\"id\") for call in head.tool_calls}\n"
                 "            while messages and messages[0].role == \"tool\" and messages[0].tool_call_id in ids:\n"
                 "                messages.pop(0)\n"
                 "        while messages and messages[0].role == \"tool\":\n"
                 "            messages.pop(0)"),
        ("p", "会话对外只暴露投影：SessionSurface.project 每次新建 dict，模型适配层改不坏内部状态。"),
        ("code", "def project(self, messages):\n"
                 "    payload = [{\"role\": \"system\", \"content\": self.system_prompt}]\n"
                 "    payload.extend(message.to_api() for message in messages)\n"
                 "    return payload"),
        ("h", "4.5 运行与自测"),
        ("p", "要解决的问题为「看不到中间过程就没法证明工具真的被调用」，需要使用 TUI 实时打印 request / tool_call / "
              "tool_result 事件，并跑一遍离线用例确认没有回归。"),
        ("code", "python scripts/demo_lab3.py     # 离线录一遍 TUI，导出 HTML / SVG\n"
                 "python -m pytest -q             # 62 个用例，全部离线"),
    ],
    4: [
        ("p", "单元测试：python -m pytest -q 全部通过（62 个用例）。测试用 httpx.MockTransport 注入假响应，"
              "覆盖插件装载顺序、依赖缺失报错、tool_call 配对、历史裁剪、预算超限、TUI 渲染等，全程不联网。"),
        ("shot", str(TUI_PNG)),
        ("p", "上图是离线模型驱动下的 TUI 界面：输入问题后模型先返回 tool_call（echo / calculator），"
              "工具结果以 tool 消息回灌，再请求一次模型得到最终回答，事件逐条打印，说明主循环和注册表是通的。"),
        ("p", "调试记录：① 非交互终端里 prompt_toolkit 拿不到 console 会直接抛异常，改成捕获后退化为 input() 逐行读取；"
              "② 会话裁剪早期会把 tool_call 和结果拆开，导致下一次请求 400，加了成对丢弃的逻辑；"
              "③ PowerShell 里的 python 指向的不是项目 venv，命令报找不到模块，最后统一用 pip install -e 装到 PATH 上的解释器。"),
    ],
    5: [
        ("p", "实验三做完最大的收获是：agent 的能力边界其实由「循环 + 注册表 + 会话」三件事决定，模型只负责决策。"
              "把这层拆出来之后，换模型、加工具、改提示词都不用碰主循环，这也是参考实现强调分层的原因。"),
        ("p", "分层的代价是要处理一堆「历史不合法」的边界（中断的 tool_call、裁剪后的孤儿 tool 消息），"
              "这些在一个大函数里根本不会想到。写测试比写功能花的时间多，但正是这些用例让重构没有退化。"),
        ("p", "2026 年 11 月 29 日"),
    ],
}

# ============================================================ 实验四内容

LAB4: dict[int, list[tuple[str, str]]] = {
    0: [
        ("p", "1.目的是把联网检索做成插件而不改核心：要求实现 web_search，在没有任何 API key 的情况下也能搜到结果，"
              "需要依赖 httpx 与 BeautifulSoup，以及可直接访问的搜索页。"),
        ("p", "2.目的是拿到网页正文并控制上下文长度：要求实现 web_fetch，抓取网页、去掉脚本 / 导航等噪声、按字数截断，"
              "需要依赖 httpx 与 lxml 解析。"),
        ("p", "3.目的是验证插件化装配：要求通过 preset 一行切换工具集，并且后端全挂时要给出可定位的错误，"
              "需要依赖实验三实现的 Plugin / Context / Runtime 与 ToolRegistry。"),
    ],
    1: [
        ("p", "搜索引擎的结果页本质是普通 HTML：用 httpx 取回页面，再用 BeautifulSoup 按选择器取出「标题 / 链接 / 摘要」，"
              "拼成纯文本回灌给模型即可。难点不在解析，而在可用性——单一后端随时可能被墙或改版，所以做成多后端逐级兜底："
              "Bing（国内通常直连）→ DuckDuckGo HTML → DuckDuckGo Lite，配了 TAVILY_API_KEY 时优先用 Tavily 接口。"),
        ("p", "抓正文则是反向操作：把 script / style / nav / footer 等噪声节点 decompose 掉，取 body 文本压掉空行，"
              "超过 max_chars 就截断并注明原始长度，避免把上下文一次性塞爆。"),
        ("p", "两个实现要点：① 关键词必须走 httpx 的 params={\"q\": query} 编码，不能手工拼进 URL，否则中文、空格和 & 会把查询拆坏；"
              "② httpx.Client 在插件 apply 里创建，并用 ctx.on_dispose(client.close) 登记关闭，插件卸载不留连接。"),
        ("p", "内容上只新增两个插件类和一个 preset，core 与主循环零改动："),
        ("code", "plugins/\n"
                 "├── session.py        会话插件：提供 session 服务（实验三）\n"
                 "├── builtin_tools.py  echo / now / calculator（实验三）\n"
                 "├── web_search.py     web_search 工具（实验四）\n"
                 "└── web_fetch.py      web_fetch 工具（实验四）"),
    ],
    2: [
        ("p", "硬件：个人笔记本（x86_64，纯 CPU）。软件：Windows 11 + Windows PowerShell（UTF-8 代码页），Python 3.13.7。"),
        ("p", "需要能访问外网；校园网 / 代理环境下可用环境变量 DSH_MIN_PROXY 指定代理，两个插件都会读取它。"),
        ("p", "安装联网依赖并确认工具装载成功："),
        ("code", "pip install httpx beautifulsoup4 lxml\ndsh-mini tools -p web\n"
                 "# 输出应包含 echo / now / calculator / web_search / web_fetch"),
    ],
    3: [
        ("h", "4.1 基础配置：preset=web 装配两个插件"),
        ("p", "要解决的问题为「怎么让 agent 多出两个联网工具」，需要在 presets.py 里登记插件组合；"
              "Runtime 按顺序装载并下发每个插件的配置，核心代码不需要任何改动。"),
        ("code", "WEB = Preset(\n"
                 "    name=\"web\",\n"
                 "    description=\"在 minimal 上追加联网能力：web_search / web_fetch\",\n"
                 "    plugins=(\"session\", \"builtin_tools\", \"web_search\", \"web_fetch\"),\n"
                 "    config={\n"
                 "        \"web_search\": {\"timeout\": 20, \"limit\": 5},\n"
                 "        \"web_fetch\": {\"timeout\": 25, \"max_chars\": 6000},\n"
                 "    },\n"
                 ")\n\n"
                 "for name in preset.plugins:                 # Runtime.load_preset\n"
                 "    self.load(name, preset.config_for(name))"),
        ("h", "4.2 核心代码：web_search 的多后端降级"),
        ("p", "要解决的问题为「免 key 且国内网络可用」，需要按可达性排后端并逐级兜底。"
              "如下是 search() 核心代码，用于一次搜索返回标题 / 链接 / 摘要："),
        ("code", "_BACKENDS = (\n"
                 "    (\"bing\", \"https://cn.bing.com/search\", parse_bing),\n"
                 "    (\"duckduckgo-html\", \"https://html.duckduckgo.com/html/\", parse_ddg_html),\n"
                 "    (\"duckduckgo-lite\", \"https://lite.duckduckgo.com/lite/\", parse_ddg_lite),\n"
                 ")\n\n"
                 "def search(client, query, limit=5, tavily_key=None):\n"
                 "    if tavily_key:                              # 配了 key 优先 Tavily\n"
                 "        hits = _tavily(client, query, limit, tavily_key)\n"
                 "        if hits:\n"
                 "            return format_hits(\"tavily\", hits)\n"
                 "    errors = []\n"
                 "    for name, url, parser in _BACKENDS:\n"
                 "        try:\n"
                 "            # 关键词走 params 交给 httpx 编码：中文 / 空格 / & 都不会把查询拆坏\n"
                 "            response = client.get(url, params={\"q\": query})\n"
                 "            response.raise_for_status()\n"
                 "            hits = parser(response.text, limit)\n"
                 "            if hits:\n"
                 "                return format_hits(name, hits)\n"
                 "            errors.append(f\"{name}: 解析到 0 条结果\")\n"
                 "        except Exception as exc:\n"
                 "            errors.append(f\"{name}: {type(exc).__name__}: {exc}\")\n"
                 "    raise RuntimeError(\"所有搜索后端均失败 → \" + \"; \".join(errors[-3:]))"),
        ("h", "4.3 核心代码：web_fetch 抽正文并截断"),
        ("p", "要解决的问题为「网页 HTML 塞进上下文会撑爆 token」，需要去噪后只留正文。"
              "如下是 extract_text 核心代码，用于把 HTML 变成纯文本并按 max_chars 截断："),
        ("code", "_NOISE = (\"script\", \"style\", \"noscript\", \"nav\", \"footer\", \"header\", \"aside\", \"form\", \"iframe\", \"svg\")\n\n"
                 "def extract_text(html, max_chars=6000):\n"
                 "    soup = BeautifulSoup(html or \"\", \"lxml\")\n"
                 "    for tag in soup(_NOISE):        # 去掉脚本 / 导航 / 页脚等噪声\n"
                 "        tag.decompose()\n"
                 "    title = soup.title.get_text(strip=True) if soup.title else \"\"\n"
                 "    body = soup.body or soup\n"
                 "    text = \"\\n\".join(l.strip() for l in body.get_text(\"\\n\").splitlines() if l.strip())\n"
                 "    if title:\n"
                 "        text = f\"{title}\\n\\n{text}\"\n"
                 "    if len(text) > max_chars:\n"
                 "        text = text[:max_chars] + f\"\\n…（已截断，原始长度 {len(text)} 字符）\"\n"
                 "    return text"),
        ("h", "4.4 端到端自检"),
        ("p", "要解决的问题为「证明 agent 真的会调工具而不是背诵答案」，需要一条不依赖模型 key 的自检脚本："
              "它用离线模型触发 web_search → web_fetch，任一环节失败即非零退出码。"),
        ("code", "python scripts/demo_lab4.py\n"
                 "# 输出：命中的搜索后端与结果条数、web_fetch 抓到的正文前若干字\n"
                 "# 失败时退出码非 0，可直接接进 CI"),
    ],
    4: [
        ("p", "① 联网自检：python scripts/demo_lab4.py 退出码 0，说明搜索、抓取、结果回灌三步都通，"
              "下图为该脚本的实际输出（三个后端中的可用者返回结果）。"),
        ("shot", ""),
        ("p", "② 真实模型对话：配置 DEEPSEEK_API_KEY 后执行 dsh-mini chat -p web，"
              "模型会自己决定先 web_search 找链接，再 web_fetch 精读其中一条，最后给出带链接的回答。"),
        ("shot", ""),
        ("p", "分析：搜索走真实 HTTP，后端顺序按国内可达性排（Bing 在前），任一后端被墙会自动换下一个，"
              "全部失败才抛错并带上最近三条失败原因；抓取把 max_chars 设在工具层，避免把上下文一次性塞爆。"
              "调试中修过一个隐蔽 bug：关键词最初是手工拼进 URL 的，中文和 & 会被截断成半句，"
              "改成 params={\"q\": query} 交给 httpx 编码后恢复正常。"),
    ],
    5: [
        ("p", "实验四验证了「能力扩展不用改核心」：新增两个工具只是两个 Plugin 类加一条 preset，"
              "Runtime、Agent、主循环一行都没动，这是插件化最实际的收益。"),
        ("p", "另一个收获是对不可靠外部依赖的处理：多后端降级、连接阶段快速失败、正文截断、卸载时关闭客户端，"
              "这些细节决定工具在真实网络里到底能不能用。"),
        ("p", "2026 年 11 月 29 日"),
    ],
}


# ============================================================ 入口


def build(lab: int, template: Path) -> Path:
    """复制模板 → 换实验项目 → 填六章 → 存到 D 盘。"""
    out = OUTPUTS[lab]
    out.parent.mkdir(parents=True, exist_ok=True)
    doc = Document(str(template))
    if not set_project(doc, PROJECT_NAMES[lab]):
        raise SystemExit("没找到封面「实验项目」那一行，模板可能改过了")
    chapters = LAB3 if lab == 3 else LAB4
    table = doc.tables[0]
    for index, blocks in chapters.items():
        fill_chapter(table.rows[index].cells[0], blocks)
    doc.save(str(out))
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="在课程模板上填写实验三 / 实验四报告")
    parser.add_argument("--lab", type=int, choices=(3, 4), action="append", help="只填指定实验，可重复")
    parser.add_argument("--template", default=str(TEMPLATE), help="模板路径")
    args = parser.parse_args(argv)

    template = Path(args.template)
    if not template.exists():
        raise SystemExit(f"模板不存在: {template}")

    for lab in args.lab or (3, 4):
        out = build(lab, template)
        print(f"已生成 {out}（{out.stat().st_size / 1024:.1f} KB）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

