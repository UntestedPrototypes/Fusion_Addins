"""AFFiNE side of a sync. Pure Python, no Fusion API: runs on a worker thread
and can be tested outside Fusion (see test_sync.py).

A job is plain data captured on Fusion's UI thread:
{
  "id": "...", "date": "YYYY-MM-DD", "attempts": 0,
  "fusion_doc_id": "...", "fusion_doc_name": "...", "version": 7,
  "comment": "save comment",
  "components": [{
      "key": "<fusionDocId>|<componentId>", "component_name": "MECH-001 Motor bracket",
      "part_id": "MECH-001" | null, "name": "Motor bracket", "prefix": "MECH-",
      "assembly": "Drive unit", "image": "C:/.../shot.png" | null,
      "done": []            # finished steps, so a retry never repeats a write
  }]
}

Edits are block-level only: rows are added to databases, single table cells
and headings are updated, images and headings are inserted. The Comments
section and any text the user typed are never touched.
"""
import json
import os
import re
import subprocess
import time

from . import store
from .mcp_client import McpClient, McpError, _kill_tree

VIEW_LABELS = {'iso': 'Iso', 'iso_top_left': 'Iso (top left)',
               'iso_bottom_right': 'Iso (bottom right)', 'iso_bottom_left': 'Iso (bottom left)',
               'front': 'Front', 'back': 'Back', 'top': 'Top', 'bottom': 'Bottom',
               'left': 'Left', 'right': 'Right'}

PAGE_WIDTH_JS =os.path.join(os.path.dirname(os.path.abspath(__file__)), 'page_width.mjs')


def run_page_width(cfg, *args, timeout=60):
    """Run page_width.mjs (see there). Returns (ok, message or result dict)."""
    flags = subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
    proc = subprocess.Popen([cfg['node_exe'], PAGE_WIDTH_JS, cfg['server_js']] + list(args),
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, creationflags=flags)
    try:
        out, _ = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        return False, 'timed out'
    finally:
        _kill_tree(proc)
    lines = out.decode('utf-8', 'replace').strip().splitlines()
    try:
        res = json.loads(lines[-1])
    except (IndexError, ValueError):
        return False, 'no result'
    return bool(res.get('ok')), res if res.get('ok') else res.get('error')

HEAD_PART, HEAD_REVS, HEAD_IMAGES = 'Part', 'Revision history', 'Sketches and images'
HEAD_REGISTER = 'Parts'
COL_REV, COL_DATE, COL_WHAT = 'Rev', 'Date', 'What changed'
REG_ID, REG_NAME, REG_ASSEMBLY = 'Part ID', 'Name', 'Assembly'
REG_REV, REG_STATUS, REG_CHANGED = 'Current rev', 'Status', 'Last changed'
STATUSES = ['Concept', 'Designed', 'Printed or Ordered', 'In test', 'Approved', 'Obsolete']
PROJECT_PREFIX = 'Project:'
# Errors where the request never reached AFFiNE's document store: safe to retry.
TRANSIENT_ERRORS = ('socket connect timeout', 'Too many concurrent writings',
                    'ECONNRESET', 'ECONNREFUSED', 'EAI_AGAIN', 'socket hang up')


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def split_part_id(name, prefixes):
    """'MECH-001 Motor bracket' -> ('MECH-001', 'Motor bracket')."""
    pat = '|'.join(re.escape(p) for p in prefixes)
    m = re.match(rf'^\s*((?:{pat})\d+)\s*[-_:]?\s*(.*)$', name or '', re.I)
    if not m:
        return None, (name or '').strip()
    pid = m.group(1).upper()
    return pid, (m.group(2).strip() or pid)


_REV_RE = re.compile(r'([A-Z]{1,3})(?:\.(\d+))?$')


def _rev_key(rev):
    """'B.2' -> (1, 'B', 2); 'AA' -> (2, 'AA', 0); not a rev -> None."""
    m = _REV_RE.match((rev or '').strip().upper())
    return (len(m.group(1)), m.group(1), int(m.group(2) or 0)) if m else None


