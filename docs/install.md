# Installing the toolchain

kforge is glue around other tools, so installing it means installing
them. This page says what each stage needs, how kforge finds it, and what
to set when it is somewhere unusual. `kforge doctor` checks all of it and
names what each missing piece blocks.

## What you need

| Tool | Needed for | How kforge finds it | To point it elsewhere |
| --- | --- | --- | --- |
| Python 3.13 and [uv](https://docs.astral.sh/uv/) | kforge itself | | |
| KiCad 10 or 11: `kicad-cli` | every gate, schematic render, fab output | on `PATH`, or in the macOS app | `KFORGE_KICAD_CLI` |
| KiCad's symbol libraries | `kforge sch render`, SKiDL | the macOS app, or `/usr/share/kicad/symbols` | `KICAD10_SYMBOL_DIR` or `KICAD11_SYMBOL_DIR` |
| KiCad's footprint libraries | every `kforge board` command | the macOS app, or `/usr/share/kicad/footprints` | `KICAD10_FOOTPRINT_DIR` or `KICAD11_FOOTPRINT_DIR` |
| KiCad's 3D models | `kforge board step` | the macOS app, or `/usr/share/kicad/3dmodels` | `KICAD10_3DMODEL_DIR` or `KICAD11_3DMODEL_DIR` |
| A Python that has KiCad's `pcbnew` | every `kforge board` command that edits a board, on KiCad 10; on KiCad 11 only `board labels` | the macOS app's own Python, or a system `python3` that can import it | `KFORGE_KICAD_PYTHON` |
| [SKiDL](https://github.com/devbisme/skidl) 2.3 or 3.0 | writing the circuit as code | installed beside kforge by the `skidl` extra | |
| Java 25 | `kforge board route` | `java` on `PATH` | `KFORGE_JAVA` |
| [Freerouting](https://github.com/freerouting/freerouting) 2.4.1 | `kforge board route` | `~/.cache/kforge/freerouting-2.4.1.jar` | `KFORGE_FREEROUTING_JAR` |

To run the gates on a board you already have, you need only kforge and
`kicad-cli`. The rest come in as you use more of the pipeline.

KiCad's `pcbnew` cannot be installed with pip. It comes with KiCad and
lives in whichever Python KiCad was built against. That is why kforge
runs board commands in that Python and not in its own.

## What each tool does

kforge is glue and checks. Tools that already do the job well do the
real work, and kforge runs each one headless so an agent can drive it.

| Tool | What kforge uses it for |
| --- | --- |
| [KiCad](https://www.kicad.org/) 10 | The file formats, and everything that touches them. `kicad-cli` runs ERC and DRC, exports netlists, and plots gerber, drill, position and STEP files. KiCad's Python (`pcbnew`) makes every board edit: footprints, nets, zones, tracks. SYM-KLC and FP-KLC check against the [KiCad Library Convention](https://klc.kicad.org/). |
| [SKiDL](https://github.com/devbisme/skidl) | The circuit, written as Python. SKiDL writes the netlist; kforge draws it as a schematic and builds the board from it. An agent writes the circuit as code, and a person reviews it as a drawing. |
| [Freerouting](https://github.com/freerouting/freerouting) | The autorouter behind `kforge board route`, run headless over Specctra DSN and SES files. kforge prepares the board for it (planes typed as power, locked fan-outs) and finishes what the router leaves (plane stitching, via fixes, power widths). |
| JLCPCB, LCSC and EasyEDA catalogues | Live stock and price for `kforge source search`. Live stock for SRC-LIVE. EasyEDA footprints are what `kforge facts verify-rotation` measures placement rotations against. |
| [Mouser Search API](https://www.mouser.com/api-search/) | Stock for SRC-LIVE when the board's house buys parts by MPN (NextPCB, PCBWay and the others). Optional: it needs your own free API key in `MOUSER_API_KEY`, which kforge reads from the environment only and never prints. Without it or DigiKey's, SRC-LIVE says stock was not checked. |
| [DigiKey Product Information API](https://developer.digikey.com/) (v4) | The same, at DigiKey. Optional: it needs your own DigiKey API application, its client id in `DIGIKEY_CLIENT_ID` and secret in `DIGIKEY_CLIENT_SECRET`, which kforge reads from the environment only and never prints. A part listed at either distributor passes. |
| [kicad-jlcpcb-tools](https://github.com/Bouni/kicad-jlcpcb-tools), NextPCB's KiCad plugin | The placement-file conventions kforge follows for each house, so its output matches what the house's own tooling writes. |
| [resvg](https://pypi.org/project/resvg-py/) and [Pillow](https://python-pillow.org/) | Rasterising KiCad's plots for `kforge board diff` and PCB-ZONEFILL. |
| [mise](https://mise.jdx.dev/) and [uv](https://docs.astral.sh/uv/) | Tool versions and tasks. `kforge harness sync` writes a mise task for each gate stage (`mise run kforge:gate-fab`), and one per board when a repo has several. |

Some jobs kforge leaves to others on purpose.
[KiKit](https://github.com/yaqwsx/KiKit) panelizes; FAB-PANEL and FAB-TABS only check
that a board is ready for it.
[easyeda2kicad](https://github.com/uPesy/easyeda2kicad.py) imports parts.

resvg and Pillow install with kforge. KiCad, Java and Freerouting do
not; `kforge doctor` says which of them it found and what each missing
one blocks. KiKit, easyeda2kicad and mise are yours to install if you
want them, and doctor does not check them.

## kforge

```sh
uv tool install "kicad-forge[skidl]"
kforge --version
```

Leave out `[skidl]` if you will only check boards drawn in KiCad.

kforge reads boards saved by KiCad 9, 10 or 11. It refuses an older
board and names its file version: open it in KiCad 10 and save it first.

A board repo can also pin kforge in its own `pyproject.toml` and call
`uv run kforge`. When that file names `kicad-forge` under
`[tool.uv.sources]`, `kforge harness sync` writes its mise tasks with
`uv run kforge` as well.

## macOS

Checked on macOS with KiCad 10.0.3.

1. Install [KiCad 10](https://www.kicad.org/download/macos/) into
   `/Applications`, and open it once so it writes its library tables.
2. Install kforge as above.

Nothing needs setting: kforge finds `kicad-cli`, the libraries and the
bundled Python inside `KiCad.app`.

## Linux

Checked in KiCad's own container image, `ghcr.io/kicad/kicad:10.0`, where
kforge's tests, board commands included, run on every push. There
`kicad-cli` is on `PATH`, the libraries are under `/usr/share/kicad` and
`pcbnew` is in the system Python, and kforge finds all three.

On Ubuntu, the reusable gate workflow installs KiCad 10 from its PPA:

```sh
sudo add-apt-repository --yes ppa:kicad/kicad-10.0-releases
sudo apt-get update
sudo apt-get install --yes --no-install-recommends kicad
```

That is checked only as far as the gates go, and they need only
`kicad-cli`. Run `kforge doctor` to see whether the libraries and
`pcbnew` were found. Where they were not, such as in a Flatpak, set the
variables in the table. These are the values in the container image:

```sh
export KFORGE_KICAD_PYTHON=/usr/bin/python3
export KICAD10_SYMBOL_DIR=/usr/share/kicad/symbols  # KICAD11_* on KiCad 11
export KICAD10_FOOTPRINT_DIR=/usr/share/kicad/footprints
export KICAD10_3DMODEL_DIR=/usr/share/kicad/3dmodels
```

### A machine where KiCad has never been opened

Such a machine has no library tables, so `kicad-cli` cannot resolve a
symbol or footprint by library name. Open KiCad once. On a headless
machine, write the two tables instead:

```sh
cfg="$HOME/.config/kicad/10.0"  # 11.0 for KiCad 11
mkdir -p "$cfg"
{
  echo "(sym_lib_table (version 7)"
  for f in /usr/share/kicad/symbols/*.kicad_sym; do
    n=$(basename "$f" .kicad_sym)
    echo "  (lib (name \"$n\")(type \"KiCad\")(uri \"$f\")(options \"\")(descr \"\"))"
  done
  echo ")"
} > "$cfg/sym-lib-table"
{
  echo "(fp_lib_table (version 7)"
  for d in /usr/share/kicad/footprints/*.pretty; do
    n=$(basename "$d" .pretty)
    echo "  (lib (name \"$n\")(type \"KiCad\")(uri \"$d\")(options \"\")(descr \"\"))"
  done
  echo ")"
} > "$cfg/fp-lib-table"
```

## Windows

Not tested. Nothing in kforge is known to be specific to macOS or Linux,
but nobody has run it on Windows. The board commands and the plugin's
hook have only ever run under a POSIX shell. If you try it, set every
variable in the table to where your KiCad 10 install keeps each piece,
run `kforge doctor`, and please report what you find. Windows Subsystem
for Linux with the Linux steps above is more likely to work.

## Java and Freerouting

Only `kforge board route` needs these. A repo made by `kforge new` has a
task that does it all:

```sh
mise install        # Java 25, with Python and uv
mise run setup      # fetch Freerouting, check its digest, run kforge doctor
```

By hand: install a Java 25 runtime, then download
[`freerouting-2.4.1.jar`](https://github.com/freerouting/freerouting/releases/download/v2.4.1/freerouting-2.4.1.jar)
to `~/.cache/kforge/` and check it before you use it:

```sh
echo "251101c3eeac22d7e7dfcf6796603279e5d1000283eb82d8f093780f7afc6aa9  $HOME/.cache/kforge/freerouting-2.4.1.jar" | shasum -a 256 -c -
```

kforge's routing was written against that release. Another version may
route differently or need a different Java.

Freerouting sends usage data and asks GitHub for its latest release
whenever it starts. kforge runs it with neither: it passes `-da`,
Freerouting's switch for the usage data, and points Java's HTTP proxy
at `127.0.0.1:9`, since the release check has no switch. Nothing about
your board leaves the machine.

## Check it

Run `kforge doctor` in a board repo:

```console
$ kforge doctor
OK    board files  sch=qwiic-power.kicad_sch, pcb=qwiic-power.kicad_pcb
OK    kicad-cli    /Applications/KiCad/KiCad.app/Contents/MacOS/kicad-cli
OK    harness sync v...
OK    skidl        SKiDL 2.3.0
OK    symbols      /Applications/KiCad/KiCad.app/Contents/SharedSupport/symbols
OK    footprints   /Applications/KiCad/KiCad.app/Contents/SharedSupport/footprints
OK    3dmodels     /Applications/KiCad/KiCad.app/Contents/SharedSupport/3dmodels
OK    pcbnew       .../Python.framework/Versions/3.9/bin/python3 (pcbnew 10.0.3)
OK    board backend KiCad 10.0.3, pcbnew (SWIG). KiCad 11 drops pcbnew; ...
OK    java         .../temurin-25/bin/java (Java 25)
OK    freerouting  ~/.cache/kforge/freerouting-2.4.1.jar
```

`FAIL` is something the gates need, and doctor exits non-zero. `MISS` is
something only some commands need: it says which, and doctor still
passes, so a repo that only runs gates is not refused.

## KiCad 11

The gates, every `kforge board` command but `board labels`, `kforge
next`, `kforge doctor`, schematic render and `kforge lib` run on KiCad 11 (checked on 11.0.0-rc1 in
`ghcr.io/kicad/kicad:11.0.0-rc1`), on files saved by KiCad 10 or 11.

KiCad 11 removes the pcbnew Python bindings that kforge's board commands
ran in, and edits boards headless over its IPC API (`kicad-cli
api-server`) instead. kforge has moved every board command over but
`board labels`, and keeps every command working on KiCad 10:

- On KiCad 11, kforge talks to the API through kicad-python 0.10 or
  later. That is not on PyPI yet; install the commit kforge is tested
  with: `uv pip install -r .github/kicad-python.txt` from a kicad-forge
  checkout.
- Every board command but `board labels` runs on KiCad 11: `kforge
  doctor` names them (`board sync`, `board unroute`, `board clean`,
  `board route`, `board widen`, `board fixvias`, `board stitch`,
  `board fanout`, `board join` and `board place`, which reads the board
  itself and needs no KiCad at all). `board labels` says it needs KiCad
  10 and stops; run it with KiCad 10 by pointing `KFORGE_KICAD_CLI` and
  `KFORGE_KICAD_PYTHON` at it.
- KiCad 11 saves boards in a format KiCad 10 cannot open.
- On KiCad 11, `board sync` loads footprints through KiCad's own library
  tables (the project's `fp-lib-table` and the global one), which must
  name every library the netlist uses: 11.0's API cannot load a footprint
  from a path.

What differs on KiCad 11:

- **Library variables.** KiCad 11 names its folders `KICAD11_SYMBOL_DIR`,
  `KICAD11_FOOTPRINT_DIR` and `KICAD11_3DMODEL_DIR`. kforge reads either
  KiCad's. When both are set it takes the one of the KiCad whose
  `kicad-cli` it runs, and `kforge doctor` names that one when neither
  is. KiCad 11 keeps its settings and library tables in
  `~/.config/kicad/11.0` (`~/Library/Preferences/kicad/11.0` on macOS):
  on a headless machine write the tables above there.
- **File formats.** KiCad 11 saves a footprint's place on a board as
  `(transform (translate X Y) (rotate R) (scale 1 1))`, a footprint
  library file inside `(kicad_footprint_lib ...)`, and its own board,
  schematic and project versions. None of these opens in KiCad 10, so a
  board saved by 11 stays on 11. kforge reads both forms. `kforge lib
  footprint` and `kforge lib courtyard` write a bare `(footprint ...)`
  stamped at most version 20260206 (KiCad 10's own), so the file opens in
  10 and 11 both; KiCad 10 refuses a newer version number.
- **The silk line rule.** KiCad 11 renames the design rule
  `min_text_thickness` to `min_silk_line_width` and holds every silk line
  to it, not only text. KiCad's own footprints draw silk at 0.12 mm, and a
  house's 0.15 mm legend floor is for characters, so `kforge board rules`
  states the floor as a `.kicad_dru` rule that holds silkscreen text only,
  which KiCad 10 and 11 both read. On a KiCad 10 project it moves
  `min_text_thickness` into that rule; a `min_silk_line_width` that KiCad
  11 already carried across from it is left alone, and `board rules` says
  so: lower it in Board Setup if silk lines need not meet it.
- **DRC wording.** A clearance finding reads `(netclass 'Default'
  clearance ...)` where KiCad 10 wrote `( clearance ...)`. Its key holds
  a digest of that text, so a clearance finding accepted on KiCad 10 is
  reported again on 11 and needs accepting again.

## In CI

The reusable workflow in `.github/workflows/gate.yml` installs KiCad and
kforge on an Ubuntu runner and runs one gate stage. See its header for
how to call it from a board repo.
