"""The computer's own sound on macOS, through ScreenCaptureKit. Needs no virtual device."""
import threading

import numpy as np

from .audio import SAMPLE_RATE, AudioError
from .i18n import tr

SYSTEM_AUDIO_START_TIMEOUT = 15


class SystemAudio:
    def __init__(self, mixer):
        self.mixer = mixer
        self.stream = None
        self.output = None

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
