use super::audio_capture_error::CaptureErrorHandler;
use super::audio_capture_queue::CapturePcmSender;
use hbb_common::{anyhow::bail, config::Config, ResultType};
use std::{
    ffi::c_void,
    sync::{
        atomic::{AtomicBool, Ordering},
        Arc,
    },
    thread::{self, JoinHandle},
};

extern "C" {
    fn rd_filtered_audio_run(
        names: *const u16,
        context: *mut c_void,
        stopping: extern "C" fn(*mut c_void) -> i32,
        samples: extern "C" fn(*mut c_void, *const f32, u32),
    ) -> i32;
}

pub(super) fn configured_names() -> ResultType<Option<Vec<u16>>> {
    let setting = Config::get_option(base::config::keys::OPTION_AUDIO_EXCLUDED_APPS);
    if setting.is_empty() {
        return Ok(None);
    }
    let names: Vec<String> = serde_json::from_str(&setting)?;
    if names.is_empty() {
        return Ok(None);
    }
    // Never turn malformed nonempty exclusions into an unfiltered stream.
    for name in &names {
        if name.len() <= 4
            || !name.to_ascii_lowercase().ends_with(".exe")
            || name.contains(['/', '\\', ':'])
            || name.chars().any(char::is_control)
        {
            bail!("Invalid executable name in audio-excluded-apps");
        }
    }
    Ok(Some(names.join("\n").encode_utf16().chain([0]).collect()))
}

struct CallbackContext {
    stop: Arc<AtomicBool>,
    sender: CapturePcmSender,
}

extern "C" fn stopping(context: *mut c_void) -> i32 {
    // The native runner only calls back synchronously on the owning Rust thread.
    let context = unsafe { &*context.cast::<CallbackContext>() };
    context.stop.load(Ordering::Acquire) as i32
}

extern "C" fn samples(context: *mut c_void, data: *const f32, count: u32) {
    if count != 960 || data.is_null() {
        return;
    }
    unsafe {
        let context = &mut *context.cast::<CallbackContext>();
        if !context.stop.load(Ordering::Acquire) {
            context
                .sender
                .submit(std::slice::from_raw_parts(data, count as usize));
        }
    }
}

pub(super) struct Stream {
    stop: Arc<AtomicBool>,
    worker: Option<JoinHandle<()>>,
}

impl Stream {
    pub(super) fn start(
        names: Vec<u16>,
        sender: CapturePcmSender,
        errors: CaptureErrorHandler,
    ) -> ResultType<Self> {
        let stop = Arc::new(AtomicBool::new(false));
        let cancel = stop.clone();
        let worker = thread::Builder::new()
            .name("filtered-system-audio".into())
            .spawn(move || {
                let mut context = CallbackContext {
                    stop: cancel.clone(),
                    sender,
                };
                let result = unsafe {
                    rd_filtered_audio_run(
                        names.as_ptr(),
                        (&mut context as *mut CallbackContext).cast(),
                        stopping,
                        samples,
                    )
                };
                if result < 0 && !cancel.load(Ordering::Acquire) {
                    // Device removal or an audio-service restart can heal. Keep the
                    // filter closed while waiting, with a bounded retry frequency.
                    for _ in 0..20 {
                        if cancel.load(Ordering::Acquire) {
                            return;
                        }
                        thread::sleep(std::time::Duration::from_millis(50));
                    }
                    errors.process_frame(|| {
                        bail!("Application audio capture failed: {result:#010x}")
                    });
                }
            })?;
        Ok(Self {
            stop,
            worker: Some(worker),
        })
    }
}

impl Drop for Stream {
    fn drop(&mut self) {
        self.stop.store(true, Ordering::Release);
        if let Some(worker) = self.worker.take() {
            let _ = worker.join();
        }
    }
}
