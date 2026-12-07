# 实测记录 / Verification

独立部署在 Windows Docker Desktop 的 WSL2 后端、Docker Engine 29.10.1 和一张 RTX 5090 上验证。SASH 固定到 `7132939a`，运行时复用 CUDA 13.0 和 PyTorch 2.12.0+cu130，本地权重使用只读挂载。

The standalone deployment was tested on one RTX 5090 with Docker Engine 29.10.1 and the WSL2 backend in Docker Desktop for Windows. It ran SASH `7132939a` using a reused CUDA 13.0 and PyTorch 2.12.0+cu130 runtime with a read-only checkpoint.

| 验证 / Check | 结果 / Result |
| --- | --- |
| SASH 启动 / Startup | GPU smoke and SM120 FP8 prefill passed. The healthy server reported TP=1, Adaptive Thinking and paged FP8 KV with 131,072 tokens of context. |
| 客户端 / Windows client | The official client loaded a custom prompt and matching config in both modes. It submitted a synthetic 1280×720 JPEG to the previous image in 2.66 s on the first request and parsed six action slices. |
| 独立部署推理 / Standalone inference | 140 of 140 sequential synthetic 720p requests completed in 15.07 s with six parsed slices each. After excluding the first request, client latency was 100.0 ms at p50 and 118.1 ms at p95. The client cleared the session afterward. |
| [zaodonganqi's Lumine2 Desktop v1.1.5](https://github.com/zaodonganqi/Lumine2-desktop/releases/tag/v1.1.5) | Its bundled client passed the health contract and sent a synthetic 720p JPEG over ordinary HTTP. It parsed six slices in about 354 ms and cleared the session. This exercised the client code directly without launching the GUI. |
| 宿主整卡遥测 / Host GPU | Idle samples were 2–3%, 15,746–15,790 MiB VRAM, and 31.9–32.9 W. Observed load peaks were 99% utilization and 584.8 W. |
| 面板整卡遥测 / Dashboard GPU | At its 3-second cadence, the dashboard observed load peaks of 88% and 573.9 W, with approximately 15,790 MiB VRAM and a 600 W reported limit. It showed both the built-in prompts and the local test rule. |
| 回归检查 / Regression tests | All 29 tests passed on WSL2. Simulated cases included first-start retry, update rollback, dual-GPU ordering, and partial or stale telemetry. Single- and dual-GPU Compose configurations rendered successfully. |

合成输入通过官方客户端的协议层发送，没有进入游戏输入流程。两个遥测采样频率不同，表中的峰值是各自观测到的整卡峰值。Dockerfile 已通过 `docker build --check`。全新 CUDA 镜像构建和实体双卡运行待验。面板实测使用缓存的 Python 运行时镜像。

The synthetic requests used the official client's protocol layer without dispatching input. The reported peaks are whole-device observations from two sampling intervals. The default Dockerfile passed `docker build --check`. A fresh CUDA image build and physical TP=2 run await separate testing. The dashboard test reused a locally cached image with Python.
