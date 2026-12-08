use super::app_policy::AppPolicy;
use hbb_common::{
    anyhow::{anyhow, bail, Context as _},
    ResultType,
};
use pulse::{
    callbacks::ListResult,
    channelmap::Map,
    context::{
        introspect::SinkInfo,
        subscribe::{Facility, InterestMaskSet, Operation as Event},
        Context, FlagSet as ContextFlags, State as ContextState,
    },
    def::{BufferAttr, SinkFlagSet},
    mainloop::standard::{IterateResult, Mainloop},
    operation::{Operation, State as OperationState},
    proplist::Proplist,
    sample::{Format, Spec},
    stream::{FlagSet, PeekResult, State as StreamState, Stream},
    volume::{ChannelVolumes, VolumeLinear},
};
use std::{
    cell::{Cell, RefCell},
    collections::{BTreeSet, HashMap, VecDeque},
    rc::Rc,
    thread,
    time::{Duration, Instant},
};

const FRAME: usize = 480 * 2;
const QUEUE_LIMIT: usize = FRAME * 8;

pub(crate) fn valid_id(name: &str) -> bool {
    !name.is_empty()
        && name.len() <= 255
        && !name.contains('/')
        && !name.chars().any(char::is_control)
}

fn application(properties: &Proplist) -> Option<String> {
    let binary = properties.get_str("application.process.binary")?;
    let name = binary.rsplit('/').next()?;
    valid_id(name).then(|| name.to_owned())
}

struct Playback {
    index: u32,
    sink: u32,
    application: String,
    muted: bool,
}

fn stereo_gain(mut volume: ChannelVolumes, map: &Map) -> Option<[f32; 2]> {
    if !map.is_valid() || !volume.is_valid() || !volume.is_compatible_with_cm(map) {
        return None;
    }
    let mut stereo = Map::default();
    volume.remap(map, stereo.init_stereo());
    let channels = volume.get();
    Some([
        VolumeLinear::from(channels[0]).0 as f32,
        VolumeLinear::from(channels[1]).0 as f32,
    ])
}

fn software_sink_gain(sink: &SinkInfo<'_>) -> Option<[f32; 2]> {
    // The ordinary monitor includes the software sink mix, before physical
    // gain. PulseAudio also copies the reported hardware mute to soft_muted.
    if sink.mute {
        return Some([0.; 2]);
    }
    if sink.flags.contains(SinkFlagSet::HW_VOLUME_CTRL) {
        return Some([1.; 2]);
    }
    stereo_gain(sink.volume, &sink.channel_map)
}

#[cfg(test)]
mod tests {
    use super::*;
    use pulse::volume::Volume;

    #[test]
    fn output_gain_matches_channel_positions_and_uses_linear_amplitude() {
        let mut reversed = Map::default();
        reversed.init_stereo().get_mut().swap(0, 1);
        let mut volume = ChannelVolumes::default();
        volume.reset(2);
        volume.get_mut()[0] = Volume(Volume::NORMAL.0 / 2);
        let [left, right] = stereo_gain(volume, &reversed).unwrap();
        assert!((left - 1.).abs() < 1e-6);
        assert!((right - 0.125).abs() < 1e-6);
        assert!(stereo_gain(volume, &Map::default()).is_none());
    }
}

#[derive(Clone)]
struct Source {
    name: String,
    description: String,
    sink: Option<u32>,
    sink_name: Option<String>,
    pipewire: bool,
    direct_monitor_gain: Option<[f32; 2]>,
}

struct Pulse {
    // The context must be released before its mainloop.
    context: Context,
    mainloop: Mainloop,
}

impl Pulse {
    fn new_context(mainloop: &Mainloop) -> ResultType<Context> {
        let mut context = Context::new(mainloop, "RustDesk application audio")
            .context("Could not allocate PulseAudio context")?;
        context.connect(None, ContextFlags::NOAUTOSPAWN, None)?;
        Ok(context)
    }

    fn connect() -> ResultType<Self> {
        let mainloop = Mainloop::new().context("Could not allocate PulseAudio mainloop")?;
        let context = Self::new_context(&mainloop)?;
        let mut pulse = Self { mainloop, context };
        pulse.wait_until(|p| p.context.get_state() == ContextState::Ready)?;
        Ok(pulse)
    }

    fn dispatch(&mut self) -> ResultType<()> {
        for _ in 0..32 {
            match self.mainloop.iterate(false) {
                IterateResult::Success(0) => break,
                IterateResult::Success(_) => {}
                _ => bail!("PulseAudio mainloop stopped"),
            }
        }
        if matches!(
            self.context.get_state(),
            ContextState::Failed | ContextState::Terminated
        ) {
            bail!("PulseAudio disconnected");
        }
        Ok(())
    }

