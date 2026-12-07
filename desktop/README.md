# LiveTrans desktop (Rust)

The Windows app (Linux works too, as a bonus), written in Rust to replace the Python/PyInstaller
build. Live speech → subtitles → translation, with sessions like the iPhone app and a floating
subtitle window.

## Layout

```
desktop/
  core/   livetrans-core: everything that does not touch the operating system, with its tests
          recognition.rs  voice events, the streaming window over Qwen3-ASR (quiet_cut), sentences
          audio.rs        block splitting, mixing two sources, resampling to 16 kHz, WAV
          translation/    the prompt, Claude, OpenAI-compatible and local services, the translator
          sessions.rs     sessions on disk, the same JSON as the iPhone app
          settings.rs     settings.json
          models.rs       which models can be downloaded from Hugging Face (edit to add one)
          download.rs     resumable downloads with progress
          llama.rs        llama-server command lines and the transcription request
          layout.rs       short subtitle rows sharing a line
          i18n.rs         Chinese UI strings with English translations
  vad/    livetrans-vad: Silero VAD on tract (pure Rust), the model built in
  app/    livetrans: the Tauri app
          src/engine.rs   listening, sessions, translation (follows ios/LiveTrans/AppModel.swift)
          src/audio_input.rs  microphone and computer sound (WASAPI loopback) through cpal
          src/servers.rs  the llama-server processes
          src/keys.rs     API keys in Credential Manager (Windows) or the Secret Service (Linux)
          ui/             plain HTML, CSS and JavaScript: the main window and the floating subtitles
          examples/transcribe_file.rs  recognizes a WAV file end to end
          examples/translate_local.rs  translates sentences with a local model, as the app does
```

The Swift core (`ios/LiveTransCore`) remains the reference for behaviour; the first, Python app it
was also ported from is `livetrans/` at the tag `python-final`. The translation prompt must stay identical to the Swift one; a test compares them.

## How it works

* **Audio**: cpal. The microphone, and on Windows the computer's sound by opening an input stream
  on the default output device (WASAPI loopback). On Linux the computer's sound comes from a
  PulseAudio/PipeWire "monitor" source if one is listed. Everything is resampled to 16 kHz mono
  and cut into 512-sample blocks; with both sources the blocks are mixed.
