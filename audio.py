"""Server-side sound effects, played on the Pi's ALSA output (USB sound card).

Two parts, both kept out of the race engine and the web UI:

  * ``AudioEngine`` - plays preloaded WAV files with ``aplay`` (alsa-utils,
    preinstalled on Raspberry Pi OS). Files are read into memory once at start-up
    and piped to aplay's stdin, so nothing is read from disk when a sound plays.
    ``play()`` never blocks: one small worker thread starts aplay and feeds it.
    Only one sound plays at a time and the newest request wins, so a gong
    interrupts a countdown tick and ``stop()`` silences everything at once.

  * ``RaceSounds`` - decides *which* sound to play *when*. It watches the race
    engine through its public API (``wait_for_change`` / ``snapshot``), exactly
    like a browser's SSE stream does. The engine knows nothing about audio, the
    GPIO thread never touches audio, and no audio work happens while the engine
    lock is held, so sound can never delay or change a gate timestamp.

Sound files (see sounds/README.md): ``count_<N>.wav`` is played when N seconds
of the countdown are left, ``gong.wav`` when the countdown reaches zero,
``finish.wav`` when the plane crosses the finish. A missing file is silence.
"""

from __future__ import annotations

import io
import logging
import shutil
import subprocess
import threading
import wave
from pathlib import Path
from typing import Optional, Sequence

from race import ARMED, COUNTDOWN, FINISH_GATE, FINISHED, IDLE, PAUSED, RUNNING

log = logging.getLogger(__name__)

MAX_SOUND_BYTES = 8 * 1024 * 1024  # a Pi Zero has 512 MB RAM; refuse huge files

SOUND_GONG = "gong"
SOUND_FINISH = "finish"


def countdown_sound(seconds_left: int) -> str:
    return f"count_{seconds_left}"


def load_sounds(directory: Path) -> dict[str, tuple[bytes, float]]:
    """Read every ``*.wav`` in ``directory`` into memory: name -> (bytes, seconds).

    Files that are not valid PCM WAV are skipped with a warning, so one bad file
    cannot disable the other sounds.
    """
    sounds: dict[str, tuple[bytes, float]] = {}
    if not directory.is_dir():
        log.warning("Audio: sound folder %s not found", directory)
        return sounds
    for path in sorted(directory.glob("*.wav")):
        try:
            if path.stat().st_size > MAX_SOUND_BYTES:
                raise ValueError(f"larger than {MAX_SOUND_BYTES // 1024 // 1024} MB")
            data = path.read_bytes()
            with wave.open(io.BytesIO(data)) as wav:
                duration = wav.getnframes() / wav.getframerate()
        except (OSError, EOFError, ValueError, wave.Error) as exc:
            log.warning("Audio: skipping %s: %s (use 16-bit PCM WAV)", path.name, exc)
            continue
        sounds[path.stem] = (data, duration)
    return sounds


