# Lumine2 Deploy

Community Docker packaging for the Lumine2 SASH inference server. The OpenAI-compatible API defaults to `127.0.0.1:8000` and the optional read-only dashboard defaults to `127.0.0.1:8013`. [Lumine2 upstream](https://github.com/LumineResearch/Lumine2)

[简体中文](README.zh-CN.md) · [Integration ideas](docs/integrations.md)

## Requirements

- On Linux `amd64`, use an NVIDIA GPU, Docker Engine, and Docker Compose 2.24.4 or later. [NVIDIA Container Toolkit installation](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html)
- On Windows 10/11, use an NVIDIA driver that supports CUDA in WSL2 and enable the WSL2 backend in Docker Desktop. [CUDA on WSL guide](https://docs.nvidia.com/cuda/wsl-user-guide/index.html)
- Python 3.10+ and Git on the host. The server image supplies its own Python 3.13 environment.
- A Lumine2 checkpoint, either in a local directory or downloaded from Hugging Face. The host needs enough free disk space for the image, dependencies, weights, and caches.

## Start

Run these commands in PowerShell or a Linux shell.

```sh
git clone --single-branch --branch lumine2-deploy https://github.com/UNSaWEN/Lumine2.git
cd Lumine2
python docker/deploy.py doctor
```

Use this command to mount a complete local checkpoint read-only.

```sh
python docker/deploy.py up --model-dir "PATH_TO_LUMINE2_CHECKPOINT" --panel
```

Use this command to download and cache the official checkpoint in a Docker volume.

```sh
python docker/deploy.py up --model-repo LumineResearch/Lumine2 --panel
```

The first `up` builds the image from the SASH commit pinned in `upstream.lock.json`, checks GPU kernels, and verifies one test-frame inference. A successful start prints the client API URL and, if requested, the dashboard URL. `doctor` checks Docker and Compose before the first build. Container GPU access is checked during `up`.

Set the client's `MODEL_API_URL` to `http://127.0.0.1:8000/v1/chat/completions`. Open `http://127.0.0.1:8013/` to view the dashboard. Use `--port` and `--panel-port` to change the localhost ports.

Lumine2 Desktop, developed by zaodonganqi, can use this server through its manual connection settings. [Original project](https://github.com/zaodonganqi/Lumine2-desktop) · [Connection guide](docs/integrations.md#lumine2-desktop)

With multiple GPUs, use `--gpu GPU-UUID` once for one GPU or twice for TP=2 on a supported matching pair. The dashboard shows prompts from the pinned upstream commit by default. Pass `--rules-dir "PATH_TO_LUMINE2/client/prompts/games"` to show your client's prompt files.

If you already have a compatible local SASH image and want to avoid downloading its large dependencies again, use `up --runtime-image YOUR_EXISTING_SASH_IMAGE`. This opt-in build checks the installed dependency versions and copies the pinned SASH source into a new image. The normal build uses NVIDIA's CUDA image and the project's pinned packages.

## Operate and update

```sh
python docker/deploy.py logs
python docker/deploy.py logs --panel
python docker/deploy.py stop
python docker/deploy.py update --check
```

`up` reports new upstream SASH commits. Run the following commands when you want to update the deployment recipes and the running SASH server.

```sh
git pull --ff-only origin lumine2-deploy
python docker/deploy.py update --check
python docker/deploy.py update --apply
```

`update --apply` requires an idle session. It builds the candidate image, checks GPU kernels, verifies inference after switching, and restores the previous server if verification fails. Updates retain a selected local runtime image. Use `update --apply --standard-build` for the default CUDA build or `update --apply --runtime-image IMAGE` to select a different local runtime.

The dashboard shows deployment details, SASH health, game prompts, and whole-GPU telemetry. It samples utilization, VRAM and power every 3 seconds and keeps about 2 minutes in memory. The readings include any game and other programs using the same GPU. Fields unavailable through the driver appear as unavailable. If the dashboard's default `python:3.13-slim` image cannot be downloaded, set `LUMINE_PANEL_IMAGE` to a cached image with Python 3.10 or later before running `up`.

## Verification scope

The runtime-reuse build, vision inference, and dashboard telemetry passed on one RTX 5090 under Docker Desktop with WSL2. A fresh standard-image build and physical TP=2 deployment are separate verification items. Ampere container validation follows upstream PR #24. [Verification notes](docs/verification.md) · [Ampere PR](https://github.com/LumineResearch/Lumine2/pull/24)
