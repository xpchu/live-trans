//! The microphone and the computer's own sound, as 16 kHz mono.
//!
//! On Windows the computer's sound comes from WASAPI loopback: cpal records an output device when
//! asked for an input stream on it. On Linux it comes from a PulseAudio/PipeWire "monitor" source,
//! when the system lists one as an input.
//!
//! cpal streams cannot always move between threads, so one thread opens them, keeps them, and
//! drops them when told to stop.

use std::sync::{mpsc, Arc, Mutex};
use std::thread::JoinHandle;
use std::time::{Duration, Instant};

use cpal::traits::{DeviceTrait, HostTrait, StreamTrait};
use cpal::{FromSample, SizedSample};
use livetrans_core::audio::{downmix, Resampler};
use livetrans_core::i18n::{tr, trf};

/// Which input some samples came from: 0 the microphone, 1 the computer's sound.
pub type Samples = (usize, Vec<f32>);

pub const MICROPHONE: usize = 0;
pub const COMPUTER: usize = 1;

const RATE: f64 = 16_000.0;
/// WASAPI loopback delivers nothing at all while nothing plays, so the last sentence before a
/// pause would never end: no silence reaches voice detection. After this long without sound,
/// the time that passed is sent as silence.
const QUIET_AFTER: Duration = Duration::from_millis(150);

/// Names of the microphones, for the settings.
pub fn input_devices() -> Vec<String> {
    let host = cpal::default_host();
    let mut names: Vec<String> = match host.input_devices() {
        Ok(devices) => devices.map(|d| d.to_string()).filter(|name| !is_monitor(name)).collect(),
        Err(_) => Vec::new(),
    };
    names.dedup();
    names
}

fn is_monitor(name: &str) -> bool {
    name.to_lowercase().contains("monitor")
}

/// Runs until dropped.
pub struct Capture {
    stop: Option<mpsc::Sender<()>>,
    thread: Option<JoinHandle<()>>,
}

impl Drop for Capture {
    fn drop(&mut self) {
        self.stop.take();
        if let Some(thread) = self.thread.take() {
            let _ = thread.join();
        }
    }
}

/// Starts the chosen inputs. Their samples go to `output` until the `Capture` is dropped.
pub fn start(microphone: Option<Option<String>>, computer: bool, output: mpsc::Sender<Samples>) -> Result<Capture, String> {
    let (stop, stopped) = mpsc::channel::<()>();
    let (ready, started) = mpsc::channel::<Result<(), String>>();
    let thread = std::thread::Builder::new()
        .name("audio".into())
        .spawn(move || {
            let mut streams = Vec::new();
            let heard = Arc::new(Mutex::new(Instant::now()));
            let mut open = || -> Result<(), String> {
                if let Some(device) = &microphone {
                    streams.push(open_microphone(device.as_deref(), output.clone())?);
                }
                if computer {
                    streams.push(open_computer_sound(output.clone(), heard.clone())?);
                }
                Ok(())
            };
            let result = open();
            let failed = result.is_err();
            let _ = ready.send(result);
            if failed {
                return;
            }
            // Until told to stop, or the Capture is gone, filling the computer's silences.
            while let Err(mpsc::RecvTimeoutError::Timeout) = stopped.recv_timeout(Duration::from_millis(100)) {
                if !computer {
                    continue;
                }
                let mut last = heard.lock().unwrap_or_else(|e| e.into_inner());
                let quiet = last.elapsed();
                if quiet >= QUIET_AFTER {
                    let _ = output.send((COMPUTER, vec![0.0; (quiet.as_secs_f64() * RATE) as usize]));
                    *last = Instant::now();
                }
            }
            drop(output);
            drop(streams);
        })
        .map_err(|e| e.to_string())?;
    match started.recv() {
        Ok(Ok(())) => Ok(Capture { stop: Some(stop), thread: Some(thread) }),
        Ok(Err(error)) => {
            let _ = thread.join();
            Err(error)
        }
        Err(_) => Err(tr("无法打开声音输入").to_string()),
    }
}

