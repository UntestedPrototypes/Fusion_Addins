"""
BodyWeight v1.2

Gives each selected body or component a specific weight as a timeline feature.
For a component the weight is the total, shared over its bodies (and those of
its sub-components) by volume, i.e. one uniform density. Fusion has no
mass override, so the feature assigns the body a custom physical material whose
density equals target weight / body volume. Because it is a custom feature, it
recomputes whenever the model upstream of it changes, keeping the weight.
Edit the weight by editing the feature in the timeline.

Button: Solid > Modify, right after Physical Material.
"""
import adsk.core, adsk.fusion, os, traceback

_app      = None
_ui       = None
_handlers = []
_editing  = None            # custom feature being edited

CMD_ID      = 'BodyWeight_Cmd'
CMD_NAME    = 'Body Weight'
CMD_DESC    = 'Give selected bodies a specific weight (timeline feature that keeps the weight when the model changes).'
EDIT_CMD_ID = 'BodyWeight_Edit_Cmd'
FEATURE_ID  = 'BodyWeightFeature'

PANEL_ID = 'SolidModifyPanel'
AFTER_ID = 'PhysicalMaterialCommand'

# unit label -> kilograms
UNITS = {'g': 0.001, 'kg': 1.0, 'lb': 0.45359237, 'oz': 0.028349523125}

ID_SEL, ID_WEIGHT, ID_UNIT = 'bw_sel', 'bw_weight', 'bw_unit'
DEP_TARGET, PARAM_WEIGHT = 'target', 'weight'
DEP_LEGACY = 'body'          # v1.1 features


# ---------------------------------------------------------------------------
# Material
# ---------------------------------------------------------------------------
def _density_prop(mat):
    p = mat.materialProperties.itemById('structural_Density')
    if p:
        return p
    for p in mat.materialProperties:
        if 'density' in p.id.lower() and adsk.core.FloatProperty.cast(p):
            return p
    return None


def _source_material(body):
    """A material to copy from that has a density property."""
    cands = [body.material]
    for lib in _app.materialLibraries:
        m = lib.materials.itemByName('Steel')
        if m:
            cands.append(m)
            break
    for m in cands:
        if m and _density_prop(m):
            return m
    return None


def _fix_mass(body, prop, mat, target_kg):
    """Verify against Fusion's own mass and correct for any unit mismatch."""
    mass = body.physicalProperties.mass
    if mass > 0 and abs(mass - target_kg) / target_kg > 1e-4:
        prop.value = prop.value * target_kg / mass
        body.material = mat
        mass = body.physicalProperties.mass
    return mass


def _apply(design, body, target_kg):
    vol = body.physicalProperties.volume            # cm^3
    if vol <= 0:
        raise ValueError('body has no volume')
    name = f'Custom {target_kg * 1000:g} g ({body.name})'

    # Re-use this body's own custom material when it already has one.
    cur = body.material
    if cur and cur.name.startswith('Custom ') and design.materials.itemByName(cur.name):
        prop = _density_prop(cur)
        prop.value = target_kg / vol
        if cur.name != name and not design.materials.itemByName(name):
            cur.name = name
        body.material = cur
        return _fix_mass(body, prop, cur, target_kg)

    src = _source_material(body)
    if src is None:
        raise RuntimeError('no material with a density property to copy')
    base, n = name, 1
    while design.materials.itemByName(name):
        n += 1
        name = f'{base} {n}'
    mat = design.materials.addByCopy(src, name)
    prop = _density_prop(mat)
    prop.value = target_kg / vol                    # kg/cm^3
    body.material = mat
    return _fix_mass(body, prop, mat, target_kg)


def _bodies_of(occ):
    """All bodies of a component occurrence, including sub-components."""
    out = list(occ.bRepBodies)
    for child in occ.childOccurrences:
        out += _bodies_of(child)
    return out


def _apply_any(design, entity, target_kg):
    """Apply a weight to a body, or to a component occurrence as a whole.
    Returns the resulting total mass in kg."""
    occ = adsk.fusion.Occurrence.cast(entity)
    if occ is None:
        return _apply(design, entity, target_kg)
    bodies = [b for b in _bodies_of(occ) if b.physicalProperties.volume > 0]
    total = sum(b.physicalProperties.volume for b in bodies)
    if total <= 0:
        raise ValueError('component has no solid bodies')
    return sum(_apply(design, b, target_kg * b.physicalProperties.volume / total)
               for b in bodies)


# ---------------------------------------------------------------------------
# Custom feature
# ---------------------------------------------------------------------------
class ComputeHandler(adsk.fusion.CustomFeatureEventHandler):
    def __init__(self): super().__init__()
    def notify(self, args):
        try:
            feat   = args.customFeature
            design = adsk.fusion.Design.cast(_app.activeProduct)
            dep    = (feat.dependencies.itemById(DEP_TARGET)
                      or feat.dependencies.itemById(DEP_LEGACY))
            kg     = feat.parameters.itemById(PARAM_WEIGHT).value
            if dep is not None and dep.entity is not None:
                _apply_any(design, dep.entity, kg)
        except Exception:
            _ui.messageBox('Body Weight recompute failed:\n' + traceback.format_exc())


