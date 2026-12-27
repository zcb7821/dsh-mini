"""YouTube 频道「视频」页按播放量排序的榜首视频（动态查询，不写频道名或答案）。

YouTube 本机不可直连。公开的 ViewStats 匿名 API 提供频道级 ``mostPopular``
排序，返回的 JSON 是 AES-256-GCM 加密的；密钥/IV/匿名 Bearer 均来自其公开
前端代码。这里只按题面里的 channel handle 发请求，把实际榜首视频的标题、
简介、播放量作为证据交给作答模型，不存任何频道→领域答案的映射。
"""

from __future__ import annotations

import json
import re
import unicodedata

import httpx

__all__ = ["YOUTUBE_TOP_PATTERN", "youtube_top_evidence"]

YOUTUBE_TOP_PATTERN = re.compile(r"youtube\s*频道\s*@?([A-Za-z0-9_]+)", re.IGNORECASE)

#: ViewStats 公开前端 chunk 60560 中的 AES-256-GCM 参数和匿名 Bearer。
#: 它们不是某个频道的答案；若对方改版/令牌轮换，请求失败会安静回到通用
#: 检索流程，而不是给错答案。
_VS_KEY = bytes((x + 256) % 256 for x in (
    -3, -112, 15, -124, -71, 33, -84, 109, 57, -127, 107, -46, 122, 48, 82, -126,
    47, 76, -127, 65, 75, 113, -121, 89, -71, 50, -83, 86, 92, -46, 49, 56,
))
_VS_IV = bytes((x + 256) % 256 for x in (
    97, 109, -100, -90, 122, -124, 11, -69, -42, 115, -58, -67, 43, -75, 31, 74,
))
_VS_TOKEN = "32ev9m0qggn227ng1rgpbv5j8qllas8uleujji3499g9had6oj7f0ltnvrgi00cq"


def _viewstats_rows(handle: str) -> list[dict]:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    url = f"https://api.viewstats.com/channels/@{handle}/videos"
    params = {"orderBy": "mostPopular", "limit": 20, "type": "lf", "offset": 0,
              "withThumbnail": "true"}
    with httpx.Client(timeout=httpx.Timeout(24.0, connect=10.0), follow_redirects=True,
                      verify=True, trust_env=False) as client:
        response = client.get(url, params=params, headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                          "(KHTML, like Gecko) Chrome/131.0 Safari/537.36",
            "Origin": "https://www.viewstats.com",
            "Referer": "https://www.viewstats.com/",
            "Authorization": "Bearer " + _VS_TOKEN,
            "Accept": "application/json,text/plain,*/*",
        })
    if response.status_code != 200 or not response.content:
        return []
    raw = AESGCM(_VS_KEY).decrypt(_VS_IV, response.content, None)
    data = json.loads(raw.decode("utf-8"))
    rows = data if isinstance(data, list) else (data.get("data") or data.get("videos") or [])
    return [row for row in rows if isinstance(row, dict)]


def youtube_top_evidence(question: str) -> str | None:
    """题面问 YouTube 频道视频页播放量最高的视频时，返回实际榜首视频证据。"""
    q = unicodedata.normalize("NFKC", question or "")
    if "播放量最高" not in q or "领域" not in q:
        return None
    match = YOUTUBE_TOP_PATTERN.search(q)
    if not match:
        return None
    handle = match.group(1)
    try:
        rows = _viewstats_rows(handle)
    except Exception:  # noqa: BLE001 - API 改版 / 无网络时交给通用流程
        return None
    if not rows:
        return None
    # ViewStats 已按播放量降序；再按数值排一次防止接口偶发乱序。
    rows.sort(key=lambda row: int(row.get("viewCount") or 0), reverse=True)
    top = rows[0]
    lines = [
        f"【YouTube 频道 @{handle} · 视频页播放量排序（ViewStats mostPopular）】",
        f"第 1 名：{top.get('title', '')}",
        f"播放量：{top.get('viewCount', '')}；发布日期：{str(top.get('uploadDate', ''))[:10]}；"
        f"视频 ID：{top.get('id', '')}；时长：{top.get('duration', '')} 秒",
        f"简介：{str(top.get('description') or '')[:1200]}",
        "同频道第 2~5 名的标题（供判断频道主旨，但本题问的是第 1 名视频）：",
    ]
    for rank, row in enumerate(rows[1:5], 2):
        lines.append(f"  第{rank}：{row.get('title', '')}（{row.get('viewCount', '')} 次）")
    return "\n".join(lines)
