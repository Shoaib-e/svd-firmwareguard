#!/usr/bin/env python3
"""
SVD FirmwareGuard benchmark.  Run from the PROJECT ROOT (the folder that contains backend/).

  # 1) score code written by someone else (e.g. Claude's baseline) as an extra arm
  python benchmark/run_benchmark.py import --svd svd_data/STM32H523.svd --arm claude --dir benchmark/baseline_claude

  # 2) run your own LLM through the three arms (resumable, rate-limit friendly)
  python benchmark/run_benchmark.py run --svd svd_data/STM32H523.svd --arms plain grounded guard --reps 3

  # 3) statistics
  python benchmark/run_benchmark.py report

Arms
  plain     same LLM, no SVD context, no verification            (the "normal AI" baseline)
  grounded  same LLM + exact SVD context, ONE attempt, no retries (isolates the context)
  guard     same LLM + SVD context + verify/auto-fix loop         (your full system)
  <other>   any code you import with the `import` command

Success = the SVD verifier reports no errors AND the code actually uses the requested peripheral.
"""
import argparse
import csv
import json
import math
import os
import re
import statistics
import sys
import time
from collections import Counter, defaultdict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from backend.core.svd_engine import SVDGuard                       # noqa: E402
from backend.core import llm_agent as la                            # noqa: E402
from backend.core.guard_pipeline import run_guard_pipeline          # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_PROMPTS = os.path.join(HERE, "prompts.json")
DEFAULT_OUT = os.path.join(HERE, "results.jsonl")


# ----------------------------------------------------------------------------- scoring
def _loc(code: str) -> int:
    c = re.sub(r"/\*.*?\*/", "", code, flags=re.S)
    c = re.sub(r"//[^\n]*", "", c)
    return sum(1 for line in c.splitlines() if line.strip())


def score(guard: SVDGuard, code: str, must_use) -> dict:
    rep = guard.verify(code)
    covers = bool(code.strip()) and all(re.search(m, code) for m in must_use)
    return {
        "verified": rep.ok,
        "covers": covers,
        "success": rep.ok and covers,
        "n_errors": len(rep.errors),
        "errors": [i.code for i in rep.errors],
        "warnings": [i.code for i in rep.warnings if i.code != "MAGIC_BIT"],
        "magic_bits": sum(1 for i in rep.warnings if i.code == "MAGIC_BIT"),
        "loc": _loc(code),
        "needs_vendor_header": bool(re.search(r'#\s*include\s*[<"](?!svd_device|std|string)', code)),
    }


# ----------------------------------------------------------------------------- LLM plumbing
class Meter:
    """Counts LLM calls/tokens and keeps under the free-tier requests-per-minute limit."""

    def __init__(self, sleep):
        self.sleep, self.last = sleep, 0.0
        self.reset()

    def reset(self):
        self.calls, self.tokens = 0, 0

    def wrap(self, orig):
        def call(*a, **k):
            wait = self.sleep - (time.time() - self.last)
            if wait > 0:
                time.sleep(wait)
            self.calls += 1
            try:
                r = orig(*a, **k)
            finally:
                self.last = time.time()
            u = getattr(r, "usage", None)
            self.tokens += int(getattr(u, "total_tokens", 0) or 0)
            return r
        return call


def plain_generate(gen, device, prompt):
    msgs = [{"role": "system", "content": f"You are an expert embedded firmware engineer. "
                                          f"Write C firmware for the {device}. Output only C code."},
            {"role": "user", "content": prompt}]
    errs = []
    for model in gen.models:
        try:
            r = la.completion(model=model, messages=msgs, timeout=90)
            txt = (r.choices[0].message.content or "").strip()
            if txt:
                gen.last_model_used = model
                return la.LLMGenerator._strip_markdown_fences(txt)
        except la.FAILOVER_ERRORS as e:
            errs.append(f"{model}: {type(e).__name__}")
    raise RuntimeError("all models failed: " + "; ".join(errs))


def run_one(arm, guard, gen, p, a):
    first = None
    if arm == "plain":
        code, attempts = plain_generate(gen, guard.device, p["prompt"]), 1
    else:
        res = run_guard_pipeline(a.svd, p["prompt"], gen, 1 if arm == "grounded" else a.retries)
        code, attempts = res["code"], len(res["attempts"])
        first = score(guard, res["attempts"][0]["generated_code"], p["must_use"])["success"]
    rec = score(guard, code, p["must_use"])
    rec.update(attempts=attempts, first_attempt_success=rec["success"] if first is None else first,
               code=code, model=getattr(gen, "last_model_used", None))
    return rec


