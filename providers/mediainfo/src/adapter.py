"""MediaInfo provider: speaks provider-protocol@1 and reports the technical facts of a media file."""
import json
import math
import os
import sys

from pymediainfo import MediaInfo

PROVIDER = "mediainfo"
CODECS = {"AVC": "H.264", "HEVC": "H.265", "VVC": "H.266", "MLP FBA": "TrueHD", "V_MJPEG": "JPEG"}     # the names people use
MOVING_PICTURES = ("GIF", "APNG", "WebP")       # MediaInfo calls these videos; everyone else calls them images


class Stop(Exception):
    """A problem the person can solve."""

    def __init__(self, code, message, fix):
        super().__init__(message)
        self.code, self.fix = code, fix


def probe_info(path, _settings, out_dir):
    info = _report(path)
    out = os.path.join(out_dir, "info.json")
    with open(out, "w", encoding="utf-8", newline="\n") as f:
        json.dump(info, f, indent=2, ensure_ascii=False)
    seen = (info["video"] or info["images"] or [{}])[0] if info["kind"] != "audio" else {}
    props = {name: info[name] for name in ("kind", "container", "duration_sec")}
    props.update({name: seen.get(name) for name in ("width", "height")})
    return {"info": {"path": out, "format": "json", "props": {k: v for k, v in props.items() if v is not None}}}


def _report(path):
    general, *tracks = MediaInfo.parse(path).tracks
    of_kind = {kind: [t for t in tracks if t.track_type == kind] for kind in ("Video", "Audio", "Text", "Image")}
    video, images = of_kind["Video"], of_kind["Image"]
    if general.format in MOVING_PICTURES:
        video, images = [], video + images
    elif of_kind["Audio"]:
        covers = [track for track in video if _is_cover(track)]
        video, images = [track for track in video if track not in covers], images + covers
    if not (video or images or of_kind["Audio"]):
        if general.istruncated == "Yes":
            raise Stop("media.damaged", "the file is cut short, so nothing in it can be read",
                       "download or copy it again")
        raise Stop("media.not-media", "this is not a video, audio or image file that can be read",
                   "find out what it is with media.probe.file-type")
    size = os.path.getsize(path)
    return {
        "kind": "video" if video else "audio" if of_kind["Audio"] else "image",
        "container": general.format,
        "size_bytes": size,
        "duration_sec": _seconds(general.duration),
        "bit_rate": _whole(general.overall_bit_rate),
        "incomplete": _incomplete(path, size, general),
        "video": [_video(track) for track in video],
        "audio": [_audio(track) for track in of_kind["Audio"]],
        "subtitles": [_subtitle(track) for track in of_kind["Text"]],
        "images": [_image(track) for track in images],
    }


def _incomplete(path, size, general):
    """A missing truncation flag alone cannot prove that all the data arrived."""
    flagged = _yes(general.istruncated)
    if flagged is not None:
        return flagged
    if general.format in ("WebP", "Wave", "AVI"):
        with open(path, "rb") as f:
            header = f.read(12)
        if header.startswith(b"RIFF") and len(header) == 12:
            return int.from_bytes(header[4:8], "little") + 8 > size
    # MediaInfo checks the declared box lengths in MPEG-4 containers.
    if general.format in ("MP4", "MPEG-4", "QuickTime"):
        return False
    return None


def _is_cover(track):
    """Matroska files can keep the cover of a song as a video of one picture."""
    return track.format in ("V_MJPEG", "JPEG", "PNG") and _whole(track.frame_count) == 1 and track.default != "Yes"


def _video(track):
    return {
        "codec": _codec(track),
        "profile": track.format_profile,
        "width": _whole(track.width),               # as seen: a sideways video is already turned
        "height": _whole(track.height),
        "rotation": _rotation(track),
        "pixel_aspect_ratio": _number(track.pixel_aspect_ratio),
        "display_aspect_ratio": _number(track.display_aspect_ratio),
        "frame_rate": _number(track.frame_rate),
        "variable_frame_rate": {"VFR": True, "CFR": False}.get(track.frame_rate_mode),
        "frames": _whole(track.frame_count),
        "bit_depth": _whole(track.bit_depth),
        "chroma": track.chroma_subsampling,
        "color_primaries": track.color_primaries,
        "hdr": _hdr(track),
        "hdr_metadata": track.hdr_format,
        "interlaced": {"Interlaced": True, "Progressive": False}.get(track.scan_type),
        "bit_rate": _whole(track.bit_rate),
        "duration_sec": _seconds(track.duration),       # sound and picture can differ in length
    }


