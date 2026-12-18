"""Extract and process Ert observations."""

from __future__ import annotations

import hashlib
import logging
from enum import StrEnum
from typing import TYPE_CHECKING, Final

import polars as pl
import pyarrow as pa

if TYPE_CHECKING:
    from ert.storage import Ensemble as ErtEnsemble


logger: Final = logging.getLogger(__name__)
logger.setLevel(logging.CRITICAL)

# 16 hex characters keep 64 bits of the digest: short to read, while collisions
# stay negligible even for millions of observations.
_OBSERVATION_ID_HASH_LENGTH = 16


class ObservationType(StrEnum):
    rft = "rft"
    summary = "summary"
    breakthrough = "breakthrough"
    seismic = "seismic"


_OBSERVATION_INDEX_COLUMNS: Final[dict[ObservationType, tuple[str, ...]]] = {
    ObservationType.rft: ("east", "north", "tvd", "zone"),
    ObservationType.summary: ("time",),
    ObservationType.breakthrough: ("threshold",),
    ObservationType.seismic: ("east", "north"),
}


def _convert_type_large_string_to_string(pa_type: pa.DataType) -> pa.DataType:
    """Ensures some large_string field types are changed to string."""
    if pa.types.is_large_string(pa_type):
        return pa.string()
    return pa_type


def _get_index_column_expr(ensemble: ErtEnsemble, obs_type: ObservationType) -> pl.Expr:
    """Return the expression giving the text that identifies an observation.

    Ert's response configuration is used when it is stored, so that the IDs are
    the ones used for the responses.
    """
    experiment = ensemble.experiment
    response_config = experiment.response_configuration.get(obs_type)
    if response_config is None:
        # Older Ert versions keep derived responses, such as breakthrough, apart
        # from the other response configurations.
        response_config = experiment.derived_response_configuration.get(obs_type)
    if response_config is not None:
        return response_config.index_column_expr()

    # Same text as Ert's ResponseConfig.index_column_expr().
    return pl.concat_str(
        [
            pl.col(column).cast(pl.String).fill_null("None")
            for column in _OBSERVATION_INDEX_COLUMNS[obs_type]
        ],
        separator=", ",
    )


def _add_observation_ids(
    obs_df: pl.DataFrame, index_column_expr: pl.Expr
) -> pl.DataFrame:
    """Add text observation IDs made of the response key and Ert's index columns."""
    return obs_df.with_columns(
        observation_id=pl.concat_str("response_key", index_column_expr, separator=", ")
    )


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


def add_observation_ids(
    ensemble: ErtEnsemble, obs_df: pl.DataFrame, obs_type: ObservationType
) -> pl.DataFrame:
    """Add the ``observation_id`` column that relates observations to responses."""
    return add_observation_id_hash(
        _add_observation_ids(obs_df, _get_index_column_expr(ensemble, obs_type))
    )


def _prepare_observations_dataframe(
    obs_df: pl.DataFrame,
    obs_type: ObservationType,
) -> pl.DataFrame:
    """Modify observations dataframe to comply with the standard result schema.

    Adds the derived ``property`` column, renames fields to schema names,
    and drops columns that are not part of the schema.
    """
    if obs_type == ObservationType.rft and "property" not in obs_df.columns:
        obs_df = obs_df.with_columns(
            pl.col("response_key").str.split(":").list.last().alias("property")
        )

    columns_to_drop = ["observation_key", "radius", "boundary_id"]
    rename_map = {
        "observations": "observation_value",
        "std": "observation_error",
    }

    return obs_df.drop(columns_to_drop, strict=False).rename(rename_map, strict=False)


def get_ert_observations_table(
    ensemble: ErtEnsemble,
    obs_type: ObservationType,
) -> pa.Table | None:
    """Extract observations from ert storage and process it into an arrow table."""
    logger.info(f"Observation type: {obs_type}")
    obs_df = ensemble.experiment.observations.get(obs_type)

    if obs_df is None or obs_df.is_empty():
        logger.warning(f"No {obs_type} observations found in ensemble")
        return None

    obs_df = add_observation_ids(ensemble, obs_df, obs_type)
    obs_df = _prepare_observations_dataframe(obs_df, obs_type)
    arrow_table = obs_df.to_arrow()

    schema = pa.schema(
        [
            f.with_type(_convert_type_large_string_to_string(f.type))
            for f in arrow_table.schema
        ]
    )
    return arrow_table.cast(schema)
