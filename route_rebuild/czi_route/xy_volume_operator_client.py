"""Explicit scoped legacy GET adapter; installed client/engine stay untouched."""
import json,re,urllib.request
from czi_route.remote_client import Client
from czi_route.remote_inputs import input_snapshot_hash
from czi_route.remote_contracts import require,RemoteError


class OperatorClient(Client):
    def request(self,method,path,*args,**kwargs):
        if method!='GET' or not re.fullmatch(r'/v1/projects/[A-Za-z0-9][A-Za-z0-9_.-]{0,95}',path):return super().request(method,path,*args,**kwargs)
        self.bound();headers={'Authorization':'Bearer '+self.token,'X-Compass-Server-ID':self.expected_server,'X-Compass-Workspace-ID':self.expected_workspace,'X-Compass-Source-Hash':self.expected_source}
        request=urllib.request.Request(self.url+path,headers=headers,method='GET')
        try:
            with self.opener.open(request,timeout=self.timeout) as response:
                raw=response.read(64*1024**2+1);require(len(raw)<=64*1024**2,'RESPONSE_TOO_LARGE','Legacy project view превысил64MiB.')
                require(response.headers.get('content-type','').startswith('application/json'),'PROJECT_METADATA_BINDING','Legacy reply не JSON.')
                value=json.loads(raw);require(value['id']==path.rsplit('/',1)[1] and value['snapshot']['project_id']==value['id'],'PROJECT_METADATA_BINDING','Чужой legacy project.')
                return value
        except RemoteError:raise
        except Exception as error:raise RemoteError('REMOTE_OUTCOME_UNKNOWN','Legacy read не подтвердил состояние.',reason=type(error).__name__)

    def project_revision(self,project):
        if 'PROJECT_METADATA_V1' in self.snapshot.get('capabilities',[]):
            value=self.request('GET','/v2/projects/'+project['id']+'/metadata')
            require(value.get('schema')=='compass.project-metadata/1' and value['server_id']==self.expected_server and value['workspace_id']==self.expected_workspace
                    and value['source_hash']==self.expected_source and value['project_id']==project['id'],'PROJECT_METADATA_BINDING','Чужие compact metadata.')
            require(value['input_sha256']==input_snapshot_hash(project['snapshot']),'INPUT_SNAPSHOT_CHANGED','Изменён source/input snapshot.')
            return value['output_revision']
        current=self.request('GET','/v1/projects/'+project['id'])
        require(input_snapshot_hash(current['snapshot'])==input_snapshot_hash(project['snapshot']),'INPUT_SNAPSHOT_CHANGED','Изменён source/input snapshot.')
        return current['revision']
