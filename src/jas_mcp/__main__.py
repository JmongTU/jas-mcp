"""실행 진입점: `jas-mcp` 또는 `python -m jas_mcp`."""

from jas_mcp import db
from jas_mcp.config import load_settings
from jas_mcp.server import mcp


def main() -> None:
    settings = load_settings()
    db.init_pool(settings.database_url, settings.db_pool_max)
    try:
        if settings.transport == "stdio":
            # MCP Inspector / Claude Desktop 등에서 로컬 테스트할 때
            mcp.run("stdio")
        else:
            # 서버 간 호출용: 세션 없이 요청마다 JSON 으로 응답
            mcp.run(
                "streamable-http",
                host=settings.host,
                port=settings.port,
                stateless_http=True,
                json_response=True,
            )
    finally:
        db.close_pool()


if __name__ == "__main__":
    main()
