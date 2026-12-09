import asyncio
import io
import subprocess
from xml.sax.saxutils import escape, quoteattr

import azure.cognitiveservices.speech as speechsdk
from pydub import AudioSegment
from pydub.silence import detect_leading_silence

from app.config import settings

SSML_OPEN = '<speak version="1.0" xmlns="http://www.w3.org/2001/10/synthesis" xml:lang="en-US">'


# The voice ignores a speed setting on a name it is given the sounds for, so
# the name is slowed after it is spoken. 1.0 is the old speed, 0.8 is 20%
# slower. The major and the college are left as they were.
NAME_TEMPO = 0.8
# A slight pause after the first name, before the rest of it. It is said at
# normal speed and then slowed with the name, so it ends up a little longer.
NAME_WORD_PAUSE_MS = 120
PAUSE_AFTER_NAME_MS = 250  # plus a little breathing room kept at each cut, so about a third of a second
_KEEP_MS = 40


class NoPronunciation(Exception):
    """We have no recorded pronunciation for this name, so we will not say it.

    There is deliberately no spelling-based fallback anywhere in this module.
    Reading a name off its spelling is the failure this system exists to
    prevent, and when it happened silently it reached three ceremonies
    unnoticed. A name we cannot pronounce is reported as "recording could not
    be processed" and a human deals with it.
    """


def clean_ipa(ipa: str) -> str:
    # Strip stray delimiters. Stress marks (ˈ primary, ˌ secondary) are kept:
    # Azure uses them to decide which syllable to lean on, and without them
    # every name comes out flat, which is most of what made these sound robotic.
    for ch in "[]/()" ".'\"":
        ipa = ipa.replace(ch, "")
    return ipa.strip()


def name_markup(name: str, ipa: str) -> str:
    """The name wrapped in the pronunciation taken from its recording.

    IPA is not optional and there is no branch for its absence. One used to
    exist and returned the bare name, which Azure then read off its spelling.
    Callers raise before reaching here; this raises too, so the spelling path
    is not in the codebase to be reintroduced by a future caller.
    """
    if not ipa:
        raise NoPronunciation("Recording could not be processed: no pronunciation available")

    def tag(text: str, sounds: str) -> str:
        return f"<phoneme alphabet=\"ipa\" ph={quoteattr(sounds)}>{escape(text)}</phoneme>"

    words, sounds = name.split(), ipa.split()
    if len(words) >= 2 and len(words) == len(sounds):
        # The recording gave one run of sounds per word, so the first name can
        # be set apart. Anything else is left exactly as it was heard.
        return (
            tag(words[0], sounds[0])
            + f'<break time="{NAME_WORD_PAUSE_MS}ms"/>'
            + tag(" ".join(words[1:]), " ".join(sounds[1:]))
        )
    return tag(name, ipa)


def tail_markup(major: str | None, college: str | None) -> str | None:
    """What follows the name: the major, a short pause, then the college."""
    parts = []
    if major:
        parts.append(escape(major))
    if college:
        parts.append(('<break time="250ms"/>' if parts else "") + escape(college))
    return "".join(parts) or None


def build_ssml(inner: str) -> str:
    return f'{SSML_OPEN}<voice name="{settings.tts_voice}">{inner}</voice></speak>'


def _speak(markup: str | None) -> bytes:
    if not markup:
        raise NoPronunciation("Recording could not be processed")

    speech_config = speechsdk.SpeechConfig(
        subscription=settings.azure_speech_key,
        region=settings.azure_speech_region,
    )
    speech_config.set_speech_synthesis_output_format(
        speechsdk.SpeechSynthesisOutputFormat.Audio16Khz32KBitRateMonoMp3
    )
    synthesizer = speechsdk.SpeechSynthesizer(speech_config=speech_config, audio_config=None)

    result = synthesizer.speak_ssml_async(build_ssml(markup)).get()
    if result.reason == speechsdk.ResultReason.SynthesizingAudioCompleted:
        return result.audio_data

    cancellation = result.cancellation_details
    raise NoPronunciation(
        f"Recording could not be processed: Azure rejected it ({cancellation.error_details})"
    )


async def generate_tts(name: str, ipa: str | None = None) -> bytes:
    return await asyncio.to_thread(_generate_sync, name, ipa)


def _generate_sync(name: str, ipa: str | None = None) -> bytes:
    cleaned = clean_ipa(ipa) if ipa else None
    if not cleaned:
        raise NoPronunciation("Recording could not be processed: no pronunciation available")
    print(f"  IPA for TTS: {cleaned}")
    return _speak(name_markup(name, cleaned))


async def generate_announcement(
    name: str, ipa: str | None, major: str | None, college: str | None
) -> bytes:
    """One clip: the name (with its recorded IPA), then the major, then the college."""
    return await asyncio.to_thread(_generate_announcement_sync, name, ipa, major, college)


def _generate_announcement_sync(
    name: str, ipa: str | None, major: str | None, college: str | None
) -> bytes:
    cleaned = clean_ipa(ipa) if ipa else None
    if not cleaned:
        raise NoPronunciation("Recording could not be processed: no pronunciation available")
    name_audio = _speak(name_markup(name, cleaned))
    tail = tail_markup(major, college)
    if not tail:
        return _slow(name_audio, NAME_TEMPO)  # no pause to trim, nothing follows
    return _join(name_audio, _speak(tail))


def _slow(mp3: bytes, tempo: float) -> bytes:
    """The same audio at another speed and the same pitch."""
    done = subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-i", "pipe:0", "-filter:a", f"atempo={tempo}",
         "-f", "mp3", "-b:a", "32k", "pipe:1"],
        input=mp3, capture_output=True, timeout=60,
    )
    if done.returncode != 0 or not done.stdout:
        raise RuntimeError("Could not slow the name down: " + done.stderr.decode(errors="replace")[:200])
    return done.stdout


def _trim(clip: AudioSegment) -> AudioSegment:
    """Cut the silence off both ends. A clip spoken on its own comes with
    about a second of quiet after it, which is a long gap in the middle of
    an announcement."""
    start = detect_leading_silence(clip, silence_threshold=-45)
    end = detect_leading_silence(clip.reverse(), silence_threshold=-45)
    return clip[max(start - _KEEP_MS, 0): len(clip) - max(end - _KEEP_MS, 0)]


def _join(name_mp3: bytes, tail_mp3: bytes) -> bytes:
    """The slowed name, a pause, then the rest, as one clip."""
    name = _trim(AudioSegment.from_file(io.BytesIO(_slow(name_mp3, NAME_TEMPO)), format="mp3"))
    tail = _trim(AudioSegment.from_file(io.BytesIO(tail_mp3), format="mp3"))
    out = io.BytesIO()
    (name + AudioSegment.silent(PAUSE_AFTER_NAME_MS) + tail).export(out, format="mp3", bitrate="32k")
    return out.getvalue()
