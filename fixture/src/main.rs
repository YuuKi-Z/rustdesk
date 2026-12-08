extern crate self as hbb_common;
pub use anyhow;
pub type ResultType<T> = anyhow::Result<T>;
#[macro_export]
macro_rules! throttled_log {
    ($interval:expr, $level:ident, $($arg:tt)+) => { eprintln!($($arg)+) };
}
mod app_policy;
mod linux_capture;
use std::{io::{self, Write}, thread, time::{Duration, Instant}};
fn main() -> ResultType<()> {
    let raw = std::env::args().nth(1).unwrap();
    if raw == "--list" {
        println!("{}", serde_json::to_string(&linux_capture::list_applications()?)?);
        return Ok(());
    }
    let policy = app_policy::AppPolicy::parse(&raw, linux_capture::valid_id)?;
    let linux_capture::CaptureSource::Applications(mut mix) = linux_capture::Mixer::open(String::new(), policy)? else { anyhow::bail!("wrong source"); };
    let mut deadline=Instant::now();
    let mut buf=[0f32;960];
    let mut bytes=[0u8;3840];
    let mut out=io::stdout().lock();
    loop {
        mix.read_frame(&mut buf)?;
        for (b,s) in bytes.chunks_exact_mut(4).zip(buf) { b.copy_from_slice(&s.to_le_bytes()); }
        out.write_all(&bytes)?;
        deadline+=Duration::from_millis(10);
        deadline=deadline.max(Instant::now());
        thread::sleep(deadline.saturating_duration_since(Instant::now()));
    }
}
