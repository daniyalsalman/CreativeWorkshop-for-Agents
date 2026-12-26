"""FFmpeg provider: speaks provider-protocol@1 (JSON-RPC 2.0, one JSON object per line on stdio).

Calls the bundled FFmpeg binary strictly as a separate subprocess (process boundary for LGPL/GPL).
Knows only FFmpeg and the protocol; knows nothing about the rest of CreativeWorkshop.
"""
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

import imageio_ffmpeg
from fontTools.ttLib import TTFont

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))      # tools run isolated: name our own folder
import areas as hiding  # noqa: E402
import camera  # noqa: E402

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


def _run(args, cwd=None):
    if "libx264" in args:
        args = _even_frame(args)
    cmd = [FFMPEG, "-hide_banner", "-y", "-nostdin"] + args
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=cwd)
    if proc.returncode != 0:
        tail = "\n".join((proc.stderr or proc.stdout).strip().splitlines()[-8:])
        raise RuntimeError(f"ffmpeg failed (exit {proc.returncode}): {tail}")
    return proc.stderr


def _measure(path):
    """Seconds of media in a file whose header has no duration: read every packet, decode none."""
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


def _probe(path, *, exclude_cover_art=False):
    """Extract duration, resolution, sample rate, and stream presence via `ffmpeg -i`."""
    proc = subprocess.run([FFMPEG, "-hide_banner", "-i", path], capture_output=True, text=True,
                          encoding="utf-8", errors="replace")
    text = proc.stderr or ""
    if exclude_cover_art:
        text = "\n".join(line for line in text.splitlines() if "(attached pic)" not in line)
    info = {"duration": 0.0, "width": 0, "height": 0, "sample_rate": 44100, "has_video": False, "has_audio": False,
            "fps": 0.0, "tick_rate": 0.0, "video_codec": None, "pixels": None, "audio_codec": None, "channels": 0, "hdr": False,
            "alpha": False}
    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", text)
    if m:
        info["duration"] = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    elif "Duration: N/A" in text:  # browser and live recordings never go back to write it
        info["duration"] = _measure(path)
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
        info["hdr"] = bool(re.search(r"arib-std-b67|smpte2084", line))
        info["alpha"] = bool(re.search(r"alpha_mode\s*:\s*1", text[vm.start():]))
        turned = re.search(r"rotation of (-?[\d.]+)", text[vm.start():])
        if turned and round(abs(float(turned.group(1)))) % 180 == 90:     # a phone held upright
            info["width"], info["height"] = info["height"], info["width"]
    am = re.search(r"Stream #\d+:\d+[^:]*: Audio:.*?,\s*(\d+)\s*Hz", text)
    if am:
        info["has_audio"] = True
        info["sample_rate"] = int(am.group(1))
        line = text[am.start():].split("\n", 1)[0]
        info["audio_codec"] = re.search(r"Audio:\s*(\w+)", line).group(1)
        layout = re.search(r"Hz,\s*([^,]+)", line)
        layout = layout.group(1).strip() if layout else "stereo"
        info["channels"], info["channel_layout"] = _channel_layout(layout)
    return info


def _sdr(info):
    """The filter that brings an HDR picture to ordinary colours, or nothing for any other picture."""
    return HDR_TO_SDR if info["hdr"] else ""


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


def _audio_out(path, fmt="wav"):
    info = _probe(path)
    return {"path": path, "format": fmt, "props": {"duration": round(info["duration"], 3),
                                                   "sample_rate": info["sample_rate"], "format": fmt}}


def _common_sound(infos):
    """Bring every clip to the fullest layout and rate among them. Left alone, FFmpeg follows the first
    clip, so one mono voice note turns all the music after it mono and dull."""
    heard = [info for info in infos if info["has_audio"]] or infos
    if any(info["has_audio"] and not info.get("channel_layout") for info in heard):
        raise ValueError("unknown channel layout. Set the input speaker layout before combining these clips")
    layout = max(heard, key=lambda info: info["channels"]).get("channel_layout", "mono")
    rate = max(info["sample_rate"] for info in heard)
    return rate, f"aresample={rate},aformat=channel_layouts={layout}"


def _video_out(path, fmt="mp4"):
    info = _probe(path)
    return {"path": path, "format": fmt, "props": {"width": info["width"], "height": info["height"],
                                                   "duration": round(info["duration"], 3),
                                                   "has_audio": info["has_audio"], "format": fmt}}


def _audio_filter(inp, af, out_dir, name="audio"):
    out = os.path.join(out_dir, f"{name}.wav")
    _run(["-i", inp, "-vn", "-af", af, "-c:a", "pcm_s16le", out])
    return _audio_out(out, "wav")


