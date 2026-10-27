"""
BodyWeight v1.0

Gives each selected body a specific weight. Fusion has no mass override, so the
add-in creates a custom physical material per body whose density equals
target mass / body volume, and assigns it. The result is checked against
Fusion's own mass and corrected if needed.

Button: Solid > Modify, right after Physical Material.
"""
import adsk.core, adsk.fusion, os, traceback

_app      = None
_ui       = None
_handlers = []

CMD_ID   = 'BodyWeight_Cmd'
CMD_NAME = 'Body Weight'
CMD_DESC = 'Give selected bodies a specific weight by assigning a custom physical material.'

PANEL_ID = 'SolidModifyPanel'
AFTER_ID = 'PhysicalMaterialCommand'

# unit label -> kilograms
UNITS = {'g': 0.001, 'kg': 1.0, 'lb': 0.45359237, 'oz': 0.028349523125}

ID_SEL, ID_WEIGHT, ID_UNIT = 'bw_sel', 'bw_weight', 'bw_unit'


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


def _apply(design, body, target_kg):
    vol = body.physicalProperties.volume            # cm^3
    if vol <= 0:
        raise ValueError('body has no volume')
    src = _source_material(body)
    if src is None:
        raise RuntimeError('no material with a density property to copy')

    base = f'Custom {target_kg * 1000:g} g ({body.name})'
    name, n = base, 1
    while design.materials.itemByName(name):
        n += 1
        name = f'{base} {n}'
    mat = design.materials.addByCopy(src, name)
    prop = _density_prop(mat)
    prop.value = target_kg / vol                    # kg/cm^3
    body.material = mat

    # Verify against Fusion's own mass and correct for any unit mismatch.
    mass = body.physicalProperties.mass
    if mass > 0 and abs(mass - target_kg) / target_kg > 1e-4:
        prop.value = prop.value * target_kg / mass
        body.material = mat
        mass = body.physicalProperties.mass
    return mass


# ---------------------------------------------------------------------------
# Command
# ---------------------------------------------------------------------------
class ExecuteHandler(adsk.core.CommandEventHandler):
    def __init__(self): super().__init__()
    def notify(self, args):
        try:
            inputs = args.command.commandInputs
            sel    = inputs.itemById(ID_SEL)
            unit   = inputs.itemById(ID_UNIT).selectedItem.name
            try:
                weight = float(inputs.itemById(ID_WEIGHT).value.replace(',', '.'))
            except ValueError:
                _ui.messageBox('Enter the weight as a number.')
                return
            if weight <= 0:
                _ui.messageBox('The weight must be greater than zero.')
                return
            target_kg = weight * UNITS[unit]

            design = adsk.fusion.Design.cast(_app.activeProduct)
            done, failed = [], []
            for i in range(sel.selectionCount):
                body = adsk.fusion.BRepBody.cast(sel.selection(i).entity)
                if body is None:
                    continue
                try:
                    mass = _apply(design, body, target_kg)
                    done.append(f'{body.name}: {mass / UNITS[unit]:.4g} {unit}')
                except Exception as e:
                    failed.append(f'{body.name}: {e}')

            msg = f'Weight set on {len(done)} body(ies):\n' + '\n'.join(done)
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
            sel = inputs.addSelectionInput(ID_SEL, 'Bodies', 'Select the bodies to weigh')
            sel.addSelectionFilter('Bodies')
            sel.setSelectionLimits(1, 0)
            inputs.addStringValueInput(ID_WEIGHT, 'Weight', '100')
            dd = inputs.addDropDownCommandInput(
                ID_UNIT, 'Unit', adsk.core.DropDownStyles.TextListDropDownStyle)
            for u in UNITS:
                dd.listItems.add(u, u == 'g')
            h = ExecuteHandler()
            cmd.execute.add(h)
            _handlers.append(h)
        except Exception:
            _ui.messageBox('Body Weight failed:\n' + traceback.format_exc())


# ---------------------------------------------------------------------------
# Lifecycle
# ---------------------------------------------------------------------------
def run(context):
    global _app, _ui
    try:
        _app = adsk.core.Application.get()
        _ui  = _app.userInterface
        defs = _ui.commandDefinitions
        old = defs.itemById(CMD_ID)
        if old: old.deleteMe()
        res = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'resources')
        d = defs.addButtonDefinition(CMD_ID, CMD_NAME, CMD_DESC, res)
        h = CreatedHandler()
        d.commandCreated.add(h)
        _handlers.append(h)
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
        d = _ui.commandDefinitions.itemById(CMD_ID)
        if d: d.deleteMe()
        _handlers.clear()
    except Exception:
        pass
