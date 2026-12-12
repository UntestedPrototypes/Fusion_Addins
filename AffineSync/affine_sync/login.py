"""Run affine-mcp's own CLI (login, status) from the add-in.

The password is handed to `affine-mcp login` on stdin, never on the command
line (other processes can read command lines), never written to a file or
log by the add-in, and dropped right after the call. Where it ends up is
affine-mcp's decision: with "stay signed in" (--save-credentials) affine-mcp
stores it in its own config (%USERPROFILE%\\.config\\affine-mcp\\config) so the
server can renew the session; without it only a session cookie is saved.
"""
import os
import subprocess

from .mcp_client import _kill_tree

CONFIG_FILE = os.path.join(os.path.expanduser('~'), '.config', 'affine-mcp', 'config')

# Lines worth showing from the CLI's output (it never echoes the password).
_KEEP = ('✓', '✗', 'Signed in', 'Saved', 'Verified workspace', 'Selected workspace',
         'failed', 'Failed', 'Error', 'error', 'not available', 'required', 'Warning',
         'Authenticated', 'Workspace', 'URL')


def is_logged_in():
    try:
        with open(CONFIG_FILE, 'r', encoding='utf-8') as f:
            text = f.read()
    except OSError:
        return False
    for key in ('AFFINE_COOKIE=', 'AFFINE_PASSWORD=', 'AFFINE_API_TOKEN='):
        for line in text.splitlines():
            if line.startswith(key) and line[len(key):].strip():
                return True
    return False


def run_cli(cfg, args, stdin_text=None, timeout=90):
    """Run `affine-mcp <args>`. Returns (exit code, combined output)."""
    flags = subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
    proc = subprocess.Popen([cfg['node_exe'], cfg['server_js']] + args,
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, creationflags=flags)
    try:
        out, _ = proc.communicate(
            input=(stdin_text or '').encode('utf-8'), timeout=timeout)
        return proc.returncode, out.decode('utf-8', 'replace')
    except subprocess.TimeoutExpired:
        return -1, f'affine-mcp {args[0]} timed out after {timeout} s'
    finally:
        _kill_tree(proc)


def _summary(output):
    lines = [l.strip() for l in output.splitlines() if l.strip()]
    keep = [l for l in lines if any(k in l for k in _KEEP)]
    return '\n'.join(keep or lines[-6:])


def login(cfg, url, email, password, workspace_id, stay_signed_in):
    """Sign in to self-hosted AFFiNE with email/password. Returns (ok, message)."""
    args = ['login', '--url', url.strip(), '--force']
    if workspace_id:
        args += ['--workspace-id', workspace_id]
    if stay_signed_in:
        args.append('--save-credentials')
    # Answers to the CLI's prompts: auth method 1 (email/password), email, password.
    answers = f'1\n{email.strip()}\n{password}\n'
    try:
        code, out = run_cli(cfg, args, stdin_text=answers, timeout=90)
    finally:
        answers = password = None       # noqa: F841  (drop our copies)
    return code == 0 and is_logged_in(), _summary(out)


def status(cfg):
    code, out = run_cli(cfg, ['status'], timeout=60)
    return code == 0, _summary(out)
