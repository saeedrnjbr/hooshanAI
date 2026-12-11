"""Download a DOCX, PDF or XLSX from a full HTTP(S) URL with bounded resources.

Each connection goes to a resolved numeric address. Original Host and
TLS identity remain intact. Fresh clients prevent sharing TLS sessions/cookies
between virtual hosts that happen to resolve to the same IP address.
"""

import hashlib
import re
import ipaddress
import socket
import time
from io import BytesIO
from urllib.parse import quote, unquote, urlsplit, urljoin
from zipfile import BadZipFile, ZipFile

import httpx

from app.config import Settings
from app.errors import ServiceError

_REDIRECTS = {301, 302, 303, 307, 308}


def _validate_docx(data: bytes, settings: Settings) -> None:
    """Check the container, irrespective of URL suffix or Content-Type."""
    try:
        with ZipFile(BytesIO(data)) as archive:
            entries = archive.infolist()
            if len(entries) > settings.max_zip_entries:
                raise ServiceError(
                    "archive_too_large", "The DOCX contains too many archive entries.", 413
                )
            if sum(entry.file_size for entry in entries) > settings.max_uncompressed_bytes:
                raise ServiceError(
                    "archive_too_large",
                    "The uncompressed DOCX exceeds MAX_UNCOMPRESSED_BYTES.",
                    413,
                )
            if any(entry.flag_bits & 1 for entry in entries):
                raise ServiceError(
                    "encrypted_document", "Encrypted Word documents are not supported."
                )
            names = archive.namelist()
            if len(names) != len(set(names)):
                raise ServiceError("invalid_docx", "DOCX has duplicate archive entries.")
            if not {"[Content_Types].xml", "word/document.xml"}.issubset(names):
                raise ServiceError("invalid_docx", "The download is not a valid DOCX document.")
    except BadZipFile as exc:
        raise ServiceError("invalid_docx", "The download is not a readable DOCX archive.") from exc



def _validate_xlsx(data: bytes, settings: Settings) -> bool:
    try:
        with ZipFile(BytesIO(data)) as archive:
            entries = archive.infolist()
            names = archive.namelist()
            if "xl/workbook.xml" not in names:
                return False
            if len(entries) > settings.max_zip_entries or sum(x.file_size for x in entries) > settings.max_uncompressed_bytes:
                raise ServiceError("archive_too_large", "XLSX exceeds archive limits.", 413)
            if any(x.flag_bits & 1 for x in entries):
                raise ServiceError("encrypted_document", "Encrypted XLSX is unsupported.")
            if len(names) != len(set(names)):
                raise ServiceError("invalid_xlsx", "Archive has duplicate members.")
            return {"[Content_Types].xml", "xl/workbook.xml"}.issubset(names)
    except BadZipFile:
        return False


def identify_document(data: bytes, settings: Settings, *, filename: str = "") -> str:
    """Detect document or repository format using the bytes, not the display name.

    DOCX/XLSX are ZIP containers too. Their internal Office members take precedence
    over the .zip extension. A non-Office archive containing supported source files
    is a repository even when documents.file_name has no suffix (e.g. "sodoor").
    """
    if data.startswith(b"%PDF-"):
        return "pdf"
    if _validate_xlsx(data, settings):
        return "xlsx"
    try:
        with ZipFile(BytesIO(data)) as archive:
            entries = archive.infolist()
            names = archive.namelist()
            if "word/document.xml" in names:
                _validate_docx(data, settings)
                return "docx"
            # Never trust a ZIP just because its name ends in .zip.
            if len(entries) > settings.max_zip_entries or (
                sum(entry.file_size for entry in entries) > settings.max_uncompressed_bytes
            ):
                raise ServiceError("archive_too_large", "ZIP exceeds archive limits.", 413)
            if len(names) != len(set(names)):
                raise ServiceError("invalid_repository", "ZIP has duplicate archive entries.")
            if any(entry.flag_bits & 1 for entry in entries):
                raise ServiceError("encrypted_document", "Encrypted ZIP archives are unsupported.")
            # An explicitly requested .docx must still be a valid Word file.
            # This preserves strict validation for Office download endpoints.
            if filename.lower().endswith(".docx"):
                _validate_docx(data, settings)
                return "docx"
            # Every valid non-Office ZIP is a repository candidate, regardless of
            # its URL, Content-Type, or documents.file_name. Source filtering is
            # performed by unpack_repo_zip; an empty result gets a repository-
            # specific error, never a misleading invalid_docx.
            return "repo_zip"
    except BadZipFile:
        pass

    from app.chunking.code_parser import accepted_path
    if accepted_path(filename) and not data.startswith(b"PK\x03\x04"):
        return "code"
    _validate_docx(data, settings)
    return "docx"


