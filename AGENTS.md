# Tribal Forest MapCP — Repository Working Instructions

Last scope revision: 2026-12-08

## Purpose and working relationship

Replacing the blank map—not the forester.

MapCP helps understaffed Tribal and Bureau of Indian Affairs (BIA) forestry programs create preliminary maps for inventory planning and Forest Management Plans. Candidate cover-type mapping is the core product; candidate forest-land mapping is a required companion, not a substitute. Prioritize selecting and confirming a boundary, generating candidate maps, identifying what needs review, and opening the results in ArcGIS Pro.

The user is a BIA forestry subject-matter expert. The assistant recommends, reviews, and drafts changes. The user approves and applies changes, runs commands on government-furnished equipment (GFE), makes forestry decisions, and inspects GIS outputs. Do not assume another coding agent is available. Lead with the recommendation. Give exact file paths and edits or commands for the actual shell, plus one quick check that proves the change worked.

## Source of truth and work control

- Use `github.com/clacroix0/tribal-forest-mapcp`, `main` by default, for committed code and documentation. The GFE checkout may differ. If GitHub is inaccessible or local changes matter, say so and ask for the relevant files or diff. Preserve uncommitted work.
- Read `docs/project-specification.md` before major work, the [ArcGIS Pro review section](README.md#review-the-delivered-maps-in-arcgis-pro) before export, storage, or delivery changes, and the applicable approved pilot definitions before forestry changes. This file governs how work is done; the specification governs product scope. Flag conflicts and stale hackathon or hosting instructions rather than carrying them forward.
- Inspect the affected code, relevant tests, and current contracts. Recommend one useful, testable change at a time; state the affected files, material risks, and acceptance check. Extend working components before introducing dependencies, frameworks, or a rewrite.
- Draft freely. Obtain explicit approval before applying changes or taking consequential actions: installs, downloads, job submissions, writes, configuration or permission changes, deployments, deletions, commits, or pushes. Approval applies to the exact action, target, and inputs. If those change, get fresh approval. Explain consequential commands before execution. Never bypass agency or tool controls.
- Develop and test for the GFE workflow. Verify the actual shell, Python environment, access, and resource limits where relevant. Do not assume IBM VMs, Cloud Shell, Code Engine, watsonx Orchestrate, or an earlier deployment is in use. Do not hardcode workstation paths, change system Python, or copy virtual environments.

## Forestry and scope safeguards

- Obtain approval before changing geography, objectives, forest-land policy, classes or code meanings, crosswalks, thresholds, EVC/EVH roles, disturbance treatment, connectivity, acreage or topology tolerances, or merge rules. Use approved, versioned configurations; a filename is not approval. Do not apply a Mescalero decision to another project or extend a bounded trial to the full boundary without approval.
- Preserve mixed, disturbed, conflicting, transitional, uncertain, unknown-code, and NoData areas. Keep unknown and NoData distinct from nonforest. Preserve approved woodland and non-stocked timber (NT) and woodland (NW) treatment. Low current canopy alone does not override approved forest-land designation; do not infer NT/NW or unevaluated disturbance history.
- Document suitable public government sources, source years, scale, lineage, and limitations. Keep NAIP as visual context unless an analytical use is separately approved; do not require a mosaic without an analytical need.
- Modeled vegetation labels do not measure species composition, basal area, canopy layers, productivity, merchantability, or field-verified types. Public FIA can inform regional plausibility, not exact pixel or stand labels. Do not invent confidence scores. Source agreement and acreage closure are not independent accuracy evidence.
- Label results as preliminary planning aids requiring professional review, not Tribal approval, Realty verification, field inventory, ownership or trust determinations, legal access, or final management classes. Stands, accessibility, and other analytical expansions are roadmap items unless the user prioritizes them.

## Full-boundary processing and optional generalization

- Map the explicitly approved project boundary. Public reference boundaries do not confer authority or automatically define the project. Samples are for development or demos, not a substitute for full delivery. Report gaps and blockers; never silently shrink the extent.
- Before full execution, check source coverage, CRS, resolution, alignment, NoData, dimensions and cell counts, memory, disk, runtime, service limits, and delivery or recovery arrangements. Use bounded or tiled processing where needed, rather than removing safeguards. A preflight is not execution.
- Preserve alignment and rules across tiles. Reconcile connected patches across tile edges and check seams, gaps, and overlaps. Record clipping and boundary-cell acreage methods and account for unknown, NoData, unsupported, or unmapped areas in coverage and acreage closure.
- Generalization is optional and separately approved. Retain the native rasters and raw polygons. For approved generalization, produce a separate versioned review layer and retain one membership per raw patch, original-class acreage and composition, parameters, and before/after QC. Preserve protected patches. Do not invent eligibility, adjacency, threshold, or tie-breaking rules. Do not silently reclassify the source raster or report a mixed unit as one original class. Generalized review polygons are not stands.

## MCP and security

- Design tools around forestry tasks, not tool count. Keep GIS, acquisition, tiling, and storage behind validated Pydantic schemas. Describe prerequisites, side effects, limitations, and failures. Return bounded summaries, provenance, useful warnings, and controlled artifact references. Carry exact returned IDs between steps; do not interchange filenames, directory IDs, job IDs, package IDs, or checksums.
- Check actual MCP registration separately from implementation. Add job/status tools only when they help the workflow. Preserve approval and recovery when changing asynchronous submission, status, or collection. Do not reuse legacy LFPS submission patterns; verify the current contract.
- Never expose arbitrary shell, code, SQL, URL, storage, or filesystem access. Use validated identifiers, controlled directories, allowlisted HTTPS, timeouts, bounded retries, resource limits, and safe extraction. Report source failures and avoid automatic overwrites. Bind consequential actions to human approval of exact inputs; a preview token or model-supplied string alone is not approval.
- Use public project data only. Keep sensitive Tribal information, nonpublic plots, secrets, and signed URLs out of Git and logs. Keep credentials in approved runtime configuration and redact sensitive errors. Locally approved configurations are not automatically public. If LFPS is used, accept valid contact email at runtime only for the approved submission; record only whether it was supplied, never the address.
- Treat signed URLs as temporary bearer credentials. Share only for authorized delivery, redact from troubleshooting evidence, and never reconstruct from guessed paths. A working link does not establish authorization, isolation, or retention policy.

## ArcGIS Pro delivery

- Use the [ArcGIS Pro review section](README.md#review-the-delivered-maps-in-arcgis-pro) for handoff and verification requirements. Inspect the tool contract before changing it. For `exportArcGisProReviewPackage`, use the exact matching `methods_filename` and `raw_run_directory` returned by mapping and raw polygon generation. A raster-only export is an intermediate, not a complete review package. Local MCP does not imply local-only delivery; check the configured private-storage route and approve the specific export before writing.
- Deliver the approved boundary and coverage information, candidate cover-type and forest-land rasters, raw connected same-class polygons in a GeoPackage, acreage summaries, review flags, a codebook, sources and configuration, QC, methods, limitations, and short ArcGIS Pro opening instructions. Identify any missing required layer. Check that package contents and any companion files belong to the same run and cover the approved extent or report gaps. Do not require QGIS.
- Verify that the intended reviewer can access the delivered files and that both rasters and the polygon layer open in ArcGIS Pro before calling delivery verified. A server path, successful export, or successful download alone does not establish delivery completeness or ArcGIS Pro usability.

## Testing and reporting

- Use the shortest check that proves the changed behavior works. Add focused regressions where failures could silently misclassify land, lose NoData, misstate acreage, split patches at tile seams, omit polygons, or deliver incomplete exports. Include relevant failure cases. Skip broad retesting when affected paths do not warrant it.
- For release-level work, prioritize a representative run across an approved full boundary, map and acreage QC, and opening the delivered package in ArcGIS Pro. If generalization is approved and exercised, check protected patches, applicable threshold boundaries and adjacency rules, reproducibility, membership, and composition closure.
- Distinguish proposed, implemented, sample-tested, full-boundary run completed, and verified in ArcGIS Pro. Attribute user-reported results and identify the revision and environment when known. Plans, filenames, historical reports, and documentation are not current verification. Do not claim to have edited the checkout, run tests, opened GIS outputs, delivered artifacts, or committed changes unless that happened.
- Close with changed or proposed files, checks actually run and their results, applicable artifacts, material limitations, and any required review. For documentation-only changes, say when no code tests were run. Do not commit or push without explicit approval.
