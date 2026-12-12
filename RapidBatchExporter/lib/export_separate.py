"""Separate output: one file per body. Repeated instances of a component are
exported once."""
import adsk.core
import adsk.fusion

from .common import _safe_name, _as_component, _child_occurrences


def _native_index(comp, native_body):
    for j in range(comp.bRepBodies.count):
        if comp.bRepBodies.item(j).entityToken == native_body.entityToken:
            return j
    return -1


def _config_label(occ):
    """Configuration name of an instance, or "" if it isn't a configuration.
    The row is usually named like the design plus the variant, e.g.
    "V2 Leg Core (9.5mm)" in design "V2 Leg Core": then just "9.5mm"."""
    try:
        if not occ or not occ.isConfiguration:
            return ""
        row = occ.configurationRow
        name = row.name if row else ""
        data_file = occ.configuredDataFile
        design_name = data_file.name if data_file else ""
    except Exception:
        return ""
    if design_name and name.startswith(design_name):
        rest = name[len(design_name):].strip(" -_")
        if rest.startswith("(") and rest.endswith(")"):
            rest = rest[1:-1].strip()
        if rest:
            return rest
    return name


def _base_name(comp, native_body, inc_comp, prefix, suffix, config=""):
    body_safe = _safe_name(native_body.name)
    base_name = "{}_{}".format(_safe_name(comp.name), body_safe) if inc_comp else body_safe
    # Configuration name, unless the component name in the file already shows it
    if config and not (inc_comp and config in comp.name):
        base_name += "_" + _safe_name(config)
    if prefix:
        base_name = prefix + "_" + base_name
    if suffix:
        base_name = base_name + "_" + suffix
    return base_name


def _node_key(node):
    """One key per instance: the occurrence's full path, or "" for the root."""
    occ = adsk.fusion.Occurrence.cast(node)
    return occ.fullPathName if occ else ""


def _body_key(native_body):
    """One key per distinct body. Configurations of a component report the
    same entity token for their bodies although the geometry differs, so the
    (unique) component name is part of the key: each configuration is a body
    of its own, while instances of one configuration share it."""
    return (native_body.parentComponent.name, native_body.entityToken)


# ---------------------------------------------------------------------------
# Collect (comp, body_index) pairs - recurse only when recurse=True
# ---------------------------------------------------------------------------
def _plan_key(native_body, instance_path, once):
    """Key that decides what counts as a duplicate. With once, every instance
    of a body shares one key (exported once); without, only the same instance
    reached twice (selected and also inside a selected parent) does."""
    key = _body_key(native_body)
    return key if once else (instance_path,) + key


def _collect_bodies(node, want_solid, want_surf, want_sm, visible_only, inc_comp,
                    prefix, suffix, plan, pending_skips,
                    seen_nodes, seen_body_tokens, recurse, once, config_names):
    """Visibility is checked per instance. With once, a body is exported as
    soon as any visible instance of it is found, so a hidden first instance of
    a component doesn't hide its other, visible instances. Skip reasons wait
    in pending_skips (key -> text) until no instance of that body is used."""
    occ = adsk.fusion.Occurrence.cast(node)
    comp = node.component if occ else node
    if not comp:
        return
    key = _node_key(node)
    if key in seen_nodes:
        return
    seen_nodes.add(key)
    # Skip messages name the instance when each instance is its own file
    # (by its full path: nested instances can share a name like "Part:1")
    label = comp.name if once or not occ else occ.fullPathName.replace("+", "/")
    config = _config_label(occ) if config_names else ""

    bodies = node.bRepBodies
    for i in range(bodies.count):
        proxy_body = bodies.item(i)
        native_body = proxy_body.nativeObject if proxy_body.assemblyContext else proxy_body
        token = _plan_key(native_body, key, once)

        if token in seen_body_tokens:
            continue

        if native_body.isSheetMetal:
            keep = want_sm
            kind = "sheet metal"
        elif native_body.isSolid:
            keep = want_solid
            kind = "solid"
        else:
            keep = want_surf
            kind = "surface"

        if not keep:
            pending_skips[token] = "{}/{} ({})".format(label, native_body.name, kind)
            continue

        # Check this instance's visibility; another instance may still be visible
        if visible_only and not proxy_body.isVisible:
            pending_skips.setdefault(token, "{}/{} (hidden)".format(label, native_body.name))
            continue

        seen_body_tokens.add(token)
        pending_skips.pop(token, None)

        # Jobs refer to the body by its index in comp.bRepBodies
        native_idx = _native_index(comp, native_body)
        if native_idx != -1:
            plan.append((comp, native_idx, native_body.name,
                         _base_name(comp, native_body, inc_comp, prefix, suffix, config)))

    if recurse:
        occs = _child_occurrences(node)
        for j in range(occs.count if occs else 0):
            sub_occ = occs.item(j)
            if sub_occ:
                _collect_bodies(sub_occ, want_solid, want_surf, want_sm, visible_only, inc_comp,
                                prefix, suffix, plan, pending_skips,
                                seen_nodes, seen_body_tokens, recurse, once, config_names)


