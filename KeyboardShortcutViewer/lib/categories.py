"""Groups shortcut commands into categories.

Fusion has no API that says which area a command belongs to, but its command
ids are prefixed by area (Electron::*, Sim*, Iron* = Manufacture, ...), so the
first matching rule decides. Order matters: specific rules come first.
"""
import re

OTHER = "Other"

RULES = (
    ("Electronics", r"^Electron::|Electron|Pcb|^Package3D|Violators|PushVias|^FDWG|^Switch(Sch|3dPcb)"),
    ("Simulation", r"^Sim(?!ulationShow)|^Gen[A-Z]"),
    ("Manufacture", r"^Iron|^CAM|^SimulationShow"),
    ("Drawing", r"^FusionDrawing"),
    ("Animation", r"^Publisher"),
    ("Edit", r"^(Undo|Redo|Cut|Copy|Paste|Delete|Repeat|Cancel|Commit)Command$"
             r"|^(Dora|Drawing)(Undo|Redo)|^Launch(Undo|Redo)|^FusionDoc(Copy|Cut|Paste)"
             r"|^FusionDeleteCommand"),
    ("File", r"^(New|NewPart)DocumentCommand$|^OpenCommand$|^CloseDocument|^AutoSave|^ExportVideo"
             r"|^ProjectNew|^PLM360|Save"),
    ("Selection", r"^select[A-Z]"),
    ("Sketch", r"^(Draw|Shape|Circle)|Sketch|^Offset$|^IntersectCmd$"),
    ("Assemble", r"^Joint"),
    ("Modify", r"^Fusion(Fillet|Hole|PressPull|Move)|^Extrude$|^AppearanceCommand$|^ChangeParameter"),
    ("Inspect", r"^MeasureCommand$"),
    ("View", r"^(Show|Hide)(?!Electron).*(Browser|Toolbar|Cube|Guidance|Feed|Overlay|TextCommands)"
             r"|^Fit|^View|^MultiView|^SingleView|^Visual|^Visibility|^Facegroups|ColorCycling"
             r"|Workspace(FullScreen|Normal)|^ResetToDefaultLayout|^Cycle"),
    ("Utilities", r"^ScriptsManager|^Preferences|^Learning|^ReportProblem|^AAChat|^Dashboard"
                  r"|^ShowFusionHome|^FusionComputeAll|^ActivateProjectFilter"),
)
_COMPILED = [(name, re.compile(pattern)) for name, pattern in RULES]


def category_of(command_id):
    for name, pattern in _COMPILED:
        if pattern.search(command_id):
            return name
    return OTHER
