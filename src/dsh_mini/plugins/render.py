"""网页渲染 + 读图兜底：把「静态 HTML 拿不到正文」的页面渲染成图，交给视觉模型读。

这是「冷门事实答案只在动态页面 / 扫描 PDF 里」这条缺口的最后一公里：

1. 很多站（问答社区主页、数据面板、Spa 单页应用）正文靠 JS 异步渲染，
   服务器返回的静态 HTML 几乎没有文字，``web_fetch`` 会判成「空壳页」；
2. 这类页面用无头浏览器真正执行 JS 后，正文会出现在渲染结果里；
3. 渲染后要么直接抽渲染后的 DOM 文本，要么截图交给视觉模型读。

依赖 Playwright；渲染引擎优先复用本机已装的 Microsoft Edge（Chromium 内核），
没有 Edge 再退回 Playwright 自带的 Chromium。两者都没有时本模块的函数返回
「不可用」信号，调用方走原有降级，绝不因渲染能力缺失而崩。

读图函数（``vision``）由调用方注入：评测路径注入「平台模型的视觉调用」，
交互 / 测试路径不注入即禁用读图，只做 DOM 文本抽取。
"""

from __future__ import annotations

import base64
import os
from typing import Callable

__all__ = [
    "RenderResult",
    "render_page",
    "render_page_text",
    "render_to_image",
    "set_vision",
    "vision_available",
]

#: 读图函数：输入 PNG 字节，输出纯文本描述；由调用方（headless 评测路径）注入。
#: 模块级可变状态：web_fetch 工具在「运行时」读取，而非插件加载时固定。
_vision: Callable[[bytes], str] | None = None


def set_vision(fn: Callable[[bytes], str] | None) -> None:
    """注入 / 移除视觉读图函数（评测路径把平台模型的读图能力接进来）。"""
    global _vision
    _vision = fn


def vision_available() -> bool:
    """当前是否可用「渲染截图 → 视觉读图」这条完整链路。"""
    return _vision is not None


#: 渲染超时（秒）：动态页最多等这么久，超时就当渲染失败。
RENDER_TIMEOUT_MS = 15000
#: 等待「网络空闲」最多多久：很多页图片/接口加载慢，等一会正文才齐。
NETWORK_IDLE_MS = 2500


class RenderResult:
    """一次渲染的结果：DOM 文本与截图（截图失败时为 None）。"""

    def __init__(self, text: str = "", image_png: bytes | None = None, ok: bool = True, hint: str = "") -> None:
        self.text = text
        self.image_png = image_png
        self.ok = ok
        self.hint = hint

    @property
    def image_data_url(self) -> str:
        """截图转 ``data:image/png;base64,…``，供 OpenAI 兼容视觉接口直接使用。"""
        if not self.image_png:
            return ""
        return f"data:image/png;base64,{base64.b64encode(self.image_png).decode('ascii')}"


def _launch_browser():
    """启动无头浏览器：优先本机 Edge，退回 Playwright 自带 Chromium。"""
    from playwright.sync_api import sync_playwright

    # 复用本机 Edge 可省掉几百 MB 的 Chromium 下载；找不到 Edge 就退回内置。
    launch_opts = {"headless": True}
    channel = None
    if os.name == "nt":
        edge_paths = (
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        )
        if any(os.path.exists(p) for p in edge_paths):
            channel = "msedge"
    if channel:
        launch_opts["channel"] = channel
    p = sync_playwright().start()
    browser = p.chromium.launch(**launch_opts)
    return p, browser


def render_page(url: str, wait_ms: int = NETWORK_IDLE_MS) -> RenderResult:
    """用无头浏览器渲染一个页面，返回渲染后的 DOM 文本与截图。

    渲染失败（没装 Playwright / 浏览器起不来 / 页面超时）返回 ``ok=False``，
    由调用方降级；绝不抛异常到上层。
    """
    try:
        from playwright.sync_api import TimeoutError as PWTimeoutError
    except ImportError:  # pragma: no cover - 环境里没装 playwright
        return RenderResult(ok=False, hint="未安装 Playwright，无法渲染动态页面")
    try:
        p, browser = _launch_browser()
    except Exception as exc:  # noqa: BLE001 - 浏览器起不来（缺 Edge/Chromium）
        return RenderResult(ok=False, hint=f"无头浏览器启动失败（{type(exc).__name__}）")

    try:
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        try:
            page.goto(url, timeout=RENDER_TIMEOUT_MS, wait_until="domcontentloaded")
            if wait_ms > 0:
                try:
                    page.wait_for_load_state("networkidle", timeout=wait_ms)
                except PWTimeoutError:
                    pass  # 网络一直不空闲也继续，拿当前 DOM
        except PWTimeoutError:
            # 页面本身加载超时：仍尝试拿已渲染的部分，不直接判失败
            pass
        try:
            text = page.inner_text("body") or ""
        except Exception:  # noqa: BLE001
            text = ""
        try:
            image_png = page.screenshot(full_page=False, type="png")
        except Exception:  # noqa: BLE001 - 截图失败不影响 DOM 文本
            image_png = None
        return RenderResult(text=text, image_png=image_png, ok=True)
    except Exception as exc:  # noqa: BLE001
        return RenderResult(ok=False, hint=f"渲染失败（{type(exc).__name__}: {exc}）")
    finally:
        try:
            browser.close()
        except Exception:  # noqa: BLE001
            pass
        try:
            p.stop()
        except Exception:  # noqa: BLE001
            pass


def render_page_text(url: str) -> RenderResult:
    """渲染页面并只取 DOM 文本（不需要视觉读图时的轻量路径）。"""
    return render_page(url)


def render_to_image(url: str) -> RenderResult:
    """渲染页面并截图（交给视觉模型读图的路径）。"""
    return render_page(url)
