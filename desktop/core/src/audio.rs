//! Turning whatever the sound card delivers into 16 kHz mono blocks of 512 samples, and mixing the
//! microphone with the computer's sound. Follows `ios/LiveTransCore/Sources/LiveTransCore/Audio.swift`
//! and the Python app's `livetrans/audio.py` (tag `python-final`).

use base64::Engine;

use crate::{BLOCK_SIZE, SAMPLE_RATE};

/// Cuts a stream of samples, arriving in whatever sizes the audio system chooses, into blocks of
/// `BLOCK_SIZE`.
#[derive(Debug, Default, Clone)]
pub struct BlockSplitter {
    pending: Vec<f32>,
}

impl BlockSplitter {
    pub fn add(&mut self, samples: &[f32]) -> Vec<Vec<f32>> {
        self.pending.extend_from_slice(samples);
        let whole = self.pending.len() / BLOCK_SIZE * BLOCK_SIZE;
        let blocks = self.pending[..whole].as_chunks::<BLOCK_SIZE>().0.iter().map(|b| b.to_vec()).collect();
        self.pending.drain(..whole);
        blocks
    }
}

/// Adds two streams together, such as the microphone and the computer's sound. They run at the
/// same rate but arrive at different moments, so each waits for the other, but not for long: a
/// source that has fallen silent, or never started, must not hold up the other one.
#[derive(Debug, Clone)]
pub struct BlockMixer {
    queues: [Vec<f32>; 2],
    max_wait_samples: usize,
}

impl Default for BlockMixer {
    fn default() -> Self {
        Self::new(0.25)
    }
}

impl BlockMixer {
    pub fn new(max_wait_seconds: f64) -> Self {
        BlockMixer { queues: [Vec::new(), Vec::new()], max_wait_samples: (max_wait_seconds * SAMPLE_RATE as f64) as usize }
    }

    /// `source` is 0 or 1. Returns the mixed blocks now complete.
    pub fn add(&mut self, samples: &[f32], source: usize) -> Vec<Vec<f32>> {
        self.queues[source].extend_from_slice(samples);
        let mut blocks = Vec::new();
        loop {
            let ready = [self.queues[0].len() >= BLOCK_SIZE, self.queues[1].len() >= BLOCK_SIZE];
            if ready[0] && ready[1] {
                blocks.push(mix(&self.queues[0][..BLOCK_SIZE], &self.queues[1][..BLOCK_SIZE]));
                self.queues[0].drain(..BLOCK_SIZE);
                self.queues[1].drain(..BLOCK_SIZE);
            } else if let Some(late) = (0..2).find(|&i| !ready[i] && self.queues[1 - i].len() > self.max_wait_samples) {
                // The other source is too far behind: what it has so far goes in, the rest is silence.
                let early = 1 - late;
                let partial = std::mem::take(&mut self.queues[late]);
                blocks.push(mix(&self.queues[early][..BLOCK_SIZE], &partial));
                self.queues[early].drain(..BLOCK_SIZE);
            } else {
                return blocks;
            }
        }
    }
}

fn mix(a: &[f32], b: &[f32]) -> Vec<f32> {
    (0..BLOCK_SIZE).map(|i| (a.get(i).copied().unwrap_or(0.0) + b.get(i).copied().unwrap_or(0.0)).clamp(-1.0, 1.0)).collect()
}

/// The average of the channels of interleaved audio.
pub fn downmix(interleaved: &[f32], channels: usize) -> Vec<f32> {
    if channels <= 1 {
        return interleaved.to_vec();
    }
    interleaved.chunks_exact(channels).map(|frame| frame.iter().sum::<f32>() / channels as f32).collect()
}

/// Converts a stream from any sample rate to 16 kHz with a windowed-sinc filter, so that sound
/// above 8 kHz does not fold back into the speech band.
#[derive(Debug, Clone)]
pub struct Resampler {
    step: f64,   // input samples per output sample
    cutoff: f64, // in cycles per input sample, times two
    half_width: usize,
    history: Vec<f32>,
    position: f64, // of the next output sample, in `history`
}

impl Resampler {
    const ZERO_CROSSINGS: f64 = 16.0;

    pub fn new(input_rate: u32) -> Self {
        Self::with_rates(input_rate, SAMPLE_RATE as u32)
    }

    pub fn with_rates(input_rate: u32, output_rate: u32) -> Self {
        let step = input_rate as f64 / output_rate as f64;
        // Slightly under the output's Nyquist frequency, so the filter has room to fall.
        let cutoff = if step > 1.0 { 0.92 / step } else { 0.97 };
        let half_width = (Self::ZERO_CROSSINGS / cutoff).ceil() as usize;
        Resampler { step, cutoff, half_width, history: vec![0.0; half_width], position: half_width as f64 }
    }

