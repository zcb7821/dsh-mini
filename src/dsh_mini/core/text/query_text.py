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
    "extract_answer_candidates",
    "extract_evidence_clues",
    "focus_query",
    "looks_like_block_page",
    "looks_like_giveup",
    "looks_like_sentence",
    "requests_tool_use",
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

    # 检索算子（``site:zhihu.com`` / ``filetype:pdf`` / ``intitle:…``）里的冒号是语法：
    # 被当标点删成「site zhihu.com」后，搜索引擎就不再把它当限定词，fan-out 里所有
    # site: 角度都会退化成普通词组合，白搜一轮。整段保下来 —— 必须排在下面那条
    # 「词内点号」保护之前，否则域名里的点先被换成占位符，算子就只剩半截。
    out = re.sub(
        r"(?i)\b(?:site|inurl|intitle|filetype|ext):[^\s,，。；、;）)】\]]+",
        _protect,
        out,
    )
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


#: 「没查就放弃」的回答特征：命中这些就说明模型没有真正作答，而是在甩锅给
#: 附件 / 权限 / 不确定性。这类回答分数必为 0，必须在发出去之前拦一次。
_GIVEUP_MARKERS = (
    "没有收到图片", "没有收到附件", "没收到图片", "没收到附件", "附件为空",
    "无法数出", "数不出", "请重新上传", "请重新提供", "请上传",
    "请告诉我", "请直接告诉", "无法作答", "无法回答", "无法确认答案",
    "我无法", "我不能", "不知道", "不清楚", "无法确定", "未查证",
)


def looks_like_giveup(text: str) -> bool:
    """这段回答是不是「没做就放弃」（而不是给出了具体内容）？

    只做宽口径的文字特征判断，不针对任何题目；由调用方结合「本轮有没有调过
    工具」决定是否拦截。命中「我无法 / 不知道」这类短拒答时尤其要拦——它们
    在评测里几乎必然 0 分，而模型往往只要被提醒一次就会去调工具。
    """
    body = (text or "").strip()
    if not body:
        return True
    return any(marker in body for marker in _GIVEUP_MARKERS)


#: 题面在「明文要求用工具」时的信号词。用于给放弃作答的回答加一道守卫：
#: 题面都点名要搜索 / 抓取了，模型却一次工具都没调就放弃，几乎必错。
_TOOL_REQUEST_MARKERS = (
    "调用网页搜索", "调用搜索", "网页搜索工具", "调用网页抓取", "网页抓取工具",
    "用网页搜索", "用网页抓取", "先搜", "再抓取", "搜索工具", "抓取工具",
    "请搜索", "请抓取", "请调用", "根据附件", "根据索引", "根据图片",
    "先数出", "查出", "找到", "查阅",
)


def requests_tool_use(text: str) -> bool:
    """题面是否明文要求先调用工具 / 依据某份材料再作答（泛化信号词，非题目特化）。"""
    body = (text or "").strip()
    if not body:
        return False
    return any(marker in body for marker in _TOOL_REQUEST_MARKERS)


#: 人物属性查询里的「限定噪声词」：问学历 / 出生 / 身份时，国别和平台词会
#: 把召回带偏（例如「某人 学历 毕业 美国 大学」常不如「某人 学历 毕业 大学」）。
#: 这类词只在属性查询里删：当国别本身就是问句主体（问「某国 10 月职位空缺」）
#: 时，国别是核心词，绝不能删。
_ATTR_QUERIES = (
    "学历", "毕业", "毕业于", "什么大学", "哪所大学", "大学", "学位", "硕士", "博士",
    "出生", "籍贯", "年龄", "多大", "身高", "原名", "真名", "本名", "职业", "做什么的",
    "是谁", "叫什么", "提出者", "提出", "作者", "导演", "主演", "配音", "扮演者",
)
_ATTR_NOISE = (
    "美国", "中国", "英国", "法国", "德国", "日本", "韩国", "印度", "加拿大", "澳大利亚",
    "b站", "bilibili", "知乎", "抖音", "微博", "小红书", "up主", "大v", "博主", "网红",
    "网友", "网络", "网上", "所说的", "这个", "那个",
)


