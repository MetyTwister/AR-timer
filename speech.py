"""Spoken result: reads the flight time aloud in Czech after the finish sound.

Lowest priority of everything in the timer:
  * runs only after the finish (the time is already measured and stored),
  * speech is synthesised by espeak-ng (offline, small) in a short-lived
    thread, as a separate process at the lowest CPU priority (``nice -n 19``),
  * the resulting WAV stays in memory and is handed to ``AudioEngine.queue``,
    which plays it after ``finish.wav`` on the same sound card, and drops it
    if any other sound (a new countdown, Stop) came in the meantime,
  * any failure is logged and otherwise ignored.

The text-to-speech command reads text on stdin and writes WAV to stdout, so
another engine (e.g. Piper) can be configured in app.py without code changes.
"""

from __future__ import annotations

import logging
import shutil
import subprocess
import threading
from typing import Optional, Sequence

from audio import wav_duration

log = logging.getLogger(__name__)

SOUND_ANNOUNCE = "announce"
PROBE_TIMEOUT_S = 5.0
SPEAK_TIMEOUT_S = 10.0

# Feminine forms ("jedna", "dvě"): every counted noun here is feminine
# (sekunda, minuta, celá).
_UNITS = ["nula", "jedna", "dvě", "tři", "čtyři", "pět", "šest", "sedm", "osm", "devět"]
_TEENS = ["deset", "jedenáct", "dvanáct", "třináct", "čtrnáct", "patnáct", "šestnáct",
          "sedmnáct", "osmnáct", "devatenáct"]
_TENS = ["", "", "dvacet", "třicet", "čtyřicet", "padesát", "šedesát", "sedmdesát",
         "osmdesát", "devadesát"]
_HUNDREDS = ["", "sto", "dvě stě", "tři sta", "čtyři sta", "pět set", "šest set",
             "sedm set", "osm set", "devět set"]


def number_words(n: int) -> str:
    """Czech words for 0-999 (digits above that; espeak-ng reads those too)."""
    if not 0 <= n <= 999:
        return str(n)
    if n < 10:
        return _UNITS[n]
    if n < 20:
        return _TEENS[n - 10]
    if n < 100:
        tens, units = divmod(n, 10)
        return _TENS[tens] + (f" {_UNITS[units]}" if units else "")
    hundreds, rest = divmod(n, 100)
    return _HUNDREDS[hundreds] + (f" {number_words(rest)}" if rest else "")


def _form(n: int, one: str, few: str, many: str) -> str:
    """Noun form after a number: 1 sekunda, 2-4 sekundy, 5+ sekund (22 sekundy)."""
    if n == 1:
        return one
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return few
    return many


def czech_time(ms: int) -> str:
    """Flight time in Czech words, to hundredths of a second.

    12345 -> "dvanáct celých třicet pět sekundy",
    65430 -> "jedna minuta pět celých čtyřicet tři sekundy".
    """
    centis = (max(0, ms) + 5) // 10  # round half up, like the display
    whole_s, hundredths = divmod(centis, 100)
    minutes, seconds = divmod(whole_s, 60)

    parts = []
    if minutes:
        parts.append(f"{number_words(minutes)} {_form(minutes, 'minuta', 'minuty', 'minut')}")
    if hundredths:
        whole = "celá" if seconds in (0, 1) else _form(seconds, "celá", "celé", "celých")
        if hundredths % 10 == 0:
            fraction = number_words(hundredths // 10)  # 1,50 -> "jedna celá pět"
        elif hundredths < 10:
            fraction = f"nula {number_words(hundredths)}"  # 12,05 -> "... nula pět"
        else:
            fraction = number_words(hundredths)
        parts.append(f"{number_words(seconds)} {whole} {fraction} sekundy")
    elif seconds or not minutes:
        parts.append(f"{number_words(seconds)} {_form(seconds, 'sekunda', 'sekundy', 'sekund')}")
    return " ".join(parts)


class Announcer:
    """Synthesises the spoken time and queues it on the AudioEngine."""

    def __init__(self, audio, cmd: Sequence[str], *, probe: bool = True,
                 timeout_s: float = SPEAK_TIMEOUT_S):
        self._audio = audio
        self._timeout_s = timeout_s
        self.error: Optional[str] = None
        self._cmd: list[str] = []

        exe = shutil.which(cmd[0]) if cmd else None
        if exe is None:
            self.error = f"{cmd[0] if cmd else 'TTS command'} not found (sudo apt install espeak-ng)"
        else:
            nice = shutil.which("nice")
            self._cmd = ([nice, "-n", "19"] if nice else []) + [exe, *cmd[1:]]
            if probe:
                try:
                    wav_duration(self._synthesize("nula", PROBE_TIMEOUT_S))
                except Exception as exc:
                    self.error = f"test synthesis failed: {exc}"
        if self.error:
            log.warning("Voice announcements disabled: %s", self.error)
        else:
            log.info("Voice announcements ready (%s)", " ".join(cmd))

    @property
    def available(self) -> bool:
        return self.error is None

    def status(self) -> dict:
        return {"available": self.available, "error": self.error}

    def announce(self, ms: int) -> bool:
        """Speak ``ms`` after the current sound. Returns at once."""
        if not self.available:
            return False
        generation = self._audio.generation  # sounds after this one cancel us
        threading.Thread(target=self._speak, args=(czech_time(ms), generation),
                         name="voice", daemon=True).start()
        return True

    def _speak(self, text: str, generation: int) -> None:
        try:
            data = self._synthesize(text, self._timeout_s)
        except Exception as exc:  # a bonus feature: log and carry on
            log.warning("Voice: could not synthesise '%s' (%s)", text, exc)
            return
        self._audio.queue(SOUND_ANNOUNCE, data, if_generation=generation)

    def _synthesize(self, text: str, timeout_s: float) -> bytes:
        proc = subprocess.run(self._cmd, input=text.encode("utf-8"), capture_output=True,
                              timeout=timeout_s, check=False)
        if proc.returncode != 0 or not proc.stdout:
            detail = proc.stderr.decode("utf-8", "replace").strip().splitlines()
            raise RuntimeError(f"exit {proc.returncode}: "
                               f"{detail[-1] if detail else 'no audio output'}")
        return proc.stdout