def _plan_separate(entities, want_solid, want_surf, want_sm, visible_only, recurse,
                   inc_comp, prefix, suffix, once=False, config_names=False):
    """Resolve a group's entities to bodies to export one by one: every
    selected instance, or with once each distinct body a single time.
    Returns (plan, skipped) with plan entries (comp, body_idx, body_name, base_name).
    """
    plan             = []
    skipped          = []
    pending_skips    = {}
    seen_sel_keys    = set()
    seen_nodes       = set()
    seen_body_tokens = set()
    top_components   = []

    for entity in entities:
        try:
            body = adsk.fusion.BRepBody.cast(entity)
            if body:
                # Explicitly selected bodies bypass the type/visibility filters
                native_body = body.nativeObject if body.assemblyContext else body
                comp = native_body.parentComponent
                token = _plan_key(native_body, _node_key(body.assemblyContext), once)
                if token in seen_body_tokens:
                    continue
                seen_body_tokens.add(token)
                body_idx = _native_index(comp, native_body)
                if body_idx == -1:
                    skipped.append("{}/{} (not found in native component)".format(
                        comp.name, native_body.name))
                    continue
                config = _config_label(body.assemblyContext) if config_names else ""
                plan.append((comp, body_idx, native_body.name,
                             _base_name(comp, native_body, inc_comp, prefix, suffix, config)))
            else:
                occ  = adsk.fusion.Occurrence.cast(entity)
                node = occ if occ else _as_component(entity)
                comp = occ.component if occ else node
                # Every selected instance counts, even of the same component
                if comp and _node_key(node) not in seen_sel_keys:
                    seen_sel_keys.add(_node_key(node))
                    top_components.append(node)
        except Exception as exc:
            skipped.append("(invalid selection: {})".format(exc))

    for node in top_components:
        _collect_bodies(node, want_solid, want_surf, want_sm, visible_only, inc_comp,
                        prefix, suffix, plan, pending_skips,
                        seen_nodes, seen_body_tokens, recurse, once, config_names)

    skipped.extend(pending_skips.values())
    return plan, skipped


def _export_separate_body(export_mgr, comp, body_idx, filepath, fmt):
    """Export one body to a mesh file (3MF/STL/OBJ). These exports take the
    body itself, so nothing needs to be hidden. STEP/IGES/SAT go through the
    temporary document instead. Returns export_mgr.execute()'s result."""
    body = comp.bRepBodies.item(body_idx)
    if fmt == "3mf":
        opts = export_mgr.createC3MFExportOptions(body, filepath)
    elif fmt == "stl":
        opts = export_mgr.createSTLExportOptions(body, filepath)
    elif fmt == "obj":
        opts = export_mgr.createOBJExportOptions(body, filepath)
    else:
        raise ValueError("format {} is exported through the temporary document".format(fmt))
    return export_mgr.execute(opts)
