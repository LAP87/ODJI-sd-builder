#!/bin/sh
# Build the ODJI DVR on-device tools with an Android NDK (aarch64, API 28).
# Set CC to override the compiler, or ANDROID_NDK_HOME / ANDROID_NDK / ANDROID_HOME.
set -eu
ROOT="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
OUT="${OUT:-$ROOT/build}"

if [ -z "${CC:-}" ]; then
    NDK="${ANDROID_NDK_HOME:-${ANDROID_NDK:-}}"
    if [ -z "$NDK" ] && [ -n "${ANDROID_HOME:-}" ]; then
        for d in "$ANDROID_HOME"/ndk/*; do
            [ -d "$d" ] && NDK="$d"
        done
    fi
    if [ -n "$NDK" ] && [ -d "$NDK/toolchains/llvm/prebuilt" ]; then
        for pre in "$NDK"/toolchains/llvm/prebuilt/*; do
            for cand in "$pre/bin/aarch64-linux-android28-clang" "$pre/bin/aarch64-linux-android28-clang.cmd"; do
                if [ -x "$cand" ]; then
                    CC="$cand"
                    break 2
                fi
            done
        done
    fi
fi
if [ -z "${CC:-}" ]; then
    echo "error: Android NDK clang not found; set ANDROID_NDK_HOME or CC" >&2
    exit 2
fi

mkdir -p "$OUT"
"$CC" -O2 -Wall -Wextra -o "$OUT/odji-dvrctl" "$ROOT/odji-dvrctl.c" -ldl
"$CC" -O2 -Wall -Wextra -fPIC -fvisibility=hidden -shared \
    -o "$OUT/odji-dvr-hook.so" "$ROOT/odji-dvr-hook.c" -ldl -llog
if command -v file >/dev/null 2>&1; then file "$OUT/odji-dvrctl" "$OUT/odji-dvr-hook.so"; fi
if command -v readelf >/dev/null 2>&1; then
    readelf -d "$OUT/odji-dvrctl" | grep NEEDED || true
    readelf -d "$OUT/odji-dvr-hook.so" | grep NEEDED || true
fi
echo "built $OUT/odji-dvrctl and $OUT/odji-dvr-hook.so"
