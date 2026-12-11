#!/usr/bin/env python3
# Copyright (c) 2026 Qualcomm Technologies, Inc. All rights reserved.
# SPDX-License-Identifier: BSD-3-Clause-Clear

import argparse
import csv
import json
import re
import sys
from pathlib import Path

SUITE_SUFFIX = "llamacpp-bench"
BENCH_CASE = re.compile(r"^llamacpp-bench-(?P<backend>[a-z0-9]+)-(?P<test>(?:pp|tg)[0-9]+)$")
BACKEND_LABELS = {"cpu": "CPU", "htp0": "NPU (HTP0)"}


def load_results(csv_path):
    results = []
    with csv_path.open(newline="", encoding="utf-8") as source:
        for row in csv.DictReader(source):
            if not row.get("suite", "").endswith(SUITE_SUFFIX):
                continue
            name = row.get("name", "")
            if not name.startswith("llamacpp-"):
                continue
            measurement = row.get("measurement") or None
            if measurement in ("None", ""):
                measurement = None
            results.append(
                {
                    "name": name,
                    "result": row.get("result", ""),
                    "measurement": float(measurement) if measurement else None,
                    "unit": row.get("unit") or None,
                }
            )
    return results


def read_key_values(path):
    values = {}
    if path and path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            key, separator, value = line.partition("=")
            if separator:
                values[key.strip()] = value.strip()
    return values


def markdown_summary(results, metadata):
    lines = ["## llama.cpp on Glymur CRD", ""]
    for key, label in (
        ("lava_job_url", "LAVA job"),
        ("llama_commit", "llama.cpp commit"),
        ("toolchain_image", "Toolchain"),
        ("qcom_run_url", "qcom-deb-images run"),
        ("suite", "Suite"),
    ):
        if metadata.get(key):
            lines.append(f"- {label}: {metadata[key]}")
    lines.append("")

    bench = {}
    tests = []
    other = []
    for result in results:
        match = BENCH_CASE.match(result["name"])
        if match is None:
            other.append(result)
            continue
        backend, test = match.group("backend"), match.group("test")
        bench.setdefault(backend, {})[test] = result
        if test not in tests:
            tests.append(test)

    if bench:
        tests.sort(key=lambda name: (name[:2] != "pp", int(name[2:])))
        lines.append("| Backend | " + " | ".join(f"{test} (t/s)" for test in tests) + " |")
        lines.append("|---|" + "---:|" * len(tests))
        for backend in sorted(bench, key=lambda name: (name != "cpu", name)):
            cells = []
            for test in tests:
                result = bench[backend].get(test)
                if result is None:
                    cells.append("–")
                elif result["result"] == "pass" and result["measurement"] is not None:
                    cells.append(f"{result['measurement']:.2f}")
                else:
                    cells.append("❌ fail")
            label = BACKEND_LABELS.get(backend, backend)
            lines.append(f"| {label} | " + " | ".join(cells) + " |")
        lines.append("")

    if other:
        lines.append("| Check | Result |")
        lines.append("|---|---|")
        for result in other:
            lines.append(f"| {result['name']} | {result['result']} |")
        lines.append("")
    if not results:
        lines.append("No llama.cpp results were reported.")
        lines.append("")
    return "\n".join(lines)


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="Summarize llama.cpp LAVA results")
    parser.add_argument("--csv", type=Path, required=True, help="LAVA job results CSV")
    parser.add_argument("--build-info", type=Path)
    parser.add_argument("--metadata", action="append", default=[], metavar="KEY=VALUE")
    parser.add_argument("--markdown", type=Path, required=True)
    parser.add_argument("--json", type=Path, required=True)
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    metadata = read_key_values(args.build_info)
    for item in args.metadata:
        key, separator, value = item.partition("=")
        if not separator:
            print(f"error: expected KEY=VALUE, got {item!r}", file=sys.stderr)
            return 2
        metadata[key] = value
    results = load_results(args.csv)
    args.markdown.write_text(markdown_summary(results, metadata), encoding="utf-8")
    args.json.write_text(
        json.dumps({"metadata": metadata, "results": results}, indent=2, sort_keys=True)
        + "\n",
        encoding="utf-8",
    )
    failed = [result["name"] for result in results if result["result"] != "pass"]
    if failed:
        print(f"failed llama.cpp tests: {', '.join(failed)}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
