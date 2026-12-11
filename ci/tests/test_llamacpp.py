#!/usr/bin/env python3
# Copyright (c) 2026 Qualcomm Technologies, Inc. All rights reserved.
# SPDX-License-Identifier: BSD-3-Clause-Clear

import hashlib
import importlib.util
import json
import os
import re
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

REPOSITORY = Path(__file__).parents[2]
RUN_LLAMACPP = REPOSITORY / "ci/llamacpp/run-llamacpp.sh"
LAVA_TEMPLATE = REPOSITORY / "ci/lava-llamacpp/glymur-crd/boot.yaml"
TEST_DEFINITION = REPOSITORY / "ci/test-definitions/llamacpp-bench.yaml"


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


RENDER = load_module("render_lava_template", REPOSITORY / "ci/render_lava_template.py")
SUMMARY = load_module(
    "llamacpp_summarize_results", REPOSITORY / "ci/llamacpp/summarize_results.py"
)
CHECK = load_module(
    "check_lava_execution_for_llamacpp", REPOSITORY / "ci/check_lava_execution.py"
)

FAKE_LLAMA_BENCH = """\
#!/usr/bin/env bash
set -eu
printf '%s\\n' "$*" >>"$MOCK_CALLS"
device=default
while [[ $# -gt 0 ]]; do
    case "$1" in
        --device) device=$2; shift 2 ;;
        *) shift ;;
    esac
done
if [[ "$device" == "${MOCK_FAIL_DEVICE:-}" ]]; then
    echo "ggml_hexagon: failed to open session" >&2
    exit 3
fi
case "$device" in
    none) pp=60.5; tg=20.25 ;;
    HTP0) pp=400.125; tg=35.5 ;;
    *) exit 4 ;;
esac
cat <<EOF
[
  {"n_prompt": 512, "n_gen": 0, "avg_ts": $pp, "stddev_ts": 1.5},
  {"n_prompt": 0, "n_gen": 128, "avg_ts": $tg, "stddev_ts": 0.25}
]
EOF
"""

RESULT_PATTERN = re.compile(
    r"^LAVA_RESULT test_case_id=(?P<id>\S+)"
    r"(?: measurement=(?P<measurement>\S+) units=(?P<units>\S+))?"
    r" result=(?P<result>pass|fail) record_end=1$",
    re.MULTILINE,
)


