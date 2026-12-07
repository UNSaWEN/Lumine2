# Client integration ideas / 客户端接入设想

**Status: TODO.** This repository deploys the SASH server and a read-only dashboard. It does not include adapters for the projects below. The existing [Lumine2 Windows client](https://github.com/LumineResearch/Lumine2/tree/main/client) remains the working capture and input path.

**当前状态：待实现。** 本仓库提供 SASH 服务和只读面板，尚未为下列项目实现适配器。目前可使用[上游 Lumine2 Windows 客户端](https://github.com/LumineResearch/Lumine2/tree/main/client)进行画面采集与输入执行。

| Project / 项目 | First useful integration / 首个可行接入点 |
| --- | --- |
| [BetterGI](https://github.com/babalae/better-genshin-impact) | Explore a JavaScript bridge that sends captured frames to the local SASH API and maps returned actions to BetterGI's capture/input facilities. Check its script HTTP permission and manifest allowlist before implementing; no bridge exists here yet. / 探索 JS 桥接，向本机 SASH API 发送画面并映射按键；实施前核实脚本 HTTP 权限与 manifest 白名单。 |
| [OneDragon family](https://github.com/OneDragon-Anything/ZenlessZoneZero-OneDragon) | Start with the [ZenlessZoneZero-OneDragon application plugin system](https://github.com/OneDragon-Anything/ZenlessZoneZero-OneDragon/blob/main/docs/develop/one_dragon/modules/application_plugin_system.md). A plugin could own frame capture, action translation and session handoff. / 先从绝区零一条龙的应用插件机制试点，由插件负责采集、动作转换和会话交接。 |
| [March7thAssistant](https://github.com/moesnow/March7thAssistant) | Use its documented `m7a.exe` command-line entry for task orchestration as a first step; game-frame and input bridging would be a separate piece of work. / 首先研究 `m7a.exe` 的任务编排入口，画面与输入桥接需另行实现。 |
| [MaaEnd](https://github.com/MaaEnd/MaaEnd/blob/v2/README.en.md) | Investigate a MaaFramework custom action that calls the local SASH API and translates the result through MaaEnd's controller. / 探索 MaaFramework 自定义动作调用本机 SASH API，并通过 MaaEnd 控制器执行结果。 |

Every adapter must respect SASH's single-session behavior: one controller owns a session at a time, concurrent inference can return HTTP 409, and a controller handoff should call `POST /reset` before the next client starts. The Docker API is published on localhost; these ideas do not require changing server authentication or exposing it to a LAN.

每个适配器都要遵守 SASH 的单会话约束：同一时刻只由一个控制器驱动，并发推理可能返回 HTTP 409；控制器切换时应在新客户端开始前调用 `POST /reset`。Docker API 仅发布在本机，无需为这些设想开放局域网访问。
