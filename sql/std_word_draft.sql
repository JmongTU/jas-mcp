-- 표준 단어 테이블 초안 (MCP 도구 개발·테스트용)
-- ※ 실제 ERD 가 확정되면 이 파일은 지우고 src/jas_mcp/queries.py 의 테이블/컬럼명을 맞출 것
-- 명명 규칙은 기존 테이블(t_menu, t_user)을 따름

CREATE EXTENSION IF NOT EXISTS pg_trgm;

CREATE TABLE IF NOT EXISTS t_std_word (
    word_id      varchar(20)  PRIMARY KEY,
    word_nm      varchar(100) NOT NULL,          -- 한글 단어명
    eng_nm       varchar(200) NOT NULL,          -- 영문명
    eng_abbr_nm  varchar(50)  NOT NULL,          -- 영문 약어명
    word_dc      varchar(1000),                  -- 설명
    use_yn       char(1)      NOT NULL DEFAULT 'Y',
    crt_dt       timestamp    NOT NULL DEFAULT now(),
    creatr_id    varchar(50),
    mdfcn_dt     timestamp,
    mdfr_id      varchar(50)
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_std_word_abbr ON t_std_word (upper(eng_abbr_nm));
CREATE INDEX IF NOT EXISTS ix_std_word_nm_trgm ON t_std_word USING gin (word_nm gin_trgm_ops);

-- MCP 서버용 읽기 전용 계정 예시 (비밀번호는 실제 값으로 바꿔서 실행)
-- CREATE ROLE jas_mcp_ro LOGIN PASSWORD 'CHANGE_ME';
-- GRANT CONNECT ON DATABASE postgres TO jas_mcp_ro;
-- GRANT USAGE ON SCHEMA public TO jas_mcp_ro;
-- GRANT SELECT ON t_std_word TO jas_mcp_ro;

-- 샘플 데이터
INSERT INTO t_std_word (word_id, word_nm, eng_nm, eng_abbr_nm) VALUES
    ('W0001', '고객', 'Customer', 'CUST'),
    ('W0002', '번호', 'Number',   'NO'),
    ('W0003', '일자', 'Date',     'DT'),
    ('W0004', '명',   'Name',     'NM'),
    ('W0005', '주문', 'Order',    'ORD')
ON CONFLICT (word_id) DO NOTHING;
