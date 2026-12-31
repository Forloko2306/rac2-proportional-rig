"""What moves on a skin by itself: its eyelids, its mouth and its hair.

Ratchet's face has joints that another character does not use. The hair's bones go to some of them, and the shape keys
that close the eyes and open the mouth become the way a few others slide. The mod moves them all (skin-motion.hpp).
"""

import itertools
import math
import re
import struct

import bpy
import numpy as np
from mathutils import Matrix, Vector

HEAD = 8
# Quietest first. The eyelids (21-24) and the jaw (10-13) are left out: the mod reads them.
FACE = (9, 37, 39, 40, 38, 51)
# Joints that hang from one another, for the long locks; then those that are alone on the head.
CHAINS = ((41, 42, 43), (44, 45, 46), (25, 26, 27), (29, 30, 31), (14, 15), (33, 34), (35, 36))
LONE = (16, 17, 47, 48, 49, 50, 28, 32)
LIDS, MOUTH, HAIR, EYES = 1, 2, 3, 4

BLINK = (re.compile(r"\u307e\u3070\u305f\u304d|blink|eye_?blink|fcl_eye_close|eyes?_?closed?|closed?[_. ]?eyes?|vrc\.blink", re.I),
         re.compile(r"(?:eye_?)?blink[_. ]?(?:l|r|left|right)|eyes?_?closed?_.*|closed?[_. ]?eyes?[_. ].*", re.I),
         # Names that begin with the part of the face: Fac_Eye_Close, Face.M_F00_EyesClosed, eyeCloseBoth.
         re.compile(r"(?:.*[_. ])?eyes?[_. ]?(?:closed?|shut|blink)(?:[_. ]?both)?", re.I),
         re.compile(r"(?:.*[_. ])?eyes?[_. ]?(?:(?:l|r|left|right)[_. ]?(?:closed?|blink)|(?:closed?|blink)[_. ]?(?:l|r|left|right))", re.I),
         # A wink of each eye, where nothing else closes them: added to the others it would close them twice.
         re.compile(r"(?:.*[_. ])?eyes?[_. ]?(?:(?:l|r|left|right)[_. ]?wink|wink[_. ]?a?\d*[_. ]?(?:l|r|left|right))", re.I))
OPEN = (re.compile(r"\u3042|a|aa|ah|mth_a|fcl_mth_a|(?:vrc\.)?v_aa|jaw_?open|mouth_?(?:open|a|aa)|a, ?e, ?i", re.I),
        re.compile(r"mouth[_. ]?(?:open|supp?rise|surprise).*", re.I),
        # One shape of the mouth only, the plainest there is: Fac_Mth_AaTalk, then Fac_Mth_Aa1, then any wide one.
        re.compile(r"(?:.*[_. ])?(?:mth|mouth|jaw|lips?)[_. ]?(?:open|aa?h?)", re.I),
        re.compile(r"(?:.*[_. ])?(?:mth|mouth)[_. ]?aa?[_. ]?talk", re.I),
        re.compile(r"(?:.*[_. ])?(?:mth|mouth)[_. ]?aa?[_. ]?0?1", re.I))
LOCK = re.compile(r"hair|tuft|bang|fringe|pony|braid|ahoge|twin_?tail|kami|\u9aea|\u53d1|\u524d\u9aea|mawei|liuhai|bingfa", re.I)
GAZE = re.compile(r"eye|\u76ee|pupil|iris", re.I)
LID = re.compile(r"lid|brow|lash|shadow|socket|\u7709", re.I)
FACIAL = re.compile(r"eye|lid|brow|lash|jaw|mouth|lip|teeth|tooth|tongue|cheek|nose|face|chin|ear(?!r)", re.I)


def keys_of(obj, patterns):
    blocks = obj.data.shape_keys.key_blocks if obj.data.shape_keys else ()
    for pattern in patterns:
        found = [key for key in blocks[1:] if pattern.fullmatch(key.name)] if len(blocks) > 1 else []
        if found:
            return found
    return []


