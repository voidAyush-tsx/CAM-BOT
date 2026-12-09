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
