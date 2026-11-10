"""표준 단어 조회 SQL.

조회 대상 : t_std_word 한 테이블 (사용 중인 행, use_yn = 'Y')
  - 공통 표준 : src_se 가 기후부(MCEE) · 환경공단(KECO) · 행정안전부(MOIS) · 2차(HWIS2) 인 행. 차수 관리는 하지 않는다
                모든 프로젝트 공용(project_id NULL)과 요청한 프로젝트 전용으로 적재한 행
  - 자체 표준 : src_se = 'JAS' 이고 요청한 프로젝트(project_id)의 행 (프로젝트 신청 · 가져오기로 만든 표준)
    (jas-back 표준사전 관리 · 가져오기 화면과 같은 조건)
  - 추천 근거 : 기후부 → 환경공단 → 행정안전부 → 2차 → 자체 표준 순 (사전안내의 적용 우선순위, 2026-11-09 결정)
  - 약어 중복 : 자체 표준만 본다. 승인된 신청은 자체 표준으로 등록되고 약어 유니크도 자체 표준에만 걸려 있다.
    (원천 사전은 같은 출처 안에서도 약어가 중복된다)
  - 폐기예정(DEPRECATED) · 폐기(DISUSE) 단어는 근거로 쓰지 않는다. (자체 표준 약어 중복 검사에는 폐기예정도 포함)
  - 같은 단어 · 약어가 여러 사전에 있으면 한 건으로 묶고, 값은 우선순위가 높은 사전 것을 쓴다.
    sources 는 순서 없이 나오므로 호출하는 쪽에서 SOURCES 순서로 정렬한다.
유사어 조회는 BE /조회 API 와 같은 로직이어야 하므로 그쪽 쿼리가 바뀌면 같이 바꾼다.

%(sources)s 자리에는 참고할 사전 목록(list[str])을 우선순위 순으로, %(project_id)s 에는 요청한 프로젝트 ID 를 넘긴다.
"""

# 추천 근거로 쓰는 사전 (우선순위 순)
SOURCES = ("MCEE", "KECO", "MOIS", "HWIS2", "JAS")
# 약어 중복 검사에서 '같은 약어를 쓰는 공통 표준' 으로 보여줄 사전
PUBLIC_SOURCES = ("MCEE", "KECO", "MOIS", "HWIS2")

# 공통 표준 + 자체 표준 (같은 테이블, src_se 로 구분). 자체 표준은 이 프로젝트 것만, 공통 표준은 공용 + 이 프로젝트 전용
_PROJECT_SCOPE = """(
           (src_se = 'JAS' AND project_id = %(project_id)s::integer)
           OR (src_se <> 'JAS' AND (project_id IS NULL OR project_id = %(project_id)s::integer))
       )"""
_WORDS = f"""(
    SELECT word_id, word_nm, eng_nm, eng_abbr_nm, src_se::text AS src_se, coalesce(stts_cd, 'USE') AS stts_cd
      FROM t_std_word
     WHERE use_yn = 'Y'
       AND {_PROJECT_SCOPE}
) w"""

_ACTIVE = "src_se = ANY(%(sources)s::text[]) AND stts_cd NOT IN ('DEPRECATED', 'DISUSE')"
_RANK = "array_position(%(sources)s::text[], src_se)"
_GROUPED = f"""(array_agg(word_id ORDER BY {_RANK}, word_id))[1] AS word_id,
       word_nm,
       (array_agg(eng_nm ORDER BY {_RANK}, word_id))[1] AS eng_nm,
       (array_agg(eng_abbr_nm ORDER BY {_RANK}, word_id))[1] AS eng_abbr_nm,
       array_agg(DISTINCT src_se) AS sources"""
_GROUP_BY = "GROUP BY word_nm, upper(eng_abbr_nm)"

# 신청 한글명 안에 포함된 기존 표준 단어 (예: '고객번호' → '고객', '번호')
FIND_WORDS_IN_NAME = f"""
SELECT {_GROUPED}
  FROM {_WORDS}
 WHERE {_ACTIVE}
   AND position(word_nm IN %(ko_name)s) > 0
 {_GROUP_BY}
 ORDER BY position(word_nm IN %(ko_name)s), length(word_nm) DESC, min({_RANK})
 LIMIT %(limit)s
"""

# 약어 중복 판정 : 이 프로젝트의 자체 표준만 (대소문자 무시, 폐기예정 단어의 약어도 재사용 금지)
#   프로젝트가 다르면 같은 약어를 쓸 수 있다 (jas-back sql/01_std.sql [9] UX_STD_WORD_JAS_ABBR)
FIND_JAS_BY_ABBR = """
SELECT word_id, word_nm, eng_nm, eng_abbr_nm
  FROM t_std_word
 WHERE use_yn = 'Y' AND src_se = 'JAS' AND project_id = %(project_id)s::integer
   AND upper(eng_abbr_nm) = upper(%(abbr)s)
"""

# 같은 약어를 쓰는 사용 중인 표준 단어 (공통 표준 사용처 안내, basedOn 검증)
FIND_ACTIVE_BY_ABBR = f"""
SELECT {_GROUPED}
  FROM {_WORDS}
 WHERE {_ACTIVE}
   AND upper(eng_abbr_nm) = upper(%(abbr)s)
 {_GROUP_BY}
 ORDER BY min({_RANK}), word_nm
 LIMIT %(limit)s
"""

# pg_trgm 유사도 상위 N건
#   공통 표준까지 합치면 수만 건이라 전체를 묶으면 느리다 (4만 건 기준 약 280ms → 35ms).
#   유사도는 단어명으로만 정해지므로 상위 N개 단어명을 먼저 고르고 그 행만 묶는다. (결과는 같다)
FIND_SIMILAR = f"""
WITH words AS (
    SELECT * FROM {_WORDS}
     WHERE {_ACTIVE}
), top AS (
    SELECT word_nm, similarity(word_nm, %(keyword)s) AS score
      FROM words
     GROUP BY word_nm
     ORDER BY score DESC, word_nm
     LIMIT %(limit)s
)
SELECT {_GROUPED},
       top.score
  FROM words
  JOIN top USING (word_nm)
 {_GROUP_BY}, top.score
 ORDER BY score DESC, word_nm, min({_RANK})
 LIMIT %(limit)s
"""
