# Builds the app with PyInstaller: `pyinstaller packaging/livetrans.spec`.
import re
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_all

ROOT = Path(SPECPATH).parent
VERSION = re.search(r'APP_VERSION = "(.+)"', (ROOT / "livetrans/settings.py").read_text(encoding="utf-8")).group(1)
MAC = sys.platform == "darwin"

datas = [(str(ROOT / "livetrans/data"), "livetrans/data")]
binaries = []
hiddenimports = []
packages = ["onnxruntime"] + (["mlx", "mlx_qwen3_asr", "hf_xet"] if MAC else [])
for package in packages:
    package_datas, package_binaries, package_imports = collect_all(package)
    datas += package_datas
    binaries += package_binaries
    hiddenimports += package_imports
if MAC:
    # Put there by build_helpers.sh, which build_mac.sh runs first.
    binaries.append((str(ROOT / "build/helpers/*"), "helpers"))
else:
    # Put there by build_windows.bat.
    binaries.append((str(ROOT / "build/llama/*"), "llama"))

analysis = Analysis(
    [str(ROOT / "packaging/app_entry.py")],
    pathex=[str(ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=["torch", "torchaudio", "transformers", "pytest", "tkinter", "matplotlib", "IPython"],
)
pyz = PYZ(analysis.pure)
exe = EXE(
    pyz,
    analysis.scripts,
    [],
    exclude_binaries=True,
    name="LiveTrans",
    console=False,
    icon=str(ROOT / ("packaging/icon.icns" if MAC else "packaging/icon.ico")),
)
collected = COLLECT(exe, analysis.binaries, analysis.datas, name="LiveTrans")
if MAC:
    app = BUNDLE(
        collected,
        name="LiveTrans.app",
        icon=str(ROOT / "packaging/icon.icns"),
        bundle_identifier="local.livetrans.app",
        version=VERSION,
        info_plist={
            "CFBundleDisplayName": "LiveTrans",
            "CFBundleShortVersionString": VERSION,
            "LSMinimumSystemVersion": "14.0",
            "NSHighResolutionCapable": True,
            "NSMicrophoneUsageDescription": "识别麦克风里的语音，生成字幕。Recognizes speech from the microphone to make subtitles.",
            "NSAudioCaptureUsageDescription": "识别电脑播放的声音，生成字幕。Recognizes audio played on this computer to make subtitles.",
        },
    )
