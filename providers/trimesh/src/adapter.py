"""trimesh provider: speaks provider-protocol@1 for 3D mesh inspection, measurement, repair, transform, and decimation."""
import json
import math
import os
import sys

import fast_simplification
import numpy as np
import trimesh

PROVIDER = "trimesh"


def _triangle_colors(mesh):
    """Use the PLY reader's triangulation order, including interleaved triangles and polygons."""
    painted = mesh.visual.face_colors
    if len(painted) == len(mesh.faces):
        return painted

    # The PLY reader retains the original polygons, but the colours still index those
    # polygons after triangulation. Feed the same triangulator the face ID at every corner.
    data = mesh.metadata.get("_ply_raw", {}).get("face", {}).get("data", {})
    fields = data.dtype.names if isinstance(data, np.ndarray) else data
    for key in ("vertex_indices", "vertex_index"):
        if fields and key in fields:
            polygons = data[key]
            if "f1" in (polygons.dtype.names or ()):
                polygons = polygons["f1"]  # binary PLY list records store (count, indices)
            if len(polygons) != len(painted):
                break
            if polygons.ndim == 2 and polygons.shape[1] == 4 and len(mesh.faces) == 2 * len(painted):
                return np.tile(painted, (2, 1))
            labels = [[i] * len(polygon) for i, polygon in enumerate(polygons)]
            triangles = trimesh.geometry.triangulate_quads(labels)
            if len(triangles) == len(mesh.faces):
                return painted[triangles[:, 0]]
            break
    raise ValueError("cannot match face colours to triangles. Triangulate the painted mesh before exporting")


def _color_corners(mesh):
    """Average incident triangle colours at each vertex without requiring SciPy."""
    faces, painted = mesh.faces, _triangle_colors(mesh)
    corners = faces.ravel()
    colors = np.zeros((len(mesh.vertices), 4))
    np.add.at(colors, corners, np.repeat(painted, 3, axis=0))
    colors /= np.maximum(np.bincount(corners, minlength=len(colors)), 1)[:, None]
    mesh.visual = trimesh.visual.ColorVisuals(mesh, vertex_colors=np.rint(colors).astype(np.uint8))


def _paint_as_texture(mesh):
    """Move the colours of a mesh into a picture, so it can join textured parts without either losing its look."""
    skin = mesh.visual.to_texture()
    mesh.visual = trimesh.visual.TextureVisuals(uv=skin.uv, material=trimesh.visual.material.PBRMaterial(
        baseColorTexture=skin.material.image, metallicFactor=0.0))


def _load_mesh(path):
    return _flatten_scene(trimesh.load_scene(path))


def _flatten_scene(scene):
    """Bake node transforms into the vertices and keep the colours of each part."""
    parts = [part for part in scene.geometry.values() if isinstance(part, trimesh.Trimesh) and len(part.faces)]
    for part in parts:
        if part.visual.kind == "face":
            _color_corners(part)
    if any(part.visual.kind == "texture" for part in parts):
        for part in parts:
            if part.visual.kind != "texture":
                _paint_as_texture(part)
    loaded = scene.to_mesh()
    if isinstance(loaded, trimesh.Scene):
        geoms = list(loaded.geometry.values())
        if not geoms:
            raise ValueError("3D scene contains no mesh geometry")
        loaded = trimesh.util.concatenate(geoms)
    if len(loaded.faces) == 0:
        raise ValueError("no faces found: the file is empty or holds only points")
    return loaded


def _welded(mesh):
    """A copy joined by position alone. Files repeat a vertex wherever the texture or shading has a seam,
    and those seams are not gaps in the shape."""
    shape = trimesh.Trimesh(vertices=mesh.vertices, faces=mesh.faces, process=False)
    shape.merge_vertices()
    return shape


def _export_mesh(mesh, out_dir, fmt):
    out = os.path.join(out_dir, f"mesh.{fmt}")
    options = {"embed_buffers": True} if fmt == "gltf" else {}
    if fmt == "ply" and mesh.visual.kind == "texture":      # PLY holds no picture: give each corner its colour
        mesh.visual = mesh.visual.to_color()
    mesh.export(out, file_type=fmt, **options)
    return {"mesh": {"path": out, "format": fmt,
                     "props": {"vertices": int(len(mesh.vertices)), "faces": int(len(mesh.faces)),
                               "watertight": bool(_welded(mesh).is_watertight), "format": fmt,
                               "bytes": os.path.getsize(out)}}}


