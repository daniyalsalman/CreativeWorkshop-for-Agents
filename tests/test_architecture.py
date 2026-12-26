"""Tests for the architecture's promises, not just the features.

    .venv/bin/python -m unittest discover -s tests -v
"""
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "assembly"))
from compose import compose  # noqa: E402

FIXTURE = os.path.join(ROOT, "conformance", "fixtures", "image", "landscape.png")


def system_with(providers_dir=None, recipes_dir=None, state_dir=None):
    """Compose the default machines over custom folders (state is shared so environments are reused)."""
    with open(os.path.join(ROOT, "assembly", "default.yaml"), encoding="utf-8") as f:
        assembly = yaml.safe_load(f)
    paths = {k: os.path.join(ROOT, v) for k, v in assembly["paths"].items()}
    if providers_dir:
        paths["providers_dir"] = providers_dir
    if recipes_dir:
        paths["recipes_dir"] = recipes_dir
    if state_dir:
        paths["state_dir"] = state_dir
    assembly["paths"] = paths
    fd, path = tempfile.mkstemp(suffix=".yaml")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        yaml.safe_dump(assembly, f)
    try:
        return compose(path)
    finally:
        os.remove(path)


def error_code(callable_):
    try:
        callable_()
    except Exception as exc:
        return getattr(exc, "error", {}).get("code")
    return None


@contextlib.contextmanager
def validation_checkout():
    with tempfile.TemporaryDirectory() as root:
        for folder in ("assembly", "modules", "runtimes", "interfaces", "spec", "recipes", "providers", "tools"):
            shutil.copytree(os.path.join(ROOT, folder), os.path.join(root, folder),
                            ignore=shutil.ignore_patterns("__pycache__"))
        for name in ("README.md", "PIONEERS.md"):
            shutil.copy(os.path.join(ROOT, name), root)
        yield root


