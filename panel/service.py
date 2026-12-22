"""Small read-only dashboard. It never contacts the chat or reset endpoints."""

from __future__ import annotations

import csv
from collections import deque
from datetime import datetime, timezone
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import logging
import math
import os
from pathlib import Path
import subprocess
import threading
import time
from typing import Any
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, build_opener


QUERY = (
    "uuid,name,utilization.gpu,memory.used,memory.total,"
    "power.draw,power.limit"
)
METRICS = ("load_pct", "vram_used_mib", "vram_total_mib", "power_w", "power_limit_w")
HEALTH_KEYS = (
    "gpu", "gpu_uuid", "gpu_device_index", "gpu_pci_address",
    "status", "engine", "busy", "tp_size", "max_len", "reasoning",
    "kv_backend", "kv_seq", "cached_turns", "capacity_left",
    "action_window_frames", "reasoning_history_rounds",
)
SETTING_TO_HEALTH = {
    "tp_size": "tp_size",
    "max_len": "max_len",
    "reasoning": "reasoning",
    "kv_cache_dtype": "kv_backend",
}
MAX_STATE_BYTES = 128 * 1024
MAX_RULE_BYTES = 64 * 1024
MAX_RULES = 32
INTERNAL_PANEL_PORT = 8013
SAMPLE_INTERVAL_S = 3.0
SAMPLE_COUNT = 40  # 2 minutes at 3 s per sample
STALE_AFTER_S = 9.0


class NoHealthRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


HEALTH_HTTP = build_opener(ProxyHandler({}), NoHealthRedirect())


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _number(value: str) -> float | None:
    value = value.strip()
    if not value or value.lower() in {"n/a", "[not supported]", "not supported"}:
        return None
    try:
        number = float(value)
        return number if math.isfinite(number) else None
    except ValueError:
        return None


def parse_nvidia_smi(output: str) -> list[dict[str, Any]]:
    """Parse CSV from nvidia-smi, preserving devices with missing metrics."""
    devices = []
    for row in csv.reader(io.StringIO(output)):
        if len(row) != 7:
            continue
        uuid, name = (part.strip() for part in row[:2])
        if not uuid:
            continue
        metrics = {key: _number(value) for key, value in zip(METRICS, row[2:])}
        devices.append({"uuid": uuid, "name": name, "metrics": metrics})
    return devices


class TelemetrySampler:
    """Collect at most 2 minutes of GPU samples without blocking HTTP threads."""

    def __init__(self, *, enabled: bool = True, runner=None, clock=None):
        self.enabled = enabled
        self.runner = runner or subprocess.run
        self.clock = clock or time.monotonic
        self.samples: deque[dict[str, Any]] = deque(maxlen=SAMPLE_COUNT)
        self.last_error: str | None = None
        self.lock = threading.Lock()

    def sample_once(self) -> None:
        if not self.enabled:
            return
        try:
            result = self.runner(
                ["nvidia-smi", f"--query-gpu={QUERY}", "--format=csv,noheader,nounits"],
                capture_output=True, text=True, timeout=2, check=True,
            )
            devices = parse_nvidia_smi(result.stdout)
            if not devices:
                raise ValueError("nvidia-smi returned no GPU rows")
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            error = f"GPU telemetry unavailable: {type(exc).__name__}"
            if isinstance(exc, subprocess.CalledProcessError):
                error += f" (exit {exc.returncode})"
            with self.lock:
                changed = self.last_error != error
                self.last_error = error
            if changed:
                logging.getLogger(__name__).warning("%s", error)
            return
        with self.lock:
            recovered = self.last_error is not None
            self.samples.append({
                "at": utc_now(), "tick": self.clock(),
                "devices": {d["uuid"]: d for d in devices},
            })
            self.last_error = None
        if recovered:
            logging.getLogger(__name__).info("GPU telemetry recovered")

    def run_forever(self) -> None:
        while True:
            self.sample_once()
            time.sleep(SAMPLE_INTERVAL_S)

    def snapshot(self, uuids: list[str]) -> dict[str, Any]:
        with self.lock:
            samples = list(self.samples)
            error = self.last_error
        latest = samples[-1] if samples else None
        age = round(max(0.0, self.clock() - latest["tick"]), 1) if latest else None
        stale = age is None or age > STALE_AFTER_S or error is not None
        selected = uuids or (list(latest["devices"]) if latest else [])
        devices = []
        for uuid in selected:
            current = latest["devices"].get(uuid) if latest else None
            available = current is not None and not stale
            values = current["metrics"] if current else {}
            trends = {
                metric: [
                    {"at": sample["at"], "value": sample["devices"][uuid]["metrics"][metric]}
                    for sample in samples if uuid in sample["devices"]
                ]
                for metric in METRICS
            }
            peaks = {
                metric: max((p["value"] for p in trends[metric] if p["value"] is not None), default=None)
                for metric in METRICS
            }
            devices.append({
                "uuid": uuid,
                "name": current["name"] if current else None,
                "available": available,
                "stale": stale if current else False,
                "metrics": {
                    metric: {
                        "value": values.get(metric),
                        "status": "unavailable" if values.get(metric) is None else
                                  "stale" if stale else "ok",
                    }
                    for metric in METRICS
                },
                "peaks": peaks,
                "trends": trends,
            })
        return {
            "enabled": self.enabled,
            "interval_seconds": SAMPLE_INTERVAL_S,
            "latest_at": latest["at"] if latest else None,
            "latest_age_seconds": age,
            "stale": stale,
            "error": error,
            "devices": devices,
        }


