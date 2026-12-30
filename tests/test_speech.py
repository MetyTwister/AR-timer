"""Tests for the spoken flight time (no espeak-ng or sound card needed).

A small Python script stands in for espeak-ng (text on stdin, WAV on stdout)
and another for aplay. Whether espeak-ng's Czech voice is understandable can
only be checked on the Pi.
"""

import io
import os
import struct
import sys
import tempfile
import time
import unittest
import wave
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from audio import AudioEngine, RaceSounds, wav_duration  # noqa: E402
from race import RaceEngine, RaceSettings  # noqa: E402
from speech import Announcer, czech_time, number_words  # noqa: E402
from test_audio import OK_PLAYER, SLOW_PLAYER, wait_for, write_wav  # noqa: E402
from test_race import FakeClock, at  # noqa: E402

PY = sys.executable

# Fake espeak-ng: reads the text, writes 0.1 s of silence as WAV whose header
# carries a bogus streaming length, like `espeak-ng --stdout` does.
FAKE_TTS = [PY, "-c", """
import io, struct, sys, wave
sys.stdin.read()
buf = io.BytesIO()
with wave.open(buf, "wb") as w:
    w.setnchannels(1); w.setsampwidth(2); w.setframerate(8000)
    w.writeframes(b"\\0\\0" * 800)
data = bytearray(buf.getvalue())
data[4:8] = data[40:44] = struct.pack("<I", 0x7FFFFFFF)
sys.stdout.buffer.write(bytes(data))
"""]
FAILING_TTS = [PY, "-c", "import sys; sys.stderr.write('cs: voice not found\\n'); sys.exit(1)"]
SLOW_TTS = [PY, "-c", "import time; time.sleep(5)"]


class CzechTimeTests(unittest.TestCase):
    def test_phrases(self):
        cases = {
            1000: "jedna sekunda",
            3000: "tři sekundy",
            5000: "pět sekund",
            21000: "dvacet jedna sekund",
            22000: "dvacet dvě sekundy",
            1500: "jedna celá pět sekundy",
            2340: "dvě celé třicet čtyři sekundy",
            12345: "dvanáct celých třicet pět sekundy",
            12050: "dvanáct celých nula pět sekundy",
            870: "nula celá osmdesát sedm sekundy",
            65430: "jedna minuta pět celých čtyřicet tři sekundy",
            120000: "dvě minuty",
            125000: "dvě minuty pět sekund",
            300000: "pět minut",
            0: "nula sekund",
        }
        for ms, text in cases.items():
            with self.subTest(ms=ms):
                self.assertEqual(czech_time(ms), text)

    def test_rounds_to_hundredths_like_the_display(self):
        self.assertEqual(czech_time(12344), "dvanáct celých třicet čtyři sekundy")
        self.assertEqual(czech_time(59999), "jedna minuta")

    def test_number_words(self):
        self.assertEqual(number_words(0), "nula")
        self.assertEqual(number_words(19), "devatenáct")
        self.assertEqual(number_words(99), "devadesát devět")
        self.assertEqual(number_words(245), "dvě stě čtyřicet pět")
        self.assertEqual(number_words(1440), "1440")


class WavDurationTests(unittest.TestCase):
    def test_ignores_placeholder_length_in_header(self):
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(8000)
            w.writeframes(b"\0\0" * 4000)
        data = bytearray(buf.getvalue())
        data[40:44] = struct.pack("<I", 0x7FFFFFFF)
        self.assertAlmostEqual(wav_duration(bytes(data)), 0.5)


