import ipaddress
import socket
import ssl
from io import BytesIO
from zipfile import ZIP_DEFLATED, ZipFile

import httpcore
import httpx
import pytest
from docx import Document

from app.config import Settings
from app.errors import ServiceError
from app.services import source
from app.services.source import read_document

PUBLIC_IP = "93.184.216.34"
URL = "https://documents.example.test/uploads/sample.docx"


class Chunks(httpx.SyncByteStream):
    def __init__(self, blocks):
        self.blocks = blocks
        self.closed = False
        self.read_count = 0

    def __iter__(self):
        for block in self.blocks:
            self.read_count += 1
            yield block

    def close(self):
        self.closed = True


@pytest.fixture
def docx_bytes():
    document = Document()
    document.add_heading("آیین‌نامه مرخصی", 1)
    document.add_paragraph("کارکنان می‌توانند درخواست مرخصی ثبت کنند.")
    stream = BytesIO()
    document.save(stream)
    return stream.getvalue()


@pytest.fixture(autouse=True)
def public_dns(monkeypatch):
    monkeypatch.setattr(
        source.socket,
        "getaddrinfo",
        lambda *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (PUBLIC_IP, 443))],
    )


def configured(**options) -> Settings:
    return Settings(_env_file=None, **options)


def mocked_http(monkeypatch, handler):
    created = []

    def factory():
        client = httpx.Client(
            transport=httpx.MockTransport(handler), trust_env=False, follow_redirects=False
        )
        created.append(client)
        return client

    monkeypatch.setattr(source, "_new_http_client", factory)
    return created


def response_bytes(data: bytes, *, status=200, headers=None):
    return httpx.Response(status, headers=headers, stream=Chunks([data]))


def assert_error(code: str, url: str, settings: Settings, status: int = 422):
    with pytest.raises(ServiceError) as error:
        read_document(url, settings)
    assert error.value.code == code
    assert error.value.status_code == status
    return error.value


@pytest.mark.parametrize("path", ["sample.docx", "sample.wordx", "download", "شرایط%20مرخصی.docx"])
def test_full_url_download_validates_bytes_not_extension(monkeypatch, docx_bytes, path):
    captured = []

    def handler(request):
        captured.append(request)
        return response_bytes(docx_bytes, headers={"Content-Type": "application/octet-stream"})

    clients = mocked_http(monkeypatch, handler)
    url = f"https://documents.example.test/uploads/{path}?signature=a%2Bb%2Fc&expires=123"
    assert read_document(url, configured()) == docx_bytes
    request = captured[0]
    assert request.url.host == PUBLIC_IP
    assert request.headers["Host"] == "documents.example.test"
    assert request.headers["Accept-Encoding"] == "identity"
    assert request.extensions["sni_hostname"] == "documents.example.test"
    assert request.extensions["target"] == httpx.URL(url).raw_path
    assert request.url.raw_path == b"/"
    assert all(client.is_closed for client in clients)


def test_real_transport_keeps_signed_target_and_hostname_verification(
    monkeypatch, docx_bytes, caplog
):
    written = []
    tls = []
    connected = []
    payload = (
        b"HTTP/1.1 200 OK\r\nContent-Length: "
        + str(len(docx_bytes)).encode()
        + b"\r\nConnection: close\r\n\r\n"
        + docx_bytes
    )

    class NetworkStream:
        remaining = payload

        def read(self, max_bytes, timeout=None):
            result, self.remaining = self.remaining[:max_bytes], self.remaining[max_bytes:]
            return result

        def write(self, buffer, timeout=None):
            written.append(buffer)

        def close(self):
            pass

        def start_tls(self, ssl_context, server_hostname=None, timeout=None):
            tls.append((server_hostname, ssl_context.check_hostname, ssl_context.verify_mode))
            return self

        def get_extra_info(self, info):
            return None

    class NetworkBackend:
        def connect_tcp(self, host, port, **kwargs):
            connected.append((host, port))
            return NetworkStream()

    def factory():
        transport = httpx.HTTPTransport(verify=True, trust_env=False)
        transport._pool.close()
        transport._pool = httpcore.ConnectionPool(network_backend=NetworkBackend())
        return httpx.Client(transport=transport, trust_env=False, follow_redirects=False)

    monkeypatch.setattr(source, "_new_http_client", factory)
    caplog.set_level("INFO", logger="httpx")
    url = "https://documents.example.test:8443/uploads/sample.wordx?signature=a%2Bb%2Fc"
    assert read_document(url, configured()) == docx_bytes
    assert connected == [(PUBLIC_IP, 8443)]
    assert tls == [("documents.example.test", True, ssl.CERT_REQUIRED)]
    raw_request = b"".join(written)
    assert b"GET /uploads/sample.wordx?signature=a%2Bb%2Fc HTTP/1.1\r\n" in raw_request
    assert b"Host: documents.example.test:8443\r\n" in raw_request
    assert "signature" not in caplog.text
    assert "a%2Bb%2Fc" not in caplog.text


