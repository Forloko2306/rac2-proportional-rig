"""Looks over a model while it is imported: its skeleton, what its pictures hide, how it will bend. Writes its report."""
import math
import re
import struct
import zlib

import numpy as np

# Parts that are often drawn with holes or see-through. Elsewhere a transparency nothing asks for is a shine map.
SEE_THROUGH = re.compile(r"hair|cheveu|pony|queue|\bwig|lash|\bcils?\b|brow|sourcil|glass|lunette|lens|visor|verre|transp|"
                         r"alpha|lace|dentelle|veil|voile|sheer|stocking|tights|collant|fishnet|shadow|ombre|tear|larme|"
                         r"blush|overlay|decal|tattoo|\bfurr?\b|tuft|feather|plume|smoke|holo|water|wing|flame|cloth_?a\b", re.I)
SHINES = {"Specular IOR Level", "Specular", "Specular Tint", "Roughness", "Metallic", "Coat Weight", "Coat Roughness", "Sheen Weight"}
LOOSE = re.compile(r"hair|cheveu|pony|queue|tail|cape|coat|skirt|jupe|dress|robe|scarf|ribbon|wing|cloth|strap|sangle", re.I)

NAMES = {1: "pelvis", 8: "head", 53: "right upper arm", 54: "right forearm", 73: "left upper arm", 74: "left forearm",
         92: "right thigh", 93: "right shin", 98: "left thigh", 99: "left shin"}
KINDS = (("Source (ValveBiped)", r"valvebiped"), ("Source Filmmaker (bip_)", r"bip_"), ("3ds Max Biped (Bip01)", r"bip\d+"),
         ("Mixamo", r"mixamorig"), ("Rigify", r"(?:def|org|mch)-"), ("Auto-Rig Pro", r"c_.+\.[lrx]$|.+_stretch\.[lr]$|root\.x$|spine_\d+\.x$"),
         ("Unreal Engine", r"(?:upperarm|lowerarm|thigh|calf|clavicle)_[lr]$"))


def skeleton_kind(rig):
    counts = {kind: sum(1 for bone in rig.data.bones if re.match(names, bone.name, re.I)) for kind, names in KINDS}
    best = max(counts, key=counts.get)
    return best if counts[best] >= 3 else "Other names"


# ---- Transparency ----

def raw_pixels(image):
    """The picture as it is in its file, from 0 to 1, its bottom row first."""
    width, height = image.size
    values = np.empty(width * height * 4, np.float32)
    image.pixels.foreach_get(values)
    values = values.reshape(height, width, 4)
    if image.is_float and image.colorspace_settings.name not in {"Non-Color", "Raw"}:
        colour = np.clip(values[..., :3], 0, None)
        values[..., :3] = np.where(colour <= .0031308, colour * 12.92, 1.055 * colour ** (1 / 2.4) - .055)
    return np.clip(values, 0, 1)


def write_rgb(path, values):
    """A PNG without transparency: the same colours, at the same size."""
    rows = np.rint(values[::-1, :, :3] * 255).astype(np.uint8)
    height, width = rows.shape[:2]
    rows = rows.reshape(height, -1)
    lines = np.full((height, rows.shape[1] + 1), 2, np.uint8)  # Each row is kept as its change from the one above.
    lines[0, 1:] = rows[0]
    lines[1:, 1:] = rows[1:] - rows[:-1]

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
                     + chunk(b"IDAT", zlib.compress(lines.tobytes(), 6)) + chunk(b"IEND", b""))


