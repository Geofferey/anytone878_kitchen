"""fullsweep.py OUT.json SPEC.json : full sweeps per config, interleaved with a slow stock reference sweep.
SPEC = {"spans": [[start_MHz, stop_MHz, step_MHz], ...], "rounds": 2,
        "configs": {"name": {"avg": 2, "dwell": 20, "regs": {...verify.py syntax...}}, ...}}
Reference config "ref" (stock averaging 3, 80 ms) is added automatically."""
import os as _os, sys as _sys
HERE = _os.path.dirname(_os.path.abspath(__file__))
_sys.path[:0] = [HERE, _os.path.join(HERE, "..", "..", "..", "..", "tools")]

import sys, json, time, signal
import probe as P, verify as V
import scope as S

def read3(rig):
    v = sorted(x >> 8 for x in (rig.sc.rd(0x1B), rig.sc.rd(0x1B), rig.sc.rd(0x1B)) if x is not None and (x >> 8) not in (0xE1, 0xFF))
    return v[len(v) // 2] if v else None

def read1(rig):
    x = rig.sc.rd(0x1B)
    return None if x is None or (x >> 8) in (0xE1, 0xFF) else x >> 8

def wait_until(t0, ms):
    while time.perf_counter() - t0 < ms / 1e3: pass

def sweep(rig, freqs, v30, dwell_ms, ad=None):
    """ad (adaptive): {"t1": ms, "t2": ms, "margin": dB, "strong": dB, "ta": ms|None, "slope": dB}
    Early read at t1; stop if <= floor+margin (empty) or >= floor+strong (strong carrier); else read at t2.
    With ta, a rise of >= slope dB between ta and t1 always takes the long wait. Floor = 30th percentile of
    the last 40 final readings in the same span (like the scope's per-row floor)."""
    out, waits, recent, prev_f = [], [], [], None
    for f in freqs:
        if prev_f is not None and abs(f - prev_f) > 1.0:
            recent = []                          # new span: floor estimate starts over
        prev_f = f
        rig.lock()
        try:
            rig.ensure_page0()
            rig.tune(f, v30)
            t0 = time.perf_counter()
            if not ad:
                wait_until(t0, dwell_ms); v = read3(rig); w = dwell_ms
            else:
                va = None
                if ad.get("ta"):
                    wait_until(t0, ad["ta"]); va = read1(rig)
                wait_until(t0, ad["t1"]); v = read3(rig); w = ad["t1"]
                fl = sorted(recent)[len(recent) * 3 // 10] if len(recent) >= 10 else None
                long_ = fl is None or v is None or (fl + ad["margin"] < v < fl + ad["strong"])
                if va is not None and v is not None and v - va >= ad.get("slope", 99):
                    long_ = True
                if long_:
                    wait_until(t0, ad["t2"]); v = read3(rig); w = ad["t2"]
            ok = rig.ok(f)
        finally:
            rig.unlock()
        v = v if ok else None
        out.append(v); waits.append(w)
        if v is not None:
            recent = (recent + [v])[-40:]
    return out, waits

def main():
    signal.signal(signal.SIGTERM, P.on_term)
    spec = json.load(open(sys.argv[2]))
    freqs = []
    for a, b, st in spec["spans"]:
        n = int(round((b - a) / st)) + 1
        freqs += [round(a + i * st, 4) for i in range(n)]
    cfgs = dict(ref=dict(avg=3, dwell=80, regs={}), **spec["configs"])
    rig = P.Rig()
    rig.p1_stock = V.p1_read(rig)
    res = {k: [] for k in cfgs}
    try:
        for rd in range(spec.get("rounds", 2)):
            for name, c in cfgs.items():
                rig.guard()
                regs, v30 = V.resolve(rig, c.get("regs", {}))
                rig.lock(); rig.sc.wr(0x5A, (rig.sc.v5a & ~0x0C00) | (c["avg"] << 10)); rig.unlock()
                V.apply(rig, regs); time.sleep(0.1)
                t0 = time.time()
                vals, waits = sweep(rig, freqs, v30, c.get("dwell"), c.get("adaptive"))
                dt = time.time() - t0
                res[name].append(dict(vals=vals, secs=dt, waits=waits))
                print("round %d %-12s %d steps in %.1f s (%.1f ms/step), %d failed" % (rd, name, len(freqs), dt, dt / len(freqs) * 1e3, vals.count(None)), flush=True)
                rig.restore_snapshot([x for x in regs if not isinstance(x, tuple)] + [0x5A]); V.restore_p1(rig)
                rig.lock(); rig.sc.wr(0x5A, (rig.sc.v5a & ~0x0C00) | (2 << 10)); rig.unlock()
                if not rig.healthy():
                    print("recovered after", name, rig.recover(print), flush=True)
    except (P.Stop, KeyboardInterrupt):
        print("stopped", flush=True)
    finally:
        V.restore_p1(rig)
        rig.close()
        json.dump(dict(freqs=freqs, res=res, cfgs=cfgs), open(sys.argv[1], "w"))

if __name__ == "__main__":
    main()
