"""Reads Fusion's saved keyboard shortcuts and turns them into display data.

Fusion keeps the hot keys as a JSON string inside NGlobalOptions.xml, one copy
per signed-in user under %APPDATA%\\Autodesk\\Neutron Platform\\Options\\<id>\\.
Nothing in this module needs the Fusion API, except resolving command names,
which is done through an optional lookup function.
"""
import glob
import html
import json
import os
import re

OPTIONS_GLOB = os.path.join(os.environ.get("APPDATA", ""), "Autodesk",
                            "Neutron Platform", "Options", "*", "NGlobalOptions.xml")
HOTKEY_RE = re.compile(r'<HotKeyJSONString[^>]*\sValue="([^"]*)"', re.S)

MODIFIER_ORDER = ("ctrl", "alt", "shift", "meta")
# Names Qt uses in key sequences that differ from the key ids of the keyboard drawing
KEY_ALIASES = {"backtab": "tab", "del": "delete", "ins": "insert", "pgup": "pageup",
               "pgdown": "pagedown", "esc": "escape", "enter": "return", "plus": "+"}


def find_options_file():
    """The most recently saved NGlobalOptions.xml that holds hot keys."""
    files = sorted(glob.glob(OPTIONS_GLOB), key=os.path.getmtime, reverse=True)
    for path in files:
        if _read_hotkey_json(path) is not None:
            return path
    return None


def _read_hotkey_json(path):
    for encoding in ("utf-16", "utf-8"):
        try:
            with open(path, encoding=encoding) as f:
                text = f.read()
        except (UnicodeError, OSError):
            continue
        match = HOTKEY_RE.search(text)
        if match:
            try:
                return json.loads(html.unescape(match.group(1)))
            except ValueError:
                return None
    return None


def split_sequence(sequence):
    """'shift+ctrl+backtab' -> ({'ctrl', 'shift'}, 'tab'). The key is the part
    after the last '+', so a bare '+' key survives."""
    sequence = sequence.strip().lower()
    mods = set()
    key = sequence
    while True:
        head, sep, rest = key.partition("+")
        if sep and head in MODIFIER_ORDER and rest:
            mods.add(head)
            key = rest
        else:
            break
    if "backtab" in sequence.split("+"):
        mods.add("shift")
    return mods, KEY_ALIASES.get(key, key)


def pretty_key(key):
    names = {"return": "Enter", "escape": "Esc", "pageup": "PgUp", "pagedown": "PgDn",
             "backspace": "Backspace", "space": "Space", "delete": "Del"}
    if key in names:
        return names[key]
    if len(key) == 1:
        return key.upper()
    return key.capitalize() if not re.fullmatch(r"f\d+", key) else key.upper()


def pretty_sequence(mods, key):
    parts = [m.capitalize() for m in MODIFIER_ORDER if m in mods]
    return " + ".join(parts + [pretty_key(key)])


def pretty_id(command_id):
    """Fallback name for a command that has no definition: 'Electron::AddPart' -> 'Add Part'."""
    name = command_id.split("::")[-1]
    name = re.sub(r"(Command|Cmd)$", "", name) or name
    name = re.sub(r"(?<=[a-z0-9])(?=[A-Z])|_", " ", name).strip()
    return name[:1].upper() + name[1:]


def load_shortcuts(name_lookup=None):
    """List of shortcut rows, sorted by command name.

    name_lookup(command_id) -> display name or ''. Each row:
    {command, id, argument, sequence, text, mods, key, custom}.
    """
    path = find_options_file()
    if not path:
        return [], None
    data = _read_hotkey_json(path)
    rows = []
    for entry in data.get("hotkeys", []):
        sequence = entry.get("hotkey_sequence")
        if not sequence:
            continue
        mods, key = split_sequence(sequence)
        for cmd in entry.get("commands", []):
            command_id = cmd.get("command_id", "")
            argument = cmd.get("command_argument", "")
            name = (name_lookup(command_id) if name_lookup else "") or pretty_id(command_id)
            if argument:
                # 'ViewVisualStyleShadedWithEdgesHL' -> 'Shaded With Edges HL'
                name = "{}: {}".format(name, pretty_id(argument.replace("ViewVisualStyle", "")))
            rows.append({
                "command": name,
                "id": command_id,
                "argument": argument,
                "sequence": sequence,
                "text": pretty_sequence(mods, key),
                "mods": [m for m in MODIFIER_ORDER if m in mods],
                "key": key,
                "custom": not cmd.get("isDefault", True),
            })
    # Fusion lists a command once per workspace context; show it once
    seen = set()
    unique = []
    for row in rows:
        ident = (row["command"], row["sequence"])
        if ident not in seen:
            seen.add(ident)
            unique.append(row)
    rows = unique
    rows.sort(key=lambda r: (r["command"].lower(), r["text"]))
    return rows, path
