"""Command line: init a hub, serve it, run the field demo, load-test it."""
from __future__ import annotations

import argparse
import json
import random
import statistics
import threading
import time
import urllib.request

from .client import JaryanClient
from .model import Operation
from .server import serve
from .store import Store


def cmd_init(args):
    store = Store(args.db)
    admin = store.add_admin_token()
    print(json.dumps({"db": args.db, "admin_token": admin,
                      "note": "store this token safely; shown once"},
                     ensure_ascii=False, indent=2))


def cmd_serve(args):
    store = Store(args.db)
    httpd = serve(store, args.host, args.port)
    print(f"jaryan hub on http://{args.host}:{args.port}  console: /console")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass


def cmd_demo(args):
    """End-to-end field story: two clinics offline, one short link window."""
    store = Store(":memory:")
    admin = store.add_admin_token()
    httpd = serve(store, "127.0.0.1", 0)
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    hub = f"http://127.0.0.1:{port}"
    tokens = {sid: store.add_site(sid, name, kind) for sid, name, kind in [
        ("clinic-taiz", "عيادة تعز", "clinic"),
        ("school-sanaa", "مدرسة صنعاء", "school"),
        ("hospital-aden", "مستشفى عدن", "hospital")]}
    rng = random.Random(42)
    clients = {}
    for sid, tok in tokens.items():
        c = JaryanClient(sid, hub, tok)
        clients[sid] = c
        for i in range(60):
            c.write(f"{sid}-record-{i % 25}",
                    {"name": f"حالة {i}", "status": rng.choice(
                        ["تطعيم", "متابعة", "إحالة", "تسجيل"]),
                     "notes": "ملاحظة ميدانية " * rng.randint(1, 6)},
                    priority=rng.choice([2, 5, 5, 8, 10]))
        print(f"{sid}: {c.pending()} ops queued offline")
    for sid, c in clients.items():
        result = c.sync(budget_bytes=args.budget)
        print(f"{sid} sync @ {args.budget}B budget -> {json.dumps(result, ensure_ascii=False)}")
    print("hub metrics:", json.dumps(store.metrics(), ensure_ascii=False))
    httpd.shutdown()


def cmd_loadtest(args):
    store = Store(":memory:")
    store.add_admin_token()
    httpd = serve(store, "127.0.0.1", 0)
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    hub = f"http://127.0.0.1:{port}"
    latencies = []
    start = time.time()
    total_ops = 0
    for s in range(args.sites):
        sid = f"site-{s}"
        tok = store.add_site(sid, sid)
        c = JaryanClient(sid, hub, tok)
        for i in range(args.ops_per_site):
            c.write(f"rec-{i % 200}", {"v": i, "note": "x" * 120},
                    priority=1 + (i % 10))
        t0 = time.time()
        c.sync(budget_bytes=args.budget)
        latencies.append((time.time() - t0) * 1000)
        total_ops += args.ops_per_site
    elapsed = time.time() - start
    print(json.dumps({
        "sites": args.sites, "ops_per_site": args.ops_per_site,
        "total_ops": total_ops, "elapsed_s": round(elapsed, 2),
        "ops_per_second": round(total_ops / elapsed),
        "sync_latency_ms_median": round(statistics.median(latencies), 1),
        "sync_latency_ms_p95": round(sorted(latencies)[int(0.95 * len(latencies)) - 1], 1),
        "hub_metrics": store.metrics(),
    }, ensure_ascii=False, indent=2))
    httpd.shutdown()


def main(argv=None):
    p = argparse.ArgumentParser(prog="jaryan",
                                description="Bandwidth-budgeted offline-first record sync")
    sub = p.add_subparsers(dest="cmd", required=True)
    pi = sub.add_parser("init"); pi.add_argument("--db", default="jaryan.db")
    pi.set_defaults(fn=cmd_init)
    ps = sub.add_parser("serve"); ps.add_argument("--db", default="jaryan.db")
    ps.add_argument("--host", default="0.0.0.0"); ps.add_argument("--port", type=int, default=8790)
    ps.set_defaults(fn=cmd_serve)
    pd = sub.add_parser("demo"); pd.add_argument("--budget", type=int, default=6000)
    pd.set_defaults(fn=cmd_demo)
    pl = sub.add_parser("loadtest")
    pl.add_argument("--sites", type=int, default=20)
    pl.add_argument("--ops-per-site", type=int, default=500)
    pl.add_argument("--budget", type=int, default=65536)
    pl.set_defaults(fn=cmd_loadtest)
    args = p.parse_args(argv)
    args.fn(args)


if __name__ == "__main__":
    main()
