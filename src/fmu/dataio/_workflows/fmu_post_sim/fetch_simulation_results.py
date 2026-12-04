import hashlib
from enum import StrEnum
from typing import TYPE_CHECKING

import polars as pl
from ert.storage import Ensemble as ErtEnsemble
from ert.storage.match import MatchConfig, matching_strategy

if TYPE_CHECKING:
    from ert.storage import Ensemble as ErtEnsemble

# 16 hex characters keep 64 bits of the digest: short to read, while collisions
# stay negligible even for millions of observations.
_OBSERVATION_ID_HASH_LENGTH = 16


class simulation(StrEnum):
    observation = "observation"
    response = "response"


class ObservationType(StrEnum):
    rft = "rft"
    summary = "summary"
    breakthrough = "breakthrough"
    seismic = "seismic"


def get_available_observation_types(ensemble: ErtEnsemble) -> list[ObservationType]:
    """Return the supported response types present in the ensemble."""
    return [
        obs_type
        for obs_type in (ObservationType.rft, ObservationType.summary)
        if obs_type.value in ensemble.experiment.response_info
    ]


def _get_ert_match_config(selected_observations: list[str]) -> MatchConfig:
    match_config = MatchConfig()
    match_config.obs_keys_to_filter_observations_on = selected_observations
    match_config.qc_observations = False
    match_config.filter_out_unmatchable_responses = True
    # match_config.pivot_responses_on = "realization"
    match_config.breakthrough.fill_in_unreached_threshold = True
    #   match_config.rft.filter_out_invalid_zone = True
    return match_config


def _add_observation_ids(obs_df: pl.DataFrame, response_config) -> pl.DataFrame:
    """Assign experiment/type-local IDs before filtering or realization joins."""
    obs_df = obs_df.with_columns(
        observation_id=pl.concat_str(
            "response_key", response_config.index_column_expr(), separator=", "
        )
    )
    return obs_df


def _hash_observation_id(observation_id: str) -> str:
    digest = hashlib.sha256(observation_id.encode("utf-8")).hexdigest()
    return digest[:_OBSERVATION_ID_HASH_LENGTH]


def add_observation_id_hash(df: pl.DataFrame) -> pl.DataFrame:
    """Replace the text observation IDs with a short SHA-256 based hash.

    The hash depends only on the ID text, so the same observation gets the
    same ID across realizations, tables and re-runs.
    """
    if "observation_id" not in df.columns:
        raise ValueError("DataFrame must contain an 'observation_id' column")

    hashed = df.with_columns(
        pl.col("observation_id").map_elements(
            _hash_observation_id, return_dtype=pl.String
        )
    )
    if hashed["observation_id"].n_unique() != df["observation_id"].n_unique():
        raise ValueError(
            "Different observation IDs got the same shortened hash; "
            "increase _OBSERVATION_ID_HASH_LENGTH"
        )
    return hashed


def _create_observation_table(
    obs_df: pl.DataFrame, obs_type: ObservationType
) -> pl.DataFrame:
    """Create the standard result observation table."""
    if obs_type == ObservationType.rft and "property" not in obs_df.columns:
        obs_df = obs_df.with_columns(
            pl.col("response_key").str.split(":").list.last().alias("property")
        )
    return obs_df.drop(
        ["observation_key", "radius", "boundary_id"], strict=False
    ).rename({"observations": "observation_value", "std": "observation_error"})


def _get_matched_observations_and_responses(
    ens: ErtEnsemble, obs_type: ObservationType, simulation: simulation
) -> pl.DataFrame:
    response_config = ens.experiment.response_configuration[obs_type.value]
    observations = ens.experiment.observations[obs_type.value]
    realizations = ens.get_realization_list_with_responses()

    selected_observations = observations["observation_key"].unique().to_list()

    match_config = _get_ert_match_config(selected_observations)

    strategy = matching_strategy(ens, response_config, match_config=match_config)
    obs_df = strategy.prepare_observations(
        observations,
    )

    obs_df = add_observation_id_hash(
        _add_observation_ids(observations, response_config)
    )

    if simulation == simulation.observation:
        observations = _create_observation_table(obs_df, obs_type)
        return observations

    real_dfs = []
    for real in realizations:
        obs = strategy.enrich_observations_with_realization_metadata(obs_df, real)
        responses = strategy.extract_responses((real,), obs)
        real_dfs.append(
            strategy.match(obs, responses).with_columns(
                pl.lit(real).alias("realization")
            )
        )

    matched = pl.concat(real_dfs)
    matched = matched.rename(
        {
            "values": "response_value",
            "observations": "observation_value",
            "std": "observation_error",
        }
    )

    return matched.sort("realization", "observation_id")
