# Sound effects

These sounds play on the Raspberry Pi's sound card (USB sound card → speaker), never in the browser. The files here now are generated placeholder beeps. Replace them with your own files and **keep the file names**.

| File | When it plays |
|---|---|
| `count_5.wav` … `count_1.wav` | During the countdown, when that many seconds are left. A 5 s countdown plays 5, 4, 3, 2, 1. A 3 s countdown plays 3, 2, 1. |
| `count_6.wav`, `count_7.wav`, … | Optional. Add them for longer countdowns. A second with no file is silent. |
| `gong.wav` | Once, when the countdown reaches zero (the race is armed or running). The *Test sound* button also plays it. |
| `finish.wav` | Once, when the plane crosses the finish and the time stops. Optional. |

Rules:

- Format: **WAV, PCM 16-bit**, 44.1 kHz or 48 kHz, mono or stereo. Other formats (MP3, OGG, float WAV) are skipped with a warning in the log.
- Keep countdown sounds **shorter than 1 second**. The next second's sound cuts off the previous one, and the gong cuts off the last tick.
- Only one sound plays at a time. A new sound always stops the current one.
- Files are loaded into memory when the server starts. **Restart the server after replacing a file.**
- Each file can be at most 8 MB.

To convert a file on the Pi or a laptop (needs `ffmpeg`):

```sh
ffmpeg -i my-gong.mp3 -ac 1 -ar 44100 -sample_fmt s16 gong.wav
```
