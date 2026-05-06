"""Application settings, loaded from environment variables.

All settings use the COPILOT_ prefix. See `../BUILD_PLAN.md` §"Glossary &
Identifier Model" and Phase B/C/G for the invariants behind each value.
"""

from __future__ import annotations

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

DEV_BOOTSTRAP_SECRET = "dev-copilot-bootstrap-secret"  # noqa: S105 - rejected outside local.
DEV_OAUTH_CLIENT_SECRET = "dev-secret-not-for-production"  # noqa: S105 - rejected outside local.
LOCAL_ENVIRONMENTS = frozenset({"local", "dev", "development", "test"})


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
    openemr_oauth_client_secret: str = Field(default=DEV_OAUTH_CLIENT_SECRET)
    smart_redirect_uri: str = Field(default="http://localhost:8000/smart/callback")
    smart_scopes: str = Field(
        default=(
            "openid fhirUser launch launch/patient "
            "user/Patient.read user/Observation.read user/MedicationRequest.read "
            "user/AllergyIntolerance.read user/Condition.read user/Encounter.read "
            "user/DocumentReference.read user/Binary.read"
        )
    )
    smart_session_cookie: str = Field(default="copilot_session")
    smart_cookie_secure: bool = Field(default=False)
    bootstrap_secret: str = Field(default=DEV_BOOTSTRAP_SECRET)
    environment: str = Field(default="development")
    enable_demo: bool = Field(
        default=False,
        description="Enable synthetic /demo routes. Keep disabled in production.",
    )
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
    vlm_model: str | None = Field(
        default=None,
        description="Vision model for Week 2 document extraction. Defaults to llm_model.",
    )
    vlm_detail: str = Field(default="auto", description="OpenAI image detail hint.")
    extraction_strategy_version: str = Field(default="w2_mvp_v1")
    guideline_corpus_path: str = Field(default="rag/corpus/guidelines.jsonl")
    embedding_model: str = Field(default="text-embedding-3-small")
    reranker_model: str = Field(default="local-lexical")
    phi_name_list: str = Field(
        default="",
        description="Comma-separated synthetic patient names scrubbed from external logs.",
    )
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

    def validate_runtime_settings(self) -> None:
        """Reject unsafe production auth defaults before the service starts."""
        if self.environment.strip().lower() in LOCAL_ENVIRONMENTS:
            return
        if self.bootstrap_secret == DEV_BOOTSTRAP_SECRET:
            raise ValueError("COPILOT_BOOTSTRAP_SECRET must be set in production")
        if self.openemr_oauth_client_secret == DEV_OAUTH_CLIENT_SECRET:
            raise ValueError("COPILOT_OPENEMR_OAUTH_CLIENT_SECRET must be set in production")
        if self.enable_demo:
            raise ValueError("COPILOT_ENABLE_DEMO must be false in production")


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
