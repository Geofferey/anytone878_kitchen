"""AT1846S register probe: survey (read-only) and fuzz (single-bit flips) for faster RSSI settling.
usage: probe.py survey OUT.json | probe.py fuzz OUTDIR [--regs 0x56,0x57]"""
import os as _os, sys as _sys
HERE = _os.path.dirname(_os.path.abspath(__file__))
_sys.path[:0] = [HERE, _os.path.join(HERE, "..", "..", "..", "..", "tools")]

import sys, os, time, json, signal, statistics as st, struct
from radio import Radio
import scope as S

EMPTY, STRONG, PRE = 162.300, 162.550, 162.200
T_END = 0.060
# never written: ID, ref mode, PA bias, status, PLL/VCO, GPIO (front ends / PA), freq, TX audio, page select
NOWRITE = {0x00, 0x05, 0x0A, 0x0D, 0x10, 0x13, 0x14, 0x1B, 0x1C, 0x1D, 0x1F, 0x27, 0x29, 0x2A,
           0x41, 0x44, 0x59, 0x7F}
BIT30_SKIP = {0, 5, 6}
RF_SIDE, RF_FREQ_SELECT = 0x20000CB8, 0x08062ED2
OS_SEM_ACCEPT, OS_SEM_POST, BUS_SEM_PTR = 0x08096988, 0x08096C1C, 0x20000C10
NOREAD = {0x70, 0x78, 0x7B}     # reading these wedges the receiver until a chip reset
FIRST = [0x3B, 0x20, 0x21, 0x23, 0x32, 0x33, 0x34, 0x5A, 0x56, 0x57, 0x58, 0x65, 0x66, 0x15, 0x3A, 0x3C, 0x3F,
         0x47, 0x48, 0x4F, 0x53, 0x55, 0x60, 0x62, 0x63, 0x30]           # reset, RX on (we drive it), TX on


class Stop(Exception):
    pass


def on_term(*_):
    raise Stop()


