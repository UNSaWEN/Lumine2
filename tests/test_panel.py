"""Focused tests for the read-only panel contract."""

import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from panel.service import (  # noqa: E402
    Dashboard,
    TelemetrySampler,
    compare_settings,
    parse_nvidia_smi,
    read_rules,
    render_rules_page,
)


class PanelTests(unittest.TestCase):
    def test_dual_gpu_metrics_and_peaks_keep_requested_order(self):
        tick = [100.0]
        outputs = iter([
            "GPU-A, RTX A, 12, 1000, 24000, 50, 450\nGPU-B, RTX B, 70, 9000, 48000, 220, 600\n",
            "GPU-A, RTX A, 45, 4000, 24000, 180, 450\nGPU-B, RTX B, 20, 3000, 48000, 120, 600\n",
        ])
        def runner(*args, **kwargs):
            return subprocess.CompletedProcess(args[0], 0, next(outputs), "")
        sampler = TelemetrySampler(runner=runner, clock=lambda: tick[0])
        sampler.sample_once()
        tick[0] += 3
        sampler.sample_once()
        snapshot = sampler.snapshot(["GPU-B", "GPU-A"])
        self.assertEqual([d["uuid"] for d in snapshot["devices"]], ["GPU-B", "GPU-A"])
        self.assertEqual(snapshot["devices"][0]["metrics"]["load_pct"], {"value": 20.0, "status": "ok"})
        self.assertEqual(snapshot["devices"][0]["peaks"]["load_pct"], 70.0)
        self.assertEqual(len(snapshot["devices"][1]["trends"]["vram_used_mib"]), 2)

    def test_partial_telemetry_and_stale_after_failure(self):
        tick = [100.0]
        output = "GPU-A, RTX A, N/A, 1234, 24000, N/A, 450\n"
        def runner(*args, **kwargs):
            return subprocess.CompletedProcess(args[0], 0, output, "")
        sampler = TelemetrySampler(runner=runner, clock=lambda: tick[0])
        sampler.sample_once()
        current = sampler.snapshot(["GPU-A", "GPU-B"])
        self.assertEqual(current["devices"][0]["metrics"]["load_pct"]["status"], "unavailable")
        self.assertEqual(current["devices"][0]["metrics"]["vram_used_mib"]["status"], "ok")
        self.assertFalse(current["devices"][1]["available"])
        tick[0] = 111.0
        stale = sampler.snapshot(["GPU-A"])
        self.assertTrue(stale["stale"])
        self.assertEqual(stale["devices"][0]["metrics"]["vram_used_mib"]["status"], "stale")
        sampler.runner = lambda *a, **kw: (_ for _ in ()).throw(subprocess.TimeoutExpired("nvidia-smi", 2))
        sampler.sample_once()
        self.assertIn("TimeoutExpired", sampler.snapshot(["GPU-A"])["error"])

    def test_rules_shallow_bounded_and_escaped(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "safe.txt").write_text("<script>alert('x')</script> & 玩家", encoding="utf-8")
            (root / "skip.md").write_text("ignored", encoding="utf-8")
            (root / "subdir").mkdir()
            (root / "subdir" / "nested.txt").write_text("ignored", encoding="utf-8")
            try:
                (root / "link.txt").symlink_to(root / "safe.txt")
            except (OSError, NotImplementedError):
                pass
            rules = read_rules(root)
            self.assertEqual([r["name"] for r in rules], ["safe.txt"])
            page = render_rules_page(rules)
            self.assertIn("&lt;script&gt;", page)
            self.assertNotIn("<script>alert('x')</script>", page)
            self.assertIn("&amp; 玩家", page)

    def test_status_filters_health_and_only_compares_exposed_settings(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            state = root / "status.json"
            state.write_text(json.dumps({
                "deployment_revision": "v1",
                "gpus": ["GPU-A", "GPU-B"],
                "settings": {"tp_size": 2, "kv_cache_dtype": "fp8", "idle_reset_secs": 30},
            }), encoding="utf-8")
            dashboard = Dashboard(
                state_path=state, rules_path=root / "rules",
                health_url="http://server:8000/health", sampler=TelemetrySampler(enabled=False),
            )
            with patch("panel.service.fetch_health", return_value={
                "reachable": True,
                "fields": {"status": "ok", "tp_size": 2, "kv_backend": "paged_fp8"},
                "error": None,
            }):
                result = dashboard.status()
            self.assertEqual(result["deployment"]["deployment_revision"], "v1")
            self.assertEqual(len(result["setting_checks"]), 2)
            self.assertTrue(all(item["matches"] for item in result["setting_checks"]))
            self.assertEqual([item["setting"] for item in compare_settings(
                {"idle_reset_secs": 30, "max_len": 131072}, {"fields": {"max_len": 131072}}
            )], ["max_len"])

    def test_csv_parser_keeps_name_with_comma(self):
        parsed = parse_nvidia_smi('GPU-A,"RTX, Sample", 0, 100, 1000, N/A, 300\n')
        self.assertEqual(parsed[0]["name"], "RTX, Sample")
        self.assertIsNone(parsed[0]["metrics"]["power_w"])


if __name__ == "__main__":
    unittest.main()
