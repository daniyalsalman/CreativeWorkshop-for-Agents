"""opencv provider: speaks provider-protocol@1 (JSON-RPC 2.0, one JSON object per line on stdio).

YuNet finds the faces in a few pictures a second; this file joins them into one track per face.
"""
import json
import math
import os
import sys

PROVIDER, VERSION = "opencv", "4.11.0.86"
LONG_SIDE = 960        # pictures are looked at this size: small enough to be quick, big enough for far faces
GAP = 1.0              # seconds a face may vanish (a turned head, a hand) and still be the same face
REACH = 2.5            # face widths a face may move between two looks
SHORTEST = 3           # sightings; anything seen less often is a mistake or a blink


class ProviderError(Exception):
    def __init__(self, code, message, fix):
        super().__init__(message)
        self.code, self.message, self.fix = code, message, fix


def _detector(size, confidence):
    import cv2
    model = os.path.join(os.environ.get("CW_FILES_DIR") or os.path.join(sys.prefix, "files"), "yunet.onnx")
    if not os.path.isfile(model):
        raise ProviderError("provider.missing-model", "the face model is not downloaded yet", "run: bin/cw add opencv")
    return cv2.FaceDetectorYN.create(model, "", size, confidence, 0.3, 200)


def look(path, rate, confidence):
    """[(time, [(x, y, w, h)])] with boxes as fractions of the picture, plus the picture's size and length."""
    import cv2
    video = cv2.VideoCapture(path)
    video.set(cv2.CAP_PROP_ORIENTATION_AUTO, 1)            # a phone held upright records sideways, with a note
    fps = video.get(cv2.CAP_PROP_FPS) or 30.0
    seen, detector, size, first, count, last = [], None, (0, 0), None, 0, 0.0
    while video.grab():
        at = video.get(cv2.CAP_PROP_POS_MSEC) / 1000
        first = at if first is None else first
        now = at - first if count == 0 or at > first else count / fps      # some files carry no clock
        count, last = count + 1, now
        if now + 1e-6 < len(seen) / rate:
            continue
        ok, picture = video.retrieve()
        if not ok:
            continue
        height, width = picture.shape[:2]
        scale = min(1.0, LONG_SIDE / max(width, height))
        small = (max(1, round(width * scale)), max(1, round(height * scale)))
        if detector is None or size != (width, height):
            detector, size = _detector(small, confidence), (width, height)
        found = detector.detect(cv2.resize(picture, small, interpolation=cv2.INTER_AREA))[1]
        boxes = [] if found is None else [
            (float(f[0]) / small[0], float(f[1]) / small[1], float(f[2]) / small[0], float(f[3]) / small[1])
            for f in found]
        seen.append((now, sorted(boxes)))
        while len(seen) / rate <= now:                                     # slower than the rate: keep in step
            seen.append((now, None))
    video.release()
    if not count or not size[0]:
        raise ProviderError("input.unreadable", "no picture could be read from this file",
                            "check that it is a video: bin/cw inspect <file>")
    return [s for s in seen if s[1] is not None], size, last + 1 / fps


def join(seen, size, minimum=SHORTEST):
    """Tracks: each new box goes to the nearest recent face of about the same size, where it was or was heading."""
    def middle(box):
        return (box[1] + box[3] / 2) * size[0], (box[2] + box[4] / 2) * size[1]

    tracks = []
    for now, boxes in seen:
        pairs = []
        for t, track in enumerate(tracks):
            then, w = track[-1][0], track[-1][3]
            if now - then > GAP:
                continue
            (x, y), (px, py) = middle(track[-1]), middle(track[-2] if len(track) > 1 else track[-1])
            k = (now - then) / (then - track[-2][0]) if len(track) > 1 else 0
            for b, box in enumerate(boxes):
                bx, by = middle((now, *box))
                away = min(math.hypot(bx - x, by - y), math.hypot(bx - x - (x - px) * k, by - y - (y - py) * k))
                if 0.55 < box[2] / w < 1.8 and away < REACH * max(w, box[2]) * size[0]:
                    pairs.append((away, t, b))
        used_tracks, used_boxes = set(), set()
        for _, t, b in sorted(pairs):
            if t not in used_tracks and b not in used_boxes:
                tracks[t].append((now, *boxes[b]))
                used_tracks.add(t)
                used_boxes.add(b)
        tracks += [[(now, *box)] for b, box in enumerate(boxes) if b not in used_boxes]
    return [t for t in tracks if len(t) >= minimum]