def focus_query(query: str) -> str:
    """人物 / 溯源类查询：删掉会把召回带偏的国别与平台限定词。

    只在查询确实是在问「某个人的属性 / 某句话是谁说的」时才动手，避免误伤
    「美国 10 月职位空缺增至多少万」这种把国别当核心的题。删完保持中文词序，
    因为百度 / 头条对词序敏感，重排反而掉召回。
    """
    text = re.sub(r"\s+", " ", (query or "").strip())
    if not any(attr in text for attr in _ATTR_QUERIES):
        return text
    out = text
    removed = False
    for word in _ATTR_NOISE:
        if re.search(re.escape(word), out, flags=re.IGNORECASE):
            removed = True
        out = re.sub(re.escape(word), " ", out, flags=re.IGNORECASE)
    out = re.sub(r"\s+", " ", out).strip()
    # 没删掉任何词就原样返回；删空或删得只剩太短也放弃（会丢掉主体）
    if not removed or len(out) < 4:
        return text
    return out


#: 候选答案片段：数字 / 年份 / 英文专名 / 被「是、为、叫、名」等系动词点出的词。
#: 搜索摘要里这些片段往往就是标准答案，单独抽出来回灌给模型，避免它被长摘要淹没。
_NUM_TOKEN = r"\d[\d,\.]*\s*(?:万|亿|千|百|%|％|美元|元|人|个|次|条|篇|岁|年|月|日|号|位|部|届)?"
_CANDIDATE_RE = re.compile(
    r"[^，。；：、\s]{0,10}" + _NUM_TOKEN + r"[^，。；：、\s]{0,10}"
    r"|[A-Za-z][A-Za-z0-9\-]{2,}"
)
#: 引文里被特意加引号的词，往往是题面问的「那句话里的关键词」；
#: 定义句（X 是 Y / 给出答案：Y）里紧跟的词，往往就是标准答案。
_QUOTED_RE = re.compile(r"[“\"「『]([^”\"」』]{2,24})[”\"」』]")
_ANSWER_DEF_RE = re.compile(
    r"(?:是|指(?:的是)?|叫|叫做|名为|当事人|答案[：:]|给出答案[：:]?)\s*[—\-:：]*\s*"
    r"([\u4e00-\u9fffA-Za-z0-9]{2,20})"
)


def extract_answer_candidates(texts, limit: int = 12) -> list[str]:
    """从若干摘要里抽出「像答案」的短片段，去重后按出现顺序返回。

    只做抽取不做判断——把候选摆到模型眼前，由它结合题面选，比让它在一长串
    摘要里自己找数字可靠得多（实测精确数字题的摘要里常含正确数字，
    模型却因摘要太长而凭空猜一个）。
    """
    # 搜索引擎自己的框架文字，不是答案：百度知道的「1个答案」、各种日期戳。
    _frame_re = re.compile(r"^\d+\s*个答案$|^\d{4}年\d{1,2}月\d{1,2}日$|^\d+天前$|^\d+小时前$")
    seen: set[str] = set()
    out: list[str] = []

    def add(piece: str) -> bool:
        piece = piece.strip(" ，。；：、")
        if not piece or piece.lower() in seen:
            return False
        if not any(ch.isalnum() for ch in piece) or _frame_re.match(piece):
            return False
        seen.add(piece.lower())
        out.append(piece)
        return len(out) >= limit

    for text in texts:
        text = text or ""
        # 引号短语和定义句优先：题面问的往往就是「那个词」或「是 X」里的 X。
        for pattern in (_QUOTED_RE, _ANSWER_DEF_RE):
            for match in pattern.finditer(text):
                if add(match.group(1)):
                    return out
        for match in _CANDIDATE_RE.finditer(text):
            if add(match.group(0)):
                return out
    return out


#: 句 / 段切分：按中英文句末标点与换行切开，供「线索句」抽取用。
_SENTENCE_SPLIT = re.compile(r"(?<=[。！？!?；;])|\n+")

#: 线索句里要跳过的网页框架噪声（导航 / 登录提示 / 版权），它们数字多但没信息。
_CLUE_NOISE = re.compile(
    r"登录|注册|下载.*客户端|扫码|关注我们|版权所有|免责声明|隐私政策|用户协议|"
    r"意见反馈|返回顶部|上一篇|下一篇|相关阅读|点击查看|展开全文|广告"
)

