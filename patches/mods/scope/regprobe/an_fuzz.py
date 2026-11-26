import os as _os, sys as _sys
HERE = _os.path.dirname(_os.path.abspath(__file__))
_sys.path[:0] = [HERE, _os.path.join(HERE, "..", "..", "..", "..", "tools")]
import json, os, sys, statistics as st
TOL = 5
def curves(raw, sh=8):
    med = {}
    for tg in ("e", "s"):
        rows = [[(v >> sh) & 0xFF if v is not None else None for v in b] for t, ok, b in raw if t == tg and ok]
        if len(rows) < 2: return None
        med[tg] = [st.median([r[i] for r in rows if r[i] is not None]) if any(r[i] is not None for r in rows) else None for i in range(len(rows[0]))]
    return med
def metrics(raw):
    m = curves(raw)
    if not m: return None
    tru = {k: st.median([v for v in m[k][45:] if v is not None] or [0]) for k in m}
    settle = None
    for t in range(1, 45):
        if all(m[k][u] is not None and abs(m[k][u] - tru[k]) <= TOL for k in m for u in range(t, 45)):
            settle = t; break
    c = lambda t: (m["s"][t] - m["e"][t]) if m["s"][t] is not None and m["e"][t] is not None else None
    return dict(settle=settle, contrast=tru["s"] - tru["e"], floor=tru["e"], c3=c(3), c5=c(5), c8=c(8))
rows = []
for fn in sorted(os.path.join(sys.argv[1], f) for f in os.listdir(sys.argv[1]) if f.startswith("run-") and f.endswith(".jsonl")):
    for line in open(fn):
        o = json.loads(line)
        if o.get("raw"):
            mm = metrics(o["raw"])
            if mm: rows.append((o["reg"], o["bit"], o.get("recovery"), mm))
print("candidates analysed:", len(rows))
good = [r for r in rows if r[3]["settle"] is not None and r[3]["contrast"] >= 14]
good.sort(key=lambda r: r[3]["settle"])
print("reg.bit  settle(±%d)  contrast  floor  c@3ms c@5ms c@8ms  recovery" % TOL)
for x, b, rec, m in good[:int(sys.argv[2]) if len(sys.argv) > 2 else 25]:
    print("%02x.%-3d   %4s        %+5.1f   %5.1f  %5s %5s %5s  %s" % (x, b, m["settle"], m["contrast"], m["floor"], m["c3"], m["c5"], m["c8"], rec or ""))
ss = [r[3]["settle"] for r in rows if r[3]["settle"] is not None]
print("median settle over all candidates:", st.median(ss) if ss else None)
