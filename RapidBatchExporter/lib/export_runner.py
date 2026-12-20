"""Runs an export of several groups: plans the files, asks for the folder
and overwrites once, exports with a progress dialog and shows one summary.
Shared by the Bodies Exporter and the Quick Bodies Exporter."""
import os

import adsk.core

from .common import ui, _do_events, _safe_name
from .doc_state import _read_state, _write_state
from .export_combined import _gather_group_bodies, _combined_items
from .export_separate import _plan_separate, _export_separate_body
from .flat_pattern_export import _sheet_metal_components, _export_flat_pattern, _dxf_options
from .folders import _pick_output_folder
from .naming import _resolve_affixes
from .step_post import _split_step_bodies
from .temp_doc_export import TEMP_DOC_FORMATS, _TempDocSession, _local_copy, _body_style

SEPARATE = "Separate"
COMBINED = "Combined"
MODES    = (SEPARATE, COMBINED)

# label -> (extension, exporter key)
FORMAT_INFO = {
    "3MF":  (".3mf",  "3mf"),
    "STEP": (".step", "step"),
    "STL":  (".stl",  "stl"),
    "OBJ":  (".obj",  "obj"),
    "IGES": (".iges", "iges"),
    "SAT":  (".sat",  "sat"),
    "DXF":  (".dxf",  "dxf"),   # sheet-metal flat pattern, one per component
}
# Combined output needs a format that holds several bodies and the assembly;
# DXF flat patterns are always one file per sheet-metal component
MODE_FORMATS = {
    SEPARATE: ("3MF", "STEP", "STL", "OBJ", "IGES", "SAT", "DXF"),
    COMBINED: ("STEP", "IGES", "SAT"),
}
DEFAULT_FORMAT = "STEP"


