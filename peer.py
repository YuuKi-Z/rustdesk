"""Authenticated RustDesk peers on a loopback-only test network, measuring the stock receiver."""
from array import array
from contextlib import ExitStack
import hashlib
import json
import math
import os
from pathlib import Path
import pwd
import secrets
import select
import statistics
import subprocess as sp
import sys
import time
import wave

BASE = Path("/opt/rd-audio")
RATE, PORT = 48000, 28973
FREQ = {"game": 700, "chat": 1300, "music": 1900, "late": 2700}
STOCK = BASE / "stock/usr/share/rustdesk/rustdesk"


def wait_for(check, timeout, message):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        if check():
            return
        time.sleep(.25)
    raise RuntimeError(message)


def stop(proc):
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(3)
        except sp.TimeoutExpired:
            proc.kill()
            proc.wait()


class User:
    def __init__(self, name):
        self.name = name
        record = pwd.getpwnam(name)
        self.uid, self.gid, self.home = record.pw_uid, record.pw_gid, Path(record.pw_dir)
        self.runtime = Path(f"/tmp/rd-audio-{self.uid}")
        self.prefix = ["setpriv", f"--reuid={self.uid}", f"--regid={self.gid}", "--init-groups"]
        self.env = {"HOME": str(self.home), "USER":name,"LOGNAME":name, "PATH":"/usr/local/bin:/usr/bin:/bin",
                    "LANG":"C.UTF-8","XDG_RUNTIME_DIR":str(self.runtime),"XDG_SESSION_TYPE":"x11",
                    "DBUS_SESSION_BUS_ADDRESS":f"unix:path={self.runtime}/bus",
                    "PULSE_SERVER":f"unix:{self.runtime}/pulse/native","PIPEWIRE_REMOTE":"pipewire-0",
                    "LIBGL_ALWAYS_SOFTWARE":"1", "GDK_BACKEND":"x11","NO_AT_BRIDGE":"1"}
        if name == "rdhost":
            session = json.loads((self.home / ".rd-synthetic-session.json").read_text())
            self.env.update({k: v for k, v in session.items() if v and k != "DBUS_SESSION_BUS_ADDRESS"})
            self.env.setdefault("XAUTHORITY",str(self.home / ".Xauthority"))
        else:
            self.env["DISPLAY"] = ":51"

    def output(self, *cmd):
        return sp.check_output(self.prefix+list(cmd),env=self.env,text=True,stderr=sp.DEVNULL)

    def start(self, name, cmd, stdout=None, cwd=None):
        output = open(BASE / f"{self.name}-{name}.log", "ab")
        try:
            return sp.Popen(self.prefix+list(cmd), env=self.env, cwd=cwd or self.home,
                            stdout=output if stdout is None else stdout, stderr=output)
        finally:
            output.close()

    def file(self, path, content):
        self.output("mkdir","-p",str(path.parent))
        path.write_text(content)
        path.chmod(0o600)
        os.chown(path,self.uid,self.gid)

    def desktop_audio(self, backend, cleanup):
        def child(label, args):
            proc=self.start(label,args)
            cleanup.callback(stop,proc)
            return proc
        child("dbus",["dbus-daemon","--session","--nofork","--address="+self.env["DBUS_SESSION_BUS_ADDRESS"]])
        if self.name=="rdpeer":
            child("xvfb",["Xvfb",":51","-screen","0","1024x768x24","-nolisten","tcp","-ac"])
        wait_for(lambda: (self.runtime / "bus").is_socket(),8,"Private session bus unavailable")
        self.output("mkdir","-p",str(self.runtime/"pulse"))
        if backend=="pulse":
            child("pulse",["pulseaudio","-n","--daemonize=no","--exit-idle-time=-1",
                "--load=module-native-protocol-unix socket="+str(self.runtime/"pulse/native"),
                "--load=module-null-sink sink_name=qa_output rate=48000"])
        else:
            child("pipewire",["pipewire"])
            wait_for(lambda:(self.runtime/"pipewire-0").is_socket(),10,"Missing PipeWire socket")
            child("wireplumber",["wireplumber"])
            child("pipewire-pulse",["pipewire-pulse"])
        def connected():
            try:
                self.output("pactl","info")
                return True
            except sp.CalledProcessError:
                return False
        wait_for(connected,12,"Private audio server unavailable")
        if backend=="pipewire":
            self.output("pactl","load-module","module-null-sink","sink_name=qa_output","rate=48000")
        self.output("pactl","set-default-sink","qa_output")
        print(self.name,self.env["DISPLAY"],[ln for ln in self.output("pactl","info").splitlines() if "Server Name" in ln])
        self.output("xdpyinfo")