class Transparency:
    """Tells the pictures whose transparency holds something else. The game cuts holes wherever a picture is
    transparent, even for a material that is opaque: a shine map kept there makes the character vanish."""

    def __init__(self, wanted):
        if not (wanted is None or isinstance(wanted, bool)
                or (isinstance(wanted, list) and all(isinstance(name, str) for name in wanted))):
            raise ValueError("force_opaque_textures must be true, false or a list of material names")
        self.wanted = wanted  # Without it, or false: only those that are clearly no transparency.
        self.images = {}  # Of each material: the name of its picture. Small parts often share one.
        self.alphas = {}
        self.places = {}  # Of each material: where its triangles lie on the picture, and how large they are.
        self.notes, self.fixed, self.holes = [], {}, {}

    def measure(self, meshes):
        """Keeps the middle of each triangle, and points near its corners, on each UV map."""
        for mesh, positions in meshes:
            count = len(mesh.loop_triangles)
            if not count:
                continue
            loops, corners, slots = np.empty(count * 3, np.int32), np.empty(count * 3, np.int32), np.empty(count, np.int32)
            mesh.loop_triangles.foreach_get("loops", loops)
            mesh.loop_triangles.foreach_get("vertices", corners)
            mesh.loop_triangles.foreach_get("material_index", slots)
            points = np.array([tuple(p) for p in positions])[corners].reshape(-1, 3, 3)
            areas = np.linalg.norm(np.cross(points[:, 1] - points[:, 0], points[:, 2] - points[:, 0]), axis=1)
            for layer in mesh.uv_layers:
                uv = np.empty(len(mesh.loops) * 2, np.float32)
                layer.data.foreach_get("uv", uv)
                uv = uv.reshape(-1, 2)[loops].reshape(-1, 3, 2)
                middle = uv.mean(1)
                spots = np.stack([middle, *(middle * .4 + uv[:, k] * .6 for k in range(3))], 1)
                for slot in np.unique(slots):
                    material = mesh.materials[slot] if slot < len(mesh.materials) else None
                    label = material.name if material else "Base"
                    chosen = slots == slot
                    names = [layer.name] + ([None] if layer == mesh.uv_layers.active else [])
                    for name in names:
                        self.places.setdefault((label, name), []).append((spots[chosen], areas[chosen]))
        self.total = sum(areas.sum() for (_, name), rows in self.places.items() if name is None for _, areas in rows) or 1.

    def alpha_of(self, image):
        if image.name not in self.alphas:
            tiled = image.source == "TILED" or not all(image.size)
            self.alphas[image.name] = None if tiled else raw_pixels(image)[..., 3]
        return self.alphas[image.name]

    def seen(self, label, image, uv_name):
        """What the part shows of its picture: how much is hidden, half-hidden, and its share of the model."""
        alpha = self.alpha_of(image)
        rows = self.places.get((label, uv_name)) or self.places.get((label, None)) or []
        if alpha is None or not rows or alpha.min() > .99:
            return None
        spots, areas = np.concatenate([row[0] for row in rows]), np.concatenate([row[1] for row in rows])
        height, width = alpha.shape
        columns = np.floor((spots[..., 0] % 1.) * width).astype(int) % width
        lines = np.floor((spots[..., 1] % 1.) * height).astype(int) % height
        values, size = alpha[lines, columns].mean(1), max(areas.sum(), 1e-12)
        shown = alpha[lines, columns]

        def mean_of(labels):
            """How visible all the parts drawn from this picture are, taken together."""
            parts = [row for other in labels for row in self.places.get((other, None), [])] or rows
            spots, areas = np.concatenate([row[0] for row in parts]), np.concatenate([row[1] for row in parts])
            c, r = (np.floor((spots[..., k] % 1.) * n).astype(int) % n for k, n in ((0, width), (1, height)))
            return float((alpha[r, c].mean(1) * areas).sum() / max(areas.sum(), 1e-12))

        alike = [other for other, name in self.images.items() if name == image.name] or [label]
        size_of = lambda other: sum(row[1].sum() for row in self.places.get((other, None), []))
        whole = max(sum(size_of(other) for other in alike), size)
        self.together = mean_of(alike)
        return (float(((shown < .5).mean(1) * areas).sum() / size), float((((shown > .05) & (shown < .95)).mean(1) * areas).sum() / size),
                float((values * areas).sum() / size), float(whole / self.total))

    def solid(self, label, image, uv_name, mode, chosen, shines):
        """Whether this part is drawn without the transparency of its picture."""
        if image is None or chosen in {"MASK", "BLEND"}:
            return False
        if chosen == "OPAQUE":
            return True
        if self.wanted is True or (isinstance(self.wanted, list) and label in self.wanted):
            if self.alpha_of(image) is None or self.alpha_of(image).min() < .999:
                self.fixed.setdefault(label, "asked by force_opaque_textures")
            return True
        found = self.seen(label, image, uv_name)
        if found is None:
            return False
        hidden, half, mean, share = found
        named = bool(SEE_THROUGH.search(label) or SEE_THROUGH.search(image.name))
        cut = .002 < hidden < .7 and half < .4  # Holes with clean edges, as in hair drawn on cards.
        if mode == "OPAQUE":
            if named and cut:
                self.holes[label] = hidden
                return False
            why = "its material does not use the transparency"
        elif shines:
            why = "the transparency also drives the shine"
        elif not named and min(mean, self.together) < .5 and self.together < .6 and share > .03:
            # All the parts of one picture are treated alike.
            why = "most of what this picture covers would vanish"
        else:
            if hidden > .002 or half > .02:
                self.holes[label] = hidden
                if hidden > (.95 if named else .7):
                    self.notes.append(f"{label}: {hidden:.0%} of this part is see-through. If it is missing in the game, "
                                      'set "force_opaque_textures": true.')
            return False
        self.fixed.setdefault(label, f"{why} ({hidden:.0%} of it would be hidden)")
        return True


