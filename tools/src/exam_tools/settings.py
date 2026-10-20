from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class ToolSettings(BaseSettings):
    """Operator tool settings. Override with EXAM_TOOLS_<NAME> environment variables."""

    CA_COMMON_NAME: str = Field("Lab Exam System Private CA", min_length=1)
    CA_VALIDITY_DAYS: int = Field(3650, gt=0)
    LEAF_VALIDITY_DAYS: int = Field(397, gt=0)
    CRL_VALIDITY_DAYS: int = Field(30, gt=0)

    model_config = SettingsConfigDict(env_prefix="EXAM_TOOLS_", env_file=".env", extra="ignore")


@lru_cache
def get_settings() -> ToolSettings:
    return ToolSettings()
