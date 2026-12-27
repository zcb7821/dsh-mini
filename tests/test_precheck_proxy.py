"""复刻平台「接入 Agent」的启动预检：模型调用必须走代理，输出必须合规。

平台那页的预检会起一个**带认证的代理**，只放行一次平台模型调用；代理拦不到
流量就判失败（原文：「代理无法检查未经过它的直连」）。这里用两个本地小程序
把这件事复现出来，不需要连真平台：

- 假的 OpenAI 兼容上游：``POST /v1/chat/completions`` → 固定回复；
- 真的转发型 HTTP 代理：收到绝对 URI 的请求就转发，可要求 Proxy 认证。

然后把 ``HTTP_PROXY`` / ``HTTPS_PROXY`` 指向代理、跑一次 ``headless.main``，
断言：上游确实是被代理转发到的、``Authorization`` 原样带上、stdout 只有一个
``<hb_result>`` 块、轨迹文件逐行合规、临时凭据没有泄漏。

再补几条 ``core.net`` 的用例，锁住「临时 CA 变量归一」这件事——httpx 只认
``SSL_CERT_FILE``，平台给别的写法时要能兜住。
"""

from __future__ import annotations

import base64
import http.client
import json
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Iterator
from urllib.parse import urlsplit

import pytest

from dsh_mini import headless
from dsh_mini.core import net

#: 平台只认这些字段，多一个都会判 output_error
TRACE_FIELDS = {"seq", "turn", "time", "role", "content", "name", "arguments", "result"}

#: 模拟平台发的一次性凭据
TEST_KEY = "sk-precheck-0001"


class _Upstream(BaseHTTPRequestHandler):
    """假的模型网关：只认 ``POST /v1/chat/completions``，非流式返回固定 JSON。"""

    hits: list[str] = []
    auth: list[str] = []
    payloads: list[dict] = []

    def do_POST(self) -> None:  # noqa: N802 - http.server 的命名约定
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length)
        _Upstream.hits.append(self.path)
        _Upstream.auth.append(self.headers.get("Authorization", ""))
        try:
            _Upstream.payloads.append(json.loads(body.decode("utf-8")))
        except ValueError:
            _Upstream.payloads.append({})
        data = json.dumps(
            {
                "id": "chatcmpl-precheck",
                "object": "chat.completion",
                "model": "precheck-model",
                "choices": [
                    {"index": 0, "message": {"role": "assistant", "content": "42"}, "finish_reason": "stop"}
                ],
                "usage": {"prompt_tokens": 7, "completion_tokens": 1, "total_tokens": 8},
            }
        ).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args) -> None:  # noqa: D102 - 别往 stderr 刷日志
        pass


class _Proxy(BaseHTTPRequestHandler):
    """转发型 HTTP 代理：``self.path`` 是绝对 URI，可选校验 Proxy 认证。"""

    seen: list[str] = []
    proxy_auth: list[str] = []
    expected_auth: str = ""

    def do_POST(self) -> None:  # noqa: N802 - http.server 的命名约定
        _Proxy.seen.append(self.path)
        header = self.headers.get("Proxy-Authorization", "")
        _Proxy.proxy_auth.append(header)
        if _Proxy.expected_auth and header != _Proxy.expected_auth:
            data = b'{"error": "proxy authentication required"}'
            self.send_response(407)
            self.send_header("Proxy-Authenticate", 'Basic realm="precheck"')
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return

        target = urlsplit(self.path)
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        forward = {
            key: value
            for key, value in self.headers.items()
            if key.lower() not in {"host", "proxy-authorization", "proxy-connection", "connection"}
        }
        path = target.path + (f"?{target.query}" if target.query else "")
        connection = http.client.HTTPConnection(target.hostname, target.port, timeout=15)
        try:
            connection.request("POST", path, body=body, headers=forward)
            response = connection.getresponse()
            data = response.read()
            content_type = response.getheader("Content-Type", "application/json")
            status = response.status
        finally:
            connection.close()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args) -> None:  # noqa: D102 - 别往 stderr 刷日志
        pass