    pub fn is_passthrough(&self) -> bool {
        self.step == 1.0
    }

    pub fn process(&mut self, input: &[f32]) -> Vec<f32> {
        if self.is_passthrough() {
            return input.to_vec();
        }
        self.history.extend_from_slice(input);
        let width = self.half_width as f64;
        let mut output = Vec::with_capacity((input.len() as f64 / self.step) as usize + 2);
        while self.position + width < self.history.len() as f64 {
            let center = self.position.floor() as isize;
            let mut total = 0.0f64;
            for k in (center - self.half_width as isize + 1)..=(center + self.half_width as isize) {
                let x = self.position - k as f64;
                total += self.history[k as usize] as f64 * self.kernel(x);
            }
            output.push(total as f32);
            self.position += self.step;
        }
        // Keep only what the next output samples still need.
        let keep_from = (self.position.floor() as usize).saturating_sub(self.half_width);
        if keep_from > 0 {
            self.history.drain(..keep_from);
            self.position -= keep_from as f64;
        }
        output
    }

    fn kernel(&self, x: f64) -> f64 {
        let width = self.half_width as f64;
        if x.abs() >= width {
            return 0.0;
        }
        let argument = std::f64::consts::PI * self.cutoff * x;
        let sinc = if argument.abs() < 1e-9 { 1.0 } else { argument.sin() / argument };
        // Blackman window
        let w = 0.42 + 0.5 * (std::f64::consts::PI * x / width).cos() + 0.08 * (2.0 * std::f64::consts::PI * x / width).cos();
        self.cutoff * sinc * w
    }
}

/// A 16 kHz mono clip as a WAV file, base64-encoded, as llama-server expects audio input.
pub fn wav_base64(samples: &[f32]) -> String {
    let data_len = samples.len() * 2;
    let mut wav = Vec::with_capacity(44 + data_len);
    wav.extend_from_slice(b"RIFF");
    wav.extend_from_slice(&((36 + data_len) as u32).to_le_bytes());
    wav.extend_from_slice(b"WAVEfmt ");
    wav.extend_from_slice(&16u32.to_le_bytes());
    wav.extend_from_slice(&1u16.to_le_bytes()); // PCM
    wav.extend_from_slice(&1u16.to_le_bytes()); // mono
    wav.extend_from_slice(&(SAMPLE_RATE as u32).to_le_bytes());
    wav.extend_from_slice(&(SAMPLE_RATE as u32 * 2).to_le_bytes());
    wav.extend_from_slice(&2u16.to_le_bytes());
    wav.extend_from_slice(&16u16.to_le_bytes());
    wav.extend_from_slice(b"data");
    wav.extend_from_slice(&(data_len as u32).to_le_bytes());
    for sample in samples {
        wav.extend_from_slice(&((sample.clamp(-1.0, 1.0) * 32767.0) as i16).to_le_bytes());
    }
    base64::engine::general_purpose::STANDARD.encode(wav)
}

