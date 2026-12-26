"""Provider tests for trimesh adapter."""
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest

import numpy as np
import trimesh
from PIL import Image

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
ADAPTER = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src", "adapter.py")
CUBE = os.path.join(ROOT, "conformance", "fixtures", "mesh", "cube.obj")


class TrimeshTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def call(self, *requests):
        lines = "".join(json.dumps({"jsonrpc": "2.0", "id": i, **r}) + "\n" for i, r in enumerate(requests))
        env = {**os.environ, "PYTHONUTF8": "1"}
        out = subprocess.run([sys.executable, "-I", "-X", "utf8", ADAPTER], input=lines, capture_output=True, text=True,
                             encoding="utf-8", env=env).stdout
        return [json.loads(line) for line in out.splitlines()]

    def invoke(self, cap, settings=None, mesh_path=CUBE):
        out_dir = tempfile.mkdtemp(dir=self.tmp)
        fmt = os.path.splitext(mesh_path)[1].lstrip(".")
        return self.call({"method": "invoke", "params": {
            "capability": cap, "settings": settings or {},
            "inputs": {"mesh": {"path": mesh_path, "format": fmt}}, "output_dir": out_dir,
        }})[0]

    def painted(self, corners, faces):
        path = os.path.join(self.tmp, "painted.ply")
        with open(path, "w", encoding="ascii") as f:
            f.write(f"ply\nformat ascii 1.0\nelement vertex {len(corners)}\nproperty float x\nproperty float y\n"
                    f"property float z\nelement face {len(faces)}\nproperty list uchar int vertex_indices\n"
                    "property uchar red\nproperty uchar green\nproperty uchar blue\nend_header\n"
                    + "\n".join(corners + faces) + "\n")
        return path

    def textured(self, faces=12):
        """A cube as 3D editors export it: every triangle has its own corners, and a picture on its surface."""
        corners = trimesh.creation.box().triangles[:faces].reshape(-1, 3)
        skin = trimesh.visual.TextureVisuals(
            uv=np.tile([[0.0, 0.0], [1.0, 0.0], [1.0, 1.0]], (faces, 1)),
            material=trimesh.visual.material.PBRMaterial(baseColorTexture=Image.new("RGB", (8, 8), (255, 0, 0))))
        path = os.path.join(self.tmp, "textured.glb")
        trimesh.Trimesh(corners, np.arange(len(corners)).reshape(-1, 3), visual=skin, process=False).export(path)
        return path

    def test_texture_seams_are_not_gaps(self):
        path = self.textured()
        report = self.invoke("3d.analyze.inspect@1", mesh_path=path)["result"]["outputs"]["report"]
        self.assertTrue(report["props"]["is_watertight"])
        size = self.invoke("3d.analyze.measure@1", mesh_path=path)["result"]["outputs"]["measurements"]
        self.assertEqual(size["props"], {"surface_area": 6.0, "volume": 1.0})

    def test_edits_keep_the_texture(self):
        for cap in ("3d.format.convert@1", "3d.mesh.transform@1", "3d.mesh.repair@1"):
            with self.subTest(capability=cap):
                out = self.invoke(cap, {"format": "glb"}, self.textured())["result"]["outputs"]["mesh"]["path"]
                picture = trimesh.load(out, force="mesh").visual.material.baseColorTexture
                self.assertEqual(picture.convert("RGB").getpixel((4, 4)), (255, 0, 0))

    def test_repair_fills_holes_but_not_texture_seams(self):
        for faces in (12, 11):      # a whole cube, and one that lacks a triangle
            with self.subTest(faces=faces):
                mesh = self.invoke("3d.mesh.repair@1", mesh_path=self.textured(faces))["result"]["outputs"]["mesh"]
                self.assertEqual((mesh["props"]["faces"], mesh["props"]["watertight"]), (12, True))
                fixed = trimesh.load(mesh["path"], force="mesh")
                self.assertAlmostEqual(fixed.area, 6.0)
                self.assertAlmostEqual(fixed.volume, 1.0)       # negative when faces point inwards

    def looks(self, path):
        """Every colour seen on the surface of a model."""
        mesh = trimesh.load(path, force="mesh")
        visual = mesh.visual.to_color() if mesh.visual.kind == "texture" else mesh.visual
        return {tuple(int(v) for v in color[:3]) for color in np.asarray(visual.vertex_colors)}

    def test_parts_coloured_in_different_ways_keep_their_looks(self):
        scene = trimesh.load_scene(self.textured())
        for x, color in ((3, (0, 0, 255, 255)), (6, (0, 255, 0, 255))):
            box = trimesh.creation.box()
            box.visual.vertex_colors = color
            scene.add_geometry(box, transform=trimesh.transformations.translation_matrix([x, 0, 0]))
        path = os.path.join(self.tmp, "mixed.glb")
        scene.export(path)
        for cap in ("3d.format.convert@1", "3d.mesh.transform@1", "3d.mesh.repair@1"):
            for fmt in ("glb", "ply"):
                with self.subTest(capability=cap, format=fmt):
                    mesh = self.invoke(cap, {"format": fmt}, path)["result"]["outputs"]["mesh"]
                    self.assertEqual((mesh["props"]["faces"], mesh["props"]["watertight"]), (36, True))
                    self.assertEqual(self.looks(mesh["path"]), {(255, 0, 0), (0, 0, 255), (0, 255, 0)})

    def test_a_shape_written_inside_out_still_has_a_volume(self):
        solid = trimesh.creation.box()
        solid.invert()
        hollow = trimesh.util.concatenate([trimesh.creation.box(extents=[2, 2, 2]), solid])
        for name, mesh, volume in (("inverted", solid, 1.0), ("hollow", hollow, 7.0)):
            with self.subTest(name):
                path = os.path.join(self.tmp, f"{name}.stl")
                mesh.export(path)
                size = self.invoke("3d.analyze.measure@1", mesh_path=path)["result"]["outputs"]["measurements"]
                self.assertAlmostEqual(size["props"]["volume"], volume)

    def test_meshes_with_a_colour_per_face(self):
        path = self.painted(["0 0 0", "1 0 0", "0 1 0", "0 0 1"],
                            [f"3 {face} 255 0 0" for face in ("0 2 1", "0 1 3", "0 3 2", "1 2 3")])
        for fmt in ("glb", "gltf", "obj", "stl", "ply", "off", "3mf"):
            with self.subTest(format=fmt):
                mesh = self.invoke("3d.format.convert@1", {"format": fmt}, path)["result"]["outputs"]["mesh"]
                self.assertEqual((mesh["props"]["faces"], mesh["props"]["watertight"]), (4, True))
                if fmt in ("glb", "ply"):
                    colors = trimesh.load(mesh["path"], force="mesh").visual.vertex_colors
                    self.assertEqual({tuple(int(v) for v in c) for c in colors}, {(255, 0, 0, 255)})
        for cap in ("3d.mesh.repair@1", "3d.mesh.transform@1"):
            self.assertIn("result", self.invoke(cap, mesh_path=path))

    def test_face_colours_blend_at_shared_corners_and_survive_cutting_quads(self):
        # Two squares side by side, red then blue: the corners between them belong to both.
        corners = [f"{x} {y} 0" for x in (0, 1, 2) for y in (0, 1)]
        path = self.painted(corners, ["4 0 2 3 1 200 0 0", "4 2 4 5 3 0 0 100"])
        mesh = self.invoke("3d.format.convert@1", {"format": "ply"}, path)["result"]["outputs"]["mesh"]
        result = trimesh.load(mesh["path"], force="mesh", process=False)
        seen = {}
        for corner, color in zip(result.vertices, result.visual.vertex_colors):
            seen.setdefault(int(corner[0]), set()).add(tuple(int(v) for v in color))
        self.assertEqual((seen[0], seen[2]), ({(200, 0, 0, 255)}, {(0, 0, 100, 255)}))
        self.assertEqual(seen[1], {(133, 0, 33, 255), (67, 0, 67, 255)})  # one corner touches more red triangles

    def test_painted_faces_of_mixed_shapes_still_open(self):
        path = self.painted(["0 0 0", "1 0 0", "1 1 0", "0 1 0", "2 0 0"], ["4 0 1 2 3 200 0 0", "3 1 4 2 0 0 100"])
        self.assertEqual(self.invoke("3d.analyze.inspect@1", mesh_path=path)["result"]["outputs"]["report"]["props"]["faces"], 3)
        self.assertIn("result", self.invoke("3d.format.convert@1", {"format": "glb"}, path))

    def test_mixed_faces_keep_their_source_colours_after_triangulation(self):
        # Separate shapes make lost colour and a triangle assigned to the wrong face observable.
        corners = ["0 0 0", "1 0 0", "1 1 0", "0 1 0",
                   "2 0 0", "3 0 0", "3 1 0",
                   "4 0 0", "5 0 0", "5.5 0.5 0", "5 1 0", "4 1 0"]
        polygons = ["4 0 1 2 3 200 0 0", "3 4 5 6 0 0 100", "5 7 8 9 10 11 0 150 0"]
        expected = [(200, 0, 0, 255), (0, 0, 100, 255), (0, 150, 0, 255)]
        for fmt in ("ply", "glb"):
            for faces in (polygons, list(reversed(polygons))):
                with self.subTest(fmt=fmt, order=faces):
                    path = self.painted(corners, faces)
                    mesh = self.invoke("3d.format.convert@1", {"format": fmt}, path)["result"]["outputs"]["mesh"]
                    result = trimesh.load(mesh["path"], force="mesh", process=False)
                    self.assertEqual(len(result.faces), 6)
                    self.assertEqual(result.visual.kind, "vertex")
                    for vertex, color in zip(result.vertices, result.visual.vertex_colors):
                        self.assertEqual(tuple(color), expected[int(vertex[0] // 2)])

    def test_binary_quad_with_colour_and_singular_index_name(self):
        path = os.path.join(self.tmp, "binary.ply")
        with open(path, "wb") as out:
            out.write(b"ply\nformat binary_little_endian 1.0\nelement vertex 4\nproperty float x\n"
                      b"property float y\nproperty float z\nelement face 1\nproperty list uchar int vertex_index\n"
                      b"property uchar red\nproperty uchar green\nproperty uchar blue\nend_header\n")
            out.write(struct.pack("<12f", 0, 0, 0, 1, 0, 0, 1, 1, 0, 0, 1, 0))
            out.write(struct.pack("<B4i3B", 4, 0, 1, 2, 3, 190, 21, 110))
        mesh = self.invoke("3d.format.convert@1", {"format": "ply"}, path)["result"]["outputs"]["mesh"]
        result = trimesh.load(mesh["path"], force="mesh", process=False)
        self.assertEqual(len(result.faces), 2)
        self.assertEqual({tuple(c) for c in result.visual.vertex_colors}, {(190, 21, 110, 255)})

    def test_repair_fills_a_missing_triangle(self):
        broken = os.path.join(self.tmp, "broken.obj")
        with open(CUBE, encoding="utf-8") as src, open(broken, "w", encoding="utf-8") as dest:
            dest.writelines(src.readlines()[:-1])
        result = self.invoke("3d.mesh.repair@1", mesh_path=broken)
        self.assertTrue(result["result"]["outputs"]["mesh"]["props"]["watertight"])

    def test_repair_turns_an_inside_out_body_outward(self):
        with open(CUBE, encoding="utf-8") as f:
            lines = f.read().splitlines()
        verts = [line.split()[1:] for line in lines if line.startswith("v ")]
        faces = [[int(i.split("/")[0]) for i in line.split()[1:]] for line in lines if line.startswith("f ")]
        path = os.path.join(self.tmp, "two.obj")
        with open(path, "w", encoding="utf-8") as f:
            for dx in (0, 3):
                f.writelines(f"v {float(x) + dx} {y} {z}\n" for x, y, z in verts)
            f.writelines("f " + " ".join(map(str, face)) + "\n" for face in faces)
            # Second cube: same faces wound backwards.
            f.writelines("f " + " ".join(str(i + len(verts)) for i in reversed(face)) + "\n" for face in faces)
        mesh = self.invoke("3d.mesh.repair@1", mesh_path=path)["result"]["outputs"]["mesh"]
        measured = self.invoke("3d.analyze.measure@1", mesh_path=mesh["path"])["result"]["outputs"]["measurements"]
        self.assertAlmostEqual(measured["props"]["volume"], 2.0, places=3)

    def test_gltf_and_3mf_reopen_without_sidecar_files(self):
        for fmt in ("gltf", "3mf"):
            with self.subTest(fmt=fmt):
                converted = self.invoke("3d.format.convert@1", {"format": fmt})
                self.assertNotIn("error", converted)
                mesh = converted["result"]["outputs"]["mesh"]
                path = os.path.join(tempfile.mkdtemp(dir=self.tmp), f"cube.{fmt}")
                shutil.copyfile(mesh["path"], path)
                reopened = self.invoke("3d.analyze.inspect@1", mesh_path=path)
                self.assertNotIn("error", reopened)
                props = reopened["result"]["outputs"]["report"]["props"]
                self.assertEqual(props["faces"], 12)
                self.assertTrue(props["is_watertight"])

    def test_inspect_measure_repair_transform(self):
        ins = self.invoke("3d.analyze.inspect@1")["result"]["outputs"]["report"]
        self.assertEqual(ins["props"]["vertices"], 8)
        self.assertEqual(ins["props"]["faces"], 12)
        self.assertTrue(ins["props"]["is_watertight"])
        with open(ins["path"], encoding="utf-8") as f:
            report = json.load(f)
        self.assertEqual(report["vertices"] - report["edges"] + report["faces"], report["euler_number"])

        meas = self.invoke("3d.analyze.measure@1")["result"]["outputs"]["measurements"]
        self.assertAlmostEqual(meas["props"]["volume"], 1.0, places=3)
        self.assertAlmostEqual(meas["props"]["surface_area"], 6.0, places=3)

        rep = self.invoke("3d.mesh.repair@1", {"format": "glb"})["result"]["outputs"]["mesh"]
        self.assertEqual(rep["format"], "glb")

        tx = self.invoke("3d.mesh.transform@1", {
            "center": True, "scale": 2.0, "rotate_x": 0, "rotate_y": 90, "rotate_z": 0, "floor": True, "format": "stl"
        })["result"]["outputs"]["mesh"]
        self.assertEqual(tx["format"], "stl")
        meas2 = self.invoke("3d.analyze.measure@1", mesh_path=tx["path"])["result"]["outputs"]["measurements"]
        self.assertAlmostEqual(meas2["props"]["volume"], 8.0, places=2)

    def test_rejects_a_file_with_no_faces(self):
        path = os.path.join(self.tmp, "points.obj")
        with open(path, "w", encoding="utf-8") as f:
            f.write("v 0 0 0\nv 1 0 0\nv 0 1 0\n")
        for cap in ("3d.format.convert@1", "3d.analyze.inspect@1"):
            self.assertIn("no faces", self.invoke(cap, mesh_path=path)["error"]["message"])

    def sphere(self, name="sphere.ply", colors=None):
        mesh = trimesh.creation.icosphere(subdivisions=4)     # 5120 triangles
        if colors is not None:
            mesh.visual.vertex_colors = colors(mesh.vertices)
        path = os.path.join(self.tmp, name)
        mesh.export(path)
        return path

    def decimate(self, path, **settings):
        response = self.invoke("3d.mesh.decimate@1", settings, mesh_path=path)
        self.assertIn("result", response, response)
        return response["result"]["outputs"]["mesh"]

    def test_decimate_keeps_the_asked_share_and_the_shape(self):
        out = self.decimate(self.sphere(), keep=0.1)
        self.assertLessEqual(out["props"]["faces"], 512)
        self.assertGreater(out["props"]["faces"], 400)
        self.assertTrue(out["props"]["watertight"])
        np.testing.assert_allclose(trimesh.load_mesh(out["path"]).extents, [2, 2, 2], atol=0.05)

    def test_decimate_face_target_wins_over_keep(self):
        self.assertEqual(self.decimate(self.sphere(), keep=0.9, faces=300)["props"]["faces"], 300)

    def test_decimate_welds_stl_corners_instead_of_tearing(self):
        out = self.decimate(self.sphere("sphere.stl"), faces=500, format="stl")
        self.assertTrue(out["props"]["watertight"])

    def test_decimate_keeps_vertex_colours_in_place(self):
        def halves(points):
            return np.where(points[:, :1] > 0, [255, 0, 0, 255], [0, 0, 255, 255]).astype(np.uint8)

        out = self.decimate(self.sphere(colors=halves), faces=400, format="ply")
        mesh = trimesh.load_mesh(out["path"])
        colors, x = mesh.visual.vertex_colors, mesh.vertices[:, 0]
        self.assertTrue((colors[x > 0.3][:, 0] > 200).all())
        self.assertTrue((colors[x < -0.3][:, 2] > 200).all())

    def test_decimate_never_adds_faces(self):
        self.assertEqual(self.decimate(CUBE, faces=1000)["props"]["faces"], 12)

    def test_decimate_never_returns_an_empty_mesh(self):
        self.assertGreaterEqual(self.decimate(self.sphere(), faces=1)["props"]["faces"], 4)

    def test_decimate_refuses_a_textured_mesh(self):
        response = self.invoke("3d.mesh.decimate@1", {}, mesh_path=self.textured())
        self.assertIn("image texture", response["error"]["message"])

    def test_decimate_keeps_the_colours_of_parts_with_plain_materials(self):
        parts = []
        for x, color in ((0, [255, 0, 0, 255]), (3, [0, 0, 255, 255])):
            part = trimesh.creation.icosphere(subdivisions=3)
            part.apply_translation([x, 0, 0])
            part.visual = trimesh.visual.TextureVisuals(
                material=trimesh.visual.material.PBRMaterial(baseColorFactor=color))
            parts.append(part)
        path = os.path.join(self.tmp, "two.glb")
        trimesh.Scene(parts).export(path)
        out = self.decimate(path, keep=0.25, format="ply")
        mesh = trimesh.load_mesh(out["path"])
        colors, x = mesh.visual.vertex_colors, mesh.vertices[:, 0]
        self.assertEqual(colors[x < 1.5][:, :3].tolist(), [[255, 0, 0]] * int((x < 1.5).sum()))
        self.assertEqual(colors[x > 1.5][:, :3].tolist(), [[0, 0, 255]] * int((x > 1.5).sum()))

    def test_decimate_reads_an_uncoloured_glb(self):
        self.assertLess(self.decimate(self.sphere("sphere.glb"), keep=0.2)["props"]["faces"], 1100)

    def test_decimate_exports_obj(self):
        out = self.decimate(self.sphere(), keep=0.2, format="obj")
        self.assertLessEqual(out["props"]["faces"], 1100)
        self.assertTrue(os.path.exists(out["path"]))

    def test_decimate_rejects_invalid_keep(self):
        response = self.invoke("3d.mesh.decimate@1", {"keep": 1.5}, mesh_path=self.sphere())
        self.assertIn("error", response, response)

    def test_decimate_converts_face_colours_to_vertex_colours(self):
        mesh = trimesh.creation.icosphere(subdivisions=3)
        face_colors = np.tile([[255, 0, 0, 255]], (len(mesh.faces), 1))
        face_colors[mesh.vertices[mesh.faces[:, 0], 0] > 0] = [0, 0, 255, 255]
        mesh.visual = trimesh.visual.ColorVisuals(mesh, face_colors=face_colors)
        path = os.path.join(self.tmp, "face.ply")
        mesh.export(path)
        # Face-colour meshes must not crash decimation; colours are converted
        # to vertex colours internally.
        out = self.decimate(path, keep=0.3, format="ply")
        self.assertGreater(out["props"]["faces"], 0)

    def _open_plane(self, n=5):
        """An n x n open plane (2 n^2 triangles) with a rectangular border."""
        vertices = np.array([[i, j, 0.0] for i in range(n + 1) for j in range(n + 1)])
        faces = []
        for i in range(n):
            for j in range(n):
                a = i * (n + 1) + j
                b = a + 1
                c = a + (n + 1)
                d = c + 1
                faces.append([a, b, c])
                faces.append([b, d, c])
        return trimesh.Trimesh(vertices=vertices, faces=np.array(faces), process=False)

    def test_decimate_keeps_open_border(self):
        mesh = self._open_plane()
        path = os.path.join(self.tmp, "open.ply")
        mesh.export(path)
        out = self.decimate(path, faces=10)
        reduced = trimesh.load_mesh(out["path"])
        # With keep_borders=True (default), border vertices can't collapse,
        # so the bounding box stays intact.
        np.testing.assert_allclose(reduced.bounds, mesh.bounds, atol=1e-4)

    def test_decimate_keep_borders_false_allows_more_reduction(self):
        mesh = self._open_plane()
        path = os.path.join(self.tmp, "open.ply")
        mesh.export(path)
        with_borders = self.decimate(path, faces=10, keep_borders=True)
        without_borders = self.decimate(path, faces=10, keep_borders=False)
        # Letting borders collapse allows reduction closer to the target.
        self.assertLessEqual(
            without_borders["props"]["faces"], with_borders["props"]["faces"])

    def test_decimate_face_colours_preserve_zones(self):
        mesh = trimesh.creation.icosphere(subdivisions=3)
        centroids = mesh.triangles_center
        face_colors = np.where(
            centroids[:, :1] > 0,
            [255, 0, 0, 255],
            [0, 0, 255, 255]
        ).astype(np.uint8)
        mesh.visual = trimesh.visual.ColorVisuals(mesh, face_colors=face_colors)
        path = os.path.join(self.tmp, "face.ply")
        mesh.export(path)
        out = self.decimate(path, keep=0.3, format="ply")
        loaded = trimesh.load_mesh(out["path"])
        colors = loaded.visual.vertex_colors
        x = loaded.vertices[:, 0]
        # Vertices well inside the red half should be red; deep in blue, blue.
        if (x > 0.5).any():
            self.assertTrue((colors[x > 0.5][:, 0] > 200).all())
        if (x < -0.5).any():
            self.assertTrue((colors[x < -0.5][:, 2] > 200).all())

    def _two_part_scene(self, path="two.glb"):
        scene = trimesh.Scene()
        for x, color in ((0, [255, 0, 0, 255]), (3, [0, 0, 255, 255])):
            part = trimesh.creation.icosphere(subdivisions=3)
            part.visual = trimesh.visual.TextureVisuals(
                material=trimesh.visual.material.PBRMaterial(
                    baseColorFactor=color, metallicFactor=0.5, roughnessFactor=0.3))
            scene.add_geometry(part, transform=trimesh.transformations.translation_matrix([x, 0, 0]))
        p = os.path.join(self.tmp, path)
        scene.export(p)
        return p

    def test_decimate_bakes_node_transforms_into_flat_formats(self):
        path = self._two_part_scene()
        for fmt in ("ply", "stl"):
            for keep in (0.25, 1.0):
                with self.subTest(format=fmt, keep=keep):
                    out = self.decimate(path, keep=keep, format=fmt)
                    mesh = trimesh.load_mesh(out["path"])
                    np.testing.assert_allclose(mesh.bounds, [[-1, -1, -1], [4, 1, 1]], atol=0.05)
                    self.assertEqual(len(mesh.faces), out["props"]["faces"])
                    if fmt == "ply":
                        x = mesh.vertices[:, 0]
                        colors = mesh.visual.vertex_colors[:, :3]
                        self.assertTrue((colors[x < 1.5] == [255, 0, 0]).all())
                        self.assertTrue((colors[x > 1.5] == [0, 0, 255]).all())

    def test_decimate_scene_keeps_parts_and_materials(self):
        path = self._two_part_scene()
        out = self.decimate(path, keep=0.25, format="glb")
        loaded = trimesh.load_scene(out["path"])
        geoms = [g for g in loaded.geometry.values()
                 if isinstance(g, trimesh.Trimesh)]
        self.assertEqual(len(geoms), 2)
        for g in geoms:
            mat = g.visual.material
            self.assertEqual(mat.metallicFactor, 0.5)
            self.assertEqual(mat.roughnessFactor, 0.3)
        total_faces = sum(len(g.faces) for g in geoms)
        self.assertLess(total_faces, 2 * 1280)  # reduced from ~2560

    def test_decimate_scene_face_budget_distributed(self):
        path = self._two_part_scene()
        out = self.decimate(path, faces=400, format="glb")
        loaded = trimesh.load_scene(out["path"])
        geoms = [g for g in loaded.geometry.values()
                 if isinstance(g, trimesh.Trimesh)]
        total = sum(len(g.faces) for g in geoms)
        self.assertGreaterEqual(total, 8)  # at least 4 per part
        self.assertLessEqual(total, 400)


if __name__ == "__main__":
    unittest.main()
