"""Pre-flight check for the URDF export.

Runs the analysis part of the pipeline (tree walk, joint analysis, rigid merging, kinematic
tree build: no meshes, no files) and reports modelling issues that make the exported URDF
differ from what the user probably expects. Every issue links to a section of the
troubleshooting guide (guide/troubleshooting.html).
"""

import json

SEVERITY_ERROR = 'error'
SEVERITY_WARNING = 'warning'
SEVERITY_INFO = 'info'
_SEVERITY_ORDER = {SEVERITY_ERROR: 0, SEVERITY_WARNING: 1, SEVERITY_INFO: 2}

MAX_LISTED_ITEMS = 12


class PreflightIssue:
    """One finding of the pre-flight check."""
    def __init__(self, severity, code, title, detail, items=None, anchor=''):
        self.severity = severity
        self.code = code
        self.title = title
        self.detail = detail
        self.items = list(items or [])
        self.anchor = anchor or code.lower().replace('_', '-')

    def to_dict(self):
        return {
            'severity': self.severity,
            'code': self.code,
            'title': self.title,
            'detail': self.detail,
            'items': self.items,
            'anchor': self.anchor,
        }

    def __repr__(self):
        return f"<PreflightIssue {self.severity} {self.code}: {self.title}>"


class PreflightResult:
    """Issues plus the pipeline objects they were computed from."""
    def __init__(self, issues, walker=None, analyzer=None, joint_infos=None, resolver=None, builder=None):
        self.issues = sorted(issues, key=lambda i: _SEVERITY_ORDER.get(i.severity, 9))
        self.walker = walker
        self.analyzer = analyzer
        self.joint_infos = joint_infos
        self.resolver = resolver
        self.builder = builder

    def count(self, severity):
        return sum(1 for i in self.issues if i.severity == severity)

    @property
    def has_errors(self):
        return self.count(SEVERITY_ERROR) > 0

    def summary_line(self):
        e, w, n = self.count(SEVERITY_ERROR), self.count(SEVERITY_WARNING), self.count(SEVERITY_INFO)
        if not self.issues:
            return 'Pre-flight check passed: no issues found.'
        return f'Pre-flight check: {e} error(s), {w} warning(s), {n} note(s).'

    def to_json(self):
        return json.dumps({
            'summary': self.summary_line(),
            'issues': [i.to_dict() for i in self.issues],
        })

    def to_text(self):
        lines = [self.summary_line()]
        for i in self.issues:
            lines.append(f"[{i.severity.upper()}] {i.title}")
            lines.append(f"    {i.detail}")
            for it in i.items[:MAX_LISTED_ITEMS]:
                lines.append(f"      - {it}")
            if len(i.items) > MAX_LISTED_ITEMS:
                lines.append(f"      ... and {len(i.items) - MAX_LISTED_ITEMS} more")
            lines.append(f"    Guide: #{i.anchor}")
        return '\n'.join(lines)

    def to_html(self):
        """Compact HTML for a Fusion TextBoxCommandInput."""
        colors = {SEVERITY_ERROR: '#c0392b', SEVERITY_WARNING: '#b9770e', SEVERITY_INFO: '#2e86c1'}
        parts = [f'<div style="font-size:11px;line-height:1.35;"><b>{_esc(self.summary_line())}</b>']
        for i in self.issues:
            color = colors.get(i.severity, '#555')
            parts.append(
                f'<br/><span style="color:{color};"><b>{i.severity.upper()}</b></span> '
                f'{_esc(i.title)}'
            )
            if i.items:
                shown = ', '.join(_esc(x) for x in i.items[:4])
                more = f' (+{len(i.items) - 4} more)' if len(i.items) > 4 else ''
                parts.append(f'<br/>&nbsp;&nbsp;<i>{shown}{more}</i>')
        if self.issues:
            parts.append('<br/><br/>Click <b>Troubleshooting Guide</b> for details and fixes.')
        parts.append('</div>')
        return ''.join(parts)


