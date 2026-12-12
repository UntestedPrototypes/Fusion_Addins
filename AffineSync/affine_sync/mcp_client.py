"""Minimal MCP (JSON-RPC over stdio) client for affine-mcp-server.

Standard library only. One client = one server process. Use it as a context
manager so the process (and any children) is always terminated, also on
errors and timeouts.
"""
import json
import os
import queue
import subprocess
import threading
import time

PROTOCOL_VERSION = '2025-06-18'

# Tools the add-in never needs. Disabling them in the spawned server is a
# safety net: even a bug in this add-in cannot delete docs, folders or blobs.
DISABLED_TOOLS = [
    'delete_doc', 'delete_workspace', 'delete_folder', 'delete_collection',
    'delete_tag', 'delete_blob', 'cleanup_blobs', 'delete_comment',
    'delete_organize_link', 'delete_database_row', 'replace_doc_with_markdown',
    'trash_doc', 'update_workspace',
]


_live = set()                   # running server processes, for kill_all()
_live_lock = threading.Lock()


def kill_all():
    """Terminate every server this module started (used when the add-in stops)."""
    with _live_lock:
        procs = list(_live)
    for p in procs:
        _kill_tree(p)


class McpError(Exception):
    def __init__(self, message, code=None, retryable=None):
        super().__init__(message)
        self.code = code
        self.retryable = retryable


class McpTimeout(McpError):
    pass


def _kill_tree(proc):
    """Terminate the process and everything it spawned."""
    if proc is None or proc.poll() is not None:
        return
    if os.name == 'nt':
        try:
            subprocess.run(['taskkill', '/T', '/F', '/PID', str(proc.pid)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=10, creationflags=subprocess.CREATE_NO_WINDOW)
        except Exception:
            pass
    if proc.poll() is None:
        try:
            proc.kill()
        except Exception:
            pass
    try:
        proc.wait(timeout=5)
    except Exception:
        pass


class McpClient:
    def __init__(self, node_exe, server_js, env_extra=None, call_timeout=90,
                 log=None):
        self.node_exe = node_exe
        self.server_js = server_js
        self.env_extra = env_extra or {}
        self.call_timeout = call_timeout
        self.log = log or (lambda msg: None)
        self._proc = None
        self._lines = queue.Queue()
        self._next_id = 1
        self._stderr_tail = []

    # -- lifecycle ---------------------------------------------------------
    def __enter__(self):
        self.start()
        return self

    def __exit__(self, *exc):
        self.close()
        return False

    def start(self):
        env = dict(os.environ)
        env.update(self.env_extra)
        env['AFFINE_DISABLED_TOOLS'] = ','.join(DISABLED_TOOLS)
        flags = subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
        self._proc = subprocess.Popen(
            [self.node_exe, self.server_js],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env=env, creationflags=flags)
        with _live_lock:
            _live.add(self._proc)
        threading.Thread(target=self._read_stdout, daemon=True).start()
        threading.Thread(target=self._read_stderr, daemon=True).start()
        self._request('initialize', {
            'protocolVersion': PROTOCOL_VERSION,
            'capabilities': {},
            'clientInfo': {'name': 'AffineSync', 'version': '1.0.0'},
        }, timeout=60)
        self._send({'jsonrpc': '2.0', 'method': 'notifications/initialized'})

    def close(self):
        proc, self._proc = self._proc, None
        if proc is None:
            return
        try:
            proc.stdin.close()          # stdio servers exit when stdin closes
            proc.wait(timeout=3)
        except Exception:
            pass
        _kill_tree(proc)
        with _live_lock:
            _live.discard(proc)

    # -- io ----------------------------------------------------------------
    def _read_stdout(self):
        proc = self._proc
        try:
            for raw in proc.stdout:
                self._lines.put(raw)
        finally:
            self._lines.put(None)       # EOF marker

    def _read_stderr(self):
        proc = self._proc
        for raw in proc.stderr:
            line = raw.decode('utf-8', 'replace').rstrip()
            # Server diagnostics; the server redacts credentials itself.
            self._stderr_tail = (self._stderr_tail + [line])[-20:]

    def _send(self, msg):
        if self._proc is None or self._proc.poll() is not None:
            raise McpError('affine-mcp exited: ' + ' | '.join(self._stderr_tail[-5:]))
        self._proc.stdin.write((json.dumps(msg) + '\n').encode('utf-8'))
        self._proc.stdin.flush()

    def _request(self, method, params, timeout=None):
        rid = self._next_id
        self._next_id += 1
        self._send({'jsonrpc': '2.0', 'id': rid, 'method': method, 'params': params})
        deadline = time.monotonic() + (timeout or self.call_timeout)
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                raise McpTimeout(f'{method} timed out')
            try:
                raw = self._lines.get(timeout=left)
            except queue.Empty:
                raise McpTimeout(f'{method} timed out')
            if raw is None:
                raise McpError('affine-mcp exited: ' + ' | '.join(self._stderr_tail[-5:]))
            try:
                msg = json.loads(raw.decode('utf-8'))
            except ValueError:
                continue
            if msg.get('id') != rid:
                continue                # notifications / logging
            if 'error' in msg:
                err = msg['error']
                raise McpError(f"{method}: {err.get('message')}", code=err.get('code'))
            return msg.get('result')

    # -- tools -------------------------------------------------------------
    def call(self, name, args, timeout=None):
        """Call a tool and return its parsed JSON payload."""
        result = self._request('tools/call', {'name': name, 'arguments': args},
                               timeout=timeout)
        payload = result.get('structuredContent')
        if payload is None:
            texts = [c.get('text', '') for c in result.get('content', [])
                     if c.get('type') == 'text']
            joined = '\n'.join(texts)
            try:
                payload = json.loads(joined) if joined else {}
            except ValueError:
                payload = {'text': joined}
        if result.get('isError') or (isinstance(payload, dict) and payload.get('ok') is False):
            p = payload if isinstance(payload, dict) else {}
            msg = p.get('message') or p.get('error') or p.get('text') or str(payload)
            raise McpError(f'{name}: {msg}', code=p.get('code'),
                           retryable=p.get('retryable'))
        return payload
