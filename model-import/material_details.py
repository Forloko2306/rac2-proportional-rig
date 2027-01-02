"""Draws into the colour what the game does not read: relief, ambient occlusion, metal and roughness maps.

The game uses one colour picture per material and nothing else. The relief of a normal map is turned back into
heights: hollows get a little darker and ridges a little lighter, whichever way the limb is turned in the game."""
import re
import time

import bpy
import numpy as np

from model_checks import raw_pixels

OCCLUSION = re.compile(r"(?:^|[_. -])(?:ao|occlusion|ambient[_ -]?occlusion)(?:$|[_. -])", re.I)
PACKED = re.compile(r"(?:^|[_. -])(?:orm|arm|occlusionroughnessmetallic)(?:$|[_. -])", re.I)


def source_of(socket, steps=12):
    """The picture that feeds an input, and the channel taken from it."""
    channel = None
    while socket is not None and socket.is_linked and steps:
        steps -= 1
        link = socket.links[0]
        node = link.from_node
        if node.type == "TEX_IMAGE":
            return (node, "Alpha" if link.from_socket.name == "Alpha" else channel) if node.image else (None, None)
        if node.type in {"SEPARATE_COLOR", "SEPRGB"}:
            channel = {"R": "Red", "G": "Green", "B": "Blue"}.get(link.from_socket.name, link.from_socket.name)
        if node.type not in {"REROUTE", "SEPARATE_COLOR", "SEPRGB", "NORMAL_MAP", "INVERT", "GAMMA", "CURVE_RGB", "BRIGHTCONTRAST"}:
            return None, None
        socket = node.inputs.get("Color") or node.inputs.get("Image") or node.inputs[0]
    return None, None


def only_picture(socket):
    """The one picture behind an input, whatever is done to it on the way: normal maps are often turned over there."""
    found, seen, waiting = {}, set(), [socket]
    while waiting:
        entry = waiting.pop()
        for link in entry.links if entry is not None else ():
            node = link.from_node
            if node in seen:
                continue
            seen.add(node)
            if node.type == "TEX_IMAGE":
                if node.image:
                    found[node.image.name] = node
            elif node.type != "BUMP":  # A bump is made from heights, not from a normal map.
                waiting += node.inputs
    return next(iter(found.values())) if len(found) == 1 else None


def plain_map(node):
    """Whether a picture lies on the model's UV map as it is: not repeated, turned or moved."""
    vector = node.inputs["Vector"]
    if not vector.is_linked:
        return True, None
    source = vector.links[0].from_node
    if source.type == "UVMAP":
        return True, source.uv_map or None
    return source.type == "TEX_COORD" and vector.links[0].from_socket.name == "UV", None


def resized(values, width, height):
    """The nearest points of a map, at the size of the colour picture."""
    if values.shape[:2] == (height, width):
        return values
    rows = (np.arange(height) + .5) * values.shape[0] / height
    columns = (np.arange(width) + .5) * values.shape[1] / width
    low_r, low_c = np.floor(rows - .5).astype(int), np.floor(columns - .5).astype(int)
    part_r, part_c = (rows - .5 - low_r)[:, None], (columns - .5 - low_c)[None, :]
    if values.ndim == 3:
        part_r, part_c = part_r[..., None], part_c[..., None]
    at = lambda r, c: values[np.clip(r, 0, values.shape[0] - 1)][:, np.clip(c, 0, values.shape[1] - 1)]
    top = at(low_r, low_c) * (1 - part_c) + at(low_r, low_c + 1) * part_c
    bottom = at(low_r + 1, low_c) * (1 - part_c) + at(low_r + 1, low_c + 1) * part_c
    return (top * (1 - part_r) + bottom * part_r).astype(np.float32)


