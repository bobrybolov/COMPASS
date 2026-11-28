"""Reuse unchanged archived project material when issuing a new numerical edition."""
import hashlib
import json
from pathlib import Path
from zipfile import ZipFile

from .article_release_sources import copy_checked, spatial_readiness
from .article_intake_io import member
from .analysis_contracts import read, require, verify_sealed


def cache_index(destination):
    found={}
    for manifest in sorted(Path(destination).glob('*/snapshot.json')):
        if len(manifest.parent.name)!=64:
            continue
        candidate=read(manifest)
        if candidate.get('schema')!='compass.four-animal-numeric/1':
            continue
        doc=verify_sealed(candidate,'compass.four-animal-numeric/1')
        require(doc['id']==manifest.parent.name,'ARTICLE_RELEASE_SCHEMA')
        for animal,entries in doc['previous'].items():
            project=doc['projects'][animal]
            for e in entries:
                if 'file' in e:
                    path=member(manifest.parent,e['file'])
                    found[project['id'],e['id']]=(path,doc['files'][e['file']],e)
    return found


def cached_history(cache,stage,project,binding,boundary):
    presentations=binding.get('presentations',[])
    keys=[r['id'] for r in presentations] or [project['numeric_id']]
    if not all((project['id'],key) in cache for key in keys):
        return None
    entries=[]
    for idx,key in enumerate(keys):
        src,digest,e=cache[project['id'],key]
        rel='previous/'+project['project_id']+'/'+key+'.zip'
        require(e['file']==rel,'ARTICLE_RELEASE_LEGACY_PARENT')
        target=member(stage,rel)
        target.parent.mkdir(parents=True,exist_ok=True)
        with src.open('rb') as inp,target.open('xb') as writer:
            copy_checked(inp,writer,digest,boundary)
        with ZipFile(target) as book:
            if presentations:
                ref=presentations[idx]
                for name,part in (('publication.json','manifest'),('commit.json','commit')):
                    require(hashlib.sha256(book.read(name)).hexdigest()==ref[part]['sha256'],'ARTICLE_RELEASE_LEGACY_BYTES')
            else:
                snap=verify_sealed(json.loads(book.read('snapshot.json')))
                require((snap['id'],snap['project_id'],snap['generation_id'],snap['cohort_id'])==
                        (key,project['source_project_id'],project['generation'],project['cohort_id']),'ARTICLE_RELEASE_LEGACY_PARENT')
                e={**e,'spatial':spatial_readiness(book,snap)}
        entries.append({**e,'sha256':digest})
    return entries
