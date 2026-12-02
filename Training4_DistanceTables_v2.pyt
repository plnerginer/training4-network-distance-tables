"""Training 4: build a travel-time table from saved network locations."""

import math
import os
import time

import arcpy


LOCATION_FIELDS = ("SourceID", "SourceOID", "PosAlong", "SideOfEdge")
DISTANCE_FIELD = "DistanceToNetworkInMeters"


class Toolbox:
    def __init__(self):
        self.label = "Training 4 - Distance Tables (v2)"
        self.alias = "training4distancev2"
        self.tools = [CreateNetworkDistanceTable]


class CreateNetworkDistanceTable:
    def __init__(self):
        self.label = "Create Network Distance Table"
        self.description = (
            "Solve all ordered origin-destination pairs with one or all saved time-based travel modes "
            "and the network locations from Calculate Locations. Add both feed links, apply the "
            "chosen minimum travel time, and write a travel-time table and run summary for each mode."
        )

    def getParameterInfo(self):
        def param(label, name, kind, direction="Input", required="Required", multiple=False):
            return arcpy.Parameter(displayName=label, name=name, datatype=kind,
                                   parameterType=required, direction=direction, multiValue=multiple)

        network = param("Input Network Dataset", "in_network", "GPNetworkDatasetLayer")
        origins = param("Input Origins", "in_origins", "GPFeatureLayer")
        destinations = param("Input Destinations", "in_destinations", "GPFeatureLayer")
        origins.filter.list = ["Point"]
        destinations.filter.list = ["Point"]
        origin_id = param("Origin ID Field", "origin_id", "Field")
        dest_id = param("Destination ID Field", "destination_id", "Field")
        origin_id.parameterDependencies = [origins.name]
        dest_id.parameterDependencies = [destinations.name]
        for field in (origin_id, dest_id):
            field.filter.list = ["Text", "Short", "Long"]
        all_modes = param("Run All Time-Based Travel Modes", "all_modes", "GPBoolean", required="Optional")
        mode = param("Travel Mode", "travel_mode", "NetworkTravelMode", required="Optional")
        mode.parameterDependencies = [network.name]
        mode.filter.list = ["Time"]
        speed = param("Network Connection Speed (km/h)", "feed_speed", "GPDouble")
        detour = param("Connection Distance Multiplier", "detour_factor", "GPDouble")
        minimum = param("Minimum Travel Time (seconds)", "minimum_time", "GPDouble")
        intrazonal = param("Use Minimum Time for Same-Zone Trips", "intrazonal", "GPBoolean", required="Optional")
        folder = param("Output File Geodatabase", "out_gdb", "DEWorkspace")
        folder.filter.list = ["Local Database"]
        name = param("Output Table Name or Prefix", "out_name", "GPString")
        output = param("Output Distance Tables", "out_distance_tables", "DETable", "Output", "Derived", True)
        report = param("Output Run Summaries", "out_summaries", "DETable", "Output", "Derived", True)
        speed.value, detour.value, minimum.value, intrazonal.value = 35.0, 1.0, 120.0, False
        all_modes.value, name.value = False, "DistanceTable"
        return [network, origins, origin_id, destinations, dest_id, all_modes, mode, speed, detour,
                minimum, intrazonal, folder, name, output, report]

    def updateParameters(self, parameters):
        parameters[6].enabled = not is_checked(parameters[5].valueAsText)

    def isLicensed(self):
        return arcpy.CheckExtension("Network") in ("Available", "CheckedOut")

    def updateMessages(self, parameters):
        if parameters[0].valueAsText and parameters[6].enabled and not parameters[6].valueAsText:
            parameters[6].setIDMessage("ERROR", 735)
        for index, default, label in ((7, 0, "Connection speed"), (8, 1, "Distance multiplier"),
                                      (9, 0, "Minimum time")):
            parameter = parameters[index]
            if parameter.valueAsText and not parameter.hasError():
                try:
                    check_number(parameter.valueAsText, label, default, strict=index == 7)
                except ValueError as exc:
                    parameter.setErrorMessage(str(exc))

    def execute(self, parameters, messages):
        network, origins, origin_id, dests, dest_id, all_modes, mode, speed, detour, minimum, \
            same_zone, gdb, name = (p.valueAsText for p in parameters[:13])
        acquired = False
        try:
            if arcpy.CheckExtension("Network") == "Available":
                acquired = arcpy.CheckOutExtension("Network") == "CheckedOut"
            tables, summaries = run_modes(network, origins, origin_id, dests, dest_id, mode,
                                          speed, detour, minimum, is_checked(same_zone),
                                          gdb, name, is_checked(all_modes))
            parameters[13].values = tables
            parameters[14].values = summaries
        except arcpy.ExecuteError:
            detail = arcpy.GetMessages(2)
            if detail:
                arcpy.AddError(detail)
            raise
        except (ValueError, RuntimeError) as exc:
            arcpy.AddError(str(exc))
            raise arcpy.ExecuteError from exc
        finally:
            if acquired:
                arcpy.CheckInExtension("Network")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def is_checked(value):
    return str(value).strip().lower() in ("true", "1")


