"""
AffineSync v1.0

Logs every saved version of a design into AFFiNE, one part page per
component in the design's AFFiNE parts list.

When you click "Sync to AFFiNE now" (never by itself on save, unless
"sync_on_save" is set), for each listed component whose geometry changed
since its last sync: add a row to its part page's revision history, put an isolated
screenshot under a new "Rev X (date)" heading, and update "Current rev" on the
page and in the Parts Register. Pages that don't exist yet are created from
the template in the Parts folder.

Each change is either a version (small adjustment: A -> A.1 -> A.2) or a new
revision (real change: A.2 -> B). The add-in suggests one per part from how
much the geometry changed, and asks before uploading (Confirm changes dialog).

Fusion work (reading components, screenshots) happens on the UI thread
inside the save event; everything that talks to AFFiNE runs on a worker
thread through a short-lived affine-mcp-server process.

Buttons (UTILITIES > ADD-INS):
  AFFiNE parts list    project of the design, and which components sync
                       (every component, minus the rows you remove or hide,
                       like Fusion's Bill of Materials)
  Sync to AFFiNE now   sync changed parts and retry the queue
"""
import adsk.core, adsk.fusion
import datetime, hashlib, json, os, sys, threading, time, traceback, urllib.request, uuid

_here = os.path.dirname(os.path.abspath(__file__))
if _here not in sys.path:
    sys.path.insert(0, _here)
# Fusion keeps imported modules across Stop/Run; drop ours so an updated
# add-in is loaded in full, not just this file.
for _m in [m for m in sys.modules if m == 'affine_sync' or m.startswith('affine_sync.')]:
    del sys.modules[_m]
from affine_sync import store, syncer, mcp_client, login, stitch, parts_list   # noqa: E402

_app = None
_ui = None
_handlers = []
_worker = None
_wake = threading.Event()
_stopping = threading.Event()

ATTR_GROUP, ATTR_PROJECT = 'AffineSync', 'project'
SYNC_CMD_ID, PARTS_CMD_ID = 'AffineSync_SyncNow', 'AffineSync_PartsList'
OLD_TRACK_CMD_ID = 'AffineSync_Track'           # removed command of older versions
LOGIN_CMD_ID = 'AffineSync_Login'
CONFIRM_CMD_ID = 'AffineSync_ConfirmChanges'
EVENT_ID = 'AffineSync_Notify'
PN_EVENT_ID = 'AffineSync_PartNumbers'
PN_PER_TICK = 3                 # Part Numbers written per UI tick (slow in big designs)
PALETTE_ID = 'AffineSync_PartsPalette'
PALETTE_W, PALETTE_H = 760, 680         # wide enough for the top controls on one row
PANEL_ID = 'SolidScriptsAddinsPanel'
ID_URL, ID_EMAIL, ID_PASS, ID_STAY = 'as_url', 'as_email', 'as_pass', 'as_stay'


# ---------------------------------------------------------------------------
# Messages (non-blocking: Text Commands palette + Fusion log)
# ---------------------------------------------------------------------------
def _say(msg, show=False):
    store.log(msg)
    try:
        _app.log('[AffineSync] ' + msg)
        pal = _ui.palettes.itemById('TextCommands')
        if pal:
            pal.writeText('[AffineSync] ' + msg)
            if show:
                pal.isVisible = True
    except Exception:
        pass


class NotifyHandler(adsk.core.CustomEventHandler):
    """Runs on the UI thread; the worker fires it with a message."""
    def __init__(self): super().__init__()
    def notify(self, args):
        msg = args.additionalInfo or ''
        if msg.startswith('#'):         # result the user is waiting for (login)
            store.log(msg[1:].splitlines()[0] if msg[1:] else '')
            _ui.messageBox(msg[1:], 'AffineSync')
            return
        _say(msg.lstrip('!'), show=msg.startswith('!'))
        _refresh_palette()          # new revs after a sync
        try:
            _queue_part_numbers()   # Part Number = Part ID for what was synced
        except Exception:
            store.log('queueing Part Numbers failed:\n' + traceback.format_exc())


def _notify_from_worker(msg, problem=False):
    try:
        _app.fireCustomEvent(EVENT_ID, ('!' if problem else '') + msg)
    except Exception:
        store.log(msg)


# ---------------------------------------------------------------------------
# Worker thread: delivers the queue to AFFiNE
# ---------------------------------------------------------------------------
def _worker_loop():
    while not _stopping.is_set():
        _wake.wait()
        _wake.clear()
        if _stopping.is_set():
            break
        try:
            cfg = store.load_config()
            ok, failed, msg = syncer.run_queue(cfg)
            if ok or failed:
                _notify_from_worker(msg, problem=bool(failed))
        except Exception as e:
            _notify_from_worker(f'Sync failed: {e}', problem=True)


def _kick():
    _wake.set()


# ---------------------------------------------------------------------------
# Fusion side: tracked components, fingerprints, screenshots
# ---------------------------------------------------------------------------
def _design_project(design):
    """The AFFiNE project chosen for this design: {'id', 'name'} or None."""
    attr = design.attributes.itemByName(ATTR_GROUP, ATTR_PROJECT)
    if attr is None:
        return None
    try:
        p = json.loads(attr.value)
        return p if p.get('id') else None
    except ValueError:
        return None


def _r(x):
    return f'{x:.6g}'


def _fingerprint(comp):
    return _fingerprint_and_metrics(comp)[0]


