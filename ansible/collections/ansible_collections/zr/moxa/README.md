# zr.moxa

Modules for Moxa EDS switches (CLI over SSH, Netmiko `moxa_nos`):

- `zr.moxa.moxa_command`: run show commands, return the output lines.
- `zr.moxa.moxa_config`: apply configuration lines, optionally `save config`.

They run with `connection: local`; host, port, username and password come
from host variables. See `ansible/` in the ZeroRadius repository.
