r"""Crosswalk decisions workbook: make a fill-in Excel sheet for an acquisition, then
turn the filled sheet into the request JSON used by crosswalk_configuration_save.py.

Standard library only (no openpyxl). Never saves or approves a crosswalk.

  python crosswalk_workbook.py make  bacq_<id>
  python crosswalk_workbook.py build crosswalk_work\<workbook>.xlsx
  python crosswalk_workbook.py shas  crosswalk_work\<request>.json --id <crosswalk id> --version <version>
"""
import argparse
import csv
import io
import json
import re
import sys
import zipfile
from pathlib import Path
from datetime import datetime, timezone
from xml.sax.saxutils import escape
import xml.etree.ElementTree as ET

SHEET_INSTR = "Instructions"
SHEET_COVER = "Covertypes"
SHEET_XWALK = "CrossWalk"
EVIDENCE = ["source_evt_code", "official_name", "evt_group", "evt_lifeform",
            "evt_class", "approx_acres"]
ENTRY = ["selected_covertype", "forest_land"]
HEADERS = EVIDENCE + ENTRY
OPTIONS_HEADER = "covertype_options"
OPTION_ROWS = 400          # rows covered by the dropdown
OPTION_STYLED_ROWS = 200   # rows shaded yellow as the input area
FIRST_OUTPUT_CODE = 1
NOTE = "Selected in the operator decisions workbook."
REF_COLUMNS = {"evt_name": "EVT_NAME", "evt_group": "EVT_GP_N",
               "evt_lifeform": "EVT_LF", "evt_class": "EVT_CLASS"}
BINDING_KEYS = ("acquisition_directory", "source_configuration_sha256", "evt_code_count")


class WorkbookError(ValueError):
    pass


def _require(cond, msg):
    if not cond:
        raise WorkbookError(msg)


def _col(i):
    s = ""
    i += 1
    while i:
        i, r = divmod(i - 1, 26)
        s = chr(65 + r) + s
    return s


def _cell(ref, value, style=0):
    if value is None or value == "":
        return f'<c r="{ref}" s="{style}"/>'
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return f'<c r="{ref}" s="{style}"><v>{value}</v></c>'
    return (f'<c r="{ref}" s="{style}" t="inlineStr"><is><t xml:space="preserve">'
            f'{escape(str(value))}</t></is></c>')


def _sheet(rows, widths, styles=None, extra="", freeze=True, row_styles=None):
    """styles: per-column style for data rows; row 1 uses the header style when freeze=True;
    row_styles: {row_number: style} overrides a whole row."""
    row_styles = row_styles or {}
    out = ['<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
           '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">']
    if freeze:
        out.append('<sheetViews><sheetView workbookViewId="0"><pane ySplit="1" '
                   'topLeftCell="A2" activePane="bottomLeft" state="frozen"/></sheetView></sheetViews>')
    out.append("<cols>" + "".join(
        f'<col min="{i+1}" max="{i+1}" width="{w}" customWidth="1"/>' for i, w in enumerate(widths)) + "</cols>")
    out.append("<sheetData>")
    for r, row in enumerate(rows, start=1):
        cells = []
        for c, v in enumerate(row):
            if r in row_styles:
                style = row_styles[r]
            elif freeze and r == 1:
                style = 1
            else:
                style = styles[c] if styles and c < len(styles) else 0
            cells.append(_cell(f"{_col(c)}{r}", v, style))
        out.append(f'<row r="{r}">' + "".join(cells) + "</row>")
    out.append("</sheetData>")
    out.append(extra)
    out.append("</worksheet>")
    return "".join(out)


