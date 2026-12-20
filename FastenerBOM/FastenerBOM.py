"""
FastenerBOM v1.4

Goes through every component of the active design, finds the fasteners
(screws, nuts, washers, inserts, standoffs, pins, retaining rings, rivets) and
bearings, and lists them as a BOM: quantity per type and size, with the
assemblies they are used in. The list can be saved as CSV (opens in Excel).

Detection is a NAME CHECK only (Fusion has no fastener flag; shapes are not
looked at): the name, and the part number and description only when asked
(Fusion is slow to return those). The dialog says so and lists what is
checked under 'What is checked', see fastener_bom/classify.py. Where it is wrong, select the components
in the dialog and set what they are; these corrections are stored in the
design and apply to every component with the same name.

Clicking a row in the list selects its parts, which highlights them in the
viewport; Correct detection then applies to them.

Each instance is counted: a screw used in a sub-assembly that is placed twice
counts twice. A detected part is not searched further, so the balls of a
bearing are not counted as parts of their own.

Button: Utilities > Fastener BOM.
"""
import adsk.core, adsk.fusion
import csv, json, os, re, sys, traceback

_here = os.path.dirname(os.path.abspath(__file__))
if _here not in sys.path:
    sys.path.insert(0, _here)
from fastener_bom import classify as C   # noqa: E402

_app      = None
_ui       = None
_handlers = []
_state    = {}          # per dialog: overrides, rows, table generation

CMD_ID   = 'FastenerBOM_Cmd'
CMD_NAME = 'Fastener BOM'
CMD_DESC = ('List all fasteners and bearings used in the design (quantity per type and size) '
            'and save the list as CSV.')
PANEL_ID = 'UtilityPanel'

ATTR_GROUP, ATTR_OVERRIDES = 'FastenerBOM', 'overrides'
AUTO = 'Auto-detect'

ID_VISIBLE, ID_TABLE, ID_TOTAL = 'fb_visible', 'fb_table', 'fb_total'
ID_FIX, ID_SEL, ID_AS, ID_APPLY = 'fb_fix', 'fb_sel', 'fb_as', 'fb_apply'
ID_CSV = 'fb_csv'
ID_WARNING, ID_CHECKS, ID_DEEP = 'fb_warning', 'fb_checks', 'fb_deep'

WARNING = ('<b>⚠ Name check only.</b> Parts are found by their name (and, if ticked below, '
           'part number and description), not by their shape. Parts with names like "Body1" '
           'or "SOLID (4)" are missed: check the list, and add them under '
           '<b>Correct detection</b>.')


def _esc(s):
    return s.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')


def _checks_html():
    """The text rules of classify.py, for the 'What is checked' section."""
    lines = ['Searched in each component\'s <b>name</b> (not case-sensitive; "_" counts as a '
             'space). The <b>part number</b> and <b>description</b> are searched too when '
             '<b>Also search part numbers and descriptions</b> is ticked, and always for names '
             'that are a bare McMaster-Carr number (91290A115). '
             'Checked from top to bottom: the first match sets the type. '
             'Corrections saved with <b>Correct detection</b> come before all of these.', '']
    lines += [f'<b>{_esc(kind)}:</b> {_esc(words)}' for kind, words in C.CHECKS]
    lines += ['', 'The <b>head type</b> of a screw and <b>style</b> of a nut are read from the '
              'same text, by words (socket head, button, countersunk, nyloc...) and standard '
              'numbers (ISO 4762 = socket head, ISO 7380 = button, DIN 7991 = countersunk, '
              'DIN 985 = nyloc...). First match in this order:']
    lines += [f'<b>{_esc(kind)}:</b> {_esc(words)}' for kind, words in C.STYLE_CHECKS]
    lines += ['', '<b>Size</b> is read from the same text: bearing code, M-thread '
              '(M3x10), imperial thread (#4-40), dimensions (3x10) or a mm value (3 mm).',
              'Not checked: shape, size of the body, material, threads or holes.']
    return '<br>'.join(lines)

COLUMNS = ['Qty', 'Type', 'Head / style', 'Size', 'Description']   # the CSV adds part number, used in


# ---------------------------------------------------------------------------
# Corrections, stored on the design
# ---------------------------------------------------------------------------
def _key(comp):
    return C.clean_name(comp.name).lower()


def _load_overrides(design):
    a = design.attributes.itemByName(ATTR_GROUP, ATTR_OVERRIDES)
    try:
        return json.loads(a.value) if a else {}
    except ValueError:
        return {}