def test_ipv6_dns_preserves_host_header_and_sni(monkeypatch, docx_bytes):
    public_ipv6 = "2606:4700:4700::1111"
    monkeypatch.setattr(
        source.socket,
        "getaddrinfo",
        lambda *a, **k: [(socket.AF_INET6, socket.SOCK_STREAM, 6, "", (public_ipv6, 8443, 0, 0))],
    )
    captured = []

    def handler(request):
        captured.append(request)
        return response_bytes(docx_bytes)

    mocked_http(monkeypatch, handler)
    assert (
        read_document("https://documents.example.test:8443/file.wordx", configured()) == docx_bytes
    )
    assert captured[0].url.host == public_ipv6
    assert captured[0].headers["host"] == "documents.example.test:8443"
    assert captured[0].extensions["sni_hostname"] == "documents.example.test"


@pytest.mark.parametrize(
    ("domain", "ascii_domain"),
    [("例子.测试", "xn--fsqu00a.xn--0zwm56d"), ("faß.de", "xn--fa-hia.de")],
)
def test_unicode_hostname_preserves_idna_host(monkeypatch, docx_bytes, domain, ascii_domain):
    captured = []

    def handler(request):
        captured.append(request)
        return response_bytes(docx_bytes)

    mocked_http(monkeypatch, handler)
    assert read_document(f"https://{domain}/file", configured()) == docx_bytes
    assert captured[0].headers["host"] == ascii_domain


@pytest.mark.parametrize(
    "value",
    [
        "",
        "sample.docx",
        "/tmp/sample.docx",
        "file:///tmp/sample.docx",
        "ftp://example.com/a",
        "//example.com/a",
        "https://user:pass@example.com/a",
        "https://@example.com/a",
        "https://example.com:0/a",
        "https://example.com/\nfile",
        "https://example.com\\@other/a",
        " https://example.com/a",
        "https://[fe80::1%25eth0]/a",
    ],
)
def test_non_http_and_ambiguous_urls_rejected_before_network(monkeypatch, value):
    mocked_http(monkeypatch, lambda request: pytest.fail("No network request expected"))
    assert_error("invalid_url", value, configured())


def test_old_environment_options_do_not_block_loopback_download(monkeypatch, tmp_path, docx_bytes):
    env_file = tmp_path / ".env"
    env_file.write_text(
        'DOWNLOAD_ALLOWED_HOSTS=["different.example.test"]\n'
        'DOWNLOAD_ALLOW_PRIVATE_NETWORKS=false\n',
        encoding="utf-8",
    )
    captured = []

    def handler(request):
        captured.append(request)
        return response_bytes(docx_bytes)

    mocked_http(monkeypatch, handler)
    settings = Settings(_env_file=env_file)
    assert read_document("http://127.0.0.1:8001/uploads/sample.docx", settings) == docx_bytes
    assert captured[0].url.host == "127.0.0.1"
    assert captured[0].url.port == 8001
    assert captured[0].headers["host"] == "127.0.0.1:8001"
    assert captured[0].extensions["target"] == b"/uploads/sample.docx"


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "10.0.0.1",
        "172.16.0.1",
        "192.168.1.1",
        "169.254.169.254",
        "0.0.0.0",
        "224.0.0.1",
        "::1",
        "fe80::1",
        "fc00::1",
        "::ffff:127.0.0.1",
        "64:ff9b::a9fe:a9fe",
    ],
)
def test_literal_addresses_download_without_network_scope_filter(monkeypatch, address, docx_bytes):
    captured = []

    def handler(request):
        captured.append(request)
        return response_bytes(docx_bytes)

    mocked_http(monkeypatch, handler)
    host = f"[{address}]" if ":" in address else address
    assert read_document(f"http://{host}:8001/sample.docx", configured()) == docx_bytes
    assert ipaddress.ip_address(captured[0].url.host) == ipaddress.ip_address(address)
    assert captured[0].url.port == 8001
    assert captured[0].headers["host"] == f"{host}:8001"