def validate(root):
    return subprocess.run([sys.executable, "tools/validate.py"], cwd=root, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", env={**os.environ, "PYTHONUTF8": "1"})


class Pyramid(unittest.TestCase):
    def setUp(self):
        self.s = system_with()

    def test_levels_are_computed_from_nesting(self):
        level = lambda i: self.s["registry"].block(i)["level"]
        self.assertEqual(level("image.filter.blur"), 1)
        self.assertEqual(level("image.effect.vintage-print"), 2)
        self.assertEqual(level("image.social.retro-avatar"), 3)

    def test_share_card_recipe_crops_resizes_and_budgets(self):
        steps = self.s["pipeline"].compile(self.s["pipeline"].load("image.web.og-card"))
        self.assertEqual([s["block_id"] for s in steps],
                         ["image.geometry.crop", "image.geometry.resize", "image.compress.web-budget"])
        self.assertEqual([s["settings"] for s in steps],
                         [{"box": "", "aspect": 1200 / 630, "gravity": "center"},
                          {"width": 1200, "height": 630}, {"max_size_kb": 200, "strict_lossless": False}])

    def test_audio_preview_recipe_trims_normalizes_and_exports(self):
        steps = self.s["pipeline"].compile(self.s["pipeline"].load("audio.social.clip-preview"))
        self.assertEqual([s["block_id"] for s in steps],
                         ["audio.edit.trim", "audio.master.normalize", "audio.format.convert"])
        self.assertEqual((steps[0]["settings"]["end"], steps[1]["settings"]["target_lufs"],
                          steps[2]["settings"]["bitrate"]), (30, -14.0, "128k"))

    def test_short_recipe_names_after_a_pass_through(self):
        with tempfile.TemporaryDirectory() as folder:
            recipes = os.path.join(folder, "image", "photo")
            os.makedirs(recipes)
            for name, steps in (("invert", ["adjust.invert"]), ("clean", ["metadata.strip", "photo.invert"])):
                with open(os.path.join(recipes, f"{name}.yaml"), "w", encoding="utf-8") as f:
                    yaml.safe_dump({"recipe": f"image.photo.{name}", "input": "Image", "output": "Image",
                                    "steps": steps}, f)
            registry = system_with(recipes_dir=folder)["registry"]
            self.assertEqual(registry.block("image.photo.clean")["level"], 3)

    def test_short_names_follow_the_type_flowing_through(self):
        recipe = {"name": "t", "input": "Image", "output": "Data",
                  "steps": ["adjust.invert", "image.filter.blur@1", "analyze.properties"]}
        steps = self.s["pipeline"].compile(recipe)
        self.assertEqual([s["block_id"] for s in steps],
                         ["image.adjust.invert", "image.filter.blur", "image.analyze.properties"])
        self.assertEqual(steps[-1]["out_type"], "Data")

    def test_cli_search_ranks_format_conversions_first(self):
        for query, expected in (("PNG to JPG", "image.format.convert"), ("tif to webp", "image.format.convert"),
                                ("wav to mp3", "audio.format.convert"), ("pdf to png", "document.render.pages"),
                                ("mp4 to gif", "video.format.to-animation"), ("convert MP4 into WebP", "video.format.to-animation"),
                                ("SVG to PNG", "vector.render.raster"), ("MP4 to MP3", "video.audio.extract")):
            with self.subTest(query=query), contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(self.s["interface"].main(["search", query]), 0)
                self.assertIn(expected, out.getvalue().splitlines()[0])

    def test_cli_search_accepts_case_insensitive_media_types(self):
        for flag in ("--in", "--out"):
            outputs = []
            for spelling in ("Image", "image", "IMAGE"):
                with self.subTest(flag=flag, spelling=spelling), contextlib.redirect_stdout(io.StringIO()) as out:
                    self.assertEqual(self.s["interface"].main(["search", "blur", flag, spelling]), 0)
                    outputs.append(out.getvalue())
            self.assertEqual(outputs[1], outputs[0])
            self.assertEqual(outputs[2], outputs[0])
            self.assertIn("image.filter.blur", outputs[0])
            with self.subTest(flag=flag, spelling="notatype"), contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(self.s["interface"].main(["search", "blur", flag, "notatype"]), 1)
                self.assertIn("no blocks match", out.getvalue())

    def test_cli_search_reports_misspelled_filter_flags(self):
        for flag, args in (
            ("--inn", ["blur", "--inn", "Video"]),
            ("--inn", ["blur", "--inn=Video"]),
            ("--ouut", ["blur", "--ouut", "Video"]),
            ("--ouut", ["blur", "--ouut=Video"]),
            ("--inn", ["blur", "--inn"]),
            ("--ouut", ["blur", "--ouut", "--in", "Image"]),
            ("--in_put", ["blur", "--in_put=Video"]),
            ("--inn", ["image.filter.blur", "--inn", "["]),
        ):
            with self.subTest(args=args):
                out, err = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    self.assertEqual(self.s["interface"].main(["search", *args]), 1)
                self.assertEqual(out.getvalue(), "")
                self.assertIn("cli.usage", err.getvalue())
                self.assertIn(f"unknown search flag {flag}", err.getvalue())
                self.assertIn("--in Type and --out Type", err.getvalue())

        for args in (["--in", "video"], ["--out=Video"]):
            with self.subTest(args=args), contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(self.s["interface"].main(["search", "blur", *args]), 0)
                self.assertIn("video.", out.getvalue())
                self.assertNotIn("image.filter.blur", out.getvalue())

    def test_cli_inspect_tolerates_properties_without_a_kind(self):
        cli = self.s["interface"]
        with tempfile.TemporaryDirectory() as folder:
            props = os.path.join(folder, "props.json")
            with open(props, "w", encoding="utf-8") as f:
                json.dump({"width": 640, "height": 480}, f)
            with mock.patch.object(cli.pipeline, "run", return_value=[{"output": {"path": props}}]), \
                    contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(cli.main(["inspect", FIXTURE]), 0)
            self.assertIn("Image", out.getvalue().splitlines()[0])
            self.assertIn("width", out.getvalue())

    def test_cli_inspect_media_without_printing_embedded_tags(self):
        for folder, name, kind, prop in (
            ("audio", "tone.wav", "Audio", "sample_rate"),
            ("video", "clip.mp4", "Video", "width"),
            ("document", "sample.pdf", "Document", "pages"),
        ):
            path = os.path.join(ROOT, "conformance", "fixtures", folder, name)
            with self.subTest(name=name), contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(self.s["interface"].main(["inspect", path]), 0)
                self.assertIn(kind, out.getvalue().splitlines()[0])
                self.assertIn(prop, out.getvalue())
                self.assertNotIn("tags", out.getvalue())

    def test_describe_handles_a_required_input_without_file_extensions(self):
        with tempfile.TemporaryDirectory() as folder:
            os.makedirs(os.path.join(folder, "test"))
            with open(os.path.join(folder, "test", "bundle.yaml"), "w", encoding="utf-8") as f:
                f.write("recipe: test.bundle\nversion: 1.0.0\n"
                        "inputs: { bundle: HostBundle, extra: HostBundle }\n"
                        "outputs: { bundle: { type: HostBundle, from: $inputs.bundle } }\n"
                        "steps:\n  scrub: { use: media.metadata.strip, in: $inputs.extra }\n")
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(system_with(recipes_dir=folder)["interface"].main(["describe", "test.bundle"]), 0)
                self.assertIn("my-extra.bin", out.getvalue())

    def test_cli_chain_examples_compile(self):
        for block in self.s["registry"].blocks():
            with self.subTest(block=block["id"]), contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(self.s["interface"].main(["describe", block["id"]]), 0)
                example = out.getvalue().splitlines()[-1]
                recipe = self.s["pipeline"].load(block["id"])
                recipe["steps"] = yaml.safe_load(example[example.index("- "):])
                self.s["pipeline"].compile(recipe)

    def test_off_is_a_mesh_format_and_file_extension(self):
        pipeline = self.s["pipeline"]
        pipeline.compile(pipeline.load("3d.format.convert", {"format": "off"}))
        self.assertEqual(self.s["registry"].type_for_file("cube.off"), "Mesh")

    def test_a_lottie_animation_is_told_apart_from_other_json(self):
        registry = self.s["registry"]
        fixtures = os.path.join(ROOT, "conformance", "fixtures")
        sample = os.path.join(fixtures, "animation", "sample.json")
        self.assertEqual(registry.type_for_file(sample), "Data")
        self.assertEqual(registry.type_for_file(sample, "Animation"), "Animation")
        self.assertEqual(self.s["pipeline"].plan("animation.render.video", [sample])["input"], "Animation")
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "answers.JSON")
            with open(path, "w", encoding="utf-8") as f:
                f.write('{"layers":"one","fr":"France","ip":"London","op":"X"}')
            self.assertEqual(registry.type_for_file(path, "Data"), "Data")
            self.assertEqual(registry.type_for_file(path), "Data")
            self.assertEqual(registry.type_for_file(path, "Animation"), "Animation")
        self.assertEqual(registry.type_for_file(os.path.join(fixtures, "data", "sample.json")), "Data")
        self.assertEqual(registry.type_for_file("a-result-to-be-written.json"), "Data")
        self.assertEqual(registry.type_for_file("hero.lottie"), "Animation")
        with tempfile.TemporaryDirectory() as tmp:
            for text in ("", "[1, 2]", "{broken", "[" * 2000 + "]" * 2000):
                path = os.path.join(tmp, "odd.json")
                with open(path, "w", encoding="utf-8") as f:
                    f.write(text)
                self.assertEqual(registry.type_for_file(path, "Animation"), "Data")

    def test_nested_recipes_flatten_into_one_plan(self):
        steps = self.s["pipeline"].compile(self.s["pipeline"].load(os.path.join(ROOT, "recipes/image/social/retro-avatar.yaml")))
        self.assertEqual(len(steps), 6)
        self.assertEqual([s["depth"] for s in steps], [0, 0, 1, 1, 1, 0])


