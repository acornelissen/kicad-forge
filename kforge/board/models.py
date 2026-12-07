"""Which of a board's 3D models are on this machine.

`kforge board step` is the last thing run on a board and the first to open
its 3D models. A footprint whose model file is not on disk made it fail
there, after everything else had passed: MRBP v3, 2026-10-15, where KiCad
10.0.3's macOS bundle lacks the models for six stock footprints. So board
step looks for every model before it exports, and board sync says which
are missing as soon as the part is on the board.

This is not a gate. Whether a model is installed is a fact about the
machine, not the board: KiCad's own Docker image carries no 3D library at
all, and a 3D model is not part of a fab package.

A model path usually starts with a variable (${KICAD10_3DMODEL_DIR},
${KIPRJMOD}). It is resolved from the environment first, then KIPRJMOD (the
folder holding the board), then KiCad's stock 3dmodels folder, which every
KICADn_3DMODEL_DIR and KISYS3DMOD stands for. KiCad also keeps variables of
its own in its settings, which kforge does not read: a model under a
variable kforge cannot resolve is left for KiCad to find, and is never
called missing here.

A model named X.wrl is satisfied by X.step or X.stp beside it, and only by
those. board step passes --subst-models, which swaps a .wrl for its STEP
sibling; without one the part is left out of the export. A model named
X.step is not rescued by an X.wrl: KiCad cannot put VRML in a STEP.

A board file can name any variable, so the value of one that is not
KiCad's own is used to look for the file and never printed.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

from kforge.kicad import stock_library_dir
from kforge.model import Design

_VARIABLE = re.compile(r"\$\{([^}]*)\}|\$\(([^)]*)\)")
_STOCK_VARIABLE = re.compile(r"KICAD\d*_3DMODEL_DIR|KISYS3DMOD")
_STEP_SUFFIXES = (".step", ".stp")


@dataclass(frozen=True)
class MissingModel:
    path: str  # as the footprint writes it
    refs: tuple[str, ...]  # the fitted parts that use it
    looked: str  # where kforge looked, fit to print

    def line(self, named: int = 4) -> str:
        more = f" and {len(self.refs) - named} more" if len(self.refs) > named else ""
        return f"{self.path} ({', '.join(self.refs[:named])}{more})"


@dataclass(frozen=True)
class ModelCheck:
    missing: tuple[MissingModel, ...]  # looked for and not there
    # A stock model is named and KiCad's 3D library is not installed here.
    no_library: bool
    checked: int  # distinct models looked for


class _Unknown(Exception):
    """A variable kforge cannot resolve: KiCad's settings may hold it."""


class _NoLibrary(Exception):
    pass


def fitted_with_models(design: Design):
    """The parts a STEP export needs a body for: it exports with --no-dnp."""
    return [p for p in design.parts.values() if p.models and not p.dnp]


def _variable(name: str, project: Path) -> str:
    value = os.environ.get(name)
    stock = bool(_STOCK_VARIABLE.fullmatch(name))
    if not value and name == "KIPRJMOD":
        return str(project)
    if not value and stock:
        found = stock_library_dir("3dmodels")
        value = str(found) if found is not None else ""
    if stock and not (value and Path(value).is_dir()):
        raise _NoLibrary
    if not value:
        raise _Unknown
    return value


def _resolve(path: str, project: Path) -> Path:
    expanded = _VARIABLE.sub(
        lambda m: _variable(m.group(1) or m.group(2), project), path
    )
    p = Path(expanded)
    return p if p.is_absolute() else project / p


def _present(path: Path) -> bool:
    if path.suffix.lower() == ".wrl":
        return any(
            path.with_suffix(s).is_file() or path.with_suffix(s.upper()).is_file()
            for s in _STEP_SUFFIXES
        )
    return path.is_file()


def _printable(path: str, looked: Path) -> str:
    """The resolved path when every variable in it is KiCad's own; the path
    as written otherwise."""
    names = [m.group(1) or m.group(2) for m in _VARIABLE.finditer(path)]
    if all(n == "KIPRJMOD" or _STOCK_VARIABLE.fullmatch(n) for n in names):
        where = str(looked)
    else:
        where = f"{path}, as the environment sets its variables"
    if looked.suffix.lower() == ".wrl":
        return f"a .step or .stp beside {where}"
    return where


def check_model_files(design: Design, project: Path) -> ModelCheck:
    """Look for every model a fitted part on `design` names. `project` is
    the folder holding the board, which ${KIPRJMOD} and a relative path
    mean."""
    users: dict[str, list[str]] = {}
    for part in fitted_with_models(design):
        for model in part.models:
            users.setdefault(model.path, []).append(part.ref)

    missing, no_library, checked = [], False, 0
    for path in sorted(users):
        try:
            looked = _resolve(path, project)
        except _NoLibrary:
            no_library = True
            continue
        except _Unknown:
            continue
        checked += 1
        if not _present(looked):
            refs = tuple(sorted(set(users[path])))
            missing.append(MissingModel(path, refs, _printable(path, looked)))
    return ModelCheck(tuple(missing), no_library, checked)