STYLES = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
    '<fonts count="2"><font><sz val="11"/><name val="Calibri"/></font>'
    '<font><b/><sz val="11"/><name val="Calibri"/></font></fonts>'
    '<fills count="5"><fill><patternFill patternType="none"/></fill>'
    '<fill><patternFill patternType="gray125"/></fill>'
    '<fill><patternFill patternType="solid"><fgColor rgb="FFD9E1F2"/></patternFill></fill>'
    '<fill><patternFill patternType="solid"><fgColor rgb="FFEDEDED"/></patternFill></fill>'
    '<fill><patternFill patternType="solid"><fgColor rgb="FFFFF2CC"/></patternFill></fill></fills>'
    '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
    '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
    '<cellXfs count="5">'
    '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
    '<xf numFmtId="0" fontId="1" fillId="2" borderId="0" xfId="0" applyFont="1" applyFill="1"/>'
    '<xf numFmtId="0" fontId="0" fillId="3" borderId="0" xfId="0" applyFill="1"/>'
    '<xf numFmtId="0" fontId="0" fillId="4" borderId="0" xfId="0" applyFill="1"/>'
    '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0" applyAlignment="1">'
    '<alignment wrapText="1" vertical="top"/></xf>'
    '</cellXfs><cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>'
    '<dxfs count="1"><dxf><fill><patternFill patternType="solid"><fgColor rgb="FFFFC7CE"/>'
    '<bgColor rgb="FFFFC7CE"/></patternFill></fill></dxf></dxfs></styleSheet>'
)


def _instruction_rows(info):
    text = [
        ("Crosswalk workbook - instructions", 1),
        ("Purpose: assign every LANDFIRE EVT code found inside your boundary to a cover type your "
         "program uses, and say whether it is forest land. The result is a preliminary planning aid, "
         "not Tribal approval, a field inventory, or a final management class.", 4),
        ("", 0),
        ("Step 1 - Covertypes sheet (do this first)", 1),
        ("Type the cover types your program wants to use, one per row, in the yellow column. Use your "
         "own names exactly as you want them to appear on the map. Avoid blank gaps and duplicate names. "
         "This list feeds the dropdown on the CrossWalk sheet; the dropdown stays empty until you add names.", 4),
        ("", 0),
        ("Step 2 - CrossWalk sheet", 1),
        ("Each row is one LANDFIRE EVT code found in your boundary, with its official name, group, lifeform, "
         "class and acres (grey cells; do not edit them). For every row, pick selected_covertype from the "
         "dropdown and pick Yes or No for forest_land. Blank cells show red and every row must be filled. "
         "Several EVT codes can share one cover type, but all codes that share a cover type must have the "
         "same forest_land answer. Do not change headers or delete or reorder rows.", 4),
        ("", 0),
        ("Step 3 - Save and check", 1),
        ("Save as .xlsx. Then run: python crosswalk_workbook.py build <path to this file>. It reports any "
         "problem row, runs the existing read-only review, and writes a request file only if the review "
         "accepts it. It does not approve or save a crosswalk.", 4),
        ("Approval is a separate step: the operator reviews and confirms the request in the local terminal "
         "(crosswalk_configuration_save.py). Mapping happens only after that.", 4),
        ("", 0),
        ("Do not edit - source binding (keeps this sheet tied to its acquisition)", 1),
    ]
    rows, styles = [], {}
    for i, (t, s) in enumerate(text, start=1):
        rows.append([t])
        styles[i] = s
    for k in BINDING_KEYS:
        if k in info:
            rows.append([k, info[k]])
            styles[len(rows)] = 2
    return rows, styles


