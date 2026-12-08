from array import array
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path
import json
import math
import os
import select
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


def pactl(*args):
    return subprocess.check_output(["pactl", *args], text=True).strip()


def player(root, name, hz):
    exe = root / name
    shutil.copy2("/usr/bin/paplay", exe)
    wav = root / (name + ".wav")
    second = array("h", (round(3000 * math.sin(2 * math.pi * hz * k / RATE)) for k in range(RATE)))
    with wave.open(str(wav), "wb") as f:
        f.setparams((1, 2, RATE, 0, "NONE", ""))
        for _ in range(50):
            f.writeframes(second.tobytes())
    return subprocess.Popen([exe, "--playback", "--file-format=wav", "--device", SINK, str(wav)])


def input_id(name):
    for _ in range(40):
        inputs = json.loads(pactl("--format=json", "list", "sink-inputs"))
        for item in inputs:
            if item["properties"].get("application.process.binary") == name:
                return str(item["index"])
        time.sleep(.1)
    raise RuntimeError("player missing: " + name)


def read_rms(record):
    # Both recorders run simultaneously and read continuously. Ignore startup
    # transients and use the median RMS of the following ten 50 ms windows.
    block = bytearray()
    size = 2 * 4 * RATE * 2
    deadline = time.monotonic() + 8
    while len(block) < size:
        left = deadline - time.monotonic()
        if left <= 0 or not select.select([record.stdout], [], [], left)[0]:
            raise TimeoutError("recorder timed out")
        chunk = os.read(record.stdout.fileno(), min(65536, size - len(block)))
        if not chunk:
            raise RuntimeError(f"recorder stopped: {record.poll()}")
        block.extend(chunk)
    samples = array("f")
    samples.frombytes(block[-RATE * 4:])
    mono = samples[::2]
    n = RATE // 20
    values = [math.sqrt(sum(x*x for x in mono[i:i+n]) / n) for i in range(0, len(mono), n)]
    return statistics.median(values)


def measure():
    include = json.dumps({"v": 2, "mode": "include", "apps": ["rdgame"]})
    full_cmd = ["parec", "--raw", "--device", SINK + ".monitor", "--rate", str(RATE),
                "--channels", "2", "--format", "float32le", "--latency-msec", "20"]
    with ExitStack() as stack, ThreadPoolExecutor(2) as pool:
        futures = []
        for command in (full_cmd, [MIXER, include]):
            proc = subprocess.Popen(command, stdout=subprocess.PIPE)
            stack.callback(stop_process, proc)
            futures.append(pool.submit(read_rms, proc))
        return [job.result() for job in futures]


def report(label, reference, filtered, target):
    row = {"case": label, "reference_rms": round(reference, 8), "filtered_rms": round(filtered, 8),
           "ratio": round(filtered / reference, 5) if reference > .000001 else None}
    if reference < .0001:
        raise RuntimeError("missing reference signal: " + str(row))
    row["matches_reference"] = (.94 < row["ratio"] < 1.06) if target else filtered < .0001
    print("VOLUME_PROBE " + json.dumps(row), flush=True)
    return row


rows = []
with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
    root = Path(tmp)
    game = player(root, "rdgame", 700)
    stack.callback(stop_process, game)
    game_id = input_id("rdgame")
    pactl("set-source-volume", SINK + ".monitor", "100%")
    for sink, stream in [(100, 100), (100, 50), (50, 100), (50, 50)]:
        pactl("set-sink-volume", SINK, str(sink) + "%")
        pactl("set-sink-input-volume", game_id, str(stream) + "%")
        time.sleep(.25)
        print("sink state", pactl("get-sink-volume", SINK), flush=True)
        actual = next(i for i in json.loads(pactl("--format=json", "list", "sink-inputs"))
                      if str(i["index"]) == game_id)
        print("input state", json.dumps(actual["volume"]), flush=True)
        rows.append(report(f"sink{sink}_app{stream}", *measure(), True))
    stop_process(game)
    chat = player(root, "rdchat", 1300)
    stack.callback(stop_process, chat)
    chat_id = input_id("rdchat")
    pactl("set-sink-volume", SINK, "100%")
    pactl("set-sink-input-volume", chat_id, "100%")
    rows.append(report("selected_app_absent_other_playing", *measure(), False))

Path("volume-results.json").write_text(json.dumps(rows, indent=2))
