"""From a script to the sounds of its words, in the alphabet the Kokoro voices were trained on."""
import contextlib
import os
import re
import unicodedata

SOUNDS = {sound: number for number, sound in enumerate("·;:,.!?··—…\"()“” \u0303ʣʥʦʨᵝꭧAI·····O·Q·ST··W·Yᵊabcdef·hijklmnopqrstuvwxyzɑɐɒæ··βɔɕç·ɖðʤə·ɚɛɜ··ɟ·ɡ······ɥ·ɨɪʝ······ɯɰŋɳɲɴø·ɸθœ··ɹ·ɾɻ·ʁɽʂʃʈʧ·ʊʋ·ʌɣɤ·χʎ···ʒʔ·······ˈˌː···ʰ·ʲ····↓·→↗↘···ᵻ") if sound != "·"}
MOST_SOUNDS = 510       # the network takes no more at once
BEST_SOUNDS = 250       # shorter parts are read more evenly
POWERS = "⁻⁰¹²³⁴⁵⁶⁷⁸⁹"
ENDS, BREAKS = ".!?…", ",;:—"
COINS = {               # what espeak calls by its English name, or reads before the number
    "es": {"US$": "dólares", "€": "euros", "$": "dólares", "£": "libras"},
    "fr": {"€": "euros", "$": "dollars", "£": "livres"},
    "it": {"€": "euro", "$": "dollari", "£": "sterline"},
    "pt-br": {"R$": "reais", "US$": "dólares", "€": "euros", "$": "dólares", "£": "libras"},
    "hi": {"₹": "रुपये", "€": "यूरो", "$": "डॉलर", "£": "पाउंड"},
}
SIZES = {               # they come before the name of the money, and the long ones with "of" between them
    "es": ("mil", "mill[oó]n(?:es)?|billones", "de "), "fr": ("mille", "mill(?:ion|iard)s?", "de "),
    "it": ("mila", "mili(?:on|ard)[ei]", "di "), "pt-br": ("mil", "(?:mi|bi|tri)lh(?:ão|ões)", "de "),
    "hi": ("हज़ार|हजार|लाख|करोड़|अरब", "-", ""),
}
SIGNS = {               # what espeak leaves out, or calls by its English name
    "es": {"-": "menos", "#": "número", "&": "y", "×": "por", "½": "medio", "¼": "un cuarto", "¾": "tres cuartos", "⅓": "un tercio", "⅔": "dos tercios"},
    "fr": {"-": "moins", "#": "numéro", "§": "paragraphe"},
    "it": {"-": "meno", "#": "numero", "&": "e", "×": "per"},
    "pt-br": {"-": "menos", "#": "número"},
    "hi": {"-": "माइनस", "#": "नंबर", "&": "और", "§": "धारा", "°": "डिग्री", "×": "गुणा", "½": "आधा", "¼": "एक चौथाई", "¾": "तीन चौथाई", "⅓": "एक तिहाई", "⅔": "दो तिहाई"},
}
HASH = {"fr": "dièse", "pt-br": "cerquilha"}       # where espeak is silent
MARKS = {               # inside numbers: the comma and the point
    "es": ("coma", "punto"), "fr": ("virgule", "point"), "it": ("virgola", "punto"), "pt-br": ("vírgula", "ponto"), "hi": (",", "दशमलव"),
}
HOUR = r"\b([01]?\d|2[0-4])"
SHORT = {               # short forms, and how they are said
    "en": [
        (r"\bMt\.(?= [A-Z])", "Mount"), (r"\bSgt\.", "Sergeant"),
        (r"\b(World War|Chapter|Part|Act|Scene|Section|Volume|Vol\.|Book|Phase|Type|Level|Stage|Article|Class|Appendix|Figure|Table) ([IVX]{2,}|[IVX](?=[.,:;)]|$))(?!\w)",
         lambda m: f"{m[1]} {_roman(m[2])}"),
        (r"(\d)' ?(\d{1,2})(?:\"|”|″|'')", r"\1 foot \2"),
        (r"(?<![\d-])(?:\+?(\d{1,3})[ -])?\(?(\d{3})\)?[ -](\d{3})-(\d{4})(?![\d-])",
         lambda m: "plus " * m[0].startswith("+") + ", ".join(" ".join(part) for part in m.groups() if part)),
        (r"(?<!\w)\+(\d{1,3}(?:[ -]\d{2,}){2,})(?![\d-])|(?<![\d-])(0\d{2,4}[ -]\d{6,8})(?![\d-])",
         lambda m: "plus " * bool(m[1]) + ", ".join(" ".join(part) for part in re.split("[ -]", m[1] or m[2]))),
        (r"(?:₹|\bRs\.?) ?(\d+(?:[.,]\d+)*)", r"\1 rupees"),
        (r"\b(\d{1,2})\.(\d\d)(?= ?[ap]\.?m\b)", r"\1:\2"),
        (r"%[-–](?=\d)", "% to "), (r"^([^\"]*\d)\"(?=[^\"]*$)", r"\1 inch"),
        (r"(?<=\d)/(?=(?:second|minute|hour|night|day|week|month|year|person|user)\b)", " per "),
        (r"(?<![\d,])(?!\d{1,3}(?:,\d{2,3})*,\d{3}(?!\d|,\d))\d+(?:,\d+)+", lambda m: m[0].replace(",", ", ")),
    ],
    "es": [
        (r"\bSr\.", "señor"), (r"\bSra\.", "señora"), (r"\bSrta\.", "señorita"), (r"\bDr\.", "doctor"), (r"\bDra\.", "doctora"),
        (r"\b[nN](?:\.? ?º|°)\.? ?(?=\d)", "número "), (r"(\d)\.(?=[ºª])", r"\1"), (r"\bpág\. (?=\d)", "página "),
        (r"(\d) ?M ?(?=[€$])", r"\1 millones "), (HOUR + r":00\b(?!:)", r"\1"), (HOUR + r":([0-5]\d)\b(?!:)", r"\1 \2"),
    ],
    "fr": [
        (r"\bM\. (?=[A-ZÀ-Ý])", "monsieur "), (r"\bDr\.? (?=[A-ZÀ-Ý])", "docteur "), (r"\b[nN][°º] ?(?=\d)", "numéro "), (r"\bp\. (?=\d)", "page "),
        (r"\b([IVX]+)e\b", lambda m: f"{_roman(m[1])}ème"), (r"(\d)e\b", r"\1ème"),
        (r"(\d) ?M ?(?=[€$])", r"\1 millions "), (HOUR + r" ?(?:h|:)(?: ?00)?\b(?![:/]|\d)", r"\1 heures"),
        (HOUR + r"(?: ?h ?|:)([0-5]\d)\b(?!:)", r"\1 heures \2"),
    ],
    "it": [
        (r"\bSig\. ?(?=[A-Z])", "signor "), (r"\bSig\.ra\b", "signora"), (r"\bDott\. ?(?=[A-Z])", "dottor "), (r"\b[nN]\.? ?(?:[°º] ?)?(?=\d)", "numero "),
        (r"\bpag\. (?=\d)", "pagina "), (r"(\d) ?mln\b", r"\1 milioni"), (r"(\d) ?mld\b", r"\1 miliardi"),
        (HOUR + r":00\b(?!:)", r"\1"), (HOUR + r":([0-5]\d)\b(?!:)", r"\1 e \2"),
    ],
    "pt-br": [
        (r"\bSr\.", "senhor"), (r"\bSra\.", "senhora"), (r"\bDr\.", "doutor"), (r"\bDra\.", "doutora"), (r"\bProf\.", "professor"),
        (r"(\d) ?mi\b", r"\1 milhões"), (r"(\d) ?bi\b", r"\1 bilhões"),
        (HOUR + r"(?:h00|h|:00)\b(?![:/])", r"\1 horas"), (HOUR + r"[h:]([0-5]\d)\b(?!:)", r"\1 e \2"),
    ],
    "hi": [
        (r"डॉ\.", "डॉक्टर"), (r" ?[।॥] ?", ". "), (r"(?:\bRs\.?|रु\.?) ?(?=\d)", "₹"), (HOUR + r":00\b(?!:)", r"\1"), (HOUR + r":([0-5]\d)\b(?!:)", r"\1 \2"),
    ],
}
MONTHS = "January February March April May June July August September October November December".split()
DAYS = "Monday Tuesday Wednesday Thursday Friday Saturday Sunday".split()
MONTH = "(Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sept?|Oct|Nov|Dec)"
MONEY = {"k": "thousand", "m": "million", "mn": "million", "b": "billion", "bn": "billion", "tn": "trillion"}
UNITS = {"mm": "millimeter", "cm": "centimeter", "km": "kilometer", "mg": "milligram", "kg": "kilogram", "ml": "milliliter"}
FLAP = "ɽ"              # espeak writes the ड़ of Hindi as "r.", and the voices know it so. It is no end of a sentence.
KEPT_SIGNS = "°©®™"