class Graphs(unittest.TestCase):
    """Recipes whose steps are a map: one file in, several out."""
    CLIP = os.path.join(ROOT, "conformance", "fixtures", "video", "clip.mp4")
    SRT = os.path.join(ROOT, "conformance", "fixtures", "subtitle", "sample.srt")

    def setUp(self):
        self.s = system_with()

    def graph(self, steps, outputs=None):
        return {"name": "t", "inputs": {"photo": "Image"}, "steps": steps,
                "outputs": outputs or {"result": {"type": "Image", "from": "$" + list(steps)[-1]}}}

    def code(self, steps, outputs=None):
        return error_code(lambda: self.s["pipeline"].compile(self.graph(steps, outputs)))

    def test_branches_share_steps_and_every_output_is_returned(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "two.yaml")
            with open(path, "w", encoding="utf-8") as f:
                yaml.safe_dump({"recipe": "image.t.two", "inputs": {"photo": "Image"},
                                "outputs": {"soft": {"type": "Image", "from": "$soft"}, "facts": {"type": "Data", "from": "$facts.properties"}},
                                "steps": {"dark": {"use": "image.adjust.invert", "in": "$inputs.photo"},
                                          "soft": {"use": "image.filter.blur", "in": {"image": "$dark.image"}, "with": {"radius": 3}},
                                          "facts": {"use": "image.analyze.properties", "in": "$dark"}}}, f, sort_keys=False)
            pipeline = self.s["pipeline"]
            result = pipeline.run(path, [FIXTURE])[0]
            self.assertEqual({k: v["type"] for k, v in result["outputs"].items()}, {"soft": "Image", "facts": "Data"})
            self.assertEqual(result["output"], result["outputs"]["soft"])
            self.assertEqual(len(result["steps"]), 3)
            plan = pipeline.plan(path, [FIXTURE])
            self.assertEqual((plan["output"], plan["outputs"]), ("Image", {"soft": "Image", "facts": "Data"}))
            self.assertTrue(all(s["cached"] for s in plan["steps"]))
            out = os.path.join(folder, "out")
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertEqual(self.s["interface"].main(["run", path, FIXTURE, "-o", out]), 0)
                self.assertEqual(self.s["interface"].main(["run", path, FIXTURE, "-o", os.path.join(folder, "one.png")]), 1)
            self.assertEqual(sorted(os.listdir(out)), ["landscape.facts.json", "landscape.soft.png"])
            self.assertIn("output.needs-folder", err.getvalue())

    def test_subtitle_generation_transcribes_and_attaches_a_track(self):
        pipeline = self.s["pipeline"]
        plan = pipeline.plan("video.subtitle.generate", [self.CLIP])
        self.assertEqual(plan["input"], "Video")
        self.assertEqual(plan["outputs"], {"video": "Video", "subtitles": "Subtitle"})
        steps = pipeline.compile(pipeline.load("video.subtitle.generate"))
        self.assertEqual([s["block_id"] for s in steps],
                         ["video.audio.extract", "audio.transcribe.subtitles",
                          "video.subtitle.convert", "video.subtitle.add-track"])
        self.assertFalse(steps[1]["settings"]["words"])
        self.assertEqual(steps[2]["settings"]["format"], "srt")
        self.assertEqual(steps[3]["wires"], {"video": ("input",), "subtitle": ("step", 1, "subtitle")})

    def test_a_named_recipe_keeps_all_its_outputs_and_nests(self):
        kit = self.s["registry"].block("video.social.post-kit")
        self.assertEqual(list(kit["outputs"]), ["reel", "square", "captions", "cover", "check"])
        self.assertEqual(self.s["registry"].block("audio.social.post-kit")["level"], 3)
        plan = self.s["pipeline"].plan("video.social.post-kit", [self.CLIP])
        self.assertEqual(list(plan["outputs"]), list(kit["outputs"]))
        steps = self.s["pipeline"].compile({"name": "t", "inputs": {"clip": "Video"},
                                            "outputs": {"cover": {"type": "Image", "from": "$kit.cover"}},
                                            "steps": {"kit": {"use": "video.social.post-kit", "in": "$inputs.clip"}}})
        self.assertEqual(len(steps), len(plan["steps"]))

    def test_mistakes_in_a_graph_teach(self):
        blur = {"use": "image.filter.blur", "in": "$inputs.photo"}
        self.assertEqual(self.code({"a": {**blur, "in": "$b"}, "b": blur}), "wire.unknown")       # only steps above
        self.assertEqual(self.code({"a": blur, "b": {**blur, "in": "$a.sound"}}), "wire.unknown")
        self.assertEqual(self.code({"a": {**blur, "in": {"picture": "$inputs.photo"}}}), "wire.unknown-port")
        self.assertEqual(self.code({"a": {"use": "image.analyze.properties", "in": "$inputs.photo"}, "b": {**blur, "in": "$a"}}),
                         "wire.type-mismatch")
        self.assertEqual(self.code({"a": {**blur, "wiht": {}}}), "recipe.invalid")
        self.assertEqual(self.code({"a": blur}, {"x": {"type": "Video", "from": "$a"}}), "recipe.output-mismatch")

    def test_an_extra_input_can_be_a_file(self):
        pipeline = self.s["pipeline"]
        self.assertEqual(error_code(lambda: pipeline.compile(pipeline.load("video.audio.replace"))), "wire.missing")
        self.assertEqual(error_code(lambda: pipeline.plan("video.subtitle.burn-in", [self.CLIP], {"subtitle": "nope.srt"})),
                         "input.not-found")
        self.assertEqual(error_code(lambda: pipeline.plan("video.subtitle.burn-in", [self.CLIP], {"subtitle": FIXTURE})),
                         "wire.type-mismatch")
        self.assertFalse(error_code(lambda: pipeline.plan("video.subtitle.burn-in", [self.CLIP], {"subtitle": self.SRT})))


