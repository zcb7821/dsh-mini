"""agent 主循环：模型 ↔ 工具，直到模型给出最终回答。

对照 dsh ``src/core/agent-loop``。这是 core 里最"像 agent"的一段代码，
流程固定为：

1. 把用户消息写进 session；
2. 准备消息（准备流水线）→ 调模型（带上工具 schema）；
3. 模型要调工具 → 执行 → 把结果以 role=tool 回灌 → 回到 2；
4. 模型不再调工具 → 该条 content 就是最终回答。

安全阀：``max_steps`` 限制循环次数（由 AgentScope 守卫），``max_tool_chars``
截断超长工具输出，任何工具异常都只以错误文本回灌，绝不会打断整个会话。
"""

from __future__ import annotations

import json
import queue
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING

from ..agent.known_event_types import ASSISTANT, ERROR, FINAL, REQUEST, TOOL_CALL, TOOL_RESULT, USER
from ..llm import LLMError
from ..scope import AgentScope, ScopeExceeded
from ..session.ref import SessionRef
from ..session.request_header import RequestHeader
from ..text import dedupe_queries, is_research_tool, requests_tool_use
from ..tools.base import ToolResult

if TYPE_CHECKING:  # 仅类型标注；运行时导入会形成 agent ↔ agent_loop 循环
    from ..agent.agent import Agent

__all__ = ["run_loop", "_pick_best_answer"]

#: 预算用尽时的收尾指令：要的是「把已知的答出来」，不是「再解释一遍缺什么」。
FINAL_GUIDANCE = (
    "（本轮的工具预算已经用完，不能再调用任何工具）请立刻基于上面已经拿到的工具结果，"
    "直接给出最终答案：把题目问到的每一项都答出来，并附上你实际参考过的链接；"
    "确实没查到的那一项写「未查证」，其余照常作答。"
    "不要再说明你还要查什么，也不要只给计划。"
    "作答前先核对下面「证据账本」里的候选：题目问的数字 / 专名只要账本里有，就用它，"
    "不要因为正文被截断就答「未查证」，也不要用账本里没有的数字。"
)

#: 证据账本注入的消息前缀。用固定前缀识别旧注入，保证上下文里始终只有一份最新账本。
_LEDGER_PREFIX = "【证据账本·本轮搜索里真实出现过的候选数字 / 专名】"

#: 「零工具直接作答」守卫的提醒语。题面明明要求调用工具、模型却一次没调就给答案
#: （无论是甩「没收到 / 无法确认」，还是凭印象编一个具体数字 / 日期）时注入一次，
#: 把它拉回工具循环。只提醒一次，避免死循环。
_GIVEUP_NUDGE = (
    "（重要：你还没有调用任何工具，但题面明确要求先检索 / 抓取再作答。）"
    "请不要在没查过的情况下就直接给出答案——无论是「没收到 / 无法确认 / 请提供信息」，"
    "还是凭印象写一个具体数字或日期，都属于未查证作答，判分为 0。"
    "现在立刻调用 web_search 搜索题面里的专有名词和关键线索，"
    "必要时用 web_fetch 打开搜到的页面，基于真实返回结果作答；"
    "即使附件没读到，题面里的专有名词也足以检索出答案。"
)


def _messages_with_ledger(agent: "Agent") -> list[dict]:
    """构造本轮请求消息，并把证据账本注入到末尾（近因效应，模型不易忽略）。

    账本独立于会话历史，不受 ``trim`` 裁剪影响；每轮先移除上一轮的旧注入，
    再追加最新的一份，避免同一个账本在上下文里重复出现、浪费 token。
    """
    messages = agent.session.build_request_messages(agent.tools.names())
    messages = [
        m
        for m in messages
        if not (
            m.get("role") == "user"
            and str(m.get("content", "")).startswith(_LEDGER_PREFIX)
        )
    ]
    ledger = getattr(agent, "evidence_ledger", None)
    clues = getattr(agent, "evidence_clues", None)
    if ledger or clues:
        parts = []
        if ledger:
            parts.append(
                "候选数字/专名（从摘要里抽出的短片段，未必是本题答案，按题面条件选）:\n"
                + " ｜ ".join(ledger)
            )
        if clues:
            parts.append(
                "线索句（带上下文/口径/年份的原文句子，优先从这里核对答案）:\n"
                + "\n".join(f"- {sentence}" for sentence in clues)
            )
        block = (
            _LEDGER_PREFIX
            + "\n"
            + "\n".join(parts)
            + "\n（以上是本轮工具结果里抽取的候选与原文句子；这是辅助线索，"
            "最终以题目真正问的对象为准，不要混用不同主体的数字。）"
        )
        messages.append({"role": "user", "content": block})
    return messages


