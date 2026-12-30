# RC Lap Timer

A lap timer for RC aircraft. It runs on a Raspberry Pi Zero, with a light-curtain timing gate on a GPIO input. All timing happens on the Pi. Any phone or laptop on the same network can control the race and see the result live in a browser.

Every race is a **single lap**: a start and one finish passage through the gate.

## Features

- **Countdown, then one of two start modes:**
  - **Gate (default):** the timer is *armed* after the countdown and starts on the first passage through the gate.
  - **Automatic:** the race timer starts the moment the countdown reaches zero.
- The **finish passage** (the next accepted passage after the start) records the flight time and ends the race immediately (`finish_reason: "finish"`). Later passages are ignored.
- **Pause** freezes the race clock, and gate passages are ignored while paused. **Resume** continues from the frozen time. **Stop** ends the race without a result. **Clear result** resets everything (tap twice to confirm).
- A configurable **maximum race duration** stops the race automatically, at exactly the limit (`finish_reason: "time_limit"`, no flight time).
- A **minimum flight time (lockout)** stops the start passage from also counting as the finish. Fuselage, wings and tail can each break the beam.
- **History** of measured flight times since the server started (oldest first, newest highlighted, fastest marked ★). It is kept in memory only and is cleared when the server restarts.
- **Sound effects on the Pi's speaker** (USB sound card): countdown seconds, a gong at zero, a finish sound and the flight time read aloud in Czech (optional, offline). Nothing plays in the browser. See [Sound](#sound).
- Live updates over Server-Sent Events, with no page refresh.
- Sensor and system panel: beam state, GPIO level, trigger count, ignored triggers, audio status, IP address, Wi-Fi, CPU temperature, load and uptime. A warning appears if the beam stays blocked. A **Test sound** button plays the gong on the Pi.

## Files

| File | Purpose |
|---|---|
| `app.py` | HTTP server, JSON API, SSE stream, scheduler thread, wiring |
| `race.py` | Race state machine and timing (pure logic, no GPIO) |
| `gate.py` | GPIO edge handling for the light curtain (gpiozero) |
| `store.py` | Race history interface (in memory for now; SQLite can be added later) |
| `sysinfo.py` | Pi diagnostics for the system panel |
| `audio.py` | Sound effects: `AudioEngine` (plays preloaded WAVs via `aplay`) and `RaceSounds` (which sound when) |
| `speech.py` | Spoken flight time: Czech wording (`czech_time`) and `Announcer` (espeak-ng) |
| `sounds/` | The WAV files. See `sounds/README.md` for names and format |
| `index.html`, `app.js`, `styles.css` | Web UI (no build step, no external resources) |
| `tests/test_race.py`, `tests/test_audio.py`, `tests/test_speech.py` | Unit tests for the race logic, sounds and spoken time |

## Wiring and safety

- Gate input: **BCM GPIO 4 (physical header pin 7)**, internal pull-up enabled.
- The light curtain must pull the pin to **GND (LOW) while the beam is broken**. With the beam clear, the line is HIGH. An NPN / open-collector output, or a relay contact to GND, fits this directly.
- Raspberry Pi GPIO pins are **3.3 V only**. Many light curtains run on 12–24 V. Never connect a powered (PNP / push-pull) 12–24 V output directly. Use an open-collector output, an optocoupler or a level shifter.
- For long sensor cables, an optocoupler or a small RC filter (e.g. 1 kΩ in series + 100 nF to GND at the Pi) reduces false triggers from electrical noise.

## Run on Raspberry Pi OS

```sh
sudo apt update
sudo apt install python3-gpiozero python3-lgpio alsa-utils espeak-ng   # espeak-ng only for the spoken time
cd /path/to/AR-timer
python3 app.py
```

Open `http://<raspberry-pi-address>:8000` from a phone or laptop on the same network. The address is also shown in the system panel. Stop the server with Ctrl+C (SIGTERM also works, e.g. under systemd).

If the gate sensor shows *unavailable*, check that `python3-gpiozero` is installed and that the user is in the `gpio` group:

```sh
sudo usermod -aG gpio "$USER"   # then log out and back in
```

The web UI still works without GPIO (for example on a laptop), but no gate events arrive.

