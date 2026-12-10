"""古怪题小评测：拿一批「热梗 / 新鲜事 / 冷门数字 / 不可答」的中文题压 agent。

榜单题（websearch-bench）只有 7 条，反复跑同一批题容易自我感觉良好。这个脚本自带
一套更刁钻的题（``questions.jsonl``）：每题给出若干「必须命中」的关键词组，答出来
才算过；另有一条**不可答**的题，编数字就算错。

用法（在仓库根目录）::

    python scripts/weird_eval/run_eval.py                  # 全跑
    python scripts/weird_eval/run_eval.py --limit 2        # 只跑前 2 题
    python scripts/weird_eval/run_eval.py --ids w01,w09    # 跑指定题
    python scripts/weird_eval/run_eval.py --budget 110 --out result.jsonl

和榜单保持一致的关键点：走 ``python -m dsh_mini.headless``、默认 110 秒预算、
答案只从 stdout 取（``--plain``）。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
SRC = REPO / "src"
DEFAULT_QUESTIONS = HERE / "questions.jsonl"


def normalize(text: str) -> str:
    """判分前压掉空白、统一小写：答案里「1.166 亿美元」和「1.166亿美元」不该有差别。"""
    return re.sub(r"\s+", "", text or "").lower()


def judge(answer: str, must: list[list[str]], forbid: list[str]) -> tuple[bool, list[list[str]], list[str]]:
    """返回 (是否通过, 没命中的关键词组, 命中的违规词)。"""
    text = normalize(answer)
    missing = [group for group in must if not any(normalize(alt) in text for alt in group)]
    banned = [word for word in forbid if normalize(word) in text]
    return (not missing and not banned), missing, banned


def load_questions(path: Path, ids: list[str], limit: int | None) -> list[dict]:
    rows = [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    if ids:
        wanted = {item.strip() for item in ids}
        rows = [row for row in rows if row.get("id") in wanted]
    if limit:
        rows = rows[:limit]
    return rows


def load_env() -> None:
    """把 .env 里的 key / model 灌进环境变量（子进程直接继承）。"""
    try:
        from dotenv import load_dotenv
    except ImportError:  # pragma: no cover - dotenv 是运行时依赖，缺了就让用户自己 export
        return
    for candidate in (REPO / ".env", Path.cwd() / ".env", Path.home() / "dsh-mini" / ".env"):
        if candidate.is_file():
            load_dotenv(candidate, override=False)


def ask(question: str, budget: float, max_steps: int, timeout: float) -> tuple[str, float, str]:
    """跑一轮 headless，返回 (答案, 耗时秒, 错误)。"""
    env = dict(os.environ)
    env["PYTHONPATH"] = str(SRC) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env["PYTHONIOENCODING"] = "utf-8"
    started = time.monotonic()
    try:
        done = subprocess.run(
            [
                sys.executable,
                "-m",
                "dsh_mini.headless",
                "--budget",
                str(budget),
                "--max-steps",
                str(max_steps),
                "--plain",
                question,
            ],
            cwd=str(REPO),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return "", time.monotonic() - started, "超时（进程被强杀）"
    elapsed = time.monotonic() - started
    answer = (done.stdout or "").strip()
    error = ""
    if done.returncode != 0:
        error = f"退出码 {done.returncode}"
    if not answer:
        error = error or "答案为空"
    return answer, elapsed, error


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="古怪题小评测")
    parser.add_argument("--questions", type=Path, default=DEFAULT_QUESTIONS)
    parser.add_argument("--ids", default="", help="只跑这些题，逗号分隔")
    parser.add_argument("--limit", type=int, default=0, help="只跑前 N 题")
    parser.add_argument("--budget", type=float, default=110.0, help="单题时间预算（秒），与榜单一致")
    parser.add_argument("--max-steps", type=int, default=10)
    parser.add_argument("--timeout", type=float, default=200.0, help="单题硬超时（秒）")
    parser.add_argument("--out", type=Path, default=None, help="把每题答案存成 jsonl")
    args = parser.parse_args(argv)

    load_env()
    questions = load_questions(args.questions, [i for i in args.ids.split(",") if i.strip()], args.limit or None)
    if not questions:
        print("没有题目可跑。")
        return 2

    rows: list[dict] = []
    passed = 0
    for index, item in enumerate(questions, 1):
        print(f"[{index}/{len(questions)}] {item['id']} · {item.get('category', '')} · {item['question']}", flush=True)
        answer, elapsed, error = ask(item["question"], args.budget, args.max_steps, args.timeout)
        ok, missing, banned = judge(answer, item.get("must") or [], item.get("forbid") or [])
        passed += ok
        print(f"    → {'PASS' if ok else 'FAIL'}  {elapsed:.0f}s  {error}".rstrip(), flush=True)
        if missing:
            print("    缺：" + " / ".join("|".join(group) for group in missing), flush=True)
        if banned:
            print("    违规词：" + ", ".join(banned), flush=True)
        print("    答案：" + " ".join(answer.split())[:300], flush=True)
        rows.append(
            {
                "id": item["id"],
                "category": item.get("category", ""),
                "question": item["question"],
                "answer": answer,
                "pass": ok,
                "missing": missing,
                "banned": banned,
                "elapsed_s": round(elapsed, 1),
                "error": error,
            }
        )

    total = len(rows)
    print()
    print(f"合计：{passed}/{total} 通过（{passed / total:.0%}）")
    for row in rows:
        print(f"  {'PASS' if row['pass'] else 'FAIL'}  {row['id']}  {row['elapsed_s']:>5.0f}s  {row['category']}")

    if args.out:
        with args.out.open("w", encoding="utf-8") as handle:
            for row in rows:
                handle.write(json.dumps(row, ensure_ascii=False) + "\n")
        print(f"明细已写入 {args.out}")
    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(main())
