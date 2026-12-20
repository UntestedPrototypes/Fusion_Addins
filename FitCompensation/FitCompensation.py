"""Fit Compensation - fits and print-direction aware offsets as one timeline feature.

All values are PER SIDE (a hole of 10 mm with 0.1 mm becomes 10.2 mm).
Offset = fit (gap you want) + compensation (error your printer makes).
"""
import json
import os
import traceback
import uuid

import adsk.core
import adsk.fusion

GROUP = 'FitCompensation'
HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULTS_FILE = os.path.join(HERE, 'defaults.json')

FITS = {
    'fc_fit_press': (0.02, 'Press fit, gap per side'),
    'fc_fit_slide': (0.10, 'Sliding fit, gap per side'),
    'fc_fit_loose': (0.20, 'Loose fit, gap per side'),
}
# Order = priority when tangent faces have to share one value.
COMPS = {
    'hole_h': (0.12, 'Horizontal hole'),
    'z_under': (0.15, 'Face pointing down (bridge / support)'),
    'hole_a': (0.10, 'Angled hole'),
    'slope': (0.08, 'Sloped or freeform face'),
    'hole_v': (0.08, 'Vertical hole'),
    'wall': (0.05, 'Vertical wall'),
    'shaft': (0.04, 'Round outside (shaft, pin)'),
    'z_top': (0.00, 'Face pointing up'),
}
# Full cut width of the laser. A laser-cut mating part has holes kerf/2 too big
# and outlines kerf/2 too small per side, so the printed part takes kerf/2 less.
LASER = {'fc_kerf': (0.15, 'Laser kerf (full cut width)')}
NO_FIT = 'none (true to size)'

app = None
ui = None
definition = None
handlers = []   # keeps event handlers alive
panel = None
cmd_ids = []


# ---------------------------------------------------------------- parameters

def design():
    des = adsk.fusion.Design.cast(app.activeProduct)
    if not des or des.designType != adsk.fusion.DesignTypes.ParametricDesignType:
        raise UserError('Fit Compensation needs a parametric design (with a timeline).')
    return des


class UserError(Exception):
    pass


def param_table():
    table = dict(FITS)
    table.update({'fc_' + k: v for k, v in COMPS.items()})
    table.update(LASER)
    if os.path.exists(DEFAULTS_FILE):
        with open(DEFAULTS_FILE, encoding='utf-8') as f:
            for name, mm in json.load(f).items():
                if name in table:
                    table[name] = (mm, table[name][1])
    return table


def ensure_params(des):
    for name, (mm, text) in param_table().items():
        if not des.userParameters.itemByName(name):
            des.userParameters.add(
                name, adsk.core.ValueInput.createByString(f'{mm:g} mm'), 'mm',
                f'Fit Compensation: {text}')


def fit_names(des):
    """Any user parameter called fc_fit_... is offered as a fit."""
    names = [p.name for p in des.userParameters if p.name.startswith('fc_fit_')]
    for name in FITS:
        if name not in names:
            names.append(name)
    return names


def param_cm(des, name):
    p = des.userParameters.itemByName(name)
    if p:
        return p.value
    return param_table()[name][0] / 10 if name in param_table() else 0


def expression(cls, s):
    """Offset expression for one face type. s = settings dict (fit, extra, kerf)."""
    parts = [s['fit']] if s['fit'] else []
    parts.append('fc_' + cls)
    if abs(s['extra']) > 1e-6:
        parts.append(f"({s['extra']:.4f} mm)")
    inner = ' + '.join(parts)
    if s.get('kerf'):
        inner += ' - fc_kerf / 2'
    return '-(' + inner + ')'


def total_cm(des, cls, s):
    total = (param_cm(des, s['fit']) if s['fit'] else 0) + param_cm(des, 'fc_' + cls)
    total += s['extra'] / 10
    if s.get('kerf'):
        total -= param_cm(des, 'fc_kerf') / 2
    return total


# ------------------------------------------------------------------ geometry

def native(entity):
    return getattr(entity, 'nativeObject', None) or entity