def is_time_mode(mode):
    return bool(mode.timeAttributeName) and mode.impedance == mode.timeAttributeName


def run_modes(network, origins, origin_id, dests, dest_id, selected_mode, speed, detour,
              minimum, intrazonal, gdb, name, batch):
    require(bool(gdb) and gdb.lower().endswith(".gdb") and arcpy.Exists(gdb),
            "Select an existing file geodatabase (.gdb).")
    require(bool(name) and arcpy.ValidateTableName(name, gdb) == name,
            "Enter a valid table name or prefix, such as DistanceTable.")
    if batch:
        modes = arcpy.nax.GetTravelModes(network)
        names = sorted((key for key, mode in modes.items() if is_time_mode(mode)),
                       key=lambda key: (key.casefold() != "original", key.casefold()))
        require(bool(names), "The selected network has no saved time-based travel modes.")
        outputs = [(modes[key], arcpy.ValidateTableName(f"{name}_{key}", gdb)) for key in names]
        arcpy.AddMessage("Time-based travel modes to run: " + ", ".join(names))
    else:
        require(bool(selected_mode), "Select a Travel Mode, or enable Run All Time-Based Travel Modes.")
        outputs = [(selected_mode, name)]
    table_names = [table.casefold() for _, table in outputs]
    require(len(set(table_names)) == len(table_names),
            "Travel mode names produce duplicate output names. Run these modes individually.")
    planned = [os.path.join(gdb, table) for _, table in outputs]
    existing = [path for path in planned if arcpy.Exists(path)]
    require(not existing, "These output tables already exist. Choose a different name or prefix: "
            + ", ".join(os.path.basename(path) for path in existing))
    tables, summaries = [], []
    for (mode, _), output in zip(outputs, planned):
        arcpy.AddMessage(f"Run {len(tables) + 1} of {len(planned)}: {os.path.basename(output)}")
        summary = create_distance_table(network, origins, origin_id, dests, dest_id, mode,
                                        speed, detour, minimum, intrazonal, output)
        tables.append(output)
        summaries.append(summary)
    return tables, summaries


def check_number(value, name, lower, strict=False):
    relation = "greater than" if strict else "at least"
    error = f"{name} must be a finite number {relation} {lower}."
    try:
        number = float(value)
    except (ValueError, TypeError, OverflowError) as exc:
        raise ValueError(error) from exc
    require(math.isfinite(number) and (number > lower if strict else number >= lower), error)
    return number


def final_time(network_sec, origin_feed, dest_feed, minimum, matching_ids):
    raw_sec = network_sec + origin_feed + dest_feed
    return raw_sec, minimum if matching_ids else max(minimum, raw_sec)


