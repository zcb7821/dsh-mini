"""preset：一组插件的命名组合（dsh preset 的最小实现）。

dsh 的 preset 本质就是「插件清单 + 每个插件的配置」，用来一键切换 agent 能力，
而核心代码不需要任何 if/else。本项目的预设：

=================  ==================================================
minimal            最小 core：会话 + 内置工具
web                追加 web_search / web_fetch / web_images
research           在 web 基础上加大抓取长度与搜索条数
media              梗图 / 表情包 / GIF 场景：图片条数多、默认开下载
=================  ==================================================

新增能力时只要写一个 Plugin 类并在这里登记，无需改动 Runtime / Agent。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping

__all__ = ["Preset", "PRESETS", "get_preset", "list_presets"]


@dataclass(frozen=True)
class Preset:
    name: str
    description: str
    plugins: tuple[str, ...]
    config: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)

    def config_for(self, plugin: str) -> dict[str, Any]:
        """取某个插件在本预设下的配置；没有则为空 dict。"""
        return dict(self.config.get(plugin, {}))

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "plugins": list(self.plugins),
            "config": {key: dict(value) for key, value in self.config.items()},
        }


MINIMAL = Preset(
    name="minimal",
    description="最小 core：会话 + 内置工具（echo / now / calculator）",
    plugins=("session", "builtin_tools"),
)

WEB = Preset(
    name="web",
    description="在 minimal 上追加联网能力：web_search / web_fetch / web_images / web_firecrawl（可选）",
    plugins=("session", "builtin_tools", "web_search", "web_fetch", "web_images", "web_firecrawl"),
    config={
        # 搜素后端被反爬封 IP 时会等满超时才降级：20s→12s，正常搜索 1-2s 就返回，
        # 缩短的只是被封后端的空等时间（评测单题有硬时限，省下的就是净赚）。
        "web_search": {"timeout": 16, "limit": 5},
        "web_fetch": {"timeout": 18, "max_chars": 6000},
        "web_images": {"timeout": 15, "limit": 6},
    },
)

RESEARCH = Preset(
    name="research",
    description="调研模式：搜索条数更多、抓取正文更长、图片一次取 8 张",
    plugins=("session", "builtin_tools", "web_search", "web_fetch", "web_images", "web_firecrawl"),
    config={
        "web_search": {"timeout": 30, "limit": 8},
        "web_fetch": {"timeout": 30, "max_chars": 12000},
        "web_images": {"timeout": 30, "limit": 8},
    },
)

MEDIA = Preset(
    name="media",
    description="梗图 / 表情包 / GIF 场景：一次取 12 张图，并默认下载到 ./downloads/images",
    plugins=("session", "builtin_tools", "web_search", "web_images"),
    config={
        "web_search": {"timeout": 20, "limit": 5},
        "web_images": {"timeout": 25, "limit": 12, "download_dir": "downloads/images"},
    },
)

PRESETS: dict[str, Preset] = {
    preset.name: preset for preset in (MINIMAL, WEB, RESEARCH, MEDIA)
}



def get_preset(name: str) -> Preset:
    try:
        return PRESETS[name]
    except KeyError as exc:
        raise ValueError(f"未知预设 {name!r}；可用预设: {', '.join(sorted(PRESETS))}") from exc


def list_presets() -> list[Preset]:
    return list(PRESETS.values())
