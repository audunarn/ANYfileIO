"""MCP provider for ANYfileio structural files (domain ``files``).

Exposes format discovery, a summary of one file, paged nodes, elements and
property records and diagnostics. Nothing is written. No reader used here follows
references to other files; input decks that would need that are refused.

The module is transport-neutral data: it imports no MCP, host or LLM package.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from dataclasses import asdict
from math import isfinite
import zlib

__all__ = ["provider"]

_SESAM = (".fem", ".sif")
_CAD = (".step", ".stp", ".iges", ".igs", ".brep")
_GEOMETRY = (".anygeometry.json", ".anygeometry.json.gz")
_SUMMARY_SUFFIXES = (*_SESAM, ".inp", ".frd", ".dat", ".xml", ".sat", *_GEOMETRY)
_KINDS = ("nodes", "elements", "materials", "sections", "boundaries", "loads", "structures", "blocks")
_INP_LINE_LIMIT = 200_000  # the deck reader counts no further than this
_BYTE_LIMIT = 256 * 1024 * 1024  # of a file, and of what is inflated from it

# Deck keywords (spaces removed, lower case, no asterisk) that create, copy, move
# or place nodes or elements, or give them in another system.
_GENERATING = (
    "ngen", "ncopy", "nfill", "nmap", "elgen", "elcopy", "system", "parameter",
    "parametershapevariation", "imperfection", "symmetricmodelgeneration", "refinemesh",
    "part", "endpart", "instance", "endinstance", "assembly", "endassembly",
)
# Keywords that take the mesh, or a part of it, from another file or analysis.
_EXTERNAL = ("include", "import", "importnset", "importelset", "importcontrols", "postoutput")
# Ordinary keywords that start like a refused one: a short form that also fits one
# of these is not unique, so it is not taken for the refused keyword.
_ORDINARY = (
    "acousticcontribution", "acousticflowvelocity", "acousticmedium", "acousticwaveformulation",
    "adaptivemesh", "adaptivemeshconstraint", "adaptivemeshcontrols", "amplitude", "anneal",
    "annealtemperature", "aqua", "elastic", "electricalconductivity", "electromagnetic", "element",
    "elementmatrixoutput", "elementoutput", "elfile", "elprint", "elset", "embeddedelement",
    "enddepth", "endloadcase", "endstep", "energyfile", "energyoutput", "energyprint", "enrichment",
    "eos", "equation", "expansion", "extremevalue", "impedance", "impedanceproperty",
    "incidentwave", "incrementationoutput", "inelasticheatfraction", "inertiarelief",
    "initialconditions", "integratedoutput", "interface", "nocompression", "nodalfoundation",
    "nodalthickness", "node", "nodefile", "nodeoutput", "nodeprint", "normal", "notension", "nset",
    "particlegenerator", "permeability", "physicalconstants", "piezoelectric", "plastic",
    "porousmetalplasticity", "potential", "preprint", "pretensionsection", "print", "radiate",
    "randomresponse", "ratedependent", "rayleigh", "rebar", "release", "responsespectrum",
    "restart", "retainednodaldofs", "rigidbody", "sectioncontrols", "sectionfile", "sectionprint",
    "selectcyclicsymmetrymodes", "sfilm", "shellsection", "soils", "solidsection", "specificheat",
    "spring", "static", "steadystatedynamics", "step", "submodel", "substructure", "surface",
    "symmetricresultstransfer",
)
# Refused parameters, by keyword: the shortest form that no other parameter of that
# keyword (CalculiX, Abaqus) begins with. None holds for every keyword.
_PARAMETERS = {
    None: {"input": "inp"},
    "node": {"input": "i", "system": "s"},
    "element": {"input": "i"},
    "restart": {"read": "r"},
}
_DECK_SCOPE = ("node_count, element_count and the bounding box are of the *NODE and *ELEMENT lines "
               "written in this file, in the coordinates as written; other_keywords may add, move "
               "or remove nodes and elements in the analysis")
_FORCE_NOTE = "CalculiX FORC/RF are external nodal forces: applied loads are included, not only support reactions"
_FRD_LABELS = {"reaction_force": "external_nodal_force"}

_PATH = {"type": "string", "description": "structural file, inside an allowed folder"}
_LIMIT = {"type": "integer", "minimum": 1, "maximum": 500, "description": "page size, default 50"}
_OFFSET = {"type": "integer", "minimum": 0, "description": "first item of the page, default 0"}


def _operation(name, summary, effect, properties, required):
    return {"name": name, "summary": summary, "effect": effect,
            "input_schema": {"type": "object", "additionalProperties": False,
                             "properties": properties, "required": list(required)}}


_OPERATIONS = (
    _operation("formats", "Supported file formats, what can be done with each, and CAD backend availability",
               "read", {}, []),
    _operation("summary", "Identify a structural file and count its contents and diagnostics "
               "(.inp: only what is written in the deck itself)", "read",
               {"path": _PATH}, ["path"]),
    _operation("entities", "Page through nodes, elements, materials, sections, supports, loads, structures "
               "or FRD result blocks",
               "read",
               {"path": _PATH,
                "kind": {"type": "string", "enum": list(_KINDS), "description": "what to list"},
                "ids": {"type": "array", "items": {"type": "integer"}, "minItems": 1, "maxItems": 500,
                        "description": "only these node/element/material/section ids"},
                "limit": _LIMIT, "offset": _OFFSET},
               ["path", "kind"]),
    _operation("diagnostics", "Page through the reader's diagnostics of a FEM, SIF, FRD or DAT file", "read",
               {"path": _PATH,
                "severity": {"type": "string", "enum": ["error", "warning", "info"], "description": "filter"},
                "limit": _LIMIT, "offset": _OFFSET},
               ["path"]),
)

_GUIDE = (
    "Inspect structural files. files.summary counts what a file holds, files.entities pages records, "
    "files.diagnostics shows problems. Nothing is written. SESAM, CalculiX and SAT numbers are as written "
    "(see header_units); GeniE XML lengths are in metres, material values as written. Check 'valid' and "
    "diagnostics before trusting counts. .inp decks give counts of the node and element lines written "
    "in that file only (scope); other_keywords lists what else it holds. Decks that read other files or "
    "generate, move or place nodes or elements are refused. FRD: results has one row per result name "
    "(blocks, decoded_blocks = blocks whose values were read, first and last in file order); "
    "files.entities kind blocks pages every block. step is the 1PSTEP step, else the 100C step number "
    "(step_from); time is the 100C value. Binary FRD files are recognised, not read. Nodes are not listed if decoded blocks are of several frames "
    "or repeat a kind. external_nodal_force includes applied loads. Limit 256 MiB. CAD B-rep files are "
    "not read."
)


_BINARY_NOTE = ("the FRD holds binary records, which are not read: no blocks, nodes or values are listed; "
                "write the results as ASCII (*NODE FILE, *EL FILE)")


class Refusal(Exception):
    def __init__(self, code, message, *, path=None, details=None):
        super().__init__(message)
        self.code, self.path, self.details = code, path, dict(details or {})


_TYPES = {"string": str, "integer": int, "boolean": bool, "array": (list, tuple)}


def _check(name, value, schema):
    kind = schema["type"]
    if not isinstance(value, _TYPES[kind]) or (kind == "integer" and isinstance(value, bool)):
        raise Refusal("BAD_ARGUMENTS", f"{name} must be of type {kind}", path=f"$.{name}")
    if "enum" in schema and value not in schema["enum"]:
        raise Refusal("BAD_ARGUMENTS", f"{name} must be one of {schema['enum']}", path=f"$.{name}")
    if kind == "integer" and (value < schema.get("minimum", value) or value > schema.get("maximum", value)):
        raise Refusal("BAD_ARGUMENTS", f"{name} is out of range", path=f"$.{name}")
    if kind == "array":
        if not schema.get("minItems", 0) <= len(value) <= schema.get("maxItems", len(value)):
            raise Refusal("BAD_ARGUMENTS", f"{name} has a wrong number of items", path=f"$.{name}")
        for item in value:
            _check(name, item, schema["items"])


def _arguments(operation, arguments):
    schema = next((item["input_schema"] for item in _OPERATIONS if item["name"] == operation), None)
    if schema is None:
        raise Refusal("UNKNOWN_OPERATION", f"no operation {operation!r}")
    if not isinstance(arguments, Mapping):
        raise Refusal("BAD_ARGUMENTS", "arguments must be an object")
    unknown = sorted(set(arguments) - set(schema["properties"]))
    missing = sorted(set(schema["required"]) - set(arguments))
    if unknown or missing:
        raise Refusal("BAD_ARGUMENTS", f"unknown arguments {unknown}; missing arguments {missing}")
    for name, value in arguments.items():
        _check(name, value, schema["properties"][name])
    return dict(arguments)


def _plain(value):
    """JSON form of record values; non-finite numbers are refused."""

    if isinstance(value, float):
        if not isfinite(value):
            raise Refusal("NONFINITE_VALUE", "a requested record holds a non-finite number")
        return float(value)
    if isinstance(value, Mapping):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_plain(item) for item in value]
    return value


def _record(value):
    return {name: _plain(item) for name, item in asdict(value).items()
            if name != "raw_values" and item is not None and item != ()}


def _suffix(path):
    name = path.name.casefold()
    for suffix in _GEOMETRY:
        if name.endswith(suffix):
            return suffix
    return path.suffix.casefold()


def _capped(values, limit=50):
    values = list(values)
    return {"total": len(values), "items": _plain(values[:limit])}


def _diagnostics_overview(items):
    return {"valid": not any(item.severity.lower() == "error" for item in items),
            "diagnostics": {"total": len(items),
                            "by_severity": dict(Counter(item.severity.lower() for item in items)),
                            "by_code": dict(Counter(item.code for item in items).most_common(20))}}


def _diagnostic(item):
    made = item.as_dict()
    made.pop("context", None)
    return _plain(made)


def _digits(text):
    text = text.strip()
    return int(text) if text.isdigit() else None


def _frd_time(header):
    """``(time, analysis type, step number)`` of a ``100C`` record, by its columns."""

    try:
        value = float(header[12:24].replace("D", "E"))
    except ValueError:
        value = None
    if value is not None and not isfinite(value):
        value = None
    return value, _digits(header[56:58]), _digits(header[58:63])


def _is_binary_frd(path):
    """Whether an FRD holds binary records: they have a zero byte (nearly every node number does) or are declared."""

    with path.open("rb") as handle:
        while chunk := handle.read(1 << 20):
            if b"\0" in chunk:
                return True
        handle.seek(0)
        return any(line.startswith(b"  100C") and line[73:75].strip() in (b"2", b"3") for line in handle)


def _read_frd(path):
    """The parsed text file, with ``frd_blocks``: every result block, decoded or not.

    ``decoded`` means that the reader took values from the block. A block's
    ``frame`` is what it records of step, increment, time and analysis type.
    """

    from .calculix import frd

    parsed, lines, used = frd._read_frd(path)
    blocks = []
    step = increment = value = analysis = number = None
    for line_number, line in enumerate(lines, start=1):
        fields = line.split()
        if not fields:
            continue
        if fields[0].startswith("1PSTEP"):
            # The first number counts datasets; the last two name the frame.
            increment, step = map(_digits, fields[-2:]) if len(fields) >= 3 else (None, None)
        elif fields[0].startswith("100C"):
            value, analysis, number = _frd_time(line)
        elif fields[0].startswith("-4"):
            recorded = step if step is not None else number
            blocks.append({
                "name": (fields[1] if len(fields) >= 2 else "")[:40],
                "step": recorded,
                "step_from": "1PSTEP" if step is not None else None if number is None else "100C",
                "increment": increment,
                "time": value,
                "analysis_type": analysis,
                "decoded": used[len(blocks)] > 0,
                # Without a decoded time a block is a frame of its own, never joined with another.
                "frame": (step, increment, value, analysis, number) if value is not None else line_number,
            })
            step = increment = value = analysis = number = None
        elif fields[0] == "-3":
            step = increment = value = analysis = number = None
    parsed.frd_blocks = blocks
    return parsed


def _frd_kind(name):
    from .calculix.frd import _dataset_kind

    kind = _dataset_kind(name)
    return _FRD_LABELS.get(kind, kind)


def _frd_results(blocks):
    """One row per result name; ``first`` and ``last`` are in file order."""

    rows = {}
    for block in blocks:
        where = {key: block[key] for key in ("step", "step_from", "increment", "time")}
        row = rows.setdefault(block["name"], {"name": block["name"], "blocks": 0, "decoded_blocks": 0,
                                              "first": where})
        row["blocks"] += 1
        row["decoded_blocks"] += block["decoded"]
        row["last"] = where
    return list(rows.values())


def _check_inflated(path):
    """Refuse a gzip file that inflates beyond the size limit."""

    import gzip

    total = 0
    try:
        with gzip.open(path, "rb") as handle:
            while block := handle.read(1 << 20):
                total += len(block)
                if total > _BYTE_LIMIT:
                    raise Refusal("TOO_LARGE", f"the file inflates to more than {_BYTE_LIMIT} bytes")
    except (OSError, EOFError, zlib.error) as error:
        raise Refusal("INVALID_FILE", f"not a readable gzip file: {error}") from error


def _keyword_lines(handle):
    """``(line number, keyword line)`` of a deck, continuation lines joined."""

    number = start = 0
    text = ""
    for number, line in enumerate(handle, start=1):
        if number > _INP_LINE_LIMIT:
            raise Refusal("TOO_LARGE", f"the deck has more than {_INP_LINE_LIMIT} lines; "
                          "the deck reader would count only the first ones")
        line = line.strip()
        if line.startswith("**") or not (text or line.startswith("*")):
            continue
        if text and line.startswith("*"):  # a new keyword, not a continuation
            yield start, text
            start, text = 0, ""
        start = start or number
        text += line
        if not text.endswith(","):  # a trailing comma continues the keyword line
            yield start, text
            start, text = 0, ""
    if text:
        yield start, text


def _keyword_is(written, full):
    """Whether ``written`` is the keyword ``full``, in full or in a unique short form."""

    from .calculix.inp import _abbreviates

    return written == full or (_abbreviates(written, full) and not any(
        other != full and other.startswith(written) for other in _ORDINARY))


def _check_deck(path):
    """Refuse decks whose counts would leave something out; return the other keywords."""

    from .calculix.inp import _abbreviates

    others = {}
    with path.open("r", encoding="utf-8", errors="ignore") as handle:
        if handle.read(1) == "\ufeff":
            raise Refusal("INVALID_FILE", "the deck starts with a byte order mark, so the deck reader "
                          "would miss its first line")
        handle.seek(0)
        for number, line in _keyword_lines(handle):
            first, *rest = line.split(",")
            keyword = "".join(first.split()).casefold()[1:]
            parameters = [("".join(name.split()), "".join(value.split()), bool(sign))
                          for name, sign, value in (part.casefold().partition("=") for part in rest)]
            table = dict(_PARAMETERS[None])
            for full in ("node", "element", "restart"):
                if _keyword_is(keyword, full):
                    table |= _PARAMETERS[full]

            def refuse(code, reason):
                raise Refusal(code, f"line {number}: *{keyword.upper()[:60]} {reason}")

            def given(full):
                return [(value, sign) for name, value, sign in parameters
                        if full in table and name.startswith(table[full]) and full.startswith(name)]

            if (any(_keyword_is(keyword, full) for full in _EXTERNAL)
                    or any(sign for _, sign in given("input")) or given("read")):
                refuse("EXTERNAL_DATA", "takes data from another file or analysis, which is not read")
            if any(_keyword_is(keyword, full) for full in _GENERATING):
                refuse("GENERATED_MESH", "creates, moves or places nodes or elements, so the written "
                       "lines do not describe the mesh")
            # The deck reader knows only the full names, so any shortening is refused.
            if any(_abbreviates(keyword, full) for full in ("node", "element")):
                if first.strip().casefold() not in ("*node", "*element"):
                    refuse("ABBREVIATED_KEYWORD", "is shortened or spaced; write *NODE or *ELEMENT")
                if any(value != "r" for value, _ in given("system")):
                    refuse("GENERATED_MESH", "gives nodes in another coordinate system (SYSTEM)")
            elif keyword:
                others.setdefault(keyword, "*" + " ".join(first[1:].split()).upper()[:60])
    return list(others.values())


class _Session:
    def __init__(self, context):
        self._read = context["resolve_read"]
        self._cached = (None, None)

    def close(self):
        self._cached = (None, None)

    def call(self, name, arguments):
        made = _arguments(name, arguments)
        from .diagnostics import FileFormatError

        try:
            return getattr(self, "_" + name)(**made)
        except FileFormatError as error:
            raise Refusal("INVALID_FILE", str(error), details={
                "file_code": error.code,
                "diagnostics": [_diagnostic(item) for item in error.diagnostics[:10]],
            }) from error

    def _file(self, path):
        target = self._read(path)
        suffix = _suffix(target)
        if suffix in _CAD:
            from .cad_backend import backend_status

            raise Refusal("NOT_SUPPORTED", "CAD B-rep files are not read through this interface",
                          details={"cad_backend": backend_status().state})
        if suffix not in _SUMMARY_SUFFIXES:
            raise Refusal("UNSUPPORTED_FORMAT", f"unrecognized suffix {suffix!r}",
                          details={"supported": list(_SUMMARY_SUFFIXES)})
        if target.is_file():
            if target.stat().st_size > _BYTE_LIMIT:
                raise Refusal("TOO_LARGE", f"the file is larger than {_BYTE_LIMIT} bytes")
            if suffix.endswith(".gz"):
                _check_inflated(target)
        return target, suffix

    def _parsed(self, target, suffix):
        """The parsed file; the last one is kept for paging while it is unchanged."""

        state = target.stat()
        key = (str(target), state.st_mtime_ns, state.st_ctime_ns, state.st_ino, state.st_size)
        if self._cached[0] != key:
            if suffix == ".frd" and _is_binary_frd(target):
                # Raw numbers can look like any record, so nothing in the file can be trusted as text.
                raise Refusal("BINARY_FILE", _BINARY_NOTE)
            if suffix in _SESAM:
                from .sesam.document import read_sesam_fem_document

                parsed = read_sesam_fem_document(target, strict=False)
            elif suffix in (".frd", ".dat"):
                from .calculix.dat import parse_dat

                parsed = (_read_frd if suffix == ".frd" else parse_dat)(target)
            else:
                parsed = self._genie(target)
            self._cached = (key, parsed)
        return self._cached[1]

    @staticmethod
    def _genie(target):
        from xml.etree.ElementTree import ParseError

        from .genie_sat import GenieSatError, GenieSatTooLargeError, read_genie_concept

        try:
            return read_genie_concept(target, allow_unit_conversion=True, max_sat_bytes=_BYTE_LIMIT)
        except GenieSatTooLargeError as error:
            raise Refusal("TOO_LARGE", str(error)) from error
        except (GenieSatError, ParseError) as error:
            raise Refusal("INVALID_FILE", f"{type(error).__name__}: {error}") from error

    def _formats(self):
        from .cad_backend import backend_status
        from .formats import known_formats

        status = backend_status()
        items = []
        for item in known_formats():
            suffixes = list(item.suffixes)
            if suffixes[0] in _CAD:
                offered = []
            elif item.name == "sesam-fem":
                offered = ["summary", "entities", "diagnostics"]
            elif item.name in ("sesam-sif", "calculix-frd"):
                offered = ["summary", "entities", "diagnostics"]
            elif item.name == "calculix-dat":
                offered = ["summary", "diagnostics"]
            elif item.name == "genie-xml":
                offered = ["summary", "entities"]
            else:
                offered = ["summary"]
            items.append({"format": item.name, "suffixes": suffixes, "kind": item.kind,
                          "library": sorted(item.capabilities), "here": offered})
        return {"formats": items, "cad_backend": status.state}

    def _summary(self, path):
        target, suffix = self._file(path)
        made = {"path": path, "suffix": suffix, "bytes": target.stat().st_size}
        if suffix == ".fem":
            document = self._parsed(target, suffix)
            body = document.summary()
            body.pop("source_path")
            body.pop("diagnostics")
            body["record_counts"] = dict(body["record_counts"])
            body["element_types"] = {str(key): value for key, value in body["element_types"].items()}
            cases = sorted({item.load_case_id for item in document.load_records if item.load_case_id is not None})
            return made | {"format": "sesam-fem"} | body | {
                "topologies": dict(Counter(item.topology for item in document.elements.values())),
                "load_cases": _capped(cases),
                "header_units": _plain(document.header.unit_values),
            } | _diagnostics_overview(document.diagnostics)
        if suffix == ".sif":
            from .sesam.sif import read_sesam_sif_summary

            document = self._parsed(target, suffix)
            body = read_sesam_sif_summary(target)
            body.pop("path")
            body.pop("format")
            names = body.pop("load_case_names")
            body["load_cases"] = _capped(body["load_cases"])
            body["load_case_names"] = {str(key): names[key] for key in sorted(names)[:50]}
            body["header_units"] = _plain(document.header.unit_values)
            return made | {"format": "sesam-sif"} | body | _diagnostics_overview(document.diagnostics)
        if suffix == ".inp":
            from .calculix.inp import read_nodes_and_element_count, summarize_deck

            others = _check_deck(target)
            try:
                read_nodes_and_element_count(target, strict=True)
            except ValueError as error:
                raise Refusal("UNREADABLE_NODES", str(error)) from None
            body = summarize_deck(target)
            del body["kind"]  # a guess from the node positions; a cube counts as a cylinder
            if not body["node_count"]:
                body["bbox_min"] = body["bbox_max"] = None
            return made | {"format": "calculix-inp", "scope": _DECK_SCOPE} | _plain(body) | {
                "other_keywords": _capped(others, 100)}
        if suffix in (".frd", ".dat"):
            try:
                body = self._parsed(target, suffix).summary()
            except Refusal as error:
                if error.code != "BINARY_FILE":
                    raise
                return made | {"format": "calculix-frd", "binary": True, "note": _BINARY_NOTE}
            body.pop("source_files")
            body["warnings"] = _capped(body["warnings"], 20)
            for name in ("buckling_factors", "frequencies_hz"):
                body[name] = _capped(body[name])
            body["external_force_nodes"] = body.pop("reaction_nodes")
            body["has_external_force_total"] = body.pop("has_reaction_total")
            body["force_note"] = _FORCE_NOTE
            if suffix == ".frd":
                body["results"] = _capped(_frd_results(self._parsed(target, suffix).frd_blocks))
            return made | {"format": "calculix-" + suffix[1:]} | body
        if suffix == ".xml":
            document = self._parsed(target, suffix)
            return made | {
                "format": "genie-xml",
                "model_unit_scale_m": document.unit_scale_m,
                "structures": dict(Counter(item.kind for item in document.structures)),
                "materials": len(document.materials),
                "sections": len(document.sections),
                "units_note": "materials as written; lengths (section dimensions, thicknesses) in metres",
                "thicknesses_m": _plain(dict(list(document.thicknesses.items())[:50])),
                "thickness_count": len(document.thicknesses),
                "sat_entities": len(document.sat.entities),
            }
        if suffix == ".sat":
            from .genie_sat import GenieSatError, SatIndex

            try:
                index = SatIndex(target.read_bytes())
            except GenieSatError as error:
                raise Refusal("INVALID_FILE", str(error)) from error
            kinds = Counter(item.kind for item in index.entities.values())
            return made | {"format": "sat", "entities": len(index.entities), "named": len(index.names),
                           "entity_kinds": dict(kinds.most_common(30)),
                           "note": "entity index only; geometry is not built"}
        return made | self._geometry(target)

    @staticmethod
    def _geometry(target):
        from .geometry import GeometryInterchangeError, read_geometry

        try:
            result = read_geometry(target)
        except GeometryInterchangeError as error:
            code = "DEPENDENCY_UNAVAILABLE" if str(error.code).endswith("unavailable") else "INVALID_FILE"
            raise Refusal(code, str(error), details={"file_code": str(error.code)}) from error
        geometry = result.geometry
        return {"format": "anygeometry", "model_id": str(geometry.model_id), "revision": geometry.revision,
                "units": str(geometry.units),
                **{name: len(getattr(geometry, name)) for name in
                   ("vertices", "edges", "faces", "parts", "sheets", "members")}}

    def _records(self, document, suffix, kind):
        """``(id, record)`` pairs in file order; records are built only for the page."""

        def mapping(items):
            return [(key, lambda value=value: _record(value)) for key, value in items.items()]

        if suffix in _SESAM:
            if kind in ("nodes", "elements", "materials", "sections"):
                return mapping(getattr(document, kind))
            if kind == "boundaries":
                return [(item.node_id, lambda item=item: _record(item)) for item in document.boundaries]
            if kind == "loads":
                return [(None, lambda item=item: _record(item) | {"raw_values": _plain(item.raw_values)})
                        for item in document.load_records]
        elif suffix == ".frd" and kind == "nodes":
            def node(key):
                made = {"node_id": key, "coordinates": _plain(document.coordinates[key])}
                for name, table in (("displacement", document.displacements), ("stress", document.stresses),
                                    ("external_nodal_force", document.reaction_forces)):
                    if key in table:
                        made[name] = _plain(table[key])
                return made

            return [(key, lambda key=key: node(key)) for key in document.coordinates]
        elif suffix == ".xml" and kind in ("materials", "sections", "structures"):
            items = document.section_details if kind == "sections" else getattr(document, kind)
            values = items.values() if isinstance(items, Mapping) else items
            return [(None, lambda value=value: _record(value)) for value in values]
        raise Refusal("NOT_AVAILABLE", f"{kind} cannot be listed for a {suffix} file")

    def _entities(self, path, kind, ids=None, limit=50, offset=0):
        target, suffix = self._file(path)
        if suffix not in (*_SESAM, ".frd", ".xml"):
            raise Refusal("NOT_AVAILABLE", f"records of a {suffix} file cannot be listed")
        if suffix == ".frd" and kind == "blocks":
            if ids is not None:
                raise Refusal("NOT_AVAILABLE", "result blocks have no numeric ids")
            blocks = self._parsed(target, suffix).frd_blocks
            return {"kind": kind, "total": len(blocks), "offset": offset, "ids_not_found": [],
                    "items": [{key: value for key, value in block.items() if key != "frame"}
                              for block in blocks[offset:offset + limit]]}
        if suffix == ".frd" and kind == "nodes":
            # Only decoded blocks put values into a node row.
            decoded = [block for block in self._parsed(target, suffix).frd_blocks if block["decoded"]]
            kinds = Counter(_frd_kind(block["name"]) for block in decoded)
            frames = len({block["frame"] for block in decoded})
            if frames > 1 or max(kinds.values(), default=0) > 1:
                raise Refusal("MULTIPLE_DATASETS", "the file holds result datasets of several frames, or several "
                              "of one kind; their node values would be merged",
                              details={"datasets": dict(kinds), "frames": frames})
        records = self._records(self._parsed(target, suffix), suffix, kind)
        absent = []
        if ids is not None:
            if suffix == ".xml" or kind == "loads":
                raise Refusal("NOT_AVAILABLE", f"{kind} of this file have no numeric ids")
            wanted = set(ids)
            records = [item for item in records if item[0] in wanted]
            absent = sorted(wanted - {item[0] for item in records})
        return {"kind": kind, "total": len(records), "offset": offset, "ids_not_found": absent,
                "items": [build() for _, build in records[offset:offset + limit]]}

    def _diagnostics(self, path, severity=None, limit=50, offset=0):
        target, suffix = self._file(path)
        if suffix in _SESAM:
            items = [_diagnostic(item) for item in self._parsed(target, suffix).diagnostics
                     if severity is None or item.severity.lower() == severity]
        elif suffix in (".frd", ".dat"):
            items = [{"severity": "warning", "message": message}
                     for message in self._parsed(target, suffix).warnings
                     if severity in (None, "warning")]
        else:
            raise Refusal("NOT_AVAILABLE", f"a {suffix} file has no diagnostics list; "
                          "its reader refuses what it cannot read")
        return {"total": len(items), "offset": offset, "items": items[offset:offset + limit]}


class _Provider:
    contract = 1
    domain = "files"
    summary = "Inspect structural files: SESAM, CalculiX, GeniE XML, SAT and ANYgeometry documents"
    guide = _GUIDE
    operations = _OPERATIONS

    def __init__(self):
        from . import __version__

        self.version = __version__

    def open(self, context):
        return _Session(context)


def provider():
    """Return the ``files`` domain provider."""

    return _Provider()