def read_json_limited(path: Path, limit: int = MAX_STATE_BYTES) -> dict[str, Any]:
    if path.stat().st_size > limit:
        raise ValueError("state file is too large")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("state file must be a JSON object")
    return data


def read_rules(root: Path) -> list[dict[str, str]]:
    """Read shallow .txt rules only. Symlinks and large files are ignored."""
    if not root.is_dir() or root.is_symlink():
        return []
    rules = []
    try:
        # Do not enumerate an unbounded directory just to display a small list.
        candidates = []
        for index, path in enumerate(root.iterdir()):
            if index >= 512:
                break
            candidates.append(path)
    except OSError:
        return []
    for path in sorted(candidates, key=lambda p: p.name.lower()):
        if len(rules) >= MAX_RULES:
            break
        if path.suffix.lower() != ".txt" or path.is_symlink() or not path.is_file():
            continue
        try:
            with path.open("rb") as source:
                raw = source.read(MAX_RULE_BYTES + 1)
            if len(raw) > MAX_RULE_BYTES:
                continue
            content = raw.decode("utf-8")
        except (OSError, UnicodeError):
            continue
        rules.append({"name": path.name, "content": content})
    return rules


def fetch_health(url: str) -> dict[str, Any]:
    try:
        with HEALTH_HTTP.open(url, timeout=0.8) as response:
            data = response.read(128 * 1024 + 1)
        if len(data) > 128 * 1024:
            raise ValueError("health response is too large")
        parsed = json.loads(data)
        if not isinstance(parsed, dict):
            raise ValueError("health response must be an object")
        return {"reachable": True, "fields": {key: parsed[key] for key in HEALTH_KEYS if key in parsed}, "error": None}
    except (OSError, ValueError, TimeoutError) as exc:
        error = f"HTTP {exc.code}" if isinstance(exc, HTTPError) else type(exc).__name__
        if isinstance(exc, HTTPError):
            exc.close()
        return {"reachable": False, "fields": {}, "error": error}


def compare_settings(settings: dict[str, Any], health: dict[str, Any]) -> list[dict[str, Any]]:
    """Compare only settings that /health actually exposes."""
    fields = health.get("fields", {})
    comparisons = []
    for expected_key, actual_key in SETTING_TO_HEALTH.items():
        if expected_key not in settings or actual_key not in fields:
            continue
        expected, actual = settings[expected_key], fields[actual_key]
        # SASH calls the FP8 cache backend paged_fp8 in /health.
        if expected_key == "kv_cache_dtype" and expected == "fp8" and actual == "paged_fp8":
            matches = True
        else:
            matches = expected == actual
        comparisons.append({"setting": expected_key, "expected": expected, "actual": actual, "matches": matches})
    return comparisons


