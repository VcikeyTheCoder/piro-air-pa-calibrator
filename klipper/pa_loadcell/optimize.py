"""Cheaper test settings from the user's own past runs (History > Optimize).

Only three settings are touched, the ones whose effect can be worked out from
runs that already exist: CYCLES, MAX_VALUES and PRIME_MAX. Pulse times and
flows are never changed: a stored run cannot show what other pulses would do.

replay() runs the real search (analysis.edge_next) again on one stored run:
the dip, the overshoot and the slow-down area at a PA value are read off
straight lines between the values that run tested, and every pulse is that
mean plus the deviation of a pulse really measured at the nearest value. Fewer
cycles = fewer pulses drawn, fewer values = the search stops earlier.

suggest() does this for the last runs of one filament under the same test
conditions. The spread between those runs is taken from neighbouring runs, so
a slow drift of the filament or the nozzle does not count; the replays say how
much scatter a cheaper setting adds to it. Each mode takes the cheapest setting whose spread grows by at
most LIMIT and that does not lose an edge more often.

need_mm() is the prime part: how much prime this printer needed when the
nozzle was as full as it is now (the force of the first prime piece compared
with the settled force of past runs). It is only used to lower PRIME_MAX."""
import bisect
import math
import random
from . import analysis

MIN_RUNS = 5                # good runs of one filament needed
MAX_RUNS = 12               # newest ones used
DRAWS = 24                  # replays per run and setting
MIN_CYCLES = 4              # the first pulse is skipped: 3 are left
MIN_VALUES = 5
LIMIT = {'quality': 0.03, 'speed': 0.06, 'saver': 0.10}
MODES = ('quality', 'speed', 'saver')
MISS_MAX = 0.02             # an edge may be lost this much more often
SPREAD_STEP = 0.00005       # a smaller change of the spread is nothing
SPREAD_REF = 0.0015         # a usual run to run spread
PLA = 1.24e-3               # g/mm3, for the grams shown


# -- which runs belong together ------------------------------------------
def name_key(x):
    return ' '.join(str(x or '').lower().split())


def conditions(m):
    """What has to be the same for two runs to be comparable."""
    s = m.get('settings') or {}
    fl = m.get('flows') or {}
    num = lambda v: float(v) if isinstance(v, (int, float)) else 0.
    return {'temp': num(m.get('nozzle_temp')),
            'flow': num(fl.get('fast')) or num(s.get('fast_flow')),
            'slow': num(fl.get('slow')) or num(s.get('slow_flow')),
            'accel': num((m.get('push') or {}).get('accel'))
            or num(s.get('test_accel')),
            'smooth': num(m.get('smooth_time')),
            'fast_time': num(s.get('fast_time')),
            'slow_time': num(s.get('slow_time')),
            'method': m.get('pa_method') or s.get('method'),
            'sensor': m.get('sensor') or 'load_cell'}


def same(a, b):
    near = lambda k, rel: abs(a[k] - b[k]) <= rel * max(abs(b[k]), 1e-9)
    return (abs(a['temp'] - b['temp']) <= 3. and near('flow', 0.05)
            and near('slow', 0.05) and near('accel', 0.05)
            and abs(a['smooth'] - b['smooth']) < 1e-3
            and near('fast_time', 0.02) and near('slow_time', 0.02)
            and a['method'] == b['method'] and a['sensor'] == b['sensor'])


# -- one stored run, replayed --------------------------------------------
def curves(segments):
    """Stored PA values -> {pa: {'dip': [...], 'over': [...], 'fall': [...]}}
    or None when the run cannot be replayed."""
    by = {}
    for g in segments or []:
        p = g.get('piro') or {}
        b, a = p.get('bal'), p.get('area')
        if g.get('partial') or g.get('pa') is None or not b or not a:
            continue
        e = by.setdefault(round(g['pa'], 6), {'dip': [], 'over': [],
                                              'fall': []})
        e['dip'].extend(b['dip'])
        e['over'].extend(b['over'])
        e['fall'].extend(d for _, d in a.get('pulses') or [])
    by = {k: e for k, e in by.items() if len(e['dip']) > 1 and e['fall']}
    if len(by) < 4 or min(by) > 0:
        return None
    return {k: {q: (sum(v) / len(v), [x - sum(v) / len(v) for x in v])
                for q, v in e.items()} for k, e in by.items()}


def _synth(cv, pas, k, n, rng):
    i = bisect.bisect_left(pas, k)
    if i < len(pas) and abs(pas[i] - k) < 1e-9:
        a = b = pas[i]
        w = 0.
    elif i >= len(pas):
        a = b = pas[-1]
        w = 0.
    else:
        a, b = pas[max(0, i - 1)], pas[i]
        w = (k - a) / (b - a) if b > a else 0.
    src = cv[a if w < 0.5 else b]
    idx = [rng.randrange(len(src['dip'][1])) for _ in range(n)]
    out = {}
    for q in ('dip', 'over', 'fall'):
        m = (1. - w) * cv[a][q][0] + w * cv[b][q][0]
        r = src[q][1]
        out[q] = [m + r[j % len(r)] for j in idx]
    return {'pa': k, 'partial': False, 'piro': {
        'bal': {'dip': out['dip'], 'over': out['over']},
        'area': {'pulses': [[0., d] for d in out['fall']]}}}


