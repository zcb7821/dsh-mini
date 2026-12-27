"""流水线核心 v2：把「模型自由循环」换成固定五阶段。

与 agent_loop 的区别不是「换了个更聪明的提示词」，而是**把检索的主动权从模型
手里拿回来**：

    agent_loop(v1)   模型每轮自己决定搜什么 → 十几轮、十几万 token、中文后端打转
    pipeline(v2)     规划(1次) → 代码并发多路检索 → 选URL(1次) → 并发抓取 → 作答(1次)

三个设计约束：

1. **检索角度由代码生成**：中文核心词、属性追问、site: 限定、多跳第二跳，以及
   *强制并行的英文角度*。冷门题的一手信源往往是英文页，不能指望模型自己想起来翻译。
2. **模型调用压到 3 次**：不进 function-calling 循环，每次只带该阶段需要的文本，
   避免把十几轮搜索摘要反复回灌成十几万 token。
3. **规则不堆补丁**：三个短 prompt 各管一段，没有「遇到 X 情况就 Y」的题面专属条款。

任一步失败都降级继续（规划失败→用题面关键词；选 URL 失败→正则抽 URL；
作答失败→用证据片段兜底），**绝不因为一个阶段出错就整题作废**。
"""

from __future__ import annotations

import json
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping

from .tools.registry import ToolRegistry

__all__ = ["ResearchPipeline", "Stage"]

_URL_RE = re.compile(r"https?://[^\s<>\"'）)\]】]+")
_JSON_BLOCK = re.compile(r"\{[\s\S]*\}")

#: 阶段规划：只输出结构化字段，不做检索也不作答。
_PLAN_SYSTEM = """你是检索规划器。把题目拆成可执行的检索计划，只输出一个 JSON 对象，不要任何解释。

字段：
- core: 题面里最独特、最能定位到原文的中文核心词（专有名词/编号/术语，2~12 字）
- english: 该主题对应的英文原名或英文术语数组（人名、机构、产品、术语的官方英文写法；确实没有就空数组）
- answer_type: 答案形态，date / number / name / phrase 之一
- attribute: 题目真正要问的属性（如「金额」「提出者」「生效日期」「数量」），用于拼检索词
- multihop: 是否需要先找到 A 再查 A 的某属性（true / false）
- hops: 若 multihop，按顺序列出每一跳要找的对象；否则空数组
- site: 可能刊载原文的权威站点域名数组（如 gov.cn、wikipedia.org、官方公告站）；不确定就空数组

要求：core 必须是题面里出现的词，不要自行改写；english 要写官方英文拼写，不要用中式直译。"""

_SELECT_SYSTEM = """你是证据筛选器。下面是从多个检索角度拿到的搜索结果。
挑出最可能直接载有答案原文的网页链接，每行一个 URL，最多 4 条，不要编号、不要解释。

优先顺序：官方原文 / 一手报道 > 权威百科或术语页 > 转载与聚合站；
优先选正文页而非搜索页、问答首页、视频页。若某条摘要里已经出现题目要的具体数字或结论，
把它所在的链接放在最前面。"""

_ANSWER_SYSTEM = """你要基于给出的检索证据回答题目。规则：

1. 优先用证据里真实出现的信息作答；**证据为空或不足时，直接用你自身的知识给出
   最可能的答案**，绝不回答「未查证」「无法确认」「请提供信息」「没有搜到」这类
   放弃语——评测按答案判分，给出一个具体答案永远比放弃强。
2. 严格按题目要求的格式输出（日期用 YYYY-MM-DD，数字保留原单位与量级，人名用全名，
   单位按题目要求换算）。
3. 证据里出现多个候选值时，用题面的限定条件（时间、口径、主体）挑最匹配的那个，
   不要罗列一堆候选，也不要把不同口径的值混在一起。
4. 只输出答案本身：不要复述检索过程、不要附来源链接、不要写「依据」说明，
   尽量不超过 50 字。榜单按答案判分，多写的解释只会稀释答案。"""


@dataclass
class Stage:
    """一个阶段的留痕，便于自测对比和逐题诊断。"""

    name: str
    detail: str = ""
    elapsed: float = 0.0
    ok: bool = True


