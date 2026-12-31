"""Generate animation pivots for the framework's local looks."""
import argparse
import json
import math
from pathlib import Path
import sys

parser = argparse.ArgumentParser()
parser.add_argument("framework", type=Path)
parser.add_argument("pack", type=Path)
parser.add_argument("output", type=Path)
args = parser.parse_args()
sys.path.insert(0, str(args.framework / "assets/Import Looks"))
from msf_parts import Glb

imports = args.framework / "imports"
reference = Glb.read(imports / "mobys/moby_6001.glb")
parents = reference.skeleton_parents()
if len(parents) != 111:
    raise ValueError("Ratchet's reference skeleton must have 111 joints")

rows = [line.split("|") for line in (imports / "catalogue.txt").read_text(encoding="utf-8").splitlines()]
classes = {int(row[1]) for row in rows if row[0] == "class" and row[2:] == ["local model"]}
slots = sorted(int(row[2]) for row in rows if row[0] == "look" and int(row[2]) + 6000 in classes)
if not slots:
    raise ValueError("the installed catalogue contains no local looks")

poses = {}
look_poses = []
authored = 0
stock_pose = tuple(reference.bind_position(joint) for joint in range(len(parents)))
for slot in slots:
    model = Glb.read(imports / "mobys" / f"moby_{6000 + slot}.glb")
    if model.skeleton_parents() != parents:
        raise ValueError(f"Look {slot} has an incompatible joint hierarchy")

    override = args.pack / "rigs" / f"{slot}.json"
    if override.is_file():
        points = json.loads(override.read_text(encoding="utf-8"))
        authored += 1
    else:
        # A mesh already fitted to Ratchet's rig can use its exported bind pose.
        points = [model.bind_position(joint) for joint in range(len(parents))]
    if len(points) != len(parents) or any(len(p) != 3 or not all(map(math.isfinite, p)) for p in points):
        raise ValueError(f"Look {slot} has invalid bind positions")
    pose = tuple(map(tuple, points))
    look_poses.append((slot, poses.setdefault(pose, len(poses)), pose != stock_pose))

lines = ["#pragma once", "#include <array>",
         "using JointPositions = std::array<std::array<float,3>,111>;",
         "struct SourceRig { int look; const JointPositions& positions; bool retarget; };",
         "inline constexpr std::array<int,111> sourceParents = {" + ",".join(map(str, parents)) + "};",
         f"inline constexpr std::array<JointPositions,{len(poses)}> bindPoses = {{{{"]
for points in poses:
    joints = ",".join("{" + ",".join(f"{v:.9e}f" for v in p) + "}" for p in points)
    lines.append("{{" + joints + "}},")
lines.extend(["}};", f"inline constexpr std::array<SourceRig,{len(slots)}> sourceRigs = {{{{"])
lines.extend(f"{{{slot}, bindPoses[{pose}], {str(retarget).lower()}}}," for slot, pose, retarget in look_poses)
lines.append("}};")
args.output.write_text("\n".join(lines) + "\n", encoding="utf-8")
print(f"Generated animation pivots for {len(slots)} local looks with {authored} authored rigs.")
