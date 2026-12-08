"""Disposable hosted runner only. Observe the stock viewer's rendered PCM."""
import array
import hashlib
import json
import math
import os
from pathlib import Path
import secrets
import shutil
import statistics
import subprocess
import time
import wave

PORT = 39871
HZ = {"game": 700, "chat": 1300, "music": 1900, "late": 2700}


def peer_rows():
    rows = []
    for line in subprocess.check_output(["netstat", "-an", "-o", "-p", "tcp"], text=True).splitlines():
        cols = line.split()
        if len(cols) == 5 and "TCP" == cols[0] and any(endpoint.endswith(f":{PORT}") for endpoint in cols[1:3]):
            rows.append((cols[1], cols[2], cols[3], int(cols[4])))
    return rows


def wait_for(predicate, seconds, message):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(.5)
    raise RuntimeError(f"{message}. Local listener/session table: {peer_rows()}")


def hashed(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def start_tone(qa, label):
    proc = subprocess.Popen([qa / f"fixture-{label}.exe", qa / (label + ".wav")],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            creationflags=subprocess.CREATE_NO_WINDOW)
    if proc.stdout.readline().strip() != b"ready":
        raise RuntimeError("Tone process failed")
    return proc


def tones(qa):
    players = {}
    for label, hz in HZ.items():
        exe = qa / f"fixture-{label}.exe"
        shutil.copy2(qa / "tones.exe", exe)
        with wave.open(str(qa / (label + ".wav")), "wb") as out:
            out.setparams((1, 2, 48000, 0, "NONE", "NONE"))
            data = array.array("h", (round(1300 * math.sin(2 * math.pi * hz * n / 48000)) for n in range(48000)))
            out.writeframes(data.tobytes())
        players[label] = start_tone(qa, label)
    return players


def measure(qa, proc, phase, expect_silence=False, on_capture=None, peak_limits=None):
    wavefile = qa / f"{phase}-viewer.wav"
    with subprocess.Popen([os.environ["QA_METER"], str(proc.pid), "includetree", wavefile],
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True) as meter:
        if on_capture:
            time.sleep(3)
            if meter.poll() is not None:
                raise RuntimeError("Capture stopped before the fixture could launch")
            on_capture()
        out, _ = meter.communicate(timeout=25)
        if meter.returncode:
            raise RuntimeError("Independent WASAPI meter failed")
    if "Capturing 10 seconds" not in out or "Finished." not in out:
        raise RuntimeError("Independent WASAPI meter did not complete its capture")
    with wave.open(str(wavefile), "rb") as sound:
        rate, channels = sound.getframerate(), sound.getnchannels()
        assert sound.getsampwidth() == 2
        if sound.getnframes() <= rate * 6 and not expect_silence:
            raise RuntimeError("Too few stock viewer PCM frames")
        buf = array.array("h", sound.readframes(sound.getnframes()))[::channels]
    wavefile.unlink()
    n = rate // 20
    result = {}
    for label, freq in HZ.items():
        # Hann-windowed Fourier magnitude at each known fixture frequency.
        kernel = [complex(math.cos(2*math.pi*freq*i/rate), math.sin(2*math.pi*freq*i/rate)) *
                  (.5 - .5 * math.cos(2*math.pi*i/n)) for i in range(n)]
        start_at = 2*rate if len(buf) > rate*6 else 0
        levels = [abs(sum(x*w for x,w in zip(buf[start:start+n],kernel)))*4/n
                  for start in range(start_at, len(buf)-n, n)]
        result[label] = round(statistics.median(levels), 2) if levels else 0
        if peak_limits and label in peak_limits:
            peak = max(levels, default=0)
            print(json.dumps({"phase": phase, "tone": label, "maximum_window_magnitude": round(peak, 2)}))
            if peak > peak_limits[label]:
                raise RuntimeError(f"An unselected tone appeared during startup: {label}")
    if expect_silence:
        retained = buf[start_at:]
        rms = (sum(v*v for v in retained)/len(retained))**.5 if retained else 0
        print(json.dumps({"phase":phase,"observed_pcm_frames":len(buf),"silent_pcm_rms":round(rms,2)}))
        if rms > 18:
            raise RuntimeError("Unexpected broadband sound in a silent phase")
    return result


def kill(proc):
    if proc and proc.poll() is None:
        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        proc.wait(timeout=15)


def run():
    if os.environ.get("GITHUB_ACTIONS") != "true" or os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted":
        raise RuntimeError("Test requires a disposable GitHub-hosted runner")
    qa = Path(os.environ["QA_DIR"])
    host = Path(os.environ["QA_HOST"]).resolve()
    stock = Path(os.environ["QA_STOCK"]).resolve()
    feature = bool(os.environ.get("HOST_RUN"))
    assert host != stock and host.parent != stock.parent
    stock_lib, host_lib = stock.with_name("librustdesk.dll"), host.with_name("librustdesk.dll")
    print(json.dumps({"feature": feature, "host_exe": str(host), "viewer_exe": str(stock),
                      "host_sha": hashed(host), "viewer_sha": hashed(stock),
                      "host_dll_sha": hashed(host_lib), "viewer_dll_sha": hashed(stock_lib)}))
    assert (hashed(host_lib) != hashed(stock_lib)) == feature
    config = Path(os.environ["APPDATA"]) / "RustDesk" / "config"
    if config.exists():
        raise RuntimeError("Refusing to use an existing RustDesk profile")
    config.mkdir(parents=True)
    # The stock config loader accepts and normalizes legacy plain passwords.
    # This new profile never exists outside the disposable runner.
    password = "QA-" + secrets.token_hex(18)
    print("::add-mask::" + password)
    (config / "RustDesk.toml").write_text("password = " + json.dumps(password) + "\n", encoding="utf8")
    report = {}
    players = {}
    try:
        players = tones(qa)
        for phase in (["baseline", "filtered", "include", "unopened", "empty", "restored"] if feature else ["stock-control"]):
            excluded = ["rustdesk.exe"]
            if phase == "filtered":
                excluded += ["fixture-chat.exe", "fixture-music.exe"]
            options = {"direct-server":"Y", "direct-access-port":str(PORT),
                       "custom-rendezvous-server":"127.0.0.1:29999",
                       "approve-mode":"password", "verification-method":"use-permanent-password",
                       "enable-audio":"Y", "audio-excluded-apps": json.dumps(excluded)}
            if phase == "restored":
                del options["audio-excluded-apps"]
            elif phase in ("include","unopened","empty"):
                apps = {"include":["fixture-game.exe","fixture-music.exe"],"unopened":["fixture-game.exe"],"empty":[]}[phase]
                options["audio-excluded-apps"] = json.dumps({"v":2,"mode":"include","apps":apps})
                if phase in ("include","unopened"):
                    kill(players["late" if phase == "include" else "game"])
            content = "rendezvous_server = '127.0.0.1:29999'\n[options]\n"
            content += "".join(f"{key} = {json.dumps(value)}\n" for key, value in options.items())
            (config / "RustDesk2.toml").write_text(content, encoding="utf8")
            h = v = None
            try:
                h = subprocess.Popen([host, "--server"], cwd=host.parent)
                wait_for(lambda: any(pid == h.pid and state == "LISTENING" for _,_,state,pid in peer_rows()),
                         32, "Custom host did not open its direct listener")
                # The custom component is only --server; there is no custom Flutter
                # main window to receive the stock viewer's URL invocation.
                v = subprocess.Popen([stock, "--connect", f"127.0.0.1:{PORT}", "--password", password], cwd=stock.parent)
                def session():
                    rows = peer_rows()
                    return (any(state == "ESTABLISHED" and pid == h.pid for _,_,state,pid in rows) and
                            any(state == "ESTABLISHED" and pid == v.pid for _,_,state,pid in rows))
                wait_for(session, 40, "No authenticated peer candidate with the expected process IDs")
                time.sleep(5)
                if not session():
                    raise RuntimeError("Session was lost before measurement")
                result = measure(qa, v, phase, expect_silence=phase in ("unopened","empty"))
                if not session():
                    raise RuntimeError("Session was lost during measurement")
                print(json.dumps({"phase":phase, "server_pid":h.pid, "stock_pid":v.pid,
                                  "received_magnitudes":result}))
                report[phase] = result
                def check_filter(sample, allowed):
                        for name in HZ.keys() - set(allowed):
                            if sample[name] > max(5, report["baseline"][name] * .12):
                                raise RuntimeError(f"Unselected tone present in stock viewer: {name}")
                        for name in allowed:
                            if sample[name] < report["baseline"][name] * .40:
                                raise RuntimeError(f"Allowed tone missing in stock viewer: {name}")
                if phase == "filtered":
                    check_filter(result, ["game","late"])
                    previous = players["chat"].pid
                    kill(players["chat"])
                    players["chat"] = start_tone(qa, "chat")
                    assert previous != players["chat"].pid and session()
                    restarted = measure(qa, v, "restarted")
                    print(json.dumps({"phase":"restarted", "old_chat_pid":previous,
                                      "new_chat_pid":players["chat"].pid,
                                      "received_magnitudes":restarted}))
                    check_filter(restarted, ["game","late"])
                    assert session()
                elif phase in ("include","unopened","empty"):
                    allowed = ["game","music"] if phase == "include" else []
                    check_filter(result, allowed)
                    if phase != "empty":
                        name = "late" if phase == "include" else "game"
                        def launch():
                            players[name] = start_tone(qa, name)
                        peak_limits = {name: report["baseline"][name] * .12} if phase == "include" else None
                        after = measure(qa, v, phase + "-started", on_capture=launch, peak_limits=peak_limits)
                        print(json.dumps({"phase":phase+"-started","stock_pid":v.pid,"received_magnitudes":after}))
                        check_filter(after, allowed if phase == "include" else ["game"])
                    assert session()
                elif min(result.values()) < 30:
                    raise RuntimeError("Missing positive-control tone at viewer output")
            finally:
                kill(v)
                kill(h)
                time.sleep(1)
    finally:
        for proc in players.values():
            kill(proc)
    print("Positive stock receiving-side control passed." if not feature else
          "Stock viewer verified allowed, excluded and restored audio over authenticated loopback.")
    (qa/"portable-results.json").write_text(json.dumps(report),encoding="utf8")


if __name__ == "__main__":
    try:
        run()
    except Exception:
        logs = Path(os.environ["APPDATA"]) / "RustDesk" / "log"
        for log in sorted(logs.rglob("*.log"), key=lambda f: f.stat().st_mtime)[-4:]:
            print("Diagnostic", log.name)
            for line in log.read_text(encoding="utf8",errors="replace").splitlines()[-55:]:
                if any(word in line.lower() for word in ("password", "token", "public_key", "secret", "key_pair", "scheme", "qa-")):
                    continue
                print(line[:420])
        raise
