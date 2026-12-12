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

import yaml

REPOSITORY = Path(__file__).parents[2]
RUN_LLAMACPP = REPOSITORY / "ci/llamacpp/run-llamacpp.sh"
LAVA_TEMPLATE = REPOSITORY / "ci/lava-llamacpp/glymur-crd/boot.yaml"
TEST_DEFINITION = REPOSITORY / "ci/test-definitions/llamacpp-bench.yaml"
MODEL_ENV = REPOSITORY / "ci/llamacpp/model.env"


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
if [[ "$device" == HTP0 ]]; then
    found=0
    IFS=: read -r -a dirs <<<"$LD_LIBRARY_PATH"
    for dir in "${dirs[@]}"; do
        [[ -e "$dir/libcdsprpc.so" ]] && found=1
    done
    if (( ! found )); then
        echo "ggml-hex: failed to load libcdsprpc.so" >&2
        exit 5
    fi
fi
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
  {"n_prompt": 512, "n_gen": 0, "avg_ts": 1.0, "stddev_ts": 1.5,
   "samples_ts": [10.0, $pp, $pp]},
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
        self.fastrpc_lib = self.root / "libcdsprpc.so.1"
        self.fastrpc_lib.write_bytes(b"")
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
                "MODEL_SHA256": self.model_sha256,
                "SYS_ROOT": str(self.sys_root),
                "DEV_ROOT": str(self.dev_root),
                "GROW_ROOTFS": "0",
                "MOCK_CALLS": str(self.calls),
                "FASTRPC_LIB": str(self.fastrpc_lib),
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
                "llamacpp-model-check": ("pass", None, None),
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

    def test_records_results_with_lava_test_case_inside_lava(self):
        bin_dir = self.root / "lava-bin"
        bin_dir.mkdir()
        recorder = bin_dir / "lava-test-case"
        recorder.write_text(
            '#!/usr/bin/env bash\nprintf "%s\\n" "$*" >>"$LAVA_CALLS"\n',
            encoding="utf-8",
        )
        recorder.chmod(0o755)
        lava_calls = self.root / "lava-calls"

        process, _ = self.run_script(
            PATH=f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
            LAVA_CALLS=str(lava_calls),
        )

        self.assertEqual(process.returncode, 1)
        calls = lava_calls.read_text(encoding="utf-8").splitlines()
        self.assertIn("llamacpp-npu-preflight --result fail", calls)
        self.assertIn("llamacpp-model-check --result pass", calls)
        self.assertIn(
            "llamacpp-bench-cpu-pp512 --result pass --measurement 60.500 --units t/s",
            calls,
        )
        self.assertEqual(len(calls), 6)

    def test_htp_backend_fails_without_fastrpc_library(self):
        process, results = self.run_script(FASTRPC_LIB=str(self.root / "missing"))

        self.assertEqual(process.returncode, 1)
        self.assertEqual(results["llamacpp-bench-cpu-pp512"][0], "pass")
        self.assertEqual(results["llamacpp-bench-htp0-pp512"], ("fail", None, None))
        self.assertIn("libcdsprpc not found", process.stderr)

    def test_htp_failure_does_not_hide_cpu_results(self):
        process, results = self.run_script(MOCK_FAIL_DEVICE="HTP0")

        self.assertEqual(process.returncode, 1)
        self.assertEqual(results["llamacpp-npu-preflight"][0], "fail")
        self.assertEqual(results["llamacpp-bench-cpu-pp512"][0], "pass")
        self.assertEqual(results["llamacpp-bench-htp0-pp512"], ("fail", None, None))
        self.assertEqual(results["llamacpp-bench-htp0-tg128"], ("fail", None, None))

    def test_model_checksum_mismatch_fails_every_benchmark(self):
        process, results = self.run_script(MODEL_SHA256="0" * 64)

        self.assertEqual(process.returncode, 1)
        self.assertEqual(results["llamacpp-model-check"][0], "fail")
        for backend in ("cpu", "htp0"):
            for test in ("pp512", "tg128"):
                self.assertEqual(
                    results[f"llamacpp-bench-{backend}-{test}"], ("fail", None, None)
                )
        self.assertFalse(self.calls.exists())


