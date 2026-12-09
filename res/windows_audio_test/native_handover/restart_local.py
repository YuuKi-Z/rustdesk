"""Windows QA. Only synthetic frequency magnitudes persist; never write captured PCM."""
from contextlib import ExitStack
import ctypes
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time

import numpy as np


HERE = Path(__file__).resolve().parent
RATE, FRAME, HOP = 48000, 480, 240
KEYS = ("game", "a", "b", "music")
HZ = (700, 1300, 2300, 1900)
LIMIT = .05
TIMINGS = [("gap", n) for n in (0, 25, 75, 200, 500)] + [
    ("overlap", n) for n in (125, 220, 350, 450, 650)]
STOP = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p)
SEND = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.POINTER(ctypes.c_float), ctypes.c_uint32)
weight = np.hanning(FRAME + 1)[:-1]
kernel = (np.exp(-2j * np.pi * np.outer(HZ, np.arange(FRAME)) / RATE)
          * weight * 2 / weight.sum())


class Meter:
    def __init__(self, lib, mode, directory):
        self.frames = []
        self.prev = None
        self.done = False
        self.hr = None
        self.stop = STOP(lambda _: self.done)
        self.send = SEND(self.measure)
        def run():
            self.hr = lib.rd_qa_run(mode, str(directory), self.stop, self.send)
        self.thread = threading.Thread(target=run)
        self.thread.start()

    def measure(self, _, data, size):
        if size != 2 * FRAME:
            self.done = True
            return
        block = np.ctypeslib.as_array(data, shape=(size,)).reshape(-1, 2)
        if self.prev is not None:
            self.frames.append(np.abs(kernel @ np.concatenate((self.prev, block[:HOP]))))
        self.frames.append(np.abs(kernel @ block))
        self.prev = block[-HOP:].copy()

    def current(self):
        if self.hr is not None or self.done:
            raise RuntimeError(f"Meter terminated early, HRESULT={self.hr}")
        return len(self.frames)

    def close(self):
        self.done = True
        self.thread.join(timeout=4)
        if self.hr != 0:
            raise RuntimeError(f"Meter failed, HRESULT={self.hr}")


def make(directory, binaries):
    for name in ("game", "chat", "music"):
        shutil.copyfile(binaries / "fixture-render.exe", directory / f"rd-qa-{name}.exe")


