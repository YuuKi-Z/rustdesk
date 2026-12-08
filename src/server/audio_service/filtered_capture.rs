use super::app_policy::AppPolicy;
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
    fn rd_filtered_audio_run_mode(
        mode: u32,
        names: *const u16,
        context: *mut c_void,
        stopping: extern "C" fn(*mut c_void) -> i32,
        samples: extern "C" fn(*mut c_void, *const f32, u32),
    ) -> i32;
}

pub(super) struct Filter {
    mode: u32,
    names: Vec<u16>,
}

fn valid_executable(name: &str) -> bool {
    name.len() > 4
        && name.to_ascii_lowercase().ends_with(".exe")
        && !name.contains(['<', '>', ':', '"', '/', '\\', '|', '?', '*'])
        && name.encode_utf16().count() <= 255
        && !name.chars().any(char::is_control)
}

pub(super) fn configured_filter() -> Option<Filter> {
    let setting = Config::get_option(base::config::keys::OPTION_AUDIO_EXCLUDED_APPS);
    let (mode, names) = match AppPolicy::parse(&setting, valid_executable) {
        Ok(AppPolicy::All) => return None,
        Ok(AppPolicy::Exclude(names)) => (0, names),
        Ok(AppPolicy::Include(names)) => (1, names),
        Err(err) => {
            hbb_common::log::warn!("Invalid application audio policy, muting system sound: {err}");
            (1, Vec::new())
        }
    };
    Some(Filter {
        mode,
        names: names.join("\n").encode_utf16().chain([0]).collect(),
    })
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
        filter: Filter,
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
                    rd_filtered_audio_run_mode(
                        filter.mode,
                        filter.names.as_ptr(),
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

#[cfg(test)]
mod tests {
    use super::valid_executable;

    #[test]
    fn windows_application_identifiers_are_executable_basenames() {
        assert!(valid_executable("Oopz.EXE"));
        assert!(valid_executable("游戏 2.exe"));
        for name in ["", ".exe", "oopz", "x/y.exe", "C:\\x.exe", "x?.exe", "x\ny.exe"] {
            assert!(!valid_executable(name), "{name:?}");
        }
    }
}