def drives_shine(texture):
    """Whether the transparency of this picture goes to a shine as well, as Source Filmmaker's do."""
    return texture is not None and any(link.to_socket.name in SHINES for link in texture.outputs["Alpha"].links)


# ---- Weights ----

def region(joint):
    if 8 <= joint < 52:
        return "head"
    if joint < 8:
        return "torso"
    if joint < 72:
        return "right arm"
    if joint < 92:
        return "left arm"
    return "right leg" if joint < 98 else "left leg" if joint < 104 else "tail"


class Body:
    """Where the limbs are, to tell the points that are held by the wrong one."""

    def __init__(self, pivots, height):
        p = [np.array(tuple(v), float) for v in pivots]
        self.height = height
        crown = p[8] + np.array((0, 0, .12 * height))
        self.lines = {"head": [(8, p[8], crown)], "torso": [(1, p[1], p[4]), (4, p[4], p[7])]}
        for name, first in (("right arm", 53), ("left arm", 73)):
            self.lines[name] = [(first, p[first], p[first + 1]), (first + 1, p[first + 1], p[first + 3]), (first + 3, p[first + 3], p[first + 7])]
        for name, first in (("right leg", 92), ("left leg", 98)):
            self.lines[name] = [(first, p[first], p[first + 1]), (first + 1, p[first + 1], p[first + 2]), (first + 2, p[first + 2], p[first + 3])]
        self.thick = {"head": .09 * height, "torso": .09 * height}

    def distances(self, points):
        """{limb: (how far each point is from it, the joint and the place along it)}"""
        found = {}
        for name, lines in self.lines.items():
            best = np.full(len(points), np.inf)
            joint, along = np.zeros(len(points), int), np.zeros(len(points))
            for start, a, b in lines:
                way = b - a
                t = np.clip((points - a) @ way / max(way @ way, 1e-9), 0, 1)
                away = np.linalg.norm(points - a - t[:, None] * way, axis=1)
                closer = away < best
                best[closer], joint[closer], along[closer] = away[closer], start, t[closer]
            found[name] = (np.maximum(best - self.thick.get(name, 0.), 0.), joint, along)
        return found

    def wrong(self, points, skins, factor, room):
        """[(point, limb that holds it, limb where it is, joint, place along it)]"""
        if not len(points):
            return []
        places = np.array([tuple(p) for p in points], float)
        held = [region(max(zip(amounts, joints))[1]) for joints, amounts in skins]
        found = self.distances(places)
        names = list(found)
        table = np.stack([found[name][0] for name in names])
        nearest = table.argmin(0)
        rows = []
        for i, name in enumerate(held):
            close = names[nearest[i]]
            if name == close or name == "tail" or close == "torso" or name == "torso":
                continue
            if found[name][0][i] > factor * table[nearest[i], i] + room * self.height:
                rows.append((i, name, close, int(found[close][1][i]), float(found[close][2][i])))
        return rows

    def own(self, joint, along):
        """The weights of a point that lies on a limb: its bone, blended with the next one near the joint."""
        after = {53: 54, 54: 56, 73: 74, 74: 76, 92: 93, 93: 94, 98: 99, 99: 100}.get(joint)
        share = max(0., (along - .85) / .3) if after else 0.
        return {joint: 1. - share, after: share} if share else {joint: 1.}


