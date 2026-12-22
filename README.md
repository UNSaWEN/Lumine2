# lumine2-docker-deploy

Community Docker packaging for the Lumine2 SASH inference server. The native HTTP API defaults to `127.0.0.1:8000` and the optional read-only dashboard defaults to `127.0.0.1:8013`. The API uses an OpenAI-style response envelope with SASH action tokens and a shared session. [Lumine2 upstream](https://github.com/LumineResearch/Lumine2)

[简体中文](README.zh-CN.md) · [Machine CLI and integrations](docs/integrations.md)

## Requirements

- On Linux `amd64`, use an NVIDIA GPU, Docker Engine, and Docker Compose 2.24.4 or later. [NVIDIA Container Toolkit installation](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html)
- On Windows 10/11, use an NVIDIA driver that supports CUDA in WSL2 and enable the WSL2 backend in Docker Desktop. [CUDA on WSL guide](https://docs.nvidia.com/cuda/wsl-user-guide/index.html)
- Python 3.10+ on the host. Git is needed only for the clone and `git pull` route. The server image supplies its own Python 3.13 environment.
- A Lumine2 checkpoint, either in a local directory or downloaded from Hugging Face. The host needs enough free disk space for the image, dependencies, weights, and caches.

## Windows: double-click to start

1. Start Docker Desktop with its WSL2 backend.
2. [Download the deployment ZIP](https://github.com/UNSaWEN/Lumine2/archive/refs/heads/lumine2-docker-deploy.zip) and extract it into a writable folder. A [Git clone](#command-line-alternative) works too.
3. Double-click **`lumine2-docker-deploy.bat`** in the extracted folder. Enter `L` to switch between Chinese and English.
4. On the first start, choose a complete local checkpoint directory or download the official [Lumine2](https://huggingface.co/LumineResearch/Lumine2) / [Lumine2-EN](https://huggingface.co/LumineResearch/Lumine2-EN) model. The menu asks you to select a GPU only when several are available. Later starts reuse the saved setup and open the dashboard in your browser.

Use the menu to check status, view the latest 100 server log lines, stop the service, or check and apply SASH updates. The menu asks before applying an update. The first start builds the pinned SASH image, checks GPU kernels, and verifies a test-frame inference. Native clients and the CLI use `http://127.0.0.1:8000/v1/chat/completions`; the dashboard defaults to `http://127.0.0.1:8013/`. Both ports bind to localhost. Browser pages on another origin and requests using a custom host are not supported by this local API path.

To update the **deployment menu and recipes**, extract the latest ZIP and copy its files over the same installation folder. Keep that folder's `.lumine2` directory. To rebuild the running service with the latest recipes and upstream SASH, reopen `lumine2-docker-deploy.bat` and choose **Apply upstream SASH update**.

This entry point was inspired by [zaodonganqi's original Lumine2 Desktop](https://github.com/zaodonganqi/Lumine2-desktop), which can also connect to the local Docker server through its manual client connection settings. [Connection guide](docs/integrations.md#lumine2-desktop)

## Command-line alternative

On Windows PowerShell or Linux, clone the deployment branch and run the same underlying commands:

```sh
git clone --single-branch --branch lumine2-docker-deploy https://github.com/UNSaWEN/Lumine2.git
cd Lumine2
python docker/deploy.py doctor
python docker/deploy.py up --model-dir "PATH_TO_LUMINE2_CHECKPOINT" --panel
```

For a Hugging Face download, use `python docker/deploy.py up --model-repo LumineResearch/Lumine2 --panel` (or `LumineResearch/Lumine2-EN`). Add `--port` or `--panel-port` to change host ports. With multiple GPUs, pass `--gpu GPU-UUID` once for single-GPU service or twice for supported TP=2. The dashboard shows prompts from the pinned upstream source by default; `--rules-dir "PATH_TO_LUMINE2/client/prompts/games"` shows your own prompt files.

For scripts and agents, use `status --json`, `infer --image ... --instruction ... --json`, and explicit `reset --json`. [Copyable CLI examples and session rules](docs/integrations.md#cli)

```sh
python docker/deploy.py logs
python docker/deploy.py stop
python docker/deploy.py update --check
git pull --ff-only origin lumine2-docker-deploy
python docker/deploy.py update --apply
```

`git pull` updates the deployment files. `update --apply` builds a candidate with the updated recipes and SASH, verifies inference after switching, and restores the previous server if verification fails. The session must be idle. `up --runtime-image IMAGE` can reuse a compatible local SASH image and its dependencies. For a subsequent standard CUDA build, use `update --apply --standard-build`.

The default Docker Compose project ID remains `lumine2-deploy`, so existing containers and saved deployment state stay under the same project. [CLI integration and session handoff](docs/integrations.md#cli)

The dashboard shows deployment details, SASH health, game prompts, and whole-GPU telemetry. It samples utilization, VRAM and power every 3 seconds and keeps about 2 minutes in memory. The readings include any game and other programs using the same GPU. Fields unavailable through the driver appear as unavailable. If the dashboard's default `python:3.13-slim` image cannot be downloaded, set `LUMINE_PANEL_IMAGE` to a cached image with Python 3.10 or later before running `up`.

## Official benchmark

When the session is idle, run `python docker/deploy.py stop`, then `python docker/deploy.py bench`. This runs the official `sash.bench --smoke` in a temporary container with the deployed GPUs and checkpoint. Add `--audit-only` to skip latency loops. Review PASS, WARN and FAIL in the report and run `python docker/deploy.py up` to resume service.

The dashboard and `status --json` show the GPU reported by SASH. The dashboard checks its UUID against the selected devices. With TP=2 this identifies only the reporting rank's GPU. Older servers may omit the device fields.

## Verification scope

The runtime-reuse build, synthetic vision inference, and dashboard telemetry passed on one RTX 5090 under Docker Desktop with WSL2. The Desktop client passed a protocol-only test; GUI capture and game input were not exercised. A fresh standard-image build and physical TP=2 deployment are separate verification items. Ampere container validation follows upstream PR #24. [Verification notes](docs/verification.md) · [Ampere PR](https://github.com/LumineResearch/Lumine2/pull/24)
