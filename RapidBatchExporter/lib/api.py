"""Scripting API for the Bodies Exporter, for AI assistants and scripts.

While the add-in runs it is importable from any script in Fusion:

    import rapid_batch_exporter_api as rbe
    rbe.get_settings()                      # groups and options of the active design
    rbe.set_settings({...})                 # change and save them
    rbe.export(r"D:\\Exports")              # export without any dialog

Settings are the ones the Bodies Exporter dialog saves in the design, so
changes made by hand in the dialog and changes made here are the same
settings: whoever changed them last wins, and the dialog shows them next
time it opens. See AI_USAGE.md for the full description.
"""
import adsk.core
import adsk.fusion

from .common import app
from .doc_state import _entity_ref, _resolve_entity_ref, _read_state, _write_state
from .export_runner import (SEPARATE, COMBINED, MODES, MODE_FORMATS, DEFAULT_FORMAT,
                            FORMAT_INFO, _run_export)

API_VERSION = 1

# Friendly option name -> (dialog input id, default as in the dialog)
OPTIONS = {
    "include_subcomponents":    ("chk_recurse",          False),
    "solid":                    ("chk_solid",            True),
    "surface":                  ("chk_surface",          False),
    "sheet_metal":              ("chk_sheetmetal",       False),
    "visible_only":             ("chk_visible_only",     True),
    "instances_once":           ("chk_instances_once",   False),
    "component_name":           ("chk_compname",         False),
    "configuration_name":       ("chk_config_name",      True),
    "name_step_bodies":         ("chk_split_bodies",     True),
    "document_name_prefix":     ("chk_filename_prefix",  False),
    "milestone_suffix":         ("chk_milestone_suffix", False),
    "dxf_bend_lines":           ("bend_lines",           False),
    "dxf_extent_lines":         ("ext_lines",            False),
    "dxf_splines_to_polylines": ("spline_poly",          False),
    "prefix":                   ("prefix",               ""),
    "suffix":                   ("suffix",               ""),
}
_STRING_OPTIONS = ("prefix", "suffix")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _design():
    design = adsk.fusion.Design.cast(app.activeProduct)
    if not design:
        raise RuntimeError("No active Fusion design. Open and activate the design first.")
    return design


def _occ_by_path(design):
    all_occs = getattr(design.rootComponent, "allOccurrences", None)  # none in a flat pattern
    return {all_occs.item(i).fullPathName: all_occs.item(i)
            for i in range(all_occs.count if all_occs else 0)}


def _option_values(state):
    """{friendly name: value} from the saved state, defaults where unsaved."""
    bools = state.get("bools", {})
    strings = state.get("strings", {})
    values = {}
    for name, (input_id, default) in OPTIONS.items():
        source = strings if name in _STRING_OPTIONS else bools
        value = source.get(input_id, default)
        values[name] = str(value) if name in _STRING_OPTIONS else bool(value)
    return values


def _describe_ref(ref):
    """A saved item in the form set_settings() accepts."""
    kind = ref.get("type")
    if kind == "root":
        return {"root": True}
    if kind == "body":
        return {"occurrence": ref.get("path", ""), "body": ref.get("name", "")}
    return {"occurrence": ref.get("path", "")}


def _resolve_item(design, item, occ_by_path):
    """An item given as {"occurrence": path}, {"occurrence": path, "body": name},
    {"body": name} (top level), {"root": true} or a plain occurrence path string.
    Returns the entity or raises ValueError."""
    if isinstance(item, str):
        item = {"occurrence": item}
    if not isinstance(item, dict):
        raise ValueError("item {!r}: expected a dict or an occurrence path".format(item))
    if item.get("root"):
        return design.rootComponent
    path = item.get("occurrence", "") or ""
    container = design.rootComponent
    if path:
        container = occ_by_path.get(path)
        if container is None:
            raise ValueError("occurrence {!r} not found (use the full path, e.g. "
                             "\"Assembly:1+Part:1\")".format(path))
    body_name = item.get("body")
    if not body_name:
        if not path:
            raise ValueError("item {!r}: give an occurrence, a body or root".format(item))
        return container
    bodies = container.bRepBodies
    for i in range(bodies.count):
        if bodies.item(i).name == body_name:
            return bodies.item(i)
    raise ValueError("body {!r} not found in {}".format(
        body_name, path or "the top-level component"))