def _add_feature(design, entity, target_kg):
    occ = adsk.fusion.Occurrence.cast(entity)
    if occ is not None:
        ctx  = occ.assemblyContext
        comp = ctx.component if ctx else design.rootComponent
    else:
        entity = entity.nativeObject or entity
        comp   = entity.parentComponent
    inp = comp.features.customFeatures.createInput(_definition)
    inp.addDependency(DEP_TARGET, entity)
    inp.addCustomParameter(PARAM_WEIGHT, 'Weight',
                           adsk.core.ValueInput.createByReal(target_kg), 'kg', True)
    comp.features.customFeatures.add(inp)
    return _apply_any(design, entity, target_kg)


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------
def _read_weight(inputs):
    unit = inputs.itemById(ID_UNIT).selectedItem.name
    try:
        weight = float(inputs.itemById(ID_WEIGHT).value.replace(',', '.'))
    except ValueError:
        _ui.messageBox('Enter the weight as a number.')
        return None, unit
    if weight <= 0:
        _ui.messageBox('The weight must be greater than zero.')
        return None, unit
    return weight * UNITS[unit], unit


def _weight_inputs(inputs, text, unit):
    inputs.addStringValueInput(ID_WEIGHT, 'Weight', text)
    dd = inputs.addDropDownCommandInput(
        ID_UNIT, 'Unit', adsk.core.DropDownStyles.TextListDropDownStyle)
    for u in UNITS:
        dd.listItems.add(u, u == unit)


class ExecuteHandler(adsk.core.CommandEventHandler):
    def __init__(self): super().__init__()
    def notify(self, args):
        try:
            inputs = args.command.commandInputs
            target_kg, unit = _read_weight(inputs)
            if target_kg is None:
                return
            sel    = inputs.itemById(ID_SEL)
            design = adsk.fusion.Design.cast(_app.activeProduct)
            done, failed = [], []
            for i in range(sel.selectionCount):
                ent = sel.selection(i).entity
                name = getattr(ent, 'name', 'item')
                try:
                    mass = _add_feature(design, ent, target_kg)
                    done.append(f'{name}: {mass / UNITS[unit]:.4g} {unit}')
                except Exception as e:
                    failed.append(f'{name}: {e}')

            msg = f'Weight set on {len(done)} item(s):\n' + '\n'.join(done)
            if failed:
                msg += '\n\nFailed:\n' + '\n'.join(failed)
            _ui.messageBox(msg)
        except Exception:
            _ui.messageBox('Body Weight failed:\n' + traceback.format_exc())


class CreatedHandler(adsk.core.CommandCreatedEventHandler):
    def __init__(self): super().__init__()
    def notify(self, args):
        try:
            cmd    = args.command
            inputs = cmd.commandInputs
            sel = inputs.addSelectionInput(ID_SEL, 'Bodies / Components',
                                       'Select bodies or components to weigh')
            sel.addSelectionFilter('Bodies')
            sel.addSelectionFilter('Occurrences')
            sel.setSelectionLimits(1, 0)
            _weight_inputs(inputs, '100', 'g')
            h = ExecuteHandler()
            cmd.execute.add(h)
            _handlers.append(h)
        except Exception:
            _ui.messageBox('Body Weight failed:\n' + traceback.format_exc())


class EditExecuteHandler(adsk.core.CommandEventHandler):
    def __init__(self): super().__init__()
    def notify(self, args):
        try:
            target_kg, _ = _read_weight(args.command.commandInputs)
            if target_kg is None or _editing is None:
                return
            _editing.parameters.itemById(PARAM_WEIGHT).value = target_kg   # recomputes
        except Exception:
            _ui.messageBox('Body Weight edit failed:\n' + traceback.format_exc())


class EditCreatedHandler(adsk.core.CommandCreatedEventHandler):
    def __init__(self): super().__init__()
    def notify(self, args):
        global _editing
        try:
            _editing = adsk.fusion.CustomFeature.cast(_ui.activeSelections.item(0).entity)
            kg = _editing.parameters.itemById(PARAM_WEIGHT).value
            cmd = args.command
            _weight_inputs(cmd.commandInputs, f'{kg * 1000:g}', 'g')
            h = EditExecuteHandler()
            cmd.execute.add(h)
            _handlers.append(h)
        except Exception:
            _ui.messageBox('Body Weight edit failed:\n' + traceback.format_exc())


# ---------------------------------------------------------------------------
# Lifecycle
# ---------------------------------------------------------------------------
_definition = None


def _button(defs, cid, name, desc, res, handler):
    old = defs.itemById(cid)
    if old: old.deleteMe()
    d = defs.addButtonDefinition(cid, name, desc, res)
    d.commandCreated.add(handler)
    _handlers.append(handler)
    return d


def run(context):
    global _app, _ui, _definition
    try:
        _app = adsk.core.Application.get()
        _ui  = _app.userInterface
        defs = _ui.commandDefinitions
        res  = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'resources')

        # The edit command must exist before the definition can reference it.
        _button(defs, EDIT_CMD_ID, 'Edit Body Weight', CMD_DESC, res, EditCreatedHandler())

        _definition = adsk.fusion.CustomFeatureDefinition.create(FEATURE_ID, CMD_NAME, res)
        _definition.editCommandId = EDIT_CMD_ID
        ch = ComputeHandler()
        _definition.customFeatureCompute.add(ch)
        _handlers.append(ch)

        d = _button(defs, CMD_ID, CMD_NAME, CMD_DESC, res, CreatedHandler())
        panel = _ui.allToolbarPanels.itemById(PANEL_ID)
        if panel:
            panel.controls.addCommand(d, AFTER_ID, False)
    except Exception:
        if _ui: _ui.messageBox('run() failed:\n' + traceback.format_exc())


def stop(context):
    try:
        panel = _ui.allToolbarPanels.itemById(PANEL_ID)
        if panel:
            c = panel.controls.itemById(CMD_ID)
            if c: c.deleteMe()
        for cid in (CMD_ID, EDIT_CMD_ID):
            d = _ui.commandDefinitions.itemById(cid)
            if d: d.deleteMe()
        _handlers.clear()
    except Exception:
        pass
