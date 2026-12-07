## Downloads

| System | File |
| --- | --- |
| Mac (macOS 15 or later, Apple silicon) | `LiveTrans-{{VERSION}}-mac-arm64.dmg` |
| Windows 10/11, 64-bit | `LiveTrans-{{VERSION}}-windows-x64-setup.exe` (installer) or `LiveTrans-{{VERSION}}-windows-x64-portable.zip` |
| Android 10 or later, arm64 | `LiveTrans-{{VERSION}}-android-arm64.apk` |
| iPhone (iOS 18 or later), for sideloading | `LiveTrans-{{VERSION}}-ios-unsigned.ipa` |

None of them include a speech model or an API key: the model is downloaded the first time you start listening, and a key is entered in Settings.

## How to open them

- **Mac:** Open the disk image and drag LiveTrans to Applications. The app has no paid Apple signature, so the first launch is blocked: open System Settings > Privacy & Security and click "Open Anyway". LiveTrans asks for the microphone, and for Screen & System Audio Recording when it listens to other apps.
- **Windows:** Run the installer. It is not signed either, so when SmartScreen warns you, choose "More info" > "Run anyway". Or unpack the portable zip and run `LiveTrans.exe`.
- **Android:** Open the APK on the phone and allow installing from that source.
- **iPhone:** The .ipa is unsigned. Install it with a sideloading tool such as [AltStore](https://altstore.io), [SideStore](https://sidestore.io) or [Sideloadly](https://sideloadly.io), which signs it with your own Apple ID. With a free Apple ID the signature lasts 7 days, so the app has to be refreshed weekly: AltStore does this by itself while AltServer runs on a computer on the same Wi-Fi, and SideStore does it on the phone alone after a one-time setup. A free Apple ID can sideload up to 3 apps. Or build it with Xcode as described in the README.

## Checking the files

`SHA256SUMS.txt` lists each file's SHA-256 checksum. In the folder with the downloads:

- Mac or Linux: `shasum -a 256 -c SHA256SUMS.txt --ignore-missing`
- Windows (PowerShell): `Get-FileHash .\LiveTrans-{{VERSION}}-windows-x64-setup.exe` and compare the hash with the line in `SHA256SUMS.txt`

Each file also has a signed build provenance attestation from GitHub Actions, which shows that it was built by this repository's release workflow from this tag. With the [GitHub CLI](https://cli.github.com/): `gh attestation verify LiveTrans-{{VERSION}}-mac-arm64.dmg -R xpchu/live-trans` (likewise for the other files).
