import os
import shutil
from pathlib import Path

import pytest

# The reference boards live in their own repos. Point these at checkouts to
# run the tests marked `corpus` and `icarus_corpus`; unset, those tests skip.
# No default: a path that exists on one machine is no use on another.
_ABSENT = Path("/kforge-reference-board-checkout-not-set")
CORPUS = Path(os.environ.get("KFORGE_CORPUS") or _ABSENT)
T45 = CORPUS / "KiCAD files/T45 Enlarger Timer/v6"
T45_V5 = CORPUS / "KiCAD files/T45 Enlarger Timer/v5/EnlargerTimerv5.0.kicad_pcb"
L45 = CORPUS / "KiCAD files/L45 LED Light Source/v4"
ICARUS = Path(os.environ.get("KFORGE_ICARUS_CORPUS") or _ABSENT)
BUNDLED_CLI = "/Applications/KiCad/KiCad.app/Contents/MacOS/kicad-cli"


def _have_kicad() -> bool:
    return bool(
        os.environ.get("KFORGE_KICAD_CLI")
        or shutil.which("kicad-cli")
        or os.path.exists(BUNDLED_CLI)
    )


def pytest_collection_modifyitems(config, items):
    skip_corpus = pytest.mark.skip(reason="set KFORGE_CORPUS to an IDEN45 checkout")
    skip_kicad = pytest.mark.skip(reason="kicad-cli not present")
    skip_icarus = pytest.mark.skip(
        reason="set KFORGE_ICARUS_CORPUS to an ICARUS checkout"
    )
    for item in items:
        if "corpus" in item.keywords and not CORPUS.exists():
            item.add_marker(skip_corpus)
        if "kicad" in item.keywords and not _have_kicad():
            item.add_marker(skip_kicad)
        if "icarus_corpus" in item.keywords and not ICARUS.exists():
            item.add_marker(skip_icarus)


@pytest.fixture
def corpus() -> Path:
    return CORPUS


@pytest.fixture
def t45(corpus) -> Path:
    return T45


@pytest.fixture
def t45_v5(corpus) -> Path:
    """The previous T45 revision, for revision-to-revision comparisons. The
    `corpus` marker only promises the corpus checkout exists, not that any
    particular older revision was kept in it - skip rather than fail."""
    if not T45_V5.exists():
        pytest.skip(f"T45 v5 revision not present at {T45_V5}")
    return T45_V5


@pytest.fixture
def l45(corpus) -> Path:
    return L45


@pytest.fixture
def icarus() -> Path:
    return ICARUS
