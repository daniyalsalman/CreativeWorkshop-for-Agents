"""Tests for the MCP interface: protocol behaviour, the five tools, and a real stdio session.

    .venv/bin/python -m unittest discover -s tests -v
"""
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
import compose as compose_mod  # noqa: E402
from compose import compose  # noqa: E402

ASSEMBLY = os.path.join(ROOT, "assembly", "mcp.yaml")
FIXTURE = os.path.join(ROOT, "conformance", "fixtures", "image", "landscape.png")


def request(ident, method, params=None):
    return {"jsonrpc": "2.0", "id": ident, "method": method, **({"params": params} if params is not None else {})}


class Protocol(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mcp = compose(ASSEMBLY)["interface"]

    def test_argument_checker_accepts_numbers_and_rejects_booleans(self):
        mod = compose_mod._load(os.path.join(ROOT, "interfaces", "interface-mcp"),
                                {"machine": "interface-mcp", "entry": "src/machine.py"})
        schema = mod._obj({"ratio": {"type": "number", "minimum": 0, "maximum": 10}})
        mod._check({"ratio": 2.5}, schema)
        mod._check({"ratio": 2}, mod._obj({"ratio": {"type": "integer", "minimum": 0}}))
        for bad in (True, -1, 11, "2.5"):
            with self.subTest(bad=bad), self.assertRaises(mod.ToolError):
                mod._check({"ratio": bad}, schema)

    def test_registration_does_not_wait_for_the_catalog(self):
        catalog = os.path.join(ROOT, "spec", "media-types", "types.yaml")
        with mock.patch.dict(os.environ, CW_DEFER_CATALOG="1"), mock.patch("builtins.open", wraps=open) as opened:
            def reads():
                return sum(call.args[:1] == (catalog,) for call in opened.call_args_list)

            server = compose(ASSEMBLY)["interface"]
            self.assertIn("result", server.handle(request(1, "initialize")))
            self.assertEqual(len(server.handle(request(2, "tools/list"))["result"]["tools"]), 5)
            self.assertEqual(reads(), 0)
            for ident in (3, 4):
                reply = server.handle(request(ident, "tools/call", {"name": "search", "arguments": {"query": "blur"}}))
                self.assertIn("image.filter.blur", str(reply["result"]["structuredContent"]))
                self.assertEqual(reads(), 1)

    def test_handshake_negotiates_version_and_declares_tools(self):
        reply = self.mcp.handle(request(1, "initialize", {"protocolVersion": "2025-03-26"}))["result"]
        self.assertEqual(reply["protocolVersion"], "2025-03-26")
        self.assertIn("tools", reply["capabilities"])
        newer = self.mcp.handle(request(2, "initialize", {"protocolVersion": "2099-01-01"}))["result"]
        self.assertEqual(newer["protocolVersion"], "2025-06-18")

    def test_notifications_get_no_reply(self):
        self.assertIsNone(self.mcp.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}))

    def test_exactly_the_five_verbs_are_tools(self):
        tools = self.mcp.handle(request(1, "tools/list"))["result"]["tools"]
        self.assertEqual([t["name"] for t in tools], ["search", "describe", "plan", "run", "inspect"])
        for tool in tools:
            self.assertEqual(tool["inputSchema"]["type"], "object")
            hints = tool["annotations"]
            for key in ("readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint"):
                self.assertIn(key, hints, f"{tool['name']} missing {key}")
                self.assertIsInstance(hints[key], bool, f"{tool['name']}.{key} must be bool")
        run = next(tool for tool in tools if tool["name"] == "run")
        self.assertFalse(run["annotations"]["idempotentHint"])

    def test_bad_json_and_unknown_method(self):
        self.assertEqual(self.mcp.handle_line("{nope")["error"]["code"], -32700)
        self.assertEqual(self.mcp.handle(request(3, "no/such"))["error"]["code"], -32601)
        self.assertEqual(self.mcp.handle([1, 2])["error"]["code"], -32600)

    def test_unknown_tool_is_a_protocol_error(self):
        reply = self.mcp.handle(request(4, "tools/call", {"name": "paint", "arguments": {}}))
        self.assertEqual(reply["error"]["code"], -32602)

    def test_malformed_params_do_not_stop_the_server(self):
        for params in ([1], {"name": []}, {"name": "search", "arguments": []}):
            self.assertEqual(self.mcp.handle(request(4, "tools/call", params))["error"]["code"], -32602)

    def test_workspace_setting_expands_home(self):
        deps = (self.mcp.pipeline, self.mcp.registry, self.mcp.runtime)
        server = type(self.mcp)(*deps, workspace=os.path.join("~", "project"))
        self.assertEqual(server.workspace, os.path.realpath(os.path.expanduser(os.path.join("~", "project"))))


