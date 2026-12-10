"""查询文本处理：去口语壳子、切词、打分（纯函数，无网络、无插件依赖）。

放 core 而不是某个插件里，是因为它有两个消费者：

* ``plugins/query_plan.py``：图片检索前把「给我个 gif 链接」收敛成实体词；
* ``core/llm/offline.py``：演示模型把整句问题变成能搜的关键词；
* ``plugins/web_search.py``：真实模型偶尔也会把整句丢过来，工具侧兜一层。

（plugins → core 是允许的方向；core → plugins 会形成层次倒挂。）
"""

from __future__ import annotations

import re

from ..knowledge import find_memes

__all__ = [
    "INTENT_NOISE",
    "clean_query",
    "expand_query",
    "looks_like_block_page",
    "looks_like_sentence",
    "polish_query",
    "score_overlap",
    "strip_intent_words",
    "terms",
]

#: 口语壳子：按长度从长到短删，避免"给我链接"没删干净只剩"给我"
_NOISE = (
    "给我一个具体场景图片链接",
    "给我一个具体场景图片",
    "具体场景图片链接",
    "具体场景图片",
    "这个说法的",
    "这个说法",
    "这个消息",
    "的说法",
    "给我个链接",
    "给我链接",
    "个链接",
    "给个链接",
    "给我一个",
    "给我一张",
    "给一个",
    "给一张",
    "给个",
    "来个",
    "给我",
    "帮我",
    "帮忙",
    "麻烦",
    "请问",
    "能不能",
    "能否",
    "可不可以",
    "这个消息是真的吗",
    "这个说法是真的吗",
    "是真的吗",
    "真的吗",
    "属实吗",
    "准确吗",
    "对吗",
    "是那个角色",
    "是哪个角色",
    "是什么角色",
    "哪个角色",
    "什么角色",
    "是哪个",
    "是那个",
    "有多少",
    "是不是",
    "是多少",
    "是啥原因",
    "是啥",
    "是什么",
    "什么样",
    "怎么样",
    "是如何",
    "如何做",
    "如何",
    "为什么",
    "为何",
    "当中",
    "的溯源",
    "溯源",
    "链接",
    "原版视频",
    "原版",
    "感受一下",
    "看一看",
    "看一下",
    "的",
)

#: 明显是「一句话」而不是关键词的信号：命中才值得花力气清洗
_SENTENCE_HINTS = ("是什么", "是多少", "为什么", "能不能", "帮我", "给我", "请问", "怎么", "那个", "哪个", "吗", "？", "?", "。")

#: 要图时要摘掉的意图词（意图已经由 want 表达）
INTENT_NOISE: dict[str, tuple[str, ...]] = {
    "gif": ("gif", "动图", "动态图", "闪图", "图片", "照片", "截图", "图像"),
    "image": ("图片", "照片", "截图", "图像"),
}

_PUNCT = "，。！？、；：“”‘’（）【】《》…—~～·,.!?;:\"'()[]{}<>|\\/*+"


def clean_query(text: str) -> str:
    """删掉口语壳子与标点，只留能被搜索引擎当关键词的部分。

    注意 ``v4.1`` / ``gta-6`` 这种词内部的 ``.`` ``-`` 要保住，否则会被拆成
    ``v4 1``，搜出来全是无关结果。
    """
    out = (text or "").strip()
    protected: list[str] = []

    def _protect(match: re.Match[str]) -> str:
        protected.append(match.group(0))
        return f"\x00{len(protected) - 1}\x00"

    out = re.sub(r"(?<=[A-Za-z0-9])[.\-_](?=[A-Za-z0-9])", _protect, out)
    for noise in _NOISE:  # 已按长度排序：长壳子先删
        out = out.replace(noise, " ")
    for ch in _PUNCT:
        out = out.replace(ch, " ")
    out = re.sub(r"\s+", " ", out).strip()
    # 量词残留：``给我个链接`` 删完壳子只剩一个孤零零的「个」，它会变成检索噪声
    out = re.sub(r"(?:^|\s)[个张条份点](?=\s|$)", " ", out)
    out = re.sub(r"\s+", " ", out).strip()
    # 去掉首尾残留的语气词
    out = re.sub(r"^[的了吗呢啊吧把就都还]+|[的了吗呢啊吧]+$", "", out).strip()
    for index, token in enumerate(protected):
        out = out.replace(f"\x00{index}\x00", token)
    return out


def looks_like_sentence(text: str) -> bool:
    """判断查询是不是「一整句话」（是的话才值得清洗）。"""
    low = (text or "").lower()
    return any(hint in low for hint in _SENTENCE_HINTS)


#: 验证码 / 反爬页的特征：出现这些就说明这一页拿不到正文，别再解析、也别再撞同一个站。
_BLOCK_MARKERS = (
    "百度安全验证",
    "安全验证码",
    "访问异常页面",
    "请输入验证码",
    "wappass",
    "seccaptcha",
    "验证身份",
)


def looks_like_block_page(html: str) -> bool:
    """这页是不是验证码 / 反爬页？（搜索后端和网页抓取共用同一套判断）

    百度 / 360 / 搜狗的验证页只有 1~5 KB，标题里就写着「安全验证」；小页面再补一个
    ``captcha`` 兜底。大页面里出现 ``captcha`` 往往是正常站点的脚本，不算。
    """
    if not html:
        return False
    head = html[:3000]
    if any(marker in head for marker in _BLOCK_MARKERS):
        return True
    return len(html) < 20000 and "captcha" in head.lower()


