"""Extract ERT's observation-matched responses and quality-control results."""

from __future__ import annotations

import logging
import warnings
from typing import TYPE_CHECKING, Any, Final

import pyarrow as pa
from pydantic import ValidationError

from fmu.datamodels.standard_results.ert_responses_rft import (
    ErtResponsesRftResult,
    ErtResponsesRftResultRow,
)
from fmu.datamodels.standard_results.ert_responses_summary import (
    ErtResponsesSummaryResult,
    ErtResponsesSummaryResultRow,
)

from ._observation import ObservationType, _convert_type_large_string_to_string
from .fetch_simulation_results import (
    _get_matched_observations_and_responses,
    simulation,
)

if TYPE_CHECKING:
    import polars as pl
    from ert.storage import Ensemble as ErtEnsemble
    from pydantic import BaseModel, RootModel

logger: Final = logging.getLogger(__name__)

# The row model defines the columns of the table, the result model validates it.
_RESPONSE_MODELS: Final[
    dict[ObservationType, tuple[type[BaseModel], type[RootModel[Any]]]]
] = {
    ObservationType.rft: (ErtResponsesRftResultRow, ErtResponsesRftResult),
    ObservationType.summary: (ErtResponsesSummaryResultRow, ErtResponsesSummaryResult),
}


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


def get_ert_responses_table(
    ens: ErtEnsemble, obs_type: ObservationType
) -> pa.Table | None:
    """Create the standard result response table defined by fmu-datamodels.

    Returns None when the ensemble has no matched responses to export, e.g. when
    it has no observations of this type or every realization failed, or when the
    table does not validate against the standard result, so that the rest of the
    workflow can continue.
    """
    if obs_type not in _RESPONSE_MODELS:
        raise ValueError(f"Unsupported post-simulation response type: {obs_type}")
    row_model, result_model = _RESPONSE_MODELS[obs_type]

    responses = _get_matched_observations_and_responses(
        ens=ens, obs_type=obs_type, simulation=simulation.response
    )
    if responses.is_empty():
        return None

    columns = [c for c in row_model.model_fields if c in responses.columns]
    table = _to_arrow_table(responses.select(columns))
    try:
        result_model.model_validate(table.to_pylist())
    except ValidationError as err:
        first = err.errors(include_url=False, include_input=False)[0]
        message = (
            f"Not exporting {obs_type} responses from ensemble {ens.name}: "
            f"{err.error_count()} validation error(s) against "
            f"{result_model.__name__}, the first at {first['loc']}: {first['msg']}"
        )
        logger.warning(message)
        # ERT captures warnings as the workflow's stderr, which it shows to the user.
        warnings.warn(message, UserWarning)
        return None
    return table