class Tools(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mcp = compose(ASSEMBLY)["interface"]
        cls.work = tempfile.mkdtemp()
        cls.mcp.workspace = os.path.realpath(cls.work)
        shutil.copy(FIXTURE, os.path.join(cls.work, "photo.png"))

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.work)

    def call(self, name, **arguments):
        reply = self.mcp.handle(request(1, "tools/call", {"name": name, "arguments": arguments}))["result"]
        return reply["structuredContent"], reply["isError"]

    def test_describe_handles_a_required_input_without_file_extensions(self):
        with tempfile.TemporaryDirectory() as folder:
            os.makedirs(os.path.join(folder, "test"))
            with open(os.path.join(folder, "test", "bundle.yaml"), "w", encoding="utf-8") as f:
                f.write("recipe: test.bundle\nversion: 1.0.0\n"
                        "inputs: { bundle: HostBundle, extra: HostBundle }\n"
                        "outputs: { bundle: { type: HostBundle, from: $inputs.bundle } }\n"
                        "steps:\n  scrub: { use: media.metadata.strip, in: $inputs.extra }\n")
            with open(ASSEMBLY, encoding="utf-8") as f:
                assembly = yaml.safe_load(f)
            assembly["paths"]["recipes_dir"] = folder
            fd, path = tempfile.mkstemp(suffix=".yaml")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    yaml.safe_dump(assembly, f)
                data = compose(path)["interface"].describe("test.bundle")
            finally:
                os.remove(path)
            self.assertIn("my-extra.bin", data["in_a_chain"])

    def test_inspect_tolerates_properties_without_a_kind(self):
        with tempfile.TemporaryDirectory() as folder:
            props = os.path.join(folder, "props.json")
            with open(props, "w", encoding="utf-8") as f:
                json.dump({"width": 640, "height": 480}, f)
            with mock.patch.object(self.mcp.pipeline, "run", return_value=[{"output": {"path": props}}]):
                data, error = self.call("inspect", file="photo.png")
            self.assertFalse(error)
            self.assertEqual(data["type"], "Image")
            self.assertEqual(data["properties"], {"width": 640, "height": 480})

    def test_search_by_words_and_by_type(self):
        data, error = self.call("search", query="blur")
        self.assertFalse(error)
        self.assertIn("image.filter.blur", [b["id"] for b in data["blocks"]])
        data, _ = self.call("search", out_type="Vector")
        self.assertTrue(data["blocks"])
        self.assertTrue(all(b["output"] == "Vector" for b in data["blocks"]))
        data, _ = self.call("search", query="PNG to JPG", limit=1)
        self.assertEqual([b["id"] for b in data["blocks"]], ["image.format.convert"])

    def test_search_types_ignore_case_and_reject_unknown_names(self):
        self.assertEqual(self.call("search", in_type="image", out_type="VECTOR"),
                         self.call("search", in_type="Image", out_type="Vector"))
        data, error = self.call("search", in_type="png")
        self.assertEqual((error, data["code"]), (True, "argument.invalid"))
        self.assertIn("Image", data["fix"])

    def test_describe_shows_settings_and_hides_tools_by_default(self):
        data, error = self.call("describe", block="image.filter.blur")
        self.assertFalse(error)
        self.assertIn("radius", data["settings"])
        self.assertNotIn("implemented_by", data)
        explained, _ = self.call("describe", block="image.filter.blur", explain=True)
        self.assertTrue(explained["implemented_by"])

    def test_unknown_block_teaches_the_fix(self):
        data, error = self.call("describe", block="image.filter.blurr")
        self.assertTrue(error)
        self.assertEqual(data["code"], "block.unknown")
        self.assertIn("image.filter.blur", data["fix"])

    def test_plan_executes_nothing(self):
        data, error = self.call("plan", target="image.adjust.invert", files=["photo.png"])
        self.assertFalse(error)
        self.assertEqual(data["steps"][0]["block_id"], "image.adjust.invert")
        self.assertNotIn("tool", data["steps"][0])
        explained, _ = self.call("plan", target="image.adjust.invert", files=["photo.png"], explain=True)
        self.assertTrue(explained["steps"][0]["tool"]["license"])
        self.assertFalse(os.path.exists(os.path.join(self.work, "cw-out")))

    def test_run_writes_inside_the_workspace_and_reports_steps(self):
        data, error = self.call("run", target="image.adjust.invert", files=["photo.png"])
        self.assertFalse(error, data)
        output = data["results"][0]["output"]
        self.assertTrue(os.path.isfile(output))
        self.assertTrue(os.path.normcase(output).startswith(os.path.normcase(os.path.realpath(self.work))))
        self.assertEqual(data["results"][0]["steps"][0]["block_id"], "image.adjust.invert")

    def test_secondary_inputs_follow_workspace_and_file_contents(self):
        layer = os.path.join(self.work, "layer.png")
        for target, setting, value in (("image.composite.overlay", "overlay_path", "layer.png"),
                                       ("image.composite.grid", "extra_images", "photo.png, layer.png")):
            args = {"target": target, "files": ["photo.png"], "settings": {setting: value}}
            shutil.copy(FIXTURE, layer)
            first, error = self.call("run", **args)
            self.assertFalse(error, first)
            self.assertEqual(first["results"][0]["steps"][0]["settings"][setting], value)
            self.assertEqual(self.call("plan", **args)[0]["will_run"], 0)
            shutil.copy(os.path.join(os.path.dirname(FIXTURE), "text-sample.png"), layer)
            planned, error = self.call("plan", **args)
            self.assertFalse(error, planned)
            second, error = self.call("run", **args)
            self.assertFalse(error, second)
            self.assertEqual(planned["will_run"] + second["steps_cached"], 1)
            with open(first["results"][0]["output"], "rb") as a, open(second["results"][0]["output"], "rb") as b:
                self.assertNotEqual(a.read(), b.read())
            os.remove(layer)
            self.assertEqual(self.call("plan", **args)[0]["code"], "input.not-found")

    def test_extra_files_may_have_commas_in_their_names(self):
        os.makedirs(os.path.join(self.work, "Rome, Italy"))
        for name in ("a, b.png", "Rome, Italy/c.png", "d.png"):
            shutil.copy(FIXTURE, os.path.join(self.work, name))
        args = {"target": "image.composite.grid", "files": ["photo.png"], "output_dir": "commas"}
        data, error = self.call("run", **args, settings={"extra_images": "a, b.png, Rome, Italy/c.png,d.png,"})
        self.assertFalse(error, data)
        data, error = self.call("run", **args, settings={"extra_images": "gone.png, d.png"})
        self.assertEqual(data["code"], "input.not-found")
        self.assertTrue(data["message"].endswith("gone.png"), data["message"])
        data, error = self.call("run", **args, settings={"extra_images": "d.png, Rome, Italy/gone.png"})
        self.assertTrue(data["message"].endswith("gone.png") and "Rome, Italy" in data["message"], data["message"])
        data, error = self.call("run", **args, settings={"extra_images": "gone.png, lost.png"})
        self.assertTrue(data["message"].endswith("gone.png"), data["message"])
        shutil.copy(FIXTURE, os.path.join(self.work, "a.png"))      # "a, b.png" is still read as one name
        shutil.copy(FIXTURE, os.path.join(self.work, "d.png, e.png"))
        data, error = self.call("run", **args, settings={"extra_images": "d.png, e.png, a, b.png"})
        self.assertFalse(error, data)

    def test_blank_extra_file_entries_do_not_select_a_file_starting_with_a_comma(self):
        shutil.copy(os.path.join(os.path.dirname(FIXTURE), "text-sample.png"), os.path.join(self.work, ",photo.png"))
        args = {"target": "image.composite.grid", "files": ["photo.png"], "output_dir": "empty-slots"}
        original, error = self.call("run", **args, settings={"extra_images": "photo.png,photo.png"})
        self.assertFalse(error, original)
        repeated, error = self.call("run", **args, settings={"extra_images": "photo.png,,photo.png"})
        self.assertFalse(error, repeated)
        with open(original["results"][0]["output"], "rb") as a, open(repeated["results"][0]["output"], "rb") as b:
            self.assertEqual(a.read(), b.read())

    def test_missing_extra_file_in_a_folder_with_a_dot_and_a_comma(self):
        os.mkdir(os.path.join(self.work, "Smith.Ltd, Jones, Inc"))
        name = os.path.join("Smith.Ltd, Jones, Inc", "gone.png")
        data, error = self.call("plan", target="image.composite.grid", files=["photo.png"],
                                settings={"extra_images": f"photo.png, {name}, photo.png"})
        self.assertTrue(error)
        self.assertEqual(data["code"], "input.not-found")
        self.assertTrue(data["message"].endswith(name), data["message"])

    def test_a_recipe_with_several_outputs_returns_them_all(self):
        with open(os.path.join(self.work, "two.yaml"), "w", encoding="utf-8") as f:
            f.write("recipe: image.t.two\ninputs: { photo: Image }\noutputs:\n"
                    "  dark: { type: Image, from: $dark }\n  facts: { type: Data, from: $facts }\nsteps:\n"
                    "  dark: { use: image.adjust.invert, in: $inputs.photo }\n"
                    "  facts: { use: image.analyze.properties, in: $dark }\n")
        data, error = self.call("run", target="two.yaml", files=["photo.png"], output_dir="two")
        self.assertFalse(error, data)
        made = data["results"][0]["outputs"]
        self.assertEqual(list(made), ["dark", "facts"])
        self.assertTrue(all(os.path.isfile(m["output"]) for m in made.values()))
        self.assertIn("width", made["facts"]["data"])

    def test_run_a_recipe_file(self):
        recipe = os.path.join(ROOT, "recipes", "image", "social", "retro-avatar.yaml")
        data, error = self.call("run", target=recipe, files=["photo.png"], output_dir="avatars")
        self.assertFalse(error, data)
        self.assertGreater(len(data["results"][0]["steps"]), 1)

    def test_same_named_inputs_do_not_overwrite_each_other(self):
        os.makedirs(os.path.join(self.work, "other"), exist_ok=True)
        shutil.copy(FIXTURE, os.path.join(self.work, "other", "photo.png"))
        data, error = self.call("run", target="image.adjust.grayscale", files=["photo.png", "other/photo.png"])
        self.assertFalse(error, data)
        self.assertEqual(len({r["output"] for r in data["results"]}), 2)

    def test_output_cannot_escape_the_workspace(self):
        data, error = self.call("run", target="image.adjust.invert", files=["photo.png"], output_dir="../elsewhere")
        self.assertTrue(error)
        self.assertEqual(data["code"], "output.outside-workspace")
        data, error = self.call("run", target="image.adjust.invert", files=["photo.png"], output_dir="photo.png")
        self.assertEqual((error, data["code"]), (True, "output.write-failed"))

    def test_run_preserves_existing_files(self):
        dest = os.path.join(self.work, "photo.invert.png")
        with open(dest, "wb") as f:
            f.write(b"original")
        data, error = self.call("run", target="image.adjust.invert", files=["photo.png"], output_dir=".")
        self.assertFalse(error, data)
        with open(dest, "rb") as f:
            self.assertEqual(f.read(), b"original")
        self.assertTrue(os.path.isfile(data["results"][0]["output"]))

    def test_pipeline_errors_pass_through_as_error_1(self):
        data, error = self.call("run", target="image.filter.blur", files=["photo.png"], settings={"radius": 9999})
        self.assertTrue(error)
        self.assertEqual(data["code"], "setting.invalid")
        self.assertTrue(data["fix"])

    def test_plan_does_not_echo_passwords(self):
        with open(os.path.join(self.work, "private.pdf"), "wb") as f:
            f.write(b"%PDF")
        data, error = self.call("plan", target="document.pdf.decrypt", files=["private.pdf"],
                                settings={"password": "test-passphrase"})
        self.assertFalse(error, data)
        self.assertNotIn("test-passphrase", json.dumps(data))
        data, error = self.call("plan", target="document.pdf.decrypt", files=["private.pdf"],
                                settings={"password": 984067})
        self.assertTrue(error)
        self.assertNotIn("984067", json.dumps(data))

    def test_missing_file_and_bad_arguments(self):
        data, error = self.call("plan", target="image.adjust.invert", files=["nope.png"])
        self.assertEqual((error, data["code"]), (True, "input.not-found"))
        data, error = self.call("plan", target="image.adjust.invert")
        self.assertEqual((error, data["code"]), (True, "argument.missing"))
        data, error = self.call("plan", target="image.adjust.invert", files="photo.png")
        self.assertEqual((error, data["code"]), (True, "argument.invalid"))
        data, error = self.call("search", colour="red")
        self.assertEqual((error, data["code"]), (True, "argument.unknown"))

    def test_inspect_reads_properties(self):
        data, error = self.call("inspect", file="photo.png")
        self.assertFalse(error, data)
        self.assertEqual(data["type"], "Image")
        self.assertTrue(data["properties"])

    def test_inspect_audio_video_and_pdf(self):
        for folder, name, kind, expected in (
            ("audio", "tone.wav", "Audio", {"sample_rate": 16000, "duration_sec": 2.0}),
            ("video", "clip.mp4", "Video", {"width": 160, "height": 120}),
            ("document", "sample.pdf", "Document", {"pages": 2}),
        ):
            with self.subTest(name=name):
                shutil.copy(os.path.join(ROOT, "conformance", "fixtures", folder, name), self.work)
                data, error = self.call("inspect", file=name)
                self.assertFalse(error, data)
                self.assertEqual(data["type"], kind)
                self.assertNotIn("tags", data["properties"])
                for key, value in expected.items():
                    self.assertEqual(data["properties"][key], value)

    def test_inspect_still_reports_unsupported_files(self):
        path = os.path.join(ROOT, "conformance", "fixtures", "text", "sample.txt")
        data, error = self.call("inspect", file=path)
        self.assertEqual((error, data["code"]), (True, "inspect.unsupported"))