def laid_over(image, names, source, label, report, made):
    """The picture of a material with others on top, such as a tattoo: pictures beside the model, or in it, with a transparent ground."""
    if isinstance(names, str):
        names = [names]
    if not isinstance(names, list) or not all(isinstance(name, str) and name for name in names):
        raise ValueError(f"The overlay of {label!r} must be the name of a picture, or a list of names")
    if image is None or image.source == "TILED":
        report.warn(f"{label}: the overlay was left out, this part has no single picture to lay it on.")
        return image
    key = (image.name, *names)
    if key in made:
        return made[key]
    values, laid = None, []
    for name in names:
        path = source.parent / name
        top = bpy.data.images.load(str(path), check_existing=True) if path.is_file() else bpy.data.images.get(name)
        if top is None or not all(top.size) or top.source == "TILED":
            report.warn(f"{label}: the overlay {name!r} was not found beside the model, or cannot be read. It was left out.")
            continue
        drawing = raw_pixels(top)
        if drawing[..., 3].min() > .99:
            report.warn(f"{label}: the overlay {name!r} has no transparent ground and would hide the whole part. It was left out.")
            continue
        if drawing[..., 3].max() < .01:
            report.warn(f"{label}: the overlay {name!r} is fully transparent. It was left out.")
            continue
        if values is None:
            values = raw_pixels(image)
        height, width = values.shape[:2]
        if drawing.shape[0] * width != drawing.shape[1] * height:
            report.warn(f"{label}: the overlay {name!r} ({drawing.shape[1]}x{drawing.shape[0]}) was stretched to fit its picture "
                        f"({width}x{height}).")
        elif drawing.shape[0] > height:
            # The finer of the two keeps its details.
            height, width = drawing.shape[:2]
            values = resized(values, width, height)
        # The colour is weighed by its opacity before it is resized, or the edges would take the colour of the ground.
        drawing[..., :3] *= drawing[..., 3:]
        drawing = resized(drawing, width, height)
        values[..., :3] = drawing[..., :3] + values[..., :3] * (1 - drawing[..., 3:])
        values[..., 3] = drawing[..., 3] + values[..., 3] * (1 - drawing[..., 3])
        laid.append(name)
        report.add(f"{label}: {name} laid over its picture ({(drawing[..., 3] > .02).mean():.1%} of it).")
        print(f"Overlay {ascii(name)} laid over {ascii(label)} at {width}x{height}.", flush=True)
    made[key] = image
    if laid:
        picture = bpy.data.images.new(f"{image.name} + {laid[0]}", values.shape[1], values.shape[0], alpha=True)
        picture.alpha_mode = "CHANNEL_PACKED"
        picture.pixels.foreach_set(np.clip(values, 0, 1).ravel())
        picture.update()
        picture.pack()
        made[key] = picture
    return made[key]


