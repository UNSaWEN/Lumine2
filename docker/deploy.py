"""Start, inspect and update a Lumine2 Docker deployment."""

from __future__ import annotations

import argparse
import base64
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import socket
import stat
import struct
import subprocess
import sys
import tempfile
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener, urlopen
from uuid import uuid4
from zipfile import BadZipFile, ZipFile
import zlib

from preflight import DeployError, check_docker, check_model_dir, inspect_gpus, select_gpus

UPSTREAM = "https://github.com/LumineResearch/Lumine2.git"
UPSTREAM_API = "https://api.github.com/repos/LumineResearch/Lumine2"
ROOT = Path(__file__).resolve().parents[1]
DOCKER_DIR = ROOT / "docker"
STATE_DIR = ROOT / ".lumine2"
# Keep the existing Compose project and state directory across the public name change.
DEFAULT_PROJECT = "lumine2-deploy"
SOURCE_LABEL = "org.opencontainers.image.revision"
PACKAGING_LABEL = "io.github.unsawen.lumine2-deploy.commit"
DEFAULT_MODEL = "LumineResearch/Lumine2"
COMMIT = re.compile(r"[0-9a-f]{40}")
MAX_SOURCE_DOWNLOAD = 64 * 1024**2
MAX_SOURCE_EXPANDED = 256 * 1024**2
MAX_SOURCE_FILES = 10_000
MAX_CLIENT_IMAGE = 10 * 1024**2
WINDOWS_DEVICE = re.compile(r"(?:con|prn|aux|nul|conin\$|conout\$|com[1-9¹²³]|lpt[1-9¹²³])", re.IGNORECASE)
COMPOSE_FILES = (
    "compose.yaml", "compose.local.yaml", "compose.tp2.yaml",
    "compose.panel.yaml", "compose.telemetry.yaml",
)
RECIPE_FILES = (
    "Dockerfile", "deploy.py", "preflight.py", "guard/guarded_server.py", "guard/make_start.py",
    *COMPOSE_FILES,
)


class ApiError(DeployError):
    def __init__(self, operation: str, error: HTTPError):
        super().__init__(f"{operation}: {error}")
        self.http_status = error.code


class NoLocalRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


LOCAL_HTTP = build_opener(ProxyHandler({}), NoLocalRedirect())


