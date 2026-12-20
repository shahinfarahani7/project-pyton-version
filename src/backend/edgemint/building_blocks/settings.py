from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="EDGEMINT_",
        env_file=".env",
        extra="ignore",
        case_sensitive=False,
    )

    environment: Literal["development", "test", "staging", "production"] = "development"
    database_url: str | None = None
    service_name: str = "unknown"
    contract_version: str = "5.0.0"
    jwt_issuer: str | None = None
    jwt_signing_secret: str | None = None
    assignment_capability_secret: str | None = None
    assignment_capability_required: bool = False
    jwt_audience: str = "edgemint"
    allow_insecure_development_tokens: bool = False
    websocket_heartbeat_seconds: int = 20
    websocket_ack_timeout_seconds: int = 30
    websocket_max_in_flight: int = 256
    file_max_upload_bytes: int = 52_428_800
    file_signed_url_ttl_seconds: int = 900
    file_storage_backend: Literal["memory", "s3"] = "memory"
    s3_bucket: str | None = None
    s3_kms_key_id: str | None = None
    task_admission_max_drafts: int = 256
    worker_challenge_ttl_seconds: int = 300
    worker_session_ttl_seconds: int = 2_592_000
    worker_heartbeat_interval_seconds: int = 20
    worker_attestation_ttl_hours: int = 24
    worker_consent_policy_version: str = "2026-q3-v1"
    worker_resource_reservations_enabled: bool = True
    worker_exclusive_group_enforcement_enabled: bool = True
    worker_per_class_budget_enforcement_enabled: bool = True
    worker_cpu_enforcement_certification_required: bool = False
    router_bypass_hard_eligibility_filter: bool = False
    worker_registry_workspace_id: str | None = None
    model_registry_workspace_id: str | None = None
    model_signing_secret: str | None = None
    model_chunk_size_bytes: int = 4_194_304
    model_approved_licenses: str = "Apache-2.0,MIT,BSD-3-Clause"
    lease_credential_encryption_key: str | None = None
    catalog_closure_mode: Literal["warn_only", "baseline", "strict"] = "baseline"
    worker_api_public_base_url: str = "http://worker-gateway:8080"
    operations_admin_emails: str | None = None
    worker_app_release_version_name: str | None = None
    worker_app_release_version_code: int | None = None
    worker_app_release_apk_path: str | None = None
    worker_app_release_sha256: str | None = None
    worker_app_release_notes: str | None = None
    worker_app_release_mandatory: bool = False
    worker_model_release_version_id: str | None = None
    worker_model_release_sha256: str | None = None
    worker_model_release_file_name: str | None = None
    worker_model_release_notes: str | None = None
    settings_encryption_key: str | None = None
    customer_portal_public_url: str | None = None
    otp_expose_dev_code: bool = False
    # Same defaults as edgemint.security.api_key_rate_limit.
    api_key_rate_limit: int = Field(default=60, ge=1, le=100_000)
    api_key_rate_window_seconds: int = Field(default=60, ge=1, le=86_400)
    # API-key task submission stays open until the phone stores a result.
    # 0 returns the queued task immediately. The portal proxy read timeout must stay above this.
    api_key_task_wait_seconds: int = Field(default=240, ge=0, le=600)

    @field_validator(
        "worker_app_release_version_name",
        "worker_app_release_apk_path",
        "worker_app_release_sha256",
        "worker_app_release_notes",
        "worker_model_release_version_id",
        "worker_model_release_sha256",
        "worker_model_release_file_name",
        "worker_model_release_notes",
        mode="before",
    )
    @classmethod
    def blank_release_string_is_unset(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("worker_app_release_version_code", mode="before")
    @classmethod
    def blank_release_version_code_is_unset(cls, value: object) -> object:
        if value == "":
            return None
        return value

    @field_validator("worker_app_release_mandatory", "otp_expose_dev_code", mode="before")
    @classmethod
    def blank_release_mandatory_is_false(cls, value: object) -> object:
        if value is None or value == "":
            return False
        return value

    @model_validator(mode="after")
    def reject_insecure_production_configuration(self) -> Settings:
        if self.environment in {"staging", "production"} and self.allow_insecure_development_tokens:
            raise ValueError("INSECURE_DEVELOPMENT_TOKENS_FORBIDDEN")
        if self.environment in {"staging", "production"} and self.otp_expose_dev_code:
            raise ValueError("OTP_DEV_CODE_EXPOSURE_FORBIDDEN")
        return self

    def require_database_url(self) -> str:
        if not self.database_url:
            raise RuntimeError("EDGEMINT_DATABASE_URL_REQUIRED")
        return self.database_url


@lru_cache
def get_settings() -> Settings:
    return Settings()
