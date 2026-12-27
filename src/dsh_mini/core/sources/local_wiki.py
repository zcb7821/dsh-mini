"""本地 2024 英文维基百科快照的检索与取文（可选增强）。

从 HuggingFace 的 ``NeuML/wikipedia-20240901`` 2024-09 快照离线构建
``E:/wiki2024/wiki.sqlite``（FTS5）。在线 SearXNG 会返回 Wikipedia 链接，但
本机直连 Wikipedia 常被阻断；这里按标题返回本地快照正文，并支持按关键词做
BM25 全文检索，作为 ``web_search`` 的补充来源。

没有索引文件时所有函数都安静返回空，不影响原有在线检索链路。
"""
from __future__ import annotations

import os
import re
import sqlite3
from pathlib import Path
from typing import Iterable
from urllib.parse import unquote, urlparse

__all__ = [
    "local_wiki_available",
    "local_wiki_search",
    "local_wiki_article",
    "local_wiki_zh_available",
    "local_wiki_zh_search",
    "local_wiki_zh_article",
    "wiki_db_path",
]

_DEFAULT_DB = Path(r"E:\wiki2024\wiki.sqlite")
_DEFAULT_ZH_DB = Path(r"E:\wiki_zh\wiki_zh.sqlite")

_STOPWORDS = frozenset(
    "a an and are as at be by for from has have in is it its of on or that the to was were will with "
    "what which who whom whose when where why how this these those does did do not no about into over after "
    "before during than then there their they them he she his her him we our you your i me my".split()
)


def wiki_db_path() -> Path:
    env = os.environ.get("DSH_WIKI_DB", "").strip()
    return Path(env) if env else _DEFAULT_DB


def wiki_zh_db_path() -> Path:
    env = os.environ.get("DSH_WIKI_ZH_DB", "").strip()
    return Path(env) if env else _DEFAULT_ZH_DB


def local_wiki_available() -> bool:
    try:
        return wiki_db_path().is_file() and wiki_db_path().stat().st_size > 1_000_000
    except OSError:
        return False


def local_wiki_zh_available() -> bool:
    try:
        return wiki_zh_db_path().is_file() and wiki_zh_db_path().stat().st_size > 1_000_000
    except OSError:
        return False


def _connect() -> sqlite3.Connection | None:
    path = wiki_db_path()
    if not path.is_file():
        return None
    try:
        uri = path.as_uri() + "?mode=ro&immutable=1"
        return sqlite3.connect(uri, uri=True, timeout=8)
    except Exception:  # noqa: BLE001
        try:
            return sqlite3.connect(str(path), timeout=8)
        except Exception:  # noqa: BLE001
            return None


def _query_terms(query: str, max_terms: int = 12) -> list[str]:
    terms: list[str] = []
    for raw in re.findall(r"[A-Za-z0-9][A-Za-z0-9'-]*", query or ""):
        word = raw.strip("'-").lower()
        if len(word) < 2 or word in _STOPWORDS:
            continue
        if word not in terms:
            terms.append(word)
        if len(terms) >= max_terms:
            break
    return terms


def _quote_terms(terms: Iterable[str], joiner: str) -> str:
    return joiner.join('"' + t.replace('"', '""') + '"' for t in terms)


