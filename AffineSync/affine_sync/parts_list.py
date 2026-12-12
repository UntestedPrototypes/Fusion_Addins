"""The AFFiNE parts list of a design (runs inside Fusion only).

Works like Fusion's structured Bill of Materials: every component is a part
unless it is left out, and the same overrides exist:

  Remove from this parent   leave this row (and what's below it) out here only
  Hide children             sync the component, but not its sub-components
  Remove from all           leave the component (and what's below it) out
                            everywhere
  Reset to CAD              undo "Remove from this parent" on this row;
                            global overrides go back with "None"

Every part also needs a type (MECH-, ELEC-, FW-: the Part ID prefix) before it
is synced; there is no default. A type set on a component is inherited by
everything below it, unless a child sets its own. Parts whose name already
starts with a Part ID ("MECH-001 Bracket") or that already have a Part ID in
AFFiNE need none. The main assembly (the design's top component) has no type
and is never synced as a part; its sub-components are.

The choices are stored in the design as attributes, so they are saved and
shared with it:
  component  AffineSync/list    "remove" | "hide_children"
  component  AffineSync/prefix  type of this part: its ID prefix (required)
  occurrence AffineSync/removed "1" on each occurrence of a child inside its
                                parent component ("Remove from this parent")
  design     AffineSync/model   "list" once the design uses this list
  design     AffineSync/skip_empty "0" when parts without a body are synced
                                too (default: they are skipped)

Parts without a body of their own (pure assemblies/containers) are skipped by
default; their sub-components are still listed and synced. A part set to
"Hide children" counts as a part even without a body (a bought assembly).

Designs set up with the older "Track components" dialog (AffineSync/track on
the chosen components) are read the old way until the list is opened once;
`migrate` then turns their choice into list overrides.
"""
import adsk.core
import adsk.fusion

GROUP = 'AffineSync'
A_LIST, A_PREFIX, A_REMOVED, A_MODEL, A_TRACK = 'list', 'prefix', 'removed', 'model', 'track'
A_SKIP_EMPTY = 'skip_empty'
REMOVE, HIDE = 'remove', 'hide_children'


def _get(entity, name):
    a = entity.attributes.itemByName(GROUP, name)
    return a.value if a else None


def _set(entity, name, value):
    a = entity.attributes.itemByName(GROUP, name)
    if value is None:
        if a:
            a.deleteMe()
    elif a is None:
        entity.attributes.add(GROUP, name, value)
    elif a.value != value:
        a.value = value


def is_legacy(design):
    """Set up with the old Track dialog and not converted yet."""
    if _get(design, A_MODEL):
        return False
    return any(_get(c, A_TRACK) is not None for c in design.allComponents)


def uses_affine(design):
    """True when the design was ever set up for AFFiNE (list or old tracking)."""
    return bool(_get(design, A_MODEL)) or is_legacy(design)


def skip_empty(design):
    """Skip parts without a body (default on)."""
    return _get(design, A_SKIP_EMPTY) != '0'


def set_skip_empty(design, on):
    migrate(design)
    _set(design, A_SKIP_EMPTY, None if on else '0')


def has_body(comp):
    return comp.bRepBodies.count + comp.meshBodies.count > 0


def component_type(comp):
    """The chosen type (ID prefix like "MECH-") of a part, or None."""
    return _get(comp, A_PREFIX) or _get(comp, A_TRACK) or None


def _children(comp):
    """Direct sub-components of `comp`, grouped like the structured BOM:
    [(child component, [its native occurrences under comp])]."""
    groups, order = {}, []
    occs = comp.occurrences
    for i in range(occs.count):
        o = occs.item(i)
        c = o.component
        if c.id not in groups:
            groups[c.id] = (c, [])
            order.append(c.id)
        groups[c.id][1].append(o)
    return [groups[k] for k in order]


def rows(design):
    """All rows of the structured list, depth first:
    {'id', 'depth', 'comp', 'occs', 'qty', 'state', 'parent'} where state is
    'synced', 'removed_here', 'removed_all', 'hidden_children', 'no_body'
    (skipped, but its children are listed) or 'top' (the main assembly).
    Children of a removed or hidden row are not listed (like Fusion's BOM).
    Each row also has 'own_type' (set on it), 'inherited' (from above) and
    'type' (the one that applies)."""
    out = []
    legacy = is_legacy(design)
    skip = skip_empty(design)
    tracked = {c.id for c in design.allComponents if _get(c, A_TRACK) is not None} if legacy else None

    def visit(comp, occs, depth, path, parent, inherited):
        rid = '/'.join(path)
        if depth == 0:
            state = 'top'                   # the main assembly is never a part
        elif occs and all(_get(o, A_REMOVED) for o in occs):
            state = 'removed_here'
        elif legacy:
            state = 'synced' if comp.id in tracked else 'removed_all'
        else:
            mode = _get(comp, A_LIST)
            state = {REMOVE: 'removed_all', HIDE: 'hidden_children'}.get(mode, 'synced')
        if state == 'synced' and skip and not has_body(comp):
            state = 'no_body'
        own = component_type(comp) if depth else None
        effective = own or inherited
        out.append({'id': rid, 'depth': depth, 'comp': comp, 'occs': occs,
                    'qty': len(occs) or 1, 'state': state, 'parent': parent,
                    'own_type': own, 'inherited': inherited, 'type': effective})
        if legacy:
            # Old tracking had no "hide": walk everything, below untracked too.
            if state == 'removed_here':
                return
        elif state not in ('synced', 'no_body', 'top'):
            return
        for child, child_occs in _children(comp):
            visit(child, child_occs, depth + 1, path + [child.id], comp, effective)

    root = design.rootComponent
    visit(root, [], 0, [root.id], None, None)
    return out


