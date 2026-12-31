"""Turns materials that mix or compute their colour into one picture each.

The game draws a skin with one picture per material. A Blender material may tint, blend or
generate its colour instead, and often draws its own light and shadow. Here every such material
is rebuilt as if fully lit and seen from the front, and its colour is baked on the model's UVs.
"""
import math
import re
import time

import bpy
import numpy as np

LAYER = "OpenRAC bake"
PLAIN = {"TEX_IMAGE", "UVMAP", "MAPPING", "TEX_COORD", "REROUTE", "GROUP", "GROUP_INPUT", "GROUP_OUTPUT", "RGB",
         "VALUE", "COMBXYZ", "NORMAL_MAP"}
# A body's own skin keeps its picture. Otherwise sample its shader for a uniform skin tone.
# Of a skin with no picture of its own, only the drawings on it are kept besides: fur marks, stripes, tattoos.
MARKS = re.compile(r"\bmark(?:s|ings?)?\b|stripe|\bspots?\b|tattoo|\bscars?\b|freckle", re.I)
PRIVATE = re.compile(r"genital|futa|penis|vagin|vulva|testic|nipple|anus|pussy|clitor|pube|pubic", re.I)
# A light in a material counts from this strength: below, it only lifts the colour of a cloth a little.
GLOW = 1.0
SKIN = re.compile(r"skin|body|nude|nsfw|breast|chest|nipple|genital|torso", re.I)


