"""Pure functions (no Klipper imports): summarise how the force responds at
each slow->fast (rising) and fast->slow (falling) edge of a PA segment.

For one PA value every sweep gives one edge. We cut a window around each
edge, resample it, average the windows and normalise to 0..1. Then:
  rise      10-90 % rise time in seconds (smaller = crisper response)
  overshoot how far the mean overshoots the plateau (0.05 = 5 %)
  snr       edge amplitude divided by baseline noise (low = do not trust)
Force at the extruder is not exactly pressure at the nozzle, so treat these
as indicators for comparing PA values, not as absolute truth."""
import bisect
import math
import random

PRE = 0.30          # seconds before the edge kept in the window
GUARD = 0.04        # seconds trimmed before the next edge so it cannot leak in
MIN_PRE = 0.10      # shortest baseline we accept before an edge
MIN_POST = 0.10     # shortest settled stretch we accept after an edge
POINTS = 80


def _interp(t, f, x):
    i = bisect.bisect_left(t, x)
    if i <= 0:
        return f[0]
    if i >= len(t):
        return f[-1]
    t0, t1 = t[i - 1], t[i]
    if t1 == t0:
        return f[i]
    return f[i - 1] + (f[i] - f[i - 1]) * (x - t0) / (t1 - t0)


def _windows(markers, kind, tmax, skip_first=False):
    """[(t_edge, pre_s, post_s)] for every usable edge.
    Works for back-to-back legs (slow, fast, slow, ...) and for legs with
    rests between them: the window before an edge reaches back no further
    than the previous flow change, the window after it stops before the
    next flow change (minus GUARD), so neighbouring edges never leak in."""
    legs = [m for m in markers if m.get('name') in ('slow', 'fast')]
    cuts = sorted({round(m['t0'], 6) for m in legs} |
                  {round(m['t1'], 6) for m in legs} | {0.0})
    out = []
    fasts = [m for m in legs if m.get('name') == 'fast']
    if skip_first and len(fasts) > 1:
        # the first pulse after the lead-in is often not representative
        first = min(m.get('sweep', 0) for m in fasts)
        fasts = [m for m in fasts if m.get('sweep', 0) != first]
    for m in fasts:
        te = m['t0'] if kind == 'rise' else m['t1']
        before = [c for c in cuts if c < te - 1e-6]
        after = [c for c in cuts if c > te + 1e-6]
        tp = before[-1] if before else te - PRE - GUARD
        tn = after[0] if after else tmax
        pre = max(MIN_PRE, min(PRE, te - tp - GUARD))
        post = max(MIN_POST, min(2.0, tn - te - GUARD))
        out.append((te, pre, post))
    return out


def edge_summary(t, f, markers, kind='rise', npts=POINTS, skip_first=False):
    """Return dict or None when there is not enough data."""
    wins = _windows(markers, kind, t[-1] if t else 0.0, skip_first)
    if not wins or len(t) < 20:
        return None
    pre = min(w[1] for w in wins)
    post = min(w[2] for w in wins)
    grid = [-pre + (pre + post) * i / (npts - 1) for i in range(npts)]
    rows = []
    for te, _, _ in wins:
        if te - pre < t[0] - 1e-9 or te + post > t[-1] + 1e-9:
            continue                      # window not fully recorded
        rows.append([_interp(t, f, te + g) for g in grid])
    if not rows:
        return None
    n = len(rows)
    mean = [sum(r[i] for r in rows) / n for i in range(npts)]
    base_idx = [i for i, g in enumerate(grid) if g <= -0.05]
    if len(base_idx) < 3:
        return None
    base = sum(mean[i] for i in base_idx) / len(base_idx)
    tail = [mean[i] for i in range(int(npts * 0.75), npts)]
    plateau = sum(tail) / len(tail)
    amp = plateau - base
    sd = math.sqrt(sum((mean[i] - base) ** 2 for i in base_idx) / len(base_idx))
    if abs(amp) < 1e-9:
        return None
    y = [(v - base) / amp for v in mean]
    res = {'kind': kind, 'n': n, 'pre': round(pre, 3), 'post': round(post, 3), 'amp': round(amp, 3),
           'snr': round(abs(amp) / sd, 1) if sd > 1e-12 else None,
           't': [round(g, 4) for g in grid], 'y': [round(v, 4) for v in y],
           'rise': None, 'overshoot': None, 't10': None,
           'skipped_first': bool(skip_first)}
    t10 = t90 = None
    for i in range(1, npts):
        if grid[i] < -0.03:         # edge time is not exact; allow a little early
            continue
        if t10 is None and y[i] >= 0.1 > y[i - 1]:
            t10 = grid[i - 1] + (grid[i] - grid[i - 1]) * (0.1 - y[i - 1]) / (y[i] - y[i - 1])
        if t90 is None and y[i] >= 0.9 > y[i - 1]:
            t90 = grid[i - 1] + (grid[i] - grid[i - 1]) * (0.9 - y[i - 1]) / (y[i] - y[i - 1])
    if t10 is not None:
        res['t10'] = round(t10, 4)
    if t10 is not None and t90 is not None:
        res['rise'] = round(t90 - t10, 4)
    res['overshoot'] = round(max(0.0, max(v for g, v in zip(grid, y) if g >= 0) - 1.0), 4)
    return res


def _edges(segments, kind):
    out = []
    for s in segments:
        e = (s.get('edge') or {}).get(kind)
        if e and not s.get('partial') and s.get('pa') is not None:
            out.append((s['pa'], s['idx'], e))
    out.sort(key=lambda x: x[0])
    return out


