#!/bin/sh
# Harness self-test. Offline checks always run; API checks run if scripts/ghidractl is up.
# Exit status 0 = all passed.
ROOT=$(cd "$(dirname "$0")/.." && pwd)
PY=$ROOT/.venv/bin/python
fail=0
ok()  { echo "  ok    $1"; }
bad() { echo "  FAIL  $1"; fail=1; }
check() { desc=$1; shift; if "$@" >/dev/null 2>&1; then ok "$desc"; else bad "$desc"; fi; }
sha() { sha256sum "$1" 2>/dev/null | cut -c1-64; }

echo "environment"
check ".venv present" test -x "$PY"
check "python deps import" "$PY" -c "import capstone, keystone, unicorn, serial"
check "firmware/ D878UV stock image" "$PY" -c "import sys; sys.path.insert(0,'$ROOT/tools'); import hcfg; hcfg.load_fw('uv')"
check "firmware/ D878UVII stock image" "$PY" -c "import sys; sys.path.insert(0,'$ROOT/tools'); import hcfg; hcfg.load_fw('uvii')"
check "all python compiles" "$PY" -m py_compile "$ROOT"/tools/*.py "$ROOT"/patches/*.py "$ROOT"/scripts/*.py

echo "patch builds (each builder emulates its stubs before writing)"
build() {  # name, expected sha256, output, command...
	n=$1; want=$2; f=$3; shift 3
	if "$@" >/dev/null 2>&1 && [ "$(sha "$f")" = "$want" ]; then ok "$n"; else bad "$n (got $(sha "$f" | cut -c1-12))"; fi
}
build "band-unlock r1 D878UV" 88bd6a332dfb14ecebc1d480ede44a91a4270a81cbd51121165ecfedfaa3a4d9 \
	"$ROOT/out/D878UV_V4.00_bandunlock_r1/D878UV_V4.00_bandunlock_r1.bin" "$PY" "$ROOT/patches/mkpatch_bandunlock.py" uv
build "band-unlock r1 D878UVII" 5ef9415eb00660fd236e8da3bf3bd01b5719f43b33b8503a1a25ddd8e4cbb301 \
	"$ROOT/out/D878UVII_V4.00_bandunlock_r1/D878UVII_V4.00_bandunlock_r1.bin" "$PY" "$ROOT/patches/mkpatch_bandunlock.py" uvii
build "debug channel v2 (on r1) D878UV" 52ad22053fbfa64615bada2bbf5242b5e9630430049aab1244cb2538e2a033c8 \
	"$ROOT/out/D878UV_V4.00_bandunlock_r1_dbg2/D878UV_V4.00_bandunlock_r1_dbg2.bin" "$PY" "$ROOT/patches/mkpatch_debug.py"
build "mods: baseline + capture" 84edf634835ba1380fcc2cc874fd10153c130768615358e304dfb59b0ab9a58c \
	"$ROOT/out/D878UV_V4.00_base+capture/D878UV_V4.00_base+capture.bin" "$PY" "$ROOT/patches/modbuild.py" capture
build "mods: baseline + aprs_rx" 65787cf648d531254c1f4536c68ead6256417ce63f2286895464ade4140b6ab4 \
	"$ROOT/out/D878UV_V4.00_base+aprs_rx/D878UV_V4.00_base+aprs_rx.bin" "$PY" "$ROOT/patches/modbuild.py" aprs_rx
build "mods: baseline + aprs_rx + scope" 860f55cff983d5eb18dc0f08d7c6e23578e1cdeb304f35d5547c1398f3370780 \
	"$ROOT/out/D878UV_V4.00_base+aprs_rx+scope/D878UV_V4.00_base+aprs_rx+scope.bin" "$PY" "$ROOT/patches/modbuild.py" aprs_rx scope
build "debug channel v2 (on r1) D878UVII" 86b9c9bcefbb89b3040be348ebcf0b9cb0c5bffd45940f6c8f073f9889aa0749 	"$ROOT/out/D878UVII_V4.00_bandunlock_r1_dbg2/D878UVII_V4.00_bandunlock_r1_dbg2.bin" "$PY" "$ROOT/patches/mkpatch_debug.py" uvii
build "mods: baseline + tnc D878UVII (addresses from tools/uviimap.py)" ce7e62887c3916167ebcaa43b6697786206c57938bb6101ce46958637f48c18c 	"$ROOT/out/D878UVII_V4.00_base+tnc/D878UVII_V4.00_base+tnc.bin" "$PY" "$ROOT/patches/modbuild.py" --model uvii tnc
build "mods: baseline + uartsniff D878UVII" 325746ea9b15a072032f2a67f358b32b5f9645598eb501976d47948ec1a3537f "$ROOT/out/D878UVII_V4.00_base+uartsniff/D878UVII_V4.00_base+uartsniff.bin" "$PY" "$ROOT/patches/modbuild.py" --model uvii uartsniff
build "mods: baseline + ulpower" d8ed9dc089eb390263c4272ad48789fd0c81ee93f9104e6066c866f54a1c584a "$ROOT/out/D878UV_V4.00_base+ulpower/D878UV_V4.00_base+ulpower.bin" "$PY" "$ROOT/patches/modbuild.py" ulpower
build "mods: baseline + tnc + uartsniff + ulpower D878UVII (three mods)" d0396adb944b4552b8d69e3ed128f4a6dbaf4648315de2520c37d6b49188acd7 "$ROOT/out/D878UVII_V4.00_base+tnc+uartsniff+ulpower/D878UVII_V4.00_base+tnc+uartsniff+ulpower.bin" "$PY" "$ROOT/patches/modbuild.py" --model uvii tnc uartsniff ulpower
build "mods: baseline + tnc + uartsniff D878UVII (two mods, independent hooks)" 61bba97090aff3fef5e9afb77464cd58634d6384ede30cdc2e33f778d83f17d4 "$ROOT/out/D878UVII_V4.00_base+tnc+uartsniff/D878UVII_V4.00_base+tnc+uartsniff.bin" "$PY" "$ROOT/patches/modbuild.py" --model uvii tnc uartsniff
check "uviimap: sites agree with bandunlock_sigs, 20 hooks port, map ordered, fw.h globals resolve" 	"$PY" -I "$ROOT/tools/uviimap.py" --selftest
check "selfflash: flasher emulated (USB + flash controller models, both bank1 page sizes)" \
	"$PY" "$ROOT/tools/selfflash.py" selftest
check "modbuild refuses capture+aprs_rx (same TIM6 hook)" sh -c "'$PY' -I '$ROOT/patches/modbuild.py' capture aprs_rx 2>&1 | grep -q 'either/or'"

echo "offline tools"
check "raminit: chanset option table -> Band width desc" sh -c \
	"'$PY' '$ROOT/tools/raminit.py' 200006f0 1 2>/dev/null | grep -q '200006f0 \[ 0\] 080a9680'"
check "radio.py --help" "$PY" "$ROOT/tools/radio.py" --help
check "flash.py --help" "$PY" "$ROOT/tools/flash.py" --help
check "txaudio.py --help" "$PY" "$ROOT/tools/txaudio.py" --help
check "scope.py --help" "$PY" "$ROOT/tools/scope.py" --help
check "ulpower.py --help" sh -c "'$PY' '$ROOT/tools/ulpower.py' 2>&1 | grep -q ceiling"
check "uart4.py --help" sh -c "'$PY' '$ROOT/tools/uart4.py' 2>&1 | grep -q uartsniff"
check "afsk1200 reference decoder selftest" "$PY" -I "$ROOT/tools/afsk1200.py" --selftest

echo "harness API (scripts/ghidractl start)"
if curl -s -m3 "${D878_API:-http://127.0.0.1:8081/}program_info" >/dev/null 2>&1; then
	check "decompile shows named globals" sh -c "'$PY' '$ROOT/tools/decr.py' 0x08044cf2 | grep -q 'list_type != 0x11'"
	check "project names match annotations/names.txt" "$PY" - <<PYEOF
import sys; sys.path.insert(0, "$ROOT/tools")
import gh, hcfg
want = dict(l.split() for l in (hcfg.ANNOT / "names.txt").read_text().splitlines() if l.strip())
have = {f["address"]: f["name"] for f in gh.functions()}
miss = [a for a, n in want.items() if have.get(a) != n]
print(len(miss), "differ", miss[:5]); sys.exit(1 if miss else 0)
PYEOF
	check "function boundaries match annotations/functions.txt" "$PY" - <<PYEOF
import sys; sys.path.insert(0, "$ROOT/tools")
import gh, hcfg
want = {}
for l in (hcfg.ANNOT / "functions.txt").read_text().splitlines():
    if l.strip() and not l.startswith("#"):
        a, r = l.split(); want[a] = r
have, off = {}, 0
while True:
    d = gh.get("function_bodies", offset=off, limit=1000)
    for f in d["items"]:
        have[f["address"]] = ",".join("%s-%s" % tuple(x) for x in f["ranges"])
    if not d["has_more"]: break
    off += 1000
bad = [a for a in set(want) | set(have) if want.get(a) != have.get(a)]
print(len(bad), "differ", sorted(bad)[:5]); sys.exit(1 if bad else 0)
PYEOF
	check "xrefs to screen_id" sh -c "'$PY' '$ROOT/tools/ramref.py' 0x20000951 | grep -q ui_key_handler"
	check "xrefs.py by name: writers of aprs_rx_frame_ready" sh -c "'$PY' '$ROOT/tools/xrefs.py' -w aprs_rx_frame_ready | grep -q aprs_rx_frame_byte"
	check "trace.py: callers + named globals" sh -c "'$PY' '$ROOT/tools/trace.py' -q aprs_rx_frame_byte | grep -q 'bt_rx_line_byte' && '$PY' '$ROOT/tools/trace.py' -q aprs_rx_frame_byte | grep -q 'aprs_tx_holdoff'"
	check "apply_globals is live and matches globals.txt" sh -c "cd '$ROOT/tools' && '$PY' -c 'import gh; r=gh.apply_globals(); assert r[\"applied\"] > 80 and not r[\"removed\"], r'"
	check "callsweep finds at1846_write_reg(0x30,...)" sh -c "'$PY' '$ROOT/tools/callsweep.py' 0x0807A6FC | grep -q 'r0=0x30'"
else
	echo "  skip  (service not running)"
fi
[ $fail = 0 ] && echo "ALL PASSED" || echo "SOME CHECKS FAILED"
exit $fail