class Dashboard:
    def __init__(self, *, state_path: Path, rules_path: Path, health_url: str, sampler: TelemetrySampler):
        self.state_path = state_path
        self.rules_path = rules_path
        self.health_url = health_url
        self.sampler = sampler
        self._last_health_error: str | None = None
        self._last_state_error: str | None = None

    def status(self) -> dict[str, Any]:
        try:
            state = read_json_limited(self.state_path)
            state_error = None
        except (OSError, ValueError, UnicodeError) as exc:
            state = {}
            state_error = f"Deployment state unavailable: {type(exc).__name__}"
        if state_error != self._last_state_error:
            if state_error:
                logging.getLogger(__name__).warning("%s", state_error)
            elif self._last_state_error:
                logging.getLogger(__name__).info("Deployment state recovered")
            self._last_state_error = state_error
        health = fetch_health(self.health_url)
        if health["error"] != self._last_health_error:
            if health["error"]:
                logging.getLogger(__name__).warning("SASH health unavailable: %s", health["error"])
            elif self._last_health_error:
                logging.getLogger(__name__).info("SASH health recovered")
            self._last_health_error = health["error"]
        settings = state.get("settings") if isinstance(state.get("settings"), dict) else {}
        uuids = state.get("gpus") if isinstance(state.get("gpus"), list) else []
        uuids = [s for s in uuids if isinstance(s, str)][:2]
        reported = health["fields"].get("gpu_uuid")
        gpu_match = None
        if isinstance(reported, str) and reported and uuids:
            gpu_match = reported.lower() in {uuid.lower() for uuid in uuids}
        return {
            "gpu_match": gpu_match,
            "deployment": state,
            "deployment_error": state_error,
            "server": health,
            "setting_checks": compare_settings(settings, health),
            "gpu": self.sampler.snapshot(uuids),
            "generated_at": utc_now(),
        }

    def rules(self) -> list[dict[str, str]]:
        return read_rules(self.rules_path)


def render_rules_page(rules: list[dict[str, str]]) -> str:
    cards = "".join(
        f'<article class="rule"><h2>{escape(rule["name"])}</h2><pre>{escape(rule["content"])}</pre></article>'
        for rule in rules
    ) or '<p class="muted">暂无可显示的 .txt 规则 / No readable .txt rules.</p>'
    return PAGE_HEAD + '<main class="wrap"><a class="back" href="/">← 返回概览</a><h1>游戏规则</h1><p class="lead">只读展示当前挂载的文本规则。</p>' + cards + '</main></body></html>'


def valid_host_header(header: str | None, panel_port: int) -> bool:
    """Accept only local dashboard names on the internal or published port."""
    if not header or any(char.isspace() for char in header) or "/" in header or "@" in header:
        return False
    try:
        parts = urlsplit("http://" + header)
        host, port = parts.hostname, parts.port
    except ValueError:
        return False
    if not host or port not in {INTERNAL_PANEL_PORT, panel_port} or parts.path or parts.query or parts.fragment:
        return False
    return host in {"localhost", "127.0.0.1", "::1"}


def make_handler(dashboard: Dashboard, *, panel_port: int = INTERNAL_PANEL_PORT):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            hosts = self.headers.get_all("Host", [])
            if len(hosts) != 1 or not valid_host_header(hosts[0], panel_port):
                logging.getLogger(__name__).warning("Rejected panel request with non-local Host header")
                self.send_error(421, "Misdirected Request")
                return
            path = urlsplit(self.path).path
            if path == "/":
                self._send(PAGE, "text/html; charset=utf-8")
            elif path == "/rules":
                self._send(render_rules_page(dashboard.rules()), "text/html; charset=utf-8")
            elif path == "/api/status":
                self._send(json.dumps(dashboard.status(), ensure_ascii=False), "application/json; charset=utf-8")
            elif path == "/api/rules":
                self._send(json.dumps(dashboard.rules(), ensure_ascii=False), "application/json; charset=utf-8")
            else:
                logging.getLogger(__name__).warning("Unknown panel route requested")
                self.send_error(404)

        def _send(self, body: str, content_type: str):
            encoded = body.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(encoded)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'self'")
            self.end_headers()
            self.wfile.write(encoded)

        def log_message(self, fmt, *args):
            return  # Polling is quiet; rejection, route and backend transitions are logged above.

    return Handler


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    state_path = Path(os.environ.get("LUMINE_PANEL_STATE", "/status/status.json"))
    rules_path = Path(os.environ.get("LUMINE_PANEL_RULES", "/rules"))
    health_url = os.environ.get("LUMINE_PANEL_HEALTH_URL", "http://server:8000/health")
    panel_port = int(os.environ.get("LUMINE_PANEL_PORT", str(INTERNAL_PANEL_PORT)))
    if not 1 <= panel_port <= 65535:
        raise ValueError("LUMINE_PANEL_PORT must be a TCP port")
    enabled = os.environ.get("LUMINE_PANEL_TELEMETRY", "1") != "0"
    sampler = TelemetrySampler(enabled=enabled)
    dashboard = Dashboard(state_path=state_path, rules_path=rules_path, health_url=health_url, sampler=sampler)
    if enabled:
        threading.Thread(target=sampler.run_forever, name="gpu-telemetry", daemon=True).start()
    server = ThreadingHTTPServer(("0.0.0.0", INTERNAL_PANEL_PORT), make_handler(dashboard, panel_port=panel_port))
    server.daemon_threads = True
    logging.getLogger(__name__).info("lumine2-docker-deploy panel listening on port %s", INTERNAL_PANEL_PORT)
    try:
        server.serve_forever(poll_interval=0.5)
    finally:
        server.server_close()


