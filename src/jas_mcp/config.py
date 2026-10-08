"""환경변수 기반 설정.

로컬에서는 프로젝트 루트의 .env 를 읽고, 컨테이너에서는 주입된 환경변수를 그대로 쓴다.
"""

import os
from dataclasses import dataclass
from typing import Literal

from dotenv import load_dotenv

load_dotenv()

Transport = Literal["stdio", "streamable-http"]


@dataclass(frozen=True)
class Settings:
    database_url: str
    transport: Transport
    host: str
    port: int
    db_pool_max: int


def load_settings() -> Settings:
    database_url = os.getenv("DATABASE_URL")
    if not database_url:
        raise RuntimeError("DATABASE_URL 환경변수가 없습니다. .env.example 을 복사해 .env 를 만들어 주세요.")

    transport = os.getenv("MCP_TRANSPORT", "streamable-http")
    if transport not in ("stdio", "streamable-http"):
        raise RuntimeError(f"MCP_TRANSPORT 는 stdio 또는 streamable-http 여야 합니다: {transport}")

    return Settings(
        database_url=database_url,
        transport=transport,
        host=os.getenv("MCP_HOST", "127.0.0.1"),
        port=int(os.getenv("MCP_PORT", "8000")),
        db_pool_max=int(os.getenv("DB_POOL_MAX", "5")),
    )