def _canonical_host(host: str) -> str:
    try:
        # Match HTTPX's IDNA policy, including characters such as German ß;
        # Python's built-in IDNA2003 encoder would map that hostname differently.
        return httpx.URL(scheme="https", host=host.rstrip(".")).raw_host.decode("ascii").lower()
    except (httpx.InvalidURL, ValueError, UnicodeError) as exc:
        raise ServiceError("invalid_url", "The document URL contains an invalid hostname.") from exc


def _parse_url(value: str) -> httpx.URL:
    if (
        not value
        or value != value.strip()
        or any(ord(char) < 32 or ord(char) == 127 for char in value)
        or "\\" in value
    ):
        raise ServiceError("invalid_url", "A full HTTP or HTTPS document URL is required.")
    try:
        url = httpx.URL(value)
        # Reject empty userinfo too: HTTPX otherwise normalizes https://@host.
        has_userinfo = "@" in urlsplit(value).netloc
        if (
            url.scheme not in {"http", "https"}
            or not url.is_absolute_url
            or not url.host
            or not _canonical_host(url.raw_host.decode("ascii"))
            or has_userinfo
            or "%" in url.host
            or (url.port is not None and not 0 < url.port <= 65535)
        ):
            raise ServiceError(
                "invalid_url", "A full HTTP(S) URL without embedded credentials is required."
            )
        return url.copy_with(fragment=None)
    except (httpx.InvalidURL, ValueError, UnicodeError) as exc:
        raise ServiceError("invalid_url", "The document URL is invalid.") from exc