class Tree:
    """A copy of a material whose shaders are replaced by the colour they show when lit."""

    def __init__(self, material):
        self.material = material.copy()
        self.top = self.material.node_tree
        self.parents = {}
        self.trees = []
        self.clear = self.shaded = False
        self.made = {}
        self.glowing = set()  # the colours that shine by themselves
        self.facing = set()   # what stands for how much a face is turned away
        self.packed = set()
        self.split(self.top, 0)
        for tree in self.trees:
            for node in list(tree.nodes):
                if node.type == "SHADERTORGB":
                    self.shaded = True
                    lit = self.light(node.inputs[0], tree)
                    self.swap(tree, node.outputs["Color"], lit)
                    self.swap(tree, node.outputs["Alpha"], self.value(tree, 1.0))
        self.clear = False
        for tree in self.trees:
            for node in list(tree.nodes):
                self.still(tree, node)
        output = next((n for n in self.top.nodes if n.type == "OUTPUT_MATERIAL" and n.is_active_output), None)
        self.color = self.light(output.inputs["Surface"], self.top) if output else None
        self.glows = self.color is not None and self.color.as_pointer() in self.glowing
        self.output = output

    def split(self, tree, depth):
        if depth > 12:
            raise ValueError("The material's groups are nested too deeply")
        self.trees.append(tree)
        for node in tree.nodes:
            if node.type == "TEX_IMAGE" and node.image and node.outputs["Alpha"].is_linked:
                self.packed.add(node.image)
            if node.type == "GROUP" and node.node_tree:
                node.node_tree = node.node_tree.copy()
                self.parents[node.node_tree] = (tree, node)
                self.split(node.node_tree, depth + 1)

    def value(self, tree, number):
        node = tree.nodes.new("ShaderNodeValue")
        node.outputs[0].default_value = number
        return node.outputs[0]

    def rgb(self, tree, color):
        node = tree.nodes.new("ShaderNodeRGB")
        node.outputs[0].default_value = (*list(color)[:3], 1.0)
        return node.outputs[0]

    def swap(self, tree, old, new):
        for link in list(old.links):
            target = link.to_socket
            tree.links.remove(link)
            tree.links.new(new, target)

    def still(self, tree, node):
        """Replaces what depends on the light or on where the camera stands."""
        fixed = {"AMBIENT_OCCLUSION": {"AO": 1.0}, "LAYER_WEIGHT": {"Fresnel": 0.0, "Facing": 0.0},
                 "FRESNEL": {None: 0.0}, "LIGHT_PATH": {}}.get(node.type)
        if fixed is not None:
            for out in node.outputs:
                if not out.is_linked:
                    continue
                if node.type == "AMBIENT_OCCLUSION" and out.name == "Color":
                    self.swap(tree, out, self.taken(tree, node.inputs["Color"]))
                elif node.type == "LIGHT_PATH":
                    self.swap(tree, out, self.value(tree, 1.0 if out.name == "Is Camera Ray" else 0.0))
                else:
                    still = self.value(tree, fixed.get(out.name, 0.0))
                    if node.type in {"FRESNEL", "LAYER_WEIGHT"}:
                        self.facing.add(still.as_pointer())
                    self.swap(tree, out, still)
        facing = {"NORMAL_MAP": ("Normal",), "BUMP": ("Normal",), "TEX_COORD": ("Normal", "Reflection"),
                  "NEW_GEOMETRY": ("Normal", "True Normal", "Incoming"),
                  "VECT_TRANSFORM": ("Vector",)}.get(node.type, ())
        if node.type == "VECT_TRANSFORM" and node.vector_type == "POINT":
            facing = ()
        for out in node.outputs:
            if out.name in facing and out.is_linked:
                ahead = tree.nodes.new("ShaderNodeCombineXYZ")
                ahead.inputs[2].default_value = 1.0
                self.swap(tree, out, ahead.outputs[0])

    def taken(self, tree, socket):
        """The colour that enters an ordinary colour input."""
        return socket.links[0].from_socket if socket.is_linked else self.rgb(tree, socket.default_value)

    def constant(self, socket, tree):
        """The value a socket always has, or None where it is computed."""
        while socket.is_linked:
            source = socket.links[0].from_socket
            if source.node.type in {"VALUE", "RGB"}:
                return source.default_value
            if source.node.type != "GROUP_INPUT" or tree not in self.parents:
                return None
            tree, group = self.parents[tree]
            socket = next((s for s in group.inputs if s.identifier == source.identifier), None)
            if socket is None:
                return None
        return socket.default_value

    def shine(self, node, tree, color):
        """Adds the light a surface gives off by itself. The brightest colour keeps its hue instead of turning white."""
        light, strength = node.inputs.get("Emission Color") or node.inputs.get("Emission"), node.inputs.get("Emission Strength")
        if light is None or strength is None:
            return None
        power, tint = self.constant(strength, tree), self.constant(light, tree)
        if power is None or power < GLOW or (tint is not None and max(tint[:3]) < .05):
            return None

        def math_node(operation, *entries):
            made = tree.nodes.new("ShaderNodeMath")
            made.operation = operation
            for entry, socket in zip(entries, made.inputs):
                if isinstance(entry, float):
                    socket.default_value = entry
                else:
                    tree.links.new(entry, socket)
            return made.outputs[0]

        scaled = tree.nodes.new("ShaderNodeVectorMath")
        scaled.operation = "SCALE"
        tree.links.new(self.taken(tree, light), scaled.inputs[0])
        scaled.inputs["Scale"].default_value = power
        total = tree.nodes.new("ShaderNodeVectorMath")
        total.operation = "ADD"
        tree.links.new(color, total.inputs[0])
        tree.links.new(scaled.outputs[0], total.inputs[1])
        parts = tree.nodes.new("ShaderNodeSeparateXYZ")
        tree.links.new(total.outputs[0], parts.inputs[0])
        top = math_node("MAXIMUM", math_node("MAXIMUM", parts.outputs[0], parts.outputs[1]), math_node("MAXIMUM", parts.outputs[2], 1.0))
        shown = tree.nodes.new("ShaderNodeVectorMath")
        shown.operation = "SCALE"
        tree.links.new(total.outputs[0], shown.inputs[0])
        tree.links.new(math_node("DIVIDE", 1.0, top), shown.inputs["Scale"])
        self.glowing.add(shown.outputs[0].as_pointer())
        return shown.outputs[0]

    def mixed(self, tree, factor, first, second, blend="MIX"):
        node = tree.nodes.new("ShaderNodeMix")
        node.data_type = "RGBA"
        node.blend_type = blend
        sockets = {s.identifier: s for s in node.inputs}
        if isinstance(factor, float):
            sockets["Factor_Float"].default_value = factor
        else:
            tree.links.new(factor, sockets["Factor_Float"])
        tree.links.new(first, sockets["A_Color"])
        tree.links.new(second, sockets["B_Color"])
        return next(s for s in node.outputs if s.identifier == "Result_Color")

    def light(self, socket, tree):
        """The colour of whatever enters a shader input, or None where nothing is drawn."""
        if not socket.is_linked:
            return None if socket.type == "SHADER" else self.rgb(tree, socket.default_value)
        source = socket.links[0].from_socket
        if source.type != "SHADER" and source.node.type != "REROUTE":
            return source
        if source.as_pointer() not in self.made:
            self.made[source.as_pointer()] = self.shader(source, tree)
        return self.made[source.as_pointer()]

    def shader(self, source, tree):
        node = source.node
        kind = node.type
        if kind == "REROUTE":
            return self.light(node.inputs[0], tree)
        if kind == "BSDF_TRANSPARENT":
            self.clear = True
            return None
        if kind == "MIX_SHADER":
            first, second = self.light(node.inputs[1], tree), self.light(node.inputs[2], tree)
            if first is None or second is None:
                return first or second
            factor = node.inputs[0]
            lights = [side for side in (first, second) if side.as_pointer() in self.glowing]
            if len(lights) == 1 and factor.is_linked and factor.links[0].from_socket.as_pointer() in self.facing:
                return lights[0]  # an eye or a lamp under a layer of glass
            result = self.mixed(tree, factor.links[0].from_socket if factor.is_linked else float(factor.default_value),
                                first, second)
            if lights:
                self.glowing.add(result.as_pointer())
            return result
        if kind == "ADD_SHADER":
            first, second = self.light(node.inputs[0], tree), self.light(node.inputs[1], tree)
            if first is None or second is None:
                return first or second
            return self.mixed(tree, 1.0, first, second, "ADD")
        if kind == "GROUP" and node.node_tree:
            inner = node.node_tree
            end = next((n for n in inner.nodes if n.type == "GROUP_OUTPUT" and n.is_active_output), None)
            entry = next((s for s in end.inputs if s.identifier == source.identifier), None) if end else None
            color = self.light(entry, inner) if entry else None
            if color is None:
                return None
            item = inner.interface.new_socket("Lit colour", in_out="OUTPUT", socket_type="NodeSocketColor")
            inner.links.new(color, next(s for s in end.inputs if s.identifier == item.identifier))
            result = next(s for s in node.outputs if s.identifier == item.identifier)
            if color.as_pointer() in self.glowing:
                self.glowing.add(result.as_pointer())
            return result
        if kind == "GROUP_INPUT":
            outer, group = self.parents[tree]
            entry = next((s for s in group.inputs if s.identifier == source.identifier), None)
            color = self.light(entry, outer) if entry else None
            if color is None:
                return None
            item = tree.interface.new_socket("Lit colour", in_out="INPUT", socket_type="NodeSocketColor")
            outer.links.new(color, next(s for s in group.inputs if s.identifier == item.identifier))
            return next(s for s in node.outputs if s.identifier == item.identifier)
        base = node.inputs.get("Base Color") or node.inputs.get("Color")
        if base is None:
            return None
        if kind in {"EEVEE_SPECULAR", "BSDF_GLOSSY"} and not base.is_linked and any(
                link.to_node.type == "SHADERTORGB" for link in source.links):
            return self.rgb(tree, (0, 0, 0))  # only a highlight, which moves with the camera
        color = self.taken(tree, base)
        if kind == "EMISSION" and (node.inputs["Strength"].is_linked or node.inputs["Strength"].default_value != 1):
            scale = tree.nodes.new("ShaderNodeVectorMath")
            scale.operation = "SCALE"
            tree.links.new(color, scale.inputs[0])
            strength = node.inputs["Strength"]
            if strength.is_linked:
                tree.links.new(strength.links[0].from_socket, scale.inputs["Scale"])
            else:
                scale.inputs["Scale"].default_value = strength.default_value
            return scale.outputs[0]
        if kind == "BSDF_PRINCIPLED":
            return self.shine(node, tree, color) or color
        return color

    def marks(self):
        """The pictures that say where something is drawn on the skin."""
        return [(tree, node) for tree in self.trees for node in tree.nodes
                if node.type == "TEX_IMAGE" and node.image and max(node.image.size) > 0
                and MARKS.search(re.sub(r"[_.]", " ", node.image.name)) and not PRIVATE.search(node.image.name)
                and any(link.to_socket.name in {"Fac", "Factor"} for out in node.outputs for link in out.links)]

    def without_marks(self):
        for tree, node in self.marks():
            for out in node.outputs:
                if out.is_linked:
                    self.swap(tree, out, self.value(tree, 0.0))

    def kinds(self):
        """The kinds of nodes that the colour goes through."""
        found, seen, waiting = set(), set(), [(self.color, self.top)] if self.color else []
        while waiting:
            source, tree = waiting.pop()
            key = source.as_pointer()
            if key in seen:
                continue
            seen.add(key)
            node = source.node
            found.add(node.type)
            entries = node.inputs
            if node.type == "GROUP" and node.node_tree:
                end = next((n for n in node.node_tree.nodes if n.type == "GROUP_OUTPUT" and n.is_active_output), None)
                entries, tree = [s for s in end.inputs if s.identifier == source.identifier] if end else [], node.node_tree
            elif node.type == "GROUP_INPUT":
                outer, group = self.parents[tree]
                entries, tree = [s for s in group.inputs if s.identifier == source.identifier], outer
            elif node.type == "TEX_IMAGE":
                entries = []
            waiting += [(link.from_socket, tree) for entry in entries if entry.enabled for link in entry.links]
        return found

    def show(self, color, image):
        """Leaves only this colour to be baked, into this picture."""
        emission = self.top.nodes.new("ShaderNodeEmission")
        self.top.links.new(color, emission.inputs["Color"])
        for link in list(self.output.inputs["Surface"].links) + [
                link for name in ("Volume", "Displacement") for link in self.output.inputs[name].links]:
            self.top.links.remove(link)
        self.top.links.new(emission.outputs[0], self.output.inputs["Surface"])
        self.output.target = "ALL"
        target = self.top.nodes.new("ShaderNodeTexImage")
        target.image = image
        self.top.nodes.active = target

    def discard(self):
        for tree in reversed(self.trees[1:]):
            bpy.data.node_groups.remove(tree)
        bpy.data.materials.remove(self.material)


