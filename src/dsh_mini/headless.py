"""无人值守入口：一个问题进，一段答案出。

给评测平台（harness-bench 等）当「可执行文件」用。这类平台不是让人点菜单，
而是把 agent 当子进程反复拉起，命令行长这样：

    run-agent.exe --baseurl https://bench.xxx/model/v1 --key <一次性 token> prompt "题目"

于是这里刻意 **不经过 typer / Click**：参数自己扫一遍，平台多传、少传、改大小写
都不会蹦出 ``No such option``。

平台要求的标准输出（见站点 ``#docs/agent``）不是纯答案，而是一个结果块：

    <hb_result>
    {"answer": "42", "outputs": [], "trace": "C:\\...\\work\\trace.jsonl"}
    </hb_result>

- ``answer``：最终答案字符串（评测方打分的就这个字段）；
- ``outputs``：产物文件数组，没有产物就填 ``[]``；
- ``trace``：本机轨迹文件的 **绝对路径**，UTF-8 JSONL，每行一条消息/工具调用，
  至少一条记录；文件缺失、空行、字段不合格都会被判 ``output_error``。

约定：

- stdout：结果块（``--plain`` 时退化成只有答案，方便人看）；
- stderr：工具调用过程（``--trace``）与错误，随便看；
- 退出码：0 = 正常作答；2 = 根本没拿到题目。

附件（``![附件 1](https://…/assets/…?ticket=…)``）在轨迹里只保留编号，
临时凭据也一律不落盘 —— 这是平台明确要求的两条「脱敏」规则。

附件本身要读：``core/attachments.py`` 会先把图片下载下来、用模型做一次视觉调用
把图里的文字读成纯文本拼回题面（题干往往只说「根据附件里的索引卡…」），
读不出来时只降级、不拒答。

模型通道优先用 ``--baseurl`` / ``--key``（平台发的临时通道，token 消耗才算在榜单上），
没给就回落到 ``.env`` 里的 ``DEEPSEEK_BASE_URL`` / ``DEEPSEEK_API_KEY``。
"""

from __future__ import annotations

import base64
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any, Optional, Sequence

from rich.console import Console

from .core.agent import Agent
from .core.attachments import prepare_question
from .core.llm import DeepSeekModel, LLMError, OfflineModel
from .core.net import inherit_tls_env, proxy_in_use
from .core.plugin import PluginError, Runtime
from .plugins import PLUGIN_CATALOG
from .presets import get_preset

__all__ = ["build_trace", "format_result", "main", "model_from_key", "parse_argv", "strip_links"]

#: 平台用一对标记包住最终 JSON，标记外的日志会被忽略
_HB_OPEN = "<hb_result>"
_HB_CLOSE = "</hb_result>"

#: Markdown 链接/图片：``![附件 1](https://…?ticket=…)`` → ``[附件 1]``
_MD_LINK = re.compile(r"!?\[([^\]\n]{0,80})\]\((?:[^()\n]|\([^()\n]*\))*\)")

#: 轨迹文件名字（平台只要求扩展名是 .jsonl，名字自定）
TRACE_NAME = "trace.jsonl"


# 后面跟一个值的开关（统一转小写比较，兼容 --base-url / --baseurl 等写法）
_VALUE_FLAGS = {
    "--baseurl": "base_url",
    "--base-url": "base_url",
    "--base_url": "base_url",
    "--api-base": "base_url",
    "--key": "api_key",
    "--api-key": "api_key",
    "--api_key": "api_key",
    "--apikey": "api_key",
    "--token": "api_key",
    "--model": "model",
    "-m": "model",
    "--preset": "preset",
    "-p": "preset",
    "--max-steps": "max_steps",
    "--max_steps": "max_steps",
    "--timeout": "timeout",
    "--budget": "budget",
}
# 后面紧跟题目的关键字（平台用的就是 prompt）
_QUESTION_FLAGS = {"prompt", "--prompt", "--question", "--task", "-q", "--query"}

# 不需要值的开关
_BOOL_FLAGS = {"--offline": "offline", "--trace": "trace", "--plain": "plain"}