def _esc(text):
    return (str(text).replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;'))


def _short(path):
    """Readable occurrence name from a Fusion full path ('A:1+B:1' -> 'A:1 > B:1')."""
    if not path:
        return '?'
    return str(path).replace('+', ' > ')


def _joint_label(joint):
    name = getattr(joint, 'name', 'joint')
    occ = None
    try:
        occ = getattr(joint, 'occurrenceOne', None)
    except Exception:
        occ = None
    where = getattr(occ, 'fullPathName', None) if occ is not None else None
    return f"{name} ({_short(where)})" if where else str(name)


def _motion_name(motion):
    obj_type = getattr(motion, 'objectType', '') or ''
    if obj_type:
        return obj_type.split('::')[-1].replace('JointMotion', '')
    return str(getattr(motion, 'jointType', 'unknown'))


def _iter_raw_joints(root_component):
    for attr in ('allJoints', 'allAsBuiltJoints'):
        try:
            coll = getattr(root_component, attr, None)
            if coll is None:
                continue
            for j in coll:
                yield j
        except Exception:
            continue


def collect_issues(root_component, walker, analyzer, joint_infos, resolver, builder, selected_root_occ=None):
    """Inspect pipeline results and the raw design and return a list of PreflightIssue."""
    issues = []
    links = list(getattr(builder, 'links', []) or [])
    joints = list(getattr(builder, 'joints', []) or [])
    link_by_name = {l.name: l for l in links}

    # ---------------------------------------------------------------
    # 1. Kinematic content
    # ---------------------------------------------------------------
    motion_joints = [j for j in joints if j.joint_type != 'fixed']
    if not motion_joints:
        issues.append(PreflightIssue(
            SEVERITY_ERROR, 'NO_MOTION_JOINTS',
            'No moving joints will be exported',
            'Only joints made between two Joint Origins become URDF joints. The model would export '
            'as a rigid body.',
            anchor='joint-origins'))

    # Motion joints that are ignored because they are not made between two Joint Origins
    ignored, broken, suppressed = [], [], []
    for j in _iter_raw_joints(root_component):
        try:
            if j.isSuppressed:
                suppressed.append(_joint_label(j))
                continue
        except Exception:
            broken.append(str(getattr(j, 'name', 'joint')))
            continue
        try:
            motion = j.jointMotion
        except Exception:
            broken.append(_joint_label(j))
            continue
        if motion is None:
            continue
        try:
            is_rigid = analyzer._is_rigid_joint(motion)
        except Exception:
            is_rigid = False
        if is_rigid:
            continue
        try:
            two_jos = analyzer._is_between_two_joint_origins(j)
        except Exception:
            two_jos = False
        if not two_jos:
            ignored.append(f"{_joint_label(j)}: {_motion_name(motion)}")
    if ignored:
        issues.append(PreflightIssue(
            SEVERITY_WARNING, 'IGNORED_MOTION_JOINTS',
            f'{len(ignored)} moving joint(s) are ignored (not made between two Joint Origins)',
            'These joints use faces, edges or points. Recreate them between two Joint Origins, with '
            'the blue Z axis along the motion axis.',
            items=ignored, anchor='joint-origins'))
    if broken:
        issues.append(PreflightIssue(
            SEVERITY_WARNING, 'BROKEN_JOINTS',
            f'{len(broken)} joint(s) could not be read and are skipped',
            'These joints have a broken reference (missing occurrence or geometry). Check the timeline '
            'for errors.',
            items=broken, anchor='broken-joints'))
    if suppressed:
        issues.append(PreflightIssue(
            SEVERITY_INFO, 'SUPPRESSED_JOINTS',
            f'{len(suppressed)} suppressed joint(s) are skipped',
            'Suppressed joints are not exported and do not merge parts.',
            items=suppressed, anchor='broken-joints'))

    continuous = [j.name for j in motion_joints if j.joint_type == 'continuous']
    if continuous:
        issues.append(PreflightIssue(
            SEVERITY_INFO, 'CONTINUOUS_JOINTS',
            f'{len(continuous)} revolute joint(s) without limits export as continuous',
            'Set rotation limits on the Fusion joint if the joint must not spin freely.',
            items=continuous, anchor='joint-limits'))

    # Moving links without geometry
    empty_moving = [j.child_link for j in motion_joints
                    if j.child_link in link_by_name
                    and not link_by_name[j.child_link].bodies
                    and not getattr(link_by_name[j.child_link], 'is_virtual', False)]
    if empty_moving:
        issues.append(PreflightIssue(
            SEVERITY_WARNING, 'EMPTY_MOVING_LINKS',
            f'{len(empty_moving)} moving link(s) have no bodies',
            'The joint moves a link without geometry or mass. Check that the Joint Origin sits on the '
            'component that should move.',
            items=empty_moving, anchor='empty-links'))

    # ---------------------------------------------------------------
    # 2. Base link
    # ---------------------------------------------------------------
    base_node = getattr(walker, 'base_node', None)
    base_is_root = base_node is None or getattr(base_node, 'full_path', 'root') == 'root'
    if selected_root_occ is None and base_is_root:
        issues.append(PreflightIssue(
            SEVERITY_INFO, 'BASE_IS_ASSEMBLY_ROOT',
            'No grounded component: base_link is the assembly root',
            'Parts rigidly jointed to the root origin form base_link. Ground the chassis, or pick it '
            'as Root Component, to make the base explicit.',
            anchor='base-link'))
    base_link = link_by_name.get('base_link')
    if base_link is not None and not base_link.bodies:
        issues.append(PreflightIssue(
            SEVERITY_WARNING, 'BASE_EMPTY',
            'base_link has no bodies',
            'Nothing is rigidly attached to the base, so base_link has no mesh and no mass.',
            anchor='base-link'))
    promoted = getattr(builder, 'promoted_root', None)
    if promoted:
        issues.append(PreflightIssue(
            SEVERITY_INFO, 'BASE_PROMOTED',
            f"'{promoted}' was used as base_link",
            'The selected or default base drives no joint, so the only chain root became base_link.',
            anchor='base-link'))
    blocked_root = [entry for entry in getattr(resolver, 'merge_log', [])
                    if entry.startswith('[BLOCKED] Sibling/unrelated node')]
    if blocked_root:
        items = []
        for entry in blocked_root:
            try:
                items.append(_short(entry.split("'")[1]))
            except Exception:
                items.append(entry)
        issues.append(PreflightIssue(
            SEVERITY_WARNING, 'ROOT_JOINTS_OUTSIDE_BASE',
            f'{len(items)} part(s) rigidly jointed to the assembly root are not part of the selected base',
            'With a Root Component selected, only that component and its children form base_link. '
            'Joint these parts to the base component instead of the root origin.',
            items=items, anchor='base-link'))

    # ---------------------------------------------------------------
    # 3. Tree structure
    # ---------------------------------------------------------------
    attached = list(getattr(builder, 'attached_roots', []) or [])
    if attached:
        issues.append(PreflightIssue(
            SEVERITY_WARNING, 'DETACHED_SUBTREES',
            f'{len(attached)} sub-tree(s) were not connected to base_link and are attached with a fixed joint',
            'A URDF must be one tree. These parts drive joints but nothing joints them to the base. '
            'They are fixed to base_link at their current position.',
            items=attached, anchor='detached-subtrees'))

    folded = [(src, dst) for src, dst in (getattr(builder, 'folded_links', []) or [])]
    folded_base = [src for src, dst in folded if dst == 'base_link']
    folded_other = [f"{src} -> {dst}" for src, dst in folded if dst != 'base_link']
    if folded_base:
        issues.append(PreflightIssue(
            SEVERITY_WARNING, 'UNJOINTED_IN_BASE',
            f'{len(folded_base)} component(s) have no joints and are welded to base_link',
            'Fine for static parts. If one of them should move, or belongs to a moving link, give it '
            'a joint.',
            items=folded_base, anchor='unjointed-components'))
    if folded_other:
        issues.append(PreflightIssue(
            SEVERITY_INFO, 'UNJOINTED_IN_LINK',
            f'{len(folded_other)} component(s) without joints are welded to their parent link',
            'They are inside a moving sub-assembly and move with its link.',
            items=folded_other, anchor='unjointed-components'))

    omitted = list(getattr(builder, 'omitted_links', []) or [])
    if omitted:
        issues.append(PreflightIssue(
            SEVERITY_WARNING, 'OMITTED_COMPONENTS',
            f'{len(omitted)} component(s) are not in the URDF',
            'They are outside the selected Root Component and not jointed to it.',
            items=omitted, anchor='omitted-components'))

    # ---------------------------------------------------------------
    # 4. Rigid joints and groups
    # ---------------------------------------------------------------
    reversed_merges = list(getattr(resolver, 'reversed_merges', []) or [])
    if reversed_merges:
        issues.append(PreflightIssue(
            SEVERITY_INFO, 'MOVES_WITH_LINK',
            f'{len(reversed_merges)} part(s) rigidly jointed to a moving link move with it',
            'Rigid joints to the moving side of a joint put the part into that moving link.',
            items=[f"{_short(a)} -> {_short(b)}" for a, b in reversed_merges], anchor='rigid-merging'))

    unresolved = list(getattr(resolver, 'unresolved_blocks', []) or [])
    if unresolved:
        issues.append(PreflightIssue(
            SEVERITY_WARNING, 'RIGID_ACROSS_JOINT',
            f'{len(unresolved)} rigid joint(s) connect a moving link to a static part',
            'A rigid joint ties a part on the moving side of a joint to a part that is already fixed '
            'elsewhere. The rigid joint is ignored, so the URDF can move where Fusion cannot.',
            items=[f"{_short(a)} <-> {_short(b)}" for a, b, _ in unresolved], anchor='rigid-across-joint'))

    # ---------------------------------------------------------------
    # 5. End-effector frames
    # ---------------------------------------------------------------
    ee = [f"{getattr(ji, 'name', 'ee')} (on {_short(getattr(ji, 'parent_link_path', ''))})"
          for ji in (joint_infos or []) if getattr(ji, 'is_end_effector', False)]
    if ee:
        issues.append(PreflightIssue(
            SEVERITY_INFO, 'END_EFFECTOR_FRAMES',
            f'{len(ee)} unused Joint Origin(s) export as fixed frames',
            "Joint Origins that aren't part of a joint become end-effector or reference frames. End a "
            "Joint Origin's name with _exclude to skip it.",
            items=ee, anchor='end-effectors'))

    return issues


def run_preflight(root_component, selected_root_occ=None, selected_base_jo=None, naming_pattern=None):
    """Run the analysis pipeline (no meshes, no files) and collect issues."""
    from .tree_walker import AssemblyTreeWalker
    from .joint_analyzer import JointAnalyzer
    from .rigid_resolver import RigidGroupResolver
    from .kinematic_builder import KinematicTreeBuilder

    walker = AssemblyTreeWalker(root_component, selected_base_occ=selected_root_occ)
    walker.walk()

    analyzer = JointAnalyzer(root_component, tree_nodes=walker.all_nodes)
    joint_infos = analyzer.analyze_all(selected_base_origin=selected_base_jo)

    protected = {ji.child_link_path for ji in joint_infos if ji.child_link_path}
    resolver = RigidGroupResolver(root_component, walker.all_nodes, base_node=walker.base_node,
                                  protected_paths=protected)
    resolver.resolve()

    builder = KinematicTreeBuilder(walker.all_nodes, joint_infos, base_node=walker.base_node,
                                   naming_pattern=naming_pattern)
    builder.build()

    issues = collect_issues(root_component, walker, analyzer, joint_infos, resolver, builder,
                            selected_root_occ=selected_root_occ)
    return PreflightResult(issues, walker, analyzer, joint_infos, resolver, builder)