def _fingerprint_and_metrics(comp):
    """(hash, metrics). The hash covers what makes a component's geometry:
    features, sketches, bodies, parameters and the placement of its direct
    sub-components. The metrics (body count, volume, size, feature count) are
    kept to judge how big the next change is: version or revision."""
    m = {'bodies': 0, 'volume': 0.0, 'features': comp.features.count, 'children': 0}
    lo, hi = [None] * 3, [None] * 3
    h = hashlib.sha1()
    def add(*parts): h.update(('|'.join(str(p) for p in parts) + '\n').encode('utf-8'))
    add('name', comp.name)
    add('features', comp.features.count)
    for i in range(comp.modelParameters.count):
        p = comp.modelParameters.item(i)
        add('param', p.name, _r(p.value))
    for i in range(comp.sketches.count):
        s = comp.sketches.item(i)
        add('sketch', s.name, s.sketchCurves.count, s.profiles.count, s.sketchDimensions.count)
    for i in range(comp.bRepBodies.count):
        b = comp.bRepBodies.item(i)
        if not b.isSolid and not b.faces.count:
            continue
        bb = b.boundingBox
        props = b.physicalProperties
        add('body', b.name, _r(props.volume), _r(props.area),
            _r(bb.minPoint.x), _r(bb.minPoint.y), _r(bb.minPoint.z),
            _r(bb.maxPoint.x), _r(bb.maxPoint.y), _r(bb.maxPoint.z))
        m['bodies'] += 1
        m['volume'] += props.volume
        for k, (a, z) in enumerate(((bb.minPoint.x, bb.maxPoint.x), (bb.minPoint.y, bb.maxPoint.y),
                                    (bb.minPoint.z, bb.maxPoint.z))):
            lo[k] = a if lo[k] is None else min(lo[k], a)
            hi[k] = z if hi[k] is None else max(hi[k], z)
    for i in range(comp.occurrences.count):
        o = comp.occurrences.item(i)
        add('child', o.name, *[_r(v) for v in o.transform2.asArray()])
        m['children'] += 1
    m['size'] = [round(hi[k] - lo[k], 6) if lo[k] is not None else 0.0 for k in range(3)]
    m['volume'] = round(m['volume'], 6)
    return h.hexdigest(), m


def _pct(old, new):
    if not old:
        return 0.0 if not new else 100.0
    return abs(new - old) / abs(old) * 100.0


def suggest_change(old, new, cfg):
    """('version' | 'revision', short reason) for a part whose geometry changed.
    old/new are metrics from _fingerprint_and_metrics; old None = never measured."""
    limit = float(cfg.get('revision_change_pct', 10))
    if not old:     # synced before this was measured: no basis, please check
        return 'version', 'not measured before, please check'
    if old.get('bodies') != new['bodies']:
        return 'revision', f'bodies {old.get("bodies")} -> {new["bodies"]}'
    if old.get('children') != new['children']:
        return 'revision', f'sub-components {old.get("children")} -> {new["children"]}'
    dv = _pct(old.get('volume', 0), new['volume'])
    ds = max((_pct(a, b) for a, b in zip(old.get('size') or [0, 0, 0], new['size'])), default=0)
    df = new['features'] - old.get('features', 0)
    sign = '+' if new['volume'] >= old.get('volume', 0) else '-'
    if dv > limit:
        return 'revision', f'volume {sign}{dv:.0f}%'
    if ds > limit:
        return 'revision', f'size changed {ds:.0f}%'
    bits = []
    if dv >= 0.05:
        bits.append(f'volume {sign}{dv:.1f}%')
    if ds >= 0.05:
        bits.append(f'size {ds:.1f}%')
    if df:
        bits.append(f'features {df:+d}')
    return 'version', ', '.join(bits) or 'small change'


def _first_occurrence(design, comp):
    if comp == design.rootComponent:
        return None
    occs = design.rootComponent.allOccurrencesByComponent(comp)
    return occs.item(0) if occs.count else None


# View direction (eye - target) and up vector, as (front, right, up) weights.
# Fusion's own named orientations disagree on "up" (Right comes back Y-up in a
# Z-up design, Back X-up), so only Front is taken from Fusion and the rest is
# derived from it, matching the ViewCube.
_VIEWS = {
    'iso':              ((1, 1, 1), (0, 0, 1)),
    'iso_top_left':     ((1, -1, 1), (0, 0, 1)),
    'iso_bottom_right': ((1, 1, -1), (0, 0, 1)),
    'iso_bottom_left':  ((1, -1, -1), (0, 0, 1)),
    'front':  ((1, 0, 0), (0, 0, 1)),
    'back':   ((-1, 0, 0), (0, 0, 1)),
    'right':  ((0, 1, 0), (0, 0, 1)),
    'left':   ((0, -1, 0), (0, 0, 1)),
    'top':    ((0, 0, 1), (-1, 0, 0)),
    'bottom': ((0, 0, -1), (1, 0, 0)),
}


def view_names(cfg):
    """The configured views that Fusion knows, in order (at least 'iso')."""
    names = [v for v in (cfg.get('image_views') or []) if v in _VIEWS]
    return names or ['iso']


def _vec(*xyz):
    v = adsk.core.Vector3D.create(*xyz)
    v.normalize()
    return v


def _axes(vp):
    """(front, right, up) unit vectors of this design, from Fusion's Front view.
    A new camera orientation only takes effect after a refresh."""
    c = vp.camera
    c.viewOrientation = adsk.core.ViewOrientations.FrontViewOrientation
    c.isSmoothTransition = False
    vp.camera = c
    vp.refresh()
    c = vp.camera
    front = c.target.vectorTo(c.eye)
    front.normalize()
    up = c.upVector.copy()
    up.normalize()
    right = up.crossProduct(front)
    return front, right, up


def _turn(vp, axes, name):
    """Point the viewport at a named view of `_VIEWS` and fit."""
    (d, u) = _VIEWS[name]
    comb = lambda w: _vec(*[sum(wi * a.asArray()[k] for wi, a in zip(w, axes)) for k in range(3)])
    direction, up = comb(d), comb(u)
    along = direction.copy()                  # make up perpendicular to the view
    along.scaleBy(up.dotProduct(direction))
    up.subtract(along)
    up.normalize()
    c = vp.camera
    eye = c.target.copy()
    step = direction.copy()
    step.scaleBy(max(c.target.distanceTo(c.eye), 1.0))
    eye.translateBy(step)
    c.eye = eye
    c.upVector = up
    c.isSmoothTransition = False
    vp.camera = c
    vp.refresh()
    vp.fit()
    vp.refresh()
    adsk.doEvents()