def pixels(image):
    values = np.empty(image.size[0] * image.size[1] * 4, np.float32)
    image.pixels.foreach_get(values)
    return values.reshape(image.size[1], image.size[0], 4)


def spread(values, known, steps):
    """Carries the colours a little past the edges, so that no seam shows."""
    height, width = known.shape
    flat, ready = values.reshape(-1, 4), known.copy()
    for _ in range(steps):
        near = np.zeros_like(ready)
        near[1:] |= ready[:-1]
        near[:-1] |= ready[1:]
        near[:, 1:] |= ready[:, :-1]
        near[:, :-1] |= ready[:, 1:]
        rows, columns = np.nonzero(near & ~ready)
        if not len(rows):
            break
        total, count = np.zeros((len(rows), 4), np.float32), np.zeros(len(rows), np.float32)
        for down, right in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            row, column = np.clip(rows + down, 0, height - 1), np.clip(columns + right, 0, width - 1)
            use = ready[row, column]
            total += flat[row * width + column] * use[:, None]
            count += use
        flat[rows * width + columns] = total / count[:, None]
        ready[rows, columns] = True
    if ready.any() and not ready.all():
        values[~ready] = values[known].mean(0)
    return values

def faces_of(mesh, index):
    found = np.empty(len(mesh.polygons), np.int32)
    mesh.polygons.foreach_get("material_index", found)
    return np.nonzero(np.clip(found, 0, max(0, len(mesh.materials) - 1)) == index)[0]