class RealStdio(unittest.TestCase):
    """A scripted client talks to the server the way Claude Desktop or Cursor would."""

    def test_session_over_stdio_keeps_stdout_clean(self):
        work = tempfile.mkdtemp()
        try:
            shutil.copy(FIXTURE, os.path.join(work, "photo.png"))
            script = [
                request(1, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                          "clientInfo": {"name": "test", "version": "0"}}),
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                request(2, "tools/list"),
                request(3, "tools/call", {"name": "run", "arguments": {"target": "image.adjust.invert", "files": ["photo.png"]}}),
            ]
            env = {**os.environ, "CW_ASSEMBLY": ASSEMBLY, "CW_WORKSPACE": work, "PYTHONUTF8": "1"}
            done = subprocess.run([sys.executable, os.path.join(ROOT, "assembly", "compose.py")], env=env, cwd=work,
                                  input="\n".join(json.dumps(m) for m in script) + "\n",
                                  capture_output=True, text=True, encoding="utf-8", timeout=300)
            self.assertEqual(done.returncode, 0, done.stderr)
            replies = [json.loads(line) for line in done.stdout.splitlines()]      # every line must be valid JSON
            self.assertEqual([r["id"] for r in replies], [1, 2, 3])
            self.assertFalse(replies[2]["result"]["isError"], replies[2])
            self.assertTrue(os.path.isfile(replies[2]["result"]["structuredContent"]["results"][0]["output"]))
        finally:
            shutil.rmtree(work)

    def test_lone_surrogate_does_not_stop_the_server(self):
        script = [request(1, "tools/call", {"name": "describe", "arguments": {"block": "\ud800"}}), request(2, "ping")]
        done = subprocess.run([sys.executable, os.path.join(ROOT, "assembly", "compose.py")],
                              env={**os.environ, "CW_ASSEMBLY": ASSEMBLY}, capture_output=True, text=True,
                              input="\n".join(json.dumps(m) for m in script) + "\n", encoding="utf-8", timeout=300)
        self.assertEqual(done.returncode, 0, done.stderr)
        replies = [json.loads(line) for line in done.stdout.splitlines()]
        self.assertEqual([r["id"] for r in replies], [1, 2])


if __name__ == "__main__":
    unittest.main()