/// Reads 16-bit PCM WAV data of any rate and channel count as 16 kHz mono. For testing with files.
pub fn read_wav(bytes: &[u8]) -> Option<Vec<f32>> {
    if bytes.len() < 12 || &bytes[..4] != b"RIFF" || &bytes[8..12] != b"WAVE" {
        return None;
    }
    let (mut channels, mut rate, mut bits) = (0usize, 0u32, 0u16);
    let mut offset = 12;
    while offset + 8 <= bytes.len() {
        let id = &bytes[offset..offset + 4];
        let size = u32::from_le_bytes(bytes[offset + 4..offset + 8].try_into().ok()?) as usize;
        let body = bytes.get(offset + 8..(offset + 8 + size).min(bytes.len()))?;
        if id == b"fmt " && body.len() >= 16 {
            channels = u16::from_le_bytes([body[2], body[3]]) as usize;
            rate = u32::from_le_bytes(body[4..8].try_into().ok()?);
            bits = u16::from_le_bytes([body[14], body[15]]);
        } else if id == b"data" {
            if bits != 16 || channels == 0 {
                return None;
            }
            let interleaved: Vec<f32> = body.as_chunks::<2>().0.iter().map(|&b| i16::from_le_bytes(b) as f32 / 32768.0).collect();
            return Some(Resampler::new(rate).process(&downmix(&interleaved, channels)));
        }
        offset += 8 + size + (size & 1);
    }
    None
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn splitter_cuts_any_sizes_into_blocks() {
        let mut splitter = BlockSplitter::default();
        assert!(splitter.add(&[0.1; 300]).is_empty());
        let blocks = splitter.add(&[0.2; 800]);
        assert_eq!(blocks.len(), 2);
        assert_eq!(blocks[0][299], 0.1);
        assert_eq!(blocks[0][300], 0.2);
        assert_eq!(splitter.add(&[0.0; 435]).len(), 0);
        assert_eq!(splitter.add(&[0.0; 1]).len(), 1);
    }

    #[test]
    fn mixer_adds_sources_and_clips() {
        let mut mixer = BlockMixer::default();
        assert!(mixer.add(&[0.3; BLOCK_SIZE], 0).is_empty());
        let blocks = mixer.add(&[0.8; BLOCK_SIZE], 1);
        assert_eq!(blocks.len(), 1);
        assert_eq!(blocks[0][0], 1.0);
        assert!(mixer.add(&[-0.1; BLOCK_SIZE], 0).is_empty());
        assert!((mixer.add(&[0.2; BLOCK_SIZE], 1)[0][5] - 0.1).abs() < 1e-6);
    }

    #[test]
    fn a_silent_source_does_not_hold_up_the_other() {
        let mut mixer = BlockMixer::default();
        let mut blocks = Vec::new();
        for _ in 0..20 {
            blocks.extend(mixer.add(&[0.5; BLOCK_SIZE], 0));
        }
        // 0.25 s is about 8 blocks; after that each new block goes straight through.
        assert!(blocks.len() >= 11, "{}", blocks.len());
        assert!(blocks.iter().all(|b| b.iter().all(|&s| s == 0.5)));
        // A late source joins with what it has.
        let joined = mixer.add(&[0.25; 100], 1);
        assert!(joined.is_empty() || joined[0][0] == 0.75);
    }

    #[test]
    fn downmix_averages_channels() {
        assert_eq!(downmix(&[1.0, 0.0, 0.5, 0.5], 2), vec![0.5, 0.5]);
        assert_eq!(downmix(&[0.1, 0.2], 1), vec![0.1, 0.2]);
    }

    fn tone(rate: u32, frequency: f64, seconds: f64) -> Vec<f32> {
        (0..(rate as f64 * seconds) as usize)
            .map(|n| (2.0 * std::f64::consts::PI * frequency * n as f64 / rate as f64).sin() as f32)
            .collect()
    }

    fn rms(samples: &[f32]) -> f32 {
        (samples.iter().map(|s| s * s).sum::<f32>() / samples.len() as f32).sqrt()
    }

    #[test]
    fn resampling_keeps_speech_and_removes_what_cannot_be_represented() {
        for rate in [48_000, 44_100, 96_000, 22_050] {
            let mut resampler = Resampler::new(rate);
            let input = tone(rate, 1000.0, 1.0);
            // In uneven pieces, as a sound card would deliver it.
            let mut output = Vec::new();
            for piece in input.chunks(441) {
                output.extend(resampler.process(piece));
            }
            let expected = SAMPLE_RATE as f64 * input.len() as f64 / rate as f64;
            assert!((output.len() as f64 - expected).abs() < 200.0, "{rate}: {}", output.len());
            let steady = &output[1000..output.len() - 1000];
            assert!((rms(steady) - std::f32::consts::FRAC_1_SQRT_2).abs() < 0.02, "{rate}: {}", rms(steady));
            // Compare with the ideal tone at 16 kHz, allowing for the filter's delay.
            let ideal = tone(SAMPLE_RATE as u32, 1000.0, 1.0);
            let best = (0..64)
                .map(|lag| {
                    let difference: Vec<f32> = steady.iter().zip(&ideal[1000 - lag..]).map(|(a, b)| a - b).collect();
                    rms(&difference)
                })
                .fold(f32::MAX, f32::min);
            assert!(best < 0.05, "{rate}: {best}");
        }
        let mut resampler = Resampler::new(48_000);
        let high = resampler.process(&tone(48_000, 12_000.0, 1.0));
        assert!(rms(&high[1000..high.len() - 1000]) < 0.01);
    }

    #[test]
    fn wav_round_trip() {
        let encoded = wav_base64(&[2.0, -2.0, 0.0, 0.5]);
        let bytes = base64::engine::general_purpose::STANDARD.decode(encoded).unwrap();
        assert_eq!(bytes.len(), 44 + 8);
        let samples = read_wav(&bytes).unwrap();
        assert_eq!(samples.len(), 4);
        assert!((samples[0] - 1.0).abs() < 1e-3 && (samples[1] + 1.0).abs() < 1e-3 && (samples[3] - 0.5).abs() < 1e-3);
        assert!(read_wav(b"not a wav").is_none());
    }
}