def _screenshot(design, comp, path, cfg):
    """Isolate the component and save one PNG with the configured views side
    by side (iso, front, top, right by default), then restore the view.
    Returns the list of views in the picture, or [] if nothing was saved."""
    vp = _app.activeViewport
    cam = vp.camera
    root = design.rootComponent
    occ = _first_occurrence(design, comp)
    prev = [o for o in root.allOccurrences if o.isIsolated]
    w, h = int(cfg.get('view_width') or 800), int(cfg.get('view_height') or 600)
    names = view_names(cfg)
    tiffs = []
    try:
        if occ is not None:
            occ.isIsolated = True
        axes = _axes(vp)
        for i, name in enumerate(names):
            _turn(vp, axes, name)
            t = f'{path}.{i}.tif'
            if vp.saveAsImageFile(t, w, h) and os.path.isfile(t):
                tiffs.append((name, t))
        if not tiffs:
            return []
        try:
            stitch.stitch([t for _, t in tiffs], path, gap=int(cfg.get('view_gap', 24)))
            return [n for n, _ in tiffs]
        except Exception as e:
            # Unexpected TIFF layout: fall back to the first view on its own.
            _say(f'Could not put the views side by side ({e}); using the {tiffs[0][0]} view only.')
            _turn(vp, axes, tiffs[0][0])
            return [tiffs[0][0]] if vp.saveAsImageFile(path, w, h) else []
    finally:
        for _, t in tiffs:
            try:
                os.remove(t)
            except OSError:
                pass
        if occ is not None:
            occ.isIsolated = False
        for o in prev:
            o.isIsolated = True
        vp.camera = cam


def _version_comment(doc):
    df = doc.dataFile
    for getter in (lambda: df.description,
                   lambda: df.latestVersion.description):
        try:
            text = (getter() or '').strip()
            if text:
                return text
        except Exception:
            pass
    return ''


class NoProjectError(Exception):
    """The design has no AFFiNE project yet; nothing of it may be synced."""
    def __init__(self, set_up):
        super().__init__('No AFFiNE project is chosen for this design. Open '
                         '"AFFiNE parts list" and choose a project first.')
        self.set_up = set_up


def _prefix_of(part_id, cfg):
    """The configured prefix a Part ID starts with ("MECH-001" -> "MECH-")."""
    return next((p for p in cfg['id_prefixes'] if part_id and part_id.upper().startswith(p.upper())), None)


def capture_job(doc, force=False, dry_run=False):
    """Build a sync job for `doc` on the UI thread. Returns (job or None, reason).
    Raises NoProjectError when the design has no AFFiNE project yet.
    dry_run=True changes nothing (no pictures, no queue, no state) and returns
    (plan, reason) with what a sync would send, for the Sync now estimate."""
    cfg = store.load_config()
    design = adsk.fusion.Design.cast(doc.products.itemByProductType('DesignProductType'))
    if design is None:
        return None, 'not a design'
    project = _design_project(design)
    if project is None:
        raise NoProjectError(parts_list.uses_affine(design))
    if doc.dataFile is None:
        return None, 'document is not saved to the cloud'
    included = parts_list.parts(design)
    if not included:
        return None, 'every component is removed in the AFFiNE parts list'

    df = doc.dataFile
    state = store.load_state()
    doc_state = state['documents'].get(df.id, {})
    version = df.versionNumber
    if cfg['skip_autosaves'] and not force and version <= doc_state.get('last_version', 0):
        return None, f'version {version} already logged (auto/recovery save)'
    if dry_run:
        plan = {'project': project.get('name', ''), 'new': 0, 'update': 0, 'untyped': []}
        for comp, _parent, _qty, list_type in included:
            known = state['components'].get(f'{df.id}|{comp.id}', {})
            if known.get('fingerprint') == _fingerprint(comp):
                continue
            pid = known.get('part_id') or syncer.split_part_id(comp.name, cfg['id_prefixes'])[0]
            if not (_prefix_of(pid, cfg) or list_type):
                plan['untyped'].append(comp.name)
            elif known.get('affine_doc_id'):
                plan['update'] += 1
            else:
                plan['new'] += 1
        changed = plan['new'] + plan['update']
        can = _app.activeDocument == doc
        plan['shots'] = min(changed, int(cfg.get('max_shots_per_save', 20))) if can else 0
        return plan, f'{changed} changed part(s)'

    can_shoot = _app.activeDocument == doc
    today = datetime.date.today().isoformat()
    job = {'id': uuid.uuid4().hex[:12], 'date': today, 'attempts': 0,
           'fusion_doc_id': df.id, 'fusion_doc_name': doc.name, 'version': version,
           'comment': _version_comment(doc),
           'project_id': project['id'], 'project_name': project.get('name', ''),
           'components': []}
    os.makedirs(store.SHOTS_DIR, exist_ok=True)
    max_shots = int(cfg.get('max_shots_per_save', 20))
    no_shot = 0
    untyped = []
    for comp, parent_comp, _qty, list_type in included:
        key = f'{df.id}|{comp.id}'
        known = state['components'].get(key, {})
        fp, metrics = _fingerprint_and_metrics(comp)
        if known.get('fingerprint') == fp:
            continue
        part_id, name = syncer.split_part_id(comp.name, cfg['id_prefixes'])
        # A Part ID it already has decides; otherwise its own or inherited type.
        prefix = _prefix_of(known.get('part_id') or part_id, cfg) or list_type
        if not prefix:
            # No type yet: not synced, and the change stays pending (no
            # fingerprint recorded) so it goes out once a type is chosen.
            untyped.append(comp.name)
            continue
        parent = parent_comp.name if parent_comp else ''
        image, views = None, []
        shots = sum(1 for c in job['components'] if c.get('image'))
        if can_shoot and shots >= max_shots:
            no_shot += 1
        elif can_shoot:
            path = os.path.join(store.SHOTS_DIR, f'{job["id"]}-{len(job["components"])}.png')
            try:
                t_shot = time.monotonic()
                views = _screenshot(design, comp, path, cfg)
                if views:
                    image = path
                    store.record_timing('shot', time.monotonic() - t_shot)
            except Exception as e:
                _say(f'Screenshot of {comp.name} failed: {e}')
        entry = {'key': key, 'component_name': comp.name, 'part_id': part_id, 'name': name,
                 'prefix': prefix,
                 'assembly': parent, 'image': image, 'views': views, 'done': []}
        if known.get('affine_doc_id'):      # existing page: version or revision?
            entry['kind'], entry['reason'] = suggest_change(known.get('metrics'), metrics, cfg)
            entry['last_rev'] = known.get('last_rev') or ''
        job['components'].append(entry)
        # Recorded now (the job is persisted in the queue), so the next save
        # doesn't log the same change twice while this one is still pending.
        store.update_component(key, fingerprint=fp, metrics=metrics)

    with store.lock:
        s = store.load_state()
        s['documents'].setdefault(df.id, {})['last_version'] = version
        store.save_state(s)
    if untyped:
        names = ', '.join(untyped[:5]) + (' ...' if len(untyped) > 5 else '')
        _say(f'{len(untyped)} changed part(s) have no type (MECH/ELEC/FW) and were not synced: '
             f'{names}. Choose it in the AFFiNE parts list.', show=True)
    if not job['components']:
        return None, (f'{len(untyped)} part(s) need a type first' if untyped else 'no part changed')
    if any('kind' in c for c in job['components']) and cfg.get('confirm_changes', True):
        job['awaiting_confirmation'] = True     # uploads after the Confirm changes dialog
    store.enqueue(job)
    if no_shot:
        _say(f'{no_shot} changed part(s) get no picture in this rev (max_shots_per_save is '
             f'{max_shots}); their next change brings one.', show=True)
    return job, f'{len(job["components"])} changed part(s) in version {version}'


