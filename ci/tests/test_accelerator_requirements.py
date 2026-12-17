#!/usr/bin/env python3
# Copyright (c) 2026 Qualcomm Technologies, Inc. All rights reserved.
# SPDX-License-Identifier: BSD-3-Clause-Clear

import unittest
from pathlib import Path

import yaml

REPOSITORY = Path(__file__).parents[2]
TEST_DEFINITION = REPOSITORY / "ci/test-definitions/aiml-container-smoke.yaml"
CDSP_BOARDS = ("qcs6490-rb3gen2-vision-kit", "glymur-crd", "monaco-arduino-monza")


def smoke_parameters(board):
    template = (REPOSITORY / "ci/lava" / board / "boot.yaml").read_text(
        encoding="utf-8"
    )
    # Jinja placeholders are quoted strings in these templates, so YAML parses them.
    job = yaml.safe_load(template)
    for action in job["actions"]:
        for definition in action.get("test", {}).get("definitions", []):
            if definition["name"] == "aiml-container-smoke":
                return definition.get("parameters", {})
    raise AssertionError(f"{board} has no aiml-container-smoke definition")


class AcceleratorRequirementTest(unittest.TestCase):
    def test_smoke_test_forwards_accelerators_to_the_container(self):
        definition = yaml.safe_load(TEST_DEFINITION.read_text(encoding="utf-8"))
        step = definition["run"]["steps"][0]

        self.assertEqual(definition["params"]["ACCELERATORS"], "auto")
        self.assertTrue(step.startswith('ACCELERATORS="$ACCELERATORS" bash '))
        self.assertIn("docker run --rm --network host -e ACCELERATORS ", step)

    def test_boards_with_a_cdsp_require_it(self):
        for board in CDSP_BOARDS:
            with self.subTest(board=board):
                self.assertEqual(
                    smoke_parameters(board)["ACCELERATORS"], "cpu,gpu,cdsp"
                )

    def test_boards_without_a_cdsp_detect_accelerators(self):
        for template in sorted((REPOSITORY / "ci/lava").glob("*/boot.yaml")):
            board = template.parent.name
            if board in CDSP_BOARDS:
                continue
            with self.subTest(board=board):
                self.assertNotIn("ACCELERATORS", smoke_parameters(board))


if __name__ == "__main__":
    unittest.main()
