"""Check each restored eight-week W volume against its original project manifest."""
from study_inputs import study_value
import sys
import time
from pathlib import Path
from czi_route.core import atomic_json, file_hash
from intake import read

def main(run):
    manifest = Path(study_value('verify_eight_W.l9c20'))
    items = read(manifest)['scenes']
    assert len(items) == len({r['scene_id'] for r in items}) == study_value('verify_eight_W.l11c64')
    limit = read(run / 'receipts/lease.json')['unix_deadline'] - 120
    verified = {}
    while len(verified) < len(items):
        if time.time() >= limit:
            raise TimeoutError('Article lease expired')
        for row in items:
            key = row['scene_id']
            path = run / 'eight-week-W' / key / 'exports' / Path(row['W_context_file']).name
            if key in verified or not path.is_file() or path.stat().st_size != row['W_context_bytes']:
                continue
            if file_hash(path) != row['W_context_sha256']:
                raise ValueError(f'Archive W checksum mismatch for {key}')
            verified[key] = dict(sha256=row['W_context_sha256'], size=path.stat().st_size)
        atomic_json(run/'receipts/eight-week-W-progress.json', dict(expected=study_value('verify_eight_W.l25c77'),verified=len(verified)))
        if len(verified) < len(items):
            time.sleep(20)
    atomic_json(run/'receipts/eight-week-W.json',dict(state='VERIFIED_170_W', scenes=170,
                manifest_sha256=file_hash(manifest),bytes=sum(v['size'] for v in verified.values()), files=verified))

if __name__ == '__main__':
    main(Path(sys.argv[1]))
