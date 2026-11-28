"""Portable delivery of exactly one edition and its referenced numerical release."""
import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile, ZIP_STORED, ZIP_DEFLATED, ZipInfo

from . import article_release as A
from .analysis_contracts import require
from .article_intake_io import member


def export(edition, destination, *, boundary=lambda:None, progress=lambda *_:None):
    root=Path(edition)
    doc=A.open_edition(root,verify=False)
    numeric=root.parent/doc['snapshot']
    snapshot=A.open_numeric(numeric,verify=False)
    dest=Path(destination)
    dest.mkdir(exist_ok=True,parents=True)
    name='COMPASS-F08-'+doc['id'][:16]+'.zip'
    final=dest/('portable-'+doc['id'])
    entries=[]
    for folder,manifest,files in ((numeric,'snapshot.json',snapshot['files']),(root,'publication.json',doc['files'])):
        entries.extend((folder,key,digest) for key,digest in sorted(files.items()))
        entries.append((folder,manifest,A.file_hash(folder/manifest)))
    def verify_existing():
        require((final/name).is_file(),'ARTICLE_RELEASE_PACKAGE')
        with ZipFile(final/name) as z:
            expected={f.name+'/'+k:d for f,k,d in entries}
            require(len(z.namelist())==len(expected) and set(z.namelist())==set(expected),'ARTICLE_RELEASE_PACKAGE')
            for key,digest in expected.items():
                boundary()
                with z.open(key) as stream:
                    require(hashlib.file_digest(stream,'sha256').hexdigest()==digest,'ARTICLE_RELEASE_BYTES',key)
    if final.exists():
        verify_existing()
        return final/name
    with TemporaryDirectory(dir=dest,prefix='.compass-package-') as tmp:
        stage=Path(tmp)/'package'
        stage.mkdir()
        with ZipFile(stage/name,'w',allowZip64=True) as z:
            for i,(folder,key,digest) in enumerate(entries):
                boundary()
                info=ZipInfo(folder.name+'/'+key,(1980,1,1,0,0,0))
                info.compress_type=ZIP_STORED if key.endswith(('.zip','.gz','.pdf')) else ZIP_DEFLATED
                info.external_attr=0o644<<16
                with z.open(info,'w',force_zip64=True) as stream,member(folder,key).open('rb') as inp:
                    A.copy_checked(inp,stream,digest,boundary)
                progress(i+1,len(entries),key)
        A.publish_directory(stage,final,verify_existing)
    return final/name