class Unreadable(Exception):
    """A part of the script that these voices cannot say."""


def clean(text, language):
    """The paragraphs of a script, without what is not meant to be said. Refuses letters of another script."""
    text = re.sub("\r\n?|[\v\f\x1c-\x1e\x85\u2028\u2029]", "\n", text)
    text = unicodedata.normalize("NFC", text).replace("\u2011", "-").replace("№ ", "#").replace("№", "#")
    kept = []
    for letter in text:
        kind = unicodedata.category(letter)
        spelled = unicodedata.normalize("NFKC", letter)
        if letter in "\n\t" or kind == "Zs":
            kept.append(letter if letter == "\n" else " ")
        elif kind == "Nd":
            kept.append(str(unicodedata.decimal(letter)))
        elif kind in ("So", "Lm") and letter not in KEPT_SIGNS and spelled != letter and spelled.strip("°").isascii():
            kept.append(spelled)            # such as ℃, or the raised e in 2ᵉ
        elif (kind == "So" and letter not in KEPT_SIGNS) or kind in ("Cf", "Cc", "Zl", "Zp") or letter in "\ufe0e\ufe0f\u20e3" or "\U0001f3fb" <= letter <= "\U0001f3ff":
            kept.append(" " if kind == "So" else "")
        else:
            kept.append(letter)
    text = "".join(map(_simpler, kept))
    text = re.sub(r"(?<![\w*~`])(\*{1,3}|~~|`+)(?=\S)(.+?)(?<=\S)\1(?![\w*~`])", r"\2", text)      # the marks of Markdown
    # A comparison on its own line still connects the surrounding numbers.
    text = re.sub(r"(?<=\d) *\n *([<>]=?) *\n *(?=\d)", r" \1 ", text)
    for word in text.split():
        for letter in word:
            if letter.isalpha() and not _belongs(letter, language):
                raise Unreadable(word)
    return [part for part in _paragraphs(text) if any(c.isalnum() for c in part)]


