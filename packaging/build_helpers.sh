#!/bin/sh
# Builds the Swift helpers into build/helpers: livetrans-ane runs the Neural Engine
# recognizer (livetrans/asr_ane.py).
set -e
cd "$(dirname "$0")/.."
mkdir -p build/helpers
swiftc -O -target arm64-apple-macos15 livetrans/ane_helper.swift -o build/helpers/livetrans-ane
