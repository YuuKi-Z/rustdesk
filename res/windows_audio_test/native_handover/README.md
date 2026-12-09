# Windows native audio handover check

This test measures the RustDesk Windows application-audio filter at its PCM output, before encoding. It starts a quiet synthetic game (700 Hz), music (1900 Hz), and successive chat processes with one executable name, alternating between 1300 Hz and 2300 Hz. The game continues throughout ten handovers on the same capture stream.

Run this checkout on Windows with a default multimedia output, x64 Python with NumPy, and Visual Studio C++ with a Windows SDK.

```cmd
res\windows_audio_test\native_handover\run.cmd --output native-restart-bridge.json
```

The script checks the product source blob, compiles it unchanged, runs the fixture and deletes the temporary executables. The fixture opens the default multimedia output and leaves device settings alone. A test guard after RustDesk chooses capture roots allows WASAPI activation only for the exact paths of the three synthetic executables, including chat and music. A second meter opens the test Python process tree, whose children during measurement are the synthetic renderers. Both meters compute frequency magnitudes in memory. The report contains numerical measurements.

The positive control selects all three fixture applications, establishes their per-channel reference levels, and measures repeated 35 ms chat pulses. The exclusion test excludes chat and music, with five stop-before-start gaps and five start-before-stop overlaps. The independent source meter checks the old and new frequencies and measures simultaneous playback. The test scans both channels with a 10 ms Hann window every 5 ms. The peak excluded amplitude must stay below 5% of its permitted reference, and the game amplitude must exceed 45% of its reference in every measured window. Ratios measure amplitude.

The results apply to independent same-name chat processes and this native capture path. Remote decoding, voice brokers, nested helpers and arbitrary program restarts have different test requirements.
