# Lumine2 Deploy 部署指南

这是 [Lumine2](https://github.com/LumineResearch/Lumine2) SASH 推理服务的社区 Docker 打包，与上游模型和客户端分开维护。API 默认监听 `127.0.0.1:8000`；可选的只读面板监听 `127.0.0.1:8013`。

[English](README.md) · [第三方接入设想](docs/integrations.md)

## 环境要求

- Linux `amd64`：NVIDIA 显卡、Docker Engine、Docker Compose 2.24.4+ 和 [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html)。Windows 10/11：支持 WSL2 CUDA 的 NVIDIA 驱动，以及启用 WSL2 后端的 Docker Desktop。参见 [NVIDIA CUDA on WSL 文档](https://docs.nvidia.com/cuda/wsl-user-guide/index.html)。
- 宿主机安装 Python 3.10+ 和 Git。服务镜像自带 Python 3.13 环境。
- 准备本地 Lumine2 权重，或使用 Hugging Face 自动下载；为镜像、依赖、权重和缓存留出磁盘空间。

## 启动

在 PowerShell 或 Linux 终端中：

```sh
git clone --single-branch --branch lumine2-deploy https://github.com/UNSaWEN/Lumine2.git
cd Lumine2
python docker/deploy.py doctor
```

从下面两种权重来源中选一种。本地权重目录会只读挂载：

```sh
python docker/deploy.py up --model-dir "本地Lumine2权重目录" --panel
```

也可以下载官方权重，保存在持久化的 Docker 缓存卷中：

```sh
python docker/deploy.py up --model-repo LumineResearch/Lumine2 --panel
```

首次 `up` 使用 `upstream.lock.json` 固定的 SASH 提交构建镜像，检查 GPU 内核，启动服务并通过测试画面验证一次推理。`doctor` 在首次构建前检查 Docker 和 Compose，容器 GPU 访问在 `up` 时检查。有多张显卡时用 `--gpu GPU-UUID` 指定一张；受支持的同类双卡可传两次 `--gpu` 启用 TP=2。用 `--port`、`--panel-port` 调整宿主端口。`--rules-dir "Lumine2/client/prompts/games的路径"` 可让面板显示自己的游戏提示词；未设置时显示固定上游版本内置的提示词。

API：`http://127.0.0.1:8000/v1/chat/completions` · 面板：`http://127.0.0.1:8013/`。将 Lumine2 客户端的 `MODEL_API_URL` 指向 API 地址。两个宿主端口都只绑定本机回环地址。

如果已有兼容的本地 SASH 镜像，希望复用其大体积依赖，可在首次启动时加 `--runtime-image 已有镜像名`。此构建会核对已安装的依赖版本，并把固定版本的 SASH 源码复制到新镜像。普通构建使用 NVIDIA CUDA 基础镜像和项目固定的依赖。

## 日常操作和更新

```sh
python docker/deploy.py logs
python docker/deploy.py logs --panel
python docker/deploy.py stop
python docker/deploy.py update --check
```

`up` 也会检查上游有无新提交，只提示，不自动应用。更新部署脚本后，再更新运行中的 SASH：

```sh
git pull --ff-only origin lumine2-deploy
python docker/deploy.py update --check
python docker/deploy.py update --apply
```

`update --apply` 先构建后切换；存在活动会话时拒绝切换，推理验证失败时恢复旧服务。当前部署若复用了运行镜像，更新时默认继续复用；`update --apply --standard-build` 可改用普通构建。`update --apply --runtime-image 镜像名` 可换用另一个本地运行镜像。

面板展示部署信息、`/health`、只读游戏规则，以及所选显卡的整卡指标。每 3 秒采样一次，在内存中保留约 2 分钟。整卡指标包含游戏及其他程序。WSL2 下 NVIDIA 可能不提供 GPU 使用率或进程指标；缺失字段显示为不可用，面板仍可在没有 GPU 访问时工作。面板不挂载 Docker socket。

## 已验证范围

先前的 Docker PR 曾用已缓存的 CUDA 依赖构建，并在 RTX 5090 上通过 SASH GPU 冒烟测试。这个独立仓库的镜像复用构建、从默认 NVIDIA 镜像全新构建，以及双实体 GPU 的 TP=2 运行仍待端到端验证。上游 [#24 Ampere SM80/SM86 支持](https://github.com/LumineResearch/Lumine2/pull/24) 合并后还需另做容器验证。当前打包面向 Linux `amd64` 上的 NVIDIA CUDA；上游实验性 ROCm 路线需要不同运行环境。
