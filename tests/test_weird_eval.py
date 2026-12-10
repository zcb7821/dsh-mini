"""折磨测试脚本的判分逻辑（不联网、不调模型）。"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "weird_eval" / "run_eval.py"
QUESTIONS = SCRIPT.parent / "questions.jsonl"


def load_module():
    spec = importlib.util.spec_from_file_location("weird_eval_run", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


run_eval = load_module()


def test_judge_passes_when_every_group_is_hit():
    ok, missing, banned = run_eval.judge(
        "提出者是邵艾伦，他自称「薄肌教父」。",
        [["邵艾伦"], ["薄肌教父"]],
        [],
    )

    assert ok and not missing and not banned


def test_judge_ignores_spaces_and_case():
    ok, _, _ = run_eval.judge("Ronna 10^27 / Quecto 10^-30", [["ronna"], ["quecto"]], [])

    assert ok


def test_judge_reports_missing_groups():
    ok, missing, _ = run_eval.judge("只说了邵艾伦", [["邵艾伦"], ["薄肌教父"]], [])

    assert not ok
    assert missing == [["薄肌教父"]]


def test_judge_rejects_fabricated_numbers_on_unanswerable_question():
    """不可答题：写了「未查证」算过，编个播放量就算错。"""
    must = [["未查证", "查不到"]]
    forbid = ["万播放", "播放量是"]

    assert run_eval.judge("查不到这个博主，写「未查证」。", must, forbid)[0]
    ok, _, banned = run_eval.judge("这条视频播放量是 123.4 万播放。", must, forbid)
    assert not ok and banned


def test_questions_file_is_well_formed():
    rows = [
        json.loads(line)
        for line in QUESTIONS.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]

    assert len(rows) >= 8
    assert len({row["id"] for row in rows}) == len(rows)  # id 不重复
    for row in rows:
        assert row["question"].strip()
        assert row["must"], f"{row['id']} 没有判分关键词"
        assert all(isinstance(group, list) and group for group in row["must"])
