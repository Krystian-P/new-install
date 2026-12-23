CREATE TABLE drawings (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    investment_id bigint NOT NULL REFERENCES investments,
    name text NOT NULL,
    size bigint NOT NULL,
    sha256 bytea NOT NULL,
    storage_key text NOT NULL UNIQUE,
    created_by bigint NOT NULL REFERENCES users,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (investment_id, sha256)
);