# ---------------------------------------------------------------------------
# Events and commands
# ---------------------------------------------------------------------------
class SavedHandler(adsk.core.DocumentEventHandler):
    def __init__(self): super().__init__()
    def notify(self, args):
        try:
            if not store.load_config().get('sync_on_save', False):
                # Manual by default: a save changes nothing in AFFiNE; "Sync to
                # AFFiNE now" sends every change since the last sync.
                _refresh_palette()
                return
            try:
                job, reason = capture_job(args.document)
            except NoProjectError as e:
                # A design that was never set up for AFFiNE is simply not synced;
                # one that was (list or old tracking) but has no project gets the error.
                if e.set_up:
                    _say(f'{args.document.name} was not synced: {e}', show=True)
                    _ui.messageBox(f'"{args.document.name}" was saved but not synced to AFFiNE.\n\n{e}',
                                   'AffineSync: no project', adsk.core.MessageBoxButtonTypes.OKButtonType,
                                   adsk.core.MessageBoxIconTypes.CriticalIconType)
                job = None
            if job:
                _say(f'Saved: {reason}.')
            _confirm_or_kick()      # also retries anything queued earlier
            _refresh_palette()
        except Exception:
            _say('Save hook failed:\n' + traceback.format_exc(), show=True)


class SyncExecuteHandler(adsk.core.CommandEventHandler):
    def __init__(self): super().__init__()
    def notify(self, args):
        try:
            doc = _app.activeDocument
            try:
                if doc is not None and not _confirm_sync(doc):
                    return
                job, reason = capture_job(doc, force=True) if doc else (None, 'no document')
            except NoProjectError as e:
                store.log(f'sync refused for {doc.name}: no project')
                answer = _ui.messageBox(
                    f'"{doc.name}" can\'t be synced: {e}\n\nChoose a project now?',
                    'AffineSync: no project', adsk.core.MessageBoxButtonTypes.YesNoButtonType,
                    adsk.core.MessageBoxIconTypes.CriticalIconType)
                if answer == adsk.core.DialogResults.DialogYes:
                    _show_palette()
                return
            pending = len(store.load_queue())
            if not pending:
                _say(f'Nothing to sync: {reason}.', show=True)
                return
            _say(f'{pending} update(s) queued ({reason}).', show=True)
            _confirm_or_kick()
        except Exception:
            _ui.messageBox('AffineSync failed:\n' + traceback.format_exc())


def _duration(seconds):
    seconds = int(round(seconds))
    if seconds < 60:
        return 'under a minute'
    minutes = (seconds + 30) // 60
    if minutes < 60:
        return f'about {minutes} minute{"s" if minutes != 1 else ""}'
    return f'about {minutes // 60} h {minutes % 60:02d} min'


def _queued_parts():
    """Parts already queued and not finished: (new pages, updates)."""
    new = upd = 0
    for job in store.load_queue():
        for c in job.get('components', []):
            if 'register' in c.get('done', []):
                continue
            if c.get('affine_doc_id') or 'page' in c.get('done', []):
                upd += 1
            else:
                new += 1
    return new, upd


def _confirm_sync(doc):
    """Show what Sync now will send and how long it should take; True to go.
    Raises NoProjectError like capture_job."""
    if doc.isModified:
        answer = _ui.messageBox(
            f'"{doc.name}" has unsaved changes.\n\nAFFiNE gets the design as it is now, but '
            'the revision row names the last saved version. Save first to keep them matched.\n\n'
            'Sync anyway?', 'AffineSync: not saved', adsk.core.MessageBoxButtonTypes.YesNoButtonType,
            adsk.core.MessageBoxIconTypes.WarningIconType)
        if answer != adsk.core.DialogResults.DialogYes:
            return False
    plan, reason = capture_job(doc, force=True, dry_run=True)
    q_new, q_upd = _queued_parts()
    if not isinstance(plan, dict):              # not a design / not saved / nothing listed
        if not (q_new or q_upd):
            _ui.messageBox(f'Nothing to sync in "{doc.name}": {reason}.', 'AffineSync')
            return False
        plan = {'project': '', 'new': 0, 'update': 0, 'untyped': [], 'shots': 0}
    new, upd, shots = plan['new'] + q_new, plan['update'] + q_upd, plan['shots']
    untyped = plan['untyped']
    if not (new or upd):
        msg = f'Nothing to sync in "{doc.name}": no listed part changed since its last sync.'
        if untyped:
            msg += (f'\n\n{len(untyped)} changed part(s) have no type (MECH/ELEC/FW) yet and '
                    'are not synced; choose it in the AFFiNE parts list.')
        _ui.messageBox(msg, 'AffineSync')
        return False
    t = store.timing()
    busy = shots * t['shot']
    total = busy + t['start'] + new * t['new'] + upd * t['update']
    lines = [f'Sync "{doc.name}" to AFFiNE project "{plan["project"]}"?', '']
    lines.append(f'Parts to sync: {new + upd}  ({new} new page(s), {upd} update(s))')
    if q_new or q_upd:
        lines.append(f'   of which {q_new + q_upd} were already queued')
    if shots:
        lines.append(f'Pictures: {shots}  (Fusion is busy for {_duration(busy)} while they are taken)')
    if untyped:
        names = ', '.join(untyped[:3]) + (' ...' if len(untyped) > 3 else '')
        lines.append(f'Not synced, no type yet: {len(untyped)}  ({names})')
    lines += ['', f'Expected time: {_duration(total)}.',
              'After the pictures the upload runs in the background and you can keep '
              'working; the Text Commands panel says when it is done.']
    answer = _ui.messageBox('\n'.join(lines), 'AffineSync: Sync now',
                            adsk.core.MessageBoxButtonTypes.OKCancelButtonType,
                            adsk.core.MessageBoxIconTypes.QuestionIconType)
    return answer == adsk.core.DialogResults.DialogOK


