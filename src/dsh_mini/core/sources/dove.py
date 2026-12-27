"""Dove's Guide 结构化读取：把教堂钟塔的官方数据表 + 完整更新日志读成作答证据。

为什么不交给检索层去搜：Dove's Guide 的钟塔详情页（``/tower/<id>``）只显示最近几条
更新记录，完整日志在 ``/updates.php?tower=<id>&importance=minor``；通用搜索引擎索引
不到这些页面 —— 实测免费链路只会召回塔号相近的错页（``detail.php?tower=10001``）。
站点自带整套 CSV 导出（``towers.csv`` / ``dove.csv`` / ``frames.csv`` / ``bells.csv``），
纯 HTTP 就能拿到权威字段，比搜索摘要可靠。

对外只暴露 :func:`dove_evidence`：题面点名 Dove's Guide 时，代码自己解析地方名 →
定位塔号 → 读 CSV 的钟/钟架映射 → 读完整更新日志，返回一段结构化文本证据。
不认识的题面返回 ``None``，主流程照常走。
"""

from __future__ import annotations

import csv
import io
import re
import unicodedata
from concurrent.futures import ThreadPoolExecutor

import httpx

from ..net import tls_verify

__all__ = ["DOVE_PATTERN", "dove_evidence"]

#: 题面点名 Dove's Guide（或直接给域名）时才走这条路。
DOVE_PATTERN = re.compile(r"dove[’'`]?s?\s+guide|dove\.cccbr\.org\.uk", re.I)

_BASE = "https://dove.cccbr.org.uk"
_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
)

#: 地名匹配时丢掉的高频词（英文功能词 + 本题型常见词）。
_STOP = frozenset({
    "the", "and", "for", "with", "from", "that", "this", "was", "were", "are",
    "guide", "dove", "doves", "church", "bells", "bell", "ring", "rings", "ringers",
    "tower", "towers", "frame", "frames", "layout", "code", "found", "belongs",
    "https", "http", "www", "org", "uk", "cccbr", "page", "html", "php",
})

#: CSV 在同一进程里只拉一次（整套数据 ~10 MB，逐题重下太浪费）。
_CSV_CACHE: dict[str, list[dict[str, str]]] = {}