def run(*args: str, env=None, capture=False, timeout=None) -> str:
    try:
        result = subprocess.run(
            args, env=env, capture_output=capture, text=True, timeout=timeout, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise DeployError(f"{args[0]}: {exc}") from exc
    if result.returncode:
        detail = (result.stderr or result.stdout or "").strip() if capture else ""
        command = " ".join(args[:2])
        raise DeployError(f"{command} exited with {result.returncode}" + (f": {detail}" if detail else ""))
    return (result.stdout or "").strip()


def upstream_head() -> tuple[str, str]:
    try:
        output = run("git", "ls-remote", "--symref", UPSTREAM, "HEAD", capture=True, timeout=10)
        lines = [line.split("\t") for line in output.splitlines() if line.endswith("\tHEAD")]
        branch = next((value.removeprefix("ref: refs/heads/") for value, _ in lines
                       if value.startswith("ref: refs/heads/")), "")
        revision = next((value for value, _ in lines if COMMIT.fullmatch(value)), "")
        if branch and revision:
            return branch, revision
    except DeployError:
        pass
    try:
        with urlopen(upstream_request(UPSTREAM_API), timeout=12) as response:
            branch = json.load(response)["default_branch"]
        with urlopen(upstream_request(f"{UPSTREAM_API}/commits/{quote(branch, safe='')}"), timeout=12) as response:
            revision = json.load(response)["sha"]
        if isinstance(revision, str) and COMMIT.fullmatch(revision):
            return branch, revision
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise DeployError(f"Could not check the upstream SASH version: {error}") from error
    raise DeployError("Could not identify the upstream default branch and commit")


def local_head() -> str:
    if not (ROOT / ".git").exists():
        return archive_revision()
    status = run("git", "-C", str(ROOT), "status", "--porcelain", "--",
                 "docker", "panel", "upstream.lock.json", capture=True, timeout=15)
    if status:
        raise DeployError("Commit local deployment changes before building so the image identifies its recipe")
    revision = run("git", "-C", str(ROOT), "log", "-1", "--format=%H", "--",
                   "docker", "panel", "upstream.lock.json", capture=True, timeout=15)
    if not COMMIT.fullmatch(revision):
        raise DeployError("Could not determine the deployment commit")
    return revision


def archive_revision() -> str:
    recipe = [
        ROOT / "upstream.lock.json",
        *(DOCKER_DIR / name for name in RECIPE_FILES),
        *(ROOT / "panel").glob("*.py"),
    ]
    if not (ROOT / "panel" / "__main__.py").is_file() or any(not path.is_file() for path in recipe):
        raise DeployError("Extract the complete lumine2-docker-deploy ZIP before building")
    digest = hashlib.sha256()
    for path in sorted(recipe):
        digest.update(path.relative_to(ROOT).as_posix().encode("utf-8") + b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def locked_revision() -> str:
    try:
        revision = json.loads((ROOT / "upstream.lock.json").read_text(encoding="utf-8"))["revision"]
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise DeployError("Could not read the pinned SASH commit from upstream.lock.json") from error
    if not isinstance(revision, str) or not COMMIT.fullmatch(revision):
        raise DeployError("upstream.lock.json must pin a full SASH commit")
    return revision


@contextmanager
def upstream_source(project: Project, revision: str):
    if not COMMIT.fullmatch(revision):
        raise DeployError("The SASH source requires a full commit")
    with tempfile.TemporaryDirectory(prefix="upstream-", dir=project.directory) as directory:
        archive = Path(directory) / "source.zip"
        try:
            request = upstream_request(f"{UPSTREAM_API}/zipball/{revision}")
            with urlopen(request, timeout=35) as response, archive.open("wb") as destination:
                remaining = MAX_SOURCE_DOWNLOAD
                while chunk := response.read(1024**2):
                    remaining -= len(chunk)
                    if remaining < 0:
                        raise DeployError("The upstream source download exceeds the size limit")
                    destination.write(chunk)
            with ZipFile(archive) as source:
                root = unpack_source(source, Path(directory), revision)
        except (OSError, BadZipFile, ValueError, RuntimeError) as error:
            raise DeployError(f"Could not fetch SASH {revision[:12]}: {error}") from error
        yield Path(directory) / root


def unpack_source(source: ZipFile, directory: Path, revision: str) -> str:
    entries = source.infolist()
    if len(entries) > MAX_SOURCE_FILES:
        raise DeployError("The upstream source archive contains too many entries")
    roots = {entry.filename.split("/", 1)[0] for entry in entries}
    if len(roots) != 1:
        raise DeployError("The upstream source archive has an unexpected directory layout")
    root = roots.pop()
    identifier = root.rsplit("-", 1)[-1]
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", root) or len(identifier) < 7 or not revision.startswith(identifier):
        raise DeployError("The upstream source archive does not match the requested commit")
    prefixes = (f"{root}/server/", f"{root}/client/prompts/games/")
    remaining = MAX_SOURCE_EXPANDED
    seen = set()
    for entry in entries:
        name = entry.filename
        if entry.is_dir() or not name.startswith(prefixes):
            continue
        path = PurePosixPath(name)
        key = name.casefold()
        if (name != entry.orig_filename or name != path.as_posix()
                or ".." in path.parts or "\\" in name or ":" in name
                or key in seen or stat.S_ISLNK(entry.external_attr >> 16)
                or any(part.endswith((".", " ")) or WINDOWS_DEVICE.fullmatch(part.split(".", 1)[0].rstrip())
                       for part in path.parts)):
            raise DeployError("The upstream source archive contains an unsupported file path")
        remaining -= entry.file_size
        if remaining < 0 or entry.file_size > MAX_SOURCE_DOWNLOAD:
            raise DeployError("The upstream source archive exceeds the extraction size limit")
        seen.add(key)
        destination = directory.joinpath(*path.parts)
        destination.parent.mkdir(parents=True, exist_ok=True)
        with source.open(entry) as contents, destination.open("xb") as output:
            shutil.copyfileobj(contents, output)
    return root


def upstream_request(url: str) -> Request:
    return Request(url, headers={"User-Agent": "lumine2-docker-deploy"})


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    temporary.replace(path)


def model_ref(repo: str, revision: str) -> str:
    if not re.fullmatch(r"[\w][\w.-]*/[\w][\w.-]*", repo, re.ASCII):
        raise DeployError("Model repository must be a Hugging Face owner/repository")
    if COMMIT.fullmatch(revision):
        return revision
    url = f"https://huggingface.co/api/models/{repo}/revision/{quote(revision, safe='')}"
    try:
        with urlopen(url, timeout=15) as response:
            sha = json.load(response).get("sha")
    except (OSError, ValueError) as exc:
        raise DeployError(f"Could not resolve {repo}@{revision}; pass a model commit or --model-dir: {exc}") from exc
    if not isinstance(sha, str) or not COMMIT.fullmatch(sha):
        raise DeployError(f"Unexpected model revision for {repo}@{revision}")
    return sha


@dataclass(frozen=True)
class Deployment:
    revision: str
    image: str
    gpus: list[str]
    port: int
    model_dir: str
    model_repo: str
    model_revision: str
    tp2_transport: str = "auto"
    tp2_allow_any_pair: bool = False
    packaging_revision: str = ""
    panel: bool = False
    panel_port: int = 8013
    rules_dir: str = ""
    runtime_image: str = ""
    panel_image: str = ""

    def environment(self) -> dict[str, str]:
        return {
            **os.environ,
            "LUMINE_IMAGE": self.image,
            "LUMINE_GPU": self.gpus[0],
            "LUMINE_GPU_2": self.gpus[1] if len(self.gpus) == 2 else "",
            "LUMINE_TP2_TRANSPORT": self.tp2_transport,
            "LUMINE_TP2_ALLOW_ANY_PAIR": "1" if self.tp2_allow_any_pair else "0",
            "LUMINE_PORT": str(self.port),
            "LUMINE_MODEL_DIR": self.model_dir,
            "LUMINE_MODEL_REPO": self.model_repo,
            "LUMINE_MODEL_REVISION": self.model_revision,
        }


class Project:
    def __init__(self, name: str, directory: Path):
        self.name = name
        self.directory = directory
        self.state = directory / "deployment.json"
        self.status = directory / "public" / "status.json"
        self.update_file = directory / "update.json"

    @contextmanager
    def lock(self):
        self.directory.mkdir(parents=True, exist_ok=True)
        with (self.directory / "lock").open("a+b") as lock_file:
            try:
                if os.name == "nt":
                    import msvcrt

                    lock_file.seek(0)
                    msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                raise DeployError("A deployment operation already holds the project lock") from exc
            yield

    def current(self) -> Deployment | None:
        if not self.state.exists():
            return None
        try:
            return Deployment(**json.loads(self.state.read_text(encoding="utf-8")))
        except (OSError, TypeError, ValueError) as exc:
            raise DeployError(f"Cannot read deployment state: {self.state}") from exc

    def save(self, deployment: Deployment) -> None:
        write_json(self.state, asdict(deployment))

    def prepare(self, source: Path, revision: str, packaging: str, runtime_image: str = "") -> str:
        server = source / "server"
        required = ("pyproject.toml", "README.md", "LICENSE", "start.sh", "sash/assets/default_prompt.txt")
        if any(not (server / file).is_file() for file in required):
            raise DeployError("The upstream commit does not contain the SASH files needed to build and verify")
        for name in RECIPE_FILES:
            if not (DOCKER_DIR / name).is_file():
                raise DeployError(f"Deployment checkout is missing docker/{name}")
        tag = f"{packaging[:12]}-{revision[:12]}"
        variant = []
        if runtime_image:
            image_id = run("docker", "image", "inspect", "--format", "{{.Id}}",
                           runtime_image, capture=True, timeout=15)
            tag += "-reuse-" + hashlib.sha256(image_id.encode()).hexdigest()[:10]
            variant = ["--target", "reuse", "--build-arg", f"RUNTIME_IMAGE={runtime_image}"]
        elif os.environ.get("LUMINE_WHEELHOUSE"):
            wheels = Path(os.environ["LUMINE_WHEELHOUSE"]).resolve()
            if not wheels.is_dir():
                raise DeployError("LUMINE_WHEELHOUSE must point to a directory of compatible wheels")
            tag += "-offline"
            variant = ["--build-context", f"wheelhouse={wheels}", "--build-arg", "OFFLINE_WHEELS=1"]
        image = f"{self.name}-sash:{tag}"
        try:
            label = run("docker", "image", "inspect", "--format",
                        f'{{{{index .Config.Labels "{SOURCE_LABEL}"}}}}|'
                        f'{{{{index .Config.Labels "{PACKAGING_LABEL}"}}}}',
                        image, capture=True, timeout=15)
        except DeployError:
            label = None
        if label != f"{revision}|{packaging}":
            print(f"Building {image}", file=sys.stderr)
            run("docker", "build", "--build-context", f"upstream={server}", *variant,
                "--label", f"{SOURCE_LABEL}={revision}", "--label", f"{PACKAGING_LABEL}={packaging}",
                "-t", image, "-f", str(DOCKER_DIR / "Dockerfile"), str(DOCKER_DIR))
        bundle = self.directory / "revisions" / tag
        bundle.mkdir(parents=True, exist_ok=True)
        for name in COMPOSE_FILES:
            shutil.copyfile(DOCKER_DIR / name, bundle / name)
        shutil.copytree(ROOT / "panel", bundle / "panel", dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        rules = bundle / "rules"
        rules.mkdir(exist_ok=True)
        for prompt in (source / "client" / "prompts" / "games").glob("*.txt"):
            if prompt.is_file() and not prompt.is_symlink():
                shutil.copyfile(prompt, rules / prompt.name)
        shutil.copyfile(server / "sash" / "assets" / "default_prompt.txt", bundle / "default_prompt.txt")
        return image

    def bundle(self, deployment: Deployment) -> Path:
        return self.directory / "revisions" / deployment.image.rsplit(":", 1)[1]

    def compose(self, deployment: Deployment, *args: str, capture=False, panel=False, telemetry=False) -> str:
        bundle = self.bundle(deployment)
        files = ["-f", str(bundle / "compose.yaml")]
        if len(deployment.gpus) == 2:
            files += ["-f", str(bundle / "compose.tp2.yaml")]
        if deployment.model_dir:
            files += ["-f", str(bundle / "compose.local.yaml")]
        env = deployment.environment()
        if panel:
            files += ["-f", str(bundle / "compose.panel.yaml")]
            if telemetry:
                files += ["-f", str(bundle / "compose.telemetry.yaml")]
            env.update(
                LUMINE_PANEL_PORT=str(deployment.panel_port),
                LUMINE_PANEL_CODE=str(bundle / "panel"),
                LUMINE_PANEL_STATE_DIR=str(self.status.parent),
                LUMINE_PANEL_RULES_DIR=deployment.rules_dir or str(bundle / "rules"),
            )
            if deployment.panel_image:
                env["LUMINE_PANEL_IMAGE"] = deployment.panel_image
        return run("docker", "compose", "-p", self.name, *files, *args,
                   env=env, capture=capture)

    def read_update(self) -> dict:
        try:
            event = json.loads(self.update_file.read_text(encoding="utf-8"))
            if not isinstance(event, dict):
                raise ValueError("expected an object")
            return event
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as error:
            print(f"Could not read the upstream update record: {error}", file=sys.stderr)
            return {"error": "Update record unavailable. Run update --check to refresh it."}

    def record_update(self, event: dict) -> None:
        write_json(self.update_file, event)
        if self.status.exists():
            try:
                status = json.loads(self.status.read_text(encoding="utf-8"))
                write_json(self.status, {**status, "update": event})
            except (OSError, ValueError, TypeError) as error:
                print(f"Could not refresh dashboard update status: {error}", file=sys.stderr)

    def publish_status(self, deployment: Deployment) -> None:
        settings = {"tp_size": len(deployment.gpus), "tp2_transport": deployment.tp2_transport}
        image_id = None
        verified_at = None
        deployment_drift = None
        try:
            container_id = self.containers(running=True)
            if container_id:
                raw = run("docker", "container", "inspect", container_id, capture=True, timeout=10)
                container = json.loads(raw)[0]
                image_id = container["Image"]
                if container["State"]["Running"]:
                    verified_at = now()
                    labels = container["Config"].get("Labels") or {}
                    deployment_drift = (labels.get(SOURCE_LABEL), labels.get(PACKAGING_LABEL)) != (
                        deployment.revision, deployment.packaging_revision,
                    )
                settings.update(configured_settings(container["Config"]))
        except (DeployError, ValueError, KeyError, IndexError, TypeError) as exc:
            print(f"Could not inspect running container metadata: {exc}", file=sys.stderr)
        status = {
            "deployment_revision": deployment.packaging_revision, "upstream_revision": deployment.revision,
            "image": deployment.image, "image_id": image_id,
            "model_source": "local" if deployment.model_dir else "huggingface",
            "model_name": Path(deployment.model_dir).name if deployment.model_dir else deployment.model_repo,
            "model_revision": None if deployment.model_dir else deployment.model_revision,
            "port": deployment.port, "panel_port": deployment.panel_port, "gpus": deployment.gpus,
            "settings": settings, "verified_at": verified_at, "deployment_drift": deployment_drift,
            "update": self.read_update(),
        }
        write_json(self.status, status)

    def containers(self, *, running=False) -> str:
        filters = (
            "--filter", f"label=com.docker.compose.project={self.name}",
            "--filter", "label=com.docker.compose.service=server",
        )
        mode = () if running else ("-a",)
        return run("docker", "ps", *mode, "-q", *filters, capture=True, timeout=15)


def configured_settings(config: dict) -> dict:
    env = dict(value.split("=", 1) for value in (config.get("Env") or []) if "=" in value)
    settings = {key.lower(): env[key] for key in ("ATTENTION_BACKEND", "KV_CACHE_DTYPE") if env.get(key)}
    limit = env.get("MAX_LEN", "")
    if limit.isdecimal():
        settings["max_len"] = int(limit)
    args = iter(config.get("Cmd") or [])
    for arg in args:
        if arg in ("--reasoning", "--no-reasoning"):
            settings["reasoning"] = arg == "--reasoning"
        flag, delimiter, value = arg.partition("=")
        if flag == "--idle-reset-secs":
            try:
                settings["idle_reset_secs"] = float(value if delimiter else next(args, ""))
            except ValueError:
                pass
    return settings


def local_request(port: int, path: str, body=None, *, timeout=5) -> dict:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"}
    request_id = uuid4().hex if data is not None else None
    if request_id:
        headers["X-Evaluation-Request-Id"] = request_id
    operation = f"{path} on port {port}"
    if request_id:
        operation += f" (request {request_id})"
    request = Request(
        f"http://127.0.0.1:{port}{path}", data, headers=headers,
    )
    try:
        with LOCAL_HTTP.open(request, timeout=timeout) as response:
            value = json.load(response)
    except HTTPError as exc:
        exc.close()
        raise ApiError(operation, exc) from exc
    except (URLError, OSError, ValueError) as exc:
        raise DeployError(f"{operation}: {exc}") from exc
    if not isinstance(value, dict):
        raise DeployError(f"{operation} returned an unexpected response")
    return value


def health(port: int) -> dict:
    result = local_request(port, "/health")
    if result.get("status") != "ok" or result.get("engine") != "sash":
        raise DeployError(f"Port {port} does not report a healthy SASH server")
    return result


def client_status(active: Deployment | None) -> dict:
    status = {
        "schema_version": 1,
        "state": "unconfigured",
        "api_url": None,
        "panel_url": None,
        "upstream_revision": None,
        "deployment_revision": None,
        "health": None,
        "error": None,
    }
    if active is None:
        return status
    status.update(
        state="unavailable",
        api_url=f"http://127.0.0.1:{active.port}/v1/chat/completions",
        panel_url=f"http://127.0.0.1:{active.panel_port}/" if active.panel else None,
        upstream_revision=active.revision,
        deployment_revision=active.packaging_revision or None,
    )
    try:
        result = health(active.port)
    except DeployError as error:
        status["error"] = str(error)
    else:
        fields = ("status", "engine", "busy", "cached_turns", "reasoning", "max_len", "tp_size",
                  "gpu", "gpu_uuid", "gpu_device_index", "gpu_pci_address",
                  "action_window_frames", "reasoning_history_rounds", "force_thinking_steps")
        status.update(state="ready", health={key: result.get(key) for key in fields})
    return status


def infer_frame(project: Project, active: Deployment, args: argparse.Namespace) -> tuple[dict, str]:
    media_types = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png"}
    media_type = media_types.get(args.image.suffix.lower())
    if media_type is None:
        raise DeployError("Choose a JPEG or PNG for --image")
    with args.image.open("rb") as image_file:
        frame = image_file.read(MAX_CLIENT_IMAGE + 1)
    if not frame:
        raise DeployError("The image file is empty")
    if len(frame) > MAX_CLIENT_IMAGE:
        raise DeployError("Choose a JPEG or PNG of at most 10 MiB")

    if args.prompt_file is not None:
        prompt = args.prompt_file.read_text(encoding="utf-8-sig")
        if not prompt.strip():
            raise DeployError("The system prompt file is empty")
    else:
        if not args.instruction.strip():
            raise DeployError("Provide a nonempty --instruction")
        reasoning = health(active.port).get("reasoning")
        if not isinstance(reasoning, bool):
            raise DeployError("The SASH health response is missing its reasoning mode")
        template = (project.bundle(active) / "default_prompt.txt").read_text(encoding="utf-8")
        prompt = template.replace("<thinking_mode>", "Adaptive Thinking" if reasoning else "Instant")
        prompt = prompt.replace("<instruction>", args.instruction)

    image = f"data:{media_type};base64,{base64.b64encode(frame).decode('ascii')}"
    result = local_request(active.port, "/v1/chat/completions", {
        "messages": [
            {"role": "system", "content": prompt},
            {"role": "user", "content": [{"type": "image_url", "image_url": {"url": image}}]},
        ],
        "stream": False,
        "max_tokens": 512,
    }, timeout=args.timeout)
    try:
        content = result["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as error:
        raise DeployError("SASH returned no message content") from error
    if not isinstance(content, str) or not content:
        raise DeployError("SASH returned no message content")
    return result, content


def client_command(project: Project, args: argparse.Namespace) -> None:
    active = project.current()
    if args.command == "status":
        result = client_status(active)
        summary = result["state"]
        if result["api_url"]:
            summary += f" {result['api_url']}"
    elif active is None:
        raise DeployError("No deployment found; run up first")
    elif args.command == "infer":
        result, summary = infer_frame(project, active, args)
    else:
        health(active.port)
        result = local_request(active.port, "/reset", {})
        if result.get("status") != "ok" or result.get("cached_turns") != 0:
            raise DeployError("Could not clear the SASH session")
        summary = "SASH session cleared."
    print(json.dumps(result, ensure_ascii=True) if args.json else summary)


def require_idle(port: int) -> None:
    result = health(port)
    if result.get("busy") is not False or result.get("cached_turns") != 0:
        raise DeployError("The server has an active session. Stop the client and reset the session before switching.")


def require_free_port(port: int) -> None:
    with socket.socket() as check:
        try:
            check.bind(("127.0.0.1", port))
        except OSError as exc:
            raise DeployError(f"Local port {port} is unavailable; choose --port") from exc


def smoke_frame() -> str:
    def chunk(kind: bytes, payload: bytes) -> bytes:
        return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", zlib.crc32(kind + payload))

    width, height = 1280, 720
    rows = (b"\x00" + b"\x32\x43\x50" * 640 + b"\x67\x73\x45" * 640) * height
    data = (
        b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")
    )
    return "data:image/png;base64," + base64.b64encode(data).decode("ascii")


def verify_image(port: int, prompt_path: Path) -> None:
    require_idle(port)
    prompt = prompt_path.read_text(encoding="utf-8")
    system = prompt.replace("<thinking_mode>", "Instant").replace("<instruction>", "Observe the frame and wait.")
    result = local_request(port, "/v1/chat/completions", {
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": [{"type": "image_url", "image_url": {"url": smoke_frame()}}]},
        ],
        "action_only": True,
        "max_tokens": 128,
    }, timeout=90)
    try:
        choices = result.get("choices") or []
        content = choices[0]["message"]["content"] if choices else ""
        if (not isinstance(content, str) or not content.startswith("<|action_start|>")
                or not content.endswith("<|action_end|>") or content.count("<|action_sep|>") != 6):
            raise DeployError("The server did not return a valid action for the test frame")
    except (IndexError, KeyError, TypeError) as exc:
        raise DeployError("Invalid response for the test frame") from exc
    finally:
        reset = local_request(port, "/reset", {})
        if reset.get("status") != "ok" or reset.get("cached_turns") != 0:
            raise DeployError("Could not clear the test inference session")


def server_changed(old: Deployment, new: Deployment) -> bool:
    return replace(old, panel=new.panel, panel_port=new.panel_port,
                   rules_dir=new.rules_dir, panel_image=new.panel_image) != new


def start(project: Project, new: Deployment, old: Deployment | None, prompt_path: Path, *, verify=False) -> None:
    running = bool(project.containers(running=True))
    switching = bool(old and server_changed(old, new))
    if running and old and switching:
        require_idle(old.port)
    if not running or (old and old.port != new.port):
        require_free_port(new.port)

    wait = "600" if running and switching else "1800"
    flags = ("up", "-d", "--no-build", "--pull", "never", "--wait", "--wait-timeout", wait, "server")
    project.compose(new, "config", "--quiet")
    try:
        project.compose(new, *flags)
        if health(new.port).get("tp_size") != len(new.gpus):
            raise DeployError("SASH did not start with the requested GPU count")
        if verify:
            verify_image(new.port, prompt_path)
        project.save(new)
    except (DeployError, OSError, KeyboardInterrupt) as exc:
        try:
            project.compose(new, "logs", "--tail", "60", "server")
        except DeployError as logs_error:
            print(f"Logs unavailable: {logs_error}", file=sys.stderr)
        try:
            if old and running and switching:
                print(f"Restoring {old.image}", file=sys.stderr)
                project.compose(old, *flags)
                if health(old.port).get("tp_size") != len(old.gpus):
                    raise DeployError("Restored SASH server reported an unexpected GPU count")
            elif old is None:
                project.compose(new, "down")
            elif not running:
                project.compose(new, "stop", "server")
        except DeployError as rollback:
            raise DeployError(f"Start failed: {exc}; recovery failed: {rollback}") from exc
        raise


def report_update(project: Project, *, json_output=False) -> tuple[str, str]:
    active = project.current()
    installed = active.revision if active else None
    pinned = locked_revision()
    try:
        branch, revision = upstream_head()
    except DeployError as error:
        project.record_update({"checked_at": now(), "error": str(error)})
        raise
    event = {
        "branch": branch, "revision": revision, "upstream": revision, "checked_at": now(),
        "installed": installed, "pinned": pinned, "different": revision != (installed or pinned),
    }
    project.record_update(event)
    if json_output:
        print(json.dumps(event))
    else:
        reference = installed or pinned
        status = "up to date" if reference == revision else "update available"
        print(f"{branch}: {revision[:12]} ({status}; local reference {reference[:12]})")
    return branch, revision


def check_gpu_kernels(project: Project, deployment: Deployment) -> None:
    print("Checking GPU kernels before loading the model", file=sys.stderr)
    project.compose(deployment, "run", "--rm", "--no-deps", "-T", "--entrypoint", "python",
                    "server", "-m", "sash.check_install", "--smoke")


def benchmark(project: Project, deployment: Deployment, *, audit_only: bool) -> None:
    if project.containers(running=True):
        raise DeployError("The benchmark loads another model. Stop the server first with stop.")
    options = ["--audit-only" if audit_only else "--smoke"]
    if not deployment.model_dir:
        repo = deployment.model_repo.replace("/", "--")
        options += ["--model-path", f"/cache/huggingface/hub/models--{repo}/snapshots/{deployment.model_revision}"]
    print("Running the official SASH benchmark with the saved checkpoint and GPU selection.", file=sys.stderr)
    project.compose(deployment, "run", "--rm", "--no-deps", "-T", "--pull", "never",
                    "--entrypoint", "python", "server", "-m", "sash.bench", *options)


def refresh_status(project: Project, deployment: Deployment) -> None:
    try:
        project.publish_status(deployment)
    except (OSError, ValueError) as error:
        print(f"Could not publish dashboard status: {error}", file=sys.stderr)


def sync_panel(project: Project, deployment: Deployment, old: Deployment | None) -> None:
    if not deployment.panel:
        if old and old.panel:
            try:
                project.compose(old, "stop", "panel", panel=True)
            except DeployError as error:
                print(f"Could not stop the dashboard: {error}", file=sys.stderr)
        return
    flags = ("up", "-d", "--no-deps", "--wait", "--wait-timeout", "25", "panel")
    try:
        project.compose(deployment, *flags, panel=True, telemetry=True)
    except DeployError as error:
        print(f"GPU telemetry startup failed: {error}. Trying the dashboard without GPU access.",
              file=sys.stderr)
        try:
            project.compose(deployment, *flags, panel=True)
        except DeployError as fallback:
            raise DeployError(
                f"Dashboard is not ready: {fallback}. SASH is running on port {deployment.port}; "
                "inspect the panel with logs --panel."
            ) from fallback
    print(f"Dashboard: http://127.0.0.1:{deployment.panel_port}/")


def update(project: Project, revision: str, *, runtime_image: str | None = None) -> None:
    old = project.current()
    if not old:
        raise DeployError("Run up before applying an update")
    packaging = local_head()
    runtime_image = old.runtime_image if runtime_image is None else runtime_image
    if (old.revision, old.packaging_revision, old.runtime_image) == (revision, packaging, runtime_image):
        print("The active build already matches the requested deployment and SASH commits.")
        return
    if project.containers(running=True):
        require_idle(old.port)
    with upstream_source(project, revision) as source:
        image = project.prepare(source, revision, packaging, runtime_image)
    new = replace(old, revision=revision, packaging_revision=packaging, image=image,
                  runtime_image=image if runtime_image == old.image else runtime_image,
                  panel_image=image if old.panel_image == old.image else old.panel_image)
    check_gpu_kernels(project, new)
    start(project, new, old, project.bundle(new) / "default_prompt.txt", verify=True)
    refresh_status(project, new)
    sync_panel(project, new, old)


def up(project: Project, args, *, choose_gpus: Callable[[list[dict]], list[str]] | None = None) -> None:
    old = project.current()
    if not old and project.containers():
        raise DeployError("This Compose project already exists; choose a different --project")
    port = checked_port(args.port if args.port is not None else (old.port if old else 8000))
    running = bool(project.containers(running=True))
    if not running or (old and port != old.port):
        require_free_port(port)
    local = str(Path(args.model_dir).resolve()) if args.model_dir else ""
    if not args.model_repo and not args.model_dir and old:
        local = old.model_dir
    if local and args.model_revision:
        raise DeployError("--model-revision requires a model repository")
    repo = args.model_repo or (old.model_repo if old else DEFAULT_MODEL)
    if local:
        check_model_dir(Path(local))
        model_revision = ""
    elif old and not old.model_dir and repo == old.model_repo and not args.model_revision:
        model_revision = old.model_revision
    else:
        model_revision = model_ref(repo, args.model_revision or "main")
    panel = args.panel if args.panel is not None else bool(old and old.panel)
    panel_image = os.environ.get("LUMINE_PANEL_IMAGE", old.panel_image if old else "")
    panel_port = checked_port(args.panel_port if args.panel_port is not None else (old.panel_port if old else 8013))
    if panel and panel_port == port:
        raise DeployError("Choose different host ports for SASH and the dashboard")
    rules_dir = str(Path(args.rules_dir).resolve()) if args.rules_dir else (old.rules_dir if old else "")
    if panel and rules_dir and not Path(rules_dir).is_dir():
        raise DeployError(f"Rules directory does not exist: {rules_dir}")
    if old:
        revision, image, packaging, runtime_image = old.revision, old.image, old.packaging_revision, old.runtime_image
        if args.runtime_image is not None and args.runtime_image != runtime_image:
            raise DeployError("Change the runtime image with update --apply")
    else:
        revision, packaging, runtime_image = locked_revision(), local_head(), args.runtime_image or ""
        with upstream_source(project, revision) as source:
            image = project.prepare(source, revision, packaging, runtime_image)
    visible = inspect_gpus(image)
    requested = args.gpu or (old.gpus if old else [])
    if not requested and len(visible) > 1 and choose_gpus is not None:
        requested = choose_gpus(visible)
    gpus = select_gpus(visible, requested)
    transport = args.tp2_transport or (old.tp2_transport if old else "auto")
    allow_any = args.tp2_allow_any_pair
    if allow_any is None:
        allow_any = old.tp2_allow_any_pair if old else False
    if len(gpus) == 1 and (args.tp2_transport is not None or args.tp2_allow_any_pair is not None):
        raise DeployError("TP2 options require choosing two GPUs with --gpu")
    for gpu in gpus:
        print(f"GPU: {gpu['name']} ({gpu['uuid']}), {gpu['free_mib']} MiB free", file=sys.stderr)
    if len(gpus) == 1 and gpus[0]["free_mib"] < 16 * 1024 and not running:
        print("Available GPU memory is below the documented 16 GiB recommendation.", file=sys.stderr)
    new = Deployment(
        revision, image, [gpu["uuid"] for gpu in gpus], port, local, repo,
        model_revision, transport, allow_any, packaging, panel, panel_port, rules_dir, runtime_image, panel_image,
    )
    if old and running and server_changed(old, new):
        require_idle(old.port)
    if not old or new.gpus != old.gpus or not running:
        check_gpu_kernels(project, new)
    start(project, new, old, project.bundle(new) / "default_prompt.txt",
          verify=not old or server_changed(old, new) or not running)
    refresh_status(project, new)
    print(f"MODEL_API_URL=http://127.0.0.1:{port}/v1/chat/completions")
    sync_panel(project, new, old)


def checked_port(port: int) -> int:
    if not 1 <= port <= 65535:
        raise DeployError("Port must be between 1 and 65535")
    return port


def doctor(project: Project, json_output: bool) -> None:
    result = check_docker()
    active = project.current()
    result["gpus"] = inspect_gpus(active.image) if active else "checked on first up"
    if active:
        result["port"] = active.port
        result["revision"] = active.revision
        result["deployment_revision"] = active.packaging_revision
        result["selected_gpus"] = active.gpus
        result["health"] = "stopped"
        if project.containers(running=True):
            try:
                result["health"] = health(active.port)["status"]
            except DeployError as error:
                result["health"] = "unavailable"
                result["health_error"] = str(error)
        refresh_status(project, active)
    if json_output:
        print(json.dumps(result, ensure_ascii=False))
        return
    print(f"Docker {result['docker_version']} / Compose {result['compose_version']} ({result['platform']})")
    if active:
        for gpu in result["gpus"]:
            print(f"  {gpu['uuid']}  {gpu['name']}  SM {gpu['compute_capability']}  {gpu['free_mib']} MiB free")
        print(f"Service: {result['health']} on port {active.port}, SASH {active.revision[:12]}")
        if result.get("health_error"):
            print(result["health_error"], file=sys.stderr)
    else:
        print("GPU access and the checkpoint will be checked on first up.")


def main(argv: list[str] | None = None, *, choose_gpus: Callable[[list[dict]], list[str]] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", default=DEFAULT_PROJECT)
    parser.add_argument("--state-dir", type=Path)
    commands = parser.add_subparsers(dest="command", required=True)
    diagnose = commands.add_parser("doctor")
    diagnose.add_argument("--json", action="store_true")
    status = commands.add_parser("status", help="Read the saved endpoint and live SASH health")
    infer = commands.add_parser("infer", help="Send one local image to SASH")
    infer.add_argument("--image", type=Path, required=True, help="JPEG or PNG file")
    prompt = infer.add_mutually_exclusive_group(required=True)
    prompt.add_argument("--instruction", help="Task for the deployed SASH prompt template")
    prompt.add_argument("--prompt-file", type=Path, help="Complete SASH system prompt in UTF-8")
    infer.add_argument("--timeout", type=float, default=90, help="Inference timeout in seconds")
    reset = commands.add_parser("reset", help="Clear the shared SASH session")
    for client_parser in (status, infer, reset):
        client_parser.add_argument("--json", action="store_true", help="Print one machine-readable JSON value")
    launch = commands.add_parser("up")
    model = launch.add_mutually_exclusive_group()
    model.add_argument("--model-dir")
    model.add_argument("--model-repo")
    launch.add_argument("--model-revision")
    launch.add_argument("--gpu", action="append", help="GPU UUID; pass twice for SASH TP=2")
    launch.add_argument("--tp2-transport", choices=("auto", "p2p", "shm"))
    launch.add_argument("--tp2-allow-any-pair", action=argparse.BooleanOptionalAction, default=None)
    launch.add_argument("--port", type=int)
    launch.add_argument("--panel", action=argparse.BooleanOptionalAction, default=None)
    launch.add_argument("--panel-port", type=int)
    launch.add_argument("--rules-dir", type=Path)
    launch.add_argument("--runtime-image", help="Reuse compatible dependencies from an existing local SASH image")
    launch.add_argument("--no-check-updates", action="store_true")
    logs = commands.add_parser("logs")
    logs.add_argument("--panel", action="store_true")
    logs.add_argument("--once", action="store_true", help="Print recent logs and exit")
    commands.add_parser("stop")
    bench = commands.add_parser("bench", help="Run the official SASH smoke suite with the server stopped")
    bench.add_argument("--audit-only", action="store_true", help="Skip latency loops")
    change = commands.add_parser("update")
    action = change.add_mutually_exclusive_group(required=True)
    action.add_argument("--check", action="store_true")
    action.add_argument("--apply", action="store_true")
    build = change.add_mutually_exclusive_group()
    build.add_argument("--runtime-image")
    build.add_argument("--standard-build", action="store_true")
    change.add_argument("--json", action="store_true", help="Machine-readable output for --check")
    args = parser.parse_args(argv)
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", args.project):
        parser.error("--project must be a valid lowercase Docker Compose project name")
    if args.command == "update" and args.apply and args.json:
        parser.error("--json is for update --check")
    if args.command == "update" and args.check and (args.runtime_image is not None or args.standard_build):
        parser.error("Build options require update --apply")
    if args.command == "infer" and not 0 < args.timeout < float("inf"):
        parser.error("--timeout must be a positive finite number of seconds")
    directory = args.state_dir or (STATE_DIR / args.project)
    project = Project(args.project, directory.resolve())
    try:
        if args.command in ("status", "infer", "reset"):
            client_command(project, args)
            return 0
        if args.command == "logs":
            active = project.current()
            if not active:
                raise DeployError("No deployment found; run up first")
            follow = () if args.once else ("--follow",)
            project.compose(active, "logs", *follow, "--tail", "100",
                            "panel" if args.panel else "server", panel=args.panel)
            return 0
        with project.lock():
            if args.command == "update":
                _, revision = report_update(project, json_output=args.json)
                if args.apply:
                    check_docker()
                    update(project, revision, runtime_image="" if args.standard_build else args.runtime_image)
            elif args.command == "up":
                check_docker()
                if not args.no_check_updates:
                    try:
                        report_update(project)
                    except DeployError as exc:
                        print(f"Update check unavailable: {exc}", file=sys.stderr)
                up(project, args, choose_gpus=choose_gpus)
            elif args.command == "doctor":
                doctor(project, args.json)
            else:
                active = project.current()
                if not active:
                    raise DeployError("No deployment found; run up first")
                if args.command == "bench":
                    benchmark(project, active, audit_only=args.audit_only)
                    return 0
                project.compose(active, "stop", panel=active.panel)
                refresh_status(project, active)
    except KeyboardInterrupt:
        return 130
    except (DeployError, OSError, ValueError) as exc:
        if getattr(args, "json", False):
            error = {"error": str(exc)}
            if isinstance(exc, ApiError):
                error["http_status"] = exc.http_status
            print(json.dumps(error, ensure_ascii=True))
        else:
            print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
