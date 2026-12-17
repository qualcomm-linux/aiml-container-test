#!/bin/bash
# Copyright (c) 2026 Qualcomm Technologies, Inc. All rights reserved.
# SPDX-License-Identifier: BSD-3-Clause-Clear
#
# Pin DUT clocks before benchmarking and print one AIML_PERF_LOCK record of
# what was requested and read back, so reports compare only like with like.
#
# Generic CPU and GPU settings apply to every board. DDR and CDSP clocks are
# SoC specific, so they are only set when the LAVA job passes values:
#   PERF_LOCK_DDR_MHZ         qcom_aoss fixed DDR frequency
#   PERF_LOCK_CDSP_CLOCKS     core:bus:dma-bus MHz, via sysMonAppLE; also
#                             disables CDSP DCVS
# Must run on the DUT host: containers see a read-only /sys.

set -uo pipefail
export LC_ALL=C

PROFILE=1
SYS_ROOT=${SYS_ROOT:-/sys}
DEBUGFS=${DEBUGFS:-$SYS_ROOT/kernel/debug}
PERF_LOCK_DDR_MHZ=${PERF_LOCK_DDR_MHZ:-}
PERF_LOCK_CDSP_CLOCKS=${PERF_LOCK_CDSP_CLOCKS:-}

errors=()

error()
{
	echo "soc-perf-lock: $*" >&2
	errors+=("$1")
}

# Write and read back; sysfs can silently clamp or ignore values.
write_checked()
{
	local path=$1 value=$2 actual

	if ! printf '%s\n' "$value" 2>/dev/null >"$path"; then
		error "cannot write $value to $path"
		return 1
	fi
	actual=$(<"$path") || actual=
	if [[ "$actual" != "$value" ]]; then
		error "$path is '$actual' after writing '$value'"
		return 1
	fi
}

