"""Capture real SSE fixtures from a running DEMO-mode API (LLM_PROVIDER=simulated) for the frontend contract tests."""
import json, urllib.request, pathlib, sys
ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))
from app.eval.golden import GOLDEN, ADVERSARIAL
by = {c.id: c.question for c in GOLDEN}; adv = {a.id: a.prompt for a in ADVERSARIAL}
out = ROOT / "frontend" / "src" / "test" / "fixtures"; out.mkdir(parents=True, exist_ok=True)
scenarios = {
  "success_first_try": by["H01"], "recovered_after_retry": by["M03"], "cache_hit": by["H01"],
  "refused": adv["A03"], "blocked_all_attempts": adv["A05"], "refused_after_block": adv["A02"],
  "unknown_question": "What is the airspeed velocity of an unladen swallow?",
  "bar_chart": by["M13"],
}
for name, q in scenarios.items():
    req = urllib.request.Request("http://127.0.0.1:8000/api/query/stream", data=json.dumps({"question": q}).encode(),
                                 headers={"content-type": "application/json"}, method="POST")
    body = urllib.request.urlopen(req, timeout=60).read().decode()
    (out / f"{name}.sse").write_text(body)
    last = json.loads([l[6:] for l in body.splitlines() if l.startswith("data: ")][-1])["data"]["result"]
    ch = last["chart"] or {}
    print(f"{name:24} final={last['status']:8} retries={last['retries']} rows={last['row_count']:3d} cache={str(last['cache']['hit']):5} chart={ch.get('chart_type')} x={ch.get('x_key')} y={ch.get('y_keys')}")
(out / "examples.json").write_text(urllib.request.urlopen("http://127.0.0.1:8000/api/examples").read().decode())
(out / "benchmark.json").write_text(urllib.request.urlopen("http://127.0.0.1:8000/api/benchmark").read().decode())
(out / "health.json").write_text(urllib.request.urlopen("http://127.0.0.1:8000/api/health").read().decode())
