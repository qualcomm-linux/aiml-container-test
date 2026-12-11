#!/usr/bin/env bash
# Copyright (c) 2026 Qualcomm Technologies, Inc. All rights reserved.
# SPDX-License-Identifier: BSD-3-Clause-Clear
#
# Run llama.cpp inference benchmarks on the DUT and report LAVA results.
#
# Expects the install tree produced by build-llamacpp.sh next to this script
# (or in LLAMACPP_DIR) and downloads a pinned GGUF model before benchmarking
# each requested backend with llama-bench.

set -uo pipefail

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
LLAMACPP_DIR="${LLAMACPP_DIR:-$SCRIPT_DIR/llama.cpp}"
BUILD_INFO="${BUILD_INFO:-$SCRIPT_DIR/BUILD_INFO}"
MODEL_DIR="${MODEL_DIR:-/var/tmp/llamacpp-models}"
MODEL_NAME="${MODEL_NAME:-Llama-3.2-1B-Instruct-Q4_0.gguf}"
MODEL_URL="${MODEL_URL:-https://huggingface.co/bartowski/Llama-3.2-1B-Instruct-GGUF/resolve/067b946cf014b7c697f3654f621d577a3e3afd1c/Llama-3.2-1B-Instruct-Q4_0.gguf}"
MODEL_SHA256="${MODEL_SHA256:-fa0390e7c043f89ae1847bd6682d748041a99d4ef3de0e0b27d33b6af97a8be8}"
BACKENDS="${BACKENDS:-cpu htp0}"
BENCH_PROMPT_TOKENS="${BENCH_PROMPT_TOKENS:-512}"
BENCH_GEN_TOKENS="${BENCH_GEN_TOKENS:-128}"
BENCH_REPETITIONS="${BENCH_REPETITIONS:-3}"
BENCH_TIMEOUT="${BENCH_TIMEOUT:-1200}"
DEV_ROOT="${DEV_ROOT:-/dev}"
SYS_ROOT="${SYS_ROOT:-/sys}"
GROW_ROOTFS="${GROW_ROOTFS:-1}"

failures=0

emit_pass()
{
	local test_case_id=$1
	local measurement=${2:-}
	local units=${3:-}

	if [[ -n "$measurement" ]]; then
		printf \
			'LAVA_RESULT test_case_id=%s measurement=%s units=%s result=pass record_end=1\n' \
			"$test_case_id" "$measurement" "$units"
	else
		printf 'LAVA_RESULT test_case_id=%s result=pass record_end=1\n' \
			"$test_case_id"
	fi
}

emit_failure()
{
	local test_case_id=$1

	printf 'LAVA_RESULT test_case_id=%s result=fail record_end=1\n' "$test_case_id"
	failures=$((failures + 1))
}

bench_case_ids()
{
	local backend=$1

	printf 'llamacpp-bench-%s-pp%s\n' "$backend" "$BENCH_PROMPT_TOKENS"
	printf 'llamacpp-bench-%s-tg%s\n' "$backend" "$BENCH_GEN_TOKENS"
}

fail_bench_cases()
{
	local backend=$1
	local test_case_id

	while IFS= read -r test_case_id; do
		emit_failure "$test_case_id"
	done < <(bench_case_ids "$backend")
}

print_provenance()
{
	local model=unknown

	if [[ -r "$SYS_ROOT/firmware/devicetree/base/model" ]]; then
		model=$(tr -d '\0' <"$SYS_ROOT/firmware/devicetree/base/model")
	fi
	printf 'LLAMACPP_PROVENANCE kernel=%s\n' "$(uname -r)"
	printf 'LLAMACPP_PROVENANCE machine=%q\n' "$model"
	if [[ -r "$BUILD_INFO" ]]; then
		sed 's/^/LLAMACPP_PROVENANCE /' "$BUILD_INFO"
	fi
	printf 'LLAMACPP_PROVENANCE model=%s sha256=%s\n' "$MODEL_NAME" "$MODEL_SHA256"
}

grow_rootfs()
{
	# QDL starts tests before the asynchronous first-boot resize necessarily
	# finishes, and the model needs the expanded filesystem.
	if [[ "$GROW_ROOTFS" == 1 ]] &&
		systemctl cat debos-grow-rootfs.service >/dev/null 2>&1; then
		systemctl start debos-grow-rootfs.service ||
			echo "WARNING: debos-grow-rootfs.service failed" >&2
	fi
	df -h "$(dirname "$MODEL_DIR")" || true
}

npu_preflight()
{
	local remoteproc name state found_cdsp=0 ok=1

	for remoteproc in "$SYS_ROOT"/class/remoteproc/remoteproc*; do
		[[ -r "$remoteproc/name" ]] || continue
		name=$(<"$remoteproc/name")
		state=$(<"$remoteproc/state")
		printf 'LLAMACPP_REMOTEPROC %s name=%s state=%s\n' \
			"$(basename "$remoteproc")" "$name" "$state"
		if [[ "$name" == *cdsp* ]]; then
			found_cdsp=1
			[[ "$state" == running ]] || ok=0
		fi
	done
	if (( ! found_cdsp )); then
		echo "NPU preflight: no CDSP remoteproc found" >&2
		ok=0
	fi
	if ! compgen -G "$DEV_ROOT/fastrpc-cdsp*" >/dev/null; then
		echo "NPU preflight: no $DEV_ROOT/fastrpc-cdsp* device node" >&2
		ok=0
	fi
	if (( ok )); then
		emit_pass llamacpp-npu-preflight
	else
		emit_failure llamacpp-npu-preflight
	fi
}

