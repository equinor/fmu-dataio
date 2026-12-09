"""Upload scalar responses posted to the ERT server as a table to Sumo.

This script is intended to be run through an ERT HOOK POST_SIMULATION workflow.
"""

from __future__ import annotations

import argparse
import logging
import os
from pathlib import Path
from typing import TYPE_CHECKING, Final

import ert
import pyarrow as pa
import yaml

from fmu.dataio._definitions import ERT_RELATIVE_CASE_METADATA_FILE
from fmu.dataio._export import ExportConfig
from fmu.dataio._global_config import RELATIVE_GLOBAL_VARIABLES_PATH, load_global_config
from fmu.dataio._interfaces import SumoUploaderInterface
from fmu.dataio._metadata import generate_metadata
from fmu.dataio.scalar_responses import (
    ERT_SERVER_CONNECTION_FILE_ENV,
    ErtServerConnection,
    ScalarResponse,
    get_scalars,
)
from fmu.datamodels.common.enums import Classification
from fmu.datamodels.fmu_results.enums import Content, FMUContext

from ._utils import resolve_casepath
from .case.main import _get_ensemble_name

if TYPE_CHECKING:
    from ert.runpaths import Runpaths as ErtRunpaths
    from ert.storage import Ensemble as ErtEnsemble
    from ert.storage import Storage as ErtStorage

logger: Final = logging.getLogger(__name__)

SCALAR_RESPONSES_NAME: Final = "scalar_responses"
# Name of the connection file ERT writes next to its storage directory.
ERT_SERVER_CONNECTION_FILENAME: Final = "ert_server_connection.json"

# This documentation is compiled into ert's internal docs
DESCRIPTION = """
WF_UPLOAD_SCALAR_RESPONSES collects the scalar responses that forward model steps
have posted to the ERT server (e.g. with ``fmu.dataio.add_scalar``) and uploads them
to Sumo as one table per ensemble. The table has one row per realization (``REAL``)
and one column per scalar response name, similar to the parameters table uploaded
by WF_CREATE_CASE_METADATA.

The case must already be registered on Sumo, i.e. WF_CREATE_CASE_METADATA must
have been run with ``--sumo`` as a PRE_SIMULATION hook.
"""

EXAMPLES = """
Add the following line to your ERT config to have the job automatically executed
after the simulations have finished::

    HOOK_WORKFLOW_JOB xhook_upload_scalar_responses WF_UPLOAD_SCALAR_RESPONSES POST_SIMULATION

Note that ``<SUMO_CASEPATH>`` must be defined in the ERT config::

    DEFINE <SUMO_CASEPATH>  <SCRATCH>/<USER>/<CASE_DIR>

"""  # noqa: E501


def scalar_responses_to_table(scalars: list[ScalarResponse]) -> pa.Table | None:
    """Pivot scalar responses into a table with REAL and one column per name."""
    if not scalars:
        return None

    rows: dict[int, dict[str, float]] = {}
    for scalar in scalars:
        rows.setdefault(scalar["realization"], {})[scalar["name"]] = scalar["value"]

    realizations = sorted(rows)
    names = sorted({scalar["name"] for scalar in scalars})

    columns: dict[str, pa.Array] = {
        "REAL": pa.array(realizations, type=pa.int32()),
        **{
            name: pa.array(
                [rows[real].get(name) for real in realizations], type=pa.float64()
            )
            for name in names
        },
    }
    return pa.table(columns)


def _resolve_connection(storage: ErtStorage) -> ErtServerConnection:
    """Locate the ERT server connection file from the env or the storage path."""
    path = os.environ.get(ERT_SERVER_CONNECTION_FILE_ENV)
    if not path:
        path = str(Path(storage.path) / ERT_SERVER_CONNECTION_FILENAME)
    return ErtServerConnection.from_file(path)


def _read_case_uuid(casepath: Path) -> str:
    case_metadata_path = casepath / ERT_RELATIVE_CASE_METADATA_FILE
    if not case_metadata_path.exists():
        raise FileNotFoundError(
            f"No case metadata found at {case_metadata_path}. Make sure "
            "WF_CREATE_CASE_METADATA has been run with '--sumo' before this workflow."
        )
    with case_metadata_path.open(encoding="utf-8") as f:
        case_metadata = yaml.safe_load(f)
    return str(case_metadata["fmu"]["case"]["uuid"])


def upload_scalar_responses(
    ensemble: ErtEnsemble,
    storage: ErtStorage,
    run_paths: ErtRunpaths,
    sumo_uploader: SumoUploaderInterface | None = None,
) -> None:
    """Fetch scalar responses from the ERT server and upload them to Sumo."""
    casepath = resolve_casepath(run_paths, None, require_sumo_casepath=True)
    ensemble_name = _get_ensemble_name(ensemble, run_paths, casepath)

    connection = _resolve_connection(storage)
    table = scalar_responses_to_table(get_scalars(str(ensemble.id), connection=connection))
    if table is None:
        logger.warning("No scalar responses found for ensemble %s", ensemble_name)
        return

    ert_config_path = Path(run_paths.substitutions.substitute("<CONFIG_PATH>"))
    global_config = load_global_config(ert_config_path / RELATIVE_GLOBAL_VARIABLES_PATH)

    export_config = (
        ExportConfig.builder()
        .content(Content.parameters)
        .access(Classification.internal, rep_include=False)
        .table_config(table_index=["REAL"])
        .file_config(name=SCALAR_RESPONSES_NAME)
        .global_config(global_config)
        .run_context(
            fmu_context=FMUContext.ensemble,
            ensemble_name=ensemble_name,
            casepath=casepath,
        )
        .build()
    )
    metadata = generate_metadata(export_config, table)

    if sumo_uploader is None:
        sumo_uploader = SumoUploaderInterface(
            os.environ.get("SUMO_ENV", "prod"), _read_case_uuid(casepath)
        )
    sumo_uploader.queue_table(table, metadata)
    sumo_uploader.upload()
    logger.info("Uploaded %d scalar responses for ensemble %s", table.num_rows, ensemble_name)


def get_parser() -> argparse.ArgumentParser:
    """Construct parser object."""
    return argparse.ArgumentParser()


class WfUploadScalarResponses(ert.ErtScript):
    """A class with a run() function that can be registered as an ERT plugin.

    This is used for the ERT workflow context. It is prefixed 'Wf' to avoid a
    potential naming collisions in fmu-dataio."""

    def run(
        self,
        workflow_args: list[str],
        ensemble: ErtEnsemble,
        storage: ErtStorage,
        run_paths: ErtRunpaths,
    ) -> None:
        """Parse arguments and upload the scalar responses."""
        get_parser().parse_args(workflow_args)
        upload_scalar_responses(ensemble, storage, run_paths)


@ert.plugin(name="fmu_dataio")
def ertscript_workflow(config: ert.WorkflowConfigs) -> None:
    """Hook the WfUploadScalarResponses class with documentation into ERT."""
    config.add_workflow(
        WfUploadScalarResponses,
        "WF_UPLOAD_SCALAR_RESPONSES",
        parser=get_parser,
        description=DESCRIPTION,
        examples=EXAMPLES,
        category="export",
    )
