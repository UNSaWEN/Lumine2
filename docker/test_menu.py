from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import menu


def english(_chinese: str, translated: str) -> str:
    return translated


class MenuTests(unittest.TestCase):
    def test_quoted_local_checkpoint_with_spaces(self):
        with tempfile.TemporaryDirectory(prefix="Lumine2 game weights ") as directory:
            with patch("builtins.input", side_effect=["1", f'"{directory}"']):
                self.assertEqual(menu.choose_model(english), ["--model-dir", str(Path(directory))])

    def test_model_download_requires_confirmation(self):
        with patch("builtins.input", side_effect=["2", ""]):
            self.assertIsNone(menu.choose_model(english))
        with patch("builtins.input", side_effect=["3", "y"]):
            self.assertEqual(menu.choose_model(english), ["--model-repo", "LumineResearch/Lumine2-EN"])

    def test_resume_uses_saved_settings_and_opens_dashboard(self):
        with (
            patch("builtins.input", side_effect=["1", "q"]),
            patch("menu.deploy.Project") as project,
            patch("menu.deploy.main", return_value=0) as run,
            patch("menu.open_dashboard") as open_dashboard,
        ):
            project.return_value.current.return_value = object()
            self.assertEqual(menu.main(), 0)
        self.assertEqual(run.call_args.args, (["up", "--panel"],))
        self.assertTrue(callable(run.call_args.kwargs["choose_gpus"]))
        open_dashboard.assert_called_once()

    def test_gpu_menu_preserves_order_and_retries_invalid_pair(self):
        gpus = [
            {"uuid": f"GPU-{index}", "name": f"GPU {index}", "compute_capability": capability, "free_mib": 20000}
            for index, capability in enumerate(("9.0", "12.0", "12.0"), 1)
        ]
        with patch("builtins.input", side_effect=["1 2", "3 2"]):
            self.assertEqual(menu.choose_gpu_ids(gpus, english), ["GPU-3", "GPU-2"])
