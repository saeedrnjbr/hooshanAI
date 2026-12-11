"""Filename-based source resolution regression tests (no PostgreSQL required)."""
from io import BytesIO
from zipfile import ZipFile

import pytest

from app.config import Settings
from app.errors import ServiceError
from app.services.source import identify_document, resolve_version_url


def settings(**kwargs):
    return Settings(_env_file=None, file_base_url="https://files.example.org/blobs/", **kwargs)


@pytest.mark.parametrize("filename", [
    "hoozhan.zip",
    "my-project.ts",
    "sodoor",
    "not-a-hash-at-all",
    "g" * 80,
    "UpperCase.ZIP",
])
def test_source_is_opaque_filename(filename):
    assert resolve_version_url(filename, settings()) == "https://files.example.org/blobs/" + filename


def test_filename_can_be_nested_relative_path():
    assert resolve_version_url("folder/hoozhan.zip", settings()) == "https://files.example.org/blobs/folder/hoozhan.zip"


def test_file_base_url_is_required():
    with pytest.raises(ServiceError) as error:
        resolve_version_url("hoozhan.zip", Settings(_env_file=None, file_base_url=""))
    assert error.value.code == "file_base_url_missing"


@pytest.mark.parametrize("filename", ["../secret", "", "/etc/passwd", "a\\b", "file.zip?token=abc", "a#b", "folder//bad", "a/../secret", "https://attacker.example/file"])
def test_unsafe_filename_is_rejected(filename):
    with pytest.raises(ServiceError):
        resolve_version_url(filename, settings())


def test_repository_zip_without_file_name_is_not_docx():
    output = BytesIO()
    with ZipFile(output, "w") as z:
        z.writestr("src/main.py", "def hello(): return 42\n")
    data = output.getvalue()
    assert identify_document(data, settings(), filename="sodoor") == "repo_zip"
    assert identify_document(data, settings(), filename="hoozhan.zip") == "repo_zip"
