from array import array
from collections import deque
from contextlib import ExitStack
from pathlib import Path
from threading import Thread
import json
import math
import shutil
import statistics
import subprocess
import tempfile
import time
import wave

from stream_monitor import stop_process

RATE = 48000
MIXER = Path(__file__).resolve().parent / "fixture/target/release/audio-mixer-probe"
SINK = "qa_main"
MONITOR = SINK + ".monitor"


def pactl(*args):
    return subprocess.check_output(["pactl", *args], text=True).strip()


def player(root, name, hz):
    exe = root / name
    shutil.copy2("/usr/bin/paplay", exe)
    wav = root / (name + ".wav")
    second = array("h", (round(3000 * math.sin(2 * math.pi * hz * k / RATE)) for k in range(RATE)))
    with wave.open(str(wav), "wb") as f:
        f.setparams((1, 2, RATE, 0, "NONE", ""))
        for _ in range(60):
            f.writeframes(second.tobytes())
    return subprocess.Popen([exe, "--playback", "--file-format=wav", "--device", SINK, str(wav)])


def input_id(name):
    for _ in range(40):
        inputs = json.loads(pactl("--format=json", "list", "sink-inputs"))
        for item in inputs:
            if item["properties"].get("application.process.binary") == name:
                return str(item["index"])
        time.sleep(.1)
    raise RuntimeError("missing playback " + name)


class Recorder:
    def __init__(self, command, stack):
        self.proc = subprocess.Popen(command, stdout=subprocess.PIPE)
        self.windows = deque(maxlen=64)
        self.worker = Thread(target=self.read, daemon=True)
        self.worker.start()
        stack.callback(self.close)

    def read(self):
        samples_per_channel = RATE // 20
        size = samples_per_channel * 2 * 4
        while True:
            payload = self.proc.stdout.read(size)
            if len(payload) < size:
                break
            samples = array("f")
            samples.frombytes(payload)
            rms = [math.sqrt(sum(x*x for x in samples[ch::2]) / samples_per_channel) for ch in (0, 1)]
            self.windows.append((time.monotonic(), rms))

    def rms(self, after):
        windows = [rms for timestamp, rms in list(self.windows) if timestamp >= after]
        if len(windows) < 5:
            raise RuntimeError("recorder produced too few intervals: " + str(self.proc.poll()))
        return [statistics.median(row[i] for row in windows) for i in (0, 1)]

    def close(self):
        stop_process(self.proc)
        self.worker.join(timeout=2)


def measure(label, ref, mix, kind="match"):
    time.sleep(.65)
    after = time.monotonic()
    time.sleep(.65)
    r, m = ref.rms(after), mix.rms(after)
    ratios = [round(b/a, 5) if a > .00001 else None for a, b in zip(r, m)]
    if kind == "absent":
        ok = min(r) > .001 and max(m) < 1e-7
    elif kind == "match":
        ok = min(r) > .0001 and all(v is not None and .92 < v < 1.08 for v in ratios)
    else:
        ok = max(*r, *m) < 1e-7
    row = dict(case=label, reference=[round(x, 8) for x in r], filtered=[round(x,8) for x in m], ratio=ratios, passed=ok)
    print("VOLUME_PROBE", json.dumps(row), flush=True)
    return row


rows = []
with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
    root = Path(tmp)
    game = player(root, "rdgame", 700)
    stack.callback(stop_process, game)
    game_id = input_id("rdgame")
    include = json.dumps({"v": 2, "mode": "include", "apps": ["rdgame"]})
    full_cmd = ["parec", "--raw", "--device", MONITOR, "--rate", str(RATE), "--channels", "2",
                "--format", "float32le", "--latency-msec", "20"]
    pactl("set-source-volume", MONITOR, "100%")
    ref = Recorder(full_cmd, stack)
    mix = Recorder([MIXER, include], stack)
    time.sleep(1)
    for sink, app in [(100, 100), (100, 50), (50, 100), (50, 50)]:
        pactl("set-sink-volume", SINK, str(sink) + "%")
        pactl("set-sink-input-volume", game_id, str(app) + "%")
        rows.append(measure(f"sink{sink}_app{app}", ref, mix))
    pactl("set-sink-input-volume", game_id, "100%")
    for label, command, args, kind in [
        ("stereo_sink", "set-sink-volume", [SINK, "75%", "35%"], "match"),
        ("mute_sink", "set-sink-mute", [SINK, "1"], "mute"),
        ("unmute_sink", "set-sink-mute", [SINK, "0"], "match"),
        ("restore_sink", "set-sink-volume", [SINK, "100%"], "match"),
        ("stereo_monitor", "set-source-volume", [MONITOR, "40%", "80%"], "match"),
        ("mute_monitor", "set-source-mute", [MONITOR, "1"], "mute"),
        ("unmute_monitor", "set-source-mute", [MONITOR, "0"], "match"),
        ("stereo_both_controls", "set-sink-volume", [SINK, "85%", "65%"], "match"),
        ("restore_monitor", "set-source-volume", [MONITOR, "100%"], "match"),
        ("reset_output", "set-sink-volume", [SINK, "100%"], "match"),
    ]:
        pactl(command, *args)
        rows.append(measure(label, ref, mix, kind))
    stop_process(game)
    chat = player(root, "rdchat", 1300)
    stack.callback(stop_process, chat)
    chat_id = input_id("rdchat")
    pactl("set-sink-input-volume", chat_id, "100%")
    rows.append(measure("selected_app_absent_other_playing", ref, mix, "absent"))

Path("volume-results.json").write_text(json.dumps(rows, indent=2))
if not all(row["passed"] for row in rows):
    raise SystemExit("RMS checks failed")
