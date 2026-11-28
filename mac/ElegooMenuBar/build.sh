#!/bin/bash
# Builds "Elegoo Printer.app" into this folder's build/ directory. Needs only the Xcode command line tools.
set -euo pipefail
cd "$(dirname "$0")"
swift build -c release --build-system native
app="build/Elegoo Printer.app"
rm -rf "$app"
mkdir -p "$app/Contents/MacOS"
cp "$(swift build -c release --build-system native --show-bin-path)/ElegooMenuBar" "$app/Contents/MacOS/"
cp Info.plist "$app/Contents/"
codesign --force --sign - "$app"
echo "Built $PWD/$app"
