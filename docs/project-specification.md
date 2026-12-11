# Tribal Forest MapCP — Project Specification

Scope revision: 2026-12-08
Status: Under active development and testing for operational use. This document defines requirements, not deployment or release status.

## Purpose and scope

Replacing the blank map—not the forester.

Help Tribal and Bureau of Indian Affairs forestry programs prepare preliminary maps for inventory planning and Forest Management Plans. Candidate forest cover type is the primary product; candidate forest land is a required companion. The core workflow is to confirm a project boundary, review sources and rules, create candidate maps and raw patches, and review the delivered package in ArcGIS Pro.

Outputs support professional review. They are not field inventory, final stands or management classes, Tribal approval, Realty verification, or determinations of ownership, trust status, legal access, or management authority.

## Boundary, data, and forestry rules

- Map the explicitly approved project boundary. Public reference geometry is not approval or proof of authority. Report requested and processed extent, missing coverage, and NoData. Never silently shrink the area or substitute a sample.
- Use suitable public government data and record source versions, dates, scale, lineage, and limitations. Before execution, check coverage, CRS, alignment, dimensions, and service, memory, and storage limits. Process in bounded tiles when needed; reconcile same-class patches across tile edges and check for seams, gaps, and overlaps.
- Use approved, versioned cover schemes, crosswalks, and forest-land rules. Do not silently select a substitute. Obtain explicit approval before changing geography, class definitions, thresholds, EVC/EVH roles, disturbance treatment, connectivity, acreage tolerances, or merge rules. Local pilot rules are not defaults for other areas.
- Preserve and flag mixed, disturbed, conflicting, transitional, uncertain, and unknown-code areas. Unknown and NoData are not nonforest. Preserve approved woodland and NT/NW treatment; low canopy alone does not override it. Do not invent nonstocked assignments or confidence scores. Modeled vegetation labels are not measured species composition or stand attributes.
- NAIP is optional visual context unless a separate analytical use is approved. Generalization requires separate approval. Keep the original rasters and raw polygons, membership, original-class acreage and composition, parameters, and before/after QC. Generalized polygons are not stands. Stand delineation and accessibility are outside the core workflow unless explicitly prioritized.

## Operation and approval

Users currently run the MCP server and tools locally. The interface should guide users through forestry tasks, carry exact run references between steps, and report actionable failures or incomplete results. Preflight is not execution. Bind consequential actions to human approval of the exact inputs; a token alone is not authorization. Keep sensitive Tribal information, nonpublic plots, secrets, signed URLs, and runtime-only LFPS contact email out of Git and logs. Do not expose arbitrary shell, code, SQL, URL, storage, or filesystem access.

## Required delivery and acceptance

Deliver the approved boundary and coverage information, candidate cover-type and forest-land rasters, raw connected same-class polygons in a GeoPackage, acreage summaries, review flags, a codebook, sources and approved configuration, methods, QC, limitations, and short ArcGIS Pro opening instructions. A raster-only package is an intermediate, not a complete delivery.

A run is accepted for delivery review when:

1. The artifacts belong to the same run and cover the approved extent, or gaps are explicitly reported. Incomplete results are labeled as such.
2. Raw polygons match the candidate raster under the approved connectivity; geometry and acreage checks pass within documented tolerances. Record clipping, boundary-cell treatment, and NoData accounting.
3. The intended reviewer can access the delivered package and open both rasters and the raw polygons in ArcGIS Pro. Record review findings and material limitations.

Record tests and checks actually performed. Track implementation, sample testing, full-boundary execution, and ArcGIS Pro verification separately. Source agreement, acreage closure, and visual plausibility do not establish independent classification accuracy.

## Related documents

- [README](../README.md): local setup, current tool guide, and run-reference handoffs.
- [AGENTS.md](../AGENTS.md): development, review, and change-approval practices.
- [Review the delivered maps in ArcGIS Pro](../README.md#review-the-delivered-maps-in-arcgis-pro): package contents, reviewer access, and verification.