class Errors(unittest.TestCase):
    def setUp(self):
        self.s = system_with()

    def compile(self, steps, output="Image"):
        return lambda: self.s["pipeline"].compile({"name": "t", "input": "Image", "output": output, "steps": steps})

    def test_cli_inspect_names_a_missing_file_or_folder(self):
        with tempfile.TemporaryDirectory() as folder:
            cases = [(os.path.join(folder, "missing.xyz"), "no file at"), (folder, "is a folder")]
            for path, message in cases:
                with self.subTest(path=path), contextlib.redirect_stderr(io.StringIO()) as err:
                    self.assertEqual(self.s["interface"].main(["inspect", path]), 1)
                    self.assertIn("input.not-found", err.getvalue())
                    self.assertIn(message, err.getvalue())

    def test_direct_target_honors_major_version(self):
        plan = self.s["pipeline"].plan
        self.assertEqual(error_code(lambda: plan("image.filter.blur@2", [FIXTURE])), "block.version")

    def test_recipe_rejects_duplicate_keys(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "duplicate.yaml")
            cases = [
                ("steps: [adjust.invert]\nsteps: [geometry.rotate]", "steps", 3),
                ("steps: [{geometry.rotate: {degrees: 45, degrees: 180}}]", "degrees", 2),
                ("steps: [{geometry.rotate: {<<: {degrees: 45, degrees: 180}}}]", "degrees", 2),
                ("&field steps: [adjust.invert]\n*field : []", "steps", 3),
            ]
            for body, key, line in cases:
                with self.subTest(body=body):
                    with open(path, "w", encoding="utf-8") as f:
                        f.write("input: Image\n" + body)
                    with self.assertRaises(RuntimeError) as caught:
                        self.s["pipeline"].plan(path, [FIXTURE])
                    error = caught.exception.error
                    self.assertEqual(error["code"], "recipe.invalid")
                    self.assertIn(f"duplicate key {key!r} on line {line}", error["message"])

    def test_cli_help_shows_extra_inputs_and_multi_output_examples(self):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(self.s["interface"].main(["--help"]), 0)
        text = out.getvalue()
        self.assertIn("--port file.srt", text)
        self.assertIn("video.subtitle.generate clip.mp4 -o out/", text)

    def test_cli_add_without_a_tool_is_a_usage_error(self):
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(self.s["interface"].main(["add"]), 1)
        self.assertIn("cli.usage", err.getvalue())

    def test_recipe_allows_merge_overrides_and_repeated_steps(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "overrides.yaml")
            with open(path, "w", encoding="utf-8") as f:
                f.write("input: Image\nsteps:\n"
                        "  - geometry.rotate: {<<: &preset {<<: {degrees: 45}, degrees: 180}}\n"
                        "  - geometry.rotate: *preset\n")
            steps = self.s["pipeline"].plan(path, [FIXTURE])["steps"]
            self.assertEqual([step["settings"]["degrees"] for step in steps], [180, 180])

    def test_empty_chain_with_all_outputs_reports_no_outputs(self):
        recipe = {"name": "empty", "input": "Image", "output": "Image", "steps": [], "all_outputs": True}
        self.assertEqual(self.s["pipeline"].compile(recipe), [])

    def test_bad_recipes_report_structured_errors(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "bad.yaml")
            for content in ("[", "", "input: Image", "input: Image\nsteps: !!map foo", "input: Image\nsteps: [42]",
                            "input: Image\nsteps: [{adjust.invert: 3}]"):
                with open(path, "w", encoding="utf-8") as f:
                    f.write(content)
                self.assertEqual(error_code(lambda: self.s["pipeline"].plan(path, [FIXTURE])), "recipe.invalid", content)

    def test_output_requires_a_path_before_another_flag(self):
        cli = self.s["interface"]
        with mock.patch.object(cli.pipeline, "run", return_value=[]) as run:
            for flag in ("-o", "--output"):
                for value in ("--explain", "-o", "--output", "-h", ""):
                    with self.subTest(flag=flag, value=value), contextlib.redirect_stderr(io.StringIO()) as err:
                        self.assertEqual(cli.main(["run", "image.adjust.invert", FIXTURE, flag, value]), 1)
                        self.assertIn("cli.usage", err.getvalue())
            run.assert_not_called()

    def test_cli_setting_does_not_take_the_next_flag_as_its_value(self):
        cli = self.s["interface"]
        for flag in ("--explain", "-o", "--output", "--white", "--in", "--out", "--unknown"):
            with self.subTest(flag=flag), contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertEqual(cli.main(["plan", "image.adjust.tint", FIXTURE, "--black", flag]), 1)
                self.assertIn("--black needs a value", err.getvalue())
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cli.main(["plan", "image.adjust.tint", FIXTURE, "--black=--white"]), 0)
            self.assertIn("black=--white", out.getvalue())

    def test_cli_accepts_explicit_paths_to_flag_like_filenames(self):
        with tempfile.TemporaryDirectory() as folder, contextlib.chdir(folder), contextlib.redirect_stdout(io.StringIO()):
            with open("copy.yaml", "w", encoding="utf-8") as f:
                f.write("input: Image\nsteps: []\n")
            cli = self.s["interface"]
            self.assertEqual(cli.main(["run", "copy.yaml", FIXTURE, "-o", "./--explain"]), 0)
            with open("--explain", "rb") as dest, open(FIXTURE, "rb") as source:
                self.assertEqual(dest.read(), source.read())

    def test_cli_handles_missing_values_and_literal_strings(self):
        cli = self.s["interface"]
        with contextlib.redirect_stderr(io.StringIO()) as err, contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cli.main(["search", "--in"]), 1)
            self.assertIn("cli.usage", err.getvalue())
            self.assertEqual(cli.main(["plan", "image.adjust.tint", FIXTURE, "--black", "#223344"]), 0)
            self.assertIn("black=#223344", out.getvalue())

    def test_cli_accepts_equals_between_a_flag_and_its_value(self):
        cli = self.s["interface"]
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cli.main(["plan", "image.geometry.scale", "--factor=3", FIXTURE]), 0)
            self.assertIn("factor=3", out.getvalue())

    def test_wrong_type_is_a_wire_error(self):
        self.assertEqual(error_code(self.compile(["analyze.properties", "filter.blur"])), "wire.type-mismatch")

    def test_unknown_setting(self):
        self.assertEqual(error_code(self.compile([{"filter.blur": {"strength": 2}}])), "setting.unknown")

    def test_setting_out_of_range(self):
        self.assertEqual(error_code(self.compile([{"geometry.scale": {"factor": 99}}])), "setting.invalid")
        self.assertEqual(error_code(self.compile([{"filter.blur": {"radius": float("nan")}}])), "setting.invalid")

    def test_cli_preserves_auto_named_files_across_runs(self):
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(io.StringIO()) as out:
            cli = self.s["interface"]
            source = os.path.join(folder, "photo.png")
            shutil.copyfile(FIXTURE, source)
            first = os.path.join(folder, "photo.invert.png")
            with open(first, "wb") as f:
                f.write(b"previous work")
            for n in (2, 3):
                self.assertEqual(cli.main(["run", "image.adjust.invert", source]), 0)
                saved = os.path.join(folder, f"photo.invert.{n}.png")
                self.assertTrue(os.path.isfile(saved))
                self.assertIn(saved, out.getvalue())
            with open(first, "rb") as f:
                self.assertEqual(f.read(), b"previous work")

    def test_cli_explicit_output_still_replaces_the_named_file(self):
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(io.StringIO()):
            dest = os.path.join(folder, "custom.png")
            with open(dest, "wb") as f:
                f.write(b"old")
            cli = self.s["interface"]
            self.assertEqual(cli.main(["run", "image.adjust.invert", FIXTURE, "-o", dest]), 0)
            with open(dest, "rb") as f:
                self.assertEqual(f.read(4), b"\x89PNG")
            self.assertEqual(os.listdir(folder), ["custom.png"])

    def test_cli_explicit_output_creates_missing_parent_folders(self):
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(io.StringIO()):
            dest = os.path.join(folder, "new", "nested", "custom.png")
            cli = self.s["interface"]
            self.assertEqual(cli.main(["run", "image.adjust.invert", FIXTURE, "-o", dest]), 0)
            with open(dest, "rb") as f:
                self.assertEqual(f.read(4), b"\x89PNG")

    def test_cli_failed_explicit_output_preserves_existing_file(self):
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            dest = os.path.join(folder, "custom.png")
            with open(dest, "wb") as f:
                f.write(b"previous export")
            cli = self.s["interface"]

            def partial_copy(src, dst, *args, **kwargs):
                with open(dst, "wb") as f:
                    f.write(b"partial")
                raise OSError(27, "File too large", src, dst)

            with mock.patch("shutil.copyfile", side_effect=partial_copy):
                self.assertEqual(cli.main(["run", "image.adjust.invert", FIXTURE, "-o", dest]), 1)
            self.assertIn("output.write-failed", err.getvalue())
            with open(dest, "rb") as f:
                self.assertEqual(f.read(), b"previous export")
            self.assertEqual(os.listdir(folder), ["custom.png"])

    @unittest.skipUnless(hasattr(os, "symlink"), "symlinks not supported")
    def test_cli_explicit_output_symlink_preserves_link_and_updates_target(self):
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            target = os.path.join(folder, "target.png")
            link = os.path.join(folder, "out.png")
            with open(target, "wb") as f:
                f.write(b"old")
            try:
                os.symlink("target.png", link)
            except OSError as exc:
                self.skipTest(f"symlink creation unavailable: {exc}")

            cli = self.s["interface"]
            self.assertEqual(cli.main(["run", "image.adjust.invert", FIXTURE, "-o", link]), 0)
            self.assertTrue(os.path.islink(link))
            self.assertEqual(os.readlink(link), "target.png")
            with open(target, "rb") as f:
                updated = f.read()
            self.assertEqual(updated[:4], b"\x89PNG")

            def partial_copy(src, dst, *args, **kwargs):
                with open(dst, "wb") as f:
                    f.write(b"partial")
                raise OSError(27, "File too large", src, dst)

            with mock.patch("shutil.copyfile", side_effect=partial_copy):
                self.assertEqual(cli.main(["run", "image.adjust.invert", FIXTURE, "-o", link]), 1)
            self.assertIn("output.write-failed", err.getvalue())
            self.assertTrue(os.path.islink(link))
            with open(target, "rb") as f:
                self.assertEqual(f.read(), updated)

            dangling = os.path.join(folder, "dangling.png")
            os.symlink("created.png", dangling)
            self.assertEqual(cli.main(["run", "image.adjust.invert", FIXTURE, "-o", dangling]), 0)
            self.assertTrue(os.path.islink(dangling))
            with open(os.path.join(folder, "created.png"), "rb") as f:
                self.assertEqual(f.read(4), b"\x89PNG")

            loop_a = os.path.join(folder, "loop_a.png")
            loop_b = os.path.join(folder, "loop_b.png")
            os.symlink("loop_b.png", loop_a)
            os.symlink("loop_a.png", loop_b)
            self.assertEqual(cli.main(["run", "image.adjust.invert", FIXTURE, "-o", loop_a]), 1)
            self.assertTrue(os.path.islink(loop_a))

    def test_cli_batch_preserves_duplicate_names(self):
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(io.StringIO()):
            cli = self.s["interface"]
            self.assertEqual(cli.main(["run", "image.adjust.invert", FIXTURE, FIXTURE, "-o", folder]), 0)
            self.assertEqual(len(os.listdir(folder)), 2)

    def test_cli_expands_wildcards_on_windows(self):
        with tempfile.TemporaryDirectory() as root:
            folder = os.path.join(root, "shots [1]")
            os.mkdir(folder)
            paths = [os.path.join(folder, name) for name in ("a.png", "b.png")]
            for path in paths:
                shutil.copy(FIXTURE, path)
            pattern, missing = os.path.join(folder, "*.png"), os.path.join(folder, "*.jpg")
            with mock.patch("sys.platform", "win32"):
                _, files = self.s["interface"]._target(["image.adjust.invert", pattern, missing])
            self.assertEqual(files, paths + [missing])

    def test_recipe_output_must_match_its_promise(self):
        self.assertEqual(error_code(self.compile(["analyze.properties"], output="Image")), "recipe.output-mismatch")

    def test_cycles_are_rejected(self):
        folder = tempfile.mkdtemp()
        try:
            os.makedirs(os.path.join(folder, "image", "loop"))
            for me, other in (("a", "b"), ("b", "a")):
                with open(os.path.join(folder, "image", "loop", f"{me}.yaml"), "w", encoding="utf-8") as f:
                    yaml.safe_dump({"recipe": f"image.loop.{me}", "input": "Image", "output": "Image",
                                    "steps": [f"loop.{other}"]}, f)
            s = system_with(recipes_dir=folder)
            self.assertEqual(error_code(lambda: s["pipeline"].compile(s["pipeline"].load("image.loop.a"))), "recipe.cycle")
        finally:
            shutil.rmtree(folder)


