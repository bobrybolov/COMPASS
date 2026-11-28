"""Copy missing, already installed third-party dependencies into a new release.

Existing environments and their installed versions are never modified. Records
come from the tested backend environment; no application distribution is copied.
"""
import hashlib
import importlib.metadata
import json
from pathlib import Path
import shutil
import subprocess

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name


def probe(python, code):
    result = subprocess.run([str(python), '-I', '-c', code], capture_output=True, text=True,
                            check=True, timeout=30)
    return json.loads(result.stdout)


def create_overlay(backend_python, cellpose_python, target):
    target = Path(target)
    assert not target.exists(), 'Refuse to replace a dependency overlay'
    source = Path(probe(backend_python, 'import sysconfig,json;print(json.dumps(sysconfig.get_path("purelib")))')).resolve()
    installed = probe(cellpose_python, 'import importlib.metadata as m,json;print(json.dumps({d.metadata["Name"].lower().replace("_","-"):d.version for d in m.distributions() if d.metadata.get("Name")}))')
    available = {canonicalize_name(d.metadata['Name']):d for d in importlib.metadata.distributions(path=[str(source)])}
    pending = [Requirement('scikit-image=='+available['scikit-image'].version), Requirement('aicspylibczi==3.3.1')]
    chosen, inherited, files = {}, {}, {}
    while pending:
        requirement = pending.pop()
        name = canonicalize_name(requirement.name)
        assert name != 'czi-route-rebuild' and not name.startswith('compass-'), 'Not a third-party dependency'
        if name in installed:
            assert requirement.specifier.contains(installed[name], prereleases=True), (name, installed[name], str(requirement))
            inherited[name] = installed[name]
            continue
        distribution = available[name]
        assert requirement.specifier.contains(distribution.version, prereleases=True)
        if name in chosen:
            continue
        chosen[name] = distribution.version
        for value in distribution.requires or []:
            needed = Requirement(value)
            if needed.marker is None or needed.marker.evaluate({'extra':''}):
                pending.append(needed)
        for record in distribution.files or []:
            if '__pycache__' in Path(record).parts or Path(record).suffix == '.pyc':
                continue
            old = Path(distribution.locate_file(record))
            # Console scripts outside purelib are not used by the worker.
            if not old.resolve().is_relative_to(source):
                continue
            assert not Path(record).is_absolute() and '..' not in Path(record).parts
            new = target/record
            new.parent.mkdir(parents=True, exist_ok=True)
            assert old.is_file() and not old.is_symlink()
            shutil.copy2(old, new)
            checksum = hashlib.sha256(old.read_bytes()).hexdigest()
            assert hashlib.sha256(new.read_bytes()).hexdigest() == checksum
            files[str(record)] = checksum
    assert 'scikit-image' in installed or (target/'skimage/__init__.py').is_file(), 'Missing worker image library'
    target.mkdir(parents=True, exist_ok=True)
    value = dict(schema='compass.native-worker-overlay/1', source=str(source),
                 cellpose_python=str(cellpose_python), copied_distributions=chosen,
                 inherited_distributions=inherited, files=files,
                 existing_environments_changed=False, application_distributions_copied=False)
    (target/'DEPENDENCIES.json').write_text(json.dumps(value, sort_keys=True, indent=2)+'\n')
    return value
