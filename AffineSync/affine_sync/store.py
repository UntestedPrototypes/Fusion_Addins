"""Config, local state (component -> AFFiNE doc mapping) and the retry queue.

Everything lives next to the add-in:
  config.json        settings (no credentials; those stay in affine-mcp's own
                     saved config created by `affine-mcp login`)
  data/state.json    mapping and last synced fingerprints
  data/queue.json    sync jobs not yet delivered to AFFiNE
  data/shots/        screenshots waiting to be uploaded
"""
import json
import os
import re
import shutil
import subprocess
import threading
import time

ADDIN_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_PATH = os.path.join(ADDIN_DIR, 'config.json')
EXAMPLE_PATH = os.path.join(ADDIN_DIR, 'config.example.json')
DATA_DIR = os.path.join(ADDIN_DIR, 'data')
SHOTS_DIR = os.path.join(DATA_DIR, 'shots')
STATE_PATH = os.path.join(DATA_DIR, 'state.json')
QUEUE_PATH = os.path.join(DATA_DIR, 'queue.json')
PROJECTS_PATH = os.path.join(DATA_DIR, 'projects.json')
LOG_PATH = os.path.join(DATA_DIR, 'sync.log')

MIN_NODE = (20, 18, 1)

DEFAULTS = {
    'node_exe': '',
    'server_js': '',
    'affine_email': '',
    'workspace_id': '',
    'template_doc_id': '',
    'part_tag': 'Part',
    'id_prefixes': ['MECH-', 'ELEC-', 'FW-'],
    'default_prefix': 'MECH-',
    'new_part_status': 'Designed',
    'sync_on_save': False,
    'confirm_changes': True,
    'addin_template_doc_id': '',
    'revision_change_pct': 10,
    'page_width': 'fullWidth',
    'skip_autosaves': True,
    'skip_untracked_documents': True,
    'image_views': ['iso', 'front', 'top', 'right'],
    'view_width': 800,
    'view_height': 600,
    'view_gap': 24,
    'max_shots_per_save': 20,
    'call_timeout_s': 90,
    'sync_timeout_s': 600,
    'max_attempts': 10,
}

lock = threading.RLock()


# On Windows, replacing or opening a file fails with "Access is denied" while
# something else has it open for a moment (a virus scanner, the search
# indexer, cloud-folder sync). Retry for a few seconds instead of failing.
_RETRY_S, _RETRY_STEP = 5.0, 0.1


def _read_json(path, default):
    deadline = time.monotonic() + _RETRY_S
    while True:
        try:
            with open(path, 'r', encoding='utf-8') as f:
                return json.load(f)
        except FileNotFoundError:
            return default
        except PermissionError:
            if time.monotonic() > deadline:
                raise
            time.sleep(_RETRY_STEP)
        except (OSError, ValueError):
            return default


def _write_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + '.tmp'
    deadline = time.monotonic() + _RETRY_S
    while True:
        try:
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
            os.replace(tmp, path)
            return
        except PermissionError:
            if time.monotonic() > deadline:
                break
            time.sleep(_RETRY_STEP)
    # Still locked against replacing (a scanner or indexer that opened it
    # without delete sharing): write into the file itself instead, which such
    # readers allow. Not atomic, but the data is complete.
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    try:
        os.remove(tmp)
    except OSError:
        pass
    log_line = f'{os.path.basename(path)} was locked; written in place'
    try:
        with open(LOG_PATH, 'a', encoding='utf-8') as f:
            f.write(f'{time.strftime("%Y-%m-%d %H:%M:%S")} {log_line}\n')
    except OSError:
        pass


# -- config ----------------------------------------------------------------
def load_config():
    with lock:
        if not os.path.exists(CONFIG_PATH) and os.path.exists(EXAMPLE_PATH):
            shutil.copyfile(EXAMPLE_PATH, CONFIG_PATH)
        cfg = dict(DEFAULTS)
        cfg.update(_read_json(CONFIG_PATH, {}))
        return cfg


def save_config(cfg):
    with lock:
        _write_json(CONFIG_PATH, cfg)


