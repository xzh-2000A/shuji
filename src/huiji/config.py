"""环境配置：密钥只从环境读取，不写入源码或运行记录。"""
from __future__ import annotations

from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]


class HuijiSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(PROJECT_ROOT / ".env"),
        env_file_encoding="utf-8",
        env_prefix="HUIJI_",
        extra="ignore",
    )

    model: str = Field(default="", description="OpenAI-compatible model name")
    model_base_url: str = Field(default="", description="Authorized OpenAI-compatible endpoint")
    model_api_key: str = Field(default="", repr=False, description="Secret; never logged")
    model_temperature: float = 0.0
    model_timeout: int = 180
    trace_stdout: bool = False

    @property
    def model_configured(self) -> bool:
        return bool(self.model.strip() and self.model_base_url.strip() and self.model_api_key.strip())

    def safe_summary(self) -> dict[str, object]:
        return {
            "configured": self.model_configured,
            "model": self.model or None,
            "base_url": self.model_base_url or None,
            "api_key_present": bool(self.model_api_key),
            "temperature": self.model_temperature,
            "timeout_seconds": self.model_timeout,
        }