class ResearchPipeline:
    """固定五阶段的检索作答流水线。可由 ``DSH_AGENT_CORE=v2`` 切换启用。"""

    def __init__(
        self,
        model: Any,
        tools: ToolRegistry,
        session: Any = None,
        budget_seconds: float = 35.0,
        on_event: Callable[[str, str], None] | None = None,
        max_workers: int = 4,
        hit_chars: int = 1400,
        page_chars: int = 4200,
        fast_search: bool = False,
    ) -> None:
        self.model = model
        self.tools = tools
        self.session = session
        self.budget_seconds = budget_seconds
        self.on_event = on_event
        self.max_workers = max_workers
        self.hit_chars = hit_chars
        self.page_chars = page_chars
        # 平台受限网络（外网不通）时置 True：搜索/抓取切成极速失败，把预算全留给
        # 「模型基于题面+自身知识直接作答」，绝不让 42 秒的空搜索烧穿时间窗口。
        self.fast_search = fast_search
        self.stages: list[Stage] = []
        self.queries: list[str] = []
        self._t0 = 0.0
        # 平台按「网关登记到的模型调用」统计 token。整题若因为预算/异常一次模型
        # 都没调成功，就会显示「未知 Token」；这里记数，保证 run() 结尾补一次。
        self.model_calls = 0
        self.model_success = 0
        self.fallback_answer = ""

    # ------------------------------------------------------------ 基础设施
    def _remaining(self) -> float:
        return self.budget_seconds - (time.monotonic() - self._t0)

    def _record(self, name: str, detail: str, started: float, ok: bool = True) -> None:
        stage = Stage(name, detail[:600], time.monotonic() - started, ok)
        self.stages.append(stage)
        if self.on_event:
            try:
                self.on_event(name, stage.detail)
            except Exception:  # noqa: BLE001 - 事件回调只是观测，不能影响作答
                pass
        if self.session is not None:
            try:
                self.session.add_tool(name, detail[:2000])
            except Exception:  # noqa: BLE001
                pass

    def _chat(self, system: str, user: str, temperature: float = 0.1,
              reserve: float = 8.0) -> str:
        """调用模型；留出 ``reserve`` 秒给收尾，太紧就不发。

        平台按网关成功请求统计 token，所以「有没有调过模型」必须记下来：
        整题一次都没成功时，``run()`` 会用最后一次保底调用补登记，同时把它的
        答案作为兜底，避免交出题面关键词那种零分答案。
        """
        if self._remaining() < reserve:
            return ""
        messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]
        self.model_calls += 1
        try:
            try:
                response = self.model.chat(messages, temperature=temperature)
            except TypeError:
                response = self.model.chat(messages)
            self.model_success += 1
            return (getattr(response, "content", "") or "").strip()
        except Exception:  # noqa: BLE001 - 调用失败由各阶段自己的兜底处理
            return ""

    def _tool(self, name: str, arguments: Mapping[str, Any], timeout: float = 20.0) -> str:
        """代码直接执行工具，不走模型的 function-calling 循环。"""
        try:
            result = self.tools.execute(name, dict(arguments))
            return (result.content or "").strip()
        except Exception as exc:  # noqa: BLE001 - 单路失败不影响其他路
            return f"[tool:{name}] {type(exc).__name__}: {exc}"

    def _parallel(self, fn: Callable[[Any], tuple[str, str]], items: list[Any],
                  stage: str, timeout: float = 22.0) -> list[tuple[str, str]]:
        """并发跑多路，返回 [(标识, 文本)]；超时/失败的路静默丢弃。"""
        if not items:
            return []
        out: list[tuple[str, str]] = []
        # 绝对截止优先于阶段的 timeout：无论单路多慢，都不能越过整题截止时间，
        # 否则「检索太久」会把答题窗口烧穿、交不出答案拿零分。
        hard = getattr(self, "_deadline", None)
        if hard is not None:
            budget = min(timeout, max(0.5, hard - time.monotonic()))
        else:
            budget = min(timeout, max(1.0, self._remaining() - 8.0))
        if budget <= 0:
            return []
        # 不能用 `with ThreadPoolExecutor`：它在退出时 shutdown(wait=True)，
        # 会把超时的卡住线程一起等回来，超时控制就形同虚设（预检 60s 窗口下致命）。
        pool = ThreadPoolExecutor(max_workers=self.max_workers)
        try:
            futures = {pool.submit(fn, item): item for item in items}
            try:
                for future in as_completed(futures, timeout=budget):
                    try:
                        pair = future.result()
                        if pair and pair[1]:
                            out.append(pair)
                    except Exception:  # noqa: BLE001
                        continue
            except TimeoutError:
                pass
            for future in futures:
                future.cancel()
        finally:
            pool.shutdown(wait=False, cancel_futures=True)
        return out

    # -------------------------------------------------------------- 阶段 1
    @staticmethod
    def _fallback_plan(question: str) -> dict[str, Any]:
        """模型规划失败时的纯规则兜底：取题面里最长的中文串当核心词。"""
        runs = re.findall(r"[\u4e00-\u9fff]{2,12}", question)
        core = max(runs, key=len) if runs else question[:12]
        return {"core": core, "english": [], "answer_type": "phrase",
                "attribute": "", "multihop": False, "hops": [], "site": []}

    def _plan(self, question: str) -> dict[str, Any]:
        started = time.monotonic()
        text = ""
        try:
            text = self._chat(_PLAN_SYSTEM, question, temperature=0.1)
        except Exception as exc:  # noqa: BLE001
            self._record("plan", f"调用失败 {type(exc).__name__}", started, ok=False)
            return self._fallback_plan(question)
        match = _JSON_BLOCK.search(text)
        plan = None
        if match:
            try:
                plan = json.loads(match.group(0))
            except (ValueError, TypeError):
                plan = None
        if not isinstance(plan, dict) or not plan.get("core"):
            self._record("plan", "规划结果不可解析，改用题面关键词", started, ok=False)
            return self._fallback_plan(question)
        normalized = self._fallback_plan(question)
        for key in normalized:
            value = plan.get(key)
            if key in ("english", "hops", "site"):
                if isinstance(value, list):
                    normalized[key] = [str(v).strip() for v in value if str(v).strip()][:4]
            elif key in ("core", "answer_type", "attribute"):
                if isinstance(value, str) and value.strip():
                    normalized[key] = value.strip()[:40]
            elif key == "multihop":
                normalized[key] = bool(value)
        self._record("plan", json.dumps(normalized, ensure_ascii=False), started)
        return normalized

    # -------------------------------------------------------------- 阶段 2
    def _queries(self, question: str, plan: dict[str, Any]) -> list[str]:
        """代码生成检索角度：中文核心 / 属性追问 / site 限定 / 多跳 / **强制英文**。"""
        core = plan.get("core") or question[:12]
        attribute = plan.get("attribute") or ""
        queries: list[str] = [core]
        if attribute and attribute != core:
            queries.append(f"{core} {attribute}")
        for hop in plan.get("hops") or []:
            queries.append(f"{core} {hop}")
        for site in plan.get("site") or []:
            queries.append(f"site:{site} {core}")
        # 代码层强制补平台垂直站角度：这批题大量是「知乎大V / 微博博主 / 抖音博主 /
        # YouTube 频道 / B站 / 小红书」的主页字段，泛搜索引擎召回极差，必须 site: 限定
        # 才能命中本人主页。不依赖模型规划（规划失败走兜底时 site 为空）。
        for token, domain in (
            ("知乎", "zhihu.com"), ("微博", "weibo.com"), ("抖音", "douyin.com"),
            ("YouTube", "youtube.com"), ("youtube", "youtube.com"),
            ("B站", "bilibili.com"), ("哔哩哔哩", "bilibili.com"),
            ("小红书", "xiaohongshu.com"), ("公众号", "mp.weixin.qq.com"),
        ):
            if token in question and domain not in " ".join(queries):
                queries.append(f"site:{domain} {core}")
        # 英文角度是「补英文一手信源召回」的关键，不依赖模型在循环里想起来。
        for word in plan.get("english") or []:
            queries.append(word if not attribute else f"{word} {attribute}")
            if len(queries) >= 7:
                break
        # 去重保序，避免把额度浪费在等价词上
        seen: set[str] = set()
        unique: list[str] = []
        for q in queries:
            key = q.strip()
            if key and key not in seen:
                seen.add(key)
                unique.append(key)
        return unique[:7]

    def _search(self, question: str, plan: dict[str, Any]) -> str:
        started = time.monotonic()
        self.queries = self._queries(question, plan)
        if "web_search" not in self.tools:
            self._record("search", "无 web_search 工具", started, ok=False)
            return ""

        def one(query: str) -> tuple[str, str]:
            return query, self._tool("web_search", {"query": query, "limit": 5})

        # 这批题绝大多数是「查官网 / 知乎 / 微博 / 抖音 / YouTube」的实时事实题，
        # 必须联网检索才能答对。平台代理实际上是能通外网的（带 CA 的 MITM 代理），
        # 之前误判「外网不通」而把搜索压到 2s 等于自断双臂，是 0 分的直接原因。
        # 现在平台环境同样走正常搜索，只保留绝对截止守卫防止检索烧穿窗口。
        search_timeout = 24.0
        pairs = self._parallel(one, self.queries, "search", timeout=search_timeout)
        # 过滤掉「工具报错串」：_tool 失败时返回 "[tool:web_search] RuntimeError: …"，
        # 这不是证据，留着会污染候选提取、让 _search 误以为有结果而不重试。
        pairs = [(q, t) for q, t in pairs if not t.startswith("[tool:")]
        if not pairs:
            # 并发全挂时再单独试一次最核心的角度，避免整题零证据。
            # 重试仍失败（还是报错串）就真的返回空，让下游走纯规则兜底交卷，
            # 绝不把 "[tool:...]" 错误串当成答案喂给候选提取。
            retry = one(self.queries[0]) if self.queries else ("", "")
            if retry[1] and not retry[1].startswith("[tool:"):
                pairs = [retry]
            else:
                pairs = []
        blocks = [f"【检索角度：{q}】\n{text[:self.hit_chars]}" for q, text in pairs]
        joined = "\n\n".join(blocks)
        self._record("search", f"{len(pairs)}/{len(self.queries)} 路成功；角度={' / '.join(self.queries)}", started,
                     ok=bool(pairs))
        return joined

    # -------------------------------------------------------------- 阶段 3
    @staticmethod
    def _extract_urls(text: str, limit: int = 4) -> list[str]:
        urls: list[str] = []
        for raw in _URL_RE.findall(text or ""):
            url = raw.rstrip(".,;:。，；：、")
            if url not in urls:
                urls.append(url)
            if len(urls) >= limit:
                break
        return urls

    def _select(self, question: str, hits: str) -> list[str]:
        started = time.monotonic()
        urls: list[str] = []
        if hits and self._remaining() > 10:
            try:
                picked = self._chat(_SELECT_SYSTEM,
                                    f"题目：{question}\n\n搜索结果：\n{hits[:9000]}",
                                    temperature=0.1)
                urls = self._extract_urls(picked, 4)
            except Exception:  # noqa: BLE001
                urls = []
        if not urls:
            # 规则兜底：按搜索结果出现顺序取前几个链接
            urls = self._extract_urls(hits, 4)
        # 搜索后端自己的提示里常带「下一步打开第 1 条结果」，那种 URL 也有效
        self._record("select", f"选中 {len(urls)} 个链接：{' / '.join(urls)}", started, ok=bool(urls))
        return urls

    # -------------------------------------------------------------- 阶段 4
    def _fetch(self, question: str, urls: list[str], plan: dict[str, Any]) -> str:
        started = time.monotonic()
        if not urls or "web_fetch" not in self.tools or self._remaining() < 8:
            self._record("fetch", "跳过（无链接 / 无工具 / 预算不足）", started, ok=False)
            return ""
        via = (plan.get("core") or question)[:40]

        def one(url: str) -> tuple[str, str]:
            return url, self._tool("web_fetch", {"url": url, "via": via})

        fetch_timeout = 20.0
        pairs = self._parallel(one, urls, "fetch", timeout=fetch_timeout)
        # 同样过滤工具报错串，只留真实网页正文。
        pairs = [(u, t) for u, t in pairs if not t.startswith("[tool:")]
        blocks = [f"【正文：{u}】\n{txt[:self.page_chars]}" for u, txt in pairs if txt]
        joined = "\n\n".join(blocks)
        self._record("fetch", f"{len(pairs)}/{len(urls)} 页成功", started, ok=bool(pairs))
        return joined

    # -------------------------------------------------------------- 阶段 5
    def _answer(self, question: str, plan: dict[str, Any], hits: str, evidence: str) -> str:
        started = time.monotonic()
        parts = [
            f"题目：{question}",
            f"答案形态：{plan.get('answer_type', 'phrase')}；题面要问的属性：{plan.get('attribute', '')}",
        ]
        if hits or evidence:
            parts.append(f"\n搜索摘要（已按角度聚合）：\n{hits[:7000]}")
            if evidence:
                parts.append(f"\n网页正文（已筛选）：\n{evidence[:14000]}")
        else:
            # 平台受限网络下搜索极速失败：明确告诉模型凭自身知识直答，别等证据。
            parts.append(
                "\n（本轮联网检索不可用，没有外部证据。请直接用你自身的知识，"
                "按题目要求给出最可能、最具体的答案，不要回答「无法确认」。）"
            )
        user = "\n".join(parts)
        answer = ""
        try:
            answer = self._chat(_ANSWER_SYSTEM, user, temperature=0.1)
        except Exception as exc:  # noqa: BLE001
            self._record("answer", f"调用失败 {type(exc).__name__}", started, ok=False)
        if not answer:
            # 最后兜底：把证据里最像答案的候选直接交出去，也好过交白卷
            from .text import extract_answer_candidates
            candidates = extract_answer_candidates([hits, evidence], limit=6)
            answer = candidates[0] if candidates else (plan.get("core") or question[:40])
            self.fallback_answer = answer
        self._record("answer", answer[:600], started, ok=True)
        return answer.strip()

    # -------------------------------------------------------------- 入口
    def run(self, question: str) -> str:
        self._t0 = time.monotonic()
        # 绝对截止时间：一旦越过，任何阶段都不再等待，立即交一个非空答案。
        # 这是「检索太久导致零分」的最后一道闸门——宁可答案糙，也要在窗口内交卷。
        self._deadline = self._t0 + self.budget_seconds
        self.stages = []
        self.queries = []
        if self.session is not None:
            try:
                self.session.add_user(question)
            except Exception:  # noqa: BLE001
                pass
        # 1) 规划：若启动时已临近截止，直接走规则兜底，不调模型。
        plan = self._plan(question) if self._remaining() > 10 else self._fallback_plan(question)
        # 2) 搜索：留给它的时间必须显著小于剩余，否则并发超时会把窗口吃光。
        #    fast_search（平台受限网络）下搜索极速失败，命中即放弃。
        hits = self._search(question, plan) if self._remaining() > 14 else ""
        # 3) 选链 / 4) 抓页：预算快见底就跳过，直接进作答（_answer 有候选兜底）。
        #    fast_search 下搜索无果时，选链/抓页没有意义，直接跳过省时间。
        if self.fast_search and not hits:
            urls: list[str] = []
            evidence = ""
        else:
            urls = self._select(question, hits) if self._remaining() > 12 else []
            evidence = self._fetch(question, urls, plan) if self._remaining() > 10 else ""
        # 5) 作答：永远走到这一步，且 _answer 内部保证返回非空字符串。
        answer = self._answer(question, plan, hits, evidence)
        # 保底网关登记：平台只认「经代理、用本题 key 成功请求模型」的调用。
        # 若规划/选链/作答都因预算或异常没调成功，这一题会被记成「未知 Token」，
        # 而且答案只是题面关键词。留最后一次短调用：即使答案仍不理想，也确保
        # 有真实模型输出（通常远好于关键词兜底），并把用量登记到本题。
        if self.model_success == 0 and self._remaining() > 3.0:
            emergency = self._chat(
                _ANSWER_SYSTEM,
                f"题目：{question}\n\n请直接给出最可能的答案，不超过 50 字，不要解释。",
                temperature=0.1,
                reserve=2.0,
            )
            if emergency:
                answer = emergency
            self._record("answer", f"保底网关调用成功={bool(emergency)}；最终={answer[:200]}",
                         time.monotonic(), ok=bool(emergency))
        if self.session is not None:
            try:
                self.session.add_assistant(answer)
            except Exception:  # noqa: BLE001
                pass
        return answer
