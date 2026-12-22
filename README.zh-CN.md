# lumine2-docker-deploy 部署指南

Lumine2 Docker Deploy 是 Lumine2 SASH 推理服务的社区 Docker 部署。原生 HTTP API 默认监听 `127.0.0.1:8000`，可选的只读面板默认监听 `127.0.0.1:8013`。API 使用 OpenAI 风格的响应外壳，但返回 SASH 动作标记并维护共享会话。[Lumine2 上游](https://github.com/LumineResearch/Lumine2)

[English](README.md) · [机器命令行与第三方接入](docs/integrations.md)

## 环境要求

- Linux `amd64` 需要 NVIDIA 显卡、Docker Engine 和 Docker Compose 2.24.4 或更新版本。 [NVIDIA 容器工具包安装说明](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html)
- Windows 10/11 需要支持 WSL2 CUDA 的 NVIDIA 驱动，并在 Docker Desktop 中启用 WSL2 后端。 [NVIDIA CUDA on WSL 文档](https://docs.nvidia.com/cuda/wsl-user-guide/index.html)
- 宿主机安装 Python 3.10+。仅使用克隆和 `git pull` 路线时才需要 Git。服务镜像自带 Python 3.13 环境。
- 准备本地 Lumine2 权重，或让服务从 Hugging Face 下载。为镜像、依赖、权重和缓存留出磁盘空间。

## Windows：双击启动

1. 先启动 Docker Desktop，并使用 WSL2 后端。
2. [下载部署 ZIP](https://github.com/UNSaWEN/Lumine2/archive/refs/heads/lumine2-docker-deploy.zip)，解压到可写目录。也可以用下方的 [Git 克隆方式](#命令行方式)。
3. 双击解压目录中的 **`lumine2-docker-deploy.bat`**。输入 `L` 再按回车，可切换中文和英文。
4. 首次启动时选择已有的完整权重目录，或下载官方 [Lumine2](https://huggingface.co/LumineResearch/Lumine2) / [Lumine2-EN](https://huggingface.co/LumineResearch/Lumine2-EN)。只有检测到多张显卡时才需要选择 GPU。以后可沿用已保存的配置继续启动，菜单会在浏览器打开管理面板。

菜单还能查看状态、最近 100 行服务日志、停止服务，以及检查或应用 SASH 更新。应用更新前会提示确认。首次启动会构建固定版本的 SASH 镜像、检查 GPU 内核，并用测试画面验证推理。本机原生客户端和 CLI 使用 `http://127.0.0.1:8000/v1/chat/completions`，面板默认是 `http://127.0.0.1:8013/`。两个端口都只绑定本机。其他来源的浏览器页面和自定义 Host 请求不属于此本机 API 接入方式。

要更新**部署菜单与构建文件**，下载并解压最新 ZIP，将文件覆盖到原安装目录，保留其中的 `.lumine2`。想用新构建文件和最新 SASH 重建服务时，重新打开 `lumine2-docker-deploy.bat`，选择「应用上游 SASH 更新」。

此双击入口受到 [zaodonganqi 原版 Lumine2 Desktop](https://github.com/zaodonganqi/Lumine2-desktop)启发。原版桌面端也能通过手动客户端地址连接本机 Docker 服务。[桌面端接入方法](docs/integrations.md#lumine2-desktop)

## 命令行方式

在 Windows PowerShell 或 Linux 终端中克隆部署分支，使用底层命令：

```sh
git clone --single-branch --branch lumine2-docker-deploy https://github.com/UNSaWEN/Lumine2.git
cd Lumine2
python docker/deploy.py doctor
python docker/deploy.py up --model-dir "本地Lumine2权重目录" --panel
```

从 Hugging Face 下载时，改用 `python docker/deploy.py up --model-repo LumineResearch/Lumine2 --panel`（英文版用 `LumineResearch/Lumine2-EN`）。用 `--port`、`--panel-port` 修改宿主端口；多卡时用一个 `--gpu GPU-UUID` 指定单卡，或给受支持的 TP=2 组合传两次。面板默认显示固定上游版本的提示词；`--rules-dir "客户端的 prompts/games 目录"` 可显示自己的规则。

脚本和智能体可使用 `status --json`、`infer --image ... --instruction ... --json` 和 `reset --json`。 [CLI 示例与会话规则](docs/integrations.md#cli)

```sh
python docker/deploy.py logs
python docker/deploy.py stop
python docker/deploy.py update --check
git pull --ff-only origin lumine2-docker-deploy
python docker/deploy.py update --apply
```

`git pull` 更新部署文件。`update --apply` 使用新的构建文件和 SASH 准备候选镜像，在会话空闲时切换。验证推理失败时会恢复旧服务。首次启动用 `up --runtime-image 镜像名` 可复用兼容本地 SASH 镜像的依赖。要改用标准 CUDA 构建，可执行 `update --apply --standard-build`。

默认 Docker Compose 项目 ID 仍为 `lumine2-deploy`，已有容器和部署状态沿用原项目。[CLI 接入与会话交接](docs/integrations.md#cli)

面板展示部署信息、SASH 健康状态、游戏提示词和整卡指标。GPU 使用率、显存和功耗每 3 秒采样一次，在内存中保留约 2 分钟。整卡指标包含游戏及其他程序，驱动不提供的字段显示为不可用。若无法下载面板默认的 `python:3.13-slim` 镜像，可在运行 `up` 前将 `LUMINE_PANEL_IMAGE` 设为含 Python 3.10 或更高版本的本地镜像。

## 官方基准测试

在空闲时执行 `python docker/deploy.py stop`，再运行 `python docker/deploy.py bench`。它在临时容器中使用已部署的 GPU 和权重执行官方 `sash.bench --smoke`。加 `--audit-only` 可跳过延迟测试。查看报告中的 PASS、WARN 和 FAIL，结束后用 `python docker/deploy.py up` 恢复服务。

面板和 `status --json` 显示 SASH 报告的推理 GPU。面板按 UUID 核对它是否属于所选设备。双卡模式下，该字段只标识服务进程报告的那张卡。旧版服务缺少字段时显示未知。

## 已验证范围

已在 Docker Desktop／WSL2 的 RTX 5090 上验证复用运行镜像构建、合成画面推理和管理页遥测。Desktop 客户端仅通过协议层测试，未验证 GUI 截图和游戏输入。标准镜像全新构建和实体双卡 TP=2 单列验收。Ampere 容器验证在上游 #24 合并后进行。 [实测记录](docs/verification.md) · [Ampere PR](https://github.com/LumineResearch/Lumine2/pull/24)
