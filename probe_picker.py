"""Find visible controls by actual desktop labels and inspect only the synthetic session."""
import json
import os
from pathlib import Path
import subprocess
import time
from PIL import ImageGrab, ImageStat
from picker_ui import await_window, click, named, screen_words, text_rect, xdo

labels = ("settings","general","security","display","network","service","theme","audio input device",
          "system sound","qa_microphone","application audio","all system sound","only selected applications",
          "exclude selected applications","rdgame","rdchat","rdmusic","rdlate","apply","cancel",
          "language","account","your desktop","control remote desktop","device","id","ready")

def frame():
    return ImageGrab.grab(xdisplay=os.environ["DISPLAY"]).convert("RGB")

def snapshot(reason):
    words = screen_words()
    found = {label:r for label in labels if (r:=text_rect(words,label))}
    print(reason, json.dumps(found), flush=True)
    return found

def find(label, found):
    return found.get(label) or named(label)

def tap(r):
    click(r)
    time.sleep(.4)

def main():
    win = await_window()
    subprocess.run(["wmctrl","-ir",win,"-b","add,maximized_vert,maximized_horz"],check=True)
    subprocess.run(["wmctrl","-ia",win],check=True)
    time.sleep(2)
    g = dict(s.split("=",1) for s in xdo("getwindowgeometry","--shell",win).splitlines() if "=" in s)
    x,y,w,h = [int(g[k]) for k in ("X","Y","WIDTH","HEIGHT")]
    full=frame()
    print("geometry", (x,y,w,h), "pixel deviation",ImageStat.Stat(full).stddev,flush=True)
    full.crop((max(0,x+w-220),max(0,y),min(full.width,x+w),min(full.height,y+55))).save(Path.home()/"picker-header.png")
    result = snapshot("start")
    if not ("general" in result and "security" in result):
        if named("settings"):
            tap(named("settings"))
            result=snapshot("accessible settings")
        if not ("general" in result and "security" in result):
            for gap in (95,110,123,150,18):
                # Wait for the title-bar tooltip before clicking an icon.
                xdo("mousemove", x+w-gap, y+15)
                time.sleep(.85)
                hover = snapshot("title hover "+str(gap))
                if find("settings",hover):
                    xdo("click",1)
                    time.sleep(.6)
                    result=snapshot("title menu")
                    if "general" in result and "security" in result: break
        if not ("general" in result and "security" in result):
            # Start from the visible left-column ID label, open its popup and
            # choose the explicitly named settings command.
            if "id" in result:
                r=result["id"]
                xdo("mousemove", x+177,r[1]+r[3]//2,"click",1)
                time.sleep(.4)
                menu=snapshot("ID menu")
                if find("settings",menu): tap(find("settings",menu))
            result=snapshot("settings navigation")
    if not find("general",result):
        # Try the known tab-bar control once if the Linux embedding didn't
        # expose its tooltip. This coordinate precedes the window buttons.
        xdo("mousemove",x+w-95,y+15,"click",1)
        time.sleep(1)
        result=snapshot("title control")
    general=find("general",result)
    if not general: raise RuntimeError("Could not confirm General settings")
    tap(general)
    result=snapshot("General")
    for pos in range(15):
        audio=find("audio input device",result)
        mic=find("qa_microphone",result)
        system=find("system sound",result)
        if audio and (mic or system): break
        xdo("mousemove",x+int(w*.72), y+int(h*.71),"click","--repeat","2",5)
        time.sleep(.25)
        result=snapshot("scroll "+str(pos))
    else: raise RuntimeError("Could not reach Audio Input Device")
    if "general" in result and "audio input device" in result:
        frame().crop((max(0,x+220),max(0,audio[1]-14),min(x+w,full.width),min(y+h,audio[1]+195))).save(Path.home()/"picker-settings.png")
    tap(mic or system)
    result=snapshot("audio sources")
    system=find("system sound",result)
    if not system: raise RuntimeError("System Sound was absent from the audio-source dropdown")
    tap(system)
    result=snapshot("switched to system sound")
    button=find("application audio",result)
    if not button:
        xdo("mousemove",x+int(w*.72),y+int(h*.71),"click","--repeat","2",5)
        time.sleep(.5)
        result=snapshot("after source selection")
        button=find("application audio",result)
    if not button: raise RuntimeError("Missing application picker after choosing System Sound")
    tap(button)
    time.sleep(.8)
    modal=snapshot("picker")
    items={k:find(k,modal) for k in ["rdgame","rdchat","rdmusic","rdlate","apply","cancel","only selected applications","application audio"]}
    if not all(items.values()): raise RuntimeError("Could not verify all live fixture labels and modal actions")
    for label in ("rdgame","rdmusic"):
        tap(items[label])
    # Use dialog heading, the rightmost action, and the first input checkbox.
    title,action=items["application audio"],items["apply"]
    left=max(0,min(title[0],*(items[n][0]-45 for n in ("rdgame","rdchat","rdmusic","rdlate")))-22)
    top=max(0,title[1]-24)
    right=min(full.width,action[0]+action[2]+28)
    bottom=min(full.height,action[1]+action[3]+22)
    if right-left<240 or bottom-top<180: raise RuntimeError("Dialog crop geometry invalid")
    xdo("mousemove",x+3,y+h-3)
    frame().crop((left,top,right,bottom)).save(Path.home()/"rd-picker.png")
    tap(action)
    saved=snapshot("applied")
    if not find("application audio",saved): raise RuntimeError("Picker did not dismiss on Apply")
    print("Verified General → Audio Input Device → System Sound → Application audio, live list and Apply", flush=True)

if __name__=="__main__": main()