def displacements(objects, counts):
    """Of each mesh, how far closing the eyes and opening the mouth move its points, in the scene's own space."""
    wanted = {what: {obj: keys_of(obj, patterns) for obj in objects} for what, patterns in ((LIDS, BLINK), (MOUTH, OPEN))}
    out = {}
    for what, keys in wanted.items():
        keys = {obj: found for obj, found in keys.items() if found}
        if not keys:
            continue
        for obj in keys:
            if obj.data.shape_keys.animation_data:
                obj.data.shape_keys.animation_data_clear()
        places = []
        for value in (0.0, 1.0):
            for found in keys.values():
                for key in found:
                    key.mute = False
                    key.slider_max = max(key.slider_max, 1.0)
                    key.value = value
            bpy.context.view_layer.update()
            graph = bpy.context.evaluated_depsgraph_get()
            at = {}
            for obj in keys:
                evaluated = obj.evaluated_get(graph)
                mesh = evaluated.to_mesh()
                flat = np.empty(3 * len(mesh.vertices), dtype=np.float32)
                mesh.vertices.foreach_get("co", flat)
                matrix = np.array(evaluated.matrix_world)
                at[obj] = flat.reshape(-1, 3).astype(float) @ matrix[:3, :3].T
                evaluated.to_mesh_clear()
            places.append(at)
        for obj, found in keys.items():
            for key in found:
                key.value = 0.0
            if len(places[0][obj]) == len(places[1][obj]) == counts[obj]:
                out[(what, obj)] = places[1][obj] - places[0][obj]
        print({LIDS: "Eyelids: ", MOUTH: "Mouth: "}[what]
              + ", ".join(f"{obj.name} {ascii([key.name for key in found])}" for obj, found in keys.items()), flush=True)
    bpy.context.view_layer.update()
    return out


def shares(moves, ways):
    """How much of each way each point goes, never backwards, so that they add up to its own move."""
    best = np.zeros((len(moves), len(ways)))
    left = np.linalg.norm(moves, axis=1)
    for size in (1, 2, 3):
        for chosen in itertools.combinations(range(len(ways)), size):
            part = ways[list(chosen)]
            # Ways that nearly oppose or repeat each other would add up to nothing with huge shares.
            unit = part / np.linalg.norm(part, axis=1, keepdims=True)
            if any(not -.3 < unit[a] @ unit[b] < .97 for a, b in itertools.combinations(range(size), 2)):
                continue
            amounts = moves @ np.linalg.pinv(part)
            rest = np.linalg.norm(amounts @ part - moves, axis=1)
            better = (amounts >= -1e-9).all(axis=1) & (rest < left - 1e-9)
            best[better] = 0.0
            best[np.ix_(better, list(chosen))] = np.clip(amounts[better], 0.0, None)
            left[better] = rest[better]
    return best, left


def slides(moves, most):
    """A few ways to slide that make every point's move: (ways, shares, the worst miss against the largest move)."""
    size = np.linalg.norm(moves, axis=1)
    if size.max() < 1e-6:
        return None
    ways = moves[[size.argmax()]]
    while True:
        amounts, left = shares(moves, ways)
        if len(ways) >= most or left.max() < .04 * size.max():
            break
        far = moves[left.argmax()]
        ways = np.vstack((ways, far * (size.max() / np.linalg.norm(far))))
    top = amounts.sum(axis=1).max()
    return ways * top, amounts / top, left.max() / size.max()


def locks_of(rig, groups, objects, rigs):
    """The chains of bones that hold hair, each from its root, and how much they hold."""
    held = {}
    faces = set()
    for obj in objects:
        if rigs[obj] is not rig:
            continue
        names = [group.name for group in obj.vertex_groups]
        with_face = bool(keys_of(obj, BLINK) or keys_of(obj, OPEN))
        for vertex in obj.data.vertices:
            for group in vertex.groups:
                if group.group < len(names) and group.weight > .01:
                    name = names[group.group]
                    held[name] = held.get(name, 0.0) + group.weight
                    if with_face:
                        faces.add(name)

    def hair(bone):
        if not bone.use_deform or groups.get(bone.name) != HEAD or FACIAL.search(bone.name) and not LOCK.search(bone.name):
            return False
        return bool(LOCK.search(bone.name)) or (bone.name not in faces and bone.name in held and any(
            other.name in held for other in (bone.parent, *bone.children) if other and groups.get(other.name) == HEAD
            and other.name not in faces and not re.search(r"head|neck", other.name, re.I)))

    bones = {bone.name: bone for bone in rig.data.bones if hair(bone) and not re.search(r"^head|_head", bone.name, re.I)}

    def below(bone):
        """The longest way down from a bone."""
        after = [below(child) for child in bone.children if child.name in bones]
        longest = max(after, key=lambda way: sum(b.length for b in way), default=[])
        return [bone, *longest]

    chains, seen = [], set()
    for bone in rig.data.bones:
        if bone.name in bones and bone.name not in seen:
            chain = [b for b in below(bone) if b.name not in seen]
            seen.update(b.name for b in chain)
            while chain and chain[-1].name not in held:
                chain.pop()
            if chain:
                chains.append(chain)
    return chains


