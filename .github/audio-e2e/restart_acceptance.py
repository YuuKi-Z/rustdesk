"""Continuously measure a stock Windows viewer while two independent chat PIDs turn over."""
import array
from contextlib import contextmanager
import json
import math
import os
from pathlib import Path
import secrets
import statistics
import subprocess
import sys
import time
import wave

from acceptance import PORT, hashed, kill, peer_rows, tones, wait_for


FREQ = {"game":700, "a":1300, "music":1900, "b":2300, "late":2700}
TURNS = [("gap",gap) for gap in (0,.025,.075,.20,.50)]
TURNS += [("overlap",overlap) for overlap in (.125,.22,.35,.45,.65)]
LIMIT = .05


def supervisor(qa):
    # Its tree contains only the synthetic chat sources. A separate reference
    # meter records the actual old/new audible signals, including their overlap.
    active={}
    try:
        for line in sys.stdin:
            command=json.loads(line)
            if command["op"]=="start":
                proc=subprocess.Popen([qa/"fixture-chat.exe",qa/(command["tone"]+".wav")],
                    stdin=subprocess.PIPE,stdout=subprocess.PIPE,creationflags=subprocess.CREATE_NO_WINDOW)
                active[proc.pid]=proc
                if proc.stdout.readline().strip()!=b"ready": raise RuntimeError("Fixture did not start")
                pid=proc.pid
            else:
                pid=command["pid"]
                kill(active.pop(pid))
            print(pid,flush=True)
    finally:
        for proc in active.values(): kill(proc)


class Chat:
    def __init__(self,qa):
        self.proc=subprocess.Popen([sys.executable,"-u",__file__,"--supervisor",str(qa)],
                                   stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True)
    def request(self,**data):
        self.proc.stdin.write(json.dumps(data)+"\n")
        self.proc.stdin.flush()
        return int(self.proc.stdout.readline())
    def start(self,tone):
        return self.request(op="start",tone=tone)
    def stop(self,pid):
        self.request(op="stop",pid=pid)
    def close(self):
        self.proc.stdin.close()
        self.proc.wait(10)


def fixtures(qa):
    for name in ("a","b"):
        for pulse in (False,True):
            samples=array.array("h",(round(1300*math.sin(2*math.pi*FREQ[name]*t/48000))
                if not pulse or 21600<=t<23280 else 0 for t in range(48000)))
            with wave.open(str(qa/((name+"-pulse" if pulse else name)+".wav")),"wb") as out:
                out.setparams((1,2,48000,0,"NONE","NONE"));out.writeframes(samples.tobytes())


@contextmanager
def session(qa,host,stock,config,password,filtered):
    names=["rustdesk.exe"]
    if filtered: names+=["fixture-chat.exe","fixture-music.exe"]
    options={"direct-server":"Y","direct-access-port":str(PORT),"custom-rendezvous-server":"127.0.0.1:29999",
             "approve-mode":"password","verification-method":"use-permanent-password","enable-audio":"Y",
             "audio-excluded-apps":json.dumps(names)}
    content="rendezvous_server = '127.0.0.1:29999'\n[options]\n"
    (config/"RustDesk2.toml").write_text(content+"".join(f"{k} = {json.dumps(v)}\n" for k,v in options.items()),encoding="utf8")
    h=v=None
    try:
        h=subprocess.Popen([host,"--server"],cwd=host.parent)
        wait_for(lambda:any(st=="LISTENING" and pid==h.pid for _,_,st,pid in peer_rows()),35,"No host listener")
        v=subprocess.Popen([stock,"--connect",f"127.0.0.1:{PORT}","--password",password],cwd=stock.parent)
        def connected():
            matching={pid for _,_,state,pid in peer_rows() if state=="ESTABLISHED"}
            return {h.pid,v.pid}.issubset(matching)
        wait_for(connected,40,"Loopback peers did not connect")
        time.sleep(5)
        assert connected()
        yield v,connected
        assert connected()
    finally:
        kill(v);kill(h)
        time.sleep(1)


