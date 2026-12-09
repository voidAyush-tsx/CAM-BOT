"""Visual arm routing and workpiece placement regressions."""

import json
import math
from pathlib import Path
import unittest
import xml.etree.ElementTree as ET

from carrier_control.visual_motion import (
    carrier_visual_route, machine_arm_pose, nearest_visual_route,
    sample_workpiece_route, swapped_arm_plan, UR5_VISUAL_LIMITS, workpiece_visual_route,
)
from carrier_control.workcell_model import target_world_xyz


CONFIG = Path(__file__).parents[1] / 'config/machine_tending.json'
CELL_XACRO = (CONFIG.parents[2] / 'carrier_description' / 'urdf' /
              'machine_tending_cell.xacro')


class TestVisualMotion(unittest.TestCase):
    def test_ninety_degree_turn_avoids_two_hundred_seventy_degree_route(self):
        _, goal = nearest_visual_route([0.0], [math.radians(270)], [(-math.tau, math.tau)])
        self.assertAlmostEqual(goal[0], -math.pi / 2)
        _, backward = nearest_visual_route([0.0], [math.radians(-270)],
                                           [(-math.tau, math.tau)])
        self.assertAlmostEqual(backward[0], math.pi / 2)

    def test_signed_wrap_boundary_is_continuous_and_goal_is_equivalent(self):
        goal = nearest_visual_route([math.radians(179)], [math.radians(-179)],
                                    [(-math.tau, math.tau)])[1][0]
        self.assertAlmostEqual(math.degrees(goal), 181)
        self.assertAlmostEqual(math.sin(goal), math.sin(math.radians(-179)))
        self.assertAlmostEqual(math.cos(goal), math.cos(math.radians(-179)))

    def test_limits_can_require_the_long_route(self):
        goal = nearest_visual_route([math.radians(179)], [math.radians(-179)],
                                    [(-math.pi, math.pi)])[1][0]
        self.assertAlmostEqual(math.degrees(goal), -179)

    def test_actual_workflow_uses_nearest_valid_representations(self):
        plan = json.loads(CONFIG.read_text())
        current = list(plan['stations']['HOME']['visual_carrier_joints'])
        for step in plan['workflow']:
            if not step.get('station'):
                continue
            configured = plan['stations'][step['station']]['visual_carrier_joints']
            rebased, selected = nearest_visual_route(current, configured)
            for start, end, target, (lower, upper) in zip(
                    rebased, selected, configured, UR5_VISUAL_LIMITS):
                self.assertTrue(lower <= end <= upper)
                self.assertLessEqual(abs(end - start), abs(target - start) + 1e-12)
                self.assertAlmostEqual(math.cos(end), math.cos(target))
                self.assertAlmostEqual(math.sin(end), math.sin(target))
                for turns in (-2, -1, 0, 1, 2):
                    alternative = target + turns * math.tau
                    if lower <= alternative <= upper:
                        self.assertLessEqual(abs(end - start), abs(alternative - start) + 1e-12)
            self.assertLessEqual(abs(selected[0] - rebased[0]), math.pi + 1e-12)
            for a, b in zip(current, rebased):
                self.assertAlmostEqual(math.sin(a), math.sin(b))
                self.assertAlmostEqual(math.cos(a), math.cos(b))
            current = selected

    def test_nonfinite_outside_limits_and_mismatched_vectors_are_rejected(self):
        for start, goal, limits in (([0], [float('nan')], [(-1, 1)]),
                                    ([2], [0], [(-1, 1)]), ([0], [2], [(-1, 1)]),
                                    ([0], [], [(-1, 1)])):
            with self.assertRaises(ValueError):
                nearest_visual_route(start, goal, limits)

    def test_side_exchange_keeps_original_plan_and_controller_targets(self):
        plan = json.loads(CONFIG.read_text())
        original = json.dumps(plan, sort_keys=True)
        swapped = swapped_arm_plan(plan)
        self.assertEqual(original, json.dumps(plan, sort_keys=True))
        self.assertEqual(swapped['workspace']['left'], plan['workspace']['right'])
        self.assertEqual(swapped['workspace']['right'], plan['workspace']['left'])
        self.assertEqual(swapped['stations'], plan['stations'])
        for name, pose in plan['bimanual_poses'].items():
            self.assertEqual(swapped['bimanual_poses'][name], pose[2:] + pose[:2])
        with self.assertRaises(ValueError):
            swapped_arm_plan(swapped)

    def test_workpiece_clears_the_cnc_tower_and_rests_on_top_in_all_layouts(self):
        cylinder = ET.parse(CELL_XACRO).find(".//link[@name='workpiece']/visual/geometry/cylinder")
        radius = float(cylinder.attrib['radius'])
        half_height = float(cylinder.attrib['length']) / 2.0
        for config in (CONFIG, *sorted(CONFIG.parent.glob('scenario_*.json'))):
            with self.subTest(layout=config.name):
                workcell = json.loads(config.read_text())['workcell']
                machine = workcell['stations']['CNC_MACHINE']
                machine_x, machine_y, base_z = machine['pose_xyz_m']
                width, depth, height = machine['size_xyz_m']
                top = base_z + height
                yaw = machine['pose_rpy_rad'][2]
                staging = target_world_xyz(workcell, 'STAGE_INSPECT')
                load = workpiece_visual_route(workcell, staging, 'STAGE_INSPECT',
                                              'MACHINE_LOAD')
                landed = sample_workpiece_route(load, 1.0)
                self.assertEqual(landed[:2], target_world_xyz(workcell, 'MACHINE_LOAD')[:2])
                self.assertAlmostEqual(landed[2] - half_height, top)
                rising = sample_workpiece_route(load, 0.15)
                self.assertGreater(rising[2], staging[2])
                self.assertGreater(math.dist(rising[:2], staging[:2]), 0.0)
                self.assertGreater(sample_workpiece_route(load, 0.5)[2], landed[2])

                regrasp = workpiece_visual_route(workcell, landed, 'MACHINE_LOAD',
                                                 'MACHINE_UNLOAD')
                self.assertEqual(regrasp, (landed, landed))
                unload = workpiece_visual_route(workcell, landed, 'MACHINE_UNLOAD',
                                                'OUTPUT_UNLOAD')
                self.assertEqual(sample_workpiece_route(unload, 1.0),
                                 target_world_xyz(workcell, 'OUTPUT_UNLOAD'))
                for route in (load, unload):
                    for i in range(201):
                        x, y, z = sample_workpiece_route(route, i / 200)
                        dx, dy = x - machine_x, y - machine_y
                        local_x = dx * math.cos(yaw) + dy * math.sin(yaw)
                        local_y = -dx * math.sin(yaw) + dy * math.cos(yaw)
                        edge_distance = math.hypot(max(0.0, abs(local_x) - width / 2),
                                                   max(0.0, abs(local_y) - depth / 2))
                        if edge_distance <= radius:
                            self.assertGreaterEqual(z - half_height, top - 1e-9)

    def test_original_carrier_prepares_its_arms_before_approaching_the_tall_tower(self):
        plan = swapped_arm_plan(json.loads(CONFIG.read_text()))
        stations = plan['stations']
        staging = stations['S2_STAGING']['visual_carrier_joints']
        legacy = stations['S3_MACHINE']['visual_carrier_joints']
        prep, approach = carrier_visual_route(plan, 'S3_MACHINE', staging)
        self.assertEqual(prep[0], prep[1])
        self.assertEqual(prep[2], machine_arm_pose(plan, opened=True))
        self.assertEqual(approach[0], prep[1])
        self.assertIsNone(approach[2])
        self.assertGreater(abs(math.sin(approach[1][1]) - math.sin(legacy[1])), 0.2)
        self.assertGreater(abs(machine_arm_pose(plan, opened=False)[0]), abs(prep[2][0]))
        retreat, _ = carrier_visual_route(plan, 'S4_OUTPUT', approach[1])
        for joint, target in zip(retreat[1], staging):
            self.assertAlmostEqual(math.remainder(joint - target, math.tau), 0.0)

        for config in sorted(CONFIG.parent.glob('scenario_*.json')):
            with self.subTest(layout=config.name):
                other = swapped_arm_plan(json.loads(config.read_text()))
                poses = other['stations']
                self.assertEqual(carrier_visual_route(
                    other, 'S3_MACHINE', poses['S2_STAGING']['visual_carrier_joints']
                ), [(*nearest_visual_route(poses['S2_STAGING']['visual_carrier_joints'],
                                           poses['S3_MACHINE']['visual_carrier_joints']), None)])


if __name__ == '__main__':
    unittest.main()
