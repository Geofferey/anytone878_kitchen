"""latchscan.py OUT.json REG [REG..]: for each bit, from a clean chip reset: write the bit flipped, measure
(held), restore the register, measure again (latched?)."""
import os as _os, sys as _sys
HERE = _os.path.dirname(_os.path.abspath(__file__))
_sys.path[:0] = [HERE, _os.path.join(HERE, "..", "..", "..", "..", "tools")]

import sys, json, time
import probe as P
import scope as S
exec(open(_os.path.join(HERE, "an_fuzz.py")).read().split("rows = []")[0])

def clean(rig):
    rig.call(S.AT_RESET); time.sleep(0.3); rig.call(S.AT_INIT); time.sleep(0.5)
    rig.sc.restore(); time.sleep(0.3); rig.init()

def meas(rig, reps=3):
    tr = P.run_candidate(rig, None, None, reps=reps)
    m = metrics(tr)
    return (m and {k: m[k] for k in ("settle", "contrast", "floor", "c3", "c5")}), tr

rig = P.Rig()
out = []
try:
    for reg in [int(a, 16) for a in sys.argv[2:]]:
        for b in range(16):
            rig.guard()
            clean(rig)
            v = rig.snap[reg]
            rig.sc.wr(reg, v ^ (1 << b)); time.sleep(0.05)
            held, tr1 = meas(rig)
            rig.sc.wr(reg, v); time.sleep(0.05)
            after, tr2 = meas(rig)
            print("%02x.%-2d v=%04x held %s | after %s" % (reg, b, v ^ (1 << b), held, after), flush=True)
            out.append(dict(reg=reg, bit=b, held=held, after=after, raw_held=tr1, raw_after=tr2))
except (P.Stop, KeyboardInterrupt):
    pass
finally:
    json.dump(out, open(sys.argv[1], "w"))
    clean(rig)
    print("final health:", rig.healthy(), flush=True)
    rig.close()
