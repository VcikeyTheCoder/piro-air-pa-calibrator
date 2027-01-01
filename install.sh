#!/usr/bin/env bash
# PIRO installer: the PA calibrator (PIRO-EDGE), the PIRO-TAP probe, or both,
# plus (optional) PIRO-LC load cell Z homing.
# Run from the repo folder:
#   ./install.sh              install or update (asks which part the first
#                             time; later runs keep your choice)
#   ./install.sh --pa         PA calibrator only
#   ./install.sh --probe      PIRO-TAP probe only
#   ./install.sh --both       both
#   ./install.sh --lc         also PIRO-LC (Klipper [load_cell_probe] homing);
#                             --no-lc removes it. Combine: --pa --lc
#   ./install.sh --uninstall  remove everything
# Kalico (github.com/KalicoCrew/kalico) is found by itself: there only the PA
# calibrator is installed (load cell, klipper method). PIRO-LC and PIRO-TAP
# stay off (Kalico's own [load_cell_probe] homes and probes), and the Eddy is
# not used yet. Your saved choices are kept for when you go back to Klipper.
# Plugin files (runs, taps, state, backups) live in ~/printer_data/prio_edge,
# not in the config folder.
# The Klipper module and the web page are installed as symlinks into this
# repo folder, so `git pull` (or the Update button in Mainsail's Machine
# page) updates everything. Keep the repo folder where it is.
# Optional env overrides: KLIPPER_DIR CONFIG_DIR UI_DIR NGINX_SITE KLIPPER_SERVICE
#                         MOONRAKER_CONF NO_RESTART=1 (skip service restarts)
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
KLIPPER_DIR="${KLIPPER_DIR:-$HOME/klipper}"
CONFIG_DIR="${CONFIG_DIR:-$HOME/printer_data/config}"
UI_DIR="${UI_DIR:-$HOME/pa_loadcell_ui}"
NGINX_SITE="${NGINX_SITE:-/etc/nginx/sites-available/mainsail}"
KLIPPER_SERVICE="${KLIPPER_SERVICE:-}"
MOONRAKER_CONF="${MOONRAKER_CONF:-$CONFIG_DIR/moonraker.conf}"
SUDO="${SUDO-sudo}"; [ "$(id -u)" -eq 0 ] && SUDO=""
EXTRAS="$KLIPPER_DIR/klippy/extras"
MARK="# pa_loadcell"
RESTART_MOONRAKER=0
MODE_FILE="$REPO/.install_mode"
LC_FILE="$REPO/.install_lc"
DATA_ROOT="${DATA_ROOT:-$HOME/printer_data/prio_edge}"
BACKUP_DIR="$DATA_ROOT/backups"

say()  { printf '\033[1;32m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m!! \033[0m %s\n' "$*"; }
die()  { printf '\033[1;31mxx \033[0m %s\n' "$*" >&2; exit 1; }

# First service that exists. Avoids "systemctl | grep -q" (SIGPIPE + pipefail
# makes that report "not found" even when the service exists).
find_service() {
  local n
  for n in "$@"; do
    [ -n "$n" ] && systemctl cat "$n.service" >/dev/null 2>&1 && { echo "$n"; return 0; }
  done
  return 1
}
klipper_service() {
  local n list
  n="$(find_service "$KLIPPER_SERVICE" klipper)" && { echo "$n"; return 0; }
  list="$(systemctl list-unit-files --no-legend 'klipper*.service' 2>/dev/null || true)"
  n="$(echo "$list" | awk '$1 ~ /^klipper.*\.service$/ && $1 !~ /mcu/ {sub(/\.service$/,"",$1); print $1; exit}')"
  [ -n "$n" ] && { echo "$n"; return 0; }
  return 1
}