class AudioSetup(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        write_wav(Path(self.tmp.name) / "finish.wav")
        write_wav(Path(self.tmp.name) / "gong.wav")
        self.closers = []

    def tearDown(self):
        for audio in self.closers:
            audio.close()
        self.tmp.cleanup()

    def audio(self, cmd=OK_PLAYER):
        audio = AudioEngine(Path(self.tmp.name), player_cmd=cmd)
        self.closers.append(audio)
        return audio


class QueueTests(AudioSetup):
    def speech_wav(self):
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(8000)
            w.writeframes(b"\0\0" * 800)
        return buf.getvalue()

    def test_queued_sound_waits_for_current_one(self):
        audio = self.audio(SLOW_PLAYER)
        audio.play("finish")
        self.assertTrue(wait_for(lambda: audio.status()["playing"]))
        self.assertTrue(audio.queue("announce", self.speech_wav(), if_generation=audio.generation))
        time.sleep(0.3)
        self.assertIsNotNone(audio._next)  # still waiting: finish is playing
        self.assertIsNone(audio.status()["last_error"])

    def test_queued_sound_plays_when_idle(self):
        audio = self.audio()
        self.assertTrue(audio.queue("announce", self.speech_wav(), if_generation=audio.generation))
        self.assertTrue(wait_for(lambda: audio.status()["last_ok"] == "announce"))

    def test_play_or_stop_drops_queued_sound(self):
        audio = self.audio(SLOW_PLAYER)
        audio.play("finish")
        audio.queue("announce", self.speech_wav(), if_generation=audio.generation)
        audio.play("gong")  # e.g. a new race started
        self.assertIsNone(audio._next)
        audio.queue("announce", self.speech_wav(), if_generation=audio.generation)
        audio.stop()
        self.assertIsNone(audio._next)

    def test_stale_generation_is_refused(self):
        audio = self.audio()
        generation = audio.generation
        audio.play("gong")
        self.assertFalse(audio.queue("announce", self.speech_wav(), if_generation=generation))

    def test_invalid_wav_is_refused(self):
        audio = self.audio()
        with self.assertLogs("audio", "WARNING"):
            self.assertFalse(audio.queue("announce", b"garbage", if_generation=audio.generation))


class AnnouncerTests(AudioSetup):
    def test_speaks_after_finish_sound(self):
        audio = self.audio()
        announcer = Announcer(audio, FAKE_TTS)
        self.assertTrue(announcer.available)
        audio.play("finish")
        self.assertTrue(announcer.announce(12345))
        self.assertTrue(wait_for(lambda: audio.status()["last_ok"] == "announce"))

    def test_new_sound_during_synthesis_cancels_announcement(self):
        audio = self.audio()
        announcer = Announcer(audio, FAKE_TTS)
        announcer.announce(12345)
        audio.stop()  # e.g. Start pressed right after the finish
        time.sleep(0.5)
        self.assertIsNone(audio._next)
        self.assertNotEqual(audio.status()["last_ok"], "announce")

    def test_missing_tts_disables_voice_only(self):
        audio = self.audio()
        with self.assertLogs("speech", "WARNING"):
            announcer = Announcer(audio, ["espeak-ng-that-does-not-exist"])
        self.assertFalse(announcer.available)
        self.assertIn("not found", announcer.status()["error"])
        self.assertFalse(announcer.announce(1000))
        self.assertTrue(audio.play("gong"))  # the other sounds still work

    def test_failing_tts_disables_voice(self):
        with self.assertLogs("speech", "WARNING"):
            announcer = Announcer(self.audio(), FAILING_TTS)
        self.assertIn("voice not found", announcer.error)

    def test_synthesis_timeout_is_logged_not_raised(self):
        audio = self.audio()
        announcer = Announcer(audio, SLOW_TTS, probe=False, timeout_s=0.3)
        with self.assertLogs("speech", "WARNING") as logs:
            announcer.announce(1000)
            self.assertTrue(wait_for(lambda: logs.output, timeout=3))
        self.assertIn("could not synthesise", logs.output[0])


class RaceAnnouncementTests(unittest.TestCase):
    class Recorder:
        def __init__(self):
            self.events = []

        def play(self, name):
            self.events.append(name)
            return True

        def stop(self):
            self.events.append("STOP")

        def announce(self, ms):
            self.events.append(("announce", ms))
            return True

    def run_race(self, finish_by_gate=True, **settings):
        clock = FakeClock()
        engine = RaceEngine(RaceSettings(start_mode="auto", countdown_s=0, **settings),
                            clock=clock, wall_clock=clock.wall)
        rec = self.Recorder()
        sounds = RaceSounds(engine, rec, announcer=rec)
        engine.start()
        sounds.update(engine.snapshot())
        if finish_by_gate:
            engine.on_gate(at(clock, 12.345))
        else:
            engine.stop()
        sounds.update(engine.snapshot())
        sounds.update(engine.snapshot())  # no repeat
        return rec.events

    def test_finish_announces_flight_time_after_finish_sound(self):
        self.assertEqual(self.run_race(), ["gong", "finish", ("announce", 12345)])

    def test_announcement_switched_off(self):
        self.assertEqual(self.run_race(announce_time=False), ["gong", "finish"])

    def test_no_announcement_when_stopped(self):
        self.assertEqual(self.run_race(finish_by_gate=False), ["gong"])

    def test_setting_default_and_validation(self):
        self.assertTrue(RaceSettings().announce_time)
        self.assertFalse(RaceSettings().updated({"announce_time": False}).announce_time)
        for bad in ("yes", 1, None):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                RaceSettings().updated({"announce_time": bad})


if __name__ == "__main__":
    unittest.main()
