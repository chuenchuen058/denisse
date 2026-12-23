"""Kinematic model of a tendon-driven segmented tail (planar, simple).

N rigid segments in a chain, one tendon routed over a pulley of radius r at
every joint. Pulling the tendon by delta shortens it by sum(r * theta_i), so
with identical joints theta = delta / (N * r). The servo drives a spool of
radius drive_ratio * r, so servo angle phi gives delta = drive_ratio * r * phi.
Joint angle is clipped at the printed joint's mechanical stop.

No friction, no tendon stretch, no gravity: it ranks designs, it does not
predict real torque. Compare against one printed prototype before trusting
absolute numbers.
"""
import math
from dataclasses import dataclass


@dataclass(frozen=True)
class Design:
    segment_count: int
    total_length_mm: float
    joint_pulley_radius_mm: float
    drive_ratio: float

    @property
    def segment_length_mm(self):
        return self.total_length_mm / self.segment_count


def joint_angle_rad(design, servo_deg, max_joint_deg):
    """Per-joint bend (rad) for a servo angle, clipped at the joint stop."""
    if design.segment_count <= 0:
        raise ValueError("segment_count must be positive")
    if design.joint_pulley_radius_mm <= 0:
        raise ValueError("joint_pulley_radius_mm must be positive")
    if design.drive_ratio <= 0:
        raise ValueError("drive_ratio must be positive")
    phi = math.radians(servo_deg)
    pull = design.drive_ratio * design.joint_pulley_radius_mm * phi
    theta = pull / (design.segment_count * design.joint_pulley_radius_mm)
    return min(theta, math.radians(max_joint_deg))


def tendon_pull_mm(design, servo_deg):
    return design.drive_ratio * design.joint_pulley_radius_mm * math.radians(servo_deg)


def tip_pose(design, theta):
    """(x, y, heading_rad) of the tip: x along the straight tail, y sideways."""
    x = y = heading = 0.0
    seg = design.segment_length_mm
    for _ in range(design.segment_count):
        heading += theta
        x += seg * math.cos(heading)
        y += seg * math.sin(heading)
    return x, y, heading


def servo_for_full_bend(design, max_joint_deg):
    """Servo angle (deg) at which every joint reaches its stop."""
    if design.segment_count <= 0:
        raise ValueError("segment_count must be positive")
    if design.joint_pulley_radius_mm <= 0:
        raise ValueError("joint_pulley_radius_mm must be positive")
    if design.drive_ratio <= 0:
        raise ValueError("drive_ratio must be positive")
    theta = math.radians(max_joint_deg)
    pull = theta * design.segment_count * design.joint_pulley_radius_mm
    return math.degrees(pull / (design.drive_ratio * design.joint_pulley_radius_mm))
