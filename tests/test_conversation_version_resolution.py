"""Execute the production version-ID validator in isolation without a database.

The CI runtime for these tests needs only the Python standard library.
"""
import ast
from pathlib import Path
from uuid import UUID

import pytest


class FakeServiceError(Exception):
    def __init__(self, code, message, status_code):
        self.code = code
        self.message = message
        self.status_code = status_code
        super().__init__(message)


class FakeField:
    def in_(self, values):
        return values


class FakeDocumentVersion:
    id = FakeField()


def fake_select(column):
    assert column is FakeDocumentVersion.id

    class Statement:
        def where(self, values):
            self.values = values
            return self

    return Statement()


class FakeSession:
    def __init__(self, existing):
        self.existing = existing
        self.selected = None

    def exec(self, statement):
        self.selected = statement.values
        matches = [value for value in statement.values if value in self.existing]

        class Result:
            def all(self):
                return matches

        return Result()


def validator():
    path = Path(__file__).resolve().parents[1] / "app/services/chat_history.py"
    tree = ast.parse(path.read_text())
    node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_version_ids")
    code = compile(ast.Module(body=[node], type_ignores=[]), str(path), "exec")
    namespace = {"UUID": UUID, "Session": object, "DocumentVersion": FakeDocumentVersion,
                 "select": fake_select, "ServiceError": FakeServiceError}
    exec(code, namespace)
    return namespace["_version_ids"]


def test_accepts_indexed_version_id():
    version = UUID("00106adb-ad9a-490e-a6bc-8649f9475263")
    session = FakeSession({version})
    assert validator()(session, [version]) == [str(version)]
    assert session.selected == [version]


def test_rejects_parent_document_id_instead_of_version_id():
    version = UUID("00106adb-ad9a-490e-a6bc-8649f9475263")
    parent_document = UUID("01a25a84-0b1c-7ebc-b118-c4cec034181e")
    with pytest.raises(FakeServiceError) as error:
        validator()(FakeSession({version}), [parent_document])
    assert error.value.code == "invalid_document_version_ids"
    assert error.value.status_code == 422
    assert str(parent_document) in error.value.message


def test_no_document_ids_is_valid_plain_chat():
    assert validator()(FakeSession(set()), []) == []


def test_deduplicates_version_ids():
    version = UUID("00106adb-ad9a-490e-a6bc-8649f9475263")
    assert validator()(FakeSession({version}), [version, version]) == [str(version)]
