#!/usr/bin/env bash
# Builds the Android app inside Docker (no local Android SDK / Java needed)
# and copies the APK to ../dist/filament-tracker.apk, where the server offers it at /app.apk.
set -euo pipefail
cd "$(dirname "$0")"
IMAGE=ghcr.io/cirruslabs/android-sdk:35
GRADLE_VERSION=8.11.1

docker run --rm \
  -v "$PWD":/project \
  -v filament-tracker-gradle:/root/.gradle \
  -w /project \
  -e HOST_UID="$(id -u)" -e HOST_GID="$(id -g)" \
  "$IMAGE" bash -euc "
    if [ ! -x /root/.gradle/dist/gradle-$GRADLE_VERSION/bin/gradle ]; then
      mkdir -p /root/.gradle/dist
      curl -fsSL https://services.gradle.org/distributions/gradle-$GRADLE_VERSION-bin.zip -o /tmp/gradle.zip
      unzip -q /tmp/gradle.zip -d /root/.gradle/dist
    fi
    if [ ! -f /project/keystore/debug.keystore ]; then
      mkdir -p /project/keystore
      keytool -genkeypair -keystore /project/keystore/debug.keystore -storepass android -alias androiddebugkey \
        -keypass android -keyalg RSA -keysize 2048 -validity 10000 -dname 'CN=Filament Tracker,O=Android,C=US' >/dev/null
    fi
    /root/.gradle/dist/gradle-$GRADLE_VERSION/bin/gradle --no-daemon -q assembleDebug
    \$(ls -d /opt/android-sdk-linux/build-tools/*/ | tail -1)apksigner verify --print-certs app/build/outputs/apk/debug/app-debug.apk | grep 'SHA-256'
    chown -R \$HOST_UID:\$HOST_GID /project/keystore
    chown -R \$HOST_UID:\$HOST_GID /project/app/build /project/.gradle /project/.kotlin 2>/dev/null || true
  "

mkdir -p ../dist
cp app/build/outputs/apk/debug/app-debug.apk ../dist/filament-tracker.apk
echo "APK: $(cd ../dist && pwd)/filament-tracker.apk"
