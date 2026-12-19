#!/bin/zsh
set -euo pipefail
cd "${0:A:h:h}"
mkdir -p build/clients/{MacOS,modules}
xcrun swiftc -swift-version 5 -target arm64-apple-macosx15.2 -O \
  -module-cache-path "$PWD/build/clients/modules" native/main.swift native/{wechat,xhs}/*.swift \
  -o build/clients/MacOS/HeatClients