def _next_letters(cur):
    chars = list(cur)
    i = len(chars) - 1
    while i >= 0:
        if chars[i] != 'Z':
            chars[i] = chr(ord(chars[i]) + 1)
            return ''.join(chars)
        chars[i] = 'A'
        i -= 1
    return 'A' + ''.join(chars)


def bump_rev(cur, kind='revision'):
    """After `cur`: a version adds .1 (A -> A.1 -> A.2), a revision takes the
    next letter and drops the version (A.2 -> B, Z -> AA)."""
    k = _rev_key(cur)
    if k is None:
        return 'A'
    if kind == 'version':
        return f'{k[1]}.{k[2] + 1}'
    return _next_letters(k[1])


def next_rev(existing, kind='revision'):
    """Rev for a new row after the highest of `existing` (the page's revision
    history, including rows typed by hand). The first row is always A."""
    keys = [k for k in (_rev_key(r) for r in existing) if k]
    if not keys:
        return 'A'
    _, letters, minor = max(keys)
    return bump_rev(f'{letters}.{minor}' if minor else letters, kind)


def date_ms(iso_date):
    """Local noon of the date as epoch ms (noon avoids time-zone day shifts)."""
    t = time.strptime(iso_date + ' 12:00', '%Y-%m-%d %H:%M')
    return int(time.mktime(t) * 1000)


def _find(payload, *keys):
    """First value for any of `keys`, searching nested dicts."""
    if isinstance(payload, dict):
        for k in keys:
            if payload.get(k):
                return payload[k]
        for v in payload.values():
            r = _find(v, *keys)
            if r:
                return r
    elif isinstance(payload, list):
        for v in payload:
            r = _find(v, *keys)
            if r:
                return r
    return None


class Doc:
    """A read_doc snapshot with section lookups by heading."""

    def __init__(self, payload):
        self.raw = payload
        self.revision = payload.get('revision')
        self.blocks = {b['id']: b for b in payload.get('blocks', [])}
        notes = [b for b in payload.get('blocks', []) if b.get('flavour') == 'affine:note']
        self.order = []                 # top-level content blocks, in order
        for n in notes:
            self.order += [self.blocks[c] for c in n.get('childIds', []) if c in self.blocks]
        self.note_id = notes[0]['id'] if notes else None

    def section(self, title, level='h2'):
        """Blocks under a heading, up to the next heading of the same level."""
        out, inside = [], False
        for b in self.order:
            is_head = b.get('flavour') == 'affine:paragraph' and b.get('type') == level
            if is_head and (b.get('text') or '').strip().lower() == title.lower():
                inside = True
                out.append(b)
                continue
            if inside and is_head:
                break
            if inside:
                out.append(b)
        return out

    def first(self, section, flavour):
        return next((b for b in section if b.get('flavour') == flavour), None)


