"""an_sweep.py OUT.json: each config's sweeps vs the reference (both floor-relative)."""
import os as _os, sys as _sys
HERE = _os.path.dirname(_os.path.abspath(__file__))

import json, sys, statistics as st
d = json.load(open(sys.argv[1])); F = d["freqs"]; R = d["res"]
# floor-relative per span (a jump of > 1 MHz between steps starts a new span: bands have different floors)
SPANS, s0 = [], 0
for i in range(1, len(F) + 1):
    if i == len(F) or F[i] - F[i - 1] > 1.0:
        SPANS.append((s0, i)); s0 = i

def rel(v):
    out = [None] * len(v)
    for a, b in SPANS:
        g = sorted(x for x in v[a:b] if x is not None); fl = g[len(g) * 3 // 10] if g else 0
        for i in range(a, b):
            out[i] = None if v[i] is None else v[i] - fl
    return out
refs = [rel(s["vals"]) for s in R["ref"]]
ref = [st.median([r[i] for r in refs if r[i] is not None]) if any(r[i] is not None for r in refs) else None for i in range(len(F))]
peaks = [i for i, x in enumerate(ref) if x is not None and x >= 8]
print("reference peaks (>=8 dB over floor):", ", ".join("%.3f(+%.0f)" % (F[i], ref[i]) for i in peaks))
refnoise = [abs(refs[0][i] - refs[1][i]) for i in range(len(F)) if len(refs) > 1 and refs[0][i] is not None and refs[1][i] is not None]
if refnoise: print("ref repeatability: median |diff| %.1f dB, p95 %.1f" % (st.median(refnoise), sorted(refnoise)[int(len(refnoise) * .95)]))
for name, sw in R.items():
    for k, s in enumerate(sw):
        v = rel(s["vals"])
        e = [v[i] - ref[i] for i in range(len(F)) if v[i] is not None and ref[i] is not None]
        if not e: print(name, "no data"); continue
        big = sum(1 for x in e if abs(x) > 5)
        hit = sum(1 for i in peaks if v[i] is not None and v[i] >= ref[i] - 5)
        false = sum(1 for i, x in enumerate(v) if x is not None and x >= 8 and ref[i] is not None and ref[i] < 4)
        w = s.get("waits") or []
        wt = " mean wait %4.1f ms (long %3.0f%%)" % (sum(w) / len(w), 100 * sum(1 for x in w if x == max(w)) / len(w)) if w and len(set(w)) > 1 else (" wait %4.1f ms" % w[0] if w else "")
        pk = " ".join("%+d" % (v[i] - ref[i]) if v[i] is not None else "--" for i in peaks)
        print("%-12s #%d %5.1f s  rms %.1f  |err|>5: %3d/%d  peaks found %d/%d  false %d%s | peak err %s" %
              (name, k, s["secs"], (sum(x * x for x in e) / len(e)) ** .5, big, len(e), hit, len(peaks), false, wt, pk))