class Decoupling(unittest.TestCase):
    def test_deleting_a_provider_removes_only_its_ability(self):
        empty = tempfile.mkdtemp()
        try:
            everything = len(system_with()["registry"].search())
            s = system_with(providers_dir=empty)            # as if every tool was deleted
            self.assertEqual(len(s["registry"].search()), everything)  # every block is still known and searchable
            code = error_code(lambda: s["pipeline"].run("image.adjust.invert", [FIXTURE]))
            self.assertEqual(code, "router.no-implementation")
        finally:
            shutil.rmtree(empty)

    def test_choosing_an_implementation_does_not_reorder_registrations(self):
        impls = [{"kind": "recipe", "status": "experimental"},
                 {"kind": "provider", "machine": "pillow", "status": "stable"}]
        chosen = system_with()["router"].choose({"id": "test.block", "implementations": impls})
        self.assertEqual(chosen[0]["kind"], "provider")
        self.assertEqual([i["kind"] for i in impls], ["recipe", "provider"])

    def test_the_dependency_checker_catches_coupling(self):
        with validation_checkout() as root:
            violation = os.path.join(root, "modules", "router-simple", "src", "_violation.py")
            with open(violation, "w", encoding="utf-8") as f:
                f.write("import store_cas_fs\n")
            result = validate(root)
        self.assertEqual(result.returncode, 1)
        self.assertIn("imports 'store_cas_fs'", result.stdout)