def run_loop(agent: "Agent", user_text: str) -> str:
    """驱动一轮完整的「提问 → 工具调用 → 回答」。"""
    text = (user_text or "").strip()
    if not text:
        return "请输入内容。"

    session = agent.session
    session.add_user(text)
    scope = AgentScope(session_id=session.id, max_steps=agent.max_steps, on_event=agent.forward_event)
    agent.last_scope = scope
    scope.emit(USER, content=text)

    #: 本轮是否已经调用过工具 / 是否已经注入过「零工具放弃」提醒。
    #: 只在「一次工具都没调 + 回答像放弃 + 题面明文要求用工具」时拦一次，
    #: 把模型拉回工具循环；提醒只做一次，避免它反复拒答造成死循环。
    tool_calls_made = 0
    giveup_nudged = False
    empty_retries = 0
    skipped_only_streak = 0
    # 每题独立：清空跨轮的去重状态与证据账本（同一道题内多轮检索才共享）
    if hasattr(agent, "seen_queries"):
        agent.seen_queries.clear()
    if hasattr(agent, "search_runs"):
        agent.search_runs = 0
    if hasattr(agent, "evidence_ledger"):
        agent.evidence_ledger = []
    if hasattr(agent, "evidence_clues"):
        agent.evidence_clues = []
    agent.current_question = text
    try:
        agent.last_scope = scope
    except Exception:  # noqa: BLE001
        pass

    while True:
        if agent.budget_seconds is not None and scope.elapsed_ms >= agent.budget_seconds * 1000:
            return _final_answer(agent, scope, reason=f"时间预算（{agent.budget_seconds:.0f} 秒）用尽")
        try:
            step = scope.begin_step()
        except ScopeExceeded:
            return _final_answer(agent, scope, reason=f"已达到最大工具调用步数（{agent.max_steps}）")

        messages = _messages_with_ledger(agent)
        header = RequestHeader(
            session=SessionRef(session.id, session.turn),
            model=getattr(agent.model, "name", "?"),
            turn=step,
            tool_names=tuple(agent.tools.names()),
            message_count=len(messages),
        )
        scope.emit(REQUEST, **header.as_dict())

        try:
            call_kwargs: dict[str, object] = {"temperature": 0.2, "max_tokens": 8192}
            if agent.budget_seconds is not None:
                remaining = max(0.0, agent.budget_seconds - scope.elapsed_ms / 1000.0)
                if remaining <= 8.0:
                    return _final_answer(
                        agent, scope, reason=f"时间预算（{agent.budget_seconds:.0f} 秒）所剩无几"
                    )
                attempt_budget = max(5.0, remaining - 5.0)
                if attempt_budget >= 55.0:
                    # 两次尝试都能装进本回合剩余预算时才允许重试；否则单次
                    # 快速返回，避免重试把 180s 平台窗口直接烧穿。
                    call_kwargs["timeout"] = min(35.0, attempt_budget / 2.0)
                    call_kwargs["retries"] = 1
                else:
                    call_kwargs["timeout"] = min(45.0, attempt_budget)
                    call_kwargs["retries"] = 0
            try:
                response = agent.model.chat(
                    messages, tools=agent.tools.schemas() or None, **call_kwargs
                )
            except TypeError:
                response = agent.model.chat(messages, tools=agent.tools.schemas() or None)
        except LLMError as exc:
            message = f"模型调用失败：{exc}"
            scope.emit(ERROR, content=message, step=step)
            # 已经查到的证据不要浪费：整题超时前先用已有上下文收尾。
            return _final_answer(
                agent, scope, reason=f"模型调用失败（{exc}），基于已有证据收尾"
            )

        session.add_assistant(
            response.content,
            [call.to_api() for call in response.tool_calls] or None,
        )
        if response.content and response.tool_calls:
            # 只有"边想边调工具"的中间说明才单独推送；最终回答走 final 事件
            scope.emit(ASSISTANT, content=response.content, step=step)

        if not response.tool_calls:
            answer = (response.content or "").strip()
            if not answer and empty_retries < 2:
                # 网关偶发空 content（上下文太长 / 临时抖动）：不要把
                # 「（模型返回了空内容）」直接交卷，补一句提醒再问一次。
                empty_retries += 1
                session.add_user(
                    "（上一条回复为空。请基于上面的工具结果直接给出最终答案；"
                    "如果还缺关键线索，就继续调用 web_search / web_fetch 检索。）"
                )
                continue
            answer = answer or "（模型返回了空内容）"
            # 零工具直接作答守卫：题面点名要用工具，模型却一次检索工具都没调就给答案。
            # 两种情况都判 0，拦一次拉回工具循环：
            #   ① 甩「没收到 / 无法确认 / 请提供信息」这类放弃措辞（looks_like_giveup）；
            #   ② 凭印象编一个具体数字 / 日期（如「先数图再查 RFC」题没查就答 1969-10-15）——
            #      这类回答不像放弃，旧守卫漏掉了，故只要「题面要求用工具 + 零检索调用」就拦。
            # 只拦一次，防死循环；调过任何真检索工具后不再拦。
            if (
                getattr(agent, "retry_giveup", False)
                and not giveup_nudged
                and tool_calls_made == 0
                and requests_tool_use(text)
            ):
                giveup_nudged = True
                session.add_user(_GIVEUP_NUDGE)
                scope.emit(ASSISTANT, content="（零工具直接作答，已注入检索提醒）", step=step)
                continue
            session.trim()
            scope.emit(FINAL, content=answer, steps=step, elapsed_ms=scope.elapsed_ms)
            return answer

        calls = list(response.tool_calls)
        # 只有真检索工具算「已经查过」；echo/now/calculator 这类本地工具不算，
        # 否则模型调一次 echo 就能骗过放弃守卫、甩「没收到」直接交白卷。
        tool_calls_made += sum(1 for c in calls if is_research_tool(getattr(c, "name", "")))
        if agent.budget_seconds is not None and scope.elapsed_ms >= agent.budget_seconds * 1000:
            # 预算到点了：这批工具一个都不执行，直接收尾（未完成的调用由准备流水线补洞）
            return _final_answer(agent, scope, reason=f"时间预算（{agent.budget_seconds:.0f} 秒）用尽")

        # 先把调用事件按顺序发出去（轨迹里「谁被调用」的顺序 = 模型给顺序），
        # 再执行、再按同样顺序回灌结果：并行执行不会打乱轨迹顺序。
        for call in calls:
            scope.emit(TOOL_CALL, id=call.id, name=call.name, arguments=call.arguments, step=step)

        call_results = _execute_calls(agent, calls)
        all_skipped = bool(call_results) and all(
            "已合并跳过" in str(getattr(result, "content", "")) for result in call_results
        )
        for call, result in zip(calls, call_results):
            content = agent.truncate_tool_output(result.content)
            scope.emit(
                TOOL_RESULT,
                id=call.id,
                name=call.name,
                ok=result.ok,
                content=content,
                elapsed_ms=result.elapsed_ms,
                step=step,
            )
            session.add_tool(call.id, content)
            # 在被 trim 裁掉之前，先把结果里的候选数字 / 专名存进账本。
            if result.ok:
                agent.remember_evidence(content)

        session.trim()

        # 模型连续两三步都在重复已被去重跳过的查询：不要再让它空转到步数上限，
        # 直接带着已有证据收尾，避免最终答案被「最大步数」错误信息吞掉。
        if all_skipped:
            skipped_only_streak += 1
            if skipped_only_streak >= 2:
                return _final_answer(agent, scope, reason="多轮检索均为重复查询，已无新证据")
        else:
            skipped_only_streak = 0


