"""The one rule: a name is never read off its spelling.

If there is no real pronunciation there is no clip, and the voice is never
asked. Nothing here calls OpenAI or Azure.
"""

import xml.etree.ElementTree as ET

import pytest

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
    markup = tts_generator.announcement_markup(
        'Ann & Bob <O"Neil>', "ˈæn", "History", "Arts & Sciences"
    )
    root = ET.fromstring(tts_generator.build_ssml(markup))
    text = "".join(root.itertext())
    assert 'Ann & Bob <O"Neil>' in text and "Arts & Sciences" in text
    phoneme = next(e for e in root.iter() if e.tag.endswith("phoneme"))
    assert phoneme.attrib["ph"] == "ˈæn"


def test_the_announcement_is_name_then_major_then_college():
    markup = tts_generator.announcement_markup("Pat Example", "ˈpæt", "Computer Science", "College of Engineering")
    assert markup.index("Pat Example") < markup.index("Computer Science") < markup.index("College of Engineering")
    assert "honors" not in markup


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
