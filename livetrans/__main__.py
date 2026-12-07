"""Live subtitles: audio -> Qwen3-ASR -> translation -> overlay and terminal."""
import argparse
import os
import platform
import queue
import subprocess
import sys
import threading
import time
import traceback

import numpy as np
import sounddevice as sd

from .audio import BLOCK_SIZE, SAMPLE_RATE, AudioError, Microphone, Mixer, can_choose_apps, make_system_audio
from .i18n import set_language, tr
from .key_store import load_api_keys
from .settings import ASR_MODELS, EFFORT_LEVELS, SETTINGS_DIR, THINKING_OFF, load_settings

SILENCE_WARNING_SECONDS = 5
SHUTDOWN_TIMEOUT_SECONDS = 5
ERROR_NOTICE_SECONDS = 6
MAX_HISTORY = 500
LOG_NAME = "live-trans.log"


class State:
    """Shared between the worker threads and the display."""

    def __init__(self):
        self.lock = threading.Lock()
        self.entries = []  # finished segments: {"source": ..., "translation": ...}
        self.live_source = ""
        self.live_translation = ""
        self.notice = ""  # status message shown when there is nothing else to say
        self.notice_expires = None
        self.version = 0
        self.done = threading.Event()  # asks everything to stop
        self.stopped = threading.Event()  # the worker has finished stopping
        self.error = None
        # What the menu needs to know. `current` holds the settings actually in effect.
        self.current = {}
        self.can_choose_input = False
        self.can_translate = False
        self.can_choose_asr = False
        self.can_choose_engine = False  # the Neural Engine is there as well as the GPU
        self.can_choose_apps = False  # the computer's sound can be limited to some apps
        self.commands = queue.SimpleQueue()  # (name, value) for the worker to carry out
        self.cleanups = []  # things that must not outlive the process, such as a server
        self.interactive = True  # there is a window where settings can be corrected
        self.wants_settings = False  # the window should open its settings
        self.problem_reported = False

    def send(self, name, value):
        self.commands.put((name, value))

    def set_current(self, name, value):
        with self.lock:
            self.current[name] = value
            self.version += 1

    def set_notice(self, text, seconds=None):
        """Show a status message, for a limited time if `seconds` is given."""
        with self.lock:
            self.notice = text
            self.notice_expires = time.monotonic() + seconds if seconds else None
            self.version += 1

    def expire_notice(self):
        """Clear a temporary message whose time is up. Returns whether it did."""
        with self.lock:
            if self.notice_expires is None or time.monotonic() < self.notice_expires:
                return False
            self.notice = ""
            self.notice_expires = None
            self.version += 1
            return True

    def clear_entries(self):
        with self.lock:
            self.entries.clear()
            self.version += 1

    def transcript(self):
        with self.lock:
            lines = []
            for entry in self.entries:
                lines += [line for line in (entry["source"], entry["translation"]) if line]
            return "\n".join(lines)

    def add_segment(self, source):
        """Move a finished segment from the live area into the history."""
        with self.lock:
            # Keep showing the latest partial translation until the final one arrives.
            entry = {"source": source, "translation": self.live_translation}
            self.entries.append(entry)
            del self.entries[:-MAX_HISTORY]
            self.live_translation = ""
            self.version += 1
            return entry

    def finish_segment(self, entry, translation):
        with self.lock:
            entry["translation"] = translation
            self.version += 1

    def set_live_source(self, text):
        with self.lock:
            if text != self.live_source:
                self.live_source = text
                self.version += 1

    def set_live_translation(self, text):
        with self.lock:
            self.live_translation = text
            self.version += 1

    def snapshot(self):
        with self.lock:
            entries = [dict(entry) for entry in self.entries]
            return entries, self.live_source, self.live_translation or self.notice, self.version

    def report_translation_problem(self, message):
        """Translating cannot work until something changes. Stop only if nothing can change."""
        if not self.interactive:
            self.fail(message)
            return
        self.set_notice(message, seconds=ERROR_NOTICE_SECONDS)
        if not self.problem_reported:
            self.problem_reported = True
            self.wants_settings = True

    def fail(self, message):
        self.error = message
        self.done.set()


