//! Silero VAD: the probability that a block of 16 kHz audio is speech.
//!
//! Runs on tract, a pure-Rust ONNX runtime, so there is no onnxruntime library to ship. tract cannot
//! analyse the `If` nodes of the published model, which branch on the sample rate, so this uses a
//! copy with only the 16 kHz path (`model/silero_vad_16k.onnx`, made by `tools/make_16k_model.py`,
//! which checks that it gives the same results as the original on onnxruntime).

use tract_onnx::prelude::*;

const MODEL: &[u8] = include_bytes!("../model/silero_vad_16k.onnx");
/// The model expects the end of the previous block before each block.
const CONTEXT_SAMPLES: usize = 64;
pub const BLOCK_SIZE: usize = 512;

type Plan = std::sync::Arc<TypedRunnableModel>;

pub struct Vad {
    plan: Plan,
    state: Tensor,
    context: Vec<f32>,
}

impl Vad {
    pub fn new() -> TractResult<Self> {
        let plan = tract_onnx::onnx()
            .model_for_read(&mut std::io::Cursor::new(MODEL))?
            .with_input_fact(0, f32::fact([1, CONTEXT_SAMPLES + BLOCK_SIZE]).into())?
            .with_input_fact(1, f32::fact([2, 1, 128]).into())?
            .into_optimized()?
            .into_runnable()?;
        let mut vad = Vad { plan, state: Tensor::zero::<f32>(&[2, 1, 128])?, context: vec![0.0; CONTEXT_SAMPLES] };
        vad.reset();
        Ok(vad)
    }

    /// Forget earlier audio, as at the start of a new recording.
    pub fn reset(&mut self) {
        self.state = Tensor::zero::<f32>(&[2, 1, 128]).expect("a zero tensor");
        self.context = vec![0.0; CONTEXT_SAMPLES];
    }

    /// The probability that `block`, of exactly `BLOCK_SIZE` samples, is speech.
    pub fn probability(&mut self, block: &[f32]) -> TractResult<f32> {
        if block.len() != BLOCK_SIZE {
            return Err(tract_onnx::prelude::TractError::msg(format!("a block must have {BLOCK_SIZE} samples, not {}", block.len())));
        }
        let mut input = Vec::with_capacity(CONTEXT_SAMPLES + BLOCK_SIZE);
        input.extend_from_slice(&self.context);
        input.extend_from_slice(block);
        self.context.copy_from_slice(&input[input.len() - CONTEXT_SAMPLES..]);
        let audio = Tensor::from_shape(&[1, CONTEXT_SAMPLES + BLOCK_SIZE], &input)?;
        let state = std::mem::replace(&mut self.state, Tensor::zero::<f32>(&[0])?);
        let outputs = self.plan.run(tvec!(audio.into(), state.into()))?;
        let probability = outputs[0].to_plain_array_view::<f32>()?.iter().next().copied().unwrap_or(0.0);
        self.state = outputs[1].clone().into_tensor();
        Ok(probability)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A deterministic test signal, the same as `tools/reference_probabilities.py` makes: a voice-
    /// like buzz that comes and goes, with a little noise.
    fn signal() -> Vec<f32> {
        let mut state: u32 = 12345;
        (0..16000 * 3)
            .map(|n| {
                state = state.wrapping_mul(1_103_515_245).wrapping_add(12345);
                let noise = ((state >> 16) & 0x7fff) as f32 / 32768.0 - 0.5;
                let t = n as f32 / 16000.0;
                let on = if (t % 1.5) < 0.9 { 1.0 } else { 0.0 };
                let pitch = 140.0 + 30.0 * (2.0 * std::f32::consts::PI * 3.0 * t).sin();
                let mut voice = 0.0;
                for harmonic in 1..12 {
                    voice += (2.0 * std::f32::consts::PI * pitch * harmonic as f32 * t).sin() / harmonic as f32;
                }
                on * 0.3 * voice + 0.01 * noise
            })
            .collect()
    }

    #[test]
    fn silence_is_not_speech() {
        let mut vad = Vad::new().unwrap();
        for _ in 0..30 {
            assert!(vad.probability(&[0.0; BLOCK_SIZE]).unwrap() < 0.1);
        }
        assert!(vad.probability(&[0.0; 100]).is_err());
    }

    #[test]
    fn matches_onnxruntime_on_the_original_model() {
        let expected: Vec<f32> =
            include_str!("../model/reference_probabilities.txt").split_whitespace().map(|v| v.parse().unwrap()).collect();
        let mut vad = Vad::new().unwrap();
        let actual: Vec<f32> = signal().as_chunks::<BLOCK_SIZE>().0.iter().map(|b| vad.probability(b).unwrap()).collect();
        assert_eq!(actual.len(), expected.len());
        let worst = actual.iter().zip(&expected).map(|(a, b)| (a - b).abs()).fold(0.0f32, f32::max);
        assert!(worst < 1e-3, "largest difference {worst}");
        // The signal must actually exercise the model.
        assert!(expected.iter().any(|&p| p > 0.5) && expected.iter().any(|&p| p < 0.2));
    }
}
