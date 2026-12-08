from pathlib import Path

path = Path('fixture/src/linux_capture.rs')
s = path.read_text()
def replace(before, after):
    global s
    assert s.count(before) == 1, before
    s = s.replace(before, after)

replace('    queued: VecDeque<f32>,', '''
    queued: VecDeque<f32>,
    ticks: usize, samples: usize, holes: usize, zero: usize, shortage: usize, overflow: usize, energy: f64,
    fragment: usize, queued_min: usize, queued_max: usize, primed: bool,''')
replace('            queued: VecDeque::with_capacity(QUEUE_LIMIT),','''            queued: VecDeque::with_capacity(QUEUE_LIMIT),
            ticks: 0, samples: 0, holes: 0, zero: 0, shortage: 0, overflow: 0, energy: 0.0,
            fragment: 0, queued_min: usize::MAX, queued_max: 0, primed: false,''')
replace('                    let skip = bytes.len()', '''                    self.samples += bytes.len()/4;
                    self.fragment = self.fragment.max(bytes.len()/4);
                    for chunk in bytes.chunks_exact(4) {
                        let x = f32::from_le_bytes(chunk.try_into().unwrap());
                        self.energy += (x as f64).powi(2);
                        if x.abs() < 0.0001 { self.zero += 1; }
                    }
                    let skip = bytes.len()''')
replace('PeekResult::Hole(bytes) => self\n                    .queued\n                    .extend(std::iter::repeat(0.).take((bytes / 4).min(QUEUE_LIMIT))),',
'''PeekResult::Hole(bytes) => { self.holes += bytes/4; self.queued.extend(std::iter::repeat(0.).take((bytes/4).min(QUEUE_LIMIT))); },''')
replace('            self.queued.drain(..overflow);','            self.overflow += overflow; self.queued.drain(..overflow);')
replace('        for (dst, sample) in frame', '''        self.ticks += 1;
        let n = self.queued.len();
        self.shortage += FRAME.saturating_sub(n);
        self.queued_min = self.queued_min.min(n);
        self.queued_max = self.queued_max.max(n);
        if self.ticks == 100 {
            eprintln!("TRACE {} reads={} rms={:.5} zero={} holes={} shortage={} overflow={} maxfrag={} queue={}:{}",
                self.application,self.samples,(self.energy / self.samples.max(1) as f64).sqrt(),self.zero,self.holes,
                self.shortage,self.overflow,self.fragment,self.queued_min,self.queued_max);
            self.ticks=0; self.samples=0; self.zero=0; self.holes=0; self.shortage=0; self.overflow=0;
            self.fragment=0; self.energy=0.0; self.queued_min=usize::MAX; self.queued_max=0;
        }
        if std::env::var_os("QA_PREFILL").is_some() {
            if n < FRAME { self.primed=false; }
            if !self.primed { self.primed = n >= FRAME*3; }
            if !self.primed { return Ok(()); }
        }
        for (dst, sample) in frame''')
path.write_text(s)
flow = Path('.github/workflows/linux-audio-stream-probe.yml')
fixture = Path('mixer.py')
s = fixture.read_text().replace('range(60)', 'range(300)')
s = s.replace('if not ((value > .018)', "if not phase.startswith('TRACE') and not ((value > .018)")
start=s.index("    three=record(['rdchat'])")
end=s.index('    reference=measure',start)
s=s[:start]+'''    for approach in ['ordinary','prefill','ordinary']:
        if approach == 'prefill': os.environ['QA_PREFILL']='yes'
        else: os.environ.pop('QA_PREFILL', None)
        three=record(['rdchat'])
        for window in range(6):
            check(three,{'game','music','late'},'TRACE '+approach+' '+str(window))
        stop_process(three)
'''+s[end:]
fixture.write_text(s)
