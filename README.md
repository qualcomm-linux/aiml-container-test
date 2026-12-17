## About The Project

This repository hosts a Dockerfile and its dependencies that aims to build a container with TFLite installed to aid in testing Qualcomm platforms. 

[![Build][build-badge]][build] [![Daily LAVA][daily-badge]][daily]

### How to build

This isn't using any fancy features, so a regular build command will work:

```bash
docker build  --platform linux/arm64 .
```

## How to use the container

Generate the CDI specs on the device with [qualcomm-cdi-generator](https://github.com/qualcomm-linux/qualcomm-CDI-generator); Docker 26, as shipped in Debian trixie, also needs `"features": {"cdi": true}` in `/etc/docker/daemon.json`:

```bash
python3 qualcomm-cdi-generator.py --classes gpu,dmaheap,fastrpc-cdsp
```

Start the container with `host` networking and the GPU, DMA heap and CDSP devices (leave out any the board does not have):

```bash
docker run --network host \
  --device qualcomm.com/gpu=renderD:all \
  --device qualcomm.com/dmaheap=dmaheap-system:all \
  --device qualcomm.com/fastrpc-cdsp=fastrpc-cdsp:all \
  -it --entrypoint /bin/bash <container URI>
```

Once inside run the helper script:

```bash
root@qrb2210-rb1-core-kit:/# ./run-tflite.sh
...
LAVA_RESULT test_case_id=tflite-label-image-cpu measurement=31.488 units=ms result=pass record_end=1
...
LAVA_RESULT test_case_id=tflite-benchmark-mobilenet-quant-v1-224-cpu measurement=105.784 units=ms result=pass record_end=1
```

Additional `.tflite` models mounted under `/root/models` are benchmarked
recursively. The model directory can remain read-only because benchmark results
are emitted on standard output instead of being written next to the models.
Each logical case runs one unmeasured outer warm-up followed by 10 measured
executions. The published LAVA measurement is the arithmetic mean after
discarding exactly one lowest and one highest sample; raw samples, dispersion
statistics, benchmark-internal statistics, and available read-only DUT telemetry
are retained in the performance artifact.

`benchmark_model` defaults to 10 warm-up runs (at least 1 second) and 100
measured runs (at least 3 seconds, at most 150 seconds) per outer execution.
`label_image` uses its supported `--warmup_runs=10` and `--count=100` options.
These settings can be overridden with the corresponding
`BENCHMARK_*` and `LABEL_IMAGE_*` environment variables; invalid or incomplete
measurements fail the logical test instead of being omitted from the aggregate.

`./benchmark-tflite.sh` runs only the externally mounted models, on CPU and GPU,
using the same validation, timeout, measurement, and result protocol as
`run-tflite.sh`. It fails during preflight if the model directory or requested
GPU device is unavailable.

## Performance tracking

CI tracks TensorFlow Lite latency per board in LAVA. Measurements and comparisons
are published with each [Daily LAVA workflow][daily] run.
Boards with a CDSP pass `ACCELERATORS=cpu,gpu,cdsp`, so a CDSP that fails to boot
fails and retries the job instead of silently dropping its results.

Before the tests, `ci/soc-perf-lock.sh` sets the `performance` governor on every
cpufreq policy and GPU devfreq device and disables all cpuidle states on the DUT.
A GPU without that governor has its minimum frequency raised to its highest one.
DDR and CDSP clocks are SoC specific and are only pinned when the board's LAVA
job passes `PERF_LOCK_DDR_MHZ` (via `qcom_aoss` debugfs) or
`PERF_LOCK_CDSP_CLOCKS=core:bus:dma-bus` (via `sysMonAppLE`, which also disables
CDSP DCVS). What was requested and read back is reported per board; results are
only compared with reports that used the same settings.
LAVA image resolution selects valid publications from completed trusted
`qcom-deb-images` workflow runs on `main` that are no more than 14 days old,
independently of upstream test results. A live `build_url` pointer and an
accessible image payload for the requested suite remain mandatory. Generic
images come from scheduled `build.yml` runs (legacy `workflow_run` runs are
also accepted); Arduino images come from scheduled `linux-arduino.yml` runs.

## License

*AIML container test* is licensed under the [BSD-3-clause License](https://spdx.org/licenses/BSD-3-Clause.html). See [LICENSE](LICENSE) for the full license text.

[build]: https://github.com/qualcomm-linux/aiml-container-test/actions/workflows/build-on-push.yml
[build-badge]: https://img.shields.io/github/actions/workflow/status/qualcomm-linux/aiml-container-test/build-on-push.yml?label=build
[daily]: https://github.com/qualcomm-linux/aiml-container-test/actions/workflows/build-daily.yml
[daily-badge]: https://img.shields.io/github/actions/workflow/status/qualcomm-linux/aiml-container-test/build-daily.yml?label=daily%20LAVA
