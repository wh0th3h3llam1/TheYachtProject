-- Applied only when the timescaledb extension is available (db.py checks).
create extension if not exists timescaledb;

select create_hypertable('reading', 'time', chunk_time_interval => interval '1 day',
                         if_not_exists => true, migrate_data => true);

alter table reading set (timescaledb.compress, timescaledb.compress_segmentby = 'path');
select add_compression_policy('reading', interval '7 days', if_not_exists => true);

-- One-minute rollup used by history queries with buckets of a minute or more.
create materialized view if not exists reading_1m
with (timescaledb.continuous) as
select time_bucket('1 minute', time) as bucket, path,
       avg(value) as avg, min(value) as min, max(value) as max, count(*) as n
from reading
group by bucket, path
with no data;

select add_continuous_aggregate_policy('reading_1m',
    start_offset => interval '2 hours', end_offset => interval '1 minute',
    schedule_interval => interval '1 minute', if_not_exists => true);

-- Raw samples for 90 days; the 1-minute rollup is kept indefinitely.
select add_retention_policy('reading', interval '90 days', if_not_exists => true);
