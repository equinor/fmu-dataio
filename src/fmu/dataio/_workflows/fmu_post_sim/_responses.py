"""Extract ERT's observation-matched responses and quality-control results."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Final

import pyarrow as pa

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


def get_ert_responses_table(ens: ErtEnsemble, obs_type: ObservationType) -> pa.Table:
    """Create the standard result response table defined by fmu-datamodels."""
    if obs_type not in _RESPONSE_MODELS:
        raise ValueError(f"Unsupported post-simulation response type: {obs_type}")
    row_model, result_model = _RESPONSE_MODELS[obs_type]

    responses = _get_matched_observations_and_responses(
        ens=ens, obs_type=obs_type, simulation=simulation.response
    )
    missing = [
        name
        for name, field in row_model.model_fields.items()
        if field.is_required() and name not in responses.columns
    ]
    if missing:
        raise ValueError(
            f"Matched {obs_type} responses lack the columns required by "
            f"{row_model.__name__}: {', '.join(missing)}"
        )

    # Optional model fields the matched responses do not provide are left out.
    table = _to_arrow_table(
        responses.select(c for c in row_model.model_fields if c in responses.columns)
    )
    result_model.model_validate(table.to_pylist())
    return table
