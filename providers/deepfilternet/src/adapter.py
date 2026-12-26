"""DeepFilterNet provider: speaks provider-protocol@1 and cleans voice recordings with the deep-filter program."""
import json
import os
import re
import subprocess
import sys
import tempfile
import wave
from concurrent.futures import ThreadPoolExecutor

import imageio_ffmpeg
import numpy as np

PROVIDER, VERSION = "deepfilternet", "0.5.6"
FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()
RATE = 48000                    # the only rate the network was trained on
SECTION, LEAD, TAIL = 60 * RATE, 3 * RATE, RATE // 10       # the network settles within the lead; the tail covers its 30 ms delay
FRAME, STEP = RATE // 100, 100  # loudness is read every 10 ms, and followed once a second
TARGET, SOFTEST = -6, -12       # dB, for the peaks of words. The softer they are, the more often the network takes them for noise
NO_VOICE = -30                  # dB. A voice that was kept is louder than this, and what remains of hiss or hum is softer
SILENT, HISS = 4e-4, 5e-3       # about -68 dB, just above what the program takes for silence, and -46 dB, a quiet room


class Stop(Exception):
    """The recording cannot be cleaned; say why and what to do."""

    def __init__(self, code, message, fix):
        super().__init__(message)
        self.code, self.fix = code, fix


CUT_OFF = Stop("audio.incomplete", "this recording was cut off before its end", "download or copy it again")