def play_file(path, mixer, state):
    """Feed an audio file at real-time speed, as if it were a microphone."""
    decoded = subprocess.run(
        ["ffmpeg", "-nostdin", "-loglevel", "error", "-i", path, "-f", "f32le", "-ac", "1",
         "-ar", str(SAMPLE_RATE), "pipe:1"],
        capture_output=True,
        check=True,
    )
    audio = np.frombuffer(decoded.stdout, dtype=np.float32)
    start = time.monotonic()
    for i in range(0, len(audio) - BLOCK_SIZE + 1, BLOCK_SIZE):
        if state.done.is_set():
            return
        mixer.put("file", audio[i : i + BLOCK_SIZE])
        delay = start + (i + BLOCK_SIZE) / SAMPLE_RATE - time.monotonic()
        if delay > 0:
            time.sleep(delay)
    mixer.end()


class Pipeline:
    """Runs on the worker thread: audio in, recognized and translated segments out."""

    def __init__(self, args, state):
        # MLX streams are per-thread, so the model must load on the thread that uses it.
        from .asr import StreamingASR
        from .segmenter import Segmenter

        self.args = args
        self.state = state
        self.translator = None
        if not args.no_translate:
            from .translator import Translator

            self.translator = Translator(self._make_provider(), args.target, state, glossary=args.glossary_text)

        self.backend = self._load_backend(state.current["asr_size"])
        self.engine = StreamingASR(args.language, self.backend, args.chunk_seconds)
        self.segmenter = Segmenter()

        self.mixer = Mixer()
        self.mic = Microphone(self.mixer, args.device)
        self.system_audio = make_system_audio(self.mixer)
        if state.can_choose_apps:
            self.system_audio.choose_apps(self._chosen_apps())
        self.warned_silent_mic = False

    def _load_backend(self, size):
        from .asr import make_backend

        kind = self.state.current["asr_engine"]
        name, download = ASR_MODELS[kind][size]
        name = self.args.asr_model or name
        if kind == "ane":
            message = tr("正在加载语音识别模型 {size}（首次使用要为神经网络引擎编译，约需 1 分钟）…", size=size.upper())
        else:
            message = tr("正在加载语音识别模型 {size}（首次使用要下载约 {download}，请稍候）…", size=size.upper(), download=download)
        self.state.set_live_translation(message)
        print(f"正在加载语音识别模型 {name}（{kind}）", file=sys.stderr, flush=True)
        backend = make_backend(kind, name, self.args.llama_server, self.state.cleanups.append)
        self.state.set_live_translation("")
        self.state.set_current("asr", self.args.asr_model or ASR_LABELS[kind])
        return backend

    def _switch_model(self, key, value):
        """For a change of model size or engine. The current model keeps its place until the
        new one is known to work."""
        self._finish_utterance()
        previous = self.state.current[key]
        self.state.set_current(key, value)
        size = self.state.current["asr_size"]
        try:
            backend = self._load_backend(size)
        except Exception as e:  # a failed download or load can raise almost anything
            traceback.print_exc()
            self.state.set_live_translation("")
            self.state.set_current(key, previous)
            self.state.set_notice(tr("无法加载模型 {size}：{error}", size=size.upper(), error=e), seconds=ERROR_NOTICE_SECONDS)
            return
        self.backend.shutdown()
        self.backend = backend
        self.engine.backend = backend
        self.mixer.read(timeout=0)  # what was said during the wait is too old to subtitle

    def _make_provider(self):
        from .translation_providers import make_provider

        return make_provider(self.state.current, load_api_keys())

    def _fetch_models(self, report=False):
        """Ask the service for its models, without holding anything up while it answers.
        With `report`, because someone asked, say how that went."""
        if not self.translator:
            return
        from .translation_providers import TranslationUnavailable, make_provider

        def fetch(provider, name):
            try:
                models = provider.list_models()
            except TranslationUnavailable as e:
                print(f"cannot list models: {e}", file=sys.stderr, flush=True)
                if report:
                    self.state.set_current("service_status", tr("获取模型失败：{error}", error=e))
                return
            self.state.send("models", (name, models))
            if report:
                status = tr("已获取 {count} 个模型", count=len(models))
                if not self.state.current.get("translate"):
                    status += tr("（“翻译字幕”还没打开，打开后才会翻译）")
                self.state.set_current("service_status", status)

        if report:
            self.state.set_current("service_status", tr("正在获取模型…"))
        current = self.state.current
        # Choosing a model from the list must not need a model to be chosen first.
        config = {**current, "openai_model": current["openai_model"] or "any"}
        provider = make_provider(config, load_api_keys())
        threading.Thread(target=fetch, args=(provider, current["provider"]), daemon=True).start()

    def _test_model(self):
        """Try the selected model with one short translation and say how that went."""
        if not self.translator:
            return
        from .translation_providers import make_provider

        def run(provider, system):
            start = time.monotonic()
            try:
                text = provider.translate(system, "Hello, this is a test.", [], True, lambda: False)
            except Exception as e:  # whatever it was, this is where it should be reported
                result = tr("不可用：{error}", error=str(e) or type(e).__name__)
            else:
                result = tr("可用，用时 {seconds} 秒：{reply}", seconds=f"{time.monotonic() - start:.1f}", reply=text)
                if getattr(provider, "no_reasoning", None):
                    result += tr("（这个模型不接受所选的思考强度，已改用服务默认）")
            self.state.set_current("service_status", result)

        self.state.set_current("service_status", tr("正在测试…"))
        provider = make_provider(self.state.current, load_api_keys(), max_retries=0)
        threading.Thread(target=run, args=(provider, self.translator.system), daemon=True).start()

    def _models_arrived(self, name, models):
        from .translation_providers import default_model

        self.state.set_current(f"{name}_models", models)
        current = self.state.current
        # A model that no longer exists must not stop translation working.
        if name == "claude" and models and current["claude_model"] not in [m["id"] for m in models]:
            model = default_model(models)
            self.translator.configure(model=model)
            self.state.set_current("claude_model", model)

    def run(self):
        try:
            self._fetch_models()
            self._start_input()
            print("开始识别，按 Ctrl+C 退出。", file=sys.stderr, flush=True)
            while not self.state.done.is_set():
                while not self.state.commands.empty():
                    self._carry_out(*self.state.commands.get())
                if self.state.expire_notice():
                    self._show_status()
                if self.mixer.finished():
                    self._finish_utterance()
                    break
                self._process(self.mixer.read(timeout=0.1))
        finally:
            self.mic.stop()
            self.system_audio.stop()
            if self.translator:
                self.translator.close()
            self.state.done.set()

    def _start_input(self):
        if self.args.file:
            self.mixer.set_active(["file"])
            threading.Thread(
                target=play_file, args=(self.args.file, self.mixer, self.state), daemon=True
            ).start()
        else:
            self._apply_sources()

    def _apply_sources(self):
        """Make the running sources match the mic and system_audio settings."""
        current = self.state.current
        for key, source in (("mic", self.mic), ("system_audio", self.system_audio)):
            wanted = current[key] and not current["paused"]
            if wanted and not source.running:
                try:
                    source.start()
                except AudioError as e:
                    print(e, file=sys.stderr, flush=True)
                    self.state.set_current(key, False)
                    self.state.set_notice(str(e), seconds=ERROR_NOTICE_SECONDS)
            elif source.running and not wanted:
                source.stop()
        names = (("mic", self.mic), ("system", self.system_audio))
        self.mixer.set_active([name for name, source in names if source.running])
        self._show_status()

    def _show_status(self):
        """Say what is going on, unless a temporary message is still being shown."""
        if self.state.notice_expires is not None:
            return
        if self.state.current["paused"]:
            self.state.set_notice(tr("已暂停"))
        elif self.args.file or self.mixer.buffers:
            self.state.set_notice("")
        else:
            self.state.set_notice(tr("没有在听：右键点字幕，选择麦克风或电脑声音"))

    def _emit(self, segments):
        for segment in segments:
            entry = self.state.add_segment(segment)
            if self.translator and self.state.current["translate"]:
                self.translator.submit(entry)
            else:
                self.state.finish_segment(entry, "")
                print(segment, flush=True)

    def _finish_utterance(self):
        self._emit(self.segmenter.add(self.engine.close()))
        self._emit(self.segmenter.flush())
        self.state.set_live_source("")
        if self.translator:
            self.translator.update_partial("")

    def _chosen_apps(self):
        """Bundle ids of the apps to hear, or None for all of them."""
        current = self.state.current
        return list(current["system_audio_apps"]) if current["system_audio_from"] == "chosen" else None

    def _carry_out(self, name, value):
        current = self.state.current
        if name in ("system_audio_from", "system_audio_apps"):
            self.state.set_current(name, value)
            if self.state.can_choose_apps:
                self.system_audio.choose_apps(self._chosen_apps())
        elif name in ("paused", "mic", "system_audio"):
            self.state.set_notice("")
            self.state.set_current(name, value)
            if not self.args.file:
                self._apply_sources()
            else:
                self._show_status()
            # A sentence can carry on through a change of source, as long as one is left.
            if current["paused"] or not self.mixer.buffers:
                self._finish_utterance()
        elif name == "device":
            self._finish_utterance()
            previous = self.mic.device
            self.mic.device = value
            self.state.set_current("device", value)
            self.state.set_notice("")
            if current["mic"] and not current["paused"]:
                self.mic.stop()
                try:
                    self.mic.start()
                except AudioError as e:
                    print(e, file=sys.stderr, flush=True)
                    self.state.set_notice(str(e), seconds=ERROR_NOTICE_SECONDS)
                    self.mic.device = previous
                    self.state.set_current("device", previous)
                    self.mic.start()
        elif name in ("asr_size", "asr_engine"):
            self._switch_model(name, value)
        elif name == "language":
            self._finish_utterance()
            self.engine.set_language(value)
            self.state.set_current(name, value)
        elif name == "target":
            self._finish_utterance()
            self.translator.configure(target=value)
            self.state.set_current(name, value)
        elif name == "claude_model":
            self.translator.configure(model=value)
            self.state.set_current(name, value)
        elif name == "service":
            for key, setting in value.items():
                self.state.set_current(key, setting)
            self.state.problem_reported = False
            if self.translator:
                self.translator.configure(provider=self._make_provider())
                self._fetch_models()
        elif name == "api_key_changed":
            self.state.problem_reported = False
            if self.translator:
                self.translator.configure(provider=self._make_provider())
                # Fetching the models also shows at once whether the key works.
                self._fetch_models(report=True)
        elif name == "refresh_models":
            self._fetch_models(report=True)
        elif name == "test_model":
            self._test_model()
        elif name == "models":
            self._models_arrived(*value)
        elif name in ("thinking", "openai_thinking"):
            self.translator.configure(thinking=value)
            self.state.set_current(name, value)
        elif name == "translate":
            # First, so that the sentence cut short here is not sent off once it is turned off.
            self.state.set_current(name, value)
            self._finish_utterance()
            self.state.set_live_translation("")
        elif name == "live_translate":
            self.translator.update_partial("")
            self.state.set_live_translation("")
            self.state.set_current(name, value)

    def _process(self, blocks):
        current = self.state.current
        for block in blocks:
            if current["paused"]:
                continue
            text, utterance_ended = self.engine.push(block)
            self._emit(self.segmenter.add(text))
            if utterance_ended:
                self._emit(self.segmenter.flush())

        if self.mic.silent_for() > SILENCE_WARNING_SECONDS and not self.warned_silent_mic:
            self.warned_silent_mic = True
            message = tr("麦克风没有声音：请检查系统的麦克风权限和所选设备")
            print(message, file=sys.stderr, flush=True)
            self.state.set_notice(message, seconds=ERROR_NOTICE_SECONDS)

        live = (self.segmenter.pending + self.engine.interim()).strip()
        self.state.set_live_source(live)
        if self.translator:
            wanted = current["translate"] and current["live_translate"]
            self.translator.update_partial(live if wanted else "")


