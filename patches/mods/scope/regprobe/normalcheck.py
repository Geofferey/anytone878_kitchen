"""normalcheck.py SPEC.json: does the scope's own exit path (0x5A restore + stock retune) return the chip to
exactly the stock state after a register mod? SPEC = {"regs": {...verify.py syntax...}, "cycles": 3}"""
import os as _os, sys as _sys
HERE = _os.path.dirname(_os.path.abspath(__file__))
_sys.path[:0] = [HERE, _os.path.join(HERE, "..", "..", "..", "..", "tools")]

import sys, json, time
import probe as P, verify as V
import scope as S
exec(open(_os.path.join(HERE, "an_fuzz.py")).read().split("rows = []")[0])

def stock_retune(rig):
    rig.call(S.SIDES_RELOAD); rig.call(S.CHAN_APPLY); rig.call(S.RF_CMD_POST, 1); time.sleep(1.0)
    rig.lock(); rig.ensure_page0(); rig.sc.wr(0x05, 0x8763); rig.unlock()
    rig.sc.band = None                               # stock retune switched the front ends: re-enable on next tune

def rd3(rig, x):
    v = [rig.sc.rd(x) for _ in range(3)]
    return max(set(v), key=v.count)

def readall(rig):
    rig.lock()
    try:
        rig.ensure_page0()
        p0 = {x: rd3(rig, x) for x in range(0x7F) if x not in P.NOREAD and x != 0x7F}
    finally:
        rig.unlock()
    return p0, V.p1_read(rig)

def stock_measure(rig):
    rig.sc.wr(0x5A, (rig.sc.v5a & ~0x0C00) | (2 << 10))
    m = metrics(P.run_candidate(rig, None, None, reps=4))
    rig.sc.wr(0x5A, rig.sc.v5a)
    return m and {k: m[k] for k in ("settle", "contrast", "floor", "c3", "c5")}

spec = json.load(open(sys.argv[1]))
rig = P.Rig()
ok = True
try:
    v5a = rig.sc.v5a
    rig.sc.wr(0x5A, v5a); stock_retune(rig)          # true stock state on the main channel
    a0, a1 = readall(rig); b0, b1 = readall(rig)
    dyn = {x for x in a0 if a0[x] != b0[x]} | {0x0D, 0x13, 0x1B, 0x1C, 0x1D, 0x1E, 0x7A, 0x20, 0x21, 0x22, 0x23, 0x29, 0x2A, 0x3B}
    m_before = stock_measure(rig); stock_retune(rig); a0, a1 = readall(rig)
    print("dynamic (excluded):", " ".join("%02x" % x for x in sorted(dyn)))
    print("stock before:", m_before, flush=True)
    regs, v30 = V.resolve(rig, spec["regs"])
    for c in range(spec.get("cycles", 3)):
        V.apply(rig, regs)
        rig.sc.wr(0x5A, (v5a & ~0x0C00) | (2 << 10))
        m = metrics(P.run_candidate(rig, None, None, reps=3))
        print("cycle %d with mod:" % c, m and {k: m[k] for k in ("settle", "contrast", "floor", "c3", "c5")}, flush=True)
        rig.sc.wr(0x5A, v5a); stock_retune(rig)          # = scope restore(): 0x5A, sides_reload, chan_apply, rf_cmd_post
        c0, c1 = readall(rig)
        d0 = {"%02x" % x: ("%04x" % a0[x], "%04x" % c0[x]) for x in a0 if x not in dyn and a0[x] is not None and c0[x] != a0[x]}
        d1 = {"p1:%02x" % x: ("%04x" % a1[x], "%04x" % c1[x]) for x in a1 if c1[x] != a1[x] and x != 0x13}
        print("   after stock exit: page0 diff %s page1 diff %s" % (d0 or "none", d1 or "none"), flush=True)
        ok &= not d0 and not d1
    m_after = stock_measure(rig)
    print("stock after:", m_after, flush=True)
    print("RESULT:", "CLEAN" if ok else "REGISTER DIFFERENCES REMAIN", flush=True)
finally:
    rig.sc.wr(0x5A, rig.sc.v5a)
    rig.close()
