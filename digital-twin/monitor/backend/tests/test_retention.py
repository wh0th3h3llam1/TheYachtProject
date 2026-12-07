"""Evidence retention: old and over-budget files go, files of unresolved alarms never do."""
import os
import time

from eris_monitor.bus import InProcBus
from eris_monitor.evidence import EvidenceWorker


def test_retention_removes_old_and_over_budget_files_but_keeps_open_alarms(tmp_path):
    w = EvidenceWorker(InProcBus(threaded=False), None, None, tmp_path)
    now = time.time()
    def put(name, age_days, size=1000):
        p = tmp_path / name
        p.write_bytes(b"x" * size)
        os.utime(p, (now - age_days * 86400, now - age_days * 86400))
        return p
    old_open = put("alopen_snapshot.jpg", 100)
    old_closed = put("alclosed_snapshot.jpg", 100)
    mid = put("almid_clip.mp4", 5, 3000)
    new = put("alnew_clip.mp4", 1, 3000)
    w.prune(now, 90 * 86400, 4000, protected={"alopen"})
    assert old_open.exists()            # unresolved alarm: kept however old
    assert not old_closed.exists()      # past the retention period
    assert not mid.exists() and new.exists()   # over budget: the oldest goes first
