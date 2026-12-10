"""Tests for the sound effects (no sound card needed).

* ``RaceSounds`` (which sound, when) runs against the real race engine with a
  fake clock and a recording player.
* ``AudioEngine`` runs with a fake player command instead of aplay, to check
  preloading, interruption and sound card failures.
* A threaded test checks that a slow or broken player cannot delay timing.

Real playback on the Pi's USB sound card is NOT tested here.
"""

import os
import struct
import sys
import tempfile
import threading
import time
import unittest
import wave
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from audio import AudioEngine, RaceSounds, load_sounds  # noqa: E402
from race import FINISHED, RUNNING, RaceEngine, RaceSettings  # noqa: E402
from test_race import S, FakeClock, at  # noqa: E402


class RecordingPlayer:
    def __init__(self):
        self.events = []

    def play(self, name):
        self.events.append(name)
        return True

    def stop(self):
        self.events.append("STOP")


def make(**settings):
    settings.setdefault("start_mode", "auto")
    clock = FakeClock()
    engine = RaceEngine(RaceSettings(**settings), clock=clock, wall_clock=clock.wall)
    player = RecordingPlayer()
    return engine, clock, player, RaceSounds(engine, player)


def run_until(engine, clock, sounds, end_s, step_s=0.01):
    """Advance the fake clock like the scheduler + sound watcher would."""
    t = (clock.now - 1000 * S) / S
    while t <= end_s + 1e-9:
        clock.set(1000 + t)
        engine.tick()
        sounds.update(engine.snapshot())
        t = round(t + step_s, 6)


class CountdownSoundTests(unittest.TestCase):
    def test_five_second_countdown(self):
        engine, clock, player, sounds = make(countdown_s=5)
        engine.start()
        run_until(engine, clock, sounds, 6)
        self.assertEqual(player.events,
                         ["count_5", "count_4", "count_3", "count_2", "count_1", "gong"])

    def test_three_second_countdown(self):
        engine, clock, player, sounds = make(countdown_s=3)
        engine.start()
        run_until(engine, clock, sounds, 4)
        self.assertEqual(player.events, ["count_3", "count_2", "count_1", "gong"])

    def test_ticks_are_due_on_whole_seconds(self):
        engine, clock, player, sounds = make(countdown_s=3)
        engine.start()
        self.assertAlmostEqual(sounds.update(engine.snapshot()), 1.0)  # "3" now, "2" in 1 s
        clock.set(1000 + 1.2)  # watcher woke 200 ms late: still within tolerance
        self.assertAlmostEqual(sounds.update(engine.snapshot()), 0.8)
        self.assertEqual(player.events, ["count_3", "count_2"])

    def test_late_watcher_skips_ticks_instead_of_playing_them_late(self):
        engine, clock, player, sounds = make(countdown_s=5)
        engine.start()
        sounds.update(engine.snapshot())
        clock.set(1000 + 2.5)  # watcher was stalled for 2.5 s
        sounds.update(engine.snapshot())
        clock.set(1000 + 3.0)
        sounds.update(engine.snapshot())
        self.assertEqual(player.events, ["count_5", "count_2"])

    def test_fractional_countdown_starts_on_next_whole_second(self):
        engine, clock, player, sounds = make(countdown_s=2.5)
        engine.start()
        run_until(engine, clock, sounds, 3)
        self.assertEqual(player.events, ["count_2", "count_1", "gong"])

    def test_zero_countdown_plays_only_gong(self):
        engine, clock, player, sounds = make(countdown_s=0)
        engine.start()
        sounds.update(engine.snapshot())
        self.assertEqual(player.events, ["gong"])


class GongTests(unittest.TestCase):
    def test_gate_mode_gong_once_at_zero_not_on_start_passage(self):
        engine, clock, player, sounds = make(start_mode="gate", countdown_s=3, min_lap_s=1)
        engine.start()
        run_until(engine, clock, sounds, 3.5)
        self.assertEqual(engine.snapshot()["state"], "armed")
        engine.on_gate(at(clock, 4))  # start passage
        sounds.update(engine.snapshot())
        self.assertEqual(engine.state, RUNNING)
        self.assertEqual(player.events.count("gong"), 1)

    def test_passage_at_countdown_end_gives_one_gong(self):
        # Gate passage a few ms before / after zero, processed in either order.
        for passage_s, tick_first in ((2.998, False), (2.998, True), (3.001, True), (3.001, False)):
            with self.subTest(passage_s=passage_s, tick_first=tick_first):
                engine, clock, player, sounds = make(start_mode="gate", countdown_s=3, min_lap_s=1)
                engine.start()
                run_until(engine, clock, sounds, 2.99)
                clock.set(1000 + 3.002)
                if tick_first:
                    engine.tick()
                    sounds.update(engine.snapshot())
                engine.on_gate(at(clock, passage_s))
                sounds.update(engine.snapshot())
                engine.tick()
                run_until(engine, clock, sounds, 5)
                self.assertEqual(player.events, ["count_3", "count_2", "count_1", "gong"])

    def test_passages_during_countdown_do_not_change_sounds(self):
        engine, clock, player, sounds = make(start_mode="gate", countdown_s=3, min_lap_s=0.5)
        engine.start()
        run_until(engine, clock, sounds, 1.2)
        engine.on_gate(at(clock, 1.2))  # ignored by the race engine
        run_until(engine, clock, sounds, 4)
        self.assertEqual(player.events, ["count_3", "count_2", "count_1", "gong"])