def _video_encode_args(fmt="mp4", crf=23, preset="fast"):
    if fmt == "webm":
        return ["-c:v", "libvpx-vp9", "-crf", str(crf), "-b:v", "0", "-cpu-used", "5", "-c:a", "libopus"]
    extra = ["-movflags", "+faststart"] if fmt in ("mp4", "mov") else []
    return ["-c:v", "libx264", "-preset", preset, "-crf", str(crf), "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "128k"] + extra


# ---------------------------------------------------------------- audio handlers

def _measured(value):
    """FFmpeg reports levels as text, and silence as -inf, which JSON cannot hold."""
    number = float(value) if value is not None else math.inf
    return number if math.isfinite(number) else None


def audio_analyze_loudness(inp, s, out_dir):
    stderr = _run(["-i", inp, "-af", "loudnorm=I=-16:TP=-1.5:LRA=11:print_format=json", "-f", "null", "-"])
    match = re.search(r"\{[^{}]*\"input_i\"[^{}]*\}", stderr, re.DOTALL)
    parsed = json.loads(match.group(0)) if match else {}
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
    color = str(s.get("color", "#7C5CFF")).strip().lstrip("#")
    if not re.fullmatch(r"[0-9a-fA-F]{6}", color):
        color = "7C5CFF"
    out = os.path.join(out_dir, "waveform.png")
    _run(["-i", inp, "-lavfi", f"showwavespic=s={w}x{h}:colors=0x{color}", "-frames:v", "1", out])
    return {"image": {"path": out, "format": "png", "props": _png_props(out)}}


def audio_edit_fade(inp, s, out_dir):
    fi, fo = float(s.get("fade_in", 0.25)), float(s.get("fade_out", 0.25))
    curve = s.get("curve", "tri")
    dur = _probe(inp)["duration"]
    filters = []
    if fi > 0:
        filters.append(f"afade=t=in:st=0:d={fi}:curve={curve}")
    if fo > 0:
        st = max(0.0, dur - fo)
        filters.append(f"afade=t=out:st={st:.4f}:d={fo}:curve={curve}")
    af = ",".join(filters) if filters else "anull"
    return {"audio": _audio_filter(inp, af, out_dir)}


def audio_edit_pitch_shift(inp, s, out_dir):
    semi = float(s.get("semitones", 2))
    sr = _probe(inp)["sample_rate"] or 44100
    ratio = 2.0 ** (semi / 12.0)
    af = f"asetrate={sr * ratio:.2f},aresample={sr},{_atempo_chain(1.0 / ratio)}"
    return {"audio": _audio_filter(inp, af, out_dir)}


def audio_edit_remove_silence(inp, s, out_dir):
    thr = float(s.get("threshold_db", -45))
    dur = float(s.get("min_duration", 0.3))
    af = f"silenceremove=start_periods=1:start_threshold={thr}dB:stop_periods=-1:stop_duration={dur}:stop_threshold={thr}dB"
    return {"audio": _audio_filter(inp, af, out_dir)}


def audio_edit_tempo(inp, s, out_dir):
    return {"audio": _audio_filter(inp, _atempo_chain(float(s.get("factor", 1.25))), out_dir)}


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
    args += ["-c:a", "pcm_s16le", out]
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


def audio_effects_echo(inp, s, out_dir):
    delay = int(s.get("delay_ms", 250))
    decay = float(s.get("decay", 0.4))
    af = f"aecho=0.8:0.88:{delay}:{decay}"
    return {"audio": _audio_filter(inp, af, out_dir)}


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
    return {"audio": _audio_filter(inp, table[eff], out_dir)}


def audio_effects_reverb(inp, s, out_dir):
    room = s.get("room", "medium")
    wet = float(s.get("wet", 0.35))
    delays = {"small": "35|55|75", "medium": "60|105|160|220", "hall": "95|160|245|340"}[room]
    decays = {"small": f"{wet:.2f}|{wet * 0.7:.2f}|{wet * 0.45:.2f}",
              "medium": f"{wet:.2f}|{wet * 0.75:.2f}|{wet * 0.5:.2f}|{wet * 0.3:.2f}",
              "hall": f"{wet:.2f}|{wet * 0.8:.2f}|{wet * 0.6:.2f}|{wet * 0.4:.2f}"}[room]
    return {"audio": _audio_filter(inp, f"aecho=0.8:0.9:{delays}:{decays}", out_dir)}


def audio_format_channels(inp, s, out_dir):
    ch = int(s.get("channels", 1))
    out = os.path.join(out_dir, "audio.wav")
    _run(["-i", inp, "-vn", "-ac", str(ch), "-c:a", "pcm_s16le", out])
    return {"audio": _audio_out(out, "wav")}


AUDIO_CODECS = {
    "wav": ("pcm_s16le", False),
    "flac": ("flac", False),
    "mp3": ("libmp3lame", True),
    "ogg": ("libvorbis", True),
    "opus": ("libopus", True),
    "m4a": ("aac", True),
}


def _encode_lossy(args, codec, bitrate, out):
    try:
        _run(args + ["-b:a", bitrate, out])
    except RuntimeError:
        # These refuse bitrates that are too high for the sample rate or channel count: step down.
        if codec not in ("libvorbis", "libopus") or not bitrate.endswith("k") or float(bitrate[:-1]) <= 32:
            raise
        _encode_lossy(args, codec, f"{int(float(bitrate[:-1]) * 0.75)}k", out)


def audio_format_convert(inp, s, out_dir):
    fmt = s.get("format", "mp3")
    bitrate = str(s.get("bitrate", "192k"))
    codec, lossy = AUDIO_CODECS[fmt]
    out = os.path.join(out_dir, f"audio.{fmt}")
    args = ["-i", inp, "-vn", "-c:a", codec]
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
    return {"audio": _audio_filter(inp, f"alimiter=limit={ceiling:.5f}:level=disabled", out_dir)}


def audio_master_normalize(inp, s, out_dir):
    target = float(s.get("target_lufs", -16.0))
    tp = float(s.get("true_peak_db", -1.5))
    lra = float(s.get("lra", 11.0))
    # loudnorm resamples to 192 kHz internally, so put the input rate back.
    af = f"loudnorm=I={target}:TP={tp}:LRA={lra},aresample={_probe(inp)['sample_rate']}"
    return {"audio": _audio_filter(inp, af, out_dir)}


def audio_mix_volume(inp, s, out_dir):
    gain = float(s.get("gain_db", 3.0))
    pan = float(s.get("pan", 0.0))
    parts = [f"volume={gain}dB"]
    if pan != 0.0:
        parts.append(f"stereotools=balance_out={pan:.3f}")
    return {"audio": _audio_filter(inp, ",".join(parts), out_dir)}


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
    return {"audio": _audio_filter(inp, f"afftdn=nr={nr}:nf={nf}", out_dir)}


def audio_synthesize_tone(spec_path, s, out_dir):
    with open(spec_path, encoding="utf-8-sig") as f:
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

def video_analyze_detect_scenes(inp, s, out_dir):
    threshold = float(s.get("threshold", 10))
    filters = (f"scale=320:180,format=yuv420p,settb=AVTB,scdet=threshold={threshold},"
               "metadata=add:key=lavfi.scd.time:value=start:enable='not(n)',"
               r"metadata=print:key=lavfi.scd.time:file='pipe\:2'")
    stderr = _run(["-loglevel", "error", "-xerror", "-abort_on", "empty_output",
                   "-reinit_filter", "0", "-i", inp, "-map", "0:V:0", "-vf", filters, "-f", "null", "-"])
    frames = re.findall(r"pts:(-?\d+).*\nlavfi\.scd\.time=(\S+)", stderr)
    if not frames or frames[0][1] != "start":
        raise RuntimeError("Missing timestamp for the first video frame")
    start_us = int(frames[0][0])
    cuts = [(int(pts) - start_us) / 1_000_000 for pts, tag in frames if tag != "start"]
    path = os.path.join(out_dir, "cuts.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"count": len(cuts), "cuts_seconds": cuts}, f, indent=2)
    return {"cuts": {"path": path, "format": "json", "props": {"count": len(cuts)}}}


def video_audio_extract(inp, s, out_dir):
    if not _probe(inp)["has_audio"]:
        raise Stop("video.no-sound", "this video has no sound, so there is nothing to hear or caption",
                   "add sound with video.audio.replace, or use video.social.vertical-reel, which needs none")
    fmt = s.get("format", "wav")
    codec, lossy = AUDIO_CODECS[fmt]
    out = os.path.join(out_dir, f"audio.{fmt}")
    args = ["-i", inp, "-vn", "-c:a", codec]
    if lossy:
        _encode_lossy(args, codec, "192k", out)
    else:
        _run(args + [out])
    return {"audio": _audio_out(out, fmt)}


def video_audio_mute(inp, s, out_dir):
    fmt = {"vp8": "webm", "prores": "mov"}.get(_probe(inp)["video_codec"], "mp4")
    out = os.path.join(out_dir, f"video.{fmt}")
    flags = ["-movflags", "+faststart"] if fmt != "webm" else []
    _run(["-i", inp, "-an", "-c:v", "copy"] + flags + [out])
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
    _run(["-i", inp, "-vf", ",".join(vf)] + _video_encode_args() + [out])
    return {"video": _video_out(out, "mp4")}


def video_effects_fade(inp, s, out_dir):
    fi, fo = float(s.get("fade_in", 0.4)), float(s.get("fade_out", 0.4))
    info = _probe(inp)
    dur = info["duration"]
    vf, af = [], []
    if fi > 0:
        vf.append(f"fade=t=in:st=0:d={fi}")
        af.append(f"afade=t=in:st=0:d={fi}")
    if fo > 0:
        st = max(0.0, dur - fo)
        vf.append(f"fade=t=out:st={st:.4f}:d={fo}")
        af.append(f"afade=t=out:st={st:.4f}:d={fo}")
    out = os.path.join(out_dir, "video.mp4")
    args = ["-i", inp]
    if vf:
        args += ["-vf", ",".join(vf)]
    if info["has_audio"] and af:
        args += ["-af", ",".join(af)]
    args += _video_encode_args() + [out]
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
        with open(path, encoding="utf-8-sig") as f:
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
                "-i", "pipe:0", "-filter_complex", graph, "-map", "[v]", "-map", "0:a:0?"]
        coverage = [[] for _ in tracks]
        masks = hiding.masks(tracks, size, rate, grow, float(s.get("linger", 0.3)), s.get("shape", "box") == "oval",
                             frame_duration=1 / (info["fps"] or rate), coverage=coverage)
        _run_with_pictures(args + _video_encode_args(crf=19) + [staged], masks, work, coverage, offset, 90000 // rate)
        os.replace(staged, out)
    return {"video": _video_out(out, "mp4")}


def video_encode_change_fps(inp, s, out_dir):
    fps = float(s.get("fps", 24))
    out = os.path.join(out_dir, "video.mp4")
    _run(["-i", inp, "-vf", f"fps={fps}"] + _video_encode_args() + [out])
    return {"video": _video_out(out, "mp4")}


def video_encode_compress(inp, s, out_dir):
    crf = int(s.get("crf", 28))
    preset = s.get("preset", "fast")
    max_w = int(s.get("max_width", 0))
    out = os.path.join(out_dir, "video.mp4")
    args = ["-i", inp]
    if max_w > 0:
        args += ["-vf", f"scale='min({max_w},iw)':-2:flags=lanczos"]
    args += _video_encode_args("mp4", crf=crf, preset=preset) + [out]
    _run(args)
    return {"video": _video_out(out, "mp4")}


def video_format_convert(inp, s, out_dir):
    fmt = s.get("format", "mp4")
    crf = int(s.get("crf", 23))
    out = os.path.join(out_dir, f"video.{fmt}")
    _run(_picture(inp, _probe(inp)) + _video_encode_args(fmt, crf=crf) + [out])
    return {"video": _video_out(out, fmt)}


def video_format_to_animation(inp, s, out_dir):
    fmt = s.get("format", "gif")
    fps = int(s.get("fps", 12))
    width = int(s.get("width", 320))
    out = os.path.join(out_dir, f"animation.{fmt}")
    info = _probe(inp)
    source, look = _picture(inp, info), f"fps={fps},{_sdr(info)}scale={width}:-1:flags=lanczos"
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
    info = _probe(inp)
    dur = max(0.2, info["duration"])
    out = os.path.join(out_dir, "contact-sheet.png")
    vf = f"fps={total_tiles}/{dur},{_sdr(info)}scale={tw}:-1:flags=lanczos,tile={cols}x{rows}"
    _run(["-i", inp, "-vf", vf, "-frames:v", "1", out])
    return {"image": {"path": out, "format": "png", "props": _png_props(out)}}


def video_frames_thumbnail(inp, s, out_dir):
    t = float(s.get("time", -1))
    width = int(s.get("width", 0))
    out = os.path.join(out_dir, "thumbnail.png")
    vf_parts = []
    args = []
    info = _probe(inp)
    if t >= 0:
        args += ["-ss", str(t)]
    else:
        vf_parts.append("thumbnail=n=30")
    args += _picture(inp, info)
    if info["hdr"]:
        vf_parts.append(_sdr(info).rstrip(","))
    if width > 0:
        vf_parts.append(f"scale={width}:-1:flags=lanczos")
    if vf_parts:
        args += ["-vf", ",".join(vf_parts)]
    args += ["-frames:v", "1", out]
    _run(args)
    if not os.path.isfile(out):
        raise ValueError(f"no frame at {t}s; the video is {info['duration']:.2f}s long")
    return {"image": {"path": out, "format": "png", "props": _png_props(out)}}


def video_stabilize_deshake(inp, s, out_dir):
    rx, ry = int(s.get("rx", 16)), int(s.get("ry", 16))
    out = os.path.join(out_dir, "video.mp4")
    _run(["-i", inp, "-vf", f"deshake=rx={rx}:ry={ry}"] + _video_encode_args() + [out])
    return {"video": _video_out(out, "mp4")}


def video_subtitle_convert(inp, s, out_dir):
    fmt = s.get("format", "vtt")
    codec = {"srt": "srt", "vtt": "webvtt", "ass": "ass"}[fmt]
    out = os.path.join(out_dir, f"subtitles.{fmt}")
    with tempfile.TemporaryDirectory(dir=out_dir) as stage:
        _run(["-i", _utf8_subtitles(inp, stage), "-c:s", codec, out])
    return {"subtitle": {"path": out, "format": fmt, "props": {"format": fmt}}}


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
        _run(["-i", inp, "-i", _utf8_subtitles(subtitle, stage)] + args
             + ["-metadata:s:s:0", f"language={language}", out])
    return {"video": _video_out(out, fmt)}


def video_timeline_change_speed(inp, s, out_dir):
    factor = float(s.get("factor", 1.5))
    info = _probe(inp)
    out = os.path.join(out_dir, "video.mp4")
    args = ["-i", inp, "-vf", f"setpts=PTS/{factor:.6f}"]
    if info["has_audio"]:
        args += ["-af", _atempo_chain(factor)]
    args += _video_encode_args() + [out]
    _run(args)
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
              f"[0:a]atrim=0:{start},asetpts=PTS-STARTPTS[a0];"
              f"[0:a]atrim={end},asetpts=PTS-STARTPTS[a1];"
              f"[v0][a0][v1][a1]concat=n=2:v=1:a=1[v][a]")
        _run(["-i", inp, "-filter_complex", fc, "-map", "[v]", "-map", "[a]"] + _video_encode_args() + [out])
    else:
        fc = (f"[0:v]trim=0:{start},setpts=PTS-STARTPTS[v0];"
              f"[0:v]trim={end},setpts=PTS-STARTPTS[v1];"
              f"[v0][v1]concat=n=2:v=1:a=0[v]")
        _run(["-i", inp, "-filter_complex", fc, "-map", "[v]"] + _video_encode_args() + [out])
    return {"video": _video_out(out, "mp4")}


def video_timeline_trim(inp, s, out_dir):
    start, end = _trim_times(inp, s)
    out = os.path.join(out_dir, "video.mp4")
    args = ["-ss", str(start), "-i", inp]
    if end > start:
        args += ["-t", f"{end - start:.4f}"]
    args += _video_encode_args() + [out]
    _run(args)
    return {"video": _video_out(out, "mp4")}


def video_transform_crop(inp, s, out_dir):
    info = _probe(inp)
    w = _even(min(int(s.get("width", 120)), info["width"] or int(s.get("width", 120))))
    h = _even(min(int(s.get("height", 90)), info["height"] or int(s.get("height", 90))))
    x, y = int(s.get("x", -1)), int(s.get("y", -1))
    x_expr = "(iw-ow)/2" if x < 0 else str(x)
    y_expr = "(ih-oh)/2" if y < 0 else str(y)
    out = os.path.join(out_dir, "video.mp4")
    _run(["-i", inp, "-vf", f"crop={w}:{h}:{x_expr}:{y_expr}"] + _video_encode_args() + [out])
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
    sdr = _sdr(_probe(inp))
    tw = _even(int(s.get("width", 360)))
    th = _even(tw / ratio)
    mode = s.get("mode", "crop")
    out = os.path.join(out_dir, "video.mp4")
    if mode == "pad":
        vf = f"{sdr}scale={tw}:{th}:force_original_aspect_ratio=decrease:flags=lanczos,pad={tw}:{th}:(ow-iw)/2:(oh-ih)/2:black"
        _run(["-i", inp, "-vf", vf] + _video_encode_args() + [out])
    elif mode == "blur":
        _run(["-i", inp, "-filter_complex", f"[0:v]{sdr}{_blur_fill(tw, th)}[v]", "-map", "[v]", "-map", "0:a:0?"]
             + _video_encode_args(crf=19) + [out])
    elif mode == "follow":
        _follow(inp, faces, sdr, tw, th, out, out_dir)
    else:
        vf = f"{sdr}scale={tw}:{th}:force_original_aspect_ratio=increase:flags=lanczos,crop={tw}:{th},setsar=1"
        _run(["-i", inp, "-vf", vf] + _video_encode_args(crf=19) + [out])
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


def _follow(inp, faces, sdr, tw, th, out, out_dir):
    """Crop around the faces shot by shot; shots that cannot be framed show the whole picture over blur."""
    try:
        with open(faces or "", encoding="utf-8") as f:
            seen = json.load(f)
        tracks = [face["boxes"] for face in seen["faces"]]
        duration = float(seen["duration"])
    except (OSError, ValueError, KeyError, TypeError):
        raise Stop("video.no-faces-given", "following faces needs to know where they are",
                   "give it the result of video.analyze.track-faces as faces, "
                   "or use video.transform.reframe-smart, which does both") from None
    picture = _probe(inp)
    width, height = picture["width"], picture["height"]
    scale = max(tw / width, th / height)
    sw, sh = max(tw, _even(width * scale)), max(th, _even(height * scale))      # the picture, just covering the frame
    sideways = sw - tw >= sh - th
    size, frame, low, span = (sw, tw, 1, 3) if sideways else (sh, th, 2, 4)
    moves = [[(b[0], b[low] * size, (b[low] + b[span]) * size) for b in track] for track in tracks]

    with open(video_analyze_detect_scenes(inp, {}, out_dir)["cuts"]["path"], encoding="utf-8") as f:
        edges = [0.0] + [c for c in json.load(f)["cuts_seconds"] if 0 < c < duration] + [duration + 1]
    shots = list(zip(edges, edges[1:]))
    paths = camera.plan(moves, shots, size, frame, centre=0.5 if sideways else 0.42)
    whole = ["-map", "[v]", "-map", "0:a:0?"] + _video_encode_args(crf=19) + [os.path.abspath(out)]
    if not any(paths):
        _run(["-i", inp, "-filter_complex", f"[0:v]{sdr}{_blur_fill(tw, th)}[v]"] + whole)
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
            graph = f"[0:v]{sdr}{close}[v]"
        else:
            when = "+".join(f"gte(t,{s + zero:.4f})*lt(t,{e + zero:.4f})" for (s, e), p in zip(shots, paths) if p)
            graph = (f"[0:v]{sdr}split[near][far];[near]{close}[close];[far]{_blur_fill(tw, th)}[wide];"
                     f"[wide][close]overlay=enable='{when}'[v]")
        _run(["-i", os.path.abspath(inp), "-filter_complex", graph] + whole, cwd=stage)


def video_transform_rotate(inp, s, out_dir):
    mode = s.get("mode", "cw90")
    vf = {"cw90": "transpose=1", "ccw90": "transpose=2", "180": "hflip,vflip",
          "hflip": "hflip", "vflip": "vflip"}[mode]
    out = os.path.join(out_dir, "video.mp4")
    _run(["-i", inp, "-vf", vf] + _video_encode_args() + [out])
    return {"video": _video_out(out, "mp4")}


def video_transform_scale(inp, s, out_dir):
    w = int(s.get("width", 120))
    h = int(s.get("height", 0))
    factor = float(s.get("factor", 0))
    if w > 0 and h > 0:
        expr = f"{_even(w)}:{_even(h)}"
    elif w > 0:
        expr = f"{_even(w)}:-2"
    elif h > 0:
        expr = f"-2:{_even(h)}"
    elif factor > 0:
        info = _probe(inp)
        expr = f"{_even((info['width'] or 160) * factor)}:{_even((info['height'] or 120) * factor)}"
    else:
        raise ValueError("provide width, height, or factor")
    out = os.path.join(out_dir, "video.mp4")
    _run(["-i", inp, "-vf", f"scale={expr}:flags=lanczos"] + _video_encode_args() + [out])
    return {"video": _video_out(out, "mp4")}


def _pack_zip(stage_dir, zip_path, manifest=None):
    names = []
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for fname in sorted(os.listdir(stage_dir)):
            full = os.path.join(stage_dir, fname)
            if not os.path.isfile(full):
                continue
            info = zipfile.ZipInfo(fname, date_time=(2020, 1, 1, 0, 0, 0))
            with open(full, "rb") as src:
                zf.writestr(info, src.read())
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


def _ff_escape(text):
    return str(text).replace("\\", "\\\\").replace(":", "\\:").replace("'", r"\'\''")


def audio_edit_split(inp, s, out_dir):
    seg = max(0.25, float(s.get("segment_seconds", 1.0)))
    fmt = str(s.get("format", "wav")).lower()
    codec, lossy = AUDIO_CODECS[fmt]
    stage = tempfile.mkdtemp(dir=out_dir)
    try:
        pattern = os.path.join(stage, f"part_%04d.{fmt}")
        args = ["-i", inp, "-vn", "-f", "segment", "-segment_time", f"{seg:.3f}", "-c:a", codec]
        if lossy:
            _encode_lossy(args, codec, "192k", pattern)
        else:
            _run(args + [pattern])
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
    look = f"fps={fps}:eof_action=pass," + _sdr(info)
    stage = tempfile.mkdtemp(dir=out_dir)
    try:
        pattern = os.path.join(stage, f"frame_%04d.{fmt}")
        _run(_picture(inp, info) + ["-vf", look.rstrip(","), "-frames:v", str(max_frames), pattern])
        out = os.path.join(out_dir, "frames.zip")
        files = _pack_zip(stage, out, {"fps": fps, "format": fmt})
    finally:
        shutil.rmtree(stage, ignore_errors=True)
    return {"archive": {"path": out, "format": "zip",
                        "props": {"format": "zip", "count": len(files), "bytes": os.path.getsize(out)}}}


def video_timeline_split(inp, s, out_dir):
    seg = max(0.5, float(s.get("segment_seconds", 1.0)))
    stage = tempfile.mkdtemp(dir=out_dir)
    try:
        pattern = os.path.join(stage, "clip_%04d.mp4")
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


def video_composite_text_overlay(inp, s, out_dir):
    text = _ff_escape(s.get("text", "Sample Title"))
    size = int(s.get("font_size", 28))
    color = str(s.get("color", "white")).strip() or "white"
    box_color = str(s.get("box_color", "black@0.5")).strip()
    pos = s.get("position", "bottom")
    m = int(s.get("margin", 16))
    coords = {
        "top": (f"(w-text_w)/2", str(m)),
        "center": ("(w-text_w)/2", "(h-text_h)/2"),
        "bottom": ("(w-text_w)/2", f"h-text_h-{m}"),
        "top-left": (str(m), str(m)),
        "bottom-right": (f"w-text_w-{m}", f"h-text_h-{m}"),
    }
    x_expr, y_expr = coords[pos]
    parts = [f"text='{text}'", "expansion=none", f"fontsize={size}", f"fontcolor={color}", f"x={x_expr}", f"y={y_expr}"]
    font = _system_font()
    if font:
        _require_font_chars(str(s.get("text", "Sample Title")), font)
        ff_font = font.replace("\\", "/").replace(":", "\\:")
        parts.insert(0, f"fontfile='{ff_font}'")
    if box_color:
        parts += ["box=1", f"boxcolor={box_color}", "boxborderw=8"]
    out = os.path.join(out_dir, "video.mp4")
    _run(["-i", inp, "-vf", "drawtext=" + ":".join(parts)] + _video_encode_args() + [out])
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
    w = max(2, (info0["width"] or 320) // 2 * 2)
    h = max(2, (info0["height"] or 240) // 2 * 2)
    has_audio = any(info["has_audio"] for info in streams)
    sound = _common_sound(streams)[1]
    args = []
    for c in clips:
        args += ["-i", c]
    filters = []
    v_labels = []
    for idx, info in enumerate(streams):
        filters.append(f"[{idx}:v]{_sdr(info)}scale={w}:{h}:force_original_aspect_ratio=decrease,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,setsar=1[v{idx}]")
        v_labels.append(f"[v{idx}]")
        if info["has_audio"]:
            filters.append(f"[{idx}:a]{sound}[sound{idx}]")
            v_labels.append(f"[sound{idx}]")
        elif has_audio:
            filters.append(f"anullsrc=d={info['duration']},{sound}[silence{idx}]")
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
    w = max(2, (first["width"] or 320) // 2 * 2)
    h = max(2, (first["height"] or 240) // 2 * 2)
    # a mostly still screen recording averages a few frames a second; its tick rate keeps the next clip smooth
    fps = next((f for f in (first["tick_rate"], first["fps"]) if 1 <= f <= 120), 30)     # browser recordings claim 1000
    overlap = max(1, round(float(s.get("duration", 1.0)) * fps))        # everything below counts in frames
    lengths = [round(info["duration"] * fps) for info in streams]
    for idx, length in enumerate(lengths):
        fades = 1 if idx in (0, len(clips) - 1) else 2      # a clip in the middle fades in and out
        if length < overlap * fades:
            raise Stop("video.too-short",
                       f"clip {idx + 1} is too short: it lasts {length / fps:.2f} s and its transitions need "
                       f"{overlap * fades / fps:.2f} s", "use a shorter duration or a longer clip")
    has_audio = any(info["has_audio"] for info in streams)
    rate, common = _common_sound(streams)
    args, filters = [], []
    for idx, (clip, info, length) in enumerate(zip(clips, streams, lengths)):
        args += ["-i", clip]
        seconds = f"{length / fps:.6f}"
        # xfade needs one size, rate and pixel format, and picture right up to the end of each clip
        filters.append(f"[{idx}:v:0]{_sdr(info)}"
                       f"scale={w}:{h}:force_original_aspect_ratio=decrease,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,setsar=1,"
                       f"fps={fps:g}:start_time=0,format=yuv420p,tpad=stop=-1:stop_mode=clone,"
                       f"trim=end_frame={length}[v{idx}]")
        if has_audio:
            source = f"[{idx}:a:0]aresample=async=1:first_pts=0" if info["has_audio"] else f"anullsrc=r={rate}"
            filters.append(f"{source},{common},aformat=sample_fmts=fltp,apad,atrim=end={seconds}[a{idx}]")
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
    ov_w = max(16, int(round((info["width"] or 320) * scale_frac)) // 2 * 2)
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
    base = f"[0:v]{_sdr(info)}null[base];" if info["hdr"] else ""
    fc = f"{base}[1:v]{_sdr(ov_info)}scale={ov_w}:-2[ov];{'[base]' if base else '[0:v]'}[ov]overlay={ox}:{oy}[v]"
    args = ["-i", inp] + _picture(ov_path, ov_info) + ["-filter_complex", fc, "-map", "[v]"]
    if info["duration"]:  # a longer overlay would hold the video on its last frame until it ends
        args += ["-t", f"{info['duration']:.3f}"]
    if info["has_audio"]:
        args += ["-map", "0:a?"]
    args += _video_encode_args("mp4") + [out]
    _run(args)
    return {"video": _video_out(out, "mp4")}


CAPTION_FONT = "Poppins ExtraBold"


def _hex(value, name):
    value = str(value).strip().lstrip("#")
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


def video_subtitle_burn_in(inp, s, out_dir, subtitle=None):
    sub_path = subtitle or str(s.get("subtitles_path") or "").strip()
    info = _probe(inp)
    if not info["has_video"]:
        raise ValueError("this file has no picture to write captions on")
    out = os.path.join(out_dir, "subtitled.mp4")
    sound = ["-c:a", "copy"] if info["audio_codec"] == "aac" else ["-c:a", "aac", "-b:a", "192k"]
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
            _run(["-i", inp, "-map", "0:v:0", "-map", "0:a:0?", "-c:v", "copy"] + sound + ["-movflags", "+faststart", out])
            return {"video": _video_out(out, "mp4")}
    else:
        cues = [(0.0, max(0.5, info["duration"] or 2.0), html.escape(str(s.get("text", "Sample caption"))))]
    if not cues:
        raise ValueError("subtitle file contains no captions")
    with tempfile.TemporaryDirectory(dir=out_dir) as stage:
        with open(os.path.join(stage, "captions.ass"), "w", encoding="utf-8") as f:
            f.write(_ass_script(cues, s, info["width"], info["height"]))
        shutil.copyfile(os.path.join(FILES, "Poppins-ExtraBold.ttf"), os.path.join(stage, "caption.ttf"))
        # run inside the folder: relative names need no escaping on any system
        _run(["-i", inp, "-map", "0:v:0", "-map", "0:a:0?", "-vf", "ass=captions.ass:fontsdir=."]
             + _video_encode_args("mp4", crf=19) + sound + [out], cwd=stage)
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
        _run(["-i", inp, "-vf", vf] + _video_encode_args("mp4") + [out])
    else:
        fc = f"[0:v]split[orig][grade];[grade]lut3d=file={ff_lut}[graded];[graded][orig]blend=all_expr='A*{intensity:.3f}+B*{1.0 - intensity:.3f}'[v]"
        args = ["-i", inp, "-filter_complex", fc, "-map", "[v]"]
        if _probe(inp)["has_audio"]:
            args += ["-map", "0:a?"]
        args += _video_encode_args("mp4") + [out]
        _run(args)
    return {"video": _video_out(out, "mp4")}


def video_composite_stack(inp, s, out_dir):
    second = str(s.get("second_video") or "").strip() or inp
    if not os.path.isfile(second):
        raise FileNotFoundError(f"second video not found: {second}")
    layout = str(s.get("layout", "horizontal")).lower()
    info = _probe(inp)
    w = max(2, (info["width"] or 320) // 2 * 2)
    h = max(2, (info["height"] or 240) // 2 * 2)
    stack_op = "vstack" if layout == "vertical" else "hstack"
    fc = (f"[0:v]{_sdr(info)}scale={w}:{h},setsar=1[v0];"
          f"[1:v]{_sdr(_probe(second))}scale={w}:{h},setsar=1[v1];"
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
                  "-af", f"apad,atrim=end={seconds:.3f}", "-ar", "48000",
                  "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", out])
    return {"video": _video_out(out, "mp4")}


def _natural_name_key(name):
    parts = re.split(r"([0-9]+)", name)  # every second part is a number
    return ([int(part) if i % 2 else part for i, part in enumerate(parts)], name)


def video_frames_assemble(zip_path, s, out_dir):
    fps = max(1.0, float(s.get("fps", 24.0)))
    stage = tempfile.mkdtemp(dir=out_dir)
    img_exts = (".png", ".jpg", ".jpeg", ".webp", ".bmp")
    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            names = sorted((n for n in zf.namelist() if not n.endswith("/") and n.lower().endswith(img_exts)
                            and zf.open(n).read(4) != b"\0\5\x16\7"),  # Finder data that macOS zips beside each picture
                           key=_natural_name_key)
            if not names:
                raise ValueError("ZIP archive contains no image frames")
            exts = [os.path.splitext(n)[1].lower().replace(".jpeg", ".jpg") for n in names]
            # FFmpeg reads a numbered sequence in one format only and skips the rest
            ext = exts[0] if len(set(exts)) == 1 else ".png"
            for idx, (name, own) in enumerate(zip(names, exts), start=1):
                dst = os.path.join(stage, f"frame_{idx:06d}{ext}")
                src = dst if own == ext else os.path.join(stage, f"source{own}")
                with open(src, "wb") as f:
                    f.write(zf.read(name))
                if src != dst:
                    _run(["-i", src, "-frames:v", "1", dst])
        pattern = os.path.join(stage, f"frame_%06d{ext}")
        out = os.path.join(out_dir, "assembled.mp4")
        # The first frame sets the size. Frames of another shape are fitted inside it, not stretched.
        first = _probe(pattern % 1)
        w, h = _even(first["width"]), _even(first["height"])
        same = f"eq(iw,{first['width']})*eq(ih,{first['height']})"
        fit = (f"scale=w='if({same},{w},max(1,min({w},round(iw*{h}/ih))))':"
               f"h='if({same},{h},max(1,min({h},round(ih*{w}/iw))))',pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,setsar=1")
        _run(["-framerate", f"{fps:.3f}", "-i", pattern,
              "-vf", fit] + _video_encode_args("mp4") + [out])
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
    rate, sound = _common_sound([_probe(c) for c in clips])
    filters = [f"[{idx}:a]{sound}[s{idx}]" for idx in range(len(clips))]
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
    args += ["-filter_complex", ";".join(filters), "-map", "[aout]", "-c:a", "pcm_s16le", out]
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
    sound = _common_sound([_probe(t) for t in tracks])[1]
    filters = [f"[0:a]{sound}[a0]"]
    labels = ["[a0]"]
    for idx in range(1, len(tracks)):
        chain = [sound, f"volume={vol:.3f}"]
        if delay_ms > 0:
            chain.append(f"adelay={delay_ms}:all=1")
        filters.append(f"[{idx}:a]{','.join(chain)}[a{idx}]")
        labels.append(f"[a{idx}]")
    filters.append(f"{''.join(labels)}amix=inputs={len(tracks)}:duration=longest:normalize=0[aout]")
    out = os.path.join(out_dir, "mixed.wav")
    args += ["-filter_complex", ";".join(filters), "-map", "[aout]", "-c:a", "pcm_s16le", out]
    _run(args)
    return {"audio": _audio_out(out, "wav")}


def audio_mix_duck(inp, s, out_dir, music, *, original_volume=1.0):
    voice_info, music_info = _probe(inp), _probe(music)
    if not voice_info["has_audio"] or not music_info["has_audio"]:
        raise Stop("audio.no-sound", "both tracks need sound", "choose a voice and music file with audio")
    rate, common = _common_sound([voice_info, music_info])
    stereo = max(voice_info["channels"], music_info["channels"]) == 2

    def even_out(info):
        # Preserve speaker positions. When mixing mono and stereo, keep the mono level unchanged.
        if stereo and info["channels"] == 1:
            return f"aresample={rate},aformat=sample_fmts=fltp,pan=stereo|c0=c0|c1=c0"
        return f"{common},aformat=sample_fmts=fltp"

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
    voice = "[voice]" if original_volume == 1 else f"[dry];[dry]volume={original_volume:.5f}[voice]"
    graph = (f"[0:a:0]{even_out(voice_info)},asplit[words]{voice};[words]{key},{block}[key];"
             f"[1:a:0]{even_out(music_info)},volume={float(s.get('music_volume', 1.0)):.4f},{block}[bed];"
             f"[bed][key]sidechaincompress=threshold=0.001:ratio=20:attack=20:release={release:.1f}:mix={1 - keep:.5f}[under];"
             f"[voice][under]amix=inputs=2:duration={ends}:normalize=0,alimiter=limit=0.98:level=0:latency=1[aout]")
    out = os.path.join(out_dir, "ducked.wav")
    _run(["-i", inp, "-i", music, "-filter_complex", graph, "-map", "[aout]", "-c:a", "pcm_s16le", out])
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
              "-af", f"aresample=async=1:first_pts=0,apad=whole_dur={duration + 1:.3f},asetnsamples=n=128", "-c:a", "pcm_s16le",
              "-shortest", "-f", "tee", "[select=v:f=null]-|[select=a:f=wav]voice.wav"], cwd=work)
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


HANDLERS = {
    "audio.analyze.loudness": ("audio", audio_analyze_loudness),
    "audio.analyze.silence": ("audio", audio_analyze_silence),
    "audio.analyze.spectrogram": ("audio", audio_analyze_spectrogram),
    "audio.analyze.waveform": ("audio", audio_analyze_waveform),
    "audio.edit.concat": ("audio", audio_edit_concat),
    "audio.edit.fade": ("audio", audio_edit_fade),
    "audio.edit.pitch-shift": ("audio", audio_edit_pitch_shift),
    "audio.edit.remove-silence": ("audio", audio_edit_remove_silence),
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
    "video.analyze.detect-scenes": ("video", video_analyze_detect_scenes),
    "video.analyze.social-ready": ("video", video_analyze_social_ready),
    "video.audio.extract": ("video", video_audio_extract),
    "video.audio.mix-in": ("video", video_audio_mix_in),
    "video.audio.mute": ("video", video_audio_mute),
    "video.audio.replace": ("video", video_audio_replace),
    "video.color.adjust": ("video", video_color_adjust),
    "video.color.apply-lut": ("video", video_color_apply_lut),
    "video.composite.overlay": ("video", video_composite_overlay),
    "video.composite.stack": ("video", video_composite_stack),
    "video.composite.text-overlay": ("video", video_composite_text_overlay),
    "video.effects.fade": ("video", video_effects_fade),
    "video.effects.hide-areas": ("video", video_effects_hide_areas),
    "video.encode.change-frame-rate": ("video", video_encode_change_fps),
    "video.encode.compress": ("video", video_encode_compress),
    "video.format.convert": ("video", video_format_convert),
    "video.format.to-animation": ("video", video_format_to_animation),
    "video.frames.assemble": ("frames", video_frames_assemble),
    "video.frames.contact-sheet": ("video", video_frames_contact_sheet),
    "video.frames.extract": ("video", video_frames_extract),
    "video.frames.thumbnail": ("video", video_frames_thumbnail),
    "video.generate.audiogram": ("audio", video_generate_audiogram),
    "video.stabilize.deshake": ("video", video_stabilize_deshake),
    "video.subtitle.add-track": ("video", video_subtitle_add_track),
    "video.subtitle.burn-in": ("video", video_subtitle_burn_in),
    "video.subtitle.convert": ("subtitle", video_subtitle_convert),
    "video.timeline.change-speed": ("video", video_timeline_change_speed),
    "video.timeline.concat": ("video", video_timeline_concat),
    "video.timeline.cut-out": ("video", video_timeline_cut_out),
    "video.timeline.split": ("video", video_timeline_split),
    "video.timeline.trim": ("video", video_timeline_trim),
    "video.transform.crop": ("video", video_transform_crop),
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
    return {"outputs": fn(inputs.pop(port), params.get("settings") or {}, params["output_dir"], **inputs)}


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
        except Stop as exc:
            response = _error(request_id, exc.code, str(exc), exc.fix)
        except Exception as exc:
            response = _error(request_id, "provider.failed", f"{type(exc).__name__}: {exc}",
                              "check that the input file is valid media and settings are in range")
        sys.stdout.write(json.dumps(response) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