def straighten_eyes(rig, meshes, rigs, turn):
    """Points both eyes the same way, where only the rig's own pose does it: at rest they may look apart."""
    names = {bone.name for bone in rig.data.bones if GAZE.search(bone.name) and not LID.search(bone.name)}
    parents = {obj.parent_bone for _, _, obj, _ in meshes if rigs[obj] is rig and obj.parent_type == "BONE"}
    groups = {group.name for _, _, obj, _ in meshes if rigs[obj] is rig for group in obj.vertex_groups}
    names &= parents | groups
    head = next((bone for name in names for bone in rig.data.bones[name].parent_recursive
                 if re.search(r"head|spine\.006|face", bone.name, re.I)), None)
    if not names or head is None:
        return
    before = rig.data.pose_position
    rig.data.pose_position = "POSE"
    bpy.context.view_layer.update()
    posed = {name: rig.pose.bones[name].matrix.to_3x3().normalized() for name in (*names, head.name)}
    rig.data.pose_position = before
    bpy.context.view_layer.update()
    world = turn.to_matrix() @ rig.matrix_world.to_3x3().normalized()

    def moved(name):
        return posed[name] @ rig.data.bones[name].matrix_local.to_3x3().normalized().inverted()

    aside, middle = {}, {}
    still = moved(head.name).inverted()
    for name in names:
        look = world @ still @ moved(name) @ world.inverted() @ Vector((1, 0, 0))
        aside[name] = math.atan2(look.y, look.x)
        middle[name] = turn @ (rig.matrix_world @ rig.data.bones[name].head_local)
    centre = sum(point.y for point in middle.values()) / len(middle)
    sides = [[name for name in names if (middle[name].y - centre) * side > 0] for side in (1, -1)]
    if not all(sides):
        return
    # What both share is where the file's pose looks: only the part that brings them together counts.
    angle = (max((aside[name] for name in sides[0]), key=abs) - max((aside[name] for name in sides[1]), key=abs)) / 2
    if not .02 < abs(angle) < .6:
        return
    for side, chosen in zip((1, -1), sides):
        spin = Matrix.Rotation(side * angle, 3, "Z")
        for mesh, points, obj, normals in meshes:
            if rigs[obj] is not rig:
                continue
            whole = obj.parent_bone if obj.parent_type == "BONE" and obj.parent_bone in chosen else None
            mine = {group.index: group.name for group in obj.vertex_groups if group.name in chosen}
            held = {}
            for vertex in mesh.vertices if whole or mine else ():
                name = whole or next((mine[g.group] for g in vertex.groups if g.group in mine and g.weight > .3), None)
                if name:
                    held[vertex.index] = name
            for index, name in held.items():
                points[index] = middle[name] + spin @ (points[index] - middle[name])
            if normals and held:
                for loop in mesh.loops:
                    if loop.vertex_index in held:
                        normals[loop.index] = tuple(spin @ Vector(normals[loop.index]))
    print(f"Eyes: brought together by {abs(math.degrees(angle)):.0f} degrees each.", flush=True)