def close_proc(proc):
    if proc.poll() is None:
        try:
            proc.communicate(b"\n", timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def start(directory, cleanup, tone):
    app = "chat" if tone[0] in ("a", "b") else tone
    hz = HZ[KEYS.index(tone.split("-")[0])]
    proc = subprocess.Popen([directory / f"rd-qa-{app}.exe", str(hz), str(int("-pulse" in tone))],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            creationflags=subprocess.CREATE_NO_WINDOW)
    cleanup.callback(close_proc, proc)
    if proc.stdout.readline().strip() != b"ready":
        raise RuntimeError("Synthetic fixture did not start")
    return proc


def peak_bursts(rows, ref):
    result = {}
    for k in (1, 2):
        channels = []
        for ch in range(2):
            above = (rows[:, k, ch] / ref[k, ch]) > .3
            edges = np.diff(above.astype(np.int8), prepend=0, append=0)
            spans = (np.flatnonzero(edges == -1) - np.flatnonzero(edges == 1)) * 5
            # Clip edges can cut the first and last burst. Use complete interior bursts.
            spans = spans[1:-1]
            if len(spans) < 5 or np.min(spans) < 20 or np.max(spans) > 55:
                raise RuntimeError(f"Positive-control bursts not recovered: {k} {ch} {spans}")
            channels.append({"count": len(spans), "duration_range_ms":[int(min(spans)), int(max(spans))]})
        result[KEYS[k]] = channels
    return result


def hash_file(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run(report, binaries):
    library = ctypes.CDLL(str(binaries / "restart-fixture.dll"))
    library.rd_qa_run.argtypes = [ctypes.c_int, ctypes.c_wchar_p, STOP, SEND]
    library.rd_qa_run.restype = ctypes.c_long
    with tempfile.TemporaryDirectory(prefix="rustdesk-native-qa-") as temp, ExitStack() as cleanup:
        directory = Path(temp).resolve()
        make(directory, binaries)
        start(directory, cleanup, "game")
        start(directory, cleanup, "music")
        a = start(directory, cleanup, "a")
        b = start(directory, cleanup, "b")
        # Let Windows publish the newly created render sessions.
        time.sleep(.75)
        control = Meter(library, 2, directory)
        try:
            time.sleep(1.5)
            i = control.current()
            time.sleep(.75)
            base = np.median(control.frames[i:], axis=0)
            if base.shape != (4, 2) or np.min(base) < .0001:
                raise RuntimeError("Positive steady-state control is missing")
            report["baseline_stereo"] = dict(zip(KEYS, base.round(7).tolist()))
            close_proc(a)
            close_proc(b)
            a = start(directory, cleanup, "a-pulse")
            b = start(directory, cleanup, "b-pulse")
            time.sleep(1.15)
            i = control.current()
            time.sleep(2.2)
            report["positive_control_35ms"] = peak_bursts(np.array(control.frames[i:]), base)
            close_proc(a)
            close_proc(b)
        finally:
            control.close()

        old = start(directory, cleanup, "a")
        reference = Meter(library, 1, directory)
        filtered = Meter(library, 0, directory)
        cleanup.callback(reference.close)
        cleanup.callback(filtered.close)
        time.sleep(1.5)
        for idx, (behavior, ms) in enumerate(TIMINGS):
            old_ch, new_ch = (1, 2) if idx % 2 == 0 else (2, 1)
            before = (filtered.current(), reference.current())
            wall = time.monotonic()
            time.sleep(.7)
            if behavior == "gap":
                close_proc(old)
                time.sleep(ms / 1000)
                new = start(directory, cleanup, KEYS[new_ch])
            else:
                new = start(directory, cleanup, KEYS[new_ch])
                time.sleep(ms / 1000)
                close_proc(old)
            if old.pid == new.pid:
                raise RuntimeError("PID reuse in fixture")
            time.sleep(.85)
            ends = (filtered.current(), reference.current())
            elapsed = time.monotonic() - wall
            out = np.array(filtered.frames[before[0]:ends[0]]) / base
            raw = np.array(reference.frames[before[1]:ends[1]]) / base
            if min(len(out), len(raw)) * .005 < elapsed - .13:
                raise RuntimeError("Capture did not cover the entire handover")
            src_old = float(np.min(np.median(raw[:70, old_ch], axis=0)))
            src_new = float(np.min(np.median(raw[-70:, new_ch], axis=0)))
            absent_new = float(raw[:70, new_ch].max())
            absent_old = float(raw[-70:, old_ch].max())
            cross = (raw[:, old_ch, :] > .50) & (raw[:, new_ch, :] > .50)
            overlaps = [int(np.sum(cross[:, ch]) * 5) for ch in (0,1)]
            peaks = dict(zip(KEYS[1:], out[:, 1:, :].max(axis=(0, 2)).round(6).tolist()))
            game_min = float(np.min(out[:, 0]))
            row = {"sequence": idx + 1, "handover": behavior, "requested_ms": ms,
                   "old_pid":old.pid, "new_pid":new.pid, "old_hz":HZ[old_ch], "new_hz":HZ[new_ch],
                   "filtered_windows":len(out), "source_windows":len(raw), "wall_s":round(elapsed, 3),
                   "source_old_preroll_min_stereo_median":round(src_old, 6),
                   "source_new_postroll_min_stereo_median":round(src_new, 6),
                   "source_new_preroll_max_ratio":round(absent_new, 6),
                   "source_old_postroll_max_ratio":round(absent_old, 6),
                   "source_simultaneous_stereo_ms":overlaps, "excluded_max_ratio":peaks,
                   "game_min_ratio":round(game_min, 6)}
            row["pass"] = (src_old > .7 and src_new > .7 and max(absent_new, absent_old) < LIMIT
                           and max(peaks.values()) < LIMIT
                           and game_min > .45 and (behavior != "overlap" or min(overlaps) >= 35))
            report["turnovers"].append(row)
            print(json.dumps(row), flush=True)
            old = new
        report["pass"] = all(row["pass"] for row in report["turnovers"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-root", type=Path)
    parser.add_argument("--output", type=Path, default=Path("native-restart-bridge.json"))
    parser.add_argument("--built", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    tree = args.source_root or Path(subprocess.check_output(
        ["git", "-C", str(HERE), "rev-parse", "--show-toplevel"], text=True).strip())
    tree = tree.resolve()
    native = tree / "src/platform/windows_filtered_audio.cpp"
    commit = "daea1fb7a446cd21d6d9a9e228372aa8ae819a2c"
    blob = subprocess.check_output(["git", "-C", tree, "rev-parse", commit + ":src/platform/windows_filtered_audio.cpp"], text=True).strip()
    active_blob = subprocess.check_output(["git", "-C", tree, "hash-object", str(native)], text=True).strip()
    if blob != active_blob:
        raise RuntimeError("The Windows source is different from the released test artifact")
    if args.built is None:
        # The child exits before the temporary directory is cleaned up, releasing the DLL lock.
        with tempfile.TemporaryDirectory(prefix="native-handover-build-") as temp:
            flags = ["cl", "/nologo", "/O2", "/W4", "/std:c++17", "/EHsc"]
            subprocess.run(flags + ["/LD", "/I" + str(native.parent), HERE / "restart_fixture_meter.cpp",
                           "/link", "/out:restart-fixture.dll", "ole32.lib"], cwd=temp, check=True)
            subprocess.run(flags + [HERE / "fixture_render.cpp", "/link", "/out:fixture-render.exe",
                           "ole32.lib"], cwd=temp, check=True)
            subprocess.run([sys.executable, __file__, "--source-root", tree, "--built", temp,
                            "--output", args.output.resolve()], check=True)
        raise SystemExit(0)
    report = {"kind":"native product exclusion, pre-encoder; no network/viewer", "tested_source_commit":commit,
              "native_source_blob":blob, "guarded_native_probe_sha256":hash_file(args.built / "restart-fixture.dll"),
              "synthetic_player_sha256":hash_file(args.built / "fixture-render.exe"),
              "windows_build":sys.getwindowsversion().build, "sample_rate":RATE,
              "stereo":True, "hann_window_ms":10,"hop_ms":5, "max_excluded_ratio_limit":LIMIT,
              "min_game_ratio_limit":.45, "turnovers":[], "pass":False}
    try:
        run(report, args.built)
    finally:
        args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf8")
    raise SystemExit(0 if report["pass"] else 1)