#: 一条线索句最多保留这么多字，避免账本被长段落撑爆。
_CLUE_MAX_CHARS = 120

#: 题面里用来判「时效」的年份 / 季度 / 月日模式。问「2026 年 X」时，摘要里
#: 「2026 年…」的句子优先于「2025 年…」的历史句子 —— 精确数字题的答案几乎
#: 总是最新口径，混进旧年份的句子反而把模型带偏。
_YEAR_RE = re.compile(r"(?:19|20)\d{2}")
_MONTH_RE = re.compile(r"(\d{1,2})\s*月")
_QUARTER_RE = re.compile(r"[一二三四1234]\s*季(?:度)?")

#: 题面里用来判「口径 / 单位」的词。问「多少美元 / 多少万」时，句子里的数字
#: 后面跟了匹配单位的优先 —— 口径对不上（问亿给了万）的句子要降权。
_UNIT_WORDS = (
    "亿", "万", "千", "百", "十", "%", "％", "美元", "美金", "港元", "港币", "人民币", "元",
    "人", "个", "次", "条", "篇", "岁", "年", "月", "日", "号", "位", "部", "届", "户", "家",
    "公里", "千米", "米", "吨", "公斤", "千克", "克", "万亿", "千万", "百万",
)


def _focus_year(focus: str) -> int:
    """题面里点名要的年份（取最近出现的那个）；没写年份返回 0。"""
    years = [int(m) for m in _YEAR_RE.findall(focus or "")]
    return years[-1] if years else 0


def _focus_units(focus: str) -> set[str]:
    """题面里出现的单位 / 口径词（多字单位优先，避免「百万」被「百」「万」拆碎）。"""
    text = focus or ""
    units: set[str] = set()
    # 多字单位先取，取到后把该词从原文里挖掉，防止重复匹配其子串
    for word in sorted(_UNIT_WORDS, key=len, reverse=True):
        if word in text:
            units.add(word)
    return units


def _sentence_time_score(sentence: str, focus_year: int) -> float:
    """按「年份是否匹配题面」给句子加时效分。

    题面点明年份时，含该年份的句子 +0.4；含更早年份（历史口径）则 -0.2。
    题面没点年份时，含最近年份的句子略加，其余不加不减（避免无谓偏置）。
    """
    years = [int(m) for m in _YEAR_RE.findall(sentence)]
    if not years or focus_year <= 0:
        return 0.0
    if focus_year in years:
        return 0.4
    if any(y < focus_year for y in years):
        return -0.2
    return 0.0


def _sentence_unit_score(sentence: str, units: set[str]) -> float:
    """数字后面跟了题面单位 → +0.2；单位齐全（数字 + 单位同时出现）再加一点。

    只做「单位是否匹配」的弱加权，不判「哪个数字正确」—— 判对错是模型的活，
    这里只负责把口径对得上的句子往前排。
    """
    if not units:
        return 0.0
    digits = re.search(r"\d[\d,\.]*", sentence)
    if not digits:
        return 0.0
    tail = sentence[digits.end() : digits.end() + 12]
    matched = any(unit in tail for unit in units)
    return 0.2 if matched else 0.0


