#!/usr/bin/env bash
# Builds u9-torrent-sync.apk without Gradle and copies it to ../../assets/ (served at /assets/u9-torrent-sync.apk).
#
#   ANDROID_SDK=/path/to/sdk JAVA_HOME=/path/to/jdk17 ./build.sh
#
# Needs SDK "platforms;android-34" and "build-tools;34.x". The signing key lives in
# keystore/ (gitignored). Keep it: Android only installs updates signed with the same key.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
SDK="${ANDROID_SDK:-/tmp/android/sdk}"
JAVA_HOME="${JAVA_HOME:-/tmp/android/jdk}"
BUILD_TOOLS="$(ls -d "$SDK"/build-tools/* | sort -V | tail -1)"
PLATFORM="$SDK/platforms/android-34/android.jar"
VERSION_CODE="${VERSION_CODE:-5}"
VERSION_NAME="$(sed -n 's/.*VERSION_NAME = "\(.*\)";/\1/p' "$HERE/src/by/u9/torrentsync/BuildInfo.java")"
OUT="$HERE/build"
KEYSTORE_DIR="$HERE/keystore"
KEYSTORE="$KEYSTORE_DIR/release.jks"
DEST="$HERE/../../assets/u9-torrent-sync.apk"

rm -rf "$OUT"
mkdir -p "$OUT/compiled" "$OUT/gen" "$OUT/classes" "$OUT/dex"

echo "==> Resources"
"$BUILD_TOOLS/aapt2" compile --dir "$HERE/res" -o "$OUT/compiled/res.zip"
"$BUILD_TOOLS/aapt2" compile --dir "$HERE/third_party/filepicker/res" -o "$OUT/compiled/filepicker.zip"
"$BUILD_TOOLS/aapt2" link "$OUT/compiled/res.zip" "$OUT/compiled/filepicker.zip" \
  -I "$PLATFORM" \
  --extra-packages com.github.angads25.filepicker \
  --manifest "$HERE/AndroidManifest.xml" \
  --min-sdk-version 24 --target-sdk-version 34 \
  --version-code "$VERSION_CODE" --version-name "$VERSION_NAME" \
  --java "$OUT/gen" \
  -o "$OUT/unsigned.apk"

echo "==> Java"
find "$HERE/src" "$HERE/third_party/filepicker/java" "$OUT/gen" -name '*.java' > "$OUT/sources.txt"
"$JAVA_HOME/bin/javac" --release 8 -encoding UTF-8 \
  -classpath "$PLATFORM" -d "$OUT/classes" @"$OUT/sources.txt"

echo "==> Dex"
JAVA_HOME="$JAVA_HOME" PATH="$JAVA_HOME/bin:$PATH" "$BUILD_TOOLS/d8" --release --min-api 24 \
  --lib "$PLATFORM" --output "$OUT/dex" $(find "$OUT/classes" -name '*.class')
(cd "$OUT/dex" && zip -q -X "$OUT/unsigned.apk" classes.dex)

echo "==> Align + sign"
"$BUILD_TOOLS/zipalign" -f -p 4 "$OUT/unsigned.apk" "$OUT/aligned.apk"
if [ ! -f "$KEYSTORE" ]; then
  mkdir -p "$KEYSTORE_DIR"
  head -c 24 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' > "$KEYSTORE_DIR/password.txt"
  "$JAVA_HOME/bin/keytool" -genkeypair -keystore "$KEYSTORE" -alias u9sync \
    -keyalg RSA -keysize 3072 -validity 10000 -dname "CN=u9.by Torrent Sync, O=u9.by, C=BY" \
    -storepass "$(cat "$KEYSTORE_DIR/password.txt")" -keypass "$(cat "$KEYSTORE_DIR/password.txt")"
fi
JAVA_HOME="$JAVA_HOME" PATH="$JAVA_HOME/bin:$PATH" "$BUILD_TOOLS/apksigner" sign \
  --ks "$KEYSTORE" --ks-key-alias u9sync --ks-pass "file:$KEYSTORE_DIR/password.txt" \
  --min-sdk-version 24 --out "$OUT/u9-torrent-sync.apk" "$OUT/aligned.apk"
JAVA_HOME="$JAVA_HOME" PATH="$JAVA_HOME/bin:$PATH" "$BUILD_TOOLS/apksigner" verify --min-sdk-version 24 "$OUT/u9-torrent-sync.apk"

mkdir -p "$(dirname "$DEST")"
cp "$OUT/u9-torrent-sync.apk" "$DEST"
echo "==> $DEST ($(du -h "$DEST" | cut -f1))"
