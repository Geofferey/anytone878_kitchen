#!/usr/bin/env python3
"""uviimap.py : map D878UV addresses onto their D878UVII equivalents, by signature.

    .venv/bin/python -I tools/uviimap.py            coverage report
    .venv/bin/python -I tools/uviimap.py --write     + annotations/uvii_map.txt
    .venv/bin/python -I tools/uviimap.py ADDR...     map individual addresses (names or hex)

The UVII runs the same code 64 bytes longer with its pieces shifted, so every UV address in
annotations/ has to be re-derived before a patch or a mod can target it (OVERVIEW "Status"). This
does it from the two stock images alone: no Ghidra project for the UVII, and nothing to maintain by
hand.

How it works
  1. Anchors. A function whose recorded body (annotations/functions.txt) occurs exactly once in the
     UVII image is located outright. That is ~58% of them and it yields very few distinct deltas,
     because the image moves as a handful of contiguous runs rather than function by function.
  2. Delta map. The anchors, in address order, give a piecewise-constant delta.
  3. The rest. Long functions rarely match byte-for-byte: they contain BL/B.W calls whose relative
     offsets change when caller and callee move by different deltas, and literal pools holding
     absolute addresses. So each remaining function is checked at its predicted delta (and, failing
     that, at every delta seen anywhere) with those fields masked out -- a mismatch is allowed only
     where the UV bytes are a 32-bit branch or an absolute-looking word AND the UVII bytes are the
     same kind of thing. Anything else disqualifies the candidate.

What makes a mapping trustworthy, in order of how much they matter:
  - no disallowed mismatch anywhere in the body;
  - exactly one candidate delta accepted, so there is no second plausible home;
  - the mask covers less than a quarter of the body, so the match is not mostly holes;
  - the whole map is strictly order preserving, which a wrong entry almost always breaks;
  - and the sites patches/bandunlock_sigs.py already locates in the UVII independently must come
     out identical (--check). That is the real test: it was derived a different way.

A wrong address is worse than a missing one -- it silently patches the wrong instruction -- so
anything that fails these is reported unmapped rather than guessed at.
"""
import collections
import hashlib
import re
import struct
import sys
from pathlib import Path

from capstone import CS_ARCH_ARM, CS_MODE_THUMB, Cs

sys.path.insert(0, str(Path(__file__).resolve().parent))
import hcfg  # noqa: E402

BASE = hcfg.BASE
MIN_UNMASKED = 24        # bytes of literal agreement a match must rest on, see compatible()
MIN_UNMASKED_ANCHORED = 8  # ... or this much, when the anchors on both sides agree on the delta
MIN_ANCHOR = 24          # bytes; shorter bodies repeat too often to anchor on
RAM_LO, RAM_HI = 0x20000000, 0x20018000

_cs = Cs(CS_ARCH_ARM, CS_MODE_THUMB)
_csd = Cs(CS_ARCH_ARM, CS_MODE_THUMB)       # operand detail, for _mem_targets only
_csd.detail = True
NAMES = {}               # filled by main(), for reports only


def load(model):
    return hcfg.load_fw(model)


def parse_annotations():
    names = {}
    for line in (hcfg.ANNOT / "names.txt").read_text().splitlines():
        if line.strip() and not line.startswith("#"):
            a, n = line.split()
            names[int(a, 16)] = n
    funcs = []
    for line in (hcfg.ANNOT / "functions.txt").read_text().splitlines():
        if line.strip() and not line.startswith("#"):
            entry, ranges = line.split()
            rs = [tuple(int(x, 16) for x in r.split("-")) for r in ranges.split(",")]
            funcs.append((int(entry, 16), rs))
    funcs.sort()
    return names, funcs


def looks_absolute(w):
    """A word that plausibly holds a flash or RAM address, so it moves with the image."""
    return 0x08000000 <= w <= 0x080FFFFF or RAM_LO <= w <= RAM_HI


def is_wide_branch(hw1, hw2):
    """Thumb-2 32-bit branch (B.W/BL/BLX): first halfword 11110xxxxxxxxxxx, second 1xxxxxxxxxxxxxxx.

    Data-processing 32-bit encodings share the first halfword pattern but clear bit 15 of the
    second, so this separates them well enough to mask on. Over-masking a word costs a little
    signature strength; under-masking loses a real function, so lean towards masking.
    """
    return (hw1 & 0xF800) == 0xF000 and (hw2 & 0x8000) == 0x8000


def disasm_resync(body, lo, cs=None):
    """Every instruction in body, resyncing past data.

    capstone's disasm is a generator that stops dead at the first thing it cannot decode, and a
    function with an embedded literal pool has plenty of those. Stopping there would leave every
    branch *after* the first pool unmasked, which is most of the long functions.
    """
    cs = cs or _cs
    out, i, n = [], 0, len(body)
    while i < n:
        got = False
        for ins in cs.disasm(bytes(body[i:]), lo + i):
            out.append(ins)
            i = ins.address - lo + ins.size
            got = True
        if not got:
            i += 2                      # data: step over one halfword and try again
    return out


