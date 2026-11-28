"""Owned SSH forwarding with pinned peer key, no remote shell endpoint."""
from __future__ import annotations
import os,re,socket,subprocess,time,tempfile
from pathlib import Path
from .remote_contracts import RemoteError,fields,require

def pinned_key_lines(profile):
    hosts=Path(profile['known_hosts']).expanduser();require(hosts.is_file(),'HOST_KEY_REQUIRED','Выберите known_hosts с проверенным ключом.')
    lookup=profile['host'] if profile['ssh_port']==22 else '['+profile['host']+']:'+str(profile['ssh_port'])
    found=subprocess.run(['ssh-keygen','-F',lookup,'-f',str(hosts)],capture_output=True,text=True,timeout=10)
    keys=[s for s in found.stdout.splitlines() if s and not s.startswith('#')];selected=[]
    for line in keys:
        result=subprocess.run(['ssh-keygen','-l','-f','-','-E','sha256'],input=line+'\n',text=True,capture_output=True,timeout=10)
        if profile['host_key_fingerprint'] in result.stdout.split():selected.append(line)
    require(selected,'HOST_KEY_MISMATCH','Проверенного ключа с этим fingerprint нет в known_hosts.')
    return selected,keys

def ssh_command(profile,local_port):
    fields(profile,('host','user','ssh_port','api_port','known_hosts','host_key_fingerprint'),('identity_file',))
    require(all(isinstance(profile[k],str) and re.fullmatch(r'[A-Za-z0-9_.:-]+',profile[k]) and not profile[k].startswith('-') for k in ('host','user')))
    require(all(type(profile[k]) is int and 0<profile[k]<65536 for k in ('ssh_port','api_port')))
    require(type(local_port) is int and 0<local_port<65536)
    hosts=Path(profile['known_hosts']).expanduser();require(hosts.is_file(),'HOST_KEY_REQUIRED','Выберите known_hosts с проверенным ключом.')
    selected,keys=pinned_key_lines(profile)
    require(selected==keys,'HOST_KEY_MULTIPLE','Forwarding должен использовать только выбранный pinned host key.')
    command=['ssh','-F','/dev/null','-N','-p',str(profile['ssh_port']),'-o','BatchMode=yes','-o','ExitOnForwardFailure=yes',
             '-o','StrictHostKeyChecking=yes','-o','UserKnownHostsFile='+str(hosts),'-o','GlobalKnownHostsFile=/dev/null',
             '-o','UpdateHostKeys=no','-o','VerifyHostKeyDNS=no','-o','ConnectTimeout=10',
             '-o','ServerAliveInterval=10','-o','ServerAliveCountMax=3','-L',f"127.0.0.1:{local_port}:127.0.0.1:{profile['api_port']}"]
    if profile.get('identity_file'):command+=['-o','IdentitiesOnly=yes','-i',str(Path(profile['identity_file']).expanduser())]
    return command+[profile['user']+'@'+profile['host']]

class Tunnel:
    def __init__(self,profile,log):self.profile=profile;self.log=Path(log);self.process=None;self.output=None;self.key_directory=None
    def start(self):
        with socket.socket() as s:s.bind(('127.0.0.1',0));port=s.getsockname()[1]
        # Isolate the selected key; other server algorithms and system known_hosts cannot override its pin.
        selected,_=pinned_key_lines(self.profile);self.key_directory=tempfile.TemporaryDirectory(prefix='compass-ssh-pin-')
        pinned=Path(self.key_directory.name)/'known_hosts';pinned.write_text('\n'.join(selected)+'\n');os.chmod(pinned,0o600)
        command=ssh_command(dict(self.profile,known_hosts=str(pinned)),port);self.log.parent.mkdir(parents=True,exist_ok=True);self.output=self.log.open('ab')
        self.process=subprocess.Popen(command,stdin=subprocess.DEVNULL,stdout=self.output,stderr=self.output,start_new_session=True)
        for _ in range(100):
            if self.process.poll() is not None:
                self.close();raise RemoteError('SSH_CONNECTION_FAILED','SSH не открыл туннель. Проверьте профиль и журнал.')
            try:
                with socket.create_connection(('127.0.0.1',port),timeout=.1):return f'http://127.0.0.1:{port}'
            except OSError:time.sleep(.1)
        self.close();raise RemoteError('SSH_CONNECTION_TIMEOUT','Не получено подтверждение открытия туннеля.')
    def close(self):
        if self.process and self.process.poll() is None:
            self.process.terminate()
            try:self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:self.process.kill();self.process.wait(timeout=5)
        if self.output:self.output.close();self.output=None
        if self.key_directory:self.key_directory.cleanup();self.key_directory=None