# ---------------------------------------------------------------------------
# Confirm changes: version (A.1) or revision (B) per changed part
# ---------------------------------------------------------------------------
KIND_ITEMS = ('version', 'revision')


def _awaiting_job():
    return next((j for j in store.load_queue() if j.get('awaiting_confirmation')), None)


def _confirm_or_kick():
    """Ask about the first job waiting for confirmation; otherwise upload."""
    if _awaiting_job():
        cmd_def = _ui.commandDefinitions.itemById(CONFIRM_CMD_ID)
        if cmd_def:
            cmd_def.execute()
            return
    if any(not j.get('awaiting_confirmation') for j in store.load_queue()):
        _say('Syncing in the background...')
        _kick()


def _label(comp, kind):
    last = comp.get('last_rev') or ''
    nxt = syncer.bump_rev(last, kind) if last else ''
    word = 'Version' if kind == 'version' else 'Revision'
    return f'{word} {nxt}' if nxt else word


class ConfirmExecuteHandler(adsk.core.CommandEventHandler):
    def __init__(self, job_id): super().__init__(); self.job_id = job_id
    def notify(self, args):
        try:
            inputs = args.command.commandInputs
            with store.lock:
                q = store.load_queue()
                job = next((j for j in q if j['id'] == self.job_id), None)
                if job is None:
                    return
                for i, c in enumerate(job['components']):
                    dd = inputs.itemById(f'as_kind_{i}')
                    if dd and dd.selectedItem:
                        c['kind'] = KIND_ITEMS[dd.selectedItem.index]
                job.pop('awaiting_confirmation', None)
                store.save_queue(q)
            rev = sum(1 for c in job['components'] if c.get('kind') == 'revision')
            ver = sum(1 for c in job['components'] if c.get('kind') == 'version')
            _say(f'Confirmed: {rev} new revision(s), {ver} version(s). Syncing in the background...')
            _confirm_or_kick()          # the next waiting job, or upload
        except Exception:
            _ui.messageBox('AffineSync failed:\n' + traceback.format_exc())


class ConfirmDestroyHandler(adsk.core.CommandEventHandler):
    def __init__(self): super().__init__()
    def notify(self, args):
        if args.terminationReason != adsk.core.CommandTerminationReason.CompletedTerminationReason \
                and _awaiting_job():
            _say('Changes not confirmed: they stay queued. "Sync to AFFiNE now" asks again.',
                 show=True)


class ConfirmInputChangedHandler(adsk.core.InputChangedEventHandler):
    def __init__(self): super().__init__()
    def notify(self, args):
        if args.input.id != 'as_all':
            return
        inputs = args.inputs
        sel = args.input.selectedItem
        if not sel or sel.index == 0:
            return
        i = 0
        while True:
            dd = inputs.itemById(f'as_kind_{i}')
            if dd is None:
                break
            if dd.listItems.count:
                dd.listItems.item(sel.index - 1).isSelected = True
            i += 1


class ConfirmCreatedHandler(adsk.core.CommandCreatedEventHandler):
    def __init__(self): super().__init__()
    def notify(self, args):
        cmd = args.command
        job = _awaiting_job()
        if job is None:
            cmd.isAutoExecute = True
            return
        cmd.okButtonText = 'Sync'
        cmd.cancelButtonText = 'Later'
        cmd.setDialogInitialSize(560, 520)
        inputs = cmd.commandInputs
        changed = [c for c in job['components'] if 'kind' in c]
        new = len(job['components']) - len(changed)
        intro = (f'<b>{job.get("fusion_doc_name", "")}</b> version {job.get("version")}: '
                 f'{len(changed)} changed part(s)' + (f', {new} new page(s)' if new else '') + '.<br>'
                 'Version (A.1) = small adjustment, no new print or order. '
                 'Revision (B) = real change. The suggestion comes from how much '
                 'the geometry changed; change any you disagree with.')
        inputs.addTextBoxCommandInput('as_intro', '', intro, 4, True).isFullWidth = True
        all_dd = inputs.addDropDownCommandInput('as_all', 'Set all to',
                                                adsk.core.DropDownStyles.TextListDropDownStyle)
        for t in ('(as suggested)', 'Version', 'Revision'):
            all_dd.listItems.add(t, t == '(as suggested)', '')
        table = inputs.addTableCommandInput('as_table', 'Parts', 3, '3:3:2')
        table.maximumVisibleRows = 14
        table.minimumVisibleRows = min(max(len(changed), 1), 14)
        ti = table.commandInputs
        row = 0
        for i, c in enumerate(job['components']):
            if 'kind' not in c:
                continue
            name = c.get('part_id') and f'{c["part_id"]} {c["name"]}' or c['component_name']
            if c.get('last_rev'):
                name += f' (now {c["last_rev"]})'
            table.addCommandInput(ti.addTextBoxCommandInput(f'as_name_{i}', '', name, 1, True), row, 0)
            table.addCommandInput(ti.addTextBoxCommandInput(f'as_why_{i}', '', c.get('reason', ''), 1, True),
                                  row, 1)
            dd = ti.addDropDownCommandInput(f'as_kind_{i}', '', adsk.core.DropDownStyles.TextListDropDownStyle)
            for k in KIND_ITEMS:
                dd.listItems.add(_label(c, k), c.get('kind') == k, '')
            table.addCommandInput(dd, row, 2)
            row += 1
        for h in (ConfirmExecuteHandler(job['id']), ConfirmDestroyHandler(), ConfirmInputChangedHandler()):
            (cmd.execute if isinstance(h, ConfirmExecuteHandler) else
             cmd.destroy if isinstance(h, ConfirmDestroyHandler) else cmd.inputChanged).add(h)
            _handlers.append(h)


class SyncCreatedHandler(adsk.core.CommandCreatedEventHandler):
    def __init__(self): super().__init__()
    def notify(self, args):
        cmd = args.command
        cmd.isAutoExecute = True      # no dialog
        h = SyncExecuteHandler()
        cmd.execute.add(h)
        _handlers.append(h)


