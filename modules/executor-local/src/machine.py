"""executor@1: run one step on its chosen provider; cache by content; fall back on failure."""
import hashlib
import json
import shutil
import time
from pathlib import Path


def _code_hash(folder):
    """Fingerprint of a provider's own files (manifest, adapter, templates), so an edit is never served stale."""
    if not folder:
        return None
    h = hashlib.sha256()
    root = Path(folder)
    for f in sorted(root.rglob("*")):
        rel = f.relative_to(root).as_posix()
        if f.is_file() and not rel.startswith("tests/") and "__pycache__" not in rel:
            h.update(rel.encode() + b"\0" + f.read_bytes() + b"\0")
    return h.hexdigest()


class Executor:
    def __init__(self, store, runtime):
        self.store, self.runtime = store, runtime
        self.sessions = {}

    def cache_key(self, step, inputs, impl=None):
        impl = impl or step["impl"]
        material = {
            "block": f"{step['block_id']}@{step['version']}",
            "provider": f"{impl['machine']}@{impl['version']}",
            "upstream": impl.get("upstream_version"),       # upgrading a tool never returns stale results
            "code": _code_hash(impl.get("dir")),           # nor does editing its code
            "settings": step["settings"],
            "inputs": {port: (ref["hash"], ref.get("format")) for port, ref in inputs.items()},
        }
        return hashlib.sha256(json.dumps(material, sort_keys=True).encode()).hexdigest()

    def lookup(self, step, inputs):
        if not step["deterministic"]:
            return None
        return self.store.cache_get(self.cache_key(step, inputs))

    def execute(self, step, inputs):
        started = time.monotonic()
        cached = self.lookup(step, inputs)
        if cached is not None:
            return {"outputs": cached, "cached": True, "seconds": 0.0, "provider": step["impl"]["machine"],
                    "upstream_version": step["impl"].get("upstream_version")}
        failures = []
        for impl in [step["impl"]] + step.get("fallbacks", []):
            workspace = self.store.workspace()
            try:
                result = self._session(impl).call("invoke", {
                    "capability": f"{step['block_id']}@{step['version'].split('.')[0]}",
                    "inputs": {port: {"path": ref["path"], "format": ref["format"]} for port, ref in inputs.items()},
                    "settings": step["settings"],
                    "output_dir": workspace,
                })
                if step["out_port"] not in result["outputs"]:
                    raise ValueError(f"provider omitted output {step['out_port']!r}")
                outputs = {}
                for port, out in result["outputs"].items():
                    path = Path(out["path"]).resolve()
                    if not path.is_relative_to(Path(workspace).resolve()) or not path.is_file():
                        raise ValueError(f"output {port!r} must be a file inside the step workspace")
                    out_type = step["outputs"][port]["type"]
                    if out_type == "Any":
                        out_type = inputs[step["in_port"]]["type"]
                    outputs[port] = self.store.put(str(path), out_type, out.get("props"))
                if step["deterministic"]:
                    self.store.cache_put(self.cache_key(step, inputs, impl), outputs)
                return {"outputs": outputs, "cached": False, "seconds": time.monotonic() - started,
                        "provider": impl["machine"], "upstream_version": impl.get("upstream_version"),
                        "failed_over": failures}
            except Exception as exc:  # try the next implementation
                failures.append({"provider": impl["machine"], "error": getattr(exc, "error", {"message": str(exc)})})
                if failures[-1]["error"].get("code") in ("runtime.crashed", "runtime.timeout"):
                    session = self.sessions.pop(impl["machine"], None)  # that process is gone; start a new one next time
                    if session:
                        session.close()
            finally:
                shutil.rmtree(workspace, ignore_errors=True)
        last = failures[-1]["error"]
        exc = RuntimeError(last.get("message"))
        exc.error = {"code": last.get("code", "step.failed"), "message": last.get("message"),
                     "where": step["where"], "fix": last.get("fix", "")}
        raise exc

    def close(self):
        for session in self.sessions.values():
            session.close()
        self.sessions.clear()

    def _session(self, impl):
        if impl["machine"] not in self.sessions:
            self.sessions[impl["machine"]] = self.runtime.session(impl)
        return self.sessions[impl["machine"]]


def create(config, deps):
    return Executor(deps["store"], deps["runtime"])
