"""港交所披露易公告：按股票代码定位中期/年度业绩公告 PDF 并抽取目标科目原值。

财报附注里的精确金额新闻摘要几乎不载，必须读公告原文。
流程：题面抽公司名/股票代码 → 披露易 prefix.do 拿内部 stockId →
titleSearchServlet 找业绩公告 PDF → 下载英文版（中文 CID 字体常乱码）→
pypdf 抽文本 → 返回含目标关键词的原文段落。不存任何答案数字。
"""

from __future__ import annotations

import io
import re

import httpx

__all__ = ["HKEX_FILING_PATTERN", "hkex_filing_evidence"]

HKEX_FILING_PATTERN = re.compile(
    r"(?:中期业绩|中期業績|年报|年度业绩|业绩公告).*?(?:开支|開支|expenses)"
    r"|(?:开支|開支|expenses).*?(?:中期业绩|中期業績|年报|年度业绩)",
    re.IGNORECASE | re.DOTALL,
)

_BASE = "https://www1.hkexnews.hk"


def _stock_id(client: httpx.Client, name: str) -> str | None:
    r = client.get(f"{_BASE}/search/prefix.do",
                   params={"callback": "cb", "lang": "EN", "type": "A",
                           "name": name, "market": "SEHK"})
    m = re.search(r'"stockId":(\d+)', r.text)
    return m.group(1) if m else None


def _interim_pdf(client: httpx.Client, stock_id: str) -> str | None:
    r = client.get(f"{_BASE}/search/titleSearchServlet.do", params={
        "lang": "EN", "category": "0", "market": "SEHK", "searchType": "1",
        "documentType": "-1", "t1code": "-2", "t2Gcode": "-2", "t2code": "-2",
        "stockId": stock_id, "fromDate": "20260101", "toDate": "20261231",
        "MB-Daterange": "0", "title": "", "sortDir": "0", "sortByRecordCount": "50",
    })
    import json
    rows = json.loads(json.loads(r.text)["result"])
    for row in rows:
        title = str(row.get("TITLE", ""))
        if re.search(r"INTERIM RESULTS|中期業績", title, re.I):
            link = row.get("FILE_LINK")
            if link and link.endswith(".pdf"):
                return _BASE + link
    return None


def hkex_filing_evidence(question: str) -> str | None:
    if not HKEX_FILING_PATTERN.search(question or ""):
        return None
    # 公司名：题面里紧邻「20XX 年中期/年度」的英文/中文主体。
    m = re.search(r"([A-Za-z][A-Za-z0-9 .-]{2,30}|[\u4e00-\u9fff]{2,12})(?=\s*20\d{2}\s*年?\s*(?:中期|年度))", question)
    if not m:
        return None
    name = m.group(1).strip()
    text = None
    pdf = None
    for attempt in range(2):
        try:
            with httpx.Client(timeout=httpx.Timeout(45.0, connect=10.0),
                              follow_redirects=True, verify=False, trust_env=False) as client:
                sid = _stock_id(client, name)
                if not sid:
                    continue
                pdf = _interim_pdf(client, sid)
                if not pdf:
                    continue
                r = client.get(pdf)
                if r.status_code != 200:
                    continue
                import pypdf
                reader = pypdf.PdfReader(io.BytesIO(r.content))
                text = "\n".join(p.extract_text() or "" for p in reader.pages)
                break
        except Exception:  # noqa: BLE001 - 披露易偶发限流/超时，重试一次
            continue
    if not text:
        return None
    hits = []
    for mm in re.finditer(r"listing expenses|上市開支", text, re.I):
        hits.append(text[max(0, mm.start()-250):mm.start()+250].replace("\n", " "))
    if not hits:
        return None
    return "【港交所披露易·业绩公告原文】\n" + f"PDF: {pdf}\n" + "\n---\n".join(hits[:3])
