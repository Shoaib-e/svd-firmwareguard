"""Shows WHY runs failed, re-checking the stored code with the current verifier.
Usage (from the project root):
    python failures.py --arm plain --svd svd_data/STM32H523.svd
    python failures.py --arm grounded --svd svd_data/STM32H523.svd --limit 20
"""
import argparse, json, os, sys
sys.path.insert(0, os.getcwd())
from backend.core.svd_engine import SVDGuard

ap = argparse.ArgumentParser()
ap.add_argument("--arm", default="plain")
ap.add_argument("--svd", required=True)
ap.add_argument("--results", default="benchmark/results.jsonl")
ap.add_argument("--limit", type=int, default=12)
a = ap.parse_args()

guard = SVDGuard.load(a.svd)
rows = [json.loads(l) for l in open(a.results, encoding="utf-8") if l.strip()]
bad = [r for r in rows if r.get("arm") == a.arm and r.get("status") == "ok" and not r["success"]]
print(f"{len(bad)} failing run(s) for arm '{a.arm}'. Showing up to {a.limit}.\n")
for r in bad[:a.limit]:
    rep = guard.verify(r["code"], compile_check=False)
    print(f"=== {r['id']} (run {r['rep']}) model={r.get('model')}")
    if not r["covers"]:
        print("   (code does not use the requested peripheral)")
    for i in rep.errors:
        print("   X", str(i)[:200])
