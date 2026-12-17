#!/usr/bin/env python3
# Copyright (c) 2026 Qualcomm Technologies, Inc. All rights reserved.
# SPDX-License-Identifier: BSD-3-Clause-Clear

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

REPOSITORY = Path(__file__).parents[2]
SCRIPT = REPOSITORY / "ci/soc-perf-lock.sh"


class SocPerfLockTest(unittest.TestCase):
    def setUp(self):
        temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(temporary_directory.cleanup)
        self.root = Path(temporary_directory.name)
        self.sys = self.root / "sys"
        self.bin_dir = self.root / "bin"
        self.bin_dir.mkdir()
        cpu = self.sys / "devices/system/cpu"
        for policy, frequency in (("policy0", "1800000"), ("policy4", "2400000")):
            self.write(
                cpu / "cpufreq" / policy,
                scaling_available_governors="schedutil performance",
                scaling_governor="schedutil",
                scaling_min_freq="300000",
                scaling_max_freq=frequency,
                scaling_cur_freq=frequency,
            )
        for index in range(2):
            for state, name in enumerate(("WFI", "cluster sleep")):
                self.write(
                    cpu / f"cpu{index}/cpuidle/state{state}",
                    disable="0",
                    name=name,
                )
        self.write(
            self.sys / "class/devfreq/3d00000.gpu",
            available_governors="simple_ondemand performance",
            available_frequencies="180000000 355000000 600000000",
            governor="simple_ondemand",
            min_freq="180000000",
            max_freq="600000000",
            cur_freq="355000000",
        )
        self.write(
            self.sys / "class/devfreq/soc:bwmon",
            available_governors="performance",
            governor="bw_hwmon",
            min_freq="200000",
            max_freq="1200000",
            cur_freq="762000",
        )
        self.ddr_node = self.sys / "kernel/debug/qcom_aoss/ddr_frequency_mhz"
        self.ddr_node.parent.mkdir(parents=True)
        self.ddr_node.write_text("", encoding="utf-8")

    @staticmethod
    def write(directory, **files):
        directory.mkdir(parents=True, exist_ok=True)
        for name, value in files.items():
            (directory / name).write_text(value + "\n", encoding="utf-8")

    def run_lock(self, **environment):
        result = subprocess.run(
            ["bash", str(SCRIPT)],
            capture_output=True,
            text=True,
            env={
                **os.environ,
                "SYS_ROOT": str(self.sys),
                "PATH": os.pathsep.join([str(self.bin_dir), "/usr/bin", "/bin"]),
                **environment,
            },
            check=False,
        )
        records = [
            line for line in result.stdout.splitlines() if line.startswith("AIML_PERF_LOCK ")
        ]
        self.assertEqual(len(records), 1, result.stdout)
        fields = dict(token.split("=", 1) for token in records[0].split()[1:])
        return result, fields

    def read(self, path):
        return (self.sys / path).read_text(encoding="utf-8").strip()

    def test_locks_cpu_idle_and_gpu_and_records_read_back(self):
        result, fields = self.run_lock()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("soc-perf-lock: SUCCESS (profile 1)", result.stderr)
        self.assertEqual(fields["status"], "locked")
        self.assertEqual(
            fields["cpufreq"],
            "policy0:performance:300000-1800000:1800000,"
            "policy4:performance:300000-2400000:2400000",
        )
        self.assertEqual(fields["cpuidle_disabled"], "4/4")
        self.assertEqual(fields["cpuidle_states"], "WFI,cluster_sleep")
        self.assertEqual(
            fields["devfreq"],
            "3d00000.gpu:performance:180000000-600000000:355000000,"
            "soc:bwmon:bw_hwmon:200000-1200000:762000",
        )
        self.assertEqual(fields["ddr_mhz"], "not-requested")
        self.assertEqual(fields["cdsp_mhz"], "not-requested")
        self.assertEqual(self.read("devices/system/cpu/cpu1/cpuidle/state1/disable"), "1")
        self.assertEqual(self.read("class/devfreq/soc:bwmon/governor"), "bw_hwmon")

    def test_gpu_without_performance_governor_is_pinned_to_its_top_frequency(self):
        gpu = self.sys / "class/devfreq/3d00000.gpu"
        self.write(
            gpu,
            available_governors="simple_ondemand",
            available_frequencies="600000000 355000000 180000000",
            max_freq="355000000",
        )

        result, fields = self.run_lock()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(fields["status"], "locked")
        self.assertIn(
            "3d00000.gpu:simple_ondemand:600000000-600000000:", fields["devfreq"]
        )

    def test_gpu_without_governor_or_frequencies_is_partial(self):
        self.write(
            self.sys / "class/devfreq/3d00000.gpu",
            available_governors="simple_ondemand",
            available_frequencies="",
        )

        result, fields = self.run_lock()

        self.assertEqual(result.returncode, 1)
        self.assertEqual(fields["status"], "partial")
        self.assertIn("neither a performance governor", result.stderr)

    def test_missing_performance_governor_is_partial(self):
        self.write(
            self.sys / "devices/system/cpu/cpufreq/policy4",
            scaling_available_governors="schedutil",
        )

        result, fields = self.run_lock()

        self.assertEqual(result.returncode, 1)
        self.assertEqual(fields["status"], "partial")
        self.assertIn("policy4:schedutil:", fields["cpufreq"])
        self.assertIn("soc-perf-lock: FAILURE (profile 1)", result.stderr)

    def test_requested_ddr_frequency_is_written(self):
        result, fields = self.run_lock(PERF_LOCK_DDR_MHZ="3196")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(fields["ddr_mhz"], "3196:accepted")
        self.assertEqual(self.ddr_node.read_text(encoding="utf-8"), "3196\n")

    def test_invalid_ddr_frequency_is_partial(self):
        result, fields = self.run_lock(PERF_LOCK_DDR_MHZ="fast")

        self.assertEqual(result.returncode, 1)
        self.assertEqual(fields["ddr_mhz"], "fast:failed")

    def test_cdsp_clocks_without_sysmon_are_partial(self):
        result, fields = self.run_lock(PERF_LOCK_CDSP_CLOCKS="1500:3200:3200")

        self.assertEqual(result.returncode, 1)
        self.assertEqual(fields["cdsp_mhz"], "1500:3200:3200:failed")
        self.assertIn("sysMonAppLE not found", result.stderr)

    def test_cdsp_clocks_and_dcvs_are_set_with_sysmon(self):
        calls = self.root / "sysmon-calls"
        sysmon = self.bin_dir / "sysMonAppLE"
        sysmon.write_text(
            f"#!/bin/bash\nprintf '%s\\n' \"$*\" >>{calls}\n", encoding="utf-8"
        )
        sysmon.chmod(0o755)

        result, fields = self.run_lock(PERF_LOCK_CDSP_CLOCKS="1500:3200:3200")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(fields["cdsp_mhz"], "1500:3200:3200:dcvs-off:accepted")
        self.assertEqual(
            calls.read_text(encoding="utf-8").splitlines(),
            [
                "clocks set --q6 cdsp --coreClock 1500 --busClock 3200 --dmaBusClock 3200",
                "dcvs disable --q6 cdsp",
            ],
        )


if __name__ == "__main__":
    unittest.main()