#: 一轮里最多并行几个工具。搜索 / 抓取都是纯 I/O，并发跑一轮能省掉一半以上等待时间
#: —— 评测给的单题时间是硬上限，省下来的时间就是多一次检索的机会。
_MAX_PARALLEL_TOOLS = 4

#: 一轮里真正执行的 web_search 上限。模型偶尔会一轮连发 20+ 条相似查询原地打转
#: （实测单题 23 条），每条又各自 fan-out，既烧 token 又拖到 58 秒/题。
#: 保留若干个互不重合的角度足够覆盖，其余回灌提示不真跑。
_MAX_SEARCHES_PER_TURN = 8

#: 每题真实执行的搜索总次数硬上限。相似度去重会漏判「换个说法问同一件事」的查询，
#: 硬上限兜底：宁可少搜几次用已有证据作答（证据账本会保底），也不让单题搜十几二十次
#: 拖到超时=0 分。8 次配合 fan-out 多角度足够覆盖一道题的检索面。
_MAX_SEARCHES_PER_TASK = 10


def _call_query(call) -> str | None:
    """从一次工具调用里取检索词；只有 web_search 参与去重。"""
    if getattr(call, "name", "") != "web_search":
        return None
    try:
        args = json.loads(getattr(call, "arguments", "") or "{}")
    except Exception:  # noqa: BLE001 - 参数坏了交给工具自己报错，这里只跳过去重
        return None
    query = args.get("query")
    return query.strip() if isinstance(query, str) and query.strip() else None


