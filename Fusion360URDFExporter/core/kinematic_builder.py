"""Kinematic tree builder for URDF generation.

Creates URDFLink and URDFJoint structures and applies type-based ordered naming.
"""

import re
from config.defaults import (
    CM_TO_M,
    JOINT_TYPE_REVOLUTE,
    JOINT_TYPE_PRISMATIC,
    DEFAULT_JOINT_NAMING_PATTERN
)
from .transform_utils import (
    pure_matrix_invert,
    pure_matrix_multiply,
    pure_matrix_to_rpy,
    get_world_transform_as_list,
    IDENTITY_16
)


class URDFLink:
    """Represents a rigid body link in the URDF."""
    def __init__(self, name):
        self.name = name
        self.visual_mesh_path = ""
        self.collision_mesh_path = ""
        self.mass = 0.0
        self.com = [0.0, 0.0, 0.0]
        self.inertia = {
            'ixx': 0.0, 'ixy': 0.0, 'ixz': 0.0,
            'iyy': 0.0, 'iyz': 0.0, 'izz': 0.0
        }
        self.bodies = []
        self.frame_world_transform = None  # 16-element flat list representing world frame in cm

    def __repr__(self):
        return f"<URDFLink '{self.name}' bodies={len(self.bodies)} mass={self.mass:.4f}>"


class URDFJoint:
    """Represents a kinematic joint in the URDF."""
    def __init__(self, name, joint_type):
        self.name = name
        self.joint_type = joint_type
        self.parent_link = ""
        self.child_link = ""
        self.origin_xyz = [0.0, 0.0, 0.0]
        self.origin_rpy = [0.0, 0.0, 0.0]
        self.axis = [0.0, 0.0, 1.0]
        self.limits = {}
        self.depth = 0
        self.chain = 1
        self.level = 1
        self.branch_name = ""

    def __repr__(self):
        return f"<URDFJoint '{self.name}' ({self.joint_type}): {self.parent_link} -> {self.child_link}>"


class _AttachmentInfo:
    """Minimal joint info for a fixed joint that attaches a detached sub-tree to base_link."""
    def __init__(self, world_frame_cm):
        self.world_frame_cm = list(world_frame_cm) if world_frame_cm else list(IDENTITY_16)
        self.axis = [0.0, 0.0, 1.0]
        self.child_link_path = None