def map_of(mesh, uv_name, use_render_uv=False, faces=()):
    source = mesh.uv_layers.get(uv_name) if uv_name else mesh.uv_layers.active
    if use_render_uv and not uv_name:
        source = next((layer for layer in mesh.uv_layers if layer.active_render), source)
    if source and not uv_name and len(faces):
        # A part that was never laid out on the active map: the one Blender draws with has it.
        points = {tuple(source.data[loop].uv) for index in faces[:200] for loop in mesh.polygons[index].loop_indices}
        if len(points) == 1:
            source = next((layer for layer in mesh.uv_layers if layer.active_render), source)
    return source


def lay_out(mesh, faces, uv_name, use_render_uv=False):
    """Puts each face inside the picture. False where a face is larger than the picture."""
    source = map_of(mesh, uv_name, use_render_uv, faces)
    if source is None or source.name == LAYER:
        return False
    moved = []
    for index in faces:
        loops = mesh.polygons[index].loop_indices
        uv = [source.data[loop].uv[:] for loop in loops]
        cell = [math.floor(sum(axis) / len(uv)) for axis in zip(*uv)]
        uv = [(u - cell[0], v - cell[1]) for u, v in uv]
        if any(not -.03 <= axis <= 1.03 for point in uv for axis in point):
            return False
        uv = [tuple(min(1., max(0., axis)) for axis in point) for point in uv]
        moved += zip(loops, uv)
    if not mesh.uv_layers.get(LAYER):
        active = mesh.uv_layers.active.name
        if not mesh.uv_layers.new(name=LAYER, do_init=False):
            return False
        mesh.uv_layers.active = mesh.uv_layers[active]
    layer = mesh.uv_layers[LAYER].data
    for loop, uv in moved:
        layer[loop].uv = uv
    return True


