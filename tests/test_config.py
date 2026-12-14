from datetime import time

import pytest

from app.config import ConfigError, load_settings, parse_media_kinds, parse_post_times


def test_parse_media_kinds():
    assert parse_media_kinds("image, Video,image") == ("image", "video")
    assert parse_media_kinds("") == ()
    with pytest.raises(ConfigError):
        parse_media_kinds("image,gif")


@pytest.mark.parametrize("raw", ["-1", "daily", "1.5"])
def test_paper_every_days_must_be_a_whole_number(settings, raw):
    env = {
        "LINKEDIN_CLIENT_ID": "a",
        "LINKEDIN_CLIENT_SECRET": "b",
        "PUBLIC_BASE_URL": "http://localhost:8000",
        "ADMIN_KEY": "test-admin-key-0123456789",
        "TIMEZONE": "Africa/Lagos",
        "AWS_REGION": "us-east-1",
        "AWS_BEARER_TOKEN_BEDROCK": "k",
    }
    assert load_settings(env).paper_every_days == 1
    with pytest.raises(ConfigError):
        load_settings({**env, "PAPER_EVERY_DAYS": raw})


def test_media_is_off_without_a_pexels_key(settings):
    assert settings.media_kinds == ("image", "video")
    assert settings.media_enabled is False


def test_settings_defaults(settings):
    assert settings.post_times == (time(7, 0), time(14, 0))
    assert settings.redirect_uri == "https://poster.example.com/auth/callback"
    assert settings.posting_enabled is True
    assert settings.bedrock_model_id == "anthropic.claude-opus-5-5"


def test_load_settings_lists_every_missing_variable():
    with pytest.raises(ConfigError) as error:
        load_settings({"LINKEDIN_CLIENT_ID": "x"})
    assert "TIMEZONE" in str(error.value)
    assert "ADMIN_KEY" in str(error.value)
    assert "LINKEDIN_CLIENT_ID" not in str(error.value)


@pytest.mark.parametrize("raw", ["7am", "25:00", "", "07:00,noon"])
def test_parse_post_times_rejects_bad_input(raw):
    with pytest.raises(ConfigError):
        parse_post_times(raw)


def test_parse_post_times_sorts_and_dedupes():
    assert parse_post_times("15:00, 07:00,15:00") == (time(7, 0), time(15, 0))