# ---------------------------------------------------------------------------
# AFFiNE parts list (HTML palette, like Fusion's Bill of Materials)
# ---------------------------------------------------------------------------
def _active_design():
    doc = _app.activeDocument
    if doc is None:
        return None, None
    try:
        design = adsk.fusion.Design.cast(doc.products.itemByProductType('DesignProductType'))
    except Exception:
        design = None
    if design is None or _app.activeProduct is None or \
            _app.activeProduct.objectType != adsk.fusion.Design.classType():
        return doc, None
    return doc, design


def _set_design_project(design, project):
    old = design.attributes.itemByName(ATTR_GROUP, ATTR_PROJECT)
    if old:
        old.deleteMe()
    design.attributes.add(ATTR_GROUP, ATTR_PROJECT,
                          json.dumps({'id': project['id'], 'name': project['name']}))
    parts_list.migrate(design)
    df = _app.activeDocument.dataFile
    moved = store.retarget_jobs(df.id, project) if df else 0
    if moved:
        _say(f'{moved} queued update(s) of this design now go to project "{project["name"]}".')


def _list_data(notice='', warn=False):
    """Everything the palette shows, as JSON-ready data."""
    cfg = store.load_config()
    doc, design = _active_design()
    projects = store.load_projects()
    out = {'ok': True, 'notice': notice, 'warn': warn, 'design': design is not None,
           'doc': doc.name if doc else '', 'prefixes': cfg['id_prefixes'],
           'projects': projects, 'rows': [], 'counts': {'parts': 0, 'left_out': 0, 'untyped': 0}}
    if design is None:
        return out
    proj = _design_project(design)
    if proj and not any(p['id'] == proj['id'] for p in projects):
        out['projects'] = projects + [{'id': proj['id'],
                                       'name': proj.get('name', '?') + ' (not found in AFFiNE)'}]
    out['project'] = proj
    out['skip_empty'] = parts_list.skip_empty(design)
    if not notice:
        if proj is None:
            out['notice'] = ('Choose the AFFiNE project of this design. Nothing is synced '
                             'until a project is chosen.')
        elif parts_list.is_legacy(design):
            out['notice'] = ('This design was set up with the old "Track components" dialog. '
                             'The list shows that choice; your first change here converts it.')

    df = doc.dataFile
    known = store.load_state()['components']
    rows = parts_list.rows(design)
    for i, r in enumerate(rows):
        comp = r['comp']
        st = known.get(f'{df.id}|{comp.id}', {}) if df else {}
        pid = st.get('part_id') or syncer.split_part_id(comp.name, cfg['id_prefixes'])[0]
        nxt = rows[i + 1] if i + 1 < len(rows) else None
        mode = parts_list._get(comp, parts_list.A_LIST)
        # No Part Number / Description: in a large design Fusion needs about
        # 0.5 s per read (FieldSense: 5 minutes for the list), on the UI thread.
        out['rows'].append({
            'id': r['id'], 'depth': r['depth'], 'name': comp.name, 'qty': r['qty'],
            'state': r['state'], 'part_id': pid or '', 'rev': st.get('last_rev', ''),
            'has_children': bool(nxt and nxt['depth'] > r['depth']),
            'has_any_children': comp.occurrences.count > 0,
            'is_assembly': comp.occurrences.count > 0,
            'global': {parts_list.REMOVE: 'remove_all', parts_list.HIDE: 'hide_children'}.get(mode, 'none'),
            # Type: fixed once the part has a Part ID (from AFFiNE or its name);
            # otherwise its own, or the one inherited from above.
            'type': _prefix_of(pid, cfg) or r['own_type'] or '',
            'inherited': r['inherited'] or '',
            'type_fixed': bool(pid),
        })
    listed = [r for r in out['rows'] if r['state'] in ('synced', 'hidden_children')
              and not r['type'] and not r['inherited']]
    out['counts'] = {'parts': len(parts_list.parts(design, rows)),
                     'left_out': sum(r['state'] in ('removed_here', 'removed_all') for r in rows),
                     'no_body': sum(r['state'] == 'no_body' for r in rows),
                     'untyped': len({r['name'] for r in listed})}
    return out


def _palette_action(action, data):
    doc, design = _active_design()
    if action == 'get':
        return _list_data()
    if action == 'refresh_projects':
        projects, err = syncer.fetch_projects(store.load_config())
        return _list_data(err or f'{len(projects)} project(s) found in AFFiNE.', warn=bool(err))
    if design is None:
        return _list_data('Open a design first.', warn=True)
    if action == 'select':
        r = parts_list.find_row(design, data.get('row'))
        if r and r['depth']:
            occs = design.rootComponent.allOccurrencesByComponent(r['comp'])
            if occs.count:
                _ui.activeSelections.clear()
                _ui.activeSelections.add(occs.item(0))
        return {'ok': True}
    if action == 'override':
        err = parts_list.apply(design, data.get('row'), data.get('op'))
        return _list_data(err, warn=bool(err))
    if action in ('set_type', 'type_below'):
        prefix = data.get('prefix') or None
        if prefix and prefix not in store.load_config()['id_prefixes']:
            return _list_data(f'Unknown type {prefix}.', warn=True)
        n, err = parts_list.set_type(design, data.get('row'), prefix, below=action == 'type_below')
        note = err or (f'Type {prefix.rstrip("-")} set for {n} part(s).' if action == 'type_below' else '')
        return _list_data(note, warn=bool(err))
    if action == 'set_skip_empty':
        parts_list.set_skip_empty(design, bool(data.get('on')))
        return _list_data()
    if action == 'set_project':
        p = next((p for p in store.load_projects() if p['id'] == data.get('id')), None)
        if p is None:
            return _list_data('That project is no longer in the list. Refresh the projects.', warn=True)
        _set_design_project(design, p)
        return _list_data(f'This design now syncs to project "{p["name"]}".')
    if action == 'sync':
        _ui.commandDefinitions.itemById(SYNC_CMD_ID).execute()
        return _list_data('Sync started; see the Text Commands panel for the result.')
    return {'ok': False, 'error': f'Unknown action {action}'}


class PaletteHTMLHandler(adsk.core.HTMLEventHandler):
    def __init__(self): super().__init__()
    def notify(self, args):
        try:
            html = adsk.core.HTMLEventArgs.cast(args)
            if html.action not in ('get', 'refresh_projects', 'select', 'override', 'set_type',
                                   'type_below', 'set_project', 'set_skip_empty', 'sync'):
                return                      # Fusion's own messages
            data = json.loads(html.data or '{}') if html.data else {}
            html.returnData = json.dumps(_palette_action(html.action, data))
        except Exception:
            store.log('parts list failed:\n' + traceback.format_exc())
            args.returnData = json.dumps({'ok': False, 'error': traceback.format_exc(limit=3)})