@pytest.mark.parametrize("local_address", ["169.254.169.254", "::1"])
def test_mixed_public_and_local_dns_answers_are_accepted(monkeypatch, docx_bytes, local_address):
    local_row = (
        (socket.AF_INET6, socket.SOCK_STREAM, 6, "", (local_address, 443, 0, 0))
        if ":" in local_address
        else (socket.AF_INET, socket.SOCK_STREAM, 6, "", (local_address, 443))
    )
    monkeypatch.setattr(
        source.socket,
        "getaddrinfo",
        lambda *a, **k: [
            local_row,
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", (PUBLIC_IP, 443)),
        ],
    )
    captured = []

    def handler(request):
        captured.append(request)
        return response_bytes(docx_bytes)

    mocked_http(monkeypatch, handler)
    assert read_document(URL, configured()) == docx_bytes
    assert captured[0].url.host == (PUBLIC_IP if ":" in local_address else local_address)
    assert captured[0].headers["host"] == "documents.example.test"


@pytest.mark.parametrize(
    ("hostname", "address"),
    [("localhost", "127.0.0.1"), ("files.internal", "172.20.0.5"), ("ipv6.internal", "fc00::1")],
)
def test_local_hostname_download_needs_no_opt_in(monkeypatch, docx_bytes, hostname, address):
    row = (
        (socket.AF_INET6, socket.SOCK_STREAM, 6, "", (address, 8001, 0, 0))
        if ":" in address
        else (socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 8001))
    )
    monkeypatch.setattr(
        source.socket,
        "getaddrinfo",
        lambda *a, **k: [row],
    )
    captured = []

    def handler(request):
        captured.append(request)
        return response_bytes(docx_bytes)

    mocked_http(monkeypatch, handler)
    assert read_document(f"http://{hostname}:8001/sample.docx", configured()) == docx_bytes
    assert captured[0].url.host == address
    assert captured[0].url.port == 8001
    assert captured[0].headers["host"] == f"{hostname}:8001"


def test_relative_redirect_uses_original_url_and_fresh_client(monkeypatch, docx_bytes):
    captured = []

    def handler(request):
        captured.append(request)
        if len(captured) == 1:
            return httpx.Response(
                302,
                headers={
                    "Location": "../final.wordx?signature=secret",
                    "Set-Cookie": "session=one",
                },
                stream=Chunks([]),
            )
        return response_bytes(docx_bytes)

    clients = mocked_http(monkeypatch, handler)
    assert read_document(URL, configured()) == docx_bytes
    assert len(clients) == 2
    assert captured[1].extensions["target"] == b"/final.wordx?signature=secret"
    assert captured[1].headers["host"] == "documents.example.test"
    assert "cookie" not in captured[1].headers
    assert all(client.is_closed for client in clients)


def test_same_ip_different_host_redirect_changes_sni(monkeypatch, docx_bytes):
    captured = []

    def handler(request):
        captured.append(request)
        if len(captured) == 1:
            return httpx.Response(
                307, headers={"Location": "https://cdn.example.test/final"}, stream=Chunks([])
            )
        return response_bytes(docx_bytes)

    clients = mocked_http(monkeypatch, handler)
    assert read_document(URL, configured()) == docx_bytes
    assert len(clients) == 2
    assert captured[1].url.host == PUBLIC_IP
    assert captured[1].headers["host"] == "cdn.example.test"
    assert captured[1].extensions["sni_hostname"] == "cdn.example.test"


