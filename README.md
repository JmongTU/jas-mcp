# jas-mcp

통합 데이터 표준사전 시스템의 **AI 추천 서버**입니다. 한 컨테이너 안에 두 역할이 있습니다.

- **MCP 서버** (`/mcp`): 표준 단어 조회 도구 3종
- **추천 API** (`/recommend`): 요청마다 Claude Code CLI(`claude -p`)를 실행하고, CLI가 이 서버의 `/mcp` 도구를 써서 만든 추천을 검증해 돌려줌

```
React(채팅) ──STOMP──> jas-back ──POST /recommend──> jas-mcp 추천 API ──실행──> claude -p ──> Claude API
                       (캐시·로그·타임아웃 10초)              │                    │ MCP(HTTP)
                                                              │  /mcp 도구 3종 <────┘
                                                              └────> PostgreSQL (읽기 전용, 공통 표준·자체 표준)
```

> 원칙: **도구는 조회만 한다.** LLM은 추천만 하고, 추천은 신청 초안의 기본값으로만 쓰인다. 최종 확정은 항상 관리자가 승인한다.
> Claude API로 나가는 데이터는 **신청 한글명 + 도구가 조회한 표준 단어 목록**뿐이다.

## 추천 API

`POST /recommend` (헤더 `X-Internal-Token`: `RECOMMEND_API_TOKEN` 설정 시 필수. `/mcp` 도구 호출도 같음)

```json
{ "koName": "고객번호", "projectId": 3 }
```