class Rig:
    def __init__(self):
        self.r = Radio()
        self.init()

    def init(self):
        """Pause dual watch / power save and put the RF back on the main side (dual watch may have left it on the other);
        close() hands back to the user's settings and main side."""
        r = self.r
        if not hasattr(self, "orig"):
            self.orig = dict(dw=r.peek(S.DUAL_WATCH, 1), ps=r.peek(S.POWER_SAVE, 1), side=r.peek(RF_SIDE, 1))
        r.poke(S.DUAL_WATCH, b"\x00"); time.sleep(0.4)
        # dual watch's peeks load the other side's profile into the chip without moving rf_side:
        # always retune the main side through the stock path
        main = r.peek(S.RADIO_SETTINGS + 0x2C, 1)[0] & 1
        r.poke(RF_SIDE, bytes([main]))
        self.call(S.SIDES_RELOAD); self.call(S.CHAN_APPLY); self.call(S.RF_CMD_POST, 1); time.sleep(1.0)
        if self.r.call(S.AT_READ | 1, 0x30)[0] & 0x3000:
            print("warning: main side is a 25 kHz channel; results are not comparable with 12.5 kHz runs", flush=True)
        self.held = 0
        self.lock()                               # Scope() writes 0x5A/0x05: never race the RF task's page-1 window
        try:
            self.sc = S.Scope(self.r, 2, 25, True)   # pauses power save, sets avg 2, ref mode
        finally:
            self.unlock()
        self._wrap_bus()
        self.sc.dw, self.sc.ps = self.orig["dw"][0], self.orig["ps"][0]
        self.V30 = self.sc.v30
        self.snap = {}
        for x in range(0x7F):
            if x in NOWRITE or x in NOREAD or x == 0x30:
                continue
            v = self.sc.rd(x)
            if v is not None:
                self.snap[x] = v

    def call(self, fn, *a):
        return self.r.call(fn | 1, *a)[0]

    # ---- at1846_bus_sem from the debug channel (calls run in the USB task, so OS calls are legal) ----
    held = 0

    def sem(self):
        if not hasattr(self, "_sem"):
            self._sem = struct.unpack("<I", self.r.peek(BUS_SEM_PTR, 4))[0]
        return self._sem

    def lock(self):
        """Nested; the stock RF task can't touch the chip while we hold it. Never call stock functions that
        take the semaphore themselves (chan_apply, rf_cmd_post, rf_*) while holding it."""
        if self.held == 0:
            t0 = time.time()
            while self.call(OS_SEM_ACCEPT, self.sem()) & 0xFFFF == 0:
                if time.time() - t0 > 2:
                    raise SystemExit("could not take at1846_bus_sem in 2 s")
                time.sleep(0.002)
        self.held += 1

    def unlock(self):
        self.held -= 1
        if self.held == 0:
            self.call(OS_SEM_POST, self.sem())

    def unlock_all(self):
        while self.held > 0:
            self.unlock()

    def _wrap_bus(self):
        """Every chip register access takes at1846_bus_sem (nested: free inside locked sections). Stock
        functions called through self.call (chan_apply, rf_cmd_post, ...) are not wrapped and must only be
        called with the lock released."""
        sc, raw_rd, raw_wr = self.sc, self.sc.rd, self.sc.wr
        def rd(reg):
            self.lock()
            try: return raw_rd(reg)
            finally: self.unlock()
        def wr(reg, v):
            self.lock()
            try: return raw_wr(reg, v)
            finally: self.unlock()
        sc.rd, sc.wr = rd, wr

    def ensure_page0(self):
        """The debug channel bypasses at1846_bus_sem, so a write of 0x7F can be lost or land inside the stock
        profile code's own page-1 window. Page-0 0x1F (front-end GPIOs) never reads 0x1846; page-1 0x1F does."""
        for _ in range(5):
            if self.sc.rd(0x1F) not in (0x1846, None):
                return True
            self.sc.wr(0x7F, 0); time.sleep(0.01)
        raise SystemExit("chip stuck on page 1")

    def guard(self):
        if self.r.peek(S.RF_TX_ACTIVE, 1)[0]:
            raise SystemExit("radio is transmitting: abort")

    def tune(self, f, v30):
        sc = self.sc
        sc.frontend(f); sc.track(f)
        w = int(round(f * 16000))
        sc.wr(0x29, w >> 16); sc.wr(0x2A, w & 0xFFFF)
        sc.wr(0x30, v30 & ~0x20); sc.wr(0x30, v30)
        return time.perf_counter()

    def ok(self, f):
        hi, lo = self.sc.rd(0x29), self.sc.rd(0x2A)
        return hi is not None and lo is not None and abs(((hi << 16) | lo) / S.RB_PER_KHZ * 6 / S.divider(f) - f * 1000) < 50

    def trial(self, f, v30, reg=0x1B, t_end=T_END):
        self.lock()
        try:
            return self._trial(f, v30, reg, t_end)
        finally:
            self.unlock()

    def _trial(self, f, v30, reg, t_end):
        self.ensure_page0()
        self.tune(PRE, v30); time.sleep(0.03)
        t0 = self.tune(f, v30)
        bins = {}
        while (dt := time.perf_counter() - t0) < t_end:
            v = self.call(S.AT_READ, reg) & 0xFFFF
            if v == 0xFFFF or (reg == 0x1B and v >> 8 in (0xE1, 0xFF)):
                continue
            bins[int(dt * 1e3)] = v
        return self.ok(f), [bins.get(i) for i in range(int(t_end * 1e3))]

    def trial_any(self, f, v30, t_end=T_END):
        self.lock()
        try:
            return self._trial_any(f, v30, t_end)
        finally:
            self.unlock()

    def _trial_any(self, f, v30, t_end):
        self.ensure_page0()
        pre = f - 0.1
        self.tune(pre, v30); time.sleep(0.03)
        t0 = self.tune(f, v30)
        bins = {}
        while (dt := time.perf_counter() - t0) < t_end:
            v = self.call(S.AT_READ, 0x1B) & 0xFFFF
            if v == 0xFFFF or v >> 8 in (0xE1, 0xFF):
                continue
            bins[int(dt * 1e3)] = v
        return self.ok(f), [bins.get(i) for i in range(int(t_end * 1e3))]

    def healthy(self, tries=3):
        for _ in range(tries):            # a single bus glitch or NOAA fade shouldn't trigger a chip reset
            if self._healthy_once():
                return True
            time.sleep(0.2)
        return False

    def _healthy_once(self):
        self.lock()
        try:
            return self._healthy_body()
        finally:
            self.unlock()

    def _healthy_body(self):
        sc = self.sc
        if ((sc.rd(0x0D) or 0) >> 15) == 0:
            return False
        vals = {}
        for f in (STRONG, EMPTY):
            self.tune(f, self.V30); time.sleep(0.07)
            v = sorted(x >> 8 for x in (sc.rd(0x1B), sc.rd(0x1B), sc.rd(0x1B)) if x is not None)
            if not v or not self.ok(f):
                return False
            vals[f] = v[1] if len(v) == 3 else v[0]
        self.last_health = vals
        return vals[STRONG] - vals[EMPTY] >= 8 and 20 <= vals[EMPTY] <= 50

    LIVE = {0x20, 0x21, 0x22, 0x23, 0x3B}          # change on their own: never write stale snapshot values

    def restore_snapshot(self, regs=None):
        self.lock()
        try:
            self._restore_snapshot(regs)
        finally:
            self.unlock()

    def _restore_snapshot(self, regs):
        for x, v in self.snap.items():
            if x in self.LIVE or (regs is not None and x not in regs):
                continue
            self.sc.wr(x, v)
        self.sc.wr(0x30, self.V30)

    def recover(self, log):
        """Never bulk-write a register snapshot: some registers are chip state (0x1E, 0x2C, 0x7A, ...) and stale
        values leave the receiver deaf until a chip reset. Escalate: stock retune -> chip reset -> reboot."""
        self.unlock_all()
        self.sc.restore(); time.sleep(0.3); self.init()
        if self.healthy():
            return "stock_retune"
        log("  unhealthy after stock retune: chip reset")
        self.call(S.AT_RESET); time.sleep(0.3); self.call(S.AT_INIT); time.sleep(0.5)
        self.sc.restore(); time.sleep(0.5)
        self.init()
        if self.healthy():
            return "chip_reset"
        log("  still unhealthy: rebooting the radio")
        try:
            self.sc.restore()
        except Exception:
            pass
        self.r.program(); self.r.end(); time.sleep(3); self.r.reopen(); time.sleep(15)
        self.init()
        if self.healthy():
            return "reboot"
        raise SystemExit("radio unhealthy after reboot: stopping")

    def close(self):
        """Hand back like the scope mod's exit: 0x5A (in sc.restore) + stock retune; main side; no snapshot writes."""
        self.unlock_all()
        self.r.poke(RF_SIDE, self.orig["side"])
        self.sc.restore()