def _save_overrides(design, overrides):
    value = json.dumps(overrides, sort_keys=True)
    a = design.attributes.itemByName(ATTR_GROUP, ATTR_OVERRIDES)
    if a is None:
        if overrides:
            design.attributes.add(ATTR_GROUP, ATTR_OVERRIDES, value)
    elif not overrides:
        a.deleteMe()
    elif a.value != value:
        a.value = value


# ---------------------------------------------------------------------------
# Collecting
# ---------------------------------------------------------------------------
# Fusion takes ~0.4 s to return a component's partNumber, and as long again
# for its description (the name is instant), so they are read only when
# needed and kept for the session: (id, name) -> (part number, description).
_texts_cache = {}


def _cache_key(comp, name=None):
    # comp.id alone is not unique (library fasteners can share one).
    return comp.id, name if name is not None else comp.name


def _texts(comp, name=None):
    key = _cache_key(comp, name)
    t = _texts_cache.get(key)
    if t is None:
        t = _texts_cache[key] = (comp.partNumber, comp.description)
    return t


def _kind(comp, name, overrides, deep):
    """(type or None, part number, description); the last two are '' when
    they were not read."""
    ov = overrides.get(C.clean_name(name).lower())
    if ov is not None:
        return (None if ov == C.NONE else ov), '', ''
    kind = C.classify(name)
    if kind or not (deep or C.looks_like_part_number(name)
                    or (_texts_cache and _cache_key(comp, name) in _texts_cache)):
        return kind, '', ''
    pn, desc = _texts(comp, name)
    return C.classify(name, pn, desc), pn, desc


def _natural(s):
    return [float(t) if t.replace('.', '', 1).isdigit() else t.lower()
            for t in re.findall(r'\d+(?:\.\d+)?|\D+', s)]


def collect(design, overrides, visible_only, deep=False):
    """BOM rows, one per type and part, sorted by type and size.

    Classifies each component once by its name (part number and description
    only with `deep`, or for names that are bare part numbers), then asks
    Fusion for the instances of the fastener components only, so large
    assemblies are not walked occurrence by occurrence."""
    rows = {}
    root = design.rootComponent
    root_name = C.clean_name(root.name)

    found = []                                  # (component, name, kind, pn, desc)
    fastener_names = set()
    for comp in design.allComponents:
        if comp == root:
            continue
        name = comp.name
        kind, pn, desc = _kind(comp, name, overrides, deep)
        if kind:
            found.append((comp, name, kind, pn, desc))
            fastener_names.add(name)

    for comp, name, kind, pn, desc in found:
        occs = root.allOccurrencesByComponent(comp)
        for i in range(occs.count):
            occ = occs.item(i)
            # Not when it is part of another fastener (the balls of a bearing).
            path = occ.fullPathName.split('+')[:-1]
            if any(p.rsplit(':', 1)[0] in fastener_names for p in path):
                continue
            if visible_only and not occ.isVisible:
                continue
            parent = (C.clean_name(occ.assemblyContext.component.name)
                      if occ.assemblyContext else root_name)
            key = (kind, C.clean_name(name).lower())
            r = rows.get(key)
            if r is None:
                r = rows[key] = {
                    'qty': 0, 'type': kind, 'comp': comp, 'name': name,
                    'size': C.size_of(kind, name, pn, desc),
                    'style': C.style_of(kind, name, pn, desc),
                    'description': C.clean_name(name),
                    'used_in': {}, 'occs': [],
                }
            r['occs'].append(occ)
            r['qty'] += 1
            r['used_in'][parent] = r['used_in'].get(parent, 0) + 1

    order = {t: i for i, t in enumerate(C.TYPES)}
    return sorted(rows.values(), key=lambda r: (order.get(r['type'], 99), not r['style'], r['style'],
                                                _natural(r['size']), r['description'].lower()))


def _used_in_text(r):
    return ', '.join(f'{name} ({n})' if n > 1 else name
                     for name, n in sorted(r['used_in'].items()))


def write_csv(path, rows, doc_name):
    """Writes the BOM. Reads the part numbers of the listed parts (slow, so
    only here and only for these)."""
    with open(path, 'w', newline='', encoding='utf-8-sig') as f:    # BOM: Excel reads UTF-8
        w = csv.writer(f)
        w.writerow(['Item'] + COLUMNS + ['Part number', 'Used in'])
        for i, r in enumerate(rows, 1):
            pn = C.useful_part_number(r['name'], _texts(r['comp'], r['name'])[0])
            w.writerow([i, r['qty'], r['type'], r['style'], r['size'], r['description'],
                        pn, _used_in_text(r)])
        w.writerow([])
        w.writerow(['', sum(r['qty'] for r in rows), 'Total', '', '', doc_name])