def relocatable(img, lo, hi):
    """-> (body, spans). Each span (offset, length, kind) may legitimately differ between models.

    Two sources: 32-bit branches, whose immediate encodes a *relative* target and so changes when
    caller and callee move by different amounts, and words holding absolute addresses, which is how
    literal pools carry them. Spans, not a flat mask: a 32-bit Thumb branch is only 2-byte aligned,
    so its extent has to be known exactly rather than snapped to a word grid.
    """
    n = hi - lo + 1
    body = img[lo - BASE:lo - BASE + n]
    spans = {}
    for ins in disasm_resync(body, lo):
        i = ins.address - lo
        if ins.size == 4 and i + 4 <= n:
            hw1, hw2 = struct.unpack_from("<HH", body, i)
            if is_wide_branch(hw1, hw2):
                spans[i] = (i, 4, "branch")
    for i in range(0, n - 3, 4):
        if (lo + i) % 4 == 0 and looks_absolute(struct.unpack_from("<I", body, i)[0]):
            spans[i] = (i, 4, "abs")
    # index every covered byte back to its span, so a mismatch can be attributed
    at = {}
    for s in spans.values():
        for j in range(s[0], s[0] + s[1]):
            at[j] = s
    return bytes(body), at


def compatible(uv_body, at, uvii, addr, min_unmasked=MIN_UNMASKED):
    """Does uv_body fit the UVII image at addr, differing only inside relocatable fields?

    Being inside one is not a free pass: the UVII bytes there must be the same *kind* of thing, a
    branch for a branch and an address for an address. Otherwise a long run of masked bytes would
    match more or less anything.
    """
    off = addr - BASE
    if off < 0 or off + len(uv_body) > len(uvii):
        return False
    # What matters is how much *literal* agreement the match rests on, not what fraction is
    # masked: main() is 68% branch bytes because it is almost nothing but bl calls, and a ratio cap
    # would throw it away however well the rest fits. An absolute floor bounds the information
    # instead -- and every masked byte still has to be the same kind of field on the UVII side.
    if len(uv_body) - len(at) < min_unmasked:
        return False
    other = uvii[off:off + len(uv_body)]
    i = 0
    while i < len(uv_body):
        if uv_body[i] == other[i]:
            i += 1
            continue
        s = at.get(i)
        if s is None:
            return False
        o, ln, kind = s
        if o + ln > len(uv_body):
            return False
        if kind == "abs":
            if not looks_absolute(struct.unpack_from("<I", other, o)[0]):
                return False
        else:
            h1, h2 = struct.unpack_from("<HH", other, o)
            if not is_wide_branch(h1, h2):
                return False
        i = o + ln
    return True


def build(uv, uvii, funcs, verbose=False):
    """-> mapping {uv_entry: (uvii_entry, delta, how)}, plus the unmapped list."""
    sig = {}
    for entry, rs in funcs:
        lo, hi = rs[0]
        if hi >= lo:
            sig[entry] = (lo, hi)

    # 1. anchors: exactly one byte-identical occurrence anywhere in the UVII image
    anchors, mapping = {}, {}
    for entry, (lo, hi) in sig.items():
        b = uv[lo - BASE:hi - BASE + 1]
        if len(b) < MIN_ANCHOR:
            continue
        i = uvii.find(b)
        if i >= 0 and uvii.find(b, i + 1) < 0:
            d = i + BASE - lo
            anchors[lo] = d
            mapping[entry] = (entry + d, d, "exact")
    deltas = sorted(collections.Counter(anchors.values()), key=lambda d: -list(anchors.values()).count(d))
    if verbose:
        print("anchors: %d functions, deltas seen: %s" % (len(anchors), [hex(d) for d in deltas]))

    # 2. piecewise delta map from the anchors
    akeys = sorted(anchors)

    def predicted(lo):
        """The delta of the nearest anchors below and above; they usually agree."""
        import bisect
        j = bisect.bisect_left(akeys, lo)
        out = []
        if j < len(akeys):
            out.append(anchors[akeys[j]])
        if j:
            out.insert(0, anchors[akeys[j - 1]])
        return out

    # 2b. identity: the same bytes still at the same address. Whole regions do not move -- the ST
    # library has delta 0 throughout -- and the many near-identical little helpers in it
    # (GPIO_ResetBits and friends) are hopeless for a uniqueness search, while "unchanged, and
    # still here" is the strongest evidence there is.
    #
    # But only where the anchors either side agree the delta is 0. Unguarded, this mapped a short
    # body in the Keil runtime (which moves +0x38) to its own old address, because the bytes that
    # landed there happened to match -- caught as an order violation. Matching bytes at an address
    # a region has moved away from means nothing.
    for entry, (lo, hi) in sig.items():
        if entry in mapping:
            continue
        n = hi - lo + 1
        # No length floor: what makes this trustworthy is the delta-0 gate, not the size. The ST
        # library is full of 4-byte leaves (GPIO_SetBits is `str r1,[r0,#0x18]; bx lr`) that no
        # signature can ever distinguish, and in a region proven not to move, unchanged bytes at
        # the same address is the right answer. Step 4's order check is the backstop.
        if n < 2 or set(predicted(lo)) != {0}:
            continue
        o = lo - BASE
        if o + n <= len(uvii) and uv[o:o + n] == uvii[o:o + n]:
            anchors[lo] = 0
            mapping[entry] = (entry, 0, "identity")
    akeys = sorted(anchors)

    # 3. everything else, at the predicted delta first and then any known delta
    unmapped = []
    for entry, (lo, hi) in sig.items():
        if entry in mapping:
            continue
        body, at = relocatable(uv, lo, hi)
        if not body:
            unmapped.append((entry, lo, hi, "empty body"))
            continue
        # A short function cannot carry 24 bytes of signature, so the floor drops for a delta one
        # of its neighbours already moved by: the image shifts in runs, so that is where a short
        # body is most likely to be. The neighbours need NOT agree -- requiring that lost
        # apc_dac_write (22 bytes, 18 unmasked) because it sits exactly on a boundary between a
        # +0x4 run and a +0x38 one. Uniqueness across the candidates is what decides, with the
        # same-kind mask checks and step 4's order invariant behind it.
        pred = predicted(lo)
        order = list(dict.fromkeys(pred + deltas))
        hits = []
        for d in order:
            floor = MIN_UNMASKED_ANCHORED if d in pred else MIN_UNMASKED
            if compatible(body, at, uvii, lo + d, floor):
                hits.append(d)
        if len(hits) == 1:
            mapping[entry] = (entry + hits[0], hits[0], "masked")
        else:
            unmapped.append((entry, lo, hi, "ambiguous (%d deltas)" % len(hits) if hits else "no delta fits"))

    # 4. monotonicity is not a nice-to-have, it is a proof: the image is a permutation-free shift of
    # runs, so if a maps above b while b sits above a, one of the two is simply wrong. Drop the one
    # resting on weaker evidence -- a unique full-body match anywhere beats a masked match, which
    # beats "unchanged and still at the same address" -- and repeat until the order is clean. A
    # dropped entry is reported unmapped, which is the safe failure.
    rank = {"exact": 3, "masked": 2, "identity": 1, "cached": 2}
    dropped = 0
    while True:
        bad = order_violations(mapping)
        if not bad:
            break
        for a1, _, a2, _ in bad:
            if a1 not in mapping or a2 not in mapping:
                continue
            loser = a1 if rank[mapping[a1][2]] < rank[mapping[a2][2]] else a2
            lo, hi = sig[loser]
            unmapped.append((loser, lo, hi, "dropped: broke the address order"))
            del mapping[loser]
            dropped += 1
    if verbose and dropped:
        print("dropped %d mapping(s) that broke the address order" % dropped)
    return mapping, unmapped, anchors, sig


