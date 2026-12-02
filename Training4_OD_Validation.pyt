"""Compare Training 4 ArcGIS Pro and FlowMap OD times by postal-code pair."""

import csv
import io
import math
import re
import struct
from datetime import datetime
from pathlib import Path, PurePosixPath
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile

import arcpy
import numpy as np


SCENARIOS = (
    ("Current", "Original", "ORG_FORTH", "ORG_BACK"),
    ("BuiltUp", "Built_up", "LAX_FORTH", "LAX_BACK"),
    ("Economic", "Economic", "MIN_FORTH", "MIN_BACK"),
    ("Natural", "Natural", "BAS_FORTH", "BAS_BACK"),
    ("Straight", "Straight", "STR_FORTH", "STR_BACK"),
)
PC4_DBF = "PC4_0601.dbf"


class Toolbox:
    def __init__(self):
        self.label = "Training 4 - OD Validation"
        self.alias = "training4odvalidation"
        self.tools = [CompareFlowMapODTables]


class CompareFlowMapODTables:
    def __init__(self):
        self.label = "Compare FlowMap and ArcGIS OD Tables"
        self.description = "Compare all five Training 4 scenarios by ordered origin and destination PC4 codes."

    def getParameterInfo(self):
        def param(label, name, kind, output=False):
            return arcpy.Parameter(displayName=label, name=name, datatype=kind,
                                   parameterType="Derived" if output else "Required",
                                   direction="Output" if output else "Input")
        archive = param("FlowMap Reference ZIP", "reference_zip", "DEFile")
        archive.filter.list = ["zip"]
        gdb = param("ArcGIS Output Geodatabase", "arcgis_gdb", "DEWorkspace")
        gdb.filter.list = ["Local Database"]
        prefix = param("Batch Table Prefix", "batch_prefix", "GPString")
        prefix.value = "T4_Batch"
        tolerance = param("Absolute Difference Tolerance (seconds)", "tolerance", "GPDouble")
        tolerance.value = 0.01
        report_folder = param("Report Folder", "report_folder", "DEFolder")
        report = param("Comparison Report ZIP", "report_zip", "DEFile", True)
        return [archive, gdb, prefix, tolerance, report_folder, report]

    def execute(self, parameters, messages):
        archive, gdb, prefix, tolerance, folder = (p.valueAsText for p in parameters[:5])
        try:
            parameters[5].value = compare(archive, gdb, prefix, float(tolerance), folder)
        except (ValueError, KeyError, OSError, BadZipFile) as exc:
            arcpy.AddError(str(exc))
            raise arcpy.ExecuteError from exc


def require(condition, message):
    if not condition:
        raise ValueError(message)


def index_archive(z):
    names = {PC4_DBF.casefold()}
    names.update(f"{stem}.{ext}".casefold() for stem, _, _, _ in SCENARIOS
                 for ext in ("010", "012", "014", "015"))
    out = {}
    for item in z.infolist():
        if item.is_dir():
            continue
        name = PurePosixPath(item.filename.replace("\\", "/")).name.casefold()
        if name in names:
            require(name not in out, f"The ZIP contains multiple copies of {name}.")
            out[name] = item
    missing = names - out.keys()
    require(not missing, "Missing FlowMap files in ZIP: " + ", ".join(sorted(missing)))
    return out


def read_pc4(blob):
    require(len(blob) >= 32, "The postal-zone DBF header is incomplete.")
    count, start, record_len = struct.unpack_from("<IHH", blob, 4)
    require(count > 0 and start >= 33 and record_len > 1 and start + count * record_len <= len(blob),
            "The postal-zone DBF record lengths are invalid.")
    offset = 1
    field = None
    for pos in range(32, start - 1, 32):
        desc = blob[pos:pos + 32]
        if len(desc) < 32 or desc[0] == 13:
            break
        label = desc[:11].split(b"\0", 1)[0].decode("ascii")
        width = desc[16]
        if label.upper() == "LABEL":
            field = (offset, width)
            break
        offset += width
    require(field is not None, f"{PC4_DBF} does not contain LABEL.")
    offset, width = field
    require(width > 0 and offset + width <= record_len, "The DBF LABEL field has an invalid width.")
    labels = []
    for k in range(count):
        pos = start + k * record_len
        require(blob[pos:pos + 1] == b" ", "The reference DBF contains a deleted or invalid PC4 record.")
        label = blob[pos + offset:pos + offset + width].strip().decode("ascii")
        require(re.fullmatch(r"[0-9]{4}", label) is not None, f"Invalid PC4 label: {label!r}.")
        labels.append(label)
    require(len(set(labels)) == count, "FlowMap PC4 labels are not unique.")
    return labels