def read_centres(features, id_field, role, scale, sources):
    desc = arcpy.Describe(features)
    require(getattr(desc, "shapeType", "") == "Point", f"{role} must be point features.")
    require(not getattr(desc, "FIDSet", None) and not getattr(desc, "whereClause", None),
            f"Clear selections and definition queries on {role} before running.")
    path = getattr(getattr(desc, "featureClass", desc), "catalogPath", desc.catalogPath)
    actual_fields = {f.name.casefold(): f.name for f in arcpy.ListFields(path)}
    needed = [id_field, DISTANCE_FIELD, *LOCATION_FIELDS]
    missing = [name for name in needed if name.casefold() not in actual_fields]
    require(not missing, f"{role}: missing {', '.join(missing)}. Run Calculate Locations first.")
    names = [actual_fields[name.casefold()] for name in needed]
    points = {}
    with arcpy.da.SearchCursor(path, names) as cursor:
        for identifier, dist, sid, oid, pos, side in cursor:
            label = "" if identifier is None else str(identifier)
            require(bool(label) and label == label.strip() and len(label) <= 128,
                    f"{role}: IDs must be nonempty, 128 characters or fewer and have no outer spaces.")
            require(label not in points, f"{role}: duplicate ID {label!r}.")
            require(sid in sources and oid is not None and oid > 0 and pos is not None
                    and 0 <= pos <= 1 and side in (1, 2),
                    f"{role}: {label} has no valid saved road location. Check Calculate Locations.")
            feed = check_number(dist, f"{role} {label} connection distance", 0) * scale
            require(math.isfinite(feed), f"{role}: connection time is too large for {label}.")
            points[label] = (len(points), feed, (sid, oid, pos, side))
    require(bool(points), f"No points found in {role}.")
    return path, names[0], points


def load_centres(solver, input_type, path, id_field):
    mapping = solver.fieldMappings(input_type, True)
    mapping["Name"].mappedFieldName = id_field
    for field in LOCATION_FIELDS:
        mapping[field].mappedFieldName = field
    mapping["CurbApproach"].defaultValue = 0
    solver.load(input_type, path, mapping, False)


def check_solved_locations(result, output_type, centres, role):
    observed = set()
    with result.searchCursor(output_type, ["Name", "Status", *LOCATION_FIELDS]) as rows:
        for label, status, sid, oid, pos, side in rows:
            require(label in centres and label not in observed,
                    f"Unexpected or duplicate {role} ID in solver output: {label!r}.")
            require(status == 0, f"{role} {label}: solver status {status}. Check its road connection.")
            original = centres[label][2]
            require((sid, oid, side) == (original[0], original[1], original[3])
                    and pos is not None and abs(pos - original[2]) <= 1e-8,
                    f"{role} {label}: the solver location differs from the saved road location.")
            observed.add(label)
    require(len(observed) == len(centres), f"The solver did not return every {role.lower()}.")


def new_table(path, fields, created):
    folder, name = os.path.split(path)
    arcpy.management.CreateTable(folder, name)
    created.append(path)
    for spec in fields:
        name, kind, *length = spec
        if length:
            arcpy.management.AddField(path, name, kind, field_length=length[0])
        else:
            arcpy.management.AddField(path, name, kind)


