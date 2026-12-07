# Client integration / 客户端接入

## CLI

首次启动用 `up`。之后，`status`、`infer` 和 `reset` 通过保存的部署信息连接本机 SASH。指定项目时，把 `--project NAME` 放在子命令前。脚本可读取标准输出中的 JSON，并检查进程退出码。这是本机原生 HTTP/CLI 接入；其他来源的浏览器页面和自定义 Host 请求不受支持。 [部署命令](../README.zh-CN.md#命令行方式)

Use `up` for the initial deployment. Then `status`, `infer` and `reset` use the saved deployment and the localhost SASH API. Put the optional `--project NAME` before the subcommand. Read JSON from stdout and check the process exit code. This is a native local HTTP/CLI integration; browser cross-origin calls and custom Host requests are not supported. [Deployment commands](../README.md#command-line-alternative)

```sh
python docker/deploy.py status --json
python docker/deploy.py infer --image frame.jpg --instruction "Move toward the yellow circle" --json
```

`status --json` 返回 `schema_version` 和 `state`。状态查询成功时退出码为 0，服务是否就绪由 `state` 判断，取值为 `unconfigured`、`unavailable` 或 `ready`。有部署记录时可读取 `api_url`、`deployment_revision` 和 `upstream_revision`。运行中的 SASH 还会提供 `health.busy` 和 `health.cached_turns`。

`status --json` reports `schema_version` and a `state` of `unconfigured`, `unavailable`, or `ready`. Exit code 0 means the query succeeded. Inspect `state` for readiness. When a deployment is recorded, the output includes `api_url`, `deployment_revision`, and `upstream_revision`. A ready server also reports `health.busy` and `health.cached_turns`.

`infer` 接受 JPEG 或 PNG。用 `--instruction` 套用随部署保存的 SASH 提示词模板，或用 `--prompt-file prompt.txt` 提供完整系统提示词。可用 `--timeout SECONDS` 设置超时。`infer --json` 返回原有 SASH 响应，从 `choices[0].message.content` 取得动作文本。调用方负责解析该文本并决定是否执行。 [上游动作解析器](https://github.com/LumineResearch/Lumine2/blob/7132939a518057f395e9ddc58a70b0a3c06b433b/client/lumine2_client/model/action_protocol.py)

`infer` accepts a JPEG or PNG image. Choose `--instruction` to use the deployed SASH template or `--prompt-file prompt.txt` for a complete system prompt. Set `--timeout SECONDS` if needed. The JSON response contains the upstream text at `choices[0].message.content`. The caller parses it and decides whether to dispatch input. [Upstream action parser](https://github.com/LumineResearch/Lumine2/blob/7132939a518057f395e9ddc58a70b0a3c06b433b/client/lumine2_client/model/action_protocol.py)

SASH 会话由控制器独占。在旧控制器退出后，可用 `python docker/deploy.py reset --json` 显式清除会话。推理或重置遇到冲突时退出码为 1，错误 JSON 包含 `http_status: 409`。推理超时后，先查 `status --json`，再由调用方决定如何继续。

Use one controller per SASH instance. After the old controller exits, `python docker/deploy.py reset --json` clears the shared session. A conflict exits with code 1 and includes `http_status: 409` in JSON. After an inference timeout, use `status --json` to assess the session before issuing another frame.

## Lumine2 Desktop

Lumine2 Desktop 由 zaodonganqi 开发。 Lumine2 Desktop is developed by zaodonganqi. [原项目 / Original project](https://github.com/zaodonganqi/Lumine2-desktop)

在同一台 Windows 电脑上运行 Lumine2 Desktop v1.1.5 时，选择「客户端」，进入「客户端配置」并选「手动地址」。IPv4 填 `127.0.0.1`，端口填部署时的 `--port`，默认是 `8000`。例如用 `--port 8012` 启动时填 `8012`。点击「测试连接」，通过后保存。 [Desktop v1.1.5](https://github.com/zaodonganqi/Lumine2-desktop/releases/tag/v1.1.5)

Desktop 会检查 SASH 的 `/health`，再使用普通 HTTP 发送图像和重置会话。游戏选择、截图和键鼠操作由 Desktop 管理，Docker 管理页继续显示版本和 GPU 遥测。Desktop 网页界面默认使用 `8765`，Docker 管理页默认使用 `8013`。 [Desktop 连接实现](https://github.com/zaodonganqi/Lumine2-desktop/blob/407e24e34596f4aedd5a193ff8615d7abf9beeda/panel/app.py#L566-L580)

Desktop 使用自己的 Windows 客户端环境和提示词目录，模型权重由 Docker 服务读取。如果希望在 Docker 面板里查看 Desktop 的规则，可以将部署的 `--rules-dir` 指向 Desktop 实际使用的 `client/prompts/games`。 [Desktop 运行目录](https://github.com/zaodonganqi/Lumine2-desktop/blob/407e24e34596f4aedd5a193ff8615d7abf9beeda/panel/app.py#L42-L59)

On the same Windows machine, set Lumine2 Desktop v1.1.5 to **Client** mode. Open **Client settings**, select the manual address, and enter `127.0.0.1` with the Docker API port. The default is `8000`, or use `8012` if you started the deployment with `--port 8012`. Test the connection, then save it. The client uses the existing SASH HTTP routes. [Desktop client transport](https://github.com/zaodonganqi/Lumine2-desktop/blob/407e24e34596f4aedd5a193ff8615d7abf9beeda/client/lumine2_client/model/client.py)

Desktop uses its own Windows client runtime and prompt directory. The Docker server uses the existing model checkpoint. To display the desktop prompts in the Docker dashboard, point `--rules-dir` to Desktop's `client/prompts/games` directory.

Desktop v1.1.5 的客户端代码已通过合成画面的 HTTP 推理和重置验收。该路径使用常规 JSON 图像请求，Desktop 会按服务端能力选择传输。 The v1.1.5 client also passed a synthetic-frame HTTP inference and reset against this Docker deployment. [实测 / Verification](verification.md)

## Adapter TODO / 待接入工具

The following adapters remain TODO. The official Lumine2 Windows client and Lumine2 Desktop already provide Windows capture and input. [Official Windows client](https://github.com/LumineResearch/Lumine2/tree/main/client)

| Project / 项目 | First useful integration / 首个可行接入点 |
| --- | --- |
| [BetterGI](https://github.com/babalae/better-genshin-impact) | Explore a JavaScript bridge that sends captured frames to the local SASH API and maps returned actions to BetterGI's capture/input facilities. Check its script HTTP permission and manifest allowlist before implementing; no bridge exists here yet. / 探索 JS 桥接，向本机 SASH API 发送画面并映射按键；实施前核实脚本 HTTP 权限与 manifest 白名单。 |
| [OneDragon family](https://github.com/OneDragon-Anything/ZenlessZoneZero-OneDragon) | Start with the [ZenlessZoneZero-OneDragon application plugin system](https://github.com/OneDragon-Anything/ZenlessZoneZero-OneDragon/blob/main/docs/develop/one_dragon/modules/application_plugin_system.md). A plugin could own frame capture, action translation and session handoff. / 先从绝区零一条龙的应用插件机制试点，由插件负责采集、动作转换和会话交接。 |
| [March7thAssistant](https://github.com/moesnow/March7thAssistant) | Use its documented `m7a.exe` command-line entry for task orchestration as a first step; game-frame and input bridging would be a separate piece of work. / 首先研究 `m7a.exe` 的任务编排入口，画面与输入桥接需另行实现。 |
| [MaaEnd](https://github.com/MaaEnd/MaaEnd/blob/v2/README.en.md) | Investigate a MaaFramework custom action that calls the local SASH API and translates the result through MaaEnd's controller. / 探索 MaaFramework 自定义动作调用本机 SASH API，并通过 MaaEnd 控制器执行结果。 |

Every adapter must respect SASH's single-session behavior: one controller owns a session at a time, concurrent inference can return HTTP 409, and a controller handoff should call `POST /reset` before the next client starts. The Docker API is published on localhost; these ideas do not require changing server authentication or exposing it to a LAN.

每个适配器都要遵守 SASH 的单会话约束：同一时刻只由一个控制器驱动，并发推理可能返回 HTTP 409；控制器切换时应在新客户端开始前调用 `POST /reset`。Docker API 仅发布在本机，无需为这些设想开放局域网访问。