def polish_query(text: str) -> str:
    """工具侧兜底：整句才清洗，已经是关键词就原样返回。"""
    raw = re.sub(r"\s+", " ", (text or "").strip())
    if not looks_like_sentence(raw):
        return raw
    cleaned = clean_query(raw)
    # 清洗过头（只剩一两个字符）时宁可用原句
    return cleaned if len(cleaned) >= 2 else raw


def expand_query(query: str) -> str:
    """检索前补语义：命中的梗补上表里的检索词，问「什么梗」再补「出处」。

    搜索引擎对「咕咕嘎嘎」这种光秃秃的梗名召回很差（会混进大量同音昵称），
    补上「什么梗 / 出处 / 电影」这类上下文词后，第一条往往就是百科式解释。
    没登记在梗表里的新梗也照顾到了：只要句子在问梗，就补「出处」。

    真实模型自己挑的检索词也会经过这里（工具侧统一收口），所以模型"不那么懂梗"
    时不至于一条有用的结果都搜不到。
    """
    text = re.sub(r"\s+", " ", (query or "").strip())
    if not text:
        return text
    extra: list[str] = []
    found = find_memes(text)
    for meme in found:
        for word in (meme.search or "").split():
            if word.lower() not in text.lower() and word not in extra:
                extra.append(word)
    # 问「什么梗 / 出处」，或直接命中梗表 → 补「出处」，帮搜索引擎锁定解释类页面
    asked_meme = found or "梗" in text or "出处" in text
    if asked_meme and "出处" not in text and "出处" not in extra:
        extra.append("出处")
    if not extra:
        return text
    return f"{text} {' '.join(extra)}"[:120].strip()


def strip_intent_words(text: str, intent: str) -> str:
    """把 "gif / 图片" 这类意图词从关键词里摘掉（意图已由 ``want`` 表达）。"""
    out = text or ""
    for word in INTENT_NOISE.get(intent, ()):
        out = re.sub(re.escape(word), " ", out, flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", out).strip()


def terms(text: str) -> set[str]:
    """把字符串切成用于打分的词元：英文/数字整词 + 中文 2-gram。

    不引 jieba（少一个依赖、少一份词典体积），2-gram 对"标题是否真的相关"
    已经够用：``奶娃闪身步`` -> {奶娃, 娃闪, 闪身, 身步}。
    """
    low = (text or "").lower()
    tokens: set[str] = set(re.findall(r"[a-z0-9][a-z0-9._+-]{1,}", low))
    for run in re.findall(r"[\u4e00-\u9fff]{2,}", low):
        tokens.update(run[i : i + 2] for i in range(len(run) - 1))
        if len(run) <= 6:
            tokens.add(run)
    return tokens


def _compact(text: str) -> str:
    """去掉空白与标点、统一小写：判「有没有对上」时这些字符只会碍事。"""
    return re.sub(r"[\s\u3000" + re.escape(_PUNCT) + r"]+", "", (text or "").lower())


def _longest_run(needle: str, haystack: str) -> tuple[int, int, int]:
    """最长公共子串：返回 (长度, 在 needle 里的起止下标)。O(len·len) 的 DP，够用。"""
    if not needle or not haystack:
        return 0, 0, 0
    best = 0
    best_end = 0
    previous = [0] * (len(haystack) + 1)
    for i in range(1, len(needle) + 1):
        current = [0] * (len(haystack) + 1)
        for j in range(1, len(haystack) + 1):
            if needle[i - 1] == haystack[j - 1]:
                current[j] = previous[j - 1] + 1
                if current[j] > best:
                    best = current[j]
                    best_end = i
        previous = current
    return best, best_end - best, best_end


#: 少于两个字的重合算巧合（「终→终（汉语文字）」就是这么混进来的），不给分。
_MIN_RUN = 2
#: 最多挖掉几段：一句话里的实体 + 追问词一般不会超过四段。
_MAX_RUNS = 4


def _coverage(query: str, text: str) -> int:
    """查询能被文本覆盖多少个字符（贪心取最长公共子串，逐段挖掉，不重复计分）。"""
    matched = 0
    for _ in range(_MAX_RUNS):
        length, start, end = _longest_run(query, text)
        if length < _MIN_RUN:
            break
        matched += length
        query = query[:start] + "\x00" * (end - start) + query[end:]
    return matched


def score_overlap(query: str, title: str) -> float:
    """查询被标题/摘要覆盖的比例（0~1）。

    老做法是「词元重合数 / 词元总数」—— 查询一长就必然没分：搜
    「北京中轴线**列入世界遗产名录**的年份和编号」时，标题「北京中轴线_百度百科」
    只命中 2-gram 的一小部分，重合率掉到 11%，于是工具反过来劝模型「换更具体的关键词」，
    模型白烧一轮。改成**最长公共子串覆盖率**后：实体「北京中轴线」(5) + 短语
    「列入世界遗产名录」(8) 都算命中，同一句话能拿到 70%+，判断的是「文本讲的是不是
    这件事」，而不是「字符数对不对得上」。
    """
    q = _compact(query)
    if not q:
        return 0.0
    t = _compact(title)
    if not t:
        return 0.0
    return min(1.0, _coverage(q, t) / len(q))