# ---------------------------------------------------------------------------
# Dialog
# ---------------------------------------------------------------------------
def _refresh(inputs):
    design = adsk.fusion.Design.cast(_app.activeProduct)
    visible_only = inputs.itemById(ID_VISIBLE).value
    deep = inputs.itemById(ID_DEEP).value
    rows = _state['rows'] = collect(design, _state['overrides'], visible_only, deep)

    table = adsk.core.TableCommandInput.cast(inputs.itemById(ID_TABLE))
    table.clear()
    _state['shown_row'] = None
    _state['gen'] = gen = _state.get('gen', 0) + 1
    cells = table.commandInputs

    def cell(row, col, text, bold=False):
        cid = f'fb_c{gen}_{row}_{col}'
        if bold:
            inp = cells.addTextBoxCommandInput(cid, '', f'<b>{text}</b>', 1, True)
        else:
            inp = cells.addStringValueInput(cid, '', text)
            inp.isReadOnly = True
        table.addCommandInput(inp, row, col)

    for col, title in enumerate(COLUMNS):
        cell(0, col, title, bold=True)
    for i, r in enumerate(rows, 1):
        for col, text in enumerate([str(r['qty']), r['type'], r['style'], r['size'],
                                    r['description']]):
            cell(i, col, text)

    total = sum(r['qty'] for r in rows)
    _state['total_text'] = (
        f'<b>{total}</b> fasteners and bearings in <b>{len(rows)}</b> lines. '
        'Click a row to highlight its parts.'
        if rows else 'No fasteners or bearings found. Mark them below if they were missed.')
    inputs.itemById(ID_TOTAL).formattedText = _state['total_text']


def _clicked_row(table, changed):
    """Table row of the click. Taken from the clicked cell: when the event
    comes, table.selectedRow can still be the row selected before."""
    if changed.id != ID_TABLE:
        pos = table.getPosition(changed)            # (ok, row, column, rowSpan, columnSpan)
        if pos and pos[0]:
            return pos[1]
    return table.selectedRow


def _highlight_row(inputs, changed):
    """Select the instances of the clicked BOM row, which highlights them in
    the viewport (and makes them the target of Correct detection)."""
    table = adsk.core.TableCommandInput.cast(inputs.itemById(ID_TABLE))
    row = _clicked_row(table, changed) - 1          # row 0 is the header
    rows = _state.get('rows', [])
    sel = inputs.itemById(ID_SEL)
    sel.clearSelection()
    _state['shown_row'] = row
    if 0 <= row < len(rows):
        r = rows[row]
        added = sum(1 for occ in r['occs'] if sel.addSelection(occ))   # hidden parts fail
        hidden = len(r['occs']) - added
        note = f' ({hidden} hidden, not shown)' if hidden else ''
        inputs.itemById(ID_TOTAL).formattedText = (
            f'{_state["total_text"]}<br>Highlighted: <b>{r["qty"]} × '
            f'{_esc(" ".join(x for x in (r["style"], r["type"], r["size"]) if x))}</b>{note}')
    else:
        inputs.itemById(ID_TOTAL).formattedText = _state['total_text']


class InputChangedHandler(adsk.core.InputChangedEventHandler):
    def __init__(self): super().__init__()
    def notify(self, args):
        try:
            inputs = args.inputs
            changed = args.input
            if changed.id in (ID_VISIBLE, ID_DEEP):
                _refresh(inputs)
            elif changed.id == ID_TABLE or changed.id.startswith('fb_c'):
                _highlight_row(inputs, changed)
            elif changed.id == ID_APPLY:
                sel  = inputs.itemById(ID_SEL)
                kind = inputs.itemById(ID_AS).selectedItem.name
                if sel.selectionCount == 0:
                    return
                for i in range(sel.selectionCount):
                    occ = adsk.fusion.Occurrence.cast(sel.selection(i).entity)
                    if occ is None:
                        continue
                    key = _key(occ.component)
                    if kind == AUTO:
                        _state['overrides'].pop(key, None)
                    else:
                        _state['overrides'][key] = kind
                sel.clearSelection()
                _refresh(inputs)
        except Exception:
            _ui.messageBox('Fastener BOM failed:\n' + traceback.format_exc())


