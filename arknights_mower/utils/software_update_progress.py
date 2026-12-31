"""Small stdlib progress service that survives replacement of the application.

It temporarily reuses registered instance ports, preserving their token hashes
and listening addresses. No extra port or reverse-proxy route is required.
"""

import hashlib
import hmac
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

if __package__:
    from . import update_runtime as runtime
else:
    import update_runtime as runtime


def read_status(state):
    state = Path(state)
    result = runtime.read_json(
        state / "status.json", {"status": "idle", "message": "尚未执行软件更新"}
    )
    if result.get("status") == "running" and not runtime.active_job(state):
        result.update(
            status="failed", message="更新程序意外退出，请查看日志和备份后再试"
        )
    result["cancellable"] = (
        result.get("status") == "running"
        and result.get("cancellable", False)
        and not (state / "active/installing.json").exists()
        and not (state / "active/rolling.json").exists()
        and not (state / "active/cancel.json").exists()
    )
    if result.get("status") == "running" and (state / "active/cancel.json").exists():
        result["message"] = "正在取消更新，等待下载或构建进程退出"
    # Bytes describe the package download only. Do not carry its percentage
    # into extraction, dependency installation or instance restart.
    result["progress"] = None
    if result.get("status") == "succeeded":
        result["progress"] = 100
    elif (
        result.get("phase") == "downloading"
        and result.get("status") == "running"
        and result.get("total", 0) > 0
    ):
        result["progress"] = min(
            100, max(0, round(result.get("current", 0) / result["total"] * 100, 1))
        )
    if log_path := result.get("log_path"):
        try:
            with Path(log_path).open("rb") as log:
                log.seek(max(0, log.seek(0, 2) - 16000))
                result["log"] = log.read().decode("utf-8", errors="replace")
        except OSError:
            pass
    return {
        "ok": True,
        **result,
        "last_check": runtime.read_json(state / "last-check.json", {}),
    }


def cancel_update(state, job_id):
    state = Path(state)
    with runtime.submission_lock(state):
        owner = runtime.read_json(state / "active/owner.json", {})
        if not job_id or owner.get("id") != job_id or not runtime.active_job(state):
            raise ValueError("该更新任务已经结束，请刷新状态")
        if (state / "active/installing.json").exists() or (
            state / "active/rolling.json"
        ).exists():
            raise ValueError("已开始替换程序，请等待安装和重启完成")
        runtime.write_json(state / "active/cancel.json", {"id": job_id})
    return {"ok": True, "message": "正在取消更新，等待下载或构建进程退出"}


