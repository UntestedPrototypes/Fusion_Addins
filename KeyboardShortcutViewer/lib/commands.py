"""Commands that can be given a shortcut but have none.

Fusion's saved hot keys only name commands that already have a key. The
commands a user can actually bind are the ones with a button on a toolbar, so
those are collected from the toolbar panels and the assigned ones removed.
"""
import re

from .categories import OTHER, category_of

# Internal panels with no user commands, and panels whose commands are also on
# a better panel (Plastic Parts repeats Create/Assemble/Inspect of Design)
SKIP_PANELS = ("DiagnosticsPanel", "UIDemo")
LOW_PRIORITY = ("PlasticParts",)

# First match decides, for panels the command id rules cannot place
PANEL_CATEGORIES = (
    ("Utilities", r"Scripts|Addin|^Utility|^GraphExecutor|^Configure"),
    ("Manufacture", r"^(CAM|Fabrication|Manufacturing|NEST)"),
    ("Simulation", r"^Simulation"),
    ("Electronics", r"^(PCB|Electronics|Package3D|StopPCB|StopPackage)"),
    ("Drawing", r"^(Drawing|Views|Constraints|Geometry|Dimensions|Text|Symbols|Automation|BillOfMaterials"
                r"|Block|StopBlock|StopBorder|StopSketchEdit|StopSketchSymbol|StopViewSketch|Output|Refresh)"),
    ("Sketch", r"^(Sketch(?!metal)|AutomatePanelSketch|StopSketch)"),
    ("Animation", r"^(3D|Publisher|PublishVideo|Snapshot|FinishSnapshot)"),
    ("Render", r"^(Render|InCanvasRender|AIVisualization)"),
    ("Selection", r"Select"),
    ("File", r"^(File|ParaMeshExport)"),
    ("Inspect", r"Inspect"),
    ("Assemble", r"^(Assemble|InsertAssemble|PartAssemble|Relationship|AssemblyModify|Motion|Contact)"),
    ("Model", r"^(Solid|Surface|SheetMetal|Sheetmetal|TSpline|ParaMesh|PlasticParts|Construction|Create|Modify"
             r"|Insert|Annotate3D|ModelingToggle|StopBaseFeature|StopTSpline)"),
)
_PANEL_RULES = [(name, re.compile(pattern)) for name, pattern in PANEL_CATEGORIES]


def panel_category(panel_id):
    for name, pattern in _PANEL_RULES:
        if pattern.search(panel_id):
            return name
    return OTHER


def _collect(controls, panel, found):
    for i in range(controls.count):
        control = controls.item(i)
        if control.objectType.endswith("CommandControl"):
            try:
                cmd_def = control.commandDefinition
                found.setdefault(cmd_def.id, []).append((panel, cmd_def.name))
            except Exception:
                pass
            continue
        children = getattr(control, "controls", None)   # drop-downs and split buttons
        if children is not None:
            _collect(children, panel, found)


def toolbar_commands(ui):
    """{command id: [(panel, command name), ...]} over every toolbar panel."""
    found = {}
    for panel in ui.allToolbarPanels:
        if panel.id not in SKIP_PANELS:
            _collect(panel.controls, panel, found)
    return found


def unassigned(ui, assigned_ids):
    """Rows (like shortcuts.rows_from_hotkeys, without a key) for toolbar
    commands whose id is not in assigned_ids."""
    rows = []
    for command_id, places in toolbar_commands(ui).items():
        if command_id in assigned_ids:
            continue
        places.sort(key=lambda p: p[0].id.startswith(LOW_PRIORITY))
        panel, name = places[0]
        if not name:
            continue
        category = category_of(command_id)
        if category == OTHER:
            category = panel_category(panel.id)
        rows.append({
            "command": name,
            "id": command_id,
            "argument": "",
            "sequence": "",
            "text": "",
            "mods": [],
            "key": "",
            "custom": False,
            "category": category,
            "panel": panel.name.title(),
            "unassigned": True,
        })
    rows.sort(key=lambda r: (r["command"].lower(), r["panel"]))
    return rows
