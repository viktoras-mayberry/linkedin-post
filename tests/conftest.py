import pytest

from app.config import load_settings
from app.store import Store


@pytest.fixture
def settings(tmp_path):
    profile = tmp_path / "profile.md"
    profile.write_text("I am an AI/ML Engineer and a Data Scientist.", encoding="utf-8")
    return load_settings(
        {
            "LINKEDIN_CLIENT_ID": "client-id",
            "LINKEDIN_CLIENT_SECRET": "client-secret",
            "PUBLIC_BASE_URL": "https://poster.example.com/",
            "ADMIN_KEY": "test-admin-key-0123456789",
            "TIMEZONE": "Africa/Lagos",
            "AWS_REGION": "us-east-1",
            "AWS_BEARER_TOKEN_BEDROCK": "test-bedrock-key",
            # Paper posts are switched on by the tests that cover them.
            "PAPER_EVERY_DAYS": "0",
            "DATA_DIR": str(tmp_path / "data"),
            "PROFILE_PATH": str(profile),
        }
    )


@pytest.fixture
def store(settings):
    return Store(settings.data_dir / "state.json")
