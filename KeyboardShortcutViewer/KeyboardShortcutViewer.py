"""Keyboard Shortcut Viewer add-in: a palette with a visual keyboard on top and
the list of assigned shortcuts underneath, like DaVinci Resolve's keyboard
customization window."""
import importlib
import json
import os
import traceback

import adsk.core

from .lib import shortcuts

importlib.reload(shortcuts)

CMD_ID      = "KeyboardShortcutViewerCmd"
CMD_NAME    = "Keyboard Shortcuts"
CMD_TOOLTIP = "Show all assigned keyboard shortcuts on a visual keyboard, with a searchable list"
PALETTE_ID  = "KeyboardShortcutViewerPalette"
PANEL_ID    = "UtilityPanel"

ADDIN_DIR = os.path.dirname(os.path.abspath(__file__))
RESOURCES = os.path.join(ADDIN_DIR, "resources")
HTML_URL  = os.path.join(ADDIN_DIR, "palette.html").replace("\\", "/")

_handlers = []   # keeps event handlers alive while the add-in runs


def _name_lookup(ui):
    defs = ui.commandDefinitions

    def lookup(command_id):
        try:
            cmd_def = defs.itemById(command_id)
            return cmd_def.name if cmd_def else ""
        except Exception:
            return ""
    return lookup


def _send_shortcuts(palette):
    ui = adsk.core.Application.get().userInterface
    rows, path = shortcuts.load_shortcuts(_name_lookup(ui))
    palette.sendInfoToHTML("data", json.dumps({"rows": rows, "source": path or ""}))


class _HtmlEventHandler(adsk.core.HTMLEventHandler):
    def notify(self, args):
        try:
            html_args = adsk.core.HTMLEventArgs.cast(args)
            if html_args.action in ("ready", "refresh"):
                palette = adsk.core.Application.get().userInterface.palettes.itemById(PALETTE_ID)
                if palette:
                    _send_shortcuts(palette)
        except Exception:
            adsk.core.Application.get().userInterface.messageBox(
                "Keyboard Shortcut Viewer error:\n" + traceback.format_exc())


class _ExecuteHandler(adsk.core.CommandEventHandler):
    def notify(self, args):
        ui = adsk.core.Application.get().userInterface
        try:
            palette = ui.palettes.itemById(PALETTE_ID)
            if not palette:
                palette = ui.palettes.add(PALETTE_ID, CMD_NAME, HTML_URL,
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