ASR_LABELS = {"mlx": "MLX 5-bit", "ane": "Core ML int8 (Neural Engine)", "llama": "llama.cpp Q8"}


def neural_engine_available():
    """Apple Silicon and macOS 15, which the models' state (their KV cache) needs."""
    if sys.platform != "darwin" or platform.machine() != "arm64":
        return False
    try:
        return int(platform.mac_ver()[0].split(".")[0]) >= 15
    except ValueError:
        return False


def parse_args():
    parser = argparse.ArgumentParser(prog="livetrans", description="实时字幕翻译")
    parser.add_argument("--source", choices=["mic", "system", "both"], help="听什么：麦克风、电脑声音、两者都听")
    parser.add_argument("--device", help="麦克风设备的序号或名称")
    parser.add_argument("--list-devices", action="store_true", help="列出音频设备后退出")
    parser.add_argument("--file", help="用音频文件代替麦克风，按实时速度播放（用于测试）")
    parser.add_argument("--language", help="源语言代码，如 en、ja、auto")
    parser.add_argument("--target", help="目标语言，如 简体中文")
    parser.add_argument(
        "--asr-backend", choices=["mlx", "ane", "llama"],
        help="语音识别方式：mlx（GPU）、ane（神经网络引擎）、llama（llama.cpp）。Apple 芯片的 Mac 默认用设置里选的，其他电脑默认 llama",
    )
    parser.add_argument("--asr-model", help="语音识别模型，默认用所选方式的量化版 1.7B")
    parser.add_argument("--llama-server", help="llama-server 的路径，默认从 PATH 查找")
    default_ui = "mac" if sys.platform == "darwin" else "qt"
    parser.add_argument("--ui", choices=["mac", "qt"], default=default_ui, help=f"字幕窗口实现，默认 {default_ui}")
    parser.add_argument("--chunk-seconds", type=float, default=1.0, help="识别间隔（秒），默认 1.0")
    parser.add_argument("--provider", choices=["claude", "openai"], help="翻译服务：claude，或 openai 表示任何 OpenAI 兼容接口")
    parser.add_argument("--claude-model", help="Claude 翻译模型，如 claude-haiku-5-5")
    parser.add_argument("--openai-model", help="OpenAI 兼容接口的模型名，用 --provider openai 时必填")
    parser.add_argument("--openai-base-url", help="OpenAI 兼容接口的地址，默认读取 OPENAI_BASE_URL，再默认 OpenAI 官方")
    parser.add_argument("--glossary", help="术语表文本文件，每行一条，如 mantel board = 壁炉台")
    parser.add_argument("--effort", choices=[THINKING_OFF, *EFFORT_LEVELS], help="Claude 思考强度，off 表示关闭，默认用菜单里选的")
    parser.add_argument("--no-translate", action="store_true", help="只识别，不调用 Claude")
    parser.add_argument("--no-overlay", action="store_true", help="不显示字幕窗口，只输出到终端")
    args = parser.parse_args()
    args.glossary_text = ""
    if args.glossary:
        try:
            with open(args.glossary, encoding="utf-8") as f:
                args.glossary_text = f.read()
        except (OSError, UnicodeDecodeError) as e:
            parser.error(f"无法读取术语表：{e}")
    # Options given on the command line win over what was last chosen in the menu.
    settings = load_settings()
    set_language(settings["ui_language"])
    for key in ("device", "language", "target", "claude_model", "provider", "openai_model", "openai_base_url"):
        if getattr(args, key) is None:
            setattr(args, key, settings[key])
    args.mic = args.source in ("mic", "both") if args.source else settings["mic"]
    args.system_audio = args.source in ("system", "both") if args.source else settings["system_audio"]
    args.asr_size = settings["asr_size"]
    args.system_audio_from = settings["system_audio_from"]
    args.system_audio_apps = settings["system_audio_apps"]
    args.can_choose_engine = args.asr_backend is None and not args.asr_model and neural_engine_available()
    if args.asr_backend is None:
        if neural_engine_available() and settings["asr_engine"] == "ane":
            args.asr_backend = "ane"
        else:
            args.asr_backend = "mlx" if sys.platform == "darwin" and platform.machine() == "arm64" else "llama"
    args.claude_models = settings["claude_models"]
    args.thinking = args.effort or settings["thinking"]
    args.openai_thinking = args.effort or settings["openai_thinking"]
    args.translate = settings["translate"] and not args.no_translate
    args.live_translate = settings["live_translate"]
    if args.no_overlay and args.provider == "openai" and not args.openai_model:
        parser.error("用 --provider openai 时需要指定 --openai-model")
    return args


