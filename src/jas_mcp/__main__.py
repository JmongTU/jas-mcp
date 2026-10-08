"""실행 진입점: `jas-mcp` 또는 `python -m jas_mcp`."""

import logging

from jas_mcp import db
from jas_mcp.config import load_settings
from jas_mcp.server import mcp, setup_recommender


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    settings = load_settings()
    db.init_pool(settings.database_url, settings.db_pool_max)
    setup_recommender(settings)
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
