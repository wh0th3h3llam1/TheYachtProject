-- Camera detections. Every confirmed detection is kept here with its box, and also opens
-- a normal alarm in `event` (code 'vision.<class>', subject = camera id), so the alarm list,
-- acknowledgements and Claude's explanations work the same as for engine alarms.
create table if not exists vision_event (
    id         bigserial primary key,
    time       timestamptz not null default now(),
    camera     text not null,
    cls        text not null check (cls in ('fire', 'smoke', 'sparks', 'water', 'alarm_beacon')),
    conf       real not null,
    box        jsonb not null,            -- [x, y, w, h] as fractions of the frame
    video_t    real,                      -- seconds into the source video, when there is one
    source     text not null check (source in ('model', 'simulated')),
    model      text,
    event_id   bigint references event(id),
    resolved_at timestamptz
);
create index if not exists vision_event_time on vision_event (time desc);
create index if not exists vision_event_camera on vision_event (camera, time desc);
