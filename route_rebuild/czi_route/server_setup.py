"""Local SSH onboarding. No job dispatch, server install or private-key transfer.

Only OpenSSH tools authenticate. Discovery executes one fixed, read-only program
over the authenticated SSH channel; its request is JSON on stdin, never shell text.
"""
from __future__ import annotations

import atexit
import base64
import hashlib
import json
import os
import re
import signal
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path

from .core import atomic_bytes, atomic_json
from .remote_contracts import RemoteError, require
from .remote_connection import pinned_key_lines, ssh_command


def parse_address(text, port=22):
    """Accept a host, user@host, ssh [-p port] user@host, or ssh:// URL."""
    import urllib.parse
    text = text.strip()
    user = 'root'
    if text.startswith('ssh://'):
        value = urllib.parse.urlsplit(text)
        require(not value.password and value.path in ('', '/') and not value.query and not value.fragment,
                'SSH_ADDRESS', 'Укажите только адрес, пользователя и порт SSH.')
        try:
            port = value.port or port
        except ValueError:
            raise RemoteError('SSH_ADDRESS', 'Некорректный порт SSH.') from None
        host, user = value.hostname or '', value.username or user
    else:
        try:
            words = shlex.split(text)
        except ValueError:
            raise RemoteError('SSH_ADDRESS', 'Проверьте строку адреса SSH.') from None
        if words and words[0] == 'ssh':
            words = words[1:]
        if len(words) == 3 and words[0] == '-p' and words[1].isdigit():
            port, words = int(words[1]), words[2:]
        require(len(words) == 1, 'SSH_ADDRESS', 'Введите адрес или ssh user@server; прочие команды не допускаются.')
        value = words[0]
        require(value.count('@') <= 1, 'SSH_ADDRESS', 'Некорректный адрес SSH.')
        if '@' in value:
            user, value = value.split('@')
        host = value[1:-1] if value.startswith('[') and value.endswith(']') else value
    require(re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}', user) is not None,
            'SSH_ADDRESS', 'Некорректное имя пользователя SSH.')
    require(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.:-]{0,252}', host) is not None,
            'SSH_ADDRESS', 'Некорректный адрес сервера.')
    require(type(port) is int and 1 <= port <= 65535, 'SSH_ADDRESS', 'Некорректный порт SSH.')
    return dict(host=host, user=user, ssh_port=port, api_port=8765)


def private_directory(path):
    path = Path(path).expanduser()
    require(not path.is_symlink(), 'SSH_LOCAL_PATH', 'Папка настроек не должна быть символической ссылкой.')
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    require(path.is_dir() and path.stat().st_uid == os.getuid(), 'SSH_LOCAL_PATH', 'Папка настроек принадлежит другому пользователю.')
    os.chmod(path, 0o700)
    return path


def public_key(path):
    """Read only the public sidecar; never read a private key into Python."""
    path = Path(path).expanduser()
    if path.suffix != '.pub':
        path = Path(str(path) + '.pub')
    require(path.is_file() and path.stat().st_size <= 16384, 'SSH_PUBLIC_KEY', 'Не найден соответствующий открытый ключ .pub.')
    words = path.read_text().strip().split()
    require(len(words) >= 2 and re.fullmatch(r'(ssh|ecdsa|sk)-[A-Za-z0-9@._+-]+', words[0]) is not None,
            'SSH_PUBLIC_KEY', 'Некорректный открытый ключ.')
    try:
        raw = base64.b64decode(words[1], validate=True)
        n = int.from_bytes(raw[:4], 'big')
        require(raw[4:4+n].decode('ascii') == words[0], 'SSH_PUBLIC_KEY', 'Заголовок открытого ключа не совпадает.')
    except (ValueError, UnicodeError):
        raise RemoteError('SSH_PUBLIC_KEY', 'Некорректный открытый ключ.') from None
    return words[0] + ' ' + words[1] + ' COMPASS\n'


def key_fingerprint(line):
    raw = base64.b64decode(line.split()[1], validate=True)
    return 'SHA256:' + base64.b64encode(hashlib.sha256(raw).digest()).decode().rstrip('=')