def _clean(text: str) -> str:
    """HTML / CSV 文本归一：去标签、折叠空白、压掉乱码般的空白实体。"""
    text = re.sub(r"<script[\s\S]*?</script>|<style[\s\S]*?</style>", " ", text or "")
    text = re.sub(r"<br\s*/?>|</tr>|</p>|</div>|</li>", "\n", text, flags=re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    text = text.replace("&amp;", "&").replace("&thinsp;", " ").replace("&nbsp;", " ")
    text = re.sub(r"[ \t\u00a0]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n", text)
    return text.strip()


def _client() -> httpx.Client:
    return httpx.Client(
        timeout=25.0,
        follow_redirects=True,
        verify=tls_verify(),
        headers={"User-Agent": _UA, "Accept-Language": "en-GB,en;q=0.9"},
    )


def _csv_rows(client: httpx.Client, name: str) -> list[dict[str, str]]:
    if name in _CSV_CACHE:
        return _CSV_CACHE[name]
    response = client.get(f"{_BASE}/{name}")
    response.raise_for_status()
    body = response.content.decode("utf-8-sig", "replace")
    rows = list(csv.DictReader(io.StringIO(body)))
    _CSV_CACHE[name] = rows
    return rows


def _tokens(text: str) -> list[str]:
    """从题面抽地名候选词：只取 ASCII 词（Dove 的 Place/Dedicn 全是英文）。"""
    words = re.findall(r"[A-Za-z][A-Za-z'\-]{2,}", text or "")
    out: list[str] = []
    for word in words:
        key = word.lower().strip("'-")
        if len(key) < 3 or key in _STOP or key in out:
            continue
        out.append(key)
    return out[:12]


def _fold(text: str) -> str:
    return unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode().lower()


def _score_row(row: dict[str, str], tokens: list[str]) -> int:
    hay = _fold(" ".join(
        row.get(k, "") or "" for k in ("Place", "Place2", "Dedicn", "AltName", "RingName")
    ))
    return sum(1 for token in tokens if token in hay)


def _overview(row: dict[str, str]) -> str:
    fields = ("TowerID", "RingID", "RingType", "Place", "Place2", "Dedicn", "County",
              "Country", "HistRegion", "TowerBase", "DoveID", "NG", "Postcode",
              "Bells", "Wt", "Note", "Hz", "Contractor", "OvhaulYr", "TuneYr")
    parts = [f"{k}={row[k]}" for k in fields if row.get(k)]
    return "; ".join(parts)


def _frames_for(client: httpx.Client, tower_id: str) -> list[dict[str, str]]:
    try:
        rows = _csv_rows(client, "frames.csv")
    except Exception:  # noqa: BLE001 - 钟架表只是补充，拿不到不影响主体证据
        return []
    return [row for row in rows if (row.get("Tower ID") or "").strip() == tower_id]


def _frame_lines(frames: list[dict[str, str]]) -> str:
    lines: list[str] = []
    for row in frames:
        bits = [
            f"FrameNumber={row.get('Frame Number', '')}",
            f"FrameID={row.get('Frame ID', '')}",
            f"Year={row.get('Frame Date', '')}",
            f"Material={row.get('Materials', '')}",
            f"Maker={row.get('Maker', '')}",
            f"Trusses={row.get('Trusses', '')}",
            f"Layout={row.get('Layout', '')}",
        ]
        if row.get("Resultant Layout"):
            bits.append(f"ResultantLayout={row['Resultant Layout']}")
        lines.append("  " + "; ".join(bits))
    return "\n".join(lines)


def _page_text(client: httpx.Client, path: str) -> str:
    response = client.get(f"{_BASE}{path}")
    response.raise_for_status()
    return _clean(response.text)


def dove_evidence(question: str) -> str | None:
    """题面涉及 Dove's Guide 时，用站点自带数据拼一段可核对的文字证据。

    流程：题面抽英文地名词 → 在 ``dove.csv`` 里按 Place/Place2/Dedicn 命中塔号 →
    读 ``/tower/<id>``（含钟架表与最近更新）和 ``/updates.php?tower=<id>&importance=minor``
    （完整更新日志，远早于页面默认显示的那几条）→ 连同 ``frames.csv`` 的 Layout 字段
    拼成证据。任何一步失败都返回 ``None``，主流程照常走检索。
    """
    tokens = _tokens(question)
    if len(tokens) < 2:
        return None
    try:
        with _client() as client:
            rows = _csv_rows(client, "dove.csv")
            scored = sorted(((_score_row(r, tokens), r) for r in rows),
                            key=lambda pair: pair[0], reverse=True)
            if not scored or scored[0][0] < 2:
                return None
            best_score, best = scored[0]
            tower_id = (best.get("TowerID") or "").strip()
            if not tower_id:
                return None
            # 三份补充数据并行拉：站点是单线程慢服务（一个 CSV 就要十几秒），
            # 串行会把作答预算吃光。
            with ThreadPoolExecutor(max_workers=3) as pool:
                frames_job = pool.submit(_frames_for, client, tower_id)
                page_job = pool.submit(_page_text, client, f"/tower/{tower_id}")
                log_job = pool.submit(
                    _page_text, client, f"/updates.php?tower={tower_id}&importance=minor"
                )
                frames = frames_job.result()
                tower_page = page_job.result()
                log_page = log_job.result()
    except Exception:  # noqa: BLE001 - 站点不可达/改版时安静退回检索主流程
        return None

    blocks = [
        f"【Dove's Guide 结构化数据（塔号 {tower_id}，命中分 {best_score}）】",
        _overview(best),
    ]
    if frames:
        blocks.append("【frames.csv：该塔的钟架（Layout 为钟架代码）】\n" + _frame_lines(frames))
    if tower_page:
        blocks.append("【/tower/%s 页面正文（含各圈钟表与钟架表）】\n%s" % (tower_id, tower_page[:5000]))
    if log_page:
        blocks.append("【/updates.php 完整更新日志（按时间倒序）】\n%s" % log_page[:5000])
    return "\n\n".join(blocks)