def _simpler(letter):
    """Vietnamese letters and others with rare marks lose them, because espeak would spell out their number in Unicode."""
    return unicodedata.normalize("NFD", letter)[0] if "\u1e00" <= letter <= "\u1eff" else letter


def _belongs(letter, language):
    name = unicodedata.name(letter, "")
    if "\u0250" <= letter <= "\u02af" and letter != "ə" or "\u1d00" <= letter <= "\u1dbf":       # signs for sounds, not letters
        return False
    return name.startswith(("LATIN", "FEMININE ORDINAL", "MASCULINE ORDINAL", "MICRO SIGN", "GREEK SMALL LETTER MU")) or (
        language == "hi" and name.startswith("DEVANAGARI"))


def _paragraphs(text):
    """A line break ends a paragraph, unless a sentence simply runs on in the next line."""
    parts = [""]
    for line in text.split("\n"):
        # A quote marker needs whitespace or the end of the line. Keep expressions like >5.
        line = re.sub(r"^\s*(?:>+(?:\s+|$))+", "\0", line)
        line = re.sub(r"^\0?\s*(?:[-*•–]\s+|#+\s+)", "\0", line).strip(" ")
        if not line or line == "\0":
            parts.append("")
        elif parts[-1] and line[0].islower() and parts[-1][-1] not in ENDS + ":":
            parts[-1] += " " + line
        else:
            parts.append(line.lstrip("\0"))
    return [re.sub(r"\s+", " ", part) for part in parts if part]


