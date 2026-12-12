#!/usr/bin/env bash
# Copyright (c) 2026 Qualcomm Technologies, Inc. All rights reserved.
# SPDX-License-Identifier: BSD-3-Clause-Clear
#
# Run llama.cpp inference benchmarks on the DUT and report LAVA results.
#
# Expects the install tree produced by build-llamacpp.sh and the pinned GGUF
# model next to this script (the DUT may have no network access), then
# benchmarks each requested backend with llama-bench.
#
# Results are printed as LAVA_RESULT lines and, inside LAVA, also recorded with
# lava-test-case: the deployed LAVA cannot parse result patterns whose
# measurement group is optional.

set -uo pipefail

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
LLAMACPP_DIR="${LLAMACPP_DIR:-$SCRIPT_DIR/llama.cpp}"
BUILD_INFO="${BUILD_INFO:-$SCRIPT_DIR/BUILD_INFO}"
MODEL_DIR="${MODEL_DIR:-$SCRIPT_DIR/models}"
MODEL_ENV="${MODEL_ENV:-$SCRIPT_DIR/model.env}"
if [[ -z "${MODEL_NAME:-}" || -z "${MODEL_SHA256:-}" ]]; then
	# shellcheck source=ci/llamacpp/model.env
	source "$MODEL_ENV"
fi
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
		lava_test_case "$test_case_id" --result pass \
			--measurement "$measurement" --units "$units"
	else
		printf 'LAVA_RESULT test_case_id=%s result=pass record_end=1\n' \
			"$test_case_id"
		lava_test_case "$test_case_id" --result pass
	fi
}

emit_failure()
{
	local test_case_id=$1

	printf 'LAVA_RESULT test_case_id=%s result=fail record_end=1\n' "$test_case_id"
	lava_test_case "$test_case_id" --result fail
	failures=$((failures + 1))
}

lava_test_case()
{
	if command -v lava-test-case >/dev/null; then
		lava-test-case "$@"
	fi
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

check_model()
{
	local model_path="$MODEL_DIR/$MODEL_NAME"

	if [[ ! -f "$model_path" ]]; then
		echo "model not found: $model_path" >&2
		return 1
	fi
	printf '%s  %s\n' "$MODEL_SHA256" "$model_path" | sha256sum -c -
}

# Print "<test>\t<median_ts>\t<avg_ts>\t<stddev_ts>" for each llama-bench
# JSON entry. The median is reported because the first repetition is often
# much slower than the others.
parse_bench_json()
{
	python3 -c '
import json
import math
import statistics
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
    samples = [float(sample) for sample in entry.get("samples_ts") or [avg]]
    median = statistics.median(samples)
    if not all(math.isfinite(value) and value > 0 for value in [avg, median]):
        raise SystemExit(f"invalid rate for {name}: avg={avg} median={median}")
    print(f"{name}\t{median:.3f}\t{avg:.3f}\t{stddev:.3f}")
'
}

run_bench()
{
	local backend=$1
	local model_path=$2
	local output="$WORK_DIR/bench-$backend.json"
	local parsed="$WORK_DIR/bench-$backend.tsv"
	local -a device_args
	local test_case_id name median avg stddev status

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
	LD_LIBRARY_PATH="$WORK_DIR/lib:$LLAMACPP_DIR/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}" \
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
		median=$(awk -F '\t' -v name="$name" '$1 == name { print $2; exit }' "$parsed")
		avg=$(awk -F '\t' -v name="$name" '$1 == name { print $3; exit }' "$parsed")
		stddev=$(awk -F '\t' -v name="$name" '$1 == name { print $4; exit }' "$parsed")
		if [[ -z "$median" ]]; then
			echo "llama-bench backend=$backend produced no $name result" >&2
			emit_failure "$test_case_id"
			continue
		fi
		printf 'LLAMACPP_BENCH test_case_id=%s median_ts=%s avg_ts=%s stddev_ts=%s\n' \
			"$test_case_id" "$median" "$avg" "$stddev"
		emit_pass "$test_case_id" "$median" t/s
	done < <(bench_case_ids "$backend")
}

# ggml-hexagon dlopen()s the unversioned libcdsprpc.so, which Debian only
# ships in the -dev package; point it at the runtime library instead.
link_fastrpc_library()
{
	local library=${FASTRPC_LIB:-}

	if [[ -z "$library" ]]; then
		library=$(/sbin/ldconfig -p 2>/dev/null |
			awk '$1 ~ /^libcdsprpc\.so/ { print $NF; exit }')
	fi
	if [[ -z "$library" ]]; then
		library=$(compgen -G '/usr/lib/*/libcdsprpc.so*' | head -n1)
	fi
	if [[ -z "$library" || ! -e "$library" ]]; then
		echo "WARNING: libcdsprpc not found; the HTP backend will be unavailable" >&2
		return
	fi
	printf 'LLAMACPP_FASTRPC library=%s\n' "$library"
	ln -sf "$library" "$WORK_DIR/lib/libcdsprpc.so"
}

WORK_DIR=$(mktemp -d)
trap 'rm -rf "$WORK_DIR"' EXIT
mkdir -p "$WORK_DIR/lib"

print_provenance
grow_rootfs
npu_preflight
link_fastrpc_library

if check_model; then
	emit_pass llamacpp-model-check
	for backend in $BACKENDS; do
		run_bench "$backend" "$MODEL_DIR/$MODEL_NAME"
	done
else
	emit_failure llamacpp-model-check
	for backend in $BACKENDS; do
		fail_bench_cases "$backend"
	done
fi

if (( failures > 0 )); then
	printf '\n%d llama.cpp test(s) failed.\n' "$failures" >&2
	exit 1
fi

printf '\nAll llama.cpp tests passed.\n'
