"""Pre-presentation check: is every part of the demo working end to end?

Run with the backend running:
  yacht-monitoring-prototype\\backend\\.venv\\Scripts\\python.exe scripts\\demo_check.py
"""

import json
import sys
import time
import urllib.parse
import urllib.request

API = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"


def call(method: str, path: str):
    req = urllib.request.Request(API + path, method=method)
    with urllib.request.urlopen(req, timeout=120) as resp:
        return json.loads(resp.read().decode("utf-8"))


def main():
    health = call("GET", "/health")
    print(f"backend      ok  v{health['version']}")
    llm = health["llm"]
    print(f"AI analyst   {'ok ' if llm['available'] else 'OFF'} {llm['provider']} {llm['model'] or ''}  ({llm['reason']})")
    trained = [d for d in health["detectors"] if "trained" in d.get("method", "")]
    print(f"detectors    {len(health['detectors'])} ({'includes trained YOLO' if trained else 'classical only'})")

    videos = call("GET", "/videos")
    print(f"sample clips {len(videos)}")
    target = next((v["filename"] for v in videos if "fire" in v["filename"]), videos[0]["filename"])
    result = call("POST", f"/videos/{urllib.parse.quote(target)}/analyze")
    events = [(e["event_type"], e["confidence"]) for e in result["events"]]
    print(f"analysis     {target}: {events} in {result['processing_ms']:.0f} ms")
    if not result["alert_ids"]:
        print("FAIL: no alert raised")
        sys.exit(1)

    alert_id = result["alert_ids"][0]
    for _ in range(30):
        alert = call("GET", f"/alerts/{alert_id}")
        if alert["llm_status"] != "pending":
            break
        time.sleep(1)
    print(f"AI review    alert #{alert_id}: {alert['llm_status']} via {alert['llm_provider']} -> verdict {alert['llm_verdict']} "
          f"({alert['llm_latency_ms']} ms)")
    print(f"             {alert['explanation'][:160]}")
    for path in ("/datasets", "/knowledge", "/benchmark", "/stats"):
        data = call("GET", path)
        print(f"{path:12} ok ({len(data) if isinstance(data, list) else ', '.join(list(data)[:4])})")
    print("\nAll checks passed." if alert["llm_status"] in ("done", "fallback") else "\nAI review did not finish.")


if __name__ == "__main__":
    main()
