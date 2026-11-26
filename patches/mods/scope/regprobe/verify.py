"""verify.py OUT.json SPEC.json : block-interleaved comparison of register variants vs stock baseline.
SPEC = {"targets": {"name": MHz, ...}, "variants": {"name": {"0x33": "^6" | 4660, ...}}, "rounds": 2, "reps": 5}
'^n' flips bit n of the snapshot value; '=v' / int sets the value. Variant "base" (no changes) is added."""
import os as _os, sys as _sys
HERE = _os.path.dirname(_os.path.abspath(__file__))
_sys.path[:0] = [HERE, _os.path.join(HERE, "..", "..", "..", "..", "tools")]

import sys, json, time, random, signal
import probe as P

def resolve(rig, regs):
    out, v30 = {}, rig.V30
    for k, v in regs.items():
        if k.startswith("p1:"):                  # page-1 register (AGC tables), absolute value
            out[("p1", int(k[3:], 16))] = int(v, 0) if isinstance(v, str) else v
            continue
        x = int(k, 16)
        base = rig.V30 if x == 0x30 else rig.snap[x]
        if isinstance(v, str) and v.startswith("^"):
            val = base
            for b in v[1:].split("^"): val ^= 1 << int(b)
        elif isinstance(v, str) and v.startswith("&"):          # field set: "&mask=value" (hex)
            m, val_ = v[1:].split("="); m, val_ = int(m, 16), int(val_, 16)
            val = (base & ~m) | (val_ & m)
        else:
            val = int(v, 0) if isinstance(v, str) else v
        if x == 0x30:
            assert not (val ^ rig.V30) & 0x61, "0x30 reset/RX/TX bits are off limits"
            v30 = val
        else:
            assert x not in P.NOWRITE and x not in P.NOREAD
            out[x] = val
    return out, v30

def p1_write(rig, items):
    """one short page-1 window: 0x7F=1, writes, 0x7F=0 (no bus lock from the debug channel)"""
    if not items: return
    rig.lock()
    try:
        rig.sc.wr(0x7F, 1)
        try:
            for x, v in items: rig.sc.wr(x, v)
        finally:
            rig.sc.wr(0x7F, 0); rig.ensure_page0()
    finally:
        rig.unlock()

def p1_read(rig):
    rig.lock()
    try:
        rig.sc.wr(0x7F, 1)
        try:
            return {x: rig.sc.rd(x) for x in range(0x00, 0x19)}
        finally:
            rig.sc.wr(0x7F, 0); rig.ensure_page0()
    finally:
        rig.unlock()

def apply(rig, regs):
    p0 = [(x, v) for x, v in regs.items() if not isinstance(x, tuple)]
    p1 = [(x[1], v) for x, v in regs.items() if isinstance(x, tuple)]
    rig.lock()
    try:
        for x, v in p0: rig.sc.wr(x, v)
    finally:
        rig.unlock()
    p1_write(rig, p1)

def restore_p1(rig):
    p1_write(rig, sorted(rig.p1_stock.items()))

def main():
    signal.signal(signal.SIGTERM, P.on_term)
    spec = json.load(open(sys.argv[2]))
    tg, reps, rounds = spec["targets"], spec.get("reps", 5), spec.get("rounds", 2)
    rig = P.Rig()
    rig.p1_stock = p1_read(rig)
    assert all(v is not None for v in rig.p1_stock.values()), rig.p1_stock
    print("page1 stock:", " ".join("%02x=%04x" % kv for kv in sorted(rig.p1_stock.items())), flush=True)
    variants = dict(base={}, **spec["variants"])
    res = {v: {t: [] for t in tg} for v in variants}
    log = []
    try:
        for rd in range(rounds):
            order = list(variants); random.shuffle(order)
            # baseline between every variant block
            seq = []
            for v in order:
                if v != "base": seq += ["base", v]
            seq.append("base")
            for v in seq:
                rig.guard()
                regs, v30 = resolve(rig, variants[v])
                apply(rig, regs)
                time.sleep(0.2)
                for _ in range(3): rig.tune(P.PRE, v30); time.sleep(0.03)
                trials = [t for t in tg for _ in range(reps if v != "base" else max(2, reps // 2))]
                random.shuffle(trials)
                for t in trials:
                    ok, bins = rig.trial_any(tg[t], v30)
                    if ok: res[v][t].append(bins)
                rig.restore_snapshot([x for x in regs if not isinstance(x, tuple)] + [0x5A]); restore_p1(rig)
                if not rig.healthy():
                    r = rig.recover(print); log.append((v, r)); print("recovered after", v, r, flush=True)
    except (P.Stop, KeyboardInterrupt):
        print("stopped", flush=True)
    finally:
        try:
            restore_p1(rig)
            now = p1_read(rig)
            print("page1 restored:", "OK" if now == rig.p1_stock else "MISMATCH %s" % now, flush=True)
        finally:
            rig.close()
            json.dump(dict(res=res, log=log, targets=tg), open(sys.argv[1], "w"))

if __name__ == "__main__":
    main()
