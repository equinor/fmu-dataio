"""Extract observations and assign IDs for post-simulation exports."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, Final

import pyarrow as pa

from fmu.datamodels.standard_results.ert_observations_rft import (
    ErtObservationsRftResult,
    ErtObservationsRftResultRow,
)
from fmu.datamodels.standard_results.ert_observations_summary import (
    ErtObservationsSummaryResult,
    ErtObservationsSummaryResultRow,
)

from .fetch_simulation_results import (
    ObservationType,
    _get_matched_observations_and_responses,
    simulation,
)

if TYPE_CHECKING:
    import polars as pl
    from ert.storage import Ensemble as ErtEnsemble
    from pydantic import BaseModel, RootModel


logger: Final = logging.getLogger(__name__)

# The row model defines the columns of the table, the result model validates it.
_OBSERVATION_MODELS: Final[
    dict[ObservationType, tuple[type[BaseModel], type[RootModel[Any]]]]
] = {
    ObservationType.rft: (ErtObservationsRftResultRow, ErtObservationsRftResult),
    ObservationType.summary: (
        ErtObservationsSummaryResultRow,
        ErtObservationsSummaryResult,
    ),
}


def _convert_type_large_string_to_string(pa_type: pa.DataType) -> pa.DataType:
    """Convert Arrow large strings to standard strings for Sumo."""
    return pa.string() if pa.types.is_large_string(pa_type) else pa_type


def _to_arrow_table(dataframe: pl.DataFrame) -> pa.Table:
    """Convert a result frame to Arrow with standard string columns."""
    table = dataframe.to_arrow()
    schema = pa.schema(
        [
            field.with_type(_convert_type_large_string_to_string(field.type))
            for field in table.schema
        ]
    )
    return table.cast(schema)


def get_ert_observations_table(ens: ErtEnsemble, obs_type: ObservationType) -> pa.Table:
    """Create the standard result observation table defined by fmu-datamodels."""
    if obs_type not in _OBSERVATION_MODELS:
        raise ValueError(f"Unsupported post-simulation observation type: {obs_type}")
    row_model, result_model = _OBSERVATION_MODELS[obs_type]

    observations = _get_matched_observations_and_responses(
        ens, obs_type, simulation=simulation.observation
    )
    missing = [
        name
        for name, field in row_model.model_fields.items()
        if field.is_required() and name not in observations.columns
    ]
    if missing:
        raise ValueError(
            f"{obs_type} observations lack the columns required by "
            f"{row_model.__name__}: {', '.join(missing)}"
        )

    # Optional model fields the observations do not provide are left out.
    table = _to_arrow_table(
        observations.select(
            c for c in row_model.model_fields if c in observations.columns
        ).unique(maintain_order=True)
    )
    result_model.model_validate(table.to_pylist())
    return table
