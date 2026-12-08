"""Launch only the actual packaged Linux settings UI on the disposable local desktop."""
import json
import os
import shutil
import subprocess
from contextlib import ExitStack
from pathlib import Path

from peer import BASE, User, inputs, stop, tones, wait_for

assert os.environ.get("GITHUB_ACTIONS") == "true" and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
assert {e["ifname"] for e in json.loads(subprocess.check_output(["ip", "-j", "link"]))} == {"lo"}
user = User("rdhost")
binary = BASE / "host/usr/share/rustdesk/rustdesk"
user.env.update(LD_LIBRARY_PATH=str(binary.parent / "lib"), ACCESSIBILITY_ENABLED="1",
                GTK_MODULES="gail:atk-bridge", GALLIUM_DRIVER="llvmpipe")
user.env.pop("NO_AT_BRIDGE", None)
with ExitStack() as clean:
    user.desktop_audio("pulse", clean)
    # Give the audio dropdown a second, named, synthetic input. Select it
    # initially so choosing System Sound in the UI is a real setting change.
    user.output("pactl", "load-module", "module-remap-source", "master=qa_output.monitor",
                "source_name=qa_mic", "source_properties=device.description=QA_microphone")
    tones(user, clean)
    wait_for(lambda: len(inputs(user)) >= 4, 15, "Synthetic fixtures were not ready")
    options = {"custom-rendezvous-server":"127.0.0.1:29999", "audio-input":"QA_microphone",
               "audio-excluded-apps":json.dumps({"v":2, "mode":"include","apps":[]})}
    cfg = "rendezvous_server = '127.0.0.1:29999'\n[options]\n"
    cfg += "".join(f"{k} = {json.dumps(v)}\n" for k,v in options.items())
    user.file(user.home / ".config/rustdesk/RustDesk2.toml", cfg)
    user.output("gsettings", "set", "org.gnome.desktop.interface", "toolkit-accessibility", "true")
    run = user.start("picker-app", [binary], cwd=binary.parent)
    clean.callback(stop, run)
    probe = user.start("picker-probe", ["/usr/bin/python3", BASE / "bin/probe_picker.py"])
    try:
        code = probe.wait(180)
    finally:
        stop(probe)
        for item in ["picker-header.png","picker-settings.png","rd-picker.png"]:
            temp = user.home / item
            if temp.is_file(): shutil.copyfile(temp, BASE / item)
        # The probe emits only whitelisted labels and geometry, not home-screen content.
        print((BASE / "rdhost-picker-probe.log").read_text(errors="replace"), flush=True)
    if code:
        raise SystemExit(code)
