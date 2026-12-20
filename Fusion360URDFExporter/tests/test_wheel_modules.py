"""Regression tests for wheel-module assemblies (hub motor sub-assemblies on a chassis).

Mirrors a typical mobile-robot layout:
- Each hub motor is a sub-assembly with an axle (static) and a rotor (cover plate + bell)
  held together by a rigid group, with a revolute joint between two Joint Origins.
- The axle is rigidly jointed to the assembly root (face to root Joint Origin).
- The tire is a top-level component rigidly jointed to the rotor's cover plate.
- Some components (battery) have no joints at all.
"""

import unittest
from core.tree_walker import OccurrenceNode
from core.rigid_resolver import RigidGroupResolver
from core.joint_analyzer import JointInfo
from core.kinematic_builder import KinematicTreeBuilder


class MockBody:
    def __init__(self, name):
        self.name = name


class MockComponent:
    def __init__(self, name):
        self.name = name


class MockOcc:
    def __init__(self, fullPathName):
        self.fullPathName = fullPathName
        self.name = fullPathName.split('+')[-1]


class MockRigidMotion:
    jointType = 'RigidJointType'


class MockRigidJoint:
    """Rigid joint not made between two Joint Origins (geometry based) -> merge."""
    def __init__(self, occ_one, occ_two):
        self.isSuppressed = False
        self.jointMotion = MockRigidMotion()
        self.occurrenceOne = MockOcc(occ_one) if occ_one else None
        self.occurrenceTwo = MockOcc(occ_two) if occ_two else None
        self.geometryOrOriginOne = None
        self.geometryOrOriginTwo = None


class MockRigidGroup:
    def __init__(self, parent_component, occ_paths):
        self.isSuppressed = False
        self.parentComponent = parent_component
        self.occurrences = [MockOcc(p) for p in occ_paths]
        self.isIncludeChildren = False


class MockRoot:
    def __init__(self, joints, rigid_groups):
        self.allJoints = joints
        self.allAsBuiltJoints = []
        self.allRigidGroups = rigid_groups
        self.rigidGroups = []


def make_node(nodes, name, path, parent, depth, component=None, bodies=None):
    node = OccurrenceNode(None, parent, depth)
    node.name = name
    node.full_path = path
    node.component = component
    node.bodies = [MockBody(b) for b in (bodies or [])]
    if parent is not None:
        parent.children.append(node)
    nodes[path] = node
    return node


def translation_frame(x, y, z):
    return [1.0, 0.0, 0.0, x,
            0.0, 1.0, 0.0, y,
            0.0, 0.0, 1.0, z,
            0.0, 0.0, 0.0, 1.0]