def containing(addr, funcs):
    """The function whose body covers addr -> its entry, or None.

    Every recorded range, not just the entry one: analysis splits some bodies, and a patch site can
    easily sit in a later piece (four of the band-unlock sites do).
    """
    for entry, rs in funcs:
        for lo, hi in rs:
            if lo <= addr <= hi:
                return entry
    return None


def cross_check(mapping, funcs, uv, uvii):
    """Compare against patches/bandunlock_sigs.py, which finds its sites a completely different way.

    That finder scans for an instruction pattern (ldr base; sub; udiv) and shape-checks the result
    against the UV reference; this maps whole function bodies by content. Two unrelated methods
    agreeing on an address is much better evidence than either one alone, and these are addresses
    that get *patched*, so being wrong about them matters.
    """
    sys.path.insert(0, str(hcfg.ROOT / "patches"))
    import mkpatch_bandunlock as MB

    tables, tsites, dsites = MB.locate(uvii, uv)
    ok = bad = skip = 0
    print("\ncross-check against patches/bandunlock_sigs.py (independent finder)")
    for label, found, ref in (("table site", tsites, MB.TABLE_SITES), ("dmr site", dsites, MB.DMR_SITES)):
        for got, refrow in zip(found, ref):
            uv_site = refrow[0]
            uvii_site = got[0]
            entry = containing(uv_site, funcs)
            if entry is None:
                print("  skip  %s %08x  (no recorded function covers it)" % (label, uv_site))
                skip += 1
                continue
            if entry not in mapping:
                print("  skip  %s %08x  (in %s, which is unmapped)"
                      % (label, uv_site, NAMES.get(entry, "%08x" % entry)))
                skip += 1
                continue
            mine = uv_site + mapping[entry][1]
            host = refrow[-1] if label == "table site" else "seg %d" % refrow[1]
            if mine == uvii_site:
                ok += 1
            else:
                bad += 1
                print("  BAD   %s %08x: finder says %08x, map says %08x  (%s)"
                      % (label, uv_site, uvii_site, mine, host))
    # the band tables moved as one block; the finder derives that delta from their contents
    tdeltas = {tables[k][b][i] - MB.TABLES[k][b][i]
               for k in MB.TABLES for b in MB.TABLES[k] for i in (0, 1)}
    print("  %d sites agree, %d disagree, %d skipped" % (ok, bad, skip))
    print("  band tables delta from the finder: %s" % [hex(d) for d in sorted(tdeltas)])
    return bad == 0


