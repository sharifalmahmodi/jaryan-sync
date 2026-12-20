"""Minimal clinic integration example (see README quick start)."""
import os
from jaryan.client import JaryanClient

client = JaryanClient(
    site_id="clinic-taiz",
    hub_url=os.environ.get("JARYAN_HUB", "http://127.0.0.1:8790"),
    token=os.environ["JARYAN_SITE_TOKEN"],
    queue_path="clinic-queue.db",
)
# Works fully offline:
client.write("visit-1042", {"vaccine": "BCG", "status": "done"}, priority=9)
client.write("stock-7", {"item": "ORS", "count": 34}, priority=4)
# When a link appears, spend only the bytes we actually have:
print(client.sync(budget_bytes=64_000))