PAGE_HEAD = '''<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>lumine2-docker-deploy · 部署面板</title><style>
:root{color-scheme:dark;font-family:Inter,"Segoe UI",system-ui,sans-serif;background:#0b1220;color:#f0f5ff}*{box-sizing:border-box}body{margin:0;background:radial-gradient(circle at 80% 0%,#183052 0,transparent 35%),#0b1220;min-height:100vh}.wrap{max-width:1240px;margin:auto;padding:38px 26px 72px}.top{display:flex;justify-content:space-between;align-items:center;gap:20px}.eyebrow{font-size:12px;letter-spacing:.18em;text-transform:uppercase;color:#8dabce;font-weight:700}h1{font-size:clamp(30px,4vw,52px);letter-spacing:-.045em;margin:7px 0 4px}h2{font-size:17px;margin:0 0 18px;letter-spacing:-.02em}.lead{color:#94a6c0;margin:5px 0 30px;font-size:15px}.pill{border:1px solid #294560;border-radius:999px;padding:9px 14px;color:#b9cee5;font-size:13px;white-space:nowrap}.pill.ok{color:#80e1b8;border-color:#267e67;background:#10382f}.pill.bad{color:#ffc3ac;border-color:#834234;background:#3a201e}.notice{margin:-10px 0 20px;padding:14px 18px;border-radius:13px;border:1px solid #8a5541;background:#38251f;color:#ffd1b7;font-size:14px}.notice.muted-notice{border-color:#3f5268;background:#18283a;color:#abc0d7}.grid{display:grid;grid-template-columns:repeat(12,1fr);gap:16px}.card{grid-column:span 6;background:linear-gradient(145deg,#16243a,#101c2e);border:1px solid #263a53;border-radius:20px;padding:23px 25px;box-shadow:0 12px 35px #0002}.wide{grid-column:span 12}.pair{display:flex;justify-content:space-between;gap:20px;padding:10px 0;border-top:1px solid #253850;font-size:14px}.pair span:first-child{color:#92a9c6}.pair span:last-child{text-align:right;overflow-wrap:anywhere}.good{color:#80e1b8}.warn{color:#ffd18d}.muted{color:#8ea2bc}.bad-text{color:#ff9e91}.gpu-title{display:flex;align-items:center;justify-content:space-between;gap:12px;margin-bottom:16px}.gpu-title h2{margin:0}.gpu-stack{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:14px}.gpu{background:#0c1a2c;border:1px solid #263a54;border-radius:16px;padding:17px}.gpu h3{font-size:15px;margin:0 0 4px}.gpu small{color:#879db9;overflow-wrap:anywhere}.bars{display:grid;gap:13px;margin-top:22px}.bar-line{display:flex;justify-content:space-between;font-size:12px;color:#a3bad4;margin-bottom:5px}.track{height:8px;background:#23374e;border-radius:9px;overflow:hidden}.fill{height:100%;border-radius:9px;background:linear-gradient(90deg,#5aaef0,#68e0ba)}.spark{display:block;width:100%;height:23px;margin-top:4px}.gpu-foot{color:#879db9;font-size:12px;margin-top:15px}.rule{background:#142238;border:1px solid #29415b;border-radius:16px;padding:20px 24px;margin:14px 0}.rule pre{white-space:pre-wrap;overflow-wrap:anywhere;font:14px/1.7 ui-monospace,Consolas,monospace;color:#d3e0f3}.back{color:#8adacc;text-decoration:none;font-size:14px}.footer{color:#7d93ae;font-size:12px;margin-top:26px}@media(max-width:850px){.card{grid-column:span 12}.gpu-stack{grid-template-columns:1fr}}@media(max-width:560px){.wrap{padding:25px 15px 50px}.top{align-items:flex-start;flex-direction:column}.card{padding:18px}.pair{font-size:13px}}
</style></head><body>'''

