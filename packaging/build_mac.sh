#!/bin/sh
# Builds dist/LiveTrans.app and dist/LiveTrans.dmg. Run inside an environment with
# requirements.txt and requirements-build.txt installed.
set -e
cd "$(dirname "$0")/.."
packaging/build_helpers.sh
python -m PyInstaller --noconfirm --clean --distpath dist --workpath build/pyinstaller packaging/livetrans.spec
rm -f dist/LiveTrans.dmg
staging=$(mktemp -d)
cp -R dist/LiveTrans.app "$staging/"
ln -s /Applications "$staging/Applications"
hdiutil create -quiet -volname LiveTrans -srcfolder "$staging" -format UDZO dist/LiveTrans.dmg
rm -rf "$staging"
du -sh dist/LiveTrans.app dist/LiveTrans.dmg