def decode_bl(img, addr):
    """-> (target, kind) for a 32-bit Thumb branch at addr, else (None, None).

    Hooks replace a `bl` at an exact address, so porting one needs more than the address: it needs
    proof it is still the same call. Decoding the target on both sides and checking that UV's
    callee maps to UVII's callee does that.
    """
    o = addr - BASE
    if o < 0 or o + 4 > len(img):
        return None, None
    hw1, hw2 = struct.unpack_from("<HH", img, o)
    if not is_wide_branch(hw1, hw2):
        return None, None
    s = (hw1 >> 10) & 1
    imm10 = hw1 & 0x3FF
    j1 = (hw2 >> 13) & 1
    j2 = (hw2 >> 11) & 1
    imm11 = hw2 & 0x7FF
    kind = {0b11: "bl", 0b10: "b.w", 0b01: "blx"}.get(((hw2 >> 14) & 2) | ((hw2 >> 12) & 1), "b?")
    i1, i2 = 1 - (j1 ^ s), 1 - (j2 ^ s)
    imm = (s << 24) | (i1 << 23) | (i2 << 22) | (imm10 << 12) | (imm11 << 1)
    if s:
        imm -= 1 << 25
    return (addr + 4 + imm) & 0xFFFFFFFF, kind


def hook_report(mapping, funcs, uv, uvii, mods):
    """For each mod hook: the UVII site, its UVII original bytes, and whether it is the same call."""
    sys.path.insert(0, str(hcfg.ROOT / "patches"))
    import importlib.util
    ok = bad = 0
    for name in mods:
        path = hcfg.ROOT / "patches/mods" / name / "mod.py"
        spec = importlib.util.spec_from_file_location("mod_" + name, path)
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        print("\n%s: %d hooks" % (name, len(m.HOOKS)))
        for h in m.HOOKS:
            site = h["site"]
            entry = containing(site, funcs)
            if entry is None or entry not in mapping:
                print("  UNMAPPED site %08x  (%s)" % (site, h["why"].split(":")[0]))
                bad += 1
                continue
            d = mapping[entry][1]
            usite = site + d
            n = len(bytes.fromhex(h["orig"]))
            uv_bytes = uv[site - BASE:site - BASE + n]
            if uv_bytes.hex() != h["orig"]:
                print("  STALE  %08x: mod says %s, UV image has %s" % (site, h["orig"], uv_bytes.hex()))
                bad += 1
                continue
            new_bytes = uvii[usite - BASE:usite - BASE + n]
            t_uv, k_uv = decode_bl(uv, site)
            t_ui, k_ui = decode_bl(uvii, usite)
            note = ""
            if t_uv is None:
                note = "not a wide branch; bytes only"
                good = True
            elif k_uv != k_ui:
                note = "%s became %s" % (k_uv, k_ui)
                good = False
            else:
                # the callee is a Thumb address: clear bit 0 before mapping
                cal = containing(t_uv & ~1, funcs)
                if cal is None or cal not in mapping:
                    note = "callee %08x unmapped; target unverified" % t_uv
                    good = True
                else:
                    want = (t_uv & ~1) + mapping[cal][1]
                    good = (t_ui & ~1) == want
                    note = "%s -> %s %08x %s" % (k_uv, NAMES.get(cal, "?"), t_ui,
                                                 "OK" if good else "EXPECTED %08x" % want)
            print("  %s %08x -> %08x  orig %s -> %s   %s"
                  % ("ok  " if good else "BAD ", site, usite, h["orig"], new_bytes.hex(), note))
            ok, bad = (ok + 1, bad) if good else (ok, bad + 1)
    print("\n%d hooks port cleanly, %d need attention" % (ok, bad))
    return bad == 0


def ram_literals(mapping, funcs, uv, uvii):
    """Every RAM-looking literal pool word in a mapped function -> where it lands on the UVII.

    Only literals that every referencing function agrees on are kept; a word several functions
    disagree about means one of them is mis-mapped, and a silently wrong RAM address is the worst
    kind of error to ship.
    """
    franges = dict(funcs)
    votes = collections.defaultdict(collections.Counter)
    for entry, (_, d, _) in mapping.items():
        rs = franges.get(entry)
        if not rs:
            continue
        lo, hi = rs[0]
        n = hi - lo + 1
        off = lo - BASE
        if off + n > len(uv) or off + d < 0 or off + d + n > len(uvii):
            continue
        a, b = uv[off:off + n], uvii[off + d:off + d + n]
        for i in range(0, n - 3, 4):
            if (lo + i) % 4:
                continue
            w = struct.unpack_from("<I", a, i)[0]
            if RAM_LO <= w <= RAM_HI:
                votes[w][struct.unpack_from("<I", b, i)[0]] += 1
    unanimous = {w: next(iter(v)) for w, v in votes.items() if len(v) == 1}
    return unanimous, {w: v for w, v in votes.items() if len(v) > 1}


