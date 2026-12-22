import base64
from dataclasses import replace
from contextlib import nullcontext
import io
import json
from pathlib import Path
import socket
import struct
import tempfile
import unittest
from unittest.mock import Mock, patch
from zipfile import ZipFile

from deploy import (
    PACKAGING_LABEL, RECIPE_FILES, SOURCE_LABEL, Deployment, Project, local_head, require_free_port, require_idle,
    benchmark, smoke_frame, start, sync_panel, unpack_source, update, upstream_head, verify_image,
)
from preflight import DeployError


class DeploymentTests(unittest.TestCase):
    def setUp(self):
        self.previous = Deployment("a" * 40, "image:old", ["GPU-one"], 8000, "/model", "", "")
        self.candidate = Deployment("b" * 40, "image:new", ["GPU-one", "GPU-two"],
                                    8000, "/model", "", "", "shm")

    def test_benchmark_requires_stopped_server_and_uses_pinned_checkpoint(self):
        project = Mock()
        with self.assertRaisesRegex(DeployError, "Stop the server"):
            benchmark(project, self.previous, audit_only=False)
        project.compose.assert_not_called()
        project.containers.return_value = ""
        benchmark(project, self.previous, audit_only=False)
        self.assertEqual(project.compose.call_args.args[-2:], ("sash.bench", "--smoke"))
        cached = replace(self.previous, model_dir="", model_repo="org/name", model_revision="abc")
        benchmark(project, cached, audit_only=True)
        self.assertEqual(project.compose.call_args.args[-3:], (
            "--audit-only", "--model-path", "/cache/huggingface/hub/models--org--name/snapshots/abc"))

    def test_default_branch_is_discovered(self):
        revision = "a" * 40
        with patch("deploy.run", return_value=f"ref: refs/heads/trunk\tHEAD\n{revision}\tHEAD"):
            self.assertEqual(upstream_head(), ("trunk", revision))

    def test_archive_packaging_version_tracks_files_without_git(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "docker").mkdir()
            (root / "panel").mkdir()
            for file in RECIPE_FILES:
                recipe = root / "docker" / file
                recipe.parent.mkdir(parents=True, exist_ok=True)
                recipe.write_text(file, encoding="utf-8")
            (root / "panel" / "__main__.py").write_text("print('panel')", encoding="utf-8")
            (root / "upstream.lock.json").write_text("{}", encoding="utf-8")
            with patch("deploy.ROOT", root), patch("deploy.DOCKER_DIR", root / "docker"), patch("deploy.run") as run:
                first = local_head()
                self.assertRegex(first, "^[a-f0-9]{64}$")
                (root / "README.md").write_text("new docs", encoding="utf-8")
                self.assertEqual(local_head(), first)
                (root / "docker" / "guard" / "guarded_server.py").write_text("new guard", encoding="utf-8")
                self.assertNotEqual(local_head(), first)
            run.assert_not_called()

    def test_source_archive_extracts_only_the_needed_files_and_honors_budget(self):
        archive = io.BytesIO()
        root = "LumineResearch-Lumine2-aaaaaaa"
        server = f"{root}/server/start.sh"
        with ZipFile(archive, "w") as source:
            source.writestr(server, "start")
            source.writestr(f"{root}/README.md", "ignored")
            source.writestr(f"{root}/client/prompts/games/test.txt", "prompt")
        with tempfile.TemporaryDirectory() as directory, ZipFile(archive) as source:
            target = Path(directory)
            with patch("deploy.MAX_SOURCE_EXPANDED", 4):
                with self.assertRaisesRegex(DeployError, "extraction size limit"):
                    unpack_source(source, target, "a" * 40)
            self.assertEqual(unpack_source(source, target, "a" * 40), root)
            self.assertEqual((target / server).read_text(encoding="utf-8"), "start")
            self.assertEqual((target / root / "client/prompts/games/test.txt").read_text(encoding="utf-8"), "prompt")
            self.assertFalse((target / root / "README.md").exists())

    def test_failed_smoke_request_does_not_reset_shared_session(self):
        with tempfile.TemporaryDirectory() as directory:
            prompt = Path(directory) / "prompt.txt"
            prompt.write_text("Observe", encoding="utf-8")
            with patch("deploy.require_idle"), patch("deploy.local_request", side_effect=DeployError("busy")) as request:
                with self.assertRaisesRegex(DeployError, "busy"):
                    verify_image(8000, prompt)
            request.assert_called_once()
            self.assertEqual(request.call_args.args[1], "/v1/chat/completions")

    def test_tp2_compose_binds_ordered_gpus_and_transport(self):
        with tempfile.TemporaryDirectory() as directory:
            project = Project("sandbox", Path(directory))
            with patch("deploy.run") as run:
                project.compose(self.candidate, "config", "--quiet")
            args, kwargs = run.call_args
        self.assertTrue(any(str(path).endswith("compose.tp2.yaml") for path in args))
        self.assertTrue(any(str(path).endswith("compose.local.yaml") for path in args))
        self.assertEqual(kwargs["env"]["LUMINE_GPU"], "GPU-one")
        self.assertEqual(kwargs["env"]["LUMINE_GPU_2"], "GPU-two")
        self.assertEqual(kwargs["env"]["LUMINE_TP2_TRANSPORT"], "shm")

    def test_active_session_blocks_switch(self):
        project = Mock()
        with patch("deploy.health", return_value={"busy": False, "cached_turns": 1}):
            with self.assertRaises(DeployError):
                start(project, self.candidate, self.previous, Path("."))
        project.compose.assert_not_called()

    def test_failed_inference_rolls_back_even_when_candidate_logs_fail(self):
        project = Mock()
        project.compose.side_effect = [None, None, DeployError("logs unavailable"), None]
        idle = {"busy": False, "cached_turns": 0, "tp_size": 1}
        with patch("deploy.health", side_effect=[idle, {"tp_size": 2}, idle]):
            with patch("deploy.verify_image", side_effect=DeployError("bad inference response")):
                with self.assertRaisesRegex(DeployError, "bad inference response"):
                    start(project, self.candidate, self.previous, Path("."), verify=True)
        self.assertEqual(project.compose.call_args.args[0], self.previous)
        self.assertEqual(project.compose.call_args.args[1], "up")
        project.save.assert_not_called()

    def test_failed_initial_start_removes_container_and_allows_retry(self):
        project = Mock()
        container = {"present": False}

        def compose(_deployment, command, *args):
            if command == "up":
                container["present"] = True
            elif command == "down":
                container["present"] = False

        project.compose.side_effect = compose
        project.containers.side_effect = lambda **_kwargs: "container-id" if container["present"] else ""
        with patch("deploy.require_free_port"):
            with patch("deploy.health", side_effect=[DeployError("startup failed"), {"tp_size": 2}]):
                with self.assertRaisesRegex(DeployError, "startup failed"):
                    start(project, self.candidate, None, Path("."))
                self.assertFalse(container["present"])
                project.save.assert_not_called()
                start(project, self.candidate, None, Path("."))

        down_calls = [call for call in project.compose.call_args_list if call.args[1] == "down"]
        self.assertEqual(len(down_calls), 1)
        self.assertEqual(down_calls[0].args, (self.candidate, "down"))
        project.save.assert_called_once_with(self.candidate)

    def test_health_with_unknown_busy_state_does_not_switch(self):
        with patch("deploy.health", return_value={"cached_turns": 0}):
            with self.assertRaises(DeployError):
                require_idle(8000)

    def test_conflicting_port_is_rejected(self):
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            with self.assertRaisesRegex(DeployError, "port .* unavailable"):
                require_free_port(listener.getsockname()[1])

    def test_source_without_sash_files_is_rejected_before_build(self):
        with tempfile.TemporaryDirectory() as directory, patch("deploy.run") as run:
            project = Project("sandbox", Path(directory))
            with self.assertRaisesRegex(DeployError, "does not contain"):
                project.prepare(Path(directory), "b" * 40, "d" * 40)
            run.assert_not_called()

    def test_candidate_gpu_check_must_pass_before_switching(self):
        project = Mock()
        project.current.return_value = self.previous
        project.containers.return_value = ""
        project.prepare.return_value = self.candidate.image
        with (
            patch("deploy.local_head", return_value="d" * 40),
            patch("deploy.upstream_source", return_value=nullcontext(Path("source"))),
            patch("deploy.check_gpu_kernels", side_effect=DeployError("GPU check failed")),
            patch("deploy.start") as switch,
        ):
            with self.assertRaisesRegex(DeployError, "GPU check failed"):
                update(project, self.candidate.revision)
        switch.assert_not_called()
        project.save.assert_not_called()

    def test_panel_can_start_with_gpu_sampling_unavailable(self):
        project = Mock()
        project.compose.side_effect = [DeployError("GPU unavailable"), ""]
        candidate = replace(self.candidate, panel=True)
        sync_panel(project, candidate, self.previous)
        attempted, fallback = project.compose.call_args_list
        self.assertEqual(attempted.args,
                         (candidate, "up", "-d", "--no-deps", "--wait", "--wait-timeout", "25", "panel"))
        self.assertEqual(fallback.args, attempted.args)
        self.assertTrue(attempted.kwargs["telemetry"])
        self.assertNotIn("telemetry", fallback.kwargs)

    def test_public_snapshot_reports_actual_image_and_mismatched_labels(self):
        candidate = replace(self.candidate, packaging_revision="d" * 40, panel=True)
        container = [{
            "Image": "sha256:observed", "State": {"Running": True},
            "Config": {
                "Labels": {SOURCE_LABEL: self.previous.revision, PACKAGING_LABEL: candidate.packaging_revision},
                "Env": ["MODEL_API_KEY=hidden-value", "ATTENTION_BACKEND=portable", "MAX_LEN=131072"],
                "Cmd": ["--idle-reset-secs", "3600", "--no-reasoning"],
            },
        }]
        with tempfile.TemporaryDirectory() as directory:
            project = Project("sandbox", Path(directory))
            with patch("deploy.run", side_effect=["container-id", json.dumps(container)]):
                project.publish_status(candidate)
            public = project.status.read_text(encoding="utf-8")
        snapshot = json.loads(public)
        self.assertEqual(snapshot["image_id"], "sha256:observed")
        self.assertTrue(snapshot["deployment_drift"])
        self.assertEqual(snapshot["settings"]["idle_reset_secs"], 3600)
        self.assertEqual(snapshot["settings"]["max_len"], 131072)
        self.assertFalse(snapshot["settings"]["reasoning"])
        self.assertNotIn("hidden-value", public)

    def test_smoke_frame_is_a_720p_png(self):
        encoded = smoke_frame().split(",", 1)[1]
        frame = base64.b64decode(encoded)
        self.assertEqual(frame[:8], b"\x89PNG\r\n\x1a\n")
        self.assertEqual(struct.unpack(">II", frame[16:24]), (1280, 720))


if __name__ == "__main__":
    unittest.main()
