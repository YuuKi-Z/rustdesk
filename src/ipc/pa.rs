use super::{Bytes, ConnClient, Connection, ConnectionTmpl, Data};
use crate::audio_service::{
    app_policy::AppPolicy,
    linux_capture::{self, CaptureSource, Mixer},
    AUDIO_DATA_SIZE_U8,
};
use hbb_common::{
    anyhow::{bail, Context as _},
    bytes::BytesMut,
    log,
    tokio::{self, sync::mpsc},
    ResultType,
};
use std::time::{Duration, Instant};

const VERSION: u32 = 1;
const PERIOD: Duration = Duration::from_millis(10);

pub(crate) enum Input {
    Socket(ConnectionTmpl<ConnClient>),
    Silence,
}

impl Input {
    pub(crate) async fn open(device: String, policy: String) -> ResultType<Self> {
        let policy_kind = match AppPolicy::parse(&policy, linux_capture::valid_id) {
            Ok(rule) => rule,
            Err(err) => {
                log::warn!("Invalid Linux application audio policy, muting system sound: {err}");
                return Ok(Self::Silence);
            }
        };
        let mut connection = super::connect(1000, "_pa").await?;
        if policy_kind == AppPolicy::All {
            connection
                .send(&Data::Config(("audio-input".to_owned(), Some(device))))
                .await?;
        } else {
            negotiate(&mut connection, device, policy).await?;
        }
        Ok(Self::Socket(connection))
    }

    pub(crate) async fn frame(&mut self) -> ResultType<BytesMut> {
        match self {
            Self::Socket(socket) => socket.next_raw().await,
            Self::Silence => {
                tokio::time::sleep(PERIOD).await;
                Ok(BytesMut::new())
            }
        }
    }
}

async fn negotiate<T>(
    connection: &mut ConnectionTmpl<T>,
    device: String,
    policy: String,
) -> ResultType<()>
where
    T: tokio::io::AsyncRead + tokio::io::AsyncWrite + Unpin,
{
    let nonce = uuid::Uuid::new_v4().to_string();
    connection
        .send(&Data::AudioCaptureStart {
            version: VERSION,
            nonce: nonce.clone(),
            device,
            policy,
        })
        .await?;
    // Old helpers treat an unknown request as a request for the entire
    // default sink. No raw PCM is ever accepted before this handshake.
    if !is_ready(connection.next_timeout(5000).await?, &nonce) {
        bail!("The audio helper did not confirm application filtering");
    }
    Ok(())
}

fn is_ready(reply: Option<Data>, expected_nonce: &str) -> bool {
    matches!(reply, Some(Data::AudioCaptureReady { version: VERSION, nonce }) if nonce == expected_nonce)
}

enum Request {
    Ordinary(String),
    Filtered { device: String, policy: AppPolicy },
}

fn decode(request: Option<Data>) -> ResultType<(Request, Option<String>)> {
    match request {
        Some(Data::Config((key, Some(device)))) if key == "audio-input" => {
            Ok((Request::Ordinary(device), None))
        }
        Some(Data::AudioCaptureStart {
            version: VERSION,
            nonce,
            device,
            policy,
        }) => {
            uuid::Uuid::parse_str(&nonce).context("Invalid audio negotiation nonce")?;
            let policy = AppPolicy::parse(&policy, linux_capture::valid_id)?;
            if policy == AppPolicy::All {
                bail!("An application capture request must specify a filter");
            }
            Ok((Request::Filtered { device, policy }, Some(nonce)))
        }
        _ => bail!("Unrecognized audio capture request"),
    }
}

enum Event {
    Ready,
    Frame(Bytes),
}

pub(super) async fn serve(mut connection: Connection) -> ResultType<()> {
    let (request, mut nonce) = decode(connection.next_timeout(1000).await?)?;
    let (sender, mut receiver) = mpsc::channel(4);
    // Pulse's mainloop and streams stay on their creating thread. Dropping
    // the receiver stops the filtered worker, including when the socket peer
    // disappears before a new stream has begun producing audio.
    let producer = tokio::task::spawn_blocking(move || produce(request, sender));
    loop {
        let event = tokio::select! {
            _ = connection.next_raw() => return Ok(()),
            event = receiver.recv() => event,
        };
        match event {
            Some(Event::Ready) => {
                if let Some(nonce) = nonce.take() {
                    connection
                        .send(&Data::AudioCaptureReady {
                            version: VERSION,
                            nonce,
                        })
                        .await?;
                }
            }
            Some(Event::Frame(frame)) => connection.send_raw(frame).await?,
            None => return producer.await?,
        }
    }
}

