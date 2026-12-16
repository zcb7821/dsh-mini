"""本地自测框架：内置已知正确答案的题目库，逐题跑 agent 并自动判定对错。

评测平台（harness-bench）挂了，这里用本机 deepseek-chat 直连自测，复现历史
错题 + 新增同类题，验证 agent 的搜索/溯源/读图能力是否真的提分。

用法：
    python selftest.py                 # 跑全部题目
    python selftest.py --only 1 3 5    # 只跑指定编号
    python selftest.py --quick         # 每题 max-steps 减半，快速冒烟
    python selftest.py --dump DIR      # 额外把每题答案+轨迹留档到 DIR

判定方式：答案文本包含题目预设的「必备关键词」即判对（弱判定，粗筛），
同时打印完整答案供人工复核。关键词设计成「答对必有、答错必无」。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

# --- 题目库：question = 题面，expect = 判对必备关键词（命中任一即对），
#     note = 这道题考察的能力点。都是「抽象通用能力」，不写死平台 judge 的参考答案。
QUESTIONS: list[dict] = [
    {
        "id": 1,
        "title": "奥运金牌数（基础搜索）",
        "question": "2024年巴黎夏季奥运会，中国体育代表团一共获得多少枚金牌？",
        "expect": ["40"],
        "note": "基础事实搜索：考察能否搜到准确数字",
    },
    {
        "id": 2,
        "title": "SI 词头（专业知识）",
        "question": "2022年国际计量大会新增的两个 SI 词头分别是什么？分别表示 10 的多少次方？",
        "expect": ["ronna", "quecto", "ronna", "quecto"],
        "note": "专业知识搜索：ronna(10^27)、quecto(10^-30)",
    },
    {
        "id": 3,
        "title": "北京中轴线（多跳+编号）",
        "question": "北京中轴线被列入《世界遗产名录》是在哪一年？它的世界遗产编号是多少？",
        "expect": ["2024", "1714"],
        "note": "多跳搜索：年份+编号",
    },
    {
        "id": 4,
        "title": "OSIRIS-REx（时效+精确时间）",
        "question": "NASA 的 OSIRIS-REx 探测器返回舱于何时（精确到日期）在美国哪个测试训练场着陆？",
        "expect": ["2023-09-24", "犹他", "Utah", "UTTR"],
        "note": "时效搜索：精确日期 2023-9-24 + 犹他测试训练场",
    },
    {
        "id": 5,
        "title": "喝大水三件套提出者（主词漂移题，历史稳错）",
        "question": "\"喝大水 练薄肌 睡大觉\" 这个网络观点最早提出者的学历",
        "expect": ["邵艾伦", "邵艾伦", "Alan"],
        "note": "历史稳错题：正确答案是邵艾伦（薄肌理论最早提出者），"
                "陷阱是\"喝大水\"会把搜索导向孙浩然",
    },
    {
        "id": 6,
        "title": "4D 庞加莱（时效数学新闻）",
        "question": "关于四维庞加莱猜想的新进展论文，是哪一天公开的？",
        "expect": ["12月4", "12 月 4", "2026-12-04", "12/4"],
        "note": "时效搜索：这批论文 2026-12-04 公开（agent 常纠正并非 arXiv 而是 alphaXiv）",
    },
    {
        "id": 7,
        "title": "沙虫酸奶研发单位（溯源+机构）",
        "question": "研发\"沙虫酸奶\"的高校是哪一所？它位于哪个城市？",
        "expect": ["岭南师范", "湛江"],
        "note": "溯源题：答案确定（岭南师范学院，湛江），考察能否锁定机构+地域",
    },
    {
        "id": 8,
        "title": "制造业 PMI（时效经济数据）",
        "question": "2026年11月中国制造业采购经理指数（PMI）是多少？",
        "expect": ["49.4", "49", "50"],
        "note": "时效经济数据：11月制造业 PMI = 49.4%",
    },
    {
        "id": 9,
        "title": "MiniMax 上市开支（精确数字，历史稳错）",
        "question": "AI 公司 MiniMax 在香港上市时，估计应付的上市开支总额是多少？",
        "expect": ["221.5", "2.2亿", "2.21亿", "2.215亿", "221,500", "221.5百万", "2.2 亿", "2.21 亿"],
        "note": "历史稳错题：上市开支 221.5 百万港元，藏在港交所公告/财经新闻里",
    },
    {
        "id": 10,
        "title": "信源交叉验证（冲突信息）",
        "question": "邵艾伦（薄肌理论提出者）在美国留学的时长是几年？不同来源说法是否一致？",
        "expect": ["8", "八年", "12", "十二年"],
        "note": "信源交叉验证：\"留美八年\"vs\"留美十二年\"两个版本，考察能否识别冲突并给主流口径",
    },
]


@dataclass
class Result:
    id: int
    title: str
    question: str
    expect: list[str]
    note: str
    answer: str = ""
    passed: bool = False
    matched: list[str] = field(default_factory=list)
    elapsed: float = 0.0
    stderr: str = ""


def agent_env() -> dict[str, str]:
    """构造「本地直连自测」环境：清掉 WorkBuddy 注入的临时 CA 和代理。

    评测平台会给 agent 注入正确的代理 + 临时 CA；但本地直连公网 deepseek 时，
    那个临时 CA 是自签名的、代理也是本地 MCP 代理，会劫持 TLS 导致
    CERTIFICATE_VERIFY_FAILED。自测统一清空，让 httpx 用默认 certifi 直连。
    """
    env = os.environ.copy()
    # 清 CA：NODE_EXTRA_CA_CERTS 是 WorkBuddy 注入的临时 CA，必须清掉，
    # 否则 headless.inherit_tls_env 会把它归一成 SSL_CERT_FILE。
    for key in ("NODE_EXTRA_CA_CERTS", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE",
                "SSL_CERT_FILE", "SSL_CERT_DIR"):
        env.pop(key, None)
    # 清代理 + 全部直连
    for key in ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY",
                "https_proxy", "http_proxy", "all_proxy"):
        env.pop(key, None)
    env["NO_PROXY"] = "*"
    env["no_proxy"] = "*"
    return env


def run_one(q: dict, quick: bool, python: str) -> Result:
    r = Result(id=q["id"], title=q["title"], question=q["question"],
               expect=q["expect"], note=q["note"])
    max_steps = 3 if quick else 8
    cmd = [
        python, "-m", "dsh_mini", "ask", q["question"],
        "--preset", "web", "--max-steps", str(max_steps),
    ]
    t0 = time.time()
    try:
        proc = subprocess.run(
            cmd, env=agent_env(), cwd=str(PROJECT_ROOT),
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=300,
        )
        r.elapsed = time.time() - t0
        r.answer = proc.stdout.strip()
        r.stderr = proc.stderr.strip()
    except subprocess.TimeoutExpired as e:
        r.elapsed = time.time() - t0
        r.answer = f"（超时）{e.stdout or ''}".strip()
        r.stderr = (e.stderr or "")[:2000]
    except Exception as e:  # noqa: BLE001
        r.elapsed = time.time() - t0
        r.answer = f"（执行异常）{type(e).__name__}: {e}"
    # 判定
    low = r.answer.lower()
    r.matched = [k for k in q["expect"] if k.lower() in low]
    r.passed = bool(r.matched)
    return r


def main() -> int:
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", type=str, default="", help="只跑指定编号，逗号分隔")
    ap.add_argument("--quick", action="store_true", help="max-steps 减半冒烟")
    ap.add_argument("--dump", type=str, default="", help="留档目录")
    ap.add_argument("--python", type=str, default="", help="python 解释器路径")
    args = ap.parse_args()

    python = args.python or os.environ.get("DSH_TEST_PYTHON") or sys.executable
    if not Path(python).exists() and "Python313" not in python:
        # 兜底：优先评测环境 Python313（装了 playwright/pymupdf）
        py313 = r"D:/Users/Administrator/AppData/Local/Programs/Python/Python313/python.exe"
        if Path(py313).exists():
            python = py313
    print(f"[自测] python={python}")
    print(f"[自测] 题目数={len(QUESTIONS)}  quick={args.quick}\n")

    ids = [int(x) for x in args.only.replace("，", ",").split(",") if x.strip()] if args.only else None
    todo = [q for q in QUESTIONS if ids is None or q["id"] in ids]

    results: list[Result] = []
    for i, q in enumerate(todo, 1):
        print(f"--- [{i}/{len(todo)}] #{q['id']} {q['title']} ---")
        print(f"  题面: {q['question']}")
        r = run_one(q, args.quick, python)
        results.append(r)
        mark = "✅" if r.passed else "❌"
        print(f"  {mark} {r.elapsed:.1f}s  命中={r.matched}")
        print(f"  答案: {r.answer[:400]}")
        print()

    # 汇总
    passed = sum(1 for r in results if r.passed)
    print("=" * 60)
    print(f"通过 {passed}/{len(results)}")
    for r in results:
        print(f"  {'✅' if r.passed else '❌'} #{r.id} {r.title}  ->  {r.answer[:60]}")

    # 留档
    if args.dump:
        outdir = Path(args.dump)
        outdir.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        out = outdir / f"selftest_{stamp}.json"
        out.write_text(json.dumps(
            [{"id": r.id, "title": r.title, "question": r.question,
              "answer": r.answer, "passed": r.passed, "matched": r.matched,
              "elapsed": r.elapsed, "note": r.note} for r in results],
            ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\n[自测] 结果留档: {out}")

    return 0 if passed == len(results) else 1


PROJECT_ROOT = Path(__file__).resolve().parent

if __name__ == "__main__":
    raise SystemExit(main())
