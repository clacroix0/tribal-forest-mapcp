# Tribal Forest MapCP

Replacing the blank map—not the forester.

Tribal Forest MapCP helps Tribal and Bureau of Indian Affairs (BIA) foresters use public government data to create starting maps for inventory planning and Forest Management Plans. Candidate forest cover type is the primary product; candidate forest land is a required companion. Both are preliminary layers for professional review in ArcGIS Pro.

**Status: Under active development and testing for operational use.** A full-boundary workflow has been run through ArcGIS Pro review. That does not verify every workflow, checkout, or delivery route. MapCP runs locally; public-data searches, submissions, downloads, and hosted package delivery require network access.

## Start here

1. [Connect the local server](#connect-the-local-server).
2. [Use the tool guide and save the run references](#tool-guide).
3. [Review the delivered maps in ArcGIS Pro](#review-the-delivered-maps-in-arcgis-pro).

## Connect the local server

Use an approved project Python environment with the repository dependencies installed. In an approved MCP client, choose the `stdio` transport. Set the command to the absolute path to the project's Python executable and the argument to the absolute path to `server.py`. Set the working directory to the repository root if the client exposes that setting. Let the client start the server; do not start a second copy first.

A hosted server is not required for local discovery. Individual tools can require approved network access, configured storage, or other controls.

### Windows quickstart

Use Windows PowerShell and approved software and package sources. Run commands one at a time. If a command fails, stop and keep the exact error. You need Git and an approved Python installation for setup. An editor is optional. Node.js is needed only for MCP Inspector.

#### 1\. Open your checkout

If you already have a checkout, open PowerShell in that folder. Otherwise, if downloading the repository is approved, run:
Start here if you want to verify that MapCP starts on your computer. The
`check_mcp_stdio.py` script launches `server.py`, connects over standard input
and output (stdio), lists the registered tools, and exits without invoking any
of them. You do not need ArcGIS Pro, Node.js, Code Engine, an Orchestrate
account, or forestry data for this check.

### Windows quickstart: start from scratch

Use Windows PowerShell. Copy the commands, not the `PS C:\Users\...>` prompt.
Use only software and package sources approved for your workstation. If a
step fails, stop there and keep the exact error.

#### 1. Check Git and get a local copy

```powershell
git --version
```

If PowerShell does not recognize `git`, install Git for Windows through your
approved software portal or contact IT. Close and reopen PowerShell after
installation, then repeat `git --version`.

Run these commands one at a time. `git clone` downloads the repository into
a `tribal-forest-mapcp` folder under your Windows user folder. If you already
have a local checkout, skip cloning and open that folder instead.

```powershell
Set-Location $HOME
git clone [https://github.com/clacroix0/tribal-forest-mapcp.git](https://github.com/clacroix0/tribal-forest-mapcp.git)
Set-Location "$HOME\tribal-forest-mapcp"
git status --short --branch
git rev-parse --short HEAD
Get-Item .\requirements.txt, .\server.py, .\check_mcp_stdio.py
```

Confirm that Git prints a commit ID and PowerShell lists all three files.
Keep the commit ID with your test result.

#### 2. Locate Python and create a project environment

Use an approved Python installation. The earlier Linux check used Python
3.12.15; the Windows check documented below used Python 3.14.3.

Start by checking whether `python` is available:

```powershell
python --version
```

If it reports the approved interpreter you want to use, set:

```powershell
$python = "python"
```

If the `python` command isn't available but you know where Python is
installed, use the full path to `python.exe` instead. Replace the example
path with your own. PowerShell's `&` runs the executable even if the path
contains spaces.

```powershell
$python = "C:\path\to\your\python.exe"
```

If you cannot locate an approved interpreter, stop and check with IT.
Once `$python` is set, verify it and check whether the environment already
exists:

```powershell
& $python --version
& $python -m venv --help
Test-Path -LiteralPath .\.venv-mapcp
```

If Python prints its version, `venv` prints its help, and `Test-Path` returns
`False`, create and verify the environment:

```powershell
& $python -m venv .venv-mapcp
.\.venv-mapcp\Scripts\python.exe --version
.\.venv-mapcp\Scripts\python.exe -m pip --version
```

If `Test-Path` returns `True`, do not recreate the folder. Use it only if
you can verify it is the intended MapCP environment created on this
computer. The `pip --version` output should show a path inside
`.venv-mapcp`. You do not need to activate the environment or change
PowerShell's execution policy. Do not copy a virtual environment from
another machine.

#### 3. Check and install dependencies

If downloads are approved, run the dry run first. It may download package
files from your configured package source, but it does not install them.
`--only-binary=:all:` limits pip to prebuilt packages.

```powershell
.\.venv-mapcp\Scripts\python.exe -m pip install --dry-run --only-binary=:all: -r .\requirements.txt
```

On a fresh environment, look for `Would install ...` with no error. Then,
if package installation is approved, install into the project environment:

```powershell
.\.venv-mapcp\Scripts\python.exe -m pip install --only-binary=:all: -r .\requirements.txt
```

If pip reports a missing compatible package, a network error, or a
certificate error, stop and keep the error. Do not bypass certificate
checks or fall back to building GIS packages from source as a workaround.
`requirements.txt` lists minimum versions, not a lockfile, so resolved
versions can differ between machines or dates.

#### 4. Run the startup check

```powershell
.\.venv-mapcp\Scripts\python.exe .\check_mcp_stdio.py
```

The November 24, 2026 Windows check on `main` at `59d6e29` with Python
3.14.3 ended with:

```text
STDIO DISCOVERY COMPLETE: 26 tools; no tools invoked.
```

The tool count can change with the checkout. Record your commit, Python
version, and final discovery line. This verifies local startup and tool
discovery only. It does not run mapping, submit a LANDFIRE job, validate
GIS outputs, or test the hosted Orchestrate agent.

### Linux quickstart

From the root of a cloned checkout, use Bash and an approved Python 3.12
interpreter. The `&&` chain stops at the first failure.

Set-Location $HOME
git clone https://github.com/clacroix0/tribal-forest-mapcp.git
Set-Location "$HOME\\tribal-forest-mapcp"

From the repository root, confirm your branch and commit. Leave existing local changes in place.

```powershell
git status --short --branch
git rev-parse --short HEAD
```

#### 2\. Set up the Python environment

Run `python --version` and confirm it is the approved interpreter you intend to use. If `python` is not on PATH, use the full path to the approved `python.exe` instead. If `.venv-mapcp` does not already exist, create it:
If `.venv-mapcp` already exists, do not recreate it. Verify it is the
intended Linux MapCP environment and that its dependencies are installed.
Then run the discovery check using its Python executable:

```powershell
python -m venv .venv-mapcp
```

If `.venv-mapcp` already exists, use it only if it is the intended environment created on this computer. Do not copy a virtual environment from another computer. Once package downloads and installation are approved, install the dependencies into the project environment:

```powershell
.\\.venv-mapcp\\Scripts\\python.exe -m pip install --only-binary=:all: -r .\\requirements.txt
```

If a compatible package is unavailable or you get a network or certificate error, stop and keep the error. Do not bypass certificate checks or switch to building GIS packages from source. You do not need to activate the environment or change PowerShell's execution policy for these commands.

#### 3\. Verify startup without Inspector

```powershell
.\\.venv-mapcp\\Scripts\\python.exe .\\check\_mcp\_stdio.py
```

Look for `STDIO DISCOVERY COMPLETE` and `no tools invoked`. The tool count can change with the checkout. This checks local startup and tool discovery, not forestry data access, mapping, or delivery. Stop here if you only need a startup check.
Use the explicit virtual-environment interpreter on either platform.
Running bare `python server.py` can select a Python installation that does
not have the MapCP dependencies. Keep virtual environments out of Git.

#### 4\. Open MCP Inspector (optional)

Use an approved Node.js version compatible with the approved Inspector release. Check that PowerShell can find both Node.js and npx:

```powershell
node --version
npx.cmd --version
```

Once the Inspector package download and launch are approved, run from the repository root:

```powershell
$python = (Resolve-Path '.\\.venv-mapcp\\Scripts\\python.exe').Path
$server = (Resolve-Path '.\\server.py').Path
npx.cmd @modelcontextprotocol/inspector "$python" "$server"
```

If approval specifies an Inspector version, append `@<approved-version>` to the package name in the command, replacing the placeholder with the approved version. Let Inspector start MapCP. Keep PowerShell open. If the browser does not open, use the local URL printed in the terminal. In Inspector, connect using STDIO and open the Tools tab. Keep Inspector local, leave authentication enabled, and do not share the session URL or token.

## Tool guide

In Inspector, connect to the local server and select **Tools → List Tools**. Use the display titles to find tools and the callable names below to identify the exact operations. The tool list and input schemas from your running checkout take precedence if they differ from this guide. A listed tool is not necessarily enabled, configured, or verified end to end.

Listing tools does not run them. Review a tool's exact inputs and obtain the applicable approval before downloads, remote submissions, mapping runs, or output writes.

Keep a local run log. After each successful step, record the exact value and the field it came from. A job ID, directory ID, filename, and checksum are not interchangeable. If an input expects a filename or folder name, enter the name only, not an absolute path. In the tables, `request.` means the field is inside the tool's `request` object. Keep LFPS contact email, credentials, and signed download URLs out of the log.

### 1 · Select and inspect the boundary

* **Need a boundary?** Use 1.0 to find public BIA boundary candidates and 1.1 to download the selected reference geometry. Then run 1.2.
* **Already have a project boundary shapefile?** Use 1.1b in a local Inspector session that launches `server.py` directly. Skip 1.0 and 1.1, then run 1.2 with the imported GeoJSON.

|Step|Callable name|What it does|Save → use next|
|-|-|-|-|
|1.0 · Find BIA Boundary Candidates|`find\_bia\_land\_area\_candidates`|Searches public BIA boundary records by name.|Selected record's `object\_id` → `object\_id` in 1.1.|
|1.1 · Download Selected BIA Boundary|`download\_bia\_land\_area`|Downloads the selected reference geometry.|Take the GeoJSON filename only from `boundary\_geojson` → `boundary\_filename` in 1.2.|
|1.1b · Import Existing Project Boundary|`importExistingProjectBoundary`|Converts a local shapefile to a MapCP GeoJSON and saves a source record. No network access.|Returned `boundary\_filename` → `boundary\_filename` in 1.2.|
|1.2 · Inspect Saved Boundary|`inspect\_mapping\_inputs`|Checks geometry, coordinate system, and acreage; writes a boundary-only GeoPackage and an inspection report.|After confirming the exact extent, use `boundary\_filename` → `request.boundary\_filename` in 3.0. For optional NAIP, also retain `boundary\_sha256` for `confirmNaipBoundary`. Do not substitute the GeoPackage for the GeoJSON.|

#### Import an existing shapefile in Inspector

In the repository root, create a `boundary\_intake` folder beside `server.py`. Keep each shapefile in its own subfolder, with its `.shp`, `.shx`, `.dbf`, and `.prj` files together. All four files must share the same base name.

```text
boundary\_intake/
└── test\_boundary/
    ├── test\_boundary.shp
    ├── test\_boundary.shx
    ├── test\_boundary.dbf
    └── test\_boundary.prj
```

For this example, enter these fields in **1.1b Import Existing Project Boundary**:

|Inspector field|Example|
|-|-|
|`boundary\_folder`|`test\_boundary`|
|`source\_filename`|`test\_boundary.shp`|
|`label`|`test\_boundary`|

Enter the folder name and shapefile name separately, not a path. Use lowercase letters, digits, and underscores for the label. The source must contain exactly one valid polygon or multipolygon feature with a known coordinate system. The importer does not choose features, dissolve them, repair geometry, or guess a coordinate system. If the file contains multiple features, prepare the intended boundary in ArcGIS Pro before importing it. Keep intake files and generated boundary files out of Git.

Run **1.2 Inspect Saved Boundary** with the exact returned `boundary\_filename`. For an imported shapefile, compare the inspected extent and acreage with the source in ArcGIS Pro before confirming the project boundary.

Neither a downloaded public reservation boundary nor an imported shapefile establishes authority or approves the area for mapping. Confirm the exact project boundary. Before a full-boundary run, inspect coverage, grid alignment, dimensions, service limits, and local compute and storage. If a limit blocks the run, do not silently shrink the boundary or substitute a sample.

### 2 · Optional NAIP imagery

Use NAIP for visual context, not classification unless a separate analytical use is approved. Skip this section if you only need candidate cover-type and forest-land maps. Catalog overlap, a completed download, and a verified tile inventory are not proof of complete imagery coverage.

#### Plan and download imagery

In checkouts where both confirmation and estimation are labeled `2.1`, use the title or callable name to distinguish them.

|Step or role|Callable name|What it does|Save → use next|
|-|-|-|-|
|2.0 · Inspect NAIP Availability|`inspectNaipAvailability`|Checks catalog overlap and imagery metadata and writes a local report without downloading imagery.|Keep the report and the inspected `boundary\_filename`.|
|2.1 · Confirm Boundary for NAIP|`confirmNaipBoundary`|Records the operator's selection of the inspected boundary. Does not save a plan or approve a download.|After reviewing 1.2, enter its exact `boundary\_filename` and `boundary\_sha256` and confirm your selection. Save `confirmation\_id` for 2.2.|
|2.1 · Estimate download|`estimateNaipDownload`|Estimates the tile workload and output size for USDA CONUS NAIP without saving a plan.|Keep the reviewed `boundary\_filename`, `resolution\_mode`, and `pixel\_size\_m` if applicable.|
|2.2 · Save NAIP Download Plan|`saveNaipDownloadPlan`|Saves a draft for the operator-confirmed boundary. Requires `confirmation\_id`; does not approve execution.|Save the returned `plan\_id` and `sha256` together.|
|Optional · Verify a Saved Plan|`reviewSavedNaipPlan`|Checks the saved draft and whether its boundary still matches.|Pass the saved values as `request.plan\_id` and `request.sha256`.|
|2.4 · Check NAIP Plan Readiness|`checkNaipPlanReadiness`|Reports blockers for the saved plan. Does not start a download.|Pass the saved `sha256` as `request.expected\_sha256` with the same `plan\_id`.|
|2.5 · Approve Saved NAIP Plan|`approveNaipDownloadPlan`|Records approval of the reviewed plan. Does not start a download.|Keep the same `plan\_id` and `expected\_sha256` for 2.6.|
|2.6 · Start NAIP Download|`startNaipDownload`|Starts the approved USDA NAIP download in the background.|Keep the same `plan\_id` and `expected\_sha256` for progress checks.|
|Status · Check Download Progress|`checkNaipDownloadProgress`|Reports local tile counts and the saved run status. Does not verify tile contents or coverage.|Reuse the saved plan ID and checksum; no new ID is needed.|
|Recovery · Resume Stopped Download|`resumeNaipDownload`|Resumes a stopped approved run, reusing tiles that already verify.|Reuse the same plan ID and checksum. Do not create a new plan just to resume.|

`sha256` and `expected\_sha256` here refer to the same saved-plan checksum, not a completed-job or mosaic checksum.

#### Create a visual-review mosaic only if needed

|Step|Callable name|What it does|Save → use next|
|-|-|-|-|
|2.7 · Preview Full Mosaic Inputs|`previewNaipReviewMosaic`|Checks local tiles against the saved plan without writing a TIFF. Does not certify boundary coverage.|Use `request.plan\_id` and `request.expected\_sha256`. Review the verified tile count and output name before approval.|
|2.8 · Approve Full Mosaic|`approveNaipReviewMosaic`|Records approval for the exact reviewed inputs and output name. Does not create a TIFF.|Save `mosaic\_approval\_id` for 2.9.|
|2.9 · Create Full Mosaic|`createNaipReviewMosaic`|Uses the local Windows ArcGIS Pro helper to create the approved TIFF. This is separate from the tile download.|Pass the same plan ID and checksum plus `request.mosaic\_approval\_id`. On success, use `mosaic\_filename` to locate the TIFF and open it in ArcGIS Pro for visual review.|

Download progress is not mosaic progress. If mosaic creation times out or returns an uncertain result, check for an active ArcGIS process or partial output before retrying. Do not reuse a consumed mosaic approval or use a partial TIFF. Do not restart the tile download just to recover a mosaic.

### 3 · Create candidate cover-type and forest-land maps

Run this workflow after confirming the project boundary. The 2.x NAIP workflow is not required before 3.0.

#### Prepare and collect LANDFIRE data

|Step|Callable name|What it does|Save → use next|
|-|-|-|-|
|3.0|`prepareFullBoundaryMapping`|Checks the approved boundary and prepares a local LANDFIRE request. Does not submit it.|`artifacts.preparation\_directory` → `request.preparation\_directory` in 3.1 and 3.2.|
|3.1|`previewVegetationDataRequest`|Shows the exact request, proposed limits, and request-bound token.|`summary.approval\_token` → `request.submission\_approval` in 3.2, only after human approval of that request.|
|3.2|`submitVegetationDataRequest`|Submits one approved request and records the job locally.|`artifacts.acquisition\_directory` → `request.acquisition\_directory` for status and collection. Keep `job\_id` separately.|
|3.2a|`checkVegetationDataJob`|Checks the submitted job and writes a local status report.|On successful completion, `artifacts.status\_report` → `request.status\_filename` in 3.3. Reuse the same acquisition directory.|
|3.3|`collectVegetationData`|Downloads and validates the completed bundle after approval.|Keep the same acquisition directory for rules review and mapping. Continue only if the collection is usable for mapping.|

A preview token binds the request; it does not authorize submission. If a submission has an unknown outcome, do not submit again until you know whether a job was issued. Provide LFPS contact email only at runtime for an approved submission.

#### Review and approve the cover-type rules

1. In **3.3a**, `reviewProposedCoverTypeRules`, start with the completed `request.acquisition\_directory`. Leave the proposal unset to review the observed vegetation codes and starter rules. If exporting a workbook, review and confirm the exact write separately.
2. If your local Inspector lists a **3.3b workbook import** step, use it to validate the edited workbook and save a draft review request. A workbook or draft request is not an approved crosswalk. For a proposal submitted directly in 3.3a, carry `source\_configuration.configuration\_sha256` into `request.proposal.source\_configuration\_sha256`.
3. Review the exact draft and unresolved decisions before approval. If your checkout lists a **3.3c approval** step, use its displayed schema for the approved review. Otherwise, use the approved configuration workflow for that checkout. Do not proceed to 3.4 until you have an approved crosswalk filename that applies to the selected acquisition. Do not pass a workbook, draft filename, or review digest as `crosswalk\_filename`.

Use approved, versioned forestry definitions and crosswalks for the selected project. Do not reuse another project's rules without approval. LANDFIRE labels represent modeled vegetation, not measured species composition or stand attributes. Preserve uncertainty and report coverage gaps. Unknown and NoData are not nonforest.

#### Preview, create, and package the maps

|Step|Callable name|What it does|Save → use next|
|-|-|-|-|
|3.4|`previewCandidateMapping`|Previews candidate acreage and patch counts using an explicitly selected approved crosswalk.|Returned preview directory ID → `request.preview\_directory` in 3.5. Keep the same `acquisition\_directory` and `crosswalk\_filename`.|
|3.5|`createBoundaryCandidateMaps`|Writes clipped candidate cover-type and forest-land rasters and supporting tables.|Keep the exact methods JSON filename for 3.6 and packaging.|
|3.6|`createRawCoverTypePolygons`|Creates raw connected same-class polygons and QC; also attempts to create an editable FileGDB.|Keep `raw\_run\_id` for the matching raw-polygon run and `output\_directory` to locate local files. For hosted export, pass `raw\_run\_id` as `request.raw\_run\_directory`, not the output path.|
|3.7 · Hosted export|`exportArcGisProReviewPackage`|Builds a ZIP and uploads it to configured private storage when enabled and approved. Omitting the raw-polygon run produces a raster-only intermediate.|Pass the exact `request.methods\_filename` and matching `request.raw\_run\_directory`. Keep `package\_id` for link renewal and the ZIP SHA-256 for integrity verification. Do not retain the signed URL in the run log.|
|3.7a · Build Local ArcGIS Pro Review Package|`buildLocalArcGisReviewPackage`|Packages existing outputs locally without uploading them. Use this route for local review when it is listed in your Inspector session.|Use the displayed input schema to select the methods record and matching raw-polygon run. On success, open the returned ZIP location, extract the package, and follow `OPEN\_IN\_ARCGIS\_PRO.md`.|

Local MCP does not make hosted export a local-only action. Approve the exact package inputs and the transfer before using 3.7. Hosted export is not a prerequisite for local ArcGIS Pro review. If packaging fails, inspect the failure and reuse suitable completed outputs; do not rerun classification just to rebuild a package.

Generalization is optional and requires separate approval. Keep the raw patches, original-class acreage and composition, membership, processing parameters, and before-and-after QC. Neither raw nor generalized polygons are stands.

### Alternate and diagnostic tools

Use these only when they appear in your running checkout and match the job you need to do.

|Callable name|What it does|What to keep straight|
|-|-|-|
|`recoverLandfireJobRecord`|Recreates a local record for an already-issued LFPS job without contacting the service.|Takes `prepared\_request\_filename` and `job\_id`. It is not a substitute for full-boundary recovery.|
|`inspectLandfireMappingInputs`|Inspects a compatible existing LFPS v2 collection for observed vegetation codes, alignment, and NoData. Does not classify.|Uses `collection\_manifest\_filename`; save the inspection report and code inventory for review.|
|`mapFromLandfireCollection`|Creates candidate rasters from a compatible existing LFPS v2 collection and an approved crosswalk.|Uses `collection\_manifest\_filename`; retain the generated methods JSON filename. This is an alternate route, not a required step after 3.5.|

## Review the delivered maps in ArcGIS Pro

A complete handoff includes the approved boundary and coverage information, both candidate rasters, raw connected same-class polygons in a GeoPackage, acreage summaries, review flags, a class codebook, sources and configuration, quality-control results, methods, limitations, and opening instructions. Check any companion files against the same run; do not assume every supporting artifact is in the ZIP. A raster-only export is an intermediate output.

1. Confirm the intended reviewer can access the package. For hosted delivery, share the temporary link only through an authorized channel. If renewal is needed, approve it separately and use the original `package\_id` rather than rebuilding the maps.
2. Verify the ZIP checksum when provided, extract the package, and follow its ArcGIS Pro opening instructions. Open both candidate rasters and the raw polygon layer. A file path or a successful download alone does not verify delivery.
3. Verify that the layers belong to the same run and cover the approved extent, or report where coverage is missing. Inspect class interpretation, NoData, polygon attributes, and acreage. Record the ArcGIS Pro version and review findings.

Agreement with source data and balanced acreage are not independent validation of classification accuracy. Outputs are preliminary planning aids, not field inventory, final management classes, or evidence of Tribal approval, ownership, trust status, or legal access.

!\[Mescalero pilot candidate cover-type patches in ArcGIS Pro](docs/images/mescalero-arcgis-pro-preview.png)

*Mescalero pilot preview. Raw candidate patches are review units, not stands or field-verified cover types.*

## For contributors

* [Repository working instructions](AGENTS.md) — start here before changing the code or documentation.
* [Project specification](docs/project-specification.md) — operational scope, forestry guardrails, and delivery acceptance criteria.

Use approved public data only. Keep credentials, signed download URLs, nonpublic plots, sensitive Tribal information, and runtime-only LANDFIRE contact email out of Git and run logs. Keep local boundary intake files and run-bound crosswalks and approval records out of Git. Confirm applicable license and redistribution terms before public release.

## Project history

The project began at the 2026 GSA MCP Hackathon, which ended November 20. Current development focuses on a practical local workflow for Tribal and BIA foresters.