def face_normal(face):
    ok, n = face.evaluator.getNormalAtPoint(face.pointOnFace)
    if not ok:
        raise UserError('Could not read the direction of a face.')
    n.normalize()
    return n


def get_up(body):
    a = native(body).attributes.itemByName(GROUP, 'up')
    return adsk.core.Vector3D.create(*json.loads(a.value)) if a else None


def direction_text(v):
    """'+Z up' for an axis direction, else the rounded vector."""
    for i, axis in enumerate('XYZ'):
        if abs(v[i]) > 0.999:
            return ('+' if v[i] > 0 else '-') + axis + ' up'
    return '({:.2f}, {:.2f}, {:.2f}) up'.format(*v)


def direction_rows(des):
    """One line per body that has a print direction: 'Component / Body: +Z up'."""
    rows = []
    for a in des.findAttributes(GROUP, 'up'):
        body = a.parent
        if not body:
            continue
        comp = body.parentComponent
        name = body.name if comp == des.rootComponent else f'{comp.name} / {body.name}'
        rows.append(f'{name}: {direction_text(json.loads(a.value))}')
    return sorted(rows)


def classify(face, up):
    """Return a COMPS key, or None for the face lying on the bed."""
    g = face.geometry
    n = face_normal(face)
    if isinstance(g, (adsk.core.Cylinder, adsk.core.Cone)):
        axis = g.axis
        axis.normalize()
        radial = g.origin.vectorTo(face.pointOnFace)
        along = axis.copy()
        along.scaleBy(radial.dotProduct(axis))
        radial.subtract(along)
        if radial.dotProduct(n) > 0:
            return 'shaft'
        a = abs(axis.dotProduct(up))
        return 'hole_v' if a > 0.97 else 'hole_h' if a < 0.26 else 'hole_a'
    if isinstance(g, adsk.core.Plane):
        d = n.dotProduct(up)
        if d > 0.985:
            return 'z_top'
        if d < -0.985:
            height = lambda p: p.x * up.x + p.y * up.y + p.z * up.z
            here = height(face.pointOnFace)
            lowest = min((height(v.geometry) for v in face.body.vertices), default=here)
            return None if here <= lowest + 1e-4 else 'z_under'
        return 'wall' if abs(d) < 0.17 else 'slope'
    return 'slope'


def feature_faces(feature):
    if isinstance(feature, (adsk.fusion.ExtrudeFeature, adsk.fusion.HoleFeature)):
        faces = list(feature.sideFaces)
        if faces:
            return faces
    return list(feature.faces)


def is_inside_face(face):
    """True for faces of holes, slots, windows and pockets of any shape.

    A ray from the face along its normal (out of the material) hits the same body
    again when the face looks at other material; outside faces look at nothing.
    """
    face = native(face)
    n = face_normal(face)
    start = face.pointOnFace.copy()
    step = n.copy()
    step.scaleBy(1e-4)
    start.translateBy(step)
    hits = face.body.parentComponent.findBRepUsingRay(
        start, n, adsk.fusion.BRepEntityTypes.BRepFaceEntityType, -1.0, False, None)
    for h in hits:
        h = native(h)
        if h.body.entityToken == face.body.entityToken and h.tempId != face.tempId:
            return True
    return False


def tangent_chain(face):
    """All faces tangentially connected to face (not face itself), in its context."""
    start = native(face)
    occ = getattr(face, 'assemblyContext', None)
    key = lambda f: (f.body.entityToken, f.tempId)
    seen, todo, chain = {key(start)}, [start], []
    while todo:
        for t in todo.pop().tangentiallyConnectedFaces:
            t = native(t)
            if key(t) not in seen:
                seen.add(key(t))
                todo.append(t)
                chain.append(t.createForAssemblyContext(occ) if occ else t)
    return chain


def source_of(entity):
    e = native(entity)
    is_face = isinstance(e, adsk.fusion.BRepFace)
    return {'token': e.entityToken, 'kind': 'face' if is_face else 'feature',
            'name': 'face' if is_face else e.name}


def resolve(des, sources, holes_only):
    """Look the faces up again from the stored faces/features."""
    found, seen = [], set()
    for s in sources:
        for e in des.findEntityByToken(s['token']) or []:
            e = native(e)
            if isinstance(e, adsk.fusion.BRepFace):
                faces = [e]
            else:
                faces = [native(f) for f in feature_faces(e)]
                if holes_only:
                    faces = [f for f in faces if is_inside_face(f)]
            for f in faces:
                key = (f.body.entityToken, f.tempId)
                if key not in seen:
                    seen.add(key)
                    found.append(f)
    return found


def group_faces(faces):
    """{class: [faces]}; tangent faces share one class so the offset stays valid."""
    no_dir = sorted({f.body.name for f in faces if not get_up(f.body)})
    if no_dir:
        raise UserError('Set a print direction first for: ' + ', '.join(no_dir))
    items = [[f, classify(f, get_up(f.body))] for f in faces]
    items = [i for i in items if i[1]]
    index = {(f.body.entityToken, f.tempId): n for n, (f, _) in enumerate(items)}
    order = list(COMPS)
    links = []
    for n, (f, _) in enumerate(items):
        for t in f.tangentiallyConnectedFaces:
            m = index.get((native(t).body.entityToken, native(t).tempId))
            if m is not None and m != n:
                links.append((n, m))
    changed = True
    while changed:
        changed = False
        for a, b in links:
            best = min(items[a][1], items[b][1], key=order.index)
            if items[a][1] != best or items[b][1] != best:
                items[a][1] = items[b][1] = best
                changed = True
    groups = {}
    for cls in order:
        members = [f for f, c in items if c == cls]
        if members:
            groups[cls] = members
    return groups


# ------------------------------------------------------------------ features

class Fit:
    """One fit item in the timeline: its settings and its offset features."""

    def __init__(self, des, data, first):
        self.des = des
        self.data = data
        self.component = first.parentComponent
        self.members = []          # [(feature, class)]
        for a in des.findAttributes(GROUP, 'member'):
            fid, cls = a.value.split('|')
            if fid == data['id'] and a.parent:
                self.members.append((native(a.parent), cls))
        self.custom = None
        for cf in self.component.features.customFeatures:
            for f in cf.features:
                a = f.attributes.itemByName(GROUP, 'member')
                if a and a.value.split('|')[0] == data['id']:
                    self.custom = cf
        self.members.sort(key=lambda m: list(COMPS).index(m[1]))

    @property
    def suppressed(self):
        return self.custom.isSuppressed if self.custom else self.members[0][0].isSuppressed

    def suppress(self, state):
        if self.custom:
            self.custom.isSuppressed = state
        else:
            for f, _ in self.members:
                f.isSuppressed = state

    def save(self):
        for f, _ in self.members:
            if f.attributes.itemByName(GROUP, 'data'):
                f.attributes.add(GROUP, 'data', json.dumps(self.data))

    def set_expressions(self):
        for f, cls in self.members:
            f.distance.expression = expression(cls, self.data)

    def ungroup(self):
        if self.custom:
            return
        g = self.members[0][0].timelineObject.parentGroup
        if g:
            g.deleteMe(False)

    def delete(self):
        if self.custom:
            self.custom.deleteMe()
        else:
            for f, _ in reversed(self.members):
                f.deleteMe()

    def roll_before(self):
        if self.custom:
            self.custom.timelineObject.rollTo(True)
        else:
            objs = [f.timelineObject for f, _ in self.members]
            min(objs, key=lambda o: o.index).rollTo(True)


def all_fits(des):
    fits = []
    for a in des.findAttributes(GROUP, 'data'):
        if a.parent:
            fits.append(Fit(des, json.loads(a.value), native(a.parent)))
    return fits


def to_tokens(groups):
    return {c: [f.entityToken for f in faces] for c, faces in groups.items()}