def map_globals(mapping, funcs, uv, uvii, window=0x200):
    """Where do annotations/globals.txt addresses land on the UVII?

    Most globals never appear as a literal word: the code loads a base and reaches them with an
    immediate offset, so `ana_sq_open` at 0x2000003e is never in a pool. Each one is therefore
    judged by its neighbourhood -- every unanimous RAM literal within +/-window. All of them
    landing at the same address is good evidence the area did not move; any shift nearby means the
    global needs deriving by hand before a mod may touch it.
    """
    unanimous, conflict = ram_literals(mapping, funcs, uv, uvii)
    moved = {w: x for w, x in unanimous.items() if x != w}
    print("\nRAM: %d distinct literals in mapped functions, %d unanimous, %d conflicting"
          % (len(unanimous) + len(conflict), len(unanimous), len(conflict)))
    print("  %d land at the same address (%.1f%%); %d move"
          % (len(unanimous) - len(moved), 100.0 * (len(unanimous) - len(moved)) / max(len(unanimous), 1), len(moved)))
    if moved:
        lo_moved = min(moved)
        print("  nothing below %08x moves; the movement is the DMR/SCT3258 data area" % lo_moved)
        runs = collections.Counter("%08x" % (w & ~0xFF) for w in moved)
        print("  moved, by 256-byte page: %s" % dict(runs.most_common(8)))

    want = {}
    for line in (hcfg.ANNOT / "globals.txt").read_text().splitlines():
        s = line.strip()
        if s and not s.startswith("#"):
            f = s.split()
            if len(f) >= 2:
                want[int(f[0], 16)] = f[1]
    verdict = {}
    for g, name in want.items():
        if g in unanimous:
            verdict[g] = ("exact", unanimous[g], 1)
            continue
        near = {w: x for w, x in unanimous.items() if abs(w - g) <= window}
        if not near:
            verdict[g] = ("no evidence", None, 0)
        elif {x - w for w, x in near.items()} == {0}:
            verdict[g] = ("unmoved", g, len(near))
        else:
            verdict[g] = ("SUSPECT", None, len(near))
    c = collections.Counter(v[0] for v in verdict.values())
    print("  globals.txt verdicts: %s" % dict(c))
    for g, (how, to, _) in sorted(verdict.items()):
        if how == "SUSPECT":
            print("    SUSPECT %08x %s" % (g, want[g]))
    return verdict


def nearest_delta(addr, mapping, funcs):
    """The delta of the mapped function nearest below addr, and the distance to it.

    Literal pools sit just after the code that uses them and are *not* inside any recorded function
    body, so containing() cannot see them. They still move with their neighbourhood, which is what
    makes a pool word mappable at all.
    """
    best = None
    for entry, rs in funcs:
        if entry not in mapping:
            continue
        lo = rs[0][0]
        if lo <= addr and (best is None or lo > best[0]):
            best = (lo, mapping[entry][1], entry)
    if best is None:
        return None, None, None
    return best[1], addr - best[0], best[2]


def map_ram_addr(addr, max_dist=0x400):
    """A RAM address on the UV -> the UVII one, by consensus of its literal-pool occurrences.

    Every place the code mentions the address is a vote: shift that pool word by the delta of the
    code next to it and read what the UVII image has there. Needed because most RAM globals never
    appear in a function body -- and because `pc_buf` really does move, which a per-function scan
    missed entirely.

    -> (uvii_addr, votes, total) or (None, 0, total) when there is no agreement.
    """
    uv, uvii = load("uv"), load("uvii")
    mapping, funcs = load_map()
    needle = struct.pack("<I", addr)
    tally = collections.Counter()
    total = 0
    i = 0
    while True:
        i = uv.find(needle, i)
        if i < 0:
            break
        pos, i = BASE + i, i + 1
        if pos % 4:
            continue
        total += 1
        d, dist, _ = nearest_delta(pos, mapping, funcs)
        if d is None or dist is None or dist > max_dist:
            continue
        o = pos + d - BASE
        if 0 <= o + 4 <= len(uvii):
            w = struct.unpack_from("<I", uvii, o)[0]
            if RAM_LO <= w <= RAM_HI:
                tally[w] += 1
    if not tally:
        return None, 0, total
    top, n = tally.most_common(1)[0]
    # a clear majority, and no serious rival: a RAM address that is wrong is silent at build time
    if n < 2 or (len(tally) > 1 and tally.most_common(2)[1][1] * 2 > n):
        return None, n, total
    return top, n, total


def _mem_targets(img, lo, hi):
    """{offset in body: address the instruction there reaches} for base+displacement accesses.

    A global with no literal of its own is still reachable: the code loads a nearby base out of a
    literal pool and adds an immediate. Tracking pc-relative literal loads per register and then
    resolving `[rX, #imm]` against them recovers the address the instruction actually touches,
    which is what lets a global like usb_tx_done -- never a literal anywhere -- be mapped at all.
    """
    from capstone import CS_OP_MEM, CS_OP_REG
    from capstone.arm_const import ARM_REG_PC

    n = hi - lo + 1
    body = img[lo - BASE:lo - BASE + n]
    out, regs = {}, {}
    for ins in disasm_resync(body, lo, _csd):
        try:
            ops = ins.operands
        except Exception:
            continue
        if len(ops) != 2 or ops[0].type != CS_OP_REG or ops[1].type != CS_OP_MEM:
            # anything else may clobber a tracked register; forget the destination
            if ops and ops[0].type == CS_OP_REG:
                regs.pop(ins.reg_name(ops[0].reg), None)
            continue
        dst = ins.reg_name(ops[0].reg)
        base, disp = ops[1].mem.base, ops[1].mem.disp
        if base == ARM_REG_PC:
            pool = ((ins.address + 4) & ~3) + disp
            o = pool - BASE
            if 0 <= o + 4 <= len(img):
                regs[dst] = struct.unpack_from("<I", img, o)[0]
            continue
        bn = ins.reg_name(base)
        if bn in regs:
            out[ins.address - lo] = (regs[bn] + disp) & 0xFFFFFFFF
        if ins.mnemonic.startswith(("ldr", "ldm")):
            regs.pop(dst, None)            # loaded from memory: no longer a known literal
    return out


