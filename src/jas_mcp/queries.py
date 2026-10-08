"""표준 단어 조회 SQL.

TODO: 표준 단어 테이블이 확정되면 테이블/컬럼명을 맞출 것.
      현재는 sql/std_word_draft.sql 초안(t_std_word) 기준이다.
      유사어 조회는 BE /조회 API 와 같은 로직이어야 하므로 그쪽 쿼리가 바뀌면 같이 바꾼다.
"""

_COLUMNS = "word_id, word_nm, eng_nm, eng_abbr_nm"

# 신청 한글명 안에 포함된 기존 표준 단어 (예: '고객번호' → '고객', '번호')
FIND_WORDS_IN_NAME = f"""
SELECT {_COLUMNS}
  FROM t_std_word
 WHERE use_yn = 'Y'
   AND position(word_nm IN %(ko_name)s) > 0
 ORDER BY position(word_nm IN %(ko_name)s), length(word_nm) DESC
 LIMIT %(limit)s
"""

# 영문 약어 중복 여부 (대소문자 무시)
FIND_BY_ABBR = f"""
SELECT {_COLUMNS}
  FROM t_std_word
 WHERE use_yn = 'Y'
   AND upper(eng_abbr_nm) = upper(%(abbr)s)
"""

# pg_trgm 유사도 상위 N건
FIND_SIMILAR = f"""
SELECT {_COLUMNS}, similarity(word_nm, %(keyword)s) AS score
  FROM t_std_word
 WHERE use_yn = 'Y'
 ORDER BY score DESC, word_nm
 LIMIT %(limit)s
"""