`projectId` 는 필수입니다. 자체 표준(JAS) 조회와 약어 중복 판정을 그 프로젝트 기준으로 합니다.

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
  "meta": { "model": "claude-opus-5-5", "auth": "api_key", "attempts": 1, "numTurns": 3,
            "inputTokens": 2100, "outputTokens": 180, "costUsd": 0.012, "elapsedMs": 4300,
            "requestId": "9f3c2a1b7e40" }
}
```

실패 시 `status: "FAILED"`, `recommendation: null`이고 `failReason`은 다음 중 하나입니다. `message`는 화면에 그대로 보여줄 수 있는 문구입니다.

| failReason | 상황 |
|---|---|
| `TIMEOUT` | `RECOMMEND_DEADLINE_SEC`(기본 9초) 안에 못 끝냄 |
| `INVALID_RESPONSE` | 형식·규칙 위반이 재시도(1회) 후에도 계속됨 |
| `REFUSED` | Claude가 요청을 거절함 |
| `API_ERROR` | CLI 실행 실패, 인증 실패(API 키·로그인 만료), Claude API 오류·요청 한도 초과 |

`meta`는 BE의 호출 로그 테이블에 그대로 남기면 됩니다. `meta.requestId` 로 아래 jas-mcp 로그를 찾을 수 있습니다.

### 로그

추천 1건마다 요청 ID(`rid`)를 만들어 CLI 의 MCP 설정 헤더(`X-Request-Id`)로 넘기므로, 추천 · CLI 실행 · 도구 호출 로그가 같은 `rid` 로 이어집니다. (콘솔 출력, Docker 는 `docker logs`)

```
INFO jas_mcp.server: tool=find_existing_words rid=9f3c2a1b7e40 project=3 ko_name='고객번호' rows=2 4ms
INFO jas_mcp.server: tool=check_abbr_duplicate rid=9f3c2a1b7e40 project=3 abbr='CUST_NO' duplicated=False public=0 3ms
INFO jas_mcp.recommend: CLI 실행 rid=9f3c2a1b7e40 attempt=1 code=0 subtype=success turns=3 4210ms
INFO jas_mcp.recommend: 추천 완료 rid=9f3c2a1b7e40 ko_name='고객번호' project_id=3 abbr=CUST_NO attempts=1 turns=3 tokens=2100/180 cost=$0.0120 4300ms
```

- `CLI 실행` 의 시간은 CLI 기동 · MCP 연결 · 모델 응답을 합친 값입니다 (응답 시간 기준 10초 점검용).
- 실패는 `추천 실패 rid=… reason=…`, 형식 · 규칙 위반으로 재시도할 때는 `추천 응답 검증 실패 rid=… attempt=…` 가 남습니다.
- Claude API 로 보낸 프롬프트 · 응답 원문은 남기지 않습니다.

### 동작 순서

1. 빈 임시 폴더에서 `claude -p "신청 한글명: …"` 실행 (동시 실행은 `RECOMMEND_MAX_CONCURRENCY`개까지)
   - `--tools ""` 로 기본 도구(Bash·파일)를 모두 끄고 `--allowedTools` 로 우리 MCP 도구 3종만 허용, `--permission-mode dontAsk`
   - `--mcp-config` + `--strict-mcp-config` 로 이 서버의 `/mcp` 에만 연결, `--system-prompt` 로 추천 전용 프롬프트
   - MCP 설정의 `headers` 에 `X-Project-Id: {projectId}` 를 넣어 도구가 그 프로젝트로 조회 (LLM 이 바꿀 수 없음)
2. Claude Code가 `find_existing_words` 등을 호출하며 추천 (`--max-turns 6`)
3. 최종 응답은 `--json-schema` 로 강제 → 출력의 `structured_output`
4. 서버가 한 번 더 검증: 약어 형식(대문자·숫자·`_`), **자체 표준의 다른 단어가 이미 쓰는 약어인지**, **`basedOn`이 공통 표준·자체 표준의 사용 중인 단어 약어인지**
5. 검증 실패 시 직전 응답과 이유를 프롬프트에 붙여 1회 재실행 → 또 실패하면 `INVALID_RESPONSE`

### 인증 (`CLAUDE_AUTH`)

| 값 | 실행 | 과금 | 용도 |
|---|---|---|---|
| `api_key` (기본) | `claude --bare -p` · `ANTHROPIC_API_KEY` 만 사용 | Console API 사용량 | **운영·팀 서버**, Docker 이미지 |
| `subscription` | `--bare` 없이 실행 · 이 PC 에 로그인된 계정 사용 | 본인 구독 한도 | **본인 PC 개발·테스트 전용** |

Anthropic 약관상 Claude 구독(Pro·Max) 인증은 본인의 Claude Code 사용용입니다. 다른 사용자(신청자·관리자)가 쓰는 서버의 추천 기능을 구독으로 돌리지 않습니다. `subscription` 으로 기동하면 경고 로그를 남깁니다.
구독 모드는 CLI 로그인이 살아 있어야 합니다. `Failed to authenticate: OAuth session expired` 가 나오면 터미널에서 `claude` 를 실행해 `/login` 하세요.

## 도구

| 이름 | 역할 |
|---|---|
| `find_existing_words` | 신청 한글명을 구성하는 기존 표준 단어 조회 (예: 고객번호 → 고객, 번호) |
| `check_abbr_duplicate` | LLM이 만든 새 약어가 자체 표준 약어와 겹치는지 확인. 같은 약어를 쓰는 공통 표준 단어는 `public_usage` 로 안내 |
| `find_similar_words` | pg_trgm 유사도 상위 N건 (0.2 미만은 `reference_only: true`) |

도구는 MCP 요청 헤더 **`X-Project-Id`** 의 프로젝트 기준으로 조회합니다. 헤더가 없으면 다른 프로젝트 표준이 섞이지 않도록 오류를 돌려줍니다. 도구 인자로는 프로젝트를 받지 않습니다.

### 참고 사전 (`t_std_word`)

| 용도 | 사전 |
|---|---|
| 추천 근거 (조회 · `basedOn` 검증) | `t_std_word` 의 공통 표준 `MCEE` 기후부 → `KECO` 환경공단 → `MOIS` 행정안전부 → `HWIS2` 2차, 그다음 `JAS` 자체 표준 (우선순위 순, 사용 중인 행) |
| 약어 중복 판정 | 이 프로젝트의 `JAS` 자체 표준만. 승인되면 자체 표준으로 등록되고, 약어 유니크도 프로젝트별 자체 표준에만 걸려 있음 |
| 프로젝트 범위 | 자체 표준은 `project_id` 가 요청 프로젝트인 행, 공통 표준은 공용(`project_id` NULL)과 요청 프로젝트 전용 행 (jas-back 표준사전 화면과 같은 조건) |

- 폐기예정(`DEPRECATED`) · 폐기(`DISUSE`) 단어는 근거로 쓰지 않습니다. 자체 표준의 폐기예정 약어는 중복 판정에 포함됩니다.
- 같은 단어·약어가 여러 사전에 있으면 한 건으로 묶고, `sources` 에 그 단어를 쓰는 사전을 우선순위 순으로 담습니다. 값(ID·영문명)은 우선순위가 가장 높은 사전 것입니다.
- 사전 범위는 `src/jas_mcp/queries.py` 의 `SOURCES` · `PUBLIC_SOURCES` 에서 바꿉니다.

## 로컬 실행

Python 3.11 이상과 Claude Code CLI(`claude`)가 필요합니다. CLI 가 PATH 에 없으면 `CLAUDE_CLI_PATH` 에 전체 경로를 적습니다.

```bash
python -m venv .venv
.venv\Scripts\activate          # macOS/Linux: source .venv/bin/activate
pip install -e ".[dev]"
copy .env.example .env          # macOS/Linux: cp .env.example .env  → DATABASE_URL 수정
jas-mcp
```

- 기본 주소: `http://127.0.0.1:8000/mcp` (MCP 엔드포인트), `http://127.0.0.1:8000/health` (헬스체크)
- 표준 단어 테이블 DDL 은 jas-back `sql/chat_ddl.sql`, `sql/std_dic_ddl.sql` 기준입니다. 공통 표준도 같은 `t_std_word` 에 출처(`src_se`)로 구분해 들어 있습니다 (차수 관리 없음).

