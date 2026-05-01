"""Application settings, loaded from environment variables.

All settings use the COPILOT_ prefix. See `../BUILD_PLAN.md` §"Glossary &
Identifier Model" and Phase B/C/G for the invariants behind each value.
"""

from __future__ import annotations

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_prefix="COPILOT_",
        extra="ignore",
        case_sensitive=False,
    )

    openemr_fhir_url: str = Field(default="http://openemr/apis/default/fhir")
    openemr_oauth_issuer: str = Field(default="http://openemr/oauth2/default")
    openemr_oauth_introspection_url: str = Field(default="http://openemr/oauth2/default/introspect")
    openemr_oauth_authorization_url: str = Field(default="http://openemr/oauth2/default/authorize")
    openemr_oauth_token_url: str = Field(default="http://openemr/oauth2/default/token")
    openemr_oauth_audience: str = Field(default="http://openemr/apis/default/fhir")
    openemr_oauth_client_id: str = Field(default="clinical-copilot")
    openemr_oauth_client_secret: str = Field(default="dev-secret-not-for-production")
    smart_redirect_uri: str = Field(default="http://localhost:8000/smart/callback")
    smart_scopes: str = Field(
        default=(
            "openid fhirUser launch launch/patient "
            "user/Patient.read user/Observation.read user/MedicationRequest.read "
            "user/AllergyIntolerance.read user/Condition.read user/Encounter.read "
            "user/DocumentReference.read"
        )
    )
    smart_session_cookie: str = Field(default="copilot_session")
    smart_cookie_secure: bool = Field(default=False)
    bootstrap_secret: str = Field(default="dev-copilot-bootstrap-secret")
    cors_allowed_origins: list[str] = Field(
        default_factory=lambda: [
            "https://openemr-production-7eba.up.railway.app",
            "http://localhost:8300",
            "https://localhost:9300",
        ]
    )
    openemr_timezone: str = Field(
        default="UTC",
        description=(
            "OpenEMR-configured timezone. All 'today' comparisons use this, not "
            "the MariaDB server clock and not UTC."
        ),
    )

    mariadb_dsn: str = Field(
        default="mysql://copilot_readonly:copilot_dev_password@mysql:3306/openemr"
    )
    postgres_dsn: str = Field(
        default="postgres://copilot:copilot_dev_password@postgres:5432/copilot_audit"
    )

    llm_model: str = Field(default="gpt-4o")
    llm_api_key: str | None = None
    braintrust_api_key: str | None = None
    tool_iteration_cap: int = Field(
        default=6,
        description=(
            "Max ReAct iterations the tool-selection LLM may run per request "
            "(BUILD_PLAN §H.2). Exceeding the cap fails the request with "
            "reason='tool_iteration_cap'."
        ),
    )

    fallback_queue_path: str = Field(default="/var/lib/copilot/fallback.db")
    fallback_queue_key: str | None = Field(
        default=None,
        description="Base64-encoded Fernet key. Required before audit fallback writes.",
    )

    # H.4: SQLite-backed LangGraph checkpointer. The same Docker volume that
    # backs the audit fallback queue covers this file (one less volume to
    # manage); set to a different path or volume in production to isolate.
    checkpointer_path: str = Field(default="/var/lib/copilot/checkpointer.db")


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
