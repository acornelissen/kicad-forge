# Working with an agent

kforge ships an agent skill in `skills/kicad-forge/`, packaged as a
Claude Code plugin. The plugin also brings a hook that blocks three known
mistakes before they happen. `kforge harness sync` keeps kforge's rules
in a board repo's `CLAUDE.md` and its mise tasks. Any other agent that
can run a shell and read Markdown can use the skill and the CLI. For an
overview, see the [README](../README.md).

## Install the Claude Code plugin

In a Claude Code session (v2.1.275 or later):

```text
/plugin install kicad-forge --marketplace acornelissen/kicad-forge
```

On older Claude Code versions, add the marketplace first, then install:

```text
/plugin marketplace add acornelissen/kicad-forge
/plugin install kicad-forge@kicad-forge
```

The plugin needs the kforge CLI itself; see [install](install.md).

## The hook

The plugin's hook refuses three known mistakes before the tool runs:

- text-editing a `.kicad_pcb`
- exporting gerbers without `--layers`
- changing a part's Value without its LCSC number

The hook needs `python3` on PATH.

## Harness sync

`kforge harness sync` writes two things into a board repo:

- a rules block in `CLAUDE.md`, stamped with the kforge version
- mise tasks: one per gate stage (`kforge:gate-sch`, `kforge:gate-layout`,
  `kforge:gate-fab`), plus `kforge:doctor` and `kforge:harness-sync`. In
  a repo with several boards, each stage also gets one task per board,
  such as `kforge:gate-fab:<board>`.

The HARNESS-SYNC gate runs at the fab stage. It fails when the block in
`CLAUDE.md` is from an older kforge than the one running, and it is n/a
in a repo with no block. See [gates](gates.md).

## Other agents

Point the agent at `skills/kicad-forge/SKILL.md`. The skill is plain
Markdown, and the CLI is the whole interface:

- `kforge next --json` tells the agent where each board is and what
  comes next.
- `kforge gate --json` reports every gate, its findings by key, what was
  accepted and the verdict, as one JSON document. The exit code says
  whether the board is shippable.
- `kforge doctor --json` reports each tool as ok, fail or miss, with the
  commands a missing tool blocks.

Nothing has to be scraped from text. kforge never calls a model itself.
