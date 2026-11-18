"""실행 진입점: `jas-mcp` 또는 `python -m jas_mcp`."""

import logging

from jas_mcp import db
from jas_mcp.config import load_settings
from jas_mcp.server import mcp, setup_recommender


def main() -> None:
    # MCP SDK 가 MCPServer 를 만들 때(import 시점) 루트 로거를 '%(message)s' 형식으로 먼저 설정하므로 force 로 덮어쓴다
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s", force=True)
    # 세션 없는(stateless) 요청마다 찍히는 'Terminating session: None' 은 숨긴다
    logging.getLogger("mcp.server.streamable_http").setLevel(logging.WARNING)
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
