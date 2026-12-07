#!/bin/sh
# Builds the Swift helpers into build/helpers: livetrans-ane runs the Neural Engine
# recognizer (livetrans/asr_ane.py), livetrans-audio-tap hears the computer's sound
# (livetrans/system_audio_mac.py).
set -e
cd "$(dirname "$0")/.."
mkdir -p build/helpers
swiftc -O -target arm64-apple-macos15 livetrans/ane_helper.swift -o build/helpers/livetrans-ane
swiftc -O -target arm64-apple-macos14.2 livetrans/audio_tap_helper.swift -o build/helpers/livetrans-audio-tap