def stretch(meshes, pivots, parents):
    """Bends the character and tells the edges that are pulled apart: {(limb, limb): count}, edges in all."""
    places = np.array([tuple(p) for p in pivots], float)
    turns = {53: ((1, 0, 0), 55), 73: ((1, 0, 0), -55), 54: ((0, 0, 1), 60), 74: ((0, 0, 1), -60), 92: ((0, 1, 0), -50),
             98: ((0, 1, 0), 25), 93: ((0, 1, 0), 60), 99: ((0, 1, 0), 40), 8: ((0, 0, 1), 30)}
    world = []
    for joint, parent in enumerate(parents):
        turn = np.eye(3)
        if joint in turns:
            axis, angle = np.array(turns[joint][0], float), math.radians(turns[joint][1])
            cross = np.array(((0, -axis[2], axis[1]), (axis[2], 0, -axis[0]), (-axis[1], axis[0], 0)))
            turn = np.eye(3) + math.sin(angle) * cross + (1 - math.cos(angle)) * cross @ cross
        if parent < 0:
            world.append((turn, places[joint]))
        else:
            above, origin = world[parent]
            world.append((above @ turn, origin + above @ (places[joint] - places[parent])))
    rotations = np.stack([turn for turn, _ in world])
    moves = np.stack([origin - turn @ place for (turn, origin), place in zip(world, places)])
    pulled, every = {}, 0
    for mesh, points, skins, _ in meshes:
        if not len(mesh.edges):
            continue
        rest = np.array([tuple(p) for p in points], float)
        joints, amounts = np.array([s[0] for s in skins]), np.array([s[1] for s in skins], float)
        bent = np.zeros_like(rest)
        for k in range(joints.shape[1]):
            bent += amounts[:, k, None] * (np.einsum("nij,nj->ni", rotations[joints[:, k]], rest) + moves[joints[:, k]])
        edges = np.empty(len(mesh.edges) * 2, np.int32)
        mesh.edges.foreach_get("vertices", edges)
        edges = edges.reshape(-1, 2)
        before = np.linalg.norm(rest[edges[:, 0]] - rest[edges[:, 1]], axis=1)
        after = np.linalg.norm(bent[edges[:, 0]] - bent[edges[:, 1]], axis=1)
        tall = max(rest[:, 2].max() - rest[:, 2].min(), places[8][2] - places[94][2])
        every += len(edges)
        for a, b in edges[(after > 3 * before) & (after > .04 * tall)]:
            limbs = tuple(sorted(region(int(joints[v][amounts[v].argmax()])) for v in (a, b)))
            pulled[limbs] = pulled.get(limbs, 0) + 1
    return pulled, every


# ---- The report ----

class Report:
    def __init__(self, source, outfit):
        self.lines = [f"Import report: {source.name}" + (f", outfit {outfit}" if outfit else ""), ""]
        self.problems = []

    def title(self, text):
        self.lines += ["", text.upper()]

    def add(self, text):
        self.lines.append("  " + text)

    def warn(self, text):
        self.problems.append(text)
        self.lines.append("  WARNING: " + text)
        print("WARNING: " + text, flush=True)

    def some(self, names, most=12):
        names = list(names)
        return ", ".join(names[:most]) + (f" and {len(names) - most} more" if len(names) > most else "")

    def write(self, path):
        found = [f"  {number}. {text}" for number, text in enumerate(self.problems, 1)] or ["  Nothing to report."]
        path.write_text("\n".join([self.lines[0], "", "TO CHECK", *found, *self.lines[1:]]) + "\n", encoding="utf-8")


def describe_skeleton(report, rig, fit, named, held, alone):
    """What the importer made of one skeleton."""
    bones = rig.data.bones
    report.add(f"{rig.name}: {skeleton_kind(rig)}, {len(bones)} bones.")
    lost = [bone.name for bone in bones if bone.name not in fit.groups]
    report.add(f"Recognised by name: {len(named)}. Following a recognised bone: {len(bones) - len(named) - len(lost)}. Ignored: {len(lost)}.")
    if lost:
        report.add("Ignored bones: " + report.some(lost))
    holding = [name for name in lost if held.get(name, 0.) > .5]
    if fit.fitted and holding:
        report.warn(f"These bones hold points but were not recognised: {report.some(holding)}. Those points follow the nearest part of the body.")
    if not fit.fitted and not alone:
        report.add("A small skeleton of its own: what it holds follows the nearest part of the body.")
    elif not fit.fitted:
        missing = [name for joint, name in NAMES.items() if joint not in fit.anchors]
        report.warn(f"The skeleton {rig.name!r} ({len(bones)} bones) was not recognised. Not found: {', '.join(missing)}. "
                    "The model is attached by its shape instead, which can bend it badly.")
