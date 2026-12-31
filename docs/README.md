# RigSignal

Real-time gaming telemetry for Elasticsearch. Captures FPS, frame timing percentiles, GPU/CPU thermals, memory, storage, network, audio, power draw, and kernel-level scheduler/I/O/GPU traces via eBPF — streamed live while you play.

## Requirements

- Kibana 9.4.3 or newer (version 9) with Elasticsearch
- [rigsignal-agent](https://github.com/MathewRJ/RigSignal/releases) installed on the gaming machine
- An API key with `create_doc` + `auto_configure` on `metrics-rigsignal.*` and `logs-rigsignal.*`

## Setup

1. Install this integration via Fleet
2. Install the rigsignal-agent binary on your gaming machine
3. Configure `/etc/rigsignal/rigsignal.toml` with your Elasticsearch URL and API key
4. Start the agent: `systemctl --user start rigsignal-agent`

## Data streams

| Stream | Content |
|---|---|
| `metrics-rigsignal.cpu` | CPU utilisation, temperature, frequency per core |
| `metrics-rigsignal.gpu` | GPU utilisation, VRAM, temperature, power draw |
| `metrics-rigsignal.frame` | FPS, frame time percentiles (p50/p95/p99), stutter count |
| `metrics-rigsignal.memory` | RAM, swap, process RSS |
| `metrics-rigsignal.storage` | Disk I/O bytes and latency |
| `metrics-rigsignal.network` | Bytes and packets in/out |
| `metrics-rigsignal.audio` | Configured latency, PipeWire quantum, sink details |
| `metrics-rigsignal.power` | Battery %, charge rate, AC state, TDP |
| `metrics-rigsignal.ebpf` | Kernel scheduler migrations, GPU fence latency, futex waits |
| `metrics-rigsignal.ebpf_thread` | Per-thread runqueue latency, switches, and migrations |
| `metrics-rigsignal.session` | Per-session aggregates, game metadata, settings |
| `metrics-rigsignal.stream_client` | Steam Remote Play client GPU stream utilization |
| `logs-rigsignal.events` | Game start/end events, settings changes, Remote Play connection events |

`metrics-rigsignal.stream_client` emits one TSDS metric document per eligible tick.

## MangoHud frame pacing

For each interval with complete MangoHud log rows reporting finite FPS of at least 1 and a finite positive frametime, `rigsignal.fps.frametime_sample_count` includes all eligible samples. Periodic logging can miss frames. `frametime_cutoff_ms` is 200.0. `frametime_over_cutoff_count` counts eligible samples strictly above it, and `frametime_over_cutoff_max_ms` gives the longest such sample. Exactly 200 ms is inside the cutoff. The maximum is absent when the count is zero. When there are no eligible timings, or the collector is Gamescope or PresentMon, all four fields are absent.

On agents implementing this contract, MangoHud's `rigsignal.fps.stutter_count` counts each eligible sample once if it exceeds twice the mean of **all** eligible frametimes in the interval, including samples above the cutoff. Steady 250 ms samples exceed the cutoff but have no relative stutters. A spike can raise the stutter count while `frametime_ms` and `frametime_variance` still use only frametimes at or below 200 ms. The pipeline continues to derive `stutter_detected` from variance. Separate older and newer agent measurements when comparing stutter counts.

When a session ends, `rigsignal.summary.frametime_over_cutoff_count` sums observed interval counts, including observed zeroes. `rigsignal.summary.frametime_over_cutoff_max_ms` is the maximum of the reported interval maxima. Sessions without eligible samples omit both fields.

## Dashboards

- **Overview** — session history and top games
- **Game Performance** — FPS trends, frame timing, stutter analysis
- **Engine & Diagnostics** — eBPF kernel traces, per-thread CPU scheduling
- **System Health** — temperatures, power draw and memory use
- **Software Stack** — driver versions, OS context, audio backends
