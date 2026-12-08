from array import array
from contextlib import ExitStack
from collections import deque
from pathlib import Path
import json
import math
import os
import select
import shutil
import subprocess
import tempfile
import threading
import time
import wave
from stream_monitor import measure, stop_process, RATE, TONES

exe = Path(__file__).resolve().parent / 'fixture' / 'target' / 'release' / 'audio-mixer-probe'
TONES['late'] = 2700
def player(root, label):
    bin = root / ('rd' + label)
    if not bin.exists():
        shutil.copy('/usr/bin/paplay', bin)
    wav = root / (label + '.wav')
    if not wav.exists():
        buf = array('h', (round(1400 * math.sin(2 * math.pi * TONES[label] * t / RATE)) for t in range(RATE)))
        with wave.open(str(wav),'wb') as f:
            f.setparams((1,2,RATE,0,'NONE',''))
            for _ in range(60): f.writeframes(buf.tobytes())
    return subprocess.Popen([bin, '--playback', '--file-format=wav', '--latency-msec=30', '--device', 'qa_main', str(wav)])

def check(rec, wanted, phase):
    with rec.ready:
        target = rec.frames + 140
        if not rec.ready.wait_for(lambda: rec.frames >= target or rec.poll() is not None,timeout=6): raise TimeoutError(phase)
        if rec.poll() is not None: raise RuntimeError('recorder closed')
        buf = b''.join(rec.tail)
    data = array('f')
    data.frombytes(buf[-(RATE // 5 * 8):])
    mono = data[::2]
    rms = math.sqrt(sum(x*x for x in mono)/len(mono))
    def level(hz):
        re = sum(s*math.cos(2*math.pi*hz*i/RATE) for i,s in enumerate(mono))
        im = sum(s*math.sin(2*math.pi*hz*i/RATE) for i,s in enumerate(mono))
        return 2*math.hypot(re, im)/len(mono)
    levels = {label:round(level(freq),5) for label,freq in TONES.items()}
    print(phase,levels,'rms',round(rms,5), flush=True)
    for k,value in levels.items():
        if not ((value > .018) if k in wanted else (value < .001)): raise RuntimeError((phase, k, value))
    if not wanted and rms > .001: raise RuntimeError(('silence', rms))
    return levels

with tempfile.TemporaryDirectory() as temp, ExitStack() as stack:
    root=Path(temp)
    def start(label):
        p=player(root,label)
        stack.callback(stop_process,p)
        return p
    start('game'); start('chat'); music=start('music')
    time.sleep(.6)
    baseline = measure('qa_main')
    print('initial host mix', baseline, flush=True)
    if any(baseline[k] < .015 for k in ['game', 'chat', 'music']): raise RuntimeError(baseline)
    print('applications',subprocess.check_output([exe,'--list'],text=True),flush=True)
    def record(rule):
        p=subprocess.Popen([exe,json.dumps(rule)],stdout=subprocess.PIPE)
        p.ready=threading.Condition()
        p.frames=0
        p.tail=deque(maxlen=20)
        def receive():
            # Drain continuously even while the fixture changes output or a
            # player. A blocked stdout would also stall Pulse's mainloop.
            while True:
                frame=p.stdout.read(3840)
                if len(frame) != 3840: break
                with p.ready:
                    p.tail.append(frame)
                    p.frames+=1
                    p.ready.notify_all()
        threading.Thread(target=receive,daemon=True).start()
        stack.callback(stop_process,p)
        return p
    inc=record({'v':2,'mode':'include','apps':['rdgame','rdmusic']})
    check(inc,{'game','music'},'include two')
    late=start('late')
    check(inc,{'game','music'},'new unselected player')
    stop_process(music)
    check(inc,{'game'},'selected player exited')
    music=start('music')
    check(inc,{'game','music'},'selected player relaunched')
    inputs=json.loads(subprocess.check_output(['pactl','--format=json','list','sink-inputs']))
    game=str(next(x['index'] for x in inputs if x['properties'].get('application.process.binary')=='rdgame'))
    subprocess.run(['pactl','set-sink-input-mute',game,'1'],check=True)
    check(inc,{'music'},'muted selected game')
    subprocess.run(['pactl','set-sink-input-mute',game,'0'],check=True)
    subprocess.run(['pactl','load-module','module-null-sink','sink_name=qa_other','rate=48000'],check=True)
    time.sleep(1)
    subprocess.run(['pactl','set-default-sink','qa_main'],check=True)
    def move_game(target):
        sinks=json.loads(subprocess.check_output(['pactl','--format=json','list','sinks']))
        sink_id=next(s['index'] for s in sinks if s['name']==target)
        for _ in range(4):
            subprocess.run(['pactl','move-sink-input',game,target],check=True)
            time.sleep(.4)
            inputs=json.loads(subprocess.check_output(['pactl','--format=json','list','sink-inputs']))
            actual=next(s['sink'] for s in inputs if str(s['index'])==game)
            if actual==sink_id: break
        else: raise RuntimeError(('wire routing did not move the player', target, actual))
        baseline=measure('qa_main')
        print('routing reference',target,baseline,flush=True)
        if (baseline['game']>.02)!=(target=='qa_main'):
            raise RuntimeError(('host routing disagrees with requested output',target,baseline))
    move_game('qa_other')
    check(inc,{'music'},'selected game moved away')
    move_game('qa_main')
    check(inc,{'game','music'},'selected game moved back')
    stop_process(inc)
    exc=record(['rdchat','rdmusic'])
    check(exc,{'game','late'},'exclude two')
    stop_process(exc)
    empty=record({'v':2,'mode':'include','apps':[]})
    check(empty,set(),'include empty')
    stop_process(empty)
    stop_process(late)
    waiting=record({'v':2,'mode':'include','apps':['rdlate']})
    check(waiting,set(),'only selected playback is offline')
    late=start('late')
    check(waiting,{'late'},'first selected playback starts during prolonged silence')
    stop_process(waiting)
    three=record(['rdchat'])
    for window in range(10):
        levels=check(three,{'game','music','late'},'three allowed '+str(window))
        if any(not .034 < levels[k] < .052 for k in ['game','music','late']):
            raise RuntimeError(('three-source amplitude drift',window,levels))
    stop_process(three)
    reference=measure('qa_main')
    print('host final mix',reference,flush=True)
    if min(reference.values()) < .015: raise RuntimeError(reference)
    if os.environ.get('QA_PULSE_BACKEND') == 'pipewire':
        TONES['native'] = 2800
        path=root/'native.wav'
        with wave.open(str(path),'wb') as f:
            f.setparams((1,2,RATE,0,'NONE',''))
            buf=array('h',(round(1400*math.sin(2*math.pi*2800*t/RATE)) for t in range(RATE)))
            for _ in range(30): f.writeframes(buf.tobytes())
        native=subprocess.Popen(['pw-play','--target','qa_main',str(path)])
        stack.callback(stop_process,native)
        time.sleep(.5)
        rows=json.loads(subprocess.check_output(['pactl','--format=json','list','sink-inputs']))
        clients=json.loads(subprocess.check_output(['pactl','--format=json','list','clients']))
        print('native owner properties',[(row['index'],row['properties'].get('application.name'),row['properties'].get('application.process.binary'),row['properties'].get('application.process.id')) for row in clients],flush=True)
        print('playback owners',[(row['index'],row.get('client'),row['properties'].get('application.name')) for row in rows],flush=True)
        print('native playback properties',
              [{k:v for k,v in r['properties'].items() if k in ('application.process.binary','application.name','node.name','application.process.id','application.id')} for r in rows],flush=True)
        names=json.loads(subprocess.check_output([exe,'--list'],text=True))
        native_names=[name for name in names if name in ('pw-play','pw-cat')]
        if len(native_names)!=1: raise RuntimeError(('native playback name', names))
        print('native host reference', measure('qa_main'),flush=True)
        native_reader=record({'v':2,'mode':'include','apps':native_names})
        check(native_reader,{'native'},'include native PipeWire program')