def map_ram_via_insn(addr):
    """Resolve a RAM address through the instructions that reach it, not its own literals.

    For every mapped function, work out what address each base+displacement access touches, in both
    images. Where the UV instruction touches `addr`, the UVII instruction at the same offset in the
    same function touches that model's equivalent. Each such site is one vote.

    -> (uvii_addr, votes, sites) or (None, votes, sites).
    """
    uv, uvii = load("uv"), load("uvii")
    mapping, funcs = load_map()
    tally = collections.Counter()
    sites = 0
    for entry, rs in funcs:
        if entry not in mapping:
            continue
        lo, hi = rs[0]
        if hi <= lo:
            continue
        a = _mem_targets(uv, lo, hi)
        if addr not in a.values():
            continue
        d = mapping[entry][1]
        b = _mem_targets(uvii, lo + d, hi + d)
        for off, t in a.items():
            if t != addr:
                continue
            sites += 1
            if off in b and RAM_LO <= b[off] <= RAM_HI:
                tally[b[off]] += 1
    if not tally:
        return None, 0, sites
    top, n = tally.most_common(1)[0]
    if len(tally) > 1 and tally.most_common(2)[1][1] * 2 > n:
        return None, n, sites
    return top, n, sites


_RAM = None


def _annot_hash():
    """The annotation files both caches derive from. Without these in the key, adding a name to
    globals.txt or functions.txt silently keeps serving the old map -- which shows up as a mod
    failing to link against a symbol that is plainly there."""
    h = hashlib.sha256()
    for n in ("names.txt", "functions.txt", "globals.txt"):
        h.update((hcfg.ANNOT / n).read_bytes())
    return h.hexdigest()[:16]


def ram_map(force=False):
    """{uv RAM address: (uvii address, how, votes)} for every name in annotations/globals.txt.

    Two passes, both done once and cached, because resolving 200-odd globals one at a time would
    rescan the image for each:
      literal  the address appears in a pool; shift the pool word by the delta of the code beside
               it and read the UVII image there.
      insn     it never appears as a literal, so take the address each base+displacement access
               reaches (see _mem_targets) and match instruction offsets between the two copies.
    Unanimity is required, and nothing is guessed: an unresolved global is left out, so a mod that
    needs it fails to link instead of writing to the wrong address on the radio.
    """
    global _RAM
    if _RAM is not None and not force:
        return _RAM
    uv, uvii = load("uv"), load("uvii")
    mapping, funcs = load_map()
    path = hcfg.OUT / "uvii_ram.cache"
    key = "# uviimap-ram %s %s %s %s" % (hcfg.MODELS["uv"]["sha256"]["CDD"][:16],
                                         hcfg.MODELS["uvii"]["sha256"]["CDD"][:16],
                                         hashlib.sha256(Path(__file__).read_bytes()).hexdigest()[:16],
                                         _annot_hash())
    if path.exists() and not force:
        lines = path.read_text().splitlines()
        if lines and lines[0] == key:
            out = {}
            for line in lines[1:]:
                a, b, how, v = line.split()
                out[int(a, 16)] = (int(b, 16), how, int(v))
            _RAM = out
            return out

    want = {}
    for line in (hcfg.ANNOT / "globals.txt").read_text().splitlines():
        s = line.strip()
        if s and not s.startswith("#"):
            f = s.split()
            if len(f) >= 2:
                want[int(f[0], 16)] = f[1]

    # pass 1: literal pool words, one scan, nearest-code delta
    starts = sorted((rs[0][0], mapping[e][1]) for e, rs in funcs if e in mapping)
    keys = [s for s, _ in starts]

    def delta_near(a, max_dist=0x400):
        import bisect
        j = bisect.bisect_right(keys, a) - 1
        if j < 0:
            return None
        lo, d = starts[j]
        return d if a - lo <= max_dist else None

    lit = collections.defaultdict(collections.Counter)
    for i in range(0, len(uv) - 3, 4):
        w = struct.unpack_from("<I", uv, i)[0]
        if w not in want:
            continue
        d = delta_near(BASE + i)
        if d is None:
            continue
        o = i + d
        if 0 <= o + 4 <= len(uvii):
            t = struct.unpack_from("<I", uvii, o)[0]
            if RAM_LO <= t <= RAM_HI:
                lit[w][t] += 1

    # pass 2: base+displacement accesses, one walk of every mapped function
    insn = collections.defaultdict(collections.Counter)
    for entry, rs in funcs:
        if entry not in mapping:
            continue
        lo, hi = rs[0]
        if hi <= lo:
            continue
        a = _mem_targets(uv, lo, hi)
        if not a:
            continue
        d = mapping[entry][1]
        b = None
        for off, t in a.items():
            if t not in want:
                continue
            if b is None:
                b = _mem_targets(uvii, lo + d, hi + d)
            if off in b and RAM_LO <= b[off] <= RAM_HI:
                insn[t][b[off]] += 1

    def settle(c):
        if not c:
            return None, 0
        top, n = c.most_common(1)[0]
        if len(c) > 1 and c.most_common(2)[1][1] * 2 > n:
            return None, n
        return top, n

    out = {}
    for g in sorted(want):
        t, n = settle(lit.get(g))
        how = "literal"
        if t is None:
            t, n = settle(insn.get(g))
            how = "insn"
        if t is not None:
            out[g] = (t, how, n)
    hcfg.OUT.mkdir(parents=True, exist_ok=True)
    path.write_text(key + "\n" + "".join("%08x %08x %s %d\n" % (g, v[0], v[1], v[2])
                                         for g, v in sorted(out.items())), newline="\n")
    _RAM = out
    return out