def make(des, comp, tokens, data):
    """Create the offset features and wrap them as one timeline item.

    Takes tokens, because every offset can invalidate the other face objects.
    """
    offsets = comp.features.offsetFacesFeatures
    made = []
    for cls, toks in tokens.items():
        faces = []
        for t in toks:
            hit = des.findEntityByToken(t)
            if not hit:
                raise UserError('A face disappeared while offsetting. Try fewer faces at once.')
            faces.append(native(hit[0]))
        value = adsk.core.ValueInput.createByString(
            expression(cls, data))
        f = offsets.add(offsets.createInput(faces, value))
        f.attributes.add(GROUP, 'member', f"{data['id']}|{cls}")
        made.append(f)
    made[0].attributes.add(GROUP, 'data', json.dumps(data))

    label = 'Fit ' + (data['fit'] or 'size').replace('fc_fit_', '')
    if data.get('kerf'):
        label += ' laser'
    try:
        inp = comp.features.customFeatures.createInput(definition)
        inp.setStartAndEndFeatures(made[0], made[-1])
        comp.features.customFeatures.add(inp).name = unique_name(comp, label)
    except RuntimeError as e:
        app.log(f'Fit Compensation: custom feature not available ({e}), using a timeline group')
        g = des.timeline.timelineGroups.add(made[0].timelineObject.index,
                                            made[-1].timelineObject.index)
        g.name = label


def unique_name(comp, label):
    used = {cf.name for cf in comp.features.customFeatures}
    n = 1
    while f'{label} {n}' in used:
        n += 1
    return f'{label} {n}'


def usable(des, groups, data):
    """Fusion cannot offset by 0, so leave those faces as drawn."""
    return {c: f for c, f in groups.items()
            if abs(total_cm(des, c, data)) > 1e-5}


def create(des, entities, settings):
    ensure_params(des)
    sources = [source_of(e) for e in entities]
    used = {s['token'] for f in all_fits(des) for s in f.data['sources']}
    for s in sources:
        if s['token'] in used:
            raise UserError(f"{s['name']} already has a fit. Edit that one instead.")
    faces = resolve(des, sources, settings['holes_only'])
    comps = {}
    for f in faces:
        c = f.body.parentComponent
        comps.setdefault(c.id, (c, []))[1].append(f)
    # Resolve tokens per component up front: creating one can move the others.
    jobs = []
    for cid, (comp, members) in comps.items():
        data = dict(settings, id=uuid.uuid4().hex, component=cid, sources=sources)
        groups = usable(des, group_faces(members), data)
        if groups:
            data['signature'] = {c: len(f) for c, f in groups.items()}
            jobs.append((comp, to_tokens(groups), data))
    if not jobs:
        raise UserError('Nothing to offset: no usable faces, or the total offset is 0.')
    for comp, tokens, data in jobs:
        make(des, comp, tokens, data)


def refresh(des, fit):
    """Re-detect faces and directions. Rebuild only when the faces changed."""
    tl = des.timeline
    data = fit.data
    after = tl.count - tl.markerPosition
    was_suppressed = fit.suppressed
    rebuild = False
    fit.roll_before()
    try:
        faces = [f for f in resolve(des, data['sources'], data['holes_only'])
                 if f.body.parentComponent.id == data['component']]
        groups = usable(des, group_faces(faces), data)
        if not groups:
            raise UserError('A fit no longer finds any faces. Delete it or undo the change.')
        signature = {c: len(f) for c, f in groups.items()}
        if signature != data.get('signature'):
            rebuild = True
            fit.ungroup()
            fresh = dict(data, id=uuid.uuid4().hex, signature=signature)
            make(des, fit.component, to_tokens(groups), fresh)
    finally:
        tl.markerPosition = tl.count - after
    if rebuild:
        fit.delete()
        if was_suppressed:
            for f in all_fits(des):
                if f.data['id'] == fresh['id']:
                    f.suppress(True)
    else:
        fit.set_expressions()
        fit.save()


def refresh_all(des):
    ids = [f.data['id'] for f in all_fits(des)]
    for i in ids:                       # look up again: a rebuild replaces objects
        for f in all_fits(des):
            if f.data['id'] == i:
                refresh(des, f)
                break


def set_direction(des, faces, flip):
    ensure_params(des)
    for face in faces:
        f = native(face)
        n = face_normal(f)
        if not flip:
            n.scaleBy(-1)               # picked face lies on the bed
        f.body.attributes.add(GROUP, 'up', json.dumps([n.x, n.y, n.z]))
    refresh_all(des)