class Reader:
    """Turns text of one language into sounds."""

    def __init__(self, language):
        from misaki import espeak
        # espeak ends the whole program if it cannot find its data, and it loses a path that is longer than 160 bytes,
        # or on Windows one with a name such as José in it. So it is always started and asked right next to the data.
        import espeakng_loader
        self.beside_data = os.path.dirname(espeakng_loader.get_data_path())
        os.environ["ESPEAK_DATA_PATH"] = "."
        espeak.EspeakWrapper.set_data_path(None)
        self.language = language
        with contextlib.chdir(self.beside_data):
            if language.startswith("en"):
                from misaki import en
                british = language == "en-gb"
                self.english = en.G2P(trf=False, british=british, fallback=espeak.EspeakFallback(british=british), unk="\0")
            else:
                self.english = None
                self.other = espeak.EspeakG2P({"fr": "fr-fr"}.get(language, language))

    def sounds(self, paragraph):
        """The sounds of a paragraph. Refuses it if a word or a sign with a meaning, such as <, would go missing."""
        tokens, seen = paragraph.split(" "), set()
        for number, token in enumerate(tokens):
            for place, sign in enumerate(token):
                if not _means_something(sign):
                    continue
                before, after = " ".join(tokens[max(0, number - 2):number]), " ".join(tokens[number + 1:number + 3])
                here, without = (f"{before} {part} {after}".strip() for part in (token, f"{token[:place]} {token[place + 1:]}"))
                if (here, without) in seen or not any(c.isalnum() for c in without):
                    continue
                seen.add((here, without))
                alone = self.english and sign in "$£€" and not (any(c.isalnum() for c in token) or before[-1:].isdigit() or after[:1].isdigit())
                if alone or _same(self._sounds(here), self._sounds(without)):
                    raise Unreadable(sign)
        return self._sounds(paragraph)

    def _sounds(self, paragraph):
        with contextlib.chdir(self.beside_data):
            if self.english:
                sounds, words = self.english(_plain_english(paragraph), preprocess=False)
                for word in words:
                    if any(c.isalnum() for c in word.text) and not _said(word.phonemes):
                        raise Unreadable(word.text)
            else:
                sounds, _ = self.other(_plain(paragraph, self.language))
                if not _said(sounds):
                    raise Unreadable(paragraph[:40])
            if self.language == "hi":
                sounds = sounds.replace("r.", FLAP)
        sounds = "".join(c for c in sounds if c in SOUNDS).strip()
        return sounds if sounds[-1] in ENDS + BREAKS + "”)" else sounds + "."       # without an end, the last word is cut short


def _same(sounds, others):
    return re.sub("[ˈˌ]", "", sounds).split() == re.sub("[ˈˌ]", "", others).split()


def _means_something(sign):
    arrow = "\u2190" <= sign <= "\u21ff"
    return sign in "‰^" or unicodedata.category(sign) in ("Sm", "Sc", "No") and sign != "|" and not arrow


def _said(sounds):
    return bool(sounds) and "\0" not in sounds and any(c.isalpha() and c in SOUNDS for c in sounds)


