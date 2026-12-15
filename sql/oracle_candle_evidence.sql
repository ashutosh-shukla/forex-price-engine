-- Actual completed-minute signal evidence used by the strategies workspace.
-- Apply after oracle_strategies.sql. Existing checkpoints and history are retained.
BEGIN
    EXECUTE IMMEDIATE 'CREATE TABLE pe_strategy_candle_evidence (
        symbol        VARCHAR2(20) NOT NULL,
        ts_ms         NUMBER(16)   NOT NULL,
        evidence_json CLOB         NOT NULL,
        CONSTRAINT pe_strat_candle_pk PRIMARY KEY (symbol, ts_ms),
        CONSTRAINT pe_strat_candle_json CHECK (evidence_json IS JSON)
    )';
EXCEPTION
    WHEN OTHERS THEN
        IF SQLCODE != -955 THEN RAISE; END IF;
END;
/