def alone(tree):
    """Whether a material looks at the object itself, which must then be baked by itself."""
    for each in tree.trees:
        for node in each.nodes:
            if node.type == "OBJECT_INFO" or (node.type == "TEX_COORD" and any(
                    out.is_linked for out in node.outputs if out.name != "UV")):
                return True
            vector = node.inputs.get("Vector") if node.type.startswith("TEX_") and node.type != "TEX_IMAGE" else None
            if vector is not None and not vector.is_linked and any(out.is_linked for out in node.outputs):
                return True
    return False


def join(objects, scene, single):
    """One object for all those that can be: each one baked loads every picture again."""
    groups = {}
    for obj in objects:
        layers = obj.data.uv_layers
        shown = next((layer.name for layer in layers if layer.active_render), "")
        key = obj.name if any(slot in single for slot in obj.data.materials) else (shown, *sorted(layer.name for layer in layers))
        groups.setdefault(key, []).append(obj)
    kept = []
    for group in groups.values():
        if len(group) > 1:
            with bpy.context.temp_override(scene=scene, active_object=group[0], object=group[0], selected_objects=group,
                                           selected_editable_objects=group):
                bpy.ops.object.join()
        kept.append(group[0])
    return kept


def bake(meshes, describe, overrides, max_texture):
    """{material name: (picture, UV map, the model's own UV map, whether it is opaque)} for each material whose colour
    has to be computed. The model's own map is None where its meshes have not the same."""
    started = time.time()
    users = {}
    for mesh, matrix in meshes:
        for index, material in enumerate(mesh.materials):
            if material and material.node_tree:
                faces = faces_of(mesh, index)
                if len(faces):
                    users.setdefault(material, []).append((mesh, matrix, index, faces))
    jobs = {}
    for material, places in users.items():
        if {"texture", "color", "uv"} & set(overrides.get(material.name, {})):
            continue
        tree = None
        try:
            _, image, uv_name, alpha, texture = describe(material)
            if image and image.source == "TILED":
                continue
            skin = SKIN.search(material.name)
            tree = Tree(material)
            if skin and image and not tree.glows:
                continue
            kinds = tree.kinds()
            opacity = None
            if image and alpha and texture:
                own = texture.id_data == material.node_tree
                opacity = tree.top.nodes[texture.name].outputs["Alpha"] if own else None
            if image and "ATTRIBUTE" in kinds:
                continue  # a face that draws the shadow of a light set in the scene
            useful = tree.color and kinds - PLAIN and not (alpha and not opacity) and (image or skin or not tree.clear)
            useful = useful or (tree.glows and not (image and alpha and not opacity))
            origins = {getattr(map_of(mesh, uv_name, bool(skin), faces), "name", None) for mesh, _, _, faces in places}
            if useful and all(lay_out(mesh, faces, uv_name, use_render_uv=bool(skin))
                              for mesh, _, _, faces in places):
                # The body keeps the fineness of its own picture.
                most = 4096 if skin and image else 2048
                drawn = [max(node.image.size) for _, node in tree.marks()] if skin and not image else []
                size = min(most, max(512, max(image.size) if image else max(1024, *drawn, 0)), max_texture or 2048)
                origin = origins.pop() if len(origins) == 1 else None
                jobs[material] = (tree, places, image, opacity, size, origin)
                tree = None
        except Exception as error:
            print(f"Material {ascii(material.name)} keeps its plain look: {error}", flush=True)
        finally:
            if tree:
                tree.discard()
    if not jobs:
        return {}
    scene = bpy.data.scenes.new("OpenRAC bake")
    window = bpy.context.window
    before = window.scene
    window.scene = scene
    scene.render.engine = "CYCLES"
    scene.cycles.device = "CPU"
    scene.cycles.samples = 1
    scene.cycles.use_denoising = False
    scene.render.bake.margin = 0
    scene.render.bake.use_clear = True
    scene.render.bake.use_selected_to_active = False
    # Baked without its transparency, a picture would come out dark wherever it is transparent.
    straight = [image for image in {image for job in jobs.values() for image in job[0].packed}
                if image.alpha_mode == "STRAIGHT" and image.source == "FILE" and not image.is_dirty]
    results, objects = {}, []
    blank_image = bpy.data.images.new("OpenRAC blank", 4, 4)
    blank = bpy.data.materials.new("OpenRAC blank")
    blank.use_nodes = True
    node = blank.node_tree.nodes.new("ShaderNodeTexImage")
    node.image = blank_image
    blank.node_tree.nodes.active = node
    try:
        for image in straight:
            image.alpha_mode = "CHANNEL_PACKED"
        copies = {}
        for material, (tree, places, *_) in jobs.items():
            for mesh, matrix, index, _ in places:
                if mesh not in copies:
                    copy = mesh.copy()
                    obj = bpy.data.objects.new("OpenRAC bake", copy)
                    obj.matrix_world = matrix
                    scene.collection.objects.link(obj)
                    for slot in range(len(copy.materials)):
                        copy.materials[slot] = blank
                    copies[mesh] = copy
                    objects.append(obj)
                copies[mesh].materials[index] = tree.material
        held = [obj.data for obj in objects]
        objects[:] = join(objects, scene, {job[0].material for job in jobs.values() if alone(job[0])})
        for data in held:
            if not data.users:
                bpy.data.meshes.remove(data)

        def run(chosen, name):
            images = {}
            for material, color in chosen.items():
                tree, size = jobs[material][0], jobs[material][4]
                images[material] = bpy.data.images.new(f"{material.name} {name}", size, size, alpha=True)
                if name == "alpha":
                    images[material].colorspace_settings.name = "Non-Color"
                tree.show(color, images[material])
            for material in set(jobs) - set(chosen):
                jobs[material][0].top.nodes.active.image = blank_image
            wanted = {jobs[material][0].material for material in chosen}
            for obj in objects:
                obj.select_set(any(slot in wanted for slot in obj.data.materials))
            bpy.context.view_layer.objects.active = next(obj for obj in objects if obj.select_get())
            bpy.ops.object.bake(type="EMIT", uv_layer=LAYER, margin=0, use_clear=True)
            return images

        shown = run({material: job[0].color for material, job in jobs.items()}, "colour")
        masks = {material: job[3] for material, job in jobs.items() if job[3]}
        clear = run(masks, "alpha") if masks else {}
        # The same skins once more without their marks: the difference is the marks alone.
        marked = {material: job[0].color for material, job in jobs.items()
                  if not job[2] and SKIN.search(material.name) and job[0].marks()}
        for material in marked:
            jobs[material][0].without_marks()
        bare = run(marked, "bare") if marked else {}
        refused = set()
        for material, picture in shown.items():
            tree, _, image, opacity, size, origin = jobs[material]
            values = pixels(picture)
            known = values[..., 3] > .5
            if not known.any():
                continue
            seen = values[known][:, :3]
            old = None
            if image:
                small = image.copy()
                small.scale(size, size)
                old = pixels(small)
                bpy.data.images.remove(small)
            if old is not None:
                was = old[known][:, :3]
                change = np.abs(seen - was)
                # A light is often a small drawing on a large part.
                if change.mean() < .015 and not (tree.glows and (change.max(axis=1) > .15).mean() > .001):
                    continue  # the plain picture already shows it
                # A material that draws its own shadows may stay dark without the scene's lights.
                least = .67 if tree.shaded else .1 if tree.glows else .35  # a white drawing may shine in a deep blue
                wrong = seen.mean() < least * was.mean() or seen.mean() > .93 > was.mean() + .2
            else:
                wrong = seen.mean() < .004 or seen.mean() > .97
            if wrong:
                refused.add(image)
                print(f"Material {ascii(material.name)} keeps its plain look: its colour depends on the light "
                      f"({seen.mean():.2f}, {was.mean() if old is not None else 0:.2f}).",
                      flush=True)
                continue
            if SKIN.search(material.name) and not image:
                tone, marks = np.median(seen, axis=0), None
                if material in bare:
                    under = pixels(bare[material])[..., :3]
                    base = np.median(under[known], axis=0)
                    marks = (values[..., :3] - under) * (known & (np.abs(under - base).max(axis=-1) < .12))[..., None]
                    share = (np.abs(marks[known]).max(axis=-1) > .04).mean()
                    print(f"Material {ascii(material.name)}: marks on {share:.0%} of the skin.", flush=True)
                    if .002 < share < .6:
                        tone = base
                    else:
                        marks = None
                values[:] = (*tone, 1.0)
                if marks is not None:
                    values[..., :3] = np.clip(values[..., :3] + marks, 0, 1)
                    values = spread(values, known, 8)
                    values[~known, 3] = 1.0
            else:
                values = spread(values, known, 8)
                values[..., 3] = 1.0
            if material in clear:
                mask = pixels(clear[material])
                values[..., 3] = spread(mask, mask[..., 3] > .5, 8)[..., 0]
            picture.pixels.foreach_set(values.ravel())
            picture.update()
            picture.pack()  # a copy of a picture that is only in memory comes out empty
            results[material.name] = (picture, LAYER, origin, tree.glows and not image and not opacity)
            print(f"Material {ascii(material.name)}: baked at {size}"
                  + (f", brightness {seen.mean() / max(was.mean(), .001):.2f} of the plain picture." if old is not None else "."),
                  flush=True)
        # Parts drawn from one picture stay alike, or a seam would show between them.
        for material, (_, _, image, *_) in jobs.items():
            if image and image in refused and results.pop(material.name, None):
                print(f"Material {ascii(material.name)} keeps its plain look, like the others with its picture.", flush=True)
    finally:
        for image in straight:
            image.alpha_mode = "STRAIGHT"
        window.scene = before
        for obj in objects:
            data = obj.data
            bpy.data.objects.remove(obj)
            bpy.data.meshes.remove(data)
        for tree, *_ in jobs.values():
            tree.discard()
        bpy.data.materials.remove(blank)
        bpy.data.scenes.remove(scene)
    print(f"Materials: {len(results)} of {len(users)} baked in {time.time() - started:.0f} s.", flush=True)
    return results
