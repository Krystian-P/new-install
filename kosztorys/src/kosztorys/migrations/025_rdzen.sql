-- Pola kontraktów, które nie mają własnych kolumn.
ALTER TABLE investments ADD COLUMN data jsonb NOT NULL DEFAULT '{}';
ALTER TABLE drawings ADD COLUMN data jsonb NOT NULL DEFAULT '{}';

-- Pozostałe kontrakty. Obiekty spoza inwestycji mają scope = 0.
CREATE TABLE records (
    kind text NOT NULL,
    investment_id bigint REFERENCES investments,
    scope bigint GENERATED ALWAYS AS (coalesce(investment_id, 0)) STORED,
    id text NOT NULL,
    data jsonb NOT NULL,
    nr bigint GENERATED ALWAYS AS IDENTITY,
    PRIMARY KEY (kind, scope, id)
);
CREATE INDEX records_investment ON records (investment_id);

-- Bez klucza obcego do inwestycji, bo historia zostaje po jej usunięciu.
CREATE TABLE events (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    investment_id bigint,
    user_id bigint REFERENCES users ON DELETE SET NULL,
    who text NOT NULL,
    at timestamptz NOT NULL DEFAULT now(),
    what text NOT NULL,
    before jsonb NOT NULL,
    after jsonb NOT NULL
);
CREATE INDEX events_investment ON events (investment_id, id);
