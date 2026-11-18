import os
from typing import Literal

from pydantic import BaseModel, Field, SecretStr, field_validator


def enabled(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in {"1", "true", "yes", "on"}


class Settings(BaseModel):
    database_url: str = Field(
        default_factory=lambda: os.environ.get(
            "BL_DATABASE_URL",
            "postgresql+psycopg://bianliang@127.0.0.1:5433/bianliang_dev",
        )
    )
    timezone: Literal["Asia/Shanghai"] = "Asia/Shanghai"
    maintainer_token: SecretStr = Field(default_factory=lambda: SecretStr(os.environ.get("BL_MAINTAINER_TOKEN", "")), repr=False)
    amap_web_service_key: SecretStr = Field(default_factory=lambda: SecretStr(os.environ.get("AMAP_WEB_SERVICE_KEY", "")), repr=False)
    amap_js_key: SecretStr = Field(default_factory=lambda: SecretStr(os.environ.get("AMAP_JS_KEY", "")), repr=False)
    amap_js_security_code: SecretStr = Field(default_factory=lambda: SecretStr(os.environ.get("AMAP_JS_SECURITY_CODE", "")), repr=False)
    qweather_api_key: SecretStr = Field(default_factory=lambda: SecretStr(os.environ.get("QWEATHER_API_KEY", "")), repr=False)
    qweather_api_host: str = Field(default_factory=lambda: os.environ.get("QWEATHER_API_HOST", ""), validate_default=True)
    qweather_enabled: bool = Field(default_factory=lambda: enabled("QWEATHER_ENABLED"))
    flyai_api_key: SecretStr = Field(default_factory=lambda: SecretStr(os.environ.get("FLYAI_API_KEY", "")), repr=False)
    flyai_enabled: bool = Field(default_factory=lambda: enabled("FLYAI_ENABLED"))
    flyai_cli_path: str = Field(default_factory=lambda: os.environ.get("FLYAI_CLI_PATH", ""))
    amap_qps: float = Field(default_factory=lambda: float(os.environ.get("BL_AMAP_QPS", "3")), gt=0, allow_inf_nan=False)
    provider_timeout_seconds: float = Field(default_factory=lambda: float(os.environ.get("BL_PROVIDER_TIMEOUT_SECONDS", "8")), gt=0, allow_inf_nan=False)

    @field_validator("qweather_api_host")
    @classmethod
    def normalize_qweather_host(cls, host: str) -> str:
        host = host.strip().lower()
        return host.removeprefix("https://").rstrip("/") if host.startswith("https://") else host