#: 工具回灌里代表「本次检索真的失败了」的信号。web_search 全后端失败时抛
#: RuntimeError，被 Tool.run 包成 ``[tool:web_search] RuntimeError: …`` 且 ok=False；
#: 这里按文本再兜一层，兼容后端「返回 0 条」这类没抛异常但同样没拿到证据的情况。
_SEARCH_FAILURE_MARKERS = (
    "fan-out 的所有搜索角度都失败",
    "所有搜索入口都失败",
    "[tool:web_search] RuntimeError",
)


def _search_failed(result: ToolResult) -> bool:
    """这次 web_search 是否没拿到可用结果（失败 / 0 条 / 只有报错）。"""
    if getattr(result, "ok", True) is False:
        return True
    content = str(getattr(result, "content", "") or "")
    if not content.strip():
        return True
    # 「共 0 条结果」明确是空召回；「共 N 条」才是真拿到东西。
    if "搜索后端" in content and re.search(r"共\s*0\s*条结果", content):
        return True
    return any(marker in content for marker in _SEARCH_FAILURE_MARKERS)


def _execute_calls(agent: "Agent", calls: list) -> list:
    """执行一轮里的所有工具调用；多个调用且互不依赖时并发跑。

    评测路径开启 ``dedupe_searches`` 时，先对本轮的 web_search 查询去重：高度相似的
    重复查询不实际执行，而是回灌一条轻量提示（保持 tool_call_id 对应，session 完整）。
    跳过的是「换个说法问同一件事」的查询，互不重合的角度都保留，召回面不窄于原计划。

    关键修正：**失败的查询绝不能占据去重名额 / 消耗搜索预算**。旧实现先把查询写进
    ``seen_queries`` 再执行，一旦这次搜索失败（验证码 / 0 条），后续每个相似词都会被
    「已合并跳过」，模型再也拿不到一次真正重试的机会 —— 表现为「本轮工具全部失败」
    直接交白卷。现在改为：先执行，只有拿到结果的查询才沉淀为历史；失败的查询连同它
    的预算一起退回，让下一轮可以真正换角度重试。
    """
    skip: set[int] = set()
    # call index -> query；记录本轮真正执行了哪些检索词，执行后按成功与否决定是否入历史
    executed: dict[int, str] = {}
    if getattr(agent, "dedupe_searches", False):
        search_indices = [i for i, c in enumerate(calls) if _call_query(c) is not None]
        if search_indices:
            # 按模型给出的顺序贪心保留互不重合的角度。历史（跨轮）已执行过的查询
            # 也纳入比较 —— 模型常把同一问题拆成多轮、每轮换个说法各搜一遍，
            # 只看单轮拦不住（实测某题分多轮搜了 12 次）。
            queries = [_call_query(calls[i]) for i in search_indices]
            prior = list(getattr(agent, "seen_queries", []))
            keep_flags = dedupe_queries(
                queries, max_queries=_MAX_SEARCHES_PER_TURN, prior=prior,
            )
            # 叠加每题硬上限：已被相似度判重复的跳过；即便没判出来，
            # 全局搜索次数达到上限后也不再真跑。
            budget = _MAX_SEARCHES_PER_TASK - getattr(agent, "search_runs", 0)
            for i, q, keep in zip(search_indices, queries, keep_flags):
                if not keep or budget <= 0:
                    skip.add(i)
                    continue
                budget -= 1
                agent.search_runs += 1
                executed[i] = q

    todo = [i for i in range(len(calls)) if i not in skip]
    results: dict[int, ToolResult] = {}
    if todo:
        # 工具执行也必须有墙钟上限：公共搜索索引/网页在平台网络下偶尔会
        # 长时间挂起，若无上限会把整题 180s 窗口烧穿（实测平台正式跑两题
        # 都因此在 180s 被 runner 杀掉）。用 daemon 线程 + 队列，最多等
        # 25s（或给收尾留出余量），超时的调用回灌占位错误后继续。
        tool_timeout = 25.0
        try:
            last_scope = getattr(agent, "last_scope", None)
            if agent.budget_seconds is not None and last_scope is not None:
                remain = agent.budget_seconds - last_scope.elapsed_ms / 1000.0 - 8.0
                tool_timeout = max(5.0, min(tool_timeout, remain))
        except Exception:  # noqa: BLE001
            pass
        done_q: queue.Queue[tuple[int, ToolResult]] = queue.Queue()

        def run(i: int) -> None:
            call = calls[i]
            try:
                done_q.put((i, agent.tools.execute(call.name, call.arguments)))
            except Exception as exc:  # noqa: BLE001
                done_q.put((i, ToolResult(False, f"工具执行异常：{exc}", getattr(call, "name", ""), 0)))

        for i in todo:
            threading.Thread(target=run, args=(i,), daemon=True).start()
        deadline = time.monotonic() + tool_timeout
        pending = len(todo)
        while pending > 0:
            left = deadline - time.monotonic()
            if left <= 0:
                break
            try:
                i, result = done_q.get(timeout=left)
            except queue.Empty:
                break
            results[i] = result
            pending -= 1
        for i in todo:
            if i not in results:
                results[i] = ToolResult(
                    False,
                    f"工具执行超过 {tool_timeout:.0f} 秒未返回（已跳过，可换更短的查询再试）。",
                    getattr(calls[i], "name", ""),
                    0,
                )

    # 只有成功的检索才沉淀到去重历史 / 计入预算；失败的退回，允许后续真正重试。
    any_search_failed = False
    for i, q in executed.items():
        result = results.get(i)
        if _search_failed(result):
            any_search_failed = True
            agent.search_runs = max(0, agent.search_runs - 1)
            continue
        if hasattr(agent, "seen_queries"):
            agent.seen_queries.append(q)

    final: list[ToolResult] = []
    for i in range(len(calls)):
        if i in skip:
            # 若前面确有检索失败，明确告诉模型「这条没被结果覆盖，可以换个角度重试」，
            # 而不是误让它「基于已返回的结果作答」（那条其实一条结果都没有）。
            hint = (
                "（这条检索词与前面已执行的查询高度相似，已合并跳过；"
                "请基于已返回的结果作答。）"
                if not any_search_failed
                else "（这条检索词与前面已执行的查询相似，已合并跳过；"
                "注意前面那次检索并未拿到结果，若仍缺关键线索，"
                "请用真正不同的角度（更短的核心词、换实体名、site: 限定、英文原文）重试。）"
            )
            final.append(ToolResult(True, hint, getattr(calls[i], "name", ""), 0))
        else:
            final.append(results[i])
    return final


