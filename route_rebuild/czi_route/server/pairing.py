"""Private discovery cards for the SSH wizard, separate from project artifacts.

Cards contain a reference to access.token, not a duplicate credential. The fixed
reader returns it only over already authenticated SSH. No network listener or
arbitrary-shell API is added, and the reader does not open SQLite.
"""
from pathlib import Path

from ..core import atomic_json


def publish(workspace, identity, api_port, *, directory=None):
    from ..server_setup import private_directory
    folder = private_directory(directory or Path.home() / '.config/compass-czi63x/server-connections')
    path = folder / (identity['workspace_id'] + '.json')
    atomic_json(path, dict(schema='compass.ssh-pairing-location/1', workspace=str(Path(workspace).resolve()), api_port=api_port))
    return path


# No arguments are interpolated into shell code. The optional workspace is
# JSON from stdin. Only three small fixed files are read; no recursive scans.
DISCOVER_SCRIPT = r'''
import json,os,stat,sys
from pathlib import Path
request=json.load(sys.stdin)
def read(path):
    if path.is_symlink() or not path.is_file():raise ValueError('not regular')
    info=path.stat()
    if info.st_uid!=os.getuid() or info.st_size>16384:raise ValueError('owner/size')
    if info.st_mode & 0o077:raise ValueError('private file required')
    return path.read_text()
locations=[]
if request.get('workspace'):
    locations=[dict(workspace=request['workspace'],api_port=request['api_port'])]
else:
    root=Path.home()/'.config/compass-czi63x/server-connections'
    if root.is_dir() and not root.is_symlink():
        for path in sorted(root.glob('*.json'))[:16]:
            try:locations.append(json.loads(read(path)))
            except (ValueError,OSError):pass
result=[]
for item in locations:
    try:
        folder=Path(item['workspace'])
        if not folder.is_absolute() or folder.is_symlink():continue
        identity=json.loads(read(folder/'identity.json'))
        token=read(folder/'access.token').strip()
        result.append(dict(schema='compass.ssh-pairing/1',workspace=str(folder),api_port=item['api_port'],token=token,**identity))
    except (KeyError,ValueError,OSError):pass
print(json.dumps(result))
'''