def timing_offset(segments):
    """How long after the commanded speed change the force reaches 10 % of
    its step, taken from the crispest third of PA values (where the melt
    lag is mostly compensated). It is the sensor + processing delay, and
    can be slightly negative because Klipper's PA smoothing starts the
    extruder a little before the commanded change. Seconds or None."""
    out = {}
    for kind in ('rise', 'fall'):
        rows = [e for _, _, e in _edges(segments, kind)
                if e.get('t10') is not None and e.get('rise') is not None]
        if not rows:
            continue
        rows.sort(key=lambda e: e['rise'])
        best = rows[:max(1, len(rows) // 3)]
        vals = sorted(e['t10'] for e in best)
        out[kind] = round(vals[len(vals) // 2], 4)
    if not out:
        return None
    return round(sum(out.values()) / len(out), 4)


def command_fit(t, f, markers, flows):
    """Fit force = offset + gain * flow using the settled second half of
    every slow / fast leg. Returns {'offset', 'gain'} or None."""
    xs, ys = [], []
    for m in markers:
        flow = (flows or {}).get(m.get('name'))
        if flow is None:
            continue
        d = m['t1'] - m['t0']
        a, b = m['t0'] + 0.5 * d, m['t1'] - 0.05 * d
        lo, hi = bisect.bisect_left(t, a), bisect.bisect_left(t, b)
        if hi - lo < 3:
            continue
        xs.append(flow)
        ys.append(sum(f[lo:hi]) / (hi - lo))
    if len(set(xs)) < 2:
        return None
    n = len(xs)
    mx, my = sum(xs) / n, sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    gain = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx
    return {'offset': round(my - gain * mx, 3), 'gain': round(gain, 4)}



def _mean(t, f, a, b):
    lo, hi = bisect.bisect_left(t, a), bisect.bisect_right(t, b)
    return (sum(f[lo:hi]) / (hi - lo)) if hi - lo >= 3 else None


def _detrended_sigma(t, f, a, b):
    lo, hi = bisect.bisect_left(t, a), bisect.bisect_right(t, b)
    n = hi - lo
    if n < 12:
        return None
    ts, fs = t[lo:hi], f[lo:hi]
    mt, mf = sum(ts) / n, sum(fs) / n
    sxx = sum((x - mt) ** 2 for x in ts)
    if sxx <= 0:
        return None
    k = sum((x - mt) * (y - mf) for x, y in zip(ts, fs)) / sxx
    return math.sqrt(sum((y - mf - k * (x - mt)) ** 2
                         for x, y in zip(ts, fs)) / (n - 2))


# ---------------------------------------------------------------------
# Per PA value (edge_score), for every pulse except the first:
#   * a straight baseline from the slow level before the pulse to the slow
#     level after it (cancels slow load cell drift; idea from OznLab sensor,
#     github.com/ozancs/oznlab-sensor)
#   * slow-down: (force - baseline) / step, its deepest 40 ms mean (dip,
#     negative = below the line), speed-up: the same against the fast level
#     (overshoot). Shown on the page (pulse figures, thumbnails)
#   * bal: the PIRO-EDGE values of every pulse (balance_pulses, below)
#   * area: the PIRO-AREA values of every pulse (pulse_area, below)
WIN = 0.04              # s, moving mean used for the dip / overshoot


def _movmean(c, n, fn):
    if len(c) < n:
        return None
    acc = [0.]
    for x in c:
        acc.append(acc[-1] + x)
    return fn((acc[k + n] - acc[k]) / n for k in range(len(c) - n + 1))


def _median(v):
    s = sorted(v)
    m = len(s) // 2
    return s[m] if len(s) % 2 else 0.5 * (s[m - 1] + s[m])


def _med_curve(curves):
    L = min(len(c) for c in curves)
    return [_median([c[k] for c in curves]) for k in range(L)]


def _se(vals):
    n = len(vals)
    if n < 2:
        return None
    m = sum(vals) / n
    return math.sqrt(sum((v - m) ** 2 for v in vals) / (n - 1) / n)


def edge_score(t, f, markers, smooth=0.04, skip_first=True, area_window=None):
    """One PA value -> dict or None (see the block comment above)."""
    if len(t) < 50:
        return None
    h = min(max(smooth or 0.04, 0.01), 0.1) / 2.
    fasts = sorted((m for m in markers if m.get('name') == 'fast'),
                   key=lambda m: m['t0'])
    slows = sorted((m for m in markers if m.get('name') == 'slow'),
                   key=lambda m: m['t0'])
    if skip_first and len(fasts) > 1:
        fasts = fasts[1:]
    sps = (len(t) - 1) / (t[-1] - t[0]) if t[-1] > t[0] else 320.
    n_win = max(4, int(round(WIN * sps)))
    fall, rise, amps, sig, drift = [], [], [], [], []
    for m in fasts:
        tu, td = m['t0'], m['t1']
        nxt = [x for x in slows if x['t0'] >= td - 1e-6]
        t_end = nxt[0]['t1'] if nxt else t[-1]
        t_slow, t_fast = t_end - td, td - tu
        if t_slow < 0.15 or t_fast < 0.1:
            continue
        pre_a, pre_b = tu - min(0.30, 0.3 * t_slow + 0.03), tu - 0.03
        pre = _mean(t, f, pre_a, pre_b)
        late_u = _mean(t, f, tu + max(h + 0.1, 0.58 * t_fast), td - h - 0.02)
        ld_a, ld_b = td + 0.5 * t_slow, td + t_slow - h - 0.05
        late_d = _mean(t, f, ld_a, ld_b)
        if None in (pre, late_u, late_d):
            continue
        amp = late_u - late_d
        sg = _detrended_sigma(t, f, ld_a, ld_b)
        if abs(amp) < 1e-9 or (sg is not None and abs(amp) < 5 * sg):
            continue                     # no real pressure step here
        tp, ta = 0.5 * (pre_a + pre_b), 0.5 * (ld_a + ld_b)

        def base(x, pre=pre, late_d=late_d, tp=tp, ta=ta):
            return pre + (late_d - pre) * (x - tp) / (ta - tp)
        a, b = td + h + 0.005, td + h + min(0.30, t_slow - h - 0.06)
        lo, hi = bisect.bisect_left(t, a), bisect.bisect_right(t, b)
        fall.append([(f[i] - base(t[i])) / amp for i in range(lo, hi)])
        a, b = tu + h + 0.005, tu + h + min(0.30, t_fast - h - 0.03)
        lo, hi = bisect.bisect_left(t, a), bisect.bisect_right(t, b)
        rise.append([(f[i] - late_u) / amp for i in range(lo, hi)])
        amps.append(amp)
        drift.append((late_d - pre) / amp)
        if sg is not None:
            sig.append(sg)
    if not amps or min(len(c) for c in fall) < n_win + 2:
        return None
    rise_ok = min(len(c) for c in rise) >= n_win + 2
    fc = _med_curve(fall)
    rc = _med_curve(rise) if rise_ok else []
    p_dip = [_movmean(c, n_win, min) for c in fall]
    p_over = [_movmean(c, n_win, max) for c in rise] if rise_ok else []
    amp_m = _median(amps)
    sig_m = _median(sig) if sig else 0.
    lim = max(0.03, 4. * sig_m / math.sqrt(n_win * len(amps)) / abs(amp_m))
    a_abs = [abs(x) for x in amps]
    stp = max(1, int(round(0.005 * sps)))
    out = {'dip': round(_movmean(fc, n_win, min), 4),
           'dip_se': _r(_se(p_dip)), 'limit': round(lim, 4),
           'over': _r(_movmean(rc, n_win, max)) if rise_ok else None,
           'over_se': _r(_se(p_over)) if rise_ok else None,
           'amp': round(amp_m, 3), 'sigma': round(sig_m, 3),
           'snr': round(abs(amp_m) / sig_m, 1) if sig_m > 0 else None,
           'n': len(amps), 'n_win': n_win,
           'spread': round(max(a_abs) / max(min(a_abs), 1e-9), 3),
           'drift': round(_median(drift), 4),
           'pulse_dips': [round(x, 4) for x in p_dip],
           'fall_curve': [round(fc[k], 4) for k in range(0, len(fc), stp)],
           'rise_curve': [round(rc[k], 4) for k in range(0, len(rc), stp)],
           'dt': round(stp / sps, 5), 'start': round(h + 0.005, 4)}
    ar = pulse_area(t, f, markers, skip_first, area_window or AREA_WINDOW)
    if ar:
        out['area'] = ar
    bp = balance_pulses(t, f, markers, skip_first)
    if bp:
        out['bal'] = bp
    return out


def _r(v, d=4):
    return None if v is None else round(v, d)


def pool(segments):
    """Group the per-PA scores by PA value; repeats are combined as if they
    were one longer measurement. -> sorted list of point dicts."""
    by = {}
    for s in segments:
        sc = s.get('piro')
        if sc and not s.get('partial') and s.get('pa') is not None:
            by.setdefault(round(s['pa'], 6), []).append((s['idx'], sc))
    pts = []
    for pa in sorted(by):
        rows = by[pa]
        n = sum(r[1]['n'] for r in rows)
        w = lambda key: sum(r[1][key] * r[1]['n'] for r in rows
                            if r[1].get(key) is not None) / max(1, sum(
                                r[1]['n'] for r in rows
                                if r[1].get(key) is not None))
        dips = [d for r in rows for d in r[1].get('pulse_dips') or []]
        k = len(rows)
        se = lambda key: (None if any(r[1].get(key) is None for r in rows)
                          else math.sqrt(sum(r[1][key] ** 2 for r in rows))
                          / k)
        pts.append({'pa': pa, 'idx': rows[-1][0], 'idxs': [r[0] for r in rows],
                    'times': k, 'n': n,
                    'dip': round(w('dip'), 4), 'dip_se': _r(se('dip_se')),
                    'limit': round(max(0.02, w('limit') / math.sqrt(k)), 4),
                    'over': _r(w('over')) if all(r[1].get('over') is not None
                                                 for r in rows) else None,
                    'over_se': _r(se('over_se')),
                    'snr': _r(w('snr'), 1) if all(r[1].get('snr')
                                                  for r in rows) else None,
                    'spread': max(r[1]['spread'] for r in rows),
                    'drift': round(w('drift'), 4),
                    'pulse_dips': dips})
    return pts


def _line(xs, ys, ws):
    """Weighted least squares y = a + b x -> (a, b, var_a, var_b, cov, chi2)."""
    S = sum(ws)
    Sx = sum(w * x for w, x in zip(ws, xs))
    Sy = sum(w * y for w, y in zip(ws, ys))
    Sxx = sum(w * x * x for w, x in zip(ws, xs))
    Sxy = sum(w * x * y for w, x, y in zip(ws, xs, ys))
    det = S * Sxx - Sx * Sx
    if det <= 1e-18:
        return None
    a = (Sy * Sxx - Sx * Sxy) / det
    b = (S * Sxy - Sx * Sy) / det
    chi2 = sum(w * (y - a - b * x) ** 2 for w, x, y in zip(ws, xs, ys))
    return a, b, Sxx / det, S / det, -Sx / det, chi2


# -- PIRO-EDGE balanced (MODE=edge, the default) -----------------------
#
# Halfway between the fall edge and the rise edge.
#
# Per pulse (balance_pulses), every pulse except the first, on the force
# smoothed with a 10 ms moving mean:
#   * three levels (medians): H, the fast level before the slow-down; Lp, the
#     slow level before the speed-up; Ln, the slow level at the end of the
#     next slow leg. Step S = H - (Lp + Ln) / 2 (its sign also undoes a load
#     cell that reads push as negative)
#   * dip = -min(F - Ln) / S over BAL_WIN after the slow-down: + = the force
#     dips below the slow level (too much PA), - = still above it at the end
#     of the window (too little)
#   * over = max(F - H) / S over BAL_WIN after the speed-up: + = it
#     overshoots the fast level (too much PA), about 0 or below = it does not
#   * from both: the same min / max taken on a settled stretch of equal
#     length (end of the slow leg, end of the fast leg). Noise alone makes a
#     min dip and a max overshoot; this takes that part away, so a noisy
#     sensor does not move the edges low
# Per run (edge_balanced):
#   * fall edge: the PA where the mean dip is 0, a straight line through the
#     values within BAL_NEAR of it (further out the dip curve bends)
#   * rise edge: the PA where the overshoot is 0, the same rule. Below it the
#     overshoot is flat (usually about -2 %: the force does not reach the fast
#     level in time), above it it climbs in a line: a flat + line fit, and the
#     edge is where that line crosses 0
#   * the result is halfway: as much too high for the slow-down as too low
#     for the speed-up. Edges only (where a dip or an overshoot starts), so it
#     sits below the area rules
#   * +- : bootstrap over the pulses of every PA value (both edges together)
BAL_SMOOTH = 0.010      # s, moving mean
BAL_WIN = 0.15          # s looked at after each speed change
BAL_NEAR = 0.012        # values this close to the fall edge are in its line
BAL_OVER_MIN = 0.005    # overshoot above this (0.5 % of the step) counts
BAL_FLAT_MAX = 0.02     # a flat part higher than this is an overshoot already
DIP_SLOPE = 15.0        # dip per 1.0 PA near the fall edge (search prior)
FALL_GAP = 0.006        # fall area crossing - fall edge (search prior)
RISE_GAP = 0.008        # rise edge - fall edge (search prior)
BOOT = 500              # bootstrap resamples (EDGE and AREA)
EDGE_VERSION = 3        # 2 = balanced, 3 = rise edge at 0 (older runs are re-scored once)


def balance_pulses(t, f, markers, skip_first=True, w=BAL_SMOOTH, win=BAL_WIN):
    """One PA value -> {'dip': [...], 'over': [...]} per pulse, or None."""
    if len(t) < 50:
        return None
    acc = [0.]
    for x in f:
        acc.append(acc[-1] + x)
    h = w / 2.
    cache = {}

    def sm(i):
        v = cache.get(i)
        if v is None:
            a = bisect.bisect_left(t, t[i] - h)
            b = bisect.bisect_right(t, t[i] + h)
            v = cache[i] = (acc[b] - acc[a]) / max(1, b - a)
        return v

    def med(a, b):
        i, j = bisect.bisect_left(t, a), bisect.bisect_left(t, b)
        return _median([sm(k) for k in range(i, j)]) if j - i >= 3 else None
    fasts = sorted((m for m in markers if m.get('name') == 'fast'),
                   key=lambda m: m['t0'])
    slows = sorted((m for m in markers if m.get('name') == 'slow'),
                   key=lambda m: m['t0'])
    rows = []
    for k, m in enumerate(fasts):
        if skip_first and k == 0:
            continue
        tu, td = m['t0'], m['t1']
        ns = [x for x in slows if abs(x['t0'] - td) < 0.03]
        if not ns or td - tu < 0.25 or ns[0]['t1'] - td < 0.3:
            continue
        H = med(td - 0.2, td - 0.02)
        Lp = med(tu - 0.25, tu - 0.02)
        Ln = med(ns[0]['t1'] - 0.25, ns[0]['t1'] - 0.02)
        if None in (H, Lp, Ln):
            continue
        st = H - 0.5 * (Lp + Ln)
        i, j = bisect.bisect_left(t, td), bisect.bisect_left(t, td + win)
        i2, j2 = bisect.bisect_left(t, tu), bisect.bisect_left(t, tu + win)
        # the same min / max on a settled stretch of equal length (end of
        # the slow leg, end of the fast leg): what noise alone gives
        te = ns[0]['t1'] - 0.02
        n1, n2 = bisect.bisect_left(t, te - win), bisect.bisect_left(t, te)
        f1, f2 = bisect.bisect_left(t, td - 0.02 - win), \
            bisect.bisect_left(t, td - 0.02)
        if abs(st) < 1e-9 or min(j - i, j2 - i2, n2 - n1, f2 - f1) < 10:
            continue
        nd = -min((sm(x) - Ln) / st for x in range(n1, n2))
        no = max((sm(x) - H) / st for x in range(f1, f2))
        rows.append((st, -min((sm(x) - Ln) / st for x in range(i, j)) - nd,
                     max((sm(x) - H) / st for x in range(i2, j2)) - no))
    if len(rows) < 2:
        return None
    sg = 1. if _median([r[0] for r in rows]) > 0 else -1.
    rows = [r for r in rows if r[0] * sg > 0]       # steps the wrong way: noise
    if len(rows) < 2:
        return None
    return {'dip': [round(r[1], 4) for r in rows],
            'over': [round(r[2], 4) for r in rows]}


def _bal_by(segments):
    """PA -> ([dips], [overs]) of every pulse; repeats are pooled."""
    by = {}
    for g in segments:
        b = (g.get('piro') or {}).get('bal')
        if b and not g.get('partial') and g.get('pa') is not None:
            e = by.setdefault(round(g['pa'], 6), ([], []))
            e[0].extend(b['dip'])
            e[1].extend(b['over'])
    return by


def fall_edge(P, D, guess=None):
    """PA where the mean dip D is 0 -> (k, a, b, used PAs) or None. Needs a
    clean value (dip < 0) and a dipping one (dip > 0)."""
    pos = [(p, d) for p, d in zip(P, D) if p > 0]
    if len(pos) < 2 or not min(d for _, d in pos) < 0 < max(d for _, d in pos):
        return None
    k = guess if guess is not None else min(pos, key=lambda x: abs(x[1]))[0]
    fit = use = None
    for _ in range(8):
        use = [(p, d) for p, d in pos if abs(p - k) <= BAL_NEAR + 1e-9]
        if len(use) < 2 or max(p for p, _ in use) - min(p for p, _ in use) <= 0:
            return None
        fit = _line([p for p, _ in use], [d for _, d in use], [1.] * len(use))
        if not fit or fit[1] <= 0:
            return None
        k2 = -fit[0] / fit[1]
        done = abs(k2 - k) < 1e-7
        k = k2
        if done:
            break
    return k, fit[0], fit[1], [p for p, _ in use]


def rise_edge(P, O):
    """PA where the overshoot O is 0 -> (k, slope, flat level, knee) or None.
    Below it the overshoot is flat (the force does not reach the fast level
    in time, usually about -2 %), above it it climbs in a straight line: a
    flat + line fit finds both, and k is where the line crosses 0, the same
    rule as the fall edge. Needs two values that overshoot and a flat level
    that is not an overshoot itself."""
    pts = sorted((p, o) for p, o in zip(P, O) if p > 0)
    if len(pts) < 3 or sum(1 for _, o in pts if o > BAL_OVER_MIN) < 2:
        return None
    best = None
    for i in range(1, len(pts) - 1):            # flat: pts[:i], line: pts[i:]
        lo, hi = pts[:i], pts[i:]
        c = sum(o for _, o in lo) / i
        e0 = sum((o - c) ** 2 for _, o in lo)
        left, right = lo[-1][0], hi[0][0]
        knees = [left, right]
        f = _line([p for p, _ in hi], [o for _, o in hi], [1.] * len(hi))
        if f and f[1] > 0:
            x = (c - f[0]) / f[1]               # where that line meets the flat
            if left < x < right:
                knees = [x]
        for k0 in knees:
            hh = sum((p - k0) ** 2 for p, _ in hi)
            sl = sum((p - k0) * (o - c) for p, o in hi) / hh if hh > 0 else 0.
            if sl <= 0:
                continue
            e = e0 + sum((o - c - sl * (p - k0)) ** 2 for p, o in hi)
            if best is None or e < best[0]:
                best = (e, k0, sl, c)
    if best is None or best[3] > BAL_FLAT_MAX:
        return None                             # already climbing: no flat
    _, knee, sl, c = best
    return knee - c / sl, sl, c, knee


def _bal_means(by, pas, draw=None):
    D, O = [], []
    for p in pas:
        d, o = by[p]
        if draw is not None:
            idx = [draw.randrange(len(d)) for _ in d]
            d = [d[i] for i in idx]
            o = [o[i] for i in idx]
        D.append(sum(d) / len(d))
        O.append(sum(o) / len(o))
    return D, O


def edge_targets(segments):
    """For the search: (fall edge, rise edge) so far, each None when it
    cannot be placed yet, and the per PA means."""
    by = _bal_by(segments)
    pas = sorted(by)
    D, O = _bal_means(by, pas)
    fe = fall_edge(pas, D)
    re_ = rise_edge(pas, O)
    return (fe[0] if fe else None, re_[0] if re_ else None,
            {p: (d, o) for p, d, o in zip(pas, D, O)})


EDGE_GAP = 0.003        # two tested values are never closer than this


def pa_snap(x):
    """PA values are tested on a 0.0005 grid."""
    return max(0.0005, round(x * 2000.) / 2000.)


def edge_next(segments, top):
    """The PIRO-EDGE search, one step: what to test next after PA 0 and the
    upper value `top` -> {'pa': PA or None (done), 'est', 'fall', 'rise'}.
    Wanted: two dipping and two clean values beside the fall edge, two that
    overshoot and one that does not beside the rise edge. When the usual
    places for a value that is still missing are taken, the search moves
    further out instead of giving up."""
    fe, re_, M = edge_targets(segments)
    pas = sorted(p for p in M if p > 0)
    if fe is None:
        # one dipping value: step back along the usual dip slope; none yet
        # (only the upper value): the fall area crossing, less the usual gap
        dipping = [p for p in pas if M[p][0] > 0 and p < top]
        if dipping:
            p = min(dipping)
            fe = p - M[p][0] / DIP_SLOPE
        else:
            ae = area_estimate(segments, 'fall')
            fe = ae - FALL_GAP if ae is not None else top / 2
    fe = min(max(fe, 0.002), top)
    if re_ is None:
        re_ = fe + RISE_GAP
    f_below = sum(1 for p in pas if M[p][0] < 0 and p >= fe - BAL_NEAR)
    f_above = sum(1 for p in pas if M[p][0] > 0 and p <= fe + BAL_NEAR)
    r_above = sum(1 for p in pas if M[p][1] > BAL_OVER_MIN and p > re_
                  and p <= re_ + 0.02)
    r_flat = sum(1 for p in pas if p < re_ and M[p][1] <= BAL_FLAT_MAX)
    far = lambda sign: tuple(sign * 0.001 * i for i in range(3, 21))
    needs = []
    if f_above < 1:
        needs.append((fe, (0.004, 0.006, 0.008) + far(1)))
    if f_below < 1:
        needs.append((fe, (-0.003, -0.005, -0.007) + far(-1)))
    if r_above < 2:
        needs.append((re_, ((0.003, 0.006, 0.009) if r_above == 0
                            else (0.006, 0.009, 0.004)) + far(1)))
    if f_below < 2:
        # not far below: there the dip flattens towards PA 0's and would
        # pull the line (and the answer) low
        needs.append((fe, (-0.006, -0.008, -0.005)))
    if f_above < 2:
        needs.append((fe, (0.008, 0.006, 0.010)))
    if r_flat < 1:
        needs.append((re_, (-0.004, -0.006) + far(-1)))
    taken = [0.] + pas + [top]
    out = {'pa': None, 'est': 0.5 * (fe + re_), 'fall': fe, 'rise': re_}
    for base, offs in needs:
        for o in offs:
            c = pa_snap(base + o)
            if 0 < c < top and all(abs(c - p) >= EDGE_GAP - 1e-9
                                   for p in taken):
                out['pa'] = c
                return out
    return out


def edge_balanced(segments, boot=BOOT):
    """PIRO-EDGE balanced over everything measured -> dict with pa, unc,
    grade, why, warnings, the two edges and the points."""
    by = _bal_by(segments)
    pas = sorted(by)
    D, O = _bal_means(by, pas)
    out = {'method': 'PIRO-EDGE', 'rule': 'edge', 'pa': None, 'unc': None,
           'grade': None, 'warnings': [], 'fall': {}, 'rise': {},
           'points': [{'pa': p, 'dip': round(d, 4), 'over': round(o, 4),
                       'dip_se': _r(_se(by[p][0])), 'over_se': _r(_se(by[p][1])),
                       'n': len(by[p][0])}
                      for p, d, o in zip(pas, D, O)]}
    if len([p for p in pas if p > 0]) < 2:
        out['why'] = 'Not enough PA values'
        return out
    fe = fall_edge(pas, D)
    re_ = rise_edge(pas, O)
    if fe:
        out['fall'] = {'k': round(fe[0], 5), 'line': {'a': round(fe[1], 5),
                       'b': round(fe[2], 4)}, 'used': fe[3]}
    else:
        out['fall']['why'] = ('No dip up to PA %.3f' % max(pas)
                              if max(D) <= 0 else
                              'Every value tested already dips' if min(
                                  d for p, d in zip(pas, D) if p > 0) >= 0
                              else 'The dip does not grow steadily with PA')
    if re_:
        out['rise'] = {'k': round(re_[0], 5), 'slope': round(re_[1], 3),
                       'level': round(re_[2], 4), 'knee': round(re_[3], 5)}
    else:
        out['rise']['why'] = ('Too few values overshoot'
                              if sum(1 for o in O if o > BAL_OVER_MIN) < 2
                              else 'Every value tested already overshoots')
    if not fe and not re_:
        out['why'] = out['fall']['why']
        return out
    W = out['warnings']
    # +-: draw the pulses of every value again, both edges from the same draw
    rng = random.Random(1)
    F, R, B = [], [], []
    for _ in range(max(0, boot)):
        d, o = _bal_means(by, pas, rng)
        a = fall_edge(pas, d, fe[0]) if fe else None
        c = rise_edge(pas, o) if re_ else None
        if a:
            F.append(a[0])
        if c:
            R.append(c[0])
        if a and c:
            B.append(0.5 * (a[0] + c[0]))
    sd = lambda v: math.sqrt(sum((x - sum(v) / len(v)) ** 2 for x in v)
                             / (len(v) - 1)) if len(v) > 10 else None
    if fe:
        out['fall']['se'] = _r(sd(F), 5)
    if re_:
        out['rise']['se'] = _r(sd(R), 5)
    if fe and re_:
        k = 0.5 * (fe[0] + re_[0])
        se = sd(B)
        why = ('Halfway between the fall edge %.4f and the rise edge %.4f'
               % (fe[0], re_[0]))
        if re_[0] < fe[0] - 0.003:
            W.append('Overshoot starts before the dip (rise edge %.4f, fall '
                     'edge %.4f)' % (re_[0], fe[0]))
    elif fe:
        k, se = fe[0], sd(F)
        why = 'Fall edge %.4f (no rise edge: %s)' % (k, out['rise']['why'])
        W.append('Rise edge not found, so the result is the fall edge. '
                 'Try a higher PA max')
    else:
        k, se = re_[0], sd(R)
        why = 'Rise edge %.4f (no fall edge: %s)' % (k, out['fall']['why'])
        W.append('Fall edge not found, so the result is the rise edge')
    if se is None:
        se = 0.002
    se = max(se, 0.0002)
    if fe and not any(d < 0 for p, d in zip(pas, D)
                      if p > 0 and abs(p - fe[0]) <= BAL_NEAR):
        W.append('No value without a dip close to the fall edge, so the '
                 'result is less certain')
    pts = [p for p in pool(segments) if abs(p['pa'] - k) <= 0.02]
    snr = [p['snr'] for p in pts if p.get('snr')]
    if snr and min(snr) < 15:
        W.append('Weak signal (SNR %.0f). Try a higher fast flow or more '
                 'cycles'
                 % min(snr))
    dr = [abs(p['drift']) for p in pts]
    if dr and max(dr) > 0.15:
        W.append('The load cell drifted by %.0f%% of the push. Check its '
                 'mounting'
                 % (100 * max(dr)))
    lvl = 0 if se <= max(0.0015, 0.04 * k) else \
        1 if se <= max(0.003, 0.08 * k) else 2
    lvl = min(2, lvl + len(grading(W)))
    out.update(pa=round(k, 4), unc=round(se, 4),
               grade=('good', 'fair', 'poor')[lvl], why=why)
    return out


# -- PIRO-AREA: the PA where the gap and the overshoot have the same area --
#
# Per pulse (pulse_area), for every pulse except the first:
#   * three settled levels, each its own pulse's: the slow level before the
#     speed-up, the fast level before the slow-down and the slow level at
#     the end of the next slow leg (slow creep and drift cancel)
#   * step = fast - mean of the two slow levels
#   * rise: area between the force and the fast level over AREA_WINDOW s
#     after the speed-up; fall: area between the slow level and the force
#     after the slow-down. As ms of the full step: negative = the force
#     lags (a gap, too little PA), positive = it overshoots / dips below
#     (too much PA)
#   * balance = rise + fall
# Per run (piro_area):
#   near the answer the balance grows in a straight line with PA. A least
#   squares line through the mean balance of the values tested beside the
#   answer crosses 0 at the result. The aiming values (PA 0, PA_MAX) are
#   left out: far from the answer the balance bends (_select).
#   +- : the larger of how far the line can move with the pulse noise
#   (area_tolerance) and a bootstrap over the pulses.
AREA_WINDOW = 0.15      # s summed after every speed change
AREA_BIN = 0.006        # s, bins of the overlaid pulse shape (page graph)
AREA_NEAR = 0.015       # values this close to the answer count as "beside it"


def _median_between(t, f, a, b):
    lo, hi = bisect.bisect_left(t, a), bisect.bisect_right(t, b)
    return _median(f[lo:hi]) if hi - lo >= 3 else None


def _integral(t, f, a, b):
    """Integral of the straight lines between samples from a to b (exact
    ends, so the result does not depend on where the samples fall)."""
    i, j = bisect.bisect_right(t, a), bisect.bisect_left(t, b)
    if i < 1 or j >= len(t) or j < i:
        return _interp(t, f, a) * (b - a)
    xs = [a] + t[i:j] + [b]
    ys = [_interp(t, f, a)] + f[i:j] + [_interp(t, f, b)]
    return sum(0.5 * (ys[k] + ys[k + 1]) * (xs[k + 1] - xs[k])
               for k in range(len(xs) - 1))


def pulse_area(t, f, markers, skip_first=True, win=AREA_WINDOW):
    """Rise and fall area of every pulse of one PA value -> dict or None
    (see the block comment above). Also the mean overlaid pulse shape
    (0 = the level before the change, 1 = the level after) for the page."""
    if len(t) < 50:
        return None
    fasts = sorted((m for m in markers if m.get('name') == 'fast'),
                   key=lambda m: m['t0'])
    slows = sorted((m for m in markers if m.get('name') == 'slow'),
                   key=lambda m: m['t0'])
    if skip_first and len(fasts) > 1:
        fasts = fasts[1:]
    nb = int(round((win + 0.05) / AREA_BIN))
    up_b, dn_b = [[0., 0] for _ in range(nb)], [[0., 0] for _ in range(nb)]
    pulses = []
    for m in fasts:
        tu, td = m['t0'], m['t1']
        ps = [x for x in slows if x['t0'] < tu - 0.05]       # the one before
        ns = [x for x in slows if abs(x['t0'] - td) < 0.02]  # the one after
        if not ps or not ns:
            continue
        ps, ns = ps[-1], ns[0]
        t_f, t_p, t_n = td - tu, ps['t1'] - ps['t0'], ns['t1'] - ns['t0']
        wu, wd = min(win, 0.6 * t_f), min(win, 0.6 * t_n)
        if min(wu, wd) < 0.05:
            continue
        hi = _median_between(t, f, td - min(0.2, 0.35 * t_f), td - 0.02)
        lo_p = _median_between(t, f, tu - min(0.25, 0.3 * t_p), tu - 0.02)
        lo_n = _median_between(t, f, ns['t1'] - min(0.25, 0.3 * t_n),
                               ns['t1'] - 0.02)
        if None in (hi, lo_p, lo_n):
            continue
        step = hi - 0.5 * (lo_p + lo_n)
        if abs(step) < 1e-9:
            continue
        sums = []
        for t0, w, target, base, up in ((tu, wu, hi, lo_p, True),
                                        (td, wd, lo_n, hi, False)):
            a = bisect.bisect_left(t, t0 - 0.05)
            b = bisect.bisect_right(t, t0 + w)
            span = target - base
            if abs(span) > 1e-9:                # overlaid shape, 0 -> 1
                for i in range(a, b):
                    k = int((t[i] - t0 + 0.05) / AREA_BIN)
                    if 0 <= k < nb:
                        bb = (up_b if up else dn_b)[k]
                        bb[0] += (f[i] - base) / span
                        bb[1] += 1
            area = _integral(t, f, t0, t0 + w) - target * w
            sums.append(1000. * (area if up else -area) / step)
        pulses.append([round(sums[0], 3), round(sums[1], 3)])
    if not pulses:
        return None
    cur = lambda bins: [round(v / c, 4) if c else None for v, c in bins]
    n = len(pulses)
    return {'balance': round(sum(r + d for r, d in pulses) / n, 3),
            'rise': round(sum(p[0] for p in pulses) / n, 3),
            'fall': round(sum(p[1] for p in pulses) / n, 3),
            'pulses': pulses, 'n': n, 'win': round(win, 3),
            'up': cur(up_b), 'down': cur(dn_b), 'bin': AREA_BIN, 't0': -0.05}


AREA_PARTS = {'both': lambda r, d: r + d, 'fall': lambda r, d: d,
              'rise': lambda r, d: r}


def _area_values(segments, part='both'):
    """{pa: [pulse values]} pooled over repeats, and the order in which
    the PA values were first tested -> (by, order, parts) where parts holds
    the rise / fall pulses. part: both = balance (rise + fall), fall = the
    slow-down area alone (MODE=fall), rise = the speed-up area alone."""
    val = AREA_PARTS[part]
    by, parts, order = {}, {}, []
    for sgm in sorted(segments, key=lambda x: x.get('idx', 0)):
        ar = (sgm.get('piro') or {}).get('area')
        if not ar or sgm.get('partial') or sgm.get('pa') is None:
            continue
        pa = round(sgm['pa'], 6)
        if pa not in by:
            order.append(pa)
        by.setdefault(pa, []).extend(val(r, d) for r, d in ar['pulses'])
        parts.setdefault(pa, []).extend(ar['pulses'])
    return by, order, parts


def _use(pas):
    """Fallback: PA 0 left out when 3 or more others exist."""
    pos = [p for p in pas if p > 0]
    return sorted(pos if len(pos) >= 3 else pas)


AIM_STAGES = ('reference', 'upper')


def _aims(segments):
    """PA values tested only to aim the search: PA 0 and PA_MAX (plus any
    upper steps)."""
    st = {}
    for sgm in segments:
        if sgm.get('pa') is not None:
            st.setdefault(round(sgm['pa'], 6), set()).add(sgm.get('stage'))
    return {pa for pa, v in st.items() if v and v <= set(AIM_STAGES)}


def _select(by, pas, aims):
    """The values the result's line goes through. Far from the answer the
    balance bends (at high flow the overshoot grows more slowly at high
    PA), so the aiming values (PA 0, PA_MAX) are left out unless one sits
    within AREA_NEAR of the crossing. Fewer than 3 left, or no stages
    stored (older runs): every value but PA 0. -> (values, aimed)"""
    base = _use(pas)
    if not aims or not any(p in aims for p in pas):
        return base, False
    c = _cross(base, [_avg(by[p]) for p in base])
    keep = {p for p in pas if p not in aims}
    if c:
        keep |= {p for p in pas if p in aims and p > 0
                 and abs(p - c[0]) <= AREA_NEAR}
    keep = sorted(keep)
    if len(keep) >= 3:
        return keep, False
    return base, True


def _cross(xs, ys):
    """Least squares line -> (zero crossing, slope, intercept) or None."""
    n = len(xs)
    if n < 2:
        return None
    mx, my = sum(xs) / n, sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    if sxx <= 1e-15:
        return None
    b = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx
    a = my - b * mx
    if b <= 0:
        return None
    return -a / b, b, a


def _avg(v):
    return sum(v) / len(v)


CHI99 = {1: 6.63, 2: 9.21, 3: 11.34, 4: 13.28, 5: 15.09, 6: 16.81, 7: 18.48,
         8: 20.09, 9: 21.67, 10: 23.21, 11: 24.72, 12: 26.22}


def area_tolerance(by, use, rng=None, boot=BOOT):
    """+- of the crossing of the (equal weight) line through `use`:
      fit        how far the line can move: the noise of one value's mean
                 (pooled from the pulses of all values, or how far the
                 points miss the line when that is larger), through the
                 line's slope
      bootstrap  the pulses of every value drawn again at random
    +- = the larger, at least 0.0003. Also chi2 (how far the points miss
    the line against their own pulse noise) and influence (the largest
    move of the result when one value is left out, from 4 values).
    -> dict or None"""
    rng = rng or random.Random(1)
    n = len(use)
    ys = [_avg(by[p]) for p in use]
    c = _cross(use, ys)
    if not c:
        return None
    k, b, a = c
    ses = [_se(by[p]) for p in use]
    known = [x for x in ses if x]
    pool = math.sqrt(_avg([x * x for x in known])) if known else 1.
    ses = [max(x or pool, 0.5) for x in ses]
    res = [y - a - b * x for x, y in zip(use, ys)]
    mx = _avg(use)
    sxx = sum((x - mx) ** 2 for x in use)
    sig = math.sqrt(_avg([x * x for x in ses]))
    if n > 2:
        sig = max(sig, math.sqrt(sum(r * r for r in res) / (n - 2)))
    fit = sig * math.sqrt(1. / n + (k - mx) ** 2 / sxx) / abs(b)
    chi2 = sum((r / e) ** 2 for r, e in zip(res, ses))
    bs = []
    for _ in range(boot):
        cc = _cross(use, [_avg([by[p][rng.randrange(len(by[p]))]
                                for _ in by[p]]) for p in use])
        if cc:
            bs.append(cc[0])
    bsd = None
    if len(bs) >= 0.8 * boot:
        mb = _avg(bs)
        bsd = math.sqrt(sum((x - mb) ** 2 for x in bs) / (len(bs) - 1))
    infl = None
    if n >= 4:
        moves = []
        for i in range(n):
            cc = _cross(use[:i] + use[i + 1:], ys[:i] + ys[i + 1:])
            if cc:
                moves.append(abs(cc[0] - k))
        infl = max(moves) if moves else None
    return {'se': max(fit, bsd or 0., 0.0003), 'fit': fit, 'bootstrap': bsd,
            'chi2': chi2, 'dof': n - 2, 'influence': infl}


def area_estimate(segments, part='both'):
    """Quick crossing for the search (no tolerance) -> PA or None."""
    by, order, _ = _area_values(segments, part)
    use, _ = _select(by, list(by), _aims(segments))
    c = _cross(use, [_avg(by[p]) for p in use])
    return c[0] if c else None


def piro_area(segments, boot=BOOT, part='both'):
    """PIRO-AREA over everything measured -> dict (k None when there is no
    usable crossing, with why). Also 'narrow': the answer and its +- after
    2, 3, 4 ... PA values, in the order they were tested ('early': the
    aiming values were still needed for the line). part: both (balance,
    PIRO-AREA) or fall (slow-down area alone, MODE=fall)."""
    by, order, parts = _area_values(segments, part)
    aims = _aims(segments)
    out = {'k': None, 'warnings': [],
           'points': [[pa, round(_avg(by[pa]), 3),
                       round(_se(by[pa]) or 0., 3), len(by[pa])]
                      for pa in sorted(by)]}
    narrow = []
    for n in range(2, len(order) + 1):
        u, early = _select(by, order[:n], aims)
        c = _cross(u, [_avg(by[p]) for p in u])
        if not c:
            narrow.append({'n': n, 'pa': order[n - 1], 'k': None, 'se': None,
                           'early': early})
            continue
        t = area_tolerance(by, u, random.Random(n), max(100, boot // 3))
        narrow.append({'n': n, 'pa': order[n - 1], 'k': round(c[0], 5),
                       'se': _r(t['se'] if t else None, 5), 'early': early})
    out['narrow'] = narrow
    use, _ = _select(by, list(by), aims)
    out['used'] = use
    if len(use) < 3:
        out['why'] = 'Not enough PA values for the area line'
        return out
    ys = [_avg(by[p]) for p in use]
    c = _cross(use, ys)
    if not c:
        out['why'] = 'Area balance does not grow with PA'
        return out
    k, b, a = c
    my = _avg(ys)
    sst = sum((y - my) ** 2 for y in ys)
    r2 = 1. - sum((y - a - b * x) ** 2 for x, y in zip(use, ys)) / sst \
        if sst > 0 else 1.
    out.update(line={'a': round(a, 4), 'b': round(b, 3)}, r2=round(r2, 4))
    lo, hi = min(use), max(use)
    m = max(0.003, 0.05 * abs(k))
    if not lo - m <= k <= hi + m:
        out['why'] = 'Area crossing %.4f outside the tested values' % k
        return out
    if k <= 0:
        out['why'] = 'Area crossing at or below 0'
        return out
    t = area_tolerance(by, use, random.Random(1), boot)
    se = t['se']
    W = out['warnings']
    # not straight: R² low AND the points miss the line by more than their
    # own pulse noise explains (a couple of noisy pulses alone do not count)
    if r2 < 0.95 and t['dof'] > 0 and t['chi2'] > CHI99.get(t['dof'], 1e9):
        W.append('Area line not straight (R² %.2f)' % r2)
    # one value decides the answer: leaving it out moves the result by more
    # than 2 x +- and by more than the 'good' limit
    if t['influence'] is not None and \
            t['influence'] > max(2. * se, 0.0015, 0.04 * k):
        W.append('One value moves the result by %.4f' % t['influence'])
    ref = [sg for sg in segments if sg.get('stage') == 'reference'
           and (sg.get('piro') or {}).get('spread')]
    if ref and ref[-1]['piro']['spread'] > STILL_RISING:
        W.append('Pressure still rising at PA 0 (nozzle not full). '
                 'Turn on Prime until steady')
    above = sum(1 for p in by if k < p <= k + AREA_NEAR)
    below = sum(1 for p in by if k - AREA_NEAR <= p < k)
    if above < 2 or below < 2:
        W.append('Fewer than 2 values within %.3f %s the result'
                 % (AREA_NEAR, 'on each side of' if max(above, below) < 2
                    else 'above' if above < 2 else 'below'))
    # the two edges on their own (checked here, not shown)
    sides = []
    for j in (0, 1):
        cs = _cross(use, [_avg([q[j] for q in parts[p]]) for p in use])
        sides.append(cs[0] if cs else None)
    if None not in sides and abs(sides[0] - sides[1]) > max(0.006, 0.1 * k):
        W.append('Speed-up and slow-down areas disagree. Check pulse settings')
    out.update(k=round(k, 5), se=round(se, 5), fit=_r(t['fit'], 5),
               bootstrap=_r(t['bootstrap'], 5), chi2=round(t['chi2'], 2),
               influence=_r(t['influence'], 5), above=above, below=below)
    return out


RULES = ('fall', 'area', 'edge')
STILL_RISING = 1.35     # spread of the PA 0 pulses: the nozzle was still filling
# warnings shown with the result that do not lower its grade
NOTE_ONLY = ('Pressure still rising at PA 0',
             'Speed-up and slow-down areas disagree',
             'Overshoot starts before the dip')


def grading(warnings):
    """The warnings that lower the grade (one level each)."""
    return [w for w in warnings if not w.startswith(NOTE_ONLY)]
RULE_NAME = {'fall': 'PIRO-FALL', 'area': 'PIRO-AREA', 'edge': 'PIRO-EDGE'}


def run_result(segments, mode='edge', boot=BOOT):
    """The run's answer from one rule: edge (default, PIRO-EDGE balanced),
    fall (the slow-down area alone) or area (PIRO-AREA, rise + fall). All three are
    always computed and kept ('area_fall', 'area', 'edge_result') so the page
    can compare them; the result comes from the chosen rule only. `boot`:
    bootstrap draws (fewer while a test is still running)."""
    mode = 'area' if mode == 'fit' else mode
    out = edge_balanced(segments, boot)
    both = piro_area(segments, boot)
    fall = piro_area(segments, boot, 'fall')
    out['area'], out['area_fall'] = both, fall
    out['edge_result'] = {k: out.get(k) for k in ('pa', 'unc', 'grade', 'why',
                                                  'warnings')}
    for key, ar in (('area_result', both), ('fall_result', fall)):
        out[key] = {'pa': _r(ar.get('k'), 4), 'unc': _r(ar.get('se'), 4)}
    if mode == 'edge':
        return out
    ar = fall if mode == 'fall' else both
    out.update(method=RULE_NAME[mode], rule=mode, pa=None, unc=None,
               grade=None, warnings=list(ar['warnings']))
    if ar.get('k') is None:
        out['why'] = ar.get('why') or 'No area crossing'
        return out
    k, se = ar['k'], ar['se']
    lvl = 0 if se <= max(0.0015, 0.04 * k) else \
        1 if se <= max(0.003, 0.08 * k) else 2
    lvl = min(2, lvl + len(grading(out['warnings'])))
    out.update(pa=round(k, 4), unc=round(se, 4),
               grade=('good', 'fair', 'poor')[lvl],
               why='%s crosses 0 at %.4f (line through %d PA values)'
               % ('Slow-down area' if mode == 'fall' else 'Area balance', k,
                  len(ar['used'])))
    return out
