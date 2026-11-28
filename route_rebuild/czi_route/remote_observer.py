"""Explicit status-only adapter. It never relaxes the normal writer source gate."""
import re
from .remote_client import Client
from .remote_contracts import SCHEMA,require

class ObserverClient(Client):
    observer=True
    ALLOWED=(r'/v1/identity',r'/v1/projects',r'/v1/projects/[^/?]+/jobs',
             r'/v1/jobs/[^/?]+',r'/v1/jobs/[^/?]+/progress',
             r'/v2/projects/[^/?]+/batches',r'/v2/batches/[^/?]+',r'/v2/batches/[^/?]+/progress')
    def request(self,method,path,value=None,**kw):
        clean=path.split('?',1)[0]
        require(method=='GET' and value is None and not kw and any(re.fullmatch(p,clean) for p in self.ALLOWED),
                'OBSERVER_ONLY','Наблюдение не отправляет команды и не получает файлы результатов.')
        return super().request(method,path)
    def connect(self):
        snap=self.request('GET','/v1/identity')
        require(snap.get('schema')==SCHEMA and re.fullmatch('[0-9a-f]{64}',snap.get('source_hash','')),
                'API_INCOMPATIBLE','Формат сервера не поддерживается наблюдателем.')
        if self.expected_server:require(snap['server_id']==self.expected_server,'SERVER_IDENTITY_CHANGED','Ответил другой сервер.')
        if self.expected_workspace:require(snap['workspace_id']==self.expected_workspace,'WORKSPACE_CHANGED','Ответил другой workspace.')
        self.snapshot=snap;self.online=True;return snap
    def source_header(self):return self.snapshot['source_hash']
    def readonly_copy(self):
        require(False,'OBSERVER_ONLY','Этот режим только наблюдает; приём файлов не разрешён.')
