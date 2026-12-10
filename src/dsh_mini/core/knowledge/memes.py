"""网络热梗表（纯数据，可维护）。

为什么单独做一层：模型（尤其是离线演示模型）遇到「牛来为啥喊妈妈」「咕咕嘎嘎是
哪个角色」这类问题，直接拿整句去搜会被口语壳子和梗名稀释，回答就变成「我不太
清楚」。这一层把「梗名 → 它是什么 / 出自哪 / 该用什么词去搜」固化成表：

* :mod:`dsh_mini.plugins.query_plan` 用 ``search`` 字段补充检索词；
* :class:`dsh_mini.core.llm.offline.OfflineModel` 用 ``summary`` 在离线模式给出
  梗的背景，避免「啥也不懂」；
* 真实模型则拿到系统提示词里的「先解释梗、再回答」规则 + 检索结果。

加新梗只需要往 ``MEMES`` 里加一行，不用改任何逻辑。条目的措辞尽量写成「据检索
结果」的口径，避免把会变化的事实写死。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

__all__ = ["MEMES", "Meme", "find_meme", "find_memes", "meme_context"]


@dataclass(frozen=True)
class Meme:
    """一条梗知识。"""

    key: str
    #: 命中用的正则（大小写不敏感）
    pattern: str
    #: 这是什么（离线模式会直接引用，所以不要写会过期的数字）
    summary: str
    #: 出处 / 流行时间（可空）
    origin: str = ""
    #: 检索时追加的关键词（按空格分隔）
    search: str = ""
    #: 要图时追加的关键词（不填就复用 search）
    image: str = ""

    def render(self) -> str:
        parts = [self.summary]
        if self.origin:
            parts.append(f"出处：{self.origin}")
        return "；".join(parts)


#: 梗表：正则 -> 解释 / 出处 / 检索补充词。
#: 2026-12 用 360 搜索结果逐条核对过，避免瞎编。
MEMES: tuple[Meme, ...] = (
    Meme(
        key="牛来",
        pattern=r"牛来|喊妈妈",
        summary="电影《牛来》里「牛来喊妈妈」的片段走红后形成的热梗，网友模仿那句「哞～妈妈」",
        origin="电影《牛来》片段，影院现场模仿视频扩散后被明星直播复刻",
        search="牛来 喊妈妈 梗 电影",
        image="牛来 喊妈妈 表情包",
    ),
    Meme(
        key="咕咕嘎嘎",
        pattern=r"咕咕嘎嘎|咕嘎",
        summary="模仿鸟类叫声的拟声词，2025 年春天成为爆款网络用语，衍生出「小企鹅管理员」等二创",
        origin="短视频平台的拟声玩梗，后来被做成小企鹅表情包",
        search="咕咕嘎嘎 什么梗 出处",
        image="咕咕嘎嘎 表情包",
    ),
    Meme(
        key="梁文锋",
        pattern=r"梁文锋|梁圣",
        summary="DeepSeek 创始人；国内网友给他做过「肌肉猛男」二创图（海外网友一度当真），也被称「梁圣」",
        origin="网友为形容模型「战力爆表」而做的二创图，引发跨国乌龙",
        search="梁文锋 肌肉猛男 二创 网络形象",
        image="梁文锋 肌肉猛男 二创",
    ),
    Meme(
        key="巴黎世家",
        pattern=r"巴黎世家|Balenciaga|balenciaga",
        summary="Balenciaga 的先锋设计常被拿来玩梗；「巴黎世家风格西游记」指用高定时尚语言重拍西游角色（如金角银角戴墨镜）",
        origin="巴黎世家超现实广告片 + 网友的西游二创",
        search="巴黎世家 西游记 时尚 大片",
        image="巴黎世家 西游记 时尚大片",
    ),
    Meme(
        key="猫meme",
        pattern=r"猫\s*meme|猫meme|猫咪meme",
        summary="用猫咪素材剪辑、配人声或字幕表演的短视频格式，常拿热门歌曲当 BGM",
        origin="B 站 / 抖音的「猫 meme」系列视频",
        search="猫meme 是什么梗",
        image="猫meme 表情包",
    ),
    Meme(
        key="小跳蛙",
        pattern=r"小跳蛙",
        summary="儿歌《小跳蛙》（「快乐的一只小青蛙」），常被猫 meme 拿来当 BGM",
        origin="青蛙乐队儿歌，被短视频二次带火",
        search="小跳蛙 歌曲 猫meme",
        image="小跳蛙 猫meme",
    ),
    Meme(
        key="终末地",
        pattern=r"终末地",
        summary="《明日方舟：终末地》的干员按版本更新，火系干员数量要按最新版本核对（旧攻略会过期）",
        origin="鹰角网络游戏《明日方舟：终末地》",
        search="终末地 火系干员 数量 最新版本",
    ),
    Meme(
        key="赵丽颖红果",
        pattern=r"赵丽颖.*红果|红果.*赵丽颖",
        summary="赵丽颖诉红果短剧肖像权纠纷，已开庭并索赔（具体进展以最新报道为准）",
        origin="2025 年 11 月的肖像权 / AI 换脸相关诉讼报道",
        search="赵丽颖 红果 纠纷 进展",
    ),
    Meme(
        key="闪身步",
        pattern=r"闪身步",
        summary="「奶娃闪身步」出自萌娃走路视频，被做成 GIF / 表情包传播",
        origin="短视频里的萌娃走路片段",
        search="闪身步 表情包",
        image="闪身步",
    ),
    Meme(
        key="大结果",
        pattern=r"大结果",
        summary="「大结果」是短视频里的口播梗，常被截成表情包",
        origin="短视频口播片段",
        search="大结果 梗 出处",
    ),
    Meme(
        key="冰红茶",
        pattern=r"冰红茶",
        summary="「冰红茶」常和科比相关二创一起出现，属于中文互联网的拼接梗",
        origin="短视频二创",
        search="冰红茶 梗",
    ),
    Meme(
        key="喝大水练薄肌睡大觉",
        pattern=r"喝大水|练薄肌|睡大觉",
        summary="「喝大水、练薄肌、睡大觉」是同一段口播里的三连梗",
        origin="短视频口播",
        search="喝大水 练薄肌 睡大觉 原视频",
    ),
    Meme(
        key="陶阿狗君",
        pattern=r"陶阿狗君",
        summary="抖音博主「陶阿狗君」，因「老公」系列视频出圈",
        origin="抖音",
        search="陶阿狗君 老公 抖音",
    ),
    Meme(
        key="瓦龙",
        pattern=r"瓦龙",
        summary="「瓦龙」是三人组梗里的角色名，常配固定台词出现",
        origin="短视频三人组系列",
        search="瓦龙 三人组",
    ),
)


def find_memes(text: str) -> tuple[Meme, ...]:
    """返回文本里命中的全部梗（按表内顺序）。"""
    low = (text or "").lower()
    return tuple(meme for meme in MEMES if re.search(meme.pattern, low, flags=re.IGNORECASE))


def find_meme(text: str) -> Meme | None:
    """返回第一个命中的梗；没有就返回 None。"""
    found = find_memes(text)
    return found[0] if found else None


def meme_context(text: str) -> str:
    """把命中的梗拼成一段可直接放进回答的背景说明（没命中返回空串）。"""
    found = find_memes(text)
    if not found:
        return ""
    return "\n".join(f"- {meme.key}：{meme.render()}" for meme in found)
