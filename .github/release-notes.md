## Downloads

| System | File |
| --- | --- |
| Mac (macOS 15 or later, Apple silicon) | `LiveTrans-{{VERSION}}-mac-arm64.dmg` |
| Windows 10/11, 64-bit | `LiveTrans-{{VERSION}}-windows-x64-setup.exe` (installer) or `LiveTrans-{{VERSION}}-windows-x64-portable.zip` |
| Android 10 or later, arm64 | `LiveTrans-{{VERSION}}-android-arm64.apk` |

None of them include a speech model or an API key: the model is downloaded the first time you start listening, and a key is entered in Settings. The iPhone app is not distributed here; build it with a Mac as described in the README.

## How to open them

- **Mac:** Open the disk image and drag LiveTrans to Applications. The app has no paid Apple signature, so the first launch is blocked: open System Settings > Privacy & Security and click "Open Anyway". LiveTrans asks for the microphone, and for Screen & System Audio Recording when it listens to other apps.
- **Windows:** Run the installer. It is not signed either, so when SmartScreen warns you, choose "More info" > "Run anyway". Or unpack the portable zip and run `LiveTrans.exe`.
- **Android:** Open the APK on the phone and allow installing from that source.