def analyze_inspect(inp, s, out_dir):
    mesh = _load_mesh(inp)
    shape = _welded(mesh)
    bounds = [[round(float(x), 6) for x in row] for row in mesh.bounds.tolist()]
    extents = [round(float(x), 6) for x in mesh.extents.tolist()]
    report = {
        "vertices": int(len(mesh.vertices)),
        "faces": int(len(mesh.faces)),
        "edges": len(shape.edges_unique),
        "is_watertight": bool(shape.is_watertight),
        "is_winding_consistent": bool(shape.is_winding_consistent),
        "euler_number": int(shape.euler_number),
        "bounds_min": bounds[0],
        "bounds_max": bounds[1],
        "extents": extents,
    }
    out = os.path.join(out_dir, "inspect.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2)
    return {"report": {"path": out, "format": "json",
                       "props": {"vertices": report["vertices"], "faces": report["faces"],
                                 "is_watertight": report["is_watertight"]}}}


def analyze_measure(inp, s, out_dir):
    mesh = _welded(_load_mesh(inp))
    if mesh.is_watertight and mesh.is_winding_consistent and mesh.volume < 0:
        mesh.invert()       # a closed shape written inside out still has a size
    extents = [round(float(x), 6) for x in mesh.extents.tolist()]
    com = [round(float(x), 6) for x in mesh.center_mass.tolist()] if mesh.is_volume else [
        round(float(x), 6) for x in mesh.centroid.tolist()
    ]
    data = {
        "surface_area": round(float(mesh.area), 6),
        "volume": round(float(mesh.volume), 6) if mesh.is_volume else None,
        "extents": {"x": extents[0], "y": extents[1], "z": extents[2]},
        "center_of_mass": com,
        "is_volume": bool(mesh.is_volume),
    }
    out = os.path.join(out_dir, "measurements.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    return {"measurements": {"path": out, "format": "json",
                             "props": {"surface_area": data["surface_area"], "volume": data["volume"]}}}


def mesh_repair(inp, s, out_dir):
    fmt = s.get("format", "glb")
    mesh = _load_mesh(inp)
    mesh.merge_vertices()
    mesh.update_faces(mesh.nondegenerate_faces())
    mesh.update_faces(mesh.unique_faces())
    # Repair the joined shape, then copy the result back, so texture seams are neither lost nor filled as holes.
    shape = _welded(mesh)
    whole = (np.diff(np.sort(shape.faces, axis=1), axis=1) > 0).all(axis=1)
    mesh.update_faces(whole)
    shape.update_faces(whole)
    before = shape.faces.copy()
    seamed = np.zeros(len(shape.vertices), dtype=np.int64)
    seamed[before] = mesh.faces
    trimesh.repair.fill_holes(shape)
    # Each body needs its own outward check, or an inside-out part stays that way.
    trimesh.repair.fix_normals(shape, multibody=True)
    kept, added = shape.faces[:len(before)], shape.faces[len(before):]
    order = (kept[:, :, None] == before[:, None, :]).argmax(axis=2)      # a flipped face lists its corners in reverse
    mesh.faces = np.vstack((np.take_along_axis(np.asarray(mesh.faces), order, axis=1), seamed[added]))
    return _export_mesh(mesh, out_dir, fmt)


def mesh_transform(inp, s, out_dir):
    fmt = s.get("format", "glb")
    mesh = _load_mesh(inp)
    if s.get("center", True):
        mesh.apply_translation(-mesh.bounding_box.centroid)
    scale = float(s.get("scale", 1.0))
    if scale != 1.0:
        mesh.apply_scale(scale)
    for axis_name, vec in (("rotate_x", [1, 0, 0]), ("rotate_y", [0, 1, 0]), ("rotate_z", [0, 0, 1])):
        deg = float(s.get(axis_name, 0))
        if deg != 0:
            mat = trimesh.transformations.rotation_matrix(math.radians(deg), vec)
            mesh.apply_transform(mat)
    if s.get("floor", False):
        min_y = float(mesh.bounds[0][1])
        mesh.apply_translation([0.0, -min_y, 0.0])
    return _export_mesh(mesh, out_dir, fmt)


