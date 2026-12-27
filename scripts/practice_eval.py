"""本地训练集跑题器：用 .env 里的 DeepSeek 通道跑 docs/practice_questions_*.txt。

不提交平台、不消耗 v3；每题落一份 EvidenceAgent dump 到 _practice_runs/<tag>/dump，
汇总写在 _practice_runs/<tag>/answers.jsonl，便于观察 trace 找通用 bug。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def load_env() -> dict[str, str]:
    out: dict[str, str] = {}
    p = ROOT / ".env"
    if p.exists():
        for line in p.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def load_questions(path: Path) -> list[str]:
    seen: set[str] = set()
    qs: list[str] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        q = line.strip()
        if q and q not in seen:
            seen.add(q)
            qs.append(q)
    return qs


def run_one(idx: int, question: str, tag_dir: Path, env_base: dict[str, str], timeout: int) -> dict:
    env = dict(env_base)
    env["PYTHONPATH"] = str(ROOT / "src") + os.pathsep + env.get("PYTHONPATH", "")
    env["PYTHONIOENCODING"] = "utf-8"
    env["DSH_AGENT_DUMP"] = str(tag_dir / "dump")
    t0 = time.time()
    cmd = [sys.executable, "-m", "dsh_mini.headless", "--baseurl",
           env.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com"),
           "--key", env.get("DEEPSEEK_API_KEY", ""), "prompt", question]
    # 本地 .env 的 key 不含平台模型编码；不显式指定就会落到平台默认模型名，
    # 对 api.deepseek.com 无效，所有调用立即返回空。本地训练统一走 deepseek-chat。
    cmd[3:3] = ["--model", env.get("DSH_MIN_MODEL", "deepseek-chat")]
    try:
        proc = subprocess.run(cmd, cwd=str(ROOT), env=env, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=timeout)
        blob = proc.stdout or ""
        m = re.search(r"<hb_result>\s*(\{.*?\})\s*</hb_result>", blob, re.S)
        answer = ""
        if m:
            try:
                answer = json.loads(m.group(1)).get("answer", "")
            except Exception:
                pass
        return {"idx": idx, "q": question, "secs": round(time.time() - t0, 1),
                "rc": proc.returncode, "answer": answer,
                "stderr_tail": (proc.stderr or "")[-400:]}
    except subprocess.TimeoutExpired:
        return {"idx": idx, "q": question, "secs": round(time.time() - t0, 1),
                "rc": -1, "answer": "[TIMEOUT]", "stderr_tail": ""}
    except Exception as exc:  # noqa: BLE001
        return {"idx": idx, "q": question, "secs": round(time.time() - t0, 1),
                "rc": -2, "answer": f"[ERR] {type(exc).__name__}: {exc}", "stderr_tail": ""}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--file", default=str(ROOT / "docs" / "practice_questions_20261217.txt"))
    ap.add_argument("--tag", default="baseline")
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--timeout", type=int, default=210)
    ap.add_argument("--start", type=int, default=1)
    ap.add_argument("--end", type=int, default=999)
    ap.add_argument("--ids", default="", help="只跑指定编号，逗号分隔，如 2,3,14")
    args = ap.parse_args()
    questions = load_questions(Path(args.file))
    tag_dir = ROOT / "_practice_runs" / args.tag
    (tag_dir / "dump").mkdir(parents=True, exist_ok=True)
    out_path = tag_dir / "answers.jsonl"
    done: dict[int, dict] = {}
    if out_path.exists():
        for line in out_path.read_text(encoding="utf-8").splitlines():
            try:
                item = json.loads(line)
                done[int(item["idx"])] = item
            except Exception:
                pass
    # 必须在完整进程环境上叠加 .env；只传 .env 会丢掉 SYSTEMROOT/TEMP 等，
    # 子进程里 httpx/TLS 调用会瞬时失败（表现为 native_tools=False、答案为空）。
    env = dict(os.environ)
    env.update(load_env())
    if not env.get("DEEPSEEK_API_KEY"):
        raise SystemExit("DEEPSEEK_API_KEY missing from .env")
    lock = threading.Lock()
    wanted = {int(x) for x in args.ids.split(",") if x.strip()}
    pending = [(i, q) for i, q in enumerate(questions, 1)
               if args.start <= i <= args.end and (not wanted or i in wanted) and i not in done]
    print(f"total {len(questions)} pending {len(pending)}", flush=True)
    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        futures = {pool.submit(run_one, i, q, tag_dir, env, args.timeout): (i, q)
                   for i, q in pending}
        for fut in as_completed(futures):
            r = fut.result()
            with lock:
                with out_path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(r, ensure_ascii=False) + "\n")
                answer = " ".join((r.get("answer") or "").split())
                print(f"[{r['idx']}/{len(questions)}] {r['secs']}s rc={r['rc']} {answer[:140]}", flush=True)
    print("DONE", flush=True)


if __name__ == "__main__":
    main()