def write_workbook(path, rows, info):
    """rows: list of dicts with EVIDENCE keys. Sheet order: Instructions, Covertypes, CrossWalk."""
    path = Path(path)
    _require(not path.exists(), f"Refusing to overwrite existing file: {path.name}")
    n = len(rows)
    last = n + 1
    info = dict(info, evt_code_count=n)

    sheet2 = _sheet([[OPTIONS_HEADER]] + [[""] for _ in range(OPTION_STYLED_ROWS)], [60], [3])

    ev_rows = [[r[k] for k in EVIDENCE] for r in rows]
    xw = [HEADERS] + [list(x) + ["", ""] for x in ev_rows]
    xw_styles = [2] * len(EVIDENCE) + [3, 3]
    ct_col, fl_col = _col(len(EVIDENCE)), _col(len(EVIDENCE) + 1)
    extra = (
        f'<conditionalFormatting sqref="{ct_col}2:{fl_col}{last}"><cfRule type="expression" '
        f'dxfId="0" priority="1"><formula>LEN({ct_col}2)=0</formula></cfRule></conditionalFormatting>'
        f'<dataValidations count="2">'
        f'<dataValidation type="list" allowBlank="0" showErrorMessage="1" errorStyle="stop" '
        f'errorTitle="Cover type" error="Pick a name from the list (add names on the Covertypes sheet first)." '
        f'sqref="{ct_col}2:{ct_col}{last}"><formula1>{SHEET_COVER}!$A$2:$A${OPTION_ROWS + 1}</formula1></dataValidation>'
        f'<dataValidation type="list" allowBlank="0" showErrorMessage="1" errorStyle="stop" '
        f'errorTitle="Forest land" error="Choose Yes or No." '
        f'sqref="{fl_col}2:{fl_col}{last}"><formula1>"Yes,No"</formula1></dataValidation>'
        f'</dataValidations>'
    )
    sheet3 = _sheet(xw, [14, 52, 34, 22, 26, 12, 32, 12], xw_styles, extra)

    irows, istyles = _instruction_rows(info)
    sheet1 = _sheet(irows, [110, 70], freeze=False, row_styles=istyles)

    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        + "".join(f'<Override PartName="/xl/worksheets/sheet{i}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>' for i in (1, 2, 3))
        + '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/></Types>')
    root_rels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                 '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                 '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>')
    workbook = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
                'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>'
                f'<sheet name="{SHEET_INSTR}" sheetId="1" r:id="rId1"/>'
                f'<sheet name="{SHEET_COVER}" sheetId="2" r:id="rId2"/>'
                f'<sheet name="{SHEET_XWALK}" sheetId="3" r:id="rId3"/></sheets></workbook>')
    wb_rels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
               '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
               + "".join(f'<Relationship Id="rId{i}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet{i}.xml"/>' for i in (1, 2, 3))
               + '<Relationship Id="rId4" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/></Relationships>')
    with zipfile.ZipFile(path, "x", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", content_types)
        z.writestr("_rels/.rels", root_rels)
        z.writestr("xl/workbook.xml", workbook)
        z.writestr("xl/_rels/workbook.xml.rels", wb_rels)
        z.writestr("xl/styles.xml", STYLES)
        z.writestr("xl/worksheets/sheet1.xml", sheet1)
        z.writestr("xl/worksheets/sheet2.xml", sheet2)
        z.writestr("xl/worksheets/sheet3.xml", sheet3)
    return path


NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
      "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
      "pr": "http://schemas.openxmlformats.org/package/2006/relationships"}


def _colnum(ref):
    letters = re.match(r"[A-Z]+", ref).group(0)
    n = 0
    for ch in letters:
        n = n * 26 + ord(ch) - 64
    return n - 1


def read_workbook(path):
    """Return {sheet_name: [row lists of strings]} from an .xlsx (Excel- or script-saved)."""
    with zipfile.ZipFile(path) as z:
        names = set(z.namelist())
        shared = []
        if "xl/sharedStrings.xml" in names:
            for si in ET.fromstring(z.read("xl/sharedStrings.xml")).findall("m:si", NS):
                shared.append("".join(t.text or "" for t in si.iter("{%s}t" % NS["m"])))
        rels = {r.get("Id"): r.get("Target") for r in
                ET.fromstring(z.read("xl/_rels/workbook.xml.rels")).findall("pr:Relationship", NS)}
        out = {}
        for sh in ET.fromstring(z.read("xl/workbook.xml")).find("m:sheets", NS):
            target = rels[sh.get("{%s}id" % NS["r"])].lstrip("/")
            target = target if target.startswith("xl/") else "xl/" + target
            rows = []
            for row in ET.fromstring(z.read(target)).iter("{%s}row" % NS["m"]):
                vals = {}
                for c in row.findall("m:c", NS):
                    t, v = c.get("t"), c.find("m:v", NS)
                    if t == "inlineStr":
                        text = "".join(x.text or "" for x in c.iter("{%s}t" % NS["m"]))
                    elif v is None:
                        text = ""
                    elif t == "s":
                        text = shared[int(v.text)]
                    else:
                        text = v.text or ""
                    vals[_colnum(c.get("r"))] = text
                rows.append([vals.get(i, "") for i in range(max(vals) + 1)] if vals else [])
            out[sh.get("name")] = rows
    return out