_LOADED = None


def load_map(force=False):
    """(mapping, funcs), cached in out/ so a build does not pay for rebuilding it.

    The cache is keyed on both stock images and on this file, so editing the matcher or swapping a
    firmware file invalidates it rather than silently serving a stale map.
    """
    global _LOADED
    if _LOADED and not force:
        return _LOADED
    names, funcs = parse_annotations()
    NAMES.update(names)
    path = hcfg.OUT / "uvii_map.cache"
    key = "# uviimap %s %s %s %s" % (hcfg.MODELS["uv"]["sha256"]["CDD"][:16],
                                     hcfg.MODELS["uvii"]["sha256"]["CDD"][:16],
                                     hashlib.sha256(Path(__file__).read_bytes()).hexdigest()[:16],
                                     _annot_hash())
    mapping = None
    if path.exists() and not force:
        lines = path.read_text().splitlines()
        if lines and lines[0] == key:
            mapping = {}
            for line in lines[1:]:
                a, b, d = line.split()
                mapping[int(a, 16)] = (int(b, 16), int(d), "cached")
    if mapping is None:
        mapping = build(load("uv"), load("uvii"), funcs)[0]
        hcfg.OUT.mkdir(parents=True, exist_ok=True)
        path.write_text(key + "\n" + "".join("%08x %08x %d\n" % (a, v[0], v[1])
                                             for a, v in sorted(mapping.items())), newline="\n")
    _LOADED = (mapping, funcs)
    return _LOADED


def port_addr(addr, what="address"):
    """A UV code address -> the UVII one, via the function that contains it."""
    mapping, funcs = load_map()
    e = containing(addr, funcs)
    if e is None:
        raise SystemExit("uviimap: cannot port %s %#x: no recorded function covers it" % (what, addr))
    if e not in mapping:
        raise SystemExit("uviimap: cannot port %s %#x: %s is unmapped"
                         % (what, addr, NAMES.get(e, "%08x" % e)))
    return addr + mapping[e][1]


def port_symbols(fw):
    """{name: (addr, is_function)} for the UV -> the same for the UVII.

    Functions move with their body; RAM globals come from ram_map(), which resolves each one on its
    own evidence. Neither is guessed: a symbol that cannot be resolved is simply absent, so a mod
    that uses it fails to link rather than building against a wrong address.
    """
    mapping, funcs = load_map()
    ram = ram_map()
    out = {}
    for name, (addr, is_fn) in fw.items():
        if is_fn:
            e = containing(addr, funcs)
            if e is None or e not in mapping:
                continue                        # unmapped: a mod referencing it will fail to link
            out[name] = (addr + mapping[e][1], True)
        else:
            if not (RAM_LO <= addr <= RAM_HI):
                out[name] = (addr, False)       # not RAM (a flash table): moves with its function
                continue
            r = ram.get(addr)
            if r is None:
                continue                        # unresolved: a mod needing it fails to link
            out[name] = (r[0], False)
    return out


def port_hook(site, orig_hex):
    """(site, orig) for the UV -> (site, orig) for the UVII, same call verified.

    The bytes change whenever the branch's own offset does, so they are read out of the UVII image
    rather than reused. If the site is a branch, its target must be the UVII equivalent of the UV
    target -- that is what proves the hook still lands on the same call and not merely at the same
    offset into a function that has changed shape.
    """
    uv, uvii = load("uv"), load("uvii")
    mapping, funcs = load_map()
    orig = bytes.fromhex(orig_hex)
    if uv[site - BASE:site - BASE + len(orig)] != orig:
        raise SystemExit("uviimap: hook %#x: orig %s is not what the UV image holds" % (site, orig_hex))
    new_site = port_addr(site, "hook site")
    new_orig = uvii[new_site - BASE:new_site - BASE + len(orig)]
    t_uv, k_uv = decode_bl(uv, site)
    if t_uv is not None:
        t_ui, k_ui = decode_bl(uvii, new_site)
        if k_ui != k_uv:
            raise SystemExit("uviimap: hook %#x -> %#x: %s became %s" % (site, new_site, k_uv, k_ui))
        callee = containing(t_uv & ~1, funcs)
        if callee is not None and callee in mapping:
            want = (t_uv & ~1) + mapping[callee][1]
            if (t_ui & ~1) != want:
                raise SystemExit("uviimap: hook %#x -> %#x calls %08x, expected %08x (%s)"
                                 % (site, new_site, t_ui & ~1, want, NAMES.get(callee, "?")))
    return new_site, new_orig.hex()


