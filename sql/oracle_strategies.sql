-- Paper alerts and reference trades. Run as the application's Oracle schema owner.
-- Database Actions / SQLcl: Run Script. Safe to repeat after an interrupted migration.
-- This additive migration does not alter the existing engine or analysis tables.
BEGIN
    EXECUTE IMMEDIATE q'[CREATE TABLE pe_strategy_state (
        symbol VARCHAR2(20) NOT NULL,
        revision NUMBER(19) DEFAULT 0 NOT NULL,
        last_cursor NUMBER(19) DEFAULT 0 NOT NULL,
        commit_hash VARCHAR2(64),
        state_json CLOB,
        updated_at TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
        CONSTRAINT pe_strategy_state_pk PRIMARY KEY (symbol),
        CONSTRAINT pe_strategy_state_json CHECK (state_json IS JSON)
    )]';
EXCEPTION WHEN OTHERS THEN IF SQLCODE != -955 THEN RAISE; END IF;
END;
/
BEGIN
    EXECUTE IMMEDIATE q'[CREATE TABLE pe_strategy_events (
        symbol VARCHAR2(20) NOT NULL,
        event_seq NUMBER(19) NOT NULL,
        event_id VARCHAR2(96) NOT NULL,
        decision_ms NUMBER(19) NOT NULL,
        event_kind VARCHAR2(40) NOT NULL,
        setup_code VARCHAR2(40),
        side_code VARCHAR2(12),
        event_json CLOB NOT NULL,
        CONSTRAINT pe_strategy_event_pk PRIMARY KEY (symbol, event_seq),
        CONSTRAINT pe_strategy_event_uk UNIQUE (symbol, event_id),
        CONSTRAINT pe_strategy_event_json CHECK (event_json IS JSON)
    )]';
EXCEPTION WHEN OTHERS THEN IF SQLCODE != -955 THEN RAISE; END IF;
END;
/
BEGIN
    EXECUTE IMMEDIATE q'[CREATE TABLE pe_strategy_trades (
        symbol VARCHAR2(20) NOT NULL,
        trade_id VARCHAR2(96) NOT NULL,
        entry_seq NUMBER(19) NOT NULL,
        setup_code VARCHAR2(40) NOT NULL,
        rule_version VARCHAR2(128) NOT NULL,
        config_id VARCHAR2(128) NOT NULL,
        side_code VARCHAR2(12) NOT NULL,
        entry_ms NUMBER(19) NOT NULL,
        exit_ms NUMBER(19),
        trade_status VARCHAR2(12) NOT NULL,
        exit_reason VARCHAR2(48),
        window_minutes NUMBER,
        target_points NUMBER,
        risk_points NUMBER,
        cost_points NUMBER,
        risk_mode VARCHAR2(32),
        data_gap NUMBER(1) DEFAULT 0 NOT NULL,
        gross_points NUMBER,
        net_points NUMBER,
        trade_json CLOB NOT NULL,
        CONSTRAINT pe_strategy_trade_pk PRIMARY KEY (symbol, trade_id),
        CONSTRAINT pe_strategy_trade_seq UNIQUE (symbol, entry_seq),
        CONSTRAINT pe_strategy_trade_state CHECK (trade_status IN ('OPEN','CLOSED')),
        CONSTRAINT pe_strategy_trade_json CHECK (trade_json IS JSON)
    )]';
EXCEPTION WHEN OTHERS THEN IF SQLCODE != -955 THEN RAISE; END IF;
END;
/
BEGIN
    EXECUTE IMMEDIATE 'CREATE INDEX pe_strat_event_setup_ix ON pe_strategy_events(symbol, setup_code, event_seq)';
EXCEPTION WHEN OTHERS THEN IF SQLCODE != -955 THEN RAISE; END IF;
END;
/
BEGIN
    EXECUTE IMMEDIATE 'CREATE INDEX pe_strat_trade_setup_ix ON pe_strategy_trades(symbol, setup_code, entry_seq)';
EXCEPTION WHEN OTHERS THEN IF SQLCODE != -955 THEN RAISE; END IF;
END;
/

-- Optional operator journal. Quantities are XAU troy ounces. Fees are actual US dollars.
BEGIN
    EXECUTE IMMEDIATE q'[CREATE TABLE pe_strategy_manual_fills (
        symbol VARCHAR2(20) NOT NULL,
        trade_id VARCHAR2(96) NOT NULL,
        fill_id VARCHAR2(36) NOT NULL,
        leg VARCHAR2(5) NOT NULL,
        filled_ms NUMBER(19) NOT NULL,
        fill_price NUMBER(20,8) NOT NULL,
        quantity NUMBER(20,8) NOT NULL,
        fee_usd NUMBER(20,8) DEFAULT 0 NOT NULL,
        created_at TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
        CONSTRAINT pe_strategy_manual_pk PRIMARY KEY (symbol,trade_id,fill_id),
        CONSTRAINT pe_strategy_manual_fk FOREIGN KEY (symbol,trade_id) REFERENCES pe_strategy_trades(symbol,trade_id),
        CONSTRAINT pe_strategy_manual_leg CHECK (leg IN ('ENTRY','EXIT')),
        CONSTRAINT pe_strategy_manual_amount CHECK (quantity>0 AND fill_price>0 AND fee_usd>=0)
    )]';
EXCEPTION WHEN OTHERS THEN IF SQLCODE != -955 THEN RAISE; END IF;
END;
/