# ---------------------------------------------------------------------------
# syncer
# ---------------------------------------------------------------------------
class Syncer:
    def __init__(self, cfg, client, progress=None):
        self.cfg = cfg
        self.c = client
        self.ws = cfg['workspace_id']
        self.progress = progress or (lambda job: None)
        self.timings = []           # (tool, seconds) of each call, for the log
        self._titles = None         # part pages in the Parts folder (per session)
        self._reg_db = None         # database block id of the Parts Register
        self._tpl_tagged = None     # template pages already carry the part tag
        self.pending_width = []     # new pages to set to full width at the end

    def call(self, tool, **args):
        """Call a tool. Passing AFFiNE errors (no connection within 10 s, "too
        many concurrent writings") are retried after 1, 3 and 8 s: the server
        never received those requests, so a retry can't write twice. "Saved,
        but its workspace updatedDate could not be confirmed" means the change
        IS saved (only the page's last-changed date in the page list failed):
        it counts as done and returns {'_unconfirmed': True}."""
        args.setdefault('workspaceId', self.ws)
        for attempt, wait in enumerate((1, 3, 8, None)):
            t = time.monotonic()
            try:
                return self.c.call(tool, args)
            except McpError as e:
                if e.code == 'workspace_page_updated_date_failed' or \
                        'updatedDate could not be confirmed' in str(e):
                    store.log(f'{tool}: saved; AFFiNE could not confirm the page date (harmless)')
                    return {'_unconfirmed': True}
                if wait is None or not any(m in str(e) for m in TRANSIENT_ERRORS):
                    raise
                store.log(f'{tool}: {str(e)[:100]}; retry in {wait} s')
                time.sleep(wait)
            finally:
                self.timings.append((tool, time.monotonic() - t))

    def timing_summary(self):
        """'14 calls 52.1 s: add_database_row 2x 9.0 s, ...' and reset."""
        per = {}
        for tool, dt in self.timings:
            n, total = per.get(tool, (0, 0.0))
            per[tool] = (n + 1, total + dt)
        total = sum(dt for _, dt in self.timings)
        parts = [f'{tool} {n}x {sec:.1f} s' for tool, (n, sec) in
                 sorted(per.items(), key=lambda kv: -kv[1][1])]
        self.timings = []
        return f'{sum(n for n, _ in per.values())} calls {total:.1f} s: ' + ', '.join(parts)

    def read(self, doc_id):
        return Doc(self.call('read_doc', docId=doc_id))

    def db_rows(self, doc_id, db_id):
        """[(rowBlockId, title, {column name: value}, linkedDocId)] for a database block."""
        p = self.call('read_database_cells', docId=doc_id, databaseBlockId=db_id)
        rows = []
        for r in p.get('rows', []) if isinstance(p, dict) else []:
            rid = r.get('rowBlockId') or r.get('blockId') or r.get('id')
            cells = {}
            raw = r.get('cells') or {}
            if isinstance(raw, dict):
                for k, v in raw.items():
                    name = v.get('columnName') or v.get('name') or k if isinstance(v, dict) else k
                    cells[name] = v.get('value') if isinstance(v, dict) else v
            elif isinstance(raw, list):
                for v in raw:
                    cells[v.get('columnName') or v.get('name') or v.get('columnId')] = v.get('value')
            title = r.get('title')
            if isinstance(title, dict):
                title = title.get('value') or title.get('text')
            rows.append((rid, (title or '').strip(), cells, r.get('linkedDocId')))
        return rows

    # -- projects ----------------------------------------------------------
    def _nodes(self):
        return self.call('list_organize_nodes').get('nodes', [])

    def list_projects(self):
        """Folders named "Project: <name>" (any level), sorted by name."""
        out = []
        for n in self._nodes():
            label = (n.get('data') or '').strip()
            if n.get('type') == 'folder' and label.lower().startswith(PROJECT_PREFIX.lower()):
                out.append({'id': n['id'], 'name': label[len(PROJECT_PREFIX):].strip() or label})
        return sorted(out, key=lambda p: p['name'].lower())

    def use_project(self, project_id):
        """Find (or create) the project's Parts folder and Parts Register and
        make them the target of this job."""
        cached = store.load_state().get('projects', {}).get(project_id, {})
        nodes = self._nodes()
        folder = next((n for n in nodes if n.get('id') == project_id
                       and n.get('type') == 'folder'), None)
        if folder is None:
            raise McpError(f'AFFiNE project folder {project_id} no longer exists. '
                           'Choose another project in "Track components for AFFiNE".')
        label = (folder.get('data') or '').strip()
        if not label.lower().startswith(PROJECT_PREFIX.lower()):
            # e.g. turned into "Template: Project": never write into it.
            raise McpError(f'The AFFiNE folder of this project is now named "{label}", '
                           f'so it is no longer a project. Choose another project in '
                           '"Track components for AFFiNE".', retryable=False)
        children = [n for n in nodes if n.get('parentId') == project_id]

        parts = cached.get('parts_folder_id')
        if not any(n.get('id') == parts for n in nodes):
            parts = next((n['id'] for n in children if n.get('type') == 'folder'
                          and (n.get('data') or '').strip().lower() == 'parts'), None)
        if not parts:
            parts = _find(self.call('create_folder', name='Parts', parentId=project_id), 'id')
            store.log(f'created Parts folder in project {project_id}')

        reg = cached.get('register_doc_id')
        in_project = {n.get('data') for n in nodes if n.get('type') == 'doc'
                      and n.get('parentId') in (project_id, parts)}
        if reg not in in_project:
            hits = self.call('search_docs', query='Parts Register', limit=200)
            reg = next((d.get('id') or d.get('docId') for d in hits.get('results', [])
                        if (d.get('id') or d.get('docId')) in in_project), None)
        if not reg:
            reg = self._create_register(project_id)

        with store.lock:
            s = store.load_state()
            s.setdefault('projects', {})[project_id] = {
                'parts_folder_id': parts, 'register_doc_id': reg}
            store.save_state(s)
        if (getattr(self, 'parts_folder_id', None), getattr(self, 'register_doc_id', None)) != (parts, reg):
            self._titles, self._reg_db = None, None
        self.parts_folder_id, self.register_doc_id = parts, reg

    def _create_register(self, project_id):
        """A Parts Register page with the same database as the original one."""
        p = self.call('create_doc', title='Parts Register', folderId=project_id)
        doc_id = _find(p, 'docId', 'id')
        self.set_page_width(doc_id)
        h = self.call('append_block', docId=doc_id, type='heading', level=2, text=HEAD_REGISTER)
        db = self.call('append_block', docId=doc_id, type='database', text=HEAD_REGISTER,
                       placement={'afterBlockId': _find(h, 'blockId')})
        db_id = _find(db, 'blockId')
        for name, typ, extra in (
                (REG_ID, 'title', {}), (REG_NAME, 'rich-text', {}),
                (REG_ASSEMBLY, 'rich-text', {}), (REG_REV, 'rich-text', {}),
                (REG_STATUS, 'select', {'options': STATUSES}),
                (REG_CHANGED, 'date', {})):
            self.call('add_database_column', docId=doc_id, databaseBlockId=db_id,
                      name=name, type=typ, **extra)
        store.log(f'created Parts Register {doc_id} in project {project_id}')
        return doc_id

    def flush_page_width(self):
        """Set every page created in this session to the configured width in
        one helper run (about 0.6 s in all instead of about 2 s per page)."""
        ids, self.pending_width = self.pending_width, []
        width = self.cfg.get('page_width') or 'fullWidth'
        if not ids or width not in ('fullWidth', 'standard'):
            return
        t = time.monotonic()
        ok, msg = run_page_width(self.cfg, 'set', width, *ids, timeout=60 + 5 * len(ids))
        self.timings.append(('page_width (node helper)', time.monotonic() - t))
        if not ok:
            store.log(f'page width not set for {", ".join(ids)}: {msg}')

    def set_page_width(self, doc_id):
        """Give a page AffineSync just created the configured width ("Full
        width" by default). The MCP server has no tool for this, so a small Node
        helper writes it with the server's own code. A failure only leaves the
        page at standard width; the sync carries on."""
        width = self.cfg.get('page_width') or 'fullWidth'
        if width not in ('fullWidth', 'standard'):
            return
        t = time.monotonic()
        ok, msg = run_page_width(self.cfg, 'set', width, doc_id)
        self.timings.append(('page_width (node helper)', time.monotonic() - t))
        if not ok:
            store.log(f'page width not set for {doc_id}: {msg}')

    # -- part pages --------------------------------------------------------
    def _part_titles(self):
        """(doc id, title) of the part pages in this project's Parts folder.
        Read once per sync session; pages created meanwhile are added."""
        if self._titles is None:
            self._titles = self._read_part_titles()
        return self._titles

    def _read_part_titles(self):
        in_folder = {n.get('data') for n in self._nodes() if n.get('type') == 'doc'
                     and n.get('parentId') == self.parts_folder_id}
        p = self.call('list_docs_by_tag', tag=self.cfg['part_tag'])
        # Skip the part template and any copy of it ("Template: ...") that was
        # duplicated into a project by hand.
        return [(d['id'], d.get('title') or '') for d in p.get('docs', [])
                if not d.get('inTrash') and d['id'] in in_folder
                and d['id'] != self.cfg['template_doc_id']
                and not (d.get('title') or '').lower().startswith('template:')]

    def _register_db(self):
        """Database block id of the Parts Register (read once per session)."""
        if self._reg_db is None:
            reg = self.read(self.register_doc_id)
            db = reg.first(reg.section(HEAD_REGISTER), 'affine:database')
            if not db:
                raise McpError('No database under "Parts" in the Parts Register')
            self._reg_db = db['id']
        return self._reg_db

    def _next_free_id(self, prefix):
        used = [t for _, t in self._part_titles()]
        used += [r[1] for r in self.db_rows(self.register_doc_id, self._register_db())]
        nums = [int(m.group(1)) for t in used
                for m in [re.match(re.escape(prefix) + r'(\d+)', t, re.I)] if m]
        return f'{prefix}{(max(nums) if nums else 0) + 1:03d}'

    def _doc_exists(self, doc_id):
        return doc_id in {d for d, _ in self._part_titles()}

    def find_page(self, comp, state):
        """Return (doc_id, part_id) of an existing page, or (None, part_id)."""
        known = state['components'].get(comp['key'], {})
        if known.get('affine_doc_id') and self._doc_exists(known['affine_doc_id']):
            return known['affine_doc_id'], known.get('part_id') or comp['part_id']
        pid, name = comp['part_id'] or known.get('part_id'), comp['name']
        for doc_id, title in self._part_titles():
            tid, tname = split_part_id(title, self.cfg['id_prefixes'])
            if pid and tid == pid:
                return doc_id, pid
            if not pid and tname.lower() == name.lower():
                return doc_id, tid
        return None, pid

    def _template_tagged(self, template_id):
        if self._tpl_tagged is None:
            tags = self.call('read_doc', docId=template_id).get('tags') or []
            self._tpl_tagged = self.cfg['part_tag'] in tags
        return self._tpl_tagged

    def create_page(self, comp, job, part_id):
        title = f'{part_id} {comp["name"]}'
        addin_tpl = self.cfg.get('addin_template_doc_id') or ''
        template = addin_tpl or self.cfg['template_doc_id']
        args = {'templateDocId': template, 'title': title, 'preserveTags': True}
        if addin_tpl:
            # The add-in's own template has {{placeholders}}: the copy is complete
            # at once (Part table, first picture heading, no template notes).
            args['variables'] = {'part_id': part_id, 'name': comp['name'],
                                 'assembly': comp.get('assembly') or '',
                                 'status': self.cfg['new_part_status'],
                                 'rev': 'A', 'date': job['date']}
        p = self.call('instantiate_template_native', **args)
        doc_id = _find(p, 'docId')
        if not doc_id:
            raise McpError(f'instantiate_template_native returned no docId: {p}')
        # Remember the id at once: a retry must not create a second page.
        comp['affine_doc_id'], comp['new_page'] = doc_id, True
        comp['prefilled'] = bool(addin_tpl)
        store.update_component(comp['key'], affine_doc_id=doc_id, part_id=part_id)
        self.progress(job)
        self.call('add_organize_link', folderId=self.parts_folder_id,
                  type='doc', targetId=doc_id)
        if self._titles is not None:
            self._titles.append((doc_id, title))
        if not self._template_tagged(template):
            self.call('add_tag_to_doc', docId=doc_id, tag=self.cfg['part_tag'])
        self.pending_width.append(doc_id)
        if addin_tpl:
            return doc_id

        doc = self.read(doc_id)
        # Drop the template's "don't fill in" note; it's our own fresh copy.
        for b in doc.order:
            if (b.get('text') or '').startswith('TEMPLATE:'):
                self.call('delete_block', docId=doc_id, blockId=b['id'])
        table = doc.first(doc.section(HEAD_PART), 'affine:table')
        if table:
            values = {'Part ID': part_id, 'Name': comp['name'], 'Assembly': comp['assembly'],
                      'Status': self.cfg['new_part_status']}
            for r, row in enumerate(table.get('tableData') or []):
                if row and row[0].strip() in values and values[row[0].strip()]:
                    self.call('update_table_cell', docId=doc_id, blockId=table['id'],
                              row=r, column=1, text=values[row[0].strip()])
        return doc_id

    # -- one component -----------------------------------------------------
    def sync_component(self, job, comp):
        done = comp.setdefault('done', [])

        def mark(step):
            done.append(step)
            self.progress(job)          # persist progress after every write

        state = store.load_state()
        if 'page' not in done:
            doc_id, part_id = comp.get('affine_doc_id'), comp.get('part_id')
            if not doc_id:
                doc_id, part_id = self.find_page(comp, state)
                if not part_id:
                    part_id = self._next_free_id(comp.get('prefix') or self.cfg['default_prefix'])
                comp['part_id'] = part_id
                if not doc_id:
                    doc_id = self.create_page(comp, job, part_id)
            comp['affine_doc_id'] = doc_id
            store.update_component(comp['key'], affine_doc_id=doc_id, part_id=part_id)
            mark('page')
        doc_id = comp['affine_doc_id']
        # One read of the page serves every step below: block ids of the
        # databases, tables and headings don't change when rows are added.
        doc = self.read(doc_id)

        if 'rev_row' not in done:
            db = doc.first(doc.section(HEAD_REVS), 'affine:database')
            if not db:
                raise McpError(f'No "{HEAD_REVS}" database on page {doc_id}')
            rows = self.db_rows(doc_id, db['id'])
            comp['rev'] = next_rev([r[1] for r in rows], comp.get('kind') or 'revision')
            p = self.call('add_database_row', docId=doc_id, databaseBlockId=db['id'], cells={
                COL_REV: comp['rev'], COL_DATE: date_ms(job['date']),
                COL_WHAT: job.get('comment') or f'Fusion version {job.get("version")}'})
            row_id = _find(p, 'rowBlockId', 'blockId', 'rowId')
            if not row_id and p.get('_unconfirmed'):
                row_id = next((r[0] for r in self.db_rows(doc_id, db['id'])
                               if r[1] == comp['rev']), None)
            if row_id:     # add_database_row appends; newest goes on top
                self.call('move_block', docId=doc_id, blockId=row_id,
                          placement={'parentId': db['id'], 'index': 0})
            mark('rev_row')
        rev = comp['rev']

        if 'images' not in done:
            self._add_images(job, comp, doc_id, rev, doc)
            mark('images')

        if 'part_table' not in done and comp.get('prefilled'):
            mark('part_table')         # the add-in template filled it (rev A)
        if 'part_table' not in done:
            table = doc.first(doc.section(HEAD_PART), 'affine:table')
            for r, row in enumerate((table or {}).get('tableData') or []):
                if row and row[0].strip().lower() == 'current rev':
                    self.call('update_table_cell', docId=doc_id, blockId=table['id'],
                              row=r, column=1, text=rev)
                    break
            mark('part_table')

        if 'register' not in done:
            self._update_register(job, comp, doc_id, rev)
            mark('register')

        store.update_component(comp['key'], last_rev=rev, last_synced=job['date'],
                               affine_doc_id=doc_id, part_id=comp['part_id'])

    def _add_images(self, job, comp, doc_id, rev, doc):
        heading_text = f'Rev {rev} ({job["date"]})'
        sec = doc.section(HEAD_IMAGES)
        if not sec:
            raise McpError(f'No "{HEAD_IMAGES}" heading on page {doc_id}')
        heading_id = comp.get('heading_id')
        if not heading_id and comp.get('prefilled'):
            heading_id = next((b['id'] for b in sec if b.get('type') == 'h3'
                               and (b.get('text') or '').strip() == heading_text), None)
        if not heading_id:
            placeholder = next((b for b in sec if b.get('type') == 'h3'
                                and 'YYYY-MM-DD' in (b.get('text') or '')), None)
            if comp.get('new_page') and placeholder:
                self.call('update_block', docId=doc_id, blockId=placeholder['id'], text=heading_text)
                heading_id = placeholder['id']
                for b in sec:   # template's "Paste images here." hint on our fresh page
                    if (b.get('text') or '').strip() == 'Paste images here.':
                        self.call('delete_block', docId=doc_id, blockId=b['id'])
            else:
                # Below the h2 and its italic hint paragraph, above older revs.
                anchor = sec[0]
                if len(sec) > 1 and sec[1].get('type') == 'text' and \
                        all((d.get('attributes') or {}).get('italic') for d in sec[1].get('deltas') or [{}]):
                    anchor = sec[1]
                p = self.call('append_block', docId=doc_id, type='heading', level=3,
                              text=heading_text, placement={'afterBlockId': anchor['id']})
                heading_id = _find(p, 'blockId')
                if not heading_id:      # saved, id not returned: find it
                    heading_id = next((b['id'] for b in self.read(doc_id).section(HEAD_IMAGES)
                                       if (b.get('text') or '').strip() == heading_text), None)
            comp['heading_id'] = heading_id
            self.progress(job)

        img = comp.get('image')
        if img and os.path.isfile(img) and not comp.get('image_block_id'):
            # AFFiNE uses the filename as the blob key: keep it unique so a
            # later upload can never replace an existing image.
            up = self.call('upload_blob', filePath=os.path.abspath(img),
                           filename=f'{comp.get("part_id")}-rev{rev}-{job["id"]}.png',
                           contentType='image/png')
            key = _find(up, 'key', 'blobKey', 'sourceId')
            extra = {}
            views = comp.get('views') or []
            if len(views) > 1:     # several views side by side: name them left to right
                extra['caption'] = ' | '.join(VIEW_LABELS.get(v, v) for v in views)
            p = self.call('append_block', docId=doc_id, type='image', sourceId=key,
                          size=os.path.getsize(img), placement={'afterBlockId': heading_id},
                          **extra)
            comp['image_block_id'] = _find(p, 'blockId') or 'done'
            self.progress(job)

    def _update_register(self, job, comp, doc_id, rev):
        reg_id = self.register_doc_id
        db = {'id': self._register_db()}
        changed = date_ms(job['date'])
        for row_id, title, cells, linked in self.db_rows(reg_id, db['id']):
            if title.upper() == comp['part_id'] or linked == doc_id:
                self.call('update_database_row', docId=reg_id, databaseBlockId=db['id'],
                          rowBlockId=row_id, cells={REG_REV: rev, REG_CHANGED: changed})
                return
        # Part ID stays plain text (rows are found by it); the Name cell links
        # to the part page (AFFiNE shows the page title there, clickable).
        page_link = [{'insert': ' ', 'attributes': {
            'reference': {'type': 'LinkedPage', 'pageId': doc_id}}}]
        cells = {REG_ID: comp['part_id'], REG_NAME: page_link, REG_ASSEMBLY: comp['assembly'],
                 REG_REV: rev, REG_STATUS: self.cfg['new_part_status'], REG_CHANGED: changed}
        self.call('add_database_row', docId=reg_id, databaseBlockId=db['id'], cells=cells)

    def run_job(self, job):
        if not job.get('project_id'):
            raise McpError('No AFFiNE project chosen for this design (use Track components)')
        t = time.monotonic()
        self.use_project(job['project_id'])
        store.record_timing('start', time.monotonic() - t)
        store.log(f'timing project lookup: {self.timing_summary()}')
        errors, in_a_row = [], 0
        for comp in job['components']:
            if 'register' in comp.get('done', []):
                continue
            if in_a_row >= 3:           # AFFiNE is down: don't wait on every part
                errors.append(f'{comp.get("part_id") or comp.get("name")}: not tried')
                continue
            fresh = not comp.get('done')
            t = time.monotonic()
            try:
                self.sync_component(job, comp)
                in_a_row = 0
            except Exception as e:
                # One part failing doesn't stop the others; it stays queued
                # with its finished steps and is retried.
                errors.append(f'{comp.get("part_id") or comp.get("name")}: {e}')
                comp['last_error'] = str(e)
                self.progress(job)
                in_a_row += 1
                continue
            finally:
                store.log(f'timing {comp.get("part_id") or comp.get("name")}: '
                          f'{time.monotonic() - t:.1f} s, {self.timing_summary()}')
            if fresh:       # only whole runs teach the Sync now estimate
                store.record_timing('new' if comp.get('new_page') else 'update',
                                    time.monotonic() - t)
        if errors:
            raise McpError(f'{len(errors)} of {len(job["components"])} part(s) not synced yet. '
                           + '; '.join(errors[:3]))


