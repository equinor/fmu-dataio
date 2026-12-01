"""Test ERT response matching for the post-simulation workflow."""

from __future__ import annotations

import math
from datetime import datetime, timedelta
from unittest.mock import MagicMock

import polars as pl
import pyarrow as pa
import pytest
from ert.config import SummaryConfig

from fmu.dataio._workflows.fmu_post_sim._observation import (
    ObservationType,
    get_ert_observations_table,
)
from fmu.dataio._workflows.fmu_post_sim._responses import (
    _get_matched_observations_and_responses,
    get_available_observation_types,
    get_ert_responses_table,
)


@pytest.fixture
def summary_ensemble() -> MagicMock:
    ensemble = MagicMock()
    config = SummaryConfig(keys=["FOPR"], has_finalized_keys=True)
    observations = pl.DataFrame(
        {
            "response_key": ["FOPR"] * 4,
            "observation_key": ["late", "duplicate", "duplicate", "missing"],
            "time": [datetime(2020, 1, 1) + timedelta(days=d) for d in (2, 0, 0, 1)],
            "observations": [20.0, 10.0, 11.0, 15.0],
            "std": [1.0] * 4,
        }
    )
    ensemble.experiment.response_info = {"summary": {}}
    ensemble.experiment.response_configuration = {"summary": config}
    ensemble.experiment.observations = {"summary": observations}
    ensemble.get_realization_list_with_responses.return_value = [0, 2]

    def load_responses(key: str, realizations: tuple[int, ...]) -> pl.LazyFrame:
        real = realizations[0]
        return pl.DataFrame(
            {
                "response_key": ["FOPR", "FOPR"],
                "time": [datetime(2020, 1, 1), datetime(2020, 1, 3)],
                "values": [10.0 + real, 20.0 + real],
                "realization": [real, real],
            }
        ).lazy()

    ensemble._load_responses_lazy.side_effect = load_responses
    return ensemble


def test_get_available_observation_types_discovers_present_types() -> None:
    """Return supported types found in storage and ignore unknown types."""
    ensemble = MagicMock()
    ensemble.experiment.response_info = {
        "summary": {},
        "rft": {},
        "breakthrough": {},
        "unknown": {},
    }

    assert get_available_observation_types(ensemble) == [
        ObservationType.rft,
        ObservationType.summary,
    ]


def test_get_available_observation_types_empty_when_nothing_stored() -> None:
    """Return an empty list when storage has no response types."""
    ensemble = MagicMock()
    ensemble.experiment.response_info = {}

    assert get_available_observation_types(ensemble) == []


def test_preview_preserves_realization_for_unmatched_observations(
    summary_ensemble: MagicMock,
) -> None:
    matched = _get_matched_observations_and_responses(
        summary_ensemble, ObservationType.summary
    )

    unmatched = matched.filter(pl.col("observation_key") == "missing")
    assert unmatched["realization"].to_list() == [0, 2]
    assert unmatched["response_value"].to_list() == [None, None]
    assert unmatched["is_active"].to_list() == [False, False]


def test_ert_aligned_values_keep_observation_ids(summary_ensemble: MagicMock) -> None:
    """Keep row IDs and realization IDs for matched observations."""
    summary_ensemble.experiment.observations["summary"] = (
        summary_ensemble.experiment.observations["summary"].head(3)
    )
    table = get_ert_responses_table(summary_ensemble, ObservationType.summary)

    assert table is not None
    actual = pl.from_arrow(table).sort("realization", "observation_id")
    assert actual.select("observation_id", "realization", "response_value").to_dict(
        as_series=False
    ) == {
        "observation_id": [0, 1, 2, 0, 1, 2],
        "realization": [0, 0, 0, 2, 2, 2],
        "response_value": [20.0, 10.0, 10.0, 22.0, 12.0, 12.0],
    }
    assert actual["is_active"].to_list() == [True] * 6
    assert actual["qc_error"].to_list() == [None] * 6
    assert table.schema.field("response_key").type == pa.string()
    assert summary_ensemble._load_responses_lazy.call_count == 2
    observations = get_ert_observations_table(summary_ensemble, ObservationType.summary)
    assert observations is not None
    assert observations["observation_id"].to_pylist() == [0, 1, 2]
    assert observations["observation_value"].to_pylist() == [20.0, 10.0, 11.0]