# ----------------------------------------------------------------------------- storage
def load_prompts(path, ids=None):
    P = json.load(open(path, encoding="utf-8"))
    return [p for p in P if not ids or p["id"] in ids]


def load_results(path):
    out = []
    if os.path.exists(path):
        for line in open(path, encoding="utf-8"):
            if line.strip():
                out.append(json.loads(line))
    return out


def append(path, rec):
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec) + "\n")


# ----------------------------------------------------------------------------- commands
def cmd_import(a):
    guard = SVDGuard.load(a.svd)
    have = {(r["arm"], r["id"], r["rep"]) for r in load_results(a.out) if r.get("status") == "ok"}
    n = 0
    for p in load_prompts(a.prompts):
        path = os.path.join(a.dir, p["id"] + ".c")
        if not os.path.exists(path) or (a.arm, p["id"], 0) in have:
            continue
        code = open(path, encoding="utf-8").read()
        rec = score(guard, code, p["must_use"])
        rec.update(arm=a.arm, id=p["id"], rep=0, status="ok", category=p["category"], attempts=1,
                   first_attempt_success=rec["success"], calls=0, tokens=0, seconds=0, code=code)
        append(a.out, rec)
        n += 1
    print(f"imported {n} file(s) as arm '{a.arm}' -> {a.out}")


def cmd_rescore(a):
    """Re-grade every stored result with the CURRENT verifier (no LLM calls needed)."""
    import shutil
    guard = SVDGuard.load(a.svd)
    prompts = {p["id"]: p for p in load_prompts(a.prompts)}
    rows = load_results(a.out)
    shutil.copyfile(a.out, a.out + ".bak")
    changed = 0
    for r in rows:
        if r.get("status") != "ok" or r["id"] not in prompts:
            continue
        before = r["success"]
        r.update(score(guard, r["code"], prompts[r["id"]]["must_use"]))
        if r["arm"] != "guard":          # single-attempt arms: first attempt == final result
            r["first_attempt_success"] = r["success"]
        changed += before != r["success"]
    with open(a.out, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r) + "\n")
    print(f"rescored {len(rows)} records; {changed} verdict(s) changed. Backup: {a.out}.bak")


def cmd_run(a):
    guard = SVDGuard.load(a.svd)
    prompts = load_prompts(a.prompts, set(a.ids.split(",")) if a.ids else None)
    done = {(r["arm"], r["id"], r["rep"]) for r in load_results(a.out) if r.get("status") == "ok"}
    meter = Meter(a.sleep)
    la.completion = meter.wrap(la.completion)
    la.litellm.suppress_debug_info = True
    gen = la.LLMGenerator()
    if a.model:
        gen.models = [a.model]
        print(f"Pinned to one model for ALL arms (no fallback): {a.model}")
    todo = [(r_, p, ar) for r_ in range(a.reps) for p in prompts for ar in a.arms
            if (ar, p["id"], r_) not in done]
    total = len(prompts) * len(a.arms) * a.reps
    print(f"{len(todo)} runs to do ({total - len(todo)} of these already finished). Models: {gen.models}")
    print("Each run waits for the LLM and pauses between calls (free-tier limit), so one run can take 10-60 s.\n", flush=True)
    fails, n = 0, 0
    for rep in range(a.reps):
        for p in prompts:
            for arm in a.arms:
                if (arm, p["id"], rep) in done:
                    continue
                meter.reset()
                t0 = time.time()
                print(f"... running rep{rep} {arm:8s} {p['id']}", flush=True)
                try:
                    rec = run_one(arm, guard, gen, p, a)
                    rec["status"], fails = "ok", 0
                except Exception as e:                                  # LLM/quota problems
                    rec, fails = {"status": "llm_error", "error": str(e)[:300]}, fails + 1
                rec.update(arm=arm, id=p["id"], rep=rep, category=p["category"], calls=meter.calls,
                           tokens=meter.tokens, seconds=round(time.time() - t0, 1))
                append(a.out, rec)
                n += 1
                flag = {"ok": "PASS" if rec.get("success") else "FAIL", "llm_error": "LLM-ERR"}[rec["status"]]
                print(f"[{n}] rep{rep} {arm:8s} {p['id']:15s} {flag:7s} calls={meter.calls} {rec['seconds']}s")
                if fails >= 3:
                    print("\nStopping: 3 LLM failures in a row (probably the daily free quota).\n"
                          "Run the same command again later; finished runs are skipped.")
                    return
    print("done. Now run:  python benchmark/run_benchmark.py report")