def _plain_english(text):
    """Spell out what the English rules read wrongly."""
    text = re.sub(r"https?://(?:www\.)?", "", text)
    text = re.sub(r"(?<=\w)’(?=\w)", "'", text)
    text = _spell_out(text, "en")
    text = re.sub(rf"\b({'|'.join(day[:3] for day in DAYS)}|Tues|Thurs?)\b\.?(?=,? (?:\d|{MONTH}\b))", lambda m: _full(m[1], DAYS), text)
    text = re.sub(rf"\b{MONTH}\b\.?(?= \d)", lambda m: _full(m[1], MONTHS), text)
    text = re.sub(rf"(?<=\d )\b{MONTH}\b\.?", lambda m: _full(m[1], MONTHS), text)
    text = re.sub(r"(?<!\w)# ?(?=\d)", "number ", text)
    text = re.sub(r"\b([A-Ga-g])#(m(?![a-z]))?(?![a-z])(?=(\d?))", lambda m: f"{m[1].upper()} sharp{' minor' * bool(m[2])}{' ' * bool(m[3])}", text)
    text = re.sub(r"(?<!\w)#(?=\w)", "hashtag ", text).replace("#", " hash ").replace("=", " equals ")
    text = re.sub(r"(?<!\S)@(?=\s)", "at", text)
    text = re.sub(r"\$(\d+(?:[.,]\d+)*) ?[-–] ?\$?(?=\d)", r"$\1 to $", text)
    text = re.sub(r"(?<![\d$£€.,])(\d+(?:[.,]\d+)*) ?([$£€])(?! ?\d)", r"\2\1", text)
    text = re.sub(r"([$£€]\d+(?:[.,]\d+)*)(k|mn?|bn?|tn)\b", lambda m: f"{m[1]} {MONEY[m[2].lower()]}", text, flags=re.I)
    text = re.sub(r"([$£€]) ?(\d+(?:,\d+)*)(?:\.(\d+))?(?: ((?:hundred|thousand|million|billion|trillion)\b))?", _money, text)
    text = re.sub(r"(\w?)\$(?=[^\W\d])", lambda m: m[1] + " " * bool(m[1]) + "dollar ", text)
    text = re.sub(rf"(?<!\d)(\d+(?:\.\d+)?) ?({'|'.join(UNITS)})\b", lambda m: f"{m[1]} {UNITS[m[2]]}" + "s" * (m[1] != "1"), text)
    text = re.sub(r"(?<![\d.])(\d+)\.(\d+)(?=[^\W\d_]|°)", lambda m: f"{m[1]} point {' '.join(m[2])} ", text)
    text = re.sub(r"(?<=\d)-(?=\d)", "–", text)
    text = re.sub(r"(?<![\w)–])[-−](?=\d)", "minus ", text)
    text = re.sub(r"~(?=\d)", "about ", text)
    text = re.sub(r"(?<=\d) ?\* ?(?=\d)", " times ", text)
    text = re.sub(rf"(\d|\b[A-Za-z]{{1,2}})([{POWERS}]+)", _power, text)
    text = re.sub(r"\b(\d{1,2}):00(?= ?[ap]\.?m\b)", r"\1", text, flags=re.I)
    text = re.sub(r"\b(\d{1,2}):00(?![:\w])", lambda m: m[1] + (" o'clock" if int(m[1]) < 13 else " hundred"), text)
    text = re.sub(r"\b(\d{1,2}):0(\d)(?![:\d])", r"\1 oh \2", text)
    return re.sub(r"\b(\d{1,2}):(\d\d)(?![:\d])", r"\1 \2", text)


def _spell_out(text, language):
    for short, full in SHORT[language]:
        text = re.sub(short, full, text)
    return text


def _full(short, names):
    return next(name for name in names if name.startswith(short[:3]))


def _roman(letters):
    values = ["IVX".index(letter) for letter in letters]
    values = [(1, 5, 10)[value] for value in values]
    return str(sum(-value if value < max(values[place:]) else value for place, value in enumerate(values)))


def _money(found):
    """An amount in words. The English rules would also give the name of the money to the next number, of something else."""
    sign, whole, part, size = found.groups()
    one, many, cent, cents = {"$": ("dollar", "dollars", "cent", "cents"), "£": ("pound", "pounds", "penny", "pence"),
                              "€": ("euro", "euros", "cent", "cents")}[sign]
    before = " " * bool(found.start() and found.string[found.start() - 1].isalnum())
    if size or part and len(part) != 2:
        return f"{before}{whole}{'.' + part if part else ''} {size + ' ' if size else ''}{many}"
    said = [f"{whole} {one if whole == '1' else many}"] * (whole != "0" or not int(part or 0))
    if int(part or 0):
        said.append(f"{int(part)} {cent if int(part) == 1 else cents}")
    return before + " and ".join(said)


