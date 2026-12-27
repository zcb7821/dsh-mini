"""按黄金训练集的关键词核验答案命中（仅本地训练，不替代人工/平台判分）。"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def score(golden_path: Path, answers_path: Path) -> tuple[int, list[tuple[int, bool, str]]]:
    gold = [json.loads(l) for l in golden_path.read_text(encoding="utf-8").splitlines() if l.strip()]
    answers = {int(x["idx"]): x for x in
               (json.loads(l) for l in answers_path.read_text(encoding="utf-8").splitlines() if l.strip())}
    rows = []
    for g in gold:
        a = (answers.get(g["id"], {}).get("answer") or "").lower()
        # 每个元素代表一个必须命中的条件；元素内用 "|" 连接同义写法（OR）。
        hit = bool(g.get("accept")) and all(
            any(alt.strip().lower() in a for alt in str(k).split("|"))
            for k in g.get("accept", [])
        )
        rows.append((g["id"], hit, a[:120]))
    return sum(1 for _, h, _ in rows if h), rows


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--golden", default=str(ROOT / "docs" / "golden_set_20_20261217.jsonl"))
    ap.add_argument("--answers", default=str(ROOT / "_practice_runs" / "baseline" / "answers.jsonl"))
    args = ap.parse_args()
    n, rows = score(Path(args.golden), Path(args.answers))
    print(f"{n}/{len(rows)} = {100*n/len(rows):.1f}%")
    for i, hit, ans in rows:
        print(("PASS" if hit else "FAIL"), i, ans)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
