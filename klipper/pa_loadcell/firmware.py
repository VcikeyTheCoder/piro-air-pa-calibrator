"""Klipper or Kalico (github.com/KalicoCrew/kalico).

Kalico always loads its [danger_options] object before any other section;
mainline Klipper has no such object. On Kalico:
  * only METHOD=klipper runs: Kalico gives extrude-only moves no PA and no
    smoothing (kin_extruder.c), so the push method's short pieces would reach
    the motor as they are. METHOD=push is switched to klipper.
  * the PA model is linear while a test runs (SET_PRESSURE_ADVANCE
    MODEL=linear). A tanh / recipr model is put back afterwards. A result
    that is applied (APPLY=1) is a linear PA value, so the model stays linear.
  * Eddy is not used yet: the PA test reads the load cell only.
  * PIRO-LC and PIRO-TAP are not installed: Kalico's own [load_cell_probe]
    does homing and probing."""


def is_kalico(printer):
    try:
        return printer.lookup_object('danger_options', None) is not None
    except Exception:
        return False


def name(printer):
    return 'kalico' if is_kalico(printer) else 'klipper'


def pa_state(est):
    """The extruder's PA model and values, from its status. Klipper has the
    linear model only. -> dict"""
    model = str(est.get('pressure_advance_model') or 'linear')
    if model == 'linear':
        return {'model': 'linear',
                'pa': float(est.get('pressure_advance', 0.) or 0.)}
    return {'model': model,
            'pa': float(est.get('linear_advance', 0.) or 0.),
            'offset': float(est.get('nonlinear_offset', 0.) or 0.),
            'velocity': float(est.get('linearization_velocity', 0.) or 0.)}


def restore_cmd(st, smooth=None):
    """The SET_PRESSURE_ADVANCE that puts a pa_state() back."""
    sm = (" SMOOTH_TIME=%.4f" % smooth) if smooth else ""
    if st.get('model', 'linear') == 'linear':
        return "SET_PRESSURE_ADVANCE ADVANCE=%.5f%s" % (st['pa'], sm)
    return ("SET_PRESSURE_ADVANCE MODEL=%s ADVANCE=%.6f OFFSET=%.6f "
            "VELOCITY=%.6f%s" % (st['model'], st['pa'], st['offset'],
                                 st['velocity'], sm))
