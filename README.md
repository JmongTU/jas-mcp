# jas-mcp

통합 데이터 표준사전 시스템의 **MCP 서버**입니다. 표준 단어 조회 도구를 MCP로 제공해서, LLM(Claude)이 용어를 추천할 때 기존 표준을 지키도록 합니다.

```
React(채팅) ──STOMP──> jas-back(Spring Boot) ──> AI 서비스(호스트, Claude API 호출)
                                                      │ MCP (streamable-http)
                                                      ▼
                                                  jas-mcp ──> PostgreSQL (읽기 전용)
```

> 원칙: **도구는 조회만 한다.** LLM은 추천만 하고, 최종 확정은 항상 관리자가 승인한다.

## 도구

| 이름 | 역할 |
|---|---|
| `find_existing_words` | 신청 한글명을 구성하는 기존 표준 단어 조회 (예: 고객번호 → 고객, 번호) |
| `check_abbr_duplicate` | LLM이 만든 새 약어가 기존 약어와 겹치는지 확인 |
| `find_similar_words` | pg_trgm 유사도 상위 N건 (0.2 미만은 `reference_only: true`) |

## 로컬 실행

Python 3.11 이상이 필요합니다.

```bash
python -m venv .venv
.venv\Scripts\activate          # macOS/Linux: source .venv/bin/activate
pip install -e ".[dev]"
copy .env.example .env          # macOS/Linux: cp .env.example .env  → DATABASE_URL 수정
jas-mcp
```

- 기본 주소: `http://127.0.0.1:8000/mcp` (MCP 엔드포인트), `http://127.0.0.1:8000/health` (헬스체크)
- DB에 표준 단어 테이블이 아직 없으면 `sql/std_word_draft.sql` 로 초안 테이블과 샘플 데이터를 만들 수 있습니다.

### MCP Inspector로 도구 테스트

Node.js 가 있으면 브라우저에서 도구를 직접 호출해 볼 수 있습니다.

```bash
npx @modelcontextprotocol/inspector
```

Transport 는 `Streamable HTTP`, URL 은 `http://127.0.0.1:8000/mcp` 로 연결합니다.

### 테스트

```bash
pytest
```

## Docker

```bash
docker build -t jas-mcp .
docker run --rm -p 8000:8000 --env-file .env -e MCP_HOST=0.0.0.0 jas-mcp
```

## 환경변수

| 이름 | 기본값 | 설명 |
|---|---|---|
| `DATABASE_URL` | (필수) | `postgresql://user:pw@host:port/db`. SELECT 권한만 있는 계정 권장 |
| `MCP_TRANSPORT` | `streamable-http` | 로컬 디버깅 시 `stdio` |
| `MCP_HOST` | `127.0.0.1` | 컨테이너에서는 `0.0.0.0` |
| `MCP_PORT` | `8000` | |
| `DB_POOL_MAX` | `5` | |

비밀정보는 커밋하지 않습니다. `.env.example` 만 커밋하고, 배포 시에는 Jenkins Credentials 로 주입합니다.

## TODO

- [ ] 표준 단어 테이블 확정 후 `src/jas_mcp/queries.py` 테이블/컬럼명 맞추기 (현재 `t_std_word` 초안 기준)
- [ ] 유사어 SQL을 jas-back `/조회` API 와 같은 로직으로 맞추기
- [ ] AI 서비스(호스트): Claude API 호출 + 이 서버의 도구 실행, JSON 스키마 검증·1회 재시도
- [ ] MCP 엔드포인트 인증 (내부망 전용이면 네트워크로 막는 것도 가능)
