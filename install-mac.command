#!/bin/zsh
set -eu
cd "$(dirname "$0")"
target=/Applications
if [[ ! -w "$target" ]]; then target="$HOME/Applications"; mkdir -p "$target"; fi
dest="$target/观潮.app"
mkdir -p local
tmp=$(mktemp -d "$PWD/local/build.XXXXXX")
trap 'rm -rf "$tmp"' EXIT
/usr/bin/osacompile -o "$tmp/观潮.app" mac.applescript
base="$tmp/观潮.app/Contents"
printf %s "$PWD" > "$base/Resources/project.txt"
/usr/libexec/PlistBuddy -c "Add :CFBundleIdentifier string local.moneyearn.launcher" "$base/Info.plist"
/usr/libexec/PlistBuddy -c "Add :CFBundleShortVersionString string 8.4.1" "$base/Info.plist"
/usr/libexec/PlistBuddy -c "Add :CFBundleVersion string 86" "$base/Info.plist"
if [[ -f vendor/Applet.icns ]]; then cp vendor/Applet.icns "$base/Resources/applet.icns"; fi
/usr/bin/codesign --force --sign - "$tmp/观潮.app"
if [[ -e "$dest" ]]; then
 [[ "$(cat "$dest/Contents/Resources/project.txt")" == "$PWD" ]] || { echo "存在其他同名程序，已保留"; exit 1; }
 mv "$dest" "$tmp/previous.app"
fi
mv "$tmp/观潮.app" "$dest" || { [[ ! -d "$tmp/previous.app" ]] || mv "$tmp/previous.app" "$dest"; exit 1; }
echo "$dest"
