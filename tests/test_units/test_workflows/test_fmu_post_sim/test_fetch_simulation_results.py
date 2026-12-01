"""Test helpers that turn ERT observations and responses into standard tables."""

from __future__ import annotations

from datetime import datetime
from unittest.mock import MagicMock

import polars as pl
import pytest
from ert.config import SummaryConfig

from fmu.dataio._workflows.fmu_post_sim import fetch_simulation_results
from fmu.dataio._workflows.fmu_post_sim.fetch_simulation_results import (
    ObservationType,
    _add_is_active_column,
    _add_observation_ids,
    _add_status_column,
    _create_observation_table,
    _get_matched_observations_and_responses,
    _rename_ert_columns,
    add_observation_id_hash,
    get_available_observation_types,
    simulation,
)


@pytest.mark.parametrize(
    "response_info, expected",
    [
        (
            {"summary": {}, "rft": {}, "breakthrough": {}, "gen_data": {}},
            [ObservationType.rft, ObservationType.summary],
        ),
        ({}, []),
    ],
)
def test_get_available_observation_types_returns_supported_types(
    response_info: dict[str, dict], expected: list[ObservationType]
) -> None:
    """Only the supported response types found in storage are returned."""
    ensemble = MagicMock()
    ensemble.experiment.response_info = response_info

    assert get_available_observation_types(ensemble) == expected


def test_observation_ids_identify_observations_by_response_key_and_index() -> None:
    """IDs depend on the response key and index columns, not on row order or name."""
    response_config = SummaryConfig(keys=["FOPR"])
    obs_df = pl.DataFrame(
        {
            "response_key": ["FOPR", "FOPR"],
            "time": [datetime(2020, 1, 1), datetime(2021, 1, 1)],
            "observation_key": ["FOPR_1", "FOPR_2"],
        }
    )
    reordered_df = obs_df.reverse().with_columns(observation_key=pl.lit("renamed"))

    ids = add_observation_id_hash(_add_observation_ids(obs_df, response_config))
    reordered_ids = add_observation_id_hash(
        _add_observation_ids(reordered_df, response_config)
    )

    assert ids["observation_id"].n_unique() == 2
    assert (
        ids["observation_id"].to_list()
        == reordered_ids["observation_id"].reverse().to_list()
    )


def test_add_observation_id_hash_replaces_ids_with_short_hash() -> None:
    """The same ID text always becomes the same short hash."""
    df = pl.DataFrame({"observation_id": ["a", "b", "a"]})

    hashed = add_observation_id_hash(df)

    # The first 16 hex characters of the SHA-256 digest of "a".
    assert hashed["observation_id"][0] == "ca978112ca1bbdca"
    assert hashed["observation_id"][2] == hashed["observation_id"][0]
    assert hashed["observation_id"][1] != hashed["observation_id"][0]


def test_add_observation_id_hash_requires_observation_id_column() -> None:
    """A frame without observation IDs is rejected."""
    with pytest.raises(ValueError, match="must contain an 'observation_id' column"):
        add_observation_id_hash(pl.DataFrame({"response_key": ["FOPR"]}))


def test_add_observation_id_hash_rejects_colliding_hashes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Different observations must not end up with the same shortened hash."""
    # A single hex character only allows 16 distinct hashes.
    monkeypatch.setattr(fetch_simulation_results, "_OBSERVATION_ID_HASH_LENGTH", 1)
    df = pl.DataFrame({"observation_id": [f"obs_{i}" for i in range(17)]})

    with pytest.raises(ValueError, match="same shortened hash"):
        add_observation_id_hash(df)


def test_rename_ert_columns_uses_standard_names() -> None:
    """ERT's column names are renamed, and absent ones are ignored."""
    df = pl.DataFrame({"response_key": ["FOPR"], "observations": [1.0], "std": [0.1]})

    renamed = _rename_ert_columns(df)

    assert renamed.columns == ["response_key", "observation_value", "observation_error"]