def _refresh_palette():
    try:
        pal = _ui.palettes.itemById(PALETTE_ID)
        if pal and pal.isVisible:
            pal.sendInfoToHTML('refresh', '')
    except Exception:
        pass


def _show_palette():
    pal = _ui.palettes.itemById(PALETTE_ID)
    if pal is None:
        # Fusion doesn't load a plain path with spaces ("Untested Prototypes");
        # a file:/// URL works.
        url = 'file:///' + urllib.request.pathname2url(
            os.path.join(_here, 'resources', 'partslist.html')).lstrip('/')
        pal = _ui.palettes.add(PALETTE_ID, 'AFFiNE parts list', url, True, True, True, PALETTE_W, PALETTE_H)
        pal.dockingState = adsk.core.PaletteDockingStates.PaletteDockStateFloating
        try:                            # Fusion may restore an older, wider size
            pal.width, pal.height = PALETTE_W, PALETTE_H
        except Exception:
            pass
        h = PaletteHTMLHandler()
        pal.incomingFromHTML.add(h)
        _handlers.append(h)
    else:
        pal.isVisible = True
        _refresh_palette()


class PartsListCreatedHandler(adsk.core.CommandCreatedEventHandler):
    def __init__(self): super().__init__()
    def notify(self, args):
        try:
            args.command.isAutoExecute = True       # no dialog; the palette is the UI
            _show_palette()
        except Exception:
            _ui.messageBox('AffineSync failed:\n' + traceback.format_exc())


# ---------------------------------------------------------------------------
# Part Number = Part ID, written after each sync
# ---------------------------------------------------------------------------
_pn_pending = []                 # [(document, component, part id, state key)]
_pn_result = {'set': 0, 'failed': 0, 'docs': set()}


def _queue_part_numbers():
    """Find synced parts of open designs whose Fusion Part Number hasn't been
    set to their Part ID yet. Only the add-in's own record is checked: reading
    Part Number takes about 0.5 s per component in a large design."""
    comps = store.load_state()['components']
    queued = {(d.dataFile.id if d.dataFile else '', c.id) for d, c, _, _ in _pn_pending}
    for i in range(_app.documents.count):
        doc = _app.documents.item(i)
        df = doc.dataFile
        if df is None:
            continue
        try:
            design = adsk.fusion.Design.cast(doc.products.itemByProductType('DesignProductType'))
        except Exception:
            design = None
        if design is None:
            continue
        head = df.id + '|'
        wanted = {k[len(head):]: (v['part_id'], k) for k, v in comps.items()
                  if k.startswith(head) and v.get('part_id')
                  and v.get('pn_written') != v['part_id'] and v.get('pn_failed') != v['part_id']}
        if not wanted:
            continue
        for comp in design.allComponents:
            if comp.id in wanted and (df.id, comp.id) not in queued:
                _pn_pending.append((doc, comp, wanted[comp.id][0], wanted[comp.id][1]))
    if _pn_pending:
        _fire_pn()


def _fire_pn():
    try:
        _app.fireCustomEvent(PN_EVENT_ID, '')
    except Exception:
        pass


class PartNumberHandler(adsk.core.CustomEventHandler):
    """Writes a few Part Numbers per tick so Fusion stays usable."""
    def __init__(self): super().__init__()
    def notify(self, args):
        try:
            for _ in range(PN_PER_TICK):
                if not _pn_pending:
                    break
                doc, comp, pid, key = _pn_pending.pop(0)
                if not comp.isValid:
                    continue
                try:
                    if comp.partNumber != pid:
                        comp.partNumber = pid
                    store.update_component(key, pn_written=pid)
                    _pn_result['set'] += 1
                    _pn_result['docs'].add(doc.name)
                except Exception:
                    # Linked components can't be changed from the assembly.
                    store.update_component(key, pn_failed=pid)
                    _pn_result['failed'] += 1
            if _pn_pending:
                threading.Timer(0.25, _fire_pn).start()
                return
            if _pn_result['set'] or _pn_result['failed']:
                msg = ''
                if _pn_result['set']:
                    msg = (f'Part Number set to the Part ID for {_pn_result["set"]} part(s) in '
                           f'{", ".join(sorted(_pn_result["docs"]))}. Save the design to keep them.')
                if _pn_result['failed']:
                    msg += (f' {_pn_result["failed"]} linked part(s) were left as they are; '
                            'set their Part Number in their own file.')
                _say(msg.strip(), show=True)
            _pn_result.update(set=0, failed=0, docs=set())
        except Exception:
            _say('Setting Part Numbers failed:\n' + traceback.format_exc(), show=True)


class DocActivatedHandler(adsk.core.DocumentEventHandler):
    def __init__(self): super().__init__()
    def notify(self, args):
        _refresh_palette()


def _login_worker(url, email, password, stay):
    """Runs affine-mcp login off the UI thread and reports back."""
    try:
        cfg = store.load_config()
        problems = store.resolve_server_paths(cfg)
        if problems:
            _notify_from_worker('#Login not possible:\n\n' + '\n'.join(problems))
            return
        ok, details = login.login(cfg, url, email, password, cfg['workspace_id'], stay)
        password = None                 # noqa: F841
        if ok:
            cfg['affine_email'] = email
            store.save_config(cfg)
            _notify_from_worker('#Logged in to AFFiNE.\n\n' + details)
        else:
            _notify_from_worker('#Login failed.\n\n' + details)
    except Exception as e:
        _notify_from_worker(f'#Login failed: {e}')


class LoginExecuteHandler(adsk.core.CommandEventHandler):
    def __init__(self): super().__init__()
    def notify(self, args):
        try:
            inputs = args.command.commandInputs
            url = inputs.itemById(ID_URL).value.strip()
            email = inputs.itemById(ID_EMAIL).value.strip()
            password = inputs.itemById(ID_PASS).value
            stay = inputs.itemById(ID_STAY).value
            inputs.itemById(ID_PASS).value = ''
            if not (url.startswith('https://') and email and password):
                _ui.messageBox('Enter the AFFiNE URL (https://...), your email and your password.')
                return
            _say('Logging in to AFFiNE...', show=True)
            threading.Thread(target=_login_worker, args=(url, email, password, stay),
                             name='AffineSyncLogin', daemon=True).start()
            password = None             # noqa: F841
        except Exception:
            _ui.messageBox('AffineSync login failed:\n' + traceback.format_exc())