def _fmt_number(text):
    try:
        f = float(text)
    except (TypeError, ValueError):
        return text
    return str(int(f)) if f == int(f) else str(f)


def _header_index(rows, needed, sheet):
    _require(rows, f"The '{sheet}' sheet is empty.")
    head = [str(x).strip() for x in rows[0]]
    missing = [h for h in needed if h not in head]
    _require(not missing, f"The '{sheet}' sheet is missing header(s) {missing}; do not rename or delete headers.")
    return {h: head.index(h) for h in needed}


def build_proposal(sheets):
    """Validate the filled workbook and return (acquisition, source_sha, proposal_dict, summary)."""
    for name in (SHEET_INSTR, SHEET_COVER, SHEET_XWALK):
        _require(name in sheets, f"Workbook is missing the '{name}' sheet.")
    info = {}
    for r in sheets[SHEET_INSTR]:
        if len(r) > 1 and r[0] in BINDING_KEYS:
            info[r[0]] = str(r[1]).strip()
    acq, sha = info.get("acquisition_directory", ""), info.get("source_configuration_sha256", "")
    _require(re.fullmatch(r"bacq_[A-Za-z0-9_-]+", acq or ""), "Instructions sheet: invalid acquisition_directory.")
    _require(re.fullmatch(r"[0-9a-f]{64}", sha or ""), "Instructions sheet: invalid source_configuration_sha256.")

    oc = _header_index(sheets[SHEET_COVER], [OPTIONS_HEADER], SHEET_COVER)[OPTIONS_HEADER]
    allowed = []
    for r in sheets[SHEET_COVER][1:]:
        if len(r) > oc and str(r[oc]).strip():
            allowed.append(str(r[oc]).strip())
    _require(allowed, "The Covertypes sheet is empty; list your cover types there first.")
    folded = {}
    for name in allowed:
        other = folded.setdefault(name.casefold(), name)
        _require(other == name, f"Covertypes list has names differing only by case: '{other}' / '{name}'.")
    _require(len(set(allowed)) == len(allowed), "Covertypes list has duplicate names.")
    allowed_set = set(allowed)

    xi = _header_index(sheets[SHEET_XWALK], HEADERS, SHEET_XWALK)
    problems, decisions, codes_seen = [], [], set()
    for line, row in enumerate(sheets[SHEET_XWALK][1:], start=2):
        get = lambda k: (str(row[xi[k]]).strip() if len(row) > xi[k] else "")
        if not any(str(x).strip() for x in row):
            continue
        code_text = _fmt_number(get("source_evt_code"))
        if not re.fullmatch(r"-?\d+", code_text):
            problems.append(f"Row {line}: invalid source_evt_code '{get('source_evt_code')}'.")
            continue
        code = int(code_text)
        if code in codes_seen:
            problems.append(f"Row {line}: duplicate source_evt_code {code}.")
        codes_seen.add(code)
        ctype, fl = get("selected_covertype"), get("forest_land")
        if not ctype:
            problems.append(f"Row {line} (EVT {code}): selected_covertype is blank.")
        elif ctype not in allowed_set:
            problems.append(f"Row {line} (EVT {code}): '{ctype}' is not in the Covertypes list.")
        if fl not in ("Yes", "No"):
            problems.append(f"Row {line} (EVT {code}): forest_land must be Yes or No.")
        try:
            acres = float(get("approx_acres") or 0)
        except ValueError:
            acres = 0.0
        decisions.append({"code": code, "name": get("official_name"), "covertype": ctype,
                          "forest": fl, "acres": acres})
    _require(decisions, "CrossWalk sheet has no rows.")
    expected = info.get("evt_code_count", "")
    if expected.isdigit() and int(expected) != len(decisions):
        problems.append(f"CrossWalk has {len(decisions)} EVT rows but the workbook was made with {expected}; "
                        "a row was added or deleted.")
    by_type = {}
    for d in decisions:
        by_type.setdefault(d["covertype"], []).append(d)
    for ctype, items in by_type.items():
        answers = {d["forest"] for d in items if d["forest"] in ("Yes", "No")}
        if ctype and len(answers) > 1:
            problems.append(f"Cover type '{ctype}' mixes forest_land Yes and No for EVT codes "
                            f"{[d['code'] for d in items]}; split it or make them agree.")
    _require(not problems, "Workbook needs fixes:\n- " + "\n- ".join(problems))

    order = [n for n in allowed if n in by_type]
    code_of = {n: FIRST_OUTPUT_CODE + i for i, n in enumerate(order)}
    proposal = {
        "source_configuration_sha256": sha,
        "classes": [{"output_code": code_of[n], "label": n, "rationale": NOTE} for n in order],
        "decisions": [{"source_evt_code": d["code"], "output_code": code_of[d["covertype"]],
                       "proposed_forest_land": d["forest"] == "Yes", "rationale": NOTE,
                       "unresolved": [] if d["name"] else ["Official label unavailable."]}
                      for d in decisions],
    }
    summary = [{"covertype": n, "output_code": code_of[n], "evt_codes": [d["code"] for d in by_type[n]],
                "forest_land": by_type[n][0]["forest"],
                "acres": round(sum(d["acres"] for d in by_type[n]), 2)} for n in order]
    return acq, sha, proposal, summary