restart_services() {
  [ "${NO_RESTART:-0}" = 1 ] && { warn "NO_RESTART=1: restart Klipper, Moonraker and nginx manually"; return; }
  if [ -f "$NGINX_SITE" ] && command -v nginx >/dev/null; then
    if $SUDO nginx -t >/dev/null 2>&1; then $SUDO systemctl reload nginx; else warn "nginx -t failed, nginx not reloaded"; fi
  fi
  local svc
  if [ "$RESTART_MOONRAKER" = 1 ] && svc="$(find_service moonraker)"; then
    say "Restarting $svc"; $SUDO systemctl restart "$svc" || warn "Restart failed: $svc"
  fi
  if svc="$(klipper_service)"; then
    say "Restarting $svc"; $SUDO systemctl restart "$svc" || warn "Restart failed: $svc"
  else warn "Klipper service not found. Run FIRMWARE_RESTART"; fi
}

# copy a config file to $BACKUP_DIR/<name>.<date>.bak (newest 10 kept), not
# next to it in the config folder
backup_cfg() {
  [ -f "$1" ] || return 0
  mkdir -p "$BACKUP_DIR"
  local n; n="$(basename "$1")"
  cp "$1" "$BACKUP_DIR/$n.$(date +%Y%m%d-%H%M%S).bak"
  ls -1 "$BACKUP_DIR/$n".[0-9]*.bak 2>/dev/null | sort | head -n -10 | \
    while read -r f; do rm -f "$f"; done
}
# one time: old data folders and .bak files out of the config folder
migrate_files() {
  mkdir -p "$DATA_ROOT" "$BACKUP_DIR"
  local old new
  for pair in "$HOME/printer_data/pa_loadcell:pa_auto" "$HOME/printer_data/piro_tap:eddy"; do
    old="${pair%%:*}"; new="$DATA_ROOT/${pair##*:}"
    if [ -d "$old" ] && [ ! -e "$new" ]; then mv "$old" "$new"; echo "    moved $old -> $new"; fi
  done
  local moved=0 f
  for f in "$CONFIG_DIR"/*.bak-pa_loadcell "$CONFIG_DIR"/*.bak-pa_loadcell-ui "$CONFIG_DIR"/pa_auto.cfg.bak-*; do
    [ -f "$f" ] || continue
    mv "$f" "$BACKUP_DIR/$(basename "$f").bak"; moved=$((moved+1))
  done
  [ "$moved" -gt 0 ] && echo "    moved $moved backup file(s) to $BACKUP_DIR"
  # an old explicit data_dir to the old folder: use the new default
  if [ -f "$CONFIG_DIR/pa_loadcell.cfg" ] && grep -qE '^data_dir:[[:space:]]*~/printer_data/pa_loadcell[[:space:]]*$' "$CONFIG_DIR/pa_loadcell.cfg"; then
    sed -i -E 's|^data_dir:[[:space:]]*~/printer_data/pa_loadcell[[:space:]]*$|#data_dir: ~/printer_data/prio_edge/pa_auto (default)|' "$CONFIG_DIR/pa_loadcell.cfg"
  fi
  return 0
}

nginx_remove() {
  [ -f "$NGINX_SITE" ] && grep -q "$MARK" "$NGINX_SITE" || return 0
  $SUDO cp "$NGINX_SITE" "$NGINX_SITE.bak-pa_loadcell"
  $SUDO sed -i "/$MARK begin/,/$MARK end/d" "$NGINX_SITE"
}

# Is [name] (or [name ...]) active (not commented) in any config file?
active_section() {
  grep -rqE "^\[$1( [^]]*)?\]" "$CONFIG_DIR" --include='*.cfg' 2>/dev/null
}
# Does Klipper load [name]? In a .cfg other than the part's own file, or in
# the part's own file while printer.cfg includes it (a part's file that is
# not included, like a piro_tap.cfg kept for later, does not count)
section_loaded() {   # section_loaded <name> <part file>
  local f
  for f in "$CONFIG_DIR"/*.cfg; do
    [ -f "$f" ] || continue
    [ "$(basename "$f")" = "$2" ] && continue
    grep -qE "^\[$1( [^]]*)?\]" "$f" && return 0
  done
  [ -f "$CONFIG_DIR/$2" ] && grep -qx "\[include $2\]" "$CONFIG_DIR/printer.cfg" \
    && grep -qE "^\[$1( [^]]*)?\]" "$CONFIG_DIR/$2"
}
# include line in printer.cfg, never below the SAVE_CONFIG block
add_include() {
  local PCFG="$CONFIG_DIR/printer.cfg" INC="$1"
  if grep -qx "\[include $INC\]" "$PCFG"; then echo "    [include $INC] already there"; return; fi
  backup_cfg "$PCFG"
  python3 - "$PCFG" "$INC" <<'PY'
import re, sys
p, name = sys.argv[1], sys.argv[2]
lines = open(p).read().split('\n')
inc = '[include %s]' % name
for i, l in enumerate(lines):
    if re.match(r'#\*# <-+ SAVE_CONFIG', l):
        lines[i:i] = [inc, '']; break
else:
    lines += ['', inc, '']
open(p, 'w').write('\n'.join(lines))
PY
  echo "    added [include $INC]"
}
remove_include() {
  [ -f "$CONFIG_DIR/printer.cfg" ] && sed -i "/^\[include $1\]\$/d" "$CONFIG_DIR/printer.cfg" || true
}
link() {   # link <repo path> <extras name>
  rm -rf "$EXTRAS/$2"
  ln -s "$REPO/$1" "$EXTRAS/$2" || cp -r "$REPO/$1" "$EXTRAS/$2"
  if [ -d "$KLIPPER_DIR/.git" ] && ! grep -qx "klippy/extras/$2" "$KLIPPER_DIR/.git/info/exclude" 2>/dev/null; then
    echo "klippy/extras/$2" >> "$KLIPPER_DIR/.git/info/exclude"   # keep Klipper's git clean
  fi
}

MODE=""; LC=""; UNINSTALL=0
for a in "$@"; do
  case "$a" in
    --pa) MODE=pa ;; --probe) MODE=probe ;; --both) MODE=both ;;
    --lc) LC=1 ;; --no-lc) LC=0 ;;
    --uninstall) UNINSTALL=1 ;;
    *) die "Unknown option $a. Use --pa, --probe, --both, --lc, --no-lc or --uninstall" ;;
  esac
done

if [ "$UNINSTALL" = 1 ]; then
  say "Uninstalling"
  if active_section piro_tap; then
    die "printer config still has an active [piro_tap] section. Comment it out (and restore your Z endstop) first"
  fi
  rm -rf "$EXTRAS/pa_loadcell" "$EXTRAS/pa_eddy.py" "$EXTRAS/piro_tap" "$EXTRAS/piro_eddy.py" "$EXTRAS/piro_lc" "$UI_DIR" "$MODE_FILE" "$LC_FILE"
  backup_cfg "$CONFIG_DIR/printer.cfg"
  [ -f "$CONFIG_DIR/printer.cfg" ] && sed -i -e '/^\[include pa_loadcell.cfg\]$/d' -e '/^\[include pa_auto.cfg\]$/d' -e '/^\[include piro_tap.cfg\]$/d' -e '/^\[include piro_lc.cfg\]$/d' "$CONFIG_DIR/printer.cfg"
  python3 - "$CONFIG_DIR/.theme/navi.json" <<'PY' 2>/dev/null || true
import json, sys
p = sys.argv[1]; items = json.load(open(p))
items = [i for i in items if i.get('href') != '/loadcell/']
json.dump(items, open(p, 'w'), indent=2)
PY
  nginx_remove
  if [ -f "$MOONRAKER_CONF" ] && grep -q "$MARK begin" "$MOONRAKER_CONF"; then
    backup_cfg "$MOONRAKER_CONF"
    sed -i "/$MARK begin/,/$MARK end/d" "$MOONRAKER_CONF"; RESTART_MOONRAKER=1
  fi
  restart_services
  say "Done. Kept $CONFIG_DIR/pa_loadcell.cfg, pa_auto.cfg, piro_tap.cfg, piro_lc.cfg and $DATA_ROOT"
  exit 0
fi

[ -d "$EXTRAS" ] || die "Klipper extras folder not found: $EXTRAS (set KLIPPER_DIR)"
[ -f "$CONFIG_DIR/printer.cfg" ] || die "printer.cfg not found in $CONFIG_DIR (set CONFIG_DIR)"

if [ -z "$MODE" ] && [ -f "$MODE_FILE" ]; then MODE="$(cat "$MODE_FILE")"; fi
if [ -z "$MODE" ]; then
  if [ -t 0 ]; then
    echo "What do you want to install?"
    echo "  1) PA calibrator (PIRO-EDGE)"
    echo "  2) PIRO-TAP probe (BTT Eddy nozzle probe)"
    echo "  3) Both"
    read -r -p "Choice [1-3]: " C
    case "$C" in 1) MODE=pa ;; 2) MODE=probe ;; 3) MODE=both ;; *) die "Choose 1, 2 or 3" ;; esac
  else
    MODE=pa       # updates of older installs (they had only the PA part)
  fi
fi
case "$MODE" in pa|probe|both) ;; *) die "Bad install mode '$MODE' in $MODE_FILE" ;; esac
WANT_PA=0; WANT_PROBE=0
[ "$MODE" != probe ] && WANT_PA=1
[ "$MODE" != pa ] && WANT_PROBE=1
KALICO=0
[ -f "$EXTRAS/danger_options.py" ] && KALICO=1     # only Kalico has it
# PIRO-LC (load cell homing): asked once when a [load_cell_probe] exists
if [ -z "$LC" ] && [ -f "$LC_FILE" ]; then LC="$(cat "$LC_FILE")"; fi
if [ -z "$LC" ] && [ "$KALICO" = 0 ]; then
  LC=0
  if active_section load_cell_probe && [ -t 0 ]; then
    read -r -p "Also install PIRO-LC load cell Z homing for [load_cell_probe]? [y/N] " C
    case "$C" in y|Y|yes) LC=1 ;; esac
  fi
fi
LC_ON="${LC:-0}"     # what is installed now (LC: your choice, kept for Klipper)
if [ "$KALICO" = 1 ]; then
  [ "$WANT_PA" = 1 ] || die "Kalico found: PIRO-TAP does not run on Kalico yet. Install the PA calibrator: ./install.sh --pa"
  warn "Kalico found: PA calibrator only (load cell, klipper method)."
  warn "PIRO-LC and PIRO-TAP are off: Kalico's own [load_cell_probe] does Z homing and probing. Eddy is off for now."
  WANT_PROBE=0; LC_ON=0
  if active_section pa_eddy; then
    die "[pa_eddy] is active in your config: the Eddy is not used on Kalico yet. Comment it out first"
  fi
  # PIRO-LC options in [load_cell_probe] (also in the SAVE_CONFIG block):
  # nothing reads them on Kalico, so Kalico stops with "Option ... is not valid"
  LEFT="$(grep -rhoE '^(#\*# )?(homing_first_speed|homing_second_speed|homing_first_samples|homing_second_samples|homing_samples_tolerance|homing_samples_retries|paper_offset|paper_thickness|nozzle_growth|max_paper_offset|max_growth_offset)[[:space:]]*[:=]' \
          "$CONFIG_DIR" --include='*.cfg' 2>/dev/null | sed -E 's/^#\*# //; s/[[:space:]]*[:=]$//' | sort -u | tr '\n' ' ' || true)"
  if [ -n "$LEFT" ]; then
    warn "PIRO-LC options in your config that Kalico does not know: $LEFT"
    warn "Comment them out in [load_cell_probe] (and in the #*# SAVE_CONFIG block), or Kalico will not start."
    warn "Your PIRO-LC paper offset does not carry over: set Kalico's z_offset with PROBE_CALIBRATE."
  fi
fi
say "Install: $( [ $WANT_PA = 1 ] && echo -n 'PA calibrator ' )$( [ $WANT_PROBE = 1 ] && echo -n 'PIRO-TAP probe ' )$( [ $LC_ON = 1 ] && echo -n 'PIRO-LC homing' )"

say "Moving plugin files out of the config folder ($DATA_ROOT)"
migrate_files

# a part that is still configured cannot be removed (Klipper would not start)
if [ "$WANT_PROBE" = 0 ] && section_loaded piro_tap piro_tap.cfg; then
  if [ "$KALICO" = 1 ]; then
    die "[piro_tap] is active in your config: PIRO-TAP does not run on Kalico yet. Comment it out (and restore your Z endstop) first"
  fi
  die "[piro_tap] is active in your config: comment it out first, or install with --probe / --both"
fi
if [ "$WANT_PA" = 0 ] && { active_section pa_loadcell && ! grep -qx '\[include pa_loadcell.cfg\]' "$CONFIG_DIR/printer.cfg"; } ; then
  die "[pa_loadcell] is active in your config outside pa_loadcell.cfg: remove it first, or install with --pa / --both"
fi
if [ "$WANT_PA" = 0 ] && active_section pa_eddy; then
  die "[pa_eddy] is active in your config: comment it out first, or install with --pa / --both"
fi

say "Linking Klipper modules"
if [ "$KALICO" = 1 ]; then
  rm -rf "$EXTRAS/piro_eddy.py" "$EXTRAS/pa_eddy.py"   # no Eddy on Kalico yet
  link klipper/pa_loadcell pa_loadcell
else
  link shared/piro_eddy.py piro_eddy.py        # the Eddy hub, used by both parts
  if [ "$WANT_PA" = 1 ]; then
    link klipper/pa_loadcell pa_loadcell
    link klipper/pa_eddy.py pa_eddy.py           # [pa_eddy]: Eddy as PA sensor only
  else
    rm -rf "$EXTRAS/pa_loadcell" "$EXTRAS/pa_eddy.py"
  fi
fi
if [ "$WANT_PROBE" = 1 ]; then
  link piro_tap/klipper/piro_tap piro_tap
  if ! grep -q "setup_trigger_analog" "$EXTRAS/ldc1612.py" 2>/dev/null; then
    warn "This Klipper is too old for PIRO-TAP (needs v0.13.0-496 or newer): update Klipper before enabling [piro_tap]"
  fi
else
  rm -rf "$EXTRAS/piro_tap"
fi
if [ "$LC_ON" = 1 ]; then
  link loadcell/klipper/piro_lc piro_lc
else
  if active_section piro_lc && ! grep -qx '\[include piro_lc.cfg\]' "$CONFIG_DIR/printer.cfg"; then
    if [ "$KALICO" = 1 ]; then
      die "[piro_lc] is active in your config outside piro_lc.cfg: PIRO-LC is off on Kalico (Kalico's own [load_cell_probe] homes Z). Remove it first"
    fi
    die "[piro_lc] is active in your config outside piro_lc.cfg: remove it first, or install with --lc"
  fi
  rm -rf "$EXTRAS/piro_lc"
fi
echo "$MODE" > "$MODE_FILE"
[ -n "$LC" ] && echo "$LC" > "$LC_FILE"

if [ "$LC_ON" = 1 ]; then
  say "Installing PIRO-LC config"
  if [ -f "$CONFIG_DIR/piro_lc.cfg" ]; then echo "    kept your piro_lc.cfg (latest: $REPO/loadcell/piro_lc.cfg)"
  else cp "$REPO/loadcell/piro_lc.cfg" "$CONFIG_DIR/piro_lc.cfg"; echo "    $CONFIG_DIR/piro_lc.cfg"; fi
  if active_section load_cell_probe; then add_include piro_lc.cfg
  else warn "No [load_cell_probe] in your config: [include piro_lc.cfg] not added (Klipper would not start without it)"; remove_include piro_lc.cfg; fi
else
  remove_include piro_lc.cfg
fi

if [ "$WANT_PROBE" = 1 ]; then
  say "Installing PIRO-TAP config"
  if [ -f "$CONFIG_DIR/piro_tap.cfg" ]; then echo "    kept your piro_tap.cfg (latest: $REPO/piro_tap/piro_tap.cfg)"
  else cp "$REPO/piro_tap/piro_tap.cfg" "$CONFIG_DIR/piro_tap.cfg"; echo "    $CONFIG_DIR/piro_tap.cfg ([piro_tap] commented out: see the notes in it)"; fi
  add_include piro_tap.cfg
else
  remove_include piro_tap.cfg
fi

if [ "$WANT_PA" = 1 ]; then
say "Installing config"
CFG="$CONFIG_DIR/pa_loadcell.cfg"
if [ -f "$CFG" ]; then
  say "Updating $CFG (existing values kept)"
  backup_cfg "$CFG"
  python3 - "$CFG" "$REPO/klipper/pa_loadcell.cfg" <<'PY'
import re, sys
cfg, new = sys.argv[1], sys.argv[2]
lines = open(cfg).read().split('\n')
OBSOLETE = ('sweeps', 'extrude_len', 'slow_speed', 'fast_speed', 'settle', 'warmup',
            'pa_mode', 'pa_start', 'pa_end', 'pa_step', 'wobble',
            'wobble_axis', 'accel', 'model')
# earlier defaults: a value nobody changed moves to the PIRO-EDGE default
OLD_DEFAULTS = {'cycles': ('3', '4', '6'), 'prime_steady': ('0',), 'fast_flow': ('19.24',), 'fast_time': ('0.25',),
                'slow_flow': ('1.92',), 'prime_length': ('40',), 'prime_flow': ('5',),
                'prime_rest': ('0',), 'rest_time': ('0',), 'pa_max': ('0.08',),
                'method': ('klipper',), 'mode': ('fit', 'area', 'fall')}
# an old default 'mode' only with its old comment: 'area' (before fall) and
# 'fall' (before PIRO-EDGE balanced, v0.9.1)
ONLY_WITH = {'mode': {'area': 'algorithm judging the force curve',
                      'fall': 'fall = slow-down area is 0, area = PIRO-AREA'}}
key = lambda l: (re.match(r'^([a-z_]+)\s*:', l) or [None, None])[1]
RENAMED = {'pa_method': 'method', 'pick': 'mode'}   # older option names
for i, l in enumerate(lines):
    k = key(l)
    if k in RENAMED and not any(key(x) == RENAMED[k] for x in lines):
        lines[i] = RENAMED[k] + l[len(k):]
have = set()
for i, l in enumerate(lines):
    k = key(l)
    if k in OBSOLETE or (k == 'method' and not re.match(
            r'^method\s*:\s*(push|klipper)\b', l)):     # 'method' of old versions
        lines[i] = '# no longer used: ' + l
    elif k:
        have.add(k)
newl = {key(l): l for l in open(new).read().split('\n') if key(l)}
moved = []
for k, olds in OLD_DEFAULTS.items():              # untouched old default -> new
    if k == 'cycles' and 'prime_smart' in have:   # v0.9.2 or newer: the optimizer may have set it
        continue
    for i, l in enumerate(lines):
        m = re.match(r'^%s\s*:\s*([^\s#]+)' % k, l)
        if key(l) == k and m and m.group(1) in olds and k in newl and newl[k] != l:
            if k in ONLY_WITH and m.group(1) in ONLY_WITH[k] and \
                    ONLY_WITH[k][m.group(1)] not in l:
                continue
            lines[i] = newl[k]; moved.append(k)
add = [newl[k] for k in newl if k not in have]
if add:
    # at the end of the [pa_loadcell] section, never below another section
    # (a [pa_eddy] section may follow it in the same file)
    start = next((i for i, l in enumerate(lines)
                  if re.match(r'^\s*\[pa_loadcell\]', l)), None)
    end = len(lines)
    if start is not None:
        end = next((i for i in range(start + 1, len(lines))
                    if re.match(r'^\s*#?\s*\[[a-z_ ]+\]', lines[i])), len(lines))
    at = end
    while at > (start or 0) + 1 and lines[at - 1].strip() == '':
        at -= 1
    lines[at:at] = ['# added by install.sh'] + add
open(cfg, 'w').write('\n'.join(lines))
print('    added: %s' % (', '.join(key(l) for l in add) or 'none'))
print('    updated to new defaults: %s' % (', '.join(moved) or 'none'))
PY
else
  cp "$REPO/klipper/pa_loadcell.cfg" "$CFG"
  LC_SEC="$(grep -rhE '^\[load_cell(_probe)?( [^]]+)?\]' "$CONFIG_DIR" --include='*.cfg' 2>/dev/null | head -n1 | tr -d '[]' || true)"
  if [ -n "$LC_SEC" ]; then
    sed -i "s|^load_cell:.*|load_cell: $LC_SEC|" "$CFG"; say "Load cell section: [$LC_SEC]"
  else
    warn "No [load_cell] section in $CONFIG_DIR. Set load_cell: in pa_loadcell.cfg"
  fi
fi

say "Installing auto PA macro"
AUTO="$CONFIG_DIR/pa_auto.cfg"
if [ -f "$AUTO" ]; then
  if cmp -s "$AUTO" "$REPO/klipper/pa_auto.cfg"; then
    echo "    up to date"
  else
    # an untouched earlier default mode (its old comment) -> edge, the default
    # since v0.9.1 (PIRO-EDGE balanced). A mode you changed yourself stays
    NEWMODE='variable_mode: "edge"           # edge = PIRO-EDGE balanced (default), fall = slow-down area, area = PIRO-AREA'
    if grep -qE '^variable_mode:[[:space:]]*"(area"[[:space:]]*# area = PIRO-AREA, edge = PIRO-EDGE|fall"[[:space:]]*# fall = slow-down area \(default\))' "$AUTO"; then
      backup_cfg "$AUTO"
      sed -i -E "s/^variable_mode:[[:space:]]*\"(area\"[[:space:]]*# area = PIRO-AREA, edge = PIRO-EDGE|fall\"[[:space:]]*# fall = slow-down area \\(default\\)).*/$NEWMODE/" "$AUTO"
      echo "    mode -> edge (PIRO-EDGE balanced) in your $AUTO (backup in $BACKUP_DIR)"
    fi
    echo "    kept your $AUTO (the latest version is $REPO/klipper/pa_auto.cfg)"
  fi
else
  cp "$REPO/klipper/pa_auto.cfg" "$AUTO"; echo "    $AUTO"
fi

say "Adding includes to printer.cfg"
add_include pa_loadcell.cfg
add_include pa_auto.cfg
else
  remove_include pa_loadcell.cfg
  remove_include pa_auto.cfg
fi   # PA part

say "Linking web page: $UI_DIR"
rm -rf "$UI_DIR"
ln -s "$REPO/ui" "$UI_DIR" || { mkdir -p "$UI_DIR"; cp "$REPO/ui/index.html" "$REPO/ui/mini.html" "$UI_DIR/"; }

say "Adding the page to the Mainsail sidebar"
python3 - "$CONFIG_DIR/.theme/navi.json" "$MODE" <<'PY'
import json, os, sys
p = sys.argv[1]; os.makedirs(os.path.dirname(p), exist_ok=True)
try: items = json.load(open(p))
except (OSError, ValueError): items = []
if not isinstance(items, list): items = []
items = [i for i in items if i.get('href') != '/loadcell/']      # idempotent
title = "PIRO-TAP" if sys.argv[2] == "probe" else "Load Cell"
items.append({"title": title, "href": "/loadcell/", "target": "_self",
              "position": 85,
              "icon": "M16,11.78L20.24,4.45L21.97,5.45L16.74,14.5L10.23,10.75L5.46,19H22V21H2V3H4V17.54L9.5,8L16,11.78Z"})
json.dump(items, open(p, 'w'), indent=2)
PY

if [ -f "$MOONRAKER_CONF" ]; then
  if grep -q "$MARK begin" "$MOONRAKER_CONF"; then echo "    update manager already configured"
  else
    say "Adding Moonraker update entry"
    backup_cfg "$MOONRAKER_CONF"
    ORIGIN="$(git -C "$REPO" remote get-url origin 2>/dev/null || true)"
    if [ -n "$ORIGIN" ]; then
      printf '\n%s begin\n[update_manager pa_loadcell]\ntype: git_repo\npath: %s\norigin: %s\nprimary_branch: main\nmanaged_services: klipper\n%s end\n' \
        "$MARK" "$REPO" "$ORIGIN" "$MARK" >> "$MOONRAKER_CONF"
      RESTART_MOONRAKER=1
    else warn "No git origin. Update entry skipped"; fi
  fi
fi

if [ -f "$NGINX_SITE" ]; then
  if grep -q "$MARK" "$NGINX_SITE"; then echo "    nginx already configured"
  else
    say "Configuring nginx (/loadcell/)"
    $SUDO cp "$NGINX_SITE" "$NGINX_SITE.bak-pa_loadcell"
    $SUDO sed -i "0,/^[[:space:]]*server[[:space:]]*{/s||&\n    $MARK begin\n    location /loadcell/ { alias $UI_DIR/; index index.html; }\n    $MARK end|" "$NGINX_SITE"
  fi
else
  warn "nginx site $NGINX_SITE not found. Serve $UI_DIR manually"
fi

restart_services
H="$(hostname)"
echo
echo "Installed ($MODE). Next:"
if [ "$WANT_PA" = 1 ]; then cat <<MSG
  PA calibrator:
  1. Edit $CFG  (park_x/y and test_x/y for your bed)
  2. In the Mainsail console run:  PA_LOADCELL_DIAG
  3. Auto PA before every print: add  PA_AUTO {rawparams}  to PRINT_START, see $AUTO
MSG
fi
if [ "$WANT_PROBE" = 1 ]; then cat <<MSG
  PIRO-TAP probe:
  1. Read and edit $CONFIG_DIR/piro_tap.cfg, remove your other probe, uncomment [piro_tap]
  2. FIRMWARE_RESTART, then  PIRO_TAP_CALIBRATE MODE=THRESHOLD  and  SAVE_CONFIG
MSG
fi
if [ "$LC_ON" = 1 ]; then cat <<MSG
  PIRO-LC load cell homing:
  1. Read $CONFIG_DIR/piro_lc.cfg: [stepper_z] endstop_pin: probe:z_virtual_endstop,
     homing_retract_dist: 2, [load_cell_probe] z_offset: 0
  2. FIRMWARE_RESTART, then  PIRO_LC_CALIBRATE  (paper test) and  SAVE_CONFIG
MSG
fi
if [ "$KALICO" = 1 ]; then cat <<MSG
  Kalico:
  - the PA test runs with METHOD=klipper (push is switched to it) and the
    load cell only. Your PA model (tanh / recipr) is put back after a test;
    an applied result (PA_AUTO) is linear
  - PIRO-LC is off: Kalico's [load_cell_probe] homes Z. Set its z_offset
    with PROBE_CALIBRATE (the PIRO-LC paper offset does not carry over)
  - the Probe tab of the page shows Kalico's load cell probe values
MSG
fi
echo "  Files: $DATA_ROOT (backups of changed config files in $BACKUP_DIR)"
echo "  Page: http://$H.local/loadcell/  (Mainsail sidebar, after a browser refresh)"