def existing_keys(home=None):
    root = Path(home or Path.home()) / '.ssh'
    return [p for p in sorted(root.glob('*')) if p.is_file() and not p.name.endswith('.pub')
            and Path(str(p) + '.pub').is_file() and (p.name.startswith('id_') or p.name.startswith('compass_'))]


class Agent:
    """Reuse the desktop agent, or own a separate agent until this app exits."""
    def __init__(self):
        self.process = None
        self.directory = None
        self.old_socket = None

    def ensure(self):
        check = subprocess.run(['ssh-add', '-l'], stdin=subprocess.DEVNULL, capture_output=True, timeout=5)
        if check.returncode in (0, 1):
            return
        self.directory = tempfile.TemporaryDirectory(prefix='compass-agent-')
        socket = str(Path(self.directory.name) / 'agent')
        self.process = subprocess.Popen(['ssh-agent', '-D', '-a', socket], stdin=subprocess.DEVNULL,
                                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        for _ in range(100):
            require(self.process.poll() is None, 'SSH_AGENT', 'Не удалось запустить хранилище разблокированных ключей.')
            if Path(socket).exists():
                self.old_socket = os.environ.get('SSH_AUTH_SOCK')
                os.environ['SSH_AUTH_SOCK'] = socket
                atexit.register(self.close)
                return
            time.sleep(.02)
        self.close()
        raise RemoteError('SSH_AGENT', 'Хранилище ключей не ответило.')

    def close(self):
        if self.process is not None:
            if self.process.poll() is None:
                self.process.terminate()
                try:
                    self.process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    self.process.kill(); self.process.wait(timeout=3)
            self.process = None
            if self.old_socket is None:
                os.environ.pop('SSH_AUTH_SOCK', None)
            else:
                os.environ['SSH_AUTH_SOCK'] = self.old_socket
        if self.directory:
            self.directory.cleanup(); self.directory = None


AGENT = Agent()


class SetupSession:
    def __init__(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='compass-add-server-')
        self.directory = Path(self.temporary.name)
        self.environment = dict(os.environ)
        self.process = None
        self.lock = threading.Lock()
        self.cancelled = threading.Event()
        helper = self.directory / 'askpass'
        helper.write_text('#!/bin/sh\nexec ' + shlex.quote(sys.executable) + ' -B -m czi_route.ssh_askpass "$@"\n')
        helper.chmod(0o700)
        self.environment.update(SSH_ASKPASS=str(helper), SSH_ASKPASS_REQUIRE='force')

    def close(self):
        self.cancel()
        self.temporary.cleanup()

    def cancel(self):
        self.cancelled.set()
        with self.lock:
            if self.process is not None and self.process.poll() is None:
                try:
                    os.killpg(self.process.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass

    def run(self, command, *, input=None, interactive=False, timeout=25):
        """Never expose command output/secret discovery data in errors or receipts."""
        env = dict(os.environ)
        if interactive:
            env.update({k: self.environment[k] for k in ('SSH_ASKPASS', 'SSH_ASKPASS_REQUIRE')})
        else:
            env.update(SSH_ASKPASS='/bin/false', SSH_ASKPASS_REQUIRE='never')
        process = None
        try:
            require(not self.cancelled.is_set(), 'SSH_SETUP_CANCELLED', 'Настройка отменена.')
            with self.lock:
                process = subprocess.Popen([str(s) for s in command], stdin=subprocess.PIPE if input is not None else subprocess.DEVNULL,
                                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, start_new_session=True)
                self.process = process
                if self.cancelled.is_set():
                    os.killpg(process.pid, signal.SIGTERM)
            stdout, stderr = process.communicate(input=input, timeout=timeout)
            require(not self.cancelled.is_set(), 'SSH_SETUP_CANCELLED', 'Настройка отменена. Если добавлялся открытый ключ, проверьте вход перед повтором.')
            return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)
        except FileNotFoundError:
            raise RemoteError('SSH_TOOL_MISSING', 'Не найден OpenSSH. Установите клиент OpenSSH в Ubuntu.') from None
        except subprocess.TimeoutExpired:
            if process:
                try:os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:pass
                process.communicate(timeout=5)
            raise RemoteError('SSH_TIMEOUT', 'Ожидание завершилось. Проверьте доступность сервера и повторите проверку.') from None
        finally:
            with self.lock:
                self.process = None

    def create_key(self, directory=None):
        directory = private_directory(directory or Path.home() / '.ssh')
        path = directory / ('compass_' + uuid.uuid4().hex[:12])
        result = self.run(['ssh-keygen', '-q', '-t', 'ed25519', '-C', 'COMPASS Ubuntu', '-f', path],
                          interactive=True, timeout=180)
        require(result.returncode == 0 and path.is_file(), 'SSH_KEY_CANCELLED', 'Ключ не создан. Можно выбрать существующий ключ.')
        path.chmod(0o600)
        public_key(path)
        return path

    def unlock(self, path):
        public_key(path)
        AGENT.ensure()
        result = self.run(['ssh-add', str(Path(path).expanduser())], interactive=True, timeout=180)
        require(result.returncode == 0, 'SSH_KEY_LOCKED', 'Ключ не разблокирован. Повторите ввод парольной фразы или выберите другой ключ.')
        return key_fingerprint(public_key(path))

    def scan(self, address):
        result = self.run(['ssh-keyscan', '-T', '5', '-p', str(address['ssh_port']), address['host']], timeout=20)
        values = []
        for line in result.stdout.decode('utf-8', errors='replace').splitlines():
            if line.startswith('#') or len(line.split()) != 3:
                continue
            try:
                fingerprint = key_fingerprint(' '.join(line.split()[1:]))
            except (ValueError, IndexError):
                continue
            if fingerprint not in {v['fingerprint'] for v in values}:
                values.append(dict(line=line, fingerprint=fingerprint, algorithm=line.split()[1]))
        require(values, 'SSH_HOST_UNREACHABLE', 'Сервер не ответил. Проверьте адрес, порт и сеть.')
        return values

    def pin(self, address, scanned, expected):
        require(expected == scanned['fingerprint'], 'HOST_KEY_MISMATCH', 'Отпечаток не совпадает с проверенным значением.')
        lookup = address['host'] if address['ssh_port'] == 22 else '[' + address['host'] + ']:' + str(address['ssh_port'])
        words = scanned['line'].split()
        path = self.directory / 'known_hosts'
        atomic_bytes(path, (lookup + ' ' + ' '.join(words[1:]) + '\n').encode())
        return dict(address, known_hosts=str(path), host_key_fingerprint=expected)

    def command(self, profile, *, interactive=False):
        # Reuse the same strict host pin and option validation as the job tunnel.
        args = ssh_command(profile, 1)
        args.remove('-N')
        i = args.index('-L'); del args[i:i+2]
        args[args.index('BatchMode=yes')] = 'BatchMode=no' if interactive else 'BatchMode=yes'
        args[-1:-1] = ['-o', 'NumberOfPasswordPrompts=1']
        return args

    def verify_ssh(self, profile):
        result = self.run(self.command(profile) + ['true'])
        if result.returncode:
            error = result.stderr.decode(errors='replace')
            if 'REMOTE HOST IDENTIFICATION HAS CHANGED' in error or 'Host key verification failed' in error:
                raise RemoteError('HOST_KEY_MISMATCH', 'Ключ сервера изменился. Сверьте новый отпечаток с провайдером.')
            if 'Permission denied' in error:
                raise RemoteError('SSH_KEY_REJECTED', 'Ключ не принят. Разблокируйте его или добавьте открытую часть на сервер.')
            raise RemoteError('SSH_CONNECTION_FAILED', 'SSH недоступен. Проверьте адрес, порт и доступность сервера.')
        return True

    def install_public_key(self, profile):
        """An explicit GUI action, append-only/idempotent, password only via askpass."""
        key = public_key(profile['identity_file']).encode()
        script = ('umask 077; mkdir -p "$HOME/.ssh" && chmod 700 "$HOME/.ssh" && '
                  'touch "$HOME/.ssh/authorized_keys" && chmod 600 "$HOME/.ssh/authorized_keys" && '
                  'IFS= read -r compass_key && '
                  '(grep -qxF "$compass_key" "$HOME/.ssh/authorized_keys" || '
                  'printf "\\n%s\\n" "$compass_key" >> "$HOME/.ssh/authorized_keys")')
        result = self.run(self.command(profile, interactive=True) + [script], input=key, interactive=True, timeout=180)
        require(result.returncode == 0, 'SSH_KEY_INSTALL', 'Открытый ключ не добавлен. Проверьте право входа или добавьте его через панель провайдера.')
        return self.verify_ssh(profile)

    def discover(self, profile, workspace=''):
        from .server.pairing import DISCOVER_SCRIPT
        if workspace:
            require(workspace.startswith('/') and '\x00' not in workspace and len(workspace) < 2048,
                    'SERVER_WORKSPACE', 'Укажите абсолютную рабочую папку COMPASS на сервере.')
        result = self.run(self.command(profile) + ['python3 -c ' + shlex.quote(DISCOVER_SCRIPT)],
                          input=json.dumps(dict(workspace=workspace, api_port=profile['api_port'])).encode())
        require(result.returncode == 0, 'SERVER_DISCOVERY', 'Не удалось прочитать настройки COMPASS. Можно указать рабочую папку сервера в дополнительных настройках.')
        require(len(result.stdout) <= 65536, 'SERVER_DISCOVERY', 'Ответ настройки сервера слишком велик.')
        try:
            values = json.loads(result.stdout)
            require(isinstance(values, list) and len(values) <= 16, 'SERVER_DISCOVERY', 'Некорректный ответ настройки сервера.')
            for value in values:
                validate_descriptor(value)
            return values
        except (ValueError, KeyError, TypeError):
            raise RemoteError('SERVER_DISCOVERY', 'Не удалось прочитать настройки COMPASS на сервере.') from None


def validate_descriptor(value):
    from .remote_contracts import identifier
    require(isinstance(value, dict) and value.get('schema') == 'compass.ssh-pairing/1', 'SERVER_DISCOVERY', 'Некорректная карточка COMPASS.')
    for name in ('server_id', 'workspace_id'):
        identifier(value.get(name))
    require(type(value.get('api_port')) is int and 0 < value['api_port'] < 65536, 'SERVER_DISCOVERY', 'Некорректный порт COMPASS.')
    require(isinstance(value.get('token'), str) and 24 <= len(value['token']) <= 512 and not any(c.isspace() for c in value['token']),
            'SERVER_DISCOVERY', 'Некорректный ключ доступа COMPASS.')
    return value


def profiles_root():
    return Path.home() / '.config/compass-czi63x/servers'


def saved_profiles(root=None):
    values = []
    for path in sorted(Path(root or profiles_root()).glob('*/profile.json')):
        try:
            require(not path.is_symlink() and path.stat().st_size < 65536)
            value = json.loads(path.read_text())
            if value.get('schema') == 'compass.connection-profile/1':
                values.append((path, value))
        except (OSError, ValueError, RemoteError):
            continue
    return values


def save_profile(name, ssh, descriptor=None, *, root=None):
    """Publish a new profile. Existing entries/keys are never overwritten."""
    identifier = uuid.uuid4().hex
    folder = private_directory(private_directory(root or profiles_root()) / identifier)
    try:
        lines, _ = pinned_key_lines(ssh)
        atomic_bytes(folder / 'known_hosts', ('\n'.join(lines) + '\n').encode())
        profile = dict(schema='compass.connection-profile/1', profile_id=identifier, name=name.strip() or ssh['host'],
                       mode='SSH', url='http://127.0.0.1:8765', token_file='', expected_server=None, expected_workspace=None,
                       ssh=dict(ssh, known_hosts=str(folder / 'known_hosts')))
        if descriptor:
            validate_descriptor(descriptor)
            atomic_bytes(folder / 'access.token', descriptor['token'].encode())
            profile.update(token_file=str(folder / 'access.token'), expected_server=descriptor['server_id'],
                           expected_workspace=descriptor['workspace_id'])
            profile['ssh']['api_port'] = descriptor['api_port']
        atomic_json(folder / 'profile.json', profile)
        return folder / 'profile.json', profile
    except BaseException:
        shutil.rmtree(folder)
        raise
