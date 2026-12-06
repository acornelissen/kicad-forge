# Security

## Reporting a vulnerability

Report it privately through GitHub: on this repository, open the
**Security** tab and choose **Report a vulnerability**. Please don't open
a public issue.

Include what you found, how to reproduce it, and the kforge version
(`kforge --version`). You'll get an acknowledgement, and a fix or a
decision, as soon as the maintainer can manage. This is a one-person
project, so there's no fixed response time.

## Supported versions

Only the latest release, and `main`, get fixes.

## What counts

kforge reads files and data it did not write, and runs other programs.
In scope:

- Parsing KiCad files (`.kicad_sch`, `.kicad_pcb`, `.kicad_mod`,
  `.kicad_sym`, `.kicad_pro`), netlists, DXF outlines, TOML config and
  fact files. A crafted file should fail with an error, not run code or
  write outside the paths it was given.
- Data fetched from part suppliers (JLCPCB, LCSC, EasyEDA).
- Subprocesses: `kicad-cli`, KiCad's bundled Python, Java and
  Freerouting. Arguments taken from files or the network must never
  reach a shell.
- `kforge sch render --circuit`, which runs the SKiDL script it is given
  as a program, with your rights and no sandbox, the same as running it
  with `python`. Only render a circuit you would run yourself. kforge
  running any other file from a board repo as code is in scope.
- `kforge harness sync`, which writes hooks, mise tasks and a rules block
  into a board repo. It must write only those, and only inside that repo.
- The reusable GitHub Actions workflow in `.github/workflows/gate.yml`.

Wrong engineering output, such as a bad rotation fact or a gate passing a
flawed board, is a bug, not a vulnerability. Report it as an issue.
