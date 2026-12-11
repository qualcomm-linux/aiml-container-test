#!/usr/bin/env bash
# Copyright (c) 2026 Qualcomm Technologies, Inc. All rights reserved.
# SPDX-License-Identifier: BSD-3-Clause-Clear
#
# Cross-build llama.cpp with the Hexagon (HTP) backend for arm64 Linux using
# the Snapdragon toolchain container, and install it into a relocatable tree.
#
# Based on build-llamacpp.sh from
# https://github.com/Srinivas-Kandagatla/qcom-npu-scripts
#
# Usage: ci/llamacpp/build-llamacpp.sh <output-dir>
#
# Environment:
#   LLAMA_REPO       llama.cpp Git repository
#   LLAMA_REF        branch, tag or commit to build (default: master)
#   LLAMA_SRC        source checkout (default: <output-dir>/src)
#   TOOLCHAIN_IMAGE  Snapdragon toolchain container image
#   LLAMA_PRESET     CMake preset from docs/backend/snapdragon
#
# The toolchain image is x86_64; on other hosts Docker needs amd64 emulation.

set -euo pipefail

LLAMA_REPO="${LLAMA_REPO:-https://github.com/ggml-org/llama.cpp}"
LLAMA_REF="${LLAMA_REF:-master}"
TOOLCHAIN_IMAGE="${TOOLCHAIN_IMAGE:-ghcr.io/snapdragon-toolchain/arm64-linux:v0.8}"
LLAMA_PRESET="${LLAMA_PRESET:-arm64-linux-snapdragon-release}"
# Glymur (X Elite 2) ships a v81 CDSP; the build produces all HTP variants.
REQUIRED_HTP_ARCH="${REQUIRED_HTP_ARCH:-v81}"

if [[ $# -ne 1 ]]; then
	echo "usage: $0 <output-dir>" >&2
	exit 2
fi

for tool in docker git; do
	command -v "$tool" >/dev/null || {
		echo "ERROR: required tool not found: $tool" >&2
		exit 1
	}
done

mkdir -p "$1"
OUT_DIR=$(cd "$1" && pwd)
LLAMA_SRC="${LLAMA_SRC:-$OUT_DIR/src}"
PKG_DIR="$OUT_DIR/llama.cpp"

echo "[1/3] Fetching $LLAMA_REPO at $LLAMA_REF into $LLAMA_SRC"
if [[ ! -d "$LLAMA_SRC/.git" ]]; then
	git init --quiet "$LLAMA_SRC"
fi
git -C "$LLAMA_SRC" fetch --quiet --depth 1 "$LLAMA_REPO" "$LLAMA_REF"
git -C "$LLAMA_SRC" checkout --quiet --force --detach FETCH_HEAD
git -C "$LLAMA_SRC" clean --quiet -ffdx
LLAMA_COMMIT=$(git -C "$LLAMA_SRC" rev-parse HEAD)
echo "       llama.cpp commit: $LLAMA_COMMIT"

echo "[2/3] Building preset $LLAMA_PRESET in $TOOLCHAIN_IMAGE"
docker pull --quiet --platform linux/amd64 "$TOOLCHAIN_IMAGE"
TOOLCHAIN_DIGEST=$(docker image inspect --format '{{index .RepoDigests 0}}' \
	"$TOOLCHAIN_IMAGE" 2>/dev/null || echo "$TOOLCHAIN_IMAGE")
docker run --rm -u "$(id -u):$(id -g)" \
	--volume "$LLAMA_SRC:/workspace" \
	--platform linux/amd64 "$TOOLCHAIN_IMAGE" \
	bash -lc "
		set -e
		cd /workspace
		cp docs/backend/snapdragon/CMakeUserPresets.json .
		cmake --preset '$LLAMA_PRESET' -B build-snapdragon
		cmake --build build-snapdragon -j \$(nproc)
		cmake --install build-snapdragon --prefix pkg-snapdragon
	"

echo "[3/3] Installing into $PKG_DIR"
rm -rf "$PKG_DIR"
cp -a "$LLAMA_SRC/pkg-snapdragon" "$PKG_DIR"
rm -rf "$PKG_DIR/include" "$PKG_DIR/lib/cmake" "$PKG_DIR/lib/pkgconfig"

for required in bin/llama-bench "lib/libggml-htp-$REQUIRED_HTP_ARCH.so"; do
	if [[ ! -e "$PKG_DIR/$required" ]]; then
		echo "ERROR: build did not produce $required" >&2
		exit 1
	fi
done

{
	printf 'llama_repo=%s\n' "$LLAMA_REPO"
	printf 'llama_ref=%s\n' "$LLAMA_REF"
	printf 'llama_commit=%s\n' "$LLAMA_COMMIT"
	printf 'toolchain_image=%s\n' "$TOOLCHAIN_DIGEST"
	printf 'preset=%s\n' "$LLAMA_PRESET"
} >"$OUT_DIR/BUILD_INFO"
cat "$OUT_DIR/BUILD_INFO"
