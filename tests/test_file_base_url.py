import pytest
from pydantic import ValidationError
from app.config import Settings
from app.errors import ServiceError
from app.services.source import resolve_document_url


def test_relative_path_resolves_under_base():
    settings = Settings(_env_file=None, file_base_url="https://files.example.org/uploads/")
    assert resolve_document_url("policies/health.pdf", settings) == "https://files.example.org/uploads/policies/health.pdf"
    assert resolve_document_url("گزارش/نمونه.xlsx", settings).startswith("https://files.example.org/uploads/%DA")


def test_legacy_absolute_url_is_supported():
    settings = Settings(_env_file=None, file_base_url="https://files.example.org/uploads/")
    assert resolve_document_url("https://legacy.example.com/a.docx?token=redacted", settings) == "https://legacy.example.com/a.docx?token=redacted"


@pytest.mark.parametrize("path", ["../secret", "a/../../other.pdf", "/etc/passwd", "//evil.example/x", "https:bad", "x\\y", "a/%2e%2e/a.pdf", "a?query=1", "a//b", "a/./b"])
def test_relative_path_rejects_bad_segments(path):
    settings = Settings(_env_file=None, file_base_url="https://files.example.org/uploads/")
    with pytest.raises(ServiceError):
        resolve_document_url(path, settings)


def test_relative_path_requires_base():
    with pytest.raises(ServiceError, match="FILE_BASE_URL"):
        resolve_document_url("a.pdf", Settings(_env_file=None, file_base_url=""))


def test_invalid_base_url_rejected():
    with pytest.raises(ValidationError):
        Settings(_env_file=None, file_base_url="https://username:pass@files.example.org/a/")