    fn wait_until(&mut self, complete: impl Fn(&Self) -> bool) -> ResultType<()> {
        let deadline = Instant::now() + Duration::from_secs(2);
        while !complete(self) {
            self.dispatch()?;
            if complete(self) {
                break;
            }
            if Instant::now() >= deadline {
                bail!("PulseAudio request timed out");
            }
            thread::sleep(Duration::from_millis(1));
        }
        Ok(())
    }

    fn finish<T: ?Sized>(&mut self, mut op: Operation<T>) -> ResultType<()> {
        if let Err(err) = self.wait_until(|_| op.get_state() != OperationState::Running) {
            op.cancel();
            return Err(err);
        }
        if op.get_state() != OperationState::Done {
            bail!("PulseAudio request was cancelled");
        }
        Ok(())
    }

    fn sink_gain(&mut self, sink: u32) -> ResultType<[f32; 2]> {
        let result = Rc::new(Cell::new(None));
        let gain = result.clone();
        let op = self
            .context
            .introspect()
            .get_sink_info_by_index(sink, move |item| {
                if let ListResult::Item(info) = item {
                    gain.set(software_sink_gain(info));
                }
            });
        self.finish(op)?;
        result.get().context("Output device volume is unavailable")
    }

    fn playbacks(&mut self) -> ResultType<Vec<Playback>> {
        // Native PipeWire nodes can advertise their binary on the owning
        // client without copying the property to each playback stream.
        let clients = Rc::new(RefCell::new(HashMap::new()));
        let owners = clients.clone();
        let op = self.context.introspect().get_client_info_list(move |item| {
            if let ListResult::Item(client) = item {
                if let Some(name) = application(&client.proplist) {
                    owners.borrow_mut().insert(client.index, name);
                }
            }
        });
        self.finish(op)?;
        let clients = clients.take();
        let result = Rc::new(RefCell::new(Some(Vec::new())));
        let rows = result.clone();
        let op = self
            .context
            .introspect()
            .get_sink_input_info_list(move |item| match item {
                ListResult::Item(input) => {
                    let name = application(&input.proplist)
                        .or_else(|| clients.get(&input.client?).cloned());
                    if let (Some(rows), Some(name)) = (rows.borrow_mut().as_mut(), name) {
                        rows.push(Playback {
                            index: input.index,
                            sink: input.sink,
                            application: name,
                            muted: input.mute || input.corked,
                        });
                    }
                }
                ListResult::Error => *rows.borrow_mut() = None,
                ListResult::End => {}
            });
        self.finish(op)?;
        let rows = result
            .take()
            .context("Could not enumerate application playback")?;
        Ok(rows)
    }

    fn sources(&mut self) -> ResultType<Vec<Source>> {
        let result = Rc::new(RefCell::new(Some(Vec::new())));
        let rows = result.clone();
        let op = self
            .context
            .introspect()
            .get_source_info_list(move |item| match item {
                ListResult::Item(source) => {
                    if let (Some(rows), Some(name)) = (rows.borrow_mut().as_mut(), &source.name) {
                        let pipewire = source.driver.as_deref() == Some("PipeWire");
                        rows.push(Source {
                            name: name.to_string(),
                            description: source.description.as_deref().unwrap_or("").to_owned(),
                            sink: source.monitor_of_sink,
                            sink_name: source.monitor_of_sink_name.as_deref().map(str::to_owned),
                            pipewire,
                            // PulseAudio applies monitor source gain to direct streams.
                            // PipeWire taps the playback node upstream of this control.
                            direct_monitor_gain: if pipewire {
                                if source.mute {
                                    Some([0.; 2])
                                } else {
                                    stereo_gain(source.volume, &source.channel_map)
                                }
                            } else {
                                Some([1.; 2])
                            },
                        });
                    }
                }
                ListResult::Error => *rows.borrow_mut() = None,
                ListResult::End => {}
            });
        self.finish(op)?;
        let rows = result.take().context("Could not enumerate audio sources")?;
        Ok(rows)
    }

    fn source(&mut self, description: &str) -> ResultType<Source> {
        let sources = self.sources()?;
        if !description.is_empty() {
            let mut matching = sources.into_iter().filter(|s| s.description == description);
            let first = matching
                .next()
                .context("Selected audio source is unavailable")?;
            if matching.next().is_some() {
                bail!("Ambiguous audio source description");
            }
            return Ok(first);
        }
        let result = Rc::new(RefCell::new(None));
        let name = result.clone();
        let op = self.context.introspect().get_server_info(move |server| {
            *name.borrow_mut() = server.default_sink_name.as_deref().map(str::to_owned);
        });
        self.finish(op)?;
        let name = result.take().context("No default audio output")?;
        sources
            .into_iter()
            .find(|s| s.sink.is_some() && s.sink_name.as_deref() == Some(&name))
            .context("No monitor for the default audio output")
    }
}