def start_meter(pid,path):
    proc=subprocess.Popen([os.environ["QA_METER"],str(pid),"includetree",path],
                          stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True)
    first=proc.stdout.readline()
    if "Capturing 10 seconds" not in first:
        kill(proc)
        raise RuntimeError("The independent meter did not confirm capture start")
    return proc,time.monotonic()


def finish(meter):
    output,_=meter.communicate(timeout=18)
    if meter.returncode or "Finished." not in output:
        raise RuntimeError("The independent meter did not complete")


def analyze(path):
    with wave.open(str(path),"rb") as wav:
        rate,channels,length=wav.getframerate(),wav.getnchannels(),wav.getnframes()
        assert rate==44100 and channels==2 and wav.getsampwidth()==2
        data=array.array("h",wav.readframes(length))
    path.unlink()
    if not 9.5<=length/rate<=10.5: raise RuntimeError(f"Incomplete 10-second PCM clip: {length/rate}")
    n=rate//100;hop=n//2
    weights={key:[complex(math.cos(2*math.pi*f*i/rate),math.sin(2*math.pi*f*i/rate))
                  * (.5-.5*math.cos(2*math.pi*i/n))*4/n for i in range(n)] for key,f in FREQ.items()}
    out=[]
    for ch in range(channels):
        signal=data[ch::channels]
        levels={key:[] for key in FREQ}
        for start in range(0,length-n+1,hop):
            frame=signal[start:start+n]
            for key,coef in weights.items():
                levels[key].append(abs(sum(x*w for x,w in zip(frame,coef))))
        out.append(levels)
    return {"step":hop/rate,"duration":length/rate,"channels":out}


def segment(clip,channel,key,start,end):
    values=clip["channels"][channel][key]
    return values[max(0,math.ceil(start/clip["step"])):math.floor(end/clip["step"])]


def capture(qa,name,target,action=None,source=None):
    paths=[qa/(name+"-viewer.wav"),qa/(name+"-source.wav")]
    meters=[]
    try:
        meters.append(start_meter(target,paths[0]))
        if source is not None: meters.append(start_meter(source,paths[1]))
        at=max(m[1] for m in meters)+2
        time.sleep(max(0,at-time.monotonic()))
        before=time.monotonic()
        details=action() if action else {}
        after=time.monotonic()
        assert all(m.poll() is None and 1.8<=before-t<4 and after-t<=7.5 for m,t in meters)
        for m,_ in meters: finish(m)
        clips=[analyze(path) for path in paths[:len(meters)]]
        timing=[(round(before-t,3),round(after-t,3)) for _,t in meters]
        return details,clips,timing
    finally:
        for m,_ in meters: kill(m)
        for p in paths: p.unlink(missing_ok=True)


def peak(clip,key):
    return max(max(ch[key]) for ch in clip["channels"])


def allowed_control(clip):
    return {key:min(statistics.median(segment(clip,ch,key,1,9)) for ch in (0,1)) for key in FREQ}


def bursts(clip,key,baseline):
    rows=[]
    for ch in (0,1):
        windows=segment(clip,ch,key,1,9)
        active=[i for i,v in enumerate(windows) if v>.30*baseline]
        groups=[]
        for i in active:
            if not groups or (i-groups[-1][-1])*clip["step"]>.125: groups.append([])
            groups[-1].append(i)
        spans=[(g[-1]-g[0]+1)*clip["step"] for g in groups]
        if len(spans)<6 or not .015<=statistics.median(spans)<=.100:
            raise RuntimeError(f"35-ms positive-control bursts not recovered: {key} {spans}")
        rows.append({"count":len(spans),"median_ms":round(statistics.median(spans)*1000,2)})
    return rows


