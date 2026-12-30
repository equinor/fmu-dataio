"""Test the post-simulation response table."""

from __future__ import annotations

import sys
from datetime import datetime
from typing import Any

import polars as pl
import pyarrow as pa
import pytest

if sys.version_info[:2] == (3, 11):
    pytest.skip("Post-simulation requires newer ERT", allow_module_level=True)

from fmu.dataio._workflows.fmu_post_sim._observation import ObservationType  # noqa: E402
from fmu.dataio._workflows.fmu_post_sim._responses import (  # noqa: E402
    get_ert_responses_table,
)


def _matched_responses(obs_type: ObservationType) -> dict[str, list[Any]]:
    """Responses joined with their observations, as the matching step returns them."""
    matched: dict[str, list[Any]] = {
        "observation_key": ["obs_0", "obs_0"],
        "observation_value": [10.0, 10.0],
        "response_value": [11.0, None],
        "error": [None, "no_response"],
        "response_key": ["FOPR", "FOPR"],
        "realization": [0, 2],
        "observation_id": ["0123456789abcdef", "0123456789abcdef"],
    }
    if obs_type == ObservationType.rft:
        matched.update(
            response_key=["R_A6:2018-01-01:PRESSURE"] * 2,
            well_connection_cell=[[1, 2, 3], [1, 2, 3]],
        )
    else:
        matched["time"] = [datetime(2020, 1, 1), datetime(2020, 1, 1)]
    return matched


@pytest.mark.parametrize(
    "obs_type, expected_columns",
    [
        (
            ObservationType.summary,
            [
                "observation_id",
                "realization",
                "response_key",
                "response_value",
                "error",
                "time",
            ],
        ),
        (
            ObservationType.rft,
            [
                "observation_id",
                "realization",
                "response_key",
                "response_value",
                "error",
                "well_connection_cell",
            ],
        ),
    ],
)
def test_get_ert_responses_table_follows_standard_result(
    obs_type: ObservationType, expected_columns: list[str]
) -> None:
    """Only the standard result columns are kept, in the order of the model."""
    matched = pl.DataFrame(_matched_responses(obs_type))

    table = get_ert_responses_table(matched, obs_type)

    assert table is not None
    assert table.column_names == expected_columns
    assert table.schema.field("response_key").type == pa.string()
    assert table["realization"].to_pylist() == [0, 2]
    assert table["response_value"].to_pylist() == [11.0, None]
    assert table["error"].to_pylist() == [None, "no_response"]


def test_get_ert_responses_table_returns_none_when_missing() -> None:
    """Returns None when the ensemble has no matched responses of the type."""
    table = get_ert_responses_table(pl.DataFrame(), ObservationType.summary)

    assert table is None


@pytest.mark.parametrize("obs_type", [ObservationType.summary, ObservationType.rft])
def test_get_ert_responses_table_keeps_rows_with_invalid_values(
    obs_type: ObservationType,
) -> None:
    """One invalid row must not prevent other responses from being exported."""
    data = _matched_responses(obs_type)
    data["response_key"][1] = None
    matched = pl.DataFrame(data)

    table = get_ert_responses_table(matched, obs_type)

    assert table is not None
    assert table["response_key"].to_pylist() == data["response_key"]
    assert table["realization"].to_pylist() == [0, 2]


def test_get_ert_responses_table_rejects_unsupported_type() -> None:
    """Response types without a post-simulation standard result are rejected."""
    with pytest.raises(
        ValueError, match="Unsupported post-simulation response type: breakthrough"
    ):
        get_ert_responses_table(pl.DataFrame(), ObservationType.breakthrough)
