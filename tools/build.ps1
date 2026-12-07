# Builds AnyTone AT-D878UV / D878UVII firmware images from Windows.
#
# The harness is Linux only (docs/setup.md): the patch builders emulate their stubs under unicorn, mods are cross
# compiled by clang, and every script is sh. So this drives it inside WSL against this same checkout: the tree stays
# where it is, on the NTFS drive, and git, the editor, firmware/ and out/ are all where Windows left them. Nothing is
# copied and no second clone is made.
#
# Everything the build prints appears in a terminal window of its own, from the first dependency check to the last
# sha256, and the window stays open at the end so a failure can be read.
#
#   tools\build.ps1 bandunlock uvii      out/D878UVII_V4.00_bandunlock_r1/
#   tools\build.ps1 baseline             band-unlock r1 + debug channel v2 (D878UV; the mod baseline)
#   tools\build.ps1 mods aprs_rx scope   baseline + those mods -> out/D878UV_V4.00_base+aprs_rx+scope/
#   tools\build.ps1 mods tnc -Model uvii the same for a D878UVII -> out/D878UVII_V4.00_base+tnc/
#   tools\build.ps1 selftest             scripts/selftest.sh (rebuilds every patch to its pinned sha256)
#   tools\build.ps1 firmware D:\dl.zip   scripts/get_firmware.py: hash-check a vendor package into firmware/
#   tools\build.ps1 setup                prepare the environment, build nothing
#   tools\build.ps1 shell                an interactive shell in the checkout, venv on PATH
#   tools\build.ps1 -List                what this tree can build right now
#
# First run on a new machine installs what is missing: a WSL distribution, python3 and python3-venv, clang (mods are
# compiled, so they need it), then .venv via scripts/setup_venv.sh. apt needs root, so the window asks for your WSL
# password. Later runs find all of it and go straight to the build.
#
# The stock D878UV V4.00 image is required by every build, a UVII one included: the UVII port is by signature, not
# by address, and patches/mkpatch_bandunlock.py locates its patch points against the UV image as the reference. The
# debug channel, every mod and all of annotations/ are pinned to the UV image by sha256 as well. You supply it
# yourself (firmware/README.md); `tools\build.ps1 firmware <zip or folder>` hash-checks it into place.
#
# Ghidra is deliberately NOT set up here. Nothing in this script needs it: it is only for reverse engineering
# (scripts/bootstrap.sh, scripts/ghidractl, tools/trace.py and friends), it wants a JDK 21 and a ~1 GB release zip,
# and a Ghidra project on /mnt/c is painfully slow. Install it by hand, point GHIDRA_INSTALL_DIR at it and rerun
# scripts/setup_venv.sh to add pyghidra; see CLAUDE.md step 6.
#
# Options:
#   -Model uv|uvii   which radio `baseline` and `mods` target (default uv). The UVII's patch
#                    points, firmware symbols and RAM globals are derived from the UV ones by
#                    tools/uviimap.py, so there is no second set of addresses to maintain
#   -Distro <name>   which WSL distribution to build in (default: the first real one installed)
#   -Setup           prepare the environment and stop (same as the `setup` command)
#   -SkipSetup       assume the environment is ready and run the build alone (a fast rebuild)
#   -Here            run in this console instead of a new window, for a script or CI. sudo cannot prompt in this
#                    mode, so run -Setup once in a window first
#   -CloseWhenDone   let the window close by itself instead of waiting for a key. For a script or
#                    CI only: interactively the whole point is that the end of the build stays on
#                    screen, so by default the window waits
#   -AI              the ordinary window, and every line of it also written to out/build-<command>.log, so the run
#                    can be read back whole (by an agent, or by you after the window is gone) while the window still
#                    shows it live. out/ is git ignored. Nothing about the window changes
#   -List            list what can be built and exit
[CmdletBinding()]
param(
	[Parameter(Position = 0)][string]$Command,
	[string]$Distro,
	[string]$Model = 'uv',
	[switch]$Setup,
	[switch]$SkipSetup,
	[switch]$Here,
	[switch]$CloseWhenDone,
	[switch]$AI,
	[switch]$List,
	[Parameter(ValueFromRemainingArguments = $true)][string[]]$Rest
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

# wsl.exe writes UTF-16 by default, which turns every parsed list into "U b u n t u"; this makes it UTF-8
$env:WSL_UTF8 = '1'

function Fail($Message) {
	Write-Host "build: $Message" -ForegroundColor Red
	exit 2
}

function Info($Message) { Write-Host "build: $Message" -ForegroundColor Cyan }

# Brings a newly started console to the front. Windows opens it behind whatever has focus as often as not, and a
# build you cannot see is a build you forget is running -- it also has to be in front to type a sudo password into.
# SetForegroundWindow alone is refused unless the caller already owns the foreground, so the window is restored
# first and AppActivate (which plays by the shell's rules) is the fallback.
if (-not ('AT.Win' -as [type])) {
	Add-Type -Namespace AT -Name Win -MemberDefinition @'
[DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
[DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr h, int cmd);
[DllImport("user32.dll")] public static extern bool IsIconic(IntPtr h);
'@
}

function Show-Window($Proc) {
	# The console window does not exist the instant Start-Process returns
	for ($i = 0; $i -lt 60; $i++) {
		try { $Proc.Refresh() } catch { return }
		if ($Proc.HasExited) { return }
		if ($Proc.MainWindowHandle -ne [IntPtr]::Zero) { break }
		Start-Sleep -Milliseconds 50
	}
	$h = $Proc.MainWindowHandle
	if ($h -eq [IntPtr]::Zero) { return }
	if ([AT.Win]::IsIconic($h)) { [void][AT.Win]::ShowWindow($h, 9) }	# SW_RESTORE
	if (-not [AT.Win]::SetForegroundWindow($h)) {
		try { (New-Object -ComObject WScript.Shell).AppActivate($Proc.Id) | Out-Null } catch { }
	}
}

# Several Windows paths as the distribution sees them, in one wsl.exe start, in the order given. wslpath is the only
# correct translation (a mapped or subst drive does not follow the C:\ -> /mnt/c rule), but wsl.exe eats the
# backslashes on the way in, so hand it forward slashes.
function Convert-ToWslPaths($WindowsPaths, $InDistro) {
	# One wslpath per path and no shell variable: a "$p" loop comes back empty, because wsl.exe does not hand the
	# expression to sh intact, and wslpath with nothing to convert answers the working directory instead
	$cmd = ($WindowsPaths | ForEach-Object { "wslpath -a '" + ($_ -replace '\\', '/') + "'" }) -join '; '
	return @(& wsl.exe -d $InDistro -- sh -c $cmd 2>$null |
		ForEach-Object { $_.Trim() } | Where-Object { $_ })
}

# The checkout this script sits in, never the current directory: the script works from anywhere
$Root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
if (-not (Test-Path (Join-Path $Root 'patches\modbuild.py'))) {
	Fail "no patches\modbuild.py in $Root; is tools\build.ps1 still in the tree?"
}

# ------------------------------------------------------------------ what this tree can build
# Read on the Windows side rather than asked of WSL: everything before the window opens is time the person waiting
# stares at nothing, and starting WSL for a list of directory names is the slowest part of it.
$modList = @(Get-ChildItem (Join-Path $Root 'patches\mods') -Directory -ErrorAction SilentlyContinue |
	Where-Object { Test-Path (Join-Path $_.FullName 'mod.py') } | ForEach-Object { $_.Name } | Sort-Object)

# Which stock images are on disk. The sha256 is checked inside WSL by hcfg; here it is only "is the file there",
# enough to tell the user what is possible without paying for a WSL start.
$fwPresent = @{}
foreach ($m in @(@{k = 'uv'; stem = 'D878UV_V4.00_20250725' }, @{k = 'uvii'; stem = 'D878UVII_V4.00_20250725' })) {
	$fwPresent[$m.k] = (Test-Path (Join-Path $Root "firmware\$($m.stem).CDD"))
}

if ($List) {
	Write-Host "`nStock images in firmware\ :`n"
	foreach ($k in 'uv', 'uvii') {
		$mark = if ($fwPresent[$k]) { 'present' } else { 'MISSING' }
		Write-Host ("    {0,-5} {1}" -f $k, $mark)
	}
	Write-Host "`nMods (tools\build.ps1 mods <name> [name...]):`n"
	$modList | ForEach-Object { Write-Host "    $_" }
	Write-Host @"

Commands:

    bandunlock uv|uvii   band-unlock r1 for that model (the only builder that takes a model)
    baseline             band-unlock r1 + debug channel v2, D878UV only (what mods are built on)
    mods <name...>       baseline + those mods
    selftest             scripts/selftest.sh
    firmware <path...>   hash-check a vendor package or folder into firmware/
    setup | shell

The D878UV image is required by every build, the UVII one included: UVII patch points are found by
signature against the UV image as the reference, so "bandunlock uvii" reads both. The debug channel,
every mod and all of annotations/ are pinned to the UV image too. See OVERVIEW.md "Status".

"@
	exit 0
}

# ------------------------------------------------------------------ the command
if ($Setup -and -not $Command) { $Command = 'setup' }
$known = @('setup', 'bandunlock', 'baseline', 'debug', 'mods', 'selftest', 'firmware', 'shell')

if (-not $Command) {
	Write-Host @"

build: say what to build.

    tools\build.ps1 bandunlock uvii     an image for your radio
    tools\build.ps1 selftest            check the harness
    tools\build.ps1 -List               everything this tree can build

There is deliberately no default: an image for the wrong model is easy to miss, and flashing one is
how a radio stops working.
"@
	exit 2
}
if ($known -notcontains $Command) { Fail "no command '$Command'. They are: $($known -join ', ')" }
if (-not $Model) { $Model = 'uv' }
$Model = $Model.ToLower()
if ($Model -notin @('uv', 'uvii')) { Fail "no model '$Model'. They are: uv, uvii" }
if ($Command -eq 'debug') { $Command = 'baseline' }	# the baseline is band-unlock + the debug channel; one name for it

$extra = @(if ($Rest) { $Rest } else { @() })

# Per-command argument checks, here rather than in the window: a mistake should be caught before a terminal opens.
$model = ''
switch ($Command) {
	'bandunlock' {
		if ($extra.Count -ne 1) { Fail "bandunlock needs exactly one model: tools\build.ps1 bandunlock uv|uvii" }
		$model = $extra[0].ToLower()
		if ($model -notin @('uv', 'uvii')) { Fail "no model '$($extra[0])'. They are: uv, uvii" }
		if ($model -eq 'uvii' -and -not $fwPresent['uvii']) {
			Fail "firmware\D878UVII_V4.00_20250725.CDD is not here. Add the vendor package with: tools\build.ps1 firmware <zip or folder>"
		}
		$extra = @()
	}
	'mods' {
		if ($extra.Count -eq 0) { Fail "mods needs at least one mod name. They are: $($modList -join ', ')" }
		foreach ($m in $extra) {
			if ($modList -notcontains $m) { Fail "no mod '$m'. They are: $($modList -join ', ')" }
		}
	}
	'firmware' {
		if ($extra.Count -eq 0) { Fail "firmware needs a vendor .zip or an extracted folder" }
	}
}

# EVERY build needs the plain D878UV image, the UVII one included. The UVII port is by signature, not by address:
# patches/mkpatch_bandunlock.py calls locate(stock, ref) with the UV image as `ref` for any model, and the finder
# must reproduce the reference shape before a byte is written. So `bandunlock uvii` reads BOTH images. On top of
# that the debug channel, every mod and all of annotations/ are pinned to the UV image by sha256.
# Said here, in full, because the alternative is a FileNotFoundError traceback in a window that is about to close.
# selftest is deliberately NOT gated: it is a diagnostic that reports per-check status, and its
# offline checks (python compiles, the tool --helps, the AFSK reference decoder, raminit) are worth
# running without any firmware. It just reports the firmware-dependent ones as failures.
if (($Command -in @('bandunlock', 'baseline', 'mods')) -and -not $fwPresent['uv']) {
	Fail @"
this needs the plain D878UV V4.00 stock image, and firmware\ has only the UVII one.

    firmware\D878UV_V4.00_20250725.CDD    <- missing

It is needed even to build for a UVII. The UVII patch points are found by signature against the UV
image as the reference (patches\bandunlock_sigs.py), so mkpatch_bandunlock.py reads both. The debug
channel, every mod and all of annotations\ are pinned to the UV image as well.

Add the D878UV V4.00 (2025-07-25) package and retry:

    tools\build.ps1 firmware <the D878UV V4.00 zip or folder>

Until then nothing in this tree can be built; tools\build.ps1 setup and -List still work.
"@
}

# ------------------------------------------------------------------ WSL
$wsl = Get-Command wsl.exe -ErrorAction SilentlyContinue
if (-not $wsl) {
	Fail @"
WSL is not installed on this machine.

Install it from an ADMINISTRATOR PowerShell, then reboot and run this script again:

    wsl --install -d Ubuntu-24.04

(It needs the reboot: the Windows Subsystem for Linux is a feature, not just a package. This script cannot
elevate itself to do it for you.)
"@
}

# `wsl -l -q` lists installed distributions. The ones Docker Desktop manages are not general purpose, so skip them.
# Named outright: taken as given, so nothing is listed.
$installed = @()
if (-not $Distro) {
	try {
		$installed = @(& wsl.exe -l -q 2>$null |
			ForEach-Object { $_.Trim() } |
			Where-Object { $_ -and $_ -notmatch '^docker-desktop' })
	} catch { $installed = @() }
}

if ($Distro) {
	# nothing to check: a name that is not there fails on the first call, saying so
} elseif ($installed.Count -ge 1) {
	$Distro = $installed[0]
} else {
	Info 'no WSL distribution is installed; installing Ubuntu-24.04 (this downloads a few hundred MB)'
	# --no-launch keeps it from opening its own first-run shell; the user set-up below happens on first use
	& wsl.exe --install -d Ubuntu-24.04 --no-launch
	if ($LASTEXITCODE -ne 0) {
		Fail @"
installing Ubuntu-24.04 failed (exit $LASTEXITCODE).

Run this once from an ADMINISTRATOR PowerShell, reboot if it asks, then run this script again:

    wsl --install -d Ubuntu-24.04
"@
	}
	$installed = @(& wsl.exe -l -q 2>$null | ForEach-Object { $_.Trim() } |
		Where-Object { $_ -and $_ -notmatch '^docker-desktop' })
	if (-not $installed) { Fail 'Ubuntu-24.04 installed but no distribution is listed; reboot and try again' }
	$Distro = $installed[0]
	Info 'a new distribution needs a user account the first time. A window will open: pick a username and password.'
	Info 'that password is the one sudo asks for later in the build.'
	Start-Process -FilePath 'wsl.exe' -ArgumentList '-d', $Distro -Wait
}
Info "WSL distribution: $Distro"

$doSetup = -not $SkipSetup
$doBuild = -not $Setup -and $Command -ne 'setup'
$inline = [bool]$Here

# ------------------------------------------------------------------ the program that runs inside WSL
# Written to a temporary file rather than passed as one long -c string: no quoting of a quoting of a quote, and the
# window shows a readable script if anything goes wrong. It must have Unix line endings, or bash reads "set -u\r".
$statusWin = Join-Path $env:TEMP "at878-build-$PID.status"
$scriptWin = Join-Path $env:TEMP "at878-build-$PID.sh"
# -AI keeps the whole run in out/, which is git ignored, so it can be read back after the window is gone
$LogWin = ''
if ($AI) {
	$LogWin = Join-Path $Root "out\build-$Command.log"
	$null = New-Item -ItemType Directory -Force -Path (Split-Path $LogWin) -ErrorAction SilentlyContinue
}

# The `firmware` command takes Windows paths from the user (D:\dl.zip); the builder inside WSL needs them translated.
# They are converted together with the rest, so this stays one wsl.exe start. A path that does not resolve is passed
# through untouched, so get_firmware.py is the one that reports it missing, in its own words.
$argPaths = @()
if ($Command -eq 'firmware') {
	foreach ($a in $extra) {
		$r = Resolve-Path -LiteralPath $a -ErrorAction SilentlyContinue
		$argPaths += if ($r) { $r.Path } else { $a }
	}
}

$paths = @($Root, $statusWin, $scriptWin)
if ($LogWin) { $paths += $LogWin }
$paths += $argPaths
$wslPaths = @(Convert-ToWslPaths $paths $Distro)
if ($wslPaths.Count -ne $paths.Count) { Fail 'could not translate the paths into WSL paths' }
$WslRoot = $wslPaths[0]
$statusWsl = $wslPaths[1]
$scriptWsl = $wslPaths[2]
$next = 3
$LogWsl = ''
if ($LogWin) { $LogWsl = $wslPaths[$next]; $next++ }
if ($Command -eq 'firmware') { $extra = @($wslPaths[$next..($wslPaths.Count - 1)]) }
Info "tree: $Root  ->  $WslRoot"

$bash = @'
# Driven by tools/build.ps1; this file is generated per run and lives in the Windows temporary directory.
set -u

ROOT="@@ROOT@@"
CMD="@@CMD@@"
MODEL="@@MODEL@@"
MODEL="@@MODEL@@"
ARGS="@@ARGS@@"
DO_SETUP=@@DOSETUP@@
DO_BUILD=@@DOBUILD@@
STATUS="@@STATUS@@"
KEEP_OPEN=@@KEEPOPEN@@
LOG="@@LOG@@"

# -AI: everything this script prints goes to the window as usual and to the log as well, so the run can be read
# back in full afterwards. tee, not a plain redirect, because the window has to stay live.
if [ -n "$LOG" ]; then
	mkdir -p "$(dirname "$LOG")" 2>/dev/null || true
	: > "$LOG" 2>/dev/null || true
	exec > >(tee -a "$LOG") 2>&1
fi

bold=""; red=""; grn=""; off=""
if [ -t 1 ]; then bold=$(printf '\033[1m'); red=$(printf '\033[31m'); grn=$(printf '\033[32m'); off=$(printf '\033[0m'); fi
say()  { printf '\n%s== %s%s\n' "$bold" "$*" "$off"; }
note() { printf '   %s\n' "$*"; }

finish() {
	rc=$1
	echo "$rc" > "$STATUS" 2>/dev/null || true
	echo
	if [ "$rc" -eq 0 ]; then
		printf '%s=== done ===%s\n' "$grn" "$off"
	else
		printf '%s=== FAILED (exit %s) ===%s\n' "$red" "$rc" "$off"
	fi
	# The window must not vanish on its own: a build you cannot read the end of is a build you have to
	# run again. Any single key will do, so there is nothing to notice or get right.
	if [ "$KEEP_OPEN" -eq 1 ]; then
		echo
		printf 'Press any key to close this window... '
		# From the console itself, not stdin: stdin here is not always a terminal, and read then takes the
		# end of it for an answer and the window shuts before it can be read
		if [ -r /dev/tty ]; then
			read -rsn1 _ignored < /dev/tty || read -r _ignored < /dev/tty || true
		else
			read -rsn1 _ignored || read -r _ignored || true
		fi
		echo
	fi
	exit "$rc"
}

cd "$ROOT" || finish 2

PY="$ROOT/.venv/bin/python"

# A timestamp to compare the images against at the end, so a build from an earlier run is not reported as a result
# of this one. In /tmp, on the distribution's own filesystem: a drvfs mtime has coarse resolution.
MARK=$(mktemp) || finish 1
trap 'rm -f "$MARK"' EXIT

say "AnyTone AT-D878UV firmware kitchen"
note "doing:  $CMD${ARGS:+ $ARGS}  (model $MODEL)"
note "tree:   $ROOT"
note "distro: $(. /etc/os-release 2>/dev/null; echo "${PRETTY_NAME:-unknown}")"

# apt, once, for however many packages are missing. Checked with dpkg-query first: a `apt-get install` that has
# nothing to do still wants root, and being asked for a password to install nothing is how people stop trusting a
# script. Printed before sudo runs, so it is clear what the prompt is for.
apt_need() {
	NEED=""
	for p in "$@"; do
		[ "$(dpkg-query -W -f='${Status}' "$p" 2>/dev/null)" = "install ok installed" ] || NEED="$NEED $p"
	done
	[ -n "$NEED" ] || return 0
	note "missing:$NEED"
	note "apt needs root: sudo will ask for your WSL password now."
	echo
	sudo apt-get update || return 1
	# shellcheck disable=SC2086
	sudo apt-get install -y $NEED || return 1
	note "installed"
}

# Is this stock image on disk AND the exact build the harness is pinned to? hcfg.load_fw does the sha256.
fw_ok() {
	"$PY" -c "import sys; sys.path.insert(0, '$ROOT/tools'); import hcfg; hcfg.load_fw('$1')" >/dev/null 2>&1
}

fw_report() {
	for m in uv uvii; do
		if fw_ok "$m"; then
			printf '   %-5s ok\n' "$m"
		else
			printf '   %-5s missing, or on disk but not the pinned build\n' "$m"
		fi
	done
}

# ---------------------------------------------------------------- set-up
if [ "$DO_SETUP" -eq 1 ]; then
	say "Python"
	# 3.10+ is what the tools are written against (docs/setup.md). Ubuntu 24.04 ships 3.12.
	if ! python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null; then
		note "no python3 3.10 or later"
		apt_need python3 python3-venv || finish 1
	fi
	note "python3 $(python3 -c 'import sys; print(sys.version.split()[0])')"

	# clang-14 specifically, not whatever `clang` points at. The sha256s scripts/selftest.sh pins
	# are clang 14's codegen; on Ubuntu 24.04 the default clang is 18, which compiles the same C
	# into different bytes, so the debug channel and every mod build to a different hash and the
	# selftest fails with nothing actually wrong. hcfg.CLANG prefers clang-14 when it is installed.
	say "clang-14 (mods, dbg_fast and the flasher are cross compiled; the pinned hashes are its output)"
	if command -v clang-14 >/dev/null 2>&1; then
		note "$(clang-14 --version | head -1)"
	else
		apt_need clang-14 || finish 1
		note "$(clang-14 --version | head -1)"
	fi
	command -v clang >/dev/null 2>&1 && note "(default clang is $(clang --version | head -1 | grep -o 'version [0-9]*'), not used)"

	say ".venv (capstone, keystone, unicorn, pyserial)"
	# The import list is the real test: a .venv directory can exist from an interrupted run with nothing in it.
	# Rerunning setup_venv.sh over a good .venv is cheap (pip finds everything satisfied), but skipping it keeps
	# the common case quiet.
	if [ -x "$PY" ] && "$PY" -c 'import capstone, keystone, unicorn, serial' 2>/dev/null; then
		note "ready: $PY"
	else
		# python3 -m venv needs the python3-venv package on Debian and Ubuntu; ensurepip is how to tell
		if ! python3 -c 'import ensurepip' 2>/dev/null; then
			note "python3 cannot create virtualenvs (no ensurepip)"
			apt_need python3-venv || finish 1
		fi
		note "building it with scripts/setup_venv.sh"
		echo
		# Without GHIDRA_INSTALL_DIR this installs everything but pyghidra, which is what we want here
		sh scripts/setup_venv.sh || finish 1
		"$PY" -c 'import capstone, keystone, unicorn, serial' || finish 1
	fi

	say "Stock firmware (firmware/, sha256 checked against tools/hcfg.py)"
	fw_report
	note "the UV image is the signature reference for the UVII port, so every build needs it"
	note "add one with: tools\\build.ps1 firmware <vendor zip or folder>"
fi

if [ "$DO_BUILD" -eq 0 ]; then
	say "Set-up only, nothing built"
	finish 0
fi

# ---------------------------------------------------------------- the builds
# Chained on purpose. patches/mkpatch_debug.py asserts the band-unlock r1 image it patches, and
# patches/modbuild.py asserts the dbg2 baseline by sha256 -- neither builds what it needs. Doing it here means
# `mods scope` works on a tree that has never been built, and a stale baseline can never be silently reused.
baseline() {
	say "Band-unlock r1 ($MODEL)"
	"$PY" -I patches/mkpatch_bandunlock.py "$MODEL" || return 1
	say "Debug channel v2, on r1 ($MODEL)"
	"$PY" -I patches/mkpatch_debug.py "$MODEL" || return 1
}

case "$CMD" in
bandunlock)
	say "Band-unlock r1 ($MODEL)"
	note "region 1 becomes 131-178 / 200-286 / 393-572 MHz (docs/patch.md)"
	echo
	"$PY" -I patches/mkpatch_bandunlock.py "$MODEL" || finish $?
	;;
baseline)
	baseline || finish $?
	;;