def selftest():
    """Everything that has to hold for the map to be usable. Exit status 0 = all of it does.

    These are the checks that would catch a wrong address before it reaches an image: agreement
    with an independent finder, hooks landing on the same call, a strictly ordered map, and every
    global a mod declares actually resolving.
    """
    names, funcs = parse_annotations()
    NAMES.update(names)
    uv, uvii = load("uv"), load("uvii")
    mapping, unmapped, anchors, sig = build(uv, uvii, funcs)
    fails = []

    if order_violations(mapping):
        fails.append("the map is not order preserving")
    if not cross_check(mapping, funcs, uv, uvii):
        fails.append("a band-unlock site disagrees with patches/bandunlock_sigs.py")
    if not hook_report(mapping, funcs, uv, uvii, ["aprs_rx", "tnc"]):
        fails.append("a mod hook does not port")

    ram = ram_map()
    g = {}
    for line in (hcfg.ANNOT / "globals.txt").read_text().splitlines():
        s = line.strip()
        if s and not s.startswith("#"):
            f = s.split()
            if len(f) >= 2:
                g[f[1]] = int(f[0], 16)
    fw = (hcfg.ROOT / "patches/mods/fw.h").read_text()
    want = re.findall(r"^extern\s+[^;]*?(\w+)\s*(?:\[[^\]]*\])?\s*(?:__attribute__[^;]*)?;", fw, re.M)
    miss = [n for n in dict.fromkeys(want) if n in g and g[n] not in ram]
    print("\nfw.h RAM globals unresolved: %s" % (miss or "none"))
    if miss:
        fails.append("unresolved globals: %s" % miss)

    print("\n%s" % ("uviimap selftest: ALL PASSED" if not fails else "uviimap selftest FAILED: " + "; ".join(fails)))
    return 0 if not fails else 1


def order_violations(mapping):
    """A correct map is strictly increasing: list where it is not."""
    bad = []
    items = sorted(mapping.items())
    for (a1, (b1, _, _)), (a2, (b2, _, _)) in zip(items, items[1:]):
        if b2 <= b1:
            bad.append((a1, b1, a2, b2))
    return bad


def main():
    args = sys.argv[1:]
    if "--selftest" in args:
        sys.exit(selftest())
    names, funcs = parse_annotations()
    NAMES.update(names)
    uv, uvii = load("uv"), load("uvii")
    mapping, unmapped, anchors, sig = build(uv, uvii, funcs, verbose=True)

    by_name = {n: a for a, n in names.items()}
    targets = [a for a in args if not a.startswith("--")]
    if targets:
        for t in targets:
            a = by_name.get(t, None)
            if a is None:
                a = int(t, 16)
            if a in mapping:
                u, d, how = mapping[a]
                print("%-34s %08x -> %08x  (%+#x, %s)" % (names.get(a, "?"), a, u, d, how))
            else:
                print("%-34s %08x -> UNMAPPED" % (names.get(a, "?"), a))
        return

    named = [a for a, _ in funcs if a in names]
    got = [a for a in named if a in mapping]
    print("\nmapped %d / %d functions (%.1f%%);  named: %d / %d (%.1f%%)"
          % (len(mapping), len(funcs), 100.0 * len(mapping) / len(funcs),
             len(got), len(named), 100.0 * len(got) / len(named)))
    how = collections.Counter(v[2] for v in mapping.values())
    print("  by method: %s" % dict(how))
    print("  deltas:    %s" % dict(collections.Counter(v[1] for v in mapping.values())))
    bad = order_violations(mapping)
    print("  order violations: %d %s" % (len(bad), "" if not bad else "<-- INVESTIGATE"))
    for a1, b1, a2, b2 in bad[:5]:
        print("     %08x->%08x then %08x->%08x" % (a1, b1, a2, b2))

    miss = [(a, lo, hi, why) for a, lo, hi, why in unmapped if a in names]
    print("\nunmapped named functions: %d" % len(miss))
    for a, lo, hi, why in sorted(miss, key=lambda x: -(x[2] - x[1]))[:20]:
        print("  %08x %-34s %5d B  %s" % (a, names[a], hi - lo + 1, why))

    if "--check" in args:
        cross_check(mapping, funcs, uv, uvii)

    if "--globals" in args:
        map_globals(mapping, funcs, uv, uvii)

    if "--hooks" in args:
        hook_report(mapping, funcs, uv, uvii, ["aprs_rx", "tnc"])

    if "--write" in args:
        out = hcfg.ANNOT / "uvii_map.txt"
        lines = ["# D878UV -> D878UVII address map (generated by tools/uviimap.py; do not edit)",
                 "# uv_addr uvii_addr delta method name"]
        for a in sorted(mapping):
            u, d, hw = mapping[a]
            lines.append("%08x %08x %+#7x %-7s %s" % (a, u, d, hw, names.get(a, "")))
        out.write_text("\n".join(lines) + "\n", newline="\n")
        print("\nwrote %s (%d entries)" % (out, len(mapping)))


if __name__ == "__main__":
    main()