def candidates(regs):
    out = []
    for x in regs:
        bits = [b for b in range(16) if not (x == 0x30 and b in BIT30_SKIP)]
        out += [(x, b) for b in bits]
    return out


def score(trials):
    """trials: list of (target, ok, bins(rssi16)). Returns dict with per-byte settle/contrast."""
    res = {}
    for name, sh in (("rssi", 8), ("noise", 0)):
        med = {}
        for tg in ("e", "s"):
            rows = [[(v >> sh) & 0xFF if v is not None else None for v in b] for t, ok, b in trials if t == tg and ok]
            if not rows:
                return None
            med[tg] = []
            for i in range(len(rows[0])):
                c = [r[i] for r in rows if r[i] is not None]
                med[tg].append(st.median(c) if c else None)
        tru = {tg: st.median([v for v in med[tg][45:] if v is not None] or [0]) for tg in med}
        settle = None
        for t in range(1, 45):
            if all(med[tg][u] is not None and abs(med[tg][u] - tru[tg]) <= 3 for tg in med for u in range(t, 45)):
                settle = t; break
        early = {t: (med["s"][t] - med["e"][t]) if med["s"][t] is not None and med["e"][t] is not None else None
                 for t in (2, 3, 5, 8, 12)}
        res[name] = dict(settle=settle, contrast=tru["s"] - tru["e"], floor=tru["e"], early=early)
    return res