mods)
	baseline || finish $?
	say "Mods: $ARGS ($MODEL)"
	[ "$MODEL" = uv ] || note "hook sites, firmware symbols and RAM globals via tools/uviimap.py"
	echo
	# shellcheck disable=SC2086
	"$PY" -I patches/modbuild.py --model "$MODEL" $ARGS || finish $?
	;;
selftest)
	say "scripts/selftest.sh"
	note "rebuilds every patch to its pinned sha256 (with emulation) and checks the tools"
	note "the Ghidra API checks skip unless scripts/ghidractl is up"
	fw_ok uv || note "NOTE: no D878UV stock image, so every build check below will FAIL by design"
	echo
	sh scripts/selftest.sh
	finish $?
	;;
firmware)
	say "scripts/get_firmware.py $ARGS"
	echo
	# Not -I: get_firmware.py puts tools/ on sys.path itself to import hcfg
	# shellcheck disable=SC2086
	"$PY" scripts/get_firmware.py $ARGS || finish $?
	say "Stock firmware now in firmware/"
	fw_report
	finish 0
	;;
shell)
	say "Interactive shell in $ROOT"
	note "the venv is on PATH; run the tools as documented (python -I patches/modbuild.py ...)"
	note "exit to close"
	echo
	PATH="$ROOT/.venv/bin:$PATH" bash -i < /dev/tty
	finish 0
	;;
