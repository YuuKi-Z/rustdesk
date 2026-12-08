"""Capture only a verified Flutter picker from the synthetic host's own X11 window."""
import os
from pathlib import Path
import csv
import io
import re
import subprocess as sp
import sys
import time
import pyatspi
from PIL import Image, ImageGrab


def xdo(*args):
    return sp.check_output(["xdotool", *(str(a) for a in args)], text=True).strip()


def visible(handle):
    return handle.getState().contains(pyatspi.STATE_SHOWING)


def named(fragment):
    result=[]
    pending=[app for app in pyatspi.Registry.getDesktop(0) if "rustdesk" in (app.name or "").lower()]
    for _ in range(800):
        if not pending: break
        node=pending.pop()
        try:
            if fragment in (node.name or "").lower() and visible(node):
                r=node.queryComponent().getExtents(pyatspi.DESKTOP_COORDS)
                if 0<=r.x<1700 and 0<=r.y<1100 and r.width>4 and r.height>4:
                    result.append((r.x,r.y,r.width,r.height))
            pending.extend(list(node))
        except Exception:
            pass
    return min(result,key=lambda x:x[2]*x[3]) if result else None


def click(rect):
    x,y,w,h=rect
    xdo("mousemove", x+w//2,y+h//2,"click",1)


def screen_words():
    # Inspect only this synthetic display. Never log home-screen text or save a
    # full-screen frame: the only published image is the confirmed dialog crop.
    frame=ImageGrab.grab(xdisplay=os.environ["DISPLAY"]).convert("L")
    frame=frame.resize((frame.width*2,frame.height*2),Image.Resampling.BICUBIC if hasattr(Image,"Resampling") else Image.BICUBIC)
    buf=io.BytesIO()
    frame.save(buf,format="PNG")
    tsv=sp.run(["tesseract","stdin","stdout","--psm","11","tsv"],input=buf.getvalue(),
               stdout=sp.PIPE,stderr=sp.DEVNULL,check=True,timeout=6).stdout.decode()
    words=[]
    for row in csv.DictReader(io.StringIO(tsv),delimiter="\t"):
        word=(row.get("text") or "").strip().lower().strip("|:.,()[]*")
        if not word: continue
        x,y,w,h=(int(row[k])//2 for k in ("left","top","width","height"))
        words.append((word,x,y,w,h))
    return words


def text_rect(rows,phrase):
    parts=phrase.split()
    for i in range(len(rows)-len(parts)+1):
        group=rows[i:i+len(parts)]
        if [r[0] for r in group]!=parts or max(r[2] for r in group)-min(r[2] for r in group)>14:
            continue
        left=min(r[1] for r in group); top=min(r[2] for r in group)
        return left,top,max(r[1]+r[3] for r in group)-left,max(r[2]+r[4] for r in group)-top
    return None


def await_window():
    for _ in range(30):
        rows=sp.check_output(["wmctrl","-l"],text=True)
        win=next((line.split()[0] for line in rows.splitlines() if line.rstrip().endswith("RustDesk")),None)
        if win: return win
        time.sleep(.4)
    raise RuntimeError("No RustDesk main window")


def main():
    os.environ.pop("NO_AT_BRIDGE",None)
    window=await_window()
    sp.run(["wmctrl","-ir",window,"-b","add,maximized_vert,maximized_horz"],check=True)
    sp.run(["wmctrl","-ia",window],check=True)
    time.sleep(1.8)
    geo=dict(s.split("=",1) for s in xdo("getwindowgeometry","--shell",window).splitlines() if "=" in s)
    x,y,w,h=[int(geo[k]) for k in ("X","Y","WIDTH","HEIGHT")]
    if not (named("general") or text_rect(screen_words(),"general")):
        settings=named("settings")
        if settings:
            click(settings)
            time.sleep(.6)
        if not (named("general") or text_rect(screen_words(),"general")):
            # The main Flutter tab bar has three 27-pixel window buttons.
            xdo("mousemove",x+w-95,y+14,"click",1)
            time.sleep(.8)
        if not (named("general") or text_rect(screen_words(),"general")):
            field=text_rect(screen_words(),"id")
            if field:
                xdo("mousemove",x+177,field[1]+field[3]//2,"click",1)
                time.sleep(.8)
    for _ in range(14):
        button=named("application audio") or text_rect(screen_words(),"application audio")
        if button: break
        xdo("mousemove",x+int(w*.7),y+int(h*.70),"click","--repeat","2",5)
        time.sleep(.3)
    else:
        raise RuntimeError("Settings did not expose the application audio control")
    click(button)
    time.sleep(1.5)
    # The policy has no remembered selections: fixture labels must come from the live list.
    visible_words=screen_words()
    labels=[named(s) or text_rect(visible_words,s) for s in ("rdgame","rdmusic","apply","cancel")]
    if not all(labels):
        raise RuntimeError("The modal did not expose its two live fixtures and both action buttons")
    title=named("application audio") or text_rect(visible_words,"application audio")
    a,b,c,d=zip(*labels)
    left=max(x,min(a)-82);top=max(y,min(b)-165)
    right=min(x+w,max(i+k for i,k in zip(a,c))+30)
    bottom=min(y+h,max(j+l for j,l in zip(b,d))+24)
    if title and left-100<=title[0]<right and top-130<=title[1]<min(b):
        left=min(left,max(x,title[0]-18));top=min(top,max(y,title[1]-17))
    if not (220<right-left<w and 150<bottom-top<h):
        raise RuntimeError("Unsafe picker crop")
    shot=ImageGrab.grab(xdisplay=os.environ["DISPLAY"]).crop((left,top,right,bottom))
    shot.save(Path.home()/"rd-picker.png")
    print("Verified rdgame, rdmusic, Apply and Cancel in the live Flutter picker")


if __name__=="__main__":
    main()