def _audio(track):
    return {
        "codec": _codec(track),
        "channels": _whole(track.channel_s),
        "channel_layout": track.channel_layout,
        "sample_rate": _whole(track.sampling_rate),
        "bit_depth": None if track.compression_mode == "Lossy" else _whole(track.bit_depth),    # lossy sound has none
        "bit_rate": _whole(track.bit_rate),
        "duration_sec": _seconds(track.duration),
        "language": track.language,
        "title": track.title,
        "default": _yes(track.default),
    }


def _subtitle(track):
    return {"format": track.format, "language": track.language, "title": track.title,
            "default": _yes(track.default), "forced": _yes(track.forced)}


def _image(track):
    bits = None if track.format == "Raw" else _whole(track.bit_depth)       # a BMP counts them for all its colors together
    return {"codec": _codec(track), "width": _whole(track.width), "height": _whole(track.height), "rotation": _rotation(track),
            "frames": _whole(track.frame_count), "bit_depth": bits, "color": track.color_space}


def _codec(track):
    if track.format == "MPEG Audio":
        return {"Layer 3": "MP3", "Layer 2": "MP2"}.get(track.format_profile, track.format)
    return CODECS.get(track.format, track.format)


def _hdr(track):
    """The kind of HDR, or None for ordinary video and for files that do not say."""
    curve = track.transfer_characteristics
    return curve if curve in ("PQ", "HLG") else track.hdr_format


def _rotation(track):
    """Clockwise degrees a player turns the stored picture."""
    value = _whole(track.rotation)
    return None if value is None else value % 360


def _number(value):
    """Take the full version first when a compatible core is listed, e.g. 8 / 6."""
    try:
        number = float(str(value).split(" / ", 1)[0])
    except ValueError:
        return None
    return round(number, 3) if math.isfinite(number) else None


def _whole(value):
    number = _number(value)
    return None if number is None else round(number)


def _yes(value):
    return {"Yes": True, "No": False}.get(value)


def _seconds(milliseconds):
    value = _number(milliseconds)
    return None if value is None else round(value / 1000, 3)


HANDLERS = {"media.probe.info": probe_info}


def invoke(params):
    capability = params["capability"].split("@")[0]
    if capability not in HANDLERS:
        raise Stop("provider.unsupported", f"MediaInfo does not implement {capability}", "check machine.yaml bindings")
    return {"outputs": HANDLERS[capability](params["inputs"]["file"]["path"], params["settings"], params["output_dir"])}


def describe(_params):
    return {"provider": PROVIDER, "upstream_version": MediaInfo.get_library_version(),
            "bindings": [f"{name}@1" for name in HANDLERS]}


METHODS = {"describe": describe, "invoke": invoke}


def _error(request_id, code, message, fix, rpc_code=-32000):
    return {"jsonrpc": "2.0", "id": request_id,
            "error": {"code": rpc_code, "message": message, "data": {"code": code, "message": message, "fix": fix}}}


def _reply(line):
    try:
        request = json.loads(line)
    except (ValueError, RecursionError):
        return _error(None, "protocol.parse-error", "invalid JSON", "send one JSON object per line", -32700)
    request_id = request.get("id") if isinstance(request, dict) else None
    if not isinstance(request, dict) or not isinstance(request.get("method"), str):
        return _error(request_id, "protocol.invalid-request", "missing or invalid method",
                      "send a JSON object with a method name", -32600)
    method = METHODS.get(request["method"])
    if method is None:
        return _error(request_id, "protocol.unknown-method", f"unknown method {request['method']!r}",
                      "use describe or invoke", -32601)
    try:
        return {"jsonrpc": "2.0", "id": request_id, "result": method(request.get("params") or {})}
    except Stop as exc:
        return _error(request_id, exc.code, str(exc), exc.fix)
    except Exception as exc:
        return _error(request_id, "provider.failed", f"{type(exc).__name__}: {exc}",
                      "check that the input is a media file")


def main():
    for line in sys.stdin:
        if not line.strip():
            continue
        sys.stdout.write(json.dumps(_reply(line)) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
