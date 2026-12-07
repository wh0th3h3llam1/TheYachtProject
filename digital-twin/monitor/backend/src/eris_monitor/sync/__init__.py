"""Store-and-forward copy of alarm and governor records to an optional shore/cloud endpoint.

The boat never depends on the shore. Every alarm (new, acknowledged, resolved), governor decision and approval
seen on the bus is written to the ``outbox`` table. With ``shore_url`` empty (the default) that is all that
happens: the rows wait, and no network call is made. With ``shore_url`` set a forwarder thread POSTs them, oldest
first, in batches:

* body: ``{"vessel": ..., "sent_ts": ..., "records": [{"id", "topic", "created_ts", "attempt", "payload"}]}``
* any 2xx answer marks the whole batch sent; anything else (other status, timeout, refused connection) leaves it
  queued and the link backs off exponentially (2 s, 4 s, 8 s ... capped at 5 min) with jitter.
* delivery is at-least-once: a batch whose 2xx answer was lost is sent again with the same ids, so the shore
  must de-duplicate on ``id``. Ids are stable: the record's own id, or ``<alert id>:<status>`` for an alert
  acknowledgement or resolution.
* order: rows go out in ``created_ts`` order, and a later row is never sent before an earlier unsent one.

The table is bounded (``sync_max_rows``, ``sync_max_age_days``): sent rows are deleted first, oldest first; if
that is not enough, the oldest unsent governor records go; unsent alarms are never dropped.
"""
from .service import SyncService, http_transport, outbox_id

__all__ = ["SyncService", "http_transport", "outbox_id"]