def toggle_all(des):
    fits = all_fits(des)
    if not fits:
        raise UserError('There are no fit features in this design yet.')
    turn_off = any(not f.suppressed for f in fits)
    for f in fits:
        f.suppress(turn_off)
    return not turn_off


def test_part():
    """New document with one component 'Fit Compensation test' holding two
    sub-components: the printed calibration part and a laser kerf plate.

    Printed part (mm; a bar X 0..84, Y 0..20, Z 0..20, printed lying flat), every
    measured size is 10 mm:
      X 8   vertical hole                         fc_hole_v
      X 22  horizontal hole                       fc_hole_h
      X 37  square window, peg on top             fc_wall, fc_z_under, fc_shaft
      X 54  diamond window, faces at 45 deg       fc_slope
      X 77  blind hole square to the 45 deg end   fc_hole_a
      block height 20                             fc_z_top
    Laser plate: 3 mm, 20 mm square hole and 20 mm round hole  fc_kerf
    """
    doc = app.documents.add(adsk.core.DocumentTypes.FusionDesignDocumentType)
    des = adsk.fusion.Design.cast(doc.products.itemByProductType('DesignProductType'))
    des.designType = adsk.fusion.DesignTypes.ParametricDesignType
    root = des.rootComponent
    ops = adsk.fusion.FeatureOperations

    def P(x, y, z):                       # mm in, cm for the API
        return adsk.core.Point3D.create(x / 10, y / 10, z / 10)

    def component(name, parent):
        occ = parent.occurrences.addNewComponent(adsk.core.Matrix3D.create())
        occ.component.name = name
        return occ.component

    def sketch(comp, plane, *draws, near=None):
        """Draw, then return the largest profile, or with near the profile whose
        centre is closest to that point (a sketch on a face also gets the face's
        projected edges, holes included, as profiles)."""
        sk = comp.sketches.add(plane)
        m = lambda x, y, z: sk.modelToSketchSpace(P(x, y, z))
        for draw in draws:
            draw(sk, m)
        if near is None:
            return max(sk.profiles, key=lambda pr: pr.areaProperties().area)
        target = m(*near)
        return min(sk.profiles, key=lambda pr: pr.areaProperties().centroid.distanceTo(target))

    def poly(*pts):
        def draw(sk, m):
            lines = sk.sketchCurves.sketchLines
            first = prev = lines.addByTwoPoints(m(*pts[0]), m(*pts[1]))
            for pt in pts[2:]:
                prev = lines.addByTwoPoints(prev.endSketchPoint, m(*pt))
            lines.addByTwoPoints(prev.endSketchPoint, first.startSketchPoint)
        return draw

    def rect(a, b):
        return lambda sk, m: sk.sketchCurves.sketchLines.addTwoPointRectangle(m(*a), m(*b))

    def circle(c, d):
        return lambda sk, m: sk.sketchCurves.sketchCircles.addByCenterRadius(m(*c), d / 20)

    def extrude(comp, profile, mm, op, name):
        f = comp.features.extrudeFeatures.addSimple(
            profile, adsk.core.ValueInput.createByString(f'{mm} mm'), op)
        f.name = name
        return f

    def planar_face(body, nx, nz, at):
        """The planar face with normal (nx, 0, nz) whose plane runs through point at."""
        want = adsk.core.Vector3D.create(nx, 0, nz)
        want.normalize()
        pt = P(*at)
        for f in body.faces:
            if isinstance(f.geometry, adsk.core.Plane) and face_normal(f).dotProduct(want) > 0.999:
                if abs(f.pointOnFace.vectorTo(pt).dotProduct(want)) < 1e-5:
                    return f
        raise RuntimeError(f'Test part: no face at {at}')

    group = component('Fit Compensation test', root)

    # Printed part
    comp = component('Fit Compensation test part', group)
    xy, xz = comp.xYConstructionPlane, comp.xZConstructionPlane
    cut = ops.CutFeatureOperation
    extrude(comp, sketch(comp, xz, poly((0, 0, 0), (84, 0, 0), (84, 0, 6), (70, 0, 20), (0, 0, 20))),
            20, ops.NewBodyFeatureOperation, 'Block')
    body = comp.bRepBodies.item(0)
    extrude(comp, sketch(comp, xy, circle((8, 10, 0), 10)), 20, cut, 'Vertical hole')
    extrude(comp, sketch(comp, xz, circle((22, 0, 10), 10)), 20, cut, 'Horizontal hole')
    extrude(comp, sketch(comp, xz, rect((32, 0, 5), (42, 0, 15))), 20, cut, 'Square window')
    r = 5 * 2 ** 0.5                      # 10 mm across the flats
    extrude(comp, sketch(comp, xz, poly((54 - r, 0, 10), (54, 0, 10 - r), (54 + r, 0, 10),
                                        (54, 0, 10 + r))), 20, cut, 'Diamond window')
    top = planar_face(body, 0, 1, (37, 10, 20))
    extrude(comp, sketch(comp, top, circle((37, 10, 20), 10), near=(37, 10, 20)), 10,
            ops.JoinFeatureOperation, 'Peg')
    end = planar_face(body, 1, 1, (77, 10, 13))
    extrude(comp, sketch(comp, end, circle((77, 10, 13), 10), near=(77, 10, 13)), -10, cut, 'Angled hole')
    body = comp.bRepBodies.item(0)
    body.name = 'Calibration bar'
    body.attributes.add(GROUP, 'up', json.dumps([0, 0, 1]))   # printed lying on its bottom

    # Laser plate, next to it
    laser = component('Kerf test (laser cut)', group)
    plate = sketch(laser, laser.xYConstructionPlane, rect((0, -40, 0), (60, -10, 0)),
                   rect((5, -35, 0), (25, -15, 0)), circle((42.5, -25, 0), 20))
    extrude(laser, plate, 3, ops.NewBodyFeatureOperation, 'Plate')
    laser.bRepBodies.item(0).name = 'Kerf plate'

    app.activeViewport.fit()
    return des


