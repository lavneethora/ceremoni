"""The one rule: a name is never read off its spelling.

If there is no real pronunciation there is no clip, and the voice is never
asked. Nothing here calls OpenAI or Azure.
"""

import io
import shutil
import xml.etree.ElementTree as ET

import pytest
from pydub import AudioSegment
from pydub.generators import Sine

from app.services import phonetic_converter, tts_generator
from app.services.phonetic_converter import _extract_ipa, _looks_like_ipa


def test_markup_cannot_be_built_without_a_pronunciation():
    for missing in ("", None):
        with pytest.raises(tts_generator.NoPronunciation):
            tts_generator.name_markup("Pat Example", missing)


@pytest.mark.parametrize("ipa", [None, "", "   "])
def test_an_announcement_without_a_pronunciation_never_reaches_the_voice(ipa, monkeypatch):
    def forbidden(markup):
        raise AssertionError("Azure was asked to read a name it had no pronunciation for")

    monkeypatch.setattr(tts_generator, "_speak", forbidden)
    with pytest.raises(tts_generator.NoPronunciation):
        tts_generator._generate_announcement_sync("Pat Example", ipa, "Biology", "College of Arts")
    with pytest.raises(tts_generator.NoPronunciation):
        tts_generator._generate_sync("Pat Example", ipa)


def test_names_and_majors_are_escaped_so_the_markup_stays_well_formed():
    name = tts_generator.name_markup('Ann & Bob <O"Neil>', "ˈæn")
    tail = tts_generator.tail_markup("History", "Arts & Sciences")
    for markup in (name, tail):
        root = ET.fromstring(tts_generator.build_ssml(markup))
        text = "".join(root.itertext())
        assert text in ('Ann & Bob <O"Neil>', "HistoryArts & Sciences")
    phoneme = next(e for e in ET.fromstring(tts_generator.build_ssml(name)).iter() if e.tag.endswith("phoneme"))
    assert phoneme.attrib["ph"] == "ˈæn"


def test_the_first_name_is_set_apart_with_a_slight_pause():
    markup = tts_generator.name_markup("Maria Huerta", "ˈmɑːriə ˈwɛrtə")
    root = ET.fromstring(tts_generator.build_ssml(markup))
    kinds = [e.tag.split("}")[-1] for e in root.iter() if e.tag.split("}")[-1] in ("phoneme", "break")]
    assert kinds == ["phoneme", "break", "phoneme"]
    phonemes = [e for e in root.iter() if e.tag.endswith("phoneme")]
    assert [(p.text, p.attrib["ph"]) for p in phonemes] == [("Maria", "ˈmɑːriə"), ("Huerta", "ˈwɛrtə")]


def test_everything_after_the_first_name_stays_together():
    markup = tts_generator.name_markup("Ana Maria Lopez", "ˈɑːnə məˈriə ˈloʊpɛz")
    phonemes = [e for e in ET.fromstring(tts_generator.build_ssml(markup)).iter() if e.tag.endswith("phoneme")]
    assert [(p.text, p.attrib["ph"]) for p in phonemes] == [("Ana", "ˈɑːnə"), ("Maria Lopez", "məˈriə ˈloʊpɛz")]


@pytest.mark.parametrize(
    "name, ipa",
    [
        ("Cher", "ˈʃɛr"),  # one word: nothing to set apart
        ("Maria Huerta", "ˈmɑːriəˈwɛrtə"),  # sounds not split per word: left as heard
        ("Maria Huerta", "ˈmɑːriə ˈwɛr tə"),  # more runs than words: left as heard
    ],
)
def test_a_name_whose_sounds_do_not_line_up_with_its_words_is_left_alone(name, ipa):
    markup = tts_generator.name_markup(name, ipa)
    assert "<break" not in markup and markup.count("<phoneme") == 1


@pytest.mark.parametrize(
    "major, college, expected",
    [
        ("Computer Science", "College of Engineering", "Computer Science<break time=\"250ms\"/>College of Engineering"),
        ("Computer Science", None, "Computer Science"),
        (None, "College of Engineering", "College of Engineering"),
        (None, None, None),
    ],
)
def test_what_follows_the_name_is_the_major_then_the_college(major, college, expected):
    assert tts_generator.tail_markup(major, college) == expected


