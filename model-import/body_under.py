"""Keeps a body under the clothes put back on it: their author hid them, and may have shaped the body without them."""
from mathutils import Vector
from mathutils.bvhtree import BVHTree

REACH = .035  # How far through a garment the body may come, for a model one unit tall.
MARGIN = .0025


def tree_of(mesh, points):
    return BVHTree.FromPolygons(points, [tuple(t.vertices) for t in mesh.loop_triangles])


def normals_of(mesh, points):
    """Which way the skin faces at each point."""
    normals = [Vector() for _ in points]
    for triangle in mesh.loop_triangles:
        a, b, c = triangle.vertices
        face = (points[b] - points[a]).cross(points[c] - points[a])
        for index in (a, b, c):
            normals[index] += face
    return [normal.normalized() for normal in normals]


def body_below(garment, others, height):
    """The piece that lies under most of a garment."""
    mesh, points, _, _ = garment
    sample = points[::max(1, len(points) // 1500)]
    def near(piece):
        tree = tree_of(piece[0], piece[1])
        return sum(tree.find_nearest(point, REACH * height)[0] is not None for point in sample) * len(piece[1]) ** .1
    return max(others, key=near, default=None)


def tuck(meshes, names):
    """Moves in place the points of the body that come out of the named garments. Returns how many."""
    heights = [point.z for _, points, _, _ in meshes for point in points]
    height = max(heights) - min(heights)
    clothes = [piece for piece in meshes if piece[2].name in names]
    others = [piece for piece in meshes if piece[2].name not in names]
    moved = 0
    for garment in clothes:
        body = body_below(garment, others, height)
        if body is None:
            continue
        cloth = tree_of(garment[0], garment[1])
        points = body[1]
        facing = normals_of(body[0], points)
        for _ in range(3):  # Again for the points that met another fold of the cloth.
            for index, point in enumerate(points):
                spot, normal, _, distance = cloth.find_nearest(point, REACH * height)
                # An arm along the body faces the cloth: it is not under it.
                if spot is None or facing[index].dot(normal) < -.3:
                    continue
                out = (point - spot).dot(normal)
                # Beside the edge of the cloth, the skin stays where it is.
                if out > -MARGIN * height * .5 and (abs(out) > .6 * distance or distance < MARGIN * height):
                    points[index] = spot - normal * (MARGIN * height)
                    moved += 1
        print(f"Body under {garment[2].name}: {body[2].name}, {moved} points moved.", flush=True)
    return moved