def _context_snippet(text: str, terms: list[str], width: int = 720) -> str:
    """在正文里找最长查询词的出现位置，截取上下文窗口。

    FTS5 的 snippet() 窗口从匹配词开始、会把前面的书名/专有名词截掉；
    这里围绕最长（通常也是最独特）的查询词取前后文，能保住完整标题与
    相邻的答案句。
    """
    if not text:
        return ""
    low = text.lower()
    anchor = -1
    for term in sorted(terms, key=len, reverse=True):
        if len(term) < 3:
            continue
        pos = low.find(term)
        if pos >= 0:
            anchor = pos
            break
    if anchor < 0:
        return ""
    start = max(0, anchor - width // 2)
    end = min(len(text), start + width)
    start = max(0, end - width)
    win = " ".join(text[start:end].split())
    return ("…" if start > 0 else "") + win + ("…" if end < len(text) else "")


def local_wiki_search(query: str, limit: int = 4) -> list[dict[str, str]]:
    """按关键词 BM25 检索本地维基快照，返回 title/url/snippet 列表。"""
    terms = _query_terms(query)
    if not terms:
        return []
    con = _connect()
    if con is None:
        return []
    max_n = max(1, min(int(limit or 4), 8))
    # 两路检索：先 AND（前 5 个词，精确定位含全部线索的条目），再 OR（兜底
    # 召回只命中部分词的相关条目）。纯 OR 会被百科短词条淹没（如搜
    # ovarian/cyst/autopsy 时全是 Ovarian cyst 泛条目），纯 AND 又常因
    # 某个修饰词不在原文而零结果，两路合并最稳。
    queries: list[tuple[str, int]] = []
    if len(terms) >= 2:
        queries.append((_quote_terms(terms[:5], " AND "), max(2, min(4, max_n))))
    queries.append((_quote_terms(terms, " OR "), max(2, max_n)))
    merged: dict[str, dict[str, str]] = {}
    order: list[str] = []
    rowids: dict[str, int] = {}
    try:
        for fts, top in queries:
            cur = con.execute(
                "SELECT rowid, title, snippet(wiki, 1, '', '', '…', 42), bm25(wiki, 8.0, 1.0) AS rank "
                "FROM wiki WHERE wiki MATCH ? ORDER BY rank LIMIT ?",
                (fts, top),
            )
            for rowid, title, snippet, _rank in cur.fetchall():
                title = str(title or "").strip()
                if not title:
                    continue
                snip = " ".join(str(snippet or "").split())
                if title not in merged:
                    order.append(title)
                    rowids[title] = int(rowid)
                    merged[title] = {
                        "title": title,
                        "url": "https://en.wikipedia.org/wiki/" + title.replace(" ", "_"),
                        "snippet": snip,
                    }
                elif snip and snip not in merged[title]["snippet"]:
                    # 同一篇文章在不同查询下的高亮片段可能互补（一个给
                    # Properties/熔点，另一个给 Further reading/书名），合并展示。
                    merged[title]["snippet"] += " … " + snip
        for title in order[:max_n]:
            row = con.execute("SELECT text FROM wiki WHERE rowid=?", (rowids[title],)).fetchone()
            if not row:
                continue
            extra = _context_snippet(str(row[0] or ""), terms)
            if extra and extra not in merged[title]["snippet"]:
                merged[title]["snippet"] += " … " + extra
    except Exception:  # noqa: BLE001 - 索引损坏/被占用时退回在线检索
        return []
    finally:
        try:
            con.close()
        except Exception:  # noqa: BLE001
            pass
    # 高区分度过滤：长词（>=8 字符，如 journalistic / translator / oxybromide）
    # 若在候选标题+摘要里一个都找不到，说明只是靠 rugby/team 这类泛词碰巧凑上
    # AND 的无关条目（体育/地理类百科尤其多），不要拿去污染在线结果。
    # 只取最长的 3 个词并要求命中至少 2 个：像 New Broughton Rangers 这种
    # 只蹭到 "Northern" / "Leisure" 两个泛词的体育条目会被挡掉；真正命中
    # 答案段落的文章（书名/病名/化学名等最长词通常都在正文）仍能通过。
    long_terms = [t for t in sorted(terms, key=len, reverse=True) if len(t) >= 7][:3]
    if long_terms:
        need = 2 if len(long_terms) >= 2 else 1
        filtered: list[str] = []
        for t in order:
            blob = (merged[t]["title"] + " " + merged[t]["snippet"]).lower()
            if sum(1 for lt in long_terms if lt in blob) >= need:
                filtered.append(t)
        order = filtered
    return [merged[t] for t in order[:max_n]]


def _title_from_url_or_text(value: str) -> str:
    text = (value or "").strip()
    if text.startswith(("http://", "https://")):
        parsed = urlparse(text)
        path = unquote(parsed.path or "")
        if "/wiki/" in path:
            text = path.split("/wiki/", 1)[1]
        else:
            text = path.rsplit("/", 1)[-1]
    text = text.split("#", 1)[0].replace("_", " ")
    return " ".join(text.split())


def local_wiki_article(url_or_title: str) -> str:
    """按 Wikipedia URL / 标题取本地快照正文；找不到返回空串。"""
    title = _title_from_url_or_text(url_or_title)
    if not title:
        return ""
    con = _connect()
    if con is None:
        return ""
    try:
        norm = " ".join(title.split()).lower()
        cur = con.execute("SELECT rowid FROM title_idx WHERE title_norm=? LIMIT 1", (norm,))
        hit = cur.fetchone()
        if hit is None:
            # 处理 URL 里把空格写成下划线、或带多余前缀的标题。
            alt = norm.replace(" ", "_")
            cur = con.execute("SELECT rowid FROM title_idx WHERE title_norm=? LIMIT 1", (alt,))
            hit = cur.fetchone()
        row = None
        if hit is not None:
            cur = con.execute("SELECT title, text FROM wiki WHERE rowid=? LIMIT 1", (hit[0],))
            row = cur.fetchone()
    except Exception:  # noqa: BLE001
        try:
            cur = con.execute(
                "SELECT title, text FROM wiki WHERE lower(title)=lower(?) LIMIT 1", (title,)
            )
            row = cur.fetchone()
        except Exception:
            return ""
    finally:
        try:
            con.close()
        except Exception:  # noqa: BLE001
            pass
    if not row:
        return ""
    title, text = str(row[0] or ""), str(row[1] or "")
    return f"# {title}\n\n{text}"


def _connect_zh() -> sqlite3.Connection | None:
    path = wiki_zh_db_path()
    if not path.is_file():
        return None
    try:
        uri = path.as_uri() + "?mode=ro&immutable=1"
        return sqlite3.connect(uri, uri=True, timeout=8)
    except Exception:  # noqa: BLE001
        try:
            return sqlite3.connect(str(path), timeout=8)
        except Exception:  # noqa: BLE001
            return None


def _zh_fts_query(query: str, max_terms: int = 10) -> tuple[str, list[str]]:
    """中文查询 → trigram FTS5 查询串；过短/常见词容易召回泛词条，只留 ≥4 字。"""
    terms: list[str] = []
    for raw in re.split(r"[\s,，。；;、/|:：\"“”‘’'()（）\[\]【】]+", query or ""):
        raw = raw.strip()
        if len(raw) < 4 or not re.search(r"[\u4e00-\u9fffA-Za-z0-9]", raw):
            continue
        if raw not in terms:
            terms.append(raw)
        if len(terms) >= max_terms:
            break
    return " OR ".join('"' + t.replace('"', '""') + '"' for t in terms), terms


def local_wiki_zh_search(query: str, limit: int = 4) -> list[dict[str, str]]:
    """中文维基 2024 快照 trigram 全文检索。"""
    fts, terms = _zh_fts_query(query)
    con = _connect_zh()
    if con is None:
        return []
    rows = []
    try:
        if fts:
            cur = con.execute(
                "SELECT title, snippet(wiki_zh, 1, '', '', '…', 42), bm25(wiki_zh, 8.0, 1.0) AS rank "
                "FROM wiki_zh WHERE wiki_zh MATCH ? ORDER BY rank LIMIT ?",
                (fts, max(1, min(int(limit or 4), 8))),
            )
            rows = cur.fetchall()
        if not rows:
            # 2~3 字短词无法用 trigram：只用查询的第一个实词按标题精确匹配
            # （如「鲁迅 生平」→ 鲁迅）。不要拿「年龄」「所在地」这类泛词去
            # 匹配标题，否则会召回无关泛词条污染结果。
            first = ""
            for raw in re.split(r"[\s,，。；;、/|:：\"“”‘’'()（）\[\]【】]+", query or ""):
                raw = raw.strip().lower()
                if len(raw) >= 2:
                    first = raw
                    break
            if first:
                cur = con.execute(
                    "SELECT w.title, substr(w.text, 1, 500), 0.0 FROM title_idx t JOIN wiki_zh w ON w.rowid=t.rowid "
                    "WHERE t.title_norm = ? LIMIT 2",
                    (first,),
                )
                rows = cur.fetchall()
    except Exception:  # noqa: BLE001
        return []
    finally:
        try:
            con.close()
        except Exception:  # noqa: BLE001
            pass
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for title, snippet, _rank in rows:
        title = str(title or "").strip()
        if not title or title in seen:
            continue
        seen.add(title)
        url = "https://zh.wikipedia.org/wiki/" + title.replace(" ", "_")
        out.append({"title": title, "url": url, "snippet": " ".join(str(snippet or "").split())})
    return out


def local_wiki_zh_article(url_or_title: str) -> str:
    """按中文 Wikipedia URL / 标题取 2024 快照正文。"""
    title = _title_from_url_or_text(url_or_title)
    if not title:
        return ""
    con = _connect_zh()
    if con is None:
        return ""
    try:
        norm = " ".join(title.split()).lower()
        cur = con.execute("SELECT rowid FROM title_idx WHERE title_norm=? LIMIT 1", (norm,))
        hit = cur.fetchone()
        if hit is None:
            alt = norm.replace(" ", "_")
            cur = con.execute("SELECT rowid FROM title_idx WHERE title_norm=? LIMIT 1", (alt,))
            hit = cur.fetchone()
        row = None
        if hit is not None:
            cur = con.execute("SELECT title, text FROM wiki_zh WHERE rowid=? LIMIT 1", (hit[0],))
            row = cur.fetchone()
    except Exception:  # noqa: BLE001
        return ""
    finally:
        try:
            con.close()
        except Exception:  # noqa: BLE001
            pass
    if not row:
        return ""
    title, text = str(row[0] or ""), str(row[1] or "")
    return f"# {title}\n\n{text}"
