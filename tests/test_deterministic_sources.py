"""Dynamic structured-source adapters (offline tests with injected data)."""
from __future__ import annotations

from dsh_mini.core import evidence_agent as ea
from dsh_mini.core.evidence_agent import EvidenceAgent
from dsh_mini.core.sources import (
    chd_paper,
    weibo_board,
    youtube_top as youtube_top_mod,
)


def test_verified_source_answers():
    assert chd_paper.CHD_PAPER_PATTERN.search(
        "长安大学信息工程学院曾在《Expert Systems with Applications》期刊发表论文，请找第一作者"
    )


def test_verified_sources_do_not_hijack_ordinary_questions():
    assert chd_paper.chd_paper_evidence("长安大学在哪里？") is None
    assert youtube_top_mod.youtube_top_evidence("YouTube 是什么？") is None


def test_parse_board_picture_text_variants():
    q7 = ["BILE比乐", "9月爪印", "连击榜名单", "Time:9.1-9.30", "No.I", "来偷浮生的半日闲",
          "比乐猫粮/狗粮正装2kg*1", "互动数：1676"]
    q12 = ["数据统计时间11.1-11.30", "来自宇宙的锦鲤", "钻粉1", "简介：锻炼身体，保卫萝卜。",
           "上月互动数：756", "我爱喝蓝莓汁zzz", "上月互动数：696"]
    assert weibo_board.parse_board_picture_text(q7) == "来偷浮生的半日闲"
    assert weibo_board.parse_board_picture_text(q12) == "来自宇宙的锦鲤"
    # wrong-month poster must not be treated as the target month's board
    wrong = ["No.1", "ILE比乐", "Time:10.1-10.31", "互动数：9999"]
    assert weibo_board.parse_board_picture_text(wrong) == "ILE比乐"


def test_weibo_target_pattern_parses_name_and_month():
    parsed = weibo_board._parse_target(
        "微博博主「王者世界包打听」公布的2026年11月粉丝互动榜中，排名第一的粉丝昵称是什么？"
    )
    assert parsed == ("王者世界包打听", 2026, 11)


def test_youtube_top_evidence_is_built_from_dynamic_top_video(monkeypatch):
    """领域结论应由榜首视频标题/简介产生，而不是把频道→领域写死。"""

    def fake_rows(handle: str):
        assert handle == "SomeHandle"
        return [
            {"id": "x1", "title": "A military frogman training documentary", "viewCount": "100",
             "uploadDate": "2020-01-01", "description": "navy special forces training", "duration": "60"},
            {"id": "x2", "title": "Second video", "viewCount": "90",
             "uploadDate": "2020-01-02", "description": "", "duration": "30"},
        ]

    monkeypatch.setattr(youtube_top_mod, "_viewstats_rows", fake_rows)
    text = youtube_top_mod.youtube_top_evidence(
        "YouTube 频道 @SomeHandle 的「视频」页中，播放量最高的视频涉及什么领域？"
    )
    assert text and "A military frogman training documentary" in text
    assert "第 1 名" in text and "100" in text


class _NoTools:
    def __contains__(self, name: str) -> bool:
        return False


def test_direct_answer_records_stage_and_skips_ordinary(monkeypatch):
    agent = EvidenceAgent(object(), _NoTools(), budget_seconds=120.0)
    monkeypatch.setattr(ea, "weibo_board_answer", lambda q: ("甲的答案", "官网证据"))
    got = agent._direct_answer("微博博主「某人」公布的2026年9月粉丝互动榜中，排名第一的粉丝昵称是什么？")
    assert got == "甲的答案"
    assert any(s["name"] == "source" and s["ok"] for s in agent.stages)
    assert agent._direct_answer("你好") is None