Configuration constants (`PORT`, `PIN`, `STUCK_BEAM_S`, `HISTORY_LIMIT`, `AUDIO_DEVICE`, `AUDIO_BUFFER_MS`, `TTS_CMD`) are at the top of `app.py`. Race settings (start mode, countdown, max duration, minimum flight time, announce time) are changed in the UI. They are kept in memory and reset to defaults when the server restarts.

## Sound

All sound plays on the Raspberry Pi, through ALSA, with `aplay` (package `alsa-utils`). No extra Python library is needed. Files and naming are described in [sounds/README.md](sounds/README.md).

| Moment | Sound |
|---|---|
| Start pressed, N seconds of countdown left | `count_N.wav` (5 s countdown: 5, 4, 3, 2, 1) |
| Countdown reaches zero (gate mode: armed; auto mode: running) | `gong.wav`, exactly once per race |
| Plane crosses the finish | `finish.wav`, then the flight time read aloud (if *Announce time* is on) |
| Stop during the countdown or while armed | current sound stops; no gong |

Gate passages during the countdown are still ignored by the timer (unchanged behaviour), so they do not change the sounds. The gong is tied to the race (`race_id`), not to an event. A passage just before or after zero therefore cannot play it twice, and sounds from an earlier, cancelled countdown can never play.

### Spoken flight time

