CREATE SCHEMA IF NOT EXISTS ros_gis;

CREATE TABLE IF NOT EXISTS ros_gis.demand_records (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    logical_key TEXT NOT NULL,
    version INTEGER NOT NULL CHECK (version >= 1),
    idempotency_key TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    record JSONB NOT NULL,
    stored_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (logical_key, version)
);

CREATE TABLE IF NOT EXISTS ros_gis.allocation_records (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    logical_key TEXT NOT NULL,
    version INTEGER NOT NULL CHECK (version >= 1),
    idempotency_key TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    record JSONB NOT NULL,
    stored_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (logical_key, version)
);

CREATE TABLE IF NOT EXISTS ros_gis.delivery_observations (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    logical_key TEXT NOT NULL,
    version INTEGER NOT NULL CHECK (version >= 1),
    idempotency_key TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    record JSONB NOT NULL,
    stored_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (logical_key, version)
);

CREATE TABLE IF NOT EXISTS ros_gis.contract_idempotency_keys (
    kind TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    logical_key TEXT NOT NULL,
    version INTEGER NOT NULL,
    content_hash TEXT NOT NULL,
    stored_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (kind, idempotency_key)
);
