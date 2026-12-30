"""Extract observations and assign IDs for post-simulation exports."""

from __future__ import annotations

import logging
import warnings
from typing import TYPE_CHECKING, Any, Final

import pyarrow as pa
from pydantic import ValidationError

from fmu.datamodels.standard_results.ert_observations_breakthrough import (
    ErtObservationsBreakthroughResult,
    ErtObservationsBreakthroughResultRow,
)
from fmu.datamodels.standard_results.ert_observations_rft import (
    ErtObservationsRftResult,
    ErtObservationsRftResultRow,
)
from fmu.datamodels.standard_results.ert_observations_seismic import (
    ErtObservationsSeismicResult,
    ErtObservationsSeismicResultRow,
)
from fmu.datamodels.standard_results.ert_observations_summary import (
    ErtObservationsSummaryResult,
    ErtObservationsSummaryResultRow,
)

from .fetch_simulation_results import ObservationType

if TYPE_CHECKING:
    import polars as pl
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
    ObservationType.breakthrough: (
        ErtObservationsBreakthroughResultRow,
        ErtObservationsBreakthroughResult,
    ),
    ObservationType.seismic: (
        ErtObservationsSeismicResultRow,
        ErtObservationsSeismicResult,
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


def get_ert_observations_table(
    observations: pl.DataFrame, obs_type: ObservationType, ensemble_name: str
) -> pa.Table | None:
    """Create the standard result observation table defined by fmu-datamodels.

    Returns None when the ensemble has no observations of this type, or when the
    table does not validate against the standard result, so that the rest of the
    workflow can continue.
    """
    if obs_type not in _OBSERVATION_MODELS:
        raise ValueError(f"Unsupported post-simulation observation type: {obs_type}")
    row_model, result_model = _OBSERVATION_MODELS[obs_type]

    if observations.is_empty():
        return None

    columns = [c for c in row_model.model_fields if c in observations.columns]
    table = _to_arrow_table(observations.select(columns).unique(maintain_order=True))
    try:
        result_model.model_validate(table.to_pylist())
    except ValidationError as err:
        first = err.errors(include_url=False, include_input=False)[0]
        message = (
            f"Not exporting {obs_type} observations from ensemble {ensemble_name}: "
            f"{err.error_count()} validation error(s) against "
            f"{result_model.__name__}, the first at {first['loc']}: {first['msg']}"
        )
        logger.warning(message)
        # ERT captures warnings as the workflow's stderr, which it shows to the user.
        warnings.warn(message, UserWarning)
        return None
    return table