def relief(normals):
    """-1 in the hollows of a normal map, 1 on its ridges."""
    height, width = normals.shape[:2]
    way = normals[..., :3].astype(np.float32) * 2 - 1
    away = np.maximum(way[..., 2], .25)
    across, along = -way[..., 0] / away, -way[..., 1] / away
    across -= across.mean()
    along -= along.mean()
    if max(np.abs(across).mean(), np.abs(along).mean()) < .002:
        return None
    # Some programs draw the green channel upside down. Only one way makes a surface that fits together.
    step = max(1, max(width, height) // 1024)
    a, b = across[::step, ::step], along[::step, ::step]
    twist = lambda sign: np.abs(np.diff(a, axis=0)[:, :-1] - sign * np.diff(b, axis=1)[:-1]).mean()
    if twist(-1) < twist(1):
        along = -along
    wide = np.fft.rfftfreq(width)[None, :] * 2 * np.pi
    tall = np.fft.fftfreq(height)[:, None] * 2 * np.pi
    square = wide ** 2 + tall ** 2
    square[0, 0] = 1.
    reach = max(3., max(width, height) / 170)
    shape = (-1j * wide * np.fft.rfft2(across) - 1j * tall * np.fft.rfft2(along)) / square
    shape *= 1 - np.exp(-square * reach ** 2 / 2)
    shape[0, 0] = 0
    return np.tanh(np.fft.irfft2(shape, (height, width)) / (.22 * reach)).astype(np.float32)


def channel_of(values, channel):
    if channel in {"Red", "Green", "Blue", "Alpha"}:
        return values[..., {"Red": 0, "Green": 1, "Blue": 2, "Alpha": 3}[channel]]
    return values[..., :3].mean(-1)


def maps_of(material, uv_name):
    """The maps of a material that the game leaves out: {what: (node, channel)}, and those laid out in another way."""
    found, left = {}, []
    nodes = material.node_tree.nodes if material and material.node_tree else []
    output = next((n for n in nodes if n.type == "OUTPUT_MATERIAL" and n.is_active_output), None)
    surface = output.inputs["Surface"].links[0].from_node if output and output.inputs["Surface"].is_linked else None
    shader = surface if surface and surface.type == "BSDF_PRINCIPLED" else next((n for n in nodes if n.type == "BSDF_PRINCIPLED"), None)
    if shader is None:
        return found, left
    for what, name in (("normal", "Normal"), ("roughness", "Roughness"), ("metallic", "Metallic")):
        node, channel = source_of(shader.inputs.get(name))
        if what == "normal":
            node = only_picture(shader.inputs.get(name))
        if node:
            found[what] = (node, channel)
    for node in nodes:
        if node.type == "TEX_IMAGE" and node.image:
            if OCCLUSION.search(node.image.name):
                found.setdefault("occlusion", (node, None))
            elif PACKED.search(node.image.name):
                found.setdefault("occlusion", (node, "Red"))
    for what, (node, _) in list(found.items()):
        plain, own = plain_map(node)
        if not plain or (own and uv_name and own != uv_name) or node.image.source == "TILED" or not all(node.image.size):
            left.append(f"{what} map {node.image.name}")
            del found[what]
    return found, left


def apply(materials, describe, baked, overrides, strength, report):
    """{material name: (picture, UV map, the model's own UV map, opaque)} for those whose details were drawn in."""
    started, made, results = time.time(), {}, {}
    kept, known = [], {}

    def pixels(image):
        if image.name not in known:
            known.clear()  # One large picture at a time.
            known[image.name] = raw_pixels(image)
        return known[image.name]

    for material in materials:
        label = material.name
        if {"texture", "color"} & set(overrides.get(label, {})):
            if "texture" in overrides.get(label, {}):
                kept.append(label)
            continue
        _, image, uv_name, _, _ = describe(material)
        own_uv, opaque, layer = uv_name, False, uv_name
        if label in baked:
            image, layer, own_uv, opaque = baked[label]
            uv_name = own_uv
        if image is None or image.source == "TILED" or not all(image.size):
            continue
        found, left = maps_of(material, uv_name)
        if left:
            report.add(f"{label}: left out, laid out in another way than the colour: {', '.join(left)}.")
        if not found:
            continue
        key = (image.name, *sorted((what, node.image.name, channel) for what, (node, channel) in found.items()))
        if key not in made:
            width, height = image.size
            amount = np.ones((height, width), np.float32)
            # Each map is measured at its own size: the finest drawing of the two stays.
            if "normal" in found:
                shape = relief(pixels(found["normal"][0].image))
                if shape is not None:
                    amount *= 1 + .3 * strength * resized(shape, width, height)
            if "occlusion" in found:
                node, channel = found["occlusion"]
                amount *= 1 - .7 * strength * (1 - resized(channel_of(pixels(node.image), channel), width, height))
            metal = None
            if "metallic" in found:
                node, channel = found["metallic"]
                metal = resized(channel_of(pixels(node.image), channel), width, height)
            if "roughness" in found:
                # Only its drawing: an even shine has nothing to show on a still picture.
                node, channel = found["roughness"]
                rough = resized(channel_of(pixels(node.image), channel), width, height)
                amount *= 1 - .35 * strength * (rough - rough.mean())
            values = raw_pixels(image)
            if metal is not None:
                # A metal shows what is around it: more contrast, and a little darker.
                grey = values[..., :3].mean(-1)
                amount *= 1 + strength * metal * (.35 * (grey - .5) - .05)
            values[..., :3] = np.clip(values[..., :3] * np.clip(amount, .35, 1.6)[..., None], 0, 1)
            picture = bpy.data.images.new(f"{image.name} details", width, height, alpha=True)
            picture.alpha_mode = "CHANNEL_PACKED"
            picture.pixels.foreach_set(values.ravel())
            picture.update()
            picture.pack()
            made[key] = picture
            print(f"Details of {ascii(label)}: {', '.join(sorted(found))} drawn into the colour at {width}x{height}.", flush=True)
        results[label] = (made[key], layer, own_uv, opaque)
    if not results and not kept:
        report.add("This model has no relief, occlusion, metal or roughness map to draw into the colour.")
    if results:
        report.add(f"Details drawn into the colour of {len(results)} material(s): {report.some(results)}.")
        print(f"Details: {len(made)} picture(s) for {len(results)} material(s) in {time.time() - started:.0f} s.", flush=True)
    if kept:
        report.add(f"{len(kept)} material(s) use the PNG beside the model as it is. Delete a PNG to have it made again with its details.")
    return results