class RunLlamacppTest(unittest.TestCase):
    def setUp(self):
        temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(temporary_directory.cleanup)
        self.root = Path(temporary_directory.name)
        self.pkg = self.root / "llama.cpp"
        (self.pkg / "bin").mkdir(parents=True)
        (self.pkg / "lib").mkdir()
        bench = self.pkg / "bin/llama-bench"
        bench.write_text(FAKE_LLAMA_BENCH, encoding="utf-8")
        bench.chmod(0o755)

        self.model_dir = self.root / "models"
        self.model_dir.mkdir()
        model = self.model_dir / "model.gguf"
        model.write_bytes(b"gguf")
        self.model_sha256 = hashlib.sha256(b"gguf").hexdigest()

        self.sys_root = self.root / "sys"
        self.dev_root = self.root / "dev"
        self.dev_root.mkdir()
        self.calls = self.root / "calls"
        self.build_info = self.root / "BUILD_INFO"
        self.build_info.write_text("llama_commit=abc123\n", encoding="utf-8")

    def add_remoteproc(self, index, name, state):
        remoteproc = self.sys_root / f"class/remoteproc/remoteproc{index}"
        remoteproc.mkdir(parents=True)
        (remoteproc / "name").write_text(f"{name}\n", encoding="utf-8")
        (remoteproc / "state").write_text(f"{state}\n", encoding="utf-8")

    def run_script(self, **extra_env):
        env = dict(os.environ)
        env.update(
            {
                "LLAMACPP_DIR": str(self.pkg),
                "BUILD_INFO": str(self.build_info),
                "MODEL_DIR": str(self.model_dir),
                "MODEL_NAME": "model.gguf",
                "MODEL_URL": "https://invalid.example/model.gguf",
                "MODEL_SHA256": self.model_sha256,
                "SYS_ROOT": str(self.sys_root),
                "DEV_ROOT": str(self.dev_root),
                "GROW_ROOTFS": "0",
                "MOCK_CALLS": str(self.calls),
            }
        )
        env.update(extra_env)
        process = subprocess.run(
            ["bash", str(RUN_LLAMACPP)],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        results = {
            match["id"]: (match["result"], match["measurement"], match["units"])
            for match in RESULT_PATTERN.finditer(process.stdout)
        }
        return process, results

    def test_reports_cpu_and_htp_measurements(self):
        self.add_remoteproc(0, "adsp", "running")
        self.add_remoteproc(1, "cdsp", "running")
        (self.dev_root / "fastrpc-cdsp").touch()

        process, results = self.run_script()

        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertEqual(
            results,
            {
                "llamacpp-npu-preflight": ("pass", None, None),
                "llamacpp-model-fetch": ("pass", None, None),
                "llamacpp-bench-cpu-pp512": ("pass", "60.500", "t/s"),
                "llamacpp-bench-cpu-tg128": ("pass", "20.250", "t/s"),
                "llamacpp-bench-htp0-pp512": ("pass", "400.125", "t/s"),
                "llamacpp-bench-htp0-tg128": ("pass", "35.500", "t/s"),
            },
        )
        calls = self.calls.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(calls), 2)
        self.assertIn("--device none -ngl 0", calls[0])
        self.assertIn("--device HTP0 -ngl 99", calls[1])
        self.assertIn("-p 512 -n 128 -r 3", calls[0])
        self.assertIn("LLAMACPP_PROVENANCE llama_commit=abc123", process.stdout)

    def test_htp_failure_does_not_hide_cpu_results(self):
        process, results = self.run_script(MOCK_FAIL_DEVICE="HTP0")

        self.assertEqual(process.returncode, 1)
        self.assertEqual(results["llamacpp-npu-preflight"][0], "fail")
        self.assertEqual(results["llamacpp-bench-cpu-pp512"][0], "pass")
        self.assertEqual(results["llamacpp-bench-htp0-pp512"], ("fail", None, None))
        self.assertEqual(results["llamacpp-bench-htp0-tg128"], ("fail", None, None))

    def test_model_checksum_mismatch_fails_every_benchmark(self):
        process, results = self.run_script(
            MODEL_SHA256="0" * 64, MODEL_URL="file:///nonexistent"
        )

        self.assertEqual(process.returncode, 1)
        self.assertEqual(results["llamacpp-model-fetch"][0], "fail")
        for backend in ("cpu", "htp0"):
            for test in ("pp512", "tg128"):
                self.assertEqual(
                    results[f"llamacpp-bench-{backend}-{test}"], ("fail", None, None)
                )
        self.assertFalse(self.calls.exists())


class RenderLavaTemplateTest(unittest.TestCase):
    URL = (
        "https://qcom-prd-gh-artifacts.s3.amazonaws.com/"
        "qualcomm-linux/aiml-container-test/123-1/llamacpp-test-repository.tar.gz"
        "?X-Amz-Expires=21600&X-Amz-Signature=abc"
    )

    def setUp(self):
        temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(temporary_directory.cleanup)
        self.root = Path(temporary_directory.name)

    def render_glymur(self, url, run_attempt="1"):
        output = self.root / "job.yaml"
        env = {"URL_UNDER_TEST": url}
        previous = {key: os.environ.get(key) for key in env}
        os.environ.update(env)
        try:
            status = RENDER.main(
                [
                    str(LAVA_TEMPLATE),
                    "--output",
                    str(output),
                    "--set",
                    "BUILD_DOWNLOAD_URL=https://example.com/1",
                    "--set-env",
                    "TEST_REPOSITORY_URL=URL_UNDER_TEST",
                    "--set",
                    "SUITE=trixie",
                    "--set",
                    "GITHUB_REPOSITORY=qualcomm-linux/aiml-container-test",
                    "--set",
                    f"GITHUB_RUN_ATTEMPT={run_attempt}",
                    "--set",
                    "GITHUB_RUN_ID=123",
                    "--set",
                    "GITHUB_SHA=" + "a" * 40,
                    "--presigned-url-key",
                    "TEST_REPOSITORY_URL",
                    "--artifact",
                    "llamacpp-test-repository.tar.gz",
                    "--repository",
                    "qualcomm-linux/aiml-container-test",
                    "--run-id",
                    "123",
                    "--run-attempt",
                    run_attempt,
                ]
            )
        finally:
            for key, value in previous.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
        return status, output

    def test_renders_glymur_template(self):
        status, output = self.render_glymur(self.URL)

        self.assertEqual(status, 0)
        contents = output.read_text(encoding="utf-8")
        self.assertIn(self.URL, contents)
        self.assertIn("https://example.com/1/trixie-flash-emmc.tar.gz", contents)
        self.assertNotIn("{{", contents)

    def test_rejects_url_from_another_run(self):
        status, output = self.render_glymur(self.URL.replace("/123-1/", "/999-1/"))

        self.assertEqual(status, 1)
        self.assertFalse(output.exists())

    def test_rejects_url_from_a_future_attempt(self):
        status, _ = self.render_glymur(self.URL.replace("/123-1/", "/123-2/"))

        self.assertEqual(status, 1)

    def test_rejects_unsigned_url(self):
        status, _ = self.render_glymur(self.URL.split("?")[0])

        self.assertEqual(status, 1)

    def test_rejects_missing_placeholder(self):
        with self.assertRaises(RENDER.TemplateError):
            RENDER.render("job: {{A}}", {"A": "1", "B": "2"})

    def test_rejects_unresolved_placeholder(self):
        with self.assertRaises(RENDER.TemplateError):
            RENDER.render("job: {{A}} {{B}}", {"A": "1"})