def tones(host, cleanup):
    players={}
    def launch(label,low_latency=True):
        path=BASE / (label+".wav")
        sample=array("h",(round(1100*math.sin(2*math.pi*FREQ[label]*t/RATE)) for t in range(RATE)))
        if not path.exists():
            with wave.open(str(path),"wb") as f:
                f.setparams((1,2,RATE,0,"NONE","not compressed"))
                for _ in range(600):
                    f.writeframes(sample.tobytes())
        latency=["--latency-msec=30"] if low_latency else []
        proc=host.start(label, [BASE/"bin"/("rd"+label),"--playback","--file-format=wav",*latency,"-d","qa_output",
                   "--property",f"application.process.binary=rd{label}",
                   "--property",f"application.id=rd.test.{label}",path])
        players[label]=proc
        cleanup.callback(stop,proc)
        return proc
    for label in FREQ: launch(label,low_latency=False)
    return players,launch


def inputs(user):
    return json.loads(user.output("pactl","--format=json","list","sink-inputs"))

def graph_diagnostics(host,peer):
    for u in (host,peer):
        relevant=[]
        for proc in Path("/proc").glob("[0-9]*"):
            try:
                if proc.stat().st_uid!=u.uid or (proc/"comm").read_text().strip()!="rustdesk":
                    continue
                args=(proc/"cmdline").read_bytes().split(b"\0")
                env=(proc/"environ").read_bytes().split(b"\0")
                safe=[v.decode(errors="replace") for v in env if v.startswith((b"PULSE_SERVER=",b"XDG_RUNTIME_DIR="))]
                role=next((v.decode() for v in args if v in (b"--server",b"--cm",b"--tray",b"--connect")),"GUI")
                relevant.append([proc.name,role,safe])
            except OSError:
                continue
        sources=json.loads(u.output("pactl","--format=json","list","sources"))
        outs=json.loads(u.output("pactl","--format=json","list","source-outputs"))
        print("AUDIO_GRAPH",json.dumps({"user":u.name,"expected_server":u.env["PULSE_SERVER"],
              "processes":relevant,"sources":[[v["index"],v["name"]] for v in sources],
              "recorders":[[v["source"],v.get("properties",{}).get("application.process.binary","")] for v in outs],
              "players":[[v["sink"],v.get("properties",{}).get("application.process.binary","")] for v in inputs(u)]}),flush=True)


