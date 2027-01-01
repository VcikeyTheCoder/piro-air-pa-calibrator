# PIRO-EDGE

Pressure advance calibration for Klipper using the load cell on the **PIRO-AIR** toolhead (HX717, 320 Hz).
The nozzle extrudes fast and slow pulses into the air while the load cell (or a BTT Eddy) measures the nozzle
pressure. The result, **PIRO-EDGE balanced**, is the PA halfway between the *fall edge* (where the force starts to
dip below the slow level after a slow-down) and the *rise edge* (where it starts to overshoot the fast level after a
speed-up): as much too high for slowing down as too low for speeding up. It comes with an uncertainty and a grade.
**PIRO-FALL** (slow-down area 0) and **PIRO-AREA** (rise and fall areas together) are computed on the same data and
shown beside it.

Tested on printers with more than 200 runs across several filaments.

![PIRO-EDGE](docs/images/theme-piro.png)

**[Documentation (wiki)](https://github.com/VcikeyTheCoder/piro-air-pa-calibrator/wiki)**: [Installation](https://github.com/VcikeyTheCoder/piro-air-pa-calibrator/wiki/Installation) ·
[Configuration](https://github.com/VcikeyTheCoder/piro-air-pa-calibrator/wiki/Configuration) · [Commands](https://github.com/VcikeyTheCoder/piro-air-pa-calibrator/wiki/Commands) · [Using the page](https://github.com/VcikeyTheCoder/piro-air-pa-calibrator/wiki/Using-the-page) ·
[Reading a result](https://github.com/VcikeyTheCoder/piro-air-pa-calibrator/wiki/Reading-a-result) · [How PIRO-EDGE works](https://github.com/VcikeyTheCoder/piro-air-pa-calibrator/wiki/How-PIRO-EDGE-works) · [Themes](https://github.com/VcikeyTheCoder/piro-air-pa-calibrator/wiki/Themes) ·
[Troubleshooting](https://github.com/VcikeyTheCoder/piro-air-pa-calibrator/wiki/Troubleshooting)

## Features

- Adaptive search: up to 7 PA values (`max_values`, every mode) placed beside the two edges, about 1 to 2 minutes per filament
- PIRO-EDGE balanced result with ± uncertainty (pulse bootstrap, both edges together), a *good / fair / poor* grade and a graph of the dip and the overshoot against PA with both edges; PIRO-FALL and PIRO-AREA shown beside it
- Mode and method, chosen separately: **mode** = the rule judging the curve (`edge` PIRO-EDGE balanced, default, `fall` PIRO-FALL or `area` PIRO-AREA); **method** = how each PA value is applied (`push`, default: exactly Klipper's own PA with no XY motion, or `klipper`: Klipper's own PA on a short XY line). No conversion either way
- Load cell, BTT Eddy (raw Hz over I2C, `[piro_tap]` or `[pa_eddy]`) or both at once to compare them on the same pulses
- **PIRO-TAP** (its own part, [`piro_tap/`](piro_tap)): the same Eddy as a nozzle-contact Z probe: bed mesh, Z tilt / QGL, 4-touch Z homing, MCU-side trigger in Hz, Kalico-style pullback fit for Z, ooze checks with retries, nozzle thermal expansion calibration
- **PIRO-LC** (its own part, [`loadcell/`](loadcell)): Z homing with Klipper's own `[load_cell_probe]`: two touches (10 and 2 mm/s, 2 samples each) through Klipper's real G28 and its pullback fit, a paper test for the offset, nozzle growth predicted from the last homing temperature, and probe tests on the page (drift, repeatability, bed weak spots)
- History grouped by filament with colors from the slicer, export of many runs as one zip
- Optimizer: works out from your own past runs how to use less filament and time per test, and shows the accuracy it costs
- Mainsail mini window: read-only test progress, probing progress and a live 3 / 5 / 10 s graph with display-only smoothing on the Mainsail dashboard (HTML Iframe webcam)
- Auto PA before every print at the slicer's outer wall flow (OrcaSlicer), set as Klipper's PA, no copying
- Graphs that show how the value was chosen, from the raw pulse to the final line
- Live load cell graph, manual recordings, compare across runs, export and import of runs
- Settings saved to `pa_loadcell.cfg`, six themes (including a tmux + Neovim style Terminal theme) plus custom theme files
- Works with `[load_cell]`, `[load_cell_probe]`, `[piro_tap]`, `[pa_eddy]` and `[probe_eddy_current]`
- Hard to break: endpoint errors never shut Klipper down, crash-safe saves, heavy analysis in a background process, checked imports

## Install

```bash
cd ~
git clone https://github.com/VcikeyTheCoder/piro-air-pa-calibrator.git
cd piro-air-pa-calibrator && bash install.sh     # asks: PA calibrator, PIRO-TAP probe, or both
```

`bash install.sh --pa`, `--probe` or `--both` chooses without asking. Add `--lc` for PIRO-LC load cell homing
(`--no-lc` removes it). Later runs keep the choice.

Plugin files (runs, taps, probe tests, state) are in `~/printer_data/prio_edge/`, and copies of config files
taken before a change are in `~/printer_data/prio_edge/backups/` (newest 10). The config folder only holds the
`.cfg` files you edit.

Set `test_x/test_y` and `park_x/park_y` in `pa_loadcell.cfg`, then refresh Mainsail (Ctrl+F5). **Load Cell**
appears in the sidebar. Details: [Installation](https://github.com/VcikeyTheCoder/piro-air-pa-calibrator/wiki/Installation).

| | |
|---|---|
| Update | `cd ~/piro-air-pa-calibrator && git pull && bash install.sh`, or **Update** on Mainsail's Machine page (run `bash install.sh` once after updates that add files) |
| Uninstall | `bash install.sh --uninstall` (config and runs are kept) |

### Kalico

`install.sh` finds [Kalico](https://github.com/KalicoCrew/kalico) by itself and installs only the PA calibrator.

- The test runs with `METHOD=klipper`. `push` is switched to it, because Kalico gives extrude-only moves no PA and no smoothing.
- The test reads the load cell only. The Eddy is off on Kalico for now.
- During a test the PA model is `linear`. A `tanh` or `recipr` model is put back afterwards. An applied result (`PA_AUTO`) is a linear PA value, so the model stays linear.
- PIRO-LC and PIRO-TAP are off, because Kalico's own `[load_cell_probe]` homes Z and probes. The **Probe** tab shows Kalico's load cell probe values (Z offset, last probe Z, last tap, force, calibration) and has Home Z, Probe and Accuracy buttons.
- Comment out the PIRO-LC options in `[load_cell_probe]`, including any in the SAVE_CONFIG block. The installer lists them. Then set Kalico's `z_offset` with `PROBE_CALIBRATE`.

Your PIRO-LC and PIRO-TAP choices are kept, so going back to Klipper and running `bash install.sh` brings them back.

## Commands

| Command | Description |
|---|---|
| `PA_LOADCELL_TEST` | Run the test. Parameters override `[pa_loadcell]`, e.g. `PA_LOADCELL_TEST FILAMENT="PETG black" FAST_FLOW=10` |
| `PA_LOADCELL_TEST MODE=fall` | Judge the curve with PIRO-FALL for this run (default `mode: edge`, PIRO-EDGE balanced) |
| `PA_LOADCELL_TEST METHOD=klipper` | Apply PA on a short XY line for this run (default `method: push`) |
| `PA_LOADCELL_DIAG` | Check the load cell stream: expect about 320 samples/s |
| `PA_AUTO` | In PRINT_START: auto PA before every print (`pa_auto.cfg`) |
| `PA_AUTO_SLICER ...` | In the slicer's start G-code: hands over the flow, filament and color |
| `PIRO_LC_CALIBRATE` | PIRO-LC: home Z, then the paper test (`GROWTH=1` adds nozzle growth), then `SAVE_CONFIG` |
| `NOZZLE_GROWTH_APPLY TEMP=<first layer>` | PIRO-LC: in PRINT_START after the bed mesh, before heating |
| `PIRO_TAP_CALIBRATE MODE=THRESHOLD` | PIRO-TAP: `trigger_hz` = 3 × Eddy noise (peak to peak), then `SAVE_CONFIG` |
| `PIRO_TAP_THERMAL_CALIBRATE START=0 END=200 STEP=50` | PIRO-TAP: nozzle growth per °C |
| `PIRO_TAP_THERMAL_APPLY TEMP=` | PIRO-TAP: thermal Z offset in PRINT_START, before the first layer |
| `NOZZLE_CLEAN_CHECK` | PIRO-TAP: tap until 3 clean taps agree |
| `PIRO_TAP_STATUS` | PIRO-TAP: rate, trigger, last tap. More: [PIRO-TAP probe](https://github.com/VcikeyTheCoder/piro-air-pa-calibrator/wiki/PIRO-TAP-probe) |

The test needs the nozzle at `min_temp`, all axes homed and Z at `required_z` (20 mm). Apply the result with
`SET_PRESSURE_ADVANCE ADVANCE=<value>`. All parameters: [Commands](https://github.com/VcikeyTheCoder/piro-air-pa-calibrator/wiki/Commands).

## How PIRO-EDGE balanced finds the PA

Every PA value is 7 to 10 fast/slow pulses (the first is skipped). On the force, smoothed over 10 ms:

- **Dip** after each slow-down: how far the force goes below the slow level in the next 150 ms, as % of the
  pressure step (+ = it dips: too much PA).
- **Overshoot** after each speed-up: how far it goes above the fast level (+ = too much PA).
- From both, the same min / max on a settled stretch is taken away, so sensor noise does not move the edges.

Per run:

- **Fall edge**: a straight line through the dips of the values within 0.012 of it; where it crosses 0.
- **Rise edge**: the overshoot stays flat at first, then climbs in a line; where that line crosses 0.
- **Result** = halfway between them. **±**: the pulses of every value drawn again 500 times.

The search: PA 0, PA_MAX (+0.02 until it both dips and overshoots), then values beside the edges: one dipping
and one clean value near the fall edge, two values that overshoot above the rise edge, a second clean and
dipping value. Never closer than 0.003 to a tested value, at most `max_values` (7).

On run 232 (Fibreel PLA, 17 mm³/s, 235 °C): fall edge 0.0371, rise edge 0.0459, result **0.0415 ± 0.0003**
(PIRO-FALL 0.0427, PIRO-AREA 0.0448).

![Dip and overshoot of one run](docs/images/analysis.png)

## Optimizer

Open a filament in **History** and press **Optimize**. It looks at the last good runs of that filament (at least 5
with the same temperature, flow and acceleration) and offers three modes:

- **Quality** saves only what costs almost no accuracy.
- **Speed** saves more time and filament.
- **Saver** saves the most.

Each mode shows the accuracy loss, the filament and the time. **Use this** turns it on, **Undo** brings your old
settings back. It only lowers the number of cycles, the number of PA values and the prime limit. Pulse timing and
flow stay as they are. Cycles and PA values apply to every test, the prime limit only to that filament.

![Optimizer](docs/images/optimizer.png)

## Auto PA before every print

When pressure advance is off in the OrcaSlicer filament profile, PA is measured at the outer wall flow and wall
temperature, and set. A recent result is reused if the filament, type, brand, color and settings are the same. If the
test does not work, 0.02 is used.

OrcaSlicer, Machine start G-code: paste this on its own line, above your `print_start` line (for Orca 2.4 or newer, the
page has a Copy button and a line for Orca 2.3 under Settings, Slicer line):

```
PA_AUTO_SLICER EXTRUDER={nozzle_temperature_initial_layer[initial_extruder]} PRINT_TEMP={nozzle_temperature[initial_extruder]} PA_ON={if enable_pressure_advance[initial_extruder]}1{else}0{endif} FILAMENT="{filament_settings_id[initial_extruder]}" TYPE="{filament_type[initial_extruder]}" BRAND="{filament_vendor[initial_extruder]}" COLOR="{filament_colour[initial_extruder]}" WALL_FLOW={outer_wall_volumetric_speed} OUTER_ACCEL={outer_wall_acceleration[initial_extruder]} WALL_SPEED={outer_wall_speed[0]} LINE_WIDTH={outer_wall_line_width} DEF_WIDTH={line_width} LAYER_H={layer_height} NOZZLE={nozzle_diameter[0]} MAX_FLOW={filament_max_volumetric_speed[initial_extruder]} FLOW_RATIO={filament_flow_ratio[initial_extruder]} PRINT_FLOW={print_flow_ratio} WALL_RATIO={if set_other_flow_ratios}{outer_wall_flow_ratio}{else}1{endif}
```

The line gives the plugin the real flow of your outer wall, including the flow ratios, and the filament's type, brand
and color. Your `print_start` line stays as it is. `variable_use_flow_ratio: 0` in `pa_auto.cfg` ignores the flow ratios.

PRINT_START, after the bed mesh:

```
PA_AUTO
```

`PA_AUTO {rawparams}` with all values in the `print_start` line still works.

`pa_auto.cfg` holds four macros, each usable on its own: `PA_AUTO` (called by PRINT_START), `PA_AUTO_POSITION`,
`PA_AUTO_RUN` (Klipper's PA on a line from the PA location at the slicer's outer wall acceleration, or push) and
`PA_AUTO_FLICK` (retract, flick, optional push-off of the purge for printers without a bucket). Settings are
variables at the top of each macro. Details:
[Auto PA before every print](https://github.com/VcikeyTheCoder/piro-air-pa-calibrator/wiki/Auto-PA).

## Example

Run 42 at 240 °C, analysed as PIRO-AREA: 0.0659 ± 0.0010, good. The no-dip edge is 0.0596.

![Result](docs/images/answer.png)

![Analysis](docs/images/how.png)

How each value was chosen: [How PIRO-EDGE works](https://github.com/VcikeyTheCoder/piro-air-pa-calibrator/wiki/How-PIRO-EDGE-works).

## Credits

Pulse timing and parts of the analysis are based on [OznLab sensor](https://github.com/ozancs/oznlab-sensor) and
[KAPAT](https://github.com/vzagranichnyy/KAPAT), both GPL-3.0.