@pytest.mark.parametrize(
    ("destination", "code", "status"),
    [
        ("http://documents.example.test/final", "insecure_redirect", 403),
        ("file:///tmp/file", "invalid_url", 422),
        ("https://user:pass@example.com/file", "invalid_url", 422),
    ],
)
def test_redirect_targets_are_revalidated(monkeypatch, destination, code, status):
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(302, headers={"Location": destination}, stream=Chunks([]))

    mocked_http(monkeypatch, handler)
    assert_error(code, URL, configured(), status)
    assert len(calls) == 1


@pytest.mark.parametrize(
    "destination",
    [
        "http://127.0.0.1:8001/sample.docx",
        "http://10.0.0.5:8001/sample.docx",
        "http://localhost:8001/sample.docx",
        "http://files.internal:8001/sample.docx",
        "https://cdn.example.test/final.wordx?signature=unchanged",
    ],
)
def test_redirect_accepts_local_private_and_other_hosts(monkeypatch, docx_bytes, destination):
    def resolve(host, port, **kwargs):
        address = {"localhost": "127.0.0.1", "files.internal": "10.0.0.5"}.get(host, PUBLIC_IP)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port))]

    monkeypatch.setattr(source.socket, "getaddrinfo", resolve)
    captured = []

    def handler(request):
        captured.append(request)
        if len(captured) == 1:
            return httpx.Response(302, headers={"Location": destination}, stream=Chunks([]))
        return response_bytes(docx_bytes)

    clients = mocked_http(monkeypatch, handler)
    assert read_document("http://documents.example.test/original", configured()) == docx_bytes
    assert len(captured) == 2
    expected = httpx.URL(destination)
    assert captured[1].headers["host"] == expected.netloc.decode("ascii")
    assert captured[1].extensions["target"] == expected.raw_path
    assert all(client.is_closed for client in clients)


def test_redirect_count_bounded(monkeypatch):
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(302, headers={"Location": "/again"}, stream=Chunks([]))

    mocked_http(monkeypatch, handler)
    assert_error("too_many_redirects", URL, configured(download_max_redirects=2), 502)
    assert len(calls) == 3


def test_missing_redirect_location_rejected(monkeypatch):
    mocked_http(monkeypatch, lambda request: httpx.Response(302, stream=Chunks([])))
    assert_error("invalid_redirect", URL, configured(), 502)


@pytest.mark.parametrize(
    ("status", "code", "output_status"),
    [
        (404, "source_not_found", 404),
        (410, "source_not_found", 404),
        (401, "download_http_error", 502),
        (403, "download_http_error", 502),
        (500, "download_http_error", 502),
        (206, "download_http_error", 502),
    ],
)
def test_upstream_status_codes_have_explicit_errors(monkeypatch, status, code, output_status):
    mocked_http(monkeypatch, lambda request: response_bytes(b"not a word file", status=status))
    error = assert_error(code, URL + "?secret=hidden", configured(), output_status)
    assert "hidden" not in error.message
    assert "example" not in error.message


@pytest.mark.parametrize("error_type", [httpx.ConnectTimeout, httpx.ReadTimeout])
def test_network_timeout_has_gateway_timeout_status(monkeypatch, error_type):
    def handler(request):
        raise error_type("secret query must not reach public message", request=request)

    mocked_http(monkeypatch, handler)
    error = assert_error("download_timeout", URL, configured(), 504)
    assert "secret" not in error.message


def test_connection_error_does_not_expose_url(monkeypatch):
    def handler(request):
        raise httpx.ConnectError("https://private.example/?token=secret", request=request)

    mocked_http(monkeypatch, handler)
    error = assert_error("download_failed", URL, configured(), 502)
    assert "private.example" not in error.message
    assert "secret" not in error.message


def test_dns_failure_has_explicit_error(monkeypatch):
    def resolve(*args, **kwargs):
        raise socket.gaierror("lookup failed")

    monkeypatch.setattr(source.socket, "getaddrinfo", resolve)
    assert_error("download_dns_error", URL, configured(), 502)


@pytest.mark.parametrize("length", ["2048", "9" * 5000])
def test_declared_size_limit_rejects_before_body(monkeypatch, length):
    stream = Chunks([b"A" * 2048])
    mocked_http(
        monkeypatch,
        lambda request: httpx.Response(200, headers={"Content-Length": length}, stream=stream),
    )
    assert_error("file_too_large", URL, configured(max_file_bytes=1024), 413)
    assert stream.read_count == 0
    assert stream.closed