class Coverage(unittest.TestCase):
    """The goal is coverage of utilities: one implementation each, tools never visible."""

    def test_every_utility_has_exactly_one_implementation(self):
        for block in system_with()["registry"].blocks():
            self.assertEqual(len(block["implementations"]), 1, block["id"])

    def test_a_second_tool_for_a_covered_utility_is_rejected(self):
        folder = tempfile.mkdtemp()
        try:
            for name in ("pillow", "pillow-copy"):
                shutil.copytree(os.path.join(ROOT, "providers", "pillow"), os.path.join(folder, name))
            manifest = os.path.join(folder, "pillow-copy", "machine.yaml")
            with open(manifest, encoding="utf-8") as f:
                text = f.read().replace("machine: pillow", "machine: pillow-copy")
            with open(manifest, "w", encoding="utf-8") as f:
                f.write(text)
            problems = system_with(providers_dir=folder)["registry"].problems
            self.assertTrue(any("already covered" in p for p in problems), problems)
        finally:
            shutil.rmtree(folder)

    def test_a_broken_recipe_file_is_reported_and_skipped(self):
        broken = ["", "input: [", "recipe: my.broken\nsteps: []",
                  "recipe: my.broken\ninput: Image\noutput: Image\nsteps: [5]"]
        for text in broken:
            with tempfile.TemporaryDirectory() as folder:
                os.makedirs(os.path.join(folder, "my"))
                with open(os.path.join(folder, "my", "broken.yaml"), "w", encoding="utf-8") as f:
                    f.write(text)
                registry = system_with(recipes_dir=folder)["registry"]
            self.assertIsNone(registry.block("my.broken"), text)
            self.assertTrue(any("broken.yaml" in p for p in registry.problems), registry.problems)


class Credit(unittest.TestCase):
    def test_adding_a_tool_without_credit_fails_validation(self):
        with validation_checkout() as root:
            folder = os.path.join(root, "providers", "zz-uncredited")
            shutil.copytree(os.path.join(root, "providers", "vtracer"), folder)
            manifest = os.path.join(folder, "machine.yaml")
            with open(manifest, encoding="utf-8") as f:
                text = f.read().replace("machine: vtracer", "machine: zz-uncredited") \
                    .replace("visioncortex/vtracer", "someone-new/their-tool").replace("- image.vectorize.trace@1", "")
            with open(manifest, "w", encoding="utf-8") as f:
                f.write(text)
            result = validate(root)
        self.assertEqual(result.returncode, 1)
        self.assertIn("isn't credited yet", result.stdout)


