"""Owned, hash-verified retention. No glob deletion and no primary-data cleanup."""
import os,shutil,uuid
from pathlib import Path
from .core import atomic_json,file_hash,RouteError
from .remote_contracts import read_json,require

class StoragePressure(RouteError):
    def __init__(self,required,available):super().__init__('ADAPTIVE_DISK_PAUSE',f'Нужно {required} байт свободного места, доступно {available}. Сохранённая точка остаётся доступной.')

def estimate(weight_bytes,*,cache_bytes=0,reserve_bytes=2*1024**3,checkpoint_bytes=None,checkpoint_measured=False):
    require(type(weight_bytes) is int and weight_bytes>0 and cache_bytes>=0 and reserve_bytes>=0)
    C=checkpoint_bytes if checkpoint_bytes is not None else 3*weight_bytes
    return dict(weights_bytes=weight_bytes,full_checkpoint_bytes=C,cache_bytes=cache_bytes,reserve_bytes=reserve_bytes,
                peak_bytes=5*C+7*weight_bytes+cache_bytes+reserve_bytes,formula='5*C+7*W+CACHE+RESERVE',measured_checkpoint=checkpoint_bytes is not None and checkpoint_measured)

class OwnedArtifacts:
    def __init__(self,root,binding):
        self.root=Path(root).resolve();self.root.mkdir(parents=True,exist_ok=True);self.path=self.root/'owned-artifacts.json'
        self.binding=binding
        if self.path.exists():
            self.ledger=read_json(self.path);require(self.ledger['binding']==binding,'ADAPTIVE_STORAGE_BINDING','Каталог принадлежит другому запуску.')
        else:self.ledger=dict(schema='compass.adaptive-owned-artifacts/1',binding=binding,files={},evictions=[]);self.save()
        self.protected=set()
        self.ledger.setdefault('pending',{})
        self.ledger.setdefault('deleting',{})
        self.recover_deletions()
        self.recover_pending()
    def save(self):atomic_json(self.path,self.ledger)
    def checked(self,row):
        path=(self.root/row['file']).resolve()
        require(path.is_relative_to(self.root) and path.is_file() and not (self.root/row['file']).is_symlink() and file_hash(path)==row['sha256'],'ADAPTIVE_ARTIFACT_CHANGED','Изменился принадлежащий запуску файл.')
        return path
    def register(self,path,kind,**metadata):
        path=Path(path).resolve();require(path.is_relative_to(self.root) and path.is_file(),'ADAPTIVE_ARTIFACT_SCOPE','Нельзя включить внешний файл в удаляемый ledger.')
        row=dict(file=str(path.relative_to(self.root)),sha256=file_hash(path),size_bytes=path.stat().st_size,kind=kind,**metadata)
        previous=self.ledger['files'].get(row['file']);require(previous is None or previous==row,'ADAPTIVE_ARTIFACT_OVERWRITE','Файлы состояния неизменяемы.')
        self.ledger['files'][row['file']]=row;self.save();return row
    def _pending_folder(self,key):
        require(len(key)==32 and all(c in '0123456789abcdef' for c in key),'ADAPTIVE_PENDING_SCOPE','Неверная временная транзакция.')
        path=self.root/'.pending'/key
        require(not path.is_symlink() and path.resolve().is_relative_to(self.root),'ADAPTIVE_PENDING_SCOPE','Временный путь выходит за запуск.')
        return path
    def _clean_pending(self,key):
        folder=self._pending_folder(key)
        if folder.exists():
            for p in folder.iterdir():
                require(p.is_file() and not p.is_symlink() and (p.name=='payload' or p.name.startswith('.writing-')),'ADAPTIVE_PENDING_SCOPE','Неожиданный файл в временной транзакции; автоматическое удаление запрещено.')
                self.ledger['evictions'].append(dict(file=str(p.relative_to(self.root)),sha256=file_hash(p),reason='OWNED_UNCOMMITTED_TEMPORARY'));self.save();p.unlink()
            folder.rmdir()
        self.ledger['pending'].pop(key,None);self.save()
    def recover_pending(self):
        for key,value in list(self.ledger['pending'].items()):
            folder=self._pending_folder(key);stage=folder/'payload';target=self.root/value['file']
            require(target.resolve().is_relative_to(self.root) and not target.is_symlink(),'ADAPTIVE_PENDING_SCOPE','Неверный путь публикации.')
            if value['state']=='READY':
                row=value['descriptor']
                if target.exists():require(file_hash(target)==row['sha256'],'ADAPTIVE_ARTIFACT_CHANGED','Другой файл на месте публикации.')
                else:
                    require(stage.is_file() and file_hash(stage)==row['sha256'],'ADAPTIVE_ARTIFACT_CHANGED','Повреждён готовый staged файл.')
                    target.parent.mkdir(parents=True,exist_ok=True);os.replace(stage,target)
                self.ledger['files'][row['file']]=row;self.save()
            else:require(not target.exists(),'ADAPTIVE_ARTIFACT_CHANGED','Неподтверждённый файл на месте публикации.')
            self._clean_pending(key)
    def write(self,path,kind,writer,**metadata):
        """Declare temporary ownership before writing even the first large byte."""
        path=Path(path).resolve();require(path.is_relative_to(self.root) and not path.exists(),'ADAPTIVE_ARTIFACT_OVERWRITE','Новая публикация не перезаписывает существующий файл.')
        key=uuid.uuid4().hex;folder=self._pending_folder(key);name=str(path.relative_to(self.root))
        self.ledger['pending'][key]=dict(file=name,state='WRITING');self.save();folder.mkdir(parents=True,exist_ok=False)
        stage=folder/'payload';writer(stage)
        row=dict(file=name,sha256=file_hash(stage),size_bytes=stage.stat().st_size,kind=kind,**metadata)
        self.ledger['pending'][key].update(state='READY',descriptor=row);self.save()
        path.parent.mkdir(parents=True,exist_ok=True);os.replace(stage,path)
        directory=os.open(path.parent,os.O_RDONLY|os.O_DIRECTORY)
        try:os.fsync(directory)
        finally:os.close(directory)
        self.ledger['files'][name]=row;self.ledger['pending'].pop(key);self.save();folder.rmdir();return row
    def release(self,rows,*,reason,replacement=None):
        if replacement is not None:self.checked(replacement)
        for row in rows:
            name=row['file'];require(self.ledger['files'].get(name)==row and name not in self.protected,'ADAPTIVE_RETENTION_PROTECTED','Нельзя удалить внешний, загруженный или защищённый файл.')
            path=self.checked(row)
            self.ledger['deleting'][name]=dict(row=row,replacement=replacement,reason=reason)
            self.ledger['evictions'].append(dict(file=name,sha256=row['sha256'],reason=reason,replacement_sha256=replacement['sha256'] if replacement else None));self.save()
            path.unlink();del self.ledger['files'][name];del self.ledger['deleting'][name];self.save()
    def recover_deletions(self):
        for name,intent in list(self.ledger['deleting'].items()):
            row=intent['row'];require(row['file']==name and self.ledger['files'].get(name)==row,'ADAPTIVE_RETENTION_PROTECTED','Изменился журнал удаления.')
            if intent['replacement'] is not None:self.checked(intent['replacement'])
            path=self.root/name
            require(path.resolve().is_relative_to(self.root) and not path.is_symlink(),'ADAPTIVE_RETENTION_PROTECTED','Неверный путь удаления.')
            if path.exists():self.checked(row).unlink()
            self.ledger['files'].pop(name);self.ledger['deleting'].pop(name);self.save()
    def retain(self,kind,group,keep,*,protected=(),replacement=None):
        rows=[r for r in self.ledger['files'].values() if r['kind']==kind and r.get('group')==group]
        rows.sort(key=lambda r:(r.get('update',0),r['file']))
        protected=set(protected)|self.protected
        remove=[r for r in rows[:-keep] if r['file'] not in protected] if keep else [r for r in rows if r['file'] not in protected]
        self.release(remove,reason='DECLARED_RETENTION',replacement=replacement)
    def room(self,amount,reserve=0):
        available=shutil.disk_usage(self.root).free
        if available<amount+reserve:raise StoragePressure(amount+reserve,available)
        return available
    def unique(self,folder,name):
        path=self.root/folder/(uuid.uuid4().hex+'-'+name);path.parent.mkdir(parents=True,exist_ok=True);return path
