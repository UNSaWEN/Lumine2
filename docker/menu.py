"""Interactive Windows entry point for the existing deployment commands."""

from __future__ import annotations

from pathlib import Path
import webbrowser

import deploy
from preflight import DeployError


MENUS = (
    """
lumine2-docker-deploy
1  启动或恢复部署
2  打开管理页
3  检查环境和服务状态
4  查看最近的服务日志
5  检查上游 SASH 更新
6  应用上游 SASH 更新
7  停止服务
L  English    Q  退出""",
    """
lumine2-docker-deploy
1  Start or resume
2  Open dashboard
3  Check environment and service status
4  View recent server logs
5  Check upstream SASH for updates
6  Apply upstream SASH update
7  Stop service
L  中文    Q  Quit""",
)
COMMANDS = {
    "3": ["doctor"],
    "4": ["logs", "--once"],
    "5": ["update", "--check"],
    "6": ["update", "--apply"],
    "7": ["stop"],
}


def choose_model(text) -> list[str] | None:
    while True:
        print(text("1  使用已有权重\n2  下载官方中文权重\n3  下载官方英文权重",
                   "1  Use a local checkpoint\n2  Download the Chinese model\n3  Download the English model"))
        choice = input(text("选择权重来源（回车返回）> ", "Model source (Enter to go back)> ")).strip()
        if choice == "1":
            path = input(text("把包含 config.json 的目录拖入窗口，或粘贴目录路径> ",
                              "Drop the directory containing config.json here, or paste its path> "))
            path = path.strip().removeprefix('"').removesuffix('"')
            if not path:
                return None
            local = Path(path).expanduser()
            if not local.is_dir():
                print(text("找不到该目录，请确认选的是权重目录。", "Directory not found. Choose the checkpoint directory."))
                continue
            return ["--model-dir", str(local)]
        if choice in ("2", "3"):
            confirmation = input(text("将下载约 20 GB 权重并缓存到 Docker 卷。继续？[y/N] ",
                                      "Download about 20 GB of weights into a Docker volume? [y/N] "))
            if confirmation.strip().lower() != "y":
                return None
            return ["--model-repo", deploy.DEFAULT_MODEL + ("-EN" if choice == "3" else "")]
        if not choice:
            return None
        print(text("请输入 1、2 或 3。", "Enter 1, 2, or 3."))


def choose_gpu_ids(gpus: list[dict], text) -> list[str]:
    for number, gpu in enumerate(gpus, 1):
        print(f"{number}  {gpu['name']}  (SM {gpu['compute_capability']}, {gpu['free_mib']} MiB free)")
    while True:
        answer = input(text("输入一张卡的编号，或用空格分隔两张同算力的卡（回车取消）> ",
                            "Enter one number or two matching GPUs separated by a space (Enter to cancel)> "))
        values = answer.replace(",", " ").split()
        if not values:
            raise KeyboardInterrupt
        if (len(values) in (1, 2) and all(value.isascii() and value.isdecimal() and len(value) <= 4
                                          for value in values)):
            indices = [int(value) for value in values]
            if all(1 <= index <= len(gpus) for index in indices):
                uuids = [gpus[index - 1]["uuid"] for index in indices]
                try:
                    deploy.select_gpus(gpus, uuids)
                except DeployError as error:
                    print(error)
                    continue
                return uuids
        print(text("请输入列表中的编号，例如 1 或 1 2。", "Use numbers from the list, for example 1 or 1 2."))


def open_dashboard(project: deploy.Project, text) -> None:
    active = project.current()
    if not active or not active.panel:
        print(text("请先选择 1 启动部署和管理页。", "Choose 1 to start the deployment and dashboard first."))
        return
    url = f"http://127.0.0.1:{active.panel_port}/"
    try:
        status = deploy.local_request(active.panel_port, "/api/status", timeout=2)
        if "deployment" not in status or "server" not in status:
            raise DeployError("Unexpected dashboard response")
    except DeployError:
        print(text("管理页尚未就绪。请选择 1 启动，或选择 3 检查状态。",
                   "The dashboard is unavailable. Choose 1 to start it or 3 to check status."))
        return
    print(url)
    try:
        webbrowser.open(url)
    except (webbrowser.Error, OSError) as error:
        print(error)


def main() -> int:
    english = False
    project = deploy.Project(deploy.DEFAULT_PROJECT, deploy.STATE_DIR / deploy.DEFAULT_PROJECT)

    def text(chinese: str, translated: str) -> str:
        return translated if english else chinese

    while True:
        try:
            print(MENUS[english], flush=True)
            choice = input(text("请选择> ", "Choose> ")).strip().lower()
            if choice == "q":
                return 0
            if choice == "l":
                english = not english
                continue
            if choice == "2":
                open_dashboard(project, text)
                continue
            if choice == "1":
                model = [] if project.current() else choose_model(text)
                if model is None:
                    continue
                if deploy.main(["up", "--panel", *model], choose_gpus=lambda gpus: choose_gpu_ids(gpus, text)) == 0:
                    open_dashboard(project, text)
                continue
            if choice in COMMANDS:
                if choice == "6" and input(text("应用上游更新？[y/N] ", "Apply the upstream update? [y/N] ")).strip().lower() != "y":
                    continue
                deploy.main(COMMANDS[choice])
                continue
            print(text("请选择菜单中的选项。", "Choose an option from the menu."))
        except (EOFError, KeyboardInterrupt):
            return 0
        except (DeployError, OSError, ValueError) as error:
            print(error)


if __name__ == "__main__":
    raise SystemExit(main())