def test_single_realization_retains_unmatched_response(
    summary_ensemble: MagicMock,
) -> None:
    summary_ensemble.get_realization_list_with_responses.return_value = [2]

    table = get_ert_responses_table(summary_ensemble, ObservationType.summary)

    assert table is not None
    assert table["observation_id"].to_pylist() == [0, 1, 2, 3]
    assert table["realization"].to_pylist() == [2, 2, 2, 2]
    assert table["response_value"].to_pylist() == [22.0, 12.0, 12.0, None]
    assert table["is_active"].to_pylist() == [True, True, True, False]
    assert (
        "no response matched observation data: response_key=FOPR"
        in (table["qc_error"].to_pylist()[3])
    )


def test_nan_and_empty_realization_responses(summary_ensemble: MagicMock) -> None:
    def load_responses(key: str, realizations: tuple[int, ...]) -> pl.LazyFrame:
        real = realizations[0]
        frame = pl.DataFrame(
            {
                "response_key": ["FOPR"],
                "time": [datetime(2020, 1, 1)],
                "values": [float("nan")],
                "realization": [real],
            }
        )
        return (frame if real == 0 else frame.head(0)).lazy()

    summary_ensemble._load_responses_lazy.side_effect = load_responses
    table = get_ert_responses_table(summary_ensemble, ObservationType.summary)

    assert table is not None
    rows = table.to_pylist()
    nan_row = next(
        row for row in rows if row["realization"] == 0 and row["observation_id"] == 1
    )
    assert math.isnan(nan_row["response_value"])
    assert nan_row["qc_error"] is None
    assert nan_row["is_active"] is False
    empty_rows = [row for row in rows if row["realization"] == 2]
    assert len(empty_rows) == 4
    assert all(row["response_value"] is None for row in empty_rows)
    assert all(
        "no response matched observation data" in row["qc_error"] for row in empty_rows
    )
    assert all(row["is_active"] is False for row in empty_rows)


def test_missing_response_type_is_not_loaded() -> None:
    """Return None without reading storage when the requested type is absent."""
    ensemble = MagicMock()
    ensemble.experiment.response_configuration = {"summary": SummaryConfig()}

    assert get_ert_responses_table(ensemble, ObservationType.rft) is None
    ensemble._load_responses_lazy.assert_not_called()


def test_unsupported_response_type_is_rejected(summary_ensemble: MagicMock) -> None:
    with pytest.raises(ValueError, match="Unsupported post-simulation response type"):
        get_ert_responses_table(summary_ensemble, ObservationType.seismic)


def test_no_successful_realizations_is_not_loaded(summary_ensemble: MagicMock) -> None:
    """Return None without reading storage when no realization has responses."""
    summary_ensemble.get_realization_list_with_responses.return_value = []

    assert get_ert_responses_table(summary_ensemble, ObservationType.summary) is None
    summary_ensemble._load_responses_lazy.assert_not_called()


@pytest.mark.parametrize("observations", [None, pl.DataFrame()])
def test_no_observations_is_not_loaded(
    summary_ensemble: MagicMock, observations: pl.DataFrame | None
) -> None:
    summary_ensemble.experiment.observations = {"summary": observations}

    assert get_ert_responses_table(summary_ensemble, ObservationType.summary) is None
    summary_ensemble._load_responses_lazy.assert_not_called()


def test_storage_errors_propagate(summary_ensemble: MagicMock) -> None:
    """Let storage read errors reach the caller instead of hiding them."""
    summary_ensemble._load_responses_lazy.side_effect = RuntimeError(
        "Cannot read response data"
    )

    with pytest.raises(RuntimeError, match="Cannot read response data"):
        get_ert_responses_table(summary_ensemble, ObservationType.summary)
