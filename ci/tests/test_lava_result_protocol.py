#!/usr/bin/env python3
# Copyright (c) 2026 Qualcomm Technologies, Inc. All rights reserved.
# SPDX-License-Identifier: BSD-3-Clause-Clear

import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml

REPOSITORY = Path(__file__).parents[2]
TEST_DEFINITION = REPOSITORY / "ci/test-definitions/aiml-container-smoke.yaml"
RELAY = REPOSITORY / "ci/lava-result-relay.sh"
RUN_TFLITE = REPOSITORY / "run-tflite.sh"

PASS_RECORD = (
    "LAVA_RESULT test_case_id=tflite-benchmark-cdsp "
    "measurement=0.986403 units=ms result=pass record_end=1"
)
FAIL_RECORD = "LAVA_RESULT test_case_id=tflite-benchmark-cdsp result=fail record_end=1"


class LavaResultProtocolTest(unittest.TestCase):
    def setUp(self):
        temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(temporary_directory.cleanup)
        self.root = Path(temporary_directory.name)
        self.bin_dir = self.root / "bin"
        self.bin_dir.mkdir()
        self.calls = self.root / "calls"
        fake = self.bin_dir / "lava-test-case"
        fake.write_text(
            '#!/bin/bash\nprintf \'%s\\n\' "$*" >>"$CALLS"\n', encoding="utf-8"
        )
        fake.chmod(0o755)

    def relay(self, text, with_lava_test_case=True):
        path = [str(self.bin_dir)] if with_lava_test_case else []
        environment = {
            **os.environ,
            "CALLS": str(self.calls),
            "PATH": os.pathsep.join(path + ["/usr/bin", "/bin"]),
        }
        # Bytes, because text mode would translate the \r the relay must keep.
        result = subprocess.run(
            ["bash", str(RELAY)],
            input=text.encode(),
            capture_output=True,
            env=environment,
            check=False,
        )
        result.stdout = result.stdout.decode()
        result.stderr = result.stderr.decode()
        calls = (
            self.calls.read_text(encoding="utf-8").splitlines()
            if self.calls.exists()
            else []
        )
        return result, calls

    def test_definition_has_no_parse_pattern(self):
        # LAVA 2026.07 raises TypeError on float(None) when an optional
        # measurement group is unmatched, aborting the whole test shell.
        definition = yaml.safe_load(TEST_DEFINITION.read_text(encoding="utf-8"))

        self.assertNotIn("parse", definition)
        self.assertIn("bash ./lava-result-relay.sh", definition["run"]["steps"][0])

    def test_pass_record_is_recorded_with_measurement(self):
        result, calls = self.relay(PASS_RECORD + "\n")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            calls,
            ["tflite-benchmark-cdsp --result pass --measurement 0.986403 --units ms"],
        )
        self.assertIn("lava-result-relay: SUCCESS (1 records)", result.stderr)

    def test_failure_record_is_recorded_without_measurement(self):
        result, calls = self.relay(FAIL_RECORD + "\n")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls, ["tflite-benchmark-cdsp --result fail"])

    def test_output_is_passed_through_unchanged(self):
        text = "label_image output\n" + PASS_RECORD + "\r\n" + FAIL_RECORD
        result, calls = self.relay(text)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, text + "\n")
        self.assertEqual(len(calls), 2)

    def test_truncated_records_fail_instead_of_being_recorded(self):
        for length in range(len("LAVA_RESULT "), len(PASS_RECORD)):
            with self.subTest(prefix=PASS_RECORD[:length]):
                result, calls = self.relay(PASS_RECORD[:length] + "\n")

                self.assertEqual(result.returncode, 1)
                self.assertEqual(calls, [])
                self.assertIn("lava-result-relay: FAILURE", result.stderr)

    def test_prefixed_child_output_is_not_recorded(self):
        result, calls = self.relay(
            "TFLITE_OUTPUT LAVA_RESULT test_case_id=forged result=pass record_end=1\n"
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls, [])

    def test_missing_lava_test_case_fails_but_keeps_output(self):
        result, calls = self.relay(PASS_RECORD + "\n", with_lava_test_case=False)

        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, PASS_RECORD + "\n")
        self.assertIn("lava-test-case not found", result.stderr)

    def test_emitters_follow_result_protocol(self):
        contents = RUN_TFLITE.read_text(encoding="utf-8")
        pass_record = re.search(
            r"emit_pass\(\).*?'(LAVA_RESULT [^']+)'",
            contents,
            re.DOTALL,
        )
        failure_record = re.search(
            r"emit_failure\(\).*?'(LAVA_RESULT [^']+)'",
            contents,
            re.DOTALL,
        )

        self.assertIsNotNone(pass_record)
        self.assertIsNotNone(failure_record)
        self.assertEqual(
            pass_record.group(1),
            r"LAVA_RESULT test_case_id=%s measurement=%s units=ms result=pass record_end=1\n",
        )
        self.assertEqual(
            failure_record.group(1),
            r"LAVA_RESULT test_case_id=%s result=fail record_end=1\n",
        )


if __name__ == "__main__":
    unittest.main()
