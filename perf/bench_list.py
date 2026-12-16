"""Times the employee list the screen downloads (manager list, hr first screen, hr search) in-process.

A quick check that does not need k6:  PYTHONPATH=. HR_DB_PATH=perf/out/hr_perf.sqlite python perf/bench_list.py perf/out/actors.json
Run it with PYTHONPATH pointing at this checkout, so it imports this hr_app and not an installed copy.
"""
import json
import statistics
import sys
import time
from pathlib import Path

from fastapi.testclient import TestClient

from hr_app.main import create_app

c = TestClient(create_app())
a = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
h = lambda t: {"Authorization": f"Bearer {t}"}
def run(label, path, tok, n):
    ts, size = [], 0
    for i in range(n):
        t = time.perf_counter(); r = c.get(path, headers=h(tok(i))); ts.append((time.perf_counter() - t) * 1000); size = len(r.content)
        assert r.status_code == 200, r.status_code
    ts.sort(); print(f"{label:28s} median {statistics.median(ts):8.1f} ms  p95 {ts[int(len(ts)*.95)-1]:8.1f} ms  size {size/1024:9.1f} KB  (n={n})")
ms = a["managers"]
run("manager list", "/api/employees", lambda i: ms[i % len(ms)]["token"], 40)
run("hr list (first screen)", "/api/employees", lambda i: a["hr_token"], 5)
run("hr search (4 chars)", "/api/employees?q=%E7%A4%BE%E5%93%A10123", lambda i: a["hr_token"], 40)