class PortTypes(unittest.TestCase):
    def test_a_misspelled_port_type_fails_validation(self):
        with validation_checkout() as root:
            path = os.path.join(root, "spec", "capabilities", "image", "composite", "border.yaml")
            with open(path, encoding="utf-8") as f:
                text = f.read()
            with open(path, "w", encoding="utf-8") as f:
                f.write(text.replace("type: Image", "type: Imge", 1))
            result = validate(root)
        self.assertEqual(result.returncode, 1)
        self.assertIn("input image has unknown type 'Imge'", result.stdout)


class UnreadableFiles(unittest.TestCase):
    def test_validate_names_the_broken_file_instead_of_crashing(self):
        contract = os.path.join("spec", "capabilities", "image", "adjust", "invert.yaml")
        manifest = os.path.join("providers", "pillow", "machine.yaml")
        types = os.path.join("spec", "media-types", "types.yaml")
        with validation_checkout() as root:
            for name, text, message in ((contract, b"", "missing capability"),
                                        (contract, b"a: [1\n", "not valid YAML"),
                                        (manifest, b"kind: provider\n", "missing machine"),
                                        (manifest, b"machine:\n", "missing machine"),
                                        (types, b"types: \x00", "not valid YAML"),
                                        (types, b"types: \xff", "cannot read file"),
                                        (types, b"types: [Image]", "types must map")):
                with self.subTest(name=name, content=text):
                    path = os.path.join(root, name)
                    with open(path, "rb") as f:
                        original = f.read()
                    with open(path, "wb") as f:
                        f.write(text)
                    result = validate(root)
                    with open(path, "wb") as f:
                        f.write(original)
                    self.assertEqual((result.returncode, result.stderr), (1, ""))
                    self.assertIn(f"{os.path.normpath(name)}: {message}", result.stdout)


class Defaults(unittest.TestCase):
    def test_validate_rejects_a_default_outside_the_settings_own_rules(self):
        with validation_checkout() as root:
            path = os.path.join(root, "spec", "capabilities", "image", "adjust", "apply-lut.yaml")
            with open(path, encoding="utf-8") as f:
                contract = yaml.safe_load(f)
            for name, value in (("strength", 5.0), ("preset", "sepia"), ("lut_path", 1)):
                contract["settings"][name]["default"] = value
            with open(path, "w", encoding="utf-8") as f:
                yaml.safe_dump(contract, f)
            result = validate(root)
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            for name in ("strength", "preset", "lut_path"):
                self.assertIn(f"of {name} breaks", result.stdout)

class DuplicateKeys(unittest.TestCase):
    def test_validate_rejects_a_key_written_twice(self):
        with validation_checkout() as root:
            for parts in (("spec", "capabilities", "image", "adjust", "apply-lut.yaml"),
                          ("spec", "media-types", "types.yaml"), ("providers", "vtracer", "machine.yaml")):
                with open(os.path.join(root, *parts), "a", encoding="utf-8") as f:
                    f.write("\nextra: 1\nextra: 2\n")
            result = validate(root)
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertEqual(result.stdout.count("duplicate key 'extra'"), 3, result.stdout)