def test_the_announcement_says_the_name_first_then_the_rest_and_never_the_honors(monkeypatch):
    spoken = []
    monkeypatch.setattr(tts_generator, "_speak", lambda markup: spoken.append(markup) or b"mp3")
    monkeypatch.setattr(tts_generator, "_join", lambda name, tail: name + tail)

    tts_generator._generate_announcement_sync("Pat Example", "ˈpæt", "Computer Science", "College of Engineering")

    assert "Pat Example" in spoken[0] and "Computer Science" not in spoken[0]
    assert "Computer Science" in spoken[1] and "College of Engineering" in spoken[1]
    assert not any("honors" in markup for markup in spoken)


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
def test_only_the_name_is_slowed_down():
    def tone(ms):
        buf = io.BytesIO()
        Sine(300).to_audio_segment(duration=ms).export(buf, format="mp3", bitrate="32k")
        return buf.getvalue()

    def length(mp3):
        return len(AudioSegment.from_file(io.BytesIO(mp3), format="mp3"))

    name, tail = tone(2000), tone(3000)
    joined = tts_generator._join(name, tail)

    slowed_name = 2000 / tts_generator.NAME_TEMPO
    expected = slowed_name + tts_generator.PAUSE_AFTER_NAME_MS + 3000
    assert abs(length(joined) - expected) < 250  # the rest keeps its own length
    assert length(joined) > 2000 + tts_generator.PAUSE_AFTER_NAME_MS + 3000 + 300  # and the name is longer


def test_stress_marks_survive_cleaning_but_stray_delimiters_do_not():
    assert tts_generator.clean_ipa("/ˈlʌvniːt ˈhɔːrə/") == "ˈlʌvniːt ˈhɔːrə"
    assert tts_generator.clean_ipa("[ˈpæt]") == "ˈpæt"


@pytest.mark.parametrize(
    "text, ok",
    [
        ("ˈlʌvniːt ˈhɔːrə", True),
        ("ˈpriːjə", True),
        ('{"audio_data": "placeholder_for_audio_data"}', False),
        ("The IPA transcription is", False),
        ("Pat Example", False),  # a spelling, not a pronunciation
        ("ˈpæt ɡ", True),  # Azure's ɡ (U+0261) is allowed
        ("ˈpæt g", False),  # the ASCII g is not
        ("ˈ" * 81, False),  # longer than any name
        ("", False),
    ],
)
def test_only_symbols_azure_can_speak_count_as_ipa(text, ok):
    assert _looks_like_ipa(text) is ok


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("ˈpriːjə", "ˈpriːjə"),
        ("/ˈpriːjə/", "ˈpriːjə"),
        ("[ˈpriːjə]", "ˈpriːjə"),
        ("The IPA transcription is: ˈpriːjə", "ˈpriːjə"),
        ("Here you go.\nˈpriːjə", "ˈpriːjə"),
        ("Dˈeɪv", "dˈeɪv"),  # a capital from name-writing habit
        ("I cannot transcribe that", ""),
        ("", ""),
    ],
)
def test_the_answer_is_pulled_out_of_a_chatty_response(raw, expected):
    assert _extract_ipa(raw) == expected


@pytest.fixture
def readings(monkeypatch):
    """Three readings of one recording, in the order given, with no model calls."""

    def feed(*answers):
        queue = list(answers)
        monkeypatch.setattr(phonetic_converter, "_one_reading", lambda payloads, context: queue.pop(0))
        monkeypatch.setattr(phonetic_converter, "_regroup", lambda name, ipa: ipa)

    return feed


def test_the_majority_reading_wins(readings):
    readings("ˈpriːjə ˈtɛst", "ʒʊl bədʒ", "ˈpriːjə ˈtɛst")
    assert phonetic_converter._to_ipa_sync(b"not audio", "Priya Test") == "ˈpriːjə ˈtɛst"


def test_the_same_sounds_spaced_differently_vote_together(readings):
    readings("ˈtɛst nɛm", "ˈtɛstnɛm", "ˈwʌn")
    # Two of three agree on the sounds, and the spelling with one run per
    # word of the name is the one kept.
    assert phonetic_converter._to_ipa_sync(b"not audio", "Tes Name") == "ˈtɛst nɛm"


def test_when_every_reading_fails_the_answer_is_empty_never_a_guess(readings):
    readings("", "", "")
    assert phonetic_converter._to_ipa_sync(b"not audio", "Priya Test") == ""


def test_one_good_reading_is_enough_when_the_others_fail(readings):
    readings("", "ˈpriːjə", "")
    assert phonetic_converter._to_ipa_sync(b"not audio", "Priya") == "ˈpriːjə"