fn produce(request: Request, sender: mpsc::Sender<Event>) -> ResultType<()> {
    match request {
        Request::Ordinary(description) => {
            let mut name = String::new();
            if !description.is_empty() {
                name = crate::platform::linux::get_pa_source_name(&description);
            }
            if name.is_empty() {
                name = crate::platform::linux::get_pa_monitor();
            }
            if name.is_empty() {
                bail!("Selected PulseAudio source is unavailable");
            }
            record_source(&name, sender)
        }
        Request::Filtered { device, policy } => {
            let explicit = !device.is_empty();
            match Mixer::open(device, policy)? {
                // A microphone deliberately selected by the host is not an app
                // mix. Use only its resolved Pulse source, never a fallback.
                CaptureSource::Microphone(name) if explicit => record_source(&name, sender),
                CaptureSource::Microphone(_) => bail!("Expected a system audio monitor"),
                CaptureSource::Applications(mut mixer) => {
                    if sender.blocking_send(Event::Ready).is_err() {
                        return Ok(());
                    }
                    let mut deadline = Instant::now();
                    let mut samples = [0.0; AUDIO_DATA_SIZE_U8 / 4];
                    while !sender.is_closed() {
                        mixer.read_frame(&mut samples)?;
                        let bytes = if samples.iter().all(|sample| *sample == 0.) {
                            Bytes::new()
                        } else {
                            let data: Vec<u8> =
                                samples.iter().flat_map(|s| s.to_le_bytes()).collect();
                            Bytes::from(data)
                        };
                        // A stalled consumer must not cause an unbounded queue
                        // or accumulate seconds of obsolete audio on recovery.
                        let _ = sender.try_send(Event::Frame(bytes));
                        deadline += PERIOD;
                        let now = Instant::now();
                        if deadline > now {
                            std::thread::sleep(deadline - now);
                        } else {
                            deadline = now;
                        }
                    }
                    Ok(())
                }
            }
        }
    }
}

fn record_source(name: &str, sender: mpsc::Sender<Event>) -> ResultType<()> {
    log::info!("Recording PulseAudio source {:?}", name);
    let spec = pulse::sample::Spec {
        format: pulse::sample::Format::F32le,
        channels: 2,
        rate: crate::platform::PA_SAMPLE_RATE,
    };
    let source = psimple::Simple::new(
        None,
        &crate::get_app_name(),
        pulse::stream::Direction::Record,
        Some(name),
        "record",
        &spec,
        None,
        None,
    )
    .map_err(|err| hbb_common::anyhow::anyhow!("Could not open PulseAudio source: {err}"))?;
    if sender.blocking_send(Event::Ready).is_err() {
        return Ok(());
    }
    let mut frame = [0u8; AUDIO_DATA_SIZE_U8];
    while !sender.is_closed() {
        source.read(&mut frame).map_err(|err| {
            hbb_common::anyhow::anyhow!("Could not read PulseAudio source: {err}")
        })?;
        let bytes = if frame.iter().all(|byte| *byte == 0) {
            Bytes::new()
        } else {
            Bytes::copy_from_slice(&frame)
        };
        // pa_simple_read can drain several buffered frames in one burst. Wait
        // for the IPC writer so ordinary desktop and microphone capture keep
        // the same frame sequence as the direct, unfiltered capture path.
        if sender.blocking_send(Event::Frame(bytes)).is_err() {
            break;
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn typed_acknowledgment_is_required() {
        assert!(!is_ready(None, "new"));
        assert!(!is_ready(
            Some(Data::RawMessage(vec![0; AUDIO_DATA_SIZE_U8])),
            "new"
        ));
        assert!(!is_ready(
            Some(Data::AudioCaptureReady {
                version: 2,
                nonce: "new".into()
            }),
            "new"
        ));
        assert!(!is_ready(
            Some(Data::AudioCaptureReady {
                version: VERSION,
                nonce: "stale".into()
            }),
            "new"
        ));
        assert!(is_ready(
            Some(Data::AudioCaptureReady {
                version: VERSION,
                nonce: "new".into()
            }),
            "new"
        ));
    }

    #[tokio::test]
    async fn a_legacy_helper_streaming_the_whole_sink_is_rejected() {
        let (a, b) = tokio::io::duplex(8192);
        let mut host = ConnectionTmpl::new(a);
        let mut old_helper = ConnectionTmpl::new(b);
        let send_whole_sink = async {
            // This is how the legacy helper handles a request it does not recognize.
            let _ = old_helper.next_raw().await.unwrap();
            old_helper
                .send_raw(Bytes::from(vec![0x55; AUDIO_DATA_SIZE_U8]))
                .await
                .unwrap();
        };
        let (result, ()) = tokio::join!(
            negotiate(&mut host, String::new(), r#"["chat"]"#.to_owned()),
            send_whole_sink
        );
        assert!(result.is_err());
    }

    #[test]
    fn ambiguous_requests_cannot_request_an_unfiltered_capture() {
        let make = |version, policy: &str| {
            Some(Data::AudioCaptureStart {
                version,
                nonce: uuid::Uuid::new_v4().to_string(),
                device: String::new(),
                policy: policy.into(),
            })
        };
        assert!(decode(None).is_err());
        assert!(decode(Some(Data::Config(("unknown".into(), Some("".into()))))).is_err());
        assert!(decode(make(VERSION, "[]")).is_err());
        assert!(decode(make(VERSION, "invalid")).is_err());
        assert!(decode(make(2, r#"["chat"]"#)).is_err());
        assert!(decode(make(VERSION, r#"{"v":2,"mode":"include","apps":[]}"#)).is_ok());
        assert!(decode(Some(Data::Config(("audio-input".into(), Some("".into()))))).is_ok());
    }
}
