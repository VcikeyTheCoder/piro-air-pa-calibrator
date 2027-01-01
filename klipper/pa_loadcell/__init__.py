# Klipper extras package. Copy this folder to ~/klipper/klippy/extras/pa_loadcell/
# Config: see pa_loadcell.cfg. Runtime data: see README.md.
import json
import logging
import os
import time
import uuid
from dataclasses import asdict
from .errors import PAError
from . import paths
from .feed import SampleBus
from .recorder import ManualRecorder
from .settings import Settings, clean_color
from .storage import RunStore
from .themes import ThemeStore
from . import cfgfile, fileio, firmware, optimize
from .testrun import PATestRunner, extruder_info


class PALoadCell:
    def __init__(self, config):
        self.printer = printer = config.get_printer()
        self.reactor = printer.get_reactor()
        self.defaults = Settings.from_config(config)
        # Kalico: klipper method only, load cell only (see firmware.py)
        self.firmware = firmware.name(printer)
        if self.firmware == 'kalico' and self.defaults.method == 'push':
            self.defaults.method = 'klipper'
        data_dir = paths.resolve(config.get('data_dir', None), 'pa_auto',
                                 '~/printer_data/pa_loadcell')
        # which sensor(s): load_cell, eddy or both (primary judges the test,
        # the other is recorded alongside and compared)
        sensor = config.getchoice('sensor', {k: k for k in (
            'load_cell', 'eddy', 'both')}, 'load_cell')
        primary = config.getchoice('primary', {'load_cell': 'load_cell',
                                               'eddy': 'eddy'}, 'load_cell')
        if self.firmware == 'kalico' and (sensor, primary) != ('load_cell',
                                                               'load_cell'):
            logging.info("pa_loadcell: Kalico: sensor %s / primary %s -> "
                         "load_cell (Eddy is not used on Kalico yet)",
                         sensor, primary)
            sensor = primary = 'load_cell'
        self.bus = SampleBus(printer, config.get('load_cell', 'load_cell'),
                             config.getint('ring_size', 60000, minval=2000),
                             config.getfloat('live_idle', 15., above=1.),
                             sensor=sensor, primary=primary,
                             eddy_name=config.get('eddy', 'pa_eddy'),
                             state_dir=data_dir)
        self.store = RunStore(data_dir)
        # heavy analysis in a separate process: Klipper's loop keeps running
        self.store.bg = lambda fn, args: fileio.in_background(
            self.reactor, fn, args)
        self.themes = ThemeStore(data_dir)
        self.cfg_override = config.get('config_path', None)
        self.runner = PATestRunner(printer, self.bus, self.store, {
            'min_temp': config.getfloat('min_temp', 200.),
            'required_z': config.getfloat('required_z', 20.),
            'z_tol': config.getfloat('z_tolerance', 0.5, above=0.),
            'timeout': config.getfloat('sample_timeout', 3., above=0.5)})
        self.rec = ManualRecorder(printer, self.bus, self.store,
                                  config.getfloat('max_record_seconds', 300.))
        gcode = printer.lookup_object('gcode')
        gcode.register_command('PA_LOADCELL_TEST', self.cmd_test,
                               desc="Load cell pressure advance sweep")
        gcode.register_command('PA_LOADCELL_DIAG', self.cmd_diag,
                               desc="Check load cell stream and timestamps")
        # a line of its own in the slicer's start G-code, before print_start:
        # keeps what the slicer knows (flow, filament, colour) for PA_AUTO
        self.slicer = {}
        self.slicer_file = None
        gcode.register_command('PA_AUTO_SLICER', self.cmd_slicer,
                               desc="Slicer values for the auto PA test")
        # Webhook endpoints do NOT wait on the G-code mutex, so cancel and
        # record work while a test is running. Moonraker exposes them as
        # printer.pa_loadcell.<name> (JSON-RPC) and /printer/pa_loadcell/<name>.
        self.uploads = {}       # token -> {'parts': [...], 'size', 'at'}
        printer.register_event_handler('klippy:ready', self._ready)
        printer.register_event_handler('klippy:shutdown', self._shutdown)
        printer.register_event_handler('klippy:disconnect', self._shutdown)
        wh = printer.lookup_object('webhooks')
        for name in ('live', 'info', 'defaults', 'runs', 'run', 'segment',
                     'tag', 'delete', 'record_start', 'record_stop', 'mark',
                     'cancel', 'export', 'import_begin', 'import_chunk',
                     'import_end', 'reanalyze', 'config_save', 'theme_list',
                     'theme_save', 'theme_delete', 'tare', 'status',
                     'optimize', 'optimize_apply', 'optimize_undo'):
            wh.register_endpoint('pa_loadcell/' + name,
                                 self._wrap(getattr(self, '_wh_' + name)))

    # -- Klipper events -------------------------------------------------
    def _ready(self):
        """Sensors may start from now on (not earlier: Klipper's drivers
        crash while the MCUs are still being configured). Also: runs left
        'running' by a crash, power cut or restart."""
        self.bus.set_ready()
        try:
            n = self.store.mark_interrupted(
                self.runner.run_id if self.runner.state != 'idle' else None)
            if n:
                logging.info("pa_loadcell: %d interrupted run(s) marked", n)
        except Exception:
            logging.exception("pa_loadcell: checking old runs failed")

    def _shutdown(self):
        """Emergency stop / MCU error: no G-code works any more. The test
        stops at its next step and saves what it measured; Klipper's
        restart puts PA and all limits back from the config."""
        self.runner.on_shutdown()
        if self.rec.active:
            self.rec.abort()

    def busy(self):
        """'' or why heavy or conflicting work must wait."""
        if self.runner.state != 'idle':
            return "PA test running"
        if self.rec.active:
            return "Recording running"
        return ''

    # -- G-code -------------------------------------------------------
    def _print_file(self):
        try:
            return self.printer.lookup_object('print_stats').get_status(
                self.reactor.monotonic()).get('filename') or ''
        except Exception:
            return ''

    def cmd_slicer(self, gcmd):
        self.slicer = {str(k).upper(): str(v)[:200] for k, v in
                       gcmd.get_command_parameters().items()}
        self.slicer_file = self._print_file()

    def slicer_values(self):
        """The last PA_AUTO_SLICER line, only for the print it came with."""
        if self.slicer and self._print_file() != self.slicer_file:
            self.slicer = {}
        return self.slicer

    def cmd_test(self, gcmd):
        try:
            auto = int(gcmd.get('APPLY', '0') or 0) == 1
        except ValueError:
            auto = False
        try:
            s = self.defaults.merged(gcmd)
        except Exception as e:
            if not auto:
                raise gcmd.error(str(e)) if isinstance(e, PAError) else e
            try:
                fail = float(gcmd.get('FAIL_PA', self.defaults.fail_pa))
            except ValueError:
                fail = self.defaults.fail_pa
            self.runner.fallback(gcmd, fail, str(e))
            return
        if s.apply and not s.color and gcmd.get('COLOR', None) is None:
            sl = self.slicer_values()        # an older pa_auto.cfg
            s.color = clean_color(sl.get('COLOR'))
            s.filament_type = s.filament_type or sl.get('TYPE', '')[:40]
            s.filament_brand = s.filament_brand or sl.get('BRAND', '')[:60]
        self._opt_prime(s)
        if self.rec.active:
            if s.apply:
                self.runner.fallback(gcmd, s.fail_pa, "a recording is running")
                return
            raise gcmd.error("Stop the recording first")
        if s.apply:
            self.runner.auto(gcmd, s)
            return
        try:
            self.runner.run(gcmd, s)
        except PAError as e:
            raise gcmd.error(str(e))

    def cmd_diag(self, gcmd):
        try:
            self.bus.ensure()
            n0, t_end = self.bus.total, self.reactor.monotonic() + 3.0
            while self.reactor.monotonic() < t_end:
                self.reactor.pause(self.reactor.monotonic() + 0.1)
            n = self.bus.total - n0
            if n == 0:
                raise PAError("No samples in 3 s. Load cell not streaming")
            mcu = self.printer.lookup_object('mcu')
            est = mcu.estimated_print_time(self.reactor.monotonic())
            gcmd.respond_info(
                "samples: %d in 3 s (%.0f/s), unit: %s\n"
                "newest sample is %.3f s behind the estimated print_time "
                "(expected 0.1 to 1.0 s: samples arrive in 0.5 s batches; "
                "negative or several seconds = timestamps are not usable)"
                % (n, self.bus.rate, self.bus.unit, est - self.bus.latest_t))
        except PAError as e:
            raise gcmd.error(str(e))

    # -- webhooks -----------------------------------------------------
    def _wrap(self, fn):
        """Every endpoint: a problem becomes an error answer for the page.
        Klipper shuts the printer down on any other exception from a
        webhook, so nothing is allowed to escape."""
        def handler(req):
            err = getattr(req, 'error', Exception)
            try:
                out = fn(req)
            except err:
                raise                       # bad request parameter
            except PAError as e:
                raise err(str(e))
            except Exception as e:
                logging.exception("pa_loadcell: endpoint %s failed",
                                  getattr(fn, '__name__', '?'))
                raise err("pa_loadcell: %s" % (e,))
            req.send(out or {})
        return handler

    def _wh_live(self, req):
        out = self.bus.live(req.get_int('since', 0),
                            min(6000, max(100, req.get_int('limit', 6000))),
                            req.get_int('since2', 0))
        r = self.runner
        out['test'] = {'state': r.state, 'progress': round(r.progress, 3),
                       'pa': r.current_pa, 'run': r.run_id,
                       'phase': r.phase, 'pa_t': r.pa_t,
                       'leg_seq': r.leg_seq, 'note': r.note,
                       'search': r.search if r.state != 'idle' else None,
                       'legs': r.legs_since(req.get_int('leg_seq', 0)),
                       'elapsed': round(self.reactor.monotonic() - r.started,
                                        1) if r.state != 'idle' else 0,
                       'values': r.values if r.state != 'idle' else 0,
                       'max_values': r.max_values if r.state != 'idle' else 0,
                       'last': r.last}
        out['printer'] = self._printer_status()
        out['rec'] = {'active': self.rec.active,
                      'elapsed': round(self.rec.elapsed(), 1),
                      'marks': len(self.rec.marks)}
        return out

    def _wh_info(self, req):
        out = self.bus.info() if self.bus.lc else {
            'source': '', 'sensor': self.bus.sensor,
            'primary': self.bus.main.kind}
        out['available'] = self.bus.available()
        out['firmware'] = self.firmware
        return out

    def _wh_defaults(self, req):
        out = asdict(self.defaults)
        out['limits'] = self.runner.limits
        out['firmware'] = self.firmware
        th = self.printer.lookup_object('toolhead', None)
        out['extruder'] = extruder_info(th.get_extruder()) if th else None
        if th:
            st = th.get_status(self.reactor.monotonic())
            out['toolhead'] = {k: st.get(k) for k in ('max_velocity', 'max_accel')}
        return out

    def _wh_mark(self, req):
        self.rec.mark(req.get_str('label', ''))

    def _wh_runs(self, req):
        return {'runs': self.store.list_runs()}

    def _wh_run(self, req):
        # an older run is re-analysed when opened, but not during a test
        return self.store.get_run(req.get_int('run'), analyse=not self.busy())

    def _wh_segment(self, req):
        def opt(name):
            v = req.get(name, None)
            if v is None:
                return None
            if not isinstance(v, (int, float)):
                raise req.error("%s must be a number" % name)
            return float(v)
        return self.store.get_segment(req.get_int('run'), req.get_int('idx'),
                                      max(0, req.get_int('max_points', 3000)),
                                      opt('t0'), opt('t1'))

    def _wh_tag(self, req):
        pick = str(req.get('pa_pick', '__keep__')).strip()
        notes = req.get_str('notes', '__keep__')
        name = req.get_str('name', '')
        if pick not in ('__keep__', ''):
            try:
                pick = float(pick.replace(',', '.'))
            except ValueError:
                raise PAError("PA must be a number, e.g. 0.045")
            if not 0 <= pick <= 2:
                raise PAError("PA must be between 0 and 2")
        self.store.set_tag(
            req.get_int('run'), None if pick == '__keep__' else pick,
            None if notes == '__keep__' else notes, name)

    def _wh_delete(self, req):
        if self.runner.state != 'idle' and \
                req.get_int('run') == self.runner.run_id:
            raise PAError("Cannot delete a run while it is recording")
        self.store.delete(req.get_int('run'))

    def _wh_record_start(self, req):
        if self.busy():
            raise PAError(self.busy())
        self.rec.start(req.get_str('label', ''))

    def _wh_record_stop(self, req):
        return {'run': self.rec.stop()}

    def _wh_cancel(self, req):
        self.runner.cancel()

    def _wh_tare(self, req):
        """Eddy: zero the reading here. Load cell: the page sends Klipper's
        LOAD_CELL_TARE instead."""
        if self.runner.state != 'idle':
            raise PAError("PA test running")
        kind = req.get_str('sensor', '') or None
        if kind not in (None, 'load_cell', 'eddy'):
            raise PAError("sensor must be load_cell or eddy")
        self.bus.tare(kind)
        return self.bus.info()

    # -- export / import / re-analyse ------------------------------------
    def _wh_export(self, req):
        return self.store.export_run(req.get_int('run'))

    MAX_UPLOAD = 32 * 1024 * 1024   # one file
    MAX_UPLOADS = 2                 # at the same time

    def _wh_import_begin(self, req):
        now = time.time()
        for k in [k for k, u in self.uploads.items() if now - u['at'] > 600]:
            del self.uploads[k]                 # forget stale uploads
        if self.busy():
            raise PAError("%s: import after it" % self.busy())
        if len(self.uploads) >= self.MAX_UPLOADS:
            raise PAError("Another import is still running")
        token = uuid.uuid4().hex
        self.uploads[token] = {'parts': [], 'size': 0, 'at': now}
        return {'token': token}

    def _wh_import_chunk(self, req):
        u = self.uploads.get(req.get_str('token'))
        if u is None:
            raise PAError("Upload expired")
        part = req.get_str('data')
        if req.get_int('seq') != len(u['parts']):
            raise PAError("Upload out of order")
        u['size'] += len(part)
        if u['size'] > self.MAX_UPLOAD:
            self.uploads.pop(req.get_str('token'), None)
            raise PAError("File too large")
        u['parts'].append(part)
        u['at'] = time.time()
        return {'received': len(u['parts'])}

    def _wh_import_end(self, req):
        u = self.uploads.pop(req.get_str('token'), None)
        if u is None:
            raise PAError("Upload expired")
        if self.busy():
            raise PAError("%s: import after it" % self.busy())
        try:
            data = json.loads(''.join(u['parts']))
        except (ValueError, RecursionError):
            raise PAError("Not a JSON file")
        u['parts'] = []
        return {'run': self.store.import_run(data)}

    def _wh_reanalyze(self, req):
        rid = req.get_int('run')
        if self.busy():
            raise PAError("%s: re-analyse after it" % self.busy())
        skip = req.get('skip_first', None)
        mode = req.get('mode', None) or req.get('pick', None)
        if mode == 'fit':                    # older name
            mode = 'area'
        if mode not in (None, 'fall', 'area', 'edge'):
            raise PAError("mode must be fall, area or edge")
        return self.store.reanalyze(rid, None if skip is None else bool(skip),
                                    mode)

    def _printer_status(self):
        """Nozzle temperature (current / set) and Z for the status chips."""
        try:
            th = self.printer.lookup_object('toolhead', None)
            if th is None:
                return None
            now = self.reactor.monotonic()
            st = th.get_extruder().get_status(now)
            return {'temp': round(st.get('temperature', 0.), 1),
                    'target': round(st.get('target', 0.), 1),
                    'z': round(th.get_position()[2], 2),
                    'homed': th.get_status(now).get('homed_axes', '')}
        except Exception:
            return None

    # -- settings saved to pa_loadcell.cfg --------------------------------
    def _wh_config_save(self, req):
        vals = req.get('values', None)
        if not isinstance(vals, dict) or not vals:
            raise PAError("No changes")
        if self.runner.state != 'idle':
            raise PAError("Test running")
        merged = asdict(self.defaults)
        for k, v in vals.items():
            if k not in cfgfile.EDITABLE:
                raise PAError("'%s' is read only" % k)
            cur = merged[k]
            try:
                merged[k] = (int(v) if isinstance(cur, int)
                             and not isinstance(cur, bool) else
                             float(v) if isinstance(cur, float) else str(v))
            except (TypeError, ValueError):
                raise PAError("'%s' must be a number" % k)
        return self._save_settings(merged, vals)

    def _save_settings(self, merged, vals):
        new = Settings(**merged)
        new.validate()
        path = cfgfile.save(cfgfile.config_path(self.printer,
                                                self.cfg_override),
                            {cfgfile.EDITABLE[k]: getattr(new, k)
                             for k in vals})
        self.defaults = new           # used right away, no restart needed
        return {'saved': path, 'defaults': asdict(new)}

    # -- optimizer (History) ----------------------------------------------
    # cycles and PA values are for every filament; the prime limit belongs to
    # the filament it was worked out from (each fills the nozzle differently)
    OPT_KEYS = ('cycles', 'max_values', 'prime_max', 'prime_smart')
    OPT_SHARED = ('cycles', 'max_values')

    def _opt_path(self):
        return os.path.join(self.store.root, 'optimizer.json')

    def _opt_state(self):
        try:
            with open(self._opt_path()) as f:
                st = json.load(f)
            return st if isinstance(st, dict) else {}
        except (OSError, ValueError):
            return {}

    def _wh_optimize(self, req):
        if self.busy():
            raise PAError("%s: optimize after it" % self.busy())
        st = self._opt_active()
        # always compared with the settings before the first mode was applied
        now = dict(asdict(self.defaults), **(st.get('before') or {}))
        out = self.store.optimize(req.get_str('filament'), now)
        if st:
            own = (st.get('primes') or {}).get(
                optimize.name_key(req.get_str('filament'))) or {}
            out['active'] = {'mode': own.get('mode')
                             if own.get('set') == st.get('set') else None}
        return out

    def _opt_prime(self, s):
        """The optimized prime limit of this test's filament. Left alone when
        PRIME_MAX was changed by hand or given with the test."""
        st = self._opt_active()
        own = (st.get('primes') or {}).get(optimize.name_key(s.filament))
        if not own or not (s.prime_max == self.defaults.prime_max
                           == st['before'].get('prime_max')):
            return
        s.prime_max = max(s.prime_length,
                          min(s.prime_max, float(own['prime_max'])))
        s.prime_smart = int(own.get('prime_smart') or s.prime_smart)

    def _opt_active(self):
        """The applied mode, {} when none or when the settings were changed
        by hand since."""
        st = self._opt_state()
        ok = st.get('mode') and isinstance(st.get('before'), dict) and all(
            getattr(self.defaults, k, None) == v
            for k, v in (st.get('set') or {}).items())
        return st if ok else {}

    def _wh_optimize_apply(self, req):
        vals, mode = req.get('values', None), req.get_str('mode')
        if self.busy():
            raise PAError(self.busy())
        if mode not in optimize.MODES or not isinstance(vals, dict):
            raise PAError("Nothing to apply")
        cur = asdict(self.defaults)
        st, key = self._opt_active(), optimize.name_key(req.get_str('filament'))
        before = st.get('before') or {k: cur[k] for k in self.OPT_KEYS}
        new = {}
        for k in self.OPT_KEYS:
            if k not in vals:
                continue
            try:
                new[k] = type(cur[k])(float(vals[k]))
            except (TypeError, ValueError):
                raise PAError("'%s' must be a number" % k)
            if k != 'prime_smart' and new[k] > before[k]:
                raise PAError("The optimizer only lowers settings")
        shared = {k: new[k] for k in self.OPT_SHARED if k in new}
        out = self._save_settings(dict(cur, **shared), shared)
        primes = dict(st.get('primes') or {})
        primes[key] = {'mode': mode, 'set': shared,
                       'prime_max': new.get('prime_max', before['prime_max']),
                       'prime_smart': new.get('prime_smart', 0)}
        fileio.atomic_json(self._opt_path(), {
            'mode': mode, 'set': shared, 'before': before, 'primes': primes,
            'at': time.strftime('%Y-%m-%d %H:%M:%S')})
        return dict(out, active={'mode': mode})

    def _wh_optimize_undo(self, req):
        st = self._opt_active()
        if not st:
            raise PAError("Nothing to undo")
        vals = {k: v for k, v in st['before'].items() if k in self.OPT_KEYS}
        out = self._save_settings(dict(asdict(self.defaults), **vals), vals)
        fileio.atomic_json(self._opt_path(), {})
        return out

    # -- custom themes ------------------------------------------------------
    def _wh_theme_list(self, req):
        return {'themes': self.themes.list()}

    def _wh_theme_save(self, req):
        return {'theme': self.themes.save(req.get('theme', None))}

    def _wh_theme_delete(self, req):
        self.themes.delete(req.get_str('id'))

    def _status(self):
        """Small, cheap snapshot of the test for Mainsail and the mini
        window (Klipper status object 'pa_loadcell', pushed by Moonraker)."""
        r = self.runner
        busy = r.state != 'idle'
        return {'state': r.state,
                'progress': round(r.progress, 3),
                'phase': r.phase if busy else '',
                'pa': r.current_pa if busy else None,
                'values': r.values if busy else 0,
                'max_values': r.max_values if busy else 0,
                'note': r.note if busy else '',
                'run': r.run_id,
                'elapsed': round(self.reactor.monotonic() - r.started, 1)
                if busy else 0,
                'prediction': (r.search or {}).get('prediction') if busy
                else None,
                'last': r.last,
                'recording': self.rec.active,
                'feed': self.bus.running,
                'sensor': self.bus.sensor,
                'primary': self.bus.main.kind,
                'unit': self.bus.unit,
                'rate': round(self.bus.rate, 1),
                'slicer': self.slicer_values(),
                'firmware': self.firmware}

    def _wh_status(self, req):
        out = self._status()
        r = self.runner
        out['search'] = r.search if r.state != 'idle' else None
        out['legs'] = r.legs_since(req.get_int('leg_seq', 0))
        out['leg_seq'] = r.leg_seq
        out['pa_t'] = r.pa_t
        return out

    def get_status(self, eventtime):
        return self._status()


def load_config(config):
    return PALoadCell(config)
