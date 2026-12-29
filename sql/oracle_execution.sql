-- Additive and repeatable. Run as the existing application owner in script mode.
BEGIN
  EXECUTE IMMEDIATE q'[CREATE TABLE pe_exec_state (
    book_id VARCHAR2(60) PRIMARY KEY,
    revision NUMBER(19) DEFAULT 0 NOT NULL,
    commit_id VARCHAR2(64),
    payload CLOB CHECK (payload IS JSON),
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL
  )]';
EXCEPTION WHEN OTHERS THEN IF SQLCODE != -955 THEN RAISE; END IF;
END;
/
BEGIN
  EXECUTE IMMEDIATE q'[CREATE TABLE pe_exec_records (
    record_id VARCHAR2(140) PRIMARY KEY,
    book_id VARCHAR2(60) NOT NULL,
    kind VARCHAR2(16) NOT NULL,
    day_ist VARCHAR2(10) NOT NULL,
    item_key VARCHAR2(64) NOT NULL,
    ts_ms NUMBER(19) NOT NULL,
    status_code VARCHAR2(24) NOT NULL,
    side_code VARCHAR2(12),
    correct_flag NUMBER(1),
    net_points NUMBER(20,8),
    payload CLOB NOT NULL CHECK (payload IS JSON)
  )]';
EXCEPTION WHEN OTHERS THEN IF SQLCODE != -955 THEN RAISE; END IF;
END;
/
BEGIN
  EXECUTE IMMEDIATE 'CREATE INDEX pe_exec_feed ON pe_exec_records(book_id,kind,ts_ms DESC)';
EXCEPTION WHEN OTHERS THEN IF SQLCODE NOT IN (-955,-1408) THEN RAISE; END IF;
END;
/
BEGIN
  EXECUTE IMMEDIATE 'CREATE INDEX pe_exec_day ON pe_exec_records(book_id,day_ist,kind,ts_ms DESC)';
EXCEPTION WHEN OTHERS THEN IF SQLCODE NOT IN (-955,-1408) THEN RAISE; END IF;
END;
/