def _has_picture(mesh):
    """True when the look depends on an image, which needs texture coordinates to stay in place."""
    if mesh.visual.kind != "texture":
        return False
    material = mesh.visual.material
    names = ("image", "baseColorTexture", "normalTexture", "emissiveTexture",
             "occlusionTexture", "metallicRoughnessTexture")
    return any(getattr(material, name, None) is not None for name in names)


def _transfer_face_colors(centroids, face_colors, result):
    """Give each new vertex the colour of the closest original face.

    Takes centroid and colour arrays directly so we never touch the original
    mesh's visual properties (which would trigger trimesh's lazy face->vertex
    conversion and require SciPy).
    """
    verts = result.vertices
    n = len(verts)
    out = np.empty((n, 4), dtype=np.uint8)
    chunk = max(1, 5_000_000 // max(len(centroids), 1))
    for i in range(0, n, chunk):
        block = verts[i:i + chunk]
        d2 = ((block[:, None, :] - centroids[None, :, :]) ** 2).sum(-1)
        out[i:i + chunk] = face_colors[d2.argmin(axis=1)]
    result.visual = trimesh.visual.ColorVisuals(result, vertex_colors=out)
    return result


def _real_picture(mesh, inp):
    """True when the mesh has an image texture that came from the file itself.

    When several plain-coloured parts are joined into one mesh, trimesh may
    synthesise a picture. That picture is safe to turn back into vertex colours.
    A picture that was already in the file is not - it encodes real UV data.
    """
    if not _has_picture(mesh):
        return False
    scene = trimesh.load_scene(inp)
    parts = [p for p in scene.geometry.values() if isinstance(p, trimesh.Trimesh)]
    return any(_has_picture(part) for part in parts)


def _scene_parts(scene):
    """Return (node_name, geom_name, mesh, transform) for every mesh part."""
    parts = []
    for node_name in scene.graph.nodes_geometry:
        transform, geom_name = scene.graph.get(node_name)
        geom = scene.geometry.get(geom_name)
        if isinstance(geom, trimesh.Trimesh) and len(geom.faces):
            parts.append((node_name, geom_name, geom, transform))
    return parts


def _export_scene(scene, out_dir, fmt):
    if fmt in ("ply", "stl"):
        return _export_mesh(_flatten_scene(scene), out_dir, fmt)
    out = os.path.join(out_dir, f"mesh.{fmt}")
    options = {"embed_buffers": True} if fmt == "gltf" else {}
    scene.export(out, file_type=fmt, **options)
    parts = [g for g in scene.geometry.values() if isinstance(g, trimesh.Trimesh)]
    total_v = sum(len(p.vertices) for p in parts)
    total_f = sum(len(p.faces) for p in parts)
    watertight = all(_welded(p).is_watertight for p in parts) if parts else False
    return {"mesh": {"path": out, "format": fmt, "props": {
        "vertices": int(total_v), "faces": int(total_f),
        "watertight": bool(watertight), "format": fmt,
        "bytes": os.path.getsize(out),
    }}}


def _decimate_part(part, target, keep_borders):
    """Decimate a single Trimesh, preserving its visual (PBR or colours)."""
    if target >= len(part.faces):
        return part.copy()

    if _has_picture(part):
        raise ValueError(
            "this mesh has an image texture, which decimation would lose. "
            "Use an untextured or vertex-coloured mesh")

    # Snapshot face colours as numpy arrays instead of using part.copy().
    # part.copy() triggers trimesh's visual.copy() which lazily calls
    # vertex_colors, and the face->vertex conversion pulls in SciPy. Taking the
    # arrays directly avoids that path.
    orig_centroids = None
    orig_face_colors = None
    if part.visual.kind == "face":
        orig_centroids = part.triangles_center.copy()
        orig_face_colors = part.visual.face_colors.copy()
        part = trimesh.Trimesh(
            vertices=part.vertices.copy(),
            faces=part.faces.copy(),
            process=False)

    shape = _welded(part)
    points, faces, collapses = fast_simplification.simplify(
        shape.vertices, shape.faces, target_count=target,
        return_collapses=True, preserve_border=keep_borders)
    points, faces, moved_to = fast_simplification.replay_simplification(
        shape.vertices, shape.faces, collapses)
    if len(faces) == 0:
        raise ValueError("nothing would be left of this mesh: ask for more faces")

    result = trimesh.Trimesh(vertices=points, faces=faces, process=False)

    if orig_centroids is not None:
        _transfer_face_colors(orig_centroids, orig_face_colors, result)
    elif part.visual.kind == "vertex":
        old = part.visual.vertex_colors[part.faces.ravel()]
        new = moved_to[shape.faces.ravel()]
        colors = np.zeros((len(points), 4))
        np.add.at(colors, new, old)
        colors /= np.maximum(np.bincount(new, minlength=len(points)), 1)[:, None]
        result.visual = trimesh.visual.ColorVisuals(
            result, vertex_colors=np.rint(colors).astype(np.uint8))
    elif part.visual.kind == "texture":
        result.visual = trimesh.visual.TextureVisuals(
            material=part.visual.material)
    return result


def mesh_decimate(inp, s, out_dir):
    fmt = s.get("format", "glb")
    keep = s.get("keep")
    if keep is not None and not (0 < float(keep) <= 1):
        raise ValueError("keep must be between 0 and 1")

    scene = trimesh.load_scene(inp)
    parts = _scene_parts(scene)
    if not parts:
        raise ValueError("3D scene contains no mesh geometry")

    total_faces = sum(len(p[2].faces) for p in parts)
    wanted = int(s.get("faces", 0)) or round(
        total_faces * float(keep if keep is not None else 0.5))
    wanted = max(wanted, 4 * len(parts))

    if wanted >= total_faces:
        return _export_scene(scene, out_dir, fmt)

    for _, _, part, _ in parts:
        if _has_picture(part) and _real_picture(part, inp):
            raise ValueError(
                "this mesh has an image texture, which decimation would lose. "
                "Use an untextured or vertex-coloured mesh")

    keep_borders = bool(s.get("keep_borders", True))
    new_scene = trimesh.Scene()

    for node_name, geom_name, part, transform in parts:
        share = len(part.faces) / total_faces
        part_target = max(4, round(wanted * share))
        decimated = _decimate_part(part, part_target, keep_borders)
        new_scene.add_geometry(
            decimated, node_name=node_name, geom_name=node_name,
            transform=transform)

    return _export_scene(new_scene, out_dir, fmt)


def format_convert(inp, s, out_dir):
    fmt = str(s.get("format", "glb")).lower()
    mesh = _load_mesh(inp)
    return _export_mesh(mesh, out_dir, fmt)


HANDLERS = {
    "3d.analyze.inspect": analyze_inspect,
    "3d.analyze.measure": analyze_measure,
    "3d.format.convert": format_convert,
    "3d.mesh.decimate": mesh_decimate,
    "3d.mesh.repair": mesh_repair,
    "3d.mesh.transform": mesh_transform,
}


def invoke(params):
    cap = params["capability"].split("@")[0]
    if cap not in HANDLERS:
        raise LookupError(cap)
    return {"outputs": HANDLERS[cap](params["inputs"]["mesh"]["path"],
                                     params.get("settings") or {}, params["output_dir"])}


def describe(_params):
    return {"provider": PROVIDER, "upstream_version": trimesh.__version__,
            "bindings": [f"{k}@1" for k in HANDLERS]}


METHODS = {"describe": describe, "invoke": invoke}


def _error(request_id, code, message, fix):
    return {"jsonrpc": "2.0", "id": request_id,
            "error": {"code": -32000, "message": message,
                      "data": {"code": code, "message": message, "fix": fix}}}


def main():
    for line in sys.stdin:
        if not line.strip():
            continue
        req = json.loads(line)
        rid = req.get("id")
        method = METHODS.get(req.get("method"))
        try:
            if method is None:
                resp = _error(rid, "protocol.unknown-method", f"unknown method {req.get('method')!r}", "use describe or invoke")
            else:
                resp = {"jsonrpc": "2.0", "id": rid, "result": method(req.get("params") or {})}
        except LookupError as exc:
            resp = _error(rid, "provider.unsupported", f"trimesh does not implement {exc}", "check machine.yaml bindings")
        except Exception as exc:
            resp = _error(rid, "provider.failed", f"{type(exc).__name__}: {exc}", "check that the input is a valid 3D mesh")
        sys.stdout.write(json.dumps(resp) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
