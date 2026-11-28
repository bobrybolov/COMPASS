"""Verify local manuscript files and expose relative figures and table checksums."""
import argparse,json,os
from pathlib import Path
from tempfile import NamedTemporaryFile
from html.parser import HTMLParser
from urllib.parse import unquote,urlsplit
import hashlib
class Links(HTMLParser):
    def __init__(self):super().__init__();self.links=[]
    def handle_starttag(self,tag,attributes):
        a=dict(attributes);link=a.get('href') if tag=='a' else a.get('src') if tag=='img' else None
        if link:self.links.append(link)
def sha(path):
    h=hashlib.sha256()
    with path.open('rb') as f:
        for data in iter(lambda:f.read(2**20),b''):h.update(data)
    return h.hexdigest()
def main(paper):
    pending=[paper/'build/four_article_20261127.html'];seen=set();items={}
    while pending:
        f=pending.pop().resolve()
        if f in seen:continue
        if not f.is_file() or not f.is_relative_to(paper):raise ValueError('Unresolved gallery dependency '+str(f))
        seen.add(f)
        if f.suffix=='.html':
            scan=Links();scan.feed(f.read_text())
            for url in scan.links:
                parsed=urlsplit(url)
                if parsed.scheme or not parsed.path:continue
                path=(f.parent/unquote(parsed.path)).resolve();pending.append(path)
    for group in ['07_tables/data/four*','06_figures/export/four*','03_evidence/FOUR*','build/four_mouse_results_ru.md','tools/article_compute/*.py']:
        for obj in paper.glob(group):
            if obj.is_file():seen.add(obj)
            elif obj.is_dir():seen.update(p for p in obj.rglob('*') if p.is_file() and not p.name.startswith('.'))
    dest=paper/'07_tables/data/four_article_manifest.json'
    for obj in sorted(seen):
        if obj==dest:continue
        items[str(obj.relative_to(paper))]=dict(bytes=obj.stat().st_size,sha256=sha(obj))
    with NamedTemporaryFile('w',dir=dest.parent,prefix='.four-article-manifest-',encoding='utf8',delete=False) as tmp:
        json.dump(dict(artifact='FOUR_MOUSE_ARTICLE',gallery_links_verified=True,files=items),tmp,indent=2,ensure_ascii=False)
        tmp.write('\n')
    os.chmod(tmp.name,0o644)
    os.replace(tmp.name,dest);print('Verified manuscript files',len(items))
if __name__=='__main__':
    import sys;main(Path(sys.argv[1]).resolve())
