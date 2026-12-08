"""Full mode changes using the installed host's official CLI, in one authenticated session."""
import json
import os
from pathlib import Path
import secrets
import subprocess
import time

from acceptance import PORT, HZ, hashed, kill, measure, peer_rows, tones, wait_for


def main():
    if (os.environ.get("GITHUB_ACTIONS"),os.environ.get("RUNNER_ENVIRONMENT")) != ("true","github-hosted"):
        raise RuntimeError("Live install/apply checks require an isolated hosted test VM")
    qa = Path(os.environ["QA_DIR"])
    host, stock = Path(os.environ["QA_HOST"]), Path(os.environ["QA_STOCK"])
    installed = Path(os.environ["ProgramFiles"]) / "RustDesk" / "RustDesk.exe"
    if installed.exists():
        raise RuntimeError("A host installation already exists")
    # Use the normal installer and management CLI; the portable acceptance has
    # already exercised these exact host files independently without installation.
    subprocess.run([host,"--silent-install"], cwd=host.parent, timeout=100, check=True)
    wait_for(installed.is_file,40,"No installed host")
    if hashed(host.with_name("librustdesk.dll")) != hashed(installed.with_name("librustdesk.dll")):
        raise RuntimeError("The installed host library differs from the verified portable artifact")

    def cli(*args):
        r = subprocess.run([installed,*args],cwd=installed.parent,check=True,timeout=15,
                           stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,errors="replace")
        return r.stdout.strip()

    def option(key,value):
        cli("--option",key,value)
        # Use the official getter to check that the running host acknowledged it.
        current = cli("--option",key)
        if value != current and current.splitlines()[-1:] != [value]:
            raise RuntimeError(f"Official CLI did not apply option {key}")

    password = "LiveQA-" + secrets.token_hex(16)
    print("::add-mask::" + password)
    for key,value in {"custom-rendezvous-server":"127.0.0.1:29999",
                      "direct-access-port":str(PORT), "direct-server":"Y",
                      "enable-audio":"Y", "approve-mode":"password",
                      "verification-method":"use-permanent-password"}.items():
        option(key,value)
    cli("--password",password)
    option("audio-excluded-apps",json.dumps(["rustdesk.exe"]))
    wait_for(lambda: any(state == "LISTENING" for _,_,state,_ in peer_rows()),35,"Installed host listener missing")
    host_pid = next(pid for _,_,state,pid in peer_rows() if state=="LISTENING")
    # Close only any test-owned installed main window so --connect launches the
    # independent, stock viewer. The installed service and its listener stay up.
    subprocess.run(["powershell","-NoProfile","-Command",
      "$f=Join-Path $env:ProgramFiles 'RustDesk\\RustDesk.exe'; "
      "Get-Process -Name RustDesk -ErrorAction SilentlyContinue | "
      "Where-Object {$_.Path -eq $f -and $_.MainWindowTitle -eq 'RustDesk'} | "
      "ForEach-Object {[void]$_.CloseMainWindow()}"],timeout=15,check=True)
    players = tones(qa)
    viewer = None
    try:
        assert all(p.poll() is None for p in players.values())
        viewer = subprocess.Popen([stock,"--connect",f"127.0.0.1:{PORT}","--password",password],cwd=stock.parent)
        def session():
            rows=peer_rows()
            return (any(pid==host_pid and st=="ESTABLISHED" for _,_,st,pid in rows) and
                    any(pid==viewer.pid and st=="ESTABLISHED" for _,_,st,pid in rows))
        wait_for(session,40,"Installed host did not authenticate a separate stock viewer process")
        time.sleep(4)
        phases = [
            ("cli-baseline",json.dumps(["rustdesk.exe"]),set(HZ)),
            ("cli-include",json.dumps({"v":2,"mode":"include","apps":["fixture-game.exe","fixture-music.exe"]}),{"game","music"}),
            ("cli-exclude",json.dumps(["rustdesk.exe","fixture-music.exe","fixture-chat.exe"]),{"game","late"}),
            ("cli-empty",json.dumps({"v":2,"mode":"include","apps":[]}),set()),
            ("cli-all","",set(HZ)),
        ]
        reference = None
        for phase,value,allowed in phases:
            if os.environ.get("EXCLUSION_CONTROL") == "1" and phase in ("cli-include","cli-empty"):
                continue
            assert session(), "Existing session stopped before live configuration apply"
            option("audio-excluded-apps",value)
            time.sleep(2)
            result=measure(qa,viewer,phase,expect_silence=not allowed)
            assert session(), "Session lost across live configuration apply"
            assert all(p.poll() is None for p in players.values()), "Audio fixture stopped"
            print(json.dumps({"phase":phase,"server_pid":host_pid,"stock_pid":viewer.pid,"received_magnitudes":result}))
            if reference is None:
                reference=result
                assert min(result.values())>30
            for name in allowed:
                assert result[name] > min(50,reference[name]*.3), f"Expected {name} in {phase}"
            for name in HZ.keys()-allowed:
                assert result[name] < max(5,reference[name]*.12), f"Unexpected {name} in {phase}"
        tested = "all/exclude" if os.environ.get("EXCLUSION_CONTROL") == "1" else "all/include/exclude/silence"
        print(f"Official CLI switched {tested} and back on the same authenticated connection.")
    finally:
        kill(viewer)
        for player in players.values(): kill(player)


if __name__ == "__main__":
    main()
