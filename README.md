# Lumine2 Deploy

Community packaging for the [Lumine2](https://github.com/LumineResearch/Lumine2) SASH inference server. This repository keeps its Docker recipes separate from the upstream model and client. The server exposes the OpenAI-compatible API on `127.0.0.1:8000`; an optional read-only dashboard runs on `127.0.0.1:8013`.

[简体中文](README.zh-CN.md) · [Integration ideas](docs/integrations.md)

## Requirements

- Linux `amd64` with an NVIDIA GPU, Docker Engine, Docker Compose 2.24.4+, and the [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html); or Windows 10/11 with an NVIDIA driver that supports CUDA in WSL2 and Docker Desktop using its WSL2 backend. See NVIDIA's [CUDA on WSL guide](https://docs.nvidia.com/cuda/wsl-user-guide/index.html).
- Python 3.10+ and Git on the host. The server image supplies its own Python 3.13 environment.
- A Lumine2 checkpoint, either in a local directory or downloaded from Hugging Face. The host needs enough free disk space for the image, dependencies, weights, and caches.

## Start

In PowerShell or a Linux shell:

```sh
git clone --single-branch --branch lumine2-deploy https://github.com/UNSaWEN/Lumine2.git
cd Lumine2
python docker/deploy.py doctor
```

Choose one model source. A local checkpoint is mounted read-only:

```sh
python docker/deploy.py up --model-dir "PATH_TO_LUMINE2_CHECKPOINT" --panel
```

Or let the server download and cache the official checkpoint in a persistent Docker volume:

```sh
python docker/deploy.py up --model-repo LumineResearch/Lumine2 --panel
```

The first `up` builds the image from the SASH commit pinned in `upstream.lock.json`, checks GPU kernels, starts the server, and verifies one test-frame inference. `doctor` checks Docker and Compose before the first build; container GPU access is checked during `up`. With multiple GPUs, add `--gpu GPU-UUID` to select one. Pass `--gpu` twice for SASH TP=2 on a supported matching pair. `--port` and `--panel-port` change the host ports. To show your own game prompt text files in the dashboard, add `--rules-dir "PATH_TO_LUMINE2/client/prompts/games"`; otherwise the prompts from the pinned upstream commit are included.

API: `http://127.0.0.1:8000/v1/chat/completions` · Dashboard: `http://127.0.0.1:8013/`. Set the Lumine2 client's `MODEL_API_URL` to the API URL. Both published ports bind only to localhost.

If you already have a compatible local SASH image and want to avoid downloading its large dependencies again, use `up --runtime-image YOUR_EXISTING_SASH_IMAGE`. This opt-in build checks the installed dependency versions and copies the pinned SASH source into a new image. The normal build uses NVIDIA's CUDA image and the project's pinned packages.

## Operate and update

```sh
python docker/deploy.py logs
python docker/deploy.py logs --panel
python docker/deploy.py stop
python docker/deploy.py update --check
```

`up` also checks for a newer upstream SASH commit and reports it without applying it. To update the deployment recipes and then the running SASH server:

```sh
git pull --ff-only origin lumine2-deploy
python docker/deploy.py update --check
python docker/deploy.py update --apply
```

`update --apply` builds before switching, refuses to interrupt an active session, verifies inference, and restores the previous server on failure. If the current deployment reused a runtime image, updates reuse it by default; `update --apply --standard-build` selects the normal build. A new local runtime can be selected with `update --apply --runtime-image IMAGE`.

The dashboard shows deployment details, `/health`, read-only game rules, and whole-GPU telemetry for the selected GPU(s). It samples every 3 seconds and keeps about 2 minutes of history in memory. Whole-GPU figures include the game and other programs. On WSL2, NVIDIA may not expose GPU utilization or process metrics; unavailable fields remain unavailable, and the dashboard still works without GPU access. No Docker socket is mounted into it.

## Verification scope

The earlier Docker PR built with cached CUDA dependencies and passed a SASH GPU smoke test on an RTX 5090. The separate repository's runtime-reuse target, a fresh build from the default NVIDIA image, and live TP=2 operation still need end-to-end validation. Ampere SM80/SM86 support in [upstream PR #24](https://github.com/LumineResearch/Lumine2/pull/24) also needs a container test after it is merged. This packaging currently targets NVIDIA CUDA on Linux `amd64`; the upstream experimental ROCm path uses a different runtime.
