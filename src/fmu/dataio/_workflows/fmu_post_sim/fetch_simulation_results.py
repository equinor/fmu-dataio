from __future__ import annotations

import hashlib
import logging
from enum import StrEnum
from typing import TYPE_CHECKING, Final

import polars as pl

if TYPE_CHECKING:
    from ert.storage import Ensemble as ErtEnsemble
    from ert.storage.match import MatchConfig

logger: Final = logging.getLogger(__name__)

# 16 hex characters keep 64 bits of the digest: short to read, while collisions
# stay negligible even for millions of observations.
_OBSERVATION_ID_HASH_LENGTH = 16

# ERT's storage column names and the fmu-datamodels row model fields they become.
_ERT_TO_STANDARD_COLUMNS: Final = {
    "values": "response_value",
    "observations": "observation_value",
    "std": "observation_error",
}
# ERT's storage columns that are not part of the standard observation tables.
_ERT_OBSERVATION_COLUMNS_TO_DROP: Final = ("observation_key", "radius", "boundary_id")


class ObservationType(StrEnum):
    rft = "rft"
    summary = "summary"
    breakthrough = "breakthrough"
    seismic = "seismic"


OBSERVATION_INDEX_COLUMNS = {
    ObservationType.rft: ["response_key", "east", "north", "tvd", "zone"],
    ObservationType.summary: ["response_key", "time"],
    ObservationType.breakthrough: ["response_key", "threshold"],
    ObservationType.seismic: ["response_key", "east", "north"],
}


class _ResponseStatus(StrEnum):
    invalid_zone = "invalid_zone"
    not_in_grid = "not_in_grid"
    no_response = "no_response"


def get_available_observation_types(ensemble: ErtEnsemble) -> list[ObservationType]:
    """Return the supported observation types present in the ensemble."""
    return [
        obs_type
        for obs_type in ObservationType
        if obs_type.value in ensemble.experiment.observations
    ]


def _get_ert_match_config(selected_observations: list[str]) -> MatchConfig:
    from ert.storage.match import MatchConfig

    match_config = MatchConfig()
    match_config.obs_keys_to_filter_observations_on = selected_observations
    match_config.qc_observations = False
    match_config.filter_out_unmatchable_responses = True
    # match_config.pivot_responses_on = "realization"
    match_config.breakthrough.fill_in_unreached_threshold = True
    #   match_config.rft.filter_out_invalid_zone = True
    return match_config


def _observation_id_expr(obs_type: ObservationType) -> pl.Expr:
    """Build an experiment/type-local observation ID expression."""
    return pl.concat_str(
        [
            pl.col(column).cast(pl.String).fill_null("None")
            for column in OBSERVATION_INDEX_COLUMNS[obs_type]
        ],
        separator=", ",
    )


def _hash_observation_id(observation_id: str) -> str:
    digest = hashlib.sha256(observation_id.encode("utf-8")).hexdigest()
    return digest[:_OBSERVATION_ID_HASH_LENGTH]


def add_observation_id_hash(
    df: pl.DataFrame, obs_type: ObservationType
) -> pl.DataFrame:
    """Create observation IDs as a short SHA-256 based hash.

    The hash depends only on the ID text, so the same observation gets the
    same ID across realizations, tables and re-runs.
    """
    return df.with_columns(
        observation_id=_observation_id_expr(obs_type).map_elements(
            _hash_observation_id, return_dtype=pl.String
        )
    )


def _create_observation_table(
    obs_df: pl.DataFrame, obs_type: ObservationType
) -> pl.DataFrame:
    """Create the standard result observation table."""
    if obs_type == ObservationType.rft and "property" not in obs_df.columns:
        obs_df = obs_df.with_columns(
            pl.col("response_key").str.split(":").list.last().alias("property")
        )
    return obs_df.drop(_ERT_OBSERVATION_COLUMNS_TO_DROP, strict=False).rename(
        _ERT_TO_STANDARD_COLUMNS, strict=False
    )


def _add_error_column(matched: pl.DataFrame, obs_type: ObservationType) -> pl.DataFrame:
    error = (
        pl.when(pl.col("response_value").is_finite())
        .then(None)
        .otherwise(pl.lit(_ResponseStatus.no_response))
    )

    if obs_type == ObservationType.rft:
        from ert.storage.match import RFTConfig

        error = (
            pl.when(pl.col("well_connection_cell").is_null())
            .then(pl.lit(_ResponseStatus.not_in_grid))
            .when(~RFTConfig.is_zone_valid())
            .then(pl.lit(_ResponseStatus.invalid_zone))
            .otherwise(error)
        )

    return matched.with_columns(error=error)


def _get_matched_observations_and_responses(
    ens: ErtEnsemble, obs_type: ObservationType
) -> tuple[pl.DataFrame, pl.DataFrame]:

    observations = ens.experiment.observations.get(obs_type.value)
    if observations is None or observations.is_empty():
        logger.warning(f"No {obs_type} observations found in ensemble")
        return pl.DataFrame(), pl.DataFrame()

    obs_df = add_observation_id_hash(observations, obs_type)
    observation_table = _create_observation_table(obs_df, obs_type)

    if obs_type in (ObservationType.breakthrough, ObservationType.seismic):
        # We are not uploading responses for breakthrough or seismic observations.
        # TODO: Remove this check once responses for these types are supported.
        return observation_table, pl.DataFrame()

    response_config = ens.experiment.response_configuration.get(obs_type.value)
    if response_config is None:
        logger.warning(
            f"No response configuration found for {obs_type} observations in ensemble"
        )
        return observation_table, pl.DataFrame()

    # An ensemble where every realization failed has no responses to match.
    realizations = ens.get_realization_list_with_responses()
    if not realizations:
        return observation_table, pl.DataFrame()

    selected_observations = observations["observation_key"].unique().to_list()

    from ert.storage.match import matching_strategy

    match_config = _get_ert_match_config(selected_observations)
    strategy = matching_strategy(ens, response_config, match_config=match_config)

    real_dfs = []
    for real in realizations:
        obs = strategy.enrich_observations_with_realization_metadata(obs_df, real)
        responses = strategy.extract_responses((real,), obs)
        real_dfs.append(
            strategy.match(obs, responses).with_columns(
                pl.lit(real).alias("realization")
            )
        )

    matched_responses = pl.concat(real_dfs).rename(
        _ERT_TO_STANDARD_COLUMNS, strict=False
    )
    matched_responses = _add_error_column(matched_responses, obs_type)
    matched_responses = matched_responses.sort("realization", "observation_id")

    return observation_table, matched_responses