def find_key(obj, key):
    """Return the first value stored under `key` anywhere in nested dicts/lists, else None."""
    if isinstance(obj, dict):
        if key in obj:
            return obj[key]
        for v in obj.values():
            found = find_key(v, key)
            if found is not None:
                return found
    elif isinstance(obj, list):
        for v in obj:
            found = find_key(v, key)
            if found is not None:
                return found
    return None


# ---- repo-dependent wrappers -------------------------------------------------

def _paths(args):
    return Path(args.outputs).resolve(), Path(args.project_data).resolve(), Path(args.out_dir)


def cmd_make(args):
    from source_configuration_workflow import SourceReviewRequest, review_source_configuration, _reference
    outputs, pdata, out_dir = _paths(args)
    acq = args.acquisition
    result = review_source_configuration(outputs, pdata, SourceReviewRequest(acquisition_directory=acq))
    _require(str(result.get("status", "")).startswith("draft_review_complete"),
             "Review did not complete: " + json.dumps(result, default=str)[:800])
    sha = result["source_configuration"]["configuration_sha256"]
    observed = {int(e["source_evt_code"]) for e in result["source_configuration"]["entries"]}

    ref = {}
    reader = csv.DictReader(io.StringIO(_reference(pdata).decode("utf-8-sig")))
    need = ["VALUE"] + list(REF_COLUMNS.values())
    _require(all(c in (reader.fieldnames or []) for c in need),
             f"Pinned LANDFIRE table is missing columns: {[c for c in need if c not in (reader.fieldnames or [])]}")
    for r in reader:
        if re.fullmatch(r"-?\d+", r["VALUE"].strip()):
            ref[int(r["VALUE"])] = r

    acres = {}
    with open(outputs / acq / "evt_codes_in_boundary.csv", encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            acres[int(r["evt_code"])] = round(float(r["acres"]), 2)
    _require(set(acres) == observed, "evt_codes_in_boundary.csv and the review disagree on EVT codes; stopping.")

    rows = []
    for code in sorted(observed):
        r = ref.get(code, {})
        rows.append({"source_evt_code": code,
                     "official_name": r.get("EVT_NAME", "") or "",
                     "evt_group": r.get("EVT_GP_N", "") or "",
                     "evt_lifeform": r.get("EVT_LF", "") or "",
                     "evt_class": r.get("EVT_CLASS", "") or "",
                     "approx_acres": acres[code]})
    out_dir.mkdir(exist_ok=True)
    if args.project_name:
        _require(re.fullmatch(r"[A-Za-z0-9_-]{1,40}", args.project_name),
                 "--project-name may use only letters, numbers, underscore, and hyphen (40 max).")
        stem = f"{args.project_name}_Crosswalk_Decisions_{datetime.now(timezone.utc):%Y-%m-%d}"
    else:
        stem = f"{acq}_decisions"
    path = write_workbook(out_dir / f"{stem}.xlsx", rows,
                          {"acquisition_directory": acq, "source_configuration_sha256": sha})
    missing = [r["source_evt_code"] for r in rows if not r["official_name"]]
    print(f"Wrote {path} ({len(rows)} EVT codes).")
    if missing:
        print(f"Codes with no official name in the pinned table (kept, flagged): {missing}")


def cmd_build(args):
    from source_configuration_workflow import SourceReviewRequest, review_source_configuration
    outputs, pdata, out_dir = _paths(args)
    acq, sha, proposal, summary = build_proposal(read_workbook(args.workbook))
    request = {"acquisition_directory": acq, "proposal": proposal}
    result = review_source_configuration(outputs, pdata, SourceReviewRequest.model_validate(request))
    ok = str(result.get("status", "")).startswith("draft_review_complete")
    _require(ok, "The review rejected this proposal: " + json.dumps(result, default=str)[:1200])
    target = out_dir / (Path(args.workbook).stem + "_request.json")
    _require(not target.exists(), f"Refusing to overwrite existing file: {target.name}")
    target.write_text(json.dumps(request, indent=2), encoding="utf-8")
    print(f"Review accepted the proposal. Wrote {target}")
    for s in summary:
        print(f"  {s['output_code']:>4}  {s['covertype']}  forest_land={s['forest_land']}  "
              f"{s['acres']} acres  EVT {s['evt_codes']}")
    print("Nothing was approved or saved. To get the approval command, run: "
          f"python crosswalk_workbook.py shas {target} --id <crosswalk id> --version <version>")


def cmd_shas(args):
    """Read-only: re-run the review on a request file and print the exact approval command."""
    from source_configuration_workflow import SourceReviewRequest, review_source_configuration
    outputs, pdata, _ = _paths(args)
    request = json.loads(Path(args.request).read_text(encoding="utf-8"))
    result = review_source_configuration(outputs, pdata, SourceReviewRequest.model_validate(request))
    _require(str(result.get("status", "")).startswith("draft_review_complete"),
             "The review rejected this request: " + json.dumps(result, default=str)[:800])
    source = result["source_configuration"]["configuration_sha256"]
    proposal = find_key(result.get("proposal"), "proposal_sha256")
    review = find_key(result.get("review"), "review_sha256")
    _require(source and proposal and review,
             "Could not find all three hashes in the review result. "
             f"source={bool(source)} proposal={bool(proposal)} review={bool(review)}; "
             f"review keys: {sorted(result.get('review', {}))[:20] if isinstance(result.get('review'), dict) else type(result.get('review'))}")
    print("Hashes from the read-only review (nothing was saved):")
    print(f"  source   {source}\n  proposal {proposal}\n  review   {review}")
    print("\nApproval command (it will ask you to confirm in the terminal):")
    print(f"python -B .\\crosswalk_configuration_save.py {args.request} --id {args.id} --version {args.version} "
          f"--source-sha256 {source} --proposal-sha256 {proposal} --review-sha256 {review}")


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--outputs", default="outputs")
    p.add_argument("--project-data", default="project_data")
    p.add_argument("--out-dir", default="crosswalk_work")
    sub = p.add_subparsers(dest="cmd", required=True)
    m = sub.add_parser("make"); m.add_argument("acquisition"); m.add_argument("--project-name"); m.set_defaults(fn=cmd_make)
    b = sub.add_parser("build"); b.add_argument("workbook"); b.set_defaults(fn=cmd_build)
    s = sub.add_parser("shas"); s.add_argument("request")
    s.add_argument("--id", required=True); s.add_argument("--version", required=True); s.set_defaults(fn=cmd_shas)
    args = p.parse_args(argv)
    try:
        args.fn(args)
    except WorkbookError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