def track_faces(path, settings, out_dir):
    rate = float(settings.get("rate", 8))
    seen, size, duration = look(path, rate, float(settings.get("confidence", 0.7)))
    tracks = join(seen, size, minimum=1)
    # A glimpse is too brief to guide a camera, but it still needs to be hidden in a privacy edit.
    def describe(track):
        return {"from": round(track[0][0], 3), "to": round(track[-1][0], 3),
                "boxes": [[round(v, 4) for v in box] for box in track]}

    steady = (track for track in tracks if len(track) >= SHORTEST)
    faces = [{"id": n, **describe(track)} for n, track in enumerate(steady, 1)]
    brief = [describe(track) for track in tracks if len(track) < SHORTEST]
    out = os.path.join(out_dir, "faces.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump({"width": size[0], "height": size[1], "duration": round(duration, 3), "count": len(faces),
                   "box": ["time", "x", "y", "width", "height"], "faces": faces, "brief": brief}, f)
    return {"faces": {"path": out, "format": "json", "props": {"count": len(faces)}}}


def preview(path, settings, out_dir):
    # The isolated protocol process does not include the adapter's directory on sys.path.
    if os.path.dirname(__file__) not in sys.path:
        sys.path.insert(0, os.path.dirname(__file__))
    import blocking
    import cv2
    try:
        plan = blocking.shot(path)
    except OSError as exc:
        raise ProviderError("input.unreadable", str(exc), "Check the path to the JSON shot plan.") from exc
    except (ValueError, RecursionError) as exc:
        raise ProviderError("input.invalid", str(exc),
                            'Start with {"duration": 2} and supply two XYZ points per path.') from exc
    try:
        return {"video": blocking.render(plan, settings, out_dir)}
    except (OSError, RuntimeError, cv2.error) as exc:
        raise ProviderError("provider.failed", str(exc),
                            "Check available disk space, output permissions and MP4 encoder support.") from exc


HANDLERS = {"video.analyze.track-faces": ("video", track_faces),
            "video.generate.blocking": ("plan", preview)}


def describe(_params):
    return {"provider": PROVIDER, "upstream_version": VERSION, "bindings": [f"{name}@1" for name in HANDLERS]}


def invoke(params):
    capability = params["capability"].split("@")[0]
    if capability not in HANDLERS:
        raise ProviderError("provider.unsupported", f"opencv does not implement {capability}",
                            "check the bindings in machine.yaml")
    port, handler = HANDLERS[capability]
    return {"outputs": handler(params["inputs"][port]["path"], params.get("settings") or {}, params["output_dir"])}


METHODS = {"describe": describe, "invoke": invoke}


def _error(request_id, code, message, fix):
    return {"jsonrpc": "2.0", "id": request_id,
            "error": {"code": -32000, "message": message, "data": {"code": code, "message": message, "fix": fix}}}


def main():
    out, sys.stdout = sys.stdout, sys.stderr      # stray prints must never corrupt the protocol
    for line in sys.stdin:
        if not line.strip():
            continue
        request = json.loads(line)
        request_id, method = request.get("id"), METHODS.get(request.get("method"))
        try:
            if method is None:
                response = _error(request_id, "protocol.unknown-method",
                                  f"unknown method {request.get('method')!r}", "use describe or invoke")
            else:
                response = {"jsonrpc": "2.0", "id": request_id, "result": method(request.get("params") or {})}
        except ProviderError as exc:
            response = _error(request_id, exc.code, exc.message, exc.fix)
        except Exception as exc:
            response = _error(request_id, "provider.failed", f"{type(exc).__name__}: {exc}",
                              "check that the file is a valid video")
        out.write(json.dumps(response) + "\n")
        out.flush()


if __name__ == "__main__":
    main()