def read_flowmap(z, files, stem, forward, backward, n):
    def read(ext):
        return z.read(files[f"{stem}.{ext}".casefold()])
    lines = read("010").decode("latin1").splitlines()
    header = {k.strip().lower(): v.strip() for k, v in zip(lines[::2], lines[1::2])}
    require(header.get("type") == "12" and header.get("impunit$", "").lower() == "seconds",
            f"{stem}: expected a FlowMap network travel-time matrix in seconds.")
    require(header.get("out attfield$") == forward and header.get("home attfield$") == backward,
            f"{stem}: wrong directional cost fields; expected {forward} and {backward}.")
    require(all(header.get(key, "").lower() == PC4_DBF.lower() for key in ("rowfile$", "colfile$"))
            and header.get("rowrec") == header.get("colrec") == str(n),
            f"{stem}: row or column identifiers do not match {PC4_DBF}.")
    raw = read("012")
    require(len(raw) == 16 + 8 * n * n, f"{stem}: unexpected size of FlowMap matrix.")
    matrix = np.frombuffer(raw, dtype="<f8", offset=16).reshape((n, n))
    require(np.isfinite(matrix).all() and (matrix >= 0).all(), f"{stem}: invalid travel time in matrix.")
    vmax = float(header["diameter"].replace(",", "."))
    require(math.isclose(float(matrix.max()), vmax, rel_tol=0, abs_tol=0.01),
            f"{stem}: matrix maximum does not match the FlowMap header.")
    for ext, axis in (("014", matrix.T), ("015", matrix)):
        raw_index = read(ext)
        require(len(raw_index) == 8 + 4 * n * n, f"{stem}: unexpected size of FlowMap index {ext}.")
        order = np.frombuffer(raw_index, dtype="<i4", offset=8).reshape((n, n)) - 1
        require(order.min() >= 0 and order.max() < n, f"{stem}: invalid FlowMap index {ext}.")
        require((np.diff(np.take_along_axis(axis, order, axis=1), axis=1) >= -1e-6).all(),
                f"{stem}: FlowMap matrix ordering failed its {ext} index check.")
    return matrix


def matrix_from_arcgis_rows(rows, labels, table_name):
    n = len(labels)
    position = {label: k for k, label in enumerate(labels)}
    arr = np.full(n*n, np.nan, dtype=np.float64)
    count = 0
    for origin, dest, seconds in rows:
        i = position.get(origin)
        j = position.get(dest)
        require(i is not None and j is not None, f"{table_name}: unexpected OD pair {origin!r}, {dest!r}.")
        offset = i*n+j
        require(math.isnan(arr[offset]), f"{table_name}: duplicate OD pair {origin} to {dest}.")
        require(seconds is not None and math.isfinite(seconds) and seconds >= 0,
                f"{table_name}: invalid TIME_SEC for {origin} to {dest}.")
        arr[offset] = seconds
        count += 1
    require(count == arr.size, f"{table_name}: expected {arr.size:,} OD pairs, found {count:,}.")
    return arr.reshape(n, n)


def read_arcgis(path, labels):
    required = ("O_PC4", "D_PC4", "TIME_SEC")
    field_names = {f.name.upper() for f in arcpy.ListFields(path)}
    missing = set(required) - field_names
    require(not missing, f"{Path(path).name}: missing fields {', '.join(sorted(missing))}.")
    with arcpy.da.SearchCursor(path, required) as rows:
        return matrix_from_arcgis_rows(rows, labels, Path(path).name)