class KinematicTreeBuilder:
    """Builds links and joints, redirects merged references, and applies naming rules."""
    def __init__(self, tree_nodes, joint_infos, base_node=None, base_origin_world_frame=None, naming_pattern=None):
        self.nodes = tree_nodes  # full_path -> OccurrenceNode
        self.joint_infos = joint_infos
        self.base_node = base_node or tree_nodes.get('root')
        self.base_origin_world_frame = base_origin_world_frame
        self.naming_pattern = naming_pattern or DEFAULT_JOINT_NAMING_PATTERN
        self.links = []
        self.joints = []
        self._link_map = {}      # path -> URDFLink
        # Report of structural fixes applied while building (consumed by the pre-flight check)
        self.attached_roots = []    # link names of detached sub-trees attached to base_link with a fixed joint
        self.folded_links = []      # (link_name, target_link_name) unjointed links welded into another link
        self.omitted_links = []     # link names dropped because they are outside the selected root component
        self.promoted_root = None   # link name promoted to base_link (single detached chain case)

    def build(self):
        """Construct links, map joints, and apply naming conventions."""
        self._create_links()
        self._create_joints()
        self._apply_naming_convention()
        return self.links, self.joints

    def _create_links(self):
        """Create URDFLink for every non-merged OccurrenceNode."""
        # 1. Create base_link for self.base_node
        base_node = self.base_node
        if base_node is None:
            base_node = self.nodes.get('root')

        if base_node:
            base_link = URDFLink('base_link')
            base_link.bodies = list(base_node.bodies)
            base_link.frame_world_transform = list(self.base_origin_world_frame or IDENTITY_16)
            self.links.append(base_link)
            self._link_map[base_node.full_path] = base_link
            self._link_map['root'] = base_link
            self._link_map['base_link'] = base_link

        used_names = {l.name for l in self.links}
        for path, node in self.nodes.items():
            if node.is_merged or node == base_node or path == 'root':
                continue

            link_name = self._sanitize_link_name(node.name)
            if link_name == 'base_link':
                link_name = 'base_part_link'

            # Disambiguate if link_name already exists in this assembly
            if link_name in used_names:
                branch_node = self._find_branch_node(node)
                branch_clean = self._clean_branch_name(branch_node.name) if branch_node else ""
                candidate = f"{branch_clean}_{link_name}" if branch_clean and not link_name.startswith(branch_clean) else link_name
                if candidate in used_names:
                    base_str = candidate[:-5] if candidate.endswith('_link') else candidate
                    k = 2
                    while f"{base_str}_{k}_link" in used_names:
                        k += 1
                    link_name = f"{base_str}_{k}_link"
                else:
                    link_name = candidate

            used_names.add(link_name)
            link = URDFLink(link_name)
            link.bodies = list(node.bodies)
            self.links.append(link)
            self._link_map[path] = link

        # Create virtual links for standalone end-effector JointOrigins
        for ji in self.joint_infos:
            if getattr(ji, 'is_end_effector', False):
                raw_name = getattr(ji, 'name', '') or 'ee'
                if raw_name.endswith('_joint'):
                    raw_name = raw_name[:-6]
                link_name = self._sanitize_link_name(raw_name)
                if link_name in used_names:
                    base_str = link_name[:-5] if link_name.endswith('_link') else link_name
                    k = 2
                    while f"{base_str}_{k}_link" in used_names:
                        k += 1
                    link_name = f"{base_str}_{k}_link"
                used_names.add(link_name)

                virtual_link = URDFLink(link_name)
                virtual_link.is_virtual = True
                virtual_link.bodies = []
                virtual_link.frame_world_transform = list(ji.world_frame_cm) if ji.world_frame_cm else None
                self.links.append(virtual_link)
                self._link_map[ji.child_link_path] = virtual_link

    def _create_joints(self):
        """Map JointInfo into URDFJoint, redirecting merged paths to their survivor link."""
        for ji in self.joint_infos:
            # Handle standalone end-effector joints
            if getattr(ji, 'is_end_effector', False):
                parent_node = self._resolve_unmerged_node(ji.parent_link_path)
                parent_link = self._link_map.get(parent_node.full_path) if parent_node else self._link_map.get('base_link')
                child_link = self._link_map.get(ji.child_link_path)

                if not parent_link or not child_link:
                    continue

                joint = URDFJoint(name=ji.name, joint_type='fixed')
                joint.parent_link = parent_link.name
                joint.child_link = child_link.name
                joint.origin_xyz = list(ji.origin_xyz)
                joint.origin_rpy = list(ji.origin_rpy)
                joint.axis = list(ji.axis)
                joint.depth = (parent_node.depth + 1) if parent_node else 1
                joint.limits = {}
                joint._joint_info = ji
                joint.is_end_effector = True
                self.joints.append(joint)
                continue

            # Resolve actual un-merged parent and child nodes
            parent_node = self._resolve_unmerged_node(ji.parent_link_path)
            child_node = self._resolve_unmerged_node(ji.child_link_path)

            if parent_node is None or child_node is None:
                continue

            # If parent and child were merged into the same link, this joint is internal to a rigid group
            if parent_node == child_node:
                continue

            parent_link = self._link_map.get(parent_node.full_path)
            child_link = self._link_map.get(child_node.full_path)

            if not parent_link or not child_link:
                continue

            # If child_link is base_link, invert parent/child so base_link is parent
            if child_link.name == 'base_link' and parent_link.name != 'base_link':
                parent_link, child_link = child_link, parent_link
                parent_node, child_node = child_node, parent_node

            joint = URDFJoint(name=ji.name, joint_type=ji.joint_type)
            joint.parent_link = parent_link.name
            joint.child_link = child_link.name
            joint.origin_xyz = list(ji.origin_xyz)
            joint.origin_rpy = list(ji.origin_rpy)
            joint.axis = list(ji.axis)
            joint.depth = child_node.depth
            joint.limits = {
                'lower': ji.limit_lower,
                'upper': ji.limit_upper,
                'effort': ji.limit_effort,
                'velocity': ji.limit_velocity
            }
            joint._joint_info = ji

            self.joints.append(joint)

        # If base_link drives no joint but there is exactly ONE detached chain, the user most likely
        # selected a container occurrence while the joints start at an inner base part (e.g. RobotArm/Base).
        # Promote that chain root to base_link and keep base_link's own geometry on it.
        base_link_in_joints = any(j.parent_link == 'base_link' for j in self.joints)
        if not base_link_in_joints and self.joints:
            candidates = self._detached_root_names()
            if len(candidates) == 1:
                true_root_link = next((l for l in self.links if l.name == candidates[0]), None)
                base_link_obj = next((l for l in self.links if l.name == 'base_link'), None)
                if true_root_link and base_link_obj:
                    if self.base_origin_world_frame:
                        true_root_link.frame_world_transform = list(self.base_origin_world_frame)
                    for b in base_link_obj.bodies:
                        if b not in true_root_link.bodies:
                            true_root_link.bodies.append(b)
                    old_name = true_root_link.name
                    self.promoted_root = old_name
                    true_root_link.name = 'base_link'
                    for j in self.joints:
                        if j.parent_link == old_name:
                            j.parent_link = 'base_link'
                        if j.child_link == old_name:
                            j.child_link = 'base_link'
                    for p, l in list(self._link_map.items()):
                        if l == true_root_link or l == base_link_obj:
                            self._link_map[p] = true_root_link
                    self.links = [l for l in self.links if l != base_link_obj]

        # A URDF must be a single tree. Any remaining sub-tree that is not reachable from base_link
        # (e.g. several wheel modules whose mounts are not jointed to the chassis) is attached to
        # base_link with a fixed joint at its current position instead of becoming an extra root.
        self._attach_detached_roots()

        # Propagate kinematic frames and compute relative joint origins
        self._compute_kinematic_frames()

        # Any link (other than base_link) not connected by a joint must NOT be
        # included in the joint chain/tree; instead, merge its geometry into the nearest
        # connected ancestor link (following rigid merges, not just the browser tree).
        connected_link_names = {j.child_link for j in self.joints} | {j.parent_link for j in self.joints}
        connected_link_names.add('base_link')
        links_to_remove = set()

        for link in list(self.links):
            if link.name in connected_link_names or getattr(link, 'is_virtual', False):
                continue

            orig_path = None
            for p, l in self._link_map.items():
                if l == link and p in self.nodes:
                    orig_path = p
                    break

            target_link = None
            outside_base = False
            if orig_path:
                node = self.nodes[orig_path]
                curr = node.parent
                visited = set()
                while curr is not None and curr not in visited:
                    visited.add(curr)
                    # If base_node is a specific occurrence (not root), do not merge top-level root siblings into base_link!
                    if curr.full_path == 'root' and self.base_node and self.base_node.full_path != 'root':
                        outside_base = True
                        break
                    surv = self._resolve_unmerged_node(curr.full_path) or curr
                    if surv.full_path == 'root' and self.base_node and self.base_node.full_path != 'root':
                        outside_base = True
                        break
                    cand = self._link_map.get(surv.full_path)
                    if cand and cand != link and cand.name in connected_link_names and cand in self.links:
                        target_link = cand
                        break
                    curr = surv.parent if surv is not None else None

            if target_link is not None:
                for b in link.bodies:
                    if b not in target_link.bodies:
                        target_link.bodies.append(b)
                links_to_remove.add(link)
                if link.bodies:
                    # Empty containers (sub-assembly occurrences, sketch-only components) are not worth reporting
                    self.folded_links.append((link.name, target_link.name))
            else:
                # Disconnected component without parent in the kinematic tree: omit from URDF links
                links_to_remove.add(link)
                if outside_base or link.bodies:
                    self.omitted_links.append(link.name)

        self.links = [l for l in self.links if l not in links_to_remove]

    def _detached_root_names(self):
        """Names of links that drive joints but are not reachable from base_link."""
        children = {j.child_link for j in self.joints}
        reachable = {'base_link'}
        changed = True
        while changed:
            changed = False
            for j in self.joints:
                if j.parent_link in reachable and j.child_link not in reachable:
                    reachable.add(j.child_link)
                    changed = True
        names = []
        for j in self.joints:
            if j.parent_link not in children and j.parent_link not in reachable and j.parent_link not in names:
                names.append(j.parent_link)
        return names

    def _attach_detached_roots(self):
        if not any(l.name == 'base_link' for l in self.links):
            return
        for root_name in self._detached_root_names():
            link = next((l for l in self.links if l.name == root_name), None)
            if link is None:
                continue
            node = None
            for p, l in self._link_map.items():
                if l == link and p in self.nodes:
                    node = self.nodes[p]
                    break
            if link.frame_world_transform is None:
                occ = getattr(node, 'occurrence', None) if node else None
                try:
                    link.frame_world_transform = list(get_world_transform_as_list(occ)) if occ is not None else list(IDENTITY_16)
                except Exception:
                    link.frame_world_transform = list(IDENTITY_16)

            stem = link.name[:-5] if link.name.endswith('_link') else link.name
            joint = URDFJoint(name=f"{stem}_fixed_joint", joint_type='fixed')
            joint.parent_link = 'base_link'
            joint.child_link = link.name
            joint.depth = node.depth if node else 1
            joint.limits = {}
            joint.is_attachment = True
            joint._joint_info = _AttachmentInfo(link.frame_world_transform)
            self.joints.append(joint)
            self.attached_roots.append(link.name)

    def _resolve_unmerged_node(self, path):
        """Follow merged relationships to find the surviving parent OccurrenceNode."""
        if path not in self.nodes:
            # Check if path is root or base_link
            if path in ('root', 'base_link'):
                return self.base_node if self.base_node else self.nodes.get('root')
            return None

        node = self.nodes[path]
        if self.base_node and (path == 'root' or node == self.base_node):
            return self.base_node

        # Follow the rigid merge target recorded by RigidGroupResolver. Only fall back to the
        # occurrence-tree parent when no target is known (nodes merged without the resolver).
        visited = set()
        while node.is_merged and node not in visited:
            visited.add(node)
            target = getattr(node, 'merged_into', None)
            if target is not None:
                node = target
            elif node.parent is not None:
                node = node.parent
            else:
                break

        if self.base_node and (node == self.base_node or node.full_path == 'root'):
            return self.base_node

        return node

    def _natural_sort_key(self, s):
        """Natural alphanumeric sorting key (e.g. Leg_2 before Leg_10)."""
        return [int(text) if text.isdigit() else text.lower() for text in re.split(r'(\d+)', str(s))]

    def _clean_branch_name(self, raw_name):
        """Clean an occurrence or link name into a readable branch identifier."""
        if not raw_name or raw_name in ('root', 'base_link'):
            return 'chain'
        # Strip Fusion occurrence instance suffix, e.g. ':1', ':2'
        name = re.sub(r':\d+$', '', str(raw_name))
        # Strip version strings, e.g. ' v1', ' v2'
        name = re.sub(r'\s+v\d+$', '', name)
        # Strip trailing '_link' if present
        name = re.sub(r'_link$', '', name)
        # Replace non-alphanumeric chars with underscore
        name = re.sub(r'[^a-zA-Z0-9_]', '_', name)
        name = re.sub(r'_+', '_', name).strip('_').lower()
        return name or 'chain'

    def _find_branch_node(self, node):
        """Walk up occurrence parent hierarchy to find the top-level limb occurrence directly under root or base_node."""
        if not node:
            return None
        curr = node
        while curr and curr.parent:
            if curr.parent.full_path == 'root' or (self.base_node and curr.parent == self.base_node):
                return curr
            curr = curr.parent
        return curr

    def _get_joint_branch_name(self, joint):
        """Determine branch name for a joint from its child occurrence or link."""
        ji = getattr(joint, '_joint_info', None)
        child_node = None
        if ji and getattr(ji, 'child_link_path', None):
            child_node = self.nodes.get(ji.child_link_path)
        if not child_node:
            for path, link in self._link_map.items():
                if link.name == joint.child_link and path in self.nodes:
                    child_node = self.nodes[path]
                    break
        branch_node = self._find_branch_node(child_node)
        if branch_node:
            return self._clean_branch_name(branch_node.name)
        return self._clean_branch_name(joint.child_link)

    @staticmethod
    def _keeps_own_name(joint):
        return getattr(joint, 'is_end_effector', False) or getattr(joint, 'is_attachment', False)

    def _apply_naming_convention(self):
        """Apply joint naming convention indicating chain, level, and branch."""
        if not self.joints:
            return

        pattern = (self.naming_pattern or DEFAULT_JOINT_NAMING_PATTERN).strip()
        # Normalize any bracket typos (e.g. {branch_name], {chain), etc.)
        for key in ['branch_name', 'chain', 'level', 'type', 'joint', 'child_link', 'parent_link']:
            pattern = pattern.replace(f'[{key}]', f'{{{key}}}')
            pattern = pattern.replace(f'[{key})', f'{{{key}}}')
            pattern = pattern.replace(f'({key})', f'{{{key}}}')
            pattern = pattern.replace(f'{{{key})', f'{{{key}}}')
            pattern = pattern.replace(f'{{{key}]', f'{{{key}}}')

        # Check if legacy sequential type format is requested
        if pattern in ('{type}_{level}', '{type}_{counter}'):
            self._apply_legacy_naming_convention()
            return

        # -------------------------------------------------------------
        # 1. Topological Chain & Level Discovery
        # -------------------------------------------------------------
        kinematic_joints = [j for j in self.joints if not self._keeps_own_name(j)]
        ee_joints = [j for j in self.joints if self._keeps_own_name(j)]

        children_joints = {}
        for j in kinematic_joints:
            children_joints.setdefault(j.parent_link, []).append(j)

        child_link_names = {j.child_link for j in kinematic_joints}
        base_link_name = 'base_link' if any(j.parent_link == 'base_link' for j in kinematic_joints) else None
        if not base_link_name:
            candidates = [l for l in children_joints if l not in child_link_names]
            base_link_name = candidates[0] if candidates else None

        root_joints = list(children_joints.get(base_link_name, [])) if base_link_name else []

        # Sort root joints by natural sort order of branch name, then child link name
        root_joints.sort(key=lambda j: (
            self._natural_sort_key(self._get_joint_branch_name(j)),
            self._natural_sort_key(j.child_link)
        ))

        joint_meta = {}
        visited_joints = set()

        for chain_idx, rj in enumerate(root_joints, start=1):
            branch_name = self._get_joint_branch_name(rj)
            queue = [(rj, 1)]  # (joint, level)
            while queue:
                curr_j, level = queue.pop(0)
                if curr_j in visited_joints:
                    continue
                visited_joints.add(curr_j)
                joint_meta[curr_j] = {
                    'chain': chain_idx,
                    'level': level,
                    'branch_name': branch_name
                }
                next_joints = children_joints.get(curr_j.child_link, [])
                next_joints_sorted = sorted(next_joints, key=lambda j: self._natural_sort_key(j.child_link))
                for nj in next_joints_sorted:
                    if nj not in visited_joints:
                        queue.append((nj, level + 1))

        # Handle any remaining unvisited kinematic joints
        unvisited = [j for j in kinematic_joints if j not in visited_joints]
        if unvisited:
            next_chain = len(root_joints) + 1
            for j in unvisited:
                branch_name = self._get_joint_branch_name(j)
                joint_meta[j] = {
                    'chain': next_chain,
                    'level': 1,
                    'branch_name': branch_name
                }
                next_chain += 1

        # -------------------------------------------------------------
        # 2. Parallel Branch Disambiguation within each (chain, level)
        # -------------------------------------------------------------
        chain_level_groups = {}
        for j, meta in joint_meta.items():
            key = (meta['chain'], meta['level'])
            chain_level_groups.setdefault(key, []).append(j)

        for key, j_group in chain_level_groups.items():
            if len(j_group) > 1:
                j_group.sort(key=lambda j: self._natural_sort_key(j.child_link))
                for idx, j in enumerate(j_group):
                    joint_meta[j]['disambig'] = chr(ord('a') + idx)
            else:
                joint_meta[j_group[0]]['disambig'] = ''

        # -------------------------------------------------------------
        # 3. Apply Naming Format
        # -------------------------------------------------------------
        used_names = set()
        for joint in kinematic_joints:
            meta = joint_meta.get(joint, {'chain': 1, 'level': 1, 'branch_name': 'chain', 'disambig': ''})
            chain_num = meta['chain']
            level_num = meta['level']
            dis = meta.get('disambig', '')
            branch_name = meta['branch_name']

            joint.chain = chain_num
            joint.level = level_num
            joint.branch_name = branch_name

            level_str = f"{level_num}{dis}"
            clean_child = self._clean_branch_name(joint.child_link)
            clean_parent = self._clean_branch_name(joint.parent_link)

            try:
                name = pattern.format(
                    branch_name=branch_name,
                    chain=chain_num,
                    level=level_str,
                    type=joint.joint_type,
                    joint='joint',
                    child_link=clean_child,
                    parent_link=clean_parent
                )
            except Exception:
                name = f"{branch_name}_c{chain_num}_l{level_str}"

            name = re.sub(r'[^a-zA-Z0-9_]', '_', name)
            name = re.sub(r'_+', '_', name).strip('_').lower()
            if not name:
                name = f"joint_{chain_num}_{level_str}"

            unique_name = name
            k = 2
            while unique_name in used_names:
                unique_name = f"{name}_{k}"
                k += 1
            used_names.add(unique_name)
            joint.name = unique_name

        # Preserve explicit names for end-effector joints
        for joint in ee_joints:
            clean_name = joint.name or "ee_joint"
            clean_name = re.sub(r'[^a-zA-Z0-9_]', '_', clean_name).strip('_').lower()
            if not clean_name:
                clean_name = "ee_joint"
            unique_name = clean_name
            k = 2
            while unique_name in used_names:
                unique_name = f"{clean_name}_{k}"
                k += 1
            used_names.add(unique_name)
            joint.name = unique_name

    def _apply_legacy_naming_convention(self):
        """Legacy sequential naming by child link depth: revolute_1, revolute_2, revolute_1A, etc."""
        kinematic_joints = [j for j in self.joints if not self._keeps_own_name(j)]
        ee_joints = [j for j in self.joints if self._keeps_own_name(j)]

        depth_groups = {}
        for joint in kinematic_joints:
            depth_groups.setdefault(joint.depth, []).append(joint)

        type_counters = {}
        used_names = set()
        for depth in sorted(depth_groups.keys()):
            joints_at_depth = depth_groups[depth]
            by_type = {}
            for j in joints_at_depth:
                by_type.setdefault(j.joint_type, []).append(j)

            for jtype, jlist in by_type.items():
                counter = type_counters.get(jtype, 0) + 1
                type_counters[jtype] = counter

                if len(jlist) == 1:
                    jname = f"{jtype}_{counter}"
                    jlist[0].name = jname
                    used_names.add(jname)
                else:
                    for idx, j in enumerate(jlist):
                        suffix = chr(ord('A') + idx)
                        jname = f"{jtype}_{counter}{suffix}"
                        j.name = jname
                        used_names.add(jname)

        for joint in ee_joints:
            clean_name = joint.name or "ee_joint"
            clean_name = re.sub(r'[^a-zA-Z0-9_]', '_', clean_name).strip('_').lower()
            if not clean_name:
                clean_name = "ee_joint"
            unique_name = clean_name
            k = 2
            while unique_name in used_names:
                unique_name = f"{clean_name}_{k}"
                k += 1
            used_names.add(unique_name)
            joint.name = unique_name

    def _sanitize_link_name(self, raw_name):
        """Clean occurrence name into a valid, readable URDF link identifier."""
        if raw_name in ('root', 'base_link'):
            return 'base_link'

        # Strip Fusion occurrence instance suffix, e.g. ':1', ':2'
        name = re.sub(r':\d+$', '', raw_name)
        # Strip version strings, e.g. ' v1', ' v2'
        name = re.sub(r'\s+v\d+$', '', name)
        # Replace non-alphanumeric chars with underscore
        name = re.sub(r'[^a-zA-Z0-9_]', '_', name)
        name = re.sub(r'_+', '_', name).strip('_').lower()

        if not name:
            name = 'link'

        if not name.endswith('_link'):
            name = f"{name}_link"

        return name

    def _compute_kinematic_frames(self):
        """Topologically propagate world frames from base_link down to child links and compute relative joint transforms."""
        name_to_link = {l.name: l for l in self.links}
        base_link = name_to_link.get('base_link')
        if base_link:
            if not base_link.frame_world_transform:
                base_link.frame_world_transform = list(self.base_origin_world_frame or IDENTITY_16)

        # BFS queue starting from base_link
        queue = [base_link] if base_link else [l for l in self.links[:1]]
        visited_links = set(queue)

        while queue:
            curr_link = queue.pop(0)
            if curr_link is None:
                continue
            curr_frame = curr_link.frame_world_transform or list(IDENTITY_16)

            # Find all joints where curr_link is the parent
            for joint in self.joints:
                if joint.parent_link == curr_link.name:
                    child_link = name_to_link.get(joint.child_link)
                    ji = getattr(joint, '_joint_info', None)
                    if ji and ji.world_frame_cm:
                        child_frame = list(ji.world_frame_cm)
                        if child_link:
                            child_link.frame_world_transform = child_frame

                        # T_rel = T_parent^-1 * T_joint
                        parent_inv = pure_matrix_invert(curr_frame)
                        rel_mat = pure_matrix_multiply(parent_inv, child_frame)

                        joint.origin_xyz = [
                            rel_mat[3] * CM_TO_M,
                            rel_mat[7] * CM_TO_M,
                            rel_mat[11] * CM_TO_M
                        ]
                        joint.origin_rpy = pure_matrix_to_rpy(
                            rel_mat[0], rel_mat[1], rel_mat[2],
                            rel_mat[4], rel_mat[5], rel_mat[6],
                            rel_mat[8], rel_mat[9], rel_mat[10]
                        )
                        joint.axis = list(ji.axis)

                    if child_link and child_link not in visited_links:
                        visited_links.add(child_link)
                        queue.append(child_link)
