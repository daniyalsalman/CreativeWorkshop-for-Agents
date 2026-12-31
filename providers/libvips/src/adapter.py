"""Deep Zoom export via the streaming libvips pyramid writer."""
import json
from pathlib import Path
import sys
import tempfile
import zipfile

import pyvips


CAPABILITY = "image.geometry.tile-pyramid"


def invoke(params):
    if params["capability"].split("@")[0] != CAPABILITY:
        raise ValueError("unknown utility")
    settings = params["settings"]
    source = params["inputs"]["image"]["path"]
    image = pyvips.Image.new_from_file(source, access="sequential", fail_on="error").autorot()
    output = Path(params["output_dir"]) / "tiles.zip"
    with tempfile.TemporaryDirectory(dir=output.parent) as folder:
        root = Path(folder)
        image.dzsave(str(root / "image"), layout="dz", depth="onepixel", suffix=".png",
                     tile_size=settings["tile_size"], overlap=settings["overlap"])
        # Include only viewer files. The writer's properties XML can contain private source metadata.
        tiles = sorted((root / "image_files").glob("*/*.png"))
        with zipfile.ZipFile(root / "tiles.zip", "w") as archive:
            for path in [root / "image.dzi", *tiles]:
                entry = zipfile.ZipInfo(path.relative_to(root).as_posix())
                entry.file_size = path.stat().st_size
                with path.open("rb") as source_file, archive.open(entry, "w") as target:
                    while chunk := source_file.read(1024 * 1024):
                        target.write(chunk)
        (root / "tiles.zip").replace(output)
    props = {"width": image.width, "height": image.height, "count": len(tiles), "bytes": output.stat().st_size}
    return {"outputs": {"archive": {"path": str(output), "format": "zip", "props": props}}}


def main():
    for line in sys.stdin:
        response = {"jsonrpc": "2.0", "id": None}
        try:
            request = json.loads(line)
            response["id"] = request.get("id")
            if request["method"] == "describe":
                response["result"] = {"provider": "libvips", "upstream_version": pyvips.__version__,
                                      "bindings": [CAPABILITY + "@1"]}
            elif request["method"] == "invoke":
                response["result"] = invoke(request["params"])
            else:
                raise ValueError("unknown method")
        except Exception as exc:
            message = str(exc)
            response["error"] = {"code": -32000, "message": message,
                                 "data": {"code": "provider.failed", "message": message,
                                          "fix": "check the image and available disk space"}}
        print(json.dumps(response), flush=True)


if __name__ == "__main__":
    main()