def model_from_key(key: Optional[str]) -> Optional[str]:
    """从平台发的一次性 token 里读出模型名。

    token 形如 ``model:run_xxx:ws-xxxx:223:1796871802:deepseek-v4.1-flash.<签名>``，
    前半段是 base64url。读不出来就返回 None，交给 ``DSH_MIN_MODEL`` 决定。
    """
    if not key:
        return None
    payload = key.split(".")[0]
    payload += "=" * (-len(payload) % 4)
    try:
        raw = base64.urlsafe_b64decode(payload.encode("ascii")).decode("utf-8", "replace")
    except Exception:  # noqa: BLE001 - token 来自外部，格式坏了就当没有
        return None
    parts = [part for part in raw.split(":") if part]
    for part in reversed(parts):
        if any(tag in part for tag in ("deepseek", "gpt", "claude", "qwen", "glm", "kimi")):
            return part
    return None



def parse_argv(argv: Sequence[str]) -> dict[str, Any]:
    """把命令行扫成字典；认不出的开关记进 ``ignored`` 而不是报错。"""
    options: dict[str, Any] = {
        "question": "",
        "base_url": None,
        "api_key": None,
        "model": None,
        "preset": "web",
        "max_steps": 12,
        "timeout": None,
        "budget": 110.0,
        "offline": False,
        "trace": False,
        "plain": False,
        "stdin": False,
        "ignored": [],
    }
    words: list[str] = []
    index = 0
    while index < len(argv):
        token = argv[index]
        lowered = token.lower()

        if token.startswith("-") and "=" in token:
            name, _, value = token.partition("=")
            mapped = _VALUE_FLAGS.get(name.lower())
            if mapped:
                options[mapped] = value
                index += 1
                continue

        if lowered in _BOOL_FLAGS:
            options[_BOOL_FLAGS[lowered]] = True
            index += 1
            continue

        if lowered in _QUESTION_FLAGS:
            index += 1
            collected: list[str] = []
            while index < len(argv) and not argv[index].startswith("-"):
                collected.append(argv[index])
                index += 1
            options["question"] = " ".join(collected)
            continue

        if lowered in _VALUE_FLAGS:
            mapped = _VALUE_FLAGS[lowered]
            if index + 1 < len(argv):
                options[mapped] = argv[index + 1]
                index += 2
            else:
                index += 1
            continue

        if token == "-":
            options["stdin"] = True
            index += 1
            continue

        if token.startswith("-") and len(token) > 1:
            options["ignored"].append(token)
            index += 1
            continue

        words.append(token)
        index += 1

    if not options["question"] and words:
        options["question"] = " ".join(words)
    return options


def _positive_int(value: Any, fallback: int) -> int:
    """把 ``--max-steps`` 之类的输入转成正整数，转不动就用默认值。"""
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        return fallback
    return number if number > 0 else fallback


def _positive_float(value: Any, fallback: float) -> float:
    """把 ``--budget``（秒）转成正数；``0`` / 空值表示不限，返回 ``None``。"""
    if value in (None, "", 0, "0"):
        return None
    try:
        number = float(str(value).strip())
    except (TypeError, ValueError):
        return fallback
    return number if number > 0 else None


def strip_links(text: str) -> str:
    """Markdown 链接只留文字：``![附件 1](https://…?ticket=…)`` → ``[附件 1]``。

    平台明确要求轨迹里省略带签名的临时链接（那串 ticket 等同于凭据）。
    """
    return _MD_LINK.sub(lambda match: f"[{match.group(1)}]", text or "")


def _scrub(text: str, secret: Optional[str]) -> str:
    """轨迹里不能出现一次性凭据。"""
    out = strip_links(text)
    if secret:
        out = out.replace(secret, "***")
    return out


def _tool_result_text(content: Any, limit: int = 4000) -> str:
    """工具结果压成一行短文本：平台只要求能看懂，不需要全文。"""
    text = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
    text = " ".join(str(text).split())
    return text[:limit]


