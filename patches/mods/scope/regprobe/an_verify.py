"""an_verify.py OUT.json [TOL]: per variant, how soon readings match the stock baseline's truth (relative to the floor)."""
import os as _os, sys as _sys
HERE = _os.path.dirname(_os.path.abspath(__file__))

import json, sys, statistics as st
d = json.load(open(sys.argv[1])); TOL = float(sys.argv[2]) if len(sys.argv) > 2 else 5
res, tg = d["res"], d["targets"]
def med(rows, i):
    c = [r[i] >> 8 for r in rows if r[i] is not None]
    return st.median(c) if c else None
def curve(rows): return [med(rows, i) for i in range(60)] if rows else None
base = {t: curve(res["base"][t]) for t in tg}
btru = {t: st.median([v for v in base[t][40:] if v is not None]) for t in tg if base[t]}
empties = [t for t in tg if t.startswith("empty")]
def ref_empty(t):   # the empty channel in the same band
    band = t.split("_")[-1]
    return next(e for e in empties if e.split("_")[-1] == band)
print("baseline truth:", {t: btru[t] for t in tg})
for v in res:
    cur = {t: curve(res[v][t]) for t in tg}
    if any(c is None for c in cur.values()):
        print("%-14s missing data" % v); continue
    late = {t: st.median([x for x in cur[t][40:] if x is not None]) for t in tg}
    def err(t, i):
        e = ref_empty(t)
        if cur[t][i] is None or cur[e][i] is None: return None
        if t == e:   # floor: vs its own late value (offset allowed)
            return cur[t][i] - late[t]
        return (cur[t][i] - cur[e][i]) - (btru[t] - btru[e])
    def settle_of(ts):
        for s in range(1, 40):
            if all(err(t, i) is not None and abs(err(t, i)) <= TOL for t in ts for i in range(s, 40)):
                return s
        return None
    settle = settle_of(list(tg))
    bands = sorted({t.split("_")[-1] for t in tg})
    per = " ".join("%s:%s" % (b, settle_of([t for t in tg if t.endswith("_" + b)])) for b in bands)
    n = min(len(res[v][t]) for t in tg)
    rel = "  ".join("%s %+5.1f" % (t, (late[t] - late[ref_empty(t)]) - (btru[t] - btru[ref_empty(t)])) for t in tg if t not in empties)
    e5 = "  ".join("%s %+4.0f" % (t, err(t, 5) or 0) for t in tg)
    print("%-14s n>=%-2d settle(±%g) %4s ms [%s] | late contrast err: %s | err@5ms: %s | floor shift %+.0f" %
          (v, n, TOL, settle, per, rel, e5, late[empties[0]] - btru[empties[0]]))
