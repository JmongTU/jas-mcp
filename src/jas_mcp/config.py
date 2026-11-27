"""환경변수 기반 설정.

로컬에서는 프로젝트 루트의 .env 를 읽고, 컨테이너에서는 주입된 환경변수를 그대로 쓴다.
Claude API 키(ANTHROPIC_API_KEY)는 Claude Code CLI 가 환경변수에서 직접 읽는다. (CLAUDE_AUTH=api_key)
"""

import os
from dataclasses import dataclass
from typing import Literal

from dotenv import load_dotenv

load_dotenv()

Transport = Literal["stdio", "streamable-http"]
Effort = Literal["low", "medium", "high", "xhigh", "max"]
AuthMode = Literal["api_key", "subscription"]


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
    recommend_max_concurrency: int
    mcp_server_url: str
    recommend_api_token: str | None
    claude_auth: AuthMode
    claude_cli_path: str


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

    claude_auth = os.getenv("CLAUDE_AUTH", "api_key")
    if claude_auth not in ("api_key", "subscription"):
        raise RuntimeError(f"CLAUDE_AUTH 는 api_key 또는 subscription 이어야 합니다: {claude_auth}")
    if claude_auth == "api_key" and not os.getenv("ANTHROPIC_API_KEY"):
        raise RuntimeError(
            "CLAUDE_AUTH=api_key 인데 ANTHROPIC_API_KEY 가 없습니다. "
            "본인 PC 테스트라면 CLAUDE_AUTH=subscription 으로 바꾸세요."
        )

    host = os.getenv("MCP_HOST", "127.0.0.1")
    recommend_api_token = os.getenv("RECOMMEND_API_TOKEN") or None
    # 이 PC 밖에서 닿는 주소로 열 때는 내부 토큰이 반드시 있어야 한다 (/recommend 는 요청마다 유료 API 를 부르고, /mcp 는 표준사전을 읽는다)
    if transport == "streamable-http" and host not in ("127.0.0.1", "localhost", "::1") and not recommend_api_token:
        raise RuntimeError(
            f"MCP_HOST={host} 로 열려면 RECOMMEND_API_TOKEN 이 필요합니다. "
            "jas-back 의 jas.mcp.token 과 같은 무작위 값을 넣어 주세요."
        )
    port = int(os.getenv("MCP_PORT", "8000"))
    # CLI 가 붙을 MCP 주소. 0.0.0.0 으로 열어도 같은 컨테이너 안에서는 127.0.0.1 로 붙는다
    local_host = "127.0.0.1" if host in ("0.0.0.0", "::") else host

    return Settings(
        database_url=database_url,
        transport=transport,
        host=host,
        port=port,
        db_pool_max=int(os.getenv("DB_POOL_MAX", "5")),
        claude_model=os.getenv("CLAUDE_MODEL", "claude-opus-5-5"),
        claude_effort=effort,
        # BE 타임아웃(10초)보다 짧게 잡아서, BE 가 끊기 전에 '추천 실패' 응답을 돌려준다
        recommend_deadline_sec=float(os.getenv("RECOMMEND_DEADLINE_SEC", "9")),
        # 요청마다 CLI 프로세스가 하나씩 뜨므로 동시 실행 수 제한
        recommend_max_concurrency=int(os.getenv("RECOMMEND_MAX_CONCURRENCY", "3")),
        mcp_server_url=os.getenv("MCP_SERVER_URL") or f"http://{local_host}:{port}/mcp",
        recommend_api_token=recommend_api_token,
        claude_auth=claude_auth,
        claude_cli_path=os.getenv("CLAUDE_CLI_PATH", "claude"),
    )
