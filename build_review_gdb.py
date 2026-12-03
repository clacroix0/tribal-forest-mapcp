import sys, os, arcpy

gpkg, out_folder = sys.argv[1], sys.argv[2]
name = os.path.basename(os.path.dirname(gpkg)) + "_review"
src = gpkg + r"\main.candidate_cover_type_raw_patches"
DROP = ["output_label", "candidate_code", "candidate_name", "cell_count", "area_m2",
        "review_flag_scope", "crosswalk_id", "crosswalk_version", "cover_scheme_id",
        "cover_scheme_version", "connectivity", "geometry_stage", "source_raster",
        "source_methods", "provenance_reference"]
FLC = {
    "FLCForest": ["Woodland", "Timberland"],
    "FLCCommercial": ["Commercial", "NonCommercial"],
    "FLCProductive": ["Productive", "Unproductive"],
    "FLCAccessibility": ["Accessible", "Inaccessible"],
    "FLCReserve": ["Reserved", "Unreserved"],
}
if not arcpy.Exists(src):
    raise SystemExit(f"Cannot find {src}")
gdb = arcpy.management.CreateFileGDB(out_folder, name).getOutput(0)
fc = arcpy.management.CopyFeatures(src, os.path.join(gdb, "preliminary_cover_type_polygons")).getOutput(0)
have = {f.name for f in arcpy.ListFields(fc)}
arcpy.management.DeleteField(fc, [d for d in DROP if d in have])
for field, values in FLC.items():
    arcpy.management.CreateDomain(gdb, field + "_dom", field, "TEXT", "CODED")
    for v in values:
        arcpy.management.AddCodedValueToDomain(gdb, field + "_dom", v, v)
    arcpy.management.AddField(fc, field, "TEXT", field_length=20)
    arcpy.management.AssignDomainToField(fc, field, field + "_dom")
print(gdb, arcpy.management.GetCount(fc))