# zr.moxa

Modules for Moxa EDS switches (CLI over SSH, Netmiko `moxa_nos`):

- `zr.moxa.moxa_command`: run show commands, return the output lines.
- `zr.moxa.moxa_config`: apply configuration lines, optionally `save config`
  and `show_after` (read the switch in the same session, for changes that make the next login fail).

They run with `connection: local`; host, port, username and password come
from host variables. See `ansible/` in the ZeroRadius repository.
