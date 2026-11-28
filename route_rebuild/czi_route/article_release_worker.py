"""Execute report generation and verification outside the Qt event process."""
import json
from pathlib import Path
import select
import signal
import subprocess
import sys
import tempfile

from . import article_release as A
from .analysis_contracts import require


def open_saved(folder, boundary, progress):
    # Reuse the normal structural and byte validators and report completed files to Qt.
    publication=A.open_edition(folder,verify=False,boundary=boundary)
    numeric_folder=folder.parent/publication['snapshot']
    snapshot=A.open_numeric(numeric_folder,verify=False,boundary=boundary)
    files=[(root,key,digest) for root,manifest in ((numeric_folder,snapshot),(folder,publication))
           for key,digest in manifest['files'].items()]
    for i,(root,key,digest) in enumerate(files):
        boundary()
        progress(i,len(files),'F08_VERIFY '+key)
        A.verify_files(root,{key:digest},boundary)
    require(A.open_edition(folder,verify=False,boundary=boundary)['id']==publication['id'],'ARTICLE_RELEASE_STALE')
    progress(len(files),len(files),'F08_VERIFY')
    return [str(folder),publication]


def execute(req,boundary,progress):
    op=req['operation']
    if op=='publish':
        root=Path(req['root'])
        _,records=A.sources(root,req['supplement'],verify=False)
        numeric=A.find_numeric(req['folder'],records)
        if numeric is None:
            numeric,_=A.numerical(root,req['folder'],req['supplement'],boundary=boundary,progress=progress)
        progress(0,0,'HTML / PDF')
        folder,doc=A.edition(numeric,req['options'],boundary=boundary,progress=progress)
        A.checkpoint(root,records)
        return [str(folder),doc]
    if op=='open':
        folder=Path(req['folder'])
        return open_saved(folder,boundary,progress)
    if op=='export':
        from .article_release_package import export
        return str(export(req['edition'],req['folder'],boundary=boundary,progress=progress))
    raise ValueError(op)


def run(request,boundary,progress):
    """Transport progress, cancellation and the result of this one local invocation."""
    with tempfile.TemporaryFile() as errors:
        process=subprocess.Popen([sys.executable,'-m',__spec__.name,json.dumps(request)],stdout=subprocess.PIPE,
                                 stderr=errors,text=True,encoding='utf-8',bufsize=1)
        result=None
        failure=None
        try:
            while True:
                boundary()
                if not select.select([process.stdout],[],[],.15)[0]:
                    continue
                line=process.stdout.readline()
                if not line:
                    break
                event=json.loads(line)
                if 'progress' in event:
                    progress(*event['progress'])
                elif 'error' in event:
                    failure=event['error']
                else:
                    result=event['result']
            status=process.wait()
            if status or result is None:
                errors.seek(0)
                detail=failure or errors.read()[-1400:].decode(errors='replace')
                require(False,'ARTICLE_RELEASE_WORKER',detail or str(status))
            return result
        finally:
            if process.poll() is None:
                process.terminate()
                process.wait()
            process.stdout.close()


def main():
    cancelled=False
    def cancel(*_):
        nonlocal cancelled
        cancelled=True
    def check():
        require(not cancelled,'D08_CANCELLED')
    def emit(**event):
        print(json.dumps(event,ensure_ascii=False),flush=True)
    def progress(i,n,step):
        emit(progress=[i,n,step])
    signal.signal(signal.SIGTERM,cancel)
    try:
        emit(result=execute(json.loads(sys.argv[1]),check,progress))
    except Exception as error:
        emit(error=str(error)+' · '+getattr(error,'code',type(error).__name__))
        raise


if __name__=='__main__':
    main()
