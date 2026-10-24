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

from .categories import category_of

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


def read_hotkeys(path):
    """The raw hot key list of an options file (what Fusion itself stores)."""
    data = _read_hotkey_json(path)
    return data.get("hotkeys", []) if data else []


def hotkey_ids(hotkeys):
    """Ids of every command with a key. Not taken from the display rows, which
    merge commands that share a name and key."""
    return {cmd.get("command_id", "") for entry in hotkeys for cmd in entry.get("commands", [])}


def rows_from_hotkeys(hotkeys, name_lookup=None):
    """Display rows for a raw hot key list, sorted by command name, one row per
    command and key (Fusion repeats a command once per workspace context).

    name_lookup(command_id) -> display name or ''. Each row:
    {command, id, argument, sequence, text, mods, key, custom, category}.
    """
    rows = []
    seen = set()
    for entry in hotkeys:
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
            ident = (name, sequence)
            if ident in seen:
                continue
            seen.add(ident)
            rows.append({
                "command": name,
                "id": command_id,
                "argument": argument,
                "sequence": sequence,
                "text": pretty_sequence(mods, key),
                "mods": [m for m in MODIFIER_ORDER if m in mods],
                "key": key,
                "custom": not cmd.get("isDefault", True),
                "category": category_of(command_id),
            })
    rows.sort(key=lambda r: (r["command"].lower(), r["text"]))
    return rows


def load_shortcuts(name_lookup=None):
    """(rows, path) for the shortcuts Fusion has saved, or ([], None)."""
    path = find_options_file()
    if not path:
        return [], None
    return rows_from_hotkeys(read_hotkeys(path), name_lookup), path


ROW_FIELDS = ("command", "id", "argument", "sequence")


def clean_rows(rows):
    """Rows from a config file, reduced to the fields the viewer uses."""
    out = []
    for r in rows:
        if not isinstance(r, dict) or not r.get("sequence") or not r.get("command"):
            continue
        row = {f: str(r.get(f, "")) for f in ROW_FIELDS}
        mods, key = split_sequence(row["sequence"])
        row["key"] = key
        row["text"] = pretty_sequence(mods, key)
        row["mods"] = [m for m in MODIFIER_ORDER if m in mods]
        row["custom"] = bool(r.get("custom"))
        row["category"] = category_of(row["id"])
        out.append(row)
    return out


def compare(current, other):
    """Rows of both lists with 'diff' set: '' when in both, 'file' when only in
    `other` (the loaded config), 'fusion' when only in `current`."""
    def ident(r):
        return (r["command"], r["sequence"].lower())

    cur_ids = {ident(r) for r in current}
    other_ids = {ident(r) for r in other}
    merged = [dict(r, diff="" if ident(r) in cur_ids else "file") for r in other]
    merged += [dict(r, diff="fusion") for r in current if ident(r) not in other_ids]
    merged.sort(key=lambda r: (r["command"].lower(), r["text"]))
    return merged