def _check_group(g):
    name = str(g.get("name", "")).strip()
    if not name:
        raise ValueError("every group needs a name")
    mode = g.get("mode", COMBINED)
    if mode not in MODES:
        raise ValueError("group {!r}: mode must be one of {}".format(name, list(MODES)))
    fmt = str(g.get("format", DEFAULT_FORMAT)).upper()
    if fmt not in MODE_FORMATS[mode]:
        raise ValueError("group {!r}: format for {} must be one of {}".format(
            name, mode, list(MODE_FORMATS[mode])))
    return name, mode, fmt


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------
def get_settings():
    """Saved Bodies Exporter settings of the active design:
    {"design", "folder", "groups": [{name, enabled, mode, format, subfolder,
    items, missing}], "options": {...}, "valid": {...}}.
    "missing" counts saved items no longer found in the design."""
    design = _design()
    state = _read_state(design)
    occ_by_path = _occ_by_path(design)
    groups = []
    for g in state.get("groups", []):
        refs = g.get("items", [])
        missing = sum(1 for r in refs if not _resolve_entity_ref(design, r, occ_by_path))
        mode = g.get("mode", COMBINED)
        groups.append({
            "name": g.get("name", ""),
            "enabled": bool(g.get("enabled", True)),
            "mode": mode,
            "format": g.get("format", DEFAULT_FORMAT),
            "subfolder": bool(g.get("subfolder", False)) and mode == SEPARATE,
            "items": [_describe_ref(r) for r in refs],
            "missing": missing,
        })
    return {
        "api_version": API_VERSION,
        "design": app.activeDocument.name,
        "folder": state.get("folder", ""),
        "groups": groups,
        "options": _option_values(state),
        "valid": {"modes": list(MODES),
                  "formats": {m: list(f) for m, f in MODE_FORMATS.items()},
                  "options": list(OPTIONS)},
    }


def set_settings(changes):
    """Change the saved settings of the active design and return the new
    get_settings(). Everything is checked first; nothing is saved on error.

    changes = {
      "options": {"visible_only": False, "prefix": "v2", ...},   # only those given change
      "groups": [ ... ],    # the complete new list of groups, in order
      "folder": "D:\\\\Exports",
    }
    A group entry is {"name", "enabled", "mode", "format", "subfolder", "items"}.
    An entry whose name matches an existing group may leave fields out: they
    keep their current values (items too). Groups not in the list are removed.
    """
    if not isinstance(changes, dict):
        raise ValueError("changes must be a dict")
    unknown = set(changes) - {"options", "groups", "folder"}
    if unknown:
        raise ValueError("unknown keys {}: use options, groups, folder".format(sorted(unknown)))

    design = _design()
    state = _read_state(design)
    updates = {}

    options = changes.get("options")
    if options is not None:
        if not isinstance(options, dict):
            raise ValueError("options must be a dict")
        bools = dict(state.get("bools", {}))
        strings = dict(state.get("strings", {}))
        for name, value in options.items():
            if name not in OPTIONS:
                raise ValueError("unknown option {!r}; valid: {}".format(name, list(OPTIONS)))
            input_id = OPTIONS[name][0]
            if name in _STRING_OPTIONS:
                strings[input_id] = "" if value is None else str(value)
            else:
                if not isinstance(value, bool):
                    raise ValueError("option {!r} must be true or false".format(name))
                bools[input_id] = value
        updates["bools"] = bools
        updates["strings"] = strings

    groups = changes.get("groups")
    if groups is not None:
        if not isinstance(groups, list):
            raise ValueError("groups must be a list")
        current = {g.get("name", ""): g for g in state.get("groups", [])}
        occ_by_path = _occ_by_path(design)
        new_groups = []
        seen = set()
        for g in groups:
            if not isinstance(g, dict):
                raise ValueError("each group must be a dict")
            old = current.get(str(g.get("name", "")).strip(), {})
            merged = {"enabled": old.get("enabled", True),
                      "mode": old.get("mode", COMBINED),
                      "format": old.get("format", DEFAULT_FORMAT),
                      "subfolder": old.get("subfolder", False)}
            merged.update({k: v for k, v in g.items() if k != "items"})
            name, mode, fmt = _check_group(merged)
            if name in seen:
                raise ValueError("group name {!r} is used twice".format(name))
            seen.add(name)
            if "items" in g:
                if not isinstance(g["items"], list) or not g["items"]:
                    raise ValueError("group {!r}: items must be a non-empty list".format(name))
                refs = []
                for item in g["items"]:
                    ref = _entity_ref(_resolve_item(design, item, occ_by_path))
                    if ref:
                        refs.append(ref)
            elif old:
                refs = old.get("items", [])
            else:
                raise ValueError("new group {!r} needs items".format(name))
            new_groups.append({"enabled": bool(merged["enabled"]), "name": name,
                               "mode": mode, "format": fmt,
                               "subfolder": bool(merged["subfolder"]) and mode == SEPARATE,
                               "items": refs})
        updates["groups"] = new_groups

    if "folder" in changes:
        updates["folder"] = str(changes["folder"] or "")

    if updates:
        _write_state(design, updates)
    return get_settings()


