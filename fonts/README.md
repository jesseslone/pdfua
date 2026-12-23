# fonts/

Drop font files (`.ttf`, `.otf`, `.ttc`) here to make them available for embedding, for
example an organisation's licensed house typeface. This folder is mounted read-only into the
container at `/fonts/local`. Font files here are git-ignored; only this README is tracked.

`setup.sh` and `setup.ps1` copy this computer's own fonts into `fonts/system`.

Each font is embedded only when its own license flag (OS/2 `fsType`) permits it, and only
the characters a document uses are embedded.
