#!/bin/bash
# Copyright (c) 2026 Qualcomm Technologies, Inc. All rights reserved.
# SPDX-License-Identifier: BSD-3-Clause-Clear
#
# Copy stdin to stdout and record each LAVA_RESULT record with lava-test-case.
#
# The deployed LAVA (2026.07) crashes on parse patterns with an optional
# measurement group, so results are recorded explicitly. The records stay in
# the log because report_lava_results.py reads them from there. lava-test-case
# only exists on the DUT, not inside the container that prints the records.

set -uo pipefail
export LC_ALL=C

record='^LAVA_RESULT test_case_id=([^[:space:]]+)( measurement=([^[:space:]]+) units=([^[:space:]]+))? result=(pass|fail) record_end=1$'
recorded=0
malformed=0

if ! command -v lava-test-case >/dev/null; then
	echo "lava-result-relay: FAILURE (0 records) -- lava-test-case not found" >&2
	cat
	exit 1
fi

while IFS= read -r line || [[ -n "$line" ]]; do
	printf '%s\n' "$line"
	line=${line%$'\r'}
	[[ "$line" == "LAVA_RESULT "* ]] || continue
	if [[ ! "$line" =~ $record ]]; then
		echo "lava-result-relay: malformed record: $line" >&2
		malformed=$((malformed + 1))
		continue
	fi
	args=("${BASH_REMATCH[1]}" --result "${BASH_REMATCH[5]}")
	if [[ -n "${BASH_REMATCH[2]}" ]]; then
		args+=(--measurement "${BASH_REMATCH[3]}" --units "${BASH_REMATCH[4]}")
	fi
	if lava-test-case "${args[@]}"; then
		recorded=$((recorded + 1))
	else
		echo "lava-result-relay: lava-test-case failed for ${BASH_REMATCH[1]}" >&2
		malformed=$((malformed + 1))
	fi
done

if ((malformed > 0)); then
	echo "lava-result-relay: FAILURE ($recorded records) -- $malformed not recorded" >&2
	exit 1
fi
echo "lava-result-relay: SUCCESS ($recorded records)" >&2