pub(crate) fn list_applications() -> ResultType<BTreeSet<String>> {
    Ok(Pulse::connect()?
        .playbacks()?
        .into_iter()
        .map(|p| p.application)
        .collect())
}

pub(crate) fn list_monitor_descriptions() -> ResultType<Vec<String>> {
    Ok(Pulse::connect()?
        .sources()?
        .into_iter()
        .filter(|s| s.sink.is_some())
        .map(|s| s.description)
        .collect())
}

// PipeWire-Pulse can defer an entire recording stream while any other stream
// has an outbound message on the same client. Give each application tap a
// separate connection, while dispatching all of them on the mixer's mainloop.
struct TapContext(Context);

impl TapContext {
    fn connect(pulse: &mut Pulse) -> ResultType<Self> {
        let context = Self(Pulse::new_context(&pulse.mainloop)?);
        pulse.wait_until(|_| {
            matches!(
                context.0.get_state(),
                ContextState::Ready | ContextState::Failed | ContextState::Terminated
            )
        })?;
        if context.0.get_state() != ContextState::Ready {
            bail!("Could not connect application recording context");
        }
        Ok(context)
    }
}

impl Drop for TapContext {
    fn drop(&mut self) {
        self.0.disconnect();
    }
}

struct Recording {
    // Release the stream before its dedicated PipeWire-Pulse context.
    stream: Stream,
    _tap_context: Option<TapContext>,
    application: String,
    queued: VecDeque<f32>,
}

impl Recording {
    fn new(pulse: &mut Pulse, monitor: &str, playback: Playback, pipewire: bool) -> ResultType<Self> {
        let mut properties = Proplist::new().context("Could not allocate stream properties")?;
        // PipeWire must leave a lost target disconnected while the server processes its removal.
        for key in ["node.dont-fallback", "node.dont-reconnect"] {
            properties
                .set_str(key, "true")
                .map_err(|_| anyhow!("Could not set {key}"))?;
        }
        let spec = Spec {
            format: Format::F32le,
            channels: 2,
            rate: 48_000,
        };
        let mut tap_context = if pipewire {
            Some(TapContext::connect(pulse)?)
        } else {
            None
        };
        let context = match &mut tap_context {
            Some(tap) => &mut tap.0,
            None => &mut pulse.context,
        };
        let mut stream =
            Stream::new_with_proplist(context, "Shared application", &spec, None, &mut properties)
                .context("Could not allocate application recording stream")?;
        // Bind to the sink input *before* connecting. An ordinary monitor here would share every app.
        stream.set_monitor_stream(playback.index)?;
        let buffer = BufferAttr {
            maxlength: (QUEUE_LIMIT * 4) as u32,
            fragsize: (FRAME * 4) as u32,
            tlength: u32::MAX,
            minreq: u32::MAX,
            prebuf: u32::MAX,
        };
        stream.connect_record(
            Some(monitor),
            Some(&buffer),
            FlagSet::DONT_MOVE | FlagSet::ADJUST_LATENCY,
        )?;
        Ok(Self {
            stream,
            _tap_context: tap_context,
            application: playback.application,
            queued: VecDeque::with_capacity(QUEUE_LIMIT),
        })
    }

    fn mix(&mut self, frame: &mut [f32; FRAME]) -> ResultType<()> {
        match self.stream.get_state() {
            StreamState::Creating => return Ok(()),
            StreamState::Ready => {}
            _ => bail!("Application recording stream closed"),
        }
        while self.stream.readable_size().unwrap_or(0) > 0 {
            match self.stream.peek()? {
                PeekResult::Empty => break,
                PeekResult::Hole(bytes) => self
                    .queued
                    .extend(std::iter::repeat(0.).take((bytes / 4).min(QUEUE_LIMIT))),
                PeekResult::Data(bytes) => {
                    let skip = bytes.len().saturating_sub(QUEUE_LIMIT * 4);
                    self.queued.extend(
                        bytes[skip..]
                            .chunks_exact(4)
                            .map(|x| f32::from_le_bytes([x[0], x[1], x[2], x[3]])),
                    );
                }
            }
            self.stream.discard()?;
            let overflow = self.queued.len().saturating_sub(QUEUE_LIMIT);
            self.queued.drain(..overflow);
        }
        for (dst, sample) in frame
            .iter_mut()
            .zip(self.queued.drain(..self.queued.len().min(FRAME)))
        {
            *dst += sample;
        }
        Ok(())
    }
}

pub(crate) enum CaptureSource {
    Microphone(String),
    Applications(Mixer),
}

