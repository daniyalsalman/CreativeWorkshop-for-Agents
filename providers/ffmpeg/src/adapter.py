"""FFmpeg provider: speaks provider-protocol@1 (JSON-RPC 2.0, one JSON object per line on stdio).

Calls the bundled FFmpeg binary strictly as a separate subprocess (process boundary for LGPL/GPL).
Knows only FFmpeg and the protocol; knows nothing about the rest of CreativeWorkshop.
"""
import collections
import functools
import html
import json
import math
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import unicodedata
import zipfile
import zlib
from fractions import Fraction

import imageio_ffmpeg
from fontTools.ttLib import TTFont

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))      # tools run isolated: name our own folder
import animatic  # noqa: E402
import areas as hiding  # noqa: E402
import bleep as bleeps  # noqa: E402
import camera  # noqa: E402
import color_look  # noqa: E402
import color_scopes  # noqa: E402
import edit_blueprint as edits  # noqa: E402
import shot_overlap  # noqa: E402
import subtitle_readable  # noqa: E402
import subtitle_sync  # noqa: E402
import sound_mix  # noqa: E402
import mono_compat  # noqa: E402
import package_stream as streams  # noqa: E402
import sprite_sheet as sprites  # noqa: E402
import speed_ramp as ramps  # noqa: E402
import camera_move as moves  # noqa: E402
import auto_clip as clipping  # noqa: E402
import slideshow as slides  # noqa: E402
import chart_race  # noqa: E402
import frame_screen as framing  # noqa: E402
import fit_size as fitting  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import time_slice as time_slice_mod  # noqa: E402
import title_cards  # noqa: E402

PROVIDER = "ffmpeg"
FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()
FILES = os.environ.get("CW_FILES_DIR") or os.path.join(sys.prefix, "files")
# phones record HDR; without this, colours turn grey on an ordinary screen
HDR_TO_SDR = ("zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,tonemap=hable:desat=0,"
              "zscale=t=bt709:m=bt709:r=tv,format=yuv420p,")


class Stop(Exception):
    """The file is fine but cannot give what was asked; says why and what to do instead."""
    def __init__(self, code, message, fix):
        super().__init__(message)
        self.code, self.fix = code, fix


# ---------------------------------------------------------------- helpers

def _ffmpeg_version():
    out = subprocess.check_output([FFMPEG, "-version"], text=True, encoding="utf-8", errors="replace",
                                  stderr=subprocess.STDOUT)
    m = re.search(r"ffmpeg version (\S+)", out)
    return m.group(1) if m else "9.0"


def _even_frame(args):
    """H.264 in yuv420p needs an even width and height, so trim an odd last row or column."""
    crop = "crop=trunc(iw/2)*2:trunc(ih/2)*2"
    args = list(args)
    if "-filter_complex" in args:
        graph = args.index("-filter_complex") + 1
        for i, arg in enumerate(args[:-1]):
            if arg == "-map" and args[i + 1] in ("[v]", "[vout]"):
                args[graph] += f";{args[i + 1]}{crop}[even]"
                args[i + 1] = "[even]"
    elif "-vf" in args:
        args[args.index("-vf") + 1] += f",{crop}"
    else:
        args[-1:-1] = ["-vf", crop]
    return args


def _numbered(folder, name):
    """A numbered-file pattern in a folder. FFmpeg would read a % in the folder's name as part of the numbering."""
    return os.path.join(folder.replace("%", "%%"), name)


def _run(args, cwd=None, *, even_frame=True):
    if even_frame and "libx264" in args:
        args = _even_frame(args)
    cmd = [FFMPEG, "-hide_banner", "-y", "-nostdin"] + args
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=cwd)
    if proc.returncode != 0:
        tail = "\n".join((proc.stderr or proc.stdout).strip().splitlines()[-8:])
        raise RuntimeError(f"ffmpeg failed (exit {proc.returncode}): {tail}")
    return proc.stderr


def _seek(info, at):
    """Arguments before the input that go to a time in seconds, and the seconds that are then still to be left out.

    Camcorder and broadcast files have no list of their pictures. FFmpeg then lands behind the time, and leaves out
    everything up to the next complete picture. So go to an earlier place, and read from there.
    """
    if at <= 0:         # even going to the very start can leave out pictures
        return [], 0
    if info["exact_seek"]:
        return ["-ss", str(at)], 0
    ahead = max(0.0, at - 30)
    return ["-ss", f"{ahead:.6f}"] if ahead else [], at - ahead


def _measure(path):
    """Seconds of media in a file whose header has no duration, or none to trust: read every packet, decode none."""
    proc = subprocess.run([FFMPEG, "-hide_banner", "-nostdin", "-i", path, "-map", "0:v?", "-map", "0:a?",
                           "-c", "copy", "-f", "null", "-"], capture_output=True, text=True,
                          encoding="utf-8", errors="replace")
    times = re.findall(r"time=(\d+):(\d+):(\d+(?:\.\d+)?)", proc.stderr or "")
    return int(times[-1][0]) * 3600 + int(times[-1][1]) * 60 + float(times[-1][2]) if times else 0.0


def _channel_layout(label):
    """Keep named speaker positions. Only known FFmpeg layouts may enter a filter."""
    named = {"mono": 1, "stereo": 2, "downmix": 2, "binaural": 2, "quad": 4, "quad(side)": 4,
             "hexagonal": 6, "octagonal": 8, "cube": 8, "hexadecagonal": 16}
    if label in named:
        return named[label], label
    surround = re.fullmatch(r"(\d{1,2}(?:\.\d{1,2}){1,2})(?:\((?:side|back|front|wide|wide-side)\))?", label)
    if surround:
        return sum(map(int, surround[1].split("."))), label
    count = re.match(r"(\d{1,2}) channels?\b", label)
    if count:
        return int(count[1]), f"{count[1]}c"
    return 0, None


WAV_CODECS = ("pcm_s16le", "pcm_s24le", "pcm_s32le", "pcm_f32le", "pcm_f64le")      # least to most precise


def _wav_codec(codec, line):
    """The WAV samples that hold everything this sound stores. Compressed formats such as MP3 decode to
    floating point whatever was recorded, so only sound that is stored that way needs it back."""
    sample = re.search(r",\s*(s32|flt|dbl)p?(?:\s*\((\d+) bit\))?\s*(?:,|\(|$)", line)
    if not sample:
        return "pcm_s16le"
    if sample[1] == "s32":
        return "pcm_s24le" if int(sample[2] or 32) <= 24 else "pcm_s32le"
    if not codec.startswith("pcm_f") and codec != "wavpack":
        return "pcm_s16le"
    return "pcm_f64le" if sample[1] == "dbl" else "pcm_f32le"


def _fullest_wav(infos):
    """The WAV samples that hold every one of these sounds. A 32-bit float has the headroom but not the
    digits of a 32-bit integer, so the two together need a 64-bit float."""
    codecs = {info["wav_codec"] for info in infos}
    return "pcm_f64le" if {"pcm_s32le", "pcm_f32le"} <= codecs else max(codecs, key=WAV_CODECS.index)


def _probe(path, *, exclude_cover_art=False, select_audio=False):
    """Extract duration, resolution, sample rate, and stream presence via `ffmpeg -i`."""
    # The default audio stream can be a later track with a different depth, rate and speaker layout.
    selection = ["-vn", "-frames:a", "1", "-f", "null", "-"] if select_audio else []
    proc = subprocess.run([FFMPEG, "-hide_banner", "-i", path, *selection], capture_output=True, text=True,
                          encoding="utf-8", errors="replace")
    text = proc.stderr or ""
    stream = r"\d+:\d+"
    if select_audio:
        text, _, mapping = text.partition("\nStream mapping:")
        chosen = re.search(r"Stream #(\d+:\d+) -> #0:0", mapping)
        if chosen:
            stream = chosen[1]
    if exclude_cover_art:
        text = "\n".join(line for line in text.splitlines() if "(attached pic)" not in line)
    info = {"duration": 0.0, "width": 0, "height": 0, "sample_rate": 44100, "has_video": False, "has_audio": False,
            "fps": 0.0, "tick_rate": 0.0, "video_codec": None, "pixels": None, "audio_codec": None, "channels": 0, "hdr": False,
            "wav_codec": "pcm_s16le", "alpha": False, "bt709": False, "pixel_aspect": 1.0}
    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", text)
    if m:
        info["duration"] = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    # Browser and live recordings never go back to write the duration. Without one, FFmpeg guesses it for MP3 and AAC
    # from the bitrate at the start, and can be several times too long or too short.
    if "Duration: N/A" in text or "Estimating duration from bitrate" in text:
        info["duration"] = _measure(path) or info["duration"]
    source = re.search(r"^Input #0, (\S+), from", text, re.MULTILINE)
    info["exact_seek"] = not source or source.group(1) not in ("mpegts", "mpeg", "ogg", "flv")
    vm = re.search(r"Stream #\d+:\d+[^:]*: Video:.*?,\s*([1-9]\d{0,4})x([1-9]\d{0,4})\b", text)
    if vm:
        info["has_video"] = True
        info["width"], info["height"] = int(vm.group(1)), int(vm.group(2))
        line = text[vm.start():].split("\n", 1)[0]
        info["video_codec"] = re.search(r"Video:\s*(\w+)", line).group(1)
        pixels = re.search(r",\s*((?:yuv|nv|p0|gbr|rgb|bgr|gray|pal)\w*)", line)
        fps = re.search(r"([\d.]+)(k?) fps", line) or re.search(r"([\d.]+)(k?) tbr", line)
        info["pixels"] = pixels.group(1) if pixels else None
        info["fps"] = float(fps.group(1)) * (1000 if fps.group(2) else 1) if fps else 0.0
        ticks = re.search(r"([\d.]+)(k?) tbr", line)       # the rate frames are timed at, even when most were skipped
        info["tick_rate"] = float(ticks.group(1)) * (1000 if ticks.group(2) else 1) if ticks else 0.0
        info["bt709"] = "bt709" in line or info["height"] >= 720 and "bt470" not in line and "smpte170m" not in line
        info["hdr"] = bool(re.search(r"arib-std-b67|smpte2084", line))
        colours = re.search(r"([\w-]+)/([\w-]+)/(?:arib-std-b67|smpte2084)", line)
        info["hdr_missing"] = [name for name, value in zip(("colorspace=bt2020nc", "color_primaries=bt2020"),
                                                          colours.groups() if colours else ()) if value in ("unknown", "bt2020c")]       # zscale lacks bt2020c
        info["alpha"] = bool(re.search(r"alpha_mode\s*:\s*1", text[vm.start():]))
        shape = re.search(r"\bSAR (\d+):(\d+)", line)
        if shape and int(shape[1]) and int(shape[2]):
            info["pixel_aspect"] = int(shape[1]) / int(shape[2])
        turned = re.search(r"rotation of (-?[\d.]+)", text[vm.start():])
        if turned and round(abs(float(turned.group(1)))) % 180 == 90:     # a phone held upright
            info["width"], info["height"] = info["height"], info["width"]
            info["pixel_aspect"] = 1 / info["pixel_aspect"]
    am = re.search(rf"Stream #{stream}[^:\n]*: Audio:.*?,\s*(\d+)\s*Hz", text)
    if am:
        info["has_audio"] = True
        # Vorbis comments in Ogg belong to the selected stream, not the container.
        if select_audio and re.search(r"^Input #0, ogg,", text, re.MULTILINE):
            info["comment_stream"] = int(re.match(r"Stream #0:(\d+)", am[0])[1])
        info["sample_rate"] = int(am.group(1))
        line = text[am.start():].split("\n", 1)[0]
        info["audio_codec"] = re.search(r"Audio:\s*(\w+)", line).group(1)
        info["wav_codec"] = _wav_codec(info["audio_codec"], line)
        layout = re.search(r"Hz,\s*([^,]+)", line)
        layout = layout.group(1).strip() if layout else "stereo"
        info["channels"], info["channel_layout"] = _channel_layout(layout)
    return info


def _sdr(info):
    """The filter that brings an HDR picture to ordinary colours, or nothing for any other picture."""
    if not info["hdr"]:
        return ""
    # Some files only say that they are HDR. The conversion then needs the colours that HDR video has as a rule.
    named = "".join(f"setparams={name}," for name in info["hdr_missing"])
    return named + HDR_TO_SDR


def _stretched(info):
    """DV and DVD store pixels that are not square. Under 1% is only rounding, so leave those pictures alone."""
    return abs(info["pixel_aspect"] - 1) >= 0.01


def _shown_width(info):
    """The width that players show, for a picture of the stored height."""
    return round(info["width"] * info["pixel_aspect"]) if _stretched(info) else info["width"]


def _playback_rate(info):
    """Ignore placeholder clocks like 1000 fps in browser recordings."""
    return next((f for f in (info["tick_rate"], info["fps"]) if 1 <= f <= 120), 30)


def _square(info):
    """The filter that gives a picture square pixels in its shown shape, or nothing when it has them."""
    return f"scale={_shown_width(info)}:{info['height']}:flags=lanczos,setsar=1," if _stretched(info) else ""


def _picture(path, info):
    """Input arguments that keep a transparent WebM transparent: FFmpeg's own VP8 and VP9 decoders drop it."""
    decoder = {"vp8": "libvpx", "vp9": "libvpx-vp9"}.get(info["video_codec"]) if info["alpha"] else None
    return (["-c:v", decoder] if decoder else []) + ["-i", path]


def _png_props(path):
    with open(path, "rb") as f:
        head = f.read(24)
    w, h = struct.unpack(">II", head[16:24])
    return {"width": w, "height": h, "format": "png"}


def _even(n):
    n = max(2, int(round(n)))
    return n if n % 2 == 0 else n - 1


def _atempo_chain(factor):
    """Chain atempo filters since each stage supports [0.5, 100.0]."""
    parts = []
    f = float(factor)
    while f < 0.5:
        parts.append("atempo=0.5")
        f /= 0.5
    while f > 2.0:
        parts.append("atempo=2.0")
        f /= 2.0
    parts.append(f"atempo={f:.6f}")
    return ",".join(parts)


def _stretch(inp, info, factor, before="", same_length=False):
    """Play `factor` times as fast at the same pitch, after other filters that each end in a comma.

    atempo works in windows of about 50 ms. It starts with one that it leaves as it is, and is some windows short at the
    end. That does not matter in a long recording. A shorter one gets silence at its end that is cut off again, and smaller
    windows when it has only a few: atempo takes them from the sample rate, so it is told a lower one.
    """
    chain, samples = before + _atempo_chain(factor), _short_samples(inp, info, 10)
    if not samples:
        return chain
    rate = info["sample_rate"]
    window = 2 ** int(math.log2(max(16, samples / 8 / max(1, factor) ** 0.5)))
    if window * 24 < rate:
        chain = f"{before}asetrate={window * 24},{_atempo_chain(factor)},asetrate={rate}"
    return f"apad=pad_len={rate},{chain},atrim=end_sample={max(1, samples if same_length else round(samples / factor))}"


def _audio_out(path, fmt="wav"):
    info = _probe(path)
    return {"path": path, "format": fmt, "props": {"duration": round(info["duration"], 3),
                                                   "sample_rate": info["sample_rate"], "format": fmt}}


def _common_sound(infos):
    """The common rate, and for each clip the filter that brings it to the fullest layout and rate among them.
    Left alone, FFmpeg follows the first clip, so one mono voice note turns all the music after it mono and dull."""
    heard = [info for info in infos if info["has_audio"]] or infos
    if any(info["has_audio"] and not info.get("channel_layout") for info in heard):
        raise ValueError("unknown channel layout. Set the input speaker layout before combining these clips")
    fullest = max(heard, key=lambda info: info["channels"])
    layout = fullest.get("channel_layout", "mono")
    rate = max(info["sample_rate"] for info in heard)
    # FFmpeg would put a single channel on both sides 3 dB quieter. Both sides get it as loud as it is.
    return rate, [f"aresample={rate}," + (f"pan={layout}|c0=c0|c1=c0" if info["channels"] == 1 and fullest["channels"] == 2
                                          else f"aformat=channel_layouts={layout}") for info in infos]


def _video_out(path, fmt="mp4"):
    info = _probe(path)
    return {"path": path, "format": fmt, "props": {"width": info["width"], "height": info["height"],
                                                   "duration": round(info["duration"], 3),
                                                   "has_audio": info["has_audio"], "format": fmt}}


def _audio_filter(inp, af, out_dir, name="audio", *, codec=None):
    out = os.path.join(out_dir, f"{name}.wav")
    _run(["-i", inp, "-vn", "-af", af, "-c:a", codec or _probe(inp, select_audio=True)["wav_codec"], out])
    return _audio_out(out, "wav")


def _short_samples(inp, info, limit):
    """How many samples a sound of less than `limit` seconds has, or 0 when it is longer."""
    if info["duration"] > limit:
        return 0
    samples = len(subprocess.check_output([FFMPEG, "-v", "error", "-nostdin", "-i", inp, "-vn", "-t", str(limit + 0.01),
                                           "-ac", "1", "-f", "u8", "-"], stderr=subprocess.PIPE))
    return samples if samples < limit * info["sample_rate"] else 0


# Opus knows only these layouts. The 5.1 that films use, with side speakers, becomes the 5.1 with back speakers.
OPUS_SOUND = ["-af", "aformat=channel_layouts=mono|stereo|3.0|quad|5.0|5.1|6.1|7.1", "-c:a", "libopus"]