def _power(found):
    power = unicodedata.normalize("NFKC", found[2]).replace("−", "minus ")
    return found[1] + {"2": " squared", "3": " cubed"}.get(power, f" to the power of {power}")


def _plain(text, language):
    """Numbers without the marks between thousands, the name of the money after them, and signs in words."""
    marks = "," if language == "hi" else ".  "
    text = re.sub(rf"\b\d{{1,3}}(?:[{marks}]\d{{2,3}})*[{marks}]\d{{3}}\b(?![{marks}]\d)", lambda m: re.sub(r"\D", "", m[0]), text)
    text = _spell_out(text, language)
    small, large, of = SIZES[language]
    for sign, name in COINS[language].items():
        sign, of_it = re.escape(sign), "d'" if language == "fr" and name == "euros" else of
        text = re.sub(rf"{sign} ?(\d+(?:[.,]\d+)?) ({large})(?!\w)", rf"\1 \2 {of_it}{name}", text)
        text = re.sub(rf"(\d) ({large}) {sign}", rf"\1 \2 {of_it}{name}", text)
        text = re.sub(rf"{sign} ?(\d+(?:[.,]\d+)?)((?: (?:{small})(?!\w))?)", rf"\1\2 {name}", text)
        text = re.sub(rf"(\d) ?{sign}", rf"\1 {name}", text)
    signs = SIGNS[language]
    text = re.sub(r"(?<=\d)-(?=\d)", " ", text)
    text = re.sub(r"(?<![\w)])[-−](?=\d)", signs["-"] + " ", text)
    text = re.sub(r"(?<!\w)# ?(?=\d)", signs["#"] + " ", text)
    text = re.sub(r"\b([CF])#(?!\w)", r"\1 sharp", text)
    if language in HASH:
        text = re.sub(r"(?<!\w)#(?=\w)", "hashtag ", text).replace("#", f" {HASH[language]} ")
    if language == "hi":
        text = re.sub(r"(\d)([½¼¾])", lambda m: m[1] + {"½": ".5", "¼": ".25", "¾": ".75"}[m[2]], text)
    for sign, name in signs.items():
        if sign not in "-#":
            text = re.sub(rf"(\d) ?{sign}", rf"\1 y {name}", text) if language == "es" and sign not in "×&" else text
            text = text.replace(sign, f" {name} ")
    comma, point = MARKS[language]
    if language == "hi":
        text = re.sub(r"(?<=\d)\.(\d+)", lambda m: f" {point} {' '.join(m[1])}", text)
    else:
        text = re.sub(r"(?<=\d),(?=\d)", f" {comma} ", text)
        text = re.sub(r"(?<=\d)\.(?=\d)", f" {point} ", text)
    return re.sub(r"https?://(?:www\.)?", "", text)


def parts(sounds):
    """Split at the ends of sentences into parts of a good length; at a comma or a space only if there is no other way."""
    done = [""]
    for sentence in re.findall(rf"[^{ENDS}]*(?:[{ENDS}]+[”\")]*(?:\s+|$)|[{ENDS}]+|$)", sounds):
        for piece in _shorten(sentence):
            # A lone short sentence sounds rushed, so it may stay with the part before it.
            if done[-1] and len(done[-1]) + len(piece) > BEST_SOUNDS + (0 if len(piece) > 30 else 60):
                done.append("")
            done[-1] += piece
    return [part.strip().replace(FLAP, "r.") for part in done if _said(part)]


def _shorten(sentence):
    most = MOST_SOUNDS - (110 if FLAP in sentence else 40)
    while len(sentence) > most:
        room = sentence[:most]
        cut = max(room.rfind(mark + " ") + 1 for mark in BREAKS)
        if cut < BEST_SOUNDS // 2:
            cut = room.rfind(" ")
        if cut < 1:
            cut = len(room)
        yield sentence[:cut + 1]
        sentence = sentence[cut + 1:]
    yield sentence
