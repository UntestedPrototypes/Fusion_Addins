"""Keyboard Shortcut Viewer add-in: a palette with a visual keyboard on top and
the list of assigned shortcuts underneath, like DaVinci Resolve's keyboard
customization window."""
import datetime
import importlib
import json
import os
import traceback

import adsk.core

from .lib import categories, commands, shortcuts

importlib.reload(categories)
importlib.reload(shortcuts)
importlib.reload(commands)

CMD_ID      = "KeyboardShortcutViewerCmd"
CMD_NAME    = "Keyboard Shortcuts"
CMD_TOOLTIP = "Show all assigned keyboard shortcuts on a visual keyboard, with a searchable list"
PALETTE_ID  = "KeyboardShortcutViewerPalette"
PANEL_ID    = "UtilityPanel"

ADDIN_DIR = os.path.dirname(os.path.abspath(__file__))
RESOURCES = os.path.join(ADDIN_DIR, "resources")
HTML_URL  = os.path.join(ADDIN_DIR, "palette.html").replace("\\", "/")

_handlers = []   # keeps event handlers alive while the add-in runs
_loaded = None   # config file shown instead of the current shortcuts: {name, saved, rows, ids}
CONFIG_FORMAT = "FusionKeyboardShortcutViewer/1"


def _addin_version():
    """Version from the manifest, shown in the palette title so the running
    build can be told apart after an update."""
    try:
        path = os.path.join(ADDIN_DIR, "KeyboardShortcutViewer.manifest")
        with open(path, encoding="utf-8") as f:
            return json.load(f).get("version", "?")
    except Exception:
        return "?"


def _name_lookup(ui):
    defs = ui.commandDefinitions

    def lookup(command_id):
        try:
            cmd_def = defs.itemById(command_id)
            return cmd_def.name if cmd_def else ""
        except Exception:
            return ""
    return lookup


def _theme():
    """Fusion's UI theme as the palette's data-theme: light, dark, darkblue or
    device (follows the operating system)."""
    try:
        themes = adsk.core.UserInterfaceThemes
        current = adsk.core.Application.get().preferences.generalPreferences.userInterfaceTheme
        if current == themes.DarkGrayUserInterfaceTheme:
            return "dark"
        if current == themes.DarkBlueUserInterfaceTheme:
            return "darkblue"
        if current == themes.DeviceUserInterfaceTheme:
            return "device"
    except Exception:
        pass
    return "light"


def _send_shortcuts(palette):
    ui = adsk.core.Application.get().userInterface
    rows, path = shortcuts.load_shortcuts(_name_lookup(ui))
    payload = {"version": _addin_version(), "theme": _theme(), "source": path or "", "loaded": None}
    if _loaded:
        rows = shortcuts.compare(rows, _loaded["rows"])
        payload["loaded"] = {"name": _loaded["name"], "saved": _loaded["saved"]}
    payload["rows"] = rows
    # commands with a toolbar button but no key (in the loaded config, if one is shown)
    if _loaded:
        assigned_ids = _loaded["ids"]
    else:
        assigned_ids = shortcuts.hotkey_ids(shortcuts.read_hotkeys(path)) if path else set()
    try:
        payload["unassigned"] = commands.unassigned(ui, assigned_ids)
    except Exception:
        payload["unassigned"] = []
    palette.sendInfoToHTML("data", json.dumps(payload))


def _save_config(ui):
    rows, path = shortcuts.load_shortcuts(_name_lookup(ui))
    if not path:
        ui.messageBox("No saved Fusion shortcuts were found.")
        return
    dlg = ui.createFileDialog()
    dlg.title = "Save shortcut config"
    dlg.filter = "Shortcut config (*.json)"
    dlg.initialFilename = "fusion-shortcuts-{}".format(datetime.date.today().isoformat())
    if dlg.showSave() != adsk.core.DialogResults.DialogOK:
        return
    target = dlg.filename if dlg.filename.lower().endswith(".json") else dlg.filename + ".json"
    config = {
        "format": CONFIG_FORMAT,
        "saved": datetime.datetime.now().isoformat(timespec="seconds"),
        "hotkeys": shortcuts.read_hotkeys(path),   # as Fusion stores them
        "rows": rows,
    }
    with open(target, "w", encoding="utf-8") as f:
        json.dump(config, f, indent=1)


