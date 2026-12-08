"""Test Windows app filtering on a real render endpoint using four quiet tones.

In an x64 Visual Studio Developer Command Prompt with 64-bit Python:
    python res/windows_audio_test/test_filtered_audio.py

Only the amplitudes at the four test frequencies are retained. A native capture
DLL and small .NET Framework tone players are built in a temporary directory.
"""

import argparse
import array
import ctypes
import json
import math
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import wave
from contextlib import ExitStack
from pathlib import Path


RATE = 48000
FRAMES = 480
FREQUENCIES = {"game": 700, "chat": 1300, "music": 1900, "late": 2700}
STOP = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p)
SAMPLES = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.POINTER(ctypes.c_float), ctypes.c_uint32)


def create_fixtures(directory, player):
    for name, hz in FREQUENCIES.items():
        shutil.copy2(player, directory / f"test-{name}.exe")
        with wave.open(str(directory / f"{name}.wav"), "wb") as sound:
            sound.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
            samples = array.array("h", (
                round(500 * math.sin(2 * math.pi * hz * i / RATE))
                for i in range(RATE)
            ))
            sound.writeframes(samples.tobytes())


def start_player(directory, name):
    proc = subprocess.Popen([directory / f"test-{name}.exe", directory / f"{name}.wav"],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            creationflags=subprocess.CREATE_NO_WINDOW)
    if proc.stdout.readline().strip() != b"ready":
        proc.kill()
        proc.wait()
        raise RuntimeError(f"{name} did not start")
    return proc


def stop_player(proc):
    if proc.poll() is None:
        proc.stdin.write(b"\n")
        proc.stdin.flush()
    proc.wait(timeout=5)
    proc.stdin.close()
    proc.stdout.close()


class Probe:
    def __init__(self, library, names, *, include=False):
        self.stop_event = threading.Event()
        self.active = threading.Event()
        self.result = None
        self.values = []
        self.lock = threading.Lock()
        self.windows = {}
        for name, hz in FREQUENCIES.items():
            self.windows[name] = [
                complex(math.cos(2 * math.pi * hz * i / RATE),
                        math.sin(2 * math.pi * hz * i / RATE)) for i in range(FRAMES)
            ]
        self.stop_callback = STOP(lambda _: int(self.stop_event.is_set()))
        self.callback = SAMPLES(self.measure)
        filters = "\n".join(f"test-{name}.exe" for name in names)
        def capture():
            self.result = library.rd_filtered_audio_run_mode(
                int(include), filters, None, self.stop_callback, self.callback)
        self.worker = threading.Thread(target=capture, daemon=True)
        self.worker.start()
        if not self.active.wait(8):
            self.close()
            raise RuntimeError(f"No capture callbacks; HRESULT={self.result}")

    def measure(self, _, data, size):
        if size != FRAMES * 2:
            return
        self.active.set()
        # Analyze one channel immediately. No audio samples are stored on disk.
        left = data[:size:2]
        levels = {
            name: abs(sum(a * b for a, b in zip(left, window))) * 2 / FRAMES
            for name, window in self.windows.items()
        }
        with self.lock:
            self.values.append(levels)

    def sample(self, duration=0.8, action=None):
        with self.lock:
            self.values.clear()
        if action:
            action()
        time.sleep(duration)
        with self.lock:
            values = self.values.copy()
        if len(values) < duration * 50:
            raise RuntimeError(f"Too few capture blocks: {len(values)}")
        return {key: [v[key] for v in values] for key in FREQUENCIES}

    def close(self):
        self.stop_event.set()
        self.worker.join(10)
        if self.worker.is_alive():
            raise RuntimeError("Audio capture did not stop")
        if self.result != 0:
            raise RuntimeError(f"Audio capture failed: HRESULT=0x{self.result & 0xffffffff:08x}")

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


def verify_mix(probe, report, baseline, label, allowed, excluded, action=None):
    levels = probe.sample(action=action)
    ratios = {n: round(statistics.median(v) / baseline[n], 4) for n, v in levels.items()}
    peaks = {n: round(max(levels[n]) / baseline[n], 4) for n in excluded}
    report[label] = {"median_ratio": ratios, "peak_excluded_ratio": peaks}
    print(label, report[label], flush=True)
    for n in allowed:
        if not 0.80 <= ratios[n] <= 1.20:
            raise RuntimeError(f"{label}: unexpected level for allowed {n}: {ratios[n]}")
    for n in excluded:
        if peaks[n] > 0.02:
            raise RuntimeError(f"{label}: detected excluded {n}: {peaks[n]}")


