"""Test helpers that turn ERT observations and responses into standard tables."""

from __future__ import annotations

import hashlib
import logging
import sys
from datetime import datetime
from unittest.mock import MagicMock

import polars as pl
import pytest
from ert.config import RFTConfig, SummaryConfig
from fmu.datamodels.standard_results.ert_observations_rft import (
    ErtObservationsRftResultRow,
)
from fmu.datamodels.standard_results.ert_observations_summary import (
    ErtObservationsSummaryResultRow,
)
from fmu.datamodels.standard_results.ert_responses_rft import ErtResponsesRftResultRow
from fmu.datamodels.standard_results.ert_responses_summary import (
    ErtResponsesSummaryResultRow,
)

if sys.version_info[:2] == (3, 11):
    pytest.skip("Post-simulation requires newer ERT", allow_module_level=True)

from fmu.dataio._workflows.fmu_post_sim import fetch_simulation_results  # noqa: E402
from fmu.dataio._workflows.fmu_post_sim.fetch_simulation_results import (  # noqa: E402
    ObservationType,
    _add_error_column,
    _create_observation_table,
    _get_matched_observations_and_responses,
    _observation_id_expr,
    add_observation_id_hash,
    get_available_observation_types,
)


@pytest.mark.parametrize(
    "observations, expected",
    [
        (
            {
                "summary": {},
                "rft": {},
                "breakthrough": {},
                "seismic": {},
                "gen_data": {},
            },
            list(ObservationType),
        ),
        ({}, []),
    ],
)
def test_get_available_observation_types_returns_supported_types(
    observations: dict[str, dict], expected: list[ObservationType]
) -> None:
    """Only supported observation types found in storage are returned."""
    ensemble = MagicMock()
    ensemble.experiment.observations = observations

    assert get_available_observation_types(ensemble) == expected


@pytest.mark.parametrize(
    ("obs_type", "columns"),
    [
        (ObservationType.breakthrough, {"threshold": [0.5]}),
        (ObservationType.seismic, {"east": [1.0], "north": [2.0]}),
    ],
)
def test_observation_only_types_do_not_attempt_response_matching(
    obs_type: ObservationType, columns: dict[str, list[float]]
) -> None:
    ensemble = MagicMock()
    ensemble.experiment.observations = {
        obs_type.value: pl.DataFrame({"response_key": ["key"], **columns})
    }
    ensemble.experiment.response_configuration = {obs_type.value: MagicMock()}

    observations, responses = _get_matched_observations_and_responses(
        ensemble, obs_type
    )

    assert observations.height == 1
    assert observations["observation_id"][0]
    assert responses.is_empty()
    ensemble.get_realization_list_with_responses.assert_not_called()


def test_observation_ids_identify_observations_by_response_key_and_index() -> None:
    """IDs depend on the response key and index columns, not on row order or name."""
    obs_df = pl.DataFrame(
        {
            "response_key": ["FOPR", "FOPR"],
            "time": [datetime(2020, 1, 1), datetime(2021, 1, 1)],
            "observation_key": ["FOPR_1", "FOPR_2"],
        }
    )
    reordered_df = obs_df.reverse().with_columns(observation_key=pl.lit("renamed"))

    ids = add_observation_id_hash(obs_df, ObservationType.summary)
    reordered_ids = add_observation_id_hash(reordered_df, ObservationType.summary)

    assert ids["observation_id"].n_unique() == 2
    assert (
        ids["observation_id"].to_list()
        == reordered_ids["observation_id"].reverse().to_list()
    )


@pytest.mark.parametrize(
    "obs_type, response_config, observations",
    [
        (
            ObservationType.summary,
            SummaryConfig(keys=["FOPR"]),
            {"response_key": ["FOPR"], "time": [datetime(2020, 1, 1)]},
        ),
        (
            ObservationType.rft,
            RFTConfig(),
            {
                "response_key": ["R_A6:2018-01-01:PRESSURE"] * 2,
                "east": [9500.0, 9600.0],
                "north": [10500.5, 10500.5],
                "tvd": [8400.0, 8400.0],
                "zone": ["ZONE1", None],
            },
        ),
    ],
)
def test_observation_ids_match_ert_index_expression(
    obs_type: ObservationType,
    response_config: SummaryConfig | RFTConfig,
    observations: dict[str, list],
) -> None:
    """IDs remain compatible with ERT's index formatting, including null values."""
    obs_df = pl.DataFrame(observations)
    expected = obs_df.select(
        pl.concat_str(
            "response_key", response_config.index_column_expr(), separator=", "
        ).alias("observation_id")
    )

    assert obs_df.select(observation_id=_observation_id_expr(obs_type))[
        "observation_id"
    ].equals(expected["observation_id"])