PAGE = PAGE_HEAD + '''<main class="wrap"><div class="top"><div><div class="eyebrow">Local inference / community deployment</div><h1>lumine2-docker-deploy</h1><p class="lead">部署状态、推理服务与 GPU 运行情况</p></div><div id="state-pill" class="pill">正在读取状态…</div></div><div id="drift-alert" class="notice" hidden></div><div class="grid"><section class="card"><h2>当前部署</h2><div id="deployment"></div></section><section class="card"><h2>推理服务</h2><div id="server"></div></section><section class="card wide"><div class="gpu-title"><h2>GPU 遥测</h2><span id="sample-age" class="muted"></span></div><div id="gpu"></div></section><section class="card"><h2>运行配置</h2><div id="settings"></div></section><section class="card"><h2>版本与规则</h2><div id="versions"></div><p><a class="back" href="/rules">查看游戏规则 →</a></p></section></div><p class="footer">本页面每 3 秒刷新。GPU 指标只读；服务健康检查不发送推理请求。</p></main><script>
const $=id=>document.getElementById(id);const esc=s=>String(s??'—').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));const row=(k,v,cls='')=>`<div class="pair"><span>${esc(k)}</span><span class="${cls}">${esc(v)}</span></div>`;const fmt=(v,s='')=>v===null||v===undefined?'不可用':`${Math.round(v*10)/10}${s}`;
function spark(points,total){const vals=(points||[]).map(p=>p.value).filter(Number.isFinite);if(vals.length<2)return '';const ceiling=Number.isFinite(total)&&total>0?total:Math.max(1,...vals);const xy=vals.map((v,i)=>`${(i/(vals.length-1)*100).toFixed(1)},${(22-Math.max(0,Math.min(1,v/ceiling))*20).toFixed(1)}`).join(' ');return `<svg class="spark" viewBox="0 0 100 23" preserveAspectRatio="none" aria-hidden="true"><polyline points="${xy}" fill="none" stroke="#71cbbd" stroke-width="1.6" vector-effect="non-scaling-stroke"/></svg>`}
function bar(label,value,total,suffix,peak,trend){const pct=Number.isFinite(value)&&Number.isFinite(total)&&total>0?Math.max(0,Math.min(100,value/total*100)):0;return `<div><div class="bar-line"><span>${esc(label)}</span><span>${esc(fmt(value,suffix))}${peak==null?'':` · 峰值 ${esc(fmt(peak,suffix))}`}</span></div><div class="track"><div class="fill" style="width:${pct}%"></div></div>${spark(trend,total)}</div>`}
function render(d){const p=d.deployment||{},h=d.server||{},f=h.fields||{},g=d.gpu||{},up=p.update||{},s=p.settings||{};const running=h.reachable&&f.status==='ok'&&f.engine==='sash',drift=p.deployment_drift;const versionStatus=drift===true?'版本不一致':drift===false?'已核验':'尚未核验';$('state-pill').textContent=drift===true?'运行容器版本不一致':running?'推理服务运行中':d.deployment_error||h.error||'推理服务未就绪';$('state-pill').className='pill '+(running&&drift!==true?'ok':'bad');const alert=$('drift-alert');alert.hidden=drift===false;if(drift===true){alert.textContent='运行容器的 SASH 或部署包版本与锁定版本不一致。请使用部署命令重新启动或更新服务，并再次检查状态。';alert.className='notice'}else if(drift!==false){alert.textContent='尚未核验运行容器版本。请执行部署命令的 doctor 检查，或重新启动服务后刷新面板。';alert.className='notice muted-notice'}$('deployment').innerHTML=row('模型',p.model_name)+row('来源',p.model_source)+row('模型版本',p.model_source==='local'?'本地文件':p.model_revision)+row('镜像',p.image)+row('镜像 ID',p.image_id)+row('运行版本',versionStatus,drift===true?'bad-text':drift===false?'good':'warn')+row('本机 API 端口',p.port)+row('容器检查时间',p.verified_at);$('server').innerHTML=row('状态',running?'正常':'不可达',running?'good':'bad-text')+row('引擎',f.engine)
+row('推理 GPU',f.gpu)
+row('设备 UUID',f.gpu_uuid)
+row('容器设备编号',f.gpu_device_index)
+row('PCI 地址',f.gpu_pci_address)
+row('推理卡核对',d.gpu_match===true?'在部署设备中':d.gpu_match===false?'与部署选择不符':'未知',d.gpu_match===false?'bad-text':'')
+row('正在推理',f.busy===undefined?'不可用':f.busy?'是':'否')+row('上下文长度',f.max_len)+row('KV 序列',f.kv_seq)+row('缓存轮次',f.cached_turns)+row('剩余容量',f.capacity_left);
const devices=g.devices||[];$('sample-age').textContent=g.enabled===false?'遥测已关闭':g.latest_age_seconds==null?'暂无采样':`${g.stale?'数据已过期 · ':''}${g.latest_age_seconds} 秒前采样`;$('gpu').innerHTML=g.enabled===false?'<p class="muted">已关闭 GPU 遥测</p>':devices.length?`<div class="gpu-stack">${devices.map(x=>{const m=x.metrics||{},v=k=>m[k]?.value,pk=k=>x.peaks?.[k],tr=k=>x.trends?.[k];return `<article class="gpu"><h3>${esc(x.name||'GPU')}</h3><small>${esc(x.uuid)}</small><div class="bars">${bar('负载',v('load_pct'),100,'%',pk('load_pct'),tr('load_pct'))}${bar('显存',v('vram_used_mib'),v('vram_total_mib'),' MiB',pk('vram_used_mib'),tr('vram_used_mib'))}${bar('功率',v('power_w'),v('power_limit_w'),' W',pk('power_w'),tr('power_w'))}</div><div class="gpu-foot">${x.available?'实时':x.stale?'数据已过期':'当前不可用'} · 显存总量 ${esc(fmt(v('vram_total_mib'),' MiB'))} · 功率上限 ${esc(fmt(v('power_limit_w'),' W'))}</div></article>`}).join('')}</div>`:'<p class="muted">暂无 GPU 数据</p>';
let settings=Object.entries(s).map(([k,v])=>row(k,v));let checks=(d.setting_checks||[]).filter(x=>!x.matches);if(checks.length){settings.push(row('配置差异','请检查参数并重新执行 up','bad-text'));for(const x of checks)settings.push(row(x.setting,`期望 ${x.expected} · 运行中 ${x.actual}`,'warn'))}$('settings').innerHTML=settings.join('')||'<p class="muted">暂无配置快照</p>';const newer=!!up.checked_at&&!up.error&&up.revision&&p.upstream_revision&&up.revision!==p.upstream_revision;const updateText=up.error?'检查失败':newer?'检查到新版本，可运行 update --check':up.checked_at?'截至检查时无新版本':'尚未检查';$('versions').innerHTML=row('部署版本',p.deployment_revision)+row('上游版本',p.upstream_revision)+row('更新分支',up.branch)+row('最新已知版本',up.revision)+row('检查时间',up.checked_at)+row('更新状态',updateText,newer?'warn':'')+row('更新错误',up.error,up.error?'warn':'');}
async function refresh(){try{const r=await fetch('/api/status',{cache:'no-store'});if(!r.ok)throw Error('HTTP '+r.status);render(await r.json())}catch(e){$('state-pill').textContent='面板数据暂不可用';$('state-pill').className='pill bad'}}refresh();setInterval(refresh,3000);
</script></body></html>'''
