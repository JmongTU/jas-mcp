# 테스트 단계 (docker build --target test)
FROM python:3.12-slim AS test
ENV PYTHONDONTWRITEBYTECODE=1 PIP_NO_CACHE_DIR=1
WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
COPY tests ./tests
RUN pip install ".[dev]" && python -m pytest -q


# 실행 이미지
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

# Claude Code CLI (버전 고정). AI 추천이 요청마다 `claude --bare -p` 를 실행한다
ARG CLAUDE_CODE_VERSION=2.1.265
RUN apt-get update \
    && apt-get install -y --no-install-recommends curl ca-certificates \
    && curl -fsSL https://claude.ai/install.sh | bash -s ${CLAUDE_CODE_VERSION} \
    && cp -L /root/.local/bin/claude /usr/local/bin/claude \
    && rm -rf /root/.local /root/.claude /var/lib/apt/lists/*

WORKDIR /app

COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install .

# 컨테이너(팀 서버)는 항상 API 키 인증. ANTHROPIC_API_KEY 는 실행 시 주입 (Jenkins Credentials)
# 0.0.0.0 으로 열기 때문에 RECOMMEND_API_TOKEN 도 실행 시 주입해야 서버가 뜬다 (jas-back jas.mcp.token 과 같은 값)
# CLI 가 설정 파일을 쓸 수 있도록 HOME 을 쓰기 가능한 곳으로
ENV MCP_TRANSPORT=streamable-http \
    MCP_HOST=0.0.0.0 \
    MCP_PORT=8000 \
    CLAUDE_AUTH=api_key \
    CLAUDE_CLI_PATH=/usr/local/bin/claude \
    HOME=/tmp

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3)"

USER nobody

CMD ["jas-mcp"]