def test_add_observation_id_hash_creates_ids_from_index_columns() -> None:
    """The hash uses all index columns and does not require an existing ID."""
    df = pl.DataFrame({"response_key": ["FOPR", "FOPR", None], "time": [None] * 3})

    hashed = add_observation_id_hash(df, ObservationType.summary)

    expected = [
        hashlib.sha256(value.encode("utf-8")).hexdigest()[:16]
        for value in ("FOPR, None", "FOPR, None", "None, None")
    ]
    assert hashed["observation_id"].to_list() == expected


def test_ert_column_mapping_targets_standard_result_fields() -> None:
    """Every mapped name must be present in the appropriate row models."""
    mapping = fetch_simulation_results._ERT_TO_STANDARD_COLUMNS
    observation_fields = {mapping["observations"], mapping["std"]}
    response_fields = {mapping["values"]}

    for model in (ErtObservationsRftResultRow, ErtObservationsSummaryResultRow):
        assert observation_fields <= model.model_fields.keys()
    for model in (ErtResponsesRftResultRow, ErtResponsesSummaryResultRow):
        assert response_fields <= model.model_fields.keys()
    assert set(mapping) == {"observations", "std", "values"}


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


def test_add_error_column_summary() -> None:
    """Non-finite or missing summary responses have a no_response error."""
    matched = pl.DataFrame(
        {"response_value": [1.0, None, float("nan"), float("inf"), float("-inf")]}
    )

    df = _add_error_column(matched, ObservationType.summary)

    assert df.columns == ["response_value", "error"]
    assert df["error"].to_list() == [
        None,
        "no_response",
        "no_response",
        "no_response",
        "no_response",
    ]


def test_add_error_column_rft() -> None:
    """An RFT response also needs a grid cell in the zone of the observation."""
    matched = pl.DataFrame(
        {
            "response_value": [1.0, None, None, 2.0, 3.0, None],
            "well_connection_cell": [
                [1, 1, 1],
                [1, 2, 1],
                None,
                [1, 4, 1],
                [1, 5, 1],
                [1, 6, 1],
            ],
            "expected_zone": ["ZONE1", "ZONE1", "ZONE1", "ZONE1", None, "ZONE1"],
            "actual_zones": [
                ["ZONE1"],
                ["ZONE1"],
                ["ZONE2"],
                ["ZONE2"],
                ["ZONE2"],
                ["ZONE2"],
            ],
        },
        schema_overrides={"well_connection_cell": pl.Array(pl.Int64, 3)},
    )

    df = _add_error_column(matched, ObservationType.rft)

    assert df.columns == [*matched.columns, "error"]
    assert df["error"].to_list() == [
        None,
        "no_response",
        "not_in_grid",
        "invalid_zone",
        None,
        "invalid_zone",
    ]


@pytest.mark.parametrize(
    "observations, response_configuration",
    [
        ({}, {"summary": SummaryConfig(keys=["FOPR"])}),
        ({"summary": pl.DataFrame()}, {"summary": SummaryConfig(keys=["FOPR"])}),
        (
            {
                "summary": pl.DataFrame(
                    {"response_key": ["FOPR"], "time": [datetime(2020, 1, 1)]}
                )
            },
            {},
        ),
    ],
    ids=["no_observations", "empty_observations", "no_response_configuration"],
)
def test_get_matched_observations_and_responses_is_empty_when_type_is_missing(
    observations: dict[str, pl.DataFrame],
    response_configuration: dict[str, SummaryConfig],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Missing responses do not prevent observations from being returned."""
    ensemble = MagicMock()
    ensemble.experiment.observations = observations
    ensemble.experiment.response_configuration = response_configuration

    obs, responses = _get_matched_observations_and_responses(
        ensemble, ObservationType.summary
    )

    assert obs.is_empty() == (not observations or observations["summary"].is_empty())
    assert responses.is_empty()
    warning = (
        "No summary observations found in ensemble"
        if obs.is_empty()
        else "No response configuration found for summary observations in ensemble"
    )
    assert any(
        record.message == warning and record.levelno == logging.WARNING
        for record in caplog.records
    )
    ensemble.get_realization_list_with_responses.assert_not_called()