def create_distance_table(network, origins, origin_id, destinations, destination_id,
                          selected_mode, speed, detour, minimum, intrazonal, output):
    started = time.monotonic()
    speed = check_number(speed, "Speed", 0, strict=True)
    detour = check_number(detour, "Detour factor", 1)
    minimum = check_number(minimum, "Minimum time", 0)
    scale = 3.6 * detour / speed
    require(math.isfinite(scale) and scale > 0, "Feed-link conversion factor is outside the supported range.")
    network_desc = arcpy.Describe(network)
    dataset = getattr(network_desc, "dataElement", network_desc)
    network_path = getattr(dataset, "catalogPath", None) or network_desc.catalogPath
    source_descriptions = getattr(dataset, "sources", None)
    if source_descriptions is None:
        source_descriptions = getattr(arcpy.Describe(network_path), "sources", ())
    sources = {s.sourceID for s in source_descriptions if s.elementType == "Edge"}
    require(bool(sources), "Use a local network dataset with road edge sources.")
    folder, name = os.path.split(output)
    require(folder.lower().endswith(".gdb") and arcpy.Exists(folder),
            "Save the output table inside an existing file geodatabase (.gdb).")
    require(arcpy.ValidateTableName(name, folder) == name, "Enter a valid geodatabase table name.")
    require(not arcpy.Exists(output), "The output table already exists. Choose a different name.")

    origin_path, origin_field, origin_pts = read_centres(origins, origin_id, "Origins", scale, sources)
    dest_path, dest_field, dest_pts = read_centres(destinations, destination_id, "Destinations", scale, sources)
    if intrazonal:
        require(os.path.normcase(origin_path) == os.path.normcase(dest_path)
                and origin_field.casefold() == dest_field.casefold(),
                "Matching IDs can use the minimum time only when both inputs use the same point dataset and ID field.")

    solver = arcpy.nax.OriginDestinationCostMatrix(network)
    require(bool(selected_mode), "Select a time-based travel mode.")
    solver.travelMode = selected_mode
    mode = solver.travelMode
    require(is_time_mode(mode),
            "The selected travel mode must minimize its time attribute.")
    solver.timeUnits = arcpy.nax.TimeUnits.Seconds
    solver.lineShapeType = arcpy.nax.LineShapeType.NoLine
    solver.allowAutoRelocate = False
    solver.ignoreInvalidLocations = False
    solver.defaultImpedanceCutoff = None
    solver.defaultDestinationCount = None
    solver.timeOfDay = None
    no, nd = len(origin_pts), len(dest_pts)
    expected = no * nd
    require(expected <= 2_147_483_647, "The requested table exceeds the supported row count.")
    restrictions = ", ".join(mode.restrictions) or "None"
    max_feed = max(p[1] for p in origin_pts.values())
    max_feed = max(max_feed, max(p[1] for p in dest_pts.values()))
    arcpy.AddMessage(f"Travel Mode: {mode.name}; impedance: {mode.impedance}; restrictions: {restrictions}.")
    arcpy.AddMessage(f"U-turn policy: {mode.uTurns}; hierarchy: {mode.useHierarchy}. "
                     "Saved network locations, no automatic relocation, no cutoff.")
    arcpy.AddMessage(f"Network connection speed: {speed:g} km/h; connection distance multiplier: {detour:g} "
                     f"({scale:.9f} seconds per metre); minimum: {minimum:g} s; "
                     f"matching IDs use minimum: {intrazonal}.")
    arcpy.AddMessage(f"Longest feed link: {max_feed:.4f} s. Solving {no:,} × {nd:,} = {expected:,} ordered pairs.")

    inputs = arcpy.nax.OriginDestinationCostMatrixInputDataType
    outputs = arcpy.nax.OriginDestinationCostMatrixOutputDataType
    with arcpy.EnvManager(extent=None):
        load_centres(solver, inputs.Origins, origin_path, origin_field)
        load_centres(solver, inputs.Destinations, dest_path, dest_field)
        result = solver.solve()
    for severity, message in result.solverMessages(arcpy.nax.MessageSeverity.All):
        if severity == 2:
            arcpy.AddError(message)
        elif severity == 1:
            arcpy.AddWarning(message)
        else:
            arcpy.AddMessage(message)
    require(result.solveSucceeded and not result.isPartialSolution,
            "The OD solve did not complete successfully. See the solver messages.")
    check_solved_locations(result, outputs.Origins, origin_pts, "Origin")
    check_solved_locations(result, outputs.Destinations, dest_pts, "Destination")
    solved = result.count(outputs.Lines)
    require(solved == expected, f"Expected {expected:,} OD pairs, but only {solved:,} were solved. "
            "Check network connectivity and travel-mode restrictions.")

    return write_outputs(output, result, outputs.Lines, origin_pts, dest_pts, minimum,
                         intrazonal, (speed, detour), max_feed, mode, restrictions,
                         (network_path, origin_path, origin_field, dest_path, dest_field), started)