class Cache(unittest.TestCase):
    def test_failed_write_preserves_cached_results(self):
        with tempfile.TemporaryDirectory() as folder:
            store = system_with(state_dir=folder)["store"]
            outputs = {"image": store.put(FIXTURE, "Image")}
            store.cache_put("test", outputs)
            with self.assertRaises(TypeError):
                store.cache_put("test", {"image": object()})
            self.assertEqual(store.cache_get("test"), outputs)

    def test_cache_entry_outside_the_store_is_ignored(self):
        with tempfile.TemporaryDirectory() as folder:
            store = system_with(state_dir=folder)["store"]
            outsider = os.path.join(folder, "outside.png")
            with open(outsider, "wb") as f:
                f.write(b"external")
            store.cache_put("test", {"image": {"path": outsider, "hash": "sha256:fake",
                                               "format": "png", "type": "Image"}})
            self.assertIsNone(store.cache_get("test"))

    def test_crashed_provider_session_is_closed_and_removed(self):
        with tempfile.TemporaryDirectory() as folder:
            s = system_with(state_dir=folder)
            closed = []

            class Session:
                def call(self, method, params):
                    exc = RuntimeError("gone")
                    exc.error = {"code": "runtime.crashed", "message": "gone"}
                    raise exc

                def close(self):
                    closed.append(True)

            with mock.patch.object(s["runtime"], "session", return_value=Session()):
                self.assertEqual(error_code(lambda: s["pipeline"].run("image.adjust.invert", [FIXTURE])), "runtime.crashed")
            self.assertEqual(closed, [True])
            self.assertEqual(s["executor"].sessions, {})

    def test_executor_rejects_missing_or_misplaced_outputs_before_caching(self):
        with tempfile.TemporaryDirectory() as folder:
            s = system_with(state_dir=folder)
            run = s["pipeline"].run
            with mock.patch.object(s["runtime"], "session") as session:
                for outputs in ({}, {"image": {"path": FIXTURE}}):
                    session.return_value.call.return_value = {"outputs": outputs}
                    self.assertEqual(error_code(lambda: run("image.adjust.invert", [FIXTURE])), "step.failed")
                    self.assertFalse(s["pipeline"].plan("image.adjust.invert", [FIXTURE])["steps"][0]["cached"])

    def test_second_run_is_cached(self):
        with tempfile.TemporaryDirectory() as folder:
            s = system_with(state_dir=folder)
            first = s["pipeline"].run("image.filter.blur", [FIXTURE])[0]["steps"][0]
            second = s["pipeline"].run("image.filter.blur", [FIXTURE])[0]["steps"][0]
            other = os.path.join(folder, "other.png")
            with open(other, "wb") as f:
                f.write(b"uncached")
            plan = s["pipeline"].plan("image.filter.blur", [FIXTURE, other])
            self.assertFalse(plan["steps"][0]["cached"])
        self.assertFalse(first["cached"])
        self.assertTrue(second["cached"])
        self.assertEqual(first["output"]["hash"], second["output"]["hash"])

    def test_any_media_type_chains_and_preserves_downstream_type(self):
        s = system_with()
        recipe = {"name": "clean-and-blur", "input": "Image", "output": "Image",
                  "steps": ["media.metadata.strip", "filter.blur"]}
        steps = s["pipeline"].compile(recipe)
        self.assertEqual([st["block_id"] for st in steps], ["media.metadata.strip", "image.filter.blur"])
        self.assertEqual(steps[0]["in_type"], "Any")
        self.assertEqual(steps[1]["out_type"], "Image")

        # Any-typed pass-through tools must not be suggested as cross-type converters.
        converters = [b["id"] for b in s["registry"].search(input_type="Audio", output_type="Image")]
        self.assertNotIn("media.metadata.strip", converters)
        self.assertIn("media.metadata.strip", [b["id"] for b in s["registry"].search("", "Audio", "Audio")])
        self.assertIn("media.hash.checksum", [b["id"] for b in s["registry"].search("", "Audio", "Data")])

        audio = os.path.join(ROOT, "conformance", "fixtures", "audio", "tone.wav")
        for files, kind in (([FIXTURE], "Image"), ([audio, FIXTURE], "Any")):
            plan = s["pipeline"].plan("media.metadata.strip", files)
            self.assertEqual((plan["input"], plan["output"]), (kind, kind))
            step = plan["steps"][0]
            self.assertEqual((step["in_type"], step["out_type"]), (kind, kind))

    def test_signing_credentials_stay_out_of_the_store(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "private.pem")
            with open(path, "w", encoding="utf-8") as f:
                f.write("private key")
            s = system_with(state_dir=folder)
            with mock.patch.object(s["store"], "put", wraps=s["store"].put) as put:
                s["pipeline"].plan("media.provenance.sign", [FIXTURE], {"key_path": path, "cert_path": path})
                put.assert_called_once_with(FIXTURE, "Image")

    def test_pdf_bookmarks_follow_names_per_input_and_in_cache(self):
        pdf = os.path.join(ROOT, "conformance", "fixtures", "document", "sample.pdf")
        calls = []

        def merge(method, params):
            calls.append(params["settings"])
            output = shutil.copy(params["inputs"]["document"]["path"], os.path.join(params["output_dir"], "merged.pdf"))
            return {"outputs": {"document": {"path": output, "format": "pdf"}}}

        with tempfile.TemporaryDirectory() as folder:
            a, b, c = [shutil.copy(pdf, os.path.join(folder, name)) for name in ("Café au lait.pdf", "Q1, Q2.pdf", "Final.pdf")]
            s = system_with(state_dir=folder)
            target, options = "document.pdf.merge", {"extra_pdfs": b}
            plan, run = s["pipeline"].plan, s["pipeline"].run
            with mock.patch.object(s["runtime"], "session") as session:
                session.return_value.call.side_effect = merge
                results = run(target, [a, c], options)
                self.assertEqual([x["_bookmark_titles"] for x in calls], [["Café au lait", "Q1, Q2"], ["Final", "Q1, Q2"]])
                self.assertNotIn("_bookmark_titles", results[0]["steps"][0]["settings"])
                self.assertTrue(plan(target, [a, c], options)["steps"][0]["cached"])
                self.assertFalse(plan(target, [b], options)["steps"][0]["cached"])
                self.assertFalse(plan(target, [a], {"extra_pdfs": c})["steps"][0]["cached"])
                run(target, [a], {"extra_pdfs": b, "bookmarks": False})
                self.assertNotIn("_bookmark_titles", calls[-1])
                self.assertTrue(plan(target, [c], {"extra_pdfs": a, "bookmarks": False})["steps"][0]["cached"])

    def test_pdf_signature_verification_rechecks_trust_on_every_run(self):
        pdf = os.path.join(ROOT, "conformance", "fixtures", "document", "sample.pdf")

        def verify(method, params):
            path = os.path.join(params["output_dir"], "report.json")
            with open(path, "w", encoding="utf-8") as f:
                f.write("{}")
            return {"outputs": {"report": {"path": path, "format": "json"}}}

        with tempfile.TemporaryDirectory() as folder:
            s = system_with(state_dir=folder)
            with mock.patch.object(s["runtime"], "session") as session:
                session.return_value.call.side_effect = verify
                for _ in range(2):
                    result = s["pipeline"].run("document.sign.verify", [pdf])[0]
                    self.assertFalse(result["steps"][0]["cached"])
                self.assertEqual(session.return_value.call.call_count, 2)

    def test_editing_a_provider_changes_the_cache_key_without_a_restart(self):
        s = system_with()
        step = s["pipeline"].compile(s["pipeline"].load("image.adjust.invert"))[0]
        inputs = {"image": {"hash": "sha256:x"}}
        with tempfile.TemporaryDirectory() as folder:
            step["impl"] = {**step["impl"], "dir": folder}
            before = s["executor"].cache_key(step, inputs)
            with open(os.path.join(folder, "adapter.py"), "w", encoding="utf-8") as f:
                f.write("# edited")
            self.assertNotEqual(before, s["executor"].cache_key(step, inputs))

    def test_upgrading_a_provider_changes_the_cache_key(self):
        s = system_with()
        step = s["pipeline"].compile(s["pipeline"].load("image.adjust.invert"))[0]
        inputs = {"image": {"hash": "sha256:x"}}
        before = s["executor"].cache_key(step, inputs)
        self.assertNotEqual(before, s["executor"].cache_key(step, {"image": {"hash": "sha256:x", "format": "png"}}))
        step["impl"] = {**step["impl"], "upstream_version": "99.0.0"}
        self.assertNotEqual(before, s["executor"].cache_key(step, inputs))


if __name__ == "__main__":
    unittest.main()
