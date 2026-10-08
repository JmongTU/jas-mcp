"""PostgreSQL 커넥션 풀.

MCP 도구는 조회만 하므로 세션 단위로 읽기 전용 트랜잭션을 강제한다.
(DB 계정 자체도 SELECT 권한만 있는 계정을 쓰는 것을 권장)
"""

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

# 유사어 조회 정량 기준이 1초라, 그보다 넉넉하게만 잡아 둔다.
_SESSION_OPTIONS = "-c default_transaction_read_only=on -c statement_timeout=3000"

_pool: ConnectionPool | None = None


def init_pool(database_url: str, max_size: int) -> None:
    global _pool
    _pool = ConnectionPool(
        conninfo=database_url,
        min_size=1,
        max_size=max_size,
        kwargs={"row_factory": dict_row, "options": _SESSION_OPTIONS},
        open=True,
    )
    # 접속 정보가 틀렸으면 기동 시점에 바로 실패시킨다.
    _pool.wait(timeout=10)


def get_pool() -> ConnectionPool:
    if _pool is None:
        raise RuntimeError("DB 풀이 초기화되지 않았습니다. init_pool() 을 먼저 호출하세요.")
    return _pool


def close_pool() -> None:
    global _pool
    if _pool is not None:
        _pool.close()
        _pool = None


def fetch_all(sql: str, params: dict) -> list[dict]:
    with get_pool().connection() as conn:
        return conn.execute(sql, params).fetchall()