def summarize(stem, table, flow, arc, tol, baseline, labels):
    signed = arc - flow
    absolute = np.abs(signed)
    over_tol = int(np.count_nonzero(absolute > tol))
    row = {
        "SCENARIO": stem,
        "ARCGIS_TABLE": table,
        "MATCHED_OD_PAIRS": signed.size,
        "TOLERANCE_SEC": tol,
        "WITHIN_TOLERANCE": signed.size - over_tol,
        "ABOVE_TOLERANCE": over_tol,
        "ABOVE_ONE_SECOND": int(np.count_nonzero(absolute > 1.0)),
        "ABOVE_ONE_MINUTE": int(np.count_nonzero(absolute > 60.0)),
        "FLOWMAP_MEAN_SEC": float(flow.mean()),
        "ARCGIS_MEAN_SEC": float(arc.mean()),
        "MEAN_SIGNED_DIFF_SEC": float(signed.mean()),
        "MEAN_ABS_DIFF_SEC": float(absolute.mean()),
        "P95_ABS_DIFF_SEC": float(np.percentile(absolute, 95)),
        "MAX_ABS_DIFF_SEC": float(absolute.max()),
        "FLOWMAP_MIN_SEC": float(flow.min()),
        "ARCGIS_MIN_SEC": float(arc.min()),
        "FLOWMAP_MAX_SEC": float(flow.max()),
        "ARCGIS_MAX_SEC": float(arc.max()),
        "MAX_SAME_ZONE_ABS_DIFF_SEC": float(np.diag(absolute).max()),
        "FLOWMAP_FASTER_THAN_CURRENT": "" if baseline is None else int(np.count_nonzero(baseline[0] - flow > tol)),
        "ARCGIS_FASTER_THAN_CURRENT": "" if baseline is None else int(np.count_nonzero(baseline[1] - arc > tol)),
    }
    flat = absolute.ravel()
    top = min(25, flat.size)
    idx = np.argpartition(flat, flat.size - top)[-top:]
    details = []
    for index in sorted(idx, key=lambda x: (-float(flat[x]), int(x))):
        i, j = divmod(int(index), len(labels))
        details.append({"SCENARIO": stem, "O_PC4": labels[i], "D_PC4": labels[j],
                        "FLOWMAP_SEC": float(flow[i, j]), "ARCGIS_SEC": float(arc[i, j]),
                        "DIFF_SEC": float(signed[i, j]), "ABS_DIFF_SEC": float(absolute[i, j])})
    return row, details


def csv_text(records):
    buf = io.StringIO(newline="")
    writer = csv.DictWriter(buf, fieldnames=list(records[0]))
    writer.writeheader()
    writer.writerows(records)
    return buf.getvalue()


def compare(archive, gdb, prefix, tolerance, report_folder):
    require(bool(prefix) and (re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", prefix) is not None),
            "Enter the same batch table prefix used in ArcGIS Pro, such as T4_Batch.")
    require(math.isfinite(tolerance) and tolerance >= 0, "Tolerance must be a nonnegative number.")
    require(bool(gdb) and gdb.lower().endswith(".gdb") and arcpy.Exists(gdb),
            "Select the file geodatabase containing the five batch tables.")
    folder = Path(report_folder)
    require(folder.is_dir(), "Select an existing report folder.")
    paths = [str(Path(gdb) / f"{prefix}_{suffix}") for _, suffix, _, _ in SCENARIOS]
    missing = [Path(p).name for p in paths if not arcpy.Exists(p)]
    require(not missing, "Missing ArcGIS batch tables: " + ", ".join(missing))
    rows, differences = [], []
    baseline = None
    with ZipFile(archive) as z:
        files = index_archive(z)
        labels = read_pc4(z.read(files[PC4_DBF.lower()]))
        for (stem, _, forward, backward), path in zip(SCENARIOS, paths):
            arcpy.AddMessage(f"Matching {stem} with {Path(path).name} by ordered O_PC4 and D_PC4.")
            flow = read_flowmap(z, files, stem, forward, backward, len(labels))
            arc = read_arcgis(path, labels)
            stats, worst = summarize(stem, Path(path).name, flow, arc, tolerance, baseline, labels)
            if baseline is None:
                baseline = (flow, arc)
            rows.append(stats)
            differences.extend(worst)
            arcpy.AddMessage(f"{stats['MATCHED_OD_PAIRS']:,} matched; "
                             f"{stats['ABOVE_TOLERANCE']:,} exceed {tolerance:g} s; "
                             f"max absolute difference {stats['MAX_ABS_DIFF_SEC']:.6f} s.")
    path = folder / f"Training4_OD_Comparison_{datetime.now():%Y%m%d_%H%M%S_%f}.zip"
    with ZipFile(path, mode="x", compression=ZIP_DEFLATED) as out:
        out.writestr("OD_Comparison_Summary.csv", csv_text(rows))
        out.writestr("Largest_OD_Differences.csv", csv_text(differences))
        out.writestr("Readme.txt", f"Comparison: ArcGIS Pro TIME_SEC minus FlowMap time, in seconds.\n"
                     f"Reference ZIP: {Path(archive).name}\nArcGIS batch prefix: {prefix}\n"
                     f"Matched unique postal codes: {len(labels):,}\nAbsolute reporting tolerance: {tolerance:g} s\n"
                     "A to B and B to A are independent. Same-zone pairs are included.\n"
                     "ABOVE_TOLERANCE counts abs(ArcGIS minus FlowMap) greater than the tolerance.\n"
                     "FASTER_THAN_CURRENT counts ordered pairs whose savings exceed that tolerance.\n"
                     "Largest_OD_Differences lists up to 25 pairs per scenario.\n")
    arcpy.AddMessage(f"Comparison report: {path}")
    return str(path)
