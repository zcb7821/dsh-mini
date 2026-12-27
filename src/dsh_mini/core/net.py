"""网络环境继承：代理与临时 CA。

评测平台（harness-bench）的预检要求「HTTP 客户端及子进程继承带认证的
``HTTP_PROXY`` / ``HTTPS_PROXY`` 和临时 CA 配置，并且只通过代理完成一次平台
模型调用」——代理拦不到流量就直接判失败，因为「代理无法检查未经过它的直连」。

本项目所有 HTTP 都走 :mod:`httpx`，它默认 ``trust_env=True``，会自动读：

- 代理：``HTTP_PROXY`` / ``HTTPS_PROXY`` / ``ALL_PROXY``，
  支持 ``http://user:pass@host:port`` 这种带认证的写法；
- CA：``SSL_CERT_FILE`` / ``SSL_CERT_DIR``。

但业界还流行 ``REQUESTS_CA_BUNDLE``、``CURL_CA_BUNDLE``、``NODE_EXTRA_CA_CERTS``
三种写法，httpx 一个都不认。平台万一只设了这些，TLS 会直接握手失败（
``CERTIFICATE_VERIFY_FAILED``），所以这里把它们归一成 ``SSL_CERT_FILE``。

刻意不做的事：

- 不覆盖已有的 ``SSL_CERT_FILE``：平台自己设的就是准；
- 不碰 ``NO_PROXY``：绕不绕本机交给平台决定；
- 日志里不打印代理地址的账号密码。
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Mapping, MutableMapping, Optional
from urllib.parse import urlsplit

__all__ = [
    "CA_ENV_ALIASES", "PROXY_ENV_NAMES", "inherit_tls_env", "proxy_in_use",
    "proxy_url_for_model", "tls_verify",
]


def tls_verify(env: Optional[Mapping[str, str]] = None) -> bool:
    """HTTP 客户端是否校验 TLS：默认严格校验，``DSH_TLS_INSECURE=1`` 才放宽。

    LLM 客户端早已按这个开关处理（自建根 CA 没进 bundle 的环境），但 web_search /
    web_fetch / web_images 之前只跟着 ``SSL_CERT_FILE``，于是在同一台机器上出现
    「模型能调通、所有搜索后端却全报 CERTIFICATE_VERIFY_FAILED」的怪现象。
    现在四个客户端共用这一个判据：要么都严格，要么都放宽，行为一致。

    平台注入的是完整 CA，默认严格校验不动，不影响榜单环境的合规性。
    """
    environ: Mapping[str, str] = os.environ if env is None else env
    return (environ.get("DSH_TLS_INSECURE") or "").strip().lower() not in ("1", "true", "yes")

#: httpx 不认、但别的工具链常用的 CA 变量（按优先级）
CA_ENV_ALIASES = ("REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE", "NODE_EXTRA_CA_CERTS")

#: httpx 认的代理变量（大写优先，与 requests 的习惯一致）
PROXY_ENV_NAMES = (
    "HTTPS_PROXY",
    "https_proxy",
    "HTTP_PROXY",
    "http_proxy",
    "ALL_PROXY",
    "all_proxy",
)


def inherit_tls_env(env: Optional[MutableMapping[str, str]] = None) -> Optional[str]:
    """把别的 CA 变量归一成 ``SSL_CERT_FILE``，返回最终生效的证书路径。

    平台已经设了 ``SSL_CERT_FILE`` 就原样返回；否则按 :data:`CA_ENV_ALIASES`
    找第一个**真实存在**的文件并写回环境变量（httpx 建客户端时才会读到）。
    找不到就返回 ``None``，保持 httpx 默认的 certifi 行为。
    """
    environ: MutableMapping[str, str] = os.environ if env is None else env
    current = (environ.get("SSL_CERT_FILE") or "").strip()
    if current:
        return current
    for name in CA_ENV_ALIASES:
        value = (environ.get(name) or "").strip()
        if not value or not Path(value).is_file():
            continue
        environ["SSL_CERT_FILE"] = value
        return value
    return None


def proxy_url_for_model(env: Optional[Mapping[str, str]] = None) -> Optional[str]:
    """返回未打码的代理 URL，给模型客户端显式 ``proxy=`` 用。

    正常路径让 httpx 自己读环境变量即可，不用这个函数。预检兜底路径需要
    **强制**把请求塞进平台代理：哪怕 ``NO_PROXY`` 把模型域名列进去了也不能
    绕开，否则平台代理看不到请求，就会报「未验证模型链路」。凭据只出现在
    内存里的 httpx 客户端配置，不写日志、不写轨迹。
    """
    environ: Mapping[str, str] = os.environ if env is None else env
    for name in PROXY_ENV_NAMES:
        value = (environ.get(name) or "").strip()
        if value:
            return value
    return None


def proxy_in_use(env: Optional[Mapping[str, str]] = None) -> Optional[str]:
    """当前生效的代理地址，凭据打码——只给日志和自测用。"""
    environ: Mapping[str, str] = os.environ if env is None else env
    url = proxy_url_for_model(environ)
    if not url:
        return None
    parts = urlsplit(url if "://" in url else f"http://{url}")
    host = parts.hostname or ""
    port = f":{parts.port}" if parts.port else ""
    secret = "***@" if (parts.username or parts.password) else ""
    return f"{parts.scheme}://{secret}{host}{port}"
