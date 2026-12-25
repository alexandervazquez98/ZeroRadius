"""A small SSH server on 127.0.0.1 that records every authentication attempt."""
import socket
import threading

import paramiko

_KEYS = {}


def host_key(kind="rsa", which=0):
    """Cached server keys: ``which`` picks another key of the same kind."""
    if (kind, which) not in _KEYS:
        if kind == "rsa":
            _KEYS[kind, which] = paramiko.RSAKey.generate(2048)
        else:
            _KEYS[kind, which] = paramiko.ECDSAKey.generate(bits=256)
    return _KEYS[kind, which]


def stored(key):
    return {"key_type": key.get_name(), "public_key": key.get_base64()}


class _Server(paramiko.ServerInterface):
    def __init__(self, owner):
        self.owner = owner

    def get_allowed_auths(self, username):
        return "password"

    def check_auth_none(self, username):
        self.owner.auth_attempts.append("none")
        return paramiko.AUTH_FAILED

    def check_auth_password(self, username, password):
        self.owner.auth_attempts.append("password")
        return paramiko.AUTH_SUCCESSFUL

    def check_auth_publickey(self, username, key):
        self.owner.auth_attempts.append("publickey")
        return paramiko.AUTH_FAILED

    def check_channel_request(self, kind, chanid):
        return paramiko.OPEN_SUCCEEDED

    def check_channel_pty_request(self, *args):
        return True

    def check_channel_shell_request(self, channel):
        threading.Thread(target=self.owner.shell, args=(channel,), daemon=True).start()
        return True


class FakeSSHD:
    """``keys`` are the host keys offered; ``algorithms`` limits the RSA signatures
    (an old device offers only ssh-rsa)."""

    def __init__(self, *keys, algorithms=None):
        self.keys = list(keys)
        self.algorithms = algorithms
        self.auth_attempts = []
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(20)
        self.port = self.sock.getsockname()[1]
        self.transports = []
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while True:
            try:
                client, _ = self.sock.accept()
            except OSError:
                return
            transport = paramiko.Transport(client)
            for key in self.keys:
                transport.add_server_key(key)
            if self.algorithms:
                transport._preferred_keys = tuple(self.algorithms)
            self.transports.append(transport)
            try:
                transport.start_server(server=_Server(self))
            except Exception:  # the client hung up: that is what a refused key does
                pass

    def shell(self, channel):
        channel.send(b"\r\nsw#")
        line = b""
        while True:
            try:
                data = channel.recv(1024)
            except OSError:
                return
            if not data:
                return
            for byte in data:
                char = bytes([byte])
                if char not in (b"\r", b"\n"):
                    line += char
                    continue
                command, line = line.strip(), b""
                answer = b"Cisco IOS Software, test\r\n" if command == b"show version" else b""
                channel.send(command + b"\r\n" + answer + b"sw#")

    def close(self):
        for transport in self.transports:
            transport.close()
        self.sock.close()
