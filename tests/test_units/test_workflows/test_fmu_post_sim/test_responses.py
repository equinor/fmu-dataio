"""Test the post-simulation response table."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock, patch

import polars as pl
import pyarrow as pa
import pytest

from fmu.dataio._workflows.fmu_post_sim._observation import ObservationType
from fmu.dataio._workflows.fmu_post_sim._responses import get_ert_responses_table

MATCHED_RESPONSES = (
    "fmu.dataio._workflows.fmu_post_sim._responses."
    "_get_matched_observations_and_responses"
)


def _matched_responses(obs_type: ObservationType) -> dict[str, list[Any]]:
    """Responses joined with their observations, as the matching step returns them."""
    matched: dict[str, list[Any]] = {
        "observation_key": ["obs_0", "obs_0"],
        "observation_value": [10.0, 10.0],
        "response_value": [11.0, None],
        "is_active": [True, False],
        "status": ["active", "no_response"],
        "response_key": ["FOPR", "FOPR"],
        "realization": [0, 2],
        "observation_id": ["0123456789abcdef", "0123456789abcdef"],
    }
    if obs_type == ObservationType.rft:
        matched.update(
            response_key=["R_A6:2018-01-01:PRESSURE"] * 2,
            well_connection_cell=[[1, 2, 3], [1, 2, 3]],
        )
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
                "status",
            ],
        ),
        (
            ObservationType.rft,
            [
                "observation_id",
                "realization",
                "response_key",
                "response_value",
                "status",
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

    with patch(MATCHED_RESPONSES, return_value=matched):
        table = get_ert_responses_table(MagicMock(), obs_type)

    assert table is not None
    assert table.column_names == expected_columns
    assert table.schema.field("response_key").type == pa.string()
    assert table["realization"].to_pylist() == [0, 2]
    assert table["response_value"].to_pylist() == [11.0, None]
    assert table["status"].to_pylist() == ["active", "no_response"]


def test_get_ert_responses_table_returns_none_when_missing() -> None:
    """Returns None when the ensemble has no matched responses of the type."""
    with patch(MATCHED_RESPONSES, return_value=pl.DataFrame()):
        table = get_ert_responses_table(MagicMock(), ObservationType.summary)

    assert table is None


def test_get_ert_responses_table_returns_none_and_warns_when_invalid() -> None:
    """A table that breaks the standard result is not exported, but reported."""
    ensemble = MagicMock()
    ensemble.name = "iter-0"
    matched = pl.DataFrame(_matched_responses(ObservationType.rft)).drop(
        "well_connection_cell"
    )

    with (
        patch(MATCHED_RESPONSES, return_value=matched),
        pytest.warns(
            UserWarning,
            match=r"Not exporting rft responses from ensemble iter-0: "
            r"2 validation error\(s\) .* 'well_connection_cell'\): Field required",
        ),
    ):
        table = get_ert_responses_table(ensemble, ObservationType.rft)

    assert table is None


def test_get_ert_responses_table_rejects_unsupported_type() -> None:
    """Response types without a post-simulation standard result are rejected."""
    with pytest.raises(
        ValueError, match="Unsupported post-simulation response type: breakthrough"
    ):
        get_ert_responses_table(MagicMock(), ObservationType.breakthrough)