def fetch_projects(cfg):
    """Read the "Project: ..." folders from AFFiNE and cache them locally.
    Returns (projects, error message or '')."""
    from .login import is_logged_in
    problems = store.resolve_server_paths(cfg)
    if problems:
        return store.load_projects(), ' '.join(problems)
    if not is_logged_in():
        return store.load_projects(), 'Not logged in to AFFiNE (use Log in to AFFiNE).'
    try:
        with McpClient(cfg['node_exe'], cfg['server_js'],
                       call_timeout=cfg['call_timeout_s']) as client:
            projects = Syncer(cfg, client).list_projects()
    except Exception as e:
        return store.load_projects(), f'Could not read projects from AFFiNE: {e}'
    store.save_projects(projects)
    return projects, ''


def run_queue(cfg, notify=None):
    """Deliver all queued jobs in one affine-mcp session. Returns (ok, failed,
    message). Jobs that fail stay queued (with their progress) for next time."""
    notify = notify or (lambda msg: None)
    # Jobs waiting for the Confirm changes dialog (version or revision) wait.
    jobs = [j for j in store.load_queue() if not j.get('awaiting_confirmation')]
    if not jobs:
        return 0, 0, 'Nothing to sync.'

    def persist(job):
        with store.lock:
            q = store.load_queue()
            for i, j in enumerate(q):
                if j['id'] == job['id']:
                    q[i] = job
            store.save_queue(q)

    # Paths may have been missing at startup (e.g. server installed later):
    # look again instead of requiring an add-in restart.
    if not (os.path.isfile(cfg.get('node_exe') or '') and os.path.isfile(cfg.get('server_js') or '')):
        problems = store.resolve_server_paths(cfg)
        if problems:
            return 0, len(jobs), f'{len(jobs)} update(s) queued: ' + ' '.join(problems)

    from .login import is_logged_in
    if not is_logged_in():
        return 0, len(jobs), (f'{len(jobs)} update(s) queued: not logged in to AFFiNE. '
                              'Use UTILITIES > ADD-INS > Log in to AFFiNE.')

    env = {'AFFINE_BLOB_UPLOAD_FILE_ROOTS': store.SHOTS_DIR}
    os.makedirs(store.SHOTS_DIR, exist_ok=True)
    ok = failed = 0
    last_err = ''
    deadline = time.monotonic() + cfg['sync_timeout_s']
    try:
        with McpClient(cfg['node_exe'], cfg['server_js'], env_extra=env,
                       call_timeout=cfg['call_timeout_s'], log=store.log) as client:
            s = Syncer(cfg, client, progress=persist)
            todo, failed_jobs = list(jobs), []
            for attempt in range(2):        # failed parts get one more try
                if attempt:
                    if not failed_jobs or time.monotonic() > deadline - 30:
                        break
                    store.log(f'retrying {len(failed_jobs)} job(s) in 5 s')
                    time.sleep(5)
                    todo, failed_jobs = failed_jobs, []
                for job in todo:
                    if time.monotonic() > deadline:
                        failed_jobs.append(job)
                        continue
                    try:
                        s.run_job(job)
                    except Exception as e:
                        last_err = str(e)
                        job['attempts'] = job.get('attempts', 0) + 1
                        job['last_error'] = last_err
                        persist(job)
                        store.log(f'job {job["id"]} failed: {e}')
                        failed_jobs.append(job)
                        continue
                    ok += 1
                    _finish(job)
            failed = len(failed_jobs)
            s.flush_page_width()
    except Exception as e:      # server would not start / AFFiNE unreachable
        last_err = str(e)
        failed = len(jobs) - ok
        store.log(f'sync session failed: {e}')
    if failed:
        return ok, failed, (f'{failed} update(s) still queued; click "Sync to AFFiNE now" '
                            f'to retry. ({last_err[:160]})')
    return ok, 0, f'Synced {ok} update(s) to AFFiNE.'


def _finish(job):
    """A job that synced completely leaves the queue; its pictures are deleted."""
    with store.lock:
        store.save_queue([j for j in store.load_queue() if j['id'] != job['id']])
    for comp in job['components']:
        if comp.get('image'):
            try:
                os.remove(comp['image'])
            except OSError:
                pass
    store.log(f'job {job["id"]} synced: ' + ', '.join(
        f'{c.get("part_id")} rev {c.get("rev")}' for c in job['components']))