def eyes_of(groups, meshes, rig, rigs, put, place):
    """The eyeballs, or the irises painted on a flat eye: [(bones, middle, gain, how far aside, how far up)].

    `put` takes the meshes' points, already turned to face like Ratchet, and `place` the bones' own.
    """
    names = {bone.name for bone in rig.data.bones if GAZE.search(bone.name) and not LID.search(bone.name)
             and groups.get(bone.name) == HEAD}
    held = {}
    for mesh, points, obj, _ in meshes:
        if rigs[obj] is not rig:
            continue
        if obj.parent_type == "BONE" and obj.parent_bone in names:
            held.setdefault(obj.parent_bone, []).extend(put(point) for point in points)
            continue
        mine = {group.index: group.name for group in obj.vertex_groups if group.name in names}
        for vertex, point in zip(mesh.vertices, points) if mine else ():
            for group in vertex.groups:
                if group.group in mine and group.weight > .3:
                    held.setdefault(mine[group.group], []).append(put(point))
    out = []
    for side in (1, -1):
        bones = [name for name in held if place_of(rig, name, place).y * side > 0]
        if not bones:
            continue
        points = np.array([tuple(point) for name in bones for point in held[name]])
        middle = place_of(rig, max(bones, key=lambda name: len(held[name])), place)
        size = np.ptp(points, axis=0)
        if size[0] > .6 * max(size[1], size[2]):
            aside, up = .40, .22  # A whole ball turns in its place.
        else:
            # A flat one slides over the face: a part of its own width, so that it stays between the lids.
            radius = max(points[:, 0].max() - middle.x, .5 * size[1], 1e-4)
            aside, up = min(.40, .24 * size[1] / radius), min(.30, .10 * size[2] / radius)
        out.append((bones, middle, min(.8, aside / .30), aside, up))
    return out if len(out) == 2 else []


def place_of(rig, name, place):
    return place(rig.matrix_world @ rig.data.bones[name].head_local)


def hair_joints(chains, room, place):
    """Shares the free joints between the locks, the longest ones first: [(bones, joint, before)]."""
    points = [[place(bone.head_local) for bone in chain] + [place(chain[-1].tail_local)] for chain in chains]
    lengths = [sum((b - a).length for a, b in zip(way, way[1:])) for way in points]
    count = [0] * len(chains)
    for _ in range(room):
        open_ = [i for i, chain in enumerate(chains) if count[i] < len(chain) and lengths[i] > .25]
        if not open_:
            break
        count[max(open_, key=lambda i: lengths[i] ** .5 / (count[i] + 1))] += 1
    rows = [list(row) for row in CHAINS]
    lone = list(LONE)
    out = []
    for i in sorted(range(len(chains)), key=lambda i: -lengths[i]):
        chain, way, parts = chains[i], points[i], count[i]
        if not parts:
            continue
        # Cuts of about the same length, at the bones.
        cuts, walked = [0], 0.0
        for k in range(1, len(chain)):
            walked += (way[k] - way[k - 1]).length
            if len(cuts) < parts and (walked >= lengths[i] * len(cuts) / parts or len(chain) - k <= parts - len(cuts)):
                cuts.append(k)
        rows.sort(key=lambda row: (-min(len(row), len(cuts)), len(row)))
        joints = []
        while len(joints) < len(cuts):
            source = next((row for row in rows if row), None) if not joints or not lone else None
            if source is None:
                source = lone or next(row for row in rows if row)
            while source and len(joints) < len(cuts):
                joints.append(source.pop(0))
                if source is lone:
                    break
        before = -1
        for n, cut in enumerate(cuts):
            end = cuts[n + 1] if n + 1 < len(cuts) else len(chain)
            out.append((chain[cut:end], joints[n], before, way[cut], way[end] - way[cut]))
            before = joints[n]
    return out


def write(path, moving, pivots, softness):
    """Every free joint is written: one that holds nothing stays where it is, for those that hang from it."""
    rows = {}
    for joint in (*FACE, *itertools.chain(*CHAINS), *LONE):
        rows[joint] = (joint, 0, -1, *pivots[joint], 0.0, 0.0, 0.0)
    order = []
    for joint, kind, before, way in moving:
        rows[joint] = (joint, kind, before, *pivots[joint], *way)
        order.append(joint)
    order += [joint for joint in rows if joint not in order]
    path.write_bytes(b"MOT1" + struct.pack("<if3f", len(order), softness, *pivots[HEAD])
                     + b"".join(struct.pack("<3i6f", *rows[joint]) for joint in order))