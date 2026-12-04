"""Regression test for the level-submission flag contract ordering.

``_validate_flag`` must check the ``level_no >= 3`` kind contract FIRST, so a
flags payload on a level-artifact stage reports the kind error, never a field
error (the router gates kind per level; the ordering keeps the error honest
for future callers). This backs the §9.1 flag-contract checklist item.

The kind-contract guard runs before every field check and before any session
use, so these tests pass ``s=None``: the function must raise before touching
the session in every case asserted here, which also proves the ordering.
"""

import pytest
from app.errors import ApiError
from app.level_submission import FlagIn, _validate_flag


def _flag() -> FlagIn:
    # Every field is invalid on purpose: title too short, unknown category,
    # description far below the 20-character floor. If the kind contract did
    # not run first, these field checks would raise instead of it.
    return FlagIn(title="ab", category="not-a-category", description="short")


def test_level3_kind_contract_wins_over_field_errors():
    with pytest.raises(ApiError) as err:
        _validate_flag(None, _flag(), 3, "cv", {})
    assert err.value.code == "SUBMISSION_INVALID"
    assert err.value.details == {"flags": "Levels 3 and 4 submit artifacts, not flags."}


def test_level4_kind_contract_wins_over_field_errors():
    flag = FlagIn(title="A perfectly valid title", description="x" * 25, category="not-a-category")
    with pytest.raises(ApiError) as err:
        _validate_flag(None, flag, 4, "cv", {})
    assert err.value.code == "SUBMISSION_INVALID"
    assert err.value.details == {"flags": "Levels 3 and 4 submit artifacts, not flags."}


def test_level2_field_checks_run_after_the_contract():
    # The same invalid flag at level 2 passes the kind contract and fails on
    # the title field check instead, proving the field checks still run when
    # the contract does not fire.
    with pytest.raises(ApiError) as err:
        _validate_flag(None, _flag(), 2, "cv", {})
    assert err.value.code == "SUBMISSION_INVALID"
    assert "title" in err.value.details