class ExecuteHandler(adsk.core.CommandEventHandler):
    def __init__(self): super().__init__()
    def notify(self, args):
        try:
            inputs = args.command.commandInputs
            design = adsk.fusion.Design.cast(_app.activeProduct)
            _save_overrides(design, _state['overrides'])
            if not inputs.itemById(ID_CSV).value:
                return
            rows = _state['rows']
            doc_name = _app.activeDocument.name
            dlg = _ui.createFileDialog()
            dlg.title = 'Save fastener BOM'
            dlg.filter = 'CSV (*.csv)'
            dlg.initialFilename = re.sub(r'[\\/:*?"<>|]', '_', f'{doc_name} - Fastener BOM.csv')
            if dlg.showSave() != adsk.core.DialogResults.DialogOK:
                return
            write_csv(dlg.filename, rows, doc_name)
            _ui.messageBox(f'Saved {len(rows)} lines ({sum(r["qty"] for r in rows)} parts) to:\n'
                           f'{dlg.filename}', CMD_NAME)
        except Exception:
            _ui.messageBox('Fastener BOM failed:\n' + traceback.format_exc())


class DestroyHandler(adsk.core.CommandEventHandler):
    def __init__(self): super().__init__()
    def notify(self, args):
        _state.clear()


class CreatedHandler(adsk.core.CommandCreatedEventHandler):
    def __init__(self): super().__init__()
    def notify(self, args):
        try:
            design = adsk.fusion.Design.cast(_app.activeProduct)
            cmd = args.command
            if design is None:
                _ui.messageBox('Open a design (Design workspace) first.', CMD_NAME)
                return
            _state.clear()
            _state['overrides'] = _load_overrides(design)
            cmd.setDialogInitialSize(720, 620)
            cmd.okButtonText = 'Save'
            inputs = cmd.commandInputs

            inputs.addTextBoxCommandInput(ID_WARNING, '', WARNING, 3, True).isFullWidth = True
            checks = inputs.addGroupCommandInput(ID_CHECKS, 'What is checked')
            checks.isExpanded = False
            checks.children.addTextBoxCommandInput(
                'fb_checks_text', '', _checks_html(), 16, True).isFullWidth = True

            inputs.addBoolValueInput(ID_VISIBLE, 'Only visible components', True, '', False)
            deep = inputs.addBoolValueInput(
                ID_DEEP, 'Also search part numbers and descriptions (slow)', True, '', False)
            deep.tooltip = ('Fusion needs about 1 s per component to return these. The first run '
                            'on a large design can take minutes; after that they are remembered '
                            'until Fusion is closed.')
            table = inputs.addTableCommandInput(ID_TABLE, 'BOM', len(COLUMNS), '1:3:3:2:9')
            table.maximumVisibleRows = 16
            table.minimumVisibleRows = 6
            table.columnSpacing = 2
            inputs.addTextBoxCommandInput(ID_TOTAL, '', '', 2, True).isFullWidth = True
            sel = inputs.addSelectionInput(
                ID_SEL, 'Selected',
                'Click a row above to highlight its parts, or select components to correct')
            sel.addSelectionFilter('Occurrences')
            sel.setSelectionLimits(0, 0)
            sel.tooltip = ('Clicking a row in the list selects its parts, which highlights them '
                           'in the viewport. Correct detection applies to these.')

            fix = inputs.addGroupCommandInput(ID_FIX, 'Correct detection')
            fix.isExpanded = False
            fi = fix.children
            fi.addTextBoxCommandInput(
                'fb_fix_help', '',
                'Set what the <b>Selected</b> components are: click a row in the list, or select '
                'components that were missed. Applies to every component with the same name, '
                'and is saved in the design.',
                2, True)
            dd = fi.addDropDownCommandInput(ID_AS, 'Treat as',
                                            adsk.core.DropDownStyles.TextListDropDownStyle)
            for i, name in enumerate([AUTO] + C.TYPES + [C.NONE]):
                dd.listItems.add(name, i == 0)
            fi.addBoolValueInput(ID_APPLY, 'Apply', False, '', False)

            inputs.addBoolValueInput(ID_CSV, 'Save as CSV', True, '', True)

            for event, h in ((cmd.inputChanged, InputChangedHandler()),
                             (cmd.execute, ExecuteHandler()),
                             (cmd.destroy, DestroyHandler())):
                event.add(h)
                _handlers.append(h)

            _refresh(inputs)
        except Exception:
            _ui.messageBox('Fastener BOM failed:\n' + traceback.format_exc())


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
        if old:
            old.deleteMe()
        d = defs.addButtonDefinition(CMD_ID, CMD_NAME, CMD_DESC, os.path.join(_here, 'resources'))
        h = CreatedHandler()
        d.commandCreated.add(h)
        _handlers.append(h)
        panel = _ui.allToolbarPanels.itemById(PANEL_ID)
        if panel and not panel.controls.itemById(CMD_ID):
            panel.controls.addCommand(d)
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
        _texts_cache.clear()
    except Exception:
        pass
