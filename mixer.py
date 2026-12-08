"""Measure allowed playback and verify ownership of every live capture link."""
from array import array
from collections import deque
from contextlib import ExitStack
from pathlib import Path
from threading import Condition, Thread
import json
import math
import os
import shutil
import subprocess
import tempfile
import time
import wave
from stream_monitor import RATE, stop_process

EXE = Path(__file__).resolve().parent / 'fixture/target/release/audio-mixer-probe'
N = RATE // 5
FREQUENCIES = dict(rdgame=700, rdchat=1300, rdmusic=1900, rdlate=2700,
                   rdp4=3500, rdp5=4100, rdp6=4700, rdp7=5300, rdp8=6100)
COEFF = {name: 2*math.cos(2*math.pi*hz/RATE) for name,hz in FREQUENCIES.items()}


def level(samples, coeff):
    a = b = 0.
    for x in samples:
        a, b = x + coeff*a - b, a
    return 2*math.sqrt(max(0., a*a+b*b-coeff*a*b)) / len(samples)


def player(folder, name):
    exe, wav = folder/name, folder/(name+'.wav')
    shutil.copy('/usr/bin/paplay', exe)
    block = array('h', (round(1400*math.sin(2*math.pi*FREQUENCIES[name]*i/RATE)) for i in range(RATE)))
    with wave.open(str(wav),'wb') as w:
        w.setparams((1,2,RATE,0,'NONE',''))
        for _ in range(140):
            w.writeframes(block.tobytes())
    return subprocess.Popen([exe, '--playback', '--file-format=wav', '--latency-msec=30', '--device', 'qa_main', str(wav)])


class Analysis:
    def __init__(self, process):
        self.process = process
        self.windows = deque(maxlen=120)
        self.seq = 0
        self.condition = Condition()
        Thread(target=self.run, daemon=True).start()

    def run(self):
        while True:
            payload = self.process.stdout.read(N*8)
            if len(payload) != N*8:
                return
            samples = array('f')
            samples.frombytes(payload)
            left = samples[::2]
            values = {name:round(level(left,coeff),6) for name,coeff in COEFF.items()}
            with self.condition:
                self.seq += 1
                self.windows.append((self.seq, values))
                self.condition.notify_all()

    def next(self):
        with self.condition:
            first = self.seq + 5
            end = first + 34
            if not self.condition.wait_for(lambda:self.seq>=end, timeout=15):
                raise RuntimeError('collector timed out')
            return [r for i,r in self.windows if first<=i<=end]


def graph():
    objects=json.loads(subprocess.check_output(['pw-dump']))
    nodes={o['id']:o['info'].get('props',{}) for o in objects if o['type'].endswith(':Node') and 'info' in o}
    recorders = {i for i,n in nodes.items() if n.get('media.class')=='Stream/Input/Audio' and n.get('application.process.binary')=='audio-mixer-probe'}
    upstream = set()
    for o in objects:
        if not o['type'].endswith(':Link') or 'info' not in o:
            continue
        info=o['info']
        if info.get('input-node-id') in recorders and info.get('state')=='active':
            node=nodes[info['output-node-id']]
            upstream.add(node.get('application.process.binary') or node.get('node.name'))
    rows = json.loads(subprocess.check_output(['pactl','--format=json','list','clients']))
    clients = [r for r in rows if r.get('properties',{}).get('application.process.binary')=='audio-mixer-probe']
    return {'clients':len(clients),'recorders':len(recorders),'upstream':sorted(upstream)}


results={}
with ExitStack() as stack, tempfile.TemporaryDirectory() as d:
    folder=Path(d)
    players={}
    def start(name):
        players[name]=player(folder,name)
        stack.callback(stop_process,players[name])
    allowed=['rdgame','rdmusic','rdlate','rdp4','rdp5','rdp6','rdp7','rdp8']
    for name in ('rdgame','rdchat','rdmusic','rdlate'):
        start(name)
    time.sleep(.6)
    p=subprocess.Popen([EXE,'["rdchat"]'],stdout=subprocess.PIPE)
    stack.callback(stop_process,p)
    a=Analysis(p)
    for count in (3,4,6,8,4):
        wanted=allowed[:count]
        for name in wanted:
            if name not in players: start(name)
        for name in set(players)-set(wanted)-{'rdchat'}:
            stop_process(players.pop(name))
        windows=a.next()
        topology=graph()
        ranges={n:[min(w[n] for w in windows),max(w[n] for w in windows)] for n in FREQUENCIES}
        faults={n:sum(1 for w in windows if not ((.034<w[n]<.052) if n in wanted else w[n]<.0008)) for n in FREQUENCIES}
        passed=not any(faults.values()) and topology['upstream']==sorted(wanted) and topology['recorders']==count
        stage=f'{len(results)+1}-{count}'
        results[stage]={'range':ranges,'faults':faults,'graph':topology,'windows':windows,'passed':passed}
        print(stage,ranges,faults,topology,passed,flush=True)
        Path('result.json').write_text(json.dumps(results))
    stop_process(p)
    time.sleep(1)
    released=graph()
    print('released',released,flush=True)
    results['released']={'graph':released,'passed':released=={'clients':0,'recorders':0,'upstream':[]}}
    Path('result.json').write_text(json.dumps(results))
if not all(r['passed'] for r in results.values()):
    raise SystemExit('Playback integrity or link ownership validation failed')