def _remaining(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise ServiceError("download_timeout", "The document download timed out.", 504)
    return remaining


def _pinned_url(url: httpx.URL, deadline: float) -> httpx.URL:
    host = _canonical_host(url.raw_host.decode("ascii"))
    _remaining(deadline)
    try:
        addresses = [ipaddress.ip_address(host)]
    except ValueError:
        port = url.port if url.port is not None else (443 if url.scheme == "https" else 80)
        try:
            resolved = socket.getaddrinfo(
                host, port, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP
            )
            addresses = list(dict.fromkeys(ipaddress.ip_address(item[4][0]) for item in resolved))
        except (OSError, ValueError) as exc:
            raise ServiceError(
                "download_dns_error", "The document server hostname could not be resolved.", 502
            ) from exc
    _remaining(deadline)
    if not addresses:
        raise ServiceError(
            "download_dns_error", "The document server hostname has no usable address.", 502
        )
    # Prefer IPv4 where offered; no implicit retry or re-resolution of this hop.
    address = min(addresses, key=lambda value: value.version)
    return url.copy_with(host=str(address))


def _new_http_client() -> httpx.Client:
    return httpx.Client(
        verify=True,
        trust_env=False,
        follow_redirects=False,
        http2=False,
        limits=httpx.Limits(max_connections=1, max_keepalive_connections=0),
    )


def _response_bytes(response: httpx.Response, settings: Settings, deadline: float) -> bytes:
    # DOCX is already compressed; identity prevents unbounded HTTP decompression.
    encoding = response.headers.get("content-encoding", "identity").strip().lower()
    if encoding not in {"", "identity"}:
        raise ServiceError(
            "unsupported_content_encoding",
            "The document server must return an uncompressed HTTP response (identity encoding).",
            502,
        )
    declared_length = response.headers.get("content-length")
    if declared_length is not None:
        if not declared_length.isascii() or not declared_length.isdecimal():
            raise ServiceError("invalid_download_response", "Invalid download Content-Length.", 502)
        normalized_length = declared_length.lstrip("0") or "0"
        maximum = str(settings.max_file_bytes)
        if len(normalized_length) > len(maximum) or (
            len(normalized_length) == len(maximum) and normalized_length > maximum
        ):
            raise ServiceError("file_too_large", "The download exceeds MAX_FILE_BYTES.", 413)
        expected_length = int(normalized_length)
    else:
        expected_length = None
    data = bytearray()
    iterator = iter(response.iter_raw())
    while True:
        _remaining(deadline)
        try:
            block = next(iterator)
        except StopIteration:
            break
        _remaining(deadline)
        if len(data) + len(block) > settings.max_file_bytes:
            raise ServiceError("file_too_large", "The download exceeds MAX_FILE_BYTES.", 413)
        data.extend(block)
    if expected_length is not None and len(data) != expected_length:
        raise ServiceError("download_incomplete", "The document download was incomplete.", 502)
    return bytes(data)


def resolve_document_url(file_path: str, settings: Settings) -> str:
    """Resolve stored relative paths without permitting a path to replace the base origin."""
    value = file_path.strip()
    if not value or value != file_path or any(ord(ch) < 32 for ch in value):
        raise ServiceError("invalid_file_path", "Document file_path is empty or invalid.", 422)
    parsed = urlsplit(value)
    # Accept legacy absolute URLs without rewriting historical rows.
    if parsed.scheme in {"http", "https"}:
        _parse_url(value)
        return value
    if not settings.file_base_url:
        raise ServiceError("file_base_url_missing", "Set FILE_BASE_URL for relative file paths.", 503)
    if parsed.scheme or parsed.netloc or parsed.query or parsed.fragment or value.startswith(("/", "\\")) or "\\" in value:
        raise ServiceError("invalid_file_path", "file_path must be a relative folder/file path.", 422)
    decoded = unquote(parsed.path)
    if any(segment in {"", ".", ".."} for segment in decoded.split("/")) or "\\" in decoded:
        raise ServiceError("invalid_file_path", "file_path contains an invalid segment.", 422)
    if any(ord(ch) < 32 for ch in decoded):
        raise ServiceError("invalid_file_path", "file_path contains a control character.", 422)
    # Encode literal Unicode but preserve existing %-escapes; avoid unsafe urljoin origins.
    relative = quote(value, safe="/-._~%")
    url = urljoin(settings.file_base_url, relative)
    _parse_url(url)
    return url


def resolve_version_url(storage_path: str, settings: Settings) -> str:
    """Resolve document_versions.storage_path beneath FILE_BASE_URL."""
    # storage_path is an opaque relative filename/path, not a content digest.
    # Reject absolute URLs: this column must resolve only beneath FILE_BASE_URL.
    if not isinstance(storage_path, str) or not storage_path or urlsplit(storage_path).scheme or urlsplit(storage_path).netloc:
        raise ServiceError("invalid_file_path", "storage_path must be a non-empty relative filename.", 422)
    return resolve_document_url(storage_path, settings)


def read_document(file_path: str, settings: Settings) -> bytes:
    """Download into bounded memory, with no temporary file.

    Elapsed time is checked around DNS, headers and body chunks. Synchronous
    DNS or one in-progress read may exceed it; inactivity timeouts are separate.
    """
    url = _parse_url(file_path)
    deadline = time.monotonic() + settings.download_total_timeout
    redirects = 0
    try:
        while True:
            connection_url = _pinned_url(url, deadline)
            remaining = _remaining(deadline)
            timeout = httpx.Timeout(
                connect=min(settings.download_connect_timeout, remaining),
                read=min(settings.download_read_timeout, remaining),
                write=min(settings.download_read_timeout, remaining),
                pool=min(settings.download_connect_timeout, remaining),
            )
            headers = {
                "Host": url.netloc.decode("ascii"),
                "Accept-Encoding": "identity",
                "Accept": "application/pdf, application/vnd.openxmlformats-officedocument.wordprocessingml.document, application/octet-stream;q=0.9, */*;q=0.1",
                "User-Agent": "Riton-Document-RAG/0.4",
            }
            # https://www.encode.io/httpcore/extensions/#sni_hostname documents
            # TLS hostname verification while connecting to a pinned IP.
            with _new_http_client() as client:
                with client.stream(
                    # Preserve the exact request target via HTTPCore's public
                    # extension, not URL logging. HTTPX's INFO request log then
                    # contains only the pinned address and '/', never a signed
                    # download path/query. Redirects use the original URL above.
                    "GET",
                    connection_url.copy_with(raw_path=b"/"),
                    headers=headers,
                    timeout=timeout,
                    extensions={
                        "sni_hostname": _canonical_host(url.raw_host.decode("ascii")),
                        "target": url.raw_path,
                    },
                ) as response:
                    _remaining(deadline)
                    if response.status_code in _REDIRECTS:
                        if redirects >= settings.download_max_redirects:
                            raise ServiceError(
                                "too_many_redirects",
                                "The download exceeded DOWNLOAD_MAX_REDIRECTS.",
                                502,
                            )
                        location = response.headers.get("location")
                        if not location:
                            raise ServiceError(
                                "invalid_redirect",
                                "The document server returned a redirect without a location.",
                                502,
                            )
                        try:
                            destination = _parse_url(str(url.join(location)))
                        except (httpx.InvalidURL, ValueError) as exc:
                            raise ServiceError(
                                "invalid_redirect", "The redirect URL is invalid.", 502
                            ) from exc
                        if url.scheme == "https" and destination.scheme != "https":
                            raise ServiceError(
                                "insecure_redirect",
                                "An HTTPS download cannot redirect to HTTP.",
                                403,
                            )
                        url = destination
                        redirects += 1
                        continue
                    if response.status_code in {404, 410}:
                        raise ServiceError(
                            "source_not_found", "The document server could not find the file.", 404
                        )
                    if response.status_code != 200:
                        raise ServiceError(
                            "download_http_error",
                            f"The document server returned HTTP {response.status_code}.",
                            502,
                        )
                    data = _response_bytes(response, settings, deadline)
            identify_document(data, settings, filename=unquote(url.path.rsplit("/", 1)[-1]))
            return data
    except httpx.TimeoutException as exc:
        raise ServiceError("download_timeout", "The document download timed out.", 504) from exc
    except httpx.HTTPError as exc:
        raise ServiceError("download_failed", "The document could not be downloaded.", 502) from exc