def replay(cv, pulses, values, rng):
    """One virtual test -> (PA or None, PA values used)."""
    pas = sorted(cv)
    top = pas[-1]
    segs = []

    def measure(k, stage):
        g = _synth(cv, pas, k, pulses, rng)
        g.update(idx=len(segs), stage=stage)
        segs.append(g)
    measure(0., 'reference')
    measure(top, 'upper')
    while len(segs) < values:
        n = analysis.edge_next(segs, top)
        if n['pa'] is None:
            break
        measure(n['pa'], 'edge')
    fe, re_, _ = analysis.edge_targets(segs)
    return (0.5 * (fe + re_) if fe is not None and re_ is not None else None,
            len(segs))


def _spread(v):
    """Typical run to run scatter (1 sigma) from neighbouring runs (None = no
    result). The median, so one real jump (new spool, cleaned nozzle) does
    not count."""
    d = sorted(abs(a - b) for a, b in zip(v, v[1:])
               if a is not None and b is not None)
    if len(d) < 3:
        return None
    n = len(d)
    m = d[n // 2] if n % 2 else 0.5 * (d[n // 2 - 1] + d[n // 2])
    return max(1.4826 * m / math.sqrt(2.), 0.0003)


def trial(cvs, cycles, skip, values, draws=DRAWS):
    """-> {'k': mean answer per run, 'var': scatter of one test caused by its
    own pulses, 'miss', 'used'} of a setting over all runs."""
    rng = random.Random(7)
    ks, var, nv, miss, used = [], 0., 0, 0, 0
    for cv in cvs:
        v = []
        for _ in range(draws):
            k, u = replay(cv, max(2, cycles - skip), values, rng)
            used += u
            if k is None:
                miss += 1
            else:
                v.append(k)
        m = sum(v) / len(v) if v else None
        ks.append(m)
        if len(v) > 2:
            var += sum((x - m) ** 2 for x in v)
            nv += len(v) - 1
    total = float(draws * len(cvs))
    return {'k': ks, 'var': var / nv if nv else None,
            'miss': miss / total, 'used': used / total}


def extra_var(base, r, draws=DRAWS):
    """What a setting adds to the run to run variance: more pulse scatter,
    and answers that move by a different amount in every run."""
    d = [a - b for a, b in zip(r['k'], base['k'])
         if a is not None and b is not None]
    if len(d) < 3 or r['var'] is None or base['var'] is None:
        return None
    m = sum(d) / len(d)
    shift = sum((x - m) ** 2 for x in d) / (len(d) - 1)
    shift = max(0., shift - (r['var'] + base['var']) / draws)
    return max(0., r['var'] - base['var']) + shift


# -- prime ----------------------------------------------------------------
def prime_points(metas):
    """Past primes -> [(how full the nozzle was at the first piece 0..1,
    mm it needed, settled force)]. A prime that did not settle, or a run
    whose force still rose during PA 0, needed more than it got."""
    out = []
    for m in metas:
        p = m.get('prime') or {}
        lv = [x for x in p.get('levels') or [] if x]
        mm = p.get('mm')
        if len(lv) < 3 or not mm:
            continue
        out.append((min(1., lv[0] / max(lv)), float(mm),
                    bool(p.get('steady')) and not p.get('short'), max(lv)))
    return out


def need_mm(points, full, most):
    """Prime needed when the first piece shows `full` (0..1) of the settled
    force -> mm, or None (not enough past runs as empty as this one)."""
    like = [(mm if ok else most) for f, mm, ok, _ in points if f <= full + 0.05]
    more = [(mm if ok else most) for f, mm, ok, _ in points
            if full - 0.05 <= f]
    if len(points) < MIN_RUNS or len(more) < 2 or not like:
        return None
    return min(most, max(more))


def prime_cap(points, pa0_mm, most, least):
    """PRIME_MAX that still fills an empty nozzle: the most any past run
    needed, less what PA 0 pushes anyway. Never above `most`."""
    if len(points) < MIN_RUNS:
        return most
    need = max((mm if ok else most) for _, mm, ok, _ in points)
    cap = 5. * math.ceil((need - pa0_mm) / 5. - 1e-9)
    return float(min(most, max(cap, least)))


def prime_use(points, pa0_mm, cap, least, smart):
    """Mean prime the past starts would use with this cap -> mm."""
    tot = 0.
    for full, mm, ok, _ in points:
        top = cap
        if smart:
            need = need_mm(points, full, cap + pa0_mm)
            if need is not None:
                top = min(cap, max(need - pa0_mm, least))
        tot += min(mm, top)
    return tot / len(points)


# -- the suggestion --------------------------------------------------------
def cost(s, cycles, used, prime, area):
    """-> (filament mm, seconds) of one test, heating not counted."""
    fast = s['fast_flow'] / area * s['fast_time']
    slow = s['slow_flow'] / area * s['slow_time']
    mm = used * (slow + cycles * (fast + slow)) + prime
    t = used * (s['rest_time'] + s['slow_time'] +
                cycles * (s['fast_time'] + s['slow_time'])) + \
        prime * area / s['prime_flow'] + s['prime_rest']
    return mm, t


def suggest(metas, now, area=2.405):
    """metas: good runs of one filament under one set of conditions, oldest
    first. now: the settings the plugin uses (dict). -> dict for the page."""
    runs = [(m, curves(m.get('segments'))) for m in metas]
    runs = [(m, c) for m, c in runs if c][-MAX_RUNS:]
    out = {'runs': [m['id'] for m, _ in runs], 'n': len(runs),
           'need': MIN_RUNS, 'modes': None}
    if now.get('mode', 'edge') != 'edge':
        out['why'] = 'Works with mode: edge only'
        return out
    if len(runs) < MIN_RUNS:
        return out
    cvs = [c for _, c in runs]
    skip = 1 if now.get('skip_first', 1) else 0
    c0, v0, p0 = int(now['cycles']), int(now['max_values']), \
        float(now['prime_max'])
    steady = bool(now.get('prime_steady'))
    pts = prime_points([m for m, _ in runs]) if steady else []
    least = float(now['prime_length']) + 5.      # the piece that is measured
    typ = prime_use(pts, 0., p0, least, False) if pts \
        else float(now['prime_length'])
    flow = conditions(runs[-1][0])['flow'] or now['fast_flow']
    st = dict(now, fast_flow=flow)
    base = trial(cvs, c0, skip, v0)
    real = _spread([((m.get('analysis') or {}).get('result') or {}).get('pa')
                    for m, _ in runs])
    if base['var'] is None or not real:
        return out
    mm0, t0 = cost(st, c0, base['used'], min(typ, p0), area)
    out['now'] = {'cycles': c0, 'max_values': v0, 'prime_max': p0,
                  'spread': round(real, 5),
                  'mm': round(mm0), 'g': round(mm0 * area * PLA, 2),
                  's': round(t0)}
    grid = []
    for v in range(v0, min(v0, MIN_VALUES) - 1, -1):
        for c in range(c0, min(c0, MIN_CYCLES) - 1, -1):
            if (c, v) == (c0, v0):
                r = base
            else:
                r = trial(cvs, c, skip, v)
            grid.append((c, v, r))
        # no point in going lower when even the full cycles lose edges
        if grid[-(c0 - min(c0, MIN_CYCLES) + 1)][2]['miss'] > \
                base['miss'] + MISS_MAX:
            break
    out['modes'] = {}
    for mode in MODES:
        best = None
        for c, v, r in grid:
            ex = extra_var(base, r) if r is not base else 0.
            if ex is None or r['miss'] > base['miss'] + MISS_MAX:
                continue
            # judged as on a good printer: a large spread is no licence
            ref = min(real, SPREAD_REF)
            if math.sqrt(ref * ref + ex) - ref > \
                    max(SPREAD_STEP, LIMIT[mode] * ref):
                continue
            new = math.sqrt(real * real + ex)
            # the prime is only lowered by the faster modes
            smart = steady and mode != 'quality'
            pa0 = cost(st, c, 1, 0., area)[0]
            p = prime_cap(pts, pa0, p0, least + 10.) if smart else p0
            use = prime_use(pts, pa0, p, least, smart) if smart and pts else typ
            mm, t = cost(st, c, r['used'], use, area)
            # fewer PA values only when that clearly pays: cycles go first
            rank = mm * (1. + 0.03 * (v0 - v))
            if best is None or rank < best['rank'] - 1e-6:
                best = {'rank': rank,'cycles': c, 'max_values': v, 'prime_max': p,
                        'prime_smart': int(smart and bool(pts)),
                        'loss': round(new / real - 1., 3),
                        'spread': round(new, 5),
                        'miss': round(r['miss'], 3), 'mm': mm, 's': t}
        best.update(g=round(best['mm'] * area * PLA, 2),
                    save=round(max(0., 1. - best['mm'] / mm0), 3),
                    save_g=round(max(0., mm0 - best['mm']) * area * PLA, 2),
                    save_s=round(max(0., t0 - best['s'])),
                    mm=round(best['mm']), s=round(best['s']))
        del best['rank']
        best['same'] = best['save'] < 0.02
        out['modes'][mode] = best
    return out