def send_output_to_log():
    """A double-clicked app has no terminal: on Windows sys.stdout is even None. Errors go
    to a log file. Subtitles do not, so that what was said is not kept on disk."""
    if not getattr(sys, "frozen", False) or (sys.stderr and sys.stderr.isatty()):
        return
    SETTINGS_DIR.mkdir(parents=True, exist_ok=True)
    sys.stderr = open(SETTINGS_DIR / LOG_NAME, "w", encoding="utf-8", buffering=1)
    sys.stdout = open(os.devnull, "w", encoding="utf-8")


def main():
    send_output_to_log()
    args = parse_args()
    if args.list_devices:
        print(sd.query_devices())
        return 0

    state = State()
    state.can_choose_input = not args.file
    state.can_translate = not args.no_translate
    state.can_choose_asr = not args.asr_model
    state.can_choose_engine = args.can_choose_engine
    state.can_choose_apps = not args.file and can_choose_apps()
    state.interactive = not args.no_overlay
    state.current = {
        "mic": args.mic,
        "system_audio": args.system_audio,
        "system_audio_from": args.system_audio_from,
        "system_audio_apps": args.system_audio_apps,
        "device": args.device,
        "paused": False,
        "translate": args.translate,
        "live_translate": args.live_translate,
        "language": args.language,
        "target": args.target,
        "claude_model": args.claude_model,
        "claude_models": args.claude_models,
        "openai_models": [],
        "thinking": args.thinking,
        "openai_thinking": args.openai_thinking,
        "service_status": "",
        "provider": args.provider,
        "openai_model": args.openai_model,
        "openai_base_url": args.openai_base_url,
        "asr_size": args.asr_size,
        "asr_engine": args.asr_backend,
        "asr": args.asr_model or ASR_LABELS[args.asr_backend],
    }
    if args.translate and state.interactive:
        from .translation_providers import is_configured

        # First run of the app: ask for what it needs rather than failing later.
        state.wants_settings = not is_configured(state.current, load_api_keys())
    elif state.can_translate and state.interactive and not args.file:
        # Closed at the last quit. Without the subtitles, the settings show the app did start.
        state.current["paused"] = True
        state.wants_settings = True
    if not args.file:
        sources = [tr(name) for name, on in (("麦克风", args.mic), ("电脑声音", args.system_audio)) if on]
        print(f"{tr('听什么')}: {' + '.join(sources) or '-'}", file=sys.stderr)
    model = args.openai_model if args.provider == "openai" else args.claude_model
    translation = f"{args.target} ({model})" if args.translate else tr("不翻译")
    print(f"{tr('源语言')}: {args.language} → {translation}", file=sys.stderr, flush=True)

    def run_worker():
        try:
            Pipeline(args, state).run()
        except Exception as e:
            traceback.print_exc()
            state.fail(str(e))
        finally:
            state.stopped.set()

    thread = threading.Thread(target=run_worker, daemon=True)
    thread.start()

    def exit_now():
        for cleanup in state.cleanups:
            cleanup()
        # Skips C++ static destructors: tearing down MLX and ONNX Runtime while a worker
        # thread that outlived the timeout is still using them aborts the process.
        if state.error:
            print(f"错误：{state.error}", file=sys.stderr)
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(1 if state.error else 0)

    if args.no_overlay:
        try:
            while not state.done.wait(0.2):
                pass
        except KeyboardInterrupt:
            state.done.set()
        state.stopped.wait(SHUTDOWN_TIMEOUT_SECONDS)
        exit_now()
    else:
        if args.ui == "mac":
            from .overlay_mac import run_overlay
        else:
            from .overlay_qt import run_overlay

        run_overlay(state, SHUTDOWN_TIMEOUT_SECONDS, exit_now)


if __name__ == "__main__":
    sys.exit(main())
