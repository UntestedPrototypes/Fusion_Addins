"""Tests for the pre-flight check (core.preflight.collect_issues)."""

import json
import unittest

from core.joint_analyzer import JointAnalyzer
from core.preflight import collect_issues, PreflightResult
import test_wheel_modules


class MockRevoluteMotion:
    jointType = 'RevoluteJointType'
    objectType = 'adsk::fusion::RevoluteJointMotion'


class MockFaceRevolute:
    """A revolute joint built on faces (not two Joint Origins) -> ignored by the exporter."""
    name = 'Revolute 9'
    isSuppressed = False
    jointMotion = MockRevoluteMotion()
    occurrenceOne = None
    occurrenceTwo = None
    geometryOrOriginOne = None
    geometryOrOriginTwo = None


class MockSuppressed:
    name = 'Rigid 99'
    isSuppressed = True


class MockRoot:
    def __init__(self, joints):
        self.allJoints = joints
        self.allAsBuiltJoints = []


class FakeWalker:
    def __init__(self, base_node):
        self.base_node = base_node


class TestPreflight(unittest.TestCase):
    def run_check(self, attach_second_axle, raw_joints=None):
        scenario = test_wheel_modules.TestWheelModules()
        resolver, builder, _, _ = scenario.build(attach_second_axle=attach_second_axle)
        root = MockRoot(raw_joints or [])
        analyzer = JointAnalyzer(root)
        walker = FakeWalker(builder.base_node)
        issues = collect_issues(root, walker, analyzer, builder.joint_infos, resolver, builder)
        return {i.code: i for i in issues}, PreflightResult(issues)

    def test_reports_detached_subtree_and_unjointed_parts(self):
        codes, result = self.run_check(attach_second_axle=False)
        self.assertIn('DETACHED_SUBTREES', codes)
        self.assertEqual(codes['DETACHED_SUBTREES'].severity, 'warning')
        self.assertIn('UNJOINTED_IN_BASE', codes)
        self.assertIn('battery_link', codes['UNJOINTED_IN_BASE'].items)
        self.assertIn('MOVES_WITH_LINK', codes)
        self.assertIn('CONTINUOUS_JOINTS', codes)
        self.assertIn('BASE_IS_ASSEMBLY_ROOT', codes)
        self.assertFalse(result.has_errors)

    def test_clean_wheel_model_has_no_detached_warning(self):
        codes, _ = self.run_check(attach_second_axle=True)
        self.assertNotIn('DETACHED_SUBTREES', codes)
        self.assertNotIn('NO_MOTION_JOINTS', codes)
        self.assertNotIn('EMPTY_MOVING_LINKS', codes)

    def test_ignored_and_suppressed_joints(self):
        codes, _ = self.run_check(True, raw_joints=[MockFaceRevolute(), MockSuppressed()])
        self.assertIn('IGNORED_MOTION_JOINTS', codes)
        self.assertIn('Revolute 9: Revolute', codes['IGNORED_MOTION_JOINTS'].items)
        self.assertIn('SUPPRESSED_JOINTS', codes)

    def test_serialisation_has_anchor_for_every_issue(self):
        _, result = self.run_check(attach_second_axle=False)
        data = json.loads(result.to_json())
        self.assertTrue(data['issues'])
        with open('guide/troubleshooting.html', encoding='utf-8') as f:
            guide = f.read()
        for issue in data['issues']:
            self.assertIn(f'id="{issue["anchor"]}"', guide, issue['code'])
        # Errors/warnings sort before notes
        severities = [i['severity'] for i in data['issues']]
        self.assertEqual(severities, sorted(severities, key=['error', 'warning', 'info'].index))
        self.assertIn('Pre-flight check', result.to_html())


if __name__ == '__main__':
    unittest.main()