fn open_microphone(name: Option<&str>, output: mpsc::Sender<Samples>) -> Result<cpal::Stream, String> {
    let host = cpal::default_host();
    let device = match name {
        None => host.default_input_device(),
        Some(name) => host.input_devices().ok().and_then(|mut devices| devices.find(|d| d.to_string() == name)),
    };
    let describe = || name.map(str::to_string).unwrap_or_else(|| tr("系统默认").to_string());
    let device =
        device.ok_or_else(|| trf("无法打开麦克风 {device}：{error}", &[("device", &describe()), ("error", tr("找不到这个设备"))]))?;
    let config = device
        .default_input_config()
        .map_err(|e| trf("无法打开麦克风 {device}：{error}", &[("device", &describe()), ("error", &e.to_string())]))?;
    open_stream(&device, config, MICROPHONE, output, None)
        .map_err(|e| trf("无法打开麦克风 {device}：{error}", &[("device", &describe()), ("error", &e)]))
}

#[cfg(windows)]
fn open_computer_sound(output: mpsc::Sender<Samples>, heard: Arc<Mutex<Instant>>) -> Result<cpal::Stream, String> {
    // An input stream on an output device records what it plays (WASAPI loopback).
    let host = cpal::default_host();
    let device = host.default_output_device().ok_or_else(|| trf("无法采集电脑声音：{error}", &[("error", tr("没有声音输出设备"))]))?;
    let config = device.default_output_config().map_err(|e| trf("无法采集电脑声音：{error}", &[("error", &e.to_string())]))?;
    open_stream(&device, config, COMPUTER, output, Some(heard)).map_err(|e| trf("无法采集电脑声音：{error}", &[("error", &e)]))
}

#[cfg(not(windows))]
fn open_computer_sound(output: mpsc::Sender<Samples>, heard: Arc<Mutex<Instant>>) -> Result<cpal::Stream, String> {
    // PulseAudio and PipeWire offer what each output plays as a "monitor" input.
    let host = cpal::default_host();
    let device = host
        .input_devices()
        .ok()
        .and_then(|mut devices| devices.find(|d| is_monitor(&d.to_string())))
        .ok_or_else(|| trf("无法采集电脑声音：{error}", &[("error", tr("这个系统没有提供可以录制的声音输出"))]))?;
    let config = device.default_input_config().map_err(|e| trf("无法采集电脑声音：{error}", &[("error", &e.to_string())]))?;
    open_stream(&device, config, COMPUTER, output, Some(heard)).map_err(|e| trf("无法采集电脑声音：{error}", &[("error", &e)]))
}

fn open_stream(
    device: &cpal::Device,
    config: cpal::SupportedStreamConfig,
    source: usize,
    output: mpsc::Sender<Samples>,
    heard: Option<Arc<Mutex<Instant>>>,
) -> Result<cpal::Stream, String> {
    use cpal::SampleFormat as F;
    let format = config.sample_format();
    let config = config.config();
    let stream = match format {
        F::F32 => build::<f32>(device, &config, source, output, heard),
        F::F64 => build::<f64>(device, &config, source, output, heard),
        F::I16 => build::<i16>(device, &config, source, output, heard),
        F::I32 => build::<i32>(device, &config, source, output, heard),
        F::I8 => build::<i8>(device, &config, source, output, heard),
        F::U8 => build::<u8>(device, &config, source, output, heard),
        F::U16 => build::<u16>(device, &config, source, output, heard),
        F::U32 => build::<u32>(device, &config, source, output, heard),
        other => Err(format!("unsupported sample format {other:?}")),
    }?;
    stream.play().map_err(|e| e.to_string())?;
    Ok(stream)
}

fn build<T>(
    device: &cpal::Device,
    config: &cpal::StreamConfig,
    source: usize,
    output: mpsc::Sender<Samples>,
    heard: Option<Arc<Mutex<Instant>>>,
) -> Result<cpal::Stream, String>
where
    T: SizedSample + Send + 'static,
    f32: FromSample<T>,
{
    let channels = config.channels as usize;
    let mut resampler = Resampler::new(config.sample_rate);
    let mut floats = Vec::new();
    device
        .build_input_stream::<T, _, _>(
            *config,
            move |data: &[T], _| {
                floats.clear();
                floats.extend(data.iter().map(|&s| <f32 as FromSample<T>>::from_sample_(s)));
                let mono = downmix(&floats, channels);
                let samples = resampler.process(&mono);
                if !samples.is_empty() {
                    // Under the same lock as the silence, so that the two never overlap.
                    let last = heard.as_ref().map(|h| h.lock().unwrap_or_else(|e| e.into_inner()));
                    let _ = output.send((source, samples));
                    if let Some(mut last) = last {
                        *last = Instant::now();
                    }
                }
            },
            |error| eprintln!("audio input error: {error}"),
            None,
        )
        .map_err(|e| e.to_string())
}