After `finish.wav` the Pi reads the time aloud in Czech, to hundredths: 12.345 s becomes "dvanáct celých třicet pět sekundy", 65.43 s becomes "jedna minuta pět celých čtyřicet tři sekundy". It is fully offline, uses [espeak-ng](https://github.com/espeak-ng/espeak-ng) (`sudo apt install espeak-ng`) and plays on the same sound card as the other sounds. Turn it on or off with *Announce time* in Race settings (on by default).

It has the lowest priority of everything:

- It only starts after the finish, when the time is already measured and stored.
- espeak-ng runs at `nice -n 19` in a short-lived thread. Its WAV output stays in memory.
- The announcement waits for `finish.wav` to end and never interrupts another sound. Any new sound (Start, Stop, Test sound) drops it, even if it is still being synthesised.
- If espeak-ng is missing or fails, the server logs one warning at start-up, *Audio* shows `no voice – …`, and everything else works as before.

Voice speed is the `-s` value in `TTS_CMD` (words per minute). Try the voice by hand:

```sh
espeak-ng -v cs -s 150 "dvanáct celých třicet pět sekundy" --stdout | aplay -D plughw:CARD=Device,DEV=0
```

`TTS_CMD` can name any program that reads text on stdin and writes WAV to stdout. For a more natural (but much heavier) voice, Piper with a Czech model works the same way. See the comment in `app.py`.

### Choosing the sound card

A Pi Zero W has no analogue output, so ALSA's default device may be HDMI. Point the timer at the USB card:

```sh
aplay -l                      # find the USB card, e.g. "card 1: Device [USB Audio Device]"
aplay -D plughw:CARD=Device,DEV=0 sounds/gong.wav   # check that you hear it
```

Then set `AUDIO_DEVICE = "plughw:CARD=Device,DEV=0"` in `app.py` (use your card's name). The name stays the same after re-plugging, but the card number may change. `plughw` converts sample rates and formats automatically. Set the volume with `alsamixer -c Device`, then `sudo alsactl store`.

### How the sound stays out of the timing

- `RaceSounds` watches the race engine the same way the browser does (`wait_for_change` + `snapshot`). The engine has no audio code, the GPIO callback never touches audio, and no audio work happens while the engine lock is held.
- All WAV files are read into memory at start-up. A sound is piped from memory to a new `aplay` process. `play()` returns immediately, and one small worker thread starts and feeds aplay.
- `aplay` runs with `nice -n 10`, so on the single-core Pi Zero it cannot take CPU time from the timer.
- The ALSA buffer is 100 ms (`AUDIO_BUFFER_MS`), which favours stability. Starting `aplay` adds a few tens of milliseconds. The sounds are cues for the pilot and never affect measured times.
- If the sound card is missing or unplugged, `aplay` fails. A warning is logged (`Audio: playing 'gong' on … failed (…)`) and shown under *Audio* in the system panel, and timing carries on. Re-plugging the card works without a restart.

## Timing design

- The beam-broken edge is timestamped with `time.monotonic_ns()` on the Pi, in the GPIO callback, before any other work. That timestamp is what gets measured, not when the event is processed and not the browser's clock. The monotonic clock is not affected by NTP adjusting the Pi's (RTC-less) wall clock.
- Expected timing uncertainty: a few milliseconds of Python callback latency on a Pi Zero.
- The countdown end and the time limit are recorded at their scheduled times. A passage timestamped just before the time limit is still counted if it is delivered up to 150 ms late. Passages at or after the limit are rejected.
- Flight time = race time from the start to the finish passage, excluding paused time.
- Lockout: after an accepted passage, triggers are ignored for the minimum flight time (`min_lap_s`, default 3 s). A trigger ignored during the countdown or a pause also starts a lockout window. A passage that spans the start or a resume therefore cannot end the race with a bogus short time.
- The browser only interpolates the displayed clock between server updates (re-synced every second). The result always comes from the Pi.

## API

| Method | Path | Description |
|---|---|---|
| GET | `/api/events` | SSE stream: `state` (full snapshot + `history` on every change), `status` (1 s heartbeat) |
| GET | `/api/state` | Current race snapshot + sensor status + `history` (measured times, oldest first) |
| GET | `/api/system` | System diagnostics + audio status |
| GET | `/api/status` | Sensor status only |
| GET | `/api/history` | Finished races since the server started (each with `flight_ms`, `total_ms`, `finish_reason`, `laps` with at most one entry) |
| POST | `/api/race/start` · `pause` · `resume` · `stop` · `reset` | Race commands (409 if not allowed in the current state) |
| POST | `/api/audio/test` | Play the gong on the Pi (503 if audio is unavailable) |
| POST | `/api/settings` | JSON body with any of `start_mode` (`gate` default / `auto`), `countdown_s`, `max_duration_s` (0 = none), `min_lap_s` |

## Tests

The tests use a fake clock and a fake player instead of `aplay`, and need no Pi. They cannot check that sound really comes out of the speaker:

```sh
python3 -m unittest discover -s tests -v
```

## On-Pi test checklist

1. Open the UI on two devices at once. Both should update live.
2. In READY state, wave a hand through the beam. *Beam* shows BROKEN/clear, *Triggers* counts up, and no result is recorded.
3. Gate mode (default): the state shows ARMED after the countdown. The first passage starts the clock, the second stops it, shows the flight time and the state FINISHED.
4. Automatic mode, 5 s countdown: the clock starts from 0 when the countdown ends, and the first passage finishes the race.
5. After the start passage, break the beam several times quickly (under the minimum flight time). The race keeps running, and *Ignored* shows `lockout`.
6. Pause: the clock freezes and passages show as `paused` under *Ignored*. Resume: the clock continues, and the flight time excludes the paused period.
7. Max duration 30 s: the race finishes at exactly `0:30.000`.
8. Block the beam for more than 2 s: a sensor warning appears.
9. Unplug Wi-Fi or close the server: the UI shows *Disconnected* and reconnects by itself.
10. Run `top` during a race: CPU use of `python3` should stay low.
11. History: finish three flights. The times appear under *History* on all devices without a reload. A stopped race does not appear.
12. Sound: *Audio* in the system panel shows `OK`. *Test sound* plays the gong.
13. 3 s and 5 s countdowns: you hear 3-2-1 / 5-4-3-2-1, then one gong exactly at zero.
14. Stop during the countdown: the sound stops at once and no gong plays. Start again right away: a fresh countdown plays.
15. Gate mode: wave through the beam right at zero, then fly the start passage. Only one gong plays.
16. Finish passage: `finish.wav` plays, and the time matches what it was without sound.
17. Unplug the USB sound card and run a race. Timing works, the log shows an audio warning, and *Audio* shows an error. Plug it back in. *Test sound* works again.
18. Spoken time: the log shows `Voice announcements ready`, and *Audio* shows `voice ready`. After a finish you hear `finish.wav`, then the time in Czech. It matches the displayed time rounded to hundredths.
19. Press Start right after a finish: the announcement is cut off or never starts, and the countdown sounds play normally.
20. Untick *Announce time* and save. The next finish plays only `finish.wav`.