def _final_answer(agent: "Agent", scope: AgentScope, reason: str) -> str:
    """预算用尽后强制收尾：再问一次模型，但**不给工具**，只要答案。

    以前的做法是直接返回「已达到最大工具调用步数…请补充信息」，等于把已经查到
    的证据全扔了 —— 评测里这题直接 0 分。现在改为：带着已有工具结果再请求一次，
    模型只能输出最终答案。
    """
    session = agent.session
    messages = _messages_with_ledger(agent)
    messages.append({"role": "user", "content": FINAL_GUIDANCE})
    scope.emit(REQUEST, phase="final", reason=reason, message_count=len(messages))

    def call(temperature: float) -> str:
        # 不传 tools，逼它收尾；温度逐个传，假模型无此参数则降级。
        try:
            response = agent.model.chat(
                messages, temperature=temperature, timeout=60.0, retries=0, max_tokens=8192
            )
        except TypeError:
            try:
                response = agent.model.chat(messages, temperature=temperature)
            except TypeError:
                response = agent.model.chat(messages)
        return (response.content or "").strip()

    answer = ""
    error_note = ""
    try:
        if getattr(agent, "parallel_final", False):
            # 评测路径：并发两次不同温度采样，取覆盖账本候选最多的一份。
            # 时间≈单次最慢调用；token 增多是用户明确允许的。
            # 单次失败（网关并发限流等）只记下可用的那份，不让整题崩掉。
            with ThreadPoolExecutor(max_workers=2) as pool:
                futures = [pool.submit(call, 0.1), pool.submit(call, 0.3)]
                candidates: list[str] = []
                for future in futures:
                    try:
                        candidates.append(future.result())
                    except LLMError:
                        pass  # 一次采样失败，用另一次
            if not candidates:
                raise LLMError("两次收尾采样都失败")
            answer = _pick_best_answer(
                candidates,
                getattr(agent, "evidence_ledger", []),
                getattr(agent, "evidence_clues", []),
            )
        else:
            answer = call(0.1)
    except LLMError as exc:
        error_note = str(exc)

    compact_deadline_ms = (
        (agent.budget_seconds or 0.0) * 1000.0 + 30_000.0
        if agent.budget_seconds is not None
        else 105_000.0
    )
    if not answer and scope.elapsed_ms < compact_deadline_ms:
        # 长对话到达预算/步数上限时，全量上下文收尾偶尔返回空 content（网关
        # 超时/上下文过长）。再用「题面 + 证据账本/线索」的短消息试一次，
        # 不要把已经查到的证据丢掉、只交回「最大工具调用步数」错误信息。
        try:
            compact_parts = [f"题目：{getattr(agent, 'current_question', '')}"]
            ledger = getattr(agent, "evidence_ledger", []) or []
            clues = getattr(agent, "evidence_clues", []) or []
            if ledger:
                compact_parts.append("从工具结果抽出的候选数字/专名（按题面条件选）：\n" + " | ".join(ledger[-40:]))
            if clues:
                compact_parts.append("相关原文线索句：\n" + "\n".join(f"- {s}" for s in clues[-10:]))
            compact_parts.append("请直接给出最可能的最终答案（只输出答案本身，不超过 80 字）。")
            compact_messages = [
                {"role": "system", "content": "你是严谨的研究助理，只基于给定线索给出最可能的最终答案。"},
                {"role": "user", "content": "\n\n".join(compact_parts)[:12000]},
            ]
            try:
                response = agent.model.chat(
                    compact_messages, temperature=0.1, timeout=30.0, retries=0, max_tokens=2048
                )
            except TypeError:
                response = agent.model.chat(compact_messages, temperature=0.1)
            answer = (getattr(response, "content", "") or "").strip()
        except Exception:  # noqa: BLE001 - 兜底失败才返回错误说明
            answer = ""

    if not answer:
        detail = f"：{error_note}" if error_note else "，模型没有给出内容。"
        message = f"{reason}{detail}"
        scope.emit(ERROR, content=message)
        return message

    session.add_assistant(answer)
    session.trim()
    scope.emit(FINAL, content=answer, steps=scope.step, elapsed_ms=scope.elapsed_ms, forced=True, reason=reason)
    return answer