class TestWheelModules(unittest.TestCase):
    def build(self, attach_second_axle=True):
        nodes = {}
        root = make_node(nodes, 'base_link', 'root', None, 0)

        hub_comps = {}
        for idx, hub in enumerate(['Hub_A:1', 'Hub_B:1']):
            comp = MockComponent(hub)
            hub_comps[hub] = comp
            hub_node = make_node(nodes, hub, hub, root, 1, component=comp, bodies=[])
            make_node(nodes, 'axle:1', f'{hub}+axle:1', hub_node, 2, bodies=[f'{hub}_axle'])
            make_node(nodes, 'cover_plate:1', f'{hub}+cover_plate:1', hub_node, 2, bodies=[f'{hub}_cover'])
            make_node(nodes, 'motor_bell:1', f'{hub}+motor_bell:1', hub_node, 2, bodies=[f'{hub}_bell'])
            make_node(nodes, 'Tire:%d' % (idx + 1), f'Tire:{idx + 1}', root, 1, bodies=[f'tire_{idx + 1}'])

        make_node(nodes, 'Frame:1', 'Frame:1', root, 1, bodies=['frame'])
        battery = make_node(nodes, 'Battery:1', 'Battery:1', root, 1, bodies=['battery'])
        make_node(nodes, 'Cell:1', 'Battery:1+Cell:1', battery, 2, bodies=['cell'])

        joints = [
            MockRigidJoint('Hub_A:1+axle:1', None),               # axle face -> root Joint Origin
            MockRigidJoint('Tire:1', 'Hub_A:1+cover_plate:1'),    # tire edge -> rotor edge
            MockRigidJoint('Tire:2', 'Hub_B:1+cover_plate:1'),
            MockRigidJoint('Frame:1', None),
        ]
        if attach_second_axle:
            joints.append(MockRigidJoint('Hub_B:1+axle:1', None))

        rigid_groups = [
            MockRigidGroup(hub_comps[h], [f'{h}+cover_plate:1', f'{h}+motor_bell:1'])
            for h in ('Hub_A:1', 'Hub_B:1')
        ]
        root_comp = MockRoot(joints, rigid_groups)

        joint_infos = []
        for idx, h in enumerate(('Hub_A:1', 'Hub_B:1')):
            joint_infos.append(JointInfo(
                name=f'wheel_{idx}',
                joint_type='continuous',
                parent_link_path=f'{h}+axle:1',
                child_link_path=f'{h}+cover_plate:1',
                world_frame_cm=translation_frame(10.0 * (idx + 1), 0.0, 5.0),
            ))

        protected = {ji.child_link_path for ji in joint_infos}
        resolver = RigidGroupResolver(root_comp, nodes, base_node=root, protected_paths=protected)
        resolver.resolve()

        builder = KinematicTreeBuilder(nodes, joint_infos, base_node=root)
        links, urdf_joints = builder.build()
        return resolver, builder, links, urdf_joints

    @staticmethod
    def link_bodies(links, name):
        link = next(l for l in links if l.name == name)
        return {b.name for b in link.bodies}

    def test_single_root_and_wheels_hang_off_base(self):
        _, _, links, joints = self.build()
        children = {j.child_link for j in joints}
        roots = [l.name for l in links if l.name not in children]
        self.assertEqual(roots, ['base_link'])

        wheel_joints = [j for j in joints if j.joint_type == 'continuous']
        self.assertEqual(len(wheel_joints), 2)
        for j in wheel_joints:
            self.assertEqual(j.parent_link, 'base_link')

    def test_rotor_group_and_tire_rotate_with_cover_plate(self):
        resolver, _, links, joints = self.build()
        wheel_links = sorted(j.child_link for j in joints if j.joint_type == 'continuous')
        bodies_a = self.link_bodies(links, wheel_links[0])
        self.assertEqual(bodies_a, {'Hub_A:1_cover', 'Hub_A:1_bell', 'tire_1'})
        bodies_b = self.link_bodies(links, wheel_links[1])
        self.assertEqual(bodies_b, {'Hub_B:1_cover', 'Hub_B:1_bell', 'tire_2'})
        self.assertIn(('Tire:1', 'Hub_A:1+cover_plate:1'), resolver.reversed_merges)

    def test_static_parts_land_in_base_link(self):
        _, builder, links, _ = self.build()
        base = self.link_bodies(links, 'base_link')
        for name in ('Hub_A:1_axle', 'Hub_B:1_axle', 'frame', 'battery', 'cell'):
            self.assertIn(name, base)
        self.assertNotIn('tire_1', base)
        self.assertNotIn('Hub_A:1_bell', base)
        self.assertIn(('battery_link', 'base_link'), builder.folded_links)

    def test_detached_wheel_module_is_attached_with_fixed_joint(self):
        _, builder, links, joints = self.build(attach_second_axle=False)
        children = {j.child_link for j in joints}
        roots = [l.name for l in links if l.name not in children]
        self.assertEqual(roots, ['base_link'])
        self.assertEqual(len(builder.attached_roots), 1)

        fixed = [j for j in joints if getattr(j, 'is_attachment', False)]
        self.assertEqual(len(fixed), 1)
        self.assertEqual(fixed[0].parent_link, 'base_link')
        self.assertEqual(fixed[0].joint_type, 'fixed')
        self.assertTrue(fixed[0].name.endswith('_fixed_joint'))

        # Base link geometry is kept (not dropped by root promotion)
        base = self.link_bodies(links, 'base_link')
        self.assertIn('Hub_A:1_axle', base)
        self.assertIn('frame', base)


if __name__ == '__main__':
    unittest.main()
