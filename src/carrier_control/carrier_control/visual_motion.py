"""Visual-only carrier, workpiece and local-arm motion."""

import argparse
from copy import deepcopy
import json
import math
from pathlib import Path

from carrier_control.workflow import load_plan, validate_plan
from carrier_control.workcell_model import WORKPIECE_RADIUS_M, target_world_xyz


# Stock Humble UR5 model limits, not physical controller configuration.
UR5_VISUAL_LIMITS = ((-math.tau, math.tau), (-math.tau, math.tau),
                     (-math.pi, math.pi), (-math.tau, math.tau),
                     (-math.tau, math.tau), (-math.tau, math.tau))
ARM_LAYOUT = 'swapped_mirrored'
MACHINE_CLEARANCE_M = 0.05
# Original visual workcell only. Calibrated against the expanded Humble UR5
# and CAM-BOT attachment, with the fingers aimed across the top of the tower.
MACHINE_APPROACH_XYZ = (-0.55814, 0.42993, 1.29077)
MACHINE_CARRIER_POSE = (0.20926, -1.99734, 0.20957, -1.87547, -0.01511, -3.04029)
MACHINE_APPROACH_RADIUS_M = 0.50


def nearest_visual_route(start, configured_goal, limits=UR5_VISUAL_LIMITS):
    """
    Return equivalent start/goal angles with the shortest bounded visual route.

    A wide-range joint may need its start representation shifted by a full turn
    first; this changes no rendered orientation. Both ends stay within limits.
    Narrow bounded joints can still require the long route. This is solely a
    visual winding choice, never a physical controller or collision-free plan.
    """
    if len(start) != len(configured_goal) or len(start) != len(limits):
        raise ValueError('joint vectors and limits must have matching lengths')
    starts, goals = [], []
    for current, goal, (lower, upper) in zip(start, configured_goal, limits):
        if (any(isinstance(x, bool) or not math.isfinite(x)
                for x in (current, goal, lower, upper)) or lower > upper or
                not lower <= current <= upper or not lower <= goal <= upper):
            raise ValueError('visual joint angle outside finite model limits')

        def equivalents(angle):
            first = math.ceil((lower - angle) / math.tau)
            last = math.floor((upper - angle) / math.tau)
            return [angle + turns * math.tau for turns in range(first, last + 1)]

        candidates = [(a, b) for a in equivalents(current) for b in equivalents(goal)]
        a, b = min(candidates, key=lambda pair: (
            round(abs(pair[1] - pair[0]), 12), abs(pair[0] - current),
            abs(pair[1] - goal)))
        starts.append(a)
        goals.append(b)
    return starts, goals


def uses_high_machine_approach(plan):
    """Match the tall original tower and centered workpiece used for calibration."""
    machine = plan.get("workcell", {}).get("stations", {}).get("CNC_MACHINE", {})
    return (
        machine.get("pose_xyz_m") == [-0.65, 0.75, 0.0]
        and machine.get("pose_rpy_rad") == [0.0, 0.0, 0.0]
        and machine.get("size_xyz_m") == [0.75, 0.70, 1.20]
        and all(machine.get("targets", {}).get(target, [])[:2] == [0.0, 0.0]
                for target in ("MACHINE_LOAD", "MACHINE_UNLOAD"))
    )


def machine_arm_pose(plan, opened):
    """Aim both forearms toward the top of the original tower."""
    shoulder = 0.291 if opened else 0.388
    elbow = 0.86
    if plan.get("visual_arm_layout") == ARM_LAYOUT:
        return [shoulder, elbow, -shoulder, -elbow]
    return [-shoulder, elbow, shoulder, elbow]


def carrier_visual_route(plan, station, current):
    """Return carrier segments and any local pose to prepare during a segment."""
    goal = plan["stations"][station]["visual_carrier_joints"]
    goals = [(goal, None)]
    if uses_high_machine_approach(plan):
        if station == "S1_RAW":
            goals.insert(0, ([1.158, *goal[1:]], None))
        elif station == "S2_STAGING":
            goals.insert(0, ([-0.316, *goal[1:]], None))
        elif station == "S3_MACHINE":
            # Open and raise the local arms beside the tower before swinging in.
            goals = [(current, machine_arm_pose(plan, opened=True)),
                     (MACHINE_CARRIER_POSE, None)]
        elif station == "S4_OUTPUT":
            # Come back past staging before sweeping toward unloading.
            staging = plan["stations"]["S2_STAGING"]["visual_carrier_joints"]
            goals.insert(0, (staging, None))

    segments = []
    for goal, local_pose in goals:
        start, end = nearest_visual_route(current, goal)
        segments.append((start, end, local_pose))
        current = end
    return segments


def workpiece_visual_route(workcell, start, start_target, target):
    """Route the cylinder via a raised waypoint when moving to or from the CNC."""
    goal = target_world_xyz(workcell, target, for_workpiece=True)
    machine = workcell["stations"]["CNC_MACHINE"]
    leaving = start_target in machine["targets"]
    entering = target in machine["targets"]
    if leaving == entering:
        return start, goal

    away, on_machine = (start, goal) if entering else (goal, start)
    dx, dy = on_machine[0] - away[0], on_machine[1] - away[1]
    travel = math.hypot(dx, dy)
    machine_x, machine_y, _ = machine["pose_xyz_m"]
    width, depth, _ = machine["size_xyz_m"]
    # The expanded footprint bounds the tower and the cylinder at any yaw.
    footprint_radius = math.hypot(width, depth) / 2.0 + WORKPIECE_RADIUS_M
    room_to_rise = math.hypot(away[0] - machine_x, away[1] - machine_y) - footprint_radius
    fraction = max(0.0, min(0.5, room_to_rise / travel)) if travel else 0.0
    clearance = [
        away[0] + dx * fraction,
        away[1] + dy * fraction,
        max(away[2], on_machine[2]) + MACHINE_CLEARANCE_M,
    ]
    return start, clearance, goal


def sample_workpiece_route(route, progress):
    """Ease each segment of a two- or three-point route over normalized time."""
    if progress == 1.0:
        return list(route[-1])
    segment_progress = progress * (len(route) - 1)
    segment = int(segment_progress)
    alpha = segment_progress - segment
    smooth = 3.0 * alpha * alpha - 2.0 * alpha * alpha * alpha
    return [
        start + (goal - start) * smooth
        for start, goal in zip(route[segment], route[segment + 1])
    ]


def swapped_arm_plan(plan):
    """Exchange mount-side command pairs and proxy labels without editing input."""
    if plan.get('visual_arm_layout'):
        raise ValueError('arm layout is already selected; start from the original plan')
    result = deepcopy(plan)
    result['visual_arm_layout'] = ARM_LAYOUT
    result['assumption_note'] += (
        ' Presentation profile: arm sides and pose pairs exchanged; right elbow '
        'axis mirrored. Visual illustration only, no verified contact or grasp.')
    workspace = result['workspace']
    workspace['left'], workspace['right'] = workspace['right'], workspace['left']
    result['bimanual_poses'] = {
        name: values[2:] + values[:2] for name, values in result['bimanual_poses'].items()}
    validate_plan(result)
    return result


def main():
    """Write a separate effective plan so the actual run configuration is retained."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    plan = swapped_arm_plan(load_plan(args.source))
    with args.output.open('x', encoding='utf-8') as stream:
        stream.write(json.dumps(plan, indent=2) + '\n')


if __name__ == '__main__':
    main()
