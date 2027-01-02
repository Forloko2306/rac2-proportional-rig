"""Fit one user-supplied character to the Going Commando skin and export its materials."""

import argparse
import json
import math
from pathlib import Path
import re
import struct
import sys
from types import SimpleNamespace

import bpy
from mathutils import Matrix, Quaternion, Vector
from mathutils.kdtree import KDTree

sys.path.insert(0, str(Path(__file__).resolve().parent))
import model_checks


# Parts that stay out of the game, whatever the settings say.
PRIVATE = re.compile(r"genital|futa|penis|vagin|vulva|testic|nipple|anus|dildo|\bdick|\bcock\b|pussy|clitor|\bmy_?ass\b", re.I)


def open_model(path):
    if path.suffix.lower() == ".blend":
        bpy.ops.wm.open_mainfile(filepath=str(path), load_ui=False, use_scripts=False)
        return
    bpy.ops.wm.read_factory_settings(use_empty=True)
    suffix = path.suffix.lower()
    if suffix in {".gltf", ".glb"}:
        bpy.ops.import_scene.gltf(filepath=str(path))
    elif suffix == ".fbx":
        bpy.ops.import_scene.fbx(filepath=str(path))
    elif suffix == ".obj":
        bpy.ops.wm.obj_import(filepath=str(path))
    else:
        raise ValueError(f"Unsupported model format {suffix}")


def handles():
    """The meshes that only draw the controls of a skeleton."""
    return {bone.custom_shape for obj in bpy.context.scene.objects if obj.type == "ARMATURE" and obj.pose
            for bone in obj.pose.bones if bone.custom_shape}


def model_options(source):
    sidecar = source.with_suffix(source.suffix + ".json")
    options = json.loads(sidecar.read_text(encoding="utf-8-sig")) if sidecar.is_file() else {}
    if not isinstance(options, dict):
        raise ValueError("The model options must be a JSON object")
    return options


