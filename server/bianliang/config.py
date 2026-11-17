import os
from typing import Literal

from pydantic import BaseModel, Field


class Settings(BaseModel):
    database_url: str = Field(
        default_factory=lambda: os.environ.get(
            "BL_DATABASE_URL",
            "postgresql+psycopg://bianliang@127.0.0.1:5433/bianliang_dev",
        )
    )
    timezone: Literal["Asia/Shanghai"] = "Asia/Shanghai"