class SummarizeResultsTest(unittest.TestCase):
    def test_builds_backend_table(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            csv_path = root / "tests.csv"
            csv_path.write_text(
                "suite,name,result,measurement,unit\n"
                "1_smoke-test,pwd,pass,None,\n"
                "2_llamacpp-bench,llamacpp-npu-preflight,pass,None,\n"
                "2_llamacpp-bench,llamacpp-bench-htp0-tg128,fail,None,\n"
                "2_llamacpp-bench,llamacpp-bench-htp0-pp512,pass,400.1250000000,t/s\n"
                "2_llamacpp-bench,llamacpp-bench-cpu-tg128,pass,20.2500000000,t/s\n"
                "2_llamacpp-bench,llamacpp-bench-cpu-pp512,pass,60.5000000000,t/s\n",
                encoding="utf-8",
            )
            build_info = root / "BUILD_INFO"
            build_info.write_text("llama_commit=abc123\n", encoding="utf-8")
            markdown = root / "summary.md"
            summary_json = root / "summary.json"

            status = SUMMARY.main(
                [
                    "--csv",
                    str(csv_path),
                    "--build-info",
                    str(build_info),
                    "--metadata",
                    "suite=trixie",
                    "--markdown",
                    str(markdown),
                    "--json",
                    str(summary_json),
                ]
            )

            self.assertEqual(status, 0)
            text = markdown.read_text(encoding="utf-8")
            self.assertIn("| Backend | pp512 (t/s) | tg128 (t/s) |", text)
            self.assertIn("| CPU | 60.50 | 20.25 |", text)
            self.assertIn("| NPU (HTP0) | 400.12 | ❌ fail |", text)
            self.assertIn("| llamacpp-npu-preflight | pass |", text)
            self.assertIn("llama.cpp commit: abc123", text)
            self.assertNotIn("pwd", text)
            data = json.loads(summary_json.read_text(encoding="utf-8"))
            self.assertEqual(data["metadata"]["suite"], "trixie")
            self.assertEqual(len(data["results"]), 5)


class CheckLlamacppExecutionTest(unittest.TestCase):
    def test_counts_llamacpp_cases_only_with_matching_options(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            path = Path(temporary_directory) / "results.xml"
            path.write_text(
                textwrap.dedent(
                    """
                    <testsuites>
                      <testsuite name="2_llamacpp-bench">
                        <testcase name="llamacpp-npu-preflight"/>
                        <testcase name="llamacpp-bench-cpu-pp512"/>
                      </testsuite>
                    </testsuites>
                    """
                ),
                encoding="utf-8",
            )

            self.assertEqual(CHECK.count_aiml_tests(path), 0)
            self.assertEqual(
                CHECK.count_aiml_tests(path, "llamacpp-bench", "llamacpp-"), 2
            )


class LlamacppDefinitionsTest(unittest.TestCase):
    def test_test_definition_shares_result_protocol(self):
        smoke = (REPOSITORY / "ci/test-definitions/aiml-container-smoke.yaml").read_text(
            encoding="utf-8"
        )
        llamacpp = TEST_DEFINITION.read_text(encoding="utf-8")
        pattern_line = next(
            line for line in smoke.splitlines() if line.strip().startswith("pattern:")
        )
        self.assertIn(pattern_line, llamacpp)
        self.assertIn("./run-llamacpp.sh", llamacpp)

    def test_template_is_outside_tflite_lava_directory(self):
        # lava-test.yml submits every template under ci/lava for TFLite.
        self.assertNotIn(Path("ci/lava"), LAVA_TEMPLATE.relative_to(REPOSITORY).parents)
        self.assertIn("device_type: glymur-crd", LAVA_TEMPLATE.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