# Public static shell only. Credentials arrive in the URL fragment, are removed
# immediately, and are sent only in the existing token header to same-origin APIs.
PROGRESS_HTML = r"""<!doctype html>
<html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="referrer" content="no-referrer"><title>Mower 更新进度</title>
<style>
:root{color-scheme:light dark;font:15px/1.65 system-ui,sans-serif;-webkit-font-smoothing:antialiased}
body{margin:0;padding:24px;background:light-dark(#f5f6f8,#18181c)}
main{max-width:880px;margin:24px auto;padding:24px;border-radius:12px;background:light-dark(white,#242428);box-shadow:0 2px 14px #0001}
h1{font-size:22px;margin:0 0 12px}p{overflow-wrap:anywhere}pre{max-height:55vh;overflow:auto;white-space:pre-wrap;overflow-wrap:anywhere;font:13px/1.6 ui-monospace,monospace}
button,a{display:inline-block;box-sizing:border-box;min-height:40px;padding:8px 14px;border-radius:6px;font:inherit}
button{cursor:pointer}button:disabled{cursor:default;opacity:.5}#cancel[hidden]{display:none}#bytes{font-variant-numeric:tabular-nums}#connection{opacity:.65}
.progress-row{display:flex;align-items:center;gap:12px;margin:16px 0 8px}
#progress{--progress-color:light-dark(#18a058,#63e2b7);display:block;flex:1;min-width:0;height:8px;border:0;border-radius:100px;overflow:hidden;appearance:none;background:light-dark(#eee,#ffffff14)}
#progress::-webkit-progress-bar{background:light-dark(#eee,#ffffff14);border-radius:100px}
#progress::-webkit-progress-value{background:var(--progress-color,#18a058);border-radius:100px;transition:width .2s ease}
#progress::-moz-progress-bar{background:var(--progress-color,#18a058);border-radius:100px}
#progress:indeterminate{background:linear-gradient(90deg,transparent,var(--progress-color,#18a058),transparent) 0 0/40% 100% no-repeat,light-dark(#eee,#ffffff14);animation:activity 1.6s ease-in-out infinite}
#progress:indeterminate::-webkit-progress-bar{background:transparent}
#progress:indeterminate::-moz-progress-bar{background:transparent}
#progress[data-status="failed"]{--progress-color:light-dark(#d03050,#e88080)}#progress[data-status="cancelled"]{--progress-color:light-dark(#f0a020,#f2c97d)}
#percentage{min-width:4ch;text-align:right;font-variant-numeric:tabular-nums}
#message,#bytes,#connection{margin:8px 0}
@keyframes activity{from{background-position:-70% 0}to{background-position:170% 0}}
@media(prefers-reduced-motion:reduce){#progress:indeterminate{animation:none;background-position:50% 0}#progress::-webkit-progress-value{transition:none}}
</style><main><h1>Mower 更新进度</h1>
<div class="progress-row"><progress id="progress" max="100" aria-label="软件更新进度" aria-describedby="message"></progress><span id="percentage"></span></div>
<p id="message" role="status" aria-live="polite">正在读取更新状态…</p><p id="bytes"></p>
<p id="connection"></p><button id="cancel" hidden disabled>取消更新</button> <a id="return" href="/mowersettings#software-update">返回 Mower</a>
<details><summary>安装日志</summary><pre id="log"></pre></details></main>
<script>
const parameters = new URLSearchParams(location.hash.slice(1));
let token = parameters.get('token') ?? sessionStorage.getItem('mower-update-token') ?? '';
if (parameters.has('token')) sessionStorage.setItem('mower-update-token', token);
history.replaceState(null, '', location.pathname);
const headers = {'token':token, 'X-Mower-Update':'1', 'Content-Type':'application/json'};
const message = document.getElementById('message'), log = document.getElementById('log');
const cancel = document.getElementById('cancel'), connection = document.getElementById('connection');
const progress = document.getElementById('progress'), percentage = document.getElementById('percentage');
document.getElementById('return').href = '/?'+new URLSearchParams({token}).toString();
let job = null, cancelling = false;
async function poll(){
  try {
    const response = await fetch('/software-update/status', {headers, cache:'no-store', signal:AbortSignal.timeout(5000)});
    if (!response.ok) throw new Error(response.status === 403 ? '认证失败，请从 Mower 重新打开更新进度。' : '更新服务正在交接，稍后自动重试。');
    const data = await response.json();
    if (!data.ok) throw new Error(data.message);
    job = data; message.textContent = data.message; log.textContent = data.log || '';
    progress.dataset.status = data.status;
    if (data.progress != null) progress.value = data.progress;
    else if (data.status === 'running') progress.removeAttribute('value');
    else progress.value = data.status === 'idle' ? 0 : 100;
    percentage.textContent = data.progress != null ? data.progress+'%' : '';
    progress.setAttribute('aria-valuetext', data.message || '正在读取更新状态');
    document.getElementById('bytes').textContent = data.current ? '已下载 '+(data.current/1048576).toFixed(1)+' MiB'+(data.total ? ' / '+(data.total/1048576).toFixed(1)+' MiB' : '') : '';
    connection.textContent = '';
    cancel.disabled = !data.cancellable || cancelling;
    cancel.hidden = data.updates_enabled === false;
    if (['succeeded','failed','cancelled'].includes(data.status)) return;
  } catch(error) { connection.textContent = error.message || '更新服务正在交接，稍后自动重试。'; }
  setTimeout(poll, 1000);
}
cancel.onclick = async () => {
  if (!job?.cancellable || cancelling) return;
  cancelling = true; cancel.disabled = true;
  try {
    const response = await fetch('/software-update/cancel', {method:'POST', headers, body:JSON.stringify({id:job.id}), signal:AbortSignal.timeout(5000)});
    const data = await response.json();
    connection.textContent = data.message;
    if (!data.ok) cancelling = false;
  } catch { cancelling = false; connection.textContent = '取消请求未送达，请稍后重试。'; }
};
poll();
</script></html>"""


