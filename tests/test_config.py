import pytest
from pydantic import ValidationError

from app.config import Settings


def test_automatic_database_setup_defaults_on_and_can_be_disabled(monkeypatch):
    monkeypatch.delenv("AUTO_INIT_DB", raising=False)
    assert Settings(_env_file=None).auto_init_db is True
    monkeypatch.setenv("AUTO_INIT_DB", "false")
    assert Settings(_env_file=None).auto_init_db is False


def test_parent_budget_cannot_be_smaller_than_child_budget():
    with pytest.raises(ValidationError, match="PARENT_TOKENS must be at least CHILD_TOKENS"):
        Settings(_env_file=None, child_tokens=512, parent_tokens=400)


@pytest.mark.parametrize("overlap", [128, 200])
def test_overlap_must_allow_forward_progress(overlap):
    with pytest.raises(ValidationError, match="OVERLAP_TOKENS must be less than half"):
        Settings(_env_file=None, child_tokens=256, parent_tokens=1024, overlap_tokens=overlap)


def test_zero_overlap_and_equal_parent_child_budgets_are_valid():
    settings = Settings(_env_file=None, child_tokens=256, parent_tokens=256, overlap_tokens=0)
    assert settings.overlap_tokens == 0
    assert settings.child_tokens == settings.parent_tokens


@pytest.mark.parametrize(
    "url",
    [
        "sqlite:///test.db",
        "postgresql://user:pass@localhost/db",
        "postgresql+asyncpg://user:pass@localhost/db",
    ],
)
def test_database_url_matches_the_supported_sync_postgresql_driver(url):
    with pytest.raises(ValidationError, match=r"DATABASE_URL must use postgresql\+psycopg"):
        Settings(_env_file=None, database_url=url)


def test_settings_hide_database_password_and_api_key_in_representation():
    settings = Settings(
        _env_file=None,
        database_url="postgresql+psycopg://user:never-print-password@localhost/db",
        api_key="never-print-api-key",
    )
    assert "never-print-password" not in repr(settings)
    assert "never-print-api-key" not in repr(settings)
    assert settings.api_key.get_secret_value() == "never-print-api-key"


def test_model_validation_errors_hide_local_and_provider_api_keys():
    with pytest.raises(
        ValidationError, match="PARENT_TOKENS must be at least CHILD_TOKENS"
    ) as error:
        Settings(
            _env_file=None,
            api_key="synthetic-local-api-key",
            ai_api_key="synthetic-provider-api-key",
            child_tokens=512,
            parent_tokens=400,
        )
    message = str(error.value)
    assert "synthetic-local-api-key" not in message
    assert "synthetic-provider-api-key" not in message
    # Pydantic may truncate long input values, so reject even partial input dumps.
    assert "input_value=" not in message


def test_environment_configures_download_and_chunk_budgets(monkeypatch):
    monkeypatch.setenv("DOWNLOAD_CONNECT_TIMEOUT", "9")
    monkeypatch.setenv("CHILD_TOKENS", "256")
    monkeypatch.setenv("PARENT_TOKENS", "1024")
    monkeypatch.setenv("OVERLAP_TOKENS", "24")
    settings = Settings(_env_file=None)
    assert settings.download_connect_timeout == 9
    assert (settings.child_tokens, settings.parent_tokens, settings.overlap_tokens) == (
        256,
        1024,
        24,
    )


@pytest.mark.parametrize(
    "name,value",
    [
        ("child_tokens", 127),
        ("max_file_bytes", 0),
        ("max_uncompressed_bytes", 0),
        ("max_zip_entries", 0),
        ("max_chunks", 0),
        ("download_connect_timeout", 0),
        ("download_read_timeout", 0),
        ("download_total_timeout", 0),
        ("download_max_redirects", -1),
    ],
)
def test_resource_limits_cannot_be_disabled_with_zero_or_invalid_values(name, value):
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **{name: value})
