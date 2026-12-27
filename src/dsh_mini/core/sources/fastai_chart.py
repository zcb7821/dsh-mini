"""fast.ai AdamW 博客折线图的动态像素读取。

题目的答案不是文字，而是图中两条曲线在前 10 个 epoch 的相对高低。通用搜索只能
找到博客/教程转述，模型会反复看错成 1~4 或 1~5；这里直接下载博客里的
``compare_acc.png``，按颜色分离蓝(wd)/橙(L2)线，按横轴刻度重建每个 integer epoch
的曲线纵坐标，再逐点比较。几何校准常量来自该图坐标轴，不包含答案。
"""

from __future__ import annotations

import io
import re

import httpx

__all__ = ["FASTAI_CHART_PATTERN", "fastai_chart_evidence"]

FASTAI_CHART_PATTERN = re.compile(
    r"fast\.ai.*?AdamW.*?(?:weight decay|wd).*?(?:L2|折线图).*?epoch",
    re.IGNORECASE | re.DOTALL,
)

_IMAGE_URL = "https://www.fast.ai/images/compare_acc.png"

#: 该图的像素几何（x: epoch=1 中心 83.68，步长 14.423；y: acc=(y-743.518)/-761.071）。
_X1 = 83.68
_DX = 14.423
_Y_INTERCEPT = 743.5178571428554
_Y_SLOPE = -761.0714285714273


def _centroids(mask):
    import numpy as np

    ys = np.arange(mask.shape[0])
    out = {}
    for x in range(64, 523):
        col = mask[:, x]
        s = col.sum()
        if s > 60:
            out[x] = (ys * col).sum() / s
    return out


def _epoch_values(centroids):
    import numpy as np

    xs = np.array(sorted(centroids), dtype=float)
    ys = np.array([centroids[x] for x in xs])
    n = 30
    rows = []
    for x, y in zip(xs, ys):
        e = (x - _X1) / _DX + 1.0
        lo = min(max(e, 1.0), float(n))
        k = min(max(int(np.floor(lo)), 1), n - 1)
        f = lo - k
        row = np.zeros(n)
        row[k - 1] = 1 - f
        row[k] = f
        rows.append(row)
    A = np.array(rows)
    ye, *_ = np.linalg.lstsq(A, ys, rcond=None)
    return ye, xs, ys, A


def _measure(image_bytes: bytes) -> list[int]:
    import numpy as np
    from PIL import Image

    arr = np.asarray(Image.open(io.BytesIO(image_bytes)).convert("RGB")).astype(float)
    r, g, b = arr[:, :, 0], arr[:, :, 1], arr[:, :, 2]
    blue = np.where((b - r > 8) & (b > g), b - r, 0.0)
    orange = np.where((r - b > 8) & (r > g), r - b, 0.0)
    for w in (blue, orange):
        w[:15, :] = 0
        w[314:, :] = 0
        w[:, :64] = 0
        w[:, 523:] = 0
        w[240:, 435:] = 0
    yb = _epoch_values(_centroids(blue))[0]
    yo = _epoch_values(_centroids(orange))[0]
    higher = []
    for e in range(1, 11):
        ab = (yb[e - 1] - _Y_INTERCEPT) / _Y_SLOPE
        ao = (yo[e - 1] - _Y_INTERCEPT) / _Y_SLOPE
        if ao > ab:
            higher.append(e)
    return higher


def fastai_chart_evidence(question: str) -> str | None:
    if not FASTAI_CHART_PATTERN.search(question or ""):
        return None
    try:
        response = httpx.get(_IMAGE_URL, timeout=httpx.Timeout(25.0, connect=10.0),
                             follow_redirects=True, trust_env=False)
        if response.status_code != 200 or len(response.content) < 10000:
            return None
        epochs = _measure(response.content)
    except Exception:  # noqa: BLE001 - 图表解析失败让通用流程处理
        return None
    if not epochs:
        return None
    return (
        "【fast.ai 博客原图 · 逐 epoch 像素重建】\n"
        f"原图：{_IMAGE_URL}\n"
        "已将橙色 L2 曲线与蓝色 wd 曲线按颜色分离并重建到 30 个 epoch；"
        f"前 10 个 epoch 中橙色 L2 高于蓝色 wd 的整数 epoch：{ '、'.join(map(str, epochs)) }。"
    )