def parts(design, all_rows=None):
    """The components that sync, each once, in list order:
    [(component, parent component or None, total quantity, type or None)].
    Pass `all_rows` (from rows()) to avoid walking the design again."""
    seen, order = {}, []
    qty_of = {}
    mult = {}                       # row id -> total quantity of that row
    for r in (all_rows if all_rows is not None else rows(design)):
        parent_id = r['id'].rsplit('/', 1)[0] if '/' in r['id'] else None
        total = r['qty'] * (mult.get(parent_id, 1) if parent_id else 1)
        mult[r['id']] = total
        if r['state'] not in ('synced', 'hidden_children'):
            continue
        cid = r['comp'].id
        if cid not in seen:
            seen[cid] = (r['comp'], r['parent'], r['type'])
            order.append(cid)
        qty_of[cid] = qty_of.get(cid, 0) + total
    return [(seen[c][0], seen[c][1], qty_of[c], seen[c][2]) for c in order]


def find_row(design, row_id):
    return next((r for r in rows(design) if r['id'] == row_id), None)


def apply(design, row_id, op):
    """Change one row. op: remove_here | hide_children | remove_all | none |
    reset. Returns '' or a message why it couldn't be done."""
    migrate(design)
    r = find_row(design, row_id)
    if r is None:
        return 'That row is no longer in the design. Refresh the list.'
    if r['depth'] == 0:
        return 'The main assembly is not a part; its options apply to the parts below it.'
    comp = r['comp']
    try:
        if op == 'remove_here':
            if not r['occs']:
                return 'The top component has no parent to remove it from.'
            for o in r['occs']:
                _set(o, A_REMOVED, '1')
        elif op == 'hide_children':
            _set(comp, A_LIST, HIDE)
        elif op == 'remove_all':
            _set(comp, A_LIST, REMOVE)
        elif op == 'none':                  # global override back to none
            _set(comp, A_LIST, None)
        elif op == 'reset':
            # This row's own choice only ("removed here"); a global override
            # affects other rows too and is undone with "None".
            for o in r['occs']:
                _set(o, A_REMOVED, None)
        else:
            return f'Unknown option {op}.'
    except Exception as e:
        # Linked (external) components can't be changed from here.
        return (f'"{comp.name}" can\'t be changed here ({e}). If it is linked from '
                'another file, change it in that file.')
    return ''


def set_type(design, row_id, prefix, below=False):
    """Set the type of a row's part, or (below=True) of it and every listed
    part under it. Returns (number changed, message about failures)."""
    migrate(design)
    all_rows = rows(design)
    if any(r['id'] == row_id and r['depth'] == 0 for r in all_rows):
        return 0, 'The main assembly has no type; set it on the parts below it.'
    targets = [r for r in all_rows if r['id'] == row_id or
               (below and r['id'].startswith(row_id + '/'))]
    targets = [r for r in targets if r['state'] in ('synced', 'hidden_children')
               or r['id'] == row_id]
    if not targets:
        return 0, 'That row is no longer in the design. Refresh the list.'
    done, failed, seen = 0, [], set()
    for r in targets:
        comp = r['comp']
        if comp.id in seen:
            continue
        seen.add(comp.id)
        try:
            if _get(comp, A_PREFIX) != (prefix or None):
                _set(comp, A_PREFIX, prefix or None)
                done += 1
        except Exception:
            failed.append(comp.name)
    msg = ''
    if failed:
        msg = (f'Type not set for {len(failed)} linked component(s) (e.g. "{failed[0]}"); '
               'set it in their own file.')
    return done, msg


def migrate(design):
    """Turn old "Track components" choices into list overrides, once.
    Untracked components without tracked components below them become
    "Remove from all"; untracked ones with tracked components below stay in
    (the list has no "skip this but keep its children")."""
    if _get(design, A_MODEL):
        return False
    if not is_legacy(design):
        _set(design, A_MODEL, 'list')
        return False
    tracked = {c.id for c in design.allComponents if _get(c, A_TRACK) is not None}
    memo = {}

    def has_tracked_below(comp):
        if comp.id not in memo:
            memo[comp.id] = False
            memo[comp.id] = any(child.id in tracked or has_tracked_below(child)
                                for child, _ in _children(comp))
        return memo[comp.id]

    for c in design.allComponents:
        prefix = _get(c, A_TRACK)
        try:
            if prefix is not None:
                if prefix:
                    _set(c, A_PREFIX, prefix)
                _set(c, A_TRACK, None)
            elif not has_tracked_below(c):
                _set(c, A_LIST, REMOVE)
        except Exception:
            pass                            # linked component: leave as is
    _set(design, A_MODEL, 'list')
    return True