class CancelRestartTests(unittest.TestCase):
    def test_stop_during_countdown_silences_and_skips_gong(self):
        engine, clock, player, sounds = make(countdown_s=5)
        engine.start()
        run_until(engine, clock, sounds, 2.5)
        engine.stop()
        run_until(engine, clock, sounds, 8)
        self.assertEqual(player.events, ["count_5", "count_4", "count_3", "STOP"])

    def test_stop_while_armed_silences(self):
        engine, clock, player, sounds = make(start_mode="gate", countdown_s=1)
        engine.start()
        run_until(engine, clock, sounds, 1.1)
        engine.stop()
        sounds.update(engine.snapshot())
        self.assertEqual(player.events, ["count_1", "gong", "STOP"])

    def test_restart_plays_a_fresh_countdown(self):
        engine, clock, player, sounds = make(countdown_s=3)
        engine.start()
        run_until(engine, clock, sounds, 1.5)
        engine.stop()
        sounds.update(engine.snapshot())
        engine.start()  # restarted at t=1.5
        run_until(engine, clock, sounds, 5)
        self.assertEqual(player.events, ["count_3", "count_2", "STOP",
                                         "count_3", "count_2", "count_1", "gong"])

    def test_quick_restart_unseen_by_watcher_ignores_old_countdown(self):
        engine, clock, player, sounds = make(countdown_s=3)
        engine.start()
        run_until(engine, clock, sounds, 2.5)  # old countdown is at "1"
        engine.stop()
        engine.start()  # the watcher never sees the IDLE in between
        run_until(engine, clock, sounds, 6)
        self.assertEqual(player.events, ["count_3", "count_2", "count_1",
                                         "count_3", "count_2", "count_1", "gong"])

    def test_watcher_started_mid_race_announces_nothing(self):
        engine, clock, player, _ = make(countdown_s=0)
        engine.start()
        sounds = RaceSounds(engine, player)
        sounds.update(engine.snapshot())
        self.assertEqual(player.events, [])


class FinishSoundTests(unittest.TestCase):
    def test_finish_sound_once(self):
        engine, clock, player, sounds = make(countdown_s=0)
        engine.start()
        sounds.update(engine.snapshot())
        engine.on_gate(at(clock, 10))
        sounds.update(engine.snapshot())
        engine.on_gate(at(clock, 20))  # ignored: race finished
        sounds.update(engine.snapshot())
        self.assertEqual(engine.state, FINISHED)
        self.assertEqual(player.events, ["gong", "finish"])

    def test_no_finish_sound_when_stopped_or_time_limit(self):
        engine, clock, player, sounds = make(countdown_s=0, max_duration_s=5)
        engine.start()
        sounds.update(engine.snapshot())
        run_until(engine, clock, sounds, 6)
        self.assertEqual(engine.snapshot()["finish_reason"], "time_limit")
        engine.start()
        sounds.update(engine.snapshot())
        engine.stop()
        sounds.update(engine.snapshot())
        self.assertEqual(player.events, ["gong", "gong"])


# --------------------------------------------------------------- AudioEngine

def write_wav(path, seconds=0.05):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        w.writeframes(struct.pack("<h", 0) * int(8000 * seconds))


PY = sys.executable
OK_PLAYER = [PY, "-c", "import sys; sys.stdin.buffer.read()"]
SLOW_PLAYER = [PY, "-c", "import sys, time; sys.stdin.buffer.read(); time.sleep(30)"]
UNPLUGGED_PLAYER = [PY, "-c", "import sys; sys.stdin.buffer.read(); "
                    "sys.stderr.write('aplay: main:850: audio open error: No such device\\n'); "
                    "sys.exit(1)"]


def wait_for(predicate, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.01)
    return False


class AudioEngineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        write_wav(self.dir / "gong.wav")
        write_wav(self.dir / "count_1.wav")
        (self.dir / "broken.wav").write_bytes(b"not a wav file")
        self.engines = []

    def tearDown(self):
        for engine in self.engines:
            engine.close()
        self.tmp.cleanup()

    def engine(self, cmd):
        engine = AudioEngine(self.dir, player_cmd=cmd)
        self.engines.append(engine)
        return engine

    def test_sounds_preloaded_and_bad_files_skipped(self):
        with self.assertLogs("audio", "WARNING") as logs:
            sounds = load_sounds(self.dir)
        self.assertEqual(sorted(sounds), ["count_1", "gong"])
        self.assertTrue(sounds["gong"][0].startswith(b"RIFF"))
        self.assertIn("broken.wav", logs.output[0])

    def test_plays_from_memory(self):
        audio = self.engine(OK_PLAYER)
        (self.dir / "gong.wav").unlink()  # already in memory
        self.assertTrue(audio.play("gong"))
        self.assertTrue(wait_for(lambda: audio.status()["last_ok"] == "gong"))
        self.assertIsNone(audio.status()["last_error"])

    def test_unknown_sound_is_silently_skipped(self):
        audio = self.engine(OK_PLAYER)
        self.assertFalse(audio.play("count_9"))

    def test_unplugged_sound_card_is_logged_not_raised(self):
        audio = self.engine(UNPLUGGED_PLAYER)
        with self.assertLogs("audio", "WARNING") as logs:
            self.assertTrue(audio.play("gong"))
            self.assertTrue(wait_for(lambda: audio.status()["last_error"]))
        self.assertIn("audio open error", audio.status()["last_error"])
        self.assertIn("playing 'gong'", logs.output[0])
        # Still usable afterwards (e.g. card plugged back in).
        self.assertTrue(audio.play("count_1"))

    def test_new_sound_interrupts_current_without_error(self):
        audio = self.engine(SLOW_PLAYER)
        audio.play("count_1")
        self.assertTrue(wait_for(lambda: audio.status()["playing"]))
        started = time.monotonic()
        audio.play("gong")
        audio.stop()
        self.assertTrue(wait_for(lambda: not audio.status()["playing"]))
        self.assertLess(time.monotonic() - started, 2)
        self.assertIsNone(audio.status()["last_error"])

    def test_play_never_blocks(self):
        audio = self.engine(SLOW_PLAYER)
        started = time.monotonic()
        for _ in range(20):
            audio.play("gong")
        self.assertLess(time.monotonic() - started, 0.5)

    def test_missing_player_disables_audio(self):
        audio = AudioEngine(self.dir, player_cmd=[])
        self.assertFalse(audio.available)
        self.assertFalse(audio.play("gong"))
        self.assertIn("aplay", audio.status()["error"])

    def test_missing_sound_folder_disables_audio(self):
        audio = AudioEngine(self.dir / "nope", player_cmd=OK_PLAYER)
        self.assertFalse(audio.available)


class TimingIndependenceTests(unittest.TestCase):
    """Real clock and threads: a stuck player must not touch gate timing."""

    def test_blocking_player_does_not_delay_gate_or_change_times(self):
        class StuckPlayer:
            def play(self, name):
                time.sleep(2)  # far worse than aplay could ever be
                return True

            def stop(self):
                time.sleep(2)

        engine = RaceEngine(RaceSettings(start_mode="gate", countdown_s=0, min_lap_s=0.1))
        stop = threading.Event()
        watcher = threading.Thread(target=RaceSounds(engine, StuckPlayer()).run,
                                   args=(stop,), daemon=True)
        watcher.start()
        try:
            engine.start()
            time.sleep(0.1)  # the watcher is now stuck inside play("gong")
            t0 = time.monotonic_ns()
            started = time.monotonic()
            self.assertEqual(engine.on_gate(t0), "start")
            self.assertEqual(engine.on_gate(t0 + 1_234_567_000), "finish")
            self.assertLess(time.monotonic() - started, 0.05)
            self.assertEqual(engine.snapshot()["laps"][0]["lap_ms"], 1235)
        finally:
            stop.set()

    def test_watcher_thread_plays_countdown_on_time(self):
        played = []

        class TimedPlayer:
            def play(self, name):
                played.append((name, time.monotonic()))
                return True

            def stop(self):
                pass

        engine = RaceEngine(RaceSettings(start_mode="auto", countdown_s=2))
        stop = threading.Event()
        def run_scheduler():  # same loop as app.run_scheduler
            while not stop.is_set():
                engine.tick()
                engine.wait_for_next_deadline(0.05)

        scheduler = threading.Thread(target=run_scheduler, daemon=True)
        watcher = threading.Thread(target=RaceSounds(engine, TimedPlayer()).run,
                                   args=(stop,), daemon=True)
        scheduler.start()
        watcher.start()
        try:
            started = time.monotonic()
            engine.start()
            self.assertTrue(wait_for(lambda: len(played) == 3, timeout=4))
        finally:
            stop.set()
        self.assertEqual([name for name, _ in played], ["count_2", "count_1", "gong"])
        for (_, t), expected in zip(played, (0.0, 1.0, 2.0)):
            self.assertAlmostEqual(t - started, expected, delta=0.1)


if __name__ == "__main__":
    unittest.main()