def build_trace(
    session: Any,
    question: str = "",
    answer: str = "",
    secret: Optional[str] = None,
) -> list[dict[str, Any]]:
    """把会话整理成平台要求的轨迹记录（一条消息 / 一次工具调用一行）。

    字段固定为 ``seq`` / ``turn`` / ``time`` / ``role`` / ``content``（工具行换成
    ``name`` / ``arguments`` / ``result``），多一个字段都会被平台判不合格。
    """
    now = int(time.time() * 1000)
    records: list[dict[str, Any]] = []
    turn = 0

    def push(**fields: Any) -> None:
        records.append({"seq": len(records), "turn": turn, "time": now, **fields})

    system = _scrub(getattr(session, "system_prompt", "") or "", secret).strip()
    if system:
        push(role="system", content=system)

    tool_index: dict[str, int] = {}
    messages = getattr(session, "raw", None)
    if callable(messages):  # Session.raw() 是方法，不是属性
        messages = messages()
    for message in messages or []:
        role = getattr(message, "role", "")
        content = _scrub(getattr(message, "content", "") or "", secret)
        if role == "user":
            turn += 1
            push(role="user", content=content)
        elif role == "assistant":
            if content.strip():
                push(role="assistant", content=content)
            for call in getattr(message, "tool_calls", None) or []:
                function = call.get("function") or {}
                raw_arguments = function.get("arguments") or "{}"
                try:
                    arguments = json.loads(raw_arguments)
                except (TypeError, ValueError):
                    arguments = {"raw": _scrub(str(raw_arguments), secret)}
                push(role="tool", name=str(function.get("name") or ""), arguments=arguments, result="")
                tool_index[str(call.get("id") or "")] = len(records) - 1
        elif role == "tool":
            index = tool_index.get(str(getattr(message, "tool_call_id", "") or ""))
            if index is not None:
                records[index]["result"] = _scrub(_tool_result_text(content), secret)

    # 兜底：平台要求至少一条记录，且要有 user/assistant 的骨架
    if not any(record.get("role") == "user" for record in records):
        turn = 1
        records.insert(0, {"seq": 0, "turn": 1, "time": now, "role": "user", "content": _scrub(question, secret)})
        for index, record in enumerate(records):
            record["seq"] = index
    if not any(record.get("role") == "assistant" and record.get("content") for record in records):
        records.append(
            {
                "seq": len(records),
                "turn": max(turn, 1),
                "time": now,
                "role": "assistant",
                "content": _scrub(answer, secret),
            }
        )
    return records


def _trace_dir() -> Path:
    """轨迹写到平台给的临时工作目录（runner 会把 cwd 设成那里）。"""
    for candidate in (os.environ.get("DSH_AGENT_CWD"), os.getcwd()):
        if not candidate:
            continue
        directory = Path(candidate)
        if directory.is_dir():
            return directory
    return Path.cwd()


def write_trace(
    session: Any,
    question: str = "",
    answer: str = "",
    secret: Optional[str] = None,
    directory: Optional[Path] = None,
) -> str:
    """写出 ``trace.jsonl`` 并返回绝对路径；写不出来就退到临时目录。"""
    records = build_trace(session, question, answer, secret)
    body = "\n".join(json.dumps(record, ensure_ascii=False) for record in records) + "\n"
    for target in (directory or _trace_dir(), Path(os.environ.get("TEMP") or ".")):
        path = Path(target) / TRACE_NAME
        try:
            path.write_text(body, encoding="utf-8")
        except OSError:
            continue
        return str(path.resolve())
    return ""


def dump_result(question: str, answer: str, trace_path: str, secret: Optional[str] = None) -> Optional[Path]:
    """``DSH_AGENT_DUMP=<dir>`` 时把这一题的原样留档（题面 / 答案 / 轨迹）。

    平台的 attempt 目录交卷后立刻删除，想复盘「平台到底给了什么题、我们答了什么」
    只能自己留一份。默认关闭，评测时在启动 Runner 的终端里设环境变量即可：

    ``set DSH_AGENT_DUMP=%TEMP%\\hbdump``
    """
    directory = os.environ.get("DSH_AGENT_DUMP")
    if not directory:
        return None
    try:
        target = Path(directory)
        target.mkdir(parents=True, exist_ok=True)
        trace_text = ""
        if trace_path:
            try:
                trace_text = Path(trace_path).read_text(encoding="utf-8")
            except OSError:
                trace_text = ""
        payload = {
            "time": int(time.time() * 1000),
            "question": _scrub(question, secret),
            "answer": answer,
            "trace": trace_path,
            "trace_jsonl": trace_text,
        }
        path = target / f"{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}.json"
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return path
    except OSError:
        return None