def test_rename_ert_columns_rejects_names_missing_from_models(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A rename target that is not a standard result field is rejected."""
    monkeypatch.setitem(
        fetch_simulation_results._ERT_TO_STANDARD_COLUMNS, "std", "not_a_field"
    )

    with pytest.raises(ValueError, match="not_a_field"):
        _rename_ert_columns(pl.DataFrame({"std": [0.1]}))


def test_create_observation_table_rft_as_expected() -> None:
    """RFT observations are transformed to the expected schema fields."""
    obs_df = pl.DataFrame(
        {
            "response_key": ["R_A6:2018-01-01:PRESSURE"],
            "observation_key": ["rft_obs"],
            "observations": [250.0],
            "std": [10.0],
            "radius": [2000.0],
        }
    )

    df = _create_observation_table(obs_df, ObservationType.rft)

    assert set(df.columns) == {
        "response_key",
        "observation_value",
        "observation_error",
        "property",
    }
    assert df["property"].to_list() == ["PRESSURE"]


def test_create_observation_table_keeps_existing_property() -> None:
    """Existing property values are preserved when already present."""
    obs_df = pl.DataFrame(
        {
            "response_key": ["R_A6:2018-01-01:SWAT"],
            "property": ["SWAT"],
            "observations": [0.3],
            "std": [0.05],
        }
    )

    df = _create_observation_table(obs_df, ObservationType.rft)

    assert df["property"].to_list() == ["SWAT"]


def test_create_observation_table_summary_does_not_add_property() -> None:
    """Summary observations do not derive a property column from response_key."""
    obs_df = pl.DataFrame(
        {
            "response_key": ["FOPR"],
            "observation_key": ["FOPR_1"],
            "observations": [3000.0],
            "std": [100.0],
            "radius": [2000.0],
        }
    )

    df = _create_observation_table(obs_df, ObservationType.summary)

    assert set(df.columns) == {"response_key", "observation_value", "observation_error"}


def test_add_status_column_summary() -> None:
    """A summary response is active only when it has a finite value."""
    matched = pl.DataFrame({"response_value": [1.0, None, float("nan")]})

    df = _add_is_active_column(_add_status_column(matched, ObservationType.summary))

    assert df["status"].to_list() == ["active", "no_response", "no_response"]
    assert df["is_active"].to_list() == [True, False, False]


def test_add_status_column_rft() -> None:
    """An RFT response also needs a grid cell in the zone of the observation."""
    matched = pl.DataFrame(
        {
            "response_value": [1.0, None, None, 2.0, 3.0],
            "well_connection_cell": [[1, 1, 1], [1, 2, 1], None, [1, 4, 1], [1, 5, 1]],
            "expected_zone": ["ZONE1", "ZONE1", "ZONE1", "ZONE1", None],
            "actual_zones": [["ZONE1"], ["ZONE1"], None, ["ZONE2"], ["ZONE2"]],
        },
        schema_overrides={"well_connection_cell": pl.Array(pl.Int64, 3)},
    )

    df = _add_is_active_column(_add_status_column(matched, ObservationType.rft))

    assert df["status"].to_list() == [
        "active",
        "no_response",
        "not_in_grid",
        "invalid_zone",
        "active",
    ]
    assert df["is_active"].to_list() == [True, False, False, False, True]


@pytest.mark.parametrize(
    "observations, response_configuration",
    [
        ({}, {"summary": SummaryConfig(keys=["FOPR"])}),
        ({"summary": pl.DataFrame()}, {"summary": SummaryConfig(keys=["FOPR"])}),
        ({"summary": pl.DataFrame({"response_key": ["FOPR"]})}, {}),
    ],
    ids=["no_observations", "empty_observations", "no_response_configuration"],
)
def test_get_matched_observations_and_responses_is_empty_when_type_is_missing(
    observations: dict[str, pl.DataFrame],
    response_configuration: dict[str, SummaryConfig],
) -> None:
    """An ensemble without the requested type gives an empty frame."""
    ensemble = MagicMock()
    ensemble.experiment.observations = observations
    ensemble.experiment.response_configuration = response_configuration

    matched = _get_matched_observations_and_responses(
        ensemble, ObservationType.summary, simulation=simulation.response
    )

    assert matched.is_empty()
    ensemble.get_realization_list_with_responses.assert_not_called()
