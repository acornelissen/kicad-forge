import io
import os
import shutil
import subprocess
import tarfile
import tempfile
from pathlib import Path

import pytest

from kforge import ForgeError


@pytest.fixture(autouse=True)
def _no_distributor_keys(monkeypatch):
    """No test reaches Mouser or DigiKey with credentials from the
    developer's shell: a test that wants them sets them, or injects a fetch."""
    for name in ("MOUSER_API_KEY", "DIGIKEY_CLIENT_ID", "DIGIKEY_CLIENT_SECRET"):
        monkeypatch.delenv(name, raising=False)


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


def _have_pcbnew() -> bool:
    """Whether a Python with pcbnew is on this machine. KiCad 11 ships none."""
    try:
        from kforge.board import kicad_python
    except ImportError:
        return False
    try:
        exe = kicad_python()
    except ForgeError:
        return False
    try:
        with tempfile.TemporaryDirectory(prefix="kforge-python-") as empty:
            r = subprocess.run(
                [exe, "-c", "import pcbnew"],
                capture_output=True,
                check=False,
                timeout=60,
                cwd=empty,
            )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return r.returncode == 0


def _have_ipc() -> bool:
    """Whether board steps here go over KiCad 11's IPC API: a kicad-cli of
    KiCad 11 or later, and kicad-python to talk to it."""
    import importlib.util

    from kforge.kicad import kicad_major

    major = kicad_major()
    return (
        major is not None
        and major >= 11
        and importlib.util.find_spec("kipy") is not None
    )


def pytest_collection_modifyitems(config, items):
    skip_corpus = pytest.mark.skip(reason="set KFORGE_CORPUS to an IDEN45 checkout")
    skip_kicad = pytest.mark.skip(reason="kicad-cli not present")
    skip_pcbnew = pytest.mark.skip(reason="no Python with KiCad's pcbnew found")
    skip_icarus = pytest.mark.skip(
        reason="set KFORGE_ICARUS_CORPUS to an ICARUS checkout"
    )
    skip_ipc = pytest.mark.skip(reason="needs KiCad 11 and kicad-python")
    have_pcbnew = _have_pcbnew() if any("pcbnew" in i.keywords for i in items) else True
    have_ipc = _have_ipc() if any("ipc" in i.keywords for i in items) else True
    for item in items:
        if "corpus" in item.keywords and not CORPUS.exists():
            item.add_marker(skip_corpus)
        if "kicad" in item.keywords and not _have_kicad():
            item.add_marker(skip_kicad)
        if "pcbnew" in item.keywords and not have_pcbnew:
            item.add_marker(skip_pcbnew)
        if "ipc" in item.keywords and not have_ipc:
            item.add_marker(skip_ipc)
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


# The L45 board the l45 tests measured against pcbnew: IDEN45's v4.1 after
# its vias moved out of most SMD pads (2026-08-14). Rev 4.3 and 4.4 rebuilt
# the board, so the corpus checkout's own copy no longer holds those counts.
L45_COMMIT = "68c943c"


@pytest.fixture(scope="session")
def l45(tmp_path_factory) -> Path:
    """L45's v4 folder as it was at L45_COMMIT, taken from the corpus
    checkout's history. Skips when the checkout lacks that commit."""
    if not CORPUS.is_dir():
        pytest.skip("set KFORGE_CORPUS to an IDEN45 checkout")
    folder = L45.relative_to(CORPUS).as_posix()
    tree = tmp_path_factory.mktemp("l45")
    archive = subprocess.run(
        ["git", "-C", str(CORPUS), "archive", L45_COMMIT, folder],
        capture_output=True, check=False,
    )  # fmt: skip
    if archive.returncode != 0:
        pytest.skip(f"the IDEN45 checkout has no commit {L45_COMMIT}")
    with tarfile.open(fileobj=io.BytesIO(archive.stdout)) as tar:
        tar.extractall(tree, filter="data")
    return tree / folder


@pytest.fixture
def icarus() -> Path:
    return ICARUS


@pytest.fixture
def stock_footprints() -> Path:
    """KiCad's own footprint folder, found as kforge finds it."""
    from kforge.board import BUNDLED_FOOTPRINTS
    from kforge.kicad import library_dir

    return Path(library_dir("footprints") or BUNDLED_FOOTPRINTS)


def _dyadink_checkout(variable: str) -> Path:
    value = os.environ.get(variable)
    if not value:
        pytest.skip(f"set {variable} to the matching dyad.ink checkout")
    root = Path(value)
    if not (root / "hardware/main/main.kicad_pcb").is_file():
        pytest.fail(f"{variable} must point to a dyad.ink repository root: {root}")
    return root


@pytest.fixture(scope="session")
def dyadink_a() -> Path:
    return _dyadink_checkout("KFORGE_DYADINK_A")


@pytest.fixture(scope="session")
def dyadink_b() -> Path:
    return _dyadink_checkout("KFORGE_DYADINK_B")