class _Value:
    def __init__(self, value):
        self.value = value


class _SavedInputs:
    """The saved options with the dialog's itemById(id).value interface."""
    def __init__(self, state):
        values = _option_values(state)
        self._by_id = {OPTIONS[n][0]: _Value(v) for n, v in values.items()}

    def itemById(self, input_id):
        return self._by_id.get(input_id)


def export(folder=None, groups=None, overwrite=True):
    """Export the active design with its saved settings, without any dialog.

    folder: output folder (created if needed); default the last export folder.
    groups: names of the groups to export; default all groups whose Export
            box is ticked. Named groups are exported even when unticked.
    overwrite: replace existing files (default) or keep them (skipped).
    Returns {"ok", "folder", "exported": {group: [files]}, "skipped",
    "errors", "cancelled"}; file paths are relative to folder."""
    design = _design()
    state = _read_state(design)
    saved = state.get("groups", [])
    if not saved:
        raise RuntimeError("This design has no export groups yet. Set them up in the "
                           "Bodies Exporter dialog or with set_settings().")
    if groups is not None:
        if isinstance(groups, str):
            groups = [groups]
        names = [g.get("name", "") for g in saved]
        unknown = [n for n in groups if n not in names]
        if unknown:
            raise ValueError("unknown group(s) {}; saved groups: {}".format(unknown, names))
        chosen = [g for g in saved if g.get("name", "") in groups]
    else:
        chosen = [g for g in saved if g.get("enabled", True)]
        if not chosen:
            raise RuntimeError("No group has its Export box ticked; name the groups to export.")

    folder = folder or state.get("folder", "")
    if not folder:
        raise ValueError("No folder given and no earlier export folder saved for this design.")

    occ_by_path = _occ_by_path(design)
    specs = []
    missing = []
    for g in chosen:
        entities = []
        for ref in g.get("items", []):
            ent = _resolve_entity_ref(design, ref, occ_by_path)
            if ent:
                entities.append(ent)
            else:
                missing.append("[{}] {} not found in the design".format(
                    g.get("name", ""), _describe_ref(ref)))
        mode = g.get("mode", COMBINED)
        fmt = g.get("format", DEFAULT_FORMAT)
        if fmt not in FORMAT_INFO or fmt not in MODE_FORMATS.get(mode, ()):
            fmt = DEFAULT_FORMAT
        if entities:
            specs.append((g.get("name", ""), mode, fmt,
                          bool(g.get("subfolder", False)) and mode == SEPARATE, entities))

    if not specs:
        return {"ok": False, "folder": folder, "exported": {}, "skipped": missing,
                "errors": ["None of the chosen groups' items were found in the design."],
                "cancelled": False}

    result = _run_export(_SavedInputs(state), design, specs,
                         folder=folder, overwrite=overwrite, interactive=False)
    result["skipped"] = missing + result.get("skipped", [])
    return result
