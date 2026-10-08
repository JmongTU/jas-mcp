"""환경변수 기반 설정.

로컬에서는 프로젝트 루트의 .env 를 읽고, 컨테이너에서는 주입된 환경변수를 그대로 쓴다.
Claude API 키(ANTHROPIC_API_KEY)는 Anthropic SDK 가 환경변수에서 직접 읽는다.
"""

import os
from dataclasses import dataclass
from typing import Literal

from dotenv import load_dotenv

load_dotenv()

Transport = Literal["stdio", "streamable-http"]
Effort = Literal["low", "medium", "high", "xhigh", "max"]


@dataclass(frozen=True)
class Settings:
    database_url: str
    transport: Transport
    host: str
    port: int
    db_pool_max: int
    claude_model: str
    claude_effort: Effort
    recommend_deadline_sec: float
    mcp_server_url: str | None
    recommend_api_token: str | None


def load_settings() -> Settings:
    database_url = os.getenv("DATABASE_URL")
    if not database_url:
        raise RuntimeError("DATABASE_URL 환경변수가 없습니다. .env.example 을 복사해 .env 를 만들어 주세요.")

    transport = os.getenv("MCP_TRANSPORT", "streamable-http")
    if transport not in ("stdio", "streamable-http"):
        raise RuntimeError(f"MCP_TRANSPORT 는 stdio 또는 streamable-http 여야 합니다: {transport}")

    effort = os.getenv("CLAUDE_EFFORT", "low")
    if effort not in ("low", "medium", "high", "xhigh", "max"):
        raise RuntimeError(f"CLAUDE_EFFORT 값이 올바르지 않습니다: {effort}")

    return Settings(
        database_url=database_url,
        transport=transport,
        host=os.getenv("MCP_HOST", "127.0.0.1"),
        port=int(os.getenv("MCP_PORT", "8000")),
        db_pool_max=int(os.getenv("DB_POOL_MAX", "5")),
        claude_model=os.getenv("CLAUDE_MODEL", "claude-opus-5-5"),
        claude_effort=effort,
        # BE 타임아웃(10초)보다 짧게 잡아서, BE 가 끊기 전에 '추천 실패' 응답을 돌려준다
        recommend_deadline_sec=float(os.getenv("RECOMMEND_DEADLINE_SEC", "9")),
        mcp_server_url=os.getenv("MCP_SERVER_URL") or None,
        recommend_api_token=os.getenv("RECOMMEND_API_TOKEN") or None,
    )