* **Voice detection**: Silero VAD (threshold 0.5, end 0.35, 500 ms of silence ends speech, about
  0.3 s of preroll) on [tract](https://github.com/sonos/tract), so no onnxruntime library is
  shipped. tract cannot analyse the `If` nodes in the published model, so `vad/model/` holds a
  copy with only the 16 kHz branch, made by `vad/tools/make_16k_model.py`. A test checks tract's
  results against onnxruntime's on the original model (`vad/tools/reference_probabilities.py`).
* **Recognition**: Qwen3-ASR (0.6B or 1.7B, GGUF Q8_0 from `ggml-org/Qwen3-ASR-*-GGUF`) in
  llama.cpp's `llama-server`, run as a separate process with `--mmproj`. Streaming works as in the
  Python app: the growing utterance is sent again every second, text is stable once two results
  agree, and a window longer than 30 s is cut at a quiet pause.
* **Translation**: Claude (Messages API over HTTP), any OpenAI-compatible service, or a **local
  model** in a second llama-server (Qwen3.5 2B or 4B Q4_K_M from `unsloth/Qwen3.5-*-GGUF`, or any
  GGUF file or URL). The local model is asked not to think (`enable_thinking: false`).
* **Downloads**: models come from Hugging Face, or hf-mirror.com (on by default when the system
  is set to mainland China). Downloads resume after an interruption.
* **Files**: settings and sessions in `%APPDATA%\LiveTrans`, models and logs in
  `%LOCALAPPDATA%\LiveTrans` (`~/.config/LiveTrans` and `~/.local/share/LiveTrans` on Linux).

## The windows

The windows copy the native Mac app (`ios/LiveTransMac`): its layout, wording, colours (macOS's
greys with a blue accent, light or dark as the system is) and behaviour, inside Windows' own
window frame, with Mica behind the sidebar on Windows 11.

* **Main window** (`ui/index.html`, `main.js`): the sessions on the left (right-click: rename,
  copy all subtitles, delete), the subtitles of the one chosen, the translation switch and Start
  Listening under them, and the floating subtitles, Copy All and Settings in the toolbar. The
  Mac's Subtitles menu shortcuts work with Ctrl: Ctrl+L start/stop, Ctrl+Shift+T translation,
  Ctrl+Shift+F floating subtitles, Ctrl+Shift+C copy all, Ctrl+N new session, Ctrl+, settings.
  Closing it while the floating subtitles are shown leaves them running, as on the Mac.
* **Settings** (`settings.html`, `settings.js`): a window of its own with the Mac's tabs, General,
  Sound, Recognition, Translation and Floating Subtitles, each a grouped form with footnotes.
* **Floating subtitles** (`overlay.html`, `overlay.js`): the Mac's rounded translucent panel, moved
  by dragging and resized from any edge; it never takes the focus from the video being watched,
  except while its right-click menu (the Mac's menu, as a Windows menu) is open.

![Main window](docs/screenshots/after-main.png)
![Main window, dark](docs/screenshots/dark-main.png)
![Settings](docs/screenshots/light-settings-general.png)
![Settings, dark](docs/screenshots/dark-settings-general.png)
![Floating subtitles menu](docs/screenshots/after-floating-menu.png)

Problems in the pages (a failed command, a script error) are shown in the window and written to
`ui.log` in the logs folder. A debug build opens WebView2's DevTools port when
`LIVETRANS_DEVTOOLS_PORT` is set, so that tests can drive the pages, and `LIVETRANS_THEME=light|dark`
shows it in either theme whatever the system uses.

Why llama-server as a separate process rather than a Rust binding: Qwen3-ASR's audio input goes
through llama.cpp's multimodal library (mtmd), which the Rust bindings cover only partly and which
changes often. llama.cpp's own release builds (Vulkan for Windows) run on almost any graphics
card, fall back to the processor, can be updated without rebuilding the app, and cannot crash it.
On Windows the servers are put in a job object, so they end with the app however it ends.

## Building

Rust (stable) is all that is needed for the core and its tests:

```
cd desktop
cargo test --workspace
cargo clippy --workspace --all-targets
```

On Linux, Tauri needs the WebKitGTK development packages (see the Tauri prerequisites), and audio
needs `libasound2-dev`.

The Windows build bundles llama-server. Put `llama-server.exe` and the DLLs next to it from
llama.cpp's `llama-<tag>-bin-win-vulkan-x64.zip` release into `build/llama-desktop/` at the top of
the repository (of the `*-impl.dll` files only `llama-server-impl.dll` is needed) (`tauri.windows.conf.json` picks them up from there), then build the installer:

```
cd desktop/app
npx @tauri-apps/cli@2 build
```

The installer is `desktop/target/release/bundle/nsis/LiveTrans_<version>_x64-setup.exe`. The GitHub
Actions job `desktop-windows` does all of this, and also recognizes a synthesized WAV file with the
0.6B model:

```
cargo run --release --example transcribe_file -- <llama-server> <model.gguf> <mmproj.gguf> <speech.wav> [English]
```

A local translation model can be checked the same way, each sentence going along as history for
the next:

```
cargo run --release --example translate_local -- <llama-server> <model.gguf> "Simplified Chinese" "Good morning." "..."
```

For development elsewhere, `LIVETRANS_LLAMA_SERVER` can point at any llama-server, and
`LIVETRANS_KEY_STORE=memory` keeps API keys in memory only. A macOS build is for development only:
it never stores keys (the Mac has its own native app).