def outfit_options(options):
    if "outfits" in options:
        outfits = options["outfits"]
        if not isinstance(outfits, list) or not outfits:
            raise ValueError("outfits must be a nonempty list")
        keys = [row["id"] for row in outfits]
        if (any(not isinstance(key, str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,39}", key) for key in keys)
            or len(set(keys)) != len(keys)):
            raise ValueError("Outfit IDs must be unique lowercase names with letters, numbers, _ or -")
        return outfits
    scene_collections = bpy.context.scene.collection.children_recursive
    wardrobe_children = {child for c in scene_collections if c.name.casefold() in {"outfits", "wardrobe"}
                         for child in c.children}
    collections = [c for c in scene_collections if c in wardrobe_children
                   or re.search(r"(^outfit\s*[:_-]|\boutfit$)", c.name, re.I)]
    outfits = []
    for c in collections:
        key = re.sub(r"[^a-z0-9]+", "-", c.name.lower()).strip("-")[:40]
        if key:
            outfits.append({"id": key, "label": c.name, "collections": [c.name]})
    visible = {o.name for o in bpy.context.view_layer.objects if o.type == "MESH" and o.visible_get()}
    def visible_pieces(outfit):
        return sum(o.name in visible for o in bpy.data.collections[outfit["collections"][0]].all_objects)
    outfits.sort(key=lambda outfit: -visible_pieces(outfit))
    return outfits


def select_meshes(options, outfits, selected):
    view = bpy.context.view_layer
    def pieces(names):
        result = set()
        for name in names:
            collection = bpy.data.collections.get(name)
            if collection is None:
                raise ValueError(f"Collection {name!r} was not found")
            result.update(obj for obj in collection.all_objects if obj.type == "MESH")
        return result

    visible = {obj for obj in view.objects if obj.type == "MESH" and obj.visible_get()} - handles()
    group = set()
    if selected:
        wardrobe = pieces(name for outfit in outfits for name in outfit.get("collections", []))
        group = pieces(selected.get("collections", []))
        if "base_collections" in options:
            group |= pieces(options["base_collections"])
            visible = set()
        visible -= wardrobe
    # An outfit's own list wins over the one at the top of the settings file.
    chosen = selected.get("pieces", options.get("pieces"))
    if chosen is not None:
        # The list names every mesh worn; nothing else of the scene is kept.
        if not isinstance(chosen, list) or not chosen:
            raise ValueError("pieces must be a nonempty list of mesh names")
        visible = set()
    for name in list(chosen or []) + list(options.get("show", [])) + list(selected.get("show", [])):
        obj = bpy.context.scene.objects.get(name)
        if obj is None or obj.type != "MESH":
            raise ValueError(f"Mesh {name!r} was not found")
        group.add(obj)
    exclude = set(options.get("exclude", [])) | set(selected.get("exclude", []))
    objects = {obj for obj in group | visible if obj.name not in exclude and obj.data.polygons and not PRIVATE.search(obj.name)}
    if group:
        def open_layers(layer):
            children = [open_layers(child) for child in layer.children]
            needed = any(children) or any(obj in objects for obj in layer.collection.objects)
            if needed:
                layer.exclude = False
                layer.hide_viewport = False
                layer.collection.hide_viewport = False
            return needed
        open_layers(view.layer_collection)
        view.update()
        for obj in objects:
            obj.hide_viewport = False
            obj.hide_set(False)
    for obj in objects:
        for modifier in obj.modifiers:
            disabled = options.get("disable_modifiers", {}).get(obj.name, [])
            disabled = disabled + selected.get("disable_modifiers", {}).get(obj.name, [])
            # A drawn outline is a shell turned inside out around the model. The game shows it from both sides: it would
            # hide the model.
            shell = modifier.type == "SOLIDIFY" and modifier.use_flip_normals and not options.get("keep_outline", False)
            if modifier.name in disabled or shell:
                modifier.show_viewport = False
        shapes = selected.get("shape_keys", {}).get(obj.name, {})
        for name, value in shapes.items():
            key = obj.data.shape_keys.key_blocks.get(name) if obj.data.shape_keys else None
            if key is None:
                raise ValueError(f"Shape key {obj.name}/{name} was not found")
            key.value = float(value)
    return sorted(objects, key=lambda obj: obj.name)


SPINE = {
    "root": 0, "hips": 1, "pelvis": 1, "spine": 3, "spine0": 3,
    "spine1": 4, "spine2": 5, "spine3": 6, "chest": 5, "upperchest": 6,
    "neck": 7, "neck1": 7, "head": 8,
}
ARM = {
    "shoulder": -1, "clavicle": -1, "collar": -1, "upperarm": 0, "arm": 0,
    "forearm": 1, "lowerarm": 1, "elbow": 1, "hand": 3, "wrist": 3,
}
LEG = {
    "thigh": 0, "upleg": 0, "upperleg": 0, "hip": 0, "shin": 1, "calf": 1, "lowerleg": 1,
    "leg": 1, "knee": 1, "foot": 2, "ankle": 2, "toe": 3, "toebase": 3, "toes": 3,
}
DIGITS = {"index": 4, "middle": 7, "ring": 10, "pinky": 13, "little": 13, "thumb": 16}


FINGER = re.compile(r"(?:f|hand)?(index|middle|ring|pinky|little|thumb)(\d+)(?:base)?")
# What Source and 3ds Max put before a bone's name: bip_, Bip01_, ValveBiped.Bip01_.
BIPED = re.compile(r"^(?:valvebiped[._ -]*)?bip\d*[ ._-]+")
BIPED_FINGERS = ("thumb", "index", "middle", "ring", "pinky")
TWIST = re.compile(r"twist|_roll(?:[_.-]|$)", re.I)


def zero_based_fingers(rig):
    """Some rigs number the finger bones from 0 (index_0, index_1, index_2)."""
    return any(re.search(r"(?:index|middle|ring|pinky|little|thumb)[_ .-]?0(?:[_ .-]|$)", b.name, re.I)
               for b in rig.data.bones)


def control_joint(name, zero_based=False):
    """The joint that a control of the skeleton moves: c_head.x, thigh_ik.l, forearm_fk.r."""
    plain = re.sub(r"[_.-](?:ik|fk)(?=[_.-]|$)", "", name, flags=re.I)
    plain = re.sub(r"^c_|^(?:(?:ctrl|mch|tgt|org|tweak)[_.-])+", "", plain, flags=re.I)
    if plain != name and re.fullmatch(r"spine\.00\d", plain, re.I):
        plain = "DEF-" + plain  # Rigify counts its spine from the hips.
    return target_joint(plain, zero_based) if plain != name else None


CONTROL = re.compile(r"(?:ctrl|mch|tgt|org|tweak)[_.-]", re.I)


def turn_fingers(rig, joints):
    """Some skeletons number the fingers from their tips: the bone nearest the hand is the first one."""
    for arm in (53, 73):
        hand = next((rig.data.bones[name] for name, joint in joints.items() if joint == arm + 3), None)
        for start in sorted(set(DIGITS.values())) if hand is not None else ():
            length = 2 if start == DIGITS["thumb"] else 3
            numbers = {}
            for name, joint in joints.items():
                found = re.search(r"(?:index|middle|ring|pinky|little|thumb)[_ .-]?(\d+)(?!\d)(?!.*(?:base|palm|meta))", name, re.I)
                if arm + start <= joint < arm + start + length and found:
                    numbers.setdefault(int(found[1]), []).append(name)
            if len(numbers) < 2:
                continue
            low, high = min(numbers), max(numbers)
            away = {number: min((rig.data.bones[name].head_local - hand.head_local).length for name in numbers[number])
                    for number in (low, high)}
            if away[low] > 1.15 * away[high]:
                for number, names in numbers.items():
                    joints.update(dict.fromkeys(names, arm + start + min(high - number, length - 1)))


def named_joints(rig, zero_based):
    """The joint of every bone whose name tells it."""
    joints = {}
    for bone in rig.data.bones:
        joint = target_joint(bone.name, zero_based)
        if joint is not None:
            joints[bone.name] = joint
    if not {92, 98} & set(joints.values()):
        # No thigh: what this skeleton calls a leg is one, when it has a shin under it.
        legs = {name for name, joint in joints.items() if joint in {93, 99}
                and re.search(r"(?<![a-z])leg(?![a-z])", name, re.I)}
        if legs and any(joint in {93, 99} for name, joint in joints.items() if name not in legs):
            joints.update({name: joints[name] - 1 for name in legs})
    turn_fingers(rig, joints)
    return joints


def followed_joint(rig, name, groups, seen=None):
    """The joint of the bone that this one copies: some skeletons hang all their bones from the root."""
    seen = seen if seen is not None else set()
    bone = rig.pose.bones.get(name) if rig.pose else None
    while bone is not None and bone.name not in seen:
        seen.add(bone.name)
        if groups.get(bone.name):
            return groups[bone.name]
        for constraint in bone.constraints:
            if constraint.type not in {"COPY_TRANSFORMS", "COPY_LOCATION", "CHILD_OF", "ARMATURE"} or constraint.mute:
                continue
            for way in constraint.targets if constraint.type == "ARMATURE" else [constraint]:
                if getattr(way, "target", None) == rig and getattr(way, "subtarget", ""):
                    joint = followed_joint(rig, way.subtarget, groups, seen)
                    if joint:
                        return joint
        bone = bone.parent
    return None


def hung_from(obj):
    """The skeleton and the bone that a piece without weights hangs from: its parent, or a constraint."""
    seen = set()
    while obj is not None and obj not in seen:
        seen.add(obj)
        for constraint in obj.constraints:
            if constraint.mute or constraint.influence < .5:
                continue
            for way in constraint.targets if constraint.type == "ARMATURE" else [constraint]:
                rig = getattr(way, "target", None)
                if (constraint.type in {"CHILD_OF", "COPY_TRANSFORMS", "COPY_LOCATION", "ARMATURE"} and rig is not None
                        and rig.type == "ARMATURE" and getattr(way, "subtarget", "")):
                    return rig, way.subtarget
        if obj.parent is not None and obj.parent.type == "ARMATURE":
            return obj.parent, obj.parent_bone if obj.parent_type == "BONE" else None
        obj = obj.parent
    return None, None


def target_joint(name, zero_based=False):
    label = name.lower().rsplit(":", 1)[-1]
    if label == "root.x":
        return 1
    arp_spine = re.fullmatch(r"spine_0([1-4])\.x", label)
    if arp_spine:
        return 2 + int(arp_spine[1])
    if label in {"head.x", "neck.x"}:
        return SPINE[label[:-2]]
    skinned_tail = re.fullmatch(r"skn_tail_(\d+)", label)
    if skinned_tail:
        return 104 + max(0, min(int(skinned_tail[1]) - 1, 6))
    if re.fullmatch(r"尾[_ .-]?\d+(?:[_ .-]\d+)*", label):
        return 104 if re.match(r"尾[_ .-]?0*1(?:[_ .-]|$)", label) else None
    rigify_spine = re.fullmatch(r"def-spine(?:\.00([1-6]))?", label)
    if rigify_spine:
        return (1, 3, 4, 5, 6, 7, 8)[int(rigify_spine[1] or 0)]
    biped = BIPED.match(label) is not None
    label = BIPED.sub("", label) if biped else re.sub(r"^(def[-_.]|mixamorig\d*[:_]?)", "", label)
    numbered = re.fullmatch(r"joint[_ .-]?(\d{1,3})", label)
    if numbered:
        number = int(numbered[1])
        return number if number < 111 else None

    side = None
    for pattern in (r"^(left|right)[_. -]*", r"[_. -]*(left|right)$", r"^([lr])[_. -]+", r"[_. -]+([lr])$"):
        match = re.search(pattern, label)
        if match:
            side = match[1][0]
            label = label[:match.start()] + label[match.end():]
            break
    label = re.sub(r"[^a-z0-9]", "", label)
    if biped:
        # Source numbers the fingers from the thumb (Finger0, Finger01, Finger02) and its last spine bone is the fourth.
        digit = re.fullmatch(r"finger([0-4])([0-2]?)", label)
        if digit and side:
            finger = BIPED_FINGERS[int(digit[1])]
            return (73 if side == "l" else 53) + DIGITS[finger] + min(int(digit[2] or 0), 1 if finger == "thumb" else 2)
        label = {"toe0": "toe", "head1": "head", "spine4": "spine3"}.get(label, label)
    if side:
        arm, leg = (73, 98) if side == "l" else (53, 92)
        label = re.sub(r"^c(?=(?:armtwistoffset|(?:index|middle|ring|pinky|thumb)\d+(?:base)?)$)", "", label)
        label = re.sub(r"^(arm|forearm|thigh|leg)(?:stretch|twist(?:offset)?)$", r"\1", label)
        if label in ARM:
            return arm + ARM[label]
        if label in LEG:
            return leg + LEG[label]
        if re.fullmatch(r"(?:toes|bigtoe|smalltoe)\d*", label):
            return leg + LEG["toe"]
        digit = FINGER.fullmatch(label)
        if digit:
            finger, segment = digit.groups()
            segment = int(segment) - (0 if zero_based else 1)
            return arm + DIGITS[finger] + max(0, min(segment, 1 if finger == "thumb" else 2))
    tail = re.fullmatch(r"tail(\d*)", label)
    if tail:
        return 104 + max(0, min(int(tail[1] or 1) - 1, 6))
    return SPINE.get(re.sub(r"0{1,2}(?=[1-9]$)", "", label))


def twisted_joint(name):
    """The joint of a bone that only twists a limb, such as bip_lowerArm_r_twist2, by the limb it is named after."""
    if not TWIST.search(name):
        return None
    plain = re.sub(r"[_. -]*(?:twist|roll)(?:[_. -]*(?:bone|offset|\d+))*", "", name, flags=re.I)
    joint = target_joint(plain)
    return joint if joint is not None and 52 <= joint < 104 else None


# What a skeleton needs to carry Ratchet's.
NEEDED = (1, 8, 53, 54, 73, 74, 92, 93, 98, 99)


def recognised(rig):
    return set(NEEDED) <= set(named_joints(rig, zero_based_fingers(rig)).values())


NEXT = {1: 3, 3: 4, 4: 5, 5: 6, 6: 7, 7: 8,
        52: 53, 53: 54, 54: 56, 56: 57, 72: 73, 73: 74, 74: 76, 76: 77,
        92: 93, 93: 94, 94: 95, 98: 99, 99: 100, 100: 101}
for shoulder in (53, 73):
    for digit in (4, 7, 10, 13, 16):
        for finger in range(1 if digit == 16 else 2):
            joint = shoulder + digit + finger
            NEXT[joint] = joint + 1
NEXT.update({joint: joint + 1 for joint in range(104, 110)})


def choose_rotation(front, rigs):
    angles = {"+X": 0, "-X": math.pi, "+Y": -math.pi / 2, "-Y": math.pi / 2}
    if front is not None:
        if front not in angles:
            raise ValueError('The optional "front" must be +X, -X, +Y or -Y')
        return Quaternion((0, 0, 1), angles[front])
    for rig in rigs:
        positions = {target_joint(b.name): rig.matrix_world @ b.head_local for b in rig.data.bones}
        for right, left in ((53, 73), (92, 98)):
            if right in positions and left in positions:
                side = positions[left] - positions[right]
                if math.hypot(side.x, side.y) > 1e-6:
                    return Quaternion((0, 0, 1), math.pi / 2 - math.atan2(side.y, side.x))
    return Quaternion((0, 0, 1), math.pi / 2)


def standing_cloud(cloud, height, ref_floor, ref_crown, ref_shins=None):
    """Scale a T-pose point cloud to Ratchet's height, its shins on Ratchet's shins."""
    floor, crown = min(p.z for p in cloud), max(p.z for p in cloud)
    scale = (ref_crown - ref_floor) / max(crown - floor, 1e-6)
    pts = [Vector(((p.x) * scale, (p.y) * scale, (p.z - floor) * scale + ref_floor)) for p in cloud]
    shins = [p for p in pts if ref_floor + .08 * height <= p.z <= ref_floor + .25 * height]
    if shins:
        cx = (min(p.x for p in shins) + max(p.x for p in shins)) * .5
        cy = (min(p.y for p in shins) + max(p.y for p in shins)) * .5
        tx, ty = ref_shins or (0., 0.)
        pts = [Vector((p.x - cx + tx, p.y - cy + ty, p.z)) for p in pts]
    return pts


def best_rigless_turn(cloud, ref_cloud):
    """Pick the quarter turn that makes a model without a skeleton face like Ratchet.

    A T-pose has its arms across the body (Ratchet's Y axis) and its toes pointing
    forward (+X); the shape comparison only settles a model that shows neither."""
    floor, crown = min(p.z for p in cloud), max(p.z for p in cloud)
    height = crown - floor
    upper = [p for p in cloud if p.z >= floor + .45 * height]
    if height > 1e-6 and upper:
        width_x = max(p.x for p in upper) - min(p.x for p in upper)
        width_y = max(p.y for p in upper) - min(p.y for p in upper)
        if max(width_x, width_y) > 1.3 * min(width_x, width_y):
            angles = (0, math.pi) if width_y > width_x else (math.pi / 2, -math.pi / 2)
            reach = []
            for angle in angles:
                turn = Quaternion((0, 0, 1), angle)
                pts = [turn @ p for p in cloud]
                shins = [p for p in pts if floor + .08 * height <= p.z <= floor + .25 * height]
                feet = [p for p in pts if p.z <= floor + .06 * height]
                if not shins or not feet:
                    break
                cx = (min(p.x for p in shins) + max(p.x for p in shins)) * .5
                reach.append(((max(p.x for p in feet) - cx) - (cx - min(p.x for p in feet)), turn))
            if len(reach) == 2 and abs(reach[0][0] - reach[1][0]) > .02 * height:
                return max(reach, key=lambda item: item[0])[1]
    ref_floor, ref_crown = min(p.z for p in ref_cloud), max(p.z for p in ref_cloud)
    height = ref_crown - ref_floor
    ref_shin = [p for p in ref_cloud if ref_floor + .08 * height <= p.z <= ref_floor + .25 * height]
    ref_shins = ((min(p.x for p in ref_shin) + max(p.x for p in ref_shin)) * .5,
                 (min(p.y for p in ref_shin) + max(p.y for p in ref_shin)) * .5)
    step = max(1, len(cloud) // 3000)
    sample = cloud[::step]
    ref_sample = ref_cloud[::max(1, len(ref_cloud) // 3000)]
    ref_tree = KDTree(len(ref_cloud))
    for i, p in enumerate(ref_cloud):
        ref_tree.insert(p, i)
    ref_tree.balance()
    best = None
    for angle in (0, math.pi / 2, math.pi, -math.pi / 2):
        turn = Quaternion((0, 0, 1), angle)
        pts = standing_cloud([turn @ p for p in sample], height, ref_floor, ref_crown, ref_shins)
        tree = KDTree(len(pts))
        for i, p in enumerate(pts):
            tree.insert(p, i)
        tree.balance()
        score = (sum(ref_tree.find(p)[2] for p in pts) / len(pts)
                 + sum(tree.find(p)[2] for p in ref_sample) / len(ref_sample))
        if best is None or score < best[0]:
            best = (score, turn)
    return best[1]


def crotch_height(tris, floor, height, shin_x, leg_y, start):
    """Height of the crotch, seen from the front between the legs.

    Between the legs the surfaces face sideways (inner thighs, even touching ones);
    at the crotch, or the hem of a skirt or shorts, they face forward. The crotch is the
    bottom of the forward-facing block that runs down from the waist."""
    cell = .01 * height
    rows = int((start - floor) / cell) + 1
    covered = [False] * rows
    half = .12 * leg_y
    for a, b, c in tris:
        if (a.x + b.x + c.x) / 3 < shin_x or min(a.z, b.z, c.z) > start:
            continue  # Behind the legs hang tails, capes and coat tails.
        if min(a.y, b.y, c.y) > half or max(a.y, b.y, c.y) < -half:
            continue
        normal = (b - a).cross(c - a)
        if normal.length < 1e-12 or abs(normal.x) < 1.5 * abs(normal.y):
            continue
        n = max(2, int(max((a - b).length, (b - c).length, (c - a).length) / (cell * .5)) + 1)
        for i in range(n + 1):
            for j in range(n + 1 - i):
                p = a + (b - a) * (i / n) + (c - a) * (j / n)
                if abs(p.y) <= half and floor <= p.z <= start:
                    covered[int((p.z - floor) / cell)] = True
    row, gap = rows - 1, 0
    while row >= 0 and not covered[row]:
        row -= 1
    bottom = row
    while row >= 0 and gap < 3:
        if covered[row]:
            bottom, gap = row, 0
        else:
            gap += 1
        row -= 1
    return floor + bottom * cell if bottom >= 0 else None


def body_landmarks(cloud, tris):
    """Measure a standing T-pose: legs, crotch, arm line and chest width."""
    floor, crown = min(p.z for p in cloud), max(p.z for p in cloud)
    height = crown - floor
    if height < 1e-6:
        return None
    shins = [p for p in cloud if floor + .08 * height <= p.z <= floor + .25 * height]
    left, right = [p for p in shins if p.y >= 0], [p for p in shins if p.y < 0]
    if len(left) < 3 or len(right) < 3:
        return None
    mid = lambda points, axis: (min(p[axis] for p in points) + max(p[axis] for p in points)) * .5
    leg_y = (mid(left, 1) - mid(right, 1)) * .5
    span = max(abs(p.y) for p in cloud)
    arms = [p for p in cloud if .55 * span <= abs(p.y) <= .9 * span]
    if leg_y <= 1e-3 or len(arms) < 6:
        return None
    zs, xs = sorted(p.z for p in arms), sorted(p.x for p in arms)
    if zs[int(len(zs) * .9)] - zs[int(len(zs) * .1)] > .2 * height:
        return None  # The arms are not held out to the sides.
    arm_z, arm_x = zs[len(zs) // 2], xs[len(xs) // 2]
    # The chest below the arm line, leaving out sleeves, hands and capes hanging at the sides.
    chest = [p for p in cloud if arm_z - .2 * height <= p.z <= arm_z - .1 * height and abs(p.y) < .5 * span]
    if not chest:
        return None
    widths = sorted(abs(p.y) for p in chest)
    torso_w = widths[int(len(widths) * .95)]
    shin_x = (min(p.x for p in shins) + max(p.x for p in shins)) * .5
    crotch = crotch_height(tris, floor, height, shin_x, leg_y, arm_z - .1 * height)
    if crotch is None or not 0 < torso_w < .6 * span:
        return None
    # A shape that measures outside a plausible standing body keeps Ratchet's skeleton.
    if not (.15 <= (crotch - floor) / height <= .65 and .4 <= (arm_z - floor) / height <= .92
            and arm_z - crotch > .15 * height):
        return None
    return {"floor": floor, "crotch": crotch, "arm_z": arm_z, "arm_x": arm_x,
            "torso_w": torso_w, "span": span, "leg_y": leg_y}


def fit_rigless_pivots(cloud, tris, ref_cloud, ref_tris, native):
    """Place Ratchet's joints inside a model that has no skeleton of its own."""
    r, m = body_landmarks(ref_cloud, ref_tris), body_landmarks(cloud, tris)
    if not r or not m:
        return None
    knots = [(r["floor"], m["floor"]), (r["crotch"], m["crotch"]), (r["arm_z"], m["arm_z"])]

    def lower(z):
        for (a0, b0), (a1, b1) in zip(knots, knots[1:]):
            if z <= a1:
                return b0 + (z - a0) * (b1 - b0) / (a1 - a0)
        return z + m["arm_z"] - r["arm_z"]

    def along_arm(y):
        a = abs(y)
        if a <= r["torso_w"]:
            a = a * m["torso_w"] / r["torso_w"]
        else:
            a = m["torso_w"] + (a - r["torso_w"]) * (m["span"] - m["torso_w"]) / (r["span"] - r["torso_w"])
        return math.copysign(a, y)

    lift = m["arm_z"] - r["arm_z"]
    hips = lower(native[1].z) - native[1].z
    ref_height = max(p.z for p in ref_cloud) - r["floor"]
    height = max(p.z for p in cloud) - m["floor"]

    def arm_line(points, marks, tall, side):
        """Straight line through the middle of one arm, from the shoulder to the hand.

        Pads, cuffs and gloves make single slices bumpy; a line through all of them is not."""
        samples = []
        start, end = marks["torso_w"] * 1.15, marks["span"] * .9
        for k in range(10):
            reach = start + (end - start) * k / 9
            ring = [p for p in points if (p.y > 0) == (side > 0) and abs(abs(p.y) - reach) <= .04 * marks["span"]
                    and abs(p.z - marks["arm_z"]) <= .2 * tall]
            if len(ring) >= 3:
                samples.append((reach, (min(p.x for p in ring) + max(p.x for p in ring)) * .5,
                                (min(p.z for p in ring) + max(p.z for p in ring)) * .5))
        if len(samples) < 4:
            return None
        mean = [sum(s[i] for s in samples) / len(samples) for i in range(3)]
        spread = sum((s[0] - mean[0]) ** 2 for s in samples)
        if spread < 1e-9:
            return None
        slopes = [sum((s[0] - mean[0]) * (s[i] - mean[i]) for s in samples) / spread for i in (1, 2)]
        return lambda reach: Vector((mean[1] + slopes[0] * (reach - mean[0]), 0,
                                     mean[2] + slopes[1] * (reach - mean[0])))

    lines = {(name, side): arm_line(points, marks, tall, side)
             for name, points, marks, tall in (("ref", ref_cloud, r, ref_height), ("model", cloud, m, height))
             for side in (1, -1)}

    def arm_center(name, side, reach, marks):
        line = lines[(name, side)]
        return line(max(reach, marks["torso_w"] * 1.15)) if line else None
    pivots = []
    for joint, point in enumerate(native):
        q = point.copy()
        if joint == 0:
            pass
        elif 92 <= joint <= 103:
            q.z, q.y = lower(point.z), point.y * m["leg_y"] / r["leg_y"]
        elif 52 <= joint <= 91:
            q.x, q.y, q.z = point.x + m["arm_x"] - r["arm_x"], along_arm(point.y), point.z + lift
            # Follow the arm itself where it reaches forward, back, up or down.
            side = 1 if point.y > 0 else -1
            native_arm = arm_center("ref", side, abs(point.y), r)
            model_arm = arm_center("model", side, abs(q.y), m)
            if native_arm and model_arm:
                q.x = point.x - native_arm.x + model_arm.x
                q.z = point.z - native_arm.z + model_arm.z
        elif 8 <= joint <= 51:
            q.z = point.z + lift
        elif joint >= 104:
            q.z = point.z + hips
        else:
            q.z = lower(point.z)
        pivots.append(q)
    return pivots


OTHER_TAIL = re.compile(r"hair|pony|pig|twin|coat|skirt|cloth|dress|cape|ribbon|scarf|horse|ctrl|control|_ik|_fk", re.I)


def tail_chain(rig, groups):
    """The bones of a tail named in a way target_joint does not know, from the hips to its tip."""
    named = {bone.name for bone in rig.data.bones if bone.use_deform and len(re.findall("tail", bone.name, re.I)) == 1
             and not OTHER_TAIL.search(bone.name)}

    def below(bone):
        """The longest line of tail bones from this one; those between two of them are passed over."""
        longest = max((below(child) for child in bone.children), key=len, default=[])
        return [bone, *longest] if bone.name in named else longest

    best = []
    for bone in rig.data.bones:
        if bone.name not in named:
            continue
        above = bone.parent
        while above is not None and above.name not in groups and above.name not in named:
            above = above.parent
        # It hangs from the hips or the lower back.
        if above is not None and groups.get(above.name) in (0, 1, 2, 3, 4):
            line = below(bone)
            best = line if len(line) > len(best) else best
    return best if len(best) >= 3 else []


def driving_bones(rig, groups):
    """The controls that a bone copies exactly: what hangs from CTRL.chest hangs from the chest that follows it."""
    drivers = {}
    for bone in rig.pose.bones if rig.pose else ():
        if groups.get(bone.name):
            for constraint in bone.constraints:
                if (constraint.type == "COPY_TRANSFORMS" and not constraint.mute and constraint.influence > .99
                        and constraint.target == rig and constraint.subtarget and constraint.subtarget not in groups):
                    drivers.setdefault(constraint.subtarget, groups[bone.name])
    return drivers


def lone_bones(rig, groups, pieces):
    """Gives a joint to the bones tied to nothing, such as a mask's own: that of the model's surface around what they hold.
    The piece then moves as one, instead of each point following whatever is nearest."""
    alone, around = {}, []
    for positions, obj in pieces:
        names = {group.index: group.name for group in obj.vertex_groups if group.name in rig.data.bones}
        for vertex, position in zip(obj.data.vertices, positions):
            held = [(names[group.group], group.weight) for group in vertex.groups if group.group in names and group.weight > .01]
            if not held:
                continue
            name = max(held, key=lambda item: item[1])[0]
            if name in groups:
                around.append((position, groups[name]))
            elif rig.data.bones[name].use_deform:
                alone.setdefault(name, []).append(position)
    if not alone or not around:
        return
    index = KDTree(len(around))
    for place, (position, _) in enumerate(around):
        index.insert(position, place)
    index.balance()
    tall = max(p.z for p, _ in around) - min(p.z for p, _ in around)
    for name, points in alone.items():
        if max(max(p[axis] for p in points) - min(p[axis] for p in points) for axis in range(3)) > .4 * tall:
            continue  # It holds the whole body: no single joint can.
        votes = {}
        for point in points[::max(1, len(points) // 500)]:
            _, place, _ = index.find(point)
            votes[around[place][1]] = votes.get(around[place][1], 0) + 1
        groups[name] = max(votes, key=votes.get)
        print(f"Bone {name!r} is tied to nothing: it goes with joint {groups[name]}.", flush=True)


def held_weights(rig, objects):
    """How much of the meshes each bone of this skeleton holds."""
    held = {}
    for obj in objects:
        names = {group.index: group.name for group in obj.vertex_groups if group.name in rig.data.bones}
        for vertex in obj.data.vertices:
            for group in vertex.groups:
                if group.group in names and group.weight > .01:
                    held[names[group.group]] = held.get(names[group.group], 0.0) + group.weight
    return held


class RigFit:
    def __init__(self, rig, normalize, native, align_arms=False, held=None):
        self.groups = {}
        self.tail = []  # The joints of a tail found by tail_chain, from the hips.
        anchors = {}
        priorities = {}
        zero_based = zero_based_fingers(rig)
        named = named_joints(rig, zero_based)
        starts, holding = {}, {}  # Of each joint: the bones that can place it, and those that hold the meshes.
        for bone in rig.data.bones:
            joint = named.get(bone.name)
            if joint is not None:
                palm = re.fullmatch(r"c?(?:index|middle|ring|pinky|thumb)1_base\.([lr])", bone.name, re.I) if align_arms else None
                if palm:
                    self.groups[bone.name] = 76 if palm[1].lower() == "l" else 56
                    continue
                self.groups[bone.name] = joint
                # Auto-Rig Pro splits the weights along an upper arm or thigh.
                # Their untwisted chain locates the actual start of the joint.
                auxiliary = re.search(r"[_.](?:stretch|twist(?:_offset)?)\.[lr]$", bone.name, re.I)
                if not auxiliary:
                    starts.setdefault(joint, []).append(bone)
                if held and held.get(bone.name):
                    holding.setdefault(joint, []).append((held[bone.name], bone))
                priority = (not auxiliary, bone.use_deform)
                if joint not in anchors or priority > priorities[joint]:
                    anchors[joint] = normalize(rig.matrix_world @ bone.head_local)
                    priorities[joint] = priority
        for joint, bones in holding.items():
            # A file can keep a second skeleton that holds nothing, with its elbows elsewhere: the joint is where the
            # bones that hold the meshes start.
            placed = starts.get(joint, [])
            total = sum(weight for weight, _ in bones)
            chosen = max(placed, key=lambda bone: bone.use_deform, default=None)
            if len(placed) < 2 or held.get(chosen.name, 0.0) > .02 * total:
                continue
            heavy = [bone for weight, bone in bones if weight > .2 * total]
            nearest = min(placed, key=lambda bone: min(((bone.head_local - other.head_local).length for other in heavy), default=0.0))
            place = normalize(rig.matrix_world @ nearest.head_local)
            if (place - anchors[joint]).length > .15:
                anchors[joint] = place
        for base in (69, 89):
            # Ratchet's thumb has two joints: the second one of the model's three bones places the last.
            tips = [normalize(rig.matrix_world @ bone.head_local) for bone in starts.get(base + 1, []) if bone.use_deform]
            if base in anchors and len(tips) > 1:
                anchors[base + 1] = min(tips, key=lambda place: (place - anchors[base]).length)
        self.free_tail(anchors, native)
        # The joints of the controls, by their names. They hold the pieces hung from them, and help the bones that
        # hang from the root: a bone without any joint leaves its points to the nearest part of the body.
        self.controls = {bone.name: joint for bone in rig.data.bones
                         if bone.name not in self.groups and (not bone.use_deform or CONTROL.match(bone.name))
                         for joint in [control_joint(bone.name, zero_based)] if joint is not None}
        known = {**self.controls, **self.groups}
        for bone in rig.data.bones:
            # The pieces of a limb cut for its twist: forearm.L.001.
            whole = re.sub(r"(?<=[_.-][lr])\.\d{3}$", "", bone.name, flags=re.I)
            if bone.name not in known and whole in self.groups:
                known[bone.name] = self.groups[whole]
        if not any(joint in anchors for joint in range(104, 111)):
            # A long tail is spread over the seven joints of Ratchet's.
            chain = tail_chain(rig, known)
            for place, bone in enumerate(chain):
                joint = 104 + (place if len(chain) <= 7 else place * 7 // len(chain))
                self.groups[bone.name] = joint
                anchors.setdefault(joint, normalize(rig.matrix_world @ bone.head_local))
            if chain:
                known.update({bone.name: self.groups[bone.name] for bone in chain})
                self.tail = sorted({self.groups[bone.name] for bone in chain})
                print(f"Tail: {len(chain)} bones follow Ratchet's tail.", flush=True)
        drivers = driving_bones(rig, self.groups)
        for bone in rig.data.bones:
            ancestor = bone
            while ancestor is not None and ancestor.name not in self.groups and ancestor.name not in drivers:
                ancestor = ancestor.parent
            if ancestor is not None:
                self.groups[bone.name] = self.groups[ancestor.name] if ancestor.name in self.groups else drivers[ancestor.name]
            if bone.name not in named and self.groups.get(bone.name) == 0:
                joint = followed_joint(rig, bone.name, known)
                if joint:
                    self.groups[bone.name] = joint
            if bone.name not in named:
                # A twist bone hung from another limb, or from nothing, goes with the limb it is named after.
                joint = twisted_joint(bone.name)
                if joint is not None and model_checks.region(joint) != model_checks.region(self.groups.get(bone.name) or 0):
                    self.groups[bone.name] = joint

        self.named = named
        self.known = known  # With the joints of the controls, for the bones that have none.
        self.fitted = all(j in anchors for j in NEEDED)
        self.anchors = anchors
        self.native = native
        self.frames = {}
        for joint, pivot in anchors.items():
            successor = NEXT.get(joint)
            if successor not in anchors:
                continue
            source = anchors[successor] - pivot
            target = native[successor] - native[joint]
            if min(source.length, target.length) > 1e-5:
                axis = source.normalized()
                self.frames[joint] = (axis, max(.25, min(3.0, target.length / source.length)),
                                      source.rotation_difference(target))

    def free_tail(self, anchors, native):
        """Some tails start in the middle of the hips. Bent from there, as Ratchet's is, one would go through the body:
        the bones inside it stay with the hips, and the first joint is where the tail comes out."""
        joints = sorted(joint for joint in anchors if joint >= 104)
        if 1 not in anchors or not joints:
            return
        room = .5 * (native[1] - native[104]).length
        inside = 0
        while inside < len(joints) and ((anchors[joints[inside]] - anchors[1]) * Vector((1, 1, 0))).length < room:
            inside += 1
        if not inside or len(joints) - inside < 3:
            return
        moved = {joint: 104 + place - inside if place >= inside else 1 for place, joint in enumerate(joints)}
        self.groups = {name: moved.get(joint, joint) for name, joint in self.groups.items()}
        places = [anchors.pop(joint) for joint in joints][inside:]
        anchors.update({104 + place: point for place, point in enumerate(places)})

    def point(self, joint, point):
        if joint not in self.anchors:
            return point
        delta = point - self.anchors[joint]
        if joint in self.frames:
            axis, stretch, turn = self.frames[joint]
            delta = turn @ (delta + axis * (delta.dot(axis) * (stretch - 1)))
        return self.native[joint] + delta


def source_pivots(fit, parents):
    anchors = fit.anchors.copy()
    for middle, first, last in ((2, 1, 3), (55, 54, 56), (75, 74, 76)):
        if middle not in anchors and first in anchors and last in anchors:
            before = (fit.native[middle] - fit.native[first]).length
            after = (fit.native[last] - fit.native[middle]).length
            anchors[middle] = anchors[first].lerp(anchors[last], before / (before + after))
    pivots = []
    for joint, parent in enumerate(parents):
        fallback = fit.native[joint] if parent < 0 else pivots[parent] + fit.native[joint] - fit.native[parent]
        pivots.append(anchors.get(joint, fallback))
    return pivots


def align_arm_rest_pose(pivots, native, legs=False):
    """Match the native rest directions while keeping the source joint positions and limb lengths.

    Every segment turns rigidly around its own source pivot, so the mesh keeps its shape: only
    the limbs' rest angles change, which Ratchet's animations need to read the same on the model."""
    original = [point.copy() for point in pivots]
    transforms = {}

    def align_segment(start, end, joints):
        source = original[end] - original[start]
        target = native[end] - native[start]
        rotation = source.rotation_difference(target) if min(source.length, target.length) > 1e-5 else Quaternion()
        for joint in joints:
            transforms[joint] = (original[start], pivots[start].copy(), rotation)
            pivots[joint] = pivots[start] + rotation @ (original[joint] - original[start])

    def palm_frame(points, wrist):
        across = (points[wrist + 1] - points[wrist + 10]).normalized()
        forward = points[wrist + 4] - points[wrist]
        forward = (forward - across * forward.dot(across)).normalized()
        return Matrix((forward, across, forward.cross(across))).transposed()

    for shoulder in (53, 73):
        elbow, wrist = shoulder + 1, shoulder + 3
        align_segment(shoulder, elbow, (shoulder, elbow))
        align_segment(elbow, wrist, (elbow, elbow + 1, wrist, shoulder + 18))
        source_frame, target_frame = palm_frame(original, wrist), palm_frame(native, wrist)
        rotation = target_frame @ source_frame.transposed() if abs(source_frame.determinant()) > .99 else transforms[wrist][2]
        center = pivots[wrist].copy()
        for joint in range(wrist, shoulder + 18):
            transforms[joint] = (original[wrist], center, rotation)
            pivots[joint] = center + rotation @ (original[joint] - original[wrist])
    if legs:
        # Thigh and shin turn rigidly to Ratchet's rest directions. The foot only follows the
        # ankle: it keeps its own orientation, so its sole stays as flat as the model's.
        for hip in (92, 98):
            knee, ankle = hip + 1, hip + 2
            align_segment(hip, knee, (hip, knee))
            align_segment(knee, ankle, (knee, ankle))
            heel = pivots[ankle].copy()
            for joint in range(ankle, hip + 6):
                transforms[joint] = (original[ankle], heel, Quaternion())
                pivots[joint] = heel + (original[joint] - original[ankle])

    def adjust(point, skin, direction=False):
        displacement = Vector()
        for joint, weight in zip(*skin):
            if weight and joint in transforms:
                start, end, rotation = transforms[joint]
                transformed = rotation @ point if direction else end + rotation @ (point - start)
                displacement += (transformed - point) * weight
        return point + displacement

    return adjust


def align_tail_rest_pose(pivots, native, joints):
    """Turn each segment of the tail the way Ratchet's goes at rest, straight back. His animations bend it down from there:
    a tail that hangs already would come out in front, between the legs."""
    original = [point.copy() for point in pivots]
    transforms, rotation = {}, Quaternion()
    for joint, after in zip(joints, [*joints[1:], None]):
        if after is not None:
            source, target = original[after] - original[joint], native[after] - native[joint]
            if min(source.length, target.length) > 1e-5:
                rotation = source.rotation_difference(target)
        transforms[joint] = (original[joint], pivots[joint].copy(), rotation)
        if after is not None:
            pivots[after] = pivots[joint] + rotation @ (original[after] - original[joint])
    for joint in range(joints[-1] + 1, 111):
        pivots[joint] = pivots[joint - 1] + native[joint] - native[joint - 1]

    def adjust(point, skin, direction=False):
        displacement = Vector()
        for joint, weight in zip(*skin):
            if weight and joint in transforms:
                start, end, turn = transforms[joint]
                displacement += ((turn @ point if direction else end + turn @ (point - start)) - point) * weight
        return point + displacement

    return adjust


def turned_normals(mesh, normals, skins, adjust):
    if normals is None:
        return None
    return [tuple(adjust(Vector(normal), skins[mesh.loops[corner].vertex_index], True).normalized())
            for corner, normal in enumerate(normals)]


# Settings that change the model's shape. An exact import leaves them out.
RESHAPING = ("body_scale", "head_scale", "torso_height_scale", "dimensions", "horizontal_scale", "head_lift")


def joint_places(reference):
    """Where each joint stands at rest, the turned ones (the upper eyelids') included."""
    rows = reference.accessor(reference.doc["skins"][0]["inverseBindMatrices"])[0]
    return [-(Matrix((row[0:9:4], row[1:10:4], row[2:11:4])).inverted() @ Vector(row[12:15])) for row in rows]


def skeleton_with_pivots(reference, pivots):
    doc = dict(reference.doc)
    nodes = [dict(node) for node in doc["nodes"]]
    doc["nodes"] = nodes
    joints = doc["skins"][0]["joints"]
    parents = reference.skeleton_parents()
    for i, parent in enumerate(parents):
        nodes[joints[i]]["translation"] = list(pivots[i])
    matrix_accessor = doc["skins"][0]["inverseBindMatrices"]
    values, component, kind, normalized = reference.accessor(matrix_accessor)

    def turned(row, point):
        # The upper eyelids' joints are turned and squeezed at rest, unlike the others.
        return Vector(tuple(sum(row[4 * axis + k] * point[axis] for axis in range(3)) for k in range(3)))

    matrices = [tuple(row[:12]) + (*(-turned(row, point)), row[15]) for row, point in zip(values, pivots)]
    for i, parent in enumerate(parents):
        if parent >= 0:
            nodes[joints[i]]["translation"] = list(turned(values[parent], pivots[i] - pivots[parent]))

    def accessor(index):
        return (matrices, component, kind, normalized) if index == matrix_accessor else reference.accessor(index)

    return SimpleNamespace(doc=doc, accessor=accessor)


def record_uniform_import(path, glb_type, pivots, scale, height, horizontal_scale, dimensions, head_lift):
    # The extra buffer view travels with the mesh through the catalogue and recovery archive.
    model = glb_type.read(path)
    metadata = model.doc.setdefault("extras", {})
    metadata["originalProportions"] = {"uniformScale": scale, "sourceHeight": height}
    if horizontal_scale != 1.0:
        metadata["originalProportions"]["horizontalScale"] = horizontal_scale
    if dimensions:
        metadata["originalProportions"]["dimensions"] = dimensions
    if head_lift:
        metadata["originalProportions"]["headLift"] = head_lift
    payload = model.bin
    if pivots:
        metadata["originalProportions"]["pivotOffset"] = len(payload)
        payload += struct.pack("<4s333f", b"ORP1", *(v for point in pivots for v in point))
    model.doc["buffers"][0]["byteLength"] = len(payload)
    doc = json.dumps(model.doc, separators=(",", ":")).encode()
    doc += b" " * (-len(doc) % 4)
    path.write_bytes(struct.pack("<4sII", b"glTF", 2, 28 + len(doc) + len(payload))
                     + struct.pack("<I4s", len(doc), b"JSON") + doc
                     + struct.pack("<I4s", len(payload), b"BIN\0") + payload)


def scale_axes(setting, label):
    if isinstance(setting, dict) and not set(setting) - {"x", "y", "z"}:
        values = tuple(setting.get(axis, 1.0) for axis in "xyz")
    else:
        values = (setting,) * 3
    if any(not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0 for value in values):
        raise ValueError(f"{label} must be a positive number or positive per-axis x, y and z values")
    return values


# The joints of each part that can be resized. Ratchet has none for the chest and hips: they go by the model's own bones.
PARTS = {"head": range(8, 52), "torso": range(1, 8), "arms": (52, 53, 54, 55, 71, 72, 73, 74, 75, 91),
         "hands": (*range(56, 71), *range(76, 91)), "legs": (92, 93, 98, 99), "feet": (*range(94, 98), *range(100, 104))}
CHEST_BONE = re.compile(r"breast|bust(?!er)|boob|oppai|pector|(?:^|[_ .-])pecs?(?:[_ .-]|$)|\u80f8", re.I)

HIP_BONE = re.compile(r"butt(?!on|erfly)|glute|fesse|\u5c3b", re.I)
AREAS = {"chest": CHEST_BONE, "hips": HIP_BONE}
AREA_LIMITS = (0.7, 1.2)  # Past these the garments fold and sink into the body.


def area_bones(rig, wanted):
    """The bones of each half of an area, and the bone each half starts from."""
    found = {}
    for bone in rig.data.bones:
        if wanted.search(bone.name):
            root = bone
            while root.parent is not None and wanted.search(root.parent.name):
                root = root.parent
            found[bone.name] = root
    return found


def area_adjustment(result, area, held_by, setting, centers):
    """Resizes an area around the start of its own bones, as far as they hold each point."""
    factors = scale_axes(setting, f"The {area} dimensions")
    before = [point.copy() for _, points, _, _ in result for point in points]
    limited = tuple(min(max(value, AREA_LIMITS[0]), AREA_LIMITS[1]) for value in factors)
    moves, places = [], []
    if limited != factors:
        print(f"The {area} dimensions go from {AREA_LIMITS[0]} to {AREA_LIMITS[1]}.", flush=True)
    for (_, points, _, _), holds in zip(result, held_by):
        for index, hold in holds.items():
            center = sum((centers[root] * weight for root, weight in hold.items()), Vector()) / sum(hold.values())
            amount = min(sum(hold.values()), 1.0)
            offset = points[index] - center
            move = Vector(tuple(v * (f - 1.0) * amount for v, f in zip(offset, limited)))
            places.append(points[index].copy())
            moves.append(move)
            points[index] = points[index] + move
    # A garment worn over the area but tied to other bones (a skirt) goes along with what is under it.
    if places:
        tree = KDTree(len(places))
        for index, place in enumerate(places):
            tree.insert(place, index)
        tree.balance()
        height = max(p.z for p in before) - min(p.z for p in before)
        near, far = 0.015 * height, 0.05 * height
        for (_, points, _, _), holds in zip(result, held_by):
            if holds:
                continue
            for index, point in enumerate(points):
                found = tree.find_n(point, 40)
                if found[0][2] < far:
                    share = min(1.0, (far - found[0][2]) / (far - near))
                    pull = [1.0 / (distance + near) for _, _, distance in found]
                    points[index] = point + sum((moves[i] * k for (_, i, _), k in zip(found, pull)), Vector()) * (share / sum(pull))
    after = [point for _, points, _, _ in result for point in points]
    held = sum(len(holds) for holds in held_by)
    print(f"Resized the {area}: {held} points, moved by up to {max((a - b).length for a, b in zip(after, before)):.3f}.", flush=True)


def volume_adjustment(dimensions, pivots, crown, head_offsets):
    regions = {"torso", "arms", "hands", "legs", "feet", "head"}
    if set(dimensions) - regions:
        raise ValueError("dimensions accepts head, torso, chest, hips, arms, hands, legs and feet")
    multipliers = {region: tuple(value - 1.0 for value in scale_axes(setting, f"The {region} dimensions"))
                   for region, setting in dimensions.items()}
    effects = {}
    vertical = Vector((0, 0, 1))

    def add(joints, name, center, direction):
        factors = multipliers.get(name)
        if factors and any(factors):
            effects.update({j: (factors, center, direction) for j in joints})

    add(range(1, 8), "torso", pivots[4], vertical)
    # From where it joins the neck, so that a larger head goes up and not into the shoulders.
    add(range(8, 52), "head", pivots[8], None)
    for shoulder, hip in ((53, 92), (73, 98)):
        elbow, wrist = shoulder + 1, shoulder + 3
        add((shoulder - 1, shoulder), "arms", pivots[shoulder], (pivots[elbow] - pivots[shoulder]).normalized())
        add((elbow, elbow + 1, shoulder + 18), "arms", pivots[elbow],
            (pivots[wrist] - pivots[elbow]).normalized())
        if "hands" in multipliers:
            add(range(wrist, shoulder + 18), "hands", pivots[wrist], None)
        else:
            add(range(wrist, shoulder + 18), "arms", pivots[wrist],
                (pivots[wrist + 4] - pivots[wrist]).normalized())
        knee, ankle = hip + 1, hip + 2
        add((hip,), "legs", pivots[hip], (pivots[knee] - pivots[hip]).normalized())
        add((knee,), "legs", pivots[knee], (pivots[ankle] - pivots[knee]).normalized())
        add(range(ankle, hip + 6), "feet", pivots[ankle], vertical)

    def adjust(point, skin):
        displacement = Vector()
        for joint, weight in zip(*skin):
            if weight and joint in effects:
                factors, center, axis = effects[joint]
                radial = point - center
                if axis is not None:
                    radial -= axis * radial.dot(axis)
                displacement += Vector(tuple(value * factor * weight for value, factor in zip(radial, factors)))
            displacement.z += head_offsets.get(joint, 0.0) * weight
        return point + displacement

    return adjust


def elongate_torso(meshes, pivots, factor):
    pelvis = pivots[1].z
    height = min(pivots[53].z, pivots[73].z) - pelvis
    if height <= 0:
        raise ValueError("The shoulders must be above the pelvis to scale torso height")
    lift = height * (factor - 1.0)

    def torso_lift(z):
        return min(max(z - pelvis, 0.0), height) * (factor - 1.0)

    for _, points, skins, _ in meshes:
        for point, (joints, weights) in zip(points, skins):
            torso_weight = sum(weight for joint, weight in zip(joints, weights) if 1 <= joint < 7)
            upper_weight = sum(weight for joint, weight in zip(joints, weights) if 7 <= joint < 92)
            point.z += torso_lift(point.z) * torso_weight + lift * upper_weight
    for joint in range(1, 7):
        pivots[joint].z += torso_lift(pivots[joint].z)
    for joint in range(7, 92):
        pivots[joint].z += lift
    return [(mesh, points, skins, None) for mesh, points, skins, _ in meshes]


def top_weights(weights):
    top = sorted(weights.items(), key=lambda pair: pair[1], reverse=True)[:4]
    total = sum(weight for _, weight in top)
    if not total:
        return (1, 0, 0, 0), (1., 0., 0., 0.)
    joints, amounts = zip(*top)
    padding = (0,) * (4 - len(top))
    return joints + padding, tuple(weight / total for weight in amounts) + padding


def blend_finger_weights(skin, factor):
    joints, amounts = skin
    fingers = {joint: weight for joint, weight in zip(joints, amounts)
               if weight > 0.0 and (57 <= joint <= 70 or 77 <= joint <= 90)}
    if not fingers:
        return skin
    weights = {joint: weight for joint, weight in zip(joints, amounts) if weight > 0.0}
    for joint, weight in fingers.items():
        wrist = 56 if joint <= 70 else 76
        weights[joint] = weight * factor
        weights[wrist] = weights.get(wrist, 0.0) + weight * (1.0 - factor)
    return top_weights({joint: weight for joint, weight in weights.items() if weight > 0.0})


def reference_transfer(reference, pivots=None):
    from msf_parts import head_joints

    samples = []
    facial = head_joints(reference) - {8}
    delta = [p - Vector(reference.bind_position(j)) for j, p in enumerate(pivots)] if pivots else None
    for part in reference.prims():
        attrs = part["attrs"]
        for pos, joints, weights in zip(*(attrs[key][0] for key in ("POSITION", "JOINTS_0", "WEIGHTS_0"))):
            if delta is not None:
                pos = Vector(pos) + sum((delta[j] * w for j, w in zip(joints, weights) if w), Vector())
            samples.append((pos, tuple(8 if j in facial else j for j in joints), weights))
    index = KDTree(len(samples))
    for i, (pos, _, _) in enumerate(samples):
        index.insert(pos, i)
    index.balance()

    def weights_at(point):
        weights = {}
        for _, i, dist in index.find_n(point, 6):
            for joint, weight in zip(*samples[i][1:]):
                if weight > 0:
                    weights[joint] = weights.get(joint, 0.0) + weight / (dist + .07) ** 2
        return top_weights(weights)

    return weights_at


def color_textures(socket, kinds=("RGBA",), stack=(), visited=None):
    """Find image colors without following numeric inputs such as roughness or masks."""
    if not socket.is_linked:
        return
    if visited is None:
        visited = set()
    source = socket.links[0].from_socket
    key = (source.as_pointer(), tuple(n.as_pointer() for n in stack))
    if key in visited:
        return
    visited.add(key)
    node = source.node
    if node.type == "TEX_IMAGE":
        if source.name == "Color" and node.image:
            yield node
        return
    if node.type == "GROUP" and node.node_tree:
        output = next((n for n in node.node_tree.nodes if n.type == "GROUP_OUTPUT" and n.is_active_output), None)
        inner = next((i for i in output.inputs if i.identifier == source.identifier), None) if output else None
        if inner:
            yield from color_textures(inner, kinds, (*stack, node), visited)
        return
    if node.type == "GROUP_INPUT" and stack:
        outer = next((i for i in stack[-1].inputs if i.identifier == source.identifier), None)
        if outer:
            yield from color_textures(outer, kinds, stack[:-1], visited)
        return
    if node.type == "REROUTE":
        yield from color_textures(node.inputs[0], kinds, stack, visited)
        return
    for candidate in node.inputs:
        if candidate.enabled and candidate.type in kinds:
            yield from color_textures(candidate, kinds, stack, visited)


def surface_color_texture(surface):
    candidates = {}
    for texture in color_textures(surface, ("RGBA", "SHADER")):
        name = Path(texture.image.name).stem.casefold()
        if re.search(r"(?:^|[_. -])(?:a|m|n|ao|orm|alpha|mask|normal|roughness|metallic|specular|detail)(?:$|[_. -])", name):
            continue
        if re.search(r"(?:^|[_. -])(?:d|basecolor|albedo|diffuse|col|color)(?:$|[_. -])", name):
            return texture
        candidates.setdefault(texture.image.name, texture)
    # A complex shader can mix several detail masks, with no base texture.
    return next(iter(candidates.values())) if len(candidates) == 1 else None


def plain_look(material):
    color = list(material.diffuse_color) if material else [.8, .8, .8, 1.]
    image, uv_name, texture = None, None, None
    alpha = color[3] < .999
    if material and material.use_nodes:
        nodes = material.node_tree.nodes
        output = next((n for n in nodes if n.type == "OUTPUT_MATERIAL" and n.is_active_output), None)
        surface = output.inputs["Surface"].links[0].from_node if output and output.inputs["Surface"].is_linked else None
        node = surface if surface and surface.type == "BSDF_PRINCIPLED" else next(
            (n for n in nodes if n.type == "BSDF_PRINCIPLED"), None)
        if node:
            base = node.inputs["Base Color"]
            opacity = node.inputs["Alpha"]
            color = list(base.default_value)
            color[3] = opacity.default_value if not opacity.is_linked else 1.
            alpha = opacity.is_linked or color[3] < .999
            texture = base.links[0].from_node if base.is_linked else None
            while texture and texture.type == "REROUTE" and texture.inputs[0].is_linked:
                texture = texture.inputs[0].links[0].from_node
        if not texture or texture.type != "TEX_IMAGE":
            texture = nodes.get("mmd_base_tex")
            if texture:
                alpha |= texture.outputs["Alpha"].is_linked
            elif node:
                texture = next(color_textures(node.inputs["Base Color"]), None)
            if not texture and output:
                texture = surface_color_texture(output.inputs["Surface"])
        if surface and surface.type == "BSDF_TRANSPARENT":
            color[3] = 0.
            alpha = True
        elif surface and surface.type == "MIX_SHADER":
            alpha |= any(link.from_node.type == "BSDF_TRANSPARENT" for socket in surface.inputs
                         for link in socket.links)
        if texture and texture.type == "TEX_IMAGE":
            image = texture.image
            uv_node = texture.inputs["Vector"].links[0].from_node if texture.inputs["Vector"].is_linked else None
            if uv_node and uv_node.type == "UVMAP":
                uv_name = uv_node.uv_map
    return color, image, uv_name, alpha, texture if image else None


def without_lost_pictures(overrides, source):
    """A picture that was deleted is made again from the model."""
    kept = {}
    for label, override in overrides.items():
        value = override.get("texture") if isinstance(override, dict) else None
        if isinstance(value, str) and bpy.data.images.get(value) is None and not (source.parent / value).is_file():
            print(f"Texture {value!r} for material {label!r} was not found: the model's own is used.", flush=True)
            override = {key: item for key, item in override.items() if key not in {"texture", "uv", "alpha"}}
        kept[label] = override
    return kept


def material_parts(meshes, textures, prefix, source, overrides, max_texture, baked, report, clear, checks):
    exported = {}
    materials = {}
    under = {}  # The pictures of the parts that have an overlay, as they are without it.
    together = {}

    def material_info(material):
        label = material.name if material else "Base"
        if label in materials:
            return materials[label]
        override = overrides.get(label, {})
        color, image, uv_name, alpha, texture = plain_look(material)
        if image and not all(image.size) and "texture" not in override and label not in baked:
            checks.warn(f"{label}: its picture {image.name!r} is missing from the model. The part keeps a plain colour.")
            image = None
        own_uv, opaque, one_map = uv_name, False, True
        if label in baked:
            image, uv_name, own_uv, opaque = baked[label]
            one_map = own_uv is not None
            if opaque:
                color[3], alpha = 1., False
        report[label] = {"own": "texture" not in override and one_map, "uv": own_uv, "opaque": opaque, "maps": set(),
                         "files": set(), "tris": 0}
        if "texture" in override:
            value = override["texture"]
            if value is None:
                image = None
            else:
                image = bpy.data.images.get(value)
                if image is None:
                    image_path = source.parent / value
                    if not image_path.is_file():
                        raise ValueError(f"Texture {value!r} for material {label!r} was not found")
                    image = bpy.data.images.load(str(image_path), check_existing=True)
        if image and not all(image.size):
            raise ValueError(f"Texture {image.name!r} for material {label!r} could not be read")
        if image:
            color[:3] = [1.0, 1.0, 1.0]
        color = override.get("color", color)
        if len(color) != 4 or not all(math.isfinite(c) and 0 <= c <= 1 for c in color):
            raise ValueError(f"Invalid RGBA tint for material {label!r}")
        mode = override.get("alpha", "MASK" if alpha or color[3] < .999 else "OPAQUE")
        if mode not in {"OPAQUE", "MASK", "BLEND"}:
            raise ValueError(f"Invalid alpha mode for material {label!r}")
        solid = clear.solid(label, image, override.get("uv", uv_name), mode, override.get("alpha"),
                            model_checks.drives_shine(texture))
        if solid and label in clear.fixed:
            mode = "OPAQUE"
            color = [*color[:3], 1.]
        if override.get("overlay"):
            import material_details
            plain = image
            image = material_details.laid_over(image, override["overlay"], source, label, checks, together)
            if image is not plain:
                under[label] = plain
        materials[label] = (color, image, override.get("uv", uv_name), mode, solid)
        return materials[label]

    def export_texture(image, tile, solid, folder="textures"):
        texture_dir = textures.parent / folder
        texture_dir.mkdir(exist_ok=True)
        key = (image.name, tile, solid, folder)
        if key in exported:
            return exported[key]
        name = f"{prefix}_{len(exported):03d}.png"
        tile_source = None
        packed = image.packed_file
        filename = image.filepath
        if tile is None:
            copy = image.copy()
        else:
            if tile not in {t.number for t in image.tiles}:
                raise ValueError(f"Image {image.name!r} has no UDIM tile {tile}")
            packed = next((p for p in image.packed_files if getattr(p, "tile_number", None) == tile
                           or re.search(rf"(?<!\d){tile}(?!\d)", p.filepath)), None)
            filename = image.filepath.replace("<UDIM>", str(tile))
            if packed:
                tile_source = texture_dir / (".tile-" + str(tile) + Path(packed.filepath).suffix)
                tile_source.write_bytes(packed.packed_file.data)
                filename = str(tile_source)
            copy = bpy.data.images.load(bpy.path.abspath(filename), check_existing=False)
        try:
            longest = max(copy.size)
            if max_texture is not None and longest > max_texture:
                copy.scale(*(max(1, round(edge * max_texture / longest)) for edge in copy.size))
            values = model_checks.raw_pixels(copy) if solid else None
            if values is not None and values[..., 3].min() < .999:
                # The game would cut holes where the picture is transparent: only its colours are kept.
                model_checks.write_rgb(texture_dir / name, values)
                exported[key] = f"../{folder}/{name}"
                return exported[key]
            original = packed.data if tile is None and packed else packed.packed_file.data if packed else None
            if original is None and filename:
                original_path = Path(bpy.path.abspath(filename, library=image.library))
                if original_path.suffix.lower() == ".png" and original_path.is_file():
                    original = original_path.read_bytes()
            if original and original.startswith(b"\x89PNG\r\n\x1a\n") and (max_texture is None or longest <= max_texture):
                (texture_dir / name).write_bytes(original)
            else:
                copy.file_format = "PNG"
                copy.filepath_raw = str(texture_dir / name)
                copy.save()
        finally:
            bpy.data.images.remove(copy)
            if tile_source:
                tile_source.unlink()
        exported[key] = f"../{folder}/{name}"
        return exported[key]

    for mesh, positions, weights, source_normals in meshes:
        # Recalculate normals only when the shape was fitted to Ratchet's proportions.
        for vertex, pos in zip(mesh.vertices, positions):
            vertex.co = pos
        if source_normals is None and mesh.has_custom_normals:
            mesh.normals_split_custom_set([(0., 0., 0.)] * len(mesh.loops))
        mesh.update()
        mesh.calc_loop_triangles()
        uv = mesh.uv_layers.active
        parts = {}
        for tri in mesh.loop_triangles:
            mat = tri.material_index
            material = mesh.materials[mat] if mat < len(mesh.materials) else None
            if material and PRIVATE.search(material.name):
                continue
            color, image, uv_name, alpha, solid = material_info(material)
            coords_source = mesh.uv_layers.get(uv_name) if uv_name else uv
            if uv_name and coords_source is None:
                raise ValueError(f"UV map {uv_name!r} was not found for material {material.name!r}")
            texcoords = [tuple(coords_source.data[loop].uv) if coords_source else (0., 0.) for loop in tri.loops]
            tile_x = tile_y = 0
            tile = None
            if image and image.source == "TILED":
                tile_x, tile_y = (math.floor(sum(values) / 3) for values in zip(*texcoords))
                tile = 1001 + tile_x + 10 * tile_y
                if any(not (tile_x - .0001 <= u <= tile_x + 1.0001 and tile_y - .0001 <= v <= tile_y + 1.0001)
                       for u, v in texcoords):
                    raise ValueError(f"A UV triangle in {material.name!r} spans multiple UDIM tiles")
            part_key = (mat, tile)
            about = report[material.name if material else "Base"]
            about["tris"] += 1
            about["own"] &= tile is None
            if part_key not in parts:
                uri = export_texture(image, tile, solid) if image else None
                about["files"].add(uri)
                if about["own"] and material and material.name in under:
                    # Its picture is given to the owner of the model without the overlay, or it would be laid on twice.
                    about["plain"] = export_texture(under[material.name], None, solid, "without-overlay")
                about["maps"].add(coords_source.name if coords_source else None)
                pbr = {"baseColorFactor": color, "metallicFactor": 0., "roughnessFactor": 1.}
                gltf_material = {"name": material.name if material else "Base", "pbrMetallicRoughness": pbr,
                                 "doubleSided": not material or not material.use_backface_culling}
                if alpha != "OPAQUE":
                    gltf_material["alphaMode"] = alpha
                parts[part_key] = ({"metal": False, "uri": uri, "material": gltf_material, "tris": [],
                               "attrs": {}}, [], [], [], [], [], {})
            part, points, normals, coords, joints, amounts, seen = parts[part_key]
            triangle = []
            for corner, vertex, texcoord in zip(tri.loops, tri.vertices, texcoords):
                normal = source_normals[corner] if source_normals is not None else tuple(mesh.corner_normals[corner].vector)
                key = (vertex, normal, texcoord)
                if key not in seen:
                    seen[key] = len(points)
                    points.append(tuple(positions[vertex]))
                    normals.append(normal)
                    coords.append((texcoord[0] - tile_x, 1. - (texcoord[1] - tile_y)))
                    joint, weight = weights[vertex]
                    joints.append(joint)
                    amounts.append(weight)
                triangle.append(seen[key])
            part["tris"].append(tuple(triangle))
        for part, points, normals, coords, joints, amounts, _ in parts.values():
            part["attrs"] = {"POSITION": (points, 5126, "VEC3", False),
                             "NORMAL": (normals, 5126, "VEC3", False),
                             "TEXCOORD_0": (coords, 5126, "VEC2", False),
                             "JOINTS_0": (joints, 5121, "VEC4", False),
                             "WEIGHTS_0": (amounts, 5126, "VEC4", False)}
            yield part


def convert(args):
    sys.path.insert(0, str(args.framework / "assets/Import Looks"))
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from msf_parts import Glb, write_class

    reference = Glb.read(args.framework / "imports/mobys/moby_6001.glb")
    native = joint_places(reference)
    native_z = [p[2] for part in reference.prims() for p in part["attrs"]["POSITION"][0]]
    floor, crown = min(native_z), max(native_z)
    options = model_options(args.source)
    open_model(args.source)
    # Fur and other particles are never exported, and Blender would grow them again for each picture.
    for obj in bpy.data.objects:
        for modifier in obj.modifiers:
            if modifier.type == "PARTICLE_SYSTEM":
                modifier.show_viewport = modifier.show_render = False
    outfits = outfit_options(options)
    if args.list_outfits:
        args.list_outfits.write_text(json.dumps([{"id": outfit["id"], "label": outfit.get("label", outfit["id"])}
                                                for outfit in outfits], ensure_ascii=False), encoding="utf-8")
        return
    selection = next((version for version in outfits if version["id"] == args.outfit),
                     outfits[0] if outfits and args.outfit is None else {})
    if args.outfit is not None and not selection:
        raise ValueError(f"Unknown outfit {args.outfit!r}")
    # Exact import (the default): the model keeps its own shape. Only a uniform scale to the
    # game's units and rigid rest-angle turns of the limbs are applied; Ratchet's skeleton
    # follows the model's joints instead. Reshaping settings need "reshape": true.
    exact = not options.get("reshape", False)
    if exact:
        ignored = sorted(key for key in RESHAPING if key in options or key in selection)
        if ignored:
            print("Exact import: ignoring " + ", ".join(ignored) + ' (add "reshape": true to apply them).',
                  flush=True)
        options = {key: value for key, value in options.items() if key not in RESHAPING}
        selection = {key: value for key, value in selection.items() if key not in RESHAPING}
    preserve = options.get("preserve_proportions", True)
    shared_height = None
    if preserve:
        # Measure the default outfit before toggling any wardrobe pieces. Each
        # outfit can have a different sole height but keeps the same body scale.
        for obj in bpy.context.scene.objects:
            if obj.type == "ARMATURE":
                obj.data.pose_position = "REST"
        view = bpy.context.view_layer
        view.update()
        graph = bpy.context.evaluated_depsgraph_get()
        default_meshes = (o.evaluated_get(graph) for o in view.objects
                          if o.type == "MESH" and o.visible_get() and o.data.polygons)
        heights = [z for obj in default_meshes for z in
                   [(obj.matrix_world @ Vector(corner)).z for corner in obj.bound_box]]
        if heights:
            shared_height = max(heights) - min(heights)
    objects = select_meshes(options, outfits, selection)
    if not objects:
        raise ValueError("The model contains no visible meshes")
    skinned = {obj: next((m.object for m in obj.modifiers if m.type == "ARMATURE" and m.object), None) for obj in objects}
    def weighed(obj):
        """Whether its skeleton holds a mesh: some pieces have the modifier, but no weights for any of its bones."""
        bones = {group.index for group in obj.vertex_groups if group.name in skinned[obj].data.bones}
        return any(group.group in bones and group.weight > 1e-6 for vertex in obj.data.vertices for group in vertex.groups)

    hung = {obj: (None, None) if skinned[obj] and weighed(obj) else hung_from(obj) for obj in objects}
    skinned = {obj: rig if not hung[obj][1] else None for obj, rig in skinned.items()}
    rigs = {obj: skinned[obj] or hung[obj][0] for obj in objects}
    armatures = tuple(dict.fromkeys(rig for rig in rigs.values() if rig is not None))
    # A skeleton whose names say nothing is no help: the model is then placed by its shape, like one without any.
    known_rig = any(recognised(rig) for rig in armatures)
    checks = model_checks.Report(args.source, selection.get("id"))
    for rig in armatures:
        rig.data.pose_position = "REST"
    bpy.context.view_layer.update()
    graph = bpy.context.evaluated_depsgraph_get()
    turn = choose_rotation(options.get("front"), armatures)
    ref_cloud = [Vector(p) for part in reference.prims() for p in part["attrs"]["POSITION"][0]]
    sided = any({53, 73} <= joints or {92, 98} <= joints for rig in armatures
                for joints in [{target_joint(bone.name) for bone in rig.data.bones}])
    if options.get("front") is None and not known_rig and not sided:
        # No skeleton tells which way the model faces: try the four quarter turns.
        raw = [evaluated.matrix_world @ v.co for obj in objects
               for evaluated in (obj.evaluated_get(graph),) if evaluated.type == "MESH"
               for v in evaluated.data.vertices]
        if raw:
            turn = best_rigless_turn(raw, ref_cloud)
    horizontal_scale = options.get("horizontal_scale", 1.0)
    if not isinstance(horizontal_scale, (int, float)) or not math.isfinite(horizontal_scale) or horizontal_scale <= 0:
        raise ValueError("The horizontal scale must be a positive number")
    uniform_scale = options.get("uniform_scale", 1.0)
    if not isinstance(uniform_scale, (int, float)) or not math.isfinite(uniform_scale) or uniform_scale <= 0:
        raise ValueError("The uniform scale must be a positive number")
    body_scale = scale_axes(options.get("body_scale", 1.0), "The body scale")
    head_scale = scale_axes(options.get("head_scale", 1.0), "The head scale")
    torso_height_scale = options.get("torso_height_scale", 1.0)
    if (not isinstance(torso_height_scale, (int, float)) or not math.isfinite(torso_height_scale)
            or torso_height_scale <= 0):
        raise ValueError("The torso height scale must be a positive number")
    finger_motion = options.get("finger_motion", 1.0)
    if not isinstance(finger_motion, (int, float)) or not 0.0 <= finger_motion <= 1.0:
        raise ValueError("The finger motion weight must be between zero and one")
    normal_scale = Matrix.Diagonal(Vector((1 / horizontal_scale, 1 / horizontal_scale, 1)))
    meshes = []
    for obj in objects:
        evaluated = obj.evaluated_get(graph)
        mesh = bpy.data.meshes.new_from_object(evaluated, preserve_all_data_layers=True, depsgraph=graph)
        if evaluated.matrix_world.to_3x3().determinant() < 0:
            mesh.flip_normals()
        positions = [turn @ (evaluated.matrix_world @ v.co) for v in mesh.vertices]
        mesh.calc_loop_triangles()
        if mesh.loop_triangles:
            normals = None
            if preserve:
                normal_matrix = normal_scale @ turn.to_matrix() @ evaluated.matrix_world.to_3x3().inverted_safe().transposed()
                normals = [tuple((normal_matrix @ n.vector).normalized()) for n in mesh.corner_normals]
            meshes.append((mesh, positions, obj, normals))
    moves = {}
    # A face that has its expressions moves, unless the settings say otherwise.
    if options.get("animate_face", True) is True and preserve:
        import skin_motion
        moves = skin_motion.displacements([obj for _, _, obj, _ in meshes], {obj: len(mesh.vertices) for mesh, _, obj, _ in meshes})
    baked = {}
    if options.get("bake_materials", True) is True:
        import material_bake
        try:
            baked = material_bake.bake([(mesh, obj.evaluated_get(graph).matrix_world.copy()) for mesh, _, obj, _ in meshes],
                                       plain_look, without_lost_pictures({**options.get("materials", {}), **selection.get("materials", {})}, args.source),
                                       options.get("texture_size", None if preserve else 1024))
        except Exception as error:
            print(f"The materials keep their plain look: {error}", flush=True)
    if preserve and options.get("straighten_eyes", True) is True:
        import skin_motion
        for rig in armatures:
            skin_motion.straighten_eyes(rig, meshes, rigs, turn)
    if options.get("body_under"):
        import body_under
        body_under.tuck(meshes, set(options["body_under"]))
    points = [p for _, positions, _, _ in meshes for p in positions]
    if not points or not all(math.isfinite(axis) for p in points for axis in p):
        raise ValueError("The visible model does not contain finite triangles")
    source_floor, source_crown = min(p.z for p in points), max(p.z for p in points)
    if source_crown - source_floor < 1e-6:
        raise ValueError("The model needs a standing pose with height along its vertical axis")
    height = source_crown - source_floor
    scale = (crown - floor) / (shared_height if shared_height and shared_height > 1e-6 else height)
    side_center = (min(p.y for p in points) + max(p.y for p in points)) * .5
    depth_center = (min(p.x for p in points) + max(p.x for p in points)) * .5
    hip = None
    if options.get("center_on_hips", preserve):
        hip = next(((turn @ (rig.matrix_world @ bone.head_local)) for rig in armatures
                    for bone in rig.data.bones if bone.use_deform and target_joint(bone.name) == 1), None)
        if hip is not None:
            depth_center, side_center = hip.x, hip.y
    target = Vector((0, 0, 0))
    if not known_rig and hip is None:
        # A model without its own skeleton takes its skin from Ratchet's mesh, so its legs
        # must stand where Ratchet's legs stand. The whole-model box is thrown off by the
        # tail, snout or hat; the shins (8 to 25 % of the height) are not.
        def shin_center(cloud, low, high):
            # Leave out the ends of the band: shoe tongues, laces and cuffs reach into it.
            band = [p for p in cloud if low + .1 * (high - low) <= p[2] <= low + .25 * (high - low)]
            if len(band) < 10:
                return None
            xs, ys = sorted(p[0] for p in band), sorted(p[1] for p in band)
            cut = lambda values: (values[int(len(values) * .1)] + values[int(len(values) * .9)]) * .5
            return cut(xs), cut(ys)
        source_shins = shin_center(points, source_floor, source_crown)
        native_shins = shin_center([p for part in reference.prims() for p in part["attrs"]["POSITION"][0]],
                                   floor, crown)
        if source_shins and native_shins:
            depth_center, side_center = source_shins
            target = Vector((native_shins[0], native_shins[1], 0))
    offset = Vector((-depth_center, -side_center, -source_floor))
    # Hand adjustment: positive moves the model forward, negative back, in Ratchet's units.
    forward_offset = options.get("forward_offset", 0.0)
    if not isinstance(forward_offset, (int, float)) or not math.isfinite(forward_offset):
        raise ValueError("forward_offset must be a number")
    target = target + Vector((forward_offset, 0, 0))

    def normalize_rotated(point):
        point = (point + offset) * scale
        point.x *= horizontal_scale
        point.y *= horizontal_scale
        point.z += floor
        return point + target

    align_arms = preserve and options.get("align_arm_rest_pose", True)
    align_legs = align_arms and options.get("align_leg_rest_pose", True)
    fits = {rig: RigFit(rig, lambda point: normalize_rotated(turn @ point), native, align_arms,
                        held_weights(rig, [obj for _, _, obj, _ in meshes if rigs[obj] is rig])) for rig in armatures}
    main = max((fit for fit in fits.values() if fit.fitted),
               key=lambda fit: sum(len(mesh.vertices) for mesh, _, obj, _ in meshes if fits.get(rigs[obj]) is fit),
               default=None)
    pivots = source_pivots(main, reference.skeleton_parents()) if preserve and main else None
    fitted_rig = False
    if pivots is None and preserve and options.get("fit_skeleton", True):
        # Without a skeleton, measure the body and move Ratchet's joints to its own
        # crotch, knees, shoulders and arm line, so it bends where the model bends.
        body, body_tris = [], []
        for mesh, positions, _, _ in meshes:
            placed = [normalize_rotated(p) for p in positions]
            body += placed
            body_tris += [tuple(placed[v] for v in tri.vertices) for tri in mesh.loop_triangles]
        ref_tris = []
        for part in reference.prims():
            corners = [Vector(p) for p in part["attrs"]["POSITION"][0]]
            ref_tris += [(corners[i], corners[j], corners[k]) for i, j, k in part["tris"]]
        pivots = fit_rigless_pivots(body, body_tris, ref_cloud, ref_tris, native)
        fitted_rig = pivots is not None
        print("Fitted Ratchet's skeleton to the model." if fitted_rig else
              "Could not measure the body (it needs a T-pose); Ratchet's skeleton is kept.", flush=True)
    if (uniform_scale != 1.0 or torso_height_scale != 1.0
            or body_scale != (1.0, 1.0, 1.0) or head_scale != (1.0, 1.0, 1.0)) and not pivots:
        raise ValueError("Body, torso and head scaling require an imported rig with original proportions")
    # What moves by itself: hair on the joints of Ratchet's face that this character has no use for.
    moving = []
    if main and pivots:
        # Rigify hangs the face from bones that hold nothing: they go with the one that holds the same part. Left to the
        # nearest joints of Ratchet's face, these points would follow the ones taken here.
        for bone in next(rig for rig, fit in fits.items() if fit is main).data.bones:
            above = bone
            while above is not None and bone.name not in main.groups:
                joint = main.groups.get(re.sub(r"^(?:ORG|MCH)-", "DEF-", above.name))
                if joint is not None:
                    main.groups[bone.name] = joint
                above = above.parent
        rig = next(rig for rig, fit in fits.items() if fit is main)
        for bone in rig.data.bones:
            if bone.name not in main.groups:
                joint = followed_joint(rig, bone.name, main.known)
                if joint:
                    main.groups[bone.name] = joint
        lone_bones(rig, main.groups, [(positions, obj) for _, positions, obj, _ in meshes if rigs[obj] is rig])
    eyes = []
    if main and pivots and options.get("animate_face", True) is True:
        import skin_motion
        rig = next(rig for rig, fit in fits.items() if fit is main)
        eyes = skin_motion.eyes_of(main.groups, meshes, rig, rigs, normalize_rotated,
                                    lambda p: normalize_rotated(turn @ p))
    if main and pivots and options.get("animate_hair", False) is True:
        import skin_motion
        rig = next(rig for rig, fit in fits.items() if fit is main)
        locks = skin_motion.locks_of(rig, main.groups, [obj for _, _, obj, _ in meshes], rigs)
        room = sum(len(chain) for chain in skin_motion.CHAINS) + len(skin_motion.LONE) - len(eyes)
        for bones, joint, before, place, way in skin_motion.hair_joints(
                locks, room, lambda p: normalize_rotated(turn @ (rig.matrix_world @ p))):
            for bone in bones:
                main.groups[bone.name] = joint
            pivots[joint] = place.copy()
            moving.append((joint, skin_motion.HAIR, before, way.copy()))
        print(f"Hair: {len(locks)} locks on {len(moving)} joints.", flush=True)
    if eyes:
        taken = {joint for joint, *_ in moving}
        spare = [j for j in (*skin_motion.LONE[::-1], *(j for row in skin_motion.CHAINS[::-1] for j in row[::-1])) if j not in taken]
        for joint, (bones, middle, gain, aside, up) in zip(spare, eyes):
            for bone in bones:
                main.groups[bone] = joint
            pivots[joint] = middle.copy()
            moving.append((joint, skin_motion.EYES, -1, Vector((gain, aside, up))))
        print("Eyes: up to " + ", ".join(f"{math.degrees(aside):.0f}/{math.degrees(up):.0f}" for *_, aside, up in eyes)
              + " degrees aside/up.", flush=True)
    fallback = reference_transfer(reference, pivots)
    checks.title("Skeleton")
    if not armatures:
        checks.add("None: the model is attached by its shape, which needs a T-pose.")
    for rig, fit in fits.items():
        model_checks.describe_skeleton(checks, rig, fit, fit.named,
                                       held_weights(rig, [obj for _, _, obj, _ in meshes if rigs[obj] is rig]), main is None)
    if main is None and preserve:
        checks.add("Ratchet's skeleton was fitted to the shape of the model." if fitted_rig else
                   "The body could not be measured (it needs a T-pose): Ratchet's own skeleton is kept.")
    boot_height = options.get("rigid_boot_height")
    if boot_height is not None and (not math.isfinite(boot_height) or not floor < boot_height < crown):
        raise ValueError("rigid_boot_height must be between the ground and crown in game units")
    result, faces = [], {}
    fitted = transferred = mended = 0
    by_shape = {}  # Of each mesh: the points that took their weights from the shape of Ratchet's body.
    names_of = {}
    areas, centers = {area: [] for area in AREAS}, {}  # Of each mesh, by point: how much each half of an area holds it.
    area_rigs = {rig: {area: area_bones(rig, wanted) for area, wanted in AREAS.items()} for rig in armatures}
    for mesh, points, obj, normals in meshes:
        fit = fits.get(rigs[obj])
        names = [group.name for group in obj.vertex_groups]
        bone_held = hung[obj][1] or (obj.parent_bone if obj.parent_type == "BONE" else None)
        attached_to = (fit.controls.get(bone_held) or fit.groups.get(bone_held)) if fit and bone_held else None
        positions, skin, holds = [], [], {area: {} for area in AREAS}
        boned = {bone.name for bone in rigs[obj].data.bones if bone.use_deform} if rigs[obj] else set()
        halves = {bone: (area, root) for area, bones in area_rigs.get(rigs[obj], {}).items() for bone, root in bones.items()}
        for vertex, raw in zip(mesh.vertices, points):
            point = normalize_rotated(raw)
            total = sum(group.weight for group in vertex.groups if group.group < len(names)
                        and names[group.group] in boned) if halves else 0.0
            for group in vertex.groups if total > 1e-6 else ():
                area, root = halves.get(names[group.group], (None, None)) if group.group < len(names) else (None, None)
                if root is not None and group.weight > 1e-6:
                    key = (rigs[obj].name, root.name)
                    if key not in centers:
                        centers[key] = normalize_rotated(turn @ (rigs[obj].matrix_world @ root.head_local))
                    hold = holds[area].setdefault(len(positions), {})
                    hold[key] = hold.get(key, 0.0) + group.weight / total
            weights = {attached_to: 1.} if attached_to is not None else {}
            if fit and (fit.fitted or preserve) and attached_to is None:
                for group in vertex.groups:
                    joint = fit.groups.get(names[group.group]) if group.group < len(names) else None
                    if joint is not None and group.weight > 1e-6:
                        weights[joint] = weights.get(joint, 0.0) + group.weight
            if weights:
                joints, amounts = top_weights(weights)
                if fit.fitted and not preserve:
                    point = sum((fit.point(j, point) * w for j, w in zip(joints, amounts) if w), Vector())
                fitted += 1
            elif not fit and boot_height is not None and point.z <= boot_height:
                # Keep hard boot shells in one piece through toe and heel motion.
                ankle_joint = 100 if point.y >= 0 else 94
                joints, amounts = (ankle_joint, 0, 0, 0), (1., 0., 0., 0.)
                transferred += 1
            else:
                joints, amounts = fallback(point)
                if main and pivots:
                    # Ratchet's jaw, ears and eyelids mean nothing on another head: they would pull it out of shape.
                    near = {}
                    for joint, amount in zip(joints, amounts):
                        if amount > 0:
                            joint = 8 if 8 < joint < 52 else joint
                            near[joint] = near.get(joint, 0.0) + amount
                    joints, amounts = top_weights(near)
                if fitted_rig and point.z < pivots[92].z:
                    # Legs close together: a point follows only the leg on its own side.
                    other = range(98, 104) if point.y < 0 else range(92, 98)
                    kept = {j: w for j, w in zip(joints, amounts) if w > 0 and j not in other}
                    if kept and len(kept) < sum(1 for w in amounts if w > 0):
                        joints, amounts = top_weights(kept)
                transferred += 1
                by_shape.setdefault(len(result), []).append(len(skin))
            skin.append((joints, amounts))
            positions.append(point)
        for what in (1, 2):
            if (what, obj) in moves:
                faces.setdefault(what, []).append((len(result), moves[(what, obj)]))
        result.append((mesh, positions, skin, normals))
        names_of[len(result) - 1] = obj.name
        for area in AREAS:
            areas[area].append(holds[area])
    body = model_checks.Body(pivots or native, crown - floor)
    checks.title("Weights")
    total = max(1, fitted + transferred)
    checks.add(f"{fitted} points ({fitted / total:.1%}) keep the model's own weights, {transferred} ({transferred / total:.1%}) "
               "take them from the nearest part of the body.")
    if main and transferred > .02 * total:
        checks.warn(f"{transferred / total:.0%} of the points have no weight of their own in: "
                    + checks.some(ascii(names_of[n])[1:-1] for n in by_shape) + ".")
    for n, (_, positions, skin, _) in enumerate(result):
        # A point near an arm must not follow the head because Ratchet's ears are there.
        chosen = by_shape.get(n, [])
        if chosen and not model_checks.LOOSE.search(names_of[n]):
            for i, _, _, joint, along in body.wrong([positions[v] for v in chosen], [skin[v] for v in chosen], 1.5, .04):
                skin[chosen[i]] = top_weights(body.own(joint, along))
                mended += 1
        if len(chosen) < len(skin) and not model_checks.LOOSE.search(names_of[n]):
            taken = set(chosen)
            own = [v for v in range(len(skin)) if v not in taken]
            pairs = {}
            for i, holder, close, *_ in body.wrong([positions[v] for v in own], [skin[v] for v in own], 2.5, .1):
                pairs[(holder, close)] = pairs.get((holder, close), 0) + 1
            for (holder, close), count in pairs.items():
                if count > max(20, .002 * len(skin)):
                    checks.warn(f"{ascii(names_of[n])[1:-1]}: {count} points near the {close} are held by the {holder} in the model itself.")
    if mended:
        checks.add(f"{mended} points that would have followed the wrong limb were given back to the nearest one.")
    if faces and pivots:
        import numpy
        free = list(skin_motion.FACE)
        # Those the hair left make the eyelids and the mouth closer to the model's own.
        taken = {joint for joint, *_ in moving}
        free += [joint for joint in (*skin_motion.LONE, *(j for row in skin_motion.CHAINS for j in row)) if joint not in taken]
        lids = min(6, len(free) - 3)
        for what, most in ((skin_motion.LIDS, lids), (skin_motion.MOUTH, min(6, len(free) - lids))):
            if what not in faces:
                continue
            # In the game's axes and size; the head's own size is added once it is known.
            stretch = numpy.array([scale * horizontal_scale, scale * horizontal_scale, scale])
            every = numpy.vstack([move @ numpy.array(turn.to_matrix()).T for _, move in faces[what]]) * stretch
            found = skin_motion.slides(every, most)
            if found is None:
                continue
            ways, amounts, miss = found
            print(f"{'Eyelids' if what == skin_motion.LIDS else 'Mouth'}: {len(ways)} joints, the worst point is "
                  f"{100 * miss:.0f} % off.", flush=True)
            joints = [free.pop(0) for _ in ways]
            for joint, way in zip(joints, ways):
                pivots[joint] = pivots[8].copy()
                moving.append((joint, what, -1, Vector(way)))
            start = 0
            for n, move in faces[what]:
                skin = result[n][2]
                for v in range(len(move)):
                    own = amounts[start + v]
                    if own.max() > .004:
                        weights = {j: w * (1. - own.sum()) for j, w in zip(*skin[v]) if w > 0.}
                        for joint, amount in zip(joints, own):
                            if amount > .004:
                                weights[joint] = weights.get(joint, 0.) + float(amount)
                        skin[v] = top_weights(weights)
                start += len(move)
    held = {part: sum(1 for _, _, skins, _ in result for joints, amounts in skins
                      if sum(w for j, w in zip(joints, amounts) if j in inside) > 0.3) for part, inside in PARTS.items()}
    for area, held_by in areas.items():
        held[area] = sum(1 for holds in held_by for hold in holds.values() if sum(hold.values()) > 0.1)
    parts_found = [part for part in ("head", "torso", "chest", "hips", "arms", "hands", "legs", "feet") if held[part] >= 8]
    (args.output / "parts.json").write_text(json.dumps({"parts": parts_found, "guessed": main is None}), encoding="utf-8")

    low = min(p.z for _, points, _, _ in result for p in points)
    high = max(p.z for _, points, _, _ in result for p in points)
    if high - low < 1e-6:
        raise ValueError("The fitted model has no vertical extent")
    if not preserve:
        ankle, head = native[94].z, native[8].z
        for _, points, _, _ in result:
            for point in points:
                # Align soles and crown without moving the fitted body pivots.
                if low < ankle < head < high:
                    if point.z < ankle:
                        point.z = floor + (ankle - floor) * (point.z - low) / (ankle - low)
                    elif point.z > head:
                        point.z = head + (crown - head) * (point.z - head) / (high - head)
                else:
                    point.z = floor + (point.z - low) * (crown - floor) / (high - low)

    if align_arms and pivots and main and len(main.tail) > 1:
        adjust = align_tail_rest_pose(pivots, native, main.tail)
        result = [(mesh, [adjust(p, skin) for p, skin in zip(points, skins)], skins,
                   turned_normals(mesh, normals, skins, adjust))
                  for mesh, points, skins, normals in result]
    if align_arms and pivots and not fitted_rig:
        adjust = align_arm_rest_pose(pivots, native, align_legs)
        # Turn the source normals with their limb as well, so the shading stays the model's own.
        result = [(mesh, [adjust(p, skin) for p, skin in zip(points, skins)], skins,
                   turned_normals(mesh, normals, skins, adjust))
                  for mesh, points, skins, normals in result]
        bottom = min(p.z for _, points, _, _ in result for p in points)
        if not math.isclose(bottom, floor, abs_tol=1e-6):
            # Turned legs can move the soles: keep them on the ground.
            for _, points, _, _ in result:
                for point in points:
                    point.z += floor - bottom
            for point in (*pivots, *centers.values()):
                point.z += floor - bottom

    head_lift = options.get("head_lift", 0.0)
    if not isinstance(head_lift, (int, float)) or not math.isfinite(head_lift) or head_lift < 0:
        raise ValueError("The head lift must be a non-negative distance in model units")
    head_offsets = {}
    if head_lift:
        if not pivots:
            raise ValueError("The head lift requires an imported rig with original proportions")
        head_offsets = dict.fromkeys(range(8, 52), head_lift)
        # Move the neck partway up so the weighted mesh joins the raised head to the shoulders.
        head_offsets[7] = 0.4 * head_lift

    dimensions = options.get("dimensions", {}) | selection.get("dimensions", {})
    missing = sorted(part for part, size in dimensions.items() if part in held and part not in parts_found and size != 1.0)
    if missing:
        print("This model has nothing to resize for: " + ", ".join(missing), flush=True)
    dimensions = {part: size for part, size in dimensions.items() if part not in missing}
    for area, held_by in areas.items():
        size = dimensions.pop(area, 1.0)
        if size != 1.0:
            area_adjustment(result, area, held_by, size, centers)
            result = [(mesh, points, skins, None) for mesh, points, skins, _ in result]
    if head_offsets or any(factor != 1. for factor in dimensions.values()):
        crown = max(p.z for _, points, _, _ in result for p in points)
        adjust = volume_adjustment(dimensions, pivots or native, crown, head_offsets)
        result = [(mesh, [adjust(p, skin) for p, skin in zip(points, skins)], skins, None)
                  for mesh, points, skins, _ in result]
        if pivots and dimensions.get("hands", 1.0) != 1.0:
            # The fingers' joints go with a larger or smaller hand.
            sizes = scale_axes(dimensions["hands"], "The hands dimensions")
            for wrist in (56, 76):
                for joint in range(wrist + 1, wrist + 15):
                    pivots[joint] = pivots[wrist] + Vector(tuple(v * f for v, f in zip(pivots[joint] - pivots[wrist], sizes)))
        if pivots and dimensions.get("head", 1.0) != 1.0:
            sizes = scale_axes(dimensions["head"], "The head dimensions")
            for joint in range(9, 52):
                pivots[joint] = pivots[8] + Vector(tuple(v * f for v, f in zip(pivots[joint] - pivots[8], sizes)))
        for joint, lift in head_offsets.items():
            pivots[joint].z += lift
        bottom = min(p.z for _, points, _, _ in result for p in points)
        if not math.isclose(bottom, floor, abs_tol=1e-6):
            shift = floor - bottom
            for _, points, _, _ in result:
                for point in points:
                    point.z += shift
            if pivots:
                for point in pivots:
                    point.z += shift

    if torso_height_scale != 1.0:
        result = elongate_torso(result, pivots, torso_height_scale)

    if head_scale != (1.0, 1.0, 1.0):
        head_base = pivots[8]
        head_growth = Matrix.Diagonal(Vector(tuple(factor - 1.0 for factor in head_scale)))
        # Blend the head transform onto the neck through the existing skin weights.
        for _, points, skins, _ in result:
            for point, (joints, weights) in zip(points, skins):
                weight = sum(weight for joint, weight in zip(joints, weights) if 8 <= joint < 52)
                point += (head_growth @ (point - head_base)) * weight
        for joint in range(9, 52):
            pivots[joint] += head_growth @ (pivots[joint] - head_base)
        result = [(mesh, points, skins, None) for mesh, points, skins, _ in result]

    if uniform_scale != 1.0 or body_scale != (1.0, 1.0, 1.0):
        ground = Vector((0, 0, floor))
        body_transform = Matrix.Diagonal(Vector(tuple(uniform_scale * factor for factor in body_scale)))
        for _, points, _, _ in result:
            for point in points:
                point[:] = ground + body_transform @ (point - ground)
        pivots = [ground + body_transform @ (pivot - ground) for pivot in pivots]
        scale *= uniform_scale * body_scale[2]
        if body_scale[0] != body_scale[1] or body_scale[1] != body_scale[2]:
            result = [(mesh, points, skins, None) for mesh, points, skins, _ in result]

    if finger_motion != 1.0:
        result = [(mesh, points, [blend_finger_weights(skin, finger_motion) for skin in skins], normals)
                  for mesh, points, skins, normals in result]

    checks.title("Bending")
    if pivots or native:
        pulled, every = model_checks.stretch(result, pivots or native, reference.skeleton_parents())
        count = sum(pulled.values())
        checks.add(f"Test pose (arms, elbows, legs, knees and head turned): {count} of {every} edges are pulled apart ({count / max(1, every):.2%}).")
        for limbs, number in sorted(pulled.items(), key=lambda item: -item[1])[:5]:
            text = f"{number} between {limbs[0]} and {limbs[1]}" if limbs[0] != limbs[1] else f"{number} inside {limbs[0]}"
            (checks.warn if number > max(30, .003 * every) else checks.add)("Edges pulled apart: " + text + ".")

    (args.output / "textures").mkdir(parents=True, exist_ok=True)
    (args.output / "mobys").mkdir(exist_ok=True)
    overrides = dict(options.get("materials", {}))
    for name, material in selection.get("materials", {}).items():
        overrides[name] = overrides.get(name, {}) | material
    overrides, report = without_lost_pictures(overrides, args.source), {}
    max_texture = options.get("texture_size", None if preserve else 1024)
    if max_texture is not None and (not isinstance(max_texture, int) or not 64 <= max_texture <= 16384):
        raise ValueError("Texture size must be between 64 and 16384")
    print(f"Outfit {selection.get('id', 'default')}: " + ", ".join(obj.name for obj in objects), flush=True)
    checks.title("Materials")
    used = {material for mesh, *_ in result for material in mesh.materials if material}
    lost = sorted({node.image.name for material in used if material.node_tree for node in material.node_tree.nodes
                   if node.type == "TEX_IMAGE" and node.image and not all(node.image.size)})
    if lost:
        checks.warn("Pictures missing from the model: " + checks.some(lost) + ".")
    strength = options.get("bake_details", False)
    if isinstance(strength, bool):
        strength = float(strength)
    if not isinstance(strength, (int, float)) or not 0 <= strength <= 2:
        raise ValueError("bake_details is true, false or a number from 0 to 2")
    if strength:
        import material_details
        try:
            baked |= material_details.apply(sorted(used, key=lambda material: material.name), plain_look, baked, overrides, strength, checks)
        except Exception as error:
            checks.warn(f"The details could not be drawn into the colours: {error}")
    else:
        checks.add('Relief, occlusion, metal and roughness maps are left out: the game does not read them. '
                   '"bake_details": true draws them into the colour.')
    clear = model_checks.Transparency(options.get("force_opaque_textures"))
    for material in used:
        own = overrides.get(material.name, {}).get("texture")
        image = baked[material.name][0] if material.name in baked else plain_look(material)[1]
        clear.images[material.name] = own or (image.name if image else None)
    for mesh, *_ in result:
        mesh.calc_loop_triangles()
    clear.measure([(mesh, points) for mesh, points, _, _ in result])
    parts = list(material_parts(result, args.output / "textures", args.texture_prefix,
                                args.source, overrides, max_texture, baked, report, clear, checks))
    for label, why in clear.fixed.items():
        checks.add(f"{label}: transparency removed, {why}.")
        print(f"Transparency removed from {ascii(label)}: {why}.", flush=True)
    for label, hidden in clear.holes.items():
        checks.add(f"{label}: transparency kept, {hidden:.0%} of it is hidden.")
    for note in clear.notes:
        checks.warn(note)
    if not clear.fixed and not clear.holes:
        checks.add("No transparency to correct.")
    checks.add(f"{len(report)} materials, {len({uri for about in report.values() for uri in about['files'] if uri})} pictures in the game.")
    checks.write(args.output / "report.txt")
    # The pictures that come from the model itself, for its folder: which parts each one colours, and on which UV map.
    pictures, every = {}, sum(about["tris"] for about in report.values())
    for label, about in report.items():
        files = {uri for uri in about["files"] if uri}
        uv = about["uv"] or (next(iter(about["maps"])) if len(about["maps"]) == 1 else None)
        if about["own"] and len(files) == 1 and len(about["files"]) == 1 and None not in about["maps"]:
            entry = ({"uv": uv} if uv and uv != "OpenRAC bake" else {}) | ({"alpha": "OPAQUE"} if about["opaque"] else {})
            one = pictures.setdefault(about.get("plain", files.pop()).removeprefix("../textures/"), {"materials": {}, "share": 0.})
            one["materials"][label] = entry
            one["share"] += about["tris"] / max(1, every)
            one["made"] = one.get("made", False) or label in baked
    (args.output / "pictures.json").write_text(json.dumps(pictures), encoding="utf-8")
    path = args.output / "mobys" / f"moby_{args.model_class}.glb"
    write_class(path, skeleton_with_pivots(reference, pivots) if pivots else reference, parts, args.source.stem)
    if preserve or dimensions or horizontal_scale != 1.0 or head_lift:
        final_height = max(p.z for _, points, _, _ in result for p in points) - floor
        record_uniform_import(path, Glb, pivots, scale, final_height / scale, horizontal_scale, dimensions, head_lift)
    if moving:
        grown = scale_axes(dimensions.get("head", 1.0), "The head dimensions")
        sizes = [uniform_scale * b * h * g for b, h, g in zip(body_scale, head_scale, grown)]
        softness = options.get("hair_softness", 1.0)
        if not isinstance(softness, (int, float)) or not 0.0 <= softness <= 3.0:
            raise ValueError("hair_softness goes from 0 to 3")
        skin_motion.write(args.output / "motion.bin",
                          [(joint, kind, before, way if kind == skin_motion.EYES else [v * s for v, s in zip(way, sizes)]) for joint, kind, before, way in moving],
                          pivots, softness)
    print(f"Skinned {fitted} vertices from source weights and {transferred} by geometric transfer.", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("framework", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("model_class", type=int, nargs="?")
    parser.add_argument("texture_prefix", nargs="?")
    parser.add_argument("--outfit")
    parser.add_argument("--list-outfits", type=Path)
    convert(parser.parse_args(sys.argv[sys.argv.index("--") + 1:]))
