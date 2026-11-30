-- Eris twin storage. Runs on plain PostgreSQL 14+; 002_timescale.sql adds
-- hypertables, compression, rollups and retention when TimescaleDB is present.

create table if not exists point (
    path        text primary key,
    unit        text,
    kind        text not null default 'number',
    description text not null default '',
    sensed      boolean not null default true,
    derived     boolean not null default false,
    origin      text not null default 'points.yaml'
);

-- Every sample, in wire units. One row per (time, path).
create table if not exists reading (
    time   timestamptz not null,
    path   text not null references point(path),
    value  double precision not null,
    source text not null default 'signalk'
);
create index if not exists reading_path_time on reading (path, time desc);
create index if not exists reading_time on reading (time desc);

-- Last value per path, for the live snapshot without scanning history.
create table if not exists latest (
    path   text primary key references point(path),
    time   timestamptz not null,
    value  double precision not null,
    source text not null
);

-- Anything ingest could not map to the schema. Reviewed, never dropped.
create table if not exists quarantine (
    id          bigserial primary key,
    received_at timestamptz not null default now(),
    path        text not null,
    value       jsonb,
    source      text,
    reason      text not null
);

-- Alarms and notable events. An alarm is open until cleared_at is set.
create table if not exists event (
    id           bigserial primary key,
    time         timestamptz not null,
    code         text not null,
    severity     text not null check (severity in ('info', 'advisory', 'warn', 'alarm')),
    subject      text not null,          -- bank, engine, tank, or path
    message      text not null,
    data         jsonb not null default '{}',
    cleared_at   timestamptz,
    acked_at     timestamptz,
    explanation  text                    -- AI-written cause + checklist
);
create index if not exists event_open on event (code, subject) where cleared_at is null;
create index if not exists event_time on event (time desc);

-- AI output worth keeping: watch reports, saved answers.
create table if not exists insight (
    id     bigserial primary key,
    time   timestamptz not null default now(),
    kind   text not null,                -- report | answer
    title  text not null,
    body   text not null,
    data   jsonb not null default '{}'
);

-- Learned baseline per path and operating regime (anomaly.py).
create table if not exists baseline (
    path    text not null references point(path),
    regime  text not null,               -- e.g. rpm bucket "1600-1800"
    n       bigint not null,
    mean    double precision not null,
    m2      double precision not null,   -- Welford running variance
    updated timestamptz not null default now(),
    primary key (path, regime)
);

create table if not exists schema_migration (
    name       text primary key,
    applied_at timestamptz not null default now()
);