# ------------------------------------------------------------------ commands

def on(event, base, fn, failable=False):
    class Handler(base):
        def notify(self, args):
            try:
                fn(args)
            except Exception as e:
                text = str(e) if isinstance(e, UserError) else traceback.format_exc()
                if failable:
                    args.executeFailed = True
                    args.executeFailedMessage = text
                else:
                    ui.messageBox(text, 'Fit Compensation')
    h = Handler()
    event.add(h)
    handlers.append(h)


def add_command(cid, name, tip, created, in_panel=True, promote=False):
    old = ui.commandDefinitions.itemById(cid)
    if old:
        old.deleteMe()
    icon = os.path.join(HERE, 'resources', cid) if in_panel else ''
    cd = ui.commandDefinitions.addButtonDefinition(cid, name, tip, icon)
    on(cd.commandCreated, adsk.core.CommandCreatedEventHandler, created)
    cmd_ids.append(cid)
    if in_panel:
        c = panel.controls.addCommand(cd)
        c.isPromoted = promote


def on_execute(cmd, fn):
    on(cmd.execute, adsk.core.CommandEventHandler, fn, failable=True)


def instant(fn):
    def created(args):
        args.command.isAutoExecute = True
        on_execute(args.command, lambda _: fn())
    return created


DEFAULT_SETTINGS = {'fit': 'fc_fit_slide', 'extra': 0.0, 'holes_only': True,
                    'kerf': False, 'chain': False}


def last_settings(des):
    """Settings of the last fit added in this design, so the dialog starts there."""
    s = dict(DEFAULT_SETTINGS)
    a = des.attributes.itemByName(GROUP, 'last')
    if a:
        try:
            s.update(json.loads(a.value))
        except ValueError:
            pass
    return s


def save_last_settings(des, settings):
    des.attributes.add(GROUP, 'last', json.dumps(settings))