class ProgressServers:
    def __init__(self, state, records):
        self.state = state
        self.records = records
        self.servers = []

    def handler(self, token_hash, updates_enabled=True):
        state = self.state

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def reply(self, code, body, content_type="application/json; charset=utf-8"):
                content = (
                    body.encode("utf-8")
                    if isinstance(body, str)
                    else json.dumps(body, ensure_ascii=False).encode("utf-8")
                )
                self.send_response(code)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(content)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("Referrer-Policy", "no-referrer")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                self.wfile.write(content)

            def authorized(self):
                supplied = hashlib.sha256(
                    self.headers.get("token", "").encode()
                ).hexdigest()
                return hmac.compare_digest(supplied, token_hash)

            def do_GET(self):
                path = urlparse(self.path).path
                if path in ("/software-update/progress", "/", "/mowersettings"):
                    return self.reply(200, PROGRESS_HTML, "text/html; charset=utf-8")
                if not self.authorized():
                    return self.reply(403, {"ok": False})
                if path != "/software-update/status":
                    return self.reply(404, {"ok": False})
                result = read_status(state)
                result["updates_enabled"] = updates_enabled
                if not updates_enabled:
                    result["cancellable"] = False
                self.reply(200, result)

            def do_POST(self):
                rejection = None
                if (
                    not self.authorized()
                    or not updates_enabled
                    or self.headers.get("X-Mower-Update") != "1"
                ):
                    rejection = 403
                elif self.path != "/software-update/cancel":
                    rejection = 404
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                    if not 0 < length <= 1024:
                        raise ValueError("无效的取消请求")
                    self.connection.settimeout(5)
                    # Closing with unread POST data can reset the connection on
                    # Windows before the client receives the rejection response.
                    body = self.rfile.read(length)
                except (ValueError, OSError) as exc:
                    if rejection:
                        return self.reply(rejection, {"ok": False})
                    return self.reply(400, {"ok": False, "message": str(exc)})
                if rejection:
                    return self.reply(rejection, {"ok": False})
                try:
                    data = json.loads(body)
                    result = cancel_update(state, data.get("id"))
                except (ValueError, OSError, AttributeError) as exc:
                    return self.reply(400, {"ok": False, "message": str(exc)})
                self.reply(200, result)

        return Handler

    def start(self):
        seen = set()
        for record in self.records:
            # Older launchers did not publish auth information. Never guess
            # their token or replace a remote listener with an open service.
            port, host, token_hash = (
                record.get(key) for key in ("port", "listen_host", "token_hash")
            )
            if (
                record.get("kind") != "instance"
                or not port
                or not token_hash
                or port in seen
            ):
                continue
            try:
                hosts = runtime.web_listen_hosts(host)
            except ValueError:
                continue
            seen.add(port)
            allowed = not record.get("managed") or record.get("updates_enabled") is True
            handler = self.handler(token_hash, allowed)
            for address in hosts:
                try:
                    self._start_server(address, port, handler)
                except OSError as exc:
                    print(f"更新进度服务无法接管 {address}:{port}：{exc}", flush=True)

    def _start_server(self, host, port, handler):
        server = ThreadingHTTPServer((host, port), handler)
        try:
            thread = threading.Thread(
                target=server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True
            )
            thread.start()
        except BaseException:
            server.server_close()
            raise
        self.servers.append((server, thread))

    def close(self):
        for server, thread in self.servers:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)
        self.servers.clear()