def run():
    assert os.environ.get("GITHUB_ACTIONS")=="true" and os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted"
    qa=Path(os.environ["QA_DIR"]);host=Path(os.environ["QA_HOST"]);stock=Path(os.environ["QA_STOCK"])
    commit=(host.parent/"BUILD-COMMIT.txt").read_text().strip()
    assert commit==os.environ["HOST_COMMIT"]
    host_hash=hashed(host.with_name("librustdesk.dll"))
    assert host_hash.lower()=="d0a4fc89df025c6ecfb64699cb0cbefb1159e9dd4a18dc996b380244f2114fa3"
    config=Path(os.environ["APPDATA"])/"RustDesk"/"config"
    assert not config.exists()
    config.mkdir(parents=True)
    password="QA-"+secrets.token_hex(18)
    print("::add-mask::"+password)
    (config/"RustDesk.toml").write_text("password = "+json.dumps(password)+"\n",encoding="utf8")
    report={"host_commit":commit,"host_library_sha256":host_hash,"viewer_release":"1.5.5",
            "viewer_library_sha256":hashed(stock.with_name("librustdesk.dll")),"window_ms":10,"hop_ms":220/44.1,
            "excluded_peak_limit_fraction":LIMIT,"restarts":[]}
    players=tones(qa)
    kill(players["chat"])
    fixtures(qa)
    chat=Chat(qa)
    try:
        a=chat.start("a");b=chat.start("b")
        with session(qa,host,stock,config,password,False) as (viewer,connected):
            _,clips,_=capture(qa,"baseline",viewer.pid,source=chat.proc.pid)
            baseline,local=map(allowed_control,clips)
            assert min(baseline.values())>200 and min(local["a"],local["b"])>200
            report["viewer_baseline"]=baseline
            chat.stop(a);chat.stop(b)
            a=chat.start("a-pulse");b=chat.start("b-pulse")
            time.sleep(2)
            _,clips,_=capture(qa,"pulses",viewer.pid)
            report["positive_35ms"]={key:bursts(clips[0],key,baseline[key]) for key in ("a","b")}
            chat.stop(a);chat.stop(b)
        old=chat.start("a")
        with session(qa,host,stock,config,password,True) as (viewer,connected):
            for i,(mode,delay) in enumerate(TURNS):
                prior=old;prior_key=("a","b")[i%2];new_key=("b","a")[i%2]
                def transition():
                    if mode=="gap":
                        chat.stop(prior)
                        time.sleep(delay)
                        next_pid=chat.start(new_key)
                    else:
                        next_pid=chat.start(new_key)
                        time.sleep(delay)
                        chat.stop(prior)
                    assert prior!=next_pid
                    return {"old_pid":prior,"new_pid":next_pid}
                assert connected()
                pids,clips,times=capture(qa,"restart-"+str(i),viewer.pid,transition,chat.proc.pid)
                assert connected()
                remote,source=clips
                before,after=times[1]
                for ch in (0,1):
                    assert statistics.median(segment(source,ch,prior_key,.65,before-.15))>local[prior_key]*.70
                    assert statistics.median(segment(source,ch,new_key,after+.50,9))>local[new_key]*.70
                    assert max(segment(source,ch,new_key,.65,before-.15))<local[new_key]*.05
                    assert max(segment(source,ch,prior_key,after+.55,9))<local[prior_key]*.05
                overlap=sum(min(a/local["a"],b/local["b"])>.5 for a,b in
                            zip(source["channels"][0]["a"],source["channels"][0]["b"]))*source["step"]
                if mode=="overlap" and overlap<.035: raise RuntimeError("No simultaneous source PCM at handover")
                peak_ratios={k:peak(remote,k)/baseline[k] for k in ("a","b","music")}
                game_min=min(min(segment(remote,ch,"game",.65,9.1)) for ch in (0,1))/baseline["game"]
                row=dict(pids,mode=mode,delay_ms=round(delay*1000),source_overlap_ms=round(overlap*1000,2),
                         viewer_transition_s=times[0],viewer_pcm_s=remote["duration"],peak_fraction=peak_ratios,
                         min_game_fraction=game_min,old_frequency=FREQ[prior_key],new_frequency=FREQ[new_key])
                report["restarts"].append(row)
                print("RESTART",json.dumps(row),flush=True)
                if max(peak_ratios.values())>LIMIT or game_min<.45:
                    raise RuntimeError("Unexpected excluded peak or dropout in allowed game")
                old=pids["new_pid"]
    finally:
        chat.close()
        for proc in players.values(): kill(proc)
        (qa/"restart-results.json").write_text(json.dumps(report,indent=2),encoding="utf8")


if __name__=="__main__":
    if len(sys.argv)==3 and sys.argv[1]=="--supervisor": supervisor(Path(sys.argv[2]))
    else: run()
