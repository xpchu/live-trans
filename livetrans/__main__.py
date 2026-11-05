"""Live subtitles: audio -> Qwen3-ASR -> Claude -> overlay and terminal."""
import argparse
import os
import queue
import sys
import threading
import time
import traceback

import sounddevice as sd

from .audio import BLOCK_SIZE, SAMPLE_RATE, AudioError, Microphone, Mixer, SystemAudio
from .settings import load_settings

DEFAULT_ASR_MODEL = "mlx-community/Qwen3-ASR-1.7B-5bit"
SILENCE_WARNING_SECONDS = 5
SHUTDOWN_TIMEOUT_SECONDS = 5
ERROR_NOTICE_SECONDS = 6
MAX_HISTORY = 500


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
        self.commands = queue.SimpleQueue()  # (name, value) for the worker to carry out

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

    def fail(self, message):
        self.error = message
        self.done.set()


def play_file(path, mixer, state):
    """Feed an audio file at real-time speed, as if it were a microphone."""
    from mlx_qwen3_asr.audio import load_audio_np

    audio = load_audio_np(path, SAMPLE_RATE)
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

            self.translator = Translator(
                args.claude_model, args.target, state, effort=args.effort, glossary=args.glossary_text
            )

        state.set_live_translation("正在加载语音识别模型…")
        print(f"正在加载 {args.asr_model}（首次运行需要下载）…", file=sys.stderr, flush=True)
        self.engine = StreamingASR(args.language, args.asr_model, args.chunk_seconds)
        self.segmenter = Segmenter()
        state.set_live_translation("")

        self.mixer = Mixer()
        self.mic = Microphone(self.mixer, args.device)
        self.system_audio = SystemAudio(self.mixer)
        self.warned_silent_mic = False

    def run(self):
        try:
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
            self.state.set_notice("已暂停")
        elif self.args.file or self.mixer.buffers:
            self.state.set_notice("")
        else:
            self.state.set_notice("没有在听：右键点字幕，选择麦克风或电脑声音")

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

    def _carry_out(self, name, value):
        current = self.state.current
        if name in ("paused", "mic", "system_audio"):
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
        elif name == "translate":
            self._finish_utterance()
            self.state.set_live_translation("")
            self.state.set_current(name, value)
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
            print(
                "警告：麦克风输入全是静音。请在“系统设置 > 隐私与安全性 > 麦克风”中允许当前终端。",
                file=sys.stderr,
                flush=True,
            )

        self._emit(self.segmenter.flush_if_idle())
        live = (self.segmenter.pending + self.engine.interim()).strip()
        self.state.set_live_source(live)
        if self.translator:
            wanted = current["translate"] and current["live_translate"]
            self.translator.update_partial(live if wanted else "")


def parse_args():
    parser = argparse.ArgumentParser(prog="livetrans", description="实时字幕翻译")
    parser.add_argument("--source", choices=["mic", "system", "both"], help="听什么：麦克风、电脑声音、两者都听")
    parser.add_argument("--device", help="麦克风设备的序号或名称")
    parser.add_argument("--list-devices", action="store_true", help="列出音频设备后退出")
    parser.add_argument("--file", help="用音频文件代替麦克风，按实时速度播放（用于测试）")
    parser.add_argument("--language", help="源语言代码，如 en、ja、auto")
    parser.add_argument("--target", help="目标语言，如 简体中文")
    parser.add_argument("--asr-model", default=DEFAULT_ASR_MODEL, help=f"默认 {DEFAULT_ASR_MODEL}")
    parser.add_argument("--chunk-seconds", type=float, default=1.0, help="识别间隔（秒），默认 1.0")
    parser.add_argument("--claude-model", help="翻译模型，如 claude-haiku-5-5")
    parser.add_argument("--glossary", help="术语表文本文件，每行一条，如 mantel board = 壁炉台")
    parser.add_argument("--effort", default="low", help="Claude effort 等级，默认 low")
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
    for key in ("device", "language", "target", "claude_model"):
        if getattr(args, key) is None:
            setattr(args, key, settings[key])
    args.mic = args.source in ("mic", "both") if args.source else settings["mic"]
    args.system_audio = args.source in ("system", "both") if args.source else settings["system_audio"]
    args.translate = settings["translate"] and not args.no_translate
    args.live_translate = settings["live_translate"]
    return args


def main():
    args = parse_args()
    if args.list_devices:
        print(sd.query_devices())
        return 0

    state = State()
    state.can_choose_input = not args.file
    state.can_translate = not args.no_translate
    state.current = {
        "mic": args.mic,
        "system_audio": args.system_audio,
        "device": args.device,
        "paused": False,
        "translate": args.translate,
        "live_translate": args.live_translate,
        "language": args.language,
        "target": args.target,
        "claude_model": args.claude_model,
    }
    if not args.file:
        sources = [name for name, on in (("麦克风", args.mic), ("电脑声音", args.system_audio)) if on]
        print(f"听：{' + '.join(sources) or '无'}", file=sys.stderr)
    translation = f"{args.target}（{args.claude_model}）" if args.translate else "不翻译"
    print(f"源语言：{args.language} → {translation}", file=sys.stderr, flush=True)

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
        from .overlay import run_overlay

        run_overlay(state, SHUTDOWN_TIMEOUT_SECONDS, exit_now)


if __name__ == "__main__":
    sys.exit(main())
