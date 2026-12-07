# Lumine2 Deploy 部署指南

Lumine2 Deploy 是 Lumine2 SASH 推理服务的社区 Docker 部署。API 默认监听 `127.0.0.1:8000`，可选的只读面板默认监听 `127.0.0.1:8013`。 [Lumine2 上游](https://github.com/LumineResearch/Lumine2)

[English](README.md) · [第三方接入设想](docs/integrations.md)

## 环境要求

- Linux `amd64` 需要 NVIDIA 显卡、Docker Engine 和 Docker Compose 2.24.4 或更新版本。 [NVIDIA 容器工具包安装说明](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html)
- Windows 10/11 需要支持 WSL2 CUDA 的 NVIDIA 驱动，并在 Docker Desktop 中启用 WSL2 后端。 [NVIDIA CUDA on WSL 文档](https://docs.nvidia.com/cuda/wsl-user-guide/index.html)
- 宿主机安装 Python 3.10+ 和 Git。服务镜像自带 Python 3.13 环境。
- 准备本地 Lumine2 权重，或让服务从 Hugging Face 下载。为镜像、依赖、权重和缓存留出磁盘空间。

## 启动

在 PowerShell 或 Linux 终端运行以下命令。

```sh
git clone --single-branch --branch lumine2-deploy https://github.com/UNSaWEN/Lumine2.git
cd Lumine2
python docker/deploy.py doctor
```

已有完整权重时，用这条命令只读挂载本地目录。

```sh
python docker/deploy.py up --model-dir "本地Lumine2权重目录" --panel
```

需要下载官方权重时，用这条命令将权重缓存到 Docker 命名卷。

```sh
python docker/deploy.py up --model-repo LumineResearch/Lumine2 --panel
```

首次 `up` 使用 `upstream.lock.json` 固定的 SASH 提交构建镜像，检查 GPU 内核，并通过测试画面验证推理。启动成功后，终端会打印客户端 API 地址和已启用的面板地址。`doctor` 在首次构建前检查 Docker 和 Compose，容器的 GPU 访问在 `up` 时检查。

将客户端的 `MODEL_API_URL` 设为 `http://127.0.0.1:8000/v1/chat/completions`，再打开 `http://127.0.0.1:8013/` 查看面板。用 `--port` 和 `--panel-port` 调整两个本地端口。

由 zaodonganqi 开发的 Lumine2 Desktop 可以通过手动地址连接这个推理服务。 [原项目](https://github.com/zaodonganqi/Lumine2-desktop) · [桌面端接入方法](docs/integrations.md#lumine2-desktop)

有多张显卡时，用一个 `--gpu GPU-UUID` 指定单卡，或为支持的双卡组合传两次 `--gpu` 启用 TP=2。面板默认展示固定上游版本的提示词。用 `--rules-dir "客户端的 prompts/games 目录"` 可以直接查看自己的规则。

如果已有兼容的本地 SASH 镜像，希望复用其大体积依赖，可在首次启动时加 `--runtime-image 已有镜像名`。此构建会核对已安装的依赖版本，并把固定版本的 SASH 源码复制到新镜像。普通构建使用 NVIDIA CUDA 基础镜像和项目固定的依赖。

## 日常操作和更新

```sh
python docker/deploy.py logs
python docker/deploy.py logs --panel
python docker/deploy.py stop
python docker/deploy.py update --check
```

`up` 会检查上游有无新提交。需要更新部署脚本和 SASH 时，执行以下命令。

```sh
git pull --ff-only origin lumine2-deploy
python docker/deploy.py update --check
python docker/deploy.py update --apply
```

`update --apply` 要求当前会话空闲。它先构建候选镜像并检查 GPU 内核，再切换并验证推理。验证失败时恢复旧服务。更新时默认继续使用已选的本地运行镜像。用 `update --apply --standard-build` 可以改用标准 CUDA 构建，也可以用 `update --apply --runtime-image 镜像名` 换成本地的其他镜像。

面板展示部署信息、SASH 健康状态、游戏提示词和整卡指标。GPU 使用率、显存和功耗每 3 秒采样一次，在内存中保留约 2 分钟。整卡指标包含游戏及其他程序，驱动不提供的字段显示为不可用。若无法下载面板默认的 `python:3.13-slim` 镜像，可在运行 `up` 前将 `LUMINE_PANEL_IMAGE` 设为含 Python 3.10 或更高版本的本地镜像。

## 已验证范围

已在 Docker Desktop／WSL2 的 RTX 5090 上验证复用运行镜像构建、视觉推理和管理页遥测。标准镜像全新构建和实体双卡 TP=2 单列验收。Ampere 容器验证在上游 #24 合并后进行。 [实测记录](docs/verification.md) · [Ampere PR](https://github.com/LumineResearch/Lumine2/pull/24)
