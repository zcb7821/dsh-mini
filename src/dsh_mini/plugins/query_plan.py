"""query_plan 插件：把"人话"变成"能搜的话"。

上一版的教训：用户问「奶娃闪身步gif图片链接」，直接把这整句丢给搜索，
搜索引擎会把 "gif"、"链接" 当成关键词的一部分，召回率断崖式下跌
（实测百度图片对 ``奶娃闪身步 gif`` 只回 1 条，对 ``奶娃闪身步`` 回 30 条）。

所以检索前要先做一层"查询理解"，这是本模块唯一的职责（纯函数，可单独单测）：

1. **意图识别**：``image`` / ``gif`` / ``video`` / ``fact`` —— 决定后面挂什么后缀、要不要下载；
2. **去噪**：删掉"给我链接""是多少""这个说法的"这类口语壳子，只留实体；
3. **梗词归一**：网络梗在原样检索时常常召回到无关内容（"大结果"会被当成普通词），
   用一张**可维护的梗词表**补上"梗 / 出处 / 表情包"这类上下文词；
4. **查询展开**：一条主干扩成 2~4 条检索式，供多后端逐条尝试、结果合并去重。

表是数据不是逻辑：出了新梗，往 ``MEME_HINTS`` 里加一行正则即可，不用改函数。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from ..core.knowledge import find_memes
from ..core.text import (
    INTENT_NOISE as _INTENT_NOISE,
    clean_query,
    score_overlap,
    strip_intent_words,
    terms,
)

__all__ = [
    "MEME_HINTS",
    "QueryPlan",
    "clean_query",
    "detect_intent",
    "plan_queries",
    "score_overlap",
    "strip_intent_words",
    "terms",
]

#: 意图关键词：顺序有意义 —— gif 要在 image 之前判断（"gif图片" 两者都命中）
_INTENT_WORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("gif", ("gif", "动图", "动态图", "闪图", "会动的")),
    ("video", ("视频", "原版", "原片", "片段", "录播", "回放", "直播", "b站", "bilibili", "抖音视频")),
    ("image", ("图片", "图", "照片", "图像", "效果图", "截图", "海报", "壁纸", "表情包", "梗图", "头像", "配图")),
    (
        "fact",
        (
            "为什么", "为何", "溯源", "来源", "出处", "是谁", "多少", "什么时候", "学历", "任职",
            "资料", "信息", "进展", "最新", "准确率", "数量", "原因", "哪个", "什么梗", "梗",
        ),
    ),
)

#: 梗词表：正则 -> 追加的检索上下文词。新梗加一行即可。
#: （完整的「梗是什么 / 出自哪」在 ``core/knowledge/memes.py``，这里只留检索词）
MEME_HINTS: tuple[tuple[str, str], ...] = (
    (r"大结果", "大结果 梗 出处"),
    (r"冰红茶", "冰红茶 梗"),
    (r"喝大水|练薄肌|睡大觉", "喝大水 练薄肌 睡大觉 原视频"),
    (r"闪身步", "闪身步 表情包"),
    (r"陶阿狗君", "陶阿狗君 老公 抖音"),
    (r"瓦龙", "瓦龙 三人组"),
    (r"dlss\s*\d*", "DLSS 效果图"),
    (r"宣发", "宣发 场景"),
)

#: 打分时要压一压的噪声词（模板站 / 图库站 / 头像站占满了搜索结果）
_NOISE_TITLE = ("模板", "课件", "ppt", "PPT", "图库", "素材", "黑板报", "简历", "招聘", "昵称", "头像", "logo", "图标")



@dataclass(frozen=True)
class QueryPlan:
    """一条用户问题的检索计划。"""

    raw: str
    cleaned: str
    intent: str
    want: str
    queries: tuple[str, ...]
    entities: tuple[str, ...] = ()

    def describe(self) -> str:
        return (
            f"意图={self.intent} 想要={self.want} 主干「{self.cleaned}」"
            f"检索式={' | '.join(self.queries)}"
        )


def detect_intent(text: str) -> str:
    """识别检索意图；什么都没命中时按 ``fact`` 处理（查资料）。"""
    low = (text or "").lower()
    for intent, words in _INTENT_WORDS:
        if any(word.lower() in low for word in words):
            return intent
    return "fact"


def _split_entities(text: str) -> tuple[str, ...]:
    """按"比如/和/与"等并列词切出实体，用于多实体问题（"科比和冰红茶"）。"""
    parts = [p.strip() for p in re.split(r"比如|例如|和|与|、|/|,", text or "") if p.strip()]
    return tuple(p for p in parts if len(p) >= 2)


def _dedupe(seq: list[str], limit: int = 4) -> tuple[str, ...]:
    seen: set[str] = set()
    out: list[str] = []
    for item in seq:
        key = re.sub(r"\s+", "", item).lower()
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(item)
        if len(out) >= limit:
            break
    return tuple(out)


def plan_queries(raw: str, intent: str | None = None) -> QueryPlan:
    """把一句口语问题变成 1~4 条检索式。

    第一条永远是"最像人话"的主干（保留原词序），后续按意图追加后缀：
    gif -> 表情包/动图；image -> 图片；video -> 原视频/bilibili；fact -> 出处。

    两个细节（都是实测踩出来的）：
    - 长句（>18 字）整句丢给搜索引擎等于没搜，先按并列词拆实体再取前两个；
    - 梗词补充词如果主干里已经有了就不重复追加（"大结果 大结果 梗" 会稀释权重）。
    """
    raw = (raw or "").strip()
    intent = (intent or detect_intent(raw)).lower()
    if intent not in {"image", "gif", "video", "fact"}:
        intent = "fact"

    cleaned = clean_query(raw) or raw
    if intent in _INTENT_NOISE:
        cleaned = strip_intent_words(cleaned, intent) or cleaned
    entities = _split_entities(cleaned)

    hints: list[str] = []
    for pattern, extra in MEME_HINTS:
        if re.search(pattern, cleaned, flags=re.IGNORECASE):
            hints.append(extra)
    # 梗知识表（core/knowledge）里存了更完整的检索词；要图时优先用 image 词
    for meme in find_memes(cleaned):
        hints.append((meme.image or meme.search) if intent in {"image", "gif"} else meme.search)
    hint = " ".join(hints)

    core = cleaned
    if intent in {"image", "gif"} and len(core) > 18 and len(entities) >= 2:
        # 只有"要图"才需要压缩长句（事实类问题交给搜索引擎理解整句更准）
        core = " ".join(entities[1:3])

    if hints:
        extra_words: list[str] = []
        for extra in hints:
            for word in extra.split():
                if word.lower() not in core.lower() and word not in extra_words:
                    extra_words.append(word)
        if extra_words:
            core = f"{core} {' '.join(extra_words)}".strip()

    queries = [core]
    # 后缀不能和主干里已有的词重复：``科比 冰红茶 梗图`` 再拼一次就成了
    # ``科比 冰红茶 梗图 梗图``，重复词会稀释权重，看着也蠢。
    suffixes = {
        "gif": ("动图", "gif"),
        "image": ("图片", "照片"),
        "video": ("原视频", "bilibili"),
        "fact": ("出处",),
    }[intent]
    suffix = next(
        (item for item in suffixes if item.lower() not in cleaned.lower()),
        "",
    )
    if suffix:
        queries.append(f"{cleaned} {suffix}")
    if intent == "gif":
        # 实测：百度图片里 "xxxgif"（不加空格）8/8 全是动图，
        # "xxx gif"（带空格）只回 1 条 —— 空格在这个词上反而致命
        if "gif" not in cleaned.lower():
            queries.append(f"{cleaned}gif")
    elif intent == "image":
        if "梗图" not in cleaned and "表情包" not in cleaned:
            queries.append(f"{cleaned} 梗图")
    elif intent == "video":
        if "bilibili" not in cleaned.lower():
            queries.append(f"{cleaned} bilibili")

    # 多实体（"科比和冰红茶"）：再给每个实体单独一条，避免长句把关键词稀释
    for entity in entities[1:3]:
        if len(entity) >= 2 and entity not in core:
            queries.append(f"{entity} {hint or suffix}".strip())

    want = "gif" if intent == "gif" else ("photo" if intent == "image" else "any")
    return QueryPlan(raw, cleaned, intent, want, _dedupe(queries), entities)

