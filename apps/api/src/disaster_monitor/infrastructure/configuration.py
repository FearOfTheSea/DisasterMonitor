"""Environment-backed infrastructure settings."""

from pathlib import Path
from typing import Self
from urllib.parse import urlsplit

from pydantic import Field, HttpUrl, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_ENV_FILE_LOCATIONS = (".env", "apps/api/.env")
_DEFAULT_APPROVED_WEB_SOURCES = (
    Path(__file__).resolve().parent
    / "news"
    / "resources"
    / "approved_publishers.v1.json"
)


class Settings(BaseSettings):
    """Configuration required to run the local API."""

    app_name: str = Field(default="Disaster Monitor API", min_length=1)
    allowed_origins: str = "http://localhost:3000,http://127.0.0.1:3000"
    require_hosted_https: bool = False
    model_provider: str = Field(default="openai-compatible", min_length=1)
    model_base_url: str = "https://api.openai.com/v1"
    model_api_key: SecretStr | None = Field(default=None, repr=False)
    model_name: str = "gpt-4o-mini"
    model_vision_name: str | None = None
    model_timeout_seconds: float = Field(default=60.0, gt=0, le=300)
    model_max_tokens: int = Field(default=512, ge=32, le=4096)
    ollama_base_url: str = Field(default="http://localhost:11434", min_length=1)
    ollama_model: str = Field(default="qwen3:4b-instruct-2507-q4_K_M", min_length=1)
    ollama_timeout_seconds: float = Field(default=60.0, gt=0, le=300)
    ollama_max_tokens: int = Field(default=512, ge=32, le=4096)
    specialist_llm_enabled: bool = False
    specialist_model_call_limit: int = Field(default=2, ge=0, le=2)
    long_term_memory_enabled: bool = False
    ollama_vision_model: str = Field(default="qwen3-vl:2b", min_length=1)
    ollama_vision_timeout_seconds: float = Field(default=180.0, gt=0, le=600)
    ollama_vision_max_tokens: int = Field(default=384, ge=64, le=2048)
    disaster_provider_timeout_seconds: float = Field(default=10.0, gt=0, le=60)
    gdacs_provider_timeout_seconds: float = Field(default=30.0, gt=0, le=60)
    disaster_provider_max_response_bytes: int = Field(
        default=1_000_000, ge=10_000, le=5_000_000
    )
    weather_alert_max_response_bytes: int = Field(
        default=3_000_000, ge=100_000, le=5_000_000
    )
    weather_alert_max_records: int = Field(default=500, ge=1, le=500)
    noaa_tsunami_warnings_enabled: bool = True
    meteoalarm_country_feeds: str = ""
    cdse_stac_url: str = "https://stac.dataspace.copernicus.eu/v1/search"
    cdse_process_url: str = "https://sh.dataspace.copernicus.eu/process/v1"
    cdse_token_url: str = (
        "https://identity.dataspace.copernicus.eu/auth/realms/CDSE/"
        "protocol/openid-connect/token"
    )
    cdse_client_id: SecretStr | None = Field(default=None, repr=False)
    cdse_client_secret: SecretStr | None = Field(default=None, repr=False)
    ground_imagery_enabled: bool = True
    evidence_dataset_manifest: Path | None = None
    incident_identity_store_path: Path = Path("data/incidents/identities.json")
    discovery_scan_store_path: Path = Path("data/discovery-scans")
    discovery_collection_path: Path = Path("data/discovery-collection.sqlite")
    discovery_page_budget: int = Field(default=28, ge=1, le=200)
    discovery_metadata_request_limit: int | None = Field(default=None, ge=1, le=1200)
    discovery_pass_seconds: float = Field(default=180, ge=10, le=600)
    discovery_capacity_records: int = Field(default=20_000, ge=100, le=100_000)
    discovery_storage_max_bytes: int = Field(
        default=512 * 1024 * 1024, ge=16 * 1024 * 1024, le=4 * 1024 * 1024 * 1024
    )
    discovery_place_endpoint: str | None = None
    discovery_place_cache_path: Path = Path("data/geography/mention-places.json")
    ground_imagery_catalog_max_response_bytes: int = Field(
        default=8_000_000, ge=10_000, le=8_388_608
    )
    ground_imagery_process_max_response_bytes: int = Field(
        default=128 * 1024 * 1024, ge=1_000_000, le=256 * 1024 * 1024
    )
    ground_imagery_storage_root: Path = Path("data/ground-imagery")
    ground_imagery_storage_budget_bytes: int = Field(
        default=20 * 1024**3, ge=1_000_000, le=100 * 1024**3
    )
    ground_imagery_job_lease_seconds: int = Field(default=300, ge=30, le=3_600)
    ground_imagery_budget_units_per_hour: int = Field(default=100, ge=1, le=10_000)
    ground_imagery_retention_days: int = Field(default=30, ge=1, le=3650)
    event_media_enabled: bool = True
    event_media_noncommercial_use: bool = False
    event_media_target_count: int = Field(default=72, ge=1, le=180)
    event_media_candidate_limit: int = Field(default=12, ge=3, le=30)
    event_media_max_image_bytes: int = Field(
        default=3_000_000, ge=100_000, le=10_000_000
    )
    event_media_store_maximum_bytes: int = Field(
        default=24_000_000, ge=3_000_000, le=100_000_000
    )
    event_media_blob_root: Path = Path("data/event-media/blobs")
    reliefweb_app_name: str | None = None
    hdx_hapi_app_identifier: SecretStr | None = Field(default=None, repr=False)
    iom_dtm_api_url: str | None = None
    iom_dtm_subscription_key: SecretStr | None = Field(default=None, repr=False)
    field_media_root: Path = Path("data/field-reports/media")
    field_report_store_path: Path = Path("data/field-reports/reports.json")
    operator_workspace_store_path: Path = Path("data/operator-workspace/workspace.json")
    field_media_retention_days: int = Field(default=30, ge=1, le=365)
    field_media_maximum_bytes: int = Field(
        default=100_000_000, ge=1_000_000, le=2_000_000_000
    )
    self_hosted_osrm_url: str | None = None
    self_hosted_osrm_data_version: str | None = None
    news_sensing_enabled: bool = True
    gdelt_news_enabled: bool = True
    gdelt_archive_enabled: bool = Field(
        default=False,
        description=(
            "Enable bounded public GDELT headline-archive traversal. Historical "
            "cold scans can require thousands of requests and remain resumable."
        ),
    )
    gdelt_gkg_enabled: bool = Field(
        default=False,
        description=(
            "Enable bounded GDELT GKG body-theme archive leads. Cold historical "
            "scans require thousands of multi-megabyte requests and remain resumable."
        ),
    )
    bing_news_rss_enabled: bool = Field(
        default=False,
        description=(
            "Enable RSS discovery and additional photograph search only for use "
            "covered by the RSS provider's permissions."
        ),
    )
    google_news_rss_enabled: bool = False
    wikipedia_news_enabled: bool = True
    news_feed_timeout_seconds: float = Field(default=15.0, gt=0, le=60)
    approved_web_source_registry_path: Path | None = _DEFAULT_APPROVED_WEB_SOURCES
    nasa_firms_map_key: SecretStr | None = Field(default=None, repr=False)
    operational_database_url: SecretStr | None = Field(default=None, repr=False)
    operational_blob_root: Path = Path("data/operational/blobs")
    operational_auto_migrate: bool = True
    scheduled_monitoring_enabled: bool = False
    country_catalog_root: Path = Path("data/geography")
    country_catalog_automatic_updates: bool = True
    country_catalog_update_timeout_seconds: float = Field(default=60.0, gt=0, le=300)
    country_catalog_max_response_bytes: int = Field(
        default=10_000_000, ge=1_000_000, le=50_000_000
    )
    country_catalog_retry_hours: int = Field(default=6, ge=1, le=168)
    trusted_operator_identity_enabled: bool = False
    trusted_operator_identity_header: str = Field(
        default="x-disastermonitor-operator", pattern=r"^[a-z0-9-]+$"
    )

    model_config = SettingsConfigDict(
        env_file=_ENV_FILE_LOCATIONS,
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
        hide_input_in_errors=True,
    )

    @field_validator(
        "cdse_client_id",
        "cdse_client_secret",
        "hdx_hapi_app_identifier",
        "iom_dtm_subscription_key",
        "nasa_firms_map_key",
    )
    @classmethod
    def optional_provider_secret(cls, value: SecretStr | None) -> SecretStr | None:
        return value if value and value.get_secret_value().strip() else None

    @model_validator(mode="after")
    def validate_hosted_settings(self) -> Self:
        if not self.require_hosted_https:
            return self
        if not self.model_api_key or not self.model_api_key.get_secret_value().strip():
            raise ValueError("Hosted operation requires a model API key.")
        if not self.model_name.strip() or self.model_provider != "openai-compatible":
            raise ValueError("Configure an OpenAI-compatible hosted model.")
        if bool(self.cdse_client_id) != bool(self.cdse_client_secret):
            raise ValueError("Configure both CDSE client credentials together.")
        if bool(self.iom_dtm_api_url) != bool(self.iom_dtm_subscription_key):
            raise ValueError("Configure the IOM DTM endpoint and key together.")
        endpoints = [self.allowed_origins, self.model_base_url]
        if self.iom_dtm_api_url:
            endpoints.append(self.iom_dtm_api_url)
        for address in endpoints:
            parsed = urlsplit(address)
            if (
                not address.startswith("https://")
                or not parsed.hostname
                or parsed.username is not None
                or any(char.isspace() or char in ",?#\\" for char in address)
                or HttpUrl(address).scheme != "https"
            ):
                raise ValueError(
                    "Configure HTTPS endpoints without embedded credentials."
                )
        if urlsplit(self.allowed_origins).path:
            raise ValueError("The hosted origin must not include a path.")
        return self

    @property
    def cors_origins(self) -> list[str]:
        """Return comma-separated browser origins as a clean list."""
        return [
            origin.strip()
            for origin in self.allowed_origins.split(",")
            if origin.strip()
        ]

    @property
    def meteoalarm_countries(self) -> tuple[str, ...]:
        """Return explicitly configured public MeteoAlarm country feed names."""
        return tuple(
            dict.fromkeys(
                country.strip().casefold()
                for country in self.meteoalarm_country_feeds.split(",")
                if country.strip()
            )
        )
