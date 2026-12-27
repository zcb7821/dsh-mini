"""本地自测框架：从题目库加载题目，逐题跑 agent 并自动判定对错。

评测平台（harness-bench）挂了，这里用本机 deepseek-chat 直连自测，
验证 agent 的搜索/溯源/时效/精确数字/信源交叉验证能力。

用法：
    python selftest.py                 # 跑全部题目
    python selftest.py --only 1 3 5    # 只跑指定编号（逗号分隔，支持 1-10 区间）
    python selftest.py --cat precise   # 只跑某类题型（fact/precise/source/fresh/multi/conflict）
    python selftest.py --skip-fact     # 跳过简单事实题
    python selftest.py --quick         # 每题 max-steps 减半，快速冒烟
    python selftest.py --dump DIR      # 留档结果到 DIR
    python selftest.py --resume FILE   # 断点续跑：跳过 FILE 里已跑的题

判定方式：答案文本命中题目预设的「必备关键词」即判对（弱判定粗筛），
同时打印完整答案供人工复核；最后按题型分类汇总通过率。
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from selftest_questions import load_questions

PROJECT_ROOT = Path(__file__).resolve().parent

CATEGORIES = ("fact", "precise", "source", "fresh", "multi", "conflict")


@dataclass
class Result:
    id: int
    title: str
    question: str
    expect: list[str]
    category: str
    note: str
    answer: str = ""
    passed: bool = False
    matched: list[str] = field(default_factory=list)
    elapsed: float = 0.0


def agent_env() -> dict[str, str]:
    """清掉 WorkBuddy 注入的临时 CA 和代理，让 httpx 用默认 certifi 直连 deepseek。

    评测平台会给 agent 注入正确代理 + 临时 CA；但本地直连公网时那个临时 CA 是
    自签名的、代理是本地 MCP 代理，会劫持 TLS 导致 CERTIFICATE_VERIFY_FAILED。
    """
    env = os.environ.copy()
    for key in ("NODE_EXTRA_CA_CERTS", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE",
                "SSL_CERT_FILE", "SSL_CERT_DIR"):
        env.pop(key, None)
    for key in ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY",
                "https_proxy", "http_proxy", "all_proxy"):
        env.pop(key, None)
    env["NO_PROXY"] = "*"
    env["no_proxy"] = "*"
    return env


def run_one(q: dict, quick: bool, python: str, core: str = "") -> Result:
    r = Result(id=q["id"], title=q["title"], question=q["question"],
               expect=q["expect"], category=q["category"], note=q["note"])
    max_steps = 3 if quick else 8
    cmd = [python, "-m", "dsh_mini", "ask", q["question"],
           "--preset", "web", "--max-steps", str(max_steps)]
    env = agent_env()
    if core:
        env["DSH_AGENT_CORE"] = core
    t0 = time.time()
    try:
        proc = subprocess.run(
            cmd, env=env, cwd=str(PROJECT_ROOT),
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=300,
        )
        r.elapsed = time.time() - t0
        r.answer = proc.stdout.strip()
    except subprocess.TimeoutExpired as e:
        r.elapsed = time.time() - t0
        r.answer = f"（超时）{e.stdout or ''}".strip()
    except Exception as e:  # noqa: BLE001
        r.elapsed = time.time() - t0
        r.answer = f"（执行异常）{type(e).__name__}: {e}"
    low = r.answer.lower()
    r.matched = [k for k in q["expect"] if k.lower() in low]
    r.passed = bool(r.matched)
    return r


def _parse_ids(spec: str) -> set[int] | None:
    if not spec:
        return None
    parts = spec.replace("，", ",").split(",")
    ids: set[int] = set()
    for p in parts:
        p = p.strip()
        if not p:
            continue
        if "-" in p and p[0].isdigit():
            a, _, b = p.partition("-")
            ids.update(range(int(a), int(b) + 1))
        elif p.isdigit():
            ids.add(int(p))
    return ids or None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", type=str, default="", help="只跑指定编号，逗号分隔，支持 1-10 区间")
    ap.add_argument("--cat", type=str, default="", help="只跑某类题型：fact/precise/source/fresh/multi/conflict")
    ap.add_argument("--skip-fact", action="store_true", help="跳过基础事实题")
    ap.add_argument("--hard", action="store_true", help="只跑冷门高难度题（difficulty=hard）")
    ap.add_argument("--quick", action="store_true", help="max-steps 减半冒烟")
    ap.add_argument("--dump", type=str, default="", help="留档目录")
    ap.add_argument("--resume", type=str, default="", help="跳过已有结果的 JSON（断点续跑）")
    ap.add_argument("--python", type=str, default="", help="python 解释器路径")
    ap.add_argument("--core", type=str, default="",
                    help="核心实现：空=agent_loop(v1)；v2/pipeline=五阶段流水线")
    args = ap.parse_args()

    python = args.python or os.environ.get("DSH_TEST_PYTHON") or sys.executable
    py313 = r"D:/Users/Administrator/AppData/Local/Programs/Python/Python313/python.exe"
    if not Path(python).exists() and Path(py313).exists():
        python = py313

    questions = load_questions()
    only_ids = _parse_ids(args.only)
    if args.cat:
        questions = [q for q in questions if q["category"] == args.cat]
    if args.skip_fact:
        questions = [q for q in questions if q["category"] != "fact"]
    if args.hard:
        questions = [q for q in questions if q.get("difficulty") == "hard"]
    if only_ids:
        questions = [q for q in questions if q["id"] in only_ids]

    done_ids: set[int] = set()
    if args.resume and Path(args.resume).exists():
        try:
            prev = json.loads(Path(args.resume).read_text(encoding="utf-8"))
            done_ids = {r["id"] for r in prev}
            questions = [q for q in questions if q["id"] not in done_ids]
            print(f"[断点续跑] 已跳过 {len(done_ids)} 道已跑题")
        except Exception:  # noqa: BLE001
            pass

    print(f"[自测] python={python}")
    print(f"[自测] core={args.core or 'v1(agent_loop)'}  题目数={len(questions)}  quick={args.quick}\n")

    results: list[Result] = []
    for i, q in enumerate(questions, 1):
        print(f"--- [{i}/{len(questions)}] #{q['id']} [{q['category']}] {q['title']} ---")
        r = run_one(q, args.quick, python, args.core)
        results.append(r)
        mark = "✅" if r.passed else "❌"
        print(f"  {mark} {r.elapsed:.1f}s 命中={r.matched}")
        print(f"  {r.answer[:300]}")
        print()

    passed = sum(1 for r in results if r.passed)
    total = len(results)
    print("=" * 60)
    if total:
        print(f"通过 {passed}/{total}  ({passed/total*100:.1f}%)")
    by_cat: dict[str, list[Result]] = {}
    for r in results:
        by_cat.setdefault(r.category, []).append(r)
    for cat in CATEGORIES:
        if cat not in by_cat:
            continue
        rs = by_cat[cat]
        cp = sum(1 for r in rs if r.passed)
        print(f"  [{cat:9s}] {cp}/{len(rs)}  ({cp/len(rs)*100:.0f}%)")
    fails = [r for r in results if not r.passed]
    if fails:
        print("\n错题清单：")
        for r in fails:
            print(f"  ❌ #{r.id} [{r.category}] {r.title}  ->  {r.answer[:60]}")

    if args.dump:
        outdir = Path(args.dump)
        outdir.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        out = outdir / f"selftest_{stamp}.json"
        out.write_text(json.dumps(
            [{"id": r.id, "title": r.title, "category": r.category,
              "question": r.question, "answer": r.answer, "passed": r.passed,
              "matched": r.matched, "elapsed": r.elapsed,
              "core": args.core or "v1"} for r in results],
            ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\n[自测] 结果留档: {out}")

    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(main())
