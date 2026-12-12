"""Exercise the AFFiNE side of AffineSync without Fusion.

  python test_sync.py check            start affine-mcp, list tools, read the
                                       template and register (read-only)
  python test_sync.py run "MECH-999 AffineSync test" "Test save comment" [project name]
                                       queue a fake save for that component
                                       (with a small generated image) and sync it
                                       into that "Project: ..." folder (default:
                                       the first project found)
      --image PATH                     use this picture (e.g. a four-view PNG
                                       made in Fusion) instead of a generated
                                       square; it is captioned with the
                                       configured image_views

`run` writes to AFFiNE: it creates the part page if it doesn't exist, adds a
revision row, a heading with an image, and a Parts Register row. It uses its
own state under data/test/ so it never touches the add-in's real mapping.
"""
import datetime, json, os, shutil, struct, sys, uuid, zlib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from affine_sync import store, syncer                   # noqa: E402
from affine_sync.mcp_client import McpClient            # noqa: E402

# Keep test state separate from the add-in's.
store.STATE_PATH = os.path.join(store.DATA_DIR, 'test', 'state.json')
store.QUEUE_PATH = os.path.join(store.DATA_DIR, 'test', 'queue.json')


def _png(path, n=64):
    rows = b''.join(b'\x00' + bytes((10, 123, 214, 255)) * n for _ in range(n))
    def chunk(t, d):
        return struct.pack('>I', len(d)) + t + d + struct.pack('>I', zlib.crc32(t + d) & 0xffffffff)
    with open(path, 'wb') as f:
        f.write(b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', n, n, 8, 6, 0, 0, 0))
                + chunk(b'IDAT', zlib.compress(rows)) + chunk(b'IEND', b''))


def main():
    image_arg = None
    if '--image' in sys.argv:
        i = sys.argv.index('--image')
        image_arg = sys.argv[i + 1]
        del sys.argv[i:i + 2]
    cfg = store.load_config()
    problems = store.resolve_server_paths(cfg)
    if problems:
        sys.exit('\n'.join(problems))
    if sys.argv[1:2] == ['check']:
        with McpClient(cfg['node_exe'], cfg['server_js']) as c:
            s = syncer.Syncer(cfg, c)
            print('current_user:', json.dumps(c.call('current_user', {}))[:200])
            d = s.read(cfg['template_doc_id'])
            print('template ->', [(b['flavour'].split(':')[1], b.get('text')) for b in d.order])
            print('projects:', s.list_projects())
        return
    if sys.argv[1:2] == ['run'] and len(sys.argv) >= 3:
        comp_name = sys.argv[2]
        comment = sys.argv[3] if len(sys.argv) > 3 else 'AffineSync test save'
        projects, err = syncer.fetch_projects(cfg)
        wanted = sys.argv[4].lower() if len(sys.argv) > 4 else None
        project = next((p for p in projects if wanted in (None, p['name'].lower())), None)
        if project is None:
            sys.exit(err or f'No matching "Project: ..." folder. Found: {projects}')
        part_id, name = syncer.split_part_id(comp_name, cfg['id_prefixes'])
        os.makedirs(store.SHOTS_DIR, exist_ok=True)
        img = os.path.join(store.SHOTS_DIR, f'test-{uuid.uuid4().hex[:6]}.png')
        views = []
        if image_arg:
            shutil.copyfile(image_arg, img)
            views = [v for v in cfg['image_views']]
        else:
            _png(img)
        store.enqueue({
            'id': uuid.uuid4().hex[:12], 'date': datetime.date.today().isoformat(), 'attempts': 0,
            'fusion_doc_id': 'test-doc', 'fusion_doc_name': 'AffineSync test', 'version': 1,
            'comment': comment,
            'project_id': project['id'], 'project_name': project['name'],
            'components': [{'key': 'test-doc|' + comp_name, 'component_name': comp_name,
                            'part_id': part_id, 'name': name, 'prefix': cfg['default_prefix'],
                            'assembly': 'Test assembly', 'image': img, 'views': views,
                            'done': []}]})
        print(syncer.run_queue(cfg))
        print('state:', json.dumps(store.load_state(), indent=1))
        print('queue left:', len(store.load_queue()))
        return
    print(__doc__)


if __name__ == '__main__':
    main()
