"""Optional UI evidence from the disposable Windows runner only."""
import json
import os
from pathlib import Path
import subprocess
import time

from PIL import ImageGrab
from pywinauto import Application, mouse


def run():
    if os.environ.get("GITHUB_ACTIONS") != "true" or os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted":
        raise RuntimeError("This check only runs in the ephemeral test job")
    qa = Path(os.environ["QA_DIR"])
    host = Path(os.environ["QA_HOST"])
    profile = Path(os.environ["APPDATA"]) / "RustDesk" / "config" / "RustDesk2.toml"
    # Preserve the loopback-only remote settings used by the session tests.
    text = profile.read_text(encoding="utf8")
    key = "audio-excluded-apps"
    lines = [line for line in text.splitlines() if not line.startswith(key)]
    pos = next(i for i,s in enumerate(lines) if s.strip() == "[options]")
    policy = {"v":2,"mode":"include","apps":["fixture-game.exe","fixture-music.exe"]}
    lines.insert(pos + 1, key + " = " + json.dumps(json.dumps(policy)))
    profile.write_text("\n".join(lines)+"\n",encoding="utf8")
    proc = subprocess.Popen([host],cwd=host.parent)
    app = Application(backend="uia").connect(process=proc.pid)
    try:
        win = app.window(title_re=r"^RustDesk.*")
        win.wait("exists visible", timeout=45)
        win = win.wrapper_object()
        win.set_focus()
        win.maximize()
        time.sleep(2)

        def find_visible(fragment):
            for control in win.descendants():
                if fragment.casefold() in control.window_text().casefold() and control.is_visible():
                    rect = control.rectangle()
                    if rect.width() > 0 and rect.height() > 0:
                        return control
            return None

        if not find_visible("General"):
            settings = find_visible("Settings")
            if settings:
                settings.click_input()
            else:
                # The Windows title-bar settings menu precedes the 3 window controls.
                rect = win.rectangle()
                mouse.click(coords=(rect.right - 114, rect.top + 17))
        time.sleep(1)
        rect = win.rectangle()
        for _ in range(11):
            button = find_visible("Application audio")
            if button:
                button.click_input()
                break
            mouse.scroll(coords=(rect.left + int(rect.width() * .67), rect.top + int(rect.height() * .7)), wheel_dist=-2)
            time.sleep(.35)
        time.sleep(1)
        apply = find_visible("Apply")
        cancel = find_visible("Cancel")
        browse = find_visible("Choose .exe files")
        if not (apply and cancel and browse and find_visible("fixture-game.exe") and find_visible("Only selected applications")):
            raise RuntimeError("Could not verify that the application picker is open; no screenshot taken")
        edit = next((w for w in win.descendants(control_type="Edit") if w.is_visible()),None)
        if edit:
            edit.click_input()
            edit.type_keys("fixture", with_spaces=True)
            time.sleep(.4)
        # Crop to the dialog content, avoiding unrelated desktop regions.
        heading = find_visible("Application audio")
        labels = [find_visible("fixture-game.exe"), find_visible("fixture-music.exe"), apply, cancel, browse, find_visible("Only selected applications")]
        bounds = [item.rectangle() for item in labels if item]
        left, top = min(b.left for b in bounds)-28, min(b.top for b in bounds)-130
        right, bottom = max(b.right for b in bounds)+28, max(b.bottom for b in bounds)+20
        if heading:
            hr=heading.rectangle()
            if left-60 < hr.left < right and top-95 < hr.top < bottom:
                left,top=min(left,hr.left-15),min(top,hr.top-15)
        ImageGrab.grab(bbox=(max(rect.left,left),max(rect.top,top),min(rect.right,right),min(rect.bottom,bottom))).save(qa/"audio-picker.png")
        print("Captured the verified application picker in an isolated VM.")
    finally:
        if proc.poll() is None:
            subprocess.run(["taskkill","/PID",str(proc.pid),"/T","/F"],stdout=subprocess.DEVNULL)


if __name__ == "__main__":
    run()
