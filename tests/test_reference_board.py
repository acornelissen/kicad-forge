"""kforge's verdicts on the public reference board, dyad.ink, as reviewed.

See tests/reference_board.py. Skips unless KFORGE_DYADINK_B names a
dyad.ink checkout; fails on one at a commit other than the snapshot's,
since the snapshot says nothing about another revision.
"""

import pytest

from tests.reference_board import NOT_COMPARED, head, load, verdicts

pytestmark = [pytest.mark.kicad, pytest.mark.reference]

SNAP = load()


@pytest.fixture(scope="module")
def repo(dyadink_b):
    path = dyadink_b.resolve()
    at = head(path)
    assert at == SNAP["commit"], (
        f"{path} is at {at}, the snapshot at {SNAP['commit']}: check out the "
        "snapshot's commit, or move the snapshot with tests/reference_board.py "
        "--update after reviewing what changed"
    )
    return path


@pytest.mark.parametrize("board", sorted(SNAP["boards"]))
def test_gate_verdicts_match_the_reviewed_snapshot(repo, board):
    want = SNAP["boards"][board]
    got = verdicts(repo, board)
    changed = {
        gate: {"snapshot": want.get(gate), "now": got.get(gate)}
        for gate in sorted(set(want) | set(got))
        if want.get(gate) != got.get(gate)
    }
    assert not changed, (
        f"kforge's verdicts on dyad.ink's {board} board changed. Review each, "
        "then rewrite the snapshot with tests/reference_board.py --update:\n"
        + "\n".join(f"  {g}: {d}" for g, d in changed.items())
    )


def test_the_snapshot_leaves_out_only_gates_that_follow_something_else():
    for board in SNAP["boards"].values():
        assert not set(board) & set(NOT_COMPARED)