def settings_inputs(inputs, des, data):
    fit = inputs.addDropDownCommandInput(
        'fit', 'Fit', adsk.core.DropDownStyles.TextListDropDownStyle)
    names = fit_names(des)
    current = data['fit']
    if current and current not in names:   # parameter was deleted or renamed
        current = DEFAULT_SETTINGS['fit']
    for name in names:
        fit.listItems.add(name.replace('fc_fit_', ''), name == current)
    fit.listItems.add(NO_FIT, current == '')
    inputs.addValueInput('extra', 'Extra per side', 'mm',
                         adsk.core.ValueInput.createByReal(data['extra'] / 10))
    holes = inputs.addBoolValueInput('holes', 'Features: inside faces only', True, '',
                                     data['holes_only'])
    holes.tooltip = ('For picked features: only holes, slots, windows and pockets of any shape, '
                     'not the outside of the part. Picked faces are always used.')
    kerf = inputs.addBoolValueInput('kerf', 'Mates with a laser-cut part', True, '',
                                    data.get('kerf', False))
    kerf.tooltip = ('The laser part is drawn without kerf compensation: '
                    'takes fc_kerf / 2 per side off the offset')


def read_settings(inputs):
    item = inputs.itemById('fit').selectedItem.name
    return {'fit': '' if item == NO_FIT else 'fc_fit_' + item,
            'extra': inputs.itemById('extra').value * 10,
            'holes_only': inputs.itemById('holes').value,
            'kerf': inputs.itemById('kerf').value}


def fit_created(args):
    des = design()
    cmd = args.command
    inputs = cmd.commandInputs
    sel = inputs.addSelectionInput('sel', 'Features or faces',
                                   'Pick features in the timeline, or faces on the model')
    sel.addSelectionFilter('Features')
    sel.addSelectionFilter('SolidFaces')
    sel.setSelectionLimits(1, 0)
    last = last_settings(des)
    chain = inputs.addBoolValueInput('chain', 'Chain selection', True, '', last['chain'])
    chain.tooltip = 'Picking a face also picks the faces tangent to it'
    settings_inputs(inputs, des, last)
    info = inputs.addTextBoxCommandInput('info', 'Detected', 'Select something', 5, True)

    def entities():
        return [sel.selection(i).entity for i in range(sel.selectionCount)]

    def pre_select(args):
        """With chain selection on, highlight and pick the whole tangent chain."""
        if not chain.value:
            return
        face = adsk.fusion.BRepFace.cast(args.selection.entity)
        if not face:
            return
        picked = {native(e).entityToken for e in entities()}
        extra = adsk.core.ObjectCollection.create()
        for f in tangent_chain(face):
            if native(f).entityToken not in picked:   # adding a picked one unpicks it
                extra.add(f)
        if extra.count:
            args.additionalEntities = extra

    on(cmd.preSelect, adsk.core.SelectionEventHandler, pre_select)

    def changed(_):
        if not sel.selectionCount:
            info.text = 'Select something'
            return
        try:
            s = read_settings(inputs)
            groups = group_faces(resolve(des, [source_of(e) for e in entities()], s['holes_only']))
            info.text = '\n'.join(
                f'{len(f)}x {COMPS[c][1]}: {total_cm(des, c, s) * 10:.2f} mm per side'
                for c, f in groups.items()) or 'No usable faces in this selection'
        except UserError as e:
            info.text = str(e)

    on(cmd.inputChanged, adsk.core.InputChangedEventHandler, changed)
    def execute(_):
        s = read_settings(inputs)
        create(des, entities(), s)
        save_last_settings(des, dict(s, chain=chain.value))

    on_execute(cmd, execute)


def edit_created(args):
    des = design()
    picked = ui.activeSelections
    target = native(picked.item(0).entity) if picked.count else None
    fit = next((f for f in all_fits(des)
                if f.custom and target and f.custom.entityToken == target.entityToken), None)
    if not fit:
        raise UserError('Select one fit feature in the timeline to edit it.')
    inputs = args.command.commandInputs
    names = ', '.join(s['name'] for s in fit.data['sources'])
    inputs.addTextBoxCommandInput('src', 'Applies to', names, 2, True)
    settings_inputs(inputs, des, fit.data)
    fid = fit.data['id']

    def execute(_):
        f = next(x for x in all_fits(des) if x.data['id'] == fid)
        f.data.update(read_settings(inputs))
        refresh(des, f)
        save_last_settings(des, dict(last_settings(des), **read_settings(inputs)))

    on_execute(args.command, execute)


