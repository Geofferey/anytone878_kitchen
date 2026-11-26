"""health.py [reset]: quick receiver check on the VHF test pair (EMPTY / STRONG in probe.py); "reset" runs the
chip reset recipe first. Healthy = both readbacks ok and STRONG well above EMPTY."""
import os as _os, sys as _sys
HERE = _os.path.dirname(_os.path.abspath(__file__))
_sys.path[:0] = [HERE, _os.path.join(HERE, "..", "..", "..", "..", "tools")]
import sys, time; import probe as P, scope as S
rig=P.Rig()
try:
    if len(sys.argv) > 1 and sys.argv[1] == "reset":
        rig.call(S.AT_RESET); time.sleep(0.3); rig.call(S.AT_INIT); time.sleep(0.5); rig.sc.restore(); time.sleep(0.5); rig.init()
    for f in (P.EMPTY,P.STRONG):
        ok,b=rig.trial(f,rig.V30); print('  %.3f ok=%s %s'%(f,ok,[x>>8 for x in b[40:43] if x]), flush=True)
finally: rig.close()