fetch_model()
{
	local model_path="$MODEL_DIR/$MODEL_NAME"
	local partial="$model_path.partial"

	mkdir -p "$MODEL_DIR" || return 1
	if [[ -f "$model_path" ]] &&
		printf '%s  %s\n' "$MODEL_SHA256" "$model_path" |
		sha256sum -c - >/dev/null 2>&1; then
		return 0
	fi
	rm -f "$model_path" "$partial"
	if command -v wget >/dev/null; then
		wget --no-verbose --tries=3 --timeout=60 -O "$partial" "$MODEL_URL" ||
			return 1
	else
		curl --fail --location --retry 3 --silent --show-error \
			--output "$partial" "$MODEL_URL" || return 1
	fi
	printf '%s  %s\n' "$MODEL_SHA256" "$partial" | sha256sum -c - || return 1
	mv "$partial" "$model_path"
}

# Print "<test>\t<avg_ts>\t<stddev_ts>" for each llama-bench JSON entry.
parse_bench_json()
{
	python3 -c '
import json
import math
import sys

for entry in json.load(sys.stdin):
    n_prompt = int(entry["n_prompt"])
    n_gen = int(entry["n_gen"])
    if n_prompt > 0 and n_gen == 0:
        name = f"pp{n_prompt}"
    elif n_gen > 0 and n_prompt == 0:
        name = f"tg{n_gen}"
    else:
        name = f"pp{n_prompt}+tg{n_gen}"
    avg = float(entry["avg_ts"])
    stddev = float(entry["stddev_ts"])
    if not math.isfinite(avg) or avg <= 0:
        raise SystemExit(f"invalid avg_ts for {name}: {avg}")
    print(f"{name}\t{avg:.3f}\t{stddev:.3f}")
'
}

run_bench()
{
	local backend=$1
	local model_path=$2
	local output="$WORK_DIR/bench-$backend.json"
	local parsed="$WORK_DIR/bench-$backend.tsv"
	local -a device_args
	local test_case_id name avg stddev status

	case "$backend" in
		cpu) device_args=(--device none -ngl 0) ;;
		htp0) device_args=(--device HTP0 -ngl 99) ;;
		*)
			echo "ERROR: unsupported backend: $backend" >&2
			fail_bench_cases "$backend"
			return
			;;
	esac

	printf '\n=== llama-bench backend=%s ===\n' "$backend"
	LD_LIBRARY_PATH="$LLAMACPP_DIR/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}" \
		ADSP_LIBRARY_PATH="$LLAMACPP_DIR/lib" \
		timeout "$BENCH_TIMEOUT" \
		"$LLAMACPP_DIR/bin/llama-bench" \
		-m "$model_path" \
		-p "$BENCH_PROMPT_TOKENS" \
		-n "$BENCH_GEN_TOKENS" \
		-r "$BENCH_REPETITIONS" \
		"${device_args[@]}" \
		-o json >"$output"
	status=$?
	cat "$output"
	if (( status != 0 )) || ! parse_bench_json <"$output" >"$parsed"; then
		echo "llama-bench backend=$backend failed (exit $status)" >&2
		fail_bench_cases "$backend"
		return
	fi

	while IFS= read -r test_case_id; do
		name=${test_case_id##*-}
		avg=$(awk -F '\t' -v name="$name" '$1 == name { print $2; exit }' "$parsed")
		stddev=$(awk -F '\t' -v name="$name" '$1 == name { print $3; exit }' "$parsed")
		if [[ -z "$avg" ]]; then
			echo "llama-bench backend=$backend produced no $name result" >&2
			emit_failure "$test_case_id"
			continue
		fi
		printf 'LLAMACPP_BENCH test_case_id=%s avg_ts=%s stddev_ts=%s\n' \
			"$test_case_id" "$avg" "$stddev"
		emit_pass "$test_case_id" "$avg" t/s
	done < <(bench_case_ids "$backend")
}

WORK_DIR=$(mktemp -d)
trap 'rm -rf "$WORK_DIR"' EXIT

print_provenance
grow_rootfs
npu_preflight

if fetch_model; then
	emit_pass llamacpp-model-fetch
	for backend in $BACKENDS; do
		run_bench "$backend" "$MODEL_DIR/$MODEL_NAME"
	done
else
	emit_failure llamacpp-model-fetch
	for backend in $BACKENDS; do
		fail_bench_cases "$backend"
	done
fi

if (( failures > 0 )); then
	printf '\n%d llama.cpp test(s) failed.\n' "$failures" >&2
	exit 1
fi

printf '\nAll llama.cpp tests passed.\n'