### MCP Inspector로 도구 테스트

Node.js 가 있으면 브라우저에서 도구를 직접 호출해 볼 수 있습니다.

```bash
npx @modelcontextprotocol/inspector
```

Transport 는 `Streamable HTTP`, URL 은 `http://127.0.0.1:8000/mcp` 로 연결하고, 헤더에 `X-Project-Id: <프로젝트 ID>` 를 추가합니다.
(`stdio` 로 띄우면 헤더가 없어 도구가 오류를 돌려줍니다)

### 테스트

```bash
pytest
```

## Docker

```bash
docker build -t jas-mcp .                       # Claude Code CLI 버전은 --build-arg CLAUDE_CODE_VERSION=… 로 고정
docker run --rm -p 8000:8000 --env-file .env -e MCP_HOST=0.0.0.0 -e CLAUDE_AUTH=api_key jas-mcp
```

컨테이너는 항상 `CLAUDE_AUTH=api_key` 로 실행합니다.

## 환경변수

| 이름 | 기본값 | 설명 |
|---|---|---|
| `DATABASE_URL` | (필수) | `postgresql://user:pw@host:port/db`. SELECT 권한만 있는 계정 권장 |
| `MCP_TRANSPORT` | `streamable-http` | 로컬 디버깅 시 `stdio` |
| `MCP_HOST` | `127.0.0.1` | 컨테이너에서는 `0.0.0.0` |
| `MCP_PORT` | `8000` | |
| `DB_POOL_MAX` | `5` | |
| `CLAUDE_AUTH` | `api_key` | `api_key` 또는 `subscription` (위 인증 표 참고) |
| `ANTHROPIC_API_KEY` | (`api_key` 일 때 필수) | Claude Console API 키 |
| `CLAUDE_CLI_PATH` | `claude` | Claude Code CLI 실행 파일 |
| `CLAUDE_MODEL` | `claude-opus-5-5` | |
| `CLAUDE_EFFORT` | `low` | `low`~`max`. 높일수록 신중하지만 느려짐 |
| `RECOMMEND_DEADLINE_SEC` | `9` | BE 타임아웃(10초)보다 짧게. 시간이 넘으면 CLI 프로세스를 종료 |
| `RECOMMEND_MAX_CONCURRENCY` | `3` | 동시에 실행할 CLI 프로세스 수 |
| `MCP_SERVER_URL` | (비움) | CLI 가 붙을 MCP 주소. 비우면 `http://127.0.0.1:{MCP_PORT}/mcp` |
| `RECOMMEND_API_TOKEN` | (비움) | 설정하면 `/recommend` 와 `/mcp` 도구에 `X-Internal-Token` 헤더 필요. `MCP_HOST` 가 127.0.0.1 · localhost 가 아니면(컨테이너 등) 필수 |

비밀정보는 커밋하지 않습니다. `.env.example` 만 커밋하고, 배포 시에는 Jenkins Credentials 로 주입합니다.

## TODO

- [x] 표준 단어 테이블 확정 후 `src/jas_mcp/queries.py` 맞추기 (자체 표준 `src_se = 'JAS'`, 폐기예정 제외)
- [x] 추천 근거에 공통 표준 4개 출처 추가 (중복 판정은 자체 표준만)
- [x] 공통 표준 · 자체 표준 모두 `t_std_word` 에서 조회 (2026-11-10, 공통 표준 별도 테이블 [14] 은 적용하지 않기로 함)
- [ ] 유사어 SQL을 jas-back `/조회` API 와 같은 로직으로 맞추기
- [ ] CLI 방식으로 응답 시간 측정 (정량 기준 10초, CLI 기동 시간 포함) 후 `CLAUDE_EFFORT` 조정
- [ ] Docker 이미지 빌드 확인 (Claude Code 설치 단계)
- [ ] `/mcp` 엔드포인트 인증 (내부망 전용이면 네트워크로 막는 것도 가능)
