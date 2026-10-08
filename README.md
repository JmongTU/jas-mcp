# jas-mcp

통합 데이터 표준사전 시스템의 **AI 추천 서버**입니다. 한 컨테이너 안에 두 역할이 있습니다.

- **MCP 서버** (`/mcp`): 표준 단어 조회 도구 3종
- **추천 API** (`/recommend`): Claude API를 호출하고, Claude가 요청한 도구를 MCP로 실행해서 추천 결과를 돌려주는 호스트

```
React(채팅) ──STOMP──> jas-back ──POST /recommend──> jas-mcp ──> Claude API
                       (캐시·로그·타임아웃 10초)        │  └─ MCP 도구 (in-process 또는 MCP_SERVER_URL)
                                                        └────> PostgreSQL (읽기 전용)
```

> 원칙: **도구는 조회만 한다.** LLM은 추천만 하고, 최종 확정은 항상 관리자가 승인한다.
> Claude API로 나가는 데이터는 **신청 한글명 + 도구가 조회한 표준 단어 목록**뿐이다.

## 추천 API

`POST /recommend` (헤더 `X-Internal-Token`: `RECOMMEND_API_TOKEN` 설정 시 필수)

```json
{ "koName": "고객번호" }
```

성공·실패 모두 **HTTP 200**이고 `status`로 구분합니다. (입력 오류는 400, 인증 실패는 401)

```json
{
  "status": "OK",
  "recommendation": {
    "koName": "고객번호", "enName": "Customer Number", "abbr": "CUST_NO",
    "reason": "기존 표준 단어 '고객(CUST)' + '번호(NO)' 조합", "basedOn": ["CUST", "NO"]
  },
  "failReason": null,
  "message": null,
  "meta": { "model": "claude-opus-5-5", "attempts": 1, "toolCalls": ["find_existing_words"],
            "inputTokens": 2100, "outputTokens": 180, "elapsedMs": 4300 }
}
```

실패 시 `status: "FAILED"`, `recommendation: null`이고 `failReason`은 다음 중 하나입니다. `message`는 화면에 그대로 보여줄 수 있는 문구입니다.

| failReason | 상황 |
|---|---|
| `TIMEOUT` | `RECOMMEND_DEADLINE_SEC`(기본 9초) 안에 못 끝냄 |
| `INVALID_RESPONSE` | 형식·규칙 위반이 재시도(1회) 후에도 계속됨 |
| `REFUSED` | Claude가 요청을 거절함 |
| `API_ERROR` | Claude API 오류·연결 실패·요청 한도 초과 |

`meta`는 BE의 호출 로그 테이블에 그대로 남기면 됩니다.

### 동작 순서

1. MCP로 도구 목록을 가져와 Claude에 넘김
2. Claude가 `find_existing_words` 등을 호출하면 MCP로 실행해서 결과를 돌려줌 (최대 6회 왕복)
3. 최종 응답은 JSON 스키마로 강제 (`output_config.format`)
4. 서버가 한 번 더 검증: 약어 형식(대문자·숫자·`_`), **다른 단어가 이미 쓰는 약어인지**, **`basedOn`이 실제 기존 단어인지**
5. 검증 실패 시 이유를 알려주고 1회 재시도 → 또 실패하면 `INVALID_RESPONSE`

Claude가 정책상 요청을 거절하면 서버 쪽에서 권장 모델로 자동 재시도하도록 `fallbacks: "default"`를 켜 두었습니다.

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
| `ANTHROPIC_API_KEY` | (필수) | Claude API 키 |
| `CLAUDE_MODEL` | `claude-opus-5-5` | |
| `CLAUDE_EFFORT` | `low` | `low`~`max`. 높일수록 신중하지만 느려짐 |
| `RECOMMEND_DEADLINE_SEC` | `9` | BE 타임아웃(10초)보다 짧게 |
| `MCP_SERVER_URL` | (비움) | 비우면 같은 프로세스의 MCP 서버 사용. MCP 서버를 따로 띄우면 그 주소 |
| `RECOMMEND_API_TOKEN` | (비움) | 설정하면 `/recommend`에 `X-Internal-Token` 헤더 필요 |

비밀정보는 커밋하지 않습니다. `.env.example` 만 커밋하고, 배포 시에는 Jenkins Credentials 로 주입합니다.

## TODO

- [ ] 표준 단어 테이블 확정 후 `src/jas_mcp/queries.py` 테이블/컬럼명 맞추기 (현재 `t_std_word` 초안 기준)
- [ ] 유사어 SQL을 jas-back `/조회` API 와 같은 로직으로 맞추기
- [ ] 실제 Claude API 키로 응답 시간 측정 (정량 기준 10초) 후 `CLAUDE_EFFORT` 조정
- [ ] `/mcp` 엔드포인트 인증 (내부망 전용이면 네트워크로 막는 것도 가능)