def _pick_best_answer(candidates: list[str], ledger: list[str], clues: list[str] | None = None) -> str:
    """多次采样取共识：优先选覆盖证据账本候选最多的答案。

    精确数字 / 溯源题的判分看答案里有没有出现正确数字或专名，所以「用上了几个
    账本候选」是最贴近得分的选择标准；并列时取更长的那份（信息更全）。
    """
    usable = [c for c in candidates if c and c.strip()]
    if not usable:
        return ""
    if len(usable) == 1:
        return usable[0]

    def score(answer: str) -> tuple[int, int, int]:
        covered = sum(1 for piece in ledger if piece and piece in answer)
        # 线索句里出现的数字被答出来也算命中（线索句本身不会被整句复述）。
        clue_nums = 0
        for sentence in clues or []:
            for token in re.findall(r"\d[\d,\.]*\s*(?:万|亿|千|百|%|％)?", sentence):
                token = token.strip()
                if len(token) >= 2 and token in answer:
                    clue_nums += 1
        covered += min(clue_nums, 6)
        # 出现「未查证 / 无法确认」是负面信号：别的答案若给出了具体数字就优先它
        evasive = any(w in answer for w in ("未查证", "无法确认", "查不到", "没有可靠来源"))
        return (covered, 0 if evasive else 1, min(len(answer), 1200))

    return max(usable, key=score)