class RenderLavaTemplateTest(unittest.TestCase):
    URL = (
        "https://qli-prod-artifacts.qualcomm.com/qcom-prd-gh-artifacts/"
        "qualcomm-linux/aiml-container-test/123-1/"
    )

    def setUp(self):
        temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(temporary_directory.cleanup)
        self.root = Path(temporary_directory.name)

    def render_glymur(self, url, run_attempt="1"):
        output = self.root / "job.yaml"
        status = RENDER.main(
            [
                str(LAVA_TEMPLATE),
                "--output",
                str(output),
                "--set",
                f"ARTIFACTS_URL={url}",
                "--set",
                "BUILD_DOWNLOAD_URL=https://example.com/1",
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
                "--artifacts-url-key",
                "ARTIFACTS_URL",
                "--repository",
                "qualcomm-linux/aiml-container-test",
                "--run-id",
                "123",
                "--run-attempt",
                run_attempt,
            ]
        )
        return status, output

    def test_renders_public_glymur_job_with_token_header(self):
        status, output = self.render_glymur(self.URL)

        self.assertEqual(status, 0)
        job = yaml.safe_load(output.read_text(encoding="utf-8"))
        self.assertEqual(job["visibility"], "public")
        definitions = next(
            action["test"]["definitions"] for action in job["actions"] if "test" in action
        )
        bench = next(d for d in definitions if d["name"] == "llamacpp-bench")
        self.assertEqual(bench["repository"], self.URL + "llamacpp-test-repository.tar")
        self.assertEqual(bench["headers"], {"QLIAuthorization": "Q_QLI_S3_TOKEN"})
        deploy = job["actions"][0]["deploy"]
        self.assertEqual(
            deploy["qcomflash"]["url"], "https://example.com/1/trixie-flash-emmc.tar.gz"
        )

    def test_job_definition_carries_no_credentials(self):
        contents = LAVA_TEMPLATE.read_text(encoding="utf-8")
        self.assertNotIn("X-Amz", contents)
        self.assertNotIn("compression", contents)

    def test_rejects_url_from_another_run(self):
        status, output = self.render_glymur(self.URL.replace("/123-1/", "/999-1/"))

        self.assertEqual(status, 1)
        self.assertFalse(output.exists())

    def test_rejects_url_from_a_future_attempt(self):
        status, _ = self.render_glymur(self.URL.replace("/123-1/", "/123-2/"))

        self.assertEqual(status, 1)

    def test_rejects_other_hosts_and_query_strings(self):
        for url in (
            self.URL.replace("qli-prod-artifacts.qualcomm.com", "example.com"),
            self.URL + "?X-Amz-Signature=abc",
            self.URL.rstrip("/"),
        ):
            with self.subTest(url=url):
                status, _ = self.render_glymur(url)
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
    def test_test_definition_does_not_parse_output(self):
        definition = yaml.safe_load(TEST_DEFINITION.read_text(encoding="utf-8"))

        self.assertNotIn("parse", definition)
        self.assertIn("./run-llamacpp.sh", definition["run"]["steps"])

    def test_model_env_pins_revision_and_checksum(self):
        values = dict(
            line.split("=", 1)
            for line in MODEL_ENV.read_text(encoding="utf-8").splitlines()
            if line and not line.startswith("#")
        )
        self.assertRegex(values["MODEL_SHA256"], r"^[0-9a-f]{64}$")
        self.assertRegex(values["MODEL_URL"], r"/resolve/[0-9a-f]{40}/")
        self.assertTrue(values["MODEL_URL"].endswith("/" + values["MODEL_NAME"]))

    def test_template_is_outside_tflite_lava_directory(self):
        # lava-test.yml submits every template under ci/lava for TFLite.
        self.assertNotIn(Path("ci/lava"), LAVA_TEMPLATE.relative_to(REPOSITORY).parents)
        self.assertIn("device_type: glymur-crd", LAVA_TEMPLATE.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
