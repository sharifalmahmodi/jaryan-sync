#!/usr/bin/env python3
"""Fetch the benchmark data from the Arabic Wikipedia API (CC BY-SA content;
metadata only for recent-changes).  Respectful rate: 500 rows/request."""
import json, os, random, sys, time, urllib.parse, urllib.request

UA = {"User-Agent": "JaryanResearch/0.1 (github sharifalmahmodi)"}

def api(params):
    url = "https://ar.wikipedia.org/w/api.php?" + urllib.parse.urlencode(params)
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA),
                                timeout=30) as r:
        return json.load(r)

def main(out_dir, start="2026-12-19T00:00:00Z", end="2026-12-05T00:00:00Z",
         max_rows=40000):
    os.makedirs(out_dir, exist_ok=True)
    rows, cont = [], None
    while len(rows) < max_rows:
        p = dict(action="query", list="recentchanges",
                 rcprop="title|timestamp|sizes|user|flags|ids",
                 rctype="edit|new", rcnamespace="0", rclimit="500",
                 rcdir="older", rcstart=start, rcend=end, format="json")
        if cont:
            p["rccontinue"] = cont
        d = api(p)
        rows += d["query"]["recentchanges"]
        cont = d.get("continue", {}).get("rccontinue")
        if not cont:
            break
        time.sleep(0.2)
    with open(os.path.join(out_dir, "arwiki_recentchanges.jsonl"), "w") as f:
        for r in rows[:max_rows]:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    print("recentchanges", len(rows))

if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "data")