def test_actual_stream_size_is_bounded(monkeypatch):
    stream = Chunks([b"A" * 600, b"B" * 600, b"C" * 600])
    mocked_http(monkeypatch, lambda request: httpx.Response(200, stream=stream))
    assert_error("file_too_large", URL, configured(max_file_bytes=1024), 413)
    assert stream.read_count == 2
    assert stream.closed


def test_mismatched_response_size_is_reported(monkeypatch, docx_bytes):
    mocked_http(
        monkeypatch,
        lambda request: response_bytes(
            docx_bytes, headers={"Content-Length": str(len(docx_bytes) + 1)}
        ),
    )
    assert_error("download_incomplete", URL, configured(), 502)


def test_unrequested_http_compression_rejected_before_body(monkeypatch):
    stream = Chunks([b"compressed"])
    mocked_http(
        monkeypatch,
        lambda request: httpx.Response(200, headers={"Content-Encoding": "gzip"}, stream=stream),
    )
    assert_error("unsupported_content_encoding", URL, configured(), 502)
    assert stream.read_count == 0
    assert stream.closed


def test_elapsed_budget_checked_between_stream_chunks(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(source.time, "monotonic", lambda: now[0])

    def blocks():
        yield b"a"
        now[0] = 3.0
        yield b"b"

    stream = Chunks(blocks())
    mocked_http(monkeypatch, lambda request: httpx.Response(200, stream=stream))
    assert_error("download_timeout", URL, configured(download_total_timeout=2), 504)
    assert stream.closed


def test_html_with_word_extension_rejected(monkeypatch):
    mocked_http(monkeypatch, lambda request: response_bytes(b"<html>Login required</html>"))
    assert_error("invalid_docx", URL, configured())


def zip_payload(entries):
    stream = BytesIO()
    with ZipFile(stream, "w", compression=ZIP_DEFLATED) as archive:
        for name, value in entries:
            archive.writestr(name, value)
    return stream.getvalue()


def test_zip_that_is_not_word_rejected(monkeypatch):
    data = zip_payload([("file.txt", "Not a Word document")])
    mocked_http(monkeypatch, lambda request: response_bytes(data))
    assert_error("invalid_docx", URL, configured())


def test_zip_uncompressed_size_bounded(monkeypatch):
    data = zip_payload([("[Content_Types].xml", "<Types/>"), ("word/document.xml", "A" * 100_000)])
    assert len(data) < 1024
    mocked_http(monkeypatch, lambda request: response_bytes(data))
    assert_error("archive_too_large", URL, configured(max_uncompressed_bytes=1024), 413)


def test_zip_entry_count_bounded(monkeypatch):
    data = zip_payload(
        [("[Content_Types].xml", "<Types/>"), ("word/document.xml", "<document/>")]
        + [(f"extra/{i}.txt", "") for i in range(9)]
    )
    mocked_http(monkeypatch, lambda request: response_bytes(data))
    assert_error("archive_too_large", URL, configured(max_zip_entries=10), 413)


def test_duplicate_zip_members_rejected(monkeypatch):
    with pytest.warns(UserWarning, match="Duplicate name"):
        data = zip_payload(
            [
                ("[Content_Types].xml", "<Types/>"),
                ("word/document.xml", "first"),
                ("word/document.xml", "second"),
            ]
        )
    mocked_http(monkeypatch, lambda request: response_bytes(data))
    assert_error("invalid_docx", URL, configured())


def test_connection_uses_resolved_numeric_address(monkeypatch, docx_bytes):
    calls = []

    def resolve(host, port, **kwargs):
        calls.append(host)
        ip = PUBLIC_IP if len(calls) == 1 else "127.0.0.1"
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port))]

    monkeypatch.setattr(source.socket, "getaddrinfo", resolve)

    def handler(request):
        assert request.url.host == PUBLIC_IP
        return response_bytes(docx_bytes)

    mocked_http(monkeypatch, handler)
    assert read_document(URL, configured()) == docx_bytes
    assert calls == ["documents.example.test"]