def _run_export(inputs, design, specs, folder=None, overwrite=None, interactive=True):
    """Export specs [(name, mode, format label, subfolder, entities)] using the
    shared Body Types / Export Options / Naming Options inputs (or anything
    with the same itemById(id).value interface).

    interactive: folder dialog, overwrite question, progress and summary
    boxes as in the dialog. Otherwise nothing is shown: folder must be given,
    existing files are replaced when overwrite is true (default) and kept
    otherwise. Returns a result dict either way: ok, folder, exported
    {group: [relative files]}, skipped, errors, cancelled."""
    result = {"ok": False, "folder": folder or "", "exported": {}, "skipped": [],
              "errors": [], "cancelled": False}
    want_solid   = inputs.itemById("chk_solid").value
    want_surf    = inputs.itemById("chk_surface").value
    want_sm      = inputs.itemById("chk_sheetmetal").value
    visible_only = inputs.itemById("chk_visible_only").value
    once_input   = inputs.itemById("chk_instances_once")
    once         = once_input.value if once_input else False
    inc_comp     = inputs.itemById("chk_compname").value
    config_input = inputs.itemById("chk_config_name")
    config_names = config_input.value if config_input else True
    recurse      = inputs.itemById("chk_recurse").value
    split_bodies = inputs.itemById("chk_split_bodies").value
    dxf_opts     = _dxf_options(inputs)

    prefix, suffix = _resolve_affixes(inputs)

    # jobs: dicts with group, kind, rel_dir, base, ext, fmt and the
    # payload for that kind ("keep" bodies or a separate body)
    jobs    = []
    skipped = []
    for group_name, mode, fmt_label, subfolder, entities in specs:
        ext, fmt = FORMAT_INFO[fmt_label]
        if mode == COMBINED:
            keep, g_skipped, comp_names = _gather_group_bodies(
                entities, want_solid, want_surf, want_sm, visible_only, recurse)
            skipped.extend("[{}] {}".format(group_name, s) for s in g_skipped)
            if not keep:
                skipped.append("[{}] no bodies matched the filters".format(group_name))
                continue
            base = _safe_name(group_name)
            if inc_comp and comp_names:
                base = "_".join(_safe_name(n) for n in comp_names) + "_" + base
            if prefix:
                base = prefix + "_" + base
            if suffix:
                base = base + "_" + suffix
            jobs.append({"group": group_name, "kind": COMBINED, "keep": keep,
                         "rel_dir": "", "base": base, "ext": ext, "fmt": fmt})
        elif fmt == "dxf":
            # Flat patterns: one DXF per sheet-metal component, named after it
            comps, g_skipped = _sheet_metal_components(entities, recurse)
            skipped.extend("[{}] {}".format(group_name, s) for s in g_skipped)
            if not comps:
                skipped.append("[{}] no sheet-metal components".format(group_name))
                continue
            rel_dir = _safe_name(group_name) if subfolder else ""
            for comp in comps:
                base = _safe_name(comp.name).strip("_")
                if prefix:
                    base = prefix + "_" + base
                if suffix:
                    base = base + "_" + suffix
                jobs.append({"group": group_name, "kind": "flat", "comp": comp,
                             "rel_dir": rel_dir, "base": base, "ext": ext, "fmt": fmt})
        else:
            plan, g_skipped = _plan_separate(
                entities, want_solid, want_surf, want_sm, visible_only, recurse,
                inc_comp, prefix, suffix, once, config_names)
            skipped.extend("[{}] {}".format(group_name, s) for s in g_skipped)
            if not plan:
                skipped.append("[{}] no bodies matched the filters".format(group_name))
                continue
            rel_dir = _safe_name(group_name) if subfolder else ""
            for comp, body_idx, body_name, base in plan:
                jobs.append({"group": group_name, "kind": SEPARATE, "comp": comp,
                             "body_idx": body_idx, "body_name": body_name,
                             "rel_dir": rel_dir, "base": base, "ext": ext, "fmt": fmt})

    if not jobs:
        msg_parts = ["Nothing to export: no bodies (or sheet-metal components for DXF) "
                     "matched the selected filters."]
        if skipped:
            msg_parts.append("Skipped:\n" + "\n".join("  " + s for s in skipped))
        result["skipped"] = skipped
        result["errors"] = [msg_parts[0]]
        if interactive:
            ui.messageBox("\n\n".join(msg_parts))
        return result

    # Keep every output path unique
    used = set()
    for job in jobs:
        base, n = job["base"], 2
        while (job["rel_dir"].lower(), (base + job["ext"]).lower()) in used:
            base = "{}_{}".format(job["base"], n)
            n += 1
        used.add((job["rel_dir"].lower(), (base + job["ext"]).lower()))
        job["base"] = base

    if folder:
        folder = os.path.abspath(folder)
        try:
            os.makedirs(folder, exist_ok=True)
        except Exception as exc:
            result["errors"] = ["Could not create folder {}: {}".format(folder, exc)]
            return result
    elif interactive:
        folder = _pick_output_folder(_read_state(design).get("folder", ""))
    if not folder:
        result["errors"] = ["No output folder given."]
        return result
    result["folder"] = folder
    try:
        _write_state(design, {"folder": folder})
    except Exception:
        pass

    for job in jobs:
        job["path"] = os.path.join(folder, job["rel_dir"], job["base"] + job["ext"])

    conflicts = [j for j in jobs if os.path.exists(j["path"])]
    if not interactive or overwrite is not None:
        overwrite = True if overwrite is None else bool(overwrite)
        conflicts = []
    else:
        overwrite = True
    if conflicts:
        conflict_names = "\n".join(
            "  " + os.path.relpath(j["path"], folder) for j in conflicts[:40])
        if len(conflicts) > 40:
            conflict_names += "\n  ... and {} more".format(len(conflicts) - 40)
        answer = ui.messageBox(
            "{} file(s) already exist:\n{}\n\nOverwrite all?".format(
                len(conflicts), conflict_names),
            "Overwrite?",
            adsk.core.MessageBoxButtonTypes.YesNoButtonType,
            adsk.core.MessageBoxIconTypes.QuestionIconType
        )
        overwrite = (answer == adsk.core.DialogResults.DialogYes)

    exported = {}      # group name -> [relative file paths]
    errors   = []
    cancelled = False
    total = len(jobs)

    # STEP/IGES/SAT go through one temporary document holding only the bodies
    # of the current file - much faster than having Fusion translate the whole
    # component or design. Those files run last, so the design stays the
    # active document while the others export and while bodies are copied.
    for job in jobs:
        job["temp"] = job["kind"] != "flat" and job["fmt"] in TEMP_DOC_FORMATS
    jobs.sort(key=lambda j: j["temp"])      # stable: keeps the order otherwise
    session = _TempDocSession()

    progress = None
    try:
        if interactive:
            progress = ui.createProgressDialog()
        if progress:
            progress.isCancelButtonShown = True
            progress.show("Exporting Bodies", "Preparing export...", 0, total, 0)
            _do_events()
    except Exception:
        progress = None

    try:
        for idx, job in enumerate(jobs):
            _do_events()
            if progress and progress.wasCancelled:
                cancelled = True
                break

            path = job["path"]
            rel  = os.path.relpath(path, folder)
            if progress:
                progress.progressValue = idx
                progress.message = "[{}] file {} of {}:\n{}".format(
                    job["group"], idx + 1, total, rel)
            _do_events()

            if os.path.exists(path):
                if not overwrite:
                    skipped.append("{} (not overwritten)".format(rel))
                    continue
                try:
                    os.remove(path)
                except Exception as exc:
                    errors.append("{}: could not remove: {}".format(rel, exc))
                    continue
            else:
                try:
                    os.makedirs(os.path.dirname(path), exist_ok=True)
                except Exception as exc:
                    errors.append("{}: could not create folder: {}".format(rel, exc))
                    continue

            try:
                if job["temp"]:
                    if session.doc is None:
                        # Copy the bodies of every remaining file now, while
                        # the design is still the active document
                        _prepare_temp_items(jobs, errors)
                    if not job.get("items"):
                        errors.append("{}: no bodies could be copied".format(rel))
                        continue
                    ok = session.export(job["items"], path, job["fmt"], job["root_name"])
                elif job["kind"] == "flat":
                    ok = _export_flat_pattern(design.exportManager, job["comp"], path, *dxf_opts)
                else:
                    ok = _export_separate_body(design.exportManager, job["comp"],
                                               job["body_idx"], path, job["fmt"])
                if ok and not os.path.exists(path):
                    errors.append("{}: Fusion reported success but wrote no file".format(rel))
                elif ok:
                    exported.setdefault(job["group"], []).append(rel)
                    if split_bodies and job["fmt"] == "step":
                        if progress:
                            progress.message = "Naming bodies in {}...".format(rel)
                        _do_events()
                        try:
                            _split_step_bodies(path, force=(job["kind"] == SEPARATE))
                        except Exception as exc:
                            errors.append("{}: exported, but body naming failed: {}".format(
                                rel, exc))
                else:
                    errors.append("{}: execute() returned False".format(rel))
            except Exception as exc:
                errors.append("{}: {}".format(rel, exc))
            _do_events()

            if progress:
                progress.progressValue = idx + 1
    finally:
        for problem in sorted(set(session.style_errors))[:10]:
            errors.append("Appearance/material not copied - {}".format(problem))
        try:
            session.close()
        except Exception as exc:
            errors.append("Could not close the temporary export document: {}".format(exc))
        if progress:
            try:
                progress.hide()
            except Exception:
                pass
            progress = None
        _do_events()

    parts = []
    if cancelled:
        parts.append("Export cancelled by user.")
    if exported:
        n_files = sum(len(v) for v in exported.values())
        lines = []
        for group_name, files in exported.items():
            lines.append("{} ({} file{}):".format(
                group_name, len(files), "" if len(files) == 1 else "s"))
            lines.extend("  " + f for f in files[:25])
            if len(files) > 25:
                lines.append("  ... and {} more".format(len(files) - 25))
        parts.append("Exported {} file(s) to:\n{}\n\n{}".format(
            n_files, folder, "\n".join(lines)))
    if skipped:
        parts.append("Skipped {}:\n{}".format(
            len(skipped), "\n".join("  " + s for s in skipped)))
    if errors:
        parts.append("Errors:\n" + "\n".join("  " + e for e in errors))
    if interactive:
        ui.messageBox("\n\n".join(parts) or "Nothing exported.")
    result.update({"ok": bool(exported) and not errors and not cancelled,
                   "exported": exported, "skipped": skipped, "errors": errors,
                   "cancelled": cancelled})
    return result


def _prepare_temp_items(jobs, errors):
    """Copies of the bodies for every file that goes through the temporary
    document: Separate in the body's own component coordinates (as Fusion
    exported a component before), Combined placed in the design with one
    component per source component."""
    for job in jobs:
        if not job.get("temp") or "items" in job:
            continue
        try:
            if job["kind"] == COMBINED:
                items, unverified = _combined_items(job["keep"])
                if unverified:
                    errors.append("[{}] position could not be verified for: {}".format(
                        job["group"], ", ".join(sorted(set(unverified)))))
                job["items"] = items
                job["root_name"] = job["base"]
            else:
                body = job["comp"].bRepBodies.item(job["body_idx"])
                job["items"] = [(None, [(body.name, _local_copy(body)) + _body_style(body)], [],
                                 job["comp"].material)]
                job["root_name"] = job["comp"].name
        except Exception as exc:
            job["items"] = []
            errors.append("[{}] could not copy bodies: {}".format(job["group"], exc))