def format_result(answer: str, trace_path: str, outputs: Optional[list[dict[str, Any]]] = None) -> str:
    """平台只认这一个块：三个字段都必填，``outputs`` 没有产物就是空数组。"""
    payload = {"answer": answer, "outputs": outputs or [], "trace": trace_path}
    return f"{_HB_OPEN}\n{json.dumps(payload, ensure_ascii=False)}\n{_HB_CLOSE}"



def main(argv: Optional[Sequence[str]] = None) -> int:
    """跑一轮：读题 → 装配 → 作答 → 打印。返回进程退出码。"""
    raw = list(sys.argv[1:] if argv is None else argv)
    options = parse_argv(raw)
    err = Console(stderr=True, width=110)

    from .cli import _load_env, _read_stdin_text  # 复用 .env 加载与编码兜底

    _load_env()

    # 平台把代理与临时 CA 都放在环境变量里，httpx 是建客户端时才读的；
    # 这里先把 REQUESTS_CA_BUNDLE 这类写法归一成 SSL_CERT_FILE，否则 TLS 直接失败。
    certificate = inherit_tls_env()
    if options["trace"]:
        detail = f"代理={proxy_in_use() or '直连'}"
        if certificate:
            detail += f" CA={certificate}"
        err.print(f"[dim]{detail}[/dim]")

    question = str(options["question"]).strip()
    if not question:
        question = _read_stdin_text().strip()
    if not question:
        err.print("[red]没有拿到题目：既没有 prompt/位置参数，标准输入也是空的。[/red]")
        return 2

    # 临时探测：DSH_PROBE_INPUT=<文件路径> 时，把平台下发的原始输入（argv 题目 +
    # stdin 全文 + 相关环境变量）原样落盘，用于确认「图片附件到底以什么形式下发」。
    probe = os.environ.get("DSH_PROBE_INPUT")
    if probe:
        try:
            stdin_raw = ""
            try:
                buf = getattr(sys.stdin, "buffer", None)
                stdin_raw = buf.read().decode("utf-8", "replace") if buf else sys.stdin.read()
            except Exception:  # noqa: BLE001
                stdin_raw = ""
            env_keys = [k for k in os.environ if any(t in k.lower() for t in ("agent", "hb", "bench", "asset", "image", "ticket", "fixture", "task", "ws"))]
            env_snap = {k: os.environ[k][:200] for k in env_keys}
            # 平台可能把附件图片放在 agent 的 cwd（或父目录）里，一并列出文件名和大小
            cwd_files = []
            for base in (Path.cwd(), Path.cwd().parent):
                try:
                    for p in sorted(base.rglob("*")):
                        if p.is_file():
                            try:
                                cwd_files.append((str(p), p.stat().st_size))
                            except OSError:
                                cwd_files.append((str(p), -1))
                except OSError:
                    continue
                if len(cwd_files) > 200:
                    break
            Path(probe).write_text(
                json.dumps(
                    {
                        "argv_question": question,
                        "argv_all": raw,
                        "stdin_raw": stdin_raw[:5000],
                        "env_snap": env_snap,
                        "cwd": str(Path.cwd()),
                        "cwd_files": cwd_files[:200],
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
        except Exception:  # noqa: BLE001 - 探测失败不影响评测
            pass

    try:
        preset = get_preset(str(options["preset"]))
    except ValueError as exc:
        err.print(f"[red]{exc}[/red]")
        return 2

    api_key = options["api_key"]
    base_url = options["base_url"]
    if api_key:
        os.environ["DEEPSEEK_API_KEY"] = str(api_key)
    if base_url:
        os.environ["DEEPSEEK_BASE_URL"] = str(base_url)

    llm: Any = None
    runtime = Runtime(PLUGIN_CATALOG, console=err)
    try:
        try:
            runtime.load_preset(preset)
        except PluginError as exc:
            err.print(f"[red]预设加载失败：{exc}[/red]")
            return 2

        if options["offline"]:
            llm = OfflineModel()
        else:
            try:
                llm = DeepSeekModel(
                    api_key=api_key,
                    base_url=base_url,
                    model=options["model"] or model_from_key(api_key),
                    timeout=float(options["timeout"] or 60.0),
                )
            except (LLMError, ValueError) as exc:
                err.print(f"[red]{exc}[/red]")
                return 2

        if options["trace"]:
            err.print(
                f"[dim]preset={preset.name} model={getattr(llm, 'name', '?')} "
                f"题目={question[:80]}[/dim]"
            )

        # 题面里的 ![](https://…) 是平台发的附件：先下载 + 让模型读图，再拼回题面。
        # 失败也不影响作答：最差情况下题面里会写明「附件没读出来」。
        if not options["offline"]:
            try:
                question = prepare_question(llm, question, directory=_trace_dir() / "attachments")
            except Exception as exc:  # noqa: BLE001 - 附件处理是增强，不是前置条件
                err.print(f"[yellow]附件处理失败：{type(exc).__name__}: {exc}[/yellow]")

        agent = Agent(
            model=llm,
            session=runtime.services["session"],
            tools=runtime.tools,
            max_steps=_positive_int(options["max_steps"], 12),
            budget_seconds=_positive_float(options["budget"], 150.0),
        )
        # 动态页面 / 扫描 PDF 的「读图」能力：把渲染截图交给平台模型读成文字。
        # 注入到 render 模块的模块级变量，web_fetch 在工具调用时按需使用；
        # 离线 / 无视觉能力时不注入，web_fetch 自动走原有搜索降级，不影响正常题。
        if not options["offline"]:
            try:
                from .plugins.render import set_vision

                def _read_image(png: bytes) -> str:
                    encoded = base64.b64encode(png).decode("ascii")
                    content = [
                        {
                            "type": "text",
                            "text": "请把这张图里能看到的文字逐字读出来（保留数字、单位、年份和人名），"
                            "说明它是什么类型的页面（问答主页/公告/数据表格等）。"
                            "只描述图里出现的内容，不要补充图外知识，不要回答问题。",
                        },
                        {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{encoded}"}},
                    ]
                    response = llm.chat([{"role": "user", "content": content}])
                    return (getattr(response, "content", "") or "").strip()

                set_vision(_read_image)
            except Exception:  # noqa: BLE001 - 视觉注入失败只禁用读图，不影响主流程
                set_vision(None)
        # 评测路径开收尾并行采样：两次不同温度并发作答取共识，token 增多但时间≈单次。
        # 仅当平台下发的模型网关支持并发；失败会由 _final_answer 内部降级处理。
        agent.parallel_final = True
        # 零工具放弃守卫：题面点名要用工具却没调就想甩「没收到附件」，拦一次拉回检索。
        agent.retry_giveup = True
        # 检索去重：一轮里连发多条相似查询时只跑互不重合的角度，省掉原地打转的时间。
        agent.dedupe_searches = True
        if options["trace"]:

            def on_event(event) -> None:
                if event.kind == "tool_call":
                    err.print(f"[cyan]→ {event.data['name']}[/cyan] {event.data['arguments']}")
                elif event.kind == "tool_result":
                    detail = str(event.data["content"]).replace("\n", " ")[:200]
                    err.print(f"[green]← {event.data['name']}[/green] {event.data['elapsed_ms']}ms {detail}")

            agent.on_event = on_event

        try:
            answer = agent.run(question)
        except Exception as exc:  # noqa: BLE001 - 评测方只看 stdout，异常也要给出答案
            err.print(f"[red]作答失败：{type(exc).__name__}: {exc}[/red]")
            answer = f"（本轮没有拿到答案：{type(exc).__name__}）"

        text = (answer or "").strip() or "（模型没有给出内容）"
        if options["plain"]:
            sys.stdout.write(text + "\n")
        else:
            trace_path = write_trace(agent.session, question, text, secret=api_key)
            if options["trace"]:
                err.print(f"[dim]trace={trace_path}[/dim]")
            dumped = dump_result(question, text, trace_path, secret=api_key)
            if dumped is not None and options["trace"]:
                err.print(f"[dim]dump={dumped}[/dim]")
            sys.stdout.write(format_result(text, trace_path) + "\n")
        sys.stdout.flush()
        return 0
    finally:
        runtime.dispose()
        close = getattr(llm, "close", None)
        if callable(close):
            close()


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

