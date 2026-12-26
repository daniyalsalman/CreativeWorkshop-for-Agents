"""store@1: content-addressed files on local disk, and the step cache."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
from contextlib import contextmanager


class Store:
    def __init__(self, state_dir):
        self.objects = os.path.join(state_dir, "store", "objects")
        self.cache = os.path.join(state_dir, "store", "cache")
        self.work = os.path.join(state_dir, "work")
        for path in (self.objects, self.cache, self.work):
            os.makedirs(path, exist_ok=True)

    def put(self, path, type, props=None):
        digest = _sha256(path)
        fmt = os.path.splitext(path)[1].lstrip(".").lower() or "bin"
        fmt = "jpeg" if fmt == "jpg" else fmt
        folder = os.path.join(self.objects, digest[:2])
        target = os.path.join(folder, f"{digest}.{fmt}")
        if not os.path.exists(target):
            os.makedirs(folder, exist_ok=True)
            with _staged(target) as tmp:
                shutil.copyfile(path, tmp)
        return {"hash": f"sha256:{digest}", "type": type, "format": fmt, "path": target, "props": props or {}}

    def export(self, ref, dest):
        if os.path.isdir(dest):
            dest = os.path.join(dest, os.path.basename(ref["path"]))
        target_path = _resolve_output_target(dest)
        os.makedirs(os.path.dirname(os.path.abspath(target_path)), exist_ok=True)
        with _staged(target_path) as tmp:
            shutil.copyfile(ref["path"], tmp)
            if os.path.exists(target_path):
                try:
                    shutil.copymode(target_path, tmp)
                except OSError:
                    pass
        return dest

    def workspace(self):
        return tempfile.mkdtemp(dir=self.work)

    def cache_get(self, key):
        try:
            with open(self._cache_path(key), encoding="utf-8") as f:
                outputs = json.load(f)
        except (FileNotFoundError, json.JSONDecodeError):
            return None
        # a cache entry is only valid while every object it points to still exists in our store
        objects = Path(self.objects).resolve()
        return outputs if all(Path(ref["path"]).resolve().is_relative_to(objects)
                              and os.path.isfile(ref["path"]) for ref in outputs.values()) else None

    def cache_put(self, key, outputs):
        with _staged(self._cache_path(key)) as tmp, open(tmp, "w", encoding="utf-8") as f:
            json.dump(outputs, f)

    def _cache_path(self, key):
        return os.path.join(self.cache, f"{key}.json")


def _resolve_output_target(path):
    if os.path.islink(path):
        try:
            os.stat(path)
        except FileNotFoundError:
            pass
        return os.path.realpath(path)
    return path


@contextmanager
def _staged(path):
    with tempfile.TemporaryDirectory(dir=os.path.dirname(os.path.abspath(path)), prefix=".cw-tmp-") as folder:
        tmp = os.path.join(folder, "data")
        yield tmp
        os.replace(tmp, path)


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def create(config, deps):
    return Store(config["state_dir"])