def run_candidate(rig, x, b, reps=3):
    v30 = rig.V30
    if x == 0x30:
        v30 = rig.V30 ^ (1 << b)
    elif x is not None:
        rig.lock(); rig.sc.wr(x, rig.snap[x] ^ (1 << b)); rig.unlock()
    trials = []
    for _ in range(reps):
        for tg, f in (("e", EMPTY), ("s", STRONG)):
            ok, bins = rig.trial(f, v30)
            trials.append((tg, ok, bins))
    if x is not None and x != 0x30:
        rig.lock(); rig.sc.wr(x, rig.snap[x]); rig.unlock()
    return trials


def fuzz(outdir, regs):
    os.makedirs(outdir, exist_ok=True)
    open(os.path.join(outdir, "pid"), "w").write(str(os.getpid()))
    done = set()
    for fn in os.listdir(outdir):
        if fn.endswith(".jsonl"):
            for line in open(os.path.join(outdir, fn)):
                o = json.loads(line)
                if o.get("reg") is not None:
                    done.add((o["reg"], o["bit"]))
    out = open(os.path.join(outdir, "run-%d.jsonl" % os.getpid()), "a")
    log = lambda m: print(time.strftime("%H:%M:%S ") + m, flush=True)
    rig = Rig()
    regs = [x for x in (regs or FIRST + sorted(rig.snap)) if x in rig.snap or x == 0x30]
    regs = list(dict.fromkeys(regs))
    todo = [c for c in candidates(regs) if c not in done]
    log("snapshot %d regs; %d candidates to do (%d done); V30=%04x" % (len(rig.snap), len(todo), len(done), rig.V30))
    try:
        base = None
        for i, (x, b) in enumerate([(None, None)] + todo):
            rig.guard()
            if i % 40 == 0 and x is not None:      # periodic baseline for drift
                bt = run_candidate(rig, None, None)
                base = score(bt)
                out.write(json.dumps(dict(reg=None, bit=None, t=time.time(), score=base)) + "\n")
                log("baseline: rssi settle %s contrast %s early %s" % (base["rssi"]["settle"], base["rssi"]["contrast"], base["rssi"]["early"]) if base else "baseline: failed")
            if x is None:
                continue
            tr = run_candidate(rig, x, b)
            sc = score(tr)
            rec = None
            if not rig.healthy():
                rec = rig.recover(log)
            out.write(json.dumps(dict(reg=x, bit=b, t=time.time(), score=sc, recovery=rec,
                                      oks=sum(o for _, o, _ in tr), raw=tr)) + "\n")
            out.flush()
            flag = ""
            if sc and base:
                for ch in ("rssi", "noise"):
                    s, bs = sc[ch], base[ch]
                    if abs(s["contrast"]) >= 0.6 * abs(base["rssi"]["contrast"]) and s["settle"] is not None and \
                            (base["rssi"]["settle"] or 45) - s["settle"] >= 6:
                        flag += " **%s settle %d contrast %+d**" % (ch, s["settle"], s["contrast"])
            if flag or rec or i % 20 == 0:
                r_ = sc["rssi"] if sc else {}
                log("%02x.%-2d settle %s contrast %s floor %s%s%s" % (x, b, r_.get("settle"), r_.get("contrast"),
                    r_.get("floor"), " RECOVERED:" + rec if rec else "", flag))
    except (Stop, KeyboardInterrupt):
        log("stopped")
    finally:
        out.close()
        rig.close()
        log("restored")


def survey(path):
    rig = Rig()
    res = {}
    try:
        for x in [x for x in range(0x7F) if x not in NOREAD]:
            rig.guard()
            tr = []
            for _ in range(3):
                for tg, f in (("e", EMPTY), ("s", STRONG)):
                    ok, bins = rig.trial(f, rig.V30, reg=x, t_end=0.040)
                    tr.append((tg, ok, bins))
            res["%02x" % x] = tr
            if not rig.healthy():
                print("unhealthy after reading %02x: %s" % (x, rig.recover(print)), flush=True)
    except (Stop, KeyboardInterrupt):
        pass
    finally:
        json.dump(res, open(path, "w"))
        rig.close()


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, on_term)
    if sys.argv[1] == "survey":
        survey(sys.argv[2])
    else:
        regs = [int(v, 16) for v in sys.argv[4].split(",")] if len(sys.argv) > 4 and sys.argv[3] == "--regs" else None
        fuzz(sys.argv[2], regs)
