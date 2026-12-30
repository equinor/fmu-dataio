"""Extract ERT's observation-matched responses and quality-control results."""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

import pyarrow as pa

from fmu.datamodels.standard_results.ert_responses_rft import (
    ErtResponsesRftResultRow,
)
from fmu.datamodels.standard_results.ert_responses_summary import (
    ErtResponsesSummaryResultRow,
)

from ._observation import ObservationType, _convert_type_large_string_to_string

if TYPE_CHECKING:
    import polars as pl
    from pydantic import BaseModel


_RESPONSE_MODELS: Final[dict[ObservationType, type[BaseModel]]] = {
    ObservationType.rft: ErtResponsesRftResultRow,
    ObservationType.summary: ErtResponsesSummaryResultRow,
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
    responses: pl.DataFrame, obs_type: ObservationType
) -> pa.Table | None:
    """Create the standard result response table defined by fmu-datamodels.

    Returns None when the ensemble has no matched responses to export, e.g. when
    it has no observations of this type or every realization failed.
    """
    if obs_type not in _RESPONSE_MODELS:
        raise ValueError(f"Unsupported post-simulation response type: {obs_type}")
    row_model = _RESPONSE_MODELS[obs_type]

    if responses.is_empty():
        return None

    columns = [c for c in row_model.model_fields if c in responses.columns]
    return _to_arrow_table(responses.select(columns))
