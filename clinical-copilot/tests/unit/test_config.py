"""Unit coverage for production-sensitive configuration validation."""

from __future__ import annotations

import pytest

from app.config import DEV_BOOTSTRAP_SECRET, DEV_OAUTH_CLIENT_SECRET, Settings


def test_local_environment_allows_development_defaults() -> None:
    settings = Settings(environment="development")

    settings.validate_runtime_settings()


def test_production_rejects_default_bootstrap_secret() -> None:
    settings = Settings(
        environment="production",
        bootstrap_secret=DEV_BOOTSTRAP_SECRET,
        openemr_oauth_client_secret="prod-oauth-secret",
    )

    with pytest.raises(ValueError, match="COPILOT_BOOTSTRAP_SECRET"):
        settings.validate_runtime_settings()


def test_production_rejects_default_oauth_client_secret() -> None:
    settings = Settings(
        environment="production",
        bootstrap_secret="prod-bootstrap-secret",
        openemr_oauth_client_secret=DEV_OAUTH_CLIENT_SECRET,
    )

    with pytest.raises(ValueError, match="COPILOT_OPENEMR_OAUTH_CLIENT_SECRET"):
        settings.validate_runtime_settings()


def test_production_rejects_demo_routes() -> None:
    settings = Settings(
        environment="production",
        bootstrap_secret="prod-bootstrap-secret",
        openemr_oauth_client_secret="prod-oauth-secret",
        enable_demo=True,
    )

    with pytest.raises(ValueError, match="COPILOT_ENABLE_DEMO"):
        settings.validate_runtime_settings()
