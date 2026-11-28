"""Bounded, offline, content-addressed storage for verified article contributions."""
from contextlib import contextmanager
import gzip
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import tempfile
from zipfile import ZipFile

from .analysis_contracts import require, sealed, verify_sealed
from .article_inventory import _identifier, _pairs
from .core import atomic_json, canonical, file_hash, identity
from .experiment_portable import safe
from .xy_volume_acceptance import sync
from .ui_text import ui

JSON_LIMIT = 64 * 1024**2
RESERVE = 32 * 1024**2


def check(value, detail):
    require(value, 'ARTICLE_INTAKE', ui('Ошибка привязки результата · {0}',str(detail)))


def member(folder, name):
    safe(name)
    root = Path(folder)
    path = root
    check(not root.is_symlink(), root.name)
    for part in Path(name).parts:
        path = path / part
        check(not path.is_symlink(), name)
    return path


def loads(data):
    def invalid(value):
        raise ValueError(value)
    return json.loads(data, object_pairs_hook=_pairs, parse_constant=invalid)


def document(path, *, compressed=False, limit=JSON_LIMIT):
    with (gzip.open(path, 'rb') if compressed else Path(path).open('rb')) as stream:
        data = stream.read(limit + 1)
    check(len(data) <= limit, 'JSON size')
    return loads(data)


def disk_plan(accepted, worker_bytes, incoming, reserve=RESERVE):
    values = [accepted, *worker_bytes, incoming, reserve]
    check(all(type(n) is int and n >= 0 for n in values), 'disk budget')
    return dict(accepted=accepted, workers=sum(worker_bytes), incoming=incoming,
                reserve=reserve, peak=sum(values))


@contextmanager
def archive(path):
    with ZipFile(path) as z:
        names = set()
        for i in z.infolist():
            key = safe(i.filename.rstrip('/'))
            check(key not in names and not stat.S_ISLNK(i.external_attr >> 16)
                  and not i.flag_bits & 1, i.filename)
            names.add(key)
        yield z


class Store:
    """Only verified complete objects are published. A retry verifies and reuses them."""
    def __init__(self, root, boundary=lambda: None):
        self.root = Path(root)
        self.objects = member(root, 'objects')
        self.objects.mkdir(exist_ok=True)
        self.boundary = boundary
        self.files = {}
        self.names = set()
        self.verified = {}
        self.peak = 0
        self.accepted = 0
        self.validators = {}

    def path(self, name):
        return member(self.root, self.files[name]['file'])

    def put(self, name, stream, size, sha):
        key = safe(name)
        check(key not in self.names and _identifier(sha) and type(size) is int and size >= 0, name)
        self.names.add(key)
        self.boundary()
        destination = member(self.objects, sha)
        if sha not in self.verified and destination.exists():
            check(destination.is_file() and file_hash(destination) == sha, name)
            self.verified[sha] = destination.stat().st_size
        if sha not in self.verified:
            budget = disk_plan(self.accepted, [size], 0)
            self.peak = max(self.peak, budget['peak'])
            require(shutil.disk_usage(self.objects).free >= size + RESERVE, 'ARTICLE_DISK',
                    'Недостаточно места для проверяемого файла.', bytes=size, reserve=RESERVE)
        # Always verify incoming bytes, including when an older copy is already accepted.
        digest = hashlib.sha256()
        total = 0
        tmp = None
        try:
            if sha not in self.verified:
                tmp = tempfile.NamedTemporaryFile(dir=self.objects, prefix='.article-', delete=False)
            while chunk := stream.read(1024**2):
                self.boundary()
                total += len(chunk)
                check(total <= size, name)
                digest.update(chunk)
                if tmp is not None:
                    tmp.write(chunk)
            check(total == size and digest.hexdigest() == sha, name)
            if tmp is not None:
                tmp.flush()
                os.fsync(tmp.fileno())
                tmp.close()
                # link is atomic, never replaces an existing object.
                try:
                    os.link(tmp.name, destination)
                except FileExistsError:
                    check(file_hash(destination) == sha, name)
                sync(self.objects)
                self.verified[sha] = size
                self.accepted += size
            check(self.verified.get(sha) == size, name)
        finally:
            if tmp is not None:
                tmp.close()
                Path(tmp.name).unlink(missing_ok=True)
        ref = dict(file='objects/' + sha, bytes=size, sha256=sha)
        self.files[name] = ref
        return ref

    def validated(self, verifier, inputs, action):
        """Resume completed semantic checks only with identical bytes, inputs and verifier."""
        source = Path(__file__).with_name(verifier+'.py')
        if verifier not in self.validators:
            self.validators[verifier] = file_hash(source)
        key = identity([self.validators[verifier], inputs])
        folder = member(self.root, 'comparison/article-staging/verified')
        folder.mkdir(parents=True, exist_ok=True)
        marker = member(folder,key+'.json')
        if marker.exists():
            previous = verify_sealed(document(marker),'compass.article-file-check/1')
            check(previous['key'] == key, 'article verification checkpoint')
            return previous['result']
        result = action()
        atomic_json(marker,sealed(dict(schema='compass.article-file-check/1',key=key,result=result)))
        return result

    def add(self, root, name, sha=None):
        src = member(root, name)
        if not src.exists() and _identifier(sha):
            # A previously verified content object survives a stopped receiver.
            src = member(self.objects,sha)
        check(src.is_file(), name)
        with src.open('rb') as stream:
            return self.put(name, stream, src.stat().st_size, sha or file_hash(src))

    def data(self, name, data):
        from io import BytesIO
        payload = canonical(data)
        return self.put(name, BytesIO(payload), len(payload), hashlib.sha256(payload).hexdigest())