join()
{
	local out

	(($#)) || { printf none; return; }
	printf -v out '%s,' "$@"
	printf '%s' "${out%,}"
}

lock_cpufreq()
{
	local policy name governors

	for policy in "$SYS_ROOT"/devices/system/cpu/cpufreq/policy*; do
		[[ -d "$policy" ]] || continue
		name=${policy##*/}
		governors=$(<"$policy/scaling_available_governors") || governors=
		if [[ " $governors " != *" performance "* ]]; then
			error "$name has no performance governor"
		else
			write_checked "$policy/scaling_governor" performance
		fi
		cpufreq+=("$name:$(<"$policy/scaling_governor"):$(<"$policy/scaling_min_freq")-$(<"$policy/scaling_max_freq"):$(<"$policy/scaling_cur_freq")")
	done
	((${#cpufreq[@]})) || error "no cpufreq policies"
}

# Disabling every state leaves only the WFI fallback, removing wake-up latency
# from the measurements; Srinivas' set-perf.sh does the same.
lock_cpuidle()
{
	local state label

	for state in "$SYS_ROOT"/devices/system/cpu/cpu[0-9]*/cpuidle/state[0-9]*; do
		[[ -f "$state/disable" ]] || continue
		cpuidle_total=$((cpuidle_total + 1))
		write_checked "$state/disable" 1 && cpuidle_disabled=$((cpuidle_disabled + 1))
		label=$(<"$state/name") || label=unknown
		label=${label//[^A-Za-z0-9_.-]/_}
		[[ " ${cpuidle_names[*]:-} " == *" $label "* ]] || cpuidle_names+=("$label")
	done
}

# Kernels without the performance governor still honour a min_freq floor;
# raise max_freq first so the floor is not clamped to a lowered ceiling.
pin_devfreq_max()
{
	local device=$1 name=$2 frequency top=0

	for frequency in $(<"$device/available_frequencies"); do
		[[ "$frequency" =~ ^[0-9]+$ ]] && ((frequency > top)) && top=$frequency
	done
	if ((top == 0)); then
		error "$name has neither a performance governor nor available frequencies"
		return
	fi
	write_checked "$device/max_freq" "$top" && write_checked "$device/min_freq" "$top"
}

# Only GPUs are pinned; other devfreq devices (storage, buses) are just reported.
lock_devfreq()
{
	local device name governors

	for device in "$SYS_ROOT"/class/devfreq/*; do
		[[ -e "$device/governor" ]] || continue
		name=${device##*/}
		if [[ "$name" == *gpu* ]]; then
			governors=$(<"$device/available_governors") || governors=
			if [[ " $governors " == *" performance "* ]]; then
				write_checked "$device/governor" performance
			else
				pin_devfreq_max "$device" "$name"
			fi
		fi
		devfreq+=("$name:$(<"$device/governor"):$(<"$device/min_freq")-$(<"$device/max_freq"):$(<"$device/cur_freq")")
	done
}

lock_ddr()
{
	local node="$DEBUGFS/qcom_aoss/ddr_frequency_mhz"

	[[ -n "$PERF_LOCK_DDR_MHZ" ]] || return
	ddr="$PERF_LOCK_DDR_MHZ:failed"
	if [[ ! "$PERF_LOCK_DDR_MHZ" =~ ^[1-9][0-9]*$ ]]; then
		error "invalid PERF_LOCK_DDR_MHZ '$PERF_LOCK_DDR_MHZ'"
		return
	fi
	if [[ ! -e "$node" ]] && ! mountpoint -q "$DEBUGFS"; then
		mount -t debugfs none "$DEBUGFS" 2>/dev/null
	fi
	# Write-only node: success means AOSS accepted the vote, nothing more.
	if [[ -e "$node" ]] && printf '%s\n' "$PERF_LOCK_DDR_MHZ" 2>/dev/null >"$node"; then
		ddr="$PERF_LOCK_DDR_MHZ:accepted"
	else
		error "cannot request DDR $PERF_LOCK_DDR_MHZ MHz via $node"
	fi
}

lock_cdsp()
{
	local core bus dma

	[[ -n "$PERF_LOCK_CDSP_CLOCKS" ]] || return
	cdsp="$PERF_LOCK_CDSP_CLOCKS:failed"
	if [[ ! "$PERF_LOCK_CDSP_CLOCKS" =~ ^([1-9][0-9]*):([1-9][0-9]*):([1-9][0-9]*)$ ]]; then
		error "invalid PERF_LOCK_CDSP_CLOCKS '$PERF_LOCK_CDSP_CLOCKS'"
		return
	fi
	core=${BASH_REMATCH[1]} bus=${BASH_REMATCH[2]} dma=${BASH_REMATCH[3]}
	if ! command -v sysMonAppLE >/dev/null; then
		error "sysMonAppLE not found"
		return
	fi
	if sysMonAppLE clocks set --q6 cdsp --coreClock "$core" --busClock "$bus" --dmaBusClock "$dma" &&
		sysMonAppLE dcvs disable --q6 cdsp; then
		cdsp="$PERF_LOCK_CDSP_CLOCKS:dcvs-off:accepted"
	else
		error "sysMonAppLE could not set CDSP clocks"
	fi
}

cpufreq=()
devfreq=()
cpuidle_names=()
cpuidle_total=0
cpuidle_disabled=0
ddr=not-requested
cdsp=not-requested

lock_cpufreq
lock_cpuidle
lock_devfreq
lock_ddr
lock_cdsp

status=locked
((${#errors[@]} == 0)) || status=partial
printf 'AIML_PERF_LOCK profile=%s status=%s cpufreq=%s cpuidle_disabled=%s/%s cpuidle_states=%s devfreq=%s ddr_mhz=%s cdsp_mhz=%s\n' \
	"$PROFILE" "$status" "$(join "${cpufreq[@]}")" \
	"$cpuidle_disabled" "$cpuidle_total" "$(join "${cpuidle_names[@]}")" \
	"$(join "${devfreq[@]}")" "$ddr" "$cdsp"

if [[ "$status" != locked ]]; then
	echo "soc-perf-lock: FAILURE (profile $PROFILE) -- ${#errors[@]} setting(s) not applied" >&2
	exit 1
fi
echo "soc-perf-lock: SUCCESS (profile $PROFILE)" >&2