def direction_created(args):
    des = design()
    inputs = args.command.commandInputs
    sel = inputs.addSelectionInput('sel', 'Bed face', 'Pick the face that lies on the print bed')
    sel.addSelectionFilter('PlanarFaces')
    sel.setSelectionLimits(1, 0)
    inputs.addBoolValueInput('flip', 'Picked face is the top', True, '', False)
    inputs.addTextBoxCommandInput('t', '', 'Pick one face per body. Existing fits update.', 2, True)
    rows = direction_rows(des)
    inputs.addTextBoxCommandInput(
        'known', 'Already set', '\n'.join(rows) or 'No body has a direction yet',
        min(max(len(rows), 1), 10), True)
    on_execute(args.command, lambda _: set_direction(
        des, [sel.selection(i).entity for i in range(sel.selectionCount)],
        inputs.itemById('flip').value))


def values_created(args):
    des = design()
    inputs = args.command.commandInputs
    table = param_table()
    for name, (_, text) in table.items():
        inputs.addValueInput(name, text.replace(', gap per side', ''), 'mm',
                             adsk.core.ValueInput.createByReal(param_cm(des, name)))
    inputs.addBoolValueInput('default', 'Use for new designs too', True, '', True)

    def execute(_):
        ensure_params(des)
        for name in table:
            p = des.userParameters.itemByName(name)
            if abs(p.value - inputs.itemById(name).value) > 1e-7:
                p.expression = f'{inputs.itemById(name).value * 10:.4f} mm'
        refresh_all(des)
        if inputs.itemById('default').value:
            with open(DEFAULTS_FILE, 'w', encoding='utf-8') as f:
                json.dump({n: round(inputs.itemById(n).value * 10, 4) for n in table}, f, indent=2)

    on_execute(args.command, execute)


# ------------------------------------------------------------------- add-in

def run(context):
    global app, ui, definition, panel
    try:
        app = adsk.core.Application.get()
        ui = app.userInterface

        tab = ui.workspaces.itemById('FusionSolidEnvironment').toolbarTabs.itemById('SolidTab')
        panel = tab.toolbarPanels.itemById('FitCompPanel')
        if panel:
            panel.deleteMe()
        panel = tab.toolbarPanels.add('FitCompPanel', 'Fit Compensation')

        add_command('FitCompAdd', 'Add Fit',
                    'Offset holes and faces based on the print direction', fit_created, promote=True)
        add_command('FitCompDirection', 'Print Direction',
                    'Choose which face of each body lies on the bed', direction_created, promote=True)
        add_command('FitCompToggle', 'Fits On/Off',
                    'Suppress or enable every fit in this design',
                    instant(lambda: toggle_all(design())), promote=True)
        add_command('FitCompUpdate', 'Update Fits',
                    'Detect faces again after changing the model',
                    instant(lambda: refresh_all(design())))
        add_command('FitCompValues', 'Fit Values',
                    'Fits and compensation, per side', values_created)
        add_command('FitCompTest', 'Test Part',
                    'New document with a calibration part, every size is 10 mm',
                    instant(test_part))
        add_command('FitCompEdit', 'Edit Fit', '', edit_created, in_panel=False)

        # The edit command must exist before Fusion accepts it as editCommandId.
        definition = adsk.fusion.CustomFeatureDefinition.create(
            'UntestedPrototypes_FitCompensation', 'Fit Compensation',
            os.path.join(HERE, 'resources', 'FitCompAdd'))
        definition.editCommandId = 'FitCompEdit'
    except Exception:
        if ui:
            ui.messageBox(traceback.format_exc(), 'Fit Compensation')


def stop(context):
    try:
        if panel:
            for i in reversed(range(panel.controls.count)):
                panel.controls.item(i).deleteMe()
            panel.deleteMe()
        for cid in cmd_ids:
            cd = ui.commandDefinitions.itemById(cid)
            if cd:
                cd.deleteMe()
        handlers.clear()
        cmd_ids.clear()
    except Exception:
        if ui:
            ui.messageBox(traceback.format_exc(), 'Fit Compensation')