# ----------------------------------------------------------------------------- statistics
def wilson(k, n, z=1.96):
    if n == 0:
        return 0.0, 0.0
    p, d = k / n, 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return max(0.0, c - h), min(1.0, c + h)


def mcnemar(b, c):
    """Exact two-sided McNemar test on discordant pairs."""
    n = b + c
    if n == 0:
        return 1.0
    k = min(b, c)
    return min(1.0, 2 * sum(math.comb(n, i) for i in range(k + 1)) / 2 ** n)


def pct(x):
    return f"{100 * x:.0f}%"


def cmd_report(a):
    rows = load_results(a.out)
    ok = [r for r in rows if r.get("status") == "ok"]
    errs = Counter(r["arm"] for r in rows if r.get("status") == "llm_error")
    if not ok:
        sys.exit("no finished runs in " + a.out)
    by_arm = defaultdict(list)
    for r in ok:
        by_arm[r["arm"]].append(r)
    note = ""
    ids_by_arm = {ar: {r["id"] for r in R} for ar, R in by_arm.items()}
    common = set.intersection(*ids_by_arm.values())
    everything = set().union(*ids_by_arm.values())
    if not a.all and common and common != everything:
        ok = [r for r in ok if r["id"] in common]
        by_arm = defaultdict(list)
        for r in ok:
            by_arm[r["arm"]].append(r)
        note = (f"Only the {len(common)} prompt(s) that every arm completed are compared "
                f"(use --all to include the rest).")
    arms = sorted(by_arm, key=lambda x: ({"plain": 0, "grounded": 1, "guard": 2}.get(x, -1), x))
    L = ["# SVD FirmwareGuard benchmark report", ""] + ([note, ""] if note else [])

    L += ["## 1. Headline numbers", "",
          "| Arm | Runs | Success | 95% CI | First attempt | Errors/run | Warnings/run | Self-contained | LLM calls | Tokens | Sec/run | Tokens per success |",
          "|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for arm in arms:
        R = by_arm[arm]
        n, k = len(R), sum(r["success"] for r in R)
        lo, hi = wilson(k, n)
        fa = sum(r["first_attempt_success"] for r in R)
        tok = sum(r["tokens"] for r in R)
        L.append(f"| {arm} | {n} | {k}/{n} ({pct(k / n)}) | {pct(lo)} to {pct(hi)} | {pct(fa / n)} | "
                 f"{statistics.mean(r['n_errors'] for r in R):.2f} | {statistics.mean(len(r['warnings']) for r in R):.2f} | "
                 f"{pct(sum(not r['needs_vendor_header'] for r in R) / n)} | "
                 f"{statistics.mean(r['calls'] for r in R):.1f} | {statistics.mean(r['tokens'] for r in R):.0f} | "
                 f"{statistics.mean(r['seconds'] for r in R):.1f} | {(f'{tok / k:.0f}' if k and tok else '-')} |")
    L += ["", "Which model produced the code (arms are only comparable if these match):", "",
          "| Arm | Models |", "|---|---|"]
    for arm in arms:
        c = Counter(r.get("model") or "hand-written" for r in by_arm[arm])
        L.append(f"| {arm} | " + ", ".join(f"{m}: {n}" for m, n in c.most_common()) + " |")
    if errs:
        L += ["", "LLM errors excluded (not counted as failures): " + ", ".join(f"{k}: {v}" for k, v in errs.items())]

    L += ["", "## 2. Head-to-head (paired by prompt and repetition)", "",
          "| A | B | Pairs | A only wins | B only wins | Both pass | Both fail | Change (B minus A) | p-value | Reading |",
          "|---|---|---|---|---|---|---|---|---|---|"]
    keyed = {arm: {(r["id"], r["rep"]): r for r in by_arm[arm]} for arm in arms}
    for i, A in enumerate(arms):
        for B in arms[i + 1:]:
            common = sorted(set(keyed[A]) & set(keyed[B]))
            if not common:
                continue
            both = sum(keyed[A][k]["success"] and keyed[B][k]["success"] for k in common)
            neither = sum(not keyed[A][k]["success"] and not keyed[B][k]["success"] for k in common)
            aw = sum(keyed[A][k]["success"] and not keyed[B][k]["success"] for k in common)
            bw = sum(keyed[B][k]["success"] and not keyed[A][k]["success"] for k in common)
            p = mcnemar(aw, bw)
            diff = (bw - aw) / len(common)
            read = "too few differences to tell" if aw + bw < 5 else ("significant" if p < 0.05 else "not significant")
            L.append(f"| {A} | {B} | {len(common)} | {aw} | {bw} | {both} | {neither} | {100 * diff:+.0f} points | {p:.3f} | {read} |")

    L += ["", "## 3. What goes wrong (error types per 100 runs)", ""]
    kinds = sorted({e for r in ok for e in r["errors"]})
    if kinds:
        L += ["| Error | " + " | ".join(arms) + " |", "|---|" + "---|" * len(arms)]
        for kd in kinds:
            L.append(f"| {kd} | " + " | ".join(
                f"{100 * sum(r['errors'].count(kd) for r in by_arm[ar]) / len(by_arm[ar]):.0f}" for ar in arms) + " |")
    else:
        L.append("No verifier errors in any arm.")
    wk = sorted({w for r in ok for w in r["warnings"]})
    if wk:
        L += ["", "| Warning (not counted as failure) | " + " | ".join(arms) + " |", "|---|" + "---|" * len(arms)]
        for w in wk:
            L.append(f"| {w} | " + " | ".join(
                f"{100 * sum(r['warnings'].count(w) for r in by_arm[ar]) / len(by_arm[ar]):.0f}" for ar in arms) + " |")

    cats = sorted({r["category"] for r in ok})
    L += ["", "## 4. Success rate by task type", "", "| Category | " + " | ".join(arms) + " |", "|---|" + "---|" * len(arms)]
    for c in cats:
        cells = []
        for ar in arms:
            R = [r for r in by_arm[ar] if r["category"] == c]
            cells.append(f"{pct(sum(r['success'] for r in R) / len(R))} ({len(R)})" if R else "-")
        L.append(f"| {c} | " + " | ".join(cells) + " |")

    L += ["", "## 5. How to read this honestly", "",
          "- Success means: no verifier errors AND the code uses the requested peripheral. It does NOT prove the firmware works on real hardware (clock tree, pin choice, timing and silicon errata are outside the SVD).",
          "- The verifier is also the oracle inside the `guard` loop, so use the First attempt column to judge the SVD context itself, and Success to judge the whole loop.",
          "- Arms that include vendor headers (Self-contained below 100%) cannot be compiler-checked; their vendor-specific macros are only warned about.",
          "- Free-tier LLM outputs vary run to run. Use at least 3 repetitions and trust the confidence intervals, not single numbers.",
          "- Compare cost columns only between arms that call the LLM (plain, grounded, guard)."]
    text = "\n".join(L)
    print(text)
    md = a.md or os.path.join(HERE, "report.md")
    open(md, "w", encoding="utf-8").write(text + "\n")
    cs = a.csv or os.path.join(HERE, "runs.csv")
    with open(cs, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["arm", "id", "rep", "category", "success", "first_attempt_success", "n_errors", "errors",
                    "warnings", "attempts", "calls", "tokens", "seconds", "loc", "magic_bits", "model"])
        for r in ok:
            w.writerow([r["arm"], r["id"], r["rep"], r["category"], int(r["success"]), int(r["first_attempt_success"]),
                        r["n_errors"], "|".join(r["errors"]), "|".join(r["warnings"]), r["attempts"], r["calls"],
                        r["tokens"], r["seconds"], r["loc"], r["magic_bits"], r.get("model") or ""])
    print(f"\nwrote {md} and {cs}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("import", "run", "report", "rescore"):
        sp = sub.add_parser(name)
        sp.add_argument("--out", default=DEFAULT_OUT)
        sp.add_argument("--prompts", default=DEFAULT_PROMPTS)
        if name != "report":
            sp.add_argument("--svd", required=True)
        if name == "import":
            sp.add_argument("--arm", default="claude")
            sp.add_argument("--dir", required=True)
        if name == "run":
            sp.add_argument("--arms", nargs="+", default=["plain", "grounded", "guard"])
            sp.add_argument("--reps", type=int, default=3)
            sp.add_argument("--retries", type=int, default=3)
            sp.add_argument("--sleep", type=float, default=13.0, help="seconds between LLM calls (free tier ~5/min)")
            sp.add_argument("--ids", default="", help="comma-separated prompt ids to run")
            sp.add_argument("--model", default="", help="pin ONE model for every arm, e.g. gemini/gemini-3.5-flash-lite")
        if name == "report":
            sp.add_argument("--all", action="store_true", help="do not restrict to prompts every arm completed")
            sp.add_argument("--md")
            sp.add_argument("--csv")
    a = ap.parse_args()
    {"import": cmd_import, "run": cmd_run, "report": cmd_report, "rescore": cmd_rescore}[a.cmd](a)


if __name__ == "__main__":
    main()