def levels(user):
    proc=user.start("measure",["parec","--raw","--device=qa_output.monitor","--format=s16le",
                              "--channels=1","--rate=48000","--latency-msec=20"],stdout=sp.PIPE)
    data=bytearray()
    try:
        end=time.monotonic()+8
        while len(data)<RATE*2*1.5:
            left=end-time.monotonic()
            if left<=0 or not select.select([proc.stdout],[],[],left)[0]:
                raise RuntimeError("Virtual output stalled")
            pkt=os.read(proc.stdout.fileno(),32768)
            if not pkt: raise RuntimeError("PCM monitor closed")
            data.extend(pkt)
    finally:
        stop(proc)
        proc.stdout.close()
    values=array("h"); values.frombytes(data[:len(data)//2*2])
    samples=RATE//10
    result={}
    for label,f in FREQ.items():
        weights=[complex(math.cos(2*math.pi*f*i/RATE),math.sin(2*math.pi*f*i/RATE)) for i in range(samples)]
        result[label]=round(statistics.median(
            abs(sum(v*w for v,w in zip(values[s:s+samples],weights)))*2/samples
            for s in range(samples*2,len(values)-samples,samples)),2)
    return result


def socket_state():
    return sp.check_output(["ss","-ntpH"],text=True)


def policy(phase):
    return {"multiple": ["rdchat","rdmusic"],
            "include": {"v":2,"mode":"include","apps":["rdgame","rdmusic"]},
            "empty": {"v":2,"mode":"include","apps":[]},
            "late": {"v":2,"mode":"include","apps":["rdlate"]},
            "single": ["rdchat"]}.get(phase)


def run(backend):
    assert os.environ.get("GITHUB_ACTIONS")=="true" and os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted"
    assert {row["ifname"] for row in json.loads(sp.check_output(["ip","-j","link"]))}=={"lo"}
    host,peer=User("rdhost"),User("rdpeer")
    password=secrets.token_urlsafe(24)
    print("::add-mask::"+password)
    featured=bool(os.environ.get("HOST_RUN"))
    binary=Path("/usr/local/lib/rd-audio-test/rustdesk") if featured else STOCK
    host.env["LD_LIBRARY_PATH"]=str(binary.parent/"lib")
    peer.env["LD_LIBRARY_PATH"]=str(STOCK.parent/"lib")
    host_sha=hashlib.sha256((binary.parent/"lib/librustdesk.so").read_bytes()).hexdigest()
    stock_sha=hashlib.sha256((STOCK.parent/"lib/librustdesk.so").read_bytes()).hexdigest()
    print(json.dumps({"feature":featured, "host_library_sha256":host_sha,"stock_library_sha256":stock_sha}))
    assert (host_sha!=stock_sha)==featured
    configs=host.home/".config/rustdesk"
    viewer_configs=peer.home/".config/rustdesk"
    host.file(configs/"RustDesk.toml","password = "+json.dumps(password)+"\n")
    base_options={"custom-rendezvous-server":"127.0.0.1:29999","enable-audio":"Y"}
    config_text=lambda opts:"rendezvous_server = '127.0.0.1:29999'\n[options]\n"+"".join(f"{k} = {json.dumps(v)}\n" for k,v in opts.items())
    peer.file(viewer_configs/"RustDesk2.toml",config_text(base_options))
    results={}
    with ExitStack() as clean:
        for user in [host,peer]: user.desktop_audio(backend,clean)
        players,launch=tones(host,clean)
        wait_for(lambda:len(inputs(host))==4,10,"Missing host player streams")
        print("Host renderer binaries",[i["properties"].get("application.process.binary") for i in inputs(host)])
        def spectra(stage,helper=None):
            specs=[("decoded",peer,"monitor"),("local",host,"monitor")]
            if helper: specs.append(("helper",host,helper))
            with ExitStack() as clean_probes:
                probes=[]
                for name,u,src in specs:
                    args=["/usr/bin/env","OPENBLAS_NUM_THREADS=1","/usr/bin/python3",BASE/"bin/spectrum.py",src]
                    proc=u.start("spectrum-"+stage+"-"+name,args,stdout=sp.PIPE)
                    probes.append((name,proc))
                    clean_probes.callback(stop,proc)
                for name,proc in probes:
                    out,_=proc.communicate(timeout=22)
                    if proc.returncode: raise RuntimeError(f"{stage} spectrum exited {proc.returncode}: {name}")
                    value=json.loads(out)
                    results[stage+"_"+name]=value
                    print("SPECTRUM",stage,name,json.dumps(value),flush=True)
        if featured:
            bridge=BASE/"bin/picker_bridge.py"
            caller=host.start("picker-bridge",["python3",bridge,binary.parent/"lib/librustdesk.so"],stdout=sp.PIPE)
            try:
                bridge_stdout,_=caller.communicate(timeout=24)
            finally:
                stop(caller)
            if caller.returncode!=0:
                raise RuntimeError(f"Packaged picker helper exited {caller.returncode}")
            result=next((ln for ln in bridge_stdout.decode().splitlines() if ln.startswith('{"pickerCandidates":')),None)
            if result is None: raise RuntimeError("Packaged picker returned no fixture measurement")
            results["picker_bridge"]=json.loads(result)
            print("PACKAGED_PICKER_BRIDGE",result,flush=True)
        results["local"]=levels(host)
        assert min(results["local"].values())>120
        assert max(levels(peer).values())<5
        failures=[]
        def change_errors(sample, allowed):
            errors=[]
            for k in FREQ:
                baseline=results["local"][k]
                if k in allowed and not baseline*.80<=sample[k]<=baseline*1.20:
                    errors.append(f"{k} should match source {baseline}, measured {sample[k]}")
                if k not in allowed and sample[k]>max(6,baseline*.05):
                    errors.append(f"unexpected {k} at {sample[k]}")
            return errors
        def check_filter(sample,allowed):
            errors=change_errors(sample,allowed)
            if errors: raise RuntimeError(", ".join(errors))
        def filtered_control(phase,first,target):
            attempts=[first]
            started=time.monotonic()
            while True:
                for key in set(FREQ)-target:
                    if attempts[-1][key]>max(6,results["local"][key]*.05):
                        raise RuntimeError(f"{phase}: decoded excluded {key}: {attempts[-1]}")
                if len(attempts)>=2 and all(not change_errors(v,target) for v in attempts[-2:]):
                    break
                if time.monotonic()-started>12:
                    raise RuntimeError(f"{phase} did not sustain selected streams: {attempts}")
                attempts.append(levels(peer))
            print("FILTER_WINDOWS",phase,json.dumps(attempts),flush=True)
            return attempts[-1]
        def sustained_three(stage):
            args=["/usr/bin/env","OPENBLAS_NUM_THREADS=1","/usr/bin/python3",BASE/"bin/spectrum.py","continuous","14"]
            proc=peer.start("sustained-"+stage,args,stdout=sp.PIPE)
            try:
                out,_=proc.communicate(timeout=25)
            finally:
                stop(proc)
            if proc.returncode: raise RuntimeError(stage+" could not record official viewer playback")
            windows=json.loads(out)
            assert len(windows)==14
            evidence=[[w["M"][app][1] for app in FREQ] for w in windows]
            print("SUSTAINED_THREE",stage,json.dumps(evidence),flush=True)
            results[stage]=windows
            for i,win in enumerate(windows):
                for channel in ("L","R"):
                    for app in FREQ:
                        _,amp,low,high=win[channel][app]
                        ref=results["local"][app]
                        if app=="chat":
                            ok=high<max(6,ref*.05)
                        else:
                            ok=ref*.80<=amp<=ref*1.20 and low>=ref*.65
                        if not ok:
                            graph_diagnostics(host,peer)
                            spectra("diagnose_"+stage,"filtered")
                            raise RuntimeError(f"{stage} second {i+1}, {channel} {app}: {win[channel][app]} vs {ref}")
        def positive_control(phase, first):
            attempts=[first]
            until=time.monotonic()+24
            while time.monotonic()<until:
                if len(attempts)>=2 and all(not change_errors(window,set(FREQ)) for window in attempts[-2:]):
                    break
                attempts.append(levels(peer))
            print("POSITIVE_WINDOWS",phase,json.dumps(attempts),flush=True)
            if len(attempts)<2 or any(change_errors(window,set(FREQ)) for window in attempts[-2:]):
                graph_diagnostics(host,peer)
                print("Measured host source at failure",levels(host),flush=True)
                failures.append(f"{phase} did not sustain the stock amplitude level in two windows")
            return attempts[-1]
        for phase in (["all","single","multiple","include","empty","late","restore"] if featured else ["all"]):
            opts=dict(base_options,**{"direct-server":"Y","direct-access-port":str(PORT),"approve-mode":"password","verification-method":"use-permanent-password"})
            chosen=policy(phase)
            if chosen is not None: opts["audio-excluded-apps"]=json.dumps(chosen)
            if phase=="late": stop(players["late"])
            host.file(configs/"RustDesk2.toml",config_text(opts))
            with ExitStack() as connection:
                server=host.start("server-"+phase,[binary,"--server"],cwd=binary.parent)
                connection.callback(stop,server)
                wait_for(lambda:f":{PORT} " in sp.check_output(["ss","-lntH"],text=True),30,"Direct listener did not start")
                viewer=peer.start("viewer-"+phase,[STOCK,"--connect",f"127.0.0.1:{PORT}","--password",password],cwd=STOCK.parent)
                connection.callback(stop,viewer)
                wait_for(lambda: f":{PORT} " in socket_state(),32,"No established direct connection")
                if phase in ("all","restore","include","multiple","single"):
                    wait_for(lambda:bool(inputs(peer)),38,"Official viewer did not open its playback stream")
                time.sleep(4)
                measured=levels(peer)
                if phase in ("all","restore"):
                    graph_diagnostics(host,peer)
                    measured=positive_control(phase,measured)
                results[phase]=measured
                print(json.dumps({"phase":phase,"decoded_levels":measured,"viewer_input_count":len(inputs(peer))}),flush=True)
                if phase in ("all","restore"):
                    if featured and phase=="all":
                        # Invoke the real installed administrative CLI against the
                        # logged-in host. Keep the viewer connected throughout.
                        cli_env=dict(os.environ, LD_LIBRARY_PATH=host.env["LD_LIBRARY_PATH"])
                        def command(*args):
                            return sp.check_output([str(binary),"--option","audio-excluded-apps",*args],
                                cwd=binary.parent,env=cli_env,text=True,timeout=12).strip()
                        for name,allowed in [("include",{"game","music"}),("empty",set()),
                                             ("multiple",{"game","late"}),("restore",set(FREQ))]:
                            rule=policy(name)
                            option=json.dumps(rule) if rule is not None else ""
                            command(option)
                            if command()!=option: raise RuntimeError("Live setting was not saved: "+name)
                            time.sleep(1.5)
                            value=levels(peer)
                            if name=="restore":
                                value=positive_control("live_restore",value)
                            else:
                                value=filtered_control("live_"+name,value,allowed)
                            print(json.dumps({"live_phase":name,"decoded_levels":value}),flush=True)
                            results["live_"+name]=value
                            if name!="restore":
                                check_filter(value,allowed)
                            if server.poll() is not None or viewer.poll() is not None:
                                raise RuntimeError("Peer restarted during a live policy change")
                else:
                    allowed={"single":{"game","music","late"},"multiple":{"game","late"},"include":{"game","music"},"empty":set(),"late":set()}[phase]
                    if phase=="single":
                        sustained_three("three_cold")
                        cli_env=dict(os.environ,LD_LIBRARY_PATH=host.env["LD_LIBRARY_PATH"])
                        def apply(rule):
                            sp.run([str(binary),"--option","audio-excluded-apps",json.dumps(rule)],
                                   cwd=binary.parent,env=cli_env,check=True,timeout=12)
                        apply(policy("include"))
                        time.sleep(3)
                        filtered_control("pair_before_switch",levels(peer),{"game","music"})
                        apply(policy("single"))
                        time.sleep(3)
                        sustained_three("three_after_switch")
                        stop(players["late"])
                        time.sleep(2)
                        filtered_control("pair_before_relaunch",levels(peer),{"game","music"})
                        launch("late")
                        wait_for(lambda:levels(host)["late"]>results["local"]["late"]*.8,10,"Late fixture inaudible locally")
                        time.sleep(3)
                        sustained_three("three_after_relaunch")
                        measured=levels(peer)
                    measured=filtered_control(phase,measured,allowed)
                    results[phase]=measured
                    if phase=="single" and os.environ["HOST_COMMIT"]!="138b2e151abdfc788badcdb795c1fa935b17d318":
                        target=set(FREQ)-{"chat"}
                        before=levels(host)
                        host.output("pactl","set-sink-volume","qa_output","70%")
                        try:
                            time.sleep(1.0)
                            local=levels(host)
                            received=levels(peer)
                            for app in target:
                                ratio=local[app]/before[app]
                                if not .20<ratio<.75:
                                    raise RuntimeError(f"Software sink control did not attenuate local {app}: {ratio}")
                                expected=measured[app]*ratio
                                if abs(received[app]-expected)>max(35,expected*.22):
                                    raise RuntimeError(f"Wrong sink gain in decoded {app}: {received[app]} vs {expected}")
                            if received["chat"]>max(6,results["local"]["chat"]*.05):
                                raise RuntimeError("Excluded chat audible after software sink volume change")
                            rows={"host_before":before,"host_after":local,"viewer_before":measured,"viewer_after":received}
                            results["volume_70_percent"]=rows
                            print("DECODED_SINK_GAIN",json.dumps(rows),flush=True)
                        finally:
                            host.output("pactl","set-sink-volume","qa_output","100%")
                    if phase=="multiple":
                        stop(players["chat"]); launch("chat")
                    if phase=="late":
                        launch("late")
                    if phase in ("multiple","late"):
                        label,case=("chat","excluded_restart") if phase=="multiple" else ("late","allowed_launch")
                        wait_for(lambda:any(v["properties"].get("application.process.binary")=="rd"+label
                                            for v in inputs(host)),8,"Fixture playback stream was not registered: "+label)
                        def audible():
                            return levels(host)[label]>=results["local"][label]*.80
                        wait_for(audible,10,"Fixture did not become audible at the host sink: "+label)
                        target=allowed if phase=="multiple" else {"late"}
                        started=time.monotonic()
                        attempts=[]
                        while time.monotonic()-started<14:
                            value=levels(peer)
                            attempts.append(value)
                            for app in set(FREQ)-target:
                                if value[app]>max(6,results["local"][app]*.05):
                                    raise RuntimeError(f"{case}: decoded excluded {app}: {value}")
                            if len(attempts)>=2 and all(not change_errors(v,target) for v in attempts[-2:]):
                                break
                        results[case]=attempts[-1]
                        print("DYNAMIC_PLAYER",case,json.dumps(attempts),flush=True)
                        if len(attempts)<2 or any(change_errors(v,target) for v in attempts[-2:]):
                            graph_diagnostics(host,peer)
                            print("Dynamic source at failure",levels(host),flush=True)
                            failures.append(case+" did not sustain the expected selected playback")
                if f":{PORT} " not in socket_state(): raise RuntimeError("Connection lost during measurement")
            for u in [peer,host]:
                sp.run(["pkill","-u",u.name,"-x","rustdesk"],check=False)
            if featured and phase=="all":
                # The initial whole-sink and live restoration controls exercise
                # the large default Pulse buffer. Exercise short playback
                # latency in every later session, including both restart cases.
                for label in FREQ: stop(players[label])
                for label in FREQ: launch(label)
                wait_for(lambda:len(inputs(host))==4,10,"Low-latency renderers were not registered")
                wait_for(lambda:not change_errors(levels(host),set(FREQ)),10,
                         "Low-latency reference tones are not audible at the host")
                chat=next(v for v in inputs(host) if v["properties"].get("application.process.binary")=="rdchat")
                host.output("pactl","set-sink-input-mute",str(chat["index"]),"1")
                old_path=host.env["LD_LIBRARY_PATH"]
                host.env["LD_LIBRARY_PATH"]=str(STOCK.parent/"lib")
                try:
                    with ExitStack() as reference:
                        official_host=host.start("stock-matched-server",[STOCK,"--server"],cwd=STOCK.parent)
                        reference.callback(stop,official_host)
                        wait_for(lambda:f":{PORT} " in sp.check_output(["ss","-lntH"],text=True),25,"Stock control did not listen")
                        official_peer=peer.start("stock-matched-viewer",[STOCK,"--connect",f"127.0.0.1:{PORT}","--password",password],cwd=STOCK.parent)
                        reference.callback(stop,official_peer)
                        wait_for(lambda:bool(inputs(peer)),38,"Stock control did not open playback")
                        time.sleep(4)
                        spectra("stock_three")
                finally:
                    host.env["LD_LIBRARY_PATH"]=old_path
                    host.output("pactl","set-sink-input-mute",str(chat["index"]),"0")
                    for u in [host,peer]: sp.run(["pkill","-u",u.name,"-x","rustdesk"],check=False)
            time.sleep(2)
        results["local_after"]=levels(host)
        assert min(results["local_after"].values())>120
        if featured:
            # Only the empty include rule is saved. Any displayed executable
            # names therefore came from the running applications list.
            host.file(configs/"RustDesk2.toml",config_text(dict(base_options,**{"audio-excluded-apps":json.dumps(policy("empty"))})))
            host.env.pop("NO_AT_BRIDGE",None)
            host.env["GTK_MODULES"]="gail:atk-bridge"
            host.env["ACCESSIBILITY_ENABLED"]="1"
            window=None
            try:
                host.output("gsettings","set","org.gnome.desktop.interface","toolkit-accessibility","true")
                window=host.start("application-settings",[binary],cwd=binary.parent)
                script=BASE/"bin/picker_ui.py"
                evidence=host.start("picker-evidence",["/usr/bin/python3",str(script)])
                if evidence.wait(55)==0:
                    import shutil
                    shutil.copyfile(host.home/"rd-picker.png",BASE/"picker.png")
                    results["picker_ui"]="verified fixture labels and actions"
                else:
                    print("UI screenshot unavailable: ", (BASE/"rdhost-picker-evidence.log").read_text(errors="replace")[-400:])
            except Exception as error:
                print("Optional picker screenshot unavailable:",type(error).__name__)
            finally:
                if window: stop(window)
    (BASE/"levels.json").write_text(json.dumps(results,indent=2))
    if failures: raise RuntimeError("; ".join(failures))


if __name__=="__main__":
    try:
        run(sys.argv[1])
    except Exception:
        for user in ["rdhost","rdpeer"]:
            for path in list(Path("/home",user,".local/share/logs/RustDesk").rglob("*.log"))[-4:]+list(BASE.glob(user+"-*.log")):
                print("Diagnostics:",path.name)
                for line in path.read_text(errors="replace").splitlines()[-18:]:
                    if not any(k in line.lower() for k in ["password","token","public_key","secret","key_pair","--connect"]):
                        print(line[:350])
        print(socket_state())
        raise
