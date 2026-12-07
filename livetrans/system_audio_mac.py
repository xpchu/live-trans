"""The computer's own sound on macOS. Needs no virtual device.

From macOS 14.2 a Core Audio process tap hears it (livetrans/audio_tap_helper.swift).
Before that only ScreenCaptureKit can, which counts as recording the screen, so macOS
silences notifications meanwhile, and it misses processes without windows, like FaceTime's.
"""
import json
import os
import platform
import subprocess
import sys
import threading
from pathlib import Path

import numpy as np

from .audio import SAMPLE_RATE, AudioError
from .i18n import tr

SYSTEM_AUDIO_START_TIMEOUT = 15
TAP_START_TIMEOUT = 60  # the first start waits while the user answers the permission prompt


def find_tap_helper():
    """The copy packaged with the app, otherwise the one packaging/build_helpers.sh builds."""
    if getattr(sys, "frozen", False):
        return Path(sys._MEIPASS) / "helpers" / "livetrans-audio-tap"
    return Path(__file__).resolve().parent.parent / "build" / "helpers" / "livetrans-audio-tap"


def taps_available():
    try:
        version = tuple(int(part) for part in platform.mac_ver()[0].split("."))
    except ValueError:
        return False
    return version >= (14, 2) and find_tap_helper().exists()


def SystemAudio(mixer):
    return TapAudio(mixer) if taps_available() else ScreenCaptureAudio(mixer)


def audio_apps():
    """The apps using audio now, as {"bundle", "name", "playing"}, by name."""
    try:
        listed = subprocess.run(
            [str(find_tap_helper()), "list", str(os.getpid())], capture_output=True, timeout=10, check=True
        )
        return json.loads(listed.stdout)
    except (OSError, subprocess.SubprocessError, ValueError) as e:
        print(f"cannot list the apps using audio: {e}", file=sys.stderr, flush=True)
        return []


class TapAudio:
    def __init__(self, mixer):
        self.mixer = mixer
        self.process = None
        self.apps = None  # bundle ids to hear, or None for every app

    def choose_apps(self, apps):
        self.apps = None if apps is None else sorted(apps)
        if self.process:
            try:
                self._send_apps(self.process)
            except OSError as e:  # it has quit, which stop() will find
                print(f"cannot change the apps heard: {e}", file=sys.stderr, flush=True)

    def _send_apps(self, process):
        process.stdin.write(json.dumps({"apps": self.apps}).encode() + b"\n")
        process.stdin.flush()

    @property
    def running(self):
        return self.process is not None

    def start(self):
        process = subprocess.Popen(
            [str(find_tap_helper()), "capture", str(SAMPLE_RATE), str(os.getpid())],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        self._send_apps(process)
        started = threading.Event()
        threading.Thread(target=self._read, args=(process, started), daemon=True).start()
        if not started.wait(TAP_START_TIMEOUT):
            process.kill()
            raise AudioError(tr("启动电脑声音采集超时"))
        if process.poll() is not None:
            error = process.stderr.read().decode(errors="replace").strip()
            raise AudioError(tr("无法采集电脑声音：{error}", error=error or process.returncode))
        self.process = process

    def stop(self):
        if self.process:
            process, self.process = self.process, None
            process.stdin.close()
            try:
                process.wait(5)
            except subprocess.TimeoutExpired:
                process.kill()

    def _read(self, process, started):
        """Pass the helper's samples to the mixer until it exits."""
        ready = process.stdout.readline() == b"ready\n"
        if not ready:
            process.wait()
        started.set()
        rest = b""
        while ready:
            data = process.stdout.read1(65536)
            if not data:
                break
            data = rest + data
            whole = len(data) // 4 * 4
            rest = data[whole:]
            self.mixer.put("system", np.frombuffer(data[:whole], dtype=np.float32).copy())


class ScreenCaptureAudio:
    def __init__(self, mixer):
        self.mixer = mixer
        self.stream = None
        self.output = None

    def choose_apps(self, _apps):
        """Only taps can choose; without them the choice is not offered."""

    @property
    def running(self):
        return self.stream is not None

    def start(self):
        import CoreMedia
        import ScreenCaptureKit as sck

        content = self._wait_for(
            sck.SCShareableContent.getShareableContentWithCompletionHandler_, 2
        )
        displays = content.displays()
        if not displays:
            raise AudioError(tr("找不到可以采集声音的显示器"))

        config = sck.SCStreamConfiguration.alloc().init()
        config.setCapturesAudio_(True)
        config.setSampleRate_(SAMPLE_RATE)
        config.setChannelCount_(1)
        config.setExcludesCurrentProcessAudio_(True)
        # A stream has to capture video too, so keep that as cheap as possible.
        config.setWidth_(2)
        config.setHeight_(2)
        config.setMinimumFrameInterval_(CoreMedia.CMTimeMake(1, 1))
        config.setShowsCursor_(False)

        content_filter = sck.SCContentFilter.alloc().initWithDisplay_excludingWindows_(displays[0], [])
        self.output = _make_stream_output(self.mixer)
        self.stream = sck.SCStream.alloc().initWithFilter_configuration_delegate_(
            content_filter, config, None
        )
        added, error = self.stream.addStreamOutput_type_sampleHandlerQueue_error_(
            self.output, sck.SCStreamOutputTypeAudio, None, None
        )
        if not added:
            self.stream = None
            raise AudioError(tr("无法采集电脑声音：{error}", error=error.localizedDescription()))
        self._wait_for(self.stream.startCaptureWithCompletionHandler_, 1)

    def stop(self):
        if self.stream:
            stream, self.stream = self.stream, None
            self._wait_for(stream.stopCaptureWithCompletionHandler_, 1, check=False)

    @staticmethod
    def _wait_for(call, result_count, check=True):
        """Run an API that reports through a completion handler; return its result."""
        done = threading.Event()
        results = []

        def handler(*values):
            results.extend(values)
            done.set()

        call(handler)
        if not done.wait(SYSTEM_AUDIO_START_TIMEOUT):
            raise AudioError(tr("启动电脑声音采集超时"))
        error = results[-1]
        if error is not None and check:
            raise AudioError(
                tr("无法采集电脑声音，请在“系统设置 > 隐私与安全性 > 录屏与系统录音”中允许本程序")
                + f" ({error.localizedDescription()})"
            )
        return results[0] if result_count == 2 else None


def _make_stream_output(mixer):
    """Defined on first use so that ScreenCaptureKit only loads when it is needed."""
    global _StreamOutput
    if _StreamOutput is None:
        import CoreMedia
        import objc
        from Foundation import NSObject

        protocol = objc.protocolNamed("SCStreamOutput")

        class StreamOutput(NSObject, protocols=[protocol]):
            def stream_didOutputSampleBuffer_ofType_(self, _stream, sample_buffer, _kind):
                block_buffer = CoreMedia.CMSampleBufferGetDataBuffer(sample_buffer)
                if block_buffer is None:
                    return
                length = CoreMedia.CMBlockBufferGetDataLength(block_buffer)
                status, data = CoreMedia.CMBlockBufferCopyDataBytes(block_buffer, 0, length, None)
                if status == 0:
                    self.mixer.put("system", np.frombuffer(bytes(data), dtype=np.float32).copy())

        _StreamOutput = StreamOutput
    output = _StreamOutput.alloc().init()
    output.mixer = mixer
    return output


_StreamOutput = None