*)
	note "no command '$CMD'"
	finish 2
	;;
esac

# ---------------------------------------------------------------- what came out
# The sha256 is the thing worth printing: selftest.sh pins every image by it, and it is how you tell a rebuild
# really produced the same bytes.
say "Images"
found=0
for f in out/*/*.bin; do
	[ -f "$f" ] || continue
	# Only what this run wrote, so an image left by an earlier command is not reported as a result of this one
	[ -n "$(find "$f" -newer "$MARK" 2>/dev/null)" ] || continue
	note "$(sha256sum "$f" | cut -c1-16)  $(stat -c %s "$f") B  $f"
	found=1
done
[ "$found" -eq 1 ] || note "(nothing new was written; see out/)"
finish 0
'@

$bash = $bash.
	Replace('@@ROOT@@', $WslRoot).
	Replace('@@CMD@@', $Command).
	Replace('@@MODEL@@', $Model).
	Replace('@@MODEL@@', $model).
	Replace('@@ARGS@@', ($extra -join ' ')).
	Replace('@@DOSETUP@@', $(if ($doSetup) { '1' } else { '0' })).
	Replace('@@DOBUILD@@', $(if ($doBuild) { '1' } else { '0' })).
	Replace('@@STATUS@@', $statusWsl).
	Replace('@@LOG@@', $LogWsl).
	Replace('@@KEEPOPEN@@', $(if ($CloseWhenDone -or $inline) { '0' } else { '1' }))

# LF, and no byte order mark: bash would choke on either
[System.IO.File]::WriteAllText($scriptWin, ($bash -replace "`r`n", "`n"), (New-Object System.Text.UTF8Encoding $false))
Remove-Item $statusWin -ErrorAction SilentlyContinue

try {
	if ($LogWin) { Info "logging the whole run to $LogWin" }
	if ($inline) {
		& wsl.exe -d $Distro -- bash $scriptWsl
		$code = $LASTEXITCODE
	} else {
		Info 'opening a terminal window for the build; it stays open when it finishes'
		# A window of its own, so the whole build is visible and a failure can be read before it closes.
		# Not -Wait: the window has to be brought to the front first, and -Wait would not return until it closed.
		$p = Start-Process -FilePath 'wsl.exe' -ArgumentList '-d', $Distro, '--', 'bash', $scriptWsl -PassThru
		Show-Window $p
		$p.WaitForExit()
		$code = $p.ExitCode
	}

	# The window's own exit status is lost when a user closes it, so the script leaves its result behind
	if (Test-Path $statusWin) {
		$code = [int](Get-Content $statusWin -First 1).Trim()
	}

	if ($code -eq 0 -and $doBuild) {
		Info "done. Output in $(Join-Path $Root 'out')"
	} elseif ($code -eq 0) {
		Info 'done.'
	} else {
		Write-Host "build: FAILED (exit $code)" -ForegroundColor Red
	}
	exit $code
} finally {
	Remove-Item $scriptWin, $statusWin -ErrorAction SilentlyContinue
}