def node_version(node_exe):
    out = subprocess.run([node_exe, '--version'], capture_output=True, text=True,
                         timeout=20, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    m = re.match(r'v(\d+)\.(\d+)\.(\d+)', out.stdout.strip())
    return tuple(int(x) for x in m.groups()) if m else None


def resolve_server_paths(cfg):
    """Find node.exe and affine-mcp-server's entry script, store them in the
    config, and return a list of problems (empty when everything is fine).
    Fusion's Python may not inherit the user's PATH, so the full paths are
    resolved once here and then used as-is."""
    problems = []
    node = cfg.get('node_exe') or ''
    if not os.path.isfile(node):
        cands = [shutil.which('node') or '',
                 os.path.join(os.environ.get('ProgramFiles', r'C:\Program Files'), 'nodejs', 'node.exe'),
                 os.path.join(os.environ.get('LOCALAPPDATA', ''), 'Programs', 'nodejs', 'node.exe')]
        node = next((c for c in cands if c and os.path.isfile(c)), '')
    if not node:
        problems.append('Node.js not found. Install Node.js 20.18.1 or newer, '
                        'or set "node_exe" in config.json.')
    else:
        try:
            ver = node_version(node)
            if ver is None or ver < MIN_NODE:
                problems.append(f'Node.js {ver} is too old; 20.18.1 or newer is required.')
        except Exception as e:
            problems.append(f'Could not run {node}: {e}')

    js = cfg.get('server_js') or ''
    if not os.path.isfile(js):
        roots = [os.path.join(os.environ.get('APPDATA', ''), 'npm', 'node_modules')]
        npm = shutil.which('npm') or (node and os.path.join(os.path.dirname(node), 'npm.cmd'))
        if npm and os.path.isfile(npm):
            try:
                out = subprocess.run([npm, 'root', '-g'], capture_output=True, text=True,
                                     timeout=30, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
                roots.insert(0, out.stdout.strip())
            except Exception:
                pass
        for r in roots:
            c = os.path.join(r, 'affine-mcp-server', 'dist', 'index.js')
            if r and os.path.isfile(c):
                js = c
                break
    if not js:
        problems.append('affine-mcp-server not found. In a terminal run: '
                        'npm i -g affine-mcp-server@3.12.0 (then affine-mcp login), '
                        'or set "server_js" in config.json. No restart needed: '
                        'the next "Sync to AFFiNE now" looks again.')

    if node != cfg.get('node_exe') or js != cfg.get('server_js'):
        cfg['node_exe'], cfg['server_js'] = node, js
        save_config(cfg)
    return problems


# -- state -----------------------------------------------------------------
# state = {"components": {"<fusionDocId>|<componentId>": {...}},
#          "documents":  {"<fusionDocId>": {"last_version": 7}}}
def load_state():
    with lock:
        s = _read_json(STATE_PATH, {})
        s.setdefault('components', {})
        s.setdefault('documents', {})
        s.setdefault('projects', {})
        return s


def save_state(state):
    with lock:
        _write_json(STATE_PATH, state)


def update_component(key, **fields):
    with lock:
        s = load_state()
        s['components'].setdefault(key, {}).update(fields)
        save_state(s)


# -- project list cache ------------------------------------------------------
def load_projects():
    with lock:
        return _read_json(PROJECTS_PATH, [])


def save_projects(projects):
    with lock:
        _write_json(PROJECTS_PATH, projects)


# -- queue -----------------------------------------------------------------
def load_queue():
    with lock:
        return _read_json(QUEUE_PATH, [])


def save_queue(q):
    with lock:
        _write_json(QUEUE_PATH, q)


def enqueue(job):
    with lock:
        q = load_queue()
        q.append(job)
        save_queue(q)


def retarget_jobs(fusion_doc_id, project):
    """Point this design's queued, not yet started updates at another project
    (e.g. after its old project folder was deleted or renamed). Jobs that
    already wrote something keep their project. Returns how many moved."""
    with lock:
        q, moved = load_queue(), 0
        for job in q:
            if job.get('fusion_doc_id') != fusion_doc_id or job.get('project_id') == project['id']:
                continue
            if any(c.get('done') or c.get('affine_doc_id') for c in job.get('components', [])):
                continue
            job['project_id'], job['project_name'] = project['id'], project.get('name', '')
            job['attempts'], job['last_error'] = 0, ''
            moved += 1
        if moved:
            save_queue(q)
        return moved


# -- timing (for the Sync now estimate) ---------------------------------------
# Seconds per: new part page, rev on an existing page, picture (Fusion busy),
# and the start of a sync (server start + project lookup). Defaults until real
# syncs have been measured; then a running average.
TIMING_DEFAULTS = {'new': 6.0, 'update': 4.0, 'shot': 3.5, 'start': 3.0}


def timing():
    with lock:
        t = dict(TIMING_DEFAULTS)
        t.update({k: v for k, v in load_state().get('timing', {}).items() if k in t})
        return t


def record_timing(kind, seconds):
    if kind not in TIMING_DEFAULTS or seconds <= 0:
        return
    with lock:
        s = load_state()
        t = s.setdefault('timing', {})
        old = t.get(kind)
        t[kind] = round(seconds if old is None else 0.7 * old + 0.3 * seconds, 2)
        save_state(s)


def log(msg):
    import datetime
    with lock:
        os.makedirs(DATA_DIR, exist_ok=True)
        with open(LOG_PATH, 'a', encoding='utf-8') as f:
            f.write(f'{datetime.datetime.now():%Y-%m-%d %H:%M:%S} {msg}\n')