pub(crate) struct Mixer {
    recordings: HashMap<u32, Recording>,
    pulse: Pulse,
    policy: AppPolicy,
    description: String,
    monitor: String,
    output_gain: [f32; 2],
    changed: Rc<Cell<bool>>,
    removed: Rc<RefCell<Vec<u32>>>,
    last_refresh: Instant,
}

impl Mixer {
    pub(crate) fn open(description: String, policy: AppPolicy) -> ResultType<CaptureSource> {
        let mut pulse = Pulse::connect()?;
        let source = pulse.source(&description)?;
        if source.sink.is_none() {
            return Ok(CaptureSource::Microphone(source.name));
        }
        let changed = Rc::new(Cell::new(true));
        let removed = Rc::new(RefCell::new(Vec::new()));
        let (dirty, lost) = (changed.clone(), removed.clone());
        pulse
            .context
            .set_subscribe_callback(Some(Box::new(move |facility, event, index| {
                dirty.set(true);
                if facility == Some(Facility::SinkInput) && event == Some(Event::Removed) {
                    lost.borrow_mut().push(index);
                }
            })));
        let success = Rc::new(Cell::new(false));
        let ack = success.clone();
        let mask = InterestMaskSet::SINK_INPUT
            | InterestMaskSet::SINK
            | InterestMaskSet::SOURCE
            | InterestMaskSet::SERVER;
        let op = pulse.context.subscribe(mask, move |ok| ack.set(ok));
        pulse.finish(op)?;
        if !success.get() {
            bail!("PulseAudio subscription failed");
        }
        Ok(CaptureSource::Applications(Self {
            recordings: HashMap::new(),
            pulse,
            policy,
            description,
            monitor: source.name,
            output_gain: [0.; 2],
            changed,
            removed,
            last_refresh: Instant::now(),
        }))
    }

    fn refresh(&mut self) -> ResultType<()> {
        let source = self.pulse.source(&self.description)?;
        let sink = source
            .sink
            .context("The selected output monitor disappeared")?;
        let sink_gain = self.pulse.sink_gain(sink)?;
        let monitor_gain = source
            .direct_monitor_gain
            .context("Output monitor volume is unavailable")?;
        self.output_gain = [
            sink_gain[0] * monitor_gain[0],
            sink_gain[1] * monitor_gain[1],
        ];
        if self.monitor != source.name {
            self.recordings.clear();
            self.monitor = source.name;
        }
        let allowed = |name: &String| match &self.policy {
            AppPolicy::Include(names) => names.contains(name),
            AppPolicy::Exclude(names) => !names.contains(name),
            AppPolicy::All => false,
        };
        let mut playbacks: HashMap<_, _> = self
            .pulse
            .playbacks()?
            .into_iter()
            .filter(|p| !p.muted && p.sink == sink && allowed(&p.application))
            .map(|p| (p.index, p))
            .collect();
        self.recordings.retain(|id, r| {
            if playbacks.get(id).map(|p| &p.application) == Some(&r.application) {
                playbacks.remove(id);
                true
            } else {
                false
            }
        });
        for (id, playback) in playbacks {
            match Recording::new(&mut self.pulse, &self.monitor, playback, source.pipewire) {
                Ok(recording) => {
                    self.recordings.insert(id, recording);
                }
                Err(err) => hbb_common::throttled_log!(
                    Duration::from_secs(30),
                    warn,
                    "Could not capture playback stream {}: {}",
                    id,
                    err
                ),
            }
        }
        self.last_refresh = Instant::now();
        Ok(())
    }

    // Called once per 10 ms on the user audio helper's single capture thread.
    pub(crate) fn read_frame(&mut self, out: &mut [f32; FRAME]) -> ResultType<()> {
        self.pulse.dispatch()?;
        for index in self.removed.borrow_mut().drain(..) {
            self.recordings.remove(&index);
        }
        if self.changed.replace(false) || self.last_refresh.elapsed() >= Duration::from_secs(2) {
            self.refresh()?;
            // Another graph change arrived during introspection. Recheck it before sending samples.
            if self.changed.get() {
                out.fill(0.);
                return Ok(());
            }
        }
        out.fill(0.);
        self.recordings.retain(|id, r| match r.mix(out) {
            Ok(()) => true,
            Err(err) => {
                hbb_common::throttled_log!(
                    Duration::from_secs(30),
                    debug,
                    "Playback stream {} ended: {}",
                    id,
                    err
                );
                false
            }
        });
        for pair in out.chunks_exact_mut(2) {
            pair[0] = (pair[0] * self.output_gain[0]).clamp(-1., 1.);
            pair[1] = (pair[1] * self.output_gain[1]).clamp(-1., 1.);
        }
        Ok(())
    }
}
