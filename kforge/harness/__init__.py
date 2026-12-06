"""The harness: a generated CLAUDE.md rules block and mise task stubs, kept
in sync with the currently-running kforge version.

Three layers of governance, weakest to strongest: a skill (workflow
guidance), a generated CLAUDE.md block (this package), and hooks. The skill
and the hooks ship in the kicad-forge Claude Code plugin. `kforge harness
sync` writes the block; `HARNESS-SYNC` (kforge.gates.harness_sync) makes
sure it never sits silently out of date.
"""