def run(dll, player):
    library = ctypes.CDLL(str(dll.resolve()))
    library.rd_filtered_audio_run_mode.argtypes = [
        ctypes.c_uint32, ctypes.c_wchar_p, ctypes.c_void_p, STOP, SAMPLES]
    library.rd_filtered_audio_run_mode.restype = ctypes.c_long
    report = {}
    with tempfile.TemporaryDirectory() as temp, ExitStack() as cleanup:
        directory = Path(temp)
        create_fixtures(directory, player)
        players = {}
        def launch(name):
            proc = start_player(directory, name)
            cleanup.callback(stop_player, proc)
            players[name] = proc
        for name in FREQUENCIES:
            launch(name)
        with Probe(library, ["nonexistent"]) as probe:
            time.sleep(1.0)
            baseline = {n: statistics.median(v) for n, v in probe.sample().items()}
        report["baseline_amplitudes"] = baseline
        print("baseline", baseline, flush=True)
        if min(baseline.values()) < 0.00005:
            raise RuntimeError("One or more reference signals could not be detected")
        stop_player(players["late"])
        def verify(probe, label, allowed, excluded, action=None):
            verify_mix(probe, report, baseline, label, allowed, excluded, action)

        with Probe(library, ["chat", "music"]) as probe:
            time.sleep(1.0)
            verify(probe, "two_excluded", ["game"], ["chat", "music"])
            def restart_chat():
                stop_player(players["chat"])
                launch("chat")
            verify(probe, "restarted_excluded", ["game"], ["chat", "music"], restart_chat)
            launch("late")
            time.sleep(1.2)
            verify(probe, "new_allowed", ["game", "late"], ["chat", "music"])

        stop_player(players["music"])
        stop_player(players["late"])
        with Probe(library, ["game", "music"], include=True) as probe:
            time.sleep(1.0)
            verify(probe, "selected_app_offline", ["game"], ["chat", "music", "late"])
            launch("music")
            launch("late")
            time.sleep(1.2)
            verify(probe, "new_selected_and_unselected_apps", ["game", "music"], ["chat", "late"])
            stop_player(players["game"])
            launch("game")
            time.sleep(1.2)
            verify(probe, "selected_game_restarted", ["game", "music"], ["chat", "late"])

        for label, names in (("include_empty", []), ("include_absent", ["nonexistent"])):
            with Probe(library, names, include=True) as probe:
                verify(probe, label, [], FREQUENCIES)
    return report


def build_test_tools(directory):
    test_dir = Path(__file__).resolve().parent
    platform = test_dir.parents[1] / "src" / "platform"
    native = platform / "windows_filtered_audio.cpp"
    policy_test = platform / "windows" / "tests" / "filtered_audio_policy.cpp"
    csc = Path(os.environ["WINDIR"]) / "Microsoft.NET" / "Framework64" / "v4.0.30319" / "csc.exe"
    if not shutil.which("cl.exe"):
        raise SystemExit("Run in the x64 Visual Studio Developer Command Prompt with a Windows SDK.")
    subprocess.run(["cl.exe", "/nologo", "/std:c++17", "/EHsc", "/O2", "/W4", policy_test,
                    "/link", "/OUT:policy_test.exe", "ole32.lib"], cwd=directory, check=True)
    subprocess.run([directory / "policy_test.exe"], cwd=directory, check=True)
    subprocess.run(["cl.exe", "/nologo", "/std:c++17", "/EHsc", "/O2", "/W4", "/LD",
                    "/DRD_AUDIO_TEST_DLL", native, "/link", "/OUT:filtered.dll",
                    "ole32.lib", "uuid.lib", "mmdevapi.lib"], cwd=directory, check=True)
    subprocess.run([csc, "/nologo", "/target:exe", "/out:tone_player.exe",
                    test_dir / "TonePlayer.cs"], cwd=directory, check=True)
    return directory / "filtered.dll", directory / "tone_player.exe"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--probe", nargs=2, type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.probe:
        result = run(*args.probe)
        if args.report:
            args.report.write_text(json.dumps(result, indent=2), encoding="utf-8")
    else:
        with tempfile.TemporaryDirectory() as temp:
            # Windows holds the loaded DLL until the probe process exits.
            command = [sys.executable, __file__, "--probe", *build_test_tools(Path(temp))]
            if args.report:
                command.extend(["--report", args.report.resolve()])
            subprocess.run(command, check=True)