class AudioEngine:
    """Plays preloaded sounds through aplay without ever blocking the caller."""

    def __init__(
        self,
        sound_dir: Path,
        *,
        device: Optional[str] = None,
        buffer_ms: int = 100,
        player_cmd: Optional[Sequence[str]] = None,
    ):
        self.device = device
        self._sounds = load_sounds(sound_dir)
        self._cond = threading.Condition(threading.Lock())
        self._pending: Optional[str] = None
        self._proc: Optional[subprocess.Popen] = None
        self._cancelled: Optional[subprocess.Popen] = None
        self._closed = False
        self._last_error: Optional[str] = None
        self._last_ok: Optional[str] = None
        self.error: Optional[str] = None

        if player_cmd is None:
            player_cmd = self._aplay_cmd(device, buffer_ms)
        self._cmd = list(player_cmd) if player_cmd else []

        if not self._cmd:
            self.error = "aplay not found (install alsa-utils)"
        elif not self._sounds:
            self.error = f"no WAV files in {sound_dir}"
        if self.error:
            log.warning("Audio disabled: %s", self.error)
            return

        log.info("Audio: %d sound(s) loaded (%s), device %s", len(self._sounds),
                 ", ".join(sorted(self._sounds)), device or "ALSA default")
        self._worker = threading.Thread(target=self._run, name="audio", daemon=True)
        self._worker.start()

    @staticmethod
    def _aplay_cmd(device: Optional[str], buffer_ms: int) -> list[str]:
        aplay = shutil.which("aplay")
        if aplay is None:
            return []
        cmd = [aplay, "-q", "-t", "wav", f"--buffer-time={int(buffer_ms * 1000)}"]
        if device:
            cmd += ["-D", device]
        cmd.append("-")  # WAV data comes from stdin (already in memory)
        # Lower CPU priority than the timer, so on the single-core Pi Zero
        # aplay can never delay the GPIO callback. Audio needs very little CPU.
        nice = shutil.which("nice")
        return [nice, "-n", "10", *cmd] if nice else cmd

    # ------------------------------------------------------------------ public

    @property
    def available(self) -> bool:
        return self.error is None

    def has(self, name: str) -> bool:
        return name in self._sounds

    def play(self, name: str) -> bool:
        """Play ``name`` now, interrupting any current sound. Never blocks."""
        if not self.available or name not in self._sounds:
            return False
        with self._cond:
            if self._closed:
                return False
            self._pending = name
            self._kill_current()
            self._cond.notify()
        return True

    def stop(self) -> None:
        """Silence the current sound and drop any pending one."""
        with self._cond:
            self._pending = None
            self._kill_current()

    def close(self) -> None:
        with self._cond:
            self._closed = True
            self._pending = None
            self._kill_current()
            self._cond.notify()

    def status(self) -> dict:
        with self._cond:
            return {
                "available": self.available,
                "error": self.error,
                "device": self.device or "default",
                "sounds": sorted(self._sounds),
                "playing": self._proc is not None,
                "last_error": self._last_error,
                "last_ok": self._last_ok,
            }

    # --------------------------------------------------------------- internals

    def _kill_current(self) -> None:  # call with self._cond held
        if self._proc is not None and self._proc.poll() is None:
            self._cancelled = self._proc
            try:
                self._proc.kill()
            except OSError:
                pass

    def _run(self) -> None:
        while True:
            with self._cond:
                self._cond.wait_for(lambda: self._closed or self._pending is not None)
                if self._closed:
                    return
                name, self._pending = self._pending, None
                data, duration = self._sounds[name]
                try:
                    # Started under the lock so stop()/play() can always kill it.
                    proc = subprocess.Popen(self._cmd, stdin=subprocess.PIPE,
                                            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
                except OSError as exc:
                    self._fail(name, f"cannot start player: {exc}")
                    continue
                self._proc = proc
            self._feed(name, proc, data, duration)

    def _feed(self, name: str, proc: subprocess.Popen, data: bytes, duration: float) -> None:
        """Pipe the sound to aplay and wait for it (worker thread only)."""
        stderr = b""
        try:
            # Generous timeout: a hung sound card must not stall later sounds.
            _, stderr = proc.communicate(input=data, timeout=duration + 5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            stderr = b"timed out - sound card not responding"
        except Exception as exc:  # never let the audio thread die
            proc.kill()
            try:
                proc.wait(timeout=2)
            except Exception:
                pass
            stderr = str(exc).encode()
        with self._cond:
            self._proc = None
            if self._cancelled is proc:  # interrupted on purpose
                self._cancelled = None
                return
            if proc.returncode == 0:
                self._last_ok = name
                self._last_error = None
                return
            detail = (stderr or b"").decode("utf-8", "replace").strip().splitlines()
            self._fail(name, f"player exit {proc.returncode}: "
                             f"{detail[-1] if detail else 'no error message'}")

    def _fail(self, name: str, detail: str) -> None:  # call with self._cond held
        self._last_error = f"{name}: {detail}"
        log.warning("Audio: playing '%s' on %s failed (%s). Check the USB sound card "
                    "and AUDIO_DEVICE in app.py.", name, self.device or "ALSA default", detail)


class RaceSounds:
    """Turns race state changes into sounds. Watches the engine like an SSE client.

    Rules (per race, keyed by ``race_id`` so stale events of an earlier
    countdown can never play):
      * countdown: ``count_<N>`` once when N seconds are left; a tick that would
        come more than ``late_ms`` late is skipped rather than played late;
      * the countdown is over (armed or running): ``gong`` exactly once;
      * finished by a gate passage: ``finish`` exactly once;
      * stopped during the countdown or while armed: silence immediately.
    """

    IDLE_WAIT_S = 1.0

    def __init__(self, engine, audio, *, late_ms: int = 300):
        self._engine = engine
        self._audio = audio
        self._late_ms = late_ms
        snap = engine.snapshot(include_laps=False)
        # A race already in progress when we start is not announced.
        self._race_id = snap["race_id"]
        self._state = snap["state"]
        self._last_tick: Optional[int] = None
        self._gong_done = True
        self._finish_done = True

    def run(self, stop: threading.Event) -> None:
        version = None
        timeout = self.IDLE_WAIT_S
        while not stop.is_set():
            try:
                version = self._engine.wait_for_change(version, timeout)
                wait = self.update(self._engine.snapshot())
            except Exception:  # sound must never take anything else down
                log.exception("Race sound watcher error")
                wait = None
            timeout = self.IDLE_WAIT_S if wait is None else min(max(wait, 0.005), self.IDLE_WAIT_S)

    def update(self, snap: dict) -> Optional[float]:
        """Apply one race snapshot; return seconds until the next tick is due."""
        race_id, state = snap["race_id"], snap["state"]
        if race_id != self._race_id:  # a new race: forget everything about the old one
            self._race_id = race_id
            self._last_tick = None
            self._gong_done = False
            self._finish_done = False
        previous, self._state = self._state, state

        if state == COUNTDOWN:
            remaining = snap["countdown_remaining_ms"] or 0
            seconds_left = -(-remaining // 1000)  # ceil
            if seconds_left < 1:
                return 0.02  # the scheduler is about to end the countdown
            if seconds_left != self._last_tick:
                self._last_tick = seconds_left
                if seconds_left * 1000 - remaining <= self._late_ms:
                    self._audio.play(countdown_sound(seconds_left))
            return (remaining - (seconds_left - 1) * 1000) / 1000

        if state in (ARMED, RUNNING, PAUSED):
            if not self._gong_done:
                self._gong_done = True
                self._audio.play(SOUND_GONG)
        elif state == FINISHED:
            self._gong_done = True
            if not self._finish_done and snap.get("finish_reason") == FINISH_GATE:
                self._finish_done = True
                self._audio.play(SOUND_FINISH)
        elif state == IDLE and previous in (COUNTDOWN, ARMED):
            self._gong_done = True  # cancelled: the gong must not follow
            self._audio.stop()
        return None
