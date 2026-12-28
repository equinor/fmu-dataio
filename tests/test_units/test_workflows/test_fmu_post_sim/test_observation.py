"""Test the post-simulation observation table."""

from __future__ import annotations

import sys
from datetime import datetime
from typing import Any

import polars as pl
import pyarrow as pa
import pytest

if sys.version_info[:2] == (3, 11):
    pytest.skip("Post-simulation requires newer ERT", allow_module_level=True)

from fmu.dataio._workflows.fmu_post_sim._observation import (  # noqa: E402
    ObservationType,
    get_ert_observations_table,
)


def _observations(obs_type: ObservationType) -> dict[str, list[Any]]:
    """Observations as the matching step returns them, in a non-standard order."""
    observations: dict[str, list[Any]] = {
        "observation_error": [1.0, 2.0],
        "observation_value": [10.0, 20.0],
        "observation_id": ["0123456789abcdef", "fedcba9876543210"],
    }
    if obs_type == ObservationType.summary:
        observations.update(
            response_key=["FOPR", "FOPR"],
            time=[datetime(2020, 1, 1), datetime(2021, 1, 1)],
        )
    elif obs_type == ObservationType.rft:
        observations.update(
            response_key=["R_A6:2018-01-01:PRESSURE"] * 2,
            property=["PRESSURE"] * 2,
            well=["R_A6"] * 2,
            date=["2018-01-01"] * 2,
            east=[9500.0, 9600.0],
            north=[10500.5, 10500.5],
            tvd=[8400.0, 8400.0],
            zone=["ZONE1", "ZONE1"],
        )
    elif obs_type == ObservationType.breakthrough:
        observations.update(
            response_key=["BREAKTHROUGH:FOPR"] * 2,
            time=[datetime(2020, 1, 1), datetime(2021, 1, 1)],
            threshold=[0.5, 1.0],
        )
    else:
        observations.update(
            response_key=["seismic_observations"] * 2,
            east=[9500.0, 9600.0],
            north=[10500.5, 10500.5],
        )
    return observations


@pytest.mark.parametrize(
    "obs_type, expected_columns",
    [
        (
            ObservationType.summary,
            [
                "observation_id",
                "response_key",
                "time",
                "observation_value",
                "observation_error",
            ],
        ),
        (
            ObservationType.rft,
            [
                "observation_id",
                "response_key",
                "property",
                "well",
                "date",
                "observation_value",
                "observation_error",
                "east",
                "north",
                "tvd",
                "zone",
            ],
        ),
        (
            ObservationType.breakthrough,
            [
                "observation_id",
                "response_key",
                "time",
                "observation_value",
                "observation_error",
                "threshold",
            ],
        ),
        (
            ObservationType.seismic,
            [
                "observation_id",
                "response_key",
                "observation_value",
                "observation_error",
                "east",
                "north",
            ],
        ),
    ],
)
def test_get_ert_observations_table_follows_standard_result(
    obs_type: ObservationType, expected_columns: list[str]
) -> None:
    """Only the standard result columns are kept, in the order of the model."""
    observations = pl.DataFrame(_observations(obs_type)).with_columns(
        expected_zone=pl.lit("ZONE1")
    )

    table = get_ert_observations_table(observations, obs_type, "iter-0")

    assert table is not None
    assert table.column_names == expected_columns
    assert table.schema.field("response_key").type == pa.string()
    assert table["observation_id"].to_pylist() == [
        "0123456789abcdef",
        "fedcba9876543210",
    ]
    assert table["observation_value"].to_pylist() == [10.0, 20.0]


def test_get_ert_observations_table_removes_duplicate_rows() -> None:
    """An observation that is repeated is only exported once."""
    observations = pl.DataFrame(_observations(ObservationType.summary))

    table = get_ert_observations_table(
        pl.concat([observations, observations]), ObservationType.summary, "iter-0"
    )

    assert table is not None
    assert table["observation_id"].to_pylist() == [
        "0123456789abcdef",
        "fedcba9876543210",
    ]


def test_get_ert_observations_table_returns_none_when_missing() -> None:
    """Returns None when the ensemble has no observations of the type."""
    table = get_ert_observations_table(pl.DataFrame(), ObservationType.rft, "iter-0")

    assert table is None


def test_get_ert_observations_table_returns_none_and_warns_when_invalid() -> None:
    """A table that breaks the standard result is not exported, but reported."""
    observations = pl.DataFrame(_observations(ObservationType.rft)).drop("tvd")

    with pytest.warns(
        UserWarning,
        match=r"Not exporting rft observations from ensemble iter-0: "
        r"2 validation error\(s\) .* 'tvd'\): Field required",
    ):
        table = get_ert_observations_table(observations, ObservationType.rft, "iter-0")

    assert table is None
