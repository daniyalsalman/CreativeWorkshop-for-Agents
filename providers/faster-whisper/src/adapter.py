"""faster-whisper provider: speaks provider-protocol@1 (JSON-RPC 2.0, one JSON object per line on stdio).

Whisper hears the words, the bundled voice detector hears the pauses; this file lines the two up,
groups words into readable captions and writes WebVTT, whose inline <timestamps> carry word times.
The same words also become a transcript: sentences as JSON with times and confidence, or plain text.
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from languages import LANGUAGES  # noqa: E402

PROVIDER, VERSION = "faster-whisper", "1.2.1"
RATE = 16000           # what the model listens at
PAUSE = 0.6            # seconds of silence that always start a new caption
SENTENCE_END = ".?!…。？！۔؟।"
CLOSING = "\"'”’»)]」』"     # may follow the stop that ends a sentence
SHORT_FORMS = {"mr", "mrs", "ms", "dr", "prof", "st", "sr", "sra", "vs"}   # their dot ends no sentence
LONG_PAUSE = 2.0       # seconds of silence that end a sentence even without a stop, and start a paragraph
LONGEST = 30.0         # seconds after which speech without any stop is cut at a word
SAMPLES = 5            # half-minute parts heard to name the language of a long recording
_MODEL = None


class ProviderError(Exception):
    def __init__(self, code, message, fix):
        super().__init__(message)
        self.code, self.message, self.fix = code, message, fix


def _model():
    global _MODEL
    if _MODEL is None:
        folder = os.path.join(os.environ.get("CW_FILES_DIR") or os.path.join(sys.prefix, "files"), "model")
        if not os.path.isfile(os.path.join(folder, "model.bin")):
            raise ProviderError("provider.missing-model", "the speech model is not downloaded yet",
                                "run: bin/cw add faster-whisper")
        from faster_whisper import WhisperModel
        _MODEL = WhisperModel(folder, device="cpu", compute_type="int8", local_files_only=True)
    return _MODEL


def decode(path):
    """The recording as the model hears it: one channel, 16,000 samples a second."""
    import av
    from faster_whisper.audio import decode_audio
    try:
        with av.open(path, metadata_errors="ignore") as container:
            if not container.streams.audio:
                raise ProviderError("input.no-sound", "this file has no sound in it", "use a recording that has sound")
        sound = decode_audio(path, sampling_rate=RATE)
    except av.error.FFmpegError as exc:
        raise ProviderError("input.unreadable", f"this file cannot be read as a recording ({exc.strerror})",
                            "check that it plays, or convert it with audio.format.convert") from exc
    if not len(sound):      # damaged files can open and then hold nothing; that must not pass for silence
        raise ProviderError("input.unreadable", "no sound could be read from this file",
                            "check that it plays, or convert it with audio.format.convert")
    return sound


def find_speech(sound):
    """[(start, end)] in seconds, for every stretch where somebody speaks."""
    from faster_whisper.vad import VadOptions, get_speech_timestamps
    return [(s["start"] / RATE, s["end"] / RATE) for s in get_speech_timestamps(sound, VadOptions(
        min_silence_duration_ms=100, speech_pad_ms=30, min_speech_duration_ms=50))]


def known_language(language):
    language = str(language).strip().lower()
    if language != "auto" and language not in LANGUAGES:
        raise ProviderError("setting.invalid", f"{language!r} is not a language code",
                            "use a code such as en, ur, es or hi, or auto")
    return language


def languages(sound, speech):
    """[(code, confidence)], best first. Whisper names a language from half a minute, so a greeting in another
    language would decide for the whole recording. Hear parts spread over all the speech and average them."""
    import numpy as np
    spoken = np.concatenate([sound[int(start * RATE):int(end * RATE)] for start, end in speech])
    part = 30 * RATE
    starts = list(range(0, len(spoken), part))
    if len(starts) > SAMPLES:
        starts = [round(i * (len(spoken) - part) / (SAMPLES - 1)) for i in range(SAMPLES)]
    scores, heard = {}, 0
    for start in starts:
        piece = spoken[start:start + part]
        for code, confidence in _model().detect_language(piece)[2]:
            scores[code] = scores.get(code, 0) + confidence * len(piece)
        heard += len(piece)
    ranked = sorted(scores, key=lambda code: (-scores[code], code))
    return [(code, round(scores[code] / heard, 3)) for code in ranked[:5]
            if code == ranked[0] or scores[code] / heard >= 0.01]


def recognise(sound, speech, language):
    """[(text, start, end, confidence)] for every word, and the language.
    The same sound always gives the same words."""
    # temperature 0 is what keeps it repeatable; the voice filter keeps it from inventing words in silence
    segments, info = _model().transcribe(
        sound, language=None if language == "auto" else language, word_timestamps=True, vad_filter=True,
        temperature=0.0, beam_size=5, condition_on_previous_text=False,
        hotwords="., ?!")      # a nudge that works in any language: write with punctuation
    words = [(w.word, float(w.start), float(w.end), float(w.probability))
             for s in segments for w in (s.words or []) if w.word.strip()]
    return snap(words, speech), info.language


def listen(path, language):
    """[(text, start, end)] for every word, and the language."""
    language = known_language(language)
    sound = decode(path)
    speech = find_speech(sound)
    if not speech:
        return [], None
    words, language = recognise(sound, speech, language)
    return [word[:3] for word in words], language


def snap(words, speech):
    """Whisper is up to 0.7 s off around pauses; the detector is not. Move the word boundary nearest
    to each pause onto it, so a word starts lighting up when it is said and stops when it ends."""
    if not words or not speech:
        return words
    words = [list(w) for w in words]
    for (_, quiet), (loud, _) in zip(speech, speech[1:]):
        middle = (quiet + loud) / 2
        gaps = [(abs((words[i - 1][2] + words[i][1]) / 2 - middle), i) for i in range(1, len(words))]
        if gaps and min(gaps)[0] < max(0.5, loud - quiet):
            i = min(gaps)[1]
            words[i - 1][2] = max(words[i - 1][1] + 0.02, quiet)
            words[i][1] = min(loud, words[i][2] - 0.02)
    words[0][1] = max(words[0][1], min(speech[0][0], words[0][2] - 0.02))
    words[-1][2] = min(words[-1][2], max(speech[-1][1], words[-1][1] + 0.02))
    return [tuple(w) for w in words]


def group(words, max_chars):
    """Words → captions: break at sentence ends and pauses, then share long ones out evenly."""
    phrases = []
    for word in words:
        if not phrases or phrases[-1][-1][0].rstrip()[-1] in SENTENCE_END or word[1] - phrases[-1][-1][2] > PAUSE:
            phrases.append([])
        phrases[-1].append(word)
    return [line for phrase in phrases for line in _even_lines(phrase, max_chars)]


def _even_lines(words, max_chars):
    """The split with the least empty space, so no word is left alone on a line. Commas are good places to break."""
    best = [(0, 0)]                       # best[i]: cost of laying out the first i words, and where the last line starts
    for i in range(1, len(words) + 1):
        options, length = [], 0
        for j in range(i - 1, -1, -1):
            length += len(words[j][0])
            if length > max_chars + 1 and j < i - 1:
                break
            comma = i < len(words) and words[i - 1][0].rstrip()[-1] in ",;:،、"
            options.append((best[j][0] + max(0, max_chars - length) ** 2 + (0 if comma or i == len(words) else 60), j))
        best.append(min(options))
    lines, i = [], len(words)
    while i:
        lines.insert(0, words[best[i][1]:i])
        i = best[i][1]
    return lines


def _stamp(seconds):
    ms = max(0, round(seconds * 1000))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d}.{ms % 1000:03d}"


def _escape(text):
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def to_vtt(captions, word_times):
    blocks = ["WEBVTT"]
    for line in captions:
        text = _escape(line[0][0].lstrip())
        for word, start, _ in line[1:]:
            spoken = word.lstrip()
            gap = word[:len(word) - len(spoken)]
            text += gap + (f"<{_stamp(start)}>" if word_times else "") + _escape(spoken)
        end = max(line[-1][2], line[0][1] + 0.05)
        blocks.append(f"{_stamp(line[0][1])} --> {_stamp(end)}\n{text.rstrip()}")
    return "\n\n".join(blocks) + "\n"


def transcribe_subtitles(path, s, out_dir):
    words, language = listen(path, str(s.get("language", "auto")))
    captions = group(words, int(s.get("max_chars", 42)))
    out = os.path.join(out_dir, "captions.vtt")
    with open(out, "w", encoding="utf-8", newline="\n") as f:
        f.write(to_vtt(captions, bool(s.get("words", True))))
    return {"subtitle": {"path": out, "format": "vtt", "props": {
        "format": "vtt", "language": language, "captions": len(captions), "words": len(words)}}}


def _ends_sentence(word, following):
    text = word.strip().rstrip(CLOSING)
    if not text or text[-1] not in SENTENCE_END:
        return False
    if text[-1] != ".":
        return True
    name = text[:-1].lstrip("\"'“‘«([").lower()
    initial = len(name) == 1 and name.isalpha() and name != "i"
    return not (name in SHORT_FORMS or initial or following.strip()[:1].islower())     # "9.30 a.m. today"


def sentences(words):
    """Words grouped into sentences. A breath does not end one; a stop, a long pause or half a minute does."""
    out = []
    for word in words:
        last = out[-1][-1] if out else None
        if (last is None or _ends_sentence(last[0], word[0]) or word[1] - last[2] > LONG_PAUSE
                or word[2] - out[-1][0][1] > LONGEST):
            out.append([])
        out[-1].append(word)
    return out


def _said(words):
    return "".join(w[0] for w in words).strip()


def join(parts):
    """All sentences as text, with an empty line where the speaker paused for long."""
    text = ""
    for before, part in zip([None] + parts, parts):
        first_word, start, _, _ = part[0]
        if before and start - before[-1][2] > LONG_PAUSE:
            text += "\n\n"
        elif first_word[0].isspace():      # Chinese and Japanese put no space here
            text += " "
        text += _said(part)
    return text.strip()


def _in_order(words, duration):
    """Trim overlaps at the next word and reserve a millisecond per word at JSON precision."""
    out, now = [], 0
    finish = round(duration * 1000)
    for i, (text, start, end, confidence) in enumerate(words):
        latest = finish - (len(words) - i - 1)
        if i + 1 < len(words):
            end = min(end, words[i + 1][1])
        start_ms = max(now, min(round(start * 1000), latest - 1))
        now = max(start_ms + 1, min(round(end * 1000), latest))
        out.append((text, start_ms / 1000, now / 1000, confidence))
    return out


def _write_json(out_dir, name, data):
    out = os.path.join(out_dir, name)
    with open(out, "w", encoding="utf-8", newline="\n") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")
    return out


def transcribe_speech(path, s, out_dir, *, plain=False):
    language, confidence = known_language(s.get("language", "auto")), None
    sound = decode(path)
    speech, words = find_speech(sound), []
    if speech:
        if language == "auto":
            language, confidence = languages(sound, speech)[0]
        words = _in_order(recognise(sound, speech, language)[0], len(sound) / RATE)
    if not words:
        language = confidence = None
    parts = sentences(words)
    text = join(parts)
    props = {"language": language, "segments": len(parts), "words": len(words)}
    if plain:
        out = os.path.join(out_dir, "transcript.txt")
        with open(out, "w", encoding="utf-8", newline="\n") as f:
            f.write(text + "\n" if text else "")
        return {"transcript": {"path": out, "format": "txt", "props": {"format": "txt", **props}}}
    out = _write_json(out_dir, "transcript.json", {
        "language": language, "language_name": LANGUAGES.get(language), "language_confidence": confidence,
        "duration": round(len(sound) / RATE, 3), "text": text,
        "segments": [{
            "start": round(part[0][1], 3), "end": round(part[-1][2], 3), "text": _said(part),
            "confidence": round(sum(w[3] for w in part) / len(part), 3),
            "words": [{"text": w[0].strip(), "start": round(w[1], 3), "end": round(w[2], 3),
                       "confidence": round(w[3], 3)} for w in part]} for part in parts]})
    return {"transcript": {"path": out, "format": "json", "props": {"format": "json", **props}}}


def transcribe_text(path, settings, out_dir):
    return transcribe_speech(path, settings, out_dir, plain=True)


def detect_language(path, _settings, out_dir):
    sound = decode(path)
    speech = find_speech(sound)
    found = languages(sound, speech) if speech else []
    language, confidence = found[0] if found else (None, None)
    out = _write_json(out_dir, "language.json", {
        "language": language, "language_name": LANGUAGES.get(language), "language_confidence": confidence,
        "speech": round(sum(end - start for start, end in speech), 3),
        "candidates": [{"language": code, "language_name": LANGUAGES.get(code), "confidence": score}
                       for code, score in found]})
    return {"language": {"path": out, "format": "json", "props": {"format": "json", "language": language}}}


HANDLERS = {
    "audio.transcribe.subtitles": ("audio", transcribe_subtitles),
    "audio.transcribe.speech": ("audio", transcribe_speech),
    "audio.transcribe.text": ("audio", transcribe_text),
    "audio.transcribe.detect-language": ("audio", detect_language),
}


def invoke(params):
    capability = params["capability"].split("@")[0]
    if capability not in HANDLERS:
        raise ProviderError("provider.unsupported", f"this tool does not do {capability}", "check the bindings in machine.yaml")
    port, fn = HANDLERS[capability]
    return {"outputs": fn(params["inputs"][port]["path"], params.get("settings") or {}, params["output_dir"])}


def describe(_params):
    return {"provider": PROVIDER, "upstream_version": VERSION, "bindings": [f"{c}@1" for c in HANDLERS]}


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
                              "check that the file is a valid recording")
        out.write(json.dumps(response) + "\n")
        out.flush()


if __name__ == "__main__":
    main()
