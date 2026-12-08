"""Run inside a disposable user audio session; store only synthetic tone levels."""
from array import array
from contextlib import ExitStack
import json
import math
import os
from pathlib import Path
import select
import subprocess
import tempfile
import time
import wave

RATE = 48000
TONES = {"game": 700, "chat": 1300, "music": 1900}


def start_player(directory, label, sink):
    tone = array("h", (round(1300 * math.sin(2 * math.pi * TONES[label] * t / RATE))
                       for t in range(RATE)))
    path = directory / (label + ".wav")
    with wave.open(str(path), "wb") as audio:
        audio.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
        for _ in range(45):
            audio.writeframes(tone.tobytes())
    return subprocess.Popen(["paplay", "--device", sink,
                             "--property", f"application.id=rd.test.{label}", str(path)])


def stop_process(process):
    if process.poll() is None:
        process.terminate()
    try:
        process.wait(4)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def stream_indices():
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        inputs = json.loads(subprocess.check_output(["pactl", "--format=json", "list", "sink-inputs"]))
        result = {}
        for obj in inputs:
            app_id = obj.get("properties", {}).get("application.id", "")
            if app_id.startswith("rd.test."):
                result[app_id[len("rd.test."):]] = str(obj["index"])
        if result.keys() == TONES.keys():
            return result
        time.sleep(.1)
    raise RuntimeError("Synthetic streams were not announced by the server")


def measure(sink, index=None):
    args = ["parec", "--raw", "--device", sink + ".monitor", "--rate", str(RATE),
            "--channels", "1", "--format", "float32le", "--latency-msec", "20"]
    if index is not None:
        args += ["--monitor-stream", index, "--property", "node.dont-fallback=true"]
    recorder = subprocess.Popen(args, stdout=subprocess.PIPE)
    data = bytearray()
    try:
        deadline = time.monotonic() + 8
        while len(data) < RATE * 4 * .8:
            wait = deadline - time.monotonic()
            if wait <= 0 or not select.select([recorder.stdout], [], [], wait)[0]:
                raise RuntimeError(f"No PCM from {args}")
            chunk = os.read(recorder.stdout.fileno(), 16384)
            if not chunk:
                raise RuntimeError(f"Recorder stopped unexpectedly: {recorder.poll()}")
            data.extend(chunk)
    finally:
        stop_process(recorder)
        recorder.stdout.close()
    samples = array("f")
    samples.frombytes(data[-(RATE // 10 * 4):])
    return {name: abs(sum(sample * complex(math.cos(2 * math.pi * freq * i / RATE),
                                         math.sin(2 * math.pi * freq * i / RATE))
                          for i, sample in enumerate(samples))) * 2 / len(samples)
            for name, freq in TONES.items()}


def main():
    with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
        for label in TONES:
            player = start_player(Path(tmp), label, "qa_main")
            stack.callback(stop_process, player)
        inputs = stream_indices()
        baseline = measure("qa_main")
        if min(baseline.values()) < .001:
            raise RuntimeError(f"Incomplete default sink reference: {baseline}")
        reports = {}
        for label, index in inputs.items():
            levels = measure("qa_main", index)
            ratios = {key: round(value / baseline[key], 4) for key, value in levels.items()}
            reports[label] = ratios
            if ratios[label] < .7 or any(ratios[key] > .02 for key in TONES if key != label):
                raise RuntimeError(f"Selected playback stream not isolated: {label=} {ratios=}")
        print(json.dumps({"default_sink": baseline, "selected_stream_ratios": reports}))


if __name__ == "__main__":
    main()
