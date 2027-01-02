"""Reads a JSON list of lyric lines, prints a JSON list with their Latin spelling (null when a line has none)."""

import functools
import json
import re
import sys

KANA = re.compile(r"[\u3041-\u3096\u30a1-\u30fa\u30fc]")
HANGUL = re.compile(r"[\uac00-\ud7a3]+")
HAN = re.compile(r"[\u3400-\u9fff々]")
SCRIPT = re.compile(f"{KANA.pattern}|{HANGUL.pattern}|{HAN.pattern}")

INITIALS = "g kk n d tt r m b pp s ss - j jj ch k t p h".split()
VOWELS = "a ae ya yae eo e yeo ye o wa wae oe yo u wo we wi yu eu ui i".split()
FINALS = ["", *"g kk gs n nj nh d l lg lm lb ls lt lp lh m b bs s ss ng j ch k t p h".split()]
# The dictionary prefers the formal reading of these.
SUNG_READINGS = {"私": "ワタシ", "明日": "アシタ", "日本": "ニホン", "側": "ソバ", "間": "アイダ", "言う": "イウ"}

SPLIT_FINALS = {
    "gs": ("k", "s"), "nj": ("n", "j"), "lg": ("l", "g"), "lm": ("l", "m"), "lb": ("l", "b"),
    "ls": ("l", "s"), "lt": ("l", "t"), "lp": ("l", "p"), "bs": ("p", "s"),
}
CLOSED = {
    **dict.fromkeys("g kk gs lg k".split(), "k"),
    **dict.fromkeys("d s ss j ch t h".split(), "t"),
    **dict.fromkeys("b bs lp p".split(), "p"),
    **dict.fromkeys(["nj", "nh"], "n"),
    **dict.fromkeys(["lb", "ls", "lt", "lh"], "l"),
    "lm": "m",
}
NASAL = {"k": "ng", "t": "n", "p": "m"}
ASPIRATED = {"g": "k", "d": "t", "b": "p", "j": "ch"}
DROPS_H = {"h": "", "nh": "n", "lh": "l"}


def join_syllables(final, initial, vowel):
    """Applies Korean sound changes where two syllables meet."""
    if initial == "-":
        if final in DROPS_H:
            final = DROPS_H[final]
            return ("", "r") if final == "l" else ("", final)
        if final in ("d", "t", "lt") and vowel in ("i", "yeo"):
            return ("l" if final == "lt" else "", "j" if final == "d" else "ch")
        if final in ("", "ng"):
            return final, ""
        closed, moved = SPLIT_FINALS.get(final, ("", final))
        return closed, "r" if moved == "l" else moved
    if final in DROPS_H and initial in ASPIRATED:
        return DROPS_H[final], ASPIRATED[initial]
    if final in DROPS_H and initial in ("s", "ss"):
        return DROPS_H[final], initial
    if final == "lg" and initial in ("g", "kk"):
        return "l", initial
    if initial == "h" and final:
        if final in ("d", "t") and vowel in ("i", "yeo"):
            return "", "ch"
        closed, moved = SPLIT_FINALS.get(final, ("", final))
        moved = {"ss": "t", "s": "t", "d": "t"}.get(moved, moved)
        if moved in ASPIRATED or moved == "t":
            return closed, ASPIRATED.get(moved, moved)
    final = CLOSED.get(final, final)
    if initial in ("n", "m"):
        return NASAL.get(final, final), "l" if (final, initial) == ("l", "n") else initial
    if initial == "r" and final:
        if final in ("l", "n"):
            return "l", "l"
        return NASAL.get(final, final), "n"
    return final, initial


def korean_word(match):
    syllables = [divmod(ord(c) - 0xAC00, 588) for c in match.group()]
    parts = [[INITIALS[i], VOWELS[rest // 28], FINALS[rest % 28]] for i, rest in syllables]
    for left, right in zip(parts, parts[1:]):
        left[2], right[0] = join_syllables(left[2], right[0], right[1])
    parts[0][0] = parts[0][0].replace("-", "")
    parts[-1][2] = CLOSED.get(parts[-1][2], parts[-1][2])
    return "".join(map("".join, parts))


@functools.cache
def japanese_speller():
    import fugashi
    import jaconv
    import unidic_lite

    tagger = fugashi.Tagger(f'-d "{unidic_lite.DICDIR}"')

    def latin(kana):
        spelled = jaconv.kana2alphabet(re.sub("っ+", "っ", jaconv.kata2hira(kana)).strip("っ"))
        return re.sub(r"([aeiou])-", r"\1\1", spelled).replace("-", "")

    def spell(line):
        words = []
        tokens = tagger(line)
        for word, following in zip(tokens, [*(token.surface for token in tokens[1:]), ""]):
            feature = word.feature
            previous = words[-1] if words else ""
            if not SCRIPT.search(word.surface):
                if previous and not word.white_space and not SCRIPT.search(previous):
                    words[-1] += word.surface
                else:
                    words.append(word.surface)
                continue
            kana = SUNG_READINGS.get(word.surface) or feature.kana or jaconv.hira2kata(word.surface)
            if word.surface == "何" and following in ("を", "が", "も", "か"):
                kana = "ナニ"
            elif feature.pos1 == "助詞" and word.surface in ("へ", "を"):
                kana = feature.pron
            elif kana.endswith("ハ") and (feature.pron or "").endswith("ワ"):
                kana = kana[:-1] + "ワ"
            is_ending = feature.pos1 in ("助動詞", "接尾辞") and feature.lemma not in ("だ", "です")
            continues = is_ending or word.surface in ("て", "で", "ちゃ", "ば") and feature.pos2 == "接続助詞"
            if previous.endswith("ッ") or continues and KANA.search(previous):
                words[-1] += kana
            else:
                words.append(kana)
        return " ".join(latin(word) if KANA.search(word) else word for word in words)

    return spell


@functools.cache
def chinese_speller():
    from pypinyin import lazy_pinyin, Style

    return lambda line: " ".join(" ".join(lazy_pinyin(line, style=Style.TONE)).split())


def tidy(text):
    """Swaps full-width punctuation for plain marks and fixes the spaces around it."""
    text = re.sub(r"([「『（])\s+", r"\1", text)
    text = re.sub(r"\s+([」』）])", r"\1", text)
    text = text.translate(str.maketrans("「」『』、。，！？（）：；・　", '""' "''" ",.,!?():; \u0020"))
    return " ".join(re.sub(r"\s+([,.!?:;])", r"\1", text).split())


def romanize(lines):
    kana_lines = sum(bool(KANA.search(line)) for line in lines)
    han_lines = sum(bool(HAN.search(line)) and not KANA.search(line) for line in lines)
    # A Chinese song can hold a stray kana, so one is not enough to call the song Japanese.
    japanese = kana_lines * 4 > han_lines

    def spell(line):
        if HANGUL.search(line):
            return HANGUL.sub(korean_word, line)
        if japanese or not HAN.search(line):
            return japanese_speller()(line)
        return chinese_speller()(line)

    return [tidy(spell(line)) if SCRIPT.search(line) else None for line in lines]


if __name__ == "__main__":
    json.dump(romanize(json.load(sys.stdin)), sys.stdout, ensure_ascii=False)