def _video_encode_args(fmt="mp4", crf=23, preset="fast"):
    if fmt == "webm":
        return ["-c:v", "libvpx-vp9", "-crf", str(crf), "-b:v", "0", "-cpu-used", "5"] + OPUS_SOUND
    extra = ["-movflags", "+faststart"] if fmt in ("mp4", "mov") else []
    return ["-c:v", "libx264", "-preset", preset, "-crf", str(crf), "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "128k"] + extra


# ---------------------------------------------------------------- the tracks of a video

TRACK = re.compile(r"\s*Stream #0:(\d+)(?:\[\w+\])?(?:\(([^)]*)\))?: (Video|Audio|Subtitle): (\w+)(.*)")
TRACK_FLAGS = ("default", "forced", "original", "comment", "dub", "hearing impaired", "visual impaired")
PICTURE_SUBTITLES = ("hdmv_pgs_subtitle", "dvd_subtitle", "dvb_subtitle", "xsub")      # only MKV holds these


@functools.lru_cache(maxsize=None)
def _readable_codecs():
    listed = subprocess.run([FFMPEG, "-hide_banner", "-codecs"], capture_output=True, text=True,
                            encoding="utf-8", errors="replace").stdout
    return frozenset(re.findall(r"^ D\S{5} (\w+)", listed, re.MULTILINE))


def _tracks(path):
    """The sound and subtitle tracks that belong to the first picture. A TV recording can hold other channels too."""
    text = subprocess.run([FFMPEG, "-hide_banner", "-i", path], capture_output=True, text=True,
                          encoding="utf-8", errors="replace").stderr
    channel, home, found = None, None, []
    for line in text.splitlines():
        if re.match(r"\s*(?:Program \d+|No Program)", line):
            channel = line.strip()
        track = TRACK.match(line)
        if not track:
            continue
        index, language, kind, codec, rest = track.groups()
        if kind == "Video":
            if home is None and "(attached pic)" not in rest:
                home = (channel,)
            continue
        found.append({"index": int(index), "language": language, "kind": kind, "codec": codec, "channel": channel,
                      "flags": [flag.replace(" ", "_") for flag in TRACK_FLAGS if f"({flag})" in rest]})
    ours = [track for track in found if home is None or track["channel"] == home[0]]
    return {"picture": "0:V:0" if home else "0:v:0", "sound": [t for t in ours if t["kind"] == "Audio"],
            "subtitles": [t for t in ours if t["kind"] == "Subtitle"]}


def _sounds(tracks):
    """The sound tracks FFmpeg can read. Newer iPhones add a spatial one that it cannot, next to an ordinary one."""
    if len(tracks["sound"]) < 2:
        return tracks["sound"]
    return [track for track in tracks["sound"] if track["codec"] in _readable_codecs()] or tracks["sound"][:1]


def _flags(kind, tracks):
    """Keep which track plays by default. FFmpeg would otherwise turn on subtitles that were off."""
    return [arg for n, track in enumerate(tracks)
            for arg in (f"-disposition:{kind}:{n}", "+".join(track["flags"]) or "0")]


def _keep_tracks(inp, fmt="mp4", *, picture=True, subtitles=True, copy_aac=False):
    """Output arguments that keep every sound and subtitle track the format can hold.

    They go after the encoder settings, and after the map of a filtered picture (then with picture=False).
    """
    tracks = _tracks(inp)
    sounds, captions = _sounds(tracks), []
    args = ["-map", tracks["picture"]] if picture else []
    for track in sounds:
        args += ["-map", f"0:{track['index']}"]
    if copy_aac:
        for n, track in enumerate(sounds):
            args += [f"-c:a:{n}", "copy"] if track["codec"] == "aac" else [f"-c:a:{n}", "aac", f"-b:a:{n}", "192k"]
    for track in tracks["subtitles"] if subtitles else []:
        codec = {"webm": "webvtt", "mkv": "copy"}.get(fmt, "mov_text")
        if track["codec"] in PICTURE_SUBTITLES:
            if fmt != "mkv":
                continue
        elif track["codec"] not in _readable_codecs():
            continue
        elif fmt == "mkv" and track["codec"] not in ("subrip", "ass", "webvtt"):
            codec = "srt"
        args += ["-map", f"0:{track['index']}", f"-c:s:{len(captions)}", codec]
        captions.append(track)
    if captions:
        if not any("default" in track["flags"] for track in sounds):
            sounds = [{**track, "flags": track["flags"] + ["default"] * (n == 0)} for n, track in enumerate(sounds)]
        args += _flags("a", sounds) + _flags("s", captions)
        if fmt == "mkv" and inp.lower().endswith(".mkv"):
            args += ["-map", "0:t?"]        # the fonts of styled subtitles
    return args


def _clock(seconds):
    ms = round(seconds * 1000)
    return f"{ms // 3600000:02}:{ms // 60000 % 60:02}:{ms // 1000 % 60:02},{ms % 1000:03}"


def _cut_subtitles(tracks, inp, start, end, folder):
    """The subtitles between two times, as (file, track). FFmpeg cannot do it: captions that are on screen at the
    start would move all others, and the last ones would run on after the end."""
    tracks = [t for t in tracks if t["codec"] in _readable_codecs() and t["codec"] not in PICTURE_SUBTITLES]
    if not tracks:
        return []
    whole = [os.path.join(folder, f"whole{n}.srt") for n in range(len(tracks))]
    _run(["-i", inp] + [arg for track, path in zip(tracks, whole)
                        for arg in ("-map", f"0:{track['index']}", "-c:s", "srt", path)])
    made = []
    for n, (track, path) in enumerate(zip(tracks, whole)):
        cues = []
        for a, b, words in re.findall(r"(\d+:\d\d:\d\d,\d+) --> (\d+:\d\d:\d\d,\d+)\n(.*?)(?=\n\n\d+\n\d+:\d\d:\d\d,|\s*\Z)",
                                      _read_subtitles(path), re.DOTALL):
            a, b = max(0.0, _parse_srt_time(a) - start), _parse_srt_time(b) - start
            b = min(b, end - start) if end else b
            if b - a >= 0.001:
                cues.append(f"{len(cues) + 1}\n{_clock(a)} --> {_clock(b)}\n{words}\n")
        if not cues:        # nobody speaks here, and FFmpeg refuses an empty file
            continue
        own = os.path.join(folder, str(n))
        os.mkdir(own)
        cut = os.path.join(own, "cut.srt")
        with open(cut, "w", encoding="utf-8", newline="\n") as f:
            f.write("\n".join(cues))
        made.append((_track_subtitles(cut, own), track))
    return made


def _name_lost_tracks(inp, outputs):
    """Say so when a video comes out with fewer tracks than it had. No sound at all is always asked for."""
    before = _tracks(inp)
    if len(before["sound"]) < 2 and not before["subtitles"]:
        return
    for output in outputs.values():
        if output.get("format") not in ("mp4", "mov", "mkv", "webm"):
            continue
        after, notes = _tracks(output["path"]), []
        for kind, name in (("sound", "sound"), ("subtitles", "subtitle")):
            had, has = len(before[kind]), len(after[kind])
            if has < had and (has or kind == "subtitles"):
                notes.append(f"The result has {has} of the {had} {name} track{'s' if had > 1 else ''}.")
        if notes:
            props = output.setdefault("props", {})
            props["warnings"] = [*props.get("warnings", []), *notes]


# ---------------------------------------------------------------- audio handlers

def _measured(value):
    """FFmpeg reports levels as text, and silence as -inf, which JSON cannot hold."""
    number = float(value) if value is not None else math.inf
    return number if math.isfinite(number) else None


def _loudnorm(inp, before=""):
    """What the loudness filter measures, after other filters that each end in a comma."""
    stderr = _run(["-i", inp, "-vn", "-af", f"{before}loudnorm=I=-16:TP=-1.5:LRA=11:print_format=json", "-f", "null", "-"])
    match = re.search(r"\{[^{}]*\"input_i\"[^{}]*\}", stderr, re.DOTALL)
    return json.loads(match.group(0)) if match else {}


def audio_analyze_loudness(inp, s, out_dir):
    parsed = _loudnorm(inp)
    data = {
        "integrated_lufs": _measured(parsed.get("input_i")),
        "true_peak_dbtp": _measured(parsed.get("input_tp")),
        "loudness_range_lu": _measured(parsed.get("input_lra")),
        "threshold_lufs": _measured(parsed.get("input_thresh")),
        "duration": round(_probe(inp)["duration"], 3),
    }
    path = os.path.join(out_dir, "loudness.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    return {"loudness": {"path": path, "format": "json", "props": data}}


def audio_analyze_mono_compatibility(inp, s, out_dir):
    info = _probe(inp)
    try:
        report = mono_compat.analyze(FFMPEG, inp, info["channels"], info["sample_rate"], s)
    except mono_compat.AnalysisError as exc:
        raise Stop(exc.code, str(exc), exc.fix) from exc
    path = os.path.join(out_dir, "mono-compatibility.json")
    with open(path, "w", encoding="utf-8") as stream:
        json.dump(report, stream, indent=2, allow_nan=False)
    return {"report": {"path": path, "format": "json", "props": {
        "warning_intervals": report["summary"]["warning_intervals"]}}}


def audio_analyze_clipping(inp, s, out_dir):
    """Scan decoded samples at their native rate, keeping runs across read boundaries."""
    info = _probe(inp)
    channels, rate = info["channels"], info["sample_rate"]
    if not channels or not rate:
        raise Stop("audio.unknown-layout", "Cannot read the channel count or sample rate",
                   "Export the recording as a WAV file and try again.")
    threshold_db = float(s.get("threshold_db", -0.1))
    threshold = 10 ** (threshold_db / 20)
    # Integer PCM has one more negative code than positive. A recorder
    # pinned at the top code never reaches +1.0 after normalization.
    pcm = re.fullmatch(r"pcm_[su](8|16|24|32)(?:le|be)?", info["audio_codec"] or "")
    positive = threshold
    if pcm and threshold_db == 0:
        bits = int(pcm[1])
        positive = 1 - 2 ** (1 - bits)
    minimum = int(s.get("min_samples", 3))
    starts = [0] * channels
    signs = [0] * channels
    events = []
    totals = [{"channel": ch + 1, "runs": 0, "samples": 0, "longest_run": 0}
              for ch in range(channels)]
    count = 0

    def finish(channel, end):
        nonlocal count
        begin = starts[channel]
        if not signs[channel] or end - begin < minimum:
            return
        count += 1
        stats = totals[channel]
        stats["runs"] += 1
        stats["samples"] += end - begin
        stats["longest_run"] = max(stats["longest_run"], end - begin)
        # A long square wave can produce millions of candidates.
        if len(events) < 10000:
            events.append({"channel": channel + 1, "start": begin / rate, "end": end / rate,
                           "start_sample": begin, "samples": end - begin,
                           "polarity": "positive" if signs[channel] > 0 else "negative"})

    frame = struct.Struct(f"<{channels}d")
    command = [FFMPEG, "-nostdin", "-v", "error", "-i", inp, "-map", "0:a:0",
               "-c:a", "pcm_f64le", "-f", "f64le", "pipe:1"]
    position = 0
    # Keep diagnostics separate from the sample pipe without blocking on stderr.
    with tempfile.TemporaryFile() as errors:
        with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=errors) as decoder:
            while chunk := decoder.stdout.read(frame.size * 8192):
                for values in frame.iter_unpack(chunk):
                    for ch, value in enumerate(values):
                        sign = 1 if value >= positive else -1 if value <= -threshold else 0
                        if sign != signs[ch]:
                            finish(ch, position)
                            signs[ch] = sign
                            starts[ch] = position
                    position += 1
            if decoder.wait():
                errors.seek(0)
                raise RuntimeError(errors.read(2048).decode("utf-8", errors="replace"))
    for ch in range(channels):
        finish(ch, position)
    events.sort(key=lambda event: (event["start_sample"], event["channel"]))
    report = {"sample_rate": rate, "channels": channels, "threshold_db": threshold_db,
              "min_samples": minimum, "count": count, "truncated": count > len(events),
              "channel_stats": totals, "events": events}
    path = os.path.join(out_dir, "clipping.json")
    with open(path, "w", encoding="utf-8") as stream:
        json.dump(report, stream, indent=2)
    return {"report": {"path": path, "format": "json", "props": {"count": count}}}


def audio_analyze_silence(inp, s, out_dir):
    thr = float(s.get("threshold_db", -40))
    dur = float(s.get("min_duration", 0.25))
    stderr = _run(["-i", inp, "-af", f"silencedetect=noise={thr}dB:d={dur}", "-f", "null", "-"])
    silences = []
    cur_start = None
    for line in stderr.splitlines():
        ms = re.search(r"silence_start:\s*([0-9.eE+-]+)", line)
        if ms:
            cur_start = float(ms.group(1))
        me = re.search(r"silence_end:\s*([0-9.eE+-]+)\s*\|\s*silence_duration:\s*([0-9.eE+-]+)", line)
        if me:
            end_t, d_t = float(me.group(1)), float(me.group(2))
            silences.append({"start": round(cur_start if cur_start is not None else max(0.0, end_t - d_t), 4),
                             "end": round(end_t, 4), "duration": round(d_t, 4)})
            cur_start = None
    if cur_start is not None:
        total = _probe(inp)["duration"]
        silences.append({"start": round(cur_start, 4), "end": round(total, 4), "duration": round(max(0.0, total - cur_start), 4)})
    data = {"count": len(silences), "silences": silences}
    path = os.path.join(out_dir, "silences.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    return {"silences": {"path": path, "format": "json", "props": {"count": len(silences)}}}


def audio_analyze_spectrogram(inp, s, out_dir):
    w, h = int(s.get("width", 800)), int(s.get("height", 400))
    legend = 1 if s.get("legend", True) else 0
    out = os.path.join(out_dir, "spectrogram.png")
    vf = f"showspectrumpic=s={w}x{h}:legend={legend},scale={w}:{h}"
    _run(["-i", inp, "-lavfi", vf, "-frames:v", "1", out])
    return {"image": {"path": out, "format": "png", "props": _png_props(out)}}


def audio_analyze_waveform(inp, s, out_dir):
    w, h = int(s.get("width", 800)), int(s.get("height", 240))
    color = _hex(s.get("color", "#7C5CFF"), "color")
    out = os.path.join(out_dir, "waveform.png")
    _run(["-i", inp, "-lavfi", f"showwavespic=s={w}x{h}:colors=0x{color}", "-frames:v", "1", out])
    return {"image": {"path": out, "format": "png", "props": _png_props(out)}}


def _transcript_words(path, length):
    """The words of a transcript as (text, start, end). It must belong to this recording."""
    try:
        with open(path, "rb") as f:
            data = json.load(f)
        words = [(word["text"], word["start"], word["end"]) for part in data["segments"] for word in part["words"]]
        for text, start, end in words:
            if not isinstance(text, str) or not all(type(t) in (int, float) and math.isfinite(t) for t in (start, end)):
                raise ValueError("a word needs a text and two times")
            if not 0 <= start <= end:
                raise ValueError("a word ends before it starts")
        last = max([end for _, _, end in words], default=0)
        whole = data.get("duration", length)
        fits = last <= length + 0.5 and abs(whole - length) <= 0.5
    except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError, RecursionError):
        raise Stop("audio.no-transcript", "the transcript has no words with their times",
                   "make it with audio.transcribe.speech from this same recording") from None
    if not fits:
        raise Stop("audio.other-transcript", f"the transcript covers {max(last, whole):.1f} s but the recording "
                   f"lasts {length:.1f} s, so its times would hide the wrong moments",
                   "make a new transcript of this recording with audio.transcribe.speech")
    return words


def audio_edit_bleep(inp, s, out_dir, transcript=None):
    info = _probe(inp)
    if not info["has_audio"]:
        raise Stop("audio.no-sound", "no sound was found in this file", "give a file that has sound")
    wanted = bleeps.terms(str(s.get("words", "")))
    empty = [term for term, pattern in wanted if pattern is None]
    if empty:
        raise Stop("audio.unclear-words", f"{empty[0]!r} holds no letter or number, so it would fit any word",
                   "write out at least a part of the word, such as damn*")
    try:
        times = bleeps.moments(str(s.get("times", "")))
    except ValueError as exc:
        raise Stop("audio.unclear-times", str(exc), "write times as start-end, such as 12.5-13.2, 1:04-1:05.5") from None
    if not transcript and (wanted or not times):
        raise Stop("audio.no-transcript", "finding words needs a transcript of the recording",
                   "make one with audio.transcribe.speech and give it as transcript, or give the moments as times")
    out = os.path.join(out_dir, "audio.wav")
    done = False
    _run(["-i", inp, "-map", "0:a:0", "-c:a", info["wav_codec"], "-rf64", "auto", out])
    try:
        with open(out, "r+b") as file:
            wav = bleeps.Wav(file, info["wav_codec"])
            length = wav.frames / wav.rate
            late = next((start for start, _ in times if start >= length), None)
            if late is not None:
                raise Stop("audio.unclear-times", f"{late:g} s is past the end of the recording ({length:.2f} s)",
                           "check the times")
            words = _transcript_words(transcript, length) if transcript else []
            found, missing = bleeps.find([word[0] for word in words], wanted)
            if not found and not times:
                raise Stop("audio.nothing-to-hide", "none of the words were found in the transcript" if wanted else
                           "no words or times to hide were given, and the transcript has no word written with stars",
                           "look in the transcript for how the word is spelled, use a star for its endings, or give times")
            margin = float(s.get("margin", 0.05))
            hidden = bleeps.merge(
                [(max(0.0, words[i][1] - margin), min(length, words[i][2] + margin), [words[i][0]]) for i in found]
                + [(start, min(length, end), []) for start, end in times])
            spans = [wav.span(start, end) for start, end, _ in hidden]
            bleeps.hide(wav, spans, int(s.get("pitch", 1000)) if s.get("sound", "beep") == "beep" else None,
                        float(s.get("volume", -3)))
            data = {"count": len(spans), "seconds": round(sum(b - a for a, b in spans) / wav.rate, 3), "hidden": [
                {"start": round(a / wav.rate, 4), "end": round(b / wav.rate, 4), "words": " ".join(texts)}
                for (a, b), (_, _, texts) in zip(spans, hidden)], "not_found": missing}
        done = True
    finally:
        if not done:
            os.remove(out)
    report = os.path.join(out_dir, "report.json")
    with open(report, "w", encoding="utf-8", newline="\n") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")
    return {"audio": _audio_out(out), "report": {"path": report, "format": "json", "props": {
        "format": "json", "count": data["count"], "seconds": data["seconds"], "not_found": len(missing)}}}


def audio_edit_fade(inp, s, out_dir):
    fi, fo = float(s.get("fade_in", 0.25)), float(s.get("fade_out", 0.25))
    curve = s.get("curve", "tri")
    dur = _probe(inp)["duration"]
    filters = []
    if fi > 0:
        filters.append(f"afade=t=in:st=0:d={fi}:curve={curve}")
    if fo > 0:
        fo = min(fo, dur) if dur > 0 else fo        # a fade longer than the sound would be cut off before it is silent
        st = max(0.0, dur - fo)
        filters.append(f"afade=t=out:st={st:.4f}:d={fo}:curve={curve}")
    af = ",".join(filters) if filters else "anull"
    return {"audio": _audio_filter(inp, af, out_dir)}


def audio_edit_pitch_shift(inp, s, out_dir):
    semi = float(s.get("semitones", 2))
    info = _probe(inp, select_audio=True)
    sr = info["sample_rate"] or 44100
    ratio = 2.0 ** (semi / 12.0)
    af = _stretch(inp, info, 1.0 / ratio, f"asetrate={sr * ratio:.2f},aresample={sr},", same_length=True)
    return {"audio": _audio_filter(inp, af, out_dir, codec=info["wav_codec"])}


def audio_edit_remove_silence(inp, s, out_dir):
    thr = float(s.get("threshold_db", -45))
    dur = float(s.get("min_duration", 0.3))
    af = f"silenceremove=start_periods=1:start_threshold={thr}dB:stop_periods=-1:stop_duration={dur}:stop_threshold={thr}dB"
    out = _audio_filter(inp, af, out_dir)
    if not out["props"]["duration"]:
        # The duration is reported to hundredths. Count one byte per sample, even for floating-point WAVs.
        samples = subprocess.check_output([FFMPEG, "-v", "error", "-nostdin", "-i", out["path"],
                                           "-t", "0.01", "-ac", "1", "-f", "u8", "-"], stderr=subprocess.PIPE)
        if not samples:
            os.remove(out["path"])
            raise ValueError(f"nothing in this recording is louder than {thr:g} dB, so nothing would be left. Lower threshold_db")
        out["props"]["duration"] = len(samples) / out["props"]["sample_rate"]
    return {"audio": out}


def audio_edit_tempo(inp, s, out_dir):
    factor = float(s.get("factor", 1.25))
    info = _probe(inp, select_audio=True)
    return {"audio": _audio_filter(inp, _stretch(inp, info, factor), out_dir, codec=info["wav_codec"])}


def _trim_times(inp, s):
    start = float(s.get("start", 0.0))
    end = float(s.get("end", 1.0))
    if end and end <= start:
        raise ValueError("end must be greater than start or 0 to keep the remainder")
    duration = _probe(inp)["duration"]
    if duration and start >= duration:
        raise ValueError(f"start ({start}s) is past the end of the input ({duration:.2f}s)")
    return start, end


def audio_edit_trim(inp, s, out_dir):
    start, end = _trim_times(inp, s)
    out = os.path.join(out_dir, "audio.wav")
    args = ["-i", inp, "-vn", "-ss", str(start)]
    if end > start:
        args += ["-to", str(end)]
    args += ["-c:a", _probe(inp)["wav_codec"], out]
    _run(args)
    return {"audio": _audio_out(out, "wav")}


def audio_effects_distort(inp, s, out_dir):
    mode = s.get("mode", "softclip")
    amt = float(s.get("amount", 0.5))
    if mode == "bitcrush":
        bits = max(2, min(14, round(14 - amt * 10)))
        af = f"acrusher=bits={bits}:mode=log:aa=1"
    else:
        gain = 1.0 + amt * 6.0
        af = f"volume={gain:.2f},asoftclip=type=tanh"
    return {"audio": _audio_filter(inp, af, out_dir)}


def _limit_peaks(codec):
    """A floating-point WAV can store values above full scale without clipping."""
    return "" if codec.startswith("pcm_f") else ",alimiter=limit=1:level=0:latency=1"


def _repeats(inp, af, out_dir):
    """Lay copies of a sound over itself without cutting off the peaks. aecho does that above full scale even in
    floating point, so it works on a quiet copy. Whole numbers cannot store more than full scale either."""
    codec = _probe(inp, select_audio=True)["wav_codec"]
    return _audio_filter(inp, f"volume={1 / 64}:precision=double,{af},volume=64:precision=double{_limit_peaks(codec)}",
                         out_dir, codec=codec)


def audio_effects_echo(inp, s, out_dir):
    delay = int(s.get("delay_ms", 250))
    decay = float(s.get("decay", 0.4))
    return {"audio": _repeats(inp, f"aecho=0.8:0.88:{delay}:{decay}", out_dir)}


def audio_effects_modulate(inp, s, out_dir):
    eff = s.get("effect", "chorus")
    d = float(s.get("depth", 0.5))
    table = {
        "chorus": f"chorus=0.7:0.9:40|55:0.4|0.32:0.25|0.4:{d * 2:.2f}|{d * 2.5:.2f}",
        "flanger": f"flanger=delay=5:depth={max(0.5, d * 8):.2f}:regen=20:width=71:speed=0.5",
        "phaser": f"aphaser=in_gain=0.7:out_gain=0.8:delay=3.0:decay={max(0.1, d * 0.6):.2f}:speed=0.5",
        "tremolo": f"tremolo=f=5.0:d={d:.2f}",
        "vibrato": f"vibrato=f=5.0:d={d:.2f}",
    }
    return {"audio": (_repeats if eff == "chorus" else _audio_filter)(inp, table[eff], out_dir)}


def audio_effects_reverb(inp, s, out_dir):
    room = s.get("room", "medium")
    wet = float(s.get("wet", 0.35))
    delays = {"small": "35|55|75", "medium": "60|105|160|220", "hall": "95|160|245|340"}[room]
    decays = {"small": f"{wet:.2f}|{wet * 0.7:.2f}|{wet * 0.45:.2f}",
              "medium": f"{wet:.2f}|{wet * 0.75:.2f}|{wet * 0.5:.2f}|{wet * 0.3:.2f}",
              "hall": f"{wet:.2f}|{wet * 0.8:.2f}|{wet * 0.6:.2f}|{wet * 0.4:.2f}"}[room]
    return {"audio": _repeats(inp, f"aecho=0.8:0.9:{delays}:{decays}", out_dir)}


def audio_format_channels(inp, s, out_dir):
    ch = int(s.get("channels", 1))
    out = os.path.join(out_dir, "audio.wav")
    # For 32-bit recordings FFmpeg adds the channels up without making room for the sum, so say that 1 is the loudest.
    mix = f"aresample=out_chlayout={'mono' if ch == 1 else 'stereo'}:rematrix_maxval=1"
    info = _probe(inp)
    if ch == 2 and info["channels"] == 1:
        # FFmpeg would put a single channel on both sides 3 dB quieter. Both sides get it as loud as it is.
        mix = "pan=stereo|c0=c0|c1=c0"
    _run(["-i", inp, "-vn", "-af", mix, "-ac", str(ch), "-c:a", info["wav_codec"], out])
    return {"audio": _audio_out(out, "wav")}


AUDIO_CODECS = {
    "wav": ("pcm_s16le", False),
    "flac": ("flac", False),
    "mp3": ("libmp3lame", True),
    "ogg": ("libvorbis", True),
    "opus": ("libopus", True),
    "m4a": ("aac", True),
}


def _audio_codec(fmt, inp):
    codec, lossy = AUDIO_CODECS[fmt]
    return (_probe(inp)["wav_codec"] if fmt == "wav" else codec), lossy


def _ogg_rate(inp, codec):
    """The bundled Vorbis encoder accepts rates through 50 kHz. Resample only higher rates."""
    if codec != "libvorbis":
        return []
    rate = _probe(inp, select_audio=True)["sample_rate"]
    return ["-ar", "48000"] if rate > 50000 else []


def _encode_lossy(args, codec, bitrate, out, after=()):
    try:
        _run(args + ["-b:a", bitrate, out, *after])
    except RuntimeError:
        # These refuse bitrates that are too high for the sample rate or channel count: step down.
        if codec not in ("libvorbis", "libopus") or not bitrate.endswith("k") or float(bitrate[:-1]) <= 32:
            raise
        _encode_lossy(args, codec, f"{int(float(bitrate[:-1]) * 0.75)}k", out, after)


def audio_format_convert(inp, s, out_dir):
    fmt = s.get("format", "mp3")
    bitrate = str(s.get("bitrate", "192k"))
    codec, lossy = _audio_codec(fmt, inp)
    out = os.path.join(out_dir, f"audio.{fmt}")
    args = ["-i", inp, "-vn"] + (OPUS_SOUND if codec == "libopus" else ["-c:a", codec]) + _ogg_rate(inp, codec)
    if lossy:
        _encode_lossy(args, codec, bitrate, out)
    else:
        _run(args + [out])
    return {"audio": _audio_out(out, fmt)}


def audio_format_resample(inp, s, out_dir):
    sr = int(s.get("sample_rate", 44100))
    return {"audio": _audio_filter(inp, f"aresample={sr}", out_dir)}


def audio_master_compress(inp, s, out_dir):
    thr = 10.0 ** (float(s.get("threshold_db", -18)) / 20.0)
    ratio = float(s.get("ratio", 4))
    atk = float(s.get("attack_ms", 20))
    rel = float(s.get("release_ms", 250))
    af = f"acompressor=threshold={thr:.5f}:ratio={ratio}:attack={atk}:release={rel}"
    return {"audio": _audio_filter(inp, af, out_dir)}


def audio_master_eq(inp, s, out_dir):
    parts = []
    hp = int(s.get("highpass_hz", 80))
    lp = int(s.get("lowpass_hz", 0))
    bass = float(s.get("bass_db", 0))
    treble = float(s.get("treble_db", 0))
    if hp > 0:
        parts.append(f"highpass=f={hp}")
    if lp > 0:
        parts.append(f"lowpass=f={lp}")
    if bass != 0:
        parts.append(f"bass=g={bass}")
    if treble != 0:
        parts.append(f"treble=g={treble}")
    af = ",".join(parts) if parts else "anull"
    return {"audio": _audio_filter(inp, af, out_dir)}


def audio_master_limit(inp, s, out_dir):
    ceiling = max(0.0625, min(1.0, 10.0 ** (float(s.get("ceiling_db", -1.0)) / 20.0)))
    return {"audio": _audio_filter(inp, f"alimiter=limit={ceiling:.5f}:level=disabled:latency=1", out_dir)}


def audio_master_normalize(inp, s, out_dir):
    target = float(s.get("target_lufs", -16.0))
    tp = float(s.get("true_peak_db", -1.5))
    lra = float(s.get("lra", 11.0))
    # loudnorm resamples to 192 kHz internally, so put the input rate back.
    info = _probe(inp, select_audio=True)
    af = f"loudnorm=I={target}:TP={tp}:LRA={lra},aresample={info['sample_rate']}"
    samples = _short_samples(inp, info, 0.4)
    if samples:
        # Loudness is measured over 0.4 seconds. Repeat a shorter sound for a second, only to measure it, and turn the
        # sound itself up or down. Its highest peak is measured without repeats, which can add a jump where they meet.
        level = _loudnorm(inp, f"aloop=loop=-1:size={samples},atrim=duration=1,")["input_i"]
        peak = _loudnorm(inp, "apad=pad_dur=1,")["input_tp"]
        # Below the loudness gate there is no measured level. Raising the noise floor to the peak limit is audible.
        gain = min(target - float(level), tp - float(peak)) if math.isfinite(float(level)) else 0
        af = f"volume={gain:.4f}dB:precision=double"
    return {"audio": _audio_filter(inp, af, out_dir, codec=info["wav_codec"])}


def _pan_surround(layout, pan):
    """Turn down the speakers on one side. The ones in the middle and every channel stay."""
    layouts = subprocess.run([FFMPEG, "-hide_banner", "-layouts"], capture_output=True, text=True).stdout
    names = re.search(rf"^{re.escape(layout or '')}\s+(\w+(?:\+\w+)+)\s*$", layouts, re.MULTILINE)
    if not names:
        raise Stop("audio.unnamed-speakers", "the left and right speakers could not be identified for this channel layout",
                   "make it stereo with audio.format.channels first, or leave pan at 0")
    gains = {"L": 1 - max(0.0, pan), "R": 1 + min(0.0, pan)}
    # FL, BL and SL are on the left. So is FLC, left of the center.
    # The pan filter reads LFE2 as LFE. Address the speakers by index
    # in the order given by FFmpeg, using their names only for the gains.
    speakers = names[1].split("+")
    return f"pan={layout}|" + "|".join(
        f"c{i}={gains.get(name.rstrip('C')[-1:], 1):.3f}*c{i}" for i, name in enumerate(speakers))


def audio_mix_volume(inp, s, out_dir):
    gain = float(s.get("gain_db", 3.0))
    pan = float(s.get("pan", 0.0))
    parts = [f"volume={gain}dB:precision=double"]
    info = _probe(inp, select_audio=True)
    if pan != 0.0:
        if info["channels"] == 1:
            # FFmpeg would put a single channel on both sides 3 dB quieter. Both sides start as loud as it is.
            parts.append("pan=stereo|c0=c0|c1=c0")
        # stereotools would mix surround sound down to stereo
        parts.append(_pan_surround(info["channel_layout"], pan) if info["channels"] > 2 else f"stereotools=balance_out={pan:.3f}")
    return {"audio": _audio_filter(inp, ",".join(parts), out_dir, codec=info["wav_codec"])}


def audio_restore_declick(inp, s, out_dir):
    thr = float(s.get("threshold", 2.0))
    return {"audio": _audio_filter(inp, f"adeclick=t={thr}", out_dir)}


def audio_restore_dehum(inp, s, out_dir):
    base = int(s.get("frequency", 60))
    harmonics = int(s.get("harmonics", 4))
    af = ",".join(f"bandreject=f={base * k}:width_type=q:w=30" for k in range(1, harmonics + 1))
    return {"audio": _audio_filter(inp, af, out_dir)}


def audio_restore_denoise(inp, s, out_dir):
    nr = float(s.get("reduction_db", 12))
    nf = float(s.get("noise_floor_db", -50))
    late = 2 * (_probe(inp)["sample_rate"] // 80)  # samples: afftdn works in windows and lets the sound out this much later
    af = f"apad=pad_len={late},afftdn=nr={nr}:nf={nf},atrim=start_sample={late},asetpts=PTS-STARTPTS"
    return {"audio": _audio_filter(inp, af, out_dir)}


def audio_synthesize_tone(spec_path, s, out_dir):
    with open(spec_path, "rb") as f:
        overrides = json.load(f)
    if not isinstance(overrides, dict):
        raise ValueError("tone spec must be a JSON object")
    wf = str(overrides.get("waveform", s.get("waveform", "sine")))
    if wf not in ("sine", "white", "pink", "brown", "silence"):
        raise ValueError(f"invalid waveform {wf!r}")
    freq = float(overrides.get("frequency", s.get("frequency", 440)))
    dur = float(overrides.get("duration", s.get("duration", 1.0)))
    sr = int(overrides.get("sample_rate", s.get("sample_rate", 44100)))
    if not 0.1 <= dur <= 300:
        raise ValueError("duration must be between 0.1 and 300 seconds")
    if not 20 <= freq <= 20000:
        raise ValueError("frequency must be between 20 and 20000 Hz")
    if not 8000 <= sr <= 96000:
        raise ValueError("sample_rate must be between 8000 and 96000 Hz")

    if wf == "sine":
        src = f"sine=frequency={freq}:sample_rate={sr}:duration={dur}"
    elif wf == "silence":
        src = f"anullsrc=r={sr}:cl=mono"
    else:
        src = f"anoisesrc=color={wf}:sample_rate={sr}:duration={dur}:amplitude=0.3:seed=0"
    out = os.path.join(out_dir, "tone.wav")
    args = ["-f", "lavfi", "-i", src]
    if wf == "silence":
        args += ["-t", str(dur)]
    args += ["-c:a", "pcm_s16le", out]
    _run(args)
    return {"audio": _audio_out(out, "wav")}


# ---------------------------------------------------------------- video & subtitle handlers

def _scene_cuts(inp, threshold):
    filters = (f"scale=320:180,format=yuv420p,settb=AVTB,scdet=threshold={threshold},"
               "metadata=add:key=lavfi.scd.time:value=start:enable='not(n)',"
               r"metadata=print:key=lavfi.scd.time:file='pipe\:2'")
    stderr = _run(["-loglevel", "error", "-xerror", "-abort_on", "empty_output",
                   "-reinit_filter", "0", "-i", inp, "-map", "0:V:0", "-vf", filters, "-f", "null", "-"])
    frames = re.findall(r"pts:(-?\d+).*\nlavfi\.scd\.time=(\S+)", stderr)
    if not frames or frames[0][1] != "start":
        raise RuntimeError("Missing timestamp for the first video frame")
    start_us = int(frames[0][0])
    return [(int(pts) - start_us) / 1_000_000 for pts, tag in frames if tag != "start"]


def video_analyze_shot_overlap(inp, s, out_dir, following):
    report = shot_overlap.compare(FFMPEG, inp, following, int(s.get("window", 24)), float(s.get("tolerance", 4)))
    path = os.path.join(out_dir, "shot-overlap.json")
    with open(path, "w", encoding="utf-8") as stream:
        json.dump(report, stream, indent=2)
    return {"report": {"path": path, "format": "json", "props": {"status": report["status"]}}}


def video_analyze_detect_scenes(inp, s, out_dir):
    cuts = _scene_cuts(inp, float(s.get("threshold", 10)))
    path = os.path.join(out_dir, "cuts.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"count": len(cuts), "cuts_seconds": cuts}, f, indent=2)
    return {"cuts": {"path": path, "format": "json", "props": {"count": len(cuts)}}}


def _edit_video_info(path):
    info = _probe(path, exclude_cover_art=True)
    if not info["has_video"]:
        raise Stop("video.no-picture", "The edit needs a video stream", "Choose a file with a moving picture")
    stderr = _run(["-copyts", "-start_at_zero", "-i", path, "-map", "0:V:0",
                   "-vf", "showinfo", "-frames:v", "1", "-f", "null", "-"])
    rate = re.search(r"config in time_base: (\d+/\d+), frame_rate: (\d+/\d+)", stderr)
    first = re.search(r"n:\s*0\s+pts:\s*(-?\d+)\s+pts_time:[^\n]*?sar:(\d+/\d+) s:(\d+)x(\d+)", stderr)
    if not rate or not first:
        raise Stop("video.edit-timing", "The video frame timing could not be read", "Convert the video to MP4 and retry")
    ticks, fps = map(Fraction, rate.groups())
    pts, sar, width, height = first.groups()
    width, height = int(width), int(height)
    # Measure the decoded video clock independently of any longer audio stream.
    # A resolution change must not restart the clock at the last sequence.
    timing = _run(["-loglevel", "error", "-xerror", "-reinit_filter", "0", "-i", path, "-map", "0:V:0",
                   "-vf", "settb=AVTB,setpts=PTS-STARTPTS", "-enc_time_base", "filter", "-fps_mode", "passthrough",
                   "-progress", "pipe:2", "-f", "null", "-"])
    progress = re.findall(r"^out_time_us=(\d+)$", timing, re.MULTILINE)
    if not progress or not int(progress[-1]) or fps <= 0:
        raise Stop("video.edit-timing", "The video has no usable duration or frame rate", "Convert the video to MP4 and retry")
    frames = re.findall(r"^frame=(\d+)$", timing, re.MULTILINE)
    return {**info, "width": width, "height": height, "rate": fps, "frame_count": int(frames[-1]) if frames else None,
            "aspect": Fraction(width, height) * (Fraction(sar) or 1),
            "start": int(pts) * ticks, "duration": int(progress[-1]) / 1_000_000}


def _edit_color_samples(path, info):
    filters = _sdr(info) + "select='isnan(prev_selected_t)+gte(t-prev_selected_t,0.5)',scale=16:16,format=rgb24"
    result = subprocess.run(
        [FFMPEG, "-hide_banner", "-loglevel", "error", "-nostdin", "-xerror",
         "-i", path, "-map", "0:V:0", "-vf", filters, "-fps_mode", "passthrough",
         "-c:v", "rawvideo", "-threads:v", "1", "-f", "rawvideo", "-"],
        capture_output=True,
    )
    if result.returncode or not result.stdout:
        raise Stop("video.edit-color", "The video color could not be sampled", "Check that the video decodes correctly")
    return result.stdout


def _edit_audio_clock(info, rate):
    return f"asetpts=PTS-({info['start']})/TB,aresample={rate}:async=1:first_pts=0"


def _edit_audio_profile(path, info):
    window = 0.05
    levels = []
    if info["has_audio"]:
        duration = info["duration"]
        filters = (_edit_audio_clock(info, 16000) + f",apad=whole_dur={duration},atrim=duration={duration},"
                   "asetnsamples=n=800:p=0,astats=metadata=1:reset=1,"
                   r"ametadata=print:key=lavfi.astats.Overall.RMS_level:file='pipe\:2'")
        stderr = _run(["-loglevel", "error", "-xerror", "-copyts", "-start_at_zero", "-i", path,
                       "-map", "0:a:0", "-af", filters, "-f", "null", "-"])
        levels = [_measured(value) for value in re.findall(r"lavfi\.astats\.Overall\.RMS_level=(\S+)", stderr)]
    return edits.audio_profile(levels, window)


def _quality_score(value):
    score = float(value)
    return None if score == math.inf else score


def _quality_frame_scores(path, key):
    field = re.compile(rf"\b{key}:(\S+)")
    with open(path, encoding="utf-8") as stream:
        return [_quality_score(field.search(line)[1]) for line in stream]


def video_analyze_compare_quality(inp, s, out_dir):
    video = os.path.abspath(inp)
    reference = os.path.abspath(s.get("reference") or inp)
    for label, path in (("Input", video), ("Reference", reference)):
        info = _probe(path, exclude_cover_art=True) if os.path.isfile(path) else {}
        if not info.get("has_video"):
            raise Stop("video.no-video", f"{label} has no readable video stream",
                       f"Choose a {label.lower()} file with a video stream")

    width, height = info["width"], info["height"]
    if min(width, height) < 32:
        raise Stop("video.reference-too-small", "The reference must be at least 32 by 32 pixels",
                   "Use a larger reference, or resize the input before comparing it with itself")
    normalize = (f"settb=AVTB,setpts=PTS-STARTPTS,scale={width}:{height}:flags=bicubic,"
                 "format=yuv420p,setsar=1,split=3")
    sync = "shortest=1:repeatlast=0:ts_sync_mode=nearest"
    per_frame = s.get("include_per_frame", False)
    psnr_log = ":stats_file=psnr.log" if per_frame else ""
    ssim_log = ":stats_file=ssim.log" if per_frame else ""
    graph = (
        f"[0:V:0]{normalize}[v0][v1][v2];[1:V:0]{normalize}[r0][r1][r2];"
        f"[v0][r0]libvmaf={sync}:n_threads=1:log_fmt=json:log_path=vmaf.json[vmaf];"
        f"[v1][r1]psnr={sync}{psnr_log}[psnr];[v2][r2]ssim={sync}{ssim_log}[ssim]"
    )
    with tempfile.TemporaryDirectory(dir=out_dir) as work:
        log = _run(["-xerror", "-i", video, "-i", reference, "-filter_complex", graph,
                    "-map", "[vmaf]", "-map", "[psnr]", "-map", "[ssim]",
                    "-fps_mode", "passthrough", "-f", "null", "-"], cwd=work)
        scores = os.path.join(work, "vmaf.json")
        if not os.path.isfile(scores) or not os.path.getsize(scores):
            # libvmaf can refuse the pictures while FFmpeg still exits with status 0. The one in the macOS build
            # refuses a side of 32 pixels, as libvmaf 3.0 and 3.1 do.
            if re.search(rf"^libvmaf ERROR \w+: invalid size \({width}x{height}\)", log, re.M):
                raise Stop("video.reference-too-small",
                           f"This FFmpeg cannot score a reference of {width} by {height} pixels",
                           "Use a reference more than 32 pixels wide and more than 32 pixels high, or resize the "
                           "input before comparing it with itself")
            raise RuntimeError("libvmaf wrote no report: " + "\n".join(log.strip().splitlines()[-8:]))
        with open(scores, encoding="utf-8") as stream:
            vmaf = json.load(stream)
        frames = vmaf["frames"]
        if not frames:
            raise Stop("video.no-comparison-frames", "No video frames could be compared",
                       "Choose clips with decodable video frames")
        report = {
            "vmaf": vmaf["pooled_metrics"]["vmaf"]["mean"],
            "psnr": _quality_score(re.search(r"PSNR .*?average:(\S+)", log)[1]),
            "ssim": _quality_score(re.search(r"SSIM .*?All:(\S+)", log)[1]),
            "frame_count": len(frames),
        }
        if per_frame:
            psnr = _quality_frame_scores(os.path.join(work, "psnr.log"), "psnr_avg")
            ssim = _quality_frame_scores(os.path.join(work, "ssim.log"), "All")
            report["per_frame"] = [
                {"frame": frame["frameNum"], "vmaf": frame["metrics"]["vmaf"], "psnr": p, "ssim": q}
                for frame, p, q in zip(frames, psnr, ssim, strict=True)
            ]

    path = os.path.join(out_dir, "compare-quality.json")
    with open(path, "w", encoding="utf-8") as stream:
        json.dump(report, stream, indent=2, allow_nan=False)
    return {"report": {"path": path, "format": "json", "props": {"frame_count": len(frames)}}}


def video_analyze_edit_blueprint(inp, s, out_dir):
    info = _edit_video_info(inp)
    duration = info["duration"]
    threshold = float(s.get("threshold", 10))
    video = {"width": info["width"], "height": info["height"], "fps": edits.ratio(info["rate"]),
             "aspect_ratio": edits.ratio(info["aspect"])}
    try:
        rate, _, _, _ = edits.render_geometry(video)
        cuts = sorted({cut for cut in _scene_cuts(inp, threshold) if 0 < cut < duration})
        timing = edits.timing_on_grid(duration, cuts, rate)
    except ValueError as exc:
        raise Stop("video.edit-reference-limit", f"Cannot create a renderable blueprint: {exc}",
                   "Choose a reference that fits the limit above, or raise the cut threshold for fewer shots") from exc
    data = {
        "version": 1,
        **timing,
        "video": video,
        "color": edits.color_profile(_edit_color_samples(inp, info)),
        "audio": _edit_audio_profile(inp, info),
    }
    path = os.path.join(out_dir, "edit-blueprint.json")
    with open(path, "w", encoding="utf-8") as stream:
        json.dump(data, stream, indent=2, allow_nan=False)
    return {"blueprint": {"path": path, "format": "json", "props": {"shot_count": len(timing["shot_durations_seconds"])}}}


def _edit_parameters(data):
    try:
        return edits.render_parameters(data)
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        raise Stop("video.invalid-blueprint", f"The edit blueprint is invalid: {exc}",
                   "Extract a fresh version 1 blueprint with video.analyze.edit-blueprint") from exc


def _edit_shot_filters(index, video_input, audio_input, info, trim, start, end, frame_start, frame_end, rate, picture):
    frames = frame_end - frame_start
    speed = (end - start) / float(frames / rate)
    filters = [
        f"{video_input}{trim},settb=AVTB,"
        f"setpts=(PTS-STARTPTS)/{speed:.12g},{_sdr(info)}"
        f"tpad=stop_mode=clone:stop_duration={float(2 / rate):.9f},fps={rate}:start_time=0,"
        f"tpad=stop_mode=clone:stop={frames},trim=end_frame={frames},{picture}[v{index}]",
    ]
    if audio_input:
        samples = round(frame_end * 48000 / rate) - round(frame_start * 48000 / rate)
        if info["has_audio"]:
            audio = (f"{audio_input}{_edit_audio_clock(info, 48000)},aformat=channel_layouts=stereo,"
                     f"apad,atrim=start={start:.9f}:end={end:.9f},asetpts=PTS-STARTPTS,"
                     f"{_atempo_chain(speed)},apad")
        else:
            audio = "anullsrc=r=48000:cl=stereo"
        filters.append(f"{audio},atrim=end_sample={samples},asetpts=N/SR/TB[a{index}]")
    return filters


def video_timeline_apply_edit_blueprint(inp, s, out_dir, blueprint):
    try:
        with open(blueprint, "rb") as stream:
            data = json.load(stream)
    except (OSError, ValueError) as exc:
        raise Stop("video.invalid-blueprint", "The edit blueprint could not be read as JSON",
                   "Supply the JSON file from video.analyze.edit-blueprint") from exc
    rate, aspect, width, height, boundaries, reference_color = _edit_parameters(data)
    clips = [inp, *_split_paths(s.get("extra_videos", ""))]
    shots = len(boundaries) - 1
    if len(clips) not in (1, shots):
        raise Stop("video.edit-clip-count", f"The blueprint has {shots} shots and you supplied {len(clips)} clips",
                   "Supply a single video or one clip per shot in edit order")
    for clip in clips:
        if not os.path.isfile(clip):
            raise Stop("video.edit-missing-clip", f"The target clip does not exist: {clip}",
                       "Check the paths of the target clips")
    infos = [_edit_video_info(clip) for clip in clips]
    sar = aspect * height / width
    source_color = edits.color_profile(b"".join(_edit_color_samples(clip, info) for clip, info in zip(clips, infos)))
    picture = (f"{edits.grade(source_color, reference_color)},"
               f"scale={width}:{height}:force_original_aspect_ratio=decrease:force_divisible_by=2:reset_sar=1,"
               f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar={sar}:max=2147483647,format=yuv420p")
    sound = any(info["has_audio"] for info in infos)
    filters = []
    split_target = len(clips) == 1 and shots > 1
    if split_target:
        # Cut on a source frame grid so a variable-rate gap cannot leave an empty shot.
        source_rate = infos[0]["rate"]
        source_frames = round(Fraction(str(infos[0]["duration"])) * source_rate)
        if source_frames < shots:
            raise Stop("video.edit-short-target", "The target is too short to fill the blueprint's shots",
                       "Use a longer target video or supply one clip per shot")
        source_bounds = [round(Fraction(index * source_frames, shots)) for index in range(shots + 1)]
        pads = "".join(f"[source{index}]" for index in range(shots))
        filters.append(f"[0:V:0]setpts=PTS-STARTPTS,fps={source_rate}:start_time=0,"
                       f"tpad=stop_mode=clone:stop=1,split={shots}{pads}")
    for index, (frame_start, frame_end) in enumerate(zip(boundaries, boundaries[1:])):
        source = index if len(clips) > 1 else 0
        info = infos[source]
        video_input, trim = f"[{source}:V:0]", "null"
        start, end = 0, info["duration"]
        if split_target:
            first, last = source_bounds[index:index + 2]
            video_input, trim = f"[source{index}]", f"trim=start_frame={first}:end_frame={last}"
            start, end = float(first / source_rate), float(last / source_rate)
        audio_input = f"[{source}:a:0]" if sound else ""
        filters.extend(_edit_shot_filters(index, video_input, audio_input, info, trim, start, end,
                                          frame_start, frame_end, rate, picture))
    video_pads = "".join(f"[v{index}]" for index in range(shots))
    # Rebuild both clocks from frame and sample counts after concatenation.
    filters.append(f"{video_pads}concat=n={shots}:v=1:a=0,settb=expr={1 / rate},setpts=N[vout]")
    maps = ["-map", "[vout]"]
    if sound:
        audio_pads = "".join(f"[a{index}]" for index in range(shots))
        filters.append(f"{audio_pads}concat=n={shots}:v=0:a=1,asetpts=N/SR/TB[aout]")
        maps += ["-map", "[aout]"]
    args = ["-copyts", "-start_at_zero"]
    for clip in clips:
        args += ["-i", clip]
    out = os.path.join(out_dir, "matched-edit.mp4")
    with tempfile.TemporaryDirectory(dir=out_dir) as work:
        graph = os.path.join(work, "edit.ffgraph")
        with open(graph, "w", encoding="utf-8") as stream:
            stream.write(";\n".join(filters))
        staged = os.path.join(work, "matched-edit.mp4")
        _run(args + ["-xerror", "-abort_on", "empty_output_stream", "-/filter_complex", graph, "-map_chapters", "-1"]
             + maps + ["-r", str(rate), "-fps_mode", "cfr"]
             + _video_encode_args() + [staged], even_frame=False)
        os.replace(staged, out)
    return {"video": _video_out(out, "mp4")}


def video_audio_extract(inp, s, out_dir):
    if not _probe(inp)["has_audio"]:
        raise Stop("video.no-sound", "this video has no sound, so there is nothing to hear or caption",
                   "add sound with video.audio.replace, or use video.social.vertical-reel, which needs none")
    fmt = s.get("format", "wav")
    codec, lossy = _audio_codec(fmt, inp)
    out = os.path.join(out_dir, f"audio.{fmt}")
    # Sound that starts after the picture keeps the silence before it, so that captions made from it fit the video.
    args = ["-i", inp, "-vn", "-af", SOUND_FROM_START, "-c:a", codec] + _ogg_rate(inp, codec)
    if lossy:
        _encode_lossy(args, codec, "192k", out, _picture_in_play())
    else:
        _run(args + [out, *_picture_in_play()])
    return {"audio": _audio_out(out, fmt)}


def video_audio_mute(inp, s, out_dir):
    fmt = {"vp8": "webm", "prores": "mov"}.get(_probe(inp)["video_codec"], "mp4")
    out = os.path.join(out_dir, f"video.{fmt}")
    flags = ["-movflags", "+faststart"] if fmt != "webm" else []
    args = ["-i", inp, "-an", "-c:v", "copy"] + flags
    try:
        _run(args + [out])
    except RuntimeError as error:
        if fmt != "mp4" or not any(reason in str(error).lower() for reason in
                                   ("could not find tag", "not currently supported in container", "codec not supported")):
            raise
        # MP4 refuses many editing formats, such as Animation, DNxHD and CineForm. MOV holds them.
        if os.path.exists(out):
            os.remove(out)
        fmt, out = "mov", os.path.join(out_dir, "video.mov")
        _run(args + [out])
    return {"video": _video_out(out, fmt)}


def video_color_adjust(inp, s, out_dir):
    br = float(s.get("brightness", 0.0))
    ct = float(s.get("contrast", 1.0))
    sat = float(s.get("saturation", 1.0))
    gam = float(s.get("gamma", 1.0))
    hue = float(s.get("hue", 0.0))
    vf = [f"eq=brightness={br}:contrast={ct}:saturation={sat}:gamma={gam}"]
    if hue != 0.0:
        vf.append(f"hue=h={hue}")
    out = os.path.join(out_dir, "video.mp4")
    _run(["-i", inp, "-vf", ",".join(vf)] + _video_encode_args() + _keep_tracks(inp) + [out])
    return {"video": _video_out(out, "mp4")}


def _first_selected_pts_us(inp, start, end):
    # The container can outlast its picture. Check the same half-open interval
    # that enables the edit filter against the decoded presentation timestamps.
    check = _run(["-nostats", "-i", inp, "-map", "0:V:0", "-vf",
                  f"select='gte(t,{start})*lt(t,{end})',showinfo=checksum=0",
                  "-frames:v", "1", "-fps_mode:v", "passthrough", "-f", "null", "-"])
    stamp = re.search(r"Parsed_showinfo_.*?\bn:\s*0\s+pts:\s*(-?\d+)", check)
    if not stamp:
        raise Stop("video.empty-range", "No picture starts in this interval",
                   "Move the start earlier or widen the interval")
    clocks = re.findall(r"config in time_base:\s*(\d+)/(\d+)", check[:stamp.start()])
    if not clocks or not int(clocks[-1][1]):
        raise Stop("video.unknown-clock", "Cannot read the picture clock",
                   "Convert the source to a video with presentation timestamps")
    num, den = map(int, clocks[-1])
    # Rounding up can put the replacement just after the first selected frame.
    return int(stamp[1]) * num * 1_000_000 // den


def _spotlight_filter(settings):
    """Build the mask from the presentation time, including on variable-rate video."""
    def number(key, default, low, high):
        value = float(settings.get(key, default))
        if not low <= value <= high:
            raise ValueError(f"{key} must be from {low} to {high}")
        return value

    start = number("start", 0, 0, 86400)
    end = number("end", 1, 0, 86400)
    if end <= start:
        raise Stop("video.invalid-range", "The end must be later than the start",
                   "Give a positive length for the lighting adjustment")
    span = end - start
    fade = min(number("fade", 0, 0, 60), span/2)
    strength = number("strength", 0.25, -1, 1)
    softness = number("softness", 0.6, 0, 1)

    def axis(key, coordinate, size, default):
        origin = number(key, 0.5, 0, 1)
        target = number("to_"+key, -1, -1, 1)
        if target == -1:
            target = origin
        elif target < 0:
            raise ValueError(f"to_{key} must be -1 or between 0 and 1")
        radius = number("radius_"+key, default, .01, 1)
        center = f"({origin}+({target-origin})*(T-{start})/{span})"
        return f"pow(({coordinate}-({size}-1)*{center})/({size}*{radius}),2)"

    squared = axis("x", "X", "W", .2) + "+" + axis("y", "Y", "H", .3)
    if softness:
        # Smoothstep gives zero slope at both the inner and outer edges.
        mask = f"st(0,clip((1-sqrt({squared}))/{softness},0,1));ld(0)*ld(0)*(3-2*ld(0))"
    else:
        mask = f"lte({squared},1)"
    envelope = f"min(1,min(T-{start},{end}-T)/{fade})" if fade else "1"
    goal = 235 if strength >= 0 else 16
    # Keep chroma and push luma toward the requested studio-range endpoint.
    level = f"lum(X,Y)+({goal}-lum(X,Y))*{abs(strength)}*({mask})*({envelope})"
    active = f"gte(t,{start})*lt(t,{end})"
    return f"geq=lum='{level}':cb='cb(X,Y)':cr='cr(X,Y)':interpolation=nearest:enable='{active}'", start, end


def video_color_spotlight(inp, s, out_dir):
    effect, start, end = _spotlight_filter(s)
    info = _probe(inp, exclude_cover_art=True)
    if not info["has_video"]:
        raise Stop("video.missing-picture", "No video stream", "Choose a clip with a picture")
    _first_selected_pts_us(inp, start, end)
    filters = _sdr(info) + "scale=out_range=tv,format=yuv420p," + effect
    out = os.path.join(out_dir, "spotlight.mp4")
    args = ["-i", inp, "-vf", filters, "-fps_mode:v", "passthrough",
            "-enc_time_base:v", "filter", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "fast",
            "-crf", "17", "-movflags", "+faststart"]
    _run(args + _keep_tracks(inp, copy_aac=True) + [out])
    return {"video": _video_out(out, "mp4")}


def _camera_picture_frames(source):
    """Distinguish a still image from an animation by decoding up to two frames."""
    result = subprocess.run(
        [FFMPEG, "-hide_banner", "-loglevel", "error", "-nostdin", *source, "-map", "0:V:0",
         "-frames:v", "2", "-fps_mode", "passthrough", "-progress", "pipe:1", "-f", "null", "-"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    counts = re.findall(r"^frame=\s*(\d+)$", result.stdout, re.MULTILINE)
    return int(counts[-1]) if result.returncode == 0 and counts else 0


def _readable_still(path):
    """True when FFmpeg can decode a picture from the file. With -loop 1, FFmpeg retries a picture that it cannot
    decode forever, so a damaged one has to be found before that."""
    return _camera_picture_frames(["-i", path]) >= 1


def _progress_frame_count(output):
    """The last frame count on FFmpeg's -progress pipe. An earlier count, or the word frame= in stderr, is not enough."""
    counts = re.findall(r"^frame=\s*(\d+)\s*$", output or "", re.MULTILINE)
    return int(counts[-1]) if counts else 0


def _loopable_background(path):
    """Refuse a video background with no decodable frame: -stream_loop -1 would reopen it forever."""
    try:
        probe = subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-nostdin", "-i", path,
                               "-map", "0:V:0", "-frames:v", "1", "-progress", "pipe:1", "-f", "null", "-"],
                              capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
    except subprocess.TimeoutExpired:
        raise Stop("video.no-background", "no picture can be decoded from the background video",
                   "choose a complete video, or download or copy it again") from None
    # Progress reports the count after every block, so only the final one says whether a frame was decoded.
    if _progress_frame_count(probe.stdout) < 1:
        raise Stop("video.no-background", "no picture can be decoded from the background video",
                   "choose a complete video, or download or copy it again")


def image_effects_camera_move(inp, s, out_dir):
    return video_effects_camera_move(inp, s, out_dir, image_input=True)


def video_effects_camera_move(inp, s, out_dir, *, image_input=False):
    preset = s.get("preset", "crash-zoom-in")
    easing = s.get("easing")
    strength = s.get("strength", 0.5)
    fps = s.get("fps", 30)
    preserve_audio = s.get("preserve_audio", True)

    keyframes = None
    given_keys = s.get("keyframes", [])
    if preset == "custom-path":
        try:
            keyframes = moves.read_keyframes(given_keys)
        except ValueError as exc:
            raise Stop("video.camera-keyframes", str(exc),
                       "Give 2 to 64 positions with increasing t, such as "
                       "[{\"t\":0,\"zoom\":1},{\"t\":2,\"x\":0.3,\"zoom\":1.6}]")
    elif given_keys not in ([], "", None):
        raise Stop("video.camera-keyframes", "keyframes are only used with preset custom-path",
                   "Set preset to custom-path, or remove keyframes")

    if not os.path.isfile(inp):
        raise Stop("video.missing-picture", "No such file", "Choose a video or a still picture")
    info = _probe(inp, exclude_cover_art=True)
    if not info["has_video"] or not info["width"] or not info["height"]:
        raise Stop("video.missing-picture", "No picture found in the input",
                   "Choose a video or a still picture")
    if min(info["width"], info["height"]) < 32:
        raise Stop("video.picture-too-small", "The picture must be at least 32 pixels wide and 32 pixels high",
                   "Use a larger video or picture")

    source = _picture(inp, info)
    still = False
    if image_input:
        frames = _camera_picture_frames(source)
        if not frames:
            raise Stop("video.missing-picture", "No picture could be read from the input", "Choose another picture")
        still = frames == 1
    if still:
        length = s.get("duration", 3)
    else:
        length = info["duration"]
        if not length or length <= 0:
            length = _measure(inp)
        if not length or length <= 0:
            raise Stop("video.unknown-length", "Cannot read how long the video is",
                       "Convert the video to MP4 first")

    width = max(2, _even(_shown_width(info)))
    height = max(2, _even(info["height"]))

    move = moves.build(preset, strength, easing, length, keyframes)

    if preset == "dutch-angle":
        max_rotation = 15 * strength
    elif preset == "handheld":
        max_rotation = 1.2 * strength
    elif keyframes:
        max_rotation = max(abs(k["rotation"]) for k in keyframes)
    else:
        max_rotation = 0.0
    cover = moves.cover_zoom(max_rotation, width, height)
    fish_cover = moves.fisheye_cover(strength) if preset == "fisheye" else 1.0

    base = max(1.0, min(2.0, moves.WORK_EDGE / max(width, height)))
    work_w, work_h = _even(width * base), _even(height * base)

    def timed(expr):
        return re.sub(r"\bt\b", "time", expr)

    zoom = f"({timed(move.zoom)})"
    canvas = max(cover, fish_cover)
    canvas_w, canvas_h = 2 * math.ceil(work_w * canvas / 2), 2 * math.ceil(work_h * canvas / 2)
    cx = f"clip({timed(move.x)},0,1)"
    cy = f"clip({timed(move.y)},0,1)"
    # zoompan keeps the look-at point centred while the picture size changes per frame
    pan = (
        f"zoompan=z='{zoom}':"
        f"x='clip(({cx})*iw-(iw/zoom)/2,0,iw-iw/zoom)':"
        f"y='clip(({cy})*ih-(ih/zoom)/2,0,ih-ih/zoom)':"
        f"d=1:s={canvas_w}x{canvas_h}:fps={fps:.6f}"
    )
    chain = []
    if still:
        chain += ["trim=end_frame=1", "loop=loop=-1:size=1:start=0", "settb=AVTB", f"setpts=N/({fps:.6f}*TB)"]
    chain += [
        _sdr(info).rstrip(","),
        _square(info).rstrip(","),
        "crop=trunc(iw/2)*2:trunc(ih/2)*2",
        f"scale={work_w}:{work_h}:flags=lanczos",
        "setsar=1",
        f"fps={fps:.6f}",
        "setpts=PTS-STARTPTS",
        pan,
    ]
    if move.rotation != "0":
        chain.append(f"rotate=a='({move.rotation})*PI/180':ow=iw:oh=ih:c=black")
    if move.fisheye and strength > 0:
        # sendcmd evaluates each coefficient at the frame time T. Escape
        # expression commas for both the filter and command parsers.
        amount = re.sub(r"\bt\b", "T", move.fisheye).replace(",", r"\\,")
        chain += [f"sendcmd=c='0 [expr] lenscorrection k1 {moves.FISHEYE_K1}*{amount},"
                  f"[expr] lenscorrection k2 {moves.FISHEYE_K2}*{amount}'",
                  "lenscorrection=i=bilinear"]
    if (canvas_w, canvas_h) != (work_w, work_h):
        chain.append(f"crop={work_w}:{work_h}:(iw-{work_w})/2:(ih-{work_h})/2")
    chain.append(f"scale={width}:{height}:flags=lanczos")
    if move.blur:
        chain.append("tmix=frames=3")
    chain += ["format=yuv420p", "setsar=1"]
    filters = ",".join(part for part in chain if part)

    out = os.path.join(out_dir, "camera-move.mp4")
    args = source + ["-map", "0:V:0"]
    keep_audio = not image_input and preserve_audio and info["has_audio"]
    if keep_audio:
        args += ["-map", "0:a:0?"]
    args += ["-t", f"{length:.6f}",
             "-c:v", "libx264", "-preset", "fast", "-crf", "18", "-pix_fmt", "yuv420p",
             "-movflags", "+faststart"]
    if keep_audio:
        args += ["-c:a", "aac", "-b:a", "192k"]
    else:
        args += ["-an"]
    # A 64-key path can exceed the entire Windows command line limit.
    with tempfile.TemporaryDirectory(dir=out_dir) as work:
        graph = os.path.join(work, "camera.ffgraph")
        with open(graph, "w", encoding="utf-8") as stream:
            stream.write(filters)
        _run(args + ["-/filter:v", graph, out], even_frame=False)
    return {"video": _video_out(out, "mp4")}


def _track_end(inp, track):
    """Read the selected stream clock, including late starts, without writing temporary media."""
    timing = _run(["-loglevel", "error", "-i", inp, "-map", track, "-progress", "pipe:2", "-f", "null", "-"])
    times = re.findall(r"^out_time_us=(\d+)$", timing, re.MULTILINE)
    if not times or not int(times[-1]):
        raise ValueError(f"could not measure the end of track {track}")
    return int(times[-1]) / 1_000_000


def video_effects_fade(inp, s, out_dir):
    fi, fo = float(s.get("fade_in", 0.4)), float(s.get("fade_out", 0.4))
    info = _probe(inp, exclude_cover_art=True)
    picture_end = info["duration"]
    if fo > 0 and info["has_audio"]:
        picture_end = _track_end(inp, "0:V:0")
    vf, args = [], ["-i", inp]
    if fi > 0:
        vf.append(f"fade=t=in:st=0:d={fi}")
    if fo > 0:
        vf.append(f"fade=t=out:st={max(0.0, picture_end - fo):.6f}:d={min(fo, picture_end)}")
    for n, track in enumerate(_sounds(_tracks(inp))):       # each track fades out at its own end
        af = [f"afade=t=in:st=0:d={fi}"] if fi > 0 else []
        if fo > 0:
            try:
                end = _track_end(inp, f"0:{track['index']}")
            except ValueError:
                if not n:
                    raise
                continue        # a recorder can add a track and never write to it
            af.append(f"afade=t=out:st={max(0.0, end - fo):.6f}:d={min(fo, end)}")
        if af:
            args += [f"-filter:a:{n}", ",".join(af)]
    out = os.path.join(out_dir, "video.mp4")
    if vf:
        args += ["-vf", ",".join(vf)]
    args += _video_encode_args() + _keep_tracks(inp) + [out]
    _run(args)
    return {"video": _video_out(out, "mp4")}


def _run_with_pictures(args, pictures, out_dir, coverage, offset, ticks):
    """Stream masks until the encoder finishes. Propagate failures while building a mask."""
    with tempfile.TemporaryFile(dir=out_dir) as log:
        proc = subprocess.Popen([FFMPEG, "-loglevel", "error", "-y", "-nostdin"] + _even_frame(args), stdin=subprocess.PIPE,
                                stdout=subprocess.DEVNULL, stderr=log)
        try:
            for picture in pictures:
                try:
                    proc.stdin.write(picture)
                except BrokenPipeError:   # FFmpeg stopped consuming masks. Check its exit status below.
                    break
        except BaseException:
            proc.kill()
            raise
        finally:
            try:
                proc.stdin.close()
            except BrokenPipeError:
                pass
            finally:
                code = proc.wait()
        if code != 0:
            log.seek(max(0, log.tell() - 8192))
            tail = "\n".join(log.read().decode("utf-8", "replace").strip().splitlines()[-8:])
            raise RuntimeError(f"ffmpeg failed (exit {code}): {tail}")
        log.seek(0)
        # alphamerge selects the most recent mask at each picture timestamp.
        # Only nonempty masks reach this log. An audio tail can outlast the pictures.
        from bisect import bisect_left
        shown = []
        for line in log:
            match = re.match(rb"frame:\s*\d+\s+pts:\s*(-?\d+)", line)
            if match:
                shown.append((int(match[1]) - offset) // ticks)
        if not all(any(bisect_left(shown, start) < bisect_left(shown, end) for start, end in runs)
                   for runs in coverage):
            raise Stop("video.nothing-to-hide", "at least one area was never visible on a video frame",
                       "check the times against the pictures, especially if the sound keeps playing longer")


def _area_tracks(path):
    """Each row is time, x, y, width, height. Partially visible boxes may extend over an edge."""
    try:
        with open(path, "rb") as f:
            data = json.load(f)
        areas = data["faces"] + data.get("brief", []) if "faces" in data else data["areas"]
        tracks = []
        for area in areas:
            track = []
            for box in area["boxes"]:
                if not isinstance(box, list) or len(box) != 5 or not all(type(v) in (int, float) and math.isfinite(v) for v in box):
                    raise ValueError("a box needs five finite numbers")
                t, x, y, w, h = box
                if t < 0 or w <= 0 or h <= 0:
                    raise ValueError("invalid time or size")
                track.append(tuple(box))
            if track:
                tracks.append(sorted(track))
        if tracks and len(tracks) != len(areas):
            raise ValueError("an area is missing all its boxes")
        return tracks
    except (OSError, ValueError, KeyError, TypeError, OverflowError, RecursionError):
        raise Stop("video.no-areas-given", "hiding areas needs a non-negative time and a positive size for each box",
                   "give it the result of video.analyze.track-faces as areas, or a file such as "
                   '{"areas": [{"boxes": [[time, x, y, width, height]]}]} with seconds and fractions of the picture') from None


def video_effects_frame_screen(inp, s, out_dir):
    info = _probe(inp, exclude_cover_art=True) if os.path.isfile(inp) else None
    if not info or not info["has_video"] or not info["width"]:
        raise Stop("video.missing-picture", "No picture found in the input", "choose a screen recording")
    length = info["duration"] or _measure(inp)
    if length <= 0:
        raise Stop("video.unknown-length", "Cannot read how long the video is", "convert the video to MP4 first")
    source_w, source_h = _shown_width(info), info["height"]
    largest = min(1.0, framing.WORK_EDGE / max(source_w, source_h))
    width = _even(s.get("width") or source_w * largest)
    height = _even(s.get("height") or source_h * largest)
    padding, radius = float(s.get("padding", 0.07)), float(s.get("corner_radius", 0.025))
    background = str(s.get("background", "#6c56e8,#f0648c"))
    try:
        framing.colours(background)
    except ValueError as exc:
        raise Stop("video.bad-colour", str(exc), "give one or two colours such as #6c56e8,#f0648c")
    try:
        zooms = framing.read_zooms(s.get("zooms", []))
        if zooms and zooms[-1]["at"] >= length:
            raise ValueError(f"a zoom starts after the video ends at {length:.1f} seconds")
    except ValueError as exc:
        raise Stop("video.bad-zooms", str(exc),
                   'give zooms in time order, such as [{"at":2,"duration":3,"x":0.8,"y":0.2,"zoom":2}]')

    inner_w = framing.layout(source_w, source_h, width, height, padding, radius)[2]
    larger = framing.supersample(zooms, source_w, inner_w, width, height)
    work_w, work_h = _even(width * larger), _even(height * larger)
    place = framing.layout(source_w, source_h, work_w, work_h, padding, radius)
    left, top, w, h, corner = place
    fps = float(s.get("fps", 30))

    matrix = "bt709" if info["bt709"] else "bt601"
    screen = [_sdr(info).rstrip(","), _square(info).rstrip(","), f"fps={fps:.6f}", "setpts=PTS-STARTPTS",
              f"scale={w}:{h}:flags=lanczos:in_color_matrix={matrix}", "setsar=1", "format=gbrp",
              "tpad=stop=-1:stop_mode=clone"]        # a recording of a still screen may end early
    move = framing.camera(zooms, float(s.get("ease", 0.6)), place, work_w, work_h, fps) if zooms else ""
    after = [move, f"scale={width}:{height}:flags=lanczos:out_color_matrix=bt709", "format=yuv420p", "setsar=1"]
    graph = (f"[0:V:0]{','.join(p for p in screen if p)}[screen];[screen][2:v]alphamerge[cut];"
             f"[1:v][cut]overlay={left}:{top}:format=gbrp,format=gbrp,{','.join(p for p in after if p)}[out]")

    out = os.path.join(out_dir, "frame-screen.mp4")
    keep_audio = s.get("preserve_audio", True) and info["has_audio"]
    with tempfile.TemporaryDirectory(dir=out_dir) as stage:
        back, mask, script = (os.path.join(stage, name) for name in ("back.png", "mask.png", "graph.txt"))
        _run(["-filter_complex", framing.backdrop(work_w, work_h, background, place, float(s.get("shadow", 0.5))),
              "-map", "[out]", "-frames:v", "1", back])
        _run(["-f", "lavfi", "-i", f"color=c=black:s={w}x{h}:d=1", "-vf",
              f"format=gray,geq=lum='{framing.rounded(corner)}'", "-frames:v", "1", mask])
        with open(script, "w", encoding="utf-8") as f:      # many zooms make a graph longer than Windows allows
            f.write(graph)
        still = ["-framerate", f"{fps:.6f}", "-loop", "1", "-i"]
        args = _picture(inp, info) + still + [back] + still + [mask] + ["-/filter_complex", script, "-map", "[out]"]
        if keep_audio:
            args += ["-map", "0:a:0?", "-c:a", "aac", "-b:a", "192k"]
        _run(args + ["-t", f"{length:.6f}", "-c:v", "libx264", "-preset", "fast", "-crf", "18", "-pix_fmt", "yuv420p",
                     "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
                     "-movflags", "+faststart", out], even_frame=False)
    result = _video_out(out, "mp4")
    result["props"]["zooms"] = len(zooms)
    return {"video": result}


def video_effects_hide_areas(inp, s, out_dir, areas):
    tracks = _area_tracks(areas)
    if not tracks:
        raise Stop("video.nothing-to-hide", "no area was found, so nothing in this video would be hidden",
                   "check the video: if there is something to hide, look again with a lower confidence or give the areas yourself")
    info = _probe(inp)
    width, height = info["width"], info["height"]
    if not info["has_video"] or not width or not height:
        raise Stop("video.no-pictures", "no video frames were found", "give a file that has a video track")
    duration = info["duration"]
    for track in tracks:
        if not any((not duration or t < duration) and x < 1 and y < 1 and x + w > 0 and y + h > 0
                   for t, x, y, w, h in track):
            raise Stop("video.nothing-to-hide", "an area never appears inside this video",
                       "check the times in seconds and the box coordinates as fractions of the picture")
    grow, style = float(s.get("grow", 0.3)), s.get("style", "blur")
    # Averaging into a few large cells throws the detail away for good; a light blur could be undone.
    # The largest area sets the cell size, so smaller ones keep even less.
    largest = max(max(box[3] * width, box[4] * height) for track in tracks for box in track) * (1 + 2 * grow)
    cell = max(largest / 6, max(width, height) / 40)
    cells = f"scale={max(1, round(width / cell))}:{max(1, round(height / cell))}:flags=area"
    hidden = {"blur": f"{cells},scale={width}:{height}:flags=bilinear",
              "pixelate": f"{cells},scale={width}:{height}:flags=neighbor",
              "cover": "drawbox=c=black:t=fill"}[style]
    rate, shrink = 30, min(1.0, 320 / max(width, height))
    size = (max(2, round(width * shrink)), max(2, round(height * shrink)))
    # Only count a mask where it meets an actual picture. Audio can outlast the last picture.
    offset = round((_first_picture(inp) - 0.004) * 90000)
    graph = (f"[0:V:0]{_sdr(info)}split[seen][copy];[copy]{hidden}[hidden];"
             f"[1:v]settb=1/90000,setpts=PTS+({offset}),scale={width}:{height}:flags=bilinear[mask];"
             "[hidden][mask]alphamerge=shortest=1,split[patch][check];"
             "[check]alphaextract,settb=1/90000,bbox=min_val=1,metadata=mode=select:key=lavfi.bbox.w,"
             r"metadata=mode=print:key=lavfi.bbox.w:file='pipe\:2',nullsink;"
             "[seen][patch]overlay=shortest=1[v]")
    out = os.path.join(out_dir, "video.mp4")
    # An encoder can finish before we discover no mask reached a frame.
    # Only publish the result after the visibility check succeeds.
    with tempfile.TemporaryDirectory(dir=out_dir) as work:
        staged = os.path.join(work, "masked.mp4")
        args = ["-i", inp, "-f", "rawvideo", "-pix_fmt", "gray", "-s", f"{size[0]}x{size[1]}", "-r", str(rate),
                "-i", "pipe:0", "-filter_complex", graph, "-map", "[v]"]
        coverage = [[] for _ in tracks]
        masks = hiding.masks(tracks, size, rate, grow, float(s.get("linger", 0.3)), s.get("shape", "box") == "oval",
                             frame_duration=1 / (info["fps"] or rate), coverage=coverage)
        _run_with_pictures(args + _video_encode_args(crf=19) + _keep_tracks(inp, picture=False) + [staged], masks, work, coverage, offset, 90000 // rate)
        os.replace(staged, out)
    return {"video": _video_out(out, "mp4")}


def video_encode_change_fps(inp, s, out_dir):
    fps = float(s.get("fps", 24))
    out = os.path.join(out_dir, "video.mp4")
    _run(["-i", inp, "-vf", f"fps={fps}"] + _video_encode_args() + _keep_tracks(inp) + [out])
    return {"video": _video_out(out, "mp4")}


def video_encode_compress(inp, s, out_dir):
    crf = int(s.get("crf", 28))
    preset = s.get("preset", "fast")
    max_w = int(s.get("max_width", 0))
    out = os.path.join(out_dir, "video.mp4")
    args = ["-i", inp]
    if max_w == 1:
        raise Stop("video.width-too-small", "The output needs at least two pixels across",
                   "Set max_width to 2 or more, or use 0 to keep the original size")
    if max_w > 0:
        info = _probe(inp, exclude_cover_art=True)
        if max(info["width"], _shown_width(info)) > max_w:
            args += ["-vf", f"{_square(info)}scale='min({max_w},iw)':-2:flags=lanczos,setsar=1"]
    args += _video_encode_args("mp4", crf=crf, preset=preset) + _keep_tracks(inp) + [out]
    _run(args)
    return {"video": _video_out(out, "mp4")}


def _ready_to_share(inp, info, sound):
    """Whether the file already plays where an MP4 is asked for, so that it can be handed over as it is."""
    return (inp.lower().endswith((".mp4", ".m4v")) and info["video_codec"] == "h264" and not info["hdr"]
            and info["pixels"] in ("yuv420p", "yuvj420p") and (not info["has_audio"] or sound and info["audio_codec"] == "aac"))


def _two_pass(source, look, sound, video, preset, out, log):
    """Encode twice: the first run learns where the picture needs bits, the second spends exactly that many."""
    common = ["-map", "0:V:0", "-vf", look, "-c:v", "libx264", "-preset", preset, "-b:v", str(video),
              "-pix_fmt", "yuv420p", "-passlogfile", log]
    _run(source + common + ["-pass", "1", "-an", "-f", "null", "-"])

    def second(rate):
        common[common.index("-b:v") + 1] = str(rate)
        _run(source + common + ["-pass", "2"] + sound + ["-movflags", "+faststart", out])
    return second


def video_encode_fit_size(inp, s, out_dir):
    info = _probe(inp, exclude_cover_art=True) if os.path.isfile(inp) else None
    if not info or not info["has_video"] or not info["width"]:
        raise Stop("video.missing-picture", "No picture found in the input", "choose a video")
    target_mb = float(s.get("target_mb", 10))
    if not 0 < target_mb < 1e6:
        raise Stop("video.bad-target", "The target size must be more than 0 MB", "for example target_mb 10")
    target = int(target_mb * fitting.MEGABYTE)
    sound = info["has_audio"] and s.get("sound", "keep") != "remove"
    preset, seconds = str(s.get("preset", "medium")), info["duration"]
    out = os.path.join(out_dir, "video.mp4")

    def done(width_changed, unchanged=False):
        result = _video_out(out, "mp4")
        result["props"].update(size_bytes=os.path.getsize(out), target_bytes=target,
                               resized=width_changed, unchanged=unchanged)
        return {"video": result}

    if os.path.getsize(inp) <= target and _ready_to_share(inp, info, sound):
        shutil.copyfile(inp, out)
        return done(False, unchanged=True)
    if seconds <= 0:
        raise Stop("video.unknown-length", "The length of this video cannot be read", "convert it with video.format.convert first")

    source = _picture(inp, info)
    audio_map = ["-map", "0:a:0", "-af", "aresample=async=1:first_pts=0", "-c:a", "aac"] if sound else ["-an"]
    if os.path.getsize(inp) <= target:      # small enough, only the format is wrong: keep the quality, not the budget
        _run(source + ["-map", "0:V:0", "-vf", _sdr(info) + (_square(info) or "null,").rstrip(","), "-c:v", "libx264",
                       "-preset", preset, "-crf", "20", "-pix_fmt", "yuv420p"] + audio_map + ["-movflags", "+faststart", out])
        if os.path.getsize(out) <= target:
            return done(False)

    fps = _playback_rate(info)
    budget = fitting.rates(target, seconds, min(fps, 60), sound)
    if not budget:
        smallest = fitting.smallest_target(seconds, min(fps, 60), sound)
        raise Stop("video.target-too-small", f"{target_mb:g} MB is too small for {seconds:.0f} seconds of video",
                   f"ask for at least {smallest:g} MB" + (", set sound to remove" if sound else "") +
                   ", or shorten the video with video.timeline.trim")
    video, audio = budget
    width, height = _shown_width(info), info["height"]
    if s.get("resize", "auto") == "keep":
        new_width, new_height, rate = width, height, min(fps, 60)
    else:
        new_width, new_height, rate = fitting.picture(width, height, fps, video)
    resized = (new_width, new_height) != (width, height)
    look = f"fps={rate:g}," + _sdr(info)
    look += f"scale={new_width}:{new_height}:flags=lanczos,setsar=1" if resized else (_square(info) or "null,").rstrip(",")
    if sound:
        audio_map += ["-b:a", str(audio)] + ["-ac", "1" if audio <= 48_000 or info["channels"] == 1 else "2"]

    with tempfile.TemporaryDirectory() as work:
        encode = _two_pass(source, look, audio_map, video, preset, out, os.path.join(work, "pass"))
        for _ in range(4):                  # hold the result to the promise, not to the plan
            encode(video)
            if os.path.getsize(out) <= target:
                return done(resized)
            video = fitting.next_rate(video, os.path.getsize(out), target)
    os.remove(out)
    raise Stop("video.target-too-small", f"This video could not be brought under {target_mb:g} MB",
               "ask for a larger size, set sound to remove, or shorten the video")


def video_format_convert(inp, s, out_dir):
    fmt = s.get("format", "mp4")
    crf = int(s.get("crf", 23))
    out = os.path.join(out_dir, f"video.{fmt}")
    _run(_picture(inp, _probe(inp)) + _video_encode_args(fmt, crf=crf) + _keep_tracks(inp, fmt) + [out])
    return {"video": _video_out(out, fmt)}


def video_format_to_animation(inp, s, out_dir):
    fmt = s.get("format", "gif")
    fps = int(s.get("fps", 12))
    width = int(s.get("width", 320))
    out = os.path.join(out_dir, f"animation.{fmt}")
    info = _probe(inp)
    source, look = _picture(inp, info), f"fps={fps},{_sdr(info)}{_square(info)}scale={width}:-1:flags=lanczos"
    if fmt == "gif":
        vf = f"{look},split[s0][s1];[s0]palettegen[p];[s1][p]paletteuse"
        _run(source + ["-vf", vf, "-loop", "0", out])
    elif fmt == "webp":
        _run(source + ["-vf", look, "-c:v", "libwebp", "-loop", "0", "-quality", "75", "-an", out])
    else:
        _run(source + ["-vf", look, "-plays", "0", "-f", "apng", "-an", out])
    return {"image": {"path": out, "format": fmt, "props": {"format": fmt, "fps": fps, "width": width}}}


def video_frames_contact_sheet(inp, s, out_dir):
    cols = int(s.get("columns", 3))
    rows = int(s.get("rows", 2))
    tw = int(s.get("tile_width", 160))
    total_tiles = max(1, cols * rows)
    info = _probe(inp, exclude_cover_art=True)
    if not info["has_video"]:
        raise Stop("video.no-picture", "The contact sheet needs a video stream", "Choose a file with a moving picture")
    # Read the picture's packet timestamps, without decoding the video or counting audio.
    packets = subprocess.run([FFMPEG, "-hide_banner", "-v", "error", "-nostdin", "-i", inp,
                              "-map", "0:V:0", "-c:v", "copy", "-f", "framecrc", "-"],
                             capture_output=True, text=True, encoding="utf-8", errors="replace", check=True).stdout
    tb = re.search(r"^#tb 0: (\d+/\d+)$", packets, re.MULTILINE)
    timing = [(int(pts), int(length)) for pts, length in re.findall(
        r"^0,[^,]+,\s*(-?\d+),\s*(\d+),", packets, re.MULTILINE)]
    if not tb or not timing:
        raise Stop("video.no-picture-timing", "The video has no usable picture timestamps", "Convert the video to MP4 and retry")
    tick = Fraction(tb.group(1))
    first = min(pts for pts, _ in timing)
    last = max(pts + length for pts, length in timing)
    dur = float((last - first) * tick)
    if dur <= 0:
        dur = 1 / (info["fps"] or 25)
    out = os.path.join(out_dir, "contact-sheet.png")
    vf = f"setpts=PTS-STARTPTS,fps={total_tiles}/{dur},{_sdr(info)}{_square(info)}scale={tw}:-1:flags=lanczos,tile={cols}x{rows}"
    _run(["-i", inp, "-map", "0:V:0", "-vf", vf, "-frames:v", "1", out])
    return {"image": {"path": out, "format": "png", "props": _png_props(out)}}


def video_frames_thumbnail(inp, s, out_dir):
    t = float(s.get("time", -1))
    width = int(s.get("width", 0))
    out = os.path.join(out_dir, "thumbnail.png")
    vf_parts = []
    info = _probe(inp)
    before, rest = _seek(info, t) if t >= 0 else ([], 0)
    if rest:
        vf_parts.append(f"trim=start={rest:.6f}")
    if t < 0:
        vf_parts.append("thumbnail=n=30")
    args = [*before, *_picture(inp, info)]
    if look := _sdr(info) + _square(info):
        vf_parts.append(look.rstrip(","))
    if width > 0:
        vf_parts.append(f"scale={width}:-1:flags=lanczos")
    if vf_parts:
        args += ["-vf", ",".join(vf_parts)]
    args += ["-frames:v", "1", out]
    _run(args)
    if not os.path.isfile(out) and 0 <= t < info["duration"]:
        # No picture starts at or after this time, but the video has not ended: its last picture is still on screen.
        look = [part for part in vf_parts if not part.startswith("trim=")]
        for back in (1, 10, None):          # read the end only, and all of it when the last picture stays longer
            _run([*(["-sseof", f"-{back}"] if back else []), *_picture(inp, info), "-map", "0:V:0",
                  *(["-vf", ",".join(look)] if look else []), "-update", "1", out])
            if os.path.isfile(out):
                break
    if not os.path.isfile(out):
        raise ValueError(f"no frame at {t}s; the video is {info['duration']:.2f}s long")
    return {"image": {"path": out, "format": "png", "props": _png_props(out)}}


COMB_WINDOW = 1.0        # seconds looked at together, so that one odd picture does not count
COMB_FRAMES = 5          # fewest woven pictures that make a window woven
COMB_PAD = 0.5           # seconds added around a stretch: the detector is a few pictures late


def _frame_kinds(inp):
    """Yield (seconds, kind) for each picture as the detector reads it, keeping only the last lines of its log."""
    cmd = [FFMPEG, "-hide_banner", "-nostdin", "-nostats", "-i", inp, "-map", "0:V:0", "-vf",
           "idet,metadata=mode=print:key=lavfi.idet.multiple.current_frame", "-f", "null", "-"]
    last = collections.deque(maxlen=8)          # to say what went wrong
    with subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, encoding="utf-8",
                          errors="replace") as proc:
        at = None
        for line in proc.stderr:
            last.append(line.rstrip())
            time = re.search(r"pts_time:(\S+)", line)
            kind = re.search(r"lavfi\.idet\.multiple\.current_frame=(\w+)", line)
            if time:
                at = float(time[1])
            elif kind and at is not None:
                yield at, kind[1]
    if proc.returncode != 0:
        tail = "\n".join(last)
        raise RuntimeError(f"ffmpeg failed (exit {proc.returncode}): {tail}")


def _comb_lines(inp):
    """Where the pictures are woven from two moments, as television and tape recordings are.

    None for nowhere, [] for the recording as a whole, else the stretches as (start, end) in seconds.
    """
    # Look at a full second every half second so a short stretch can cross a boundary.
    step = COMB_WINDOW / 2
    windows = {}
    for at, kind in _frame_kinds(inp):
        if kind in ("tff", "bff", "progressive"):
            windows.setdefault(int(at // step), [0, 0])[kind == "progressive"] += 1
    spans = []
    starts = {n - n % 2 for n in windows}
    starts.update(n for n in windows if n % 2 and n + 1 in windows)
    for n in sorted(starts):
        yes, no = windows.get(n, (0, 0))
        more, clean = windows.get(n + 1, (0, 0))
        yes, no = yes + more, no + clean
        if yes < COMB_FRAMES or yes <= no:
            continue
        start, end = max(0.0, n * step - COMB_PAD), n * step + COMB_WINDOW + COMB_PAD
        if spans and start <= spans[-1][1]:
            start = spans.pop()[0]
        spans.append((start, end))
    if not spans:       # too short for a window to fill: judge the recording as a whole
        woven, whole = (sum(count[side] for count in windows.values()) for side in (0, 1))
        return [] if woven > whole else None
    everywhere = len(spans) == 1 and spans[0][0] == 0 and spans[0][1] >= (max(windows) + 1) * step
    return [] if everywhere else spans


def video_restore_clean_up(inp, s, out_dir):
    info = _probe(inp, exclude_cover_art=True)
    if not info["has_video"]:
        raise Stop("video.no-picture", "this file has no picture to clean", "choose a video")
    noise, lines = float(s.get("noise", 0.4)), str(s.get("comb_lines", "auto"))
    spans = [] if lines == "remove" else _comb_lines(inp) if lines == "auto" else None
    woven, smooth = spans is not None, s.get("smooth_motion", False)
    steps = []
    if woven:           # first of all: every other step would smear the two moments together
        step = f"bwdif=mode={'send_field' if smooth else 'send_frame'}"
        if spans and not smooth:    # twice as many pictures cannot be made for only a part of the video
            step += ":enable='" + "+".join(f"gte(t,{start:g})*lt(t,{end:g})" for start, end in spans) + "'"
        steps.append(step)
    if s.get("blocks", False):
        steps.append("deblock=filter=strong:block=8")
    if s.get("flicker", False):
        steps.append("deflicker=size=9:mode=am")
    if noise:
        # Brightness carries the detail and colour the ugliest specks, so colour is cleaned harder.
        steps.append(f"hqdn3d={16 * noise:.2f}:{20 * noise:.2f}:{24 * noise:.2f}:{28 * noise:.2f}")
    sharpen = float(s.get("sharpen", 0))
    if sharpen:
        steps.append(f"unsharp=5:5:{sharpen:.2f}:5:5:0")
    if not steps:
        raise Stop("video.nothing-to-do", "every step is turned off and the video has no comb lines",
                   "raise 'noise', or turn on 'flicker' or 'blocks'")
    look = _sdr(info) + _square(info)
    # The clean picture needs a finer encoder setting, or its smooth areas turn into blocks again.
    out = os.path.join(out_dir, "video.mp4")
    _run(["-i", inp, "-vf", ",".join(steps) + "," + look + "setsar=1",
          *_video_encode_args("mp4", crf=18), *_keep_tracks(inp), out])
    made = _video_out(out, "mp4")
    made["props"]["comb_lines_removed"] = woven
    return {"video": made}


def video_stabilize_deshake(inp, s, out_dir):
    # FFmpeg only takes multiples of 16. The next one up still searches as far as was asked.
    rx, ry = (-(-int(s.get(name, 16)) // 16) * 16 for name in ("rx", "ry"))
    out = os.path.join(out_dir, "video.mp4")
    _run(["-i", inp, "-vf", f"deshake=rx={rx}:ry={ry}"] + _video_encode_args() + _keep_tracks(inp) + [out])
    return {"video": _video_out(out, "mp4")}


# FFmpeg reads \ and { as commands, also in a caption such as C:\new, and writes & and < to WebVTT as they are, where they are commands.
# Private characters stand for them meanwhile, and end up as these. ASS has no way to write a plain \, so an invisible joiner
# keeps it from being a command.
_CAPTION_TEXT = {"srt": {}, "vtt": {"&": "&amp;", "<": "&lt;", ">": "&gt;"}, "ass": {"\\": "\\\u2060", "{": "\\{", "}": "\\}"}}
_ASS_COMMANDS = r"\{[^{}]*\}|\\[Nn]"
_CHARACTER_REFERENCE = r"(?:\w+|#\w+);"
_CAPTION_COMMANDS = {
    ".srt": (r"\{\\[^{}]*\}|\{[YyFfSsCcPp]:[^{}]*\}"
             r"|</?(?:[abiu]|br|big|center|code|div|em|font|lang|rb|rt|ruby|s|small|span|strike|strong|sub|sup|tt)(?:\s*/?>|\s+[a-z-]+\s*=[^<>]*>)"),
    ".vtt": r"</?[a-z][^<>]*>|<[\d:.]+>", ".ass": _ASS_COMMANDS, ".ssa": _ASS_COMMANDS}


def _without_drawings(text):
    """ASS text without its vector drawings, which other subtitle formats would show as letters and numbers."""
    def line(found):
        parts, drawing, shown = re.split(r"(\{[^{}]*\})", found[2]), False, []
        for part in parts:
            if part.startswith("{"):
                for scale in re.findall(r"\\p(\d+)", part):        # \p1 starts a drawing and \p0 ends it
                    drawing = int(scale) > 0
                shown.append(part)
            elif not drawing:
                shown.append(part)
        kept = "".join(shown)
        if kept != found[2] and not re.sub(r"\{[^{}]*\}|\\[Nnh]|\s", "", kept):
            return ""                   # the line was nothing but a drawing
        return found[1] + kept + found[3]

    return re.sub(r"(?m)^(Dialogue:(?:[^,\n]*,){9})([^\n]*)(\n?)", line, text)


def _free_characters(text):
    """Private characters that this text does not use itself, to stand for the ones FFmpeg would act on."""
    start = next(start for start in range(0x10FF00, 0x100000, -6) if not re.search(f"[{chr(start)}-{chr(start + 5)}]", text))
    return {char: chr(start + n) for n, char in enumerate("\\{}&<>")}


def _shield_captions(text, ext, shields):
    """Hide the characters that a caption shows but FFmpeg would take for commands."""
    commands, hidden = re.compile(f"({_CAPTION_COMMANDS[ext]})", re.IGNORECASE), str.maketrans(shields)

    def character(entity):
        # html.unescape also accepts prefixes of unknown names and malformed numbers.
        token = entity[0]
        if re.fullmatch(r"&#(?:[0-9]+|[xX][0-9a-fA-F]+);", token):
            char = html.unescape(token)
        else:
            char = html.entities.html5.get(token[1:], token)
        return " " if char in "\r\n" else char.translate(hidden)

    def shield(caption):
        if ext in (".srt", ".vtt"):
            caption = re.sub("&" + _CHARACTER_REFERENCE, character, caption)
        else:     # undo what is written for ASS above, and \h is a space that does not break
            for written, char in ("\\\u2060", "\\"), ("\\{", "{"), ("\\}", "}"):
                caption = caption.replace(written, shields[char])
            caption = caption.replace("\\h", "\u00a0")
        parts = commands.split(caption)     # every second part is a command
        parts[::2] = [part.translate(hidden) for part in parts[::2]]
        return "".join(parts)

    if ext == ".vtt":       # a tag can go on in the next line
        text = re.sub(r"(<[a-z][^<>\n]*)\n([^<>\n-]*>)", r"\1 \2", text, flags=re.IGNORECASE)
    lines = text.split("\n")
    for n, line in enumerate(lines):
        if ext in (".ass", ".ssa"):
            head = re.match(r"Dialogue:(?:[^,]*,){9}", line)
            lines[n] = head[0] + shield(line[head.end():]) if head else line
        elif not CUE_TIMES.match(line.strip()):
            lines[n] = shield(line)
    return "\n".join(lines)


def video_subtitle_convert(inp, s, out_dir):
    fmt = s.get("format", "vtt")
    codec = {"srt": "srt", "vtt": "webvtt", "ass": "ass"}[fmt]
    out = os.path.join(out_dir, f"subtitles.{fmt}")
    with tempfile.TemporaryDirectory(dir=out_dir) as stage:
        source, ext, shields = inp, os.path.splitext(inp)[1].lower(), {}
        if ext in _CAPTION_COMMANDS:
            text, source = _read_subtitles(inp), os.path.join(stage, f"subtitles{ext}")
            if ext in (".ass", ".ssa") and fmt != "ass":
                text = _without_drawings(text)
            shields = _free_characters(text)
            with open(source, "w", encoding="utf-8", newline="\n") as f:
                f.write(_shield_captions(text, ext, shields))
        _run(["-i", source, "-c:s", codec, out])
    with open(out, encoding="utf-8", newline="") as f:
        text = f.read()
    if fmt == "srt" and shields:
        # Escape shielded text that looks like markup. Actual styling tags from FFmpeg are already literal.
        amp, left, right = (shields[char] for char in "&<>")
        text = re.sub(rf"{amp}(?={_CHARACTER_REFERENCE})", "&amp;", text)
        text = re.sub(rf"{left}(/?[A-Za-z][^{left}{right}\r\n]*){right}", r"&lt;\1&gt;", text)
    with open(out, "w", encoding="utf-8", newline="") as f:
        f.write(text.translate({ord(shield): _CAPTION_TEXT[fmt].get(char, char) for char, shield in shields.items()}))
    return {"subtitle": {"path": out, "format": fmt, "props": {"format": fmt}}}


def _track_subtitles(path, folder):
    """A copy of the subtitles in which FFmpeg only finds the commands that are meant as such.

    A track inside a video cannot be corrected afterwards, so an invisible joiner keeps the others from being one.
    """
    ext = os.path.splitext(path)[1].lower()
    if ext == ".vtt":       # FFmpeg adds its own marks when it reads this format
        plain = video_subtitle_convert(path, {"format": "srt"}, folder)["subtitle"]["path"]
        if not os.path.getsize(plain):      # nobody speaks, and FFmpeg refuses an empty SRT file
            return _utf8_subtitles(path, folder)
        path, ext = plain, ".srt"
    if ext not in _CAPTION_COMMANDS:
        return _utf8_subtitles(path, folder)
    text = _read_subtitles(path)
    shields = _free_characters(text)
    text = _shield_captions(text, ext, shields)
    text = re.sub(rf"{shields['&']}(?={_CHARACTER_REFERENCE})", "&\u2060", text)
    copy = os.path.join(folder, f"track{ext}")
    with open(copy, "w", encoding="utf-8", newline="\n") as f:
        f.write(text.translate({ord(shield): char + "\u2060" * (char in "\\{<") for char, shield in shields.items()}))
    return copy


def video_subtitle_add_track(inp, s, out_dir, subtitle):
    fmt = s.get("format", "mp4")
    language = str(s.get("language") or "und").lower()
    if not re.fullmatch("[a-z]{3}", language):
        raise ValueError(f"language must be a three-letter code such as eng, not {language!r}")
    codec = {"mp4": "mov_text", "mkv": "srt"}[fmt]
    if fmt == "mkv" and subtitle.lower().endswith((".ass", ".ssa")):
        codec = "ass"
    out = os.path.join(out_dir, f"video.{fmt}")
    # the new track goes first, so its language tag is always subtitle stream 0
    args = ["-map", "0:v", "-map", "0:a?", "-map", "1:s:0", "-map", "0:s?"]
    if fmt == "mkv" and inp.lower().endswith(".mkv"):
        # Keep existing subtitle styles and attached fonts. Only encode the new track.
        args += ["-map", "0:t?", "-c", "copy", "-c:s:0", codec]
    else:
        args += ["-c", "copy", "-c:s", codec]
    with tempfile.TemporaryDirectory(dir=out_dir) as stage:
        # a track that stays ASS is copied as it is
        source = (_utf8_subtitles if codec == "ass" else _track_subtitles)(subtitle, stage)
        _run(["-i", inp, "-i", source] + args
             + ["-metadata:s:s:0", f"language={language}", out])
    return {"video": _video_out(out, fmt)}


def _small_pictures(path, fps, *, color=False):
    """A tiny copy of every picture at this rate, for counting and matching."""
    pix_fmt = "rgb24" if color else "gray"
    frame_size = 64 * 36 * (3 if color else 1)
    run = subprocess.run([FFMPEG, "-v", "error", "-nostdin", "-i", path, "-map", "0:V:0", "-vf",
                          f"fps={fps:g}:start_time=0,scale=64:36:flags=area,format={pix_fmt}", "-f", "rawvideo", "-"],
                         capture_output=True)
    if run.returncode or not run.stdout:
        raise RuntimeError("could not read the picture: " + run.stderr.decode("utf-8", "replace")[-500:])
    return [run.stdout[n:n + frame_size] for n in range(0, len(run.stdout), frame_size)]


def _loop_frame_distance(first, other, *, matching=True):
    """Measure RMS color change, stopping early for clearly different match candidates."""
    squared = 0
    maximum = len(first) * 6 ** 2
    for a, b in zip(first, other):
        delta = abs(a - b)
        squared += delta ** 2
        if matching and (delta > 64 or squared > maximum):
            return math.inf
    return math.sqrt(squared / len(first))


def _loop_point(pictures, shortest, lookahead):
    """Keep pictures through the point that best matches the opening movement."""
    scores = {}
    opening = _loop_frame_distance(pictures[0], pictures[1], matching=False)
    for end in range(shortest, len(pictures) - lookahead):
        start = _loop_frame_distance(pictures[0], pictures[end])
        if not math.isfinite(start):
            continue
        movement = _loop_frame_distance(pictures[lookahead], pictures[end + lookahead])
        if not math.isfinite(movement):
            continue
        # A hard reset also repeats the opening exactly. Compare the actual cut
        # to one step of motion on either side, allowing a little encoding noise.
        closing = _loop_frame_distance(pictures[end - 2], pictures[end - 1], matching=False) if end > 1 else 0
        cut = _loop_frame_distance(pictures[end - 1], pictures[0], matching=False)
        if cut <= 2 * max(opening, closing) + 3:
            scores[end] = (start + movement) / 2
    if not scores:
        raise Stop("video.no-loop-point", "no smooth cut back to the opening was found",
                   "use the blend or boomerang style")
    best = min(scores.values())
    # Several cycles match about equally well, so keep the longest of them.
    return max(end for end, score in scores.items() if score <= best * 1.1 + 0.1)


def _slide_picture(picture, path, width, height, fit):
    """Write one picture at twice the video's size, so that a slow zoom stays smooth."""
    width, height = width * 2, height * 2
    if fit == "contain":
        shape = (f"scale={width}:{height}:force_original_aspect_ratio=decrease:flags=lanczos,"
                 f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:black")
    else:
        shape = (f"scale={width}:{height}:force_original_aspect_ratio=increase:flags=lanczos,"
                 f"crop={width}:{height}")
    # See-through parts go on black. The premultiply filter is undone when the next file is written, so this lays the picture over black.
    _run(["-i", picture, "-map", "0:V:0", "-vf",
          "format=rgba,split[under][over];[under]drawbox=color=black:t=fill:replace=1[black];"
          f"[black][over]overlay=format=gbrp,format=rgb24,scale=iw*sar:ih,setsar=1,{shape}",
          "-frames:v", "1", path])


def video_timeline_slideshow(inp, s, out_dir, audio=None, beats=None):
    pictures = [inp] + _split_paths(str(s.get("extra_images") or ""))
    if len(pictures) > slides.MOST_PICTURES:
        raise Stop("video.too-many-pictures", f"a slideshow takes up to {slides.MOST_PICTURES} pictures",
                   "use fewer pictures")
    for number, picture in enumerate(pictures, 1):
        if not os.path.isfile(picture) or not _probe(picture)["has_video"]:
            raise Stop("video.no-picture", f"picture {number} cannot be read", "give an image file for every picture")
    music = None
    if audio:
        sound = _probe(audio)
        if not sound["has_audio"] or not sound["duration"]:
            raise Stop("video.no-sound", "the music file has no sound", "choose a file with an audio track")
        music = sound["duration"]
    fps = int(s.get("fps", 30))
    try:
        times = slides.read_beats(beats) if beats else None
        runs = slides.plan(len(pictures), fps=fps, seconds=float(s.get("seconds", 1.0)),
                           every=int(s.get("beats_per_picture", 1)), first=int(s.get("first_beat", 1)),
                           beats=times, music=music)
    except ValueError as exc:
        raise Stop("video.bad-beats", str(exc), "make the file with audio.analyze.beats on the same music")
    except OverflowError as exc:
        raise Stop("video.too-long", str(exc), "use shorter music or fewer pictures")
    punch, drift = float(s.get("punch", 0.04)), float(s.get("drift", 0.0))
    fit = str(s.get("fit", "cover"))
    out = os.path.join(out_dir, "slideshow.mp4")
    with tempfile.TemporaryDirectory(dir=out_dir) as folder:
        width, height = int(s.get("width", 0)), int(s.get("height", 0))
        if not width or not height:
            # decode the first picture, so that a phone photo that is stored sideways keeps its upright shape
            first = os.path.join(folder, "size.png")
            _run(["-i", pictures[0], "-vf", "scale=iw*sar:ih", "-frames:v", "1", first])
            shown = _png_props(first)
            width, height = slides.dimensions(shown["width"], shown["height"], width, height)
        width, height = max(2, width // 2 * 2), max(2, height // 2 * 2)
        made = {}
        args = [FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
                "-f", "image2pipe", "-framerate", str(fps), "-c:v", "png", "-i", "-"]
        if audio:
            args += ["-i", audio, "-map", "0:v:0", "-map", "1:a:0", "-af", "apad"]
        args += ["-vf", "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p"]
        args += _video_encode_args("mp4", crf=18)
        args += ["-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
                 "-t", f"{sum(n for _, n in runs) / fps:.6f}", out]
        with open(os.path.join(folder, "ffmpeg.log"), "w+b") as log:
            encoder = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=log)
            try:
                for index, (number, frames) in enumerate(runs):
                    if number not in made:
                        made[number] = os.path.join(folder, f"{number}.png")
                        _slide_picture(pictures[number], made[number], width, height, fit)
                    zoom = slides.zoom_expression(punch if index else 0, drift, fps)     # the video opens at rest
                    move = (f"zoompan=z='{zoom}':x='iw/2-iw/zoom/2':y='ih/2-ih/zoom/2'"
                            f":d={frames}:s={width}x{height}:fps={fps}")
                    subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-nostdin", "-i", made[number],
                                    "-vf", move, "-frames:v", str(frames), "-c:v", "png",
                                    "-f", "image2pipe", "-"], stdout=encoder.stdin, check=True)
                encoder.stdin.close()
                encoder.wait()
            finally:
                if encoder.poll() is None:
                    encoder.kill()
                    encoder.wait()
            if encoder.returncode:
                log.seek(0)
                raise RuntimeError("ffmpeg failed: " + log.read()[-800:].decode("utf-8", "replace"))
    result = _video_out(out, "mp4")
    result["props"].update({"pictures": len(pictures), "changes": len(runs) - 1})
    return {"video": result}


def _archive_files(zip_path):
    """Find files of a ZIP by the name in a shot list: the full path, any case, or only the file name."""
    try:
        with zipfile.ZipFile(zip_path) as zf:
            entries = [e for e in zf.infolist() if not e.is_dir() and not e.filename.startswith("__MACOSX/")]
    except zipfile.BadZipFile as exc:
        raise animatic.Stop("pictures.unreadable", "the archive of pictures is not a ZIP file", "zip the pictures again") from exc

    def plain(name):
        return unicodedata.normalize("NFC", name.replace("\\", "/")).removeprefix("./")

    def find(name, shot):
        name = plain(name)
        for same in (lambda n: n == name, lambda n: n.lower() == name.lower(),
                     lambda n: n.rsplit("/", 1)[-1].lower() == name.rsplit("/", 1)[-1].lower()):
            found = [e for e in entries if same(plain(e.filename))]
            if len(found) > 1:
                raise animatic.Stop("pictures.ambiguous", f"shot {shot}: the archive has {len(found)} files that could be {name}",
                                    "write the folder too, such as scene1/" + name.rsplit("/", 1)[-1])
            if found:
                return found[0]
        return None
    return find


def _unpack(zip_path, entry, path, shot):
    if entry.file_size > 300 * 2 ** 20:
        raise animatic.Stop("pictures.too_large", f"shot {shot}: {entry.filename} is larger than 300 MB", "use a smaller file")
    try:
        with zipfile.ZipFile(zip_path) as zf, zf.open(entry) as source, open(path, "wb") as target:
            shutil.copyfileobj(source, target)
    except (RuntimeError, NotImplementedError, zipfile.BadZipFile, zlib.error, EOFError) as exc:
        raise animatic.Stop("pictures.unreadable", f"shot {shot}: {entry.filename} cannot be unpacked: {exc}",
                            "zip the pictures again, without a password") from exc


def _marks_script(width, height, events, size):
    """Text in the corners and at the foot of the picture, as an ASS script. events are (start, end, style, text)."""
    edge = round(min(width, height) * .035)
    looks = {"Shot": 7, "Clock": 9, "Line": 2, "Card": 5}
    lines = ["[Script Info]", "ScriptType: v4.00+", f"PlayResX: {width}", f"PlayResY: {height}", "WrapStyle: 0",
             "ScaledBorderAndShadow: yes", "", "[V4+ Styles]",
             "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, "
             "Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, "
             "MarginR, MarginV, Encoding"]
    lines += [f"Style: {name},{CAPTION_FONT},{size},&H00FFFFFF,&H00FFFFFF,&H60000000,&H60000000,0,0,0,0,100,100,0,0,4,"
              f"0,{max(2, size * .2):.1f},{place},{edge},{edge},{edge},-1" for name, place in looks.items()]
    lines += ["", "[Events]", "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text"]
    lines += [f"Dialogue: 0,{_ass_time(start)},{_ass_time(end)},{style},,0,0,0,,{_ass_text(html.escape(text))}"
              for start, end, style, text in events]
    return "\n".join(lines) + "\n"


def _animatic_sound(planned, voices, voice, music, level, total, rate, folder):
    """Input arguments and the filter graph for the temporary sound, or nothing if there is none."""
    seconds, inputs, graph, parts = float(total / rate), [], [], []
    same = "aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo"
    for shot in planned:
        if shot["id"] in voices:
            inputs += ["-i", voices[shot["id"]]]
            parts.append(f"{same},adelay={round(Fraction(shot['spoken']) / rate * 48000)}S:all=1")
    if voice:
        inputs += ["-i", voice]
        parts.append(same)
    if music:
        inputs += ["-i", music]
        fade = min(1.0, seconds / 4)
        parts.append(f"{same},volume={level}dB,atrim=end={seconds:.6f},"
                     f"afade=t=out:st={seconds - fade:.6f}:d={fade:.6f}")
    if not parts:
        return [], []
    for number, part in enumerate(parts, start=1):
        graph.append(f"[{number}:a:0]{part}[a{number}]")
    graph.append("".join(f"[a{n}]" for n in range(1, len(parts) + 1)) + f"amix=inputs={len(parts)}:normalize=0,"
                 f"alimiter=limit=0.95:level=0,apad,atrim=end={seconds:.6f}[aout]")
    with open(os.path.join(folder, "sound.txt"), "w", encoding="utf-8") as f:
        f.write(";\n".join(graph))
    return inputs, ["-/filter_complex", "sound.txt", "-map", "0:v:0", "-map", "[aout]"]


def _sound_seconds(path, code, what):
    try:
        info = _probe(path)
    except (RuntimeError, ValueError, OSError) as exc:
        raise animatic.Stop(code, f"{what} cannot be read", "use a sound file such as WAV or MP3") from exc
    if not info["has_audio"]:
        raise animatic.Stop(code, f"{what} has no sound", "use a sound file such as WAV or MP3")
    return info["duration"]


def video_generate_animatic(inp, s, out_dir, pictures=None, voice=None, music=None):
    rate = animatic.RATES[str(s.get("fps", "24"))]
    planned = animatic.plan(animatic.read_shots(inp), rate, words_per_minute=float(s.get("words_per_minute", 160)))
    width, height = animatic.frame_size(str(s.get("aspect", "16:9")), int(s.get("short_side", 720)))
    marks = [m.strip() for m in str(s.get("burn_in", "shot,timecode,dialogue")).split(",") if m.strip()]
    if any(m not in animatic.MARKS for m in marks):
        raise animatic.Stop("setting.invalid", f"burn_in knows {', '.join(animatic.MARKS)}", "leave it empty for a clean picture")
    voice, music = (os.path.abspath(path) if path else None for path in (voice, music))
    for path, what in ((voice, "voice"), (music, "music")):
        if path:
            _sound_seconds(path, f"{what}.unreadable", f"the {what}")
    find = _archive_files(pictures) if pictures else lambda name, shot: None
    total, out = planned[-1]["end"], os.path.join(os.path.abspath(out_dir), "animatic.mp4")
    with tempfile.TemporaryDirectory(dir=out_dir) as folder:
        folder = os.path.abspath(folder)
        shutil.copyfile(os.path.join(FILES, "Poppins-ExtraBold.ttf"), os.path.join(folder, "font.ttf"))
        # look for every file and check every line before any picture is made
        entries, voices, missing = {}, {}, []
        for number, shot in enumerate(planned):
            if shot["picture"]:
                entries[number] = find(shot["picture"], shot["id"])
                if entries[number] is None:
                    if s.get("missing_picture", "stop") == "stop":
                        raise animatic.Stop("pictures.missing", f"shot {shot['id']}: there is no picture {shot['picture']}"
                                            + (" in the archive" if pictures else ", because no pictures were given"),
                                            "add it to the archive, or set missing_picture to card")
                    missing.append(shot["id"])
            if shot["voice"]:
                entry = find(shot["voice"], shot["id"])
                if entry is None:
                    raise animatic.Stop("voice.missing", f"shot {shot['id']}: there is no sound {shot['voice']} in the archive",
                                        "add it to the archive with the pictures")
                voices[shot["id"]] = f"v{number}" + os.path.splitext(entry.filename)[1]
                path = os.path.join(folder, voices[shot["id"]])
                _unpack(pictures, entry, path, shot["id"])
                shot["needs"], shot["measured"] = _sound_seconds(path, "voice.unreadable", f"shot {shot['id']}: {shot['voice']}"), True
        ends = animatic.check_dialogue(planned, rate, s.get("long_dialogue", "stop") == "run-on")

        def at(frame):
            return animatic.hundredths(frame, rate)
        events = []
        for shot in planned:
            if "shot" in marks:
                events.append((at(shot["start"]), at(shot["end"]), "Shot", shot["id"]))
            if "dialogue" in marks and shot["dialogue"]:
                said = f"{shot['speaker']}: {shot['dialogue']}" if shot["speaker"] else shot["dialogue"]
                events.append((at(shot["spoken"]), at(ends[shot["id"]]), "Line", said))
        if "timecode" in marks:
            events += [(at(n), at(n + 1), "Clock", animatic.timecode(n, rate)) for n in range(total)]
        with open(os.path.join(folder, "marks.ass"), "w", encoding="utf-8") as f:
            f.write(_marks_script(width, height, events, round(min(width, height) * .045)))

        made = {}

        def canvas(number):
            """The picture of a shot, as large as its closest view needs."""
            shot, entry = planned[number], entries.get(number)
            close = max(shot["from"][2], shot["to"][2]) if entry else 1
            key = (entry.filename if entry else number, close)
            if key not in made:
                made[key] = path = os.path.join(folder, f"p{number}.png")
                wide, high = round(width * close / 2), round(height * close / 2)
                if entry:
                    source = os.path.join(folder, "source" + os.path.splitext(entry.filename)[1].lower())
                    _unpack(pictures, entry, source, shot["id"])
                    try:
                        _slide_picture(source, path, wide, high, str(s.get("fit", "contain")))
                    except RuntimeError as exc:
                        raise animatic.Stop("pictures.unreadable", f"shot {shot['id']}: {entry.filename} is not a picture that can be read",
                                            "use PNG or JPEG") from exc
                else:
                    text = shot["note"] or (f"no picture: {shot['picture']}" if shot["picture"] else shot["id"])
                    with open(os.path.join(folder, "card.ass"), "w", encoding="utf-8") as f:
                        f.write(_marks_script(wide * 2, high * 2, [(0, 9, "Card", text)], round(min(wide, high) * .14)))
                    _run(["-f", "lavfi", "-i", f"color=0x3A3F47:s={wide * 2}x{high * 2}:r=1",
                          "-vf", "format=rgb24,ass=card.ass:fontsdir=.", "-frames:v", "1", path], cwd=folder)
            return made[key]

        def view(number, clock):
            """One picture as a stream of frames. A card stays still, so that its text can be read."""
            move = animatic.camera_filter(planned[number], clock) if entries.get(number) else None
            return "loop=loop=-1:size=1,format=gbrp," + (f"{move},scale={width}:{height}:flags=bicubic" if move else "null")

        def draw(number, target):
            """Send every frame of one shot to the encoder."""
            shot, frames = planned[number], planned[number]["end"] - planned[number]["start"]
            inputs, chain = ["-i", canvas(number)], view(number, "(on-1)")      # the filter counts from 1
            if shot["transition"] == "black":
                chain += f",fade=t=in:start_frame=0:nb_frames={shot['blend']}"
            if number + 1 < len(planned) and planned[number + 1]["transition"] == "black":
                dark = min(planned[number + 1]["blend"], frames)
                chain += f",fade=t=out:start_frame={frames - dark}:nb_frames={dark}"
            graph = f"[0:v]{chain}[v]"
            if shot["transition"] == "dissolve":        # the shot before holds its last frame and fades away
                before = planned[number - 1]
                inputs += ["-i", canvas(number - 1)]
                graph = (f"[0:v]{chain}[new];[1:v]{view(number - 1, str(before['end'] - before['start'] - 1))},format=gbrap,"
                         f"fade=t=out:start_frame=0:nb_frames={shot['blend'] + 1}:alpha=1,"
                         f"trim=start_frame=1:end_frame={shot['blend'] + 1},setpts=PTS-STARTPTS[old];[new][old]overlay=format=gbrp:eof_action=pass[v]")
            done = subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-nostdin"] + inputs
                                  + ["-filter_complex", graph, "-map", "[v]", "-frames:v", str(frames), "-f", "rawvideo",
                                     "-pix_fmt", "rgb24", "-"], stdout=target, stderr=subprocess.PIPE)
            if done.returncode:
                raise RuntimeError(f"shot {shot['id']} was not drawn: " + done.stderr[-600:].decode("utf-8", "replace"))

        sound, mix = _animatic_sound(planned, voices, voice, music, float(s.get("music_level", -14)), total, rate, folder)
        args = [FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24",
                "-s", f"{width}x{height}", "-framerate", f"{rate.numerator}/{rate.denominator}", "-i", "-"] + sound + mix
        args += ["-vf", ("ass=marks.ass:fontsdir=.," if events else "") + "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p"]
        args += _video_encode_args("mp4", crf=20)
        args += ["-ar", "48000", "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", out]
        with open(os.path.join(folder, "encoder.log"), "w+b") as log:
            encoder = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=log, cwd=folder)
            try:
                for number in range(len(planned)):
                    draw(number, encoder.stdin)
                encoder.stdin.close()
                encoder.wait()
            except (RuntimeError, OSError):
                if encoder.poll() is None:
                    raise
            finally:
                if encoder.poll() is None:
                    encoder.kill()
                    encoder.wait()
            if encoder.returncode:
                log.seek(0)
                raise RuntimeError("ffmpeg failed: " + log.read()[-800:].decode("utf-8", "replace"))
    captions, listing = os.path.join(out_dir, "animatic.srt"), os.path.join(out_dir, "timing.json")
    with open(captions, "w", encoding="utf-8", newline="\n") as f:
        f.write(animatic.subtitles(planned, ends, rate))
    report = animatic.timing(planned, ends, rate, missing)
    with open(listing, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2, ensure_ascii=False)
    result = _video_out(out, "mp4")
    result["props"].update({"frames": total, "shots": len(planned)})
    return {"video": result,
            "subtitle": {"path": captions, "format": "srt", "props": {"cues": sum(1 for shot in planned if shot["dialogue"])}},
            "timing": {"path": listing, "format": "json", "props": {"frames": total, "shots": len(planned)}}}


def video_timeline_loop(inp, s, out_dir):
    info = _probe(inp, exclude_cover_art=True)
    if not info["has_video"]:
        raise Stop("video.no-picture", "the file has no picture", "choose a file with a video track")
    fps = _playback_rate(info)
    style = str(s.get("style", "blend"))
    pictures = _small_pictures(inp, fps, color=style == "match")
    frames = len(pictures)
    picture = (f"[0:V:0]{_sdr(info)}{_square(info)}scale=trunc(iw/2)*2:trunc(ih/2)*2,"
               f"fps={fps:g}:start_time=0,format=yuv420p")
    # Every part restarts its clock, and xfade and concat need a constant rate.
    clock = f"setpts=PTS-STARTPTS,fps={fps:g}"
    boomerang = style == "boomerang"
    if boomerang:
        # reversing holds every picture in memory
        if frames > 15 * fps:
            raise Stop("video.too-long", f"a boomerang takes up to 15 s and this lasts {frames / fps:.2f} s",
                       "trim the video first, or use the blend style")
        if frames < 3:
            raise Stop("video.too-short", "a boomerang needs at least 3 frames", "use a longer clip")
        # the turning points are not repeated, so neither end pauses
        graph = [f"{picture},split[forward][spare]",
                 f"[spare]trim=start_frame=1:end_frame={frames - 1},reverse,{clock}[back]",
                 "[forward][back]concat=n=2:v=1:a=0[vout]"]
    elif style == "match":
        shortest = round(fps)
        lookahead = max(1, round(fps * 0.1))
        if frames <= shortest + lookahead:
            raise Stop("video.too-short", "finding a loop point needs more than a second of video",
                       "use the blend style or a longer clip")
        keep = _loop_point(pictures, shortest, lookahead)
        graph = [f"{picture},trim=end_frame={keep},setpts=PTS-STARTPTS[vout]"]
    else:
        overlap = max(1, round(float(s.get("overlap", 0.5)) * fps))
        if frames <= overlap * 2:
            raise Stop("video.too-short",
                       f"the video lasts {frames / fps:.2f} s and must be longer than twice the overlap",
                       "use a shorter overlap or a longer clip")
        # Play from the end of the overlap, then fade the last pictures into the first ones.
        # With only one transition frame, both ends contribute equally to that frame.
        transition = ("blend=all_mode=average:shortest=1" if overlap == 1
                      else f"xfade=transition=fade:duration={overlap / fps:.6f}:offset=0")
        graph = [f"{picture},split=3[a][b][c]",
                 f"[a]trim=start_frame={overlap}:end_frame={frames - overlap},{clock}[body]",
                 f"[b]trim=start_frame={frames - overlap},{clock}[tail]",
                 f"[c]trim=end_frame={overlap},{clock}[head]",
                 f"[tail][head]{transition}[mix]",
                 "[body][mix]concat=n=2:v=1:a=0[vout]"]
    sound = info["has_audio"] and not boomerang
    if sound and style == "match":
        length = keep / fps
        # a very short fade at both ends so the sound does not click where it repeats
        graph.append(f"[0:a:0]aresample=async=1:first_pts=0,apad,atrim=end={length:.6f},"
                     f"afade=t=in:d=0.01,afade=t=out:st={length - 0.01:.6f}:d=0.01[aout]")
    elif sound:
        length, fade = frames / fps, overlap / fps
        reset = "asetpts=PTS-STARTPTS"
        graph += [f"[0:a:0]aresample=async=1:first_pts=0,apad,atrim=end={length:.6f},asplit=3[d][e][f]",
                  f"[d]atrim=start={fade:.6f}:end={length - fade:.6f},{reset}[middle]",
                  f"[e]atrim=start={length - fade:.6f},{reset},afade=t=out:d={fade:.6f}[out]",
                  f"[f]atrim=end={fade:.6f},{reset},afade=t=in:d={fade:.6f}[in]",
                  "[out][in]amix=inputs=2:normalize=0[joined]",
                  "[middle][joined]concat=n=2:v=0:a=1[aout]"]
    out = os.path.join(out_dir, "loop.mp4")
    args = ["-i", inp, "-filter_complex", ";".join(graph), "-map", "[vout]"]
    args += ["-map", "[aout]"] if sound else ["-an"]
    _run(args + _video_encode_args("mp4") + [out])
    return {"video": _video_out(out, "mp4")}


# The sound of a recording often starts after the picture. Fill that gap with silence before a filter restarts the clock.
SOUND_FROM_START = "aresample=async=1:first_pts=0"


def _picture_in_play(source=0):
    """A second output that reads one picture, if there is any, and keeps nothing.

    In a transport stream FFmpeg counts from the first stream that is used. With only the sound in use,
    sound that starts late would count from its own start and lose the silence before it.
    """
    return ["-map", f"{source}:V:0?", "-frames:v", "1", "-f", "null", "-"]


def video_timeline_change_speed(inp, s, out_dir):
    factor = float(s.get("factor", 1.5))
    info = _probe(inp)
    out = os.path.join(out_dir, "video.mp4")
    look = f"setpts=PTS/{factor:.6f}"
    # Pick the frames that stay evenly. The encoder drops them late, which leaves some too many at the end.
    # Recordings from a browser claim up to 1000 frames a second and have far fewer.
    if factor > 1 and 0 < info["tick_rate"] <= 240:
        look += ",fps=source_fps:eof_action=pass"
    args = ["-i", inp, "-vf", look]
    if info["has_audio"]:
        args += ["-af", f"{SOUND_FROM_START},{_atempo_chain(factor)}"]
    args += _video_encode_args() + [out]
    _run(args)
    return {"video": _video_out(out, "mp4")}


def video_timeline_slow_motion(inp, s, out_dir):
    info = _probe(inp, exclude_cover_art=True)
    if not info["has_video"]:
        raise Stop("video.no-picture", "this file has no picture to slow down", "choose a video")
    speed, longest = float(s.get("speed", 0.5)), 120
    source = next((f for f in (info["tick_rate"], info["fps"]) if 1 <= f <= 1000), 30)
    fps = float(s.get("fps", 0)) or min(source, 60)
    length = info["duration"] / speed
    # Cameras that film 120 pictures a second have enough of them: show those before drawing any new ones.
    enough = source * speed >= fps * 0.99
    method = "camera" if enough else str(s.get("method", "smooth"))
    if method == "smooth" and length > longest:
        raise Stop("video.too-long", f"the result would last {length:.0f} s, and drawing new pictures for more than "
                   f"{longest} s takes hours", "trim the part to slow down first, or use the blend or repeat method")
    count = max(1, round(length * fps))
    # The fine clock matters: on that of the video itself, new pictures land on the wrong moment and movement jerks.
    # Copies of the last picture give the search something to look ahead to.
    look = f"fps={source:g}:start_time=0,tpad=stop=3:stop_mode=clone,settb=1/90000,setpts=N/{source:g}/{speed:.6f}/TB"
    between = {"camera": f"fps={fps:g}", "repeat": f"fps={fps:g}",
               "blend": f"minterpolate=fps={fps:g}:mi_mode=blend",
               "smooth": f"minterpolate=fps={fps:g}:mi_mode=mci:mc_mode=aobmc:me_mode=bidir:vsbmc=1"}[method]
    out, sound = os.path.join(out_dir, "video.mp4"), info["has_audio"] and s.get("sound", "stretch") == "stretch"
    args = ["-i", inp, "-map", "0:V:0", "-vf", f"{_sdr(info)}{_square(info)}{look},{between},setsar=1,format=yuv420p",
            "-frames:v", str(count)]
    if sound:
        args += ["-map", "0:a:0", "-af", f"{SOUND_FROM_START},{_atempo_chain(speed)},apad,atrim=end={count / fps:.6f}"]
    else:
        args += ["-an"]
    _run([*args, "-r", f"{fps:g}", *_video_encode_args("mp4", crf=20), out])
    made = _video_out(out, "mp4")
    made["props"].update(fps=round(fps, 3), new_pictures=method in ("smooth", "blend"))
    return {"video": made}


def _repair_canvas(info, width, height, fit):
    # Work in display coordinates for anamorphic and upright phone footage.
    if fit == "cover":
        resize = (f"scale={width}:{height}:force_original_aspect_ratio=increase:"
                  f"force_divisible_by=2,crop={width}:{height}")
    elif fit == "contain":
        resize = (f"scale={width}:{height}:force_original_aspect_ratio=decrease:"
                  f"force_divisible_by=2,pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:black")
    else:
        raise ValueError("fit must be cover or contain")
    return _sdr(info) + _square(info) + resize + ",setsar=1,format=yuv420p"


def video_timeline_replace_range(inp, s, out_dir, replacement):
    start = float(s.get("start", 0))
    end = float(s.get("end", 0.5))
    if not 0 <= start < end <= 86400:
        raise Stop("video.invalid-range", "The end must be later than the start",
                   "Choose a positive interval within the original clip")
    short = s.get("short", "hold")
    if short not in ("hold", "reveal"):
        raise ValueError("short must be hold or reveal")
    source = _probe(inp, exclude_cover_art=True)
    take = _probe(replacement, exclude_cover_art=True)
    for info in (source, take):
        if not info["has_video"]:
            raise Stop("video.missing-picture", "Both files need moving picture streams",
                       "Use a video file for the original and the replacement")
    width, height = _even(_shown_width(source)), _even(source["height"])
    base = _sdr(source) + f"scale={width}:{height},setsar=1,format=yuv420p"
    patch = _repair_canvas(take, width, height, s.get("fit", "cover"))
    anchor = _first_selected_pts_us(inp, start, end)
    # Keep the original as the clock. The replacement can have a different
    # frame rate. A fine time base avoids rounding the cut to a replacement frame.
    # Extend only the secondary input. With shortest=1 the original picture
    # determines the end, even if the corrected take or the audio runs longer.
    pad = "tpad=stop=-1:stop_mode=clone" if short == "hold" else "tpad=stop=-1:stop_mode=add:color=black@0"
    graph = (
        f"[0:V:0]{base}[base];"
        f"[1:V:0]settb=AVTB,setpts=PTS-STARTPTS,trim=duration={end-start:.6f},"
        f"{patch},format=yuva420p,{pad},setpts=PTS+{anchor}[patch];"
        f"[base][patch]overlay=shortest=1:enable='gte(t,{start})*lt(t,{end})'[v]"
    )
    out = os.path.join(out_dir, "repaired.mp4")
    args = ["-i", inp, "-i", replacement, "-filter_complex", graph, "-map", "[v]", "-map", "0:a:0?",
            "-fps_mode:v", "passthrough", "-enc_time_base:v", "filter", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "fast",
            "-crf", "18", "-movflags", "+faststart"]
    if source["has_audio"]:
        args += ["-c:a", "copy"] if source["audio_codec"] == "aac" else ["-c:a", "aac", "-b:a", "192k"]
    _run(args + [out], even_frame=False)
    return {"video": _video_out(out, "mp4")}


def video_timeline_cut_out(inp, s, out_dir):
    start = float(s.get("start", 0.5))
    end = float(s.get("end", 1.0))
    if end <= start:
        raise ValueError("end must be greater than start")
    info = _probe(inp)
    if info["duration"] and start >= info["duration"]:
        raise ValueError(f"start ({start}s) is past the end of the input ({info['duration']:.2f}s)")
    out = os.path.join(out_dir, "video.mp4")
    if info["has_audio"]:
        fc = (f"[0:v]trim=0:{start},setpts=PTS-STARTPTS[v0];"
              f"[0:v]trim={end},setpts=PTS-STARTPTS[v1];"
              f"[0:a]{SOUND_FROM_START},asplit[s0][s1];"
              f"[s0]atrim=0:{start},asetpts=PTS-STARTPTS[a0];"
              f"[s1]atrim={end},asetpts=PTS-STARTPTS[a1];"
              f"[v0][a0][v1][a1]concat=n=2:v=1:a=1[v][a]")
        _run(["-i", inp, "-filter_complex", fc, "-map", "[v]", "-map", "[a]"] + _video_encode_args() + [out])
    else:
        fc = (f"[0:v]trim=0:{start},setpts=PTS-STARTPTS[v0];"
              f"[0:v]trim={end},setpts=PTS-STARTPTS[v1];"
              f"[v0][v1]concat=n=2:v=1:a=0[v]")
        _run(["-i", inp, "-filter_complex", fc, "-map", "[v]"] + _video_encode_args() + [out])
    return {"video": _video_out(out, "mp4")}


def video_timeline_freeze_frame(inp, s, out_dir):
    info = _probe(inp, exclude_cover_art=True)
    if not info["has_video"]:
        raise Stop("video.no-picture", "this file has no picture to hold", "choose a video")
    fps = _playback_rate(info)
    wide, high = _even(_shown_width(info)), _even(info["height"])
    look = (f"{_sdr(info)}{_square(info)}scale={wide}:{high}:flags=lanczos,setsar=1,"
            f"fps={fps:g}:start_time=0,format=yuv420p")
    count = int(re.findall(r"frame=\s*(\d+)", _run(["-i", inp, "-map", "0:V:0", "-vf", f"fps={fps:g}:start_time=0",
                                                     "-f", "null", "-"]))[-1])
    at, held = float(s.get("at", -1)), max(1, round(float(s.get("hold", 2)) * fps))
    if at >= count / fps:
        raise Stop("video.past-end", f"the video ends at {count / fps:.2f} s, before {at:g} s",
                   "choose an earlier time, or -1 for the last picture")
    # Keep the source frame as well as the requested pause.
    held += 1
    still = count - 1 if at < 0 else min(count - 1, math.floor(at * fps + 1e-6))
    zoom, gray = float(s.get("zoom", 1)), bool(s.get("gray", False))
    clock = f"setpts=N/{fps:g}/TB"
    parts = ["still"] + (["before"] if still else []) + (["after"] if still < count - 1 else [])
    graph = [f"[0:V:0]{look},split={len(parts)}" + "".join(f"[{name}]" for name in parts)]
    effects = ",format=gray,format=yuv420p" if gray else ""
    if zoom > 1:
        # The zoom works on whole pixels, so an enlarged picture keeps it from trembling.
        big = max(1, min(4, 7680 // max(wide, high)))
        effects += (f",scale={wide * big}:{high * big}:flags=bicubic,zoompan=z='1+{zoom - 1:.4f}*on/{max(1, held - 1)}':"
                    f"x='(iw-iw/zoom)/2':y='(ih-ih/zoom)/2':d={held}:s={wide}x{high}:fps={fps:g}")
    else:
        effects += f",loop=loop={held - 1}:size=1:start=0"
    graph.append(f"[still]trim=start_frame={still}:end_frame={still + 1},setpts=PTS-STARTPTS{effects},{clock},"
                 "setsar=1,format=yuv420p[held]")
    if still:
        graph.append(f"[before]trim=end_frame={still},{clock}[first]")
    if still < count - 1:
        # The held picture is shown once, not a second time when the video goes on.
        graph.append(f"[after]trim=start_frame={still + 1},{clock}[last]")
    order = ("[first]" if still else "") + "[held]" + ("[last]" if still < count - 1 else "")
    graph.append(f"{order}concat=n={len(parts)}:v=1:a=0,{clock}[p]")
    sound = info["has_audio"]
    if sound:
        # Silence while the picture stands, with short fades so that the sound does not click.
        cut = (still + 1) / fps
        more = still < count - 1
        branches = "asplit=3[a][b][c]" if more else "asplit=2[a][b]"
        graph.append(f"[0:a:0]{SOUND_FROM_START},apad,atrim=end={count / fps:.6f},{branches}")
        graph.append(f"[a]atrim=end={cut:.6f},afade=t=out:st={max(0, cut - 0.02):.6f}:d=0.02[one]")
        graph.append(f"[b]volume=0,apad,atrim=end={(held - 1) / fps:.6f}[quiet]")
        if more:
            graph.append(f"[c]atrim=start={cut:.6f},asetpts=PTS-STARTPTS,afade=t=in:d=0.02[two]")
        graph.append("[one][quiet]" + ("[two]concat=n=3" if more else "concat=n=2") + ":v=0:a=1[q]")
    out = os.path.join(out_dir, "video.mp4")
    _run(["-i", inp, "-filter_complex", ";".join(graph), "-map", "[p]", *(["-map", "[q]"] if sound else ["-an"]),
          "-r", f"{fps:g}", *_video_encode_args("mp4"), out], even_frame=False)
    made = _video_out(out, "mp4")
    made["props"]["held_at"] = round(still / fps, 3)
    return {"video": made}


def video_timeline_trim(inp, s, out_dir):
    start, end = _trim_times(inp, s)
    out = os.path.join(out_dir, "video.mp4")
    before, rest = _seek(_probe(inp), start)
    tracks = _tracks(inp)
    with tempfile.TemporaryDirectory(dir=out_dir) as stage:
        # Where the times have to be found while reading, FFmpeg cannot put captions in time with the picture.
        captions = [] if rest else _cut_subtitles(tracks["subtitles"], inp, start, end, stage)
        args = [*before, "-i", inp]
        for path, _ in captions:
            args += ["-i", path]
        args += ["-map", tracks["picture"]]
        for track in _sounds(tracks):
            args += ["-map", f"0:{track['index']}"]
        for n, (_, track) in enumerate(captions):
            args += ["-map", f"{n + 1}:0", f"-metadata:s:s:{n}", f"language={track['language'] or 'und'}"]
        if captions:
            args += ["-c:s", "mov_text"] + _flags("s", [track for _, track in captions])
        args += _trim_limits(start, end, rest) + _video_encode_args() + [out]
        _run(args)
    return {"video": _video_out(out, "mp4")}


def _trim_limits(start, end, rest):
    args = []
    if rest:
        args += ["-ss", f"{rest:.6f}"]
        if end > start:     # -t here sometimes makes FFmpeg wait for itself forever, so let the filters stop
            stop = f"{rest + end - start:.6f}"
            args += ["-vf", f"trim=end={stop}", "-af", f"atrim=end={stop}"]
    elif end > start:
        args += ["-t", f"{end - start:.4f}"]
    return args


def video_transform_crop(inp, s, out_dir):
    info = _probe(inp, exclude_cover_art=True)
    w = _even(min(int(s.get("width", 120)), _shown_width(info) or int(s.get("width", 120))))
    h = _even(min(int(s.get("height", 90)), info["height"] or int(s.get("height", 90))))
    x, y = int(s.get("x", -1)), int(s.get("y", -1))
    x_expr = "(iw-ow)/2" if x < 0 else str(x)
    y_expr = "(ih-oh)/2" if y < 0 else str(y)
    out = os.path.join(out_dir, "video.mp4")
    _run(["-i", inp, "-vf", f"{_square(info)}crop={w}:{h}:{x_expr}:{y_expr}:exact=1"] + _video_encode_args() + _keep_tracks(inp) + [out])
    return {"video": _video_out(out, "mp4")}


def _ratio(aspect):
    aspect = str(aspect).strip()
    w, _, h = aspect.partition(":")
    ratio = float(w) / float(h or 1)
    if not 0 < ratio < float("inf"):
        raise ValueError(f"invalid aspect ratio {aspect!r}")
    return ratio


def video_transform_reframe(inp, s, out_dir, faces=None):
    ratio = _ratio(s.get("aspect", "9:16"))
    info = _probe(inp)
    look = _sdr(info) + _square(info)
    tw = _even(int(s.get("width", 360)))
    th = _even(tw / ratio)
    mode = s.get("mode", "crop")
    out = os.path.join(out_dir, "video.mp4")
    if mode == "pad":
        vf = f"{look}scale={tw}:{th}:force_original_aspect_ratio=decrease:flags=lanczos,pad={tw}:{th}:(ow-iw)/2:(oh-ih)/2:black"
        _run(["-i", inp, "-vf", vf] + _video_encode_args() + _keep_tracks(inp) + [out])
    elif mode == "blur":
        _run(["-i", inp, "-filter_complex", f"[0:v]{look}{_blur_fill(tw, th)}[v]", "-map", "[v]"]
             + _video_encode_args(crf=19) + _keep_tracks(inp, picture=False) + [out])
    elif mode == "follow":
        _follow(inp, faces, look, tw, th, out, out_dir)
    else:
        vf = f"{look}scale={tw}:{th}:force_original_aspect_ratio=increase:flags=lanczos,crop={tw}:{th},setsar=1"
        _run(["-i", inp, "-vf", vf] + _video_encode_args(crf=19) + _keep_tracks(inp) + [out])
    return {"video": _video_out(out, "mp4")}


def _blur_fill(tw, th):
    """The whole picture over a blurred copy of itself. The copy is blurred at quarter size: same look, far faster."""
    bw, bh = _even(tw / 4), _even(th / 4)
    return (f"split[a][b];"
            f"[a]scale={bw}:{bh}:force_original_aspect_ratio=increase,crop={bw}:{bh},gblur=sigma={tw / 90:.2f},"
            f"scale={tw}:{th}:flags=bicubic,setsar=1[bg];"
            f"[b]scale={tw}:{th}:force_original_aspect_ratio=decrease:flags=lanczos,setsar=1[fg];"
            f"[bg][fg]overlay=(W-w)/2:(H-h)/2")


def _first_picture(inp):
    """When the first picture is shown, on the file's own clock, which need not start at zero."""
    first = re.search(r"pts_time:(-?[\d.]+)", _run(["-i", inp, "-map", "0:V:0", "-vf", "showinfo", "-frames:v", "1",
                                                    "-f", "null", "-"]))
    return float(first.group(1)) if first else 0.0


def _follow(inp, faces, look, tw, th, out, out_dir):
    """Crop around the faces shot by shot; shots that cannot be framed show the whole picture over blur."""
    try:
        with open(faces or "", "rb") as f:
            seen = json.load(f)
        tracks = [face["boxes"] for face in seen["faces"]]
        duration = float(seen["duration"])
    except (OSError, ValueError, KeyError, TypeError):
        raise Stop("video.no-faces-given", "following faces needs to know where they are",
                   "give it the result of video.analyze.track-faces as faces, "
                   "or use video.transform.reframe-smart, which does both") from None
    picture = _probe(inp)
    width, height = _shown_width(picture), picture["height"]
    scale = max(tw / width, th / height)
    sw, sh = max(tw, _even(width * scale)), max(th, _even(height * scale))      # the picture, just covering the frame
    sideways = sw - tw >= sh - th
    size, frame, low, span = (sw, tw, 1, 3) if sideways else (sh, th, 2, 4)
    moves = [[(b[0], b[low] * size, (b[low] + b[span]) * size) for b in track] for track in tracks]

    with open(video_analyze_detect_scenes(inp, {}, out_dir)["cuts"]["path"], encoding="utf-8") as f:
        edges = [0.0] + [c for c in json.load(f)["cuts_seconds"] if 0 < c < duration] + [duration + 1]
    shots = list(zip(edges, edges[1:]))
    paths = camera.plan(moves, shots, size, frame, centre=0.5 if sideways else 0.42)
    whole = ["-map", "[v]"] + _video_encode_args(crf=19) + _keep_tracks(inp, picture=False) + [os.path.abspath(out)]
    if not any(paths):
        _run(["-i", inp, "-filter_complex", f"[0:v]{look}{_blur_fill(tw, th)}[v]"] + whole)
        return

    # one line per straight camera move; times are shifted to the clock of a file that does not start at zero
    zero = _first_picture(inp) - 0.004
    axis, lines = "x" if sideways else "y", []
    for path in filter(None, paths):
        for (t0, a), (t1, b) in zip(path, path[1:]):
            lines.append(f"{t0 + zero:.4f}-{t1 + zero:.4f} [expr] crop@camera {axis} '{a:.2f}+({b - a:.2f})*TI';")
    with tempfile.TemporaryDirectory() as stage:
        with open(os.path.join(stage, "camera.txt"), "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        # full colour detail while cropping, so slow moves glide by single pixels
        close = (f"scale={sw}:{sh}:flags=lanczos,format=yuv444p,sendcmd=f=camera.txt,"
                 f"crop@camera={tw}:{th}:0:0:exact=1,format=yuv420p,setsar=1")
        if all(paths):
            graph = f"[0:v]{look}{close}[v]"
        else:
            when = "+".join(f"gte(t,{s + zero:.4f})*lt(t,{e + zero:.4f})" for (s, e), p in zip(shots, paths) if p)
            graph = (f"[0:v]{look}split[near][far];[near]{close}[close];[far]{_blur_fill(tw, th)}[wide];"
                     f"[wide][close]overlay=enable='{when}'[v]")
        _run(["-i", os.path.abspath(inp), "-filter_complex", graph] + whole, cwd=stage)


def video_transform_rotate(inp, s, out_dir):
    mode = s.get("mode", "cw90")
    vf = {"cw90": "transpose=1", "ccw90": "transpose=2", "180": "hflip,vflip",
          "hflip": "hflip", "vflip": "vflip"}[mode]
    out = os.path.join(out_dir, "video.mp4")
    _run(["-i", inp, "-vf", vf] + _video_encode_args() + _keep_tracks(inp) + [out])
    return {"video": _video_out(out, "mp4")}


def video_transform_scale(inp, s, out_dir):
    w = int(s.get("width", 120))
    h = int(s.get("height", 0))
    factor = float(s.get("factor", 0))
    info = _probe(inp, exclude_cover_art=True)
    if w > 0 and h > 0:
        expr = f"{_even(w)}:{_even(h)}"
    elif w > 0:
        expr = f"{_even(w)}:-2"
    elif h > 0:
        expr = f"-2:{_even(h)}"
    elif factor > 0:
        expr = f"{_even((_shown_width(info) or 160) * factor)}:{_even((info['height'] or 120) * factor)}"
    else:
        raise ValueError("provide width, height, or factor")
    out = os.path.join(out_dir, "video.mp4")
    # Without setsar, FFmpeg keeps the old shape through the shape of the pixels: 300x300 would play as 533x300.
    _run(["-i", inp, "-vf", f"{_square(info)}scale={expr}:flags=lanczos,setsar=1"] + _video_encode_args() + _keep_tracks(inp) + [out])
    return {"video": _video_out(out, "mp4")}


def _pack_zip(stage_dir, zip_path, manifest=None):
    names = []
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for fname in sorted(os.listdir(stage_dir)):
            full = os.path.join(stage_dir, fname)
            if not os.path.isfile(full):
                continue
            info = zipfile.ZipInfo(fname, date_time=(2020, 1, 1, 0, 0, 0))
            info.file_size = os.path.getsize(full)
            with open(full, "rb") as src, zf.open(info, "w") as entry:
                shutil.copyfileobj(src, entry)
            names.append(fname)
        if manifest is not None:
            info = zipfile.ZipInfo("manifest.json", date_time=(2020, 1, 1, 0, 0, 0))
            zf.writestr(info, json.dumps({**manifest, "files": names}, indent=2).encode("utf-8"))
    return names


def _system_font():
    candidates = [
        r"C:\Windows\Fonts\arial.ttf",
        r"C:\Windows\Fonts\segoeui.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
        "/System/Library/Fonts/Supplemental/Arial.ttf",
        "/System/Library/Fonts/Helvetica.ttc",
    ]
    for path in candidates:
        if os.path.isfile(path):
            return path
    return None


def _require_font_chars(text, path):
    """drawtext uses this one font and draws a box for each character it lacks."""
    with TTFont(path, fontNumber=0) as font:
        cmap = font.getBestCmap() or {}
    # line breaks, joiners and emoji style marks are not drawn themselves
    missing = "".join(c for c in dict.fromkeys(text) if ord(c) not in cmap
                      and unicodedata.category(c) not in ("Cc", "Cf") and not "\ufe00" <= c <= "\ufe0f")
    if missing:
        raise ValueError(f"the font on this computer ({os.path.basename(path)}) cannot draw these characters: "
                         f"{missing!r}. Use other text")


def _title_size(text, size, path):
    """How wide and high FFmpeg draws this text."""
    font = path.replace("\\", "/").replace(":", "\\:")
    log = subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "repeat+info",
                          "-f", "lavfi", "-i", "color=s=16x16:d=0.04:r=25", "-frames:v", "1", "-vf",
                          f"drawtext=fontfile='{font}':text='{_ff_escape(text)}':expansion=none:fontsize={size}"
                          ":x='print(text_w)':y='print(text_h)'", "-f", "null", "-"],
                         capture_output=True, text=True, encoding="utf-8", errors="replace").stderr
    found = re.findall(r"^(?:\[[^\]]*\] *)*(\d+\.\d+)\s*$", log, re.MULTILINE)
    return tuple(map(float, found[:2])) if len(found) >= 2 else (math.inf, math.inf)


def _fit_title(text, size, path, frame, margin, centred):
    """Lay out text so that all of it shows: as asked if it fits, else on more lines, else smaller too."""
    wide, high = _title_size(text, size, path)
    available = max(frame[0] - (0 if centred else margin), frame[0] // 2)
    if wide <= available and high <= frame[1]:
        return text, size
    with TTFont(path, fontNumber=0) as font:
        cmap, metrics, head = font.getBestCmap() or {}, font["hmtx"], font["hhea"]
        em, tall = font["head"].unitsPerEm, head.ascent - head.descent + head.lineGap

        def width(line):
            # FFmpeg rounds every letter to whole pixels
            return sum(round(metrics[cmap[ord(char)]][0] * size / em) for char in line.rstrip().expandtabs(4) if ord(char) in cmap)

        # Keep space on both sides when wrapping. At the smallest readable
        # size, give up the far margin before rejecting a word that still fits.
        preferred = max(frame[0] - 2 * margin, frame[0] // 2)
        minimum = min(10, size)
        while size >= minimum:
            room = available if size == minimum else preferred
            lines = []
            for line in text.split("\n"):
                current, *words = line.split(" ")
                for word in words:
                    if width(f"{current} {word}") <= room:
                        current += " " + word
                    else:
                        lines.append(current)
                        current = word
                lines.append(current)
            if max(map(width, lines)) <= room and len(lines) * tall * size / em <= frame[1]:
                return "\n".join(lines), size
            size = min(size - 1, int(size * 0.95))
    raise ValueError("the text is too long to be readable on this video. Use a shorter text")


def _ff_escape(text):
    return str(text).replace("\\", "\\\\").replace(":", "\\:").replace("'", r"\'\''")


def audio_edit_split_pauses(inp, s, out_dir):
    threshold = float(s.get("threshold_db", -40))
    minimum = float(s.get("min_duration", 2))
    padding = float(s.get("padding", 0.1))
    if not (-90 <= threshold <= 0 and 0.05 <= minimum <= 60 and 0 <= padding <= 30):
        raise ValueError("check threshold_db, min_duration and padding")
    out = os.path.join(out_dir, "takes.zip")
    with tempfile.TemporaryDirectory(dir=out_dir) as work:
        # Decode once to get a sample clock even for sources without a duration header.
        source = os.path.join(work, "recording.wav")
        codec = _probe(inp)["wav_codec"]
        _run(["-i", inp, "-map", "0:a:0", "-map_metadata", "-1", "-c:a", codec, source])
        result = audio_analyze_silence(source, {"threshold_db": threshold, "min_duration": minimum}, work)
        with open(result["silences"]["path"], encoding="utf-8") as f:
            gaps = json.load(f)["silences"]
        stage = os.path.join(work, "clips")
        os.mkdir(stage)
        takes = []
        with open(source, "rb") as file:
            audio = bleeps.Wav(file, codec)
            rate, total = audio.rate, audio.frames
            first, parts = 0, []
            for gap in gaps + [{"start": total / rate, "end": total / rate}]:
                start = min(total, max(first, round(gap["start"] * rate)))
                end = min(total, max(start, round(gap["end"] * rate)))
                pad = min(round(padding * rate), (end - start) // 2)
                if start > first:
                    parts.append((first, start + pad))
                first = end if end == total else end - pad
            for first, stop in parts:
                if not audio.fits(stop - first):
                    begin, finish = (f"{int(at // 3600)}:{int(at // 60 % 60):02d}:{int(at % 60):02d}" for at in (first / rate, stop / rate))
                    raise Stop("audio.take-too-long", f"the take from {begin} to {finish} is too long for a WAV file, which holds 4 GB at most",
                               "split at more pauses with a lower min_duration or a higher threshold_db, or cut the recording "
                               "into shorter ones with audio.edit.trim first")
            for first, stop in parts:
                name = f"take-{len(takes) + 1:04d}.wav"
                with open(os.path.join(stage, name), "wb") as clip:
                    clip.write(audio.header(stop - first))
                    for at in range(first, stop, 65536):
                        clip.write(audio.read(at, min(65536, stop - at)))
                    clip.write(bytes((stop - first) * audio.block % 2))
                takes.append({"file": name, "start": first / rate, "end": stop / rate})
        if not takes:
            raise ValueError("no takes found, try a lower silence threshold")
        _pack_zip(stage, out, {"takes": takes})
    return {"archive": {"path": out, "format": "zip",
                        "props": {"format": "zip", "count": len(takes), "bytes": os.path.getsize(out)}}}


def _cut_parts(inp, seconds, codec, quality, stage, fmt):
    """Cut a recording into files of so many seconds. FFmpeg's own splitter cuts only between frames, and when it cuts
    straight to MP3 or FLAC, parts can start with a gap or have no length. Decode once, then cut at the exact samples."""
    whole = os.path.join(stage, "whole.wav")
    info = _probe(inp, select_audio=True)
    wav = info["wav_codec"]
    tags = f":s:{info['comment_stream']}" if "comment_stream" in info else ""
    if fmt == "wav":
        codec = wav
    _run(["-i", inp, "-vn", "-map_metadata", "-1", "-c:a", wav, "-rf64", "auto", whole])
    with open(whole, "rb") as file:
        sound = bleeps.Wav(file, None)
    rate, total = sound.rate, sound.frames
    cuts = [0]
    while cuts[-1] < total:
        cuts.append(min(total, round(len(cuts) * seconds * rate)))
    parts = list(enumerate(zip(cuts, cuts[1:])))
    for at in range(0, len(parts), 50):  # many parts a run, within the command line limit of Windows
        batch = parts[at:at + 50]
        # Read the tags from the original once per batch. The temporary WAV cannot represent all of them.
        _run([arg for _, (start, _) in batch for arg in ("-ss", f"{start / rate:.6f}", "-i", "whole.wav")] +
             ["-i", os.path.abspath(inp)] +
             [arg for i, (number, (start, end)) in enumerate(batch) for arg in (
                 "-map", str(i), "-map_metadata", str(len(batch)) + tags, "-map_chapters", "-1",
                 "-af", f"atrim=end_sample={end - start}", "-c:a", codec, *quality, f"part_{number:04d}.{fmt}")],
             cwd=stage)
    os.remove(whole)


def audio_edit_split(inp, s, out_dir):
    seg = max(0.25, float(s.get("segment_seconds", 1.0)))
    fmt = str(s.get("format", "wav")).lower()
    codec, lossy = _audio_codec(fmt, inp)
    stage = tempfile.mkdtemp(dir=out_dir)
    try:
        if fmt in ("wav", "flac", "mp3"):
            _cut_parts(inp, seg, codec, ["-b:a", "192k"] if lossy else [], stage, fmt)
        else:
            _encode_lossy(["-i", inp, "-vn", "-f", "segment", "-segment_time", f"{seg:.3f}", "-c:a", codec], codec, "192k",
                          _numbered(stage, f"part_%04d.{fmt}"))
        out = os.path.join(out_dir, "audio-parts.zip")
        files = _pack_zip(stage, out, {"segment_seconds": seg, "format": fmt})
    finally:
        shutil.rmtree(stage, ignore_errors=True)
    return {"archive": {"path": out, "format": "zip",
                        "props": {"format": "zip", "count": len(files), "bytes": os.path.getsize(out)}}}


def video_frames_extract(inp, s, out_dir):
    fps = float(s.get("fps", 2.0))
    fmt = str(s.get("format", "png")).lower()
    max_frames = int(s.get("max_frames", 24))
    info = _probe(inp)
    look = f"fps={fps}:eof_action=pass," + _sdr(info) + _square(info)
    stage = tempfile.mkdtemp(dir=out_dir)
    try:
        pattern = _numbered(stage, f"frame_%04d.{fmt}")
        _run(_picture(inp, info) + ["-vf", look.rstrip(","), "-frames:v", str(max_frames), pattern])
        out = os.path.join(out_dir, "frames.zip")
        files = _pack_zip(stage, out, {"fps": fps, "format": fmt})
    finally:
        shutil.rmtree(stage, ignore_errors=True)
    return {"archive": {"path": out, "format": "zip",
                        "props": {"format": "zip", "count": len(files), "bytes": os.path.getsize(out)}}}


def _scene_boundaries(inp, info, threshold, minimum):
    duration = info["duration"]
    boundaries = [0.0]
    for cut in _scene_cuts(inp, threshold):
        if cut <= boundaries[-1] or cut >= duration:
            continue
        # Ignore a boundary rather than dropping footage from a short shot.
        if min(cut - boundaries[-1], duration - cut) + 1e-6 < minimum:
            continue
        boundaries.append(cut)
    return boundaries + [duration]


def _export_scene(inp, info, start, end, path):
    # Seek close to the shot, then trim on the same microsecond clock as the detector.
    # Input seeking alone can round a fractional-rate cut onto the adjacent frame.
    first = round(info["start"] * 1_000_000)
    begin = first + round(start * 1_000_000)
    stop = first + round(end * 1_000_000)
    seek, _ = _seek(info, (begin - 1_000_000) / 1_000_000)
    height = _even(info["height"])
    width = _even(height * info["aspect"])
    picture = _repair_canvas(info, width, height, "contain")
    args = ["-loglevel", "error", "-xerror", "-abort_on", "empty_output_stream",
            "-copyts", "-start_at_zero", *seek, "-i", inp,
            "-map", "0:V:0", "-vf",
            f"settb=AVTB,trim=start_pts={begin}:end_pts={stop},setpts=PTS-({begin}),{picture}",
            "-fps_mode", "passthrough", "-enc_time_base:v", "filter"]
    if info["has_audio"]:
        # Anchor audio to the picture, retaining silence when the soundtrack starts late.
        args += ["-map", "0:a:0", "-af",
                 f"asetpts=PTS-({begin}/1000000)/TB,aresample=48000:async=1:first_pts=0,"
                 f"apad,atrim=duration={stop - begin}us"]
    progress = _run(args + ["-progress", "pipe:2"] + _video_encode_args() + [path])
    counts = re.findall(r"^frame=(\d+)$", progress, re.MULTILINE)
    if not counts or not int(counts[-1]):
        raise ValueError(f"No frames exported for the scene starting at {start} seconds")
    return int(counts[-1])


def video_timeline_split_scenes(inp, s, out_dir):
    threshold = float(s.get("threshold", 10))
    minimum = float(s.get("min_seconds", 0))
    info = _edit_video_info(inp)
    times = _scene_boundaries(inp, info, threshold, minimum)
    digits = max(4, len(str(len(times) - 1)))
    out = os.path.join(out_dir, "scenes.zip")
    with tempfile.TemporaryDirectory(dir=out_dir) as stage:
        scenes = []
        for index, (start, end) in enumerate(zip(times, times[1:]), 1):
            name = f"scene_{index:0{digits}d}.mp4"
            frames = _export_scene(inp, info, start, end, os.path.join(stage, name))
            scenes.append({"file": name, "start_seconds": start, "end_seconds": end, "frames": frames})
        exported = sum(scene["frames"] for scene in scenes)
        if exported != info["frame_count"]:
            raise Stop("video.scene-frame-count", f"Exported {exported} frames, expected {info['frame_count']}",
                       "Convert the source to a video with continuous timestamps before splitting")
        manifest = {"cuts_seconds": times[1:-1], "duration_seconds": times[-1],
                    "scenes": scenes}
        files = _pack_zip(stage, out, manifest)
    return {"archive": {"path": out, "format": "zip",
                        "props": {"format": "zip", "count": len(files), "bytes": os.path.getsize(out)}}}


CHAPTER_LINE = re.compile(r"^[^\w\d]*((?:\d+:)?\d{1,3}:\d{2}(?:[.,]\d+)?)[\])]?\s*(?:[-\u2013\u2014:|.]\s*)?(.*\S)?\s*$")


def _read_chapters(path, length):
    """[(start, title)] from a list such as "1:30 The city". Other lines, such as a description, are left out."""
    with open(path, "rb") as f:
        data = f.read()
    text = data.decode("utf-16" if data[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig", "replace")
    chapters = []
    for line in text.splitlines():
        found = CHAPTER_LINE.match(line)
        if found:
            parts = [float(p) for p in found[1].replace(",", ".").split(":")]
            if any(p >= 60 for p in parts[1:]) or not math.isfinite(parts[0]):
                raise Stop("video.chapter-time", f"invalid time {found[1]}", "use minutes:seconds or hours:minutes:seconds")
            start = round(sum(part * 60 ** i for i, part in enumerate(reversed(parts))), 3)
            chapters.append((start, found[2] or f"Chapter {len(chapters) + 1}"))
    if not chapters:
        raise Stop("video.no-chapters", "the list holds no line that starts with a time",
                   "write one chapter per line, such as 0:00 Intro and 1:30 The city")
    for (one, _), (two, title) in zip(chapters, chapters[1:]):
        if two <= one:
            raise Stop("video.chapter-order", f"the chapter {title!r} does not start after the one before it",
                       "put the chapters in order, each with its own time")
    if chapters[-1][0] >= length:
        raise Stop("video.past-end", f"the chapter {chapters[-1][1]!r} starts after the end of the video ({length:.1f} s)",
                   "check that the list belongs to this video")
    return chapters


def video_timeline_chapters(inp, s, out_dir, chapters):
    info = _probe(inp)
    if not info["has_video"] and not info["has_audio"]:
        raise Stop("video.no-tracks", "this file holds neither picture nor sound", "choose a video")
    listed = _read_chapters(chapters, info["duration"])
    starts_at_zero = listed[0][0] == 0
    if not starts_at_zero:  # players need a first chapter even when the supplied list lacks it
        listed.insert(0, (0.0, "Start"))
    ext = os.path.splitext(inp)[1].lower().lstrip(".")
    fmt = ext if ext in ("mp4", "mov", "mkv", "webm", "m4v") else "mkv"       # the others cannot hold chapters
    out, notes = os.path.join(out_dir, f"video.{fmt}"), os.path.join(out_dir, "chapters.ffmeta")
    ends = [start for start, _ in listed[1:]] + [info["duration"]]
    with open(notes, "w", encoding="utf-8", newline="\n") as f:
        f.write(";FFMETADATA1\n")
        for (start, title), end in zip(listed, ends):
            f.write(f"[CHAPTER]\nTIMEBASE=1/1000\nSTART={round(start * 1000)}\nEND={round(end * 1000)}\n"
                    f"title={re.sub(r'([=;#\\])', r'\\\1', title)}\n")
    # Picture and sound are copied as they are, so this takes seconds and loses nothing.
    _run(["-i", inp, "-f", "ffmetadata", "-i", notes, "-map", "0:v?", "-map", "0:a?", "-map", "0:s?", "-map_metadata", "0",
          "-map_chapters", "1", "-c", "copy", *(["-movflags", "+faststart"] if fmt in ("mp4", "mov", "m4v") else []), out])
    os.remove(notes)
    lengths = [end - start for (start, _), end in zip(listed, ends)]
    made = _video_out(out, fmt)
    made["props"].update(chapters=len(listed), titles=[title for _, title in listed],
                         works_on_youtube=starts_at_zero and len(listed) >= 3 and min(lengths) >= 10)
    return {"video": made}


def video_timeline_split(inp, s, out_dir):
    seg = max(0.5, float(s.get("segment_seconds", 1.0)))
    stage = tempfile.mkdtemp(dir=out_dir)
    try:
        pattern = _numbered(stage, "clip_%04d.mp4")
        args = ["-i", inp, "-f", "segment", "-segment_time", f"{seg:.3f}", "-reset_timestamps", "1",
                "-segment_time_delta", "0.001",  # rounding can put a cut just after its frame, which skips it
                "-force_key_frames", f"expr:gte(t,n_forced*{seg:.3f})"]
        args += _video_encode_args("mp4") + [pattern]
        _run(args)
        out = os.path.join(out_dir, "video-parts.zip")
        files = _pack_zip(stage, out, {"segment_seconds": seg})
    finally:
        shutil.rmtree(stage, ignore_errors=True)
    return {"archive": {"path": out, "format": "zip",
                        "props": {"format": "zip", "count": len(files), "bytes": os.path.getsize(out)}}}


def _right_to_left(text):
    """Whether the text has letters read from the right, as in Urdu, Arabic or Hebrew."""
    return any(unicodedata.bidirectional(char) in ("R", "AL") for char in text)


def _with_directions(text, asked):
    """Start each line with a mark for the direction of its paragraph. libass decides the direction again
    on every line, so a wrapped line of an Urdu title that begins with an English word would read from the left.
    `text` is `asked` with some spaces turned into line breaks."""
    if len(text) != len(asked):
        return text
    lines, start, mark = [], 0, ""
    for line in text.split("\n"):
        if start == 0 or asked[start - 1] == "\n":      # a paragraph starts here
            paragraph = asked[start:].split("\n", 1)[0]
            strong = next((d for d in map(unicodedata.bidirectional, paragraph) if d in ("L", "R", "AL")), "L")
            mark = "\u200e" if strong == "L" else "\u200f"
        lines.append(mark + line)
        start += len(line) + 1
    return "\n".join(lines)


# a name or 6 or 8 hex digits, then an opacity as FFmpeg writes it. No part can match the same digits two ways,
# so a long setting is refused at once
COLOUR = re.compile(r"(?:[A-Za-z]+|(?:#|0x)?[0-9A-Fa-f]{6}(?:[0-9A-Fa-f]{2})?)"
                    r"(?:@(?:0x[0-9A-Fa-f]+|\+?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?))?")


def _colour(value, name):
    """A colour setting, refused unless it is only a colour: FFmpeg would read anything after it as more of the filter."""
    colour = _long_hex(value)
    if not COLOUR.fullmatch(colour):
        raise ValueError(f"{name} {value!r} is not a colour. Use a name such as white or a hex colour such as #ffffff, "
                         "with @0.5 after it for half opacity")
    return colour


def _rgba(color):
    """FFmpeg's own reading of a colour such as white, #ff8800 or black@0.5, as red, green, blue and opacity.
    A setting that is not a colour is refused before FFmpeg reads it."""
    color = str(color).strip()
    if not COLOUR.fullmatch(color):
        raise ValueError(f"{color!r} is not a colour. Use a name such as white or a hex colour such as #ffffff, "
                         "with @0.5 after it for half opacity")
    run = subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", f"color=c={color}:s=1x1:d=0.04,format=rgba",
                          "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgba", "-"], capture_output=True, timeout=60)
    if run.returncode or len(run.stdout) != 4:
        raise ValueError(f"FFmpeg does not know the colour {color!r}. Use a name such as white or a hex colour such as #ffffff")
    return tuple(run.stdout)


def _ass_rgba(rgba):
    red, green, blue, opacity = rgba
    return f"&H{255 - opacity:02X}{blue:02X}{green:02X}{red:02X}"


def _ass_title(text, asked, size, font, color, box_color, position, margin, frame, centred):
    """A title as an ASS script, laid out the way drawtext lays out any other title.
    libass puts right-to-left letters in reading order; drawtext here cannot."""
    width, height = frame
    with TTFont(font, fontNumber=0) as face:
        family, em = face["name"].getBestFamilyName(), face["head"].unitsPerEm
        os2 = face["OS/2"] if "OS/2" in face else None
        tall = os2.usWinAscent + os2.usWinDescent if os2 and os2.usWinAscent + os2.usWinDescent else \
            face["hhea"].ascent - face["hhea"].descent
    # libass puts lines one whole font height apart, further than drawtext: get smaller the way _fit_title does
    while (text.count("\n") + 1) * size * tall / em > height and size > 1:
        text, size = _fit_title(asked, min(size - 1, int(size * 0.95)), font, frame, margin, centred)
    # libass sizes a font by its whole height and drawtext by its em: this draws the same letters at the same size
    points = size * tall / em
    wide, high = _title_size(text, size, font)[0], (text.count("\n") + 1) * points
    wide = wide if math.isfinite(wide) else width
    # the margin gives way before the text does, as for drawtext
    x = {"top-left": margin, "bottom-right": width - wide - margin}.get(position, (width - wide) / 2)
    y = {"top": margin, "top-left": margin, "center": (height - high) / 2}.get(position, height - high - margin)
    x, y = max(0, min(width - wide, x)), max(0, min(height - high, y))
    anchor, left = {"top-left": (7, x), "bottom-right": (9, x + wide)}.get(position, (8, x + wide / 2))
    words = _with_directions(text, asked).replace("\\", "\\\u2060").replace("{", "\\{").replace("}", "\\}")
    events = [f"Dialogue: 1,0:00:00.00,999:00:00.00,Title,,0,0,0,,{{\\an{anchor}\\pos({left:.1f},{y:.1f})}}"
              + words.replace("\n", "\\N")]
    if box_color:     # one box around the whole title, as drawtext draws it: per-line boxes would overlap
        red, green, blue, opacity = _rgba(box_color)
        x0, y0, x1, y1 = (round(v) for v in (x - 8, y - 8, x + wide + 8, y + high + 8))
        events.insert(0, f"Dialogue: 0,0:00:00.00,999:00:00.00,Title,,0,0,0,,{{\\an7\\pos(0,0)\\p1"
                         f"\\1c&H{blue:02X}{green:02X}{red:02X}&\\1a&H{255 - opacity:02X}&}}"
                         f"m {x0} {y0} l {x1} {y0} {x1} {y1} {x0} {y1}{{\\p0}}")
    return "\n".join([
        "[Script Info]", "ScriptType: v4.00+", f"PlayResX: {width}", f"PlayResY: {height}", "WrapStyle: 2",
        "ScaledBorderAndShadow: yes", "", "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, "
        "Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, "
        "MarginR, MarginV, Encoding",
        f"Style: Title,{family},{points:.2f},{_ass_rgba(_rgba(color))},&H00000000,&H00000000,&H00000000,0,0,0,0,"
        "100,100,0,0,1,0,0,7,0,0,0,-1",
        "", "[Events]", "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
        *events, ""])


def video_composite_text_overlay(inp, s, out_dir):
    # FFmpeg would draw a Windows line break as two
    text = re.sub("\r\n|[\r\v\f\x85\u2028\u2029]", "\n", str(s.get("text", "Sample Title")))
    size = int(s.get("font_size", 28))
    color = _colour(str(s.get("color", "white")).strip() or "white", "color")
    box_color = str(s.get("box_color", "black@0.5")).strip()
    box_color = box_color and _colour(box_color, "box_color")
    pos = s.get("position", "bottom")
    m = int(s.get("margin", 16))
    info = _probe(inp)
    coords = {
        "top": (f"(w-text_w)/2", str(m)),
        "center": ("(w-text_w)/2", "(h-text_h)/2"),
        "bottom": ("(w-text_w)/2", f"h-text_h-{m}"),
        "top-left": (str(m), str(m)),
        "bottom-right": (f"w-text_w-{m}", f"h-text_h-{m}"),
    }
    font, align = _system_font(), []
    if font:
        _require_font_chars(text, font)
        asked, centred = text, pos in ("top", "center", "bottom")
        text, size = _fit_title(text, size, font, (_shown_width(info), info["height"]), m, centred)
        if text != asked:
            align = ["text_align=" + ("C" if centred else "L" if pos == "top-left" else "R")]
        if _right_to_left(text):
            out = os.path.join(os.path.abspath(out_dir), "video.mp4")
            with tempfile.TemporaryDirectory(dir=out_dir) as stage:
                shutil.copyfile(font, os.path.join(stage, os.path.basename(font)))
                script = _ass_title(text, asked, size, font, color, box_color, pos, m,
                                       (_shown_width(info), info["height"]), centred)
                with open(os.path.join(stage, "title.ass"), "w", encoding="utf-8") as f:
                    f.write(script)
                # run inside the folder: relative names need no escaping on any system
                _run(["-i", os.path.abspath(inp), "-vf", _square(info) + "ass=title.ass:fontsdir=."]
                     + _video_encode_args() + _keep_tracks(inp) + [out], cwd=stage)
            return {"video": _video_out(out, "mp4")}
    # the margin gives way before the text does
    x_expr, y_expr = (f"'max(0,min({side}-text_{side},{expr}))'" for side, expr in zip("wh", coords[pos]))
    parts = [f"text='{_ff_escape(text)}'", "expansion=none", f"fontsize={size}", f"fontcolor={color}", f"x={x_expr}", f"y={y_expr}", *align]
    if font:
        ff_font = font.replace("\\", "/").replace(":", "\\:")
        parts.insert(0, f"fontfile='{ff_font}'")
    if box_color:
        parts += ["box=1", f"boxcolor={box_color}", "boxborderw=8"]
    out = os.path.join(out_dir, "video.mp4")
    _run(["-i", inp, "-vf", _square(info) + "drawtext=" + ":".join(parts)] + _video_encode_args() + _keep_tracks(inp) + [out])
    return {"video": _video_out(out, "mp4")}


def _parse_srt_time(ts):
    ts = ts.strip().replace(",", ".")
    parts = ts.split(":")
    if len(parts) == 3:
        return int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2])
    if len(parts) == 2:
        return int(parts[0]) * 60 + float(parts[1])
    return float(ts)


def _read_subtitles(path):
    """The text of a UTF-8 or UTF-16 subtitle file. Other encodings cannot be told apart, so they are refused."""
    with open(path, "rb") as f:
        data = f.read()
    encoding = "utf-8-sig"
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        encoding = "utf-16"
    elif b"\0" in data[:2]:  # UTF-16 without a byte order mark: the first character is always a plain one
        encoding = "utf-16-be" if data[0] == 0 else "utf-16-le"
    try:
        text = data.decode(encoding)
    except UnicodeDecodeError:
        raise ValueError("could not read the subtitles because they are not UTF-8 or UTF-16: "
                         "save the file as UTF-8 and try again") from None
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _utf8_subtitles(path, folder):
    """FFmpeg drops each line that is not UTF-8 and still succeeds, so give it a copy that is."""
    ext = os.path.splitext(path)[1].lower()
    if ext not in (".srt", ".vtt", ".ass", ".ssa"):
        return path
    copy = os.path.join(folder, f"subtitles{ext}")
    with open(copy, "w", encoding="utf-8", newline="\n") as f:
        f.write(_read_subtitles(path))
    return copy


CUE_CLOCK = r"((?:\d+:){0,2}\d+(?:[.,]\d+)?)"
CUE_TIMES = re.compile(CUE_CLOCK + r"\s*-->\s*" + CUE_CLOCK + r"(?=\s|$)")
CUE_TAG = re.compile(r"</?[a-zA-Z][^>]*>")      # <i> and <v Bob>, but not "I <3 you"
CUE_STYLE = re.compile(r"\{\\[^}]*\}")          # {\an8}, which players obey and never show


def _parse_subtitles(path, keep_tags=False):
    """Cues as (start, end, text). A cue starts at its times, however the file separates it from the one before."""
    lines = [line.strip() for line in _read_subtitles(path).split("\n")]
    starts = []
    in_note = False
    for i, line in enumerate(lines):
        if not line:
            in_note = False
            continue
        if (i == 0 or not lines[i - 1]) and re.match(r"NOTE(?:\s|$)", line):
            in_note = True
        if in_note:
            continue
        if CUE_TIMES.match(line):
            starts.append(i)
        elif "-->" in line and line[0].isdigit():
            raise ValueError(f"could not read the caption times {line!r}: write them as 00:00:01,000 --> 00:00:02,000")
    cues = []
    for i, following in zip(starts, starts[1:] + [None]):
        start, end = (_parse_srt_time(clock) for clock in CUE_TIMES.match(lines[i]).groups())
        body = lines[i + 1:following]
        if "" in body:
            body = body[:body.index("")]
        elif following and len(body) > 1 and body[-1].isdigit() and i and lines[i - 1].isdigit():
            # Only discard a number between numbered cues. A number can itself be a caption.
            body.pop()
        body = [CUE_STYLE.sub("", line) for line in body]
        text = " ".join(line if keep_tags else CUE_TAG.sub("", line) for line in body).strip()
        if text:
            cues.append((start, end, text))
    return cues


def _split_paths(value):
    """Prefer the shortest existing name that leaves a valid list, including empty slots."""
    pieces = value.split(",")
    count = len(pieces)

    def name(start, end):
        return ",".join(pieces[start:end]).strip()

    def file_end(start, ends):
        for end in ends:
            path = name(start, end)
            if not path or os.path.isfile(path):
                return end

    # Build valid suffixes backwards. Try the nearest boundary first, as in the original list.
    whole = {count: count}
    for start in reversed(range(count)):
        end = file_end(start, reversed(whole))
        if end:
            whole[start] = end

    paths, start = [], 0
    while start < count:
        end = whole.get(start) or file_end(start, range(start + 1, count + 1))
        if not end:
            # Report the first missing name, without splitting an existing folder at a dot.
            limit = next(e for e in reversed(whole) if e > start)
            folder = os.path.dirname(name(start, limit))
            first = start + (folder.count(",") if folder and os.path.isdir(folder) else 0)
            end = next((e for e in range(first + 1, limit)
                        if os.path.splitext(pieces[e - 1].strip())[1][1:].isalnum()), limit)
            paths.append(name(start, end))
            break
        if path := name(start, end):
            paths.append(path)
        start = end
    return paths


def video_timeline_concat(inp, s, out_dir):
    extras = _split_paths(str(s.get("extra_videos") or ""))
    clips = [inp] + (extras if extras else [inp])
    for c in clips:
        if not os.path.isfile(c):
            raise FileNotFoundError(f"video not found: {c}")
    streams = [_probe(c) for c in clips]
    info0 = streams[0]
    w = max(2, (_shown_width(info0) or 320) // 2 * 2)
    h = max(2, (info0["height"] or 240) // 2 * 2)
    has_audio = any(info["has_audio"] for info in streams)
    sounds = _common_sound(streams)[1]
    args = []
    for c in clips:
        args += ["-i", c]
    filters = []
    v_labels = []
    for idx, info in enumerate(streams):
        filters.append(f"[{idx}:v]{_sdr(info)}{_square(info)}scale={w}:{h}:force_original_aspect_ratio=decrease,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,setsar=1[v{idx}]")
        v_labels.append(f"[v{idx}]")
        if info["has_audio"]:
            filters.append(f"[{idx}:a]{sounds[idx]}[sound{idx}]")
            v_labels.append(f"[sound{idx}]")
        elif has_audio:
            filters.append(f"anullsrc=d={info['duration']},{sounds[idx]}[silence{idx}]")
            v_labels.append(f"[silence{idx}]")
    a_flag = int(has_audio)
    out_pads = "[vout][aout]" if has_audio else "[vout]"
    filters.append(f"{''.join(v_labels)}concat=n={len(clips)}:v=1:a={a_flag}{out_pads}")
    out = os.path.join(out_dir, "concat.mp4")
    args += ["-filter_complex", ";".join(filters), "-map", "[vout]"]
    if has_audio:
        args += ["-map", "[aout]"]
    else:
        args += ["-an"]
    args += _video_encode_args("mp4") + [out]
    _run(args)
    return {"video": _video_out(out, "mp4")}


TRANSITIONS = {"fade": "fade", "dissolve": "dissolve",
               "fade-through-black": "fadeblack", "fade-through-white": "fadewhite",
               "wipe-left": "wipeleft", "wipe-right": "wiperight", "wipe-up": "wipeup", "wipe-down": "wipedown",
               "slide-left": "slideleft", "slide-right": "slideright", "slide-up": "slideup", "slide-down": "slidedown"}


def video_transition_crossfade(inp, s, out_dir):
    extras = _split_paths(str(s.get("extra_videos") or ""))
    clips = [inp] + (extras or [inp])
    for c in clips:
        if not os.path.isfile(c):
            raise FileNotFoundError(f"video not found: {c}")
    transition = TRANSITIONS[str(s.get("transition", "fade"))]
    streams = [_probe(c) for c in clips]
    for idx, info in enumerate(streams, 1):
        if not info["has_video"]:
            raise Stop("video.no-picture", f"clip {idx} has no picture", "choose a file with a video track")
    first = streams[0]
    w = max(2, (_shown_width(first) or 320) // 2 * 2)
    h = max(2, (first["height"] or 240) // 2 * 2)
    # a mostly still screen recording averages a few frames a second; its tick rate keeps the next clip smooth
    fps = _playback_rate(first)     # browser recordings claim 1000
    overlap = max(1, round(float(s.get("duration", 1.0)) * fps))        # everything below counts in frames
    lengths = [round(info["duration"] * fps) for info in streams]
    for idx, length in enumerate(lengths):
        fades = 1 if idx in (0, len(clips) - 1) else 2      # a clip in the middle fades in and out
        if length < overlap * fades:
            raise Stop("video.too-short",
                       f"clip {idx + 1} is too short: it lasts {length / fps:.2f} s and its transitions need "
                       f"{overlap * fades / fps:.2f} s", "use a shorter duration or a longer clip")
    has_audio = any(info["has_audio"] for info in streams)
    rate, sounds = _common_sound(streams)
    args, filters = [], []
    for idx, (clip, info, length) in enumerate(zip(clips, streams, lengths)):
        args += ["-i", clip]
        seconds = f"{length / fps:.6f}"
        # xfade needs one size, rate and pixel format, and picture right up to the end of each clip
        filters.append(f"[{idx}:v:0]{_sdr(info)}{_square(info)}"
                       f"scale={w}:{h}:force_original_aspect_ratio=decrease,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,setsar=1,"
                       f"fps={fps:g}:start_time=0,format=yuv420p,tpad=stop=-1:stop_mode=clone,"
                       f"trim=end_frame={length}[v{idx}]")
        if has_audio:
            source = f"[{idx}:a:0]aresample=async=1:first_pts=0" if info["has_audio"] else f"anullsrc=r={rate}"
            filters.append(f"{source},{sounds[idx]},aformat=sample_fmts=fltp,apad,atrim=end={seconds}[a{idx}]")
    picture, sound, end = "[v0]", "[a0]", lengths[0]
    for idx in range(1, len(clips)):
        filters.append(f"{picture}[v{idx}]xfade=transition={transition}:duration={overlap / fps:.6f}:"
                       f"offset={(end - overlap) / fps:.6f}[x{idx}]")
        picture = f"[x{idx}]"
        end += lengths[idx] - overlap
        if has_audio:
            filters.append(f"{sound}[a{idx}]acrossfade=d={overlap / fps:.6f}:c1=tri:c2=tri[s{idx}]")
            sound = f"[s{idx}]"
    filters.append(f"{picture}null[vout]")
    out = os.path.join(out_dir, "crossfade.mp4")
    args += ["-filter_complex", ";".join(filters), "-map", "[vout]"]
    args += ["-map", sound] if has_audio else ["-an"]
    _run(args + _video_encode_args("mp4") + [out])
    return {"video": _video_out(out, "mp4")}


def video_composite_overlay(inp, s, out_dir):
    ov_path = str(s.get("overlay_path") or "").strip() or inp
    if not os.path.isfile(ov_path):
        raise FileNotFoundError(f"overlay not found: {ov_path}")
    pos = str(s.get("position", "bottom-right"))
    scale_frac = float(s.get("scale", 0.25))
    m = int(s.get("margin", 16))
    info = _probe(inp)
    ov_w = max(16, int(round((_shown_width(info) or 320) * scale_frac)) // 2 * 2)
    coords = {
        "center": ("(W-w)/2", "(H-h)/2"),
        "top-left": (str(m), str(m)),
        "top-right": (f"W-w-{m}", str(m)),
        "bottom-left": (str(m), f"H-h-{m}"),
        "bottom-right": (f"W-w-{m}", f"H-h-{m}"),
    }
    ox, oy = coords[pos]
    out = os.path.join(out_dir, "overlay.mp4")
    ov_info = _probe(ov_path)
    look = _sdr(info) + _square(info)
    base = f"[0:v]{look}null[base];" if look else ""
    fc = f"{base}[1:v]{_sdr(ov_info)}{_square(ov_info)}scale={ov_w}:-2[ov];{'[base]' if base else '[0:v]'}[ov]overlay={ox}:{oy}[v]"
    args = ["-i", inp] + _picture(ov_path, ov_info) + ["-filter_complex", fc, "-map", "[v]"]
    if info["duration"]:  # a longer overlay would hold the video on its last frame until it ends
        args += ["-t", f"{info['duration']:.3f}"]
    args += _video_encode_args("mp4") + _keep_tracks(inp, picture=False) + [out]
    _run(args)
    return {"video": _video_out(out, "mp4")}


REVERSE_BYTES = 300_000_000     # reversing holds every picture in memory, so long videos go piece by piece


def _reversed_picture(inp, info, folder):
    """The picture played backwards, as a lossless file next to a lossless copy of it forwards."""
    fps = _playback_rate(info)
    width, height = _shown_width(info) or 320, info["height"] or 240
    frames = max(8, min(600, REVERSE_BYTES // max(1, width * height * 3 // 2)))
    exact = ["-c:v", "libx264", "-preset", "ultrafast", "-qp", "0", "-pix_fmt", "yuv420p"]
    look = f"{_sdr(info)}{_square(info)}fps={fps:g}:start_time=0,crop=trunc(iw/2)*2:trunc(ih/2)*2,setsar=1"
    _run(["-i", inp, "-map", "0:V:0", "-vf", look, *exact, "-g", "1", "-f", "segment",
          "-segment_time", f"{(frames - 0.5) / fps:.6f}", "-reset_timestamps", "1", _numbered(folder, "a%05d.mkv")],
         even_frame=False)
    pieces = sorted(name for name in os.listdir(folder) if re.fullmatch(r"a\d+\.mkv", name))
    for name in pieces:
        _run(["-i", os.path.join(folder, name), "-vf", "reverse", *exact, "-g", "1", os.path.join(folder, "r" + name)],
             even_frame=False)
    for listing, names in (("forward.txt", pieces), ("backward.txt", ["r" + name for name in reversed(pieces)])):
        with open(os.path.join(folder, listing), "w", encoding="utf-8") as f:
            f.writelines(f"file '{name}'\n" for name in names)
    return fps


REVERSE_AUDIO_SECONDS = 30


def _reversed_sound(inp, length, folder):
    """Reverse short PCM segments in reverse order so areverse never buffers a whole recording."""
    audio = os.path.join(folder, "sound")
    os.mkdir(audio)
    _run(["-i", inp, "-map", "0:a:0", "-af", f"{SOUND_FROM_START},apad,atrim=end={length:.6f}",
          "-c:a", "pcm_f32le", "-f", "segment", "-segment_time", str(REVERSE_AUDIO_SECONDS),
          "-reset_timestamps", "1", _numbered(audio, "%08d.wav"), *_picture_in_play()])
    listing = os.path.join(audio, "reverse.txt")
    pieces = sorted(os.listdir(audio), reverse=True)
    with open(listing, "w", encoding="ascii") as index:
        for piece in pieces:
            path = os.path.join(audio, piece)
            _run(["-i", path, "-af", "areverse", "-c:a", "pcm_f32le", os.path.join(audio, "r" + piece)])
            os.remove(path)
            index.write(f"file 'r{piece}'\n")
    return listing


def video_timeline_reverse(inp, s, out_dir):
    info = _probe(inp)
    if not info["has_video"]:
        raise Stop("video.no-picture", "this file has no picture to play backwards", "choose a video")
    boomerang, times = str(s.get("mode", "reverse")) == "boomerang", int(s.get("repeat", 1))
    sound = info["has_audio"] and str(s.get("sound", "reverse")) == "reverse"
    out = os.path.join(out_dir, "video.mp4")
    with tempfile.TemporaryDirectory(dir=out_dir) as folder:
        fps = _reversed_picture(inp, info, folder)
        order = ["-f", "concat", "-safe", "0", "-i"]
        args = [*order, os.path.join(folder, "forward.txt"), *order, os.path.join(folder, "backward.txt")]
        # Both turning points would show twice, so the way back leaves out its first and its last picture.
        count = int(re.findall(r"frame=\s*(\d+)", _run([*order, os.path.join(folder, "backward.txt"), "-map", "0:v",
                                                       "-c", "copy", "-f", "null", "-"]))[-1])
        if boomerang and count < 3:
            raise Stop("video.too-short", "a boomerang needs at least three pictures", "choose a longer video")
        length = count / fps
        if boomerang:
            graph = [f"[0:v]setpts=N/{fps:g}/TB[go]",
                     f"[1:v]trim=start_frame=1:end_frame={count - 1},setpts=N/{fps:g}/TB[back]", "[go][back]concat=n=2:v=1[p]"]
            back = (count - 2) / fps
        else:
            graph = [f"[1:v]setpts=N/{fps:g}/TB[p]"]
        if sound:
            if boomerang:
                args += ["-i", inp]
                graph.append(f"[2:a:0]{SOUND_FROM_START},apad,atrim=end={length:.6f}[s]")
            args += [*order, _reversed_sound(inp, length, folder)]
            if boomerang:
                graph += [f"[3:a]atrim=start={1 / fps:.6f},asetpts=PTS-STARTPTS,atrim=end={back:.6f}[u]",
                          "[s][u]concat=n=2:v=0:a=1[q]"]
            else:
                graph.append("[2:a]asetpts=PTS-STARTPTS[q]")
        turn = out if times == 1 else os.path.join(folder, "turn.mkv")
        encode = _video_encode_args("mp4") if times == 1 else ["-c:v", "libx264", "-preset", "ultrafast", "-qp", "0",
                                                                "-pix_fmt", "yuv420p", "-c:a", "pcm_s16le"]
        _run([*args, "-filter_complex", ";".join(graph), "-map", "[p]", *(["-map", "[q]"] if sound else ["-an"]),
              "-r", f"{fps:g}", *encode, turn, *(_picture_in_play(2) if sound and boomerang else [])], even_frame=False)
        if times > 1:
            _run(["-stream_loop", str(times - 1), "-i", turn, *_video_encode_args("mp4"), out], even_frame=False)
    return {"video": _video_out(out, "mp4")}


def image_convert_cubemap(inp, s, out_dir):
    info = _probe(inp)
    if not info["has_video"] or info["width"] != 2 * info["height"]:
        raise Stop("image.not-360", "a full panorama must be twice as wide as it is high",
                   "choose a 2:1 equirectangular picture")
    size = s["size"]
    faces = {"front": (0, 0), "right": (90, 0), "back": (180, 0), "left": (-90, 0),
             "up": (0, 90), "down": (0, -90)}
    out = os.path.join(out_dir, "cubemap.zip")
    with tempfile.TemporaryDirectory(dir=out_dir) as stage:
        for name, (yaw, pitch) in faces.items():
            view = (f"v360=input=equirect:output=flat:h_fov=90:v_fov=90:yaw={yaw}:pitch={pitch}:"
                    f"w={size}:h={size}:interp=lanczos")
            _run(["-i", inp, "-vf", f"format=gbrap,{view}", "-frames:v", "1",
                  "-pix_fmt", "rgba", os.path.join(stage, name + ".png")])
        files = _pack_zip(stage, out)
    return {"archive": {"path": out, "format": "zip",
                        "props": {"format": "zip", "count": len(files), "bytes": os.path.getsize(out)}}}


def video_transform_flatten_360(inp, s, out_dir):
    info = _probe(inp)
    if not info["has_video"]:
        raise Stop("video.no-picture", "this file has no picture", "choose a 360 video")
    shape = _shown_width(info) / max(1, info["height"])
    if abs(shape - 2) > 0.02:
        raise Stop("video.not-360", f"a full 360 video is exactly twice as wide as it is high, and this one is "
                   f"{_shown_width(info)}x{info['height']}",
                   "export it from the camera's app as a 360 (equirectangular) MP4, not as raw camera files")
    across, up = (int(n) for n in str(s.get("aspect", "16:9")).split(":"))
    long = int(s.get("size", 1920))
    wide, high = _even(long * min(1, across / up)), _even(long * min(1, up / across))
    planet = str(s.get("look", "camera")) == "little-planet"
    view = float(s.get("view", 90))
    # The angle counts along the longer side, so an upright video does not zoom in.
    half = math.tan(math.radians(view / (4 if planet else 2)))
    angles = [math.degrees(math.atan(half * side / max(wide, high))) * (4 if planet else 2) for side in (wide, high)]
    pan, pitch, tilt = (float(s.get(name, 0)) for name in ("pan", "tilt", "roll"))
    if planet:
        pitch -= 90                 # look straight down: the ground becomes a globe with the sky around it
    turn = float(s.get("turn", 0))

    def wrapped(angle):
        return (angle + 180) % 360 - 180

    look = (f"v360=input=equirect:output={'sg' if planet else 'flat'}:h_fov={angles[0]:.4f}:v_fov={angles[1]:.4f}:"
            f"yaw={wrapped(pan):.4f}:pitch={wrapped(pitch):.4f}:roll={tilt:.4f}:w={wide}:h={high}:interp=lanczos:reset_rot=1")     # each new angle counts from the start, not from the last
    if turn:
        fps = _playback_rate(info)
        steps = max(1, round(info["duration"] * fps))
        script = os.path.join(out_dir, "turn.cmd")
        with open(script, "w", encoding="ascii") as f:
            f.writelines(f"{n / fps:.6f} v360 yaw {wrapped(pan + turn * n / steps):.4f};\n" for n in range(steps + 1))
        look = f"fps={fps:g}:start_time=0,sendcmd=f=turn.cmd,{look}"
    out = os.path.join(out_dir, "video.mp4")
    _run(["-i", os.path.abspath(inp), "-vf", f"{_sdr(info)}{look},setsar=1",
          *_video_encode_args("mp4"), *_keep_tracks(inp), os.path.abspath(out)], cwd=out_dir)
    if turn:
        os.remove(script)
    return {"video": _video_out(out, "mp4")}


def _edge_color(inp, look, out_dir):
    """(y, u, v) of the even green or blue along the top and sides of the picture, or None."""
    wide, high, seen = 64, 36, []
    with tempfile.TemporaryDirectory(dir=out_dir) as folder:
        raw = os.path.join(folder, "edges.yuv")
        _run(["-i", inp, "-map", "0:V:0", "-vf", f"{look}scale={wide}:{high}:flags=area,format=yuv444p,fps=2:round=up",
              "-frames:v", "8", "-f", "rawvideo", raw])
        with open(raw, "rb") as f:
            data = f.read()
    size = wide * high
    for start in range(0, len(data) - 3 * size + 1, 3 * size):
        for at in range(size):
            x, y = at % wide, at // wide
            if y < 3 or x < 3 or x >= wide - 3:
                seen.append(tuple(data[start + at + plane * size] for plane in range(3)))
    # Green lies where both colour channels are low, blue where one is high and the other low.
    screens = ([c for c in seen if c[1] < 118 and c[2] < 112], [c for c in seen if c[1] > 145 and c[2] < 125])
    screen = max(screens, key=len)
    if len(screen) < 0.3 * len(seen) or not screen:
        return None
    middle = len(screen) // 2
    return tuple(sorted(c[plane] for c in screen)[middle] for plane in range(3))


def _yuv(value, wide_gamut):
    """A hex colour as the picture stores it. HD video mixes brightness differently from older video."""
    red, green, blue = (int(_hex(value, "color")[i:i + 2], 16) / 255 for i in (0, 2, 4))
    kr, kb = (0.2126, 0.0722) if wide_gamut else (0.299, 0.114)
    y = kr * red + (1 - kr - kb) * green + kb * blue
    return (round(16 + 219 * y), round(128 + 224 * (blue - y) / (2 - 2 * kb)), round(128 + 224 * (red - y) / (2 - 2 * kr)))


def video_composite_green_screen(inp, s, out_dir, background=None):
    info = _probe(inp)
    if not info["has_video"]:
        raise Stop("video.no-picture", "this file has no picture", "choose a video filmed in front of a green or blue screen")
    look = _sdr(info) + _square(info)
    color = str(s.get("color", "auto")).strip().lower()
    if color == "auto":
        key = _edge_color(inp, look, out_dir)
        if key is None:
            raise Stop("video.no-screen", "no even green or blue screen was found along the edges of the picture",
                       "crop the video to the screen first, or give its colour with 'color', such as #1fae4b")
    else:
        key = _yuv(color, info["bt709"] or info["hdr"])
    strength = math.hypot(key[1] - 128, key[2] - 128) / (255 * math.sqrt(2))     # how far the screen is from gray
    if strength < 0.04:
        raise Stop("video.no-screen", "this colour is close to gray, and so are skin and most clothes",
                   "give the strong colour of the screen, such as #1fae4b")
    reach = strength * float(s.get("tolerance", 0.5))
    soft = strength * float(s.get("softness", 0.2))
    keyed = (f"[0:V:0]{look}format=yuv444p,chromakey=0x{key[0]:02x}{key[1]:02x}{key[2]:02x}:"
             f"{max(1e-5, reach):.5f}:{soft:.5f}:yuv=1")
    if s.get("despill", True):
        keyed += f",despill=type={'blue' if key[1] > 128 else 'green'}"
    sound = ["-map", "0:a:0"] if info["has_audio"] else ["-an"]
    if background is None:
        out = os.path.join(out_dir, "cutout.webm")
        _run(["-i", inp, "-filter_complex", keyed + "[v]", "-map", "[v]", *sound,
              *_video_encode_args("webm"), "-pix_fmt", "yuva420p", "-auto-alt-ref", "0", out])
        return {"video": _video_out(out, "webm")}
    scene = _probe(background)
    if not scene["has_video"]:
        raise Stop("video.no-background", "the background has no picture", "choose a picture or a video")
    wide, high = _even(_shown_width(info)), _even(info["height"])
    fps = _playback_rate(info)
    still = scene["video_codec"] in ("png", "mjpeg", "webp", "bmp", "tiff") and scene["duration"] < 0.1
    # A short background starts again, and a picture stays, until the main video ends.
    if still:
        if not _readable_still(background):
            raise Stop("video.no-background", "the background picture cannot be read: it may be damaged or cut off",
                       "save the picture again as a JPEG or PNG, or choose a video")
        source = ["-loop", "1", "-framerate", f"{fps:g}"]
    else:
        _loopable_background(background)
        source = ["-stream_loop", "-1"]
    source += ["-i", background]
    graph = (f"[1:V:0]{_sdr(scene)}{_square(scene)}scale={wide}:{high}:force_original_aspect_ratio=increase:flags=lanczos,"
             f"crop={wide}:{high},setsar=1,fps={fps:g}:start_time=0,format=yuv420p[scene];"
             f"{keyed},scale={wide}:{high},setsar=1,fps={fps:g}:start_time=0[person];"
             "[scene][person]overlay=shortest=1:format=auto,format=yuv420p[v]")
    out = os.path.join(out_dir, "video.mp4")
    _run(["-i", inp, *source, "-filter_complex", graph, "-map", "[v]", *sound,
          *(["-t", f"{info['duration']:.3f}"] if info["duration"] else []), *_video_encode_args("mp4"), out])
    return {"video": _video_out(out, "mp4")}


CAPTION_FONT = "Poppins ExtraBold"


def _long_hex(value):
    """FFmpeg does not know that #f00 is short for #ff0000."""
    return re.sub(r"^#([0-9a-fA-F])([0-9a-fA-F])([0-9a-fA-F])(?=@|$)", r"#\1\1\2\2\3\3", value)


def _hex(value, name):
    value = str(value).strip().lstrip("#")
    value = _long_hex(f"#{value}")[1:]
    if not re.fullmatch(r"[0-9a-fA-F]{6}", value):
        raise ValueError(f"{name} must be a hex colour such as #FFD400")
    return value.upper()


def _ass_color(rgb):
    return f"&H00{rgb[4:6]}{rgb[2:4]}{rgb[0:2]}"


def _ass_time(t):
    cs = max(0, int(round(t * 100)))
    return f"{cs // 360000}:{cs // 6000 % 60:02d}:{cs // 100 % 60:02d}.{cs % 100:02d}"


def _ass_text(text):
    # a word joiner after each backslash keeps libass from reading it as a command
    return html.unescape(text).replace("\\", "\\\u2060").replace("{", "\\{").replace("}", "\\}")


def _timed_words(start, end, raw):
    """A caption's words with their times: from inline <00:00:01.000> stamps, or spread by length."""
    pieces = re.split(r"<((?:\d+:)?\d+:\d+[.,]\d+)>", raw)
    clean = [CUE_TAG.sub("", p) for p in pieces[0::2]]
    if len(pieces) > 1:
        times = [start] + [_parse_srt_time(t) for t in pieces[1::2]]
        words = [(w.strip(), t) for w, t in zip(clean, times) if w.strip()]
    else:
        plain, seen, words = clean[0].split(), 0, []
        total = sum(len(w) + 1 for w in plain)
        for w in plain:
            words.append((w, start + (end - start) * seen / total))
            seen += len(w) + 1
    ends = [t for _, t in words[1:]] + [end]
    return [(w, t, max(t, e)) for (w, t), e in zip(words, ends)]


def _ass_script(cues, s, width, height):
    """Captions as an ASS script, which libass (inside FFmpeg) lays out, shapes and draws."""
    style = s.get("style", "boxed")
    size = int(s.get("font_size", 24)) or max(12, round(min(width, height) * 0.078))
    color, lit = _hex(s.get("color", "#FFFFFF"), "color"), _hex(s.get("highlight_color", "#FFD400"), "highlight_color")
    count, upper = int(s.get("words", 0)), bool(s.get("uppercase", False))
    align = {"bottom": 2, "middle": 5, "top": 8}[s.get("position", "bottom")]
    edge = round(height * float(s.get("margin", 4)) / 100)
    border, outline, shadow, edge_color = (3, max(2, size * 0.2), 0, "&H73000000") if style == "boxed" else \
        (1, max(1.5, size * 0.09), size * 0.04, "&H00000000")
    lines = ["[Script Info]", "ScriptType: v4.00+", f"PlayResX: {width}", f"PlayResY: {height}", "WrapStyle: 0",
             "ScaledBorderAndShadow: yes", "", "[V4+ Styles]",
             "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, "
             "Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, "
             "MarginR, MarginV, Encoding",
             f"Style: Caption,{CAPTION_FONT},{size},{_ass_color(color)},{_ass_color(color)},{edge_color},&H80000000,"
             f"0,0,0,0,100,100,0,0,{border},{outline:.1f},{shadow:.1f},{align},{round(width * .07)},{round(width * .07)},{edge},-1",
             "", "[Events]", "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text"]
    shown = []
    for start, end, raw in cues:
        words = _timed_words(start, end, raw)
        parts = -(-len(words) // count) if count else 1       # shared out evenly, never one word left over
        cuts = [round(i * len(words) / parts) for i in range(parts + 1)] if words else [0]
        shown += [words[a:b] for a, b in zip(cuts, cuts[1:])]
    for n, words in enumerate(shown):
        texts = [_ass_text(w.upper() if upper else w) for w, _, _ in words]
        last = words[-1][2]
        if n + 1 < len(shown) and 0 <= shown[n + 1][0][1] - last < 0.3:
            last = shown[n + 1][0][1]       # no flicker between captions that follow each other
        beats = [(words[0][1], last, None)]
        if style == "highlight":
            begins = [w[1] for w in words] + [last]
            beats = [(begins[i], begins[i + 1], i) for i in range(len(words))]
        for begin, finish, active in beats:
            if _ass_time(begin) == _ass_time(finish):
                continue
            text = " ".join(f"{{\\c{_ass_color(lit)}&}}{t}{{\\c{_ass_color(color)}&}}" if i == active else t
                            for i, t in enumerate(texts))
            lines.append(f"Dialogue: 0,{_ass_time(begin)},{_ass_time(finish)},Caption,,0,0,0,,{text}")
    return "\n".join(lines) + "\n"



TITLES_FIX = "write each title as a line such as 0:05-0:10 name, its words on the lines below, and an empty line before the next"


def _title_faces(font, folder):
    """Copy the fonts of the titles into a folder. Returns the family and weight of the strong and the light letters, and
    the characters that each of the two has."""
    faces, letters = [], []
    names = [font] * 2 if font else [os.path.join(FILES, name) for name in ("Poppins-ExtraBold.ttf", "Poppins-Medium.ttf")]
    for number, path in enumerate(names):
        if not os.path.isfile(path):
            raise Stop("provider.missing-font", "the title fonts are not downloaded yet", "run: bin/cw add ffmpeg")
        try:
            with TTFont(path, fontNumber=0) as face:
                family = face["name"].getDebugName(1)
                bold = -1 if "OS/2" in face and face["OS/2"].fsSelection & 32 else 0
                letters.append(set(face.getBestCmap() or {}))
        except Exception as exc:
            raise Stop("video.bad-font", "the font cannot be read", "give a TTF or OTF font") from exc
        if not family or "," in family or not letters[-1]:
            raise Stop("video.bad-font", "the font has no usable name or no letters", "give another TTF or OTF font")
        faces.append((family, bold))
        shutil.copyfile(path, os.path.join(folder, f"title{number}{os.path.splitext(path)[1].lower()}"))
    return faces, dict(zip(("Strong", "Light"), letters))


def _draw_lines(items, faces, folder, width, height):
    """Draw every line alone on a black frame, and return where its ink is: left, top, right, bottom."""
    wide, high = _even(width * 2), _even(max(height, 400))
    boxes = []
    for first in range(0, len(items), 100):
        part = items[first:first + 100]
        events = [f"Dialogue: 0,{title_cards.stamp(n / 25)},{title_cards.stamp((n + 1) / 25)},{style},,0,0,0,,"
                  f"{{\\an7\\pos({width // 4},{high // 4})\\fs{size:.2f}\\bord0\\shad0}}{title_cards.escaped(text)}" for n, (style, size, text) in enumerate(part)]
        with open(os.path.join(folder, "measure.ass"), "w", encoding="utf-8") as f:
            f.write(title_cards.script(wide, high, faces, events))
        log = _run(["-f", "lavfi", "-i", f"color=black:s={wide}x{high}:r=25", "-frames:v", str(len(part)), "-vf",
                    "ass=measure.ass:fontsdir=.,format=gray,bbox=min_val=60", "-f", "null", "-"], cwd=folder)
        lost = re.findall(r"failed to find any fallback with glyph 0x([0-9A-Fa-f]+)", log)
        if lost:
            shown = " ".join(dict.fromkeys(chr(int(code, 16)) for code in lost))
            raise Stop("video.missing-letters", f"no font on this computer can draw: {shown}", "give a font that has these letters as the font input")
        found = {int(n): tuple(map(int, box)) for n, *box in re.findall(r"n:(\d+) .*?x1:(-?\d+) x2:(-?\d+) y1:(-?\d+) y2:(-?\d+)", log)}
        for n, (_, _, text) in enumerate(part):
            if n not in found:
                raise Stop("video.missing-letters", f"{text!r} has nothing that can be drawn", "use other words, or give a font that has them")
            x1, x2, y1, y2 = found[n]
            boxes.append((x1 - width // 4, y1 - high // 4, x2 + 1 - width // 4, y2 + 1 - high // 4))
    return boxes


def video_composite_titles(inp, s, out_dir, titles=None, font=None):
    if not titles:
        raise Stop("video.no-titles", "the text file with the titles is missing", "give it as the titles input: " + TITLES_FIX)
    info = _probe(inp, exclude_cover_art=True)
    if not info["has_video"]:
        raise Stop("video.missing-picture", "this file has no picture to write titles on", "choose a video")
    length = info["duration"] or _measure(inp)
    if length <= 0:
        raise Stop("video.unknown-length", "Cannot read how long the video is", "convert the video to MP4 first")
    width, height = _shown_width(info) // 2 * 2, info["height"] // 2 * 2
    if min(width, height) < 64:
        raise Stop("video.picture-too-small", "the picture must be at least 64 pixels wide and high", "use a larger video")
    look = {name: _hex(s.get(f"{name}_color", default), f"{name}_color") for name, default in
            (("accent", "#FFB000"), ("text", "#FFFFFF"), ("second", "#E4E7EC"), ("panel", "#12151C"))}
    look.update(style=s.get("style", "bar"), animation=s.get("animation", "smooth"), opacity=float(s.get("panel_opacity", 0.8)),
                size=float(s.get("size", 1)), side=s.get("side", "left"), margin=float(s.get("margin", 8)))
    out = os.path.join(os.path.abspath(out_dir), "titles.mp4")
    with tempfile.TemporaryDirectory(dir=out_dir) as stage:
        faces, letters = _title_faces(font, stage)
        try:
            listed = title_cards.read_titles(_read_subtitles(titles))
            notes = title_cards.set_times(listed, length)
            ruler = title_cards.Ruler(lambda items: _draw_lines(items, faces, stage, width, height),
                                      lambda style, text: all(ord(char) in letters[style] for char in text if not char.isspace()))
            events = title_cards.compose(listed, width, height, look, ruler)
        except title_cards.TitleError as exc:
            raise Stop("video.bad-titles", str(exc), TITLES_FIX) from exc
        with open(os.path.join(stage, "titles.ass"), "w", encoding="utf-8") as f:
            f.write(title_cards.script(width, height, faces, events))
        sound = ["-c:a", "copy"] if info["audio_codec"] == "aac" else ["-c:a", "aac", "-b:a", "192k"]
        # run inside the folder: relative names need no escaping on any system
        _run(["-i", os.path.abspath(inp), "-map", "0:V:0", "-map", "0:a:0?", "-vf",
              f"{_sdr(info)}{_square(info)}crop={width}:{height}:0:0,ass=titles.ass:fontsdir=."]
             + _video_encode_args("mp4", crf=19) + sound + [out], cwd=stage)
    made = _video_out(out, "mp4")
    made["props"].update(titles=[{"kind": title["kind"], "start": round(title["start"], 2), "end": round(title["end"], 2),
                                  "words": title["lines"][0]} for title in listed], notes=notes)
    return {"video": made}


def video_subtitle_sync(inp, s, out_dir, video=None):
    if not video:
        raise ValueError("give the video whose soundtrack the captions should follow")
    subtitle = inp
    inp = video
    info = _probe(inp)
    if not info["has_audio"]:
        raise ValueError("the video has no sound, so the captions cannot be matched to speech")
    text = _read_subtitles(subtitle)
    synced, _scale, _offset, _changed = subtitle_sync.sync_subtitles(
        FFMPEG, inp, text, float(s.get("max_offset", 30.0)), bool(s.get("correct_speed", True)))
    name = subtitle_sync.output_name(subtitle)
    out = os.path.join(out_dir, name)
    with open(out, "w", encoding="utf-8", newline="\n") as f:
        f.write(synced if synced.endswith("\n") else synced + "\n")
    fmt = os.path.splitext(name)[1].lstrip(".")
    return {"subtitle": {"path": out, "format": fmt, "props": {"format": fmt}}}


def video_subtitle_make_readable(inp, s, out_dir):
    text = _read_subtitles(inp)
    if os.path.splitext(inp)[1].lower() in (".ass", ".ssa") or text.lstrip().startswith("[Script Info]"):
        raise Stop("subtitle.unsupported-format", "ASS subtitles place and time their text in ways this cannot keep",
                   "convert the file to SRT or WebVTT with video.subtitle.convert first")
    vtt = bool(re.match(r"WEBVTT(?:\s|$)", text))
    fmt = "vtt" if vtt else "srt"
    made, report = subtitle_readable.make_readable(
        text, vtt, int(s.get("max_line_length", 42)), int(s.get("max_lines", 2)),
        float(s.get("reading_speed", 17)), float(s.get("min_seconds", 1)))
    out, notes = os.path.join(out_dir, f"readable.{fmt}"), os.path.join(out_dir, "report.json")
    with open(out, "w", encoding="utf-8", newline="\n") as f:
        f.write(made)
    with open(notes, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2)
    return {"subtitle": {"path": out, "format": fmt, "props": {"format": fmt}},
            "report": {"path": notes, "format": "json", "props": {"still_hard_to_read": len(report["still_hard_to_read"])}}}


def video_subtitle_burn_in(inp, s, out_dir, subtitle=None):
    sub_path = subtitle or str(s.get("subtitles_path") or "").strip()
    info = _probe(inp)
    if not info["has_video"]:
        raise ValueError("this file has no picture to write captions on")
    out = os.path.join(out_dir, "subtitled.mp4")
    # The words become part of the picture. Subtitle tracks would show them a second time.
    tracks = _keep_tracks(inp, subtitles=False, copy_aac=True)
    if sub_path:
        empty = _read_subtitles(sub_path).strip() in ("", "WEBVTT")
        with tempfile.TemporaryDirectory(dir=out_dir) as stage:
            if sub_path.lower().endswith((".ass", ".ssa")) and not empty:     # take its words; the look comes from the settings
                plain, styled = os.path.join(stage, "plain.srt"), os.path.join(stage, "words.ass")
                with open(styled, "w", encoding="utf-8", newline="\n") as f:      # without its drawings, which are not words
                    f.writelines(line + "\n" for line in _read_subtitles(sub_path).split("\n")
                                 if not re.search(r"\\p[1-9]", line))
                _run(["-i", styled, plain])
                sub_path = plain
            cues = _parse_subtitles(sub_path, keep_tags=True)
        if empty and subtitle:      # nobody speaks: the video is already right
            _run(["-i", inp, "-c:v", "copy"] + tracks + ["-movflags", "+faststart", out])
            return {"video": _video_out(out, "mp4")}
    else:
        cues = [(0.0, max(0.5, info["duration"] or 2.0), html.escape(str(s.get("text", "Sample caption"))))]
    if not cues:
        raise ValueError("subtitle file contains no captions")
    with tempfile.TemporaryDirectory(dir=out_dir) as stage:
        with open(os.path.join(stage, "captions.ass"), "w", encoding="utf-8") as f:
            f.write(_ass_script(cues, s, _shown_width(info), info["height"]))
        shutil.copyfile(os.path.join(FILES, "Poppins-ExtraBold.ttf"), os.path.join(stage, "caption.ttf"))
        # run inside the folder: relative names need no escaping on any system
        _run(["-i", inp, "-vf", _square(info) + "ass=captions.ass:fontsdir=."]
             + _video_encode_args("mp4", crf=19) + tracks + [out], cwd=stage)
    return {"video": _video_out(out, "mp4")}


def video_audio_replace(inp, s, out_dir, audio):
    out = os.path.join(out_dir, "video.mp4")
    picture = ["-c:v", "copy"] if _probe(inp)["video_codec"] in ("h264", "hevc") else \
        ["-c:v", "libx264", "-preset", "fast", "-crf", "19", "-pix_fmt", "yuv420p"]
    # the picture decides the length: shorter sound is followed by silence, longer sound is cut
    _run(["-i", inp, "-i", audio, "-map", "0:v:0", "-map", "1:a:0"] + picture
         + ["-af", "apad", "-c:a", "aac", "-b:a", str(s.get("bitrate", "192k")), "-ar", "48000", "-ac", "2",
            "-shortest", "-movflags", "+faststart", out])
    return {"video": _video_out(out, "mp4")}


def video_generate_chart_race(inp, s, out_dir):
    width = _even(int(s.get("width", 1280)))
    height = _even(int(s.get("height", 720)))
    fps = int(s.get("fps", 30))
    background = str(s.get("background", "#10121a"))
    try:
        names, moments, rows = chart_race.read_table(inp)
        drawing, total = chart_race.script(
            names, moments, rows, width=width, height=height, fps=fps, background=background,
            bars=int(s.get("bars", 10)), seconds_per_row=float(s.get("seconds_per_row", 1.0)),
            hold=float(s.get("hold", 1.5)), title=str(s.get("title", "")), prefix=str(s.get("prefix", "")),
            suffix=str(s.get("suffix", "")), decimals=int(s.get("decimals", 0)), colors=str(s.get("colors", "")),
            text_color=str(s.get("text_color", "#ffffff")), font=CAPTION_FONT)
        chart_race.ass_color(background)
    except ValueError as exc:
        raise Stop("video.bad-table", str(exc),
                   "give a CSV with the time in the first column and one column of numbers for each bar")
    except OverflowError as exc:
        raise Stop("video.too-long", str(exc), "use fewer rows or fewer seconds per row")
    out = os.path.join(out_dir, "chart-race.mp4")
    canvas = f"color=c=0x{_long_hex(background)[1:]}:size={width}x{height}:rate={fps}"
    with tempfile.TemporaryDirectory(dir=out_dir) as stage:
        with open(os.path.join(stage, "race.ass"), "w", encoding="utf-8") as f:
            f.write(drawing)
        shutil.copyfile(os.path.join(FILES, "Poppins-ExtraBold.ttf"), os.path.join(stage, "race.ttf"))
        # run inside the folder: relative names need no escaping on any system
        _run(["-f", "lavfi", "-i", canvas, "-vf", "ass=race.ass:fontsdir=.", "-frames:v", str(total)]
             + _video_encode_args("mp4", crf=19) + [out], cwd=stage)
    result = _video_out(out, "mp4")
    result["props"].update({"bars": len(names), "rows": len(rows)})
    return {"video": result}


def video_generate_audiogram(inp, s, out_dir, cover=None):
    width = _even(int(s.get("width", 360)))
    height = _even(width / _ratio(s.get("aspect", "9:16")))
    color, back = _hex(s.get("color", "#FFFFFF"), "color"), _hex(s.get("background", "#17132B"), "background")
    seconds = _probe(inp)["duration"]
    if seconds <= 0:
        raise ValueError("this recording is empty")
    short = min(width, height)
    bars = 48
    pitch = max(4, _even(short * 0.8 / bars))       # one bar and the gap after it
    wave_w, wave_h = bars * pitch, _even(short * 0.26)
    args = ["-i", inp]
    if cover:
        if not _readable_still(cover):
            raise Stop("video.bad-cover", "the cover picture cannot be read: it may be damaged or cut off",
                       "save the cover again as a JPEG or PNG, or leave it out")
        side = _even(short * 0.52)
        args += ["-loop", "1", "-framerate", "30", "-t", f"{seconds:.3f}", "-i", cover]
        scene = (f"[1:v]split[a][b];[a]scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height},"
                 f"gblur=sigma={short * .05:.1f},eq=brightness=-0.22:saturation=1.1,setsar=1[bg];"
                 f"[b]scale={side}:{side}:force_original_aspect_ratio=increase,crop={side}:{side},setsar=1[art];"
                 f"[bg][art]overlay=(W-w)/2:H*0.36-h/2[scene]")
        middle = 0.36 + (side / 2 + short * 0.1 + wave_h / 2) / height
    else:
        lighter = "".join(f"{min(255, int(back[i:i + 2], 16) + 46):02X}" for i in (0, 2, 4))
        scene = (f"gradients=s={width}x{height}:r=30:d={seconds:.3f}:c0=0x{lighter}:c1=0x{back}:x0=0:y0=0:x1={width}:y1={height}"
                 f":speed=0.00001:n=2:seed=1[scene]")
        middle = 0.42
    # one column of sound per bar, enlarged without smoothing, then gaps cut between the bars
    wave = (f"[0:a]aformat=channel_layouts=mono,dynaudnorm=f=250:g=15,showwaves=s={bars}x{wave_h}:mode=cline:rate=30:"
            f"scale=sqrt:draw=full:colors=0x{color},format=rgba,scale={wave_w}:{wave_h}:flags=neighbor,"
            f"drawgrid=x=0:y=-1:w={pitch}:h={wave_h * 2}:t={max(2, round(pitch * .4))}:c=black@0:replace=1[wave]")
    out = os.path.join(out_dir, "audiogram.mp4")
    _run(args + ["-filter_complex", f"{scene};{wave};[scene][wave]overlay=(W-w)/2:H*{middle:.4f}-h/2:shortest=1,format=yuv420p[v]",
                 "-map", "[v]", "-map", "0:a:0", "-c:v", "libx264", "-preset", "fast", "-crf", "19", "-c:a", "aac",
                 "-b:a", "192k", "-ar", "48000", "-t", f"{seconds:.3f}", "-movflags", "+faststart", out])
    return {"video": _video_out(out, "mp4")}


def _fast_start(path):
    """True when an MP4's index sits before its data, so it plays while it uploads."""
    with open(path, "rb") as f:
        size = os.path.getsize(path)
        at = 0
        while at + 8 <= size:
            f.seek(at)
            head = f.read(16)
            length, kind = struct.unpack(">I", head[:4])[0], head[4:8]
            if kind in (b"moov", b"mdat"):
                return kind == b"moov"
            length = struct.unpack(">Q", head[8:16])[0] if length == 1 else length
            if length < 8:
                break
            at += length
    return True


def _check(rule, want, v):
    """One rule against one video: None when it passes, or what was found, what is needed and the fix."""
    ratio = v["width"] / v["height"]
    def miss(found, needs, fix):
        return {"check": rule, "found": found, "needs": needs, "fix": fix}
    if rule == "min_seconds" and v["seconds"] < want:
        return miss(f"{v['seconds']} s", f"at least {want} s", "use a longer clip, or slow it with video.timeline.change-speed")
    if rule == "max_seconds" and v["seconds"] > want:
        return miss(f"{v['seconds']} s", f"at most {want} s", f"video.timeline.trim with end: {want}")
    if rule == "min_fps" and v["fps"] < want or rule == "max_fps" and v["fps"] > want:
        return miss(f"{v['fps']} fps", f"{'at least' if rule == 'min_fps' else 'at most'} {want} fps",
                    "video.encode.change-frame-rate with fps: 30")
    if rule == "max_width" and v["width"] > want or rule == "max_side" and max(v["width"], v["height"]) > want \
            or rule == "min_side" and min(v["width"], v["height"]) < want:
        return miss(f"{v['width']}x{v['height']}", {"max_width": f"at most {want} px wide", "max_side": f"at most {want} px a side",
                                                    "min_side": f"at least {want} px a side"}[rule],
                    "video.transform.reframe with width: 1080")
    if rule == "max_megabytes" and v["megabytes"] > want:
        return miss(f"{v['megabytes']} MB", f"at most {want} MB", "video.encode.compress")
    if rule == "max_aspect" and ratio > want + 0.005:
        return miss(f"{v['width']}x{v['height']}", "square or vertical", 'video.transform.reframe with aspect: "9:16"')
    if rule == "aspect" and abs(ratio - _ratio(want)) > 0.01:
        return miss(f"{v['width']}x{v['height']}", want, f'video.transform.reframe with aspect: "{want}"')
    if rule == "containers" and v["container"] not in want:
        return miss(v["container"], " or ".join(want), "video.format.convert with format: mp4")
    if rule == "video_codecs" and v["video_codec"] not in want:
        return miss(v["video_codec"], " or ".join(want), "video.format.convert with format: mp4")
    if rule == "chroma" and v["pixels"] and not v["pixels"].startswith(("yuv420p", "yuvj420p", "nv12", "p010")):
        return miss(v["pixels"], want, "video.format.convert with format: mp4")
    if rule == "fast_start" and not v["fast_start"]:
        return miss("index at the end of the file", "index at the front", "video.format.convert with format: mp4")
    if v["audio_codec"]:
        if rule == "audio_codecs" and v["audio_codec"] not in want:
            return miss(v["audio_codec"], " or ".join(want), "video.format.convert with format: mp4")
        if rule == "max_sample_rate" and v["sample_rate"] > want:
            return miss(f"{v['sample_rate']} Hz", f"at most {want} Hz", "video.encode.compress")
        if rule == "max_channels" and v["channels"] > want:
            return miss(f"{v['channels']} channels", f"at most {want}", "video.audio.replace with a stereo track")
    return None


def video_analyze_review_flags(inp, s, out_dir):
    """Find intervals worth reviewing, not an automatic judgement of creative intent."""
    info = _probe(inp, exclude_cover_art=True)
    if not info["has_video"]:
        raise Stop("video.no-picture", "The review needs a video stream", "Choose a file with a moving picture")
    black_min = float(s.get("minimum_black_seconds", 0.25))
    frozen_min = float(s.get("minimum_frozen_seconds", 0.8))
    tolerance = float(s.get("freeze_tolerance", 0.001))
    if not (0.05 <= black_min <= 60 and 0.05 <= frozen_min <= 60 and 0 <= tolerance <= 0.1):
        raise Stop("video.review-settings", "Invalid review thresholds", "Use durations of 0.05 to 60 seconds and tolerance of 0 to 0.1")
    # Apply the duration thresholds after decoding. The last frame still
    # occupies time even if no subsequent timestamp triggers the detector.
    vf = ("settb=AVTB,setpts=PTS-STARTPTS,blackdetect=d=0:pix_th=0.1:pic_th=0.98,"
          f"freezedetect=n={tolerance}:d=0,metadata=mode=print:file=intervals.txt")

    keys = {"black_start": ("black", True), "black_end": ("black", False),
            "freezedetect.freeze_start": ("frozen", True), "freezedetect.freeze_end": ("frozen", False)}
    minimum = {"black": black_min, "frozen": frozen_min}
    starts, intervals = {}, []

    def record(kind, start, end):
        length = (observed if end is None else end) - start
        if length + 1e-6 >= minimum[kind]:
            intervals.append({"kind": kind, "start_seconds": round(start, 6),
                              "end_seconds": None if end is None else round(end, 6),
                              "observed_seconds": round(length, 6)})

    with tempfile.TemporaryDirectory(dir=out_dir) as work:
        stderr = _run(["-loglevel", "warning", "-xerror", "-i", os.path.abspath(inp), "-map", "0:V:0",
                       "-vf", vf, "-an", "-enc_time_base", "filter", "-fps_mode", "passthrough",
                       "-progress", "pipe:2", "-f", "null", "-"], cwd=work)
        times = re.findall(r"^out_time_us=(\d+)$", stderr, re.MULTILINE)
        frames = re.findall(r"^frame=\s*(\d+)$", stderr, re.MULTILINE)
        if not times or not frames or not int(frames[-1]):
            raise Stop("video.no-frames", "No picture frames could be reviewed", "Choose a video with decodable frames")
        observed = int(times[-1]) / 1_000_000

        with open(os.path.join(work, "intervals.txt"), encoding="utf-8") as events:
            for event in events:
                if not event.startswith("lavfi."):
                    continue
                key, _, value = event[6:].strip().partition("=")
                if key in keys:
                    kind, is_start = keys[key]
                    timestamp = float(value)
                    if is_start:
                        starts[kind] = timestamp
                    elif kind in starts:
                        record(kind, starts.pop(kind), timestamp)
    for kind, start in starts.items():
        record(kind, start, None)

    intervals.sort(key=lambda item: (item["start_seconds"], item["kind"]))
    report = {"count": len(intervals), "observed_until_seconds": round(observed, 6), "intervals": intervals}
    out = os.path.join(out_dir, "review-flags.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2)
    return {"report": {"path": out, "format": "json", "props": {"count": len(intervals)}}}


def video_analyze_color_scopes(inp, s, out_dir):
    at = float(s.get("time", 0))
    info = _probe(inp, exclude_cover_art=True)
    if not info["has_video"]:
        raise Stop("video.missing-picture", "No video stream", "Choose a video with a picture")
    factor = min(448 / _shown_width(info), 256 / info["height"])
    width = max(1, round(_shown_width(info) * factor))
    height = max(1, round(info["height"] * factor))
    vf = _sdr(info) + f"scale={width}:{height}:flags=area,format=rgb24"
    before, rest = _seek(info, at)
    if rest:
        vf = f"trim=start={rest:.6f},{vf}"
    cmd = [FFMPEG, "-nostdin", "-v", "error", *before, "-i", inp, "-map", "0:V:0",
           "-vf", vf, "-frames:v", "1", "-f", "rawvideo", "pipe:1"]
    rgb = subprocess.check_output(cmd)
    if len(rgb) != 3 * width * height:
        raise Stop("video.no-frame", "No picture at that time", "Choose a time earlier in the clip")
    out = os.path.abspath(os.path.join(out_dir, "scopes.png"))
    with tempfile.TemporaryDirectory(dir=out_dir) as stage:
        shutil.copyfile(os.path.join(FILES, "Poppins-ExtraBold.ttf"), os.path.join(stage, "label.ttf"))
        with open(os.path.join(stage, "plots.rgb"), "wb") as stream:
            stream.write(color_scopes.chart(rgb, width, height))
        _run(["-f", "rawvideo", "-pixel_format", "rgb24", "-video_size",
              f"{color_scopes.WIDTH}x{color_scopes.HEIGHT}", "-i", "plots.rgb",
              "-vf", color_scopes.titles(at), "-frames:v", "1", out], cwd=stage)
    return {"image": {"path": out, "format": "png", "props": _png_props(out)}}


def video_analyze_social_ready(inp, s, out_dir):
    info = _probe(inp)
    if not info["has_video"]:
        raise ValueError("this file has no picture")
    ext = os.path.splitext(inp)[1].lstrip(".").lower()
    container = {"m4v": "mp4"}.get(ext, ext)
    video = {"width": info["width"], "height": info["height"], "seconds": round(info["duration"], 2), "fps": info["fps"],
             "container": container, "video_codec": info["video_codec"], "pixels": info["pixels"],
             "audio_codec": info["audio_codec"], "sample_rate": info["sample_rate"] if info["has_audio"] else None,
             "channels": info["channels"], "megabytes": round(os.path.getsize(inp) / 1e6, 2),
             "fast_start": _fast_start(inp) if container in ("mp4", "mov") else True}
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "platforms.json"), encoding="utf-8") as f:
        rules = json.load(f)
    wanted = s.get("platform", "all")
    platforms = {}
    for name, rule in rules.items():
        if wanted in ("all", name):
            problems, tips = [[r for r in (_check(k, w, video) for k, w in rule[part].items()) if r] for part in ("must", "best")]
            platforms[name] = {"ready": not problems, "problems": problems, "tips": tips, "rules": rule["source"]}
    report = {"ready": all(p["ready"] for p in platforms.values()), "platforms": platforms, "video": video}
    if not report["ready"] and s.get("on_fail", "report") == "stop":
        first = [(name, p) for name, plat in platforms.items() for p in plat["problems"]]
        raise Stop("video.not-ready", "; ".join(f"{name}: {p['check']} is {p['found']}, needs {p['needs']}" for name, p in first),
                       "; ".join(dict.fromkeys(p["fix"] for _, p in first)))
    out = os.path.join(out_dir, "report.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2)
    return {"report": {"path": out, "format": "json", "props": {"ready": report["ready"], "platforms": list(platforms)}}}


def video_color_apply_lut(inp, s, out_dir):
    lut_path = str(s.get("lut_path") or "").strip()
    intensity = max(0.0, min(1.0, float(s.get("intensity", 1.0))))
    if not lut_path:
        lut_path = os.path.join(out_dir, "default_warm.cube")
        with open(lut_path, "w", encoding="utf-8", newline="\n") as f:
            f.write(
                "TITLE \"Default Warm\"\nLUT_3D_SIZE 2\n"
                "0.0 0.0 0.0\n1.0 0.0 0.0\n0.0 0.96 0.0\n1.0 0.96 0.0\n"
                "0.0 0.0 0.92\n1.0 0.0 0.92\n0.0 0.96 0.92\n1.0 0.96 0.92\n"
            )
    if not os.path.isfile(lut_path):
        raise FileNotFoundError(f"LUT file not found: {lut_path}")
    # Escape once for the option value, then again for the filtergraph; quotes can't hold an apostrophe.
    ff_lut = re.sub(r"([\\':])", r"\\\1", lut_path.replace("\\", "/"))
    ff_lut = re.sub(r"([\\'\[\],;])", r"\\\1", ff_lut)
    out = os.path.join(out_dir, "graded.mp4")
    if intensity >= 0.999:
        vf = f"lut3d=file={ff_lut}"
        _run(["-i", inp, "-vf", vf] + _video_encode_args("mp4") + _keep_tracks(inp) + [out])
    else:
        fc = f"[0:v]split[orig][grade];[grade]lut3d=file={ff_lut}[graded];[graded][orig]blend=all_expr='A*{intensity:.3f}+B*{1.0 - intensity:.3f}'[v]"
        args = ["-i", inp, "-filter_complex", fc, "-map", "[v]"]
        args += _video_encode_args("mp4") + _keep_tracks(inp, picture=False) + [out]
        _run(args)
    return {"video": _video_out(out, "mp4")}


def _line_place(s, length):
    """Where the line stands at each moment, as a share of the picture that still shows the first version."""
    movement, sweep, hold = s.get("movement", "back-and-forth"), float(s.get("sweep", 2)), float(s.get("hold", 0.7))
    if movement == "middle":
        return "0.5"
    if movement == "once":
        # A clip that is too short for the whole move still ends on the second version.
        shrink = min(1, length / (sweep + 2 * hold))
        return f"(0.5+0.5*cos(PI*clip((t-{hold * shrink:.6f})/{sweep * shrink:.6f},0,1)))"
    # A short clip gets one faster round, so that the second version is always seen whole.
    shrink = min(1, length / (2 * (sweep + hold)))
    sweep, hold = sweep * shrink, hold * shrink
    half = sweep + hold
    there = f"clip((mod(t,{2 * half:.6f})-{hold:.6f})/{sweep:.6f},0,1)"
    back = f"clip((mod(t,{2 * half:.6f})-{half + hold:.6f})/{sweep:.6f},0,1)"
    return f"(0.5+0.5*cos(PI*({there}-{back})))"


def _comparison(before, after, s, out_dir, stills):
    infos = [_probe(before), _probe(after)]
    for info, name in zip(infos, ("first", "second")):
        if not info["has_video"]:
            raise Stop("video.no-picture", f"the {name} file has no picture", "choose two versions of the same picture or video")
    if stills:
        round_trip = float(s.get("sweep", 2)) + 2 * float(s.get("hold", 0.7))
        if s.get("movement", "back-and-forth") == "back-and-forth":
            round_trip = 2 * (float(s.get("sweep", 2)) + float(s.get("hold", 0.7)))
        length, fps = float(s.get("duration", 0)) or round_trip, int(s.get("fps", 30))
    else:
        length, fps = min(info["duration"] for info in infos), max(map(_playback_rate, infos))
    if length * fps < 1:
        raise Stop("video.too-short", "one of the videos has no length", "choose two videos that play")

    # The bigger version sets the frame, so an enlarged picture is not made small again.
    shown = max(((_shown_width(info), info["height"]) for info in infos), key=lambda size: size[0] * size[1])
    scale = min(1, int(s.get("largest_side", 1920)) / max(shown))
    wide, high = _even(shown[0] * scale), _even(shown[1] * scale)
    down = s.get("direction", "sideways") == "down"
    across = high if down else wide

    color = _hex(s.get("line_color", "#ffffff"), "line_color")
    red, green, blue = (int(color[n:n + 2], 16) for n in (0, 2, 4))
    dark = 30 if red * 0.299 + green * 0.587 + blue * 0.114 > 128 else 235        # the arrows on the handle
    knob = max(16, _even(min(wide, high) * 0.075))
    font, size, margin = _system_font(), max(12, round(min(wide, high) * 0.045)), max(6, round(min(wide, high) * 0.035))

    def label(text, second):
        text = " ".join(str(text).split())
        if not text:
            return ""
        placed, letters = f"x={margin}:y={margin}", size
        if second:
            placed = f"x={margin}:y=h-text_h-{margin}" if down else f"x=w-text_w-{margin}:y={margin}"
        chosen = ""
        if font:
            _require_font_chars(text, font)
            text, letters = _fit_title(text, size, font, (wide if down else wide // 2, high // 3), margin, False)
            chosen = "fontfile='" + font.replace("\\", "/").replace(":", "\\:") + "':"
        return (f",drawtext={chosen}text='{_ff_escape(text)}':expansion=none:fontsize={letters}:fontcolor=white:"
                f"box=1:boxcolor=black@0.45:boxborderw={max(4, letters // 3)}:{placed}")

    parts = []
    for number, (info, name) in enumerate(zip(infos, ("before_label", "after_label"))):
        look = _sdr(info) + _square(info)
        if stills:              # a cut-out is shown on white, not with the colours hidden behind it
            parts.append(f"[{number}:V:0]{look}format=rgba,split[c{number}][d{number}];[c{number}]lutrgb=r=255:g=255:b=255:a=255[e{number}];"
                         f"[e{number}][d{number}]overlay=format=gbrp,trim=end_frame=1,loop=-1:1,setpts=N/({fps:g}*TB),fps={fps:g}[f{number}]")
            look = f"[f{number}]"
        else:
            look = f"[{number}:V:0]{look}fps={fps:g}:start_time=0,"
        words = label(s.get(name, name.split("_")[0].title()), bool(number))
        parts.append(f"{look}scale={wide}:{high}:force_original_aspect_ratio=increase:flags=lanczos:out_color_matrix=bt709:out_range=tv,"
                     f"crop={wide}:{high},setsar=1,format=yuv444p{words}[p{number}]")
    at = f"trunc({across}*{_line_place(s, length)})"
    if down:
        moved, over, strip = f"pad={wide}:{2 * high}:0:0,crop={wide}:{high}:0:'{at}':exact=1", f"x=0:y='{at}'", f"x=0:y='{at}-h/2'"
    else:
        moved, over, strip = f"pad={2 * wide}:{high}:0:0,crop={wide}:{high}:'{at}':0:exact=1", f"x='{at}':y=0", f"x='{at}-w/2':y=0"
    # A line, a round handle on it and two arrows that point away from each other.
    middle, long = knob / 2 - 0.5, (wide if down else high)
    thick = max(2, min(wide, high) / 270)
    along, side = f"abs(Y-{long / 2 - 0.5})", f"abs(X-{middle})"
    arrows = f"between({side},{knob * 0.1:.3f},{knob * 0.32:.3f})*lte({along},({knob * 0.32:.3f}-{side})*0.9)"
    drawn = [f"if({arrows},{dark},{value})" for value in (red, green, blue)]
    cover = f"255*max(clip({thick / 2 + 0.5:.3f}-{side},0,1),clip({knob / 2}-hypot({along},{side}),0,1))"
    parts += [f"[p1]{moved}[m]", f"[p0][m]overlay={over}:eval=frame:format=yuv444:shortest=1[both]",
              f"color=c=white:s={knob}x{long}:r=1:d=1,format=rgba,geq=r='{drawn[0]}':g='{drawn[1]}':b='{drawn[2]}':a='{cover}'"
              f"{',transpose=1' if down else ''},loop=-1:1,setpts=N/({fps:g}*TB)[line]",
              f"[both][line]overlay={strip}:eval=frame:format=yuv444:shortest=1,format=yuv420p[v]"]
    sound, heard = ["-an"], None
    if not stills and s.get("sound", "after") != "none":
        order = (1, 0) if s.get("sound", "after") == "after" else (0, 1)
        heard = next((n for n in order if infos[n]["has_audio"]), None)
        if heard is not None:
            parts.append(f"[{heard}:a:0]{SOUND_FROM_START},apad[a]")
            sound = ["-map", "[a]"]
    out = os.path.join(out_dir, "video.mp4")
    _run(["-i", before, "-i", after, "-filter_complex", ";".join(parts), "-map", "[v]", *sound, "-t", f"{length:.6f}",
          *_video_encode_args("mp4", crf=18), "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", out])
    result = _video_out(out, "mp4")
    ratios = [_shown_width(info) / info["height"] for info in infos]
    result["props"].update({"sound_from": None if heard is None else ("before", "after")[heard],
                            "cropped": max(ratios) / min(ratios) > 1.02})
    return {"video": result}


def video_composite_before_after(inp, s, out_dir, after):
    return _comparison(inp, after, s, out_dir, False)


def image_effects_before_after(inp, s, out_dir, after):
    with tempfile.TemporaryDirectory(dir=out_dir) as stage:
        upright = []
        for path, name in ((inp, "first"), (after, "second")):
            if _camera_picture_frames(["-i", path]) != 1:
                raise Stop("image.animated", f"the {name} picture is an animation or damaged",
                           "choose a still picture, or convert both to video and use video.composite.before-after")
            # FFmpeg turns a phone photo only while decoding, so its size is known after that.
            upright.append(os.path.join(stage, f"{name}.png"))
            _run(["-i", path, "-map", "0:V:0", "-frames:v", "1", "-update", "1", upright[-1]])
        return _comparison(*upright, s, out_dir, True)


def video_composite_stack(inp, s, out_dir):
    second = str(s.get("second_video") or "").strip() or inp
    if not os.path.isfile(second):
        raise FileNotFoundError(f"second video not found: {second}")
    layout = str(s.get("layout", "horizontal")).lower()
    info = _probe(inp)
    w = max(2, (_shown_width(info) or 320) // 2 * 2)
    h = max(2, (info["height"] or 240) // 2 * 2)
    stack_op = "vstack" if layout == "vertical" else "hstack"
    other = _probe(second)
    # Both cells use the first clip's display size. Fit each picture without stretching it.
    fit = (f"scale={w}:{h}:force_original_aspect_ratio=decrease:force_divisible_by=2,"
           f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,setsar=1")
    fc = (f"[0:v]{_sdr(info)}{_square(info)}{fit}[v0];"
          f"[1:v]{_sdr(other)}{_square(other)}{fit}[v1];"
          f"[v0][v1]{stack_op}=inputs=2:shortest=1[v]")
    out = os.path.join(out_dir, "stacked.mp4")
    args = ["-i", inp, "-i", second, "-filter_complex", fc, "-map", "[v]"]
    if not info["has_audio"]:
        _run(args + _video_encode_args("mp4") + [out])
    else:
        # Audio can run ahead of a complex video filter even with -shortest.
        # Measure the rendered picture, then copy it while fitting all audio tracks.
        with tempfile.TemporaryDirectory(dir=out_dir) as stage:
            picture = os.path.join(stage, "picture.mp4")
            _run(args + _video_encode_args("mp4") + [picture])
            seconds = _probe(picture)["duration"]
            _run(["-i", picture, "-i", inp, "-map", "0:v", "-map", "1:a", "-c:v", "copy",
                  "-af", f"{SOUND_FROM_START},apad,atrim=end={seconds:.3f}", "-ar", "48000",
                  "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", out,
                  # In a transport stream FFmpeg counts from the first stream that is used, so use the picture too.
                  "-map", "1:v:0", "-frames:v", "1", "-f", "null", "-"])
    return {"video": _video_out(out, "mp4")}


def _natural_name_key(name):
    parts = re.split(r"([0-9]+)", name)  # every second part is a number
    return ([int(part) if i % 2 else part for i, part in enumerate(parts)], name)


UNREADABLE = "{!r} in the ZIP is damaged, or not a PNG, JPEG, WebP or BMP picture. Replace it or take it out"


def _picture_format(name, data):
    """Pictures from the web often carry the wrong extension, and FFmpeg skips such a frame without an error."""
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        # a sequence cannot hold animations, so those have to become PNG
        return ".animated.webp" if data[12:16] == b"VP8X" and data[20:21] and data[20] & 2 else ".webp"
    for ext, start in ((".png", b"\x89PNG\r\n\x1a\n"), (".jpg", b"\xff\xd8\xff"), (".bmp", b"BM")):
        if data.startswith(start):
            return ext
    # Let the decoder diagnose a damaged picture with a known extension.
    ext = os.path.splitext(name)[1].lower().replace(".jpeg", ".jpg")
    return ext if ext in (".png", ".jpg", ".webp", ".bmp") else None


def _frames_written(log):
    counts = re.findall(r"frame=\s*(\d+)", log)
    return int(counts[-1]) if counts else 0


def _readable(picture):
    log = subprocess.run([FFMPEG, "-hide_banner", "-nostdin", "-i", picture, "-frames:v", "1", "-f", "null", "-"],
                         capture_output=True, text=True, encoding="utf-8", errors="replace").stderr
    return _frames_written(log) == 1


def video_frames_assemble(zip_path, s, out_dir):
    fps = max(1.0, float(s.get("fps", 24.0)))
    stage = tempfile.mkdtemp(dir=out_dir)
    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            pictures = []
            for entry in zf.infolist():
                if entry.is_dir():
                    continue
                with zf.open(entry) as stream:
                    header = stream.read(21)
                if header.startswith(b"\0\5\x16\7"):  # Finder metadata
                    continue
                own = _picture_format(entry.filename, header)
                if own:
                    pictures.append((entry, own))
            if not pictures:
                raise ValueError("ZIP archive contains no image frames")
            pictures.sort(key=lambda item: _natural_name_key(item[0].filename))
            # FFmpeg reads a numbered sequence in one format only and skips the rest
            formats = {own for _, own in pictures}
            ext = pictures[0][1] if len(formats) == 1 and ".animated.webp" not in formats else ".png"
            for idx, (entry, own) in enumerate(pictures, start=1):
                dst = os.path.join(stage, f"frame_{idx:06d}{ext}")
                src = dst if own == ext else os.path.join(stage, f"source{own}")
                with open(src, "wb") as f:
                    f.write(zf.read(entry))
                if src != dst:
                    try:
                        _run(["-i", src, "-frames:v", "1", dst])
                    except RuntimeError:
                        raise ValueError(UNREADABLE.format(entry.filename)) from None
        pattern = _numbered(stage, f"frame_%06d{ext}")
        out = os.path.join(out_dir, "assembled.mp4")
        # The first frame sets the size. Frames of another shape are fitted inside it, not stretched.
        first = _probe(pattern % 1)
        w, h = _even(first["width"]), _even(first["height"])
        same = f"eq(iw,{first['width']})*eq(ih,{first['height']})"
        fit = (f"scale=w='if({same},{w},max(1,min({w},round(iw*{h}/ih))))':"
               f"h='if({same},{h},max(1,min({h},round(ih*{w}/iw))))',pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,setsar=1")
        try:
            written = _frames_written(_run(["-framerate", f"{fps:.3f}", "-i", pattern,
                                            "-vf", fit, "-fps_mode", "passthrough"] + _video_encode_args("mp4") + [out]))
        except RuntimeError:
            written = 0
        if written != len(pictures):  # Never fill a missing frame with a duplicate.
            for idx, (entry, _) in enumerate(pictures, start=1):
                if not _readable(pattern % idx):
                    raise ValueError(UNREADABLE.format(entry.filename))
            raise RuntimeError(f"expected {len(pictures)} pictures in the video, got {written}")
    finally:
        shutil.rmtree(stage, ignore_errors=True)
    return {"video": _video_out(out, "mp4")}


def audio_edit_concat(inp, s, out_dir):
    extras = _split_paths(str(s.get("extra_audio") or ""))
    clips = [inp] + (extras if extras else [inp])
    for c in clips:
        if not os.path.isfile(c):
            raise FileNotFoundError(f"audio not found: {c}")
    xfade = max(0.0, float(s.get("crossfade", 0.0)))
    args = []
    for c in clips:
        args += ["-i", c]
    infos = [_probe(c) for c in clips]
    rate, sounds = _common_sound(infos)
    wav = _fullest_wav(infos)
    # Left alone, FFmpeg joins integers and floats as 32-bit floats.
    digits = ",aformat=sample_fmts=dblp" if wav == "pcm_f64le" else ""
    filters = [f"[{idx}:a]{sound}{digits}[s{idx}]" for idx, sound in enumerate(sounds)]
    if xfade > 0.0 and len(clips) >= 2:
        samples = max(1, round(xfade * rate))
        last_sample = f"aresample={rate},atrim=start_sample={samples - 1}:end_sample={samples}"
        for path in dict.fromkeys(clips):
            if not subprocess.check_output([FFMPEG, "-v", "error", "-nostdin", "-i", path, "-map", "0:a:0",
                                            "-af", last_sample, "-f", "u8", "-"], stderr=subprocess.PIPE):
                raise ValueError("crossfade must not exceed the duration of any clip")
        cur = "[s0]"
        for idx in range(1, len(clips)):
            nxt = f"[s{idx}]"
            lbl = "[aout]" if idx == len(clips) - 1 else f"[m{idx}]"
            filters.append(f"{cur}{nxt}acrossfade=ns={samples}:c1=tri:c2=tri{lbl}")
            cur = lbl
    else:
        labels = "".join(f"[s{i}]" for i in range(len(clips)))
        filters.append(f"{labels}concat=n={len(clips)}:v=0:a=1[aout]")
    out = os.path.join(out_dir, "concat.wav")
    args += ["-filter_complex", ";".join(filters), "-map", "[aout]", "-c:a", wav, out]
    _run(args)
    return {"audio": _audio_out(out, "wav")}


def audio_mix_tracks(inp, s, out_dir):
    extras = _split_paths(str(s.get("extra_audio") or ""))
    tracks = [inp] + (extras if extras else [inp])
    for t in tracks:
        if not os.path.isfile(t):
            raise FileNotFoundError(f"audio not found: {t}")
    vol = max(0.0, float(s.get("mix_volume", 0.5)))
    delay_ms = int(round(max(0.0, float(s.get("offset_sec", 0.0))) * 1000.0))
    args = []
    for t in tracks:
        args += ["-i", t]
    infos = [_probe(t) for t in tracks]
    sounds = [f"{sound},aformat=sample_fmts=dblp" for sound in _common_sound(infos)[1]]    # 32-bit floats would round 32-bit integers
    filters = [f"[0:a]{sounds[0]}[a0]"]
    labels = ["[a0]"]
    for idx in range(1, len(tracks)):
        chain = [sounds[idx], f"volume={vol:.3f}:precision=double"]
        if delay_ms > 0:
            chain.append(f"adelay={delay_ms}:all=1")
        filters.append(f"[{idx}:a]{','.join(chain)}[a{idx}]")
        labels.append(f"[a{idx}]")
    wav = _fullest_wav(infos)
    # Loud tracks add up to more than whole numbers can store, and the peaks would be cut off flat. Floats can store it.
    limit = _limit_peaks(wav)
    filters.append(f"{''.join(labels)}amix=inputs={len(tracks)}:duration=longest:normalize=0{limit}[aout]")
    out = os.path.join(out_dir, "mixed.wav")
    args += ["-filter_complex", ";".join(filters), "-map", "[aout]", "-c:a", wav, out]
    _run(args)
    return {"audio": _audio_out(out, "wav")}


def audio_mix_duck(inp, s, out_dir, music, *, original_volume=1.0):
    voice_info, music_info = _probe(inp), _probe(music)
    if not voice_info["has_audio"] or not music_info["has_audio"]:
        raise Stop("audio.no-sound", "both tracks need sound", "choose a voice and music file with audio")
    voice_sound, music_sound = (f"{sound},aformat=sample_fmts=dblp" for sound in _common_sound([voice_info, music_info])[1])

    # Loudness ignores the pauses, so a quiet recording ducks the music as much as a loud one.
    found = re.findall(r"I:\s*(-?[\d.]+) LUFS", _run(["-i", inp, "-map", "0:a:0", "-af", "apad=pad_dur=0.5,ebur128",
                                                      "-f", "null", "-"]))
    loudness = float(found[-1]) if found else -70.0
    gain = -14 - loudness if loudness > -69 else 0      # -70 means silence
    # The key is the voice with its pauses cut to silence and its words made very loud. Under it the
    # compressor takes nearly everything away, and `mix` puts back exactly the part that should stay.
    key = (f"aformat=channel_layouts=mono,volume={gain:.2f}dB,"
           "agate=threshold=0.025:ratio=9000:range=0:attack=5:release=50,volume=26dB,alimiter=limit=1:level=0,apad")
    keep = 10 ** (-float(s.get("reduction", 12.0)) / 20)
    # measured: from this key level the music is fully back after about 3.6 times the release
    release = float(s.get("fade_back", 1.0)) * 280
    ends = "first" if s.get("length", "longest") == "voice" else "longest"
    # Match the compressor's input blocks so its last music samples cannot be dropped at EOF.
    block = "asetnsamples=n=1024:p=0"
    # Adjust the original independently of the signal that triggers ducking.
    voice = "[voice]" if original_volume == 1 else f"[dry];[dry]volume={original_volume:.5f}:precision=double[voice]"
    graph = (f"[0:a:0]{voice_sound},asplit[words]{voice};[words]{key},{block}[key];"
             f"[1:a:0]{music_sound},volume={float(s.get('music_volume', 1.0)):.4f}:precision=double,{block}[bed];"
             f"[bed][key]sidechaincompress=threshold=0.001:ratio=20:attack=20:release={release:.1f}:mix={1 - keep:.5f}[under];"
             f"[voice][under]amix=inputs=2:duration={ends}:normalize=0,alimiter=limit=0.98:level=0:latency=1[aout]")
    out = os.path.join(out_dir, "ducked.wav")
    _run(["-i", inp, "-i", music, "-filter_complex", graph, "-map", "[aout]",
          "-c:a", _fullest_wav([voice_info, music_info]), out])
    return {"audio": _audio_out(out, "wav")}


def video_audio_mix_in(inp, s, out_dir, audio):
    info = _probe(inp, exclude_cover_art=True)
    if not info["has_video"]:
        raise Stop("video.no-picture", "this file has no picture", "choose a video with a soundtrack")
    if not info["has_audio"]:
        raise Stop("video.no-sound", "this video has no original soundtrack to mix with",
                   "use video.audio.replace to add sound to a silent video")
    music_info = _probe(audio)
    if not music_info["has_audio"]:
        raise Stop("audio.no-sound", "the added audio file has no sound", "choose a valid audio track")
    duration = info["duration"] or _measure(inp)
    if duration <= 0:
        raise Stop("video.unknown-length", "the video has no measurable duration", "choose a video with a valid timeline")

    # Keep intermediate files private to this invocation; the picture decides the final length.
    with tempfile.TemporaryDirectory(dir=out_dir) as work:
        def step_dir(name):
            path = os.path.join(work, name)
            os.mkdir(path)
            return path

        # Cut or pad to the picture, even when the container reports a longer audio track.
        # Let the picture set the end time without writing a second copy of it.
        voice = os.path.join(work, "voice.wav")
        # Bound silence even when a malformed track has no final video timestamp.
        _run(["-i", os.path.abspath(inp), "-map", "0:V:0", "-map", "0:a:0", "-c:v", "copy",
              "-af", f"aresample=async=1:first_pts=0,apad=whole_dur={duration + 1:.3f},asetnsamples=n=128",
              "-c:a", info["wav_codec"], "-shortest", "-f", "tee", "[select=v:f=null]-|[select=a:f=wav]voice.wav"], cwd=work)
        # Do not normalize minutes of unused music for a short clip.
        music = audio_edit_trim(audio, {"start": 0, "end": _probe(voice)["duration"]},
                                step_dir("music"))["audio"]["path"]
        normalize = s.get("normalize", True)
        if normalize:
            level = {"target_lufs": -16, "true_peak_db": -1.5}
            voice = audio_master_normalize(voice, level, step_dir("voice-level"))["audio"]["path"]
            music = audio_master_normalize(music, level, step_dir("music-level"))["audio"]["path"]
        original = float(s.get("original_volume", 1.0))
        mix = audio_mix_duck(voice, {"music_volume": s.get("mix_volume", 0.35),
                                    "reduction": s.get("reduction", 12) if original else 0,
                                    "fade_back": s.get("fade_back", 1),
                                    "length": "voice"}, step_dir("mix"), music, original_volume=original)["audio"]["path"]
        filters = ["aresample=48000"]
        if normalize:
            # Measure the complete mix before setting a fixed gain, preserving the ducking curve.
            measured = audio_analyze_loudness(mix, {}, step_dir("level"))["loudness"]["props"]
            if measured["integrated_lufs"] is not None:
                gain = float(s.get("target_lufs", -14)) - measured["integrated_lufs"]
                filters += [f"volume={gain:.2f}dB", "alimiter=limit=0.84:level=0:latency=1"]

        # Copy the picture into a compatible container. Keep the mix's speaker layout.
        fmt = {"vp8": "webm", "vp9": "webm", "prores": "mov", "qtrle": "mov",
               "h264": "mp4", "hevc": "mp4", "av1": "mp4", "mpeg4": "mp4"}.get(info["video_codec"], "mkv")
        out = os.path.join(out_dir, f"video.{fmt}")
        rate = "384k" if max(info["channels"], music_info["channels"]) > 2 else "192k"
        sound = ["-c:a", "libvorbis", "-q:a", "6"] if fmt == "webm" else ["-c:a", "aac", "-b:a", rate]
        # WebM and Matroska otherwise assign random track IDs on each run.
        flags = ["-movflags", "+faststart"] if fmt in ("mp4", "mov") else ["-fflags", "+bitexact"]
        _run(["-i", inp, "-i", mix, "-map", "0:V:0", "-map", "1:a:0", "-c:v", "copy",
              "-af", ",".join(filters)] + sound + flags + [out])
        return {"video": _video_out(out, fmt)}



def _color_look_samples(path, info, frames):
    """Sample evenly spaced SDR frames as small rgb24 pictures."""
    duration = max(float(info.get("duration") or 0), 0.04)
    rate = frames / duration
    filters = _sdr(info) + f"fps={rate:.6f},scale=64:64:flags=area,format=rgb24"
    result = subprocess.run(
        [FFMPEG, "-hide_banner", "-loglevel", "error", "-nostdin", "-xerror",
         "-i", path, "-map", "0:V:0", "-vf", filters, "-frames:v", str(frames),
         "-c:v", "rawvideo", "-threads:v", "1", "-f", "rawvideo", "-"],
        capture_output=True,
    )
    if result.returncode or not result.stdout:
        raise Stop("video.color-look-unreadable", "The video colors could not be sampled",
                   "Check that the video decodes correctly")
    return result.stdout, len(result.stdout) // (64 * 64 * 3)


def _color_look_profile(path, frames):
    info = _probe(path)
    pixels, sampled = _color_look_samples(path, info, frames)
    try:
        return color_look.measure(pixels, sampled)
    except ValueError as exc:
        raise Stop("video.color-look-unreadable", str(exc), "Use a video with at least one picture") from exc


def video_analyze_color_look_blueprint(inp, s, out_dir):
    frames = int(s.get("samples", 12))
    size = int(s.get("lut_size", 33))
    profile = _color_look_profile(inp, frames)
    transform = color_look.look_transform(profile)
    stage = os.path.join(out_dir, "color-look")
    os.makedirs(stage, exist_ok=True)
    blueprint = {
        "version": 1,
        "kind": "color-look-blueprint",
        "look": color_look.public(profile),
        "neutral_grade": {
            "description": "the grade that gives neutral footage this look, baked into color-look.cube",
            "contrast_curve": color_look.curve_report(transform),
            "saturation_scale": round(transform["saturation"], 6),
            "zone_casts_rgb": {k: [round(v, 6) for v in c] for k, c in transform["casts"].items()},
        },
        "lut": {"file": "color-look.cube", "size": size},
    }
    with open(os.path.join(stage, "color-look.json"), "w", encoding="utf-8", newline="\n") as stream:
        json.dump(blueprint, stream, indent=2, allow_nan=False)
        stream.write("\n")
    color_look.write_cube(os.path.join(stage, "color-look.cube"), transform, size, "Color look")
    out = os.path.join(out_dir, "color-look-blueprint.zip")
    _pack_zip(stage, out)
    return {"blueprint": {"path": out, "format": "zip",
                          "props": {"format": "zip", "files": ["color-look.cube", "color-look.json"],
                                    "lut_size": size}}}


def _read_look_blueprint(path):
    """Read a color look blueprint from its ZIP or from the JSON inside it."""
    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as zf:
            names = [n for n in zf.namelist() if n.endswith("color-look.json")]
            if not names:
                raise ValueError("the ZIP has no color-look.json")
            data = json.loads(zf.read(names[0]).decode("utf-8"))
    else:
        with open(path, "rb") as stream:
            data = json.load(stream)
    if not isinstance(data, dict) or data.get("kind") != "color-look-blueprint":
        raise ValueError("not a color look blueprint")
    look = data["look"]
    pct = {int(k): float(v) for k, v in look["luma"]["percentiles"].items()}
    if any(p not in pct for p in color_look.CURVE_POINTS):
        raise ValueError("missing luma percentiles")
    zones = {}
    for name in ("shadows", "midtones", "highlights"):
        zone = look["zones"][name]
        cast = [float(v) for v in zone.get("content_cast_rgb", zone["cast_rgb"])]
        if len(cast) != 3:
            raise ValueError("bad zone cast")
        zones[name] = {"content_cast_rgb": cast, "cast_rgb": cast}
    return {"_percentiles": pct, "saturation": float(look["saturation"]), "zones": zones}


def video_color_match_look(inp, s, out_dir, reference):
    frames = int(s.get("samples", 12))
    size = int(s.get("lut_size", 33))
    strength = max(0.0, min(1.0, float(s.get("strength", 1.0))))
    if not os.path.isfile(reference):
        raise Stop("video.color-look-missing", "The reference video or color look blueprint does not exist",
                   "Supply a reference video, or the ZIP from video.analyze.color-look-blueprint")
    ref = None
    try:
        ref = _read_look_blueprint(reference)
    except Exception:
        ref = None
    if ref is None:
        try:
            ref = _color_look_profile(reference, frames)
        except Stop:
            raise Stop("video.color-look-reference",
                       "The reference is neither a readable video nor a color look blueprint",
                       "Supply a reference video, or the ZIP from video.analyze.color-look-blueprint") from None
    source = _color_look_profile(inp, frames)
    transform = color_look.look_transform(ref, source, strength)
    lut = os.path.join(out_dir, "matched-look.cube")
    color_look.write_cube(lut, transform, size, "Matched color look")
    ff_lut = re.sub(r"([\\':])", r"\\\1", lut.replace("\\", "/"))
    ff_lut = re.sub(r"([\\'\[\],;])", r"\\\1", ff_lut)
    out = os.path.join(out_dir, "matched-look.mp4")
    info = _probe(inp, exclude_cover_art=True)
    args = ["-i", inp, "-vf", _sdr(info) + f"lut3d=file={ff_lut}:interp=tetrahedral", "-map", "0:V:0"]
    if info["has_audio"]:
        args += ["-map", "0:a?", "-c:a", "copy"]
    args += ["-c:v", "libx264", "-preset", "fast", "-crf", "18", "-pix_fmt", "yuv420p",
             "-movflags", "+faststart", "-map_metadata", "-1", out]
    _run(args)
    return {"video": _video_out(out, "mp4")}


def _check_hls(stage, count):
    """Short clips can produce a master with no renditions even when encoding succeeds."""
    fix = "Try a longer video or use DASH"
    with open(os.path.join(stage, "master.m3u8"), encoding="utf-8") as stream:
        playlists = re.findall(r"^#EXT-X-STREAM-INF:.*\n([^\n]+)", stream.read(), re.MULTILINE)
    if sorted(playlists) != sorted(f"v{i}/index.m3u8" for i in range(count)):
        raise Stop("video.package-failed", "The HLS master is missing a rendition", fix)
    # Read through the master so broken playlist and segment links also fail.
    maps = [arg for i in range(count) for arg in ("-map", f"0:v:{i}")]
    try:
        _run(["-xerror", "-abort_on", "empty_output_stream", "-f", "hls", "-i", "master.m3u8",
              *maps, "-frames:v", "1", "-f", "null", "-"], cwd=stage)
    except RuntimeError:
        raise Stop("video.package-failed", "An HLS rendition has no playable segment", fix) from None


def video_encode_package_stream(inp, s, out_dir):
    fmt = s.get("format", "hls")
    segment = s.get("segment_duration", 4)
    audio_bitrate = s.get("audio_bitrate", 96)
    try:
        ladder = streams.read_ladder(s.get("ladder"))
    except ValueError as exc:
        raise Stop("video.package-ladder", str(exc),
                   "Give a list of heights, such as [720, 480], or objects with height") from None

    if not os.path.isfile(inp):
        raise Stop("video.missing-picture", "No such file", "Choose a video")
    info = _probe(inp, exclude_cover_art=True)
    if not info["has_video"] or not info["width"] or not info["height"]:
        raise Stop("video.missing-picture", "No picture found in the input", "Choose a video")
    if min(info["width"], info["height"]) < 2:
        raise Stop("video.picture-too-small", "The picture is too small to package", "Use a larger video")

    width = streams.even(_shown_width(info))
    height = streams.even(info["height"])
    renditions = streams.plan_renditions(ladder, height, width, audio_bitrate)
    keep_audio = bool(info["has_audio"])
    if keep_audio and info["sample_rate"] and info["sample_rate"] < 32000:
        for item in renditions:
            item["audio_bitrate"] = min(item["audio_bitrate"], 64)

    stage = tempfile.mkdtemp(dir=out_dir)
    try:
        n = len(renditions)
        splits = "".join(f"[s{i}]" for i in range(n))
        graph = [f"[0:V:0]{_sdr(info)}split={n}{splits}"]       # H.264 streams cannot show HDR
        # DASH representations in one adaptation set must have exactly the same display shape.
        # A rounded raster width can require slightly non-square pixels to keep that shape.
        aspect = f"setdar={width}/{height}:max=2147483647" if fmt == "dash" else "setsar=1"
        for i, item in enumerate(renditions):
            graph.append(f"[s{i}]scale={item['width']}:{item['height']}:flags=bicubic,{aspect},format=yuv420p[v{i}]")
        args = ["-i", os.path.abspath(inp), "-filter_complex", ";".join(graph)]
        for i in range(n):
            args += ["-map", f"[v{i}]"]
        if keep_audio:
            for _ in range(n):
                args += ["-map", "0:a:0"]
        args += ["-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p",
                 "-force_key_frames", f"expr:gte(t,n_forced*{segment:.3f})",
                 "-sc_threshold", "0"]
        for i, item in enumerate(renditions):
            kbps = item["video_bitrate"]
            args += [f"-b:v:{i}", f"{kbps}k", f"-maxrate:v:{i}", f"{kbps}k", f"-bufsize:v:{i}", f"{kbps * 2}k"]
        if keep_audio:
            args += ["-c:a", "aac"]
            for i, item in enumerate(renditions):
                args += [f"-b:a:{i}", f"{item['audio_bitrate']}k"]
        else:
            args += ["-an"]

        if fmt == "hls":
            for i in range(n):
                os.makedirs(os.path.join(stage, f"v{i}"), exist_ok=True)
            stream_map = " ".join((f"v:{i},a:{i}" if keep_audio else f"v:{i}") for i in range(n))
            args += ["-f", "hls", "-hls_time", f"{segment:.3f}", "-hls_playlist_type", "vod",
                     "-hls_flags", "independent_segments",
                     "-hls_segment_filename", "v%v/seg_%03d.ts",
                     "-master_pl_name", "master.m3u8", "-var_stream_map", stream_map,
                     "v%v/index.m3u8"]
        else:
            sets = "id=0,streams=v id=1,streams=a" if keep_audio else "id=0,streams=v"
            args += ["-f", "dash", "-seg_duration", f"{segment:.3f}",
                     "-adaptation_sets", sets, "manifest.mpd"]
        _run(args, cwd=stage, even_frame=False)

        playlist = "master.m3u8" if fmt == "hls" else "manifest.mpd"
        if not os.path.isfile(os.path.join(stage, playlist)):
            raise Stop("video.package-failed", f"{playlist} was not written", "Try another format or a longer video")
        if fmt == "hls":
            _check_hls(stage, n)
        summary = {
            "format": fmt,
            "segment_duration": segment,
            "renditions": [{"width": r["width"], "height": r["height"],
                            "video_bitrate": r["video_bitrate"],
                            "audio_bitrate": r["audio_bitrate"] if keep_audio else 0} for r in renditions],
            "has_audio": keep_audio,
        }
        out = os.path.join(out_dir, "package-stream.zip")
        files = streams.pack_tree(stage, out, summary)
    finally:
        shutil.rmtree(stage, ignore_errors=True)
    return {"archive": {"path": out, "format": "zip",
                        "props": {"format": "zip", "count": len(files), "bytes": os.path.getsize(out)}}}



def _sprite_frame_clock(source):
    """Get one timestamp per decoded frame on the picture clock, without keeping decoded images."""
    result = subprocess.run(
        [FFMPEG, "-hide_banner", "-loglevel", "error", "-nostdin", *source, "-map", "0:V:0",
         "-vf", "settb=AVTB,setpts=PTS-STARTPTS,scale=1:1,format=gray", "-fps_mode", "passthrough",
         "-enc_time_base", "filter", "-c:v", "rawvideo", "-threads:v", "1", "-f", "framecrc", "-"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    return [
        (int(pts) / 1_000_000, int(duration) / 1_000_000)
        for pts, duration in re.findall(r"^0,[^,]+,\s*(-?\d+),\s*(\d+),", result.stdout, re.MULTILINE)
    ] if result.returncode == 0 else []


def video_frames_to_sprite_sheet(inp, s, out_dir):
    frames = s.get("frames", 12)
    columns = s.get("columns", 0)
    tile_width = s.get("tile_width", 160)
    padding = s.get("padding", 0)
    max_rows = s.get("max_rows", 8)

    if not os.path.isfile(inp):
        raise Stop("video.missing-picture", "No such file", "Choose a video")
    info = _probe(inp, exclude_cover_art=True)
    if not info["has_video"] or not info["width"] or not info["height"]:
        raise Stop("video.missing-picture", "No picture found in the input", "Choose a video")

    source_width = max(1, int(round(_shown_width(info))))
    source_height = max(1, int(info["height"]))
    source = _picture(inp, info)
    timing = _sprite_frame_clock(source)
    if not timing:
        raise Stop("video.sprite-empty", "No frames could be sampled from the video", "Try another video")
    duration = max(pts + length for pts, length in timing)
    timestamps = [pts for pts, _ in timing]
    indices = sprites.sample_indices(timestamps, duration, min(frames, len(timestamps)))
    times = [timestamps[index] for index in indices]
    frames = len(indices)

    tile_h = sprites.tile_height(source_width, source_height, tile_width)
    cols = sprites.choose_columns(columns, frames)
    sheets = sprites.plan_sheets(frames, cols, max_rows)

    stage = tempfile.mkdtemp(dir=out_dir)
    try:
        pattern = _numbered(stage, "frame_%03d.png")
        select = "+".join(f"eq(n,{index})" for index in indices)
        vf = (
            f"select='{select}',{_square(info)}{_sdr(info)}"
            f"scale={tile_width}:{tile_h}:flags=lanczos,setsar=1,format=rgba"
        )
        _run([*source, "-map", "0:V:0", "-vf", vf, "-fps_mode", "passthrough", "-frames:v", str(frames), pattern],
             even_frame=False)
        extracted = sorted(
            name for name in os.listdir(stage) if name.startswith("frame_") and name.endswith(".png")
        )
        if len(extracted) != frames:
            raise Stop("video.sprite-empty", "The selected frames could not all be decoded", "Try another video")

        for sheet in sheets:
            sheet_dir = os.path.join(stage, f"sheet_{sheet['index']:03d}")
            os.makedirs(sheet_dir, exist_ok=True)
            for local in range(sheet["count"]):
                src = os.path.join(stage, extracted[sheet["start"] + local])
                dst = os.path.join(sheet_dir, f"tile_{local + 1:03d}.png")
                shutil.copyfile(src, dst)
            out_png = os.path.join(stage, sheet["name"])
            tile = (
                f"tile={sheet['columns']}x{sheet['rows']}:"
                f"padding={padding}:margin={padding}:color=black@0"
            )
            _run([
                "-framerate", "1",
                "-i", _numbered(sheet_dir, "tile_%03d.png"),
                "-vf", f"format=rgba,{tile}",
                "-frames:v", "1",
                out_png,
            ], even_frame=False)
            if not os.path.isfile(out_png):
                raise Stop("video.sprite-failed", "The sprite sheet was not written", "Try fewer frames or a smaller tile")
            props = _png_props(out_png)
            sheet["width"] = props["width"]
            sheet["height"] = props["height"]

        atlas = sprites.build_atlas(
            sheets, times, tile_width, tile_h, padding, source_width, source_height, duration
        )
        archive = os.path.join(out_dir, "sprite-sheet.zip")
        names = sprites.write_zip(stage, archive, atlas)
    finally:
        shutil.rmtree(stage, ignore_errors=True)
    return {"archive": {"path": archive, "format": "zip",
                        "props": {"format": "zip", "count": len(names), "bytes": os.path.getsize(archive)}}}


def video_timeline_speed_ramp(inp, s, out_dir):
    preset = s.get("preset", "impact")
    easing = s.get("easing")
    strength = s.get("strength", 0.5)
    focus = s.get("focus", 0.5)
    fps = s.get("fps")
    preserve_audio = s.get("preserve_audio", True)

    if not os.path.isfile(inp):
        raise Stop("video.missing-picture", "No such file", "Choose a video")
    info = _probe(inp, exclude_cover_art=True)
    if not info["has_video"] or not info["width"] or not info["height"]:
        raise Stop("video.missing-picture", "No picture found in the input", "Choose a video")

    still = info["video_codec"] in ("png", "mjpeg", "webp", "bmp", "tiff", "gif") and info["duration"] < 0.1
    if still:
        raise Stop("video.not-a-video", "A still picture has no timeline to ramp", "Choose a video")
    timing = _edit_video_info(inp)
    duration = timing["duration"]
    if duration < 0.1:
        raise Stop("video.too-short", "The video must be at least 0.1 seconds long",
                   "Use a longer video")

    given = s.get("keyframes", [])
    keyframes = None
    if preset == "custom":
        try:
            keyframes = ramps.read_keyframes(given, duration)
        except ValueError as exc:
            raise Stop("video.speed-ramp-keyframes", str(exc),
                       "Give 2 to 32 points with increasing t inside the clip, such as "
                       "[{\"t\":0,\"speed\":1},{\"t\":1,\"speed\":0.25}]") from None
    elif given not in ([], "", None):
        raise Stop("video.speed-ramp-keyframes", "keyframes are only used with preset custom",
                   "Set preset to custom, or remove keyframes")

    points, chosen = ramps.curve(preset, strength, focus, duration, easing, keyframes)
    count = min(48, max(16, int(round(duration * 12))))
    pieces = ramps.segments(points, chosen, duration, count)
    if not pieces:
        raise Stop("video.too-short", "The video must be at least 0.1 seconds long", "Use a longer video")

    if fps is None:
        rate = info["fps"] if info["fps"] and info["fps"] > 0 else 30.0
        rate = min(120.0, max(1.0, rate))
    else:
        rate = fps

    # Piecewise map from source time T to output time. Commas are escaped for the filter graph.
    out_len = 0.0
    mapped = []
    for a, b, speed, olen in pieces:
        mapped.append((a, b, out_len, speed))
        out_len += olen
    expr = f"{out_len:.6f}"
    for a, b, ostart, speed in reversed(mapped):
        expr = f"if(lt(T\\,{b:.6f})\\,{ostart:.6f}+(T-{a:.6f})/{speed:.6f}\\,{expr})"

    keep_audio = preserve_audio and info["has_audio"]
    parts = [f"[0:V:0]setpts=PTS-STARTPTS,setpts=({expr})/TB,fps={rate:.6f}:eof_action=pass,format=yuv420p[vout]"]
    if keep_audio:
        # Give each tempo filter enough source on both sides to fill its processing windows.
        # Keep only the intended interval after retiming, so filter delay cannot shrink the joins.
        context = min(0.16, duration)
        audio_pieces = ramps.join_constant_pieces(pieces)
        n = len(audio_pieces)
        align = _edit_audio_clock(timing, info["sample_rate"])
        split = "".join(f"[as{i}]" for i in range(n))
        # Reflect a little of the track past its end for the last tempo window.
        # A silent tail stays silent. The extra material is only filter context.
        parts.append(f"[0:a:0]{align},apad=whole_dur={duration:.6f},atrim=duration={duration:.6f},asplit[body][tail]")
        parts.append(f"[tail]atrim=start={duration - context:.6f},areverse,asetpts=N/SR/TB[reflected]")
        parts.append(f"[body][reflected]concat=n=2:v=0:a=1,asplit={n}{split}")
        labels = []
        for i, (a, b, speed, length) in enumerate(audio_pieces):
            start = max(0.0, a - context)
            offset = (a - start) / speed
            parts.append(
                f"[as{i}]atrim=start={start:.6f}:end={b + context:.6f},asetpts=PTS-STARTPTS,"
                f"{_atempo_chain(speed)},apad,atrim=start={offset:.6f},atrim=duration={length:.6f},"
                f"asetpts=N/SR/TB[a{i}]"
            )
            labels.append(f"[a{i}]")
        parts.append(f"{''.join(labels)}concat=n={n}:v=0:a=1[aout]")

    out = os.path.join(out_dir, "speed-ramp.mp4")
    args = ["-copyts", "-start_at_zero", "-i", inp, "-filter_complex", ";".join(parts), "-map", "[vout]"]
    if keep_audio:
        args += ["-map", "[aout]"]
    else:
        args += ["-an"]
    args += _video_encode_args() + ["-ar", str(info["sample_rate"] or 44100), out] if keep_audio else _video_encode_args() + [out]
    if keep_audio and info["sample_rate"] and info["sample_rate"] < 32000:
        args = [a if a != "128k" else "48k" for a in args]
    _run(args)
    return {"video": _video_out(out, "mp4")}



def _flag(value, default):
    if value is None:
        return default
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return bool(value)


def video_analyze_find_clips(inp, s, out_dir):
    info = _probe(inp)
    if not info["has_video"]:
        raise Stop("video.no-picture", "this file has no picture", "choose a video with a soundtrack")
    if not info["has_audio"]:
        raise Stop("video.clip-no-audio", "this video has no audio stream, so its speech and pauses cannot be found",
                   "choose a video with a soundtrack, such as a podcast, interview or stream")
    duration = float(info["duration"] or 0.0)
    clips, summary = clipping.find_clips(FFMPEG, inp, duration, s)
    if clips is None:
        raise Stop("video.clip-silent", "the whole soundtrack is silent, so there is no speech to clip",
                   "choose a video where someone is speaking, or lower silence_threshold_db")
    report = {
        "version": 1,
        "kind": "clips",
        "source_duration": round(duration, 3),
        "speech": {
            "speech_seconds": summary["speech_seconds"],
            "speech_ratio": summary["speech_ratio"],
        },
        "silence": {
            "pause_count": summary["pause_count"],
            "silence_seconds": summary["silence_seconds"],
            "silence_ratio": summary["silence_ratio"],
            "pauses": summary["pauses"],
        },
        "clips": clips,
    }
    path = os.path.join(out_dir, "clips.json")
    with open(path, "w", encoding="utf-8") as stream:
        json.dump(report, stream, indent=2)
    return {"clips": {"path": path, "format": "json", "props": {"count": len(clips),
                                                                  "source_duration": round(duration, 3)}}}


def video_timeline_auto_clip(inp, s, out_dir):
    info = _probe(inp)
    if not info["has_video"]:
        raise Stop("video.no-picture", "this file has no picture", "choose a video to edit")
    duration = float(info["duration"] or 0.0)
    start = float(s.get("start", 0.0) or 0.0)
    end_setting = float(s.get("end", 0.0) or 0.0)
    end = duration if end_setting <= 0 else min(end_setting, duration)
    if start < 0 or (end_setting > 0 and start >= end_setting) or start >= end:
        raise Stop("video.invalid-range", "start must be earlier than end, and inside the video",
                   "set start before end, or leave end at 0 to keep through the end")
    remove_silence = _flag(s.get("remove_silence"), True)
    punch_in = _flag(s.get("punch_in"), True)
    normalize = _flag(s.get("normalize_audio"), True)
    aspect = str(s.get("aspect_ratio", "keep"))
    if not info["has_audio"] and remove_silence:
        raise Stop("video.clip-no-audio", "this video has no audio stream, so pauses cannot be found and removed",
                   "choose a video with a soundtrack, or set remove_silence to false")
    window = end - start
    segments = [(0.0, window)]
    removed = 0.0
    if info["has_audio"]:
        levels, peak_db = clipping.envelope(FFMPEG, inp, start, window)
        threshold = float(s.get("silence_threshold_db", -35.0))
        if peak_db < threshold or not levels or max(levels) < threshold:
            raise Stop("video.clip-silent", "the soundtrack of this window is silent, so there is no speech to edit",
                       "choose a window where someone is speaking, or lower silence_threshold_db")
        if remove_silence:
            segments, _pauses, removed = clipping.kept_segments(
                levels, threshold, float(s.get("min_silence", 0.5)), float(s.get("padding", 0.12)), window)
            if not segments:
                raise Stop("video.clip-silent", "removing pauses would leave nothing, because this window is silent",
                           "choose a window where someone is speaking")
    width, height = _shown_width(info), info["height"]
    filters = []
    for index, (seg_start, seg_end) in enumerate(segments):
        a, b = start + seg_start, start + seg_end
        zoom = clipping.PUNCH_ZOOM if punch_in and index % 2 == 1 else 1.0
        picture = f"[0:v]trim=start={a:.4f}:end={b:.4f},{_square(info)}setpts=PTS-STARTPTS"
        if zoom > 1.0:
            picture += (f",scale=trunc(iw*{zoom}/2)*2:trunc(ih*{zoom}/2)*2:flags=lanczos,"
                        f"crop={width}:{height}:(iw-{width})/2:(ih-{height})/2")
        picture += ",setsar=1,format=yuv420p[v%d]" % index
        filters.append(picture)
        if info["has_audio"]:
            filters.append(f"[0:a:0]aresample=async=1:first_pts=0,atrim=start={a:.4f}:end={b:.4f},asetpts=PTS-STARTPTS[a%d]" % index)
    count = len(segments)
    if info["has_audio"]:
        joined = "".join(f"[v{i}][a{i}]" for i in range(count))
        filters.append(f"{joined}concat=n={count}:v=1:a=1[vc][ac]")
    else:
        joined = "".join(f"[v{i}]" for i in range(count))
        filters.append(f"{joined}concat=n={count}:v=1:a=0[vc]")
    shape, _ow, _oh = clipping.aspect_filter(aspect, width, height)
    filters.append(f"[vc]{shape}[vout]" if shape else "[vc]null[vout]")
    out = os.path.join(out_dir, "auto-clip.mp4")
    if info["has_audio"]:
        filters.append("[ac]anull[aout]")
    args = ["-i", inp, "-filter_complex", ";".join(filters), "-map", "[vout]"]
    if info["has_audio"]:
        args += ["-map", "[aout]"]
    staged = os.path.join(out_dir, "auto-clip-edit.mp4") if normalize and info["has_audio"] else out
    args += _video_encode_args() + [staged]
    _run(args)
    if staged != out:
        measured = clipping.loudness_measure(FFMPEG, staged) or {}
        try:
            current = float(measured.get("input_i"))
        except (TypeError, ValueError):
            current = None
        if current is None or not math.isfinite(current) or current <= -70:
            os.replace(staged, out)
        else:
            gain = clipping.TARGET_LUFS - current
            ceiling = 10 ** (clipping.TARGET_PEAK_DB / 20)
            level = (f"volume={gain:.2f}dB,aresample=192000,"
                     f"alimiter=limit={ceiling:.4f}:level=false:attack=1:release=50,"
                     f"aresample={info['sample_rate']}")
            _run(["-i", staged, "-map", "0:v:0", "-map", "0:a:0", "-c:v", "copy", "-af", level,
                  "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", out], even_frame=False)
            os.remove(staged)
    result = _video_out(out, "mp4")
    result["props"].update({
        "segments": count,
        "removed_seconds": round(removed, 3),
        "window_start": round(start, 3),
        "window_end": round(end, 3),
        "aspect_ratio": aspect,
    })
    return {"video": result}


def _sound_video_info(path, role):
    if not os.path.isfile(path):
        raise Stop("video.sound-missing", f"The {role} file does not exist", "Choose an existing video file")
    info = _probe(path)
    if not info["has_audio"]:
        raise Stop("video.sound-no-audio", f"The {role} video has no audio stream",
                   "Choose a video that has sound, or add sound to it first")
    return info


def video_analyze_sound_blueprint(inp, s, out_dir):
    info = _sound_video_info(inp, "input")
    blueprint = sound_mix.analyze(FFMPEG, inp, info)
    path = os.path.join(out_dir, "sound-blueprint.json")
    with open(path, "w", encoding="utf-8", newline="\n") as stream:
        json.dump(blueprint, stream, indent=2, allow_nan=False)
        stream.write("\n")
    props = {
        "lufs": blueprint["loudness"]["lufs"],
        "true_peak_db": blueprint["loudness"]["true_peak_db"],
        "tone": blueprint["profile"]["tone"],
        "loudness_class": blueprint["profile"]["loudness_class"],
        "pacing": blueprint["pacing"]["style"],
    }
    return {"blueprint": {"path": path, "format": "json", "props": props}}


def _sound_reference(reference, blueprint):
    """Pick the reference profile: a saved blueprint wins when it is one, otherwise the reference video."""
    if blueprint:
        try:
            return sound_mix.read_blueprint(blueprint)
        except Exception:
            if not reference:
                raise Stop("video.sound-blueprint-invalid", "The blueprint is not a sound blueprint",
                           "Supply the JSON written by video.analyze.sound-blueprint") from None
    if not reference:
        raise Stop("video.sound-reference-missing", "No reference video or sound blueprint was given",
                   "Supply a reference video, or a sound blueprint from video.analyze.sound-blueprint")
    try:
        return sound_mix.read_blueprint(reference)
    except Exception:
        pass
    info = _sound_video_info(reference, "reference")
    return sound_mix.analyze(FFMPEG, reference, info)


def video_audio_match_mix(inp, s, out_dir, reference=None, blueprint=None):
    strength = max(0.0, min(1.0, float(s.get("strength", 0.85))))
    info = _sound_video_info(inp, "source")
    if not info["has_video"]:
        raise Stop("video.missing-picture", "No picture found in the source", "Choose a video")
    target = _sound_reference(reference, blueprint)
    source = sound_mix.analyze(FFMPEG, inp, info)
    move = sound_mix.plan(source, target, strength)
    codec = info["video_codec"]
    fmt = "webm" if codec in ("vp8", "vp9") else "mp4" if codec in ("h264", "hevc", "mpeg4", "av1") else "mov"
    out = os.path.join(out_dir, f"matched-mix.{fmt}")
    picture = ["-c:v", "copy"]
    flags = ["-movflags", "+faststart"] if fmt != "webm" else []
    audio_codec = ["-c:a", "libopus", "-b:a", "192k"] if fmt == "webm" else ["-c:a", "aac", "-b:a", "192k"]
    if strength == 0.0:
        args = ["-i", inp, "-map", "0:V:0", "-map", "0:a:0"] + picture + ["-c:a", "copy"] + flags + [out]
    else:
        # Tone shaping changes loudness too, so measure the shaped sound before setting the final gain.
        shaped = os.path.join(out_dir, "shaped.wav")
        tone = sound_mix.eq_filters(move["eq_db"])
        _run(["-i", inp, "-map", "0:a:0"] + (["-af", ",".join(tone)] if tone else [])
             + ["-c:a", "pcm_f32le", shaped], even_frame=False)
        shaped_lufs = sound_mix.loudness(FFMPEG, shaped)["lufs"]
        move = sound_mix.plan(source, target, strength, shaped_lufs)
        chain = "aresample=async=1:first_pts=0," + sound_mix.process_filters(move, float(info["duration"] or 0.0))
        args = ["-i", inp, "-map", "0:V:0", "-map", "0:a:0", "-af", chain] + picture + audio_codec + \
            flags + [out]
    _run(args, even_frame=False)
    result = _video_out(out, fmt)
    result["props"].update({
        "strength": strength,
        "gain_db": move["gain_db"],
        "eq_db": move["eq_db"],
    })
    return {"video": result}


def video_frames_time_slice(inp, s, out_dir):
    return time_slice_mod.render_time_slice(inp, s, out_dir, FFMPEG, _probe, _sdr, _square, Stop)


HANDLERS = {
    "audio.analyze.loudness": ("audio", audio_analyze_loudness),
    "audio.analyze.mono-compatibility": ("audio", audio_analyze_mono_compatibility),
    "audio.analyze.clipping": ("audio", audio_analyze_clipping),
    "audio.analyze.silence": ("audio", audio_analyze_silence),
    "audio.analyze.spectrogram": ("audio", audio_analyze_spectrogram),
    "audio.analyze.waveform": ("audio", audio_analyze_waveform),
    "audio.edit.bleep": ("audio", audio_edit_bleep),
    "audio.edit.concat": ("audio", audio_edit_concat),
    "audio.edit.fade": ("audio", audio_edit_fade),
    "audio.edit.pitch-shift": ("audio", audio_edit_pitch_shift),
    "audio.edit.remove-silence": ("audio", audio_edit_remove_silence),
    "audio.edit.split-pauses": ("audio", audio_edit_split_pauses),
    "audio.edit.split": ("audio", audio_edit_split),
    "audio.edit.tempo": ("audio", audio_edit_tempo),
    "audio.edit.trim": ("audio", audio_edit_trim),
    "audio.effects.distort": ("audio", audio_effects_distort),
    "audio.effects.echo": ("audio", audio_effects_echo),
    "audio.effects.modulate": ("audio", audio_effects_modulate),
    "audio.effects.reverb": ("audio", audio_effects_reverb),
    "audio.format.channels": ("audio", audio_format_channels),
    "audio.format.convert": ("audio", audio_format_convert),
    "audio.format.resample": ("audio", audio_format_resample),
    "audio.master.compress": ("audio", audio_master_compress),
    "audio.master.eq": ("audio", audio_master_eq),
    "audio.master.limit": ("audio", audio_master_limit),
    "audio.master.normalize": ("audio", audio_master_normalize),
    "audio.mix.duck": ("audio", audio_mix_duck),
    "audio.mix.tracks": ("audio", audio_mix_tracks),
    "audio.mix.volume": ("audio", audio_mix_volume),
    "audio.restore.declick": ("audio", audio_restore_declick),
    "audio.restore.dehum": ("audio", audio_restore_dehum),
    "audio.restore.denoise": ("audio", audio_restore_denoise),
    "audio.synthesize.tone": ("spec", audio_synthesize_tone),
    "image.effects.before-after": ("image", image_effects_before_after),
    "image.effects.camera-move": ("image", image_effects_camera_move),
    "video.analyze.color-scopes": ("video", video_analyze_color_scopes),
    "video.analyze.detect-scenes": ("video", video_analyze_detect_scenes),
    "video.analyze.color-look-blueprint": ("video", video_analyze_color_look_blueprint),
    "video.analyze.compare-quality": ("video", video_analyze_compare_quality),
    "video.analyze.edit-blueprint": ("video", video_analyze_edit_blueprint),
    "video.analyze.find-clips": ("video", video_analyze_find_clips),
    "video.analyze.review-flags": ("video", video_analyze_review_flags),
    "video.analyze.shot-overlap": ("video", video_analyze_shot_overlap),
    "video.analyze.sound-blueprint": ("video", video_analyze_sound_blueprint),
    "video.analyze.social-ready": ("video", video_analyze_social_ready),
    "video.audio.extract": ("video", video_audio_extract),
    "video.audio.mix-in": ("video", video_audio_mix_in),
    "video.audio.mute": ("video", video_audio_mute),
    "video.audio.replace": ("video", video_audio_replace),
    "video.audio.match-mix": ("video", video_audio_match_mix),
    "video.color.adjust": ("video", video_color_adjust),
    "video.color.match-look": ("video", video_color_match_look),
    "video.color.spotlight": ("video", video_color_spotlight),
    "video.color.apply-lut": ("video", video_color_apply_lut),
    "video.composite.overlay": ("video", video_composite_overlay),
    "video.composite.green-screen": ("video", video_composite_green_screen),
    "video.composite.before-after": ("video", video_composite_before_after),
    "video.composite.stack": ("video", video_composite_stack),
    "video.composite.titles": ("video", video_composite_titles),
    "video.composite.text-overlay": ("video", video_composite_text_overlay),
    "video.effects.camera-move": ("video", video_effects_camera_move),
    "video.effects.fade": ("video", video_effects_fade),
    "video.effects.frame-screen": ("video", video_effects_frame_screen),
    "video.effects.hide-areas": ("video", video_effects_hide_areas),
    "video.encode.change-frame-rate": ("video", video_encode_change_fps),
    "video.encode.package-stream": ("video", video_encode_package_stream),
    "video.encode.compress": ("video", video_encode_compress),
    "video.encode.fit-size": ("video", video_encode_fit_size),
    "video.format.convert": ("video", video_format_convert),
    "video.format.to-animation": ("video", video_format_to_animation),
    "video.restore.clean-up": ("video", video_restore_clean_up),
    "video.frames.assemble": ("frames", video_frames_assemble),
    "video.frames.contact-sheet": ("video", video_frames_contact_sheet),
    "video.frames.extract": ("video", video_frames_extract),
    "video.frames.thumbnail": ("video", video_frames_thumbnail),
    "video.frames.to-sprite-sheet": ("video", video_frames_to_sprite_sheet),
    "video.frames.time-slice": ("video", video_frames_time_slice),
    "video.generate.animatic": ("shots", video_generate_animatic),
    "video.generate.audiogram": ("audio", video_generate_audiogram),
    "video.generate.chart-race": ("table", video_generate_chart_race),
    "video.stabilize.deshake": ("video", video_stabilize_deshake),
    "video.subtitle.add-track": ("video", video_subtitle_add_track),
    "video.subtitle.burn-in": ("video", video_subtitle_burn_in),
    "video.subtitle.convert": ("subtitle", video_subtitle_convert),
    "video.subtitle.make-readable": ("subtitle", video_subtitle_make_readable),
    "video.subtitle.sync": ("subtitle", video_subtitle_sync),
    "video.timeline.apply-edit-blueprint": ("video", video_timeline_apply_edit_blueprint),
    "video.timeline.auto-clip": ("video", video_timeline_auto_clip),
    "video.timeline.change-speed": ("video", video_timeline_change_speed),
    "video.timeline.chapters": ("video", video_timeline_chapters),
    "video.timeline.speed-ramp": ("video", video_timeline_speed_ramp),
    "video.timeline.concat": ("video", video_timeline_concat),
    "video.timeline.loop": ("video", video_timeline_loop),
    "video.timeline.reverse": ("video", video_timeline_reverse),
    "video.timeline.replace-range": ("video", video_timeline_replace_range),
    "video.timeline.slideshow": ("image", video_timeline_slideshow),
    "video.timeline.slow-motion": ("video", video_timeline_slow_motion),
    "video.timeline.cut-out": ("video", video_timeline_cut_out),
    "video.timeline.freeze-frame": ("video", video_timeline_freeze_frame),
    "video.timeline.split-scenes": ("video", video_timeline_split_scenes),
    "video.timeline.split": ("video", video_timeline_split),
    "video.timeline.trim": ("video", video_timeline_trim),
    "video.transform.crop": ("video", video_transform_crop),
    "image.convert.cubemap": ("image", image_convert_cubemap),
    "video.transform.flatten-360": ("video", video_transform_flatten_360),
    "video.transform.reframe": ("video", video_transform_reframe),
    "video.transform.rotate": ("video", video_transform_rotate),
    "video.transform.scale": ("video", video_transform_scale),
    "video.transition.crossfade": ("video", video_transition_crossfade),
}


def invoke(params):
    capability = params["capability"].split("@")[0]
    if capability not in HANDLERS:
        raise LookupError(capability)
    port, fn = HANDLERS[capability]
    inputs = {name: ref["path"] for name, ref in params["inputs"].items()}
    source = inputs.pop(port)
    outputs = fn(source, params.get("settings") or {}, params["output_dir"], **inputs)
    if port == "video":
        _name_lost_tracks(source, outputs)
    return {"outputs": outputs}


def describe(_params):
    return {"provider": PROVIDER, "upstream_version": _ffmpeg_version(),
            "bindings": [f"{name}@1" for name in HANDLERS]}


# ---------------------------------------------------------------- protocol loop

METHODS = {"describe": describe, "invoke": invoke}


def _error(request_id, code, message, fix):
    return {"jsonrpc": "2.0", "id": request_id,
            "error": {"code": -32000, "message": message,
                      "data": {"code": code, "message": message, "fix": fix}}}


def main():
    for line in sys.stdin:
        if not line.strip():
            continue
        request = json.loads(line)
        request_id = request.get("id")
        method = METHODS.get(request.get("method"))
        try:
            if method is None:
                response = _error(request_id, "protocol.unknown-method",
                                  f"unknown method {request.get('method')!r}", "use describe or invoke")
            else:
                response = {"jsonrpc": "2.0", "id": request_id, "result": method(request.get("params") or {})}
        except LookupError as exc:
            response = _error(request_id, "provider.unsupported",
                              f"ffmpeg does not implement {exc}", "check the bindings in machine.yaml")
        except (Stop, animatic.Stop) as exc:
            response = _error(request_id, exc.code, str(exc), exc.fix)
        except Exception as exc:
            response = _error(request_id, "provider.failed", f"{type(exc).__name__}: {exc}",
                              "check that the input file is valid media and settings are in range")
        sys.stdout.write(json.dumps(response) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
