#!/bin/zsh
set -euo pipefail
cd "${0:A:h}"
export PYINSTALLER_CONFIG_DIR="$PWD/.pyinstaller-cache"
PYTHON_BIN="${PYTHON_BIN:-python3}"
DIST="$PWD/build/release"
./native/build.command
"$PYTHON_BIN" -m PyInstaller --noconfirm --distpath "$DIST" --workpath build/package UrlHeat.spec
app="$DIST/链接热度抓取.app"
cp build/clients/MacOS/HeatClients "$app/Contents/MacOS/"
cp native/Resources/toolkit-bridge.dex "$app/Contents/Resources/"
codesign --force --sign - "$app/Contents/MacOS/HeatClients"
codesign --force --sign - "$app"
codesign --verify --deep --strict "$app"
cd "$DIST"
zipname=URLHeat-0.8.0-macOS-arm64.zip
/usr/bin/ditto -c -k --sequesterRsrc --keepParent "$app" "$zipname"
shasum -a 256 "$zipname" > "$zipname.sha256"
echo "$DIST/$zipname"
