import base64
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from deploy import Deployment, Project, main
from preflight import DeployError


class ClientCliTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.project = Project("lumine2-deploy", self.directory / "state")
        self.active = Deployment(
            "a" * 40, "example:sash-v1", ["GPU-one"], 8012, "/models", "", "",
            packaging_revision="b" * 40, panel=True,
        )

    def call_cli(self, *args):
        output = io.StringIO()
        with redirect_stdout(output):
            code = main(["--state-dir", str(self.project.directory), *args, "--json"])
        return code, json.loads(output.getvalue())

    def test_status_has_stable_states_and_uses_no_docker_commands(self):
        with patch("deploy.run") as docker, patch("deploy.health") as health:
            code, status = self.call_cli("status")
            self.assertEqual(code, 0)
            self.assertEqual(status["schema_version"], 1)
            self.assertEqual(status["state"], "unconfigured")
            self.assertIsNone(status["api_url"])
            health.assert_not_called()
            self.assertFalse(self.project.directory.exists())

            self.project.save(self.active)
            health.side_effect = DeployError("Server unavailable")
            code, status = self.call_cli("status")
            self.assertEqual(code, 0)
            self.assertEqual(status["state"], "unavailable")
            self.assertEqual(status["error"], "Server unavailable")

            health.side_effect = None
            health.return_value = {"status": "ok", "engine": "sash", "busy": True, "cached_turns": 2, "extra": "ignored"}
            code, status = self.call_cli("status")
            self.assertEqual(code, 0)
            self.assertEqual(status["state"], "ready")
            self.assertEqual(status["api_url"], "http://127.0.0.1:8012/v1/chat/completions")
            self.assertEqual(status["panel_url"], "http://127.0.0.1:8013/")
            self.assertTrue(status["health"]["busy"])
            self.assertNotIn("extra", status["health"])
            docker.assert_not_called()

    def test_infer_sends_one_image_and_returns_upstream_response(self):
        self.project.save(self.active)
        bundle = self.project.bundle(self.active)
        bundle.mkdir(parents=True)
        (bundle / "default_prompt.txt").write_text("<thinking_mode>\n<instruction>", encoding="utf-8")
        image = self.directory / "scene.JPG"
        image.write_bytes(b"image")
        action = "<|action_start|>" + "0 0 0<|action_sep|>" * 6 + "<|action_end|>"
        response = {"choices": [{"message": {"content": action}}]}
        with patch("deploy.health", return_value={"reasoning": True}), patch("deploy.local_request", return_value=response) as request:
            code, result = self.call_cli("infer", "--image", str(image), "--instruction", "Observe", "--timeout", "12")
        self.assertEqual((code, result), (0, response))
        request.assert_called_once()
        port, path, body = request.call_args.args
        self.assertEqual((port, path), (8012, "/v1/chat/completions"))
        self.assertEqual(request.call_args.kwargs["timeout"], 12)
        self.assertEqual(body["messages"][0], {"role": "system", "content": "Adaptive Thinking\nObserve"})
        self.assertEqual(body["messages"][1]["content"][0]["image_url"]["url"],
                         "data:image/jpeg;base64," + base64.b64encode(b"image").decode("ascii"))
        self.assertFalse(body["stream"])

    def test_http_conflict_is_json_and_is_not_retried(self):
        self.project.save(self.active)
        image = self.directory / "scene.png"
        image.write_bytes(b"image")
        prompt = self.directory / "prompt.txt"
        prompt.write_text("Complete SASH prompt", encoding="utf-8")
        error = HTTPError("http://127.0.0.1:8012/v1/chat/completions", 409, "Conflict", None, None)
        with patch("deploy.LOCAL_HTTP.open", side_effect=error) as request:
            code, result = self.call_cli("infer", "--image", str(image), "--prompt-file", str(prompt))
        self.assertEqual(code, 1)
        self.assertEqual(result["http_status"], 409)
        request.assert_called_once()
        outgoing = request.call_args.args[0]
        request_id = outgoing.get_header("X-evaluation-request-id")
        self.assertRegex(request_id, "^[0-9a-f]{32}$")
        self.assertIn(request_id, result["error"])

    def test_reset_is_an_explicit_command(self):
        self.project.save(self.active)
        reset = {"status": "ok", "cached_turns": 0, "kv_seq": 0}
        with patch("deploy.health"), patch("deploy.local_request", return_value=reset) as request:
            code, result = self.call_cli("reset")
        self.assertEqual((code, result), (0, reset))
        request.assert_called_once_with(8012, "/reset", {})
