#!/usr/bin/env bash
# Copyright (c) 2026 Qualcomm Technologies, Inc. All rights reserved.
# SPDX-License-Identifier: BSD-3-Clause-Clear
#
# Download the pinned GGUF model from model.env into a directory, reusing a
# copy that already matches its checksum.
#
# Usage: ci/llamacpp/fetch-model.sh <model-dir>

set -euo pipefail

if [[ $# -ne 1 ]]; then
	echo "usage: $0 <model-dir>" >&2
	exit 2
fi

# shellcheck source=ci/llamacpp/model.env
source "$(dirname "${BASH_SOURCE[0]}")/model.env"

model_path="$1/$MODEL_NAME"
partial="$model_path.partial"

mkdir -p "$1"
if [[ -f "$model_path" ]] &&
	printf '%s  %s\n' "$MODEL_SHA256" "$model_path" |
	sha256sum -c - >/dev/null 2>&1; then
	echo "$model_path is up to date"
	exit 0
fi

rm -f "$model_path" "$partial"
curl --fail --location --retry 3 --silent --show-error \
	--output "$partial" "$MODEL_URL"
printf '%s  %s\n' "$MODEL_SHA256" "$partial" | sha256sum -c -
mv "$partial" "$model_path"