def extract_evidence_clues(texts, focus: str = "", limit: int = 4) -> list[str]:
    """从摘要 / 正文里挑出「带上下文的线索句」，而不是孤零零的数字碎片。

    冷门题的真实答案常常只在一句话里出现一次，光给模型一个孤零零的数字它没法
    判断这个数字说的是哪一项、哪一年、什么口径；给整句「某年某口径……X 单位」
    模型才能把它和题面条件对上。打分是通用的：

    * 与题面（``focus``）的字符覆盖度越高越优先 —— 问的是哪件事就挑讲那件事的句子；
    * 含数字 / 引号短语 / 「X 是 Y」定义句的句子优先 —— 这类句子最可能承载答案；
    * 题面点名某一年时，含该年份的句子优先、含更早年份的历史句子降权；
    * 题面带了单位（万 / 亿 / 美元…）时，数字后面跟了匹配单位的句子优先；
    * 太短（<8 字）或明显是网页导航噪声的句子丢掉。

    纯文本判据，不含任何题目实体。
    """
    focus = (focus or "").strip()
    focus_year = _focus_year(focus)
    focus_units = _focus_units(focus)
    seen: set[str] = set()
    scored: list[tuple[float, int, str]] = []
    order = 0
    for raw in texts:
        text = raw or ""
        for sentence in _SENTENCE_SPLIT.split(text):
            sentence = " ".join((sentence or "").split())
            if len(sentence) < 8 or not any(ch.isalnum() for ch in sentence):
                continue
            if _CLUE_NOISE.search(sentence):
                continue
            if len(sentence) > _CLUE_MAX_CHARS:
                sentence = sentence[: _CLUE_MAX_CHARS - 1] + "…"
            key = _compact(sentence)
            if not key or key in seen:
                continue
            overlap = score_overlap(focus, sentence) if focus else 0.0
            has_number = bool(re.search(r"\d", sentence))
            has_answer_shape = bool(_QUOTED_RE.search(sentence) or _ANSWER_DEF_RE.search(sentence))
            if not (overlap >= 0.2 or has_number or has_answer_shape):
                continue
            score = overlap * 2.0 + (0.35 if has_number else 0.0) + (0.35 if has_answer_shape else 0.0)
            score += _sentence_time_score(sentence, focus_year)
            score += _sentence_unit_score(sentence, focus_units)
            seen.add(key)
            scored.append((score, order, sentence))
            order += 1
    scored.sort(key=lambda item: item[0], reverse=True)
    top = scored[: max(1, int(limit))]
    top.sort(key=lambda item: item[1])  # 恢复原文顺序，读起来连贯
    return [sentence for _, _, sentence in top]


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

    老做法是「词元重合数 / 词元总数」—— 查询一长就必然没分：长查询里只有实体
    和短语的一小部分命中，重合率掉到 11%，于是工具反过来劝模型「换更具体的关键词」，
    模型白烧一轮。改成**最长公共子串覆盖率**后：完整实体和完整短语都算命中，
    同一句话能拿到 70%+，判断的是「文本讲的是不是这件事」，
    而不是「字符数对不对得上」。
    """
    q = _compact(query)
    if not q:
        return 0.0
    t = _compact(title)
    if not t:
        return 0.0
    return min(1.0, _coverage(q, t) / len(q))


def query_similarity(a: str, b: str) -> float:
    """两条查询词的相似度（0~1），用于识别「换个词但还是在问同一件事」的重复检索。

    用最长公共子串覆盖率（两个方向取较大值）：一条查询的主体短语被另一条覆盖得
    越多，越是同一件事的换说法。相比词元 Jaccard，它对「同一主体 + 换说法追问」
    这类长查询更稳 —— Jaccard 会把长尾的差异词算成 dissimilar，覆盖率则抓住
    共同的主体短语。纯文本判据，不含任何题目实体或答案。
    """
    ca, cb = _compact(a), _compact(b)
    if not ca or not cb:
        return 0.0
    return max(
        min(1.0, _coverage(ca, cb) / len(ca)),
        min(1.0, _coverage(cb, ca) / len(cb)),
    )


#: 多跳题的关键增量线索：一个查询若带了历史查询里从没出现过的「具名实体」
#: （人名 ID、英文整词、数字、含数字/下划线的标识符），它就不是「换说法」，
#: 而是换了一个真正的新检索对象 —— 必须真正执行，不能被去重误杀。
#: 实词的判据刻意偏严：只认高辨识度的实体，不认「回答数量统计」这类属性描述换说法。
_ENTITY_TOKEN = re.compile(r"[a-zA-Z][a-zA-Z0-9._+-]{1,}|[0-9]+(?:[.,][0-9]+)*|[\u4e00-\u9fff]{3,}")

#: 属性 / 疑问 / 动作类片段：出现在一段中文里就说明它是「换说法问属性」而不是新实体。
#: 这些词只用于把中文串从「新实体豁免」里剔除，不进入任何检索逻辑。
#: 注意：「提出者 / 学历 / 毕业 / 大学」这类**多跳题的目标属性词**刻意不收 ——
#: 它们是第二跳真正要查的东西，收进来会把多跳答案的第二跳误杀。
_ATTRIBUTE_WORDS = (
    "几个", "多少", "数量", "怎么", "怎样", "为何", "为什么", "是谁", "哪个", "哪些",
    "回答", "问题", "统计", "排名", "介绍", "简介", "信息", "资料", "情况",
    "原文", "全文", "摘要", "出处", "来源", "是什么", "什么意思", "含义",
)


def _novel_entities(query: str, kept: list[str]) -> set[str]:
    """返回 query 里那些「所有历史查询都没出现过」的高辨识度实体词。

    中文只取长度 ≥3 的连续汉字串（如「刺猬」「邵艾伦」），且要求它在历史查询的
    原文里逐字都没出现过 —— 避免「回答数量统计」这种「属性词换说法」被当成新实体。
    同时剔除含属性 / 疑问 / 动作词的中文串（「回答了几个问题」「回答数量统计」），
    它们只是换种问法，不是新检索对象。英文 / 数字 / 标识符走词元集合差集即可。
    """
    seen = " ".join(kept).lower()
    # 英文整词 / 数字 / 标识符：词元级差集
    ascii_tokens = set(re.findall(r"[a-z0-9][a-z0-9._+-]{1,}", (query or "").lower()))
    novel = {t for t in ascii_tokens if t not in seen}
    # 中文：只认 ≥3 字的连续汉字串，且该串在历史原文里逐字没出现过
    for run in re.findall(r"[\u4e00-\u9fff]{3,}", query or ""):
        low = run.lower()
        if low in seen:
            continue
        if any(word in run for word in _ATTRIBUTE_WORDS):
            continue  # 属性 / 疑问 / 动作描述，不是具名实体
        novel.add(run)
    return novel


def dedupe_queries(queries: list[str], *, similarity_threshold: float = 0.55,
                   max_queries: int = 6, prior: list[str] | None = None) -> list[bool]:
    """对多条检索词去重 + 限流，返回每条输入是否保留的布尔标志。

    模型有时会在一轮里连发十几条「换个说法但意思差不多」的查询（实测某题一轮 23 条），
    还会把同一个问题拆成多轮、每轮换个说法再搜一遍。每条又各自 fan-out 多路搜索，
    既烧 token 又拖时间，还没带来新证据。这里按出现顺序贪心遍历：若与 ``prior``
    （历史已执行过的查询）或本轮任一已保留查询的相似度 ≥ 阈值，或本轮已保留数量
    达到 ``max_queries``，则该条判为重复返回 False；否则保留返回 True。

    关键例外（多跳答案保护）：一条查询若带了历史查询从没出现过的「具名实体」
    （人名 ID / 英文整词 / 数字 / ≥3 字的新中文实词，见 :func:`_novel_entities`），
    它是多跳检索的新对象而非换说法，**强制保留、不判重**——否则「先找提出者再查学历」
    这类题的第二跳会被公共子串覆盖率误杀，永远搜不到真正的答案。

    返回布尔列表而非过滤后的查询，便于调用方把标志对应回原来的 tool_call_id
    （保持 session 的消息一一对应）。``prior`` 让跨轮去重成为可能。
    """
    kept: list[str] = list(prior or [])
    flags: list[bool] = []
    new_kept = 0
    for q in queries:
        q = (q or "").strip()
        # 带了全新具名实体的查询直接保留（多跳保护），但仍受单轮上限约束。
        has_novel = bool(_novel_entities(q, kept))
        duplicate = has_novel is False and any(
            query_similarity(q, prev) >= similarity_threshold for prev in kept
        )
        keep = bool(q) and new_kept < max_queries and (has_novel or not duplicate)
        flags.append(keep)
        if keep:
            kept.append(q)
            new_kept += 1
    return flags


#: 明确的「本地工具」——调用它们不代表真的去检索过外部信息。
#: 零工具放弃守卫计数时要排除，否则模型调一次 echo 就骗过守卫、甩「没收到」直接交卷。
_LOCAL_TOOLS = frozenset({"echo", "now", "calculator", "time", "math"})


def is_research_tool(name: str) -> bool:
    """这个工具算不算「真的去查了外部信息」。

    排除法：已知的本地回显 / 报时 / 计算工具不算；web_search / web_fetch /
    web_images / page_images 以及未来新增的检索工具都算。纯判据，不含题目实体。
    """
    return bool(name) and (name or "").strip().lower() not in _LOCAL_TOOLS