def _load_config(ui):
    """Read a config file into _loaded; False when cancelled or unusable."""
    global _loaded
    dlg = ui.createFileDialog()
    dlg.title = "Load shortcut config"
    dlg.filter = "Shortcut config (*.json)"
    dlg.isMultiSelectEnabled = False
    if dlg.showOpen() != adsk.core.DialogResults.DialogOK:
        return False
    with open(dlg.filename, encoding="utf-8") as f:
        config = json.load(f)
    rows = shortcuts.clean_rows(config.get("rows") or [])
    if not rows and config.get("hotkeys"):
        rows = shortcuts.rows_from_hotkeys(config["hotkeys"], _name_lookup(ui))
    if not rows:
        ui.messageBox("{} holds no shortcuts.".format(os.path.basename(dlg.filename)))
        return False
    ids = shortcuts.hotkey_ids(config.get("hotkeys") or []) | {r["id"] for r in rows}
    _loaded = {"name": os.path.splitext(os.path.basename(dlg.filename))[0],
               "saved": str(config.get("saved", "")), "rows": rows, "ids": ids}
    return True


class _HtmlEventHandler(adsk.core.HTMLEventHandler):
    def notify(self, args):
        global _loaded
        ui = adsk.core.Application.get().userInterface
        try:
            action = adsk.core.HTMLEventArgs.cast(args).action
            if action == "save":
                _save_config(ui)
                return
            if action == "load":
                if not _load_config(ui):
                    return
            elif action == "unload":
                _loaded = None
            elif action not in ("ready", "refresh"):
                return
            palette = ui.palettes.itemById(PALETTE_ID)
            if palette:
                _send_shortcuts(palette)
        except Exception:
            ui.messageBox("Keyboard Shortcut Viewer error:\n" + traceback.format_exc())


class _ExecuteHandler(adsk.core.CommandEventHandler):
    def notify(self, args):
        ui = adsk.core.Application.get().userInterface
        try:
            palette = ui.palettes.itemById(PALETTE_ID)
            if not palette:
                palette = ui.palettes.add(PALETTE_ID, "{} v{}".format(CMD_NAME, _addin_version()), HTML_URL,
                                          True, True, True, 1100, 760, True)
                palette.dockingState = adsk.core.PaletteDockingStates.PaletteDockStateFloating
                h = _HtmlEventHandler()
                palette.incomingFromHTML.add(h)
                _handlers.append(h)
            else:
                palette.isVisible = not palette.isVisible
                if palette.isVisible:
                    _send_shortcuts(palette)
        except Exception:
            ui.messageBox("Keyboard Shortcut Viewer error:\n" + traceback.format_exc())


class _CreatedHandler(adsk.core.CommandCreatedEventHandler):
    def notify(self, args):
        try:
            h = _ExecuteHandler()
            args.command.execute.add(h)
            _handlers.append(h)
        except Exception:
            adsk.core.Application.get().userInterface.messageBox(
                "Keyboard Shortcut Viewer error:\n" + traceback.format_exc())


def run(context):
    ui = None
    try:
        ui = adsk.core.Application.get().userInterface
        _cleanup(ui)

        cmd_def = ui.commandDefinitions.addButtonDefinition(
            CMD_ID, CMD_NAME, CMD_TOOLTIP, os.path.join(RESOURCES, "shortcuts"))
        h = _CreatedHandler()
        cmd_def.commandCreated.add(h)
        _handlers.append(h)

        panel = ui.allToolbarPanels.itemById(PANEL_ID)
        if panel:
            panel.controls.addCommand(cmd_def)
        else:
            ui.messageBox("Keyboard Shortcut Viewer: Utility panel not found.")
    except Exception:
        if ui:
            ui.messageBox("Keyboard Shortcut Viewer run() error:\n" + traceback.format_exc())


def stop(context):
    try:
        _cleanup(adsk.core.Application.get().userInterface)
        _handlers.clear()
    except Exception:
        pass


def _cleanup(ui):
    palette = ui.palettes.itemById(PALETTE_ID)
    if palette:
        palette.deleteMe()
    panel = ui.allToolbarPanels.itemById(PANEL_ID)
    if panel:
        ctrl = panel.controls.itemById(CMD_ID)
        if ctrl:
            ctrl.deleteMe()
    cmd_def = ui.commandDefinitions.itemById(CMD_ID)
    if cmd_def:
        cmd_def.deleteMe()
