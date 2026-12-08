"""Compare a synthetic control before transmission and after stock decoding."""
import json
import os
import socket
import subprocess
import sys
import uuid
from pathlib import Path

import numpy as np


FREQ = {"game":700, "chat":1300, "music":1900, "late":2700}
RATE = 48000
FRAMES = 350


def read_n(src,n):
    data=bytearray()
    while len(data)<n:
        part=src.read(n-len(data))
        if not part: raise EOFError("Synthetic sample source ended")
        data.extend(part)
    return data


def packet(src):
    first=read_n(src,1)
    length=int.from_bytes(first+read_n(src,first[0]&3),"little")>>2
    if length>8192: raise ValueError("Unexpected synthetic audio record size")
    return read_n(src,length)


def helper(policy):
    path=Path("/tmp",f"RustDesk-{os.getuid()}","ipc_pa")
    request={"t":"Config","c":["audio-input",""]}
    nonce=str(uuid.uuid4())
    if policy:
        request={"t":"AudioCaptureStart","c":{"version":1,"device":"","policy":json.dumps(policy),"nonce":nonce}}
    payload=json.dumps(request).encode()
    width=(len(payload).bit_length()+2+7)//8
    header=((len(payload)<<2)|(width-1)).to_bytes(width,"little")
    frames=[]
    with socket.socket(socket.AF_UNIX) as conn:
        conn.settimeout(12)
        conn.connect(str(path))
        conn.sendall(header+payload)
        with conn.makefile("rb") as src:
            if policy:
                ready=json.loads(packet(src))
                assert ready["t"]=="AudioCaptureReady" and ready["c"]["nonce"]==nonce
            for _ in range(FRAMES):
                payload=packet(src)
                if len(payload) not in (0,3840): raise ValueError("Unexpected audio frame size")
                frames.append(payload or bytes(3840))
    return b"".join(frames)


def monitor(frames=FRAMES):
    proc=subprocess.Popen(["parec","--raw","--device=qa_output.monitor","--format=float32le",
                           "--channels=2","--rate=48000","--latency-msec=20"],stdout=subprocess.PIPE)
    try:
        return read_n(proc.stdout,frames*3840)
    finally:
        proc.terminate()
        proc.wait(4)


def spectrum(payload,warmup=RATE):
    # Hann-windowed, energy-preserving power in +/-80 Hz balances small
    # resampling shifts against the 600 Hz spacing of the test tones.
    frames=np.frombuffer(payload,dtype="<f4").reshape(-1,2)[warmup:]*32768
    count=RATE//10
    window=np.hanning(count)
    freq=np.fft.rfftfreq(count,1./RATE)
    answer={}
    for name,samples in (("L",frames[:,0]),("R",frames[:,1]),("M",frames.mean(axis=1))):
        chunks=samples[:len(samples)//count*count].reshape(-1,count)
        spectrum=np.abs(np.fft.rfft(chunks*window,axis=1))
        out={}
        for app,hz in FREQ.items():
            peak=spectrum[:,hz//10]*2/window.sum()
            energy=spectrum[:,abs(freq-hz)<=80]**2
            amp=np.sqrt(energy.sum(axis=1)*4/(count*(window**2).sum()))
            out[app]=[round(float(np.median(peak)),2),round(float(np.median(amp)),2),
                      round(float(np.percentile(amp,10)),2),round(float(amp.max()),2)]
        answer[name]=out
    return answer


if __name__=="__main__":
    source=sys.argv[1]
    if source=="continuous":
        secs=int(sys.argv[2])
        assert 3<=secs<=30
        stride=RATE*8
        pcm=monitor((secs+1)*100)
        print(json.dumps([spectrum(pcm[i*stride:(i+1)*stride],0) for i in range(1,secs+1)]),flush=True)
    else:
        pcm=monitor() if source=="monitor" else helper(["rdchat"] if source=="filtered" else [])
        print(json.dumps(spectrum(pcm)),flush=True)
