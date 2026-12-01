# Getting Started

In order to start using fmu-dataio and produce rich metadata for FMU output,
some preparations are necessary to your workflow. Expected time consumption is
less than an hour.

You will do the following:

1. Initialize and open FMU Settings to set key model metadata, including Equinor master data
2. Include an ERT workflow for generating case metadata
3. Include (at least) one job for data export

You may also find it helpful to look at the Drogon tutorial project for this.
This is in the category "really easy when you know how to do it" so don't
hesitate to ask for help!

## 1. How to get started with FMU Settings

References to the Equinor master data are essential context for enabling other
systems to use FMU results. Previously, these master data and key model metadata
has been defined as part of the `global_master_config.yml` file. 
**FMU Settings** is a new solution developed to make this process 
easier, more robust, and less error-prone, by replacing these sections in the 
`global_master_config.yml` with a GUI.
See [FMU Settings documentation](https://equinor.github.io/fmu-settings/getting_started.html) 
for how to get started with FMU Settings.


```{note}
Master data are "data about the business entities that provide context for
business transactions" (Wikipedia). In other words: *Definitions* of things
that we refer to across processes and entities. E.g. if two software, in two
parts of the company, are referring to the same thing, we need to agree on
definitions of that specific thing and we need to record those definitions in
a way that makes us certain that we are, in fact, referring to the same thing.
An example is the country of Norway. Simply saying "Norway" is not enough. We
can also refer to Norway as "Norge", "Noreg", "Norga", "Vuodna" or "Nöörje".
So, we define a universally unique identifier for the entity of Norway, and we
refer to this instead. And all those various names are *properties* on this
commonly defined entity. These definitions, we store as *master data* because
no single applications shall own this definition.
```

When you have initialized and started using **FMU Settings** for your project, the following sections
should be removed from your `global_master_config.yml`, if they are present (this will mostly be 
relevant for the early onboarders), as these are replaced by FMU Settings:
- model
- masterdata
- access
- stratigraphy

Correspondingly, these files (in `/fmuconfig/input`) can be deleted, as they are not used anymore
- `_masterdata.yml` 
- `_access.yml` 
- `_stratigraphy.yml`

**Summary:** These sections should be ***removed*** from your `global_master_config.yml`, as all this is 
taken care of in FMU Settings:

```yaml
# [...]

# (rest of global_master_config.yml)

#===================================================================================
# Elements pertaining to metadata
#===================================================================================

model:
  name: ff
  revision: 22.1.0.dev

masterdata: !include _masterdata.yml
access: !include _access.yml
stratigraphy: !include _stratigraphy.yml
```


## 2. Workflow for creating case metadata

It is time to create the ERT workflow which will generate case metadata.
**Case metadata** are metadata about the specific *case* you are running. A
*case* in this context is a group of one or more ensembles, which will appear
in the same folder structure on /scratch.  Example:
`/scratch/<asset>/<user>/<CASE>/...`.

For each FMU case, a set of metadata is generated and stored on
`/scratch/<case_directory>/share/metadata/fmu_case.yml`. The case metadata are
read by individual export jobs, and, if you opt to upload data into Sumo, the
case metadata are used to register the case. Case metadata are made by a
hooked (pre-sim) Ert workflow running `PRE_SIMULATION`.

Add the pre-installed workflow job `WF_CREATE_CASE_METADATA` as a
[`HOOK_WORKFLOW_JOB`](https://fmu-docs.equinor.com/docs/ert/reference/configuration/keywords.html#hook-workflow-job)
in your ERT config file:

```sql
-- Hook workflow for creating case metadata and (optional) registering case on Sumo
HOOK_WORKFLOW_JOB  xhook_create_case_metadata  WF_CREATE_CASE_METADATA  "--sumo"  PRE_SIMULATION
```

````{note}
The `"--sumo"` argument is recommended and is used to register the case in
Sumo. If specified, `<SUMO_CASEPATH>` must be defined in the ERT config, for
example:

```sql
DEFINE <SUMO_CASEPATH> <SCRATCH>/<USER>/<CASE_DIR>
```
````

You can now start ERT to verify that the workflow is loading and working. You
should see the workflow appear in the workflows dropdown, and when you run a
case, you should see case metadata appear in
`scratch/<field>/<casedir>/share/metadata/fmu_case.yml`.

### Upload simulated responses after simulation

`WF_FMU_POST_SIMULATION` uploads observations and simulated responses after an
ensemble simulation. It depends on `WF_FMU_PRE_SIMULATION`: the pre-simulation
workflow must run first to create the case metadata and register the case on Sumo.

```{warning}
Run `WF_FMU_POST_SIMULATION` only through the FMU Ecosystem, after
`WF_FMU_PRE_SIMULATION` has completed. Do not add it as a hook in the ERT
configuration or run it directly from ERT.
```

The ERT configuration must still define `<SUMO_CASEPATH>` for the FMU Ecosystem
workflows, for example:

```text
DEFINE <SUMO_CASEPATH> <SCRATCH>/<USER>/<CASE_DIR>
```

Once the pre-simulation workflow has completed, the FMU Ecosystem triggers the
post-simulation workflow after each ensemble simulation. It uploads summary and
RFT observations and responses for completed realizations in the active
ensemble; missing or empty tables are skipped. Observations and responses remain
separate standard-result tables, linked by an integer `observation_id`:

- `observation_id` links observations to their responses. IDs start at 0 and are
  shared across ensembles and realizations within the same experiment and type.
  Join tables only for the same experiment and observation type.
- ERT matches observations to responses and applies its per-realization quality
  checks. Unmatched and QC-failed responses have a null `response_value` and
  `is_active` set to false; `qc_error` describes the failure. NaN values are
  retained as NaN in Parquet and are inactive; JSON has no standard NaN value.
  `is_active` is per realization, not the
  final observation status of an ERT update, which can also depend on other
  realizations and outlier settings.
- Observations are uploaded once per ensemble. Responses are split into one
  table per realization, for example `responses_summary--realization-0.parquet`.
  Summary response times use the observation time; RFT responses include the
  realization-specific `well_connection_cell`, which can be null outside the grid.

The workflow requires fmu-datamodels with the observation `observation_id`
fields and version 1.0.0 of the `responses_summary` / `responses_rft`
standard-result schemas. It uses ERT's matching and update-preparation code and
requires no arguments or storage configuration.

## 3. Include a data export job

To verify that data export now works, add one job to your RMS workflow. Pick
something simple, such as depth surfaces from the structural model or similar.
Use one of the examples on the next page to get going, and/or have a look at
the Drogon tutorial project.

## Continue the setup with Sumo

Your FMU workflow now has basic functionality in place for producing FMU results
with metadata. Return to the [Sumo documentation](https://fmu-docs.equinor.com/docs/sumo/guides) to continue.
