"""Agent：一次对话的身份与状态（对照 dsh ``src/core/agent``）。

这里只回答「agent 是什么」——它持有模型、会话、工具清单和预算配置；
「怎么一轮轮跑」在 :mod:`dsh_mini.core.agent_loop`。拆开的好处是：

* agent 可以脱离循环单独构造（TUI 只关心它的事件回调）；
* 循环算法可以脱离 TUI 单独测试（脚本化假模型直接驱动）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from ..llm import ChatModel
from ..scope import AgentScope
from ..session import Session
from ..tools.registry import ToolRegistry

__all__ = ["Agent", "AgentEvent", "MAX_TOOL_OUTPUT_CHARS"]

#: 单条工具输出最多回灌这么多字符，防止把上下文撑爆
MAX_TOOL_OUTPUT_CHARS = 6000


@dataclass
class AgentEvent:
    """运行过程中的事件，TUI / 日志可以订阅后做实时展示。"""

    kind: str  # user | assistant | request | tool_call | tool_result | final | error
    data: dict[str, Any] = field(default_factory=dict)


class Agent:
    """把模型、会话、工具绑在一起；``run()`` 交给 agent_loop 驱动。"""

    def __init__(
        self,
        model: ChatModel,
        session: Session,
        tools: ToolRegistry,
        max_steps: int = 6,
        max_tool_chars: int = MAX_TOOL_OUTPUT_CHARS,
        on_event: Callable[[AgentEvent], None] | None = None,
        budget_seconds: float | None = None,
    ) -> None:
        if max_steps < 1:
            raise ValueError("max_steps 至少为 1")
        self.model = model
        self.session = session
        self.tools = tools
        self.max_steps = max_steps
        self.max_tool_chars = max_tool_chars
        self.on_event = on_event
        #: 本轮墙上时钟预算（秒）。评测平台单题有 180 秒硬超时，超时=0 分，
        #: 所以宁可提前收尾答出来。``None`` 表示不限（交互式 TUI 用）。
        self.budget_seconds = budget_seconds
        self.last_scope: AgentScope | None = None
        #: 证据账本：每轮工具结果进来时抽取的「候选数字 / 专名」。
        #: 会话历史会被 trim 永久裁掉早期结果，但这些碎片在收尾作答时最有用 ——
        #: 单独留一份，收尾时强制回灌，避免模型「搜到了却被裁掉 → 答未查证」。
        self.evidence_ledger: list[str] = []
        #: 线索句：带上下文的原文句子（数字 / 定义 / 引号短语所在的那句）。
        #: 冷门题只看孤立的数字碎片判断不了口径，给出整句模型才能对上题面条件。
        self.evidence_clues: list[str] = []
        #: 本题题面（run_loop 开始时写入），抽取线索句时用来挑「讲同一件事」的句子。
        self.current_question = ""
        #: 收尾阶段并行多采样取共识（评测路径开、测试路径关）。token 增多但
        #: 时间≈单次，用不同温度各答一次，取覆盖账本候选最多的那份，降低
        #: flash 模型单次采样「漏看关键数字 / 答未查证」的偶然性。
        self.parallel_final = False
        #: 评测路径开：题面明文要求用工具、模型却一次工具都没调就想放弃作答时，
        #: 拦一次并提醒它先用工具，避免「没收到附件 / 无法确认」这种必错回答直接交卷。
        self.retry_giveup = False
        #: 评测路径开：连发高度相似的检索词时（同轮或跨轮），只保留互不重合的
        #: 角度，其余回灌「已由相似查询覆盖」的提示而不真跑，避免原地打转拖慢单题。
        self.dedupe_searches = False
        #: 跨轮去重状态：本任务已经真正执行过的检索词。模型常把同一个问题拆成
        #: 多轮、每轮换个说法搜十几遍，单轮去重拦不住，必须在 Agent 级别累计。
        self.seen_queries: list[str] = []
        #: 每题真实执行的搜索次数。相似度去重可能漏判换说法的查询，硬上限兜底：
        #: 超过就回灌提示不真跑，杜绝单题搜十几二十次拖到超时。
        self.search_runs = 0

    def remember_evidence(self, texts) -> None:
        """把工具结果里的候选数字 / 专名与线索句累积进账本（去重、限量、保序）。"""
        from ..text import extract_answer_candidates, extract_evidence_clues

        # extract_answer_candidates 收的是「一段段文本」的序列；直接传字符串会被
        # 逐字符遍历，抽出 '5' '7' '3' 这种碎片。这里统一包成列表。
        corpus = [texts] if isinstance(texts, str) else list(texts)
        for piece in extract_answer_candidates(corpus, limit=12):
            if piece not in self.evidence_ledger:
                self.evidence_ledger.append(piece)
        # 账本本身也要封顶：十几轮搜索最多留 60 个片段，够模型挑又不撑爆上下文。
        if len(self.evidence_ledger) > 60:
            self.evidence_ledger = self.evidence_ledger[-60:]

        # 线索句按题面挑相关的，保留最近 10 句（早的结果已被搜索排序筛过一轮）。
        for sentence in extract_evidence_clues(corpus, focus=self.current_question, limit=4):
            if sentence not in self.evidence_clues:
                self.evidence_clues.append(sentence)
        if len(self.evidence_clues) > 10:
            self.evidence_clues = self.evidence_clues[-10:]

    # ------------------------------------------------------------------ 主流程
    def run(self, user_text: str) -> str:
        """处理一轮用户输入，返回最终回答文本（实现见 agent_loop）。"""
        # 延迟导入：agent 与 agent_loop 互相引用，放在函数里打断导入环
        from ..agent_loop import run_loop

        return run_loop(self, user_text)

    # -------------------------------------------------------------------- 工具
    def truncate_tool_output(self, content: str) -> str:
        """超长工具输出截断后再回灌给模型。"""
        if len(content) <= self.max_tool_chars:
            return content
        return content[: self.max_tool_chars] + f"\n…（已截断，原始长度 {len(content)} 字符）"

    def forward_event(self, kind: str, data: dict[str, Any]) -> None:
        """AgentScope 事件 → AgentEvent，交给展示层。"""
        if self.on_event is None:
            return
        self.on_event(AgentEvent(kind=kind, data=dict(data)))
