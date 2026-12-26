"""Kokoro provider: speaks provider-protocol@1 and reads scripts aloud on the CPU."""
import codecs
import json
import os
import sys
import tempfile
import wave

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import words  # noqa: E402

PROVIDER, VERSION = "kokoro", "1.0"
MODEL = os.path.join(sys.prefix, "files", "model")
RATE = 24000
SENTENCE_PAUSE, PARAGRAPH_PAUSE = 0.3, 0.7      # seconds; the first is about what the voices leave themselves
FIRST_LETTER = {"en-us": "a", "en-gb": "b", "es": "e", "fr": "f", "hi": "h", "it": "i", "pt-br": "p"}
CLEAREST = {"en-us": "heart", "en-gb": "emma", "es": "dora", "fr": "siwis", "hi": "alpha", "it": "sara", "pt-br": "dora"}


class Stop(Exception):
    """The script cannot be read aloud; say why and what to do."""

    def __init__(self, code, message, fix):
        super().__init__(message)
        self.code, self.fix = code, fix


def speak(path, settings, out_dir):
    language = settings["language"]
    text = _read(path)
    voice = _voice(settings["voice"], language)
    try:
        paragraphs = words.clean(text, language)
        if not paragraphs:
            raise Stop("text.empty", "there are no words in this text", "write what should be said")
        reader = words.Reader(language)
        script = [words.parts(reader.sounds(paragraph)) for paragraph in paragraphs]
    except words.Unreadable as exc:
        raise Stop("text.unreadable", f"{str(exc)!r} cannot be read aloud in this language ({language})",
                   "write it the way it is spoken, or choose the language of the text") from None
    network = _network()
    with tempfile.TemporaryDirectory(dir=out_dir) as work:
        spoken, staged = os.path.join(work, "spoken"), os.path.join(work, "audio.wav")
        loudest = 0.0
        with open(spoken, "wb") as f:           # on disk, because a book takes hours to read
            for number, paragraph in enumerate(script):
                for place, sounds in enumerate(paragraph):
                    pause = SENTENCE_PAUSE if place else PARAGRAPH_PAUSE if number else 0
                    sound = _say(network, sounds, voice, settings["speed"])
                    loudest = max(loudest, float(np.abs(sound).max()))
                    f.write(np.zeros(int(RATE * pause), "<f4").tobytes() + sound.astype("<f4").tobytes())
        length = _write_wav(staged, spoken, min(1.0, 0.98 / loudest))
        out = os.path.join(out_dir, "audio.wav")
        os.replace(staged, out)
    return {"audio": {"path": out, "format": "wav", "props": {"duration": round(length / RATE, 3), "sample_rate": RATE, "channels": 1}}}


def _read(path):
    with open(path, "rb") as f:
        data = f.read()
    kind = "utf-16" if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)) else "utf-8-sig"
    try:
        text = data.decode(kind)
    except UnicodeDecodeError:
        text = "\0"
    if "\0" in text or "\ufffd" in text:
        raise Stop("text.damaged", "this is not a text file, or some of its letters are damaged", "save it as plain text in UTF-8")
    return text


def _voice(name, language):
    with np.load(os.path.join(MODEL, "voices.bin"), allow_pickle=False) as voices:
        mine = {key.split("_", 1)[1]: key for key in voices.files if key[0] == FIRST_LETTER[language]}
        wanted = name.strip().lower()
        key = mine.get(CLEAREST[language] if wanted == "auto" else wanted)
        if key is None:
            women, men = (", ".join(sorted(n for n, k in mine.items() if k[1] == kind)) for kind in "fm")
            raise Stop("settings.unknown-voice", f"there is no voice {name!r} for {language}",
                       f"choose auto, {women}" + (f" (women) or {men} (men)" if men else " (women)"))
        return voices[key]


def _network():
    import onnxruntime
    onnxruntime.set_default_logger_severity(3)
    return onnxruntime.InferenceSession(os.path.join(MODEL, "kokoro.onnx"), providers=["CPUExecutionProvider"])


def _say(network, sounds, voice, speed):
    """The sound of one part, as 16-bit samples without the silence around it."""
    numbers = [words.SOUNDS[sound] for sound in sounds]
    sound = network.run(None, {
        "tokens": np.array([[0, *numbers, 0]], np.int64),
        "style": voice[len(numbers) - 1].astype(np.float32),        # the voices differ by the length of the part
        "speed": np.array([speed], np.float32)})[0].ravel()
    loud = np.abs(sound) > 0.003
    if not np.isfinite(sound).all() or not np.abs(sound).max(initial=0) > 0.02 or len(sound) / RATE < 0.02 * len(numbers) / speed:
        raise Stop("speech.failed", "the voice said nothing for a part of the text", "try another voice, or change that sentence")
    first, last = np.argmax(loud), len(loud) - np.argmax(loud[::-1])
    margin = RATE // 20
    return sound[max(0, first - margin):last + margin]


def _write_wav(path, spoken, gain):
    """Some voices go past full scale, so the whole recording is made a little softer then, instead of cutting them off."""
    with open(spoken, "rb") as f, wave.open(path, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(RATE)
        while data := f.read(1 << 22):
            out.writeframes(np.rint(np.frombuffer(data, "<f4") * gain * 32767).astype("<i2").tobytes())
        return out.getnframes()


HANDLERS = {"audio.generate.speech": speak}


def invoke(params):
    capability = params["capability"].split("@")[0]
    if capability not in HANDLERS:
        raise Stop("provider.unsupported", f"Kokoro does not implement {capability}", "check machine.yaml bindings")
    return {"outputs": HANDLERS[capability](params["inputs"]["text"]["path"], params["settings"], params["output_dir"])}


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
        return _error(request_id, "provider.failed", f"{type(exc).__name__}: {exc}", "check that the input is a plain text")


def main():
    for line in sys.stdin:
        if line.strip():
            print(json.dumps(_reply(line)), flush=True)


if __name__ == "__main__":
    main()