def write_outputs(output, result, line_type, origins, destinations, minimum, intrazonal,
                  feed_settings, max_feed, mode, restrictions, inputs, started):
    folder, name = os.path.split(output)
    summary_path = arcpy.CreateUniqueName(arcpy.ValidateTableName(name[:125] + "_Summary", folder), folder)
    matrix_fields = [("O_PC4", "TEXT", 128), ("D_PC4", "TEXT", 128)]
    matrix_fields += [(field, "DOUBLE") for field in
                      ("NET_SEC", "O_FEED_SEC", "D_FEED_SEC", "RAW_SEC", "TIME_SEC")]
    summary_fields = [(f, "TEXT", n) for f, n in
                      (("TRAVEL_MODE", 255), ("IMPEDANCE", 255), ("RESTRICTIONS", 4000),
                       ("U_TURN_POLICY", 80), ("NETWORK", 2048), ("ORIGINS", 2048),
                       ("ORIGIN_ID", 128), ("DESTINATIONS", 2048), ("DEST_ID", 128), ("HIERARCHY", 30))]
    summary_fields += [(f, "LONG") for f in ("USE_MIN_FOR_MATCHING_IDS", "ORIGIN_COUNT",
                    "DEST_COUNT", "PAIR_COUNT", "MATCHING_ID_PAIRS", "MIN_TIME_APPLIED_PAIRS")]
    summary_fields += [(f, "DOUBLE") for f in ("FEED_SPEED_KMH", "DETOUR_FACTOR", "MINIMUM_SEC",
                       "LONGEST_FEED_LINK_SEC", "MIN_SEC", "MAX_SEC", "MEAN_SEC", "ELAPSED_SEC")]
    no, nd = len(origins), len(destinations)
    seen = bytearray(no * nd)
    count = same_count = minimum_count = 0
    low, high, total = math.inf, 0.0, 0.0
    created = []
    try:
        with arcpy.EnvManager(overwriteOutput=False):
            new_table(output, matrix_fields, created)
            arcpy.AddMessage("Writing the travel-time table and checking for duplicate OD pairs.")
            with result.searchCursor(line_type, ["OriginName", "DestinationName", "Total_Time"]) as rows, \
                    arcpy.da.InsertCursor(output, [f[0] for f in matrix_fields]) as insert:
                for o, d, network_sec in rows:
                    require(o in origins and d in destinations, f"Unrecognized OD ID: {o!r} → {d!r}.")
                    oi, o_feed, _ = origins[o]
                    di, d_feed, _ = destinations[d]
                    index = oi * nd + di
                    require(not seen[index], f"Duplicate ordered pair: {o} → {d}.")
                    seen[index] = 1
                    require(network_sec is not None and math.isfinite(network_sec) and network_sec >= 0,
                            f"Invalid network time for {o} → {d}.")
                    raw, final = final_time(network_sec, o_feed, d_feed, minimum, intrazonal and o == d)
                    require(math.isfinite(raw), f"Non-finite total time for {o} → {d}.")
                    insert.insertRow((o, d, network_sec, o_feed, d_feed, raw, final))
                    count += 1
                    same_count += o == d
                    minimum_count += final != raw
                    low, high = min(low, final), max(high, final)
                    total += final
                    if count % 250_000 == 0:
                        arcpy.AddMessage(f"Written {count:,} of {no*nd:,} rows.")
            require(count == no * nd, f"The output contains {count:,} of {no*nd:,} pairs.")
            new_table(summary_path, summary_fields, created)
            with arcpy.da.InsertCursor(summary_path, [f[0] for f in summary_fields]) as insert:
                insert.insertRow((mode.name, mode.impedance, restrictions, str(mode.uTurns), *inputs,
                                  str(mode.useHierarchy), int(intrazonal), no, nd, count, same_count,
                                  minimum_count, *feed_settings, minimum, max_feed, low, high,
                                  total / count, time.monotonic() - started))
    except BaseException:
        for path in reversed(created):
            if arcpy.Exists(path):
                try:
                    arcpy.management.Delete(path)
                except arcpy.ExecuteError:
                    arcpy.AddWarning(f"An incomplete output could not be removed: {path}")
        raise
    arcpy.AddMessage(f"Output: {output}")
    arcpy.AddMessage(f"Summary: {summary_path}")
    arcpy.AddMessage(f"{count:,} OD pairs; min {low:.4f} s; max {high:.4f} s; mean {total/count:.4f} s.")
    return summary_path