def enhance_speech(path, settings, out_dir):
    with tempfile.TemporaryDirectory(dir=out_dir) as work:
        sound = _decode(path, work)
        # The network decides by the first channel alone what is speech in all of them, so each one goes in by itself.
        channels = range(1 if _same_everywhere(sound) else sound.channels)
        gains = [_leveling(sound, channel) for channel in channels]
        if not any(gains):
            raise Stop("audio.silent", "this recording is silent", "check that the microphone was on, or choose another file")
        jobs = [(channel, start) for start in range(0, sound.length, SECTION) for channel in channels]
        raw, loudest, peak = os.path.join(work, "cleaned.raw"), 0.0, 0.0
        pool = ThreadPoolExecutor(min(os.cpu_count() or 1, len(jobs), 8))
        try:
            results = pool.map(lambda job: _clean_section(sound, *job, gains[job[0]], settings["reduction_db"], work), jobs)
            with open(raw, "wb") as f:
                for _ in range(len(jobs) // len(channels)):
                    parts, levels = zip(*(next(results) for _ in channels))
                    section = np.stack(parts * (sound.channels // len(channels)), 1).astype("<f4")
                    f.write(section.tobytes())
                    loudest, peak = max(loudest, *levels), max(peak, np.abs(section).max())
        finally:
            pool.shutdown(cancel_futures=True)
        if settings["reduction_db"] > -NO_VOICE and loudest < 10 ** (NO_VOICE / 20):      # less than that leaves the room audible
            raise Stop("audio.no-speech", "no voice was found in this recording, so cleaning it would leave next to nothing",
                       "if there is a voice, such as a whisper, set reduction_db to 12; for music or other sounds use audio.restore.denoise")
        staged = os.path.join(work, "audio.wav")
        layout = ["-ac", str(sound.channels)] if re.fullmatch(r"\d+ channels.*", sound.layout) else ["-ch_layout", sound.layout]
        end = max(1, sound.length * sound.rate // RATE)
        _ffmpeg("-f", "f32le", "-ar", str(RATE), *layout, "-i", raw, "-i", path, "-map", "0:a", "-map_metadata", "1", "-map_chapters", "1",
                "-af", f"aresample={sound.rate},atrim=end_sample={end}",
                "-c:a", "pcm_f32le" if peak > 1 else "pcm_s24le",       # louder than full scale only fits in a float
                "-rf64", "auto", staged)
        out = os.path.join(out_dir, "audio.wav")
        os.replace(staged, out)
    return {"audio": {"path": out, "format": "wav", "props": {
        "duration": round(sound.length / RATE, 3), "sample_rate": sound.rate, "channels": sound.channels, "format": "wav"}}}


class Sound:
    """Decoded sound on disk at 48 kHz, so an hour of it does not have to fit in memory."""

    def __init__(self, raw, channels, rate, layout):
        self.raw, self.channels, self.rate, self.layout = raw, channels, rate, layout       # the rate it had before
        self.length = os.path.getsize(raw) // (4 * channels)

    def read(self, start, stop):
        count = max(0, min(stop, self.length) - start) * self.channels
        return np.fromfile(self.raw, "<f4", count, offset=start * self.channels * 4).reshape(-1, self.channels)

    def sections(self):
        return (self.read(start, start + SECTION) for start in range(0, self.length, SECTION))


def _decode(path, work):
    """The first sound in the file, once it is certain that all of it could be read."""
    raw = os.path.join(work, "sound.raw")
    report = subprocess.run([FFMPEG, "-hide_banner", "-nostdin", "-i", path], capture_output=True, text=True,
                            encoding="utf-8", errors="replace").stderr
    found = re.search(r"Stream #0:\d+.*?: Audio: .*?, (\d+) Hz, ([^,\n]+)", report)
    if not found:
        if re.search(r"Stream #0:\d+", report):
            raise Stop("audio.no-sound", "this file has no sound in it", "choose a file with a voice in it")
        raise Stop("audio.unreadable", "this is not a sound file, or it is damaged", "export or download it again")
    _check_whole(path)
    try:
        warnings = _ffmpeg("-i", path, "-map", "0:a:0", "-ar", str(RATE), "-f", "f32le", raw)
    except RuntimeError as exc:
        raise Stop("audio.unreadable", f"the sound could not be read: {exc}", "export or download it again") from None
    layout = found.group(2).strip()
    sound = Sound(raw, {"mono": 1, "stereo": 2}.get(layout) or _channels(path), int(found.group(1)), layout)
    if not sound.length or not all(np.isfinite(part).all() for part in sound.sections()):
        raise Stop("audio.unreadable", "the sound in this file is damaged", "export or download it again")
    if "Input #0, aac," in report and "Packet corrupt" in warnings:
        raise CUT_OFF
    promised = re.search(r"Duration: (\d+):(\d+):([\d.]+)", report)
    if promised and "Estimating duration" not in report:
        promised, seconds = int(promised[1]) * 3600 + int(promised[2]) * 60 + float(promised[3]), sound.length / RATE
        film = re.search(r"Stream #0:\d+.*?: Video: (?!.*attached pic)", report)
        # The length is good to a few hundredths of a second, but in a film it is that of the picture.
        if seconds < (promised * 0.98 - 1 if film else promised - 0.25):
            raise Stop("audio.incomplete", f"the recording should last {promised:.1f} s but only {seconds:.1f} s of it can be read",
                       "download or copy it again")
    return sound


def _check_whole(path):
    """Refuse a WAV, W64 or Ogg file that ends too early. FFmpeg takes the end of these files for the end of the recording."""
    with open(path, "rb") as file:
        size = file.seek(0, os.SEEK_END)
        file.seek(0)
        start = file.read(12)
        if start[:4] in (b"RIFF", b"RF64") and start[8:] == b"WAVE":
            long = None                                     # an RF64 file tells the length of its sound in its first part
            while len(head := file.read(8)) == 8:
                name, length = head[:4], int.from_bytes(head[4:], "little")
                if name == b"ds64":
                    long = int.from_bytes(file.read(16)[8:], "little")
                    length -= 16
                if name == b"data":
                    length = long if long is not None and length == 0xFFFFFFFF else length
                    # A program that writes while it records puts nothing or about the largest number here, and some count the header too.
                    if file.tell() + length > size + 128 and (long is not None or length < 0x7FFF0000):
                        raise CUT_OFF
                    return
                file.seek(length + length % 2, os.SEEK_CUR)
        elif start[:4] == b"riff":                          # W64 tells its own size
            if int.from_bytes(file.read(12)[4:], "little") > size:
                raise CUT_OFF
        elif start[:4] == b"OggS":
            file.seek(0)
            _check_ogg_end(file, size)


def _check_ogg_end(file, size):
    """Walk page headers without decoding payloads. Every logical stream needs an end page."""
    streams = {}
    while file.tell() < size:
        header = file.read(27)
        if len(header) != 27 or header[:5] != b"OggS\0":
            raise CUT_OFF
        lengths = file.read(header[26])
        end = file.tell() + sum(lengths)
        if len(lengths) != header[26] or end > size:
            raise CUT_OFF
        serial = header[14:18]
        unfinished = lengths[-1] == 255 if lengths else streams.get(serial, False)
        if header[5] & 0x04:
            if unfinished:
                raise CUT_OFF
            streams.pop(serial, None)
        else:
            streams[serial] = unfinished
        file.seek(end)
    if streams:
        raise CUT_OFF


def _channels(path):
    """Count the channels of a layout such as 5.1(side), one sample of it is enough."""
    done = subprocess.run([FFMPEG, "-v", "error", "-nostdin", "-i", path, "-map", "0:a:0", "-af", "atrim=end_sample=1",
                           "-f", "f32le", "-"], capture_output=True, check=True)
    return max(1, len(done.stdout) // 4)


def _same_everywhere(sound):
    """Most stereo voice recordings hold one microphone twice."""
    return all((part == part[:, :1]).all() for part in sound.sections())


def _leveling(sound, channel):
    """How much to turn a channel up for the network, as (sample numbers, gains), or None when it is silent.

    One gain serves the whole channel, but where someone is much softer it goes up slowly, or the
    network would take them for noise. A sudden shout or click is turned down for as long as it lasts,
    so that it fits. The same gain is taken off again afterwards."""
    peaks = np.concatenate([np.maximum.reduceat(np.abs(part[:, channel]), np.arange(0, len(part), FRAME)) for part in sound.sections()])
    if peaks.max() < 1e-6:
        return None
    steps, edges = np.arange(0, len(peaks) + STEP, STEP), np.arange(len(peaks) + 1)
    # Nearly the highest peak of the three seconds around: a click lasts one or two frames, a word far more.
    level = np.array([np.quantile(peaks[max(0, i - 150):i + 150], 0.97) if i - 150 < len(peaks) else 0 for i in steps])
    level = np.maximum(level, 1e-6)
    gains = np.interp(edges, steps, np.maximum(10 ** (TARGET / 20) / level.max(), 10 ** (SOFTEST / 20) / level))
    around = np.maximum(np.append(peaks, 0), np.append(0, peaks))       # the frames on both sides of an edge
    return edges * FRAME, np.minimum(gains, 1 / np.maximum(around, 1e-6))


def _frames(sound):
    """The loudness of every 10 ms."""
    return np.sqrt(np.add.reduceat(np.square(sound), np.arange(0, len(sound), FRAME)) / FRAME)


def _clean_section(sound, channel, start, gain, reduction, work):
    """One section of a channel, and how loud its loudest 0.05 seconds still are: even the vowel of "up" lasts that long."""
    end = min(start + SECTION, sound.length)
    if gain is None:
        return np.zeros(end - start), 0.0
    first = max(0, start - LEAD)
    part = np.zeros(end - first + TAIL)
    found = sound.read(first, end + TAIL)[:, channel]
    gains = np.interp(np.arange(first, first + len(part)), *gain)
    part[:len(found)] = found * gains[:len(found)]
    if start == 0:
        # Nothing comes before the first word, so let the network get used to the voice on a copy. A short clip is played
        # several times with a pause between: a word that repeats without one sounds like steady noise.
        copy = part[:LEAD] if end >= LEAD else np.append(part[:end], np.zeros(RATE // 2))
        part = np.concatenate([np.tile(copy, LEAD // len(copy) + 1)[-LEAD:], part])
    # After complete silence the network takes the next words for noise, and the program plays the end of the last one there.
    # So it hears the hiss of a quiet room instead, and the silence is put back afterwards.
    silent = np.repeat(_frames(part) < SILENT, FRAME)[:len(part)]
    silence = part * 10 ** (-reduction / 20)
    part[silent] += np.random.default_rng(0).normal(0, HISS, silent.sum())
    source = os.path.join(work, f"{channel}-{start}.wav")
    with wave.open(source, "wb") as f:
        f.setparams((1, 2, RATE, 0, "NONE", None))
        f.writeframes(np.rint(np.clip(part, -1, 1) * 32767).astype("<i2").tobytes())
    folder = os.path.join(work, "out")
    try:
        done = subprocess.run([_program(), "--compensate-delay", "--atten-lim-db", str(reduction), "--output-dir", folder, source],
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace")
    except OSError as exc:
        raise Stop("provider.missing-program", f"the cleaning program could not start: {exc}", "run: bin/cw add deepfilternet") from None
    result = os.path.join(folder, os.path.basename(source))
    if done.returncode or not os.path.isfile(result):
        raise RuntimeError(f"deep-filter failed (exit {done.returncode}): {done.stderr.strip()[-500:]}")
    wanted = slice(start - first or LEAD, (start - first or LEAD) + end - start)
    with wave.open(result) as f:
        kept = np.frombuffer(f.readframes(f.getnframes()), "<i2")[wanted] / 32767
    os.remove(source)
    os.remove(result)
    if len(kept) != end - start:
        raise RuntimeError(f"deep-filter returned {len(kept)} samples instead of {end - start}")
    kept = np.where(silent[wanted], silence[wanted], kept)
    return kept / gains[start - first:][:end - start], np.sort(_frames(kept))[-5:][0]


def _program():
    folder = os.environ.get("CW_BIN_DIR") or os.path.join(sys.prefix, "bin")
    return os.path.join(folder, "deep-filter.exe" if os.name == "nt" else "deep-filter")


def _ffmpeg(*args):
    done = subprocess.run([FFMPEG, "-v", "warning", "-y", "-nostdin", *args], capture_output=True, text=True,
                          encoding="utf-8", errors="replace")
    if done.returncode:
        raise RuntimeError((done.stderr.strip().splitlines() or ["unknown error"])[-1])
    return done.stderr


HANDLERS = {"audio.restore.enhance-speech": enhance_speech}


def invoke(params):
    capability = params["capability"].split("@")[0]
    if capability not in HANDLERS:
        raise Stop("provider.unsupported", f"DeepFilterNet does not implement {capability}", "check machine.yaml bindings")
    return {"outputs": HANDLERS[capability](params["inputs"]["audio"]["path"], params["settings"], params["output_dir"])}


def describe(_params):
    return {"provider": PROVIDER, "upstream_version": VERSION, "bindings": [f"{name}@1" for name in HANDLERS]}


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
        return _error(request_id, "provider.failed", f"{type(exc).__name__}: {exc}", "check that the input is a sound file")


def main():
    for line in sys.stdin:
        if line.strip():
            sys.stdout.write(json.dumps(_reply(line)) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
