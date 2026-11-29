"""实验三 / 实验四：preset 预设装配的单元测试。"""

from __future__ import annotations

import pytest

from dsh_mini.core.plugin import Runtime
from dsh_mini.plugins import PLUGIN_CATALOG, plugin_names
from dsh_mini.presets import MINIMAL, Preset, get_preset, list_presets


def test_minimal_preset_is_registered():
    assert MINIMAL.name in {preset.name for preset in list_presets()}
    assert get_preset("minimal") is MINIMAL


def test_get_preset_unknown_raises_value_error():
    with pytest.raises(ValueError, match="未知预设"):
        get_preset("not-exists")


def test_all_preset_plugins_exist_in_catalog():
    for preset in list_presets():
        for name in preset.plugins:
            assert name in PLUGIN_CATALOG, f"预设 {preset.name} 引用了不存在的插件 {name}"


def test_load_minimal_preset_registers_session_and_tools():
    runtime = Runtime(PLUGIN_CATALOG)
    runtime.load_preset(get_preset("minimal"))

    assert runtime.loaded() == ["session", "builtin_tools"]
    assert "session" in runtime.services
    assert {"echo", "now", "calculator"} <= set(runtime.tools.names())


def test_preset_config_is_applied_to_plugin():
    preset = Preset(
        name="tiny",
        description="只装会话，并限制历史长度",
        plugins=("session",),
        config={"session": {"max_messages": 2}},
    )
    runtime = Runtime(PLUGIN_CATALOG)
    runtime.load_preset(preset)

    assert runtime.services["session"].max_messages == 2
    assert preset.config_for("builtin_tools") == {}
    assert preset.as_dict()["plugins"] == ["session"]


def test_plugin_catalog_names_sorted():
    names = plugin_names()
    assert names == sorted(names)
    assert {"session", "builtin_tools"} <= set(names)