class LoginCreatedHandler(adsk.core.CommandCreatedEventHandler):
    def __init__(self): super().__init__()
    def notify(self, args):
        try:
            cfg = store.load_config()
            cmd = args.command
            cmd.okButtonText = 'Log in'
            inputs = cmd.commandInputs
            url = inputs.addStringValueInput(ID_URL, 'AFFiNE URL', '')
            url.tooltip = 'Your AFFiNE server, e.g. https://affine.example.com'
            inputs.addStringValueInput(ID_EMAIL, 'Email', cfg.get('affine_email', ''))
            pw = inputs.addStringValueInput(ID_PASS, 'Password', '')
            pw.isPassword = True
            inputs.addBoolValueInput(ID_STAY, 'Stay signed in', True, '', True)
            state = 'Currently logged in.' if login.is_logged_in() else 'Not logged in yet.'
            inputs.addTextBoxCommandInput(
                'as_login_help', '',
                f'{state} The password goes straight to affine-mcp and is never stored by '
                'this add-in. "Stay signed in" lets affine-mcp keep it in its own config '
                '(~/.config/affine-mcp/config) so the session renews by itself; without it '
                'only a session cookie is kept and you log in again when it expires.', 5, True)
            h = LoginExecuteHandler()
            cmd.execute.add(h)
            _handlers.append(h)
        except Exception:
            _ui.messageBox('AffineSync failed:\n' + traceback.format_exc())


# ---------------------------------------------------------------------------
# Lifecycle
# ---------------------------------------------------------------------------
def _button(defs, cid, name, desc, res, handler):
    old = defs.itemById(cid)
    if old:
        old.deleteMe()
    d = defs.addButtonDefinition(cid, name, desc, res)
    d.commandCreated.add(handler)
    _handlers.append(handler)
    return d


def run(context):
    global _app, _ui, _worker
    try:
        _app = adsk.core.Application.get()
        _ui = _app.userInterface
        cfg = store.load_config()
        problems = store.resolve_server_paths(cfg)
        missing = [k for k in ('workspace_id', 'template_doc_id') if not cfg.get(k)]
        if missing:
            problems.append('config.json is missing: ' + ', '.join(missing))
        if problems:
            _ui.messageBox('AffineSync setup:\n\n' + '\n'.join(problems))

        defs = _ui.commandDefinitions
        res = os.path.join(_here, 'resources')
        log_in = _button(defs, LOGIN_CMD_ID, 'Log in to AFFiNE',
                         'Sign in to your AFFiNE server (email and password).',
                         res, LoginCreatedHandler())
        parts = _button(defs, PARTS_CMD_ID, 'AFFiNE parts list',
                        'Choose the AFFiNE project of this design and which components sync, '
                        'like the Bill of Materials: remove rows or hide children.',
                        res, PartsListCreatedHandler())
        _button(defs, CONFIRM_CMD_ID, 'Confirm changes for AFFiNE',
                'Choose version (small adjustment) or revision (real change) per changed part.',
                res, ConfirmCreatedHandler())
        sync = _button(defs, SYNC_CMD_ID, 'Sync to AFFiNE now',
                       'Log changed tracked components of this design to AFFiNE and retry queued updates.',
                       res, SyncCreatedHandler())
        panel = _ui.allToolbarPanels.itemById(PANEL_ID)
        if panel:
            old = panel.controls.itemById(OLD_TRACK_CMD_ID)
            if old:
                old.deleteMe()
            for d in (parts, sync, log_in):
                if not panel.controls.itemById(d.id):
                    panel.controls.addCommand(d)

        try:
            _app.unregisterCustomEvent(EVENT_ID)
        except Exception:
            pass
        evt = _app.registerCustomEvent(EVENT_ID)
        nh = NotifyHandler()
        evt.add(nh)
        _handlers.append(nh)
        try:
            _app.unregisterCustomEvent(PN_EVENT_ID)
        except Exception:
            pass
        pn_evt = _app.registerCustomEvent(PN_EVENT_ID)
        ph = PartNumberHandler()
        pn_evt.add(ph)
        _handlers.append(ph)

        sh = SavedHandler()
        _app.documentSaved.add(sh)
        _handlers.append(sh)
        ah = DocActivatedHandler()
        _app.documentActivated.add(ah)
        _handlers.append(ah)

        _stopping.clear()
        _worker = threading.Thread(target=_worker_loop, name='AffineSync', daemon=True)
        _worker.start()
        if not problems and not login.is_logged_in():
            # Not an error dialog: open the login screen once so setup can be finished.
            log_in.execute()
        elif store.load_queue():
            # Nothing uploads by itself: the user starts every sync.
            _say(f'{len(store.load_queue())} update(s) from an earlier session wait in the queue: '
                 'use "Sync to AFFiNE now" to send them.')
    except Exception:
        if _ui:
            _ui.messageBox('AffineSync run() failed:\n' + traceback.format_exc())


def stop(context):
    try:
        _stopping.set()
        _wake.set()
        if _worker is not None:
            _worker.join(timeout=5)
        mcp_client.kill_all()       # never leave a node process behind
        panel = _ui.allToolbarPanels.itemById(PANEL_ID)
        pal = _ui.palettes.itemById(PALETTE_ID)
        if pal:
            pal.deleteMe()
        for cid in (PARTS_CMD_ID, OLD_TRACK_CMD_ID, SYNC_CMD_ID, LOGIN_CMD_ID, CONFIRM_CMD_ID):
            if panel:
                c = panel.controls.itemById(cid)
                if c:
                    c.deleteMe()
            d = _ui.commandDefinitions.itemById(cid)
            if d:
                d.deleteMe()
        for h in _handlers:
            if isinstance(h, SavedHandler):
                _app.documentSaved.remove(h)
            elif isinstance(h, DocActivatedHandler):
                _app.documentActivated.remove(h)
        for eid in (EVENT_ID, PN_EVENT_ID):
            try:
                _app.unregisterCustomEvent(eid)
            except Exception:
                pass
        _pn_pending.clear()
        _handlers.clear()
    except Exception:
        pass