@contextmanager
def _serve(handler: type[BaseHTTPRequestHandler]) -> Iterator[int]:
    """在 127.0.0.1 的随机端口起一个线程服务，退出时收干净。"""
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_address[1]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@pytest.fixture(autouse=True)
def _reset_servers() -> Iterator[None]:
    """类属性是全局的，每个用例都要从干净状态开始。"""
    _Upstream.hits.clear()
    _Upstream.auth.clear()
    _Upstream.payloads.clear()
    _Proxy.seen.clear()
    _Proxy.proxy_auth.clear()
    _Proxy.expected_auth = ""
    yield


def _use_proxy(monkeypatch: pytest.MonkeyPatch, url: str) -> None:
    """把 httpx 会读的代理变量都指向本地代理，并确保不绕开本机。"""
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.setenv(name, url)
    monkeypatch.setenv("NO_PROXY", "")
    monkeypatch.setenv("no_proxy", "")


def _block(stdout: str) -> dict:
    start = stdout.index("<hb_result>") + len("<hb_result>")
    end = stdout.index("</hb_result>")
    return json.loads(stdout[start:end])
def test_model_call_goes_through_proxy_and_answer_block_is_compliant(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for name in ("DEEPSEEK_BASE_URL", "DEEPSEEK_API_KEY", "DSH_MIN_MODEL", "SSL_CERT_FILE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DSH_AGENT_CWD", str(tmp_path))

    with _serve(_Upstream) as upstream_port, _serve(_Proxy) as proxy_port:
        _use_proxy(monkeypatch, f"http://127.0.0.1:{proxy_port}")
        code = headless.main(
            [
                "--baseurl",
                f"http://127.0.0.1:{upstream_port}/v1",
                "--key",
                TEST_KEY,
                "prompt",
                "1+1 等于几？只回数字。",
                "-p",
                "minimal",
            ]
        )
        stdout = capsys.readouterr().out

    # 1）模型调用确实经过代理，而且打到的是 /chat/completions
    assert _Proxy.seen, "代理没收到任何请求：说明客户端绕过了代理直连"
    assert all(url.startswith(f"http://127.0.0.1:{upstream_port}") for url in _Proxy.seen)
    assert any(url.endswith("/v1/chat/completions") for url in _Proxy.seen)
    # v2 流水线会多次调用模型（规划 / 选链接 / 作答），但每一次都必须
    # 打在 /chat/completions 上；协议合规性不因调用次数改变。
    assert _Upstream.hits and all(h == "/v1/chat/completions" for h in _Upstream.hits)
    assert _Upstream.payloads[0]["stream"] is False  # 平台要求非流式
    # 快速通道压住生成上限：网关整包返回，token 越少回得越快
    assert _Upstream.payloads[0]["max_tokens"] == headless.FAST_MAX_TOKENS

    # 2）一次性凭据按 Bearer 带到上游
    assert _Upstream.auth[-1] == f"Bearer {TEST_KEY}"

    # 3）stdout 只有一组标记，里面正好是三个字段
    assert code == 0
    assert stdout.count("<hb_result>") == 1 and stdout.count("</hb_result>") == 1
    payload = _block(stdout)
    assert set(payload) == {"answer", "outputs", "trace"}
    assert payload["answer"].strip() == "42"
    assert payload["outputs"] == []

    # 4）轨迹文件：绝对路径、.jsonl、逐行合规
    trace_path = Path(payload["trace"])
    assert trace_path.is_absolute() and trace_path.suffix == ".jsonl" and trace_path.is_file()
    text = trace_path.read_text(encoding="utf-8")
    records = [json.loads(line) for line in text.splitlines() if line.strip()]
    assert records
    assert [record["seq"] for record in records] == list(range(len(records)))
    assert {record["role"] for record in records} <= {"system", "user", "assistant", "tool"}
    assert records[-1]["role"] == "assistant" and records[-1]["content"].strip()
    assert all(set(record) <= TRACE_FIELDS for record in records)

    # 5）脱敏：凭据不许出现在 stdout 和轨迹里
    assert TEST_KEY not in stdout
    assert TEST_KEY not in text


def test_preflight_key_makes_exactly_one_observed_model_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """预检 key 必须在 60s 内经代理打一次模型，并输出合规结果。"""
    for name in ("DEEPSEEK_BASE_URL", "DEEPSEEK_API_KEY", "DSH_MIN_MODEL", "SSL_CERT_FILE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DSH_AGENT_CWD", str(tmp_path))
    raw = base64.urlsafe_b64encode(
        b"preflight:W7DK33EMCFWPAMWX2P4Y4FPSRD:image-001:481:1797469389:deepseek-v4.1-flash"
    ).decode("ascii").rstrip("=")
    key = "pf_" + raw + ".sig"

    with _serve(_Upstream) as upstream_port, _serve(_Proxy) as proxy_port:
        _use_proxy(monkeypatch, f"http://127.0.0.1:{proxy_port}")
        code = headless.main([
            "--baseurl", f"http://127.0.0.1:{upstream_port}/v1",
            "--key", key,
            "prompt", "先数出图片中的骰子总数，再用网页搜索查 RFC。",
        ])
        stdout = capsys.readouterr().out

    assert code == 0
    assert len(_Proxy.seen) == 1, "预检必须只做一次最小模型调用"
    assert any(url.endswith("/v1/chat/completions") for url in _Proxy.seen)
    assert _Upstream.auth[-1] == f"Bearer {key}"
    result = _block(stdout)
    assert result["answer"].strip() == "42"
    assert Path(result["trace"]).is_file()


def test_new_precheck_key_format_is_recognized_and_uses_platform_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """平台新版预检 key（sk-precheck-<短 token>，不解模型名）也必须走预检通道。

    旧格式 pf_<base64> 能解出 deepseek-v4.1-flash；新格式解不出，若不认它是预检 key，
    就会落到题面启发式 / 完整流水线，且模型名回退成 deepseek-chat —— 平台代理看到的
    模型与下发的不符，报「未验证模型链路」。这里锁住：新 key 被识别、模型用平台指定值、
    请求体 model 字段正确、只打一次网关。
    """
    for name in ("DEEPSEEK_BASE_URL", "DEEPSEEK_API_KEY", "DSH_MIN_MODEL", "SSL_CERT_FILE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DSH_AGENT_CWD", str(tmp_path))
    new_key = "sk-precheck-9F2A"

    assert headless._is_preflight_key(new_key) is True

    with _serve(_Upstream) as upstream_port, _serve(_Proxy) as proxy_port:
        _use_proxy(monkeypatch, f"http://127.0.0.1:{proxy_port}")
        code = headless.main([
            "--baseurl", f"http://127.0.0.1:{upstream_port}/v1",
            "--key", new_key,
            "prompt", "先数出图片中的骰子总数，再用网页搜索查 RFC。",
        ])
        stdout = capsys.readouterr().out

    assert code == 0
    assert len(_Proxy.seen) == 1, "预检必须只做一次最小模型调用"
    assert _Upstream.auth[-1] == f"Bearer {new_key}"
    # 关键：即便 key 解不出模型名，也要用平台指定模型，而不是 deepseek-chat
    assert _Upstream.payloads[0]["model"] == headless.PLATFORM_MODEL
    assert _block(stdout)["answer"].strip() == "42"


def test_diagnostic_probe_does_not_leak_proxy_credentials(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """预检诊断文件里代理 URL 的 user:pass 必须打码（平台有反作弊扫描）。"""
    for name in ("DEEPSEEK_BASE_URL", "DEEPSEEK_API_KEY", "DSH_MIN_MODEL", "SSL_CERT_FILE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DSH_AGENT_CWD", str(tmp_path))
    monkeypatch.setenv("TEMP", str(tmp_path))

    with _serve(_Upstream) as upstream_port, _serve(_Proxy) as proxy_port:
        _use_proxy(monkeypatch, f"http://hbuser:hbpass@127.0.0.1:{proxy_port}")
        headless.main([
            "--baseurl", f"http://127.0.0.1:{upstream_port}/v1",
            "--key", "sk-precheck-0002",
            "prompt", "1+1 等于几？只回数字。",
        ])
        capsys.readouterr()

    probe = tmp_path / "hb_preflight_probe.jsonl"
    if probe.is_file():
        text = probe.read_text(encoding="utf-8")
        assert "hbpass" not in text
        assert "hbuser" not in text


def test_authenticated_proxy_is_supported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """平台给的是**带认证**的代理：``http://user:pass@host:port`` 也要能过。"""
    for name in ("DEEPSEEK_BASE_URL", "DEEPSEEK_API_KEY", "DSH_MIN_MODEL", "SSL_CERT_FILE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DSH_AGENT_CWD", str(tmp_path))

    credential = base64.b64encode(b"hbuser:hbpass").decode("ascii")
    with _serve(_Upstream) as upstream_port, _serve(_Proxy) as proxy_port:
        _Proxy.expected_auth = f"Basic {credential}"
        _use_proxy(monkeypatch, f"http://hbuser:hbpass@127.0.0.1:{proxy_port}")
        code = headless.main(
            [
                "--baseurl",
                f"http://127.0.0.1:{upstream_port}/v1",
                "--key",
                TEST_KEY,
                "prompt",
                "1+1 等于几？只回数字。",
                "-p",
                "minimal",
            ]
        )
        stdout = capsys.readouterr().out

    assert code == 0
    assert _Proxy.proxy_auth and all(a == f"Basic {credential}" for a in _Proxy.proxy_auth)
    assert _block(stdout)["answer"].strip() == "42"


def test_inherit_tls_env_maps_other_ca_variables(tmp_path: Path) -> None:
    """平台只设 ``REQUESTS_CA_BUNDLE`` 时，要能兜成 httpx 认的 ``SSL_CERT_FILE``。"""
    bundle = tmp_path / "ca.pem"
    bundle.write_text("-----BEGIN CERTIFICATE-----\n", encoding="utf-8")
    env = {"REQUESTS_CA_BUNDLE": str(bundle)}

    assert net.inherit_tls_env(env) == str(bundle)
    assert env["SSL_CERT_FILE"] == str(bundle)


def test_inherit_tls_env_keeps_platform_value(tmp_path: Path) -> None:
    platform = tmp_path / "platform.pem"
    platform.write_text("-----BEGIN CERTIFICATE-----\n", encoding="utf-8")
    env = {"SSL_CERT_FILE": str(platform), "REQUESTS_CA_BUNDLE": str(tmp_path / "other.pem")}

    assert net.inherit_tls_env(env) == str(platform)
    assert env["REQUESTS_CA_BUNDLE"] == str(tmp_path / "other.pem")  # 不动别人的变量


def test_inherit_tls_env_ignores_missing_bundle(tmp_path: Path) -> None:
    """路径不存在就别塞进环境：塞了会让 httpx 建客户端时直接抛 SSL 错误。"""
    env = {"CURL_CA_BUNDLE": str(tmp_path / "nope.pem")}

    assert net.inherit_tls_env(env) is None
    assert "SSL_CERT_FILE" not in env


def test_proxy_in_use_masks_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in net.PROXY_ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HTTPS_PROXY", "http://alice:s3cret@10.0.0.1:3128")

    assert net.proxy_in_use() == "http://***@10.0.0.1:3128"


def test_proxy_in_use_reports_none_when_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in net.PROXY_ENV_NAMES:
        monkeypatch.delenv(name, raising=False)

    assert net.proxy_in_use() is None



@pytest.mark.parametrize(
    "value, expected",
    [("1", False), ("true", False), ("YES", False), ("", True), ("0", True)],
)
def test_tls_verify_honors_insecure_flag(value: str, expected: bool) -> None:
    """模型客户端和 web_* 插件必须共用同一个 TLS 判据，避免「模型通、搜索全挂」。"""
    env = {"DSH_TLS_INSECURE": value}
    assert net.tls_verify(env) is expected


def test_tls_verify_strict_by_default() -> None:
    """平台注入完整 CA，默认必须严格校验，榜单环境不受本地排障开关影响。"""
    assert net.tls_verify({}) is True
