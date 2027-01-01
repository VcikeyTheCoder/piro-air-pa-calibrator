"""PA_AUTO_RUN (klipper/pa_auto.cfg) rendered like Klipper does: the real
outer wall flow from what OrcaSlicer sends. Run: python3 tests/test_pa_auto_macro.py"""
import ast, configparser, os, re
import jinja2
CFG = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'klipper', 'pa_auto.cfg')


def run(**params):
    cfg = configparser.RawConfigParser(strict=False, inline_comment_prefixes=(';', '#'))
    cfg.read(CFG)
    sec = 'gcode_macro PA_AUTO_RUN'
    ctx = {k[9:]: ast.literal_eval(v) for k, v in cfg.items(sec) if k.startswith('variable_')}
    env = jinja2.Environment('{%', '%}', '{', '}', extensions=['jinja2.ext.do'])
    info = []
    sl = params.pop('SL', {})
    ctx.update(params={k: str(v) for k, v in params.items()},
               printer={'pa_loadcell': {'slicer': {k: str(v) for k, v in sl.items()}}},
               action_respond_info=lambda m: info.append(m) or '')
    out = env.from_string(cfg.get(sec, 'gcode')).render(ctx)
    t = [l.strip() for l in out.split('\n') if l.strip().startswith('PA_LOADCELL_TEST')][0]
    return float(re.search(r'FAST_FLOW=(\S+)', t)[1]), t, info


GEOM = 200 * 0.2 * (0.42 - 0.2 * (1 - 3.14159265 / 4))     # 15.08 mm3/s
FULL = dict(WALL_FLOW='%.3f' % GEOM, FLOW_RATIO=0.95, PRINT_FLOW=1, WALL_RATIO=1, VOL_SPEEDS=0,
            WALL_SPEED=200, LINE_WIDTH=0.42, DEF_WIDTH=0.42, LAYER_H=0.2, NOZZLE=0.4,
            MAX_FLOW=21, MAX_EXT_FLOW=0, FILAMENT='"PLA"')

def near(a, b): return abs(a - b) < 0.01

def test_old_start_gcode_unchanged():
    f, t, info = run(WALL_FLOW=12, FILAMENT='"PLA"')
    assert f == 12.0 and 'FLOW_RATIO=1.0000' in t and not info

def test_uncapped_wall_flow_times_ratios():
    f, t, info = run(**FULL)
    assert near(f, GEOM * 0.95) and 'FLOW_RATIO=0.9500' in t and 'SLICER_FLOW=15.083' in t, t
    assert info and 'flow ratio 0.950' in info[0]
    f, _, _ = run(**dict(FULL, PRINT_FLOW=1.02, WALL_RATIO=0.98))
    assert near(f, GEOM * 0.95 * 1.02 * 0.98)
    f, _, _ = run(WALL_FLOW=12, FLOW_RATIO=0.9)                  # ratio only
    assert near(f, 10.8)

def test_capped_uses_speed_width_height():
    f, _, _ = run(**dict(FULL, WALL_FLOW=15, MAX_FLOW=15))        # 15.08 x 0.95 < 15
    assert near(f, GEOM * 0.95)
    f, _, _ = run(**dict(FULL, WALL_FLOW=12, MAX_FLOW=12))        # still above the cap
    assert f == 12.0
    f, _, _ = run(**dict(FULL, WALL_FLOW=13, MAX_EXT_FLOW=13))    # external cap
    assert f == 13.0
    f, _, info = run(WALL_FLOW=15, MAX_FLOW=15, FLOW_RATIO=0.95)  # no parts: the cap
    assert f == 15.0 and 'approximate' in info[0]

def test_percent_width_is_of_the_nozzle():
    # Orca's own WALL_FLOW takes % of the filament diameter: far too high
    f, _, _ = run(**dict(FULL, LINE_WIDTH='105%', FLOW_RATIO=1, WALL_FLOW=60, MAX_FLOW=80))
    assert near(f, GEOM)
    f, _, _ = run(**dict(FULL, LINE_WIDTH=0, DEF_WIDTH='105%', WALL_FLOW=21, MAX_FLOW=21))
    assert near(f, GEOM * 0.95)

def test_volumetric_speeds_and_switch_off():
    f, _, _ = run(**dict(FULL, VOL_SPEEDS=1, WALL_FLOW=12))
    assert f == 12.0
    f, _, _ = run(**dict(FULL, WALL_SPEED=100))                    # parts do not match: slicer x ratio
    assert near(f, GEOM * 0.95)

def test_slicer_line_gives_the_values():
    # PA_AUTO_SLICER values (klippy strips their quotes), nothing on PA_AUTO itself
    full = {k: str(v).strip('"') for k, v in FULL.items()}
    f, t, _ = run(SL=dict(full, TYPE='PLA', BRAND='Fibreel', COLOR='#80FFFF'))
    assert near(f, GEOM * 0.95), f
    assert 'FILAMENT="PLA" FILAMENT_TYPE="PLA" FILAMENT_BRAND="Fibreel" COLOR="#80FFFF"' in t, t
    f, _, _ = run(SL=dict(full), FLOW_RATIO=1)                     # PA_AUTO's own values win
    assert near(f, GEOM)

def test_orca_names_exist():
    # only names released OrcaSlicer versions know (2.4 or newer)
    line = [l for l in open(CFG) if l.startswith('#     PA_AUTO_SLICER')][0]
    for bad in ('enable_volumetric_speeds', 'filament_max_external_volumetric_speed'):
        assert bad not in line
    assert line.count('COLOR="{') == 1

if __name__ == '__main__':
    for n, fn in list(globals().items()):
        if n.startswith('test_'):
            fn(); print('ok', n)
