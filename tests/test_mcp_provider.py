from __future__ import annotations

from pathlib import Path

import pytest

from anyfileio import read_sesam_fem_document
from anyfileio.mcp_provider import provider, Refusal
from test_sesam import _mixed_shell_fem


@pytest.fixture
def session(tmp_path):
    (tmp_path / "shells.fem").write_text(_mixed_shell_fem(), encoding="ascii")

    def resolve_read(path):
        return tmp_path / path

    def resolve_write(path, overwrite=False):
        raise AssertionError("the domain only reads")

    made = provider().open({"resolve_read": resolve_read, "resolve_write": resolve_write})
    yield made
    made.close()


def test_formats_lists_cad_availability(session):
    result = session.call("formats", {})
    assert result["cad_backend"] in ("missing", "incompatible", "broken", "duplicate", "ready")
    by_name = {item["format"]: item for item in result["formats"]}
    assert by_name["sesam-fem"]["here"] == ["summary", "entities", "diagnostics"]
    assert by_name["step"]["here"] == []


def test_summary_matches_the_reader(session, tmp_path):
    direct = read_sesam_fem_document(tmp_path / "shells.fem", strict=False)
    result = session.call("summary", {"path": "shells.fem"})
    assert (result["nodes"], result["elements"]) == (len(direct.nodes), len(direct.elements))
    assert result["materials"] == 1 and result["valid"]
    assert result["diagnostics"]["by_code"]["FEM110"] == 1


def test_entities_page_and_select(session):
    page = session.call("entities", {"path": "shells.fem", "kind": "nodes", "limit": 2, "offset": 1})
    assert page["total"] == 4
    assert [(item["node_id"], item["coordinates"]) for item in page["items"]] == [(2, [1.0, 0.0, 0.0]), (3, [0.0, 1.0, 0.0])]
    chosen = session.call("entities", {"path": "shells.fem", "kind": "elements", "ids": [200, 9]})
    assert chosen["items"][0]["node_ids"] == [1, 2, 4, 3] and chosen["ids_not_found"] == [9]
    material = session.call("entities", {"path": "shells.fem", "kind": "materials"})["items"][0]
    assert material["elastic_modulus"] == 2.1e11
    warnings = session.call("diagnostics", {"path": "shells.fem", "severity": "warning"})
    assert any(item["code"] == "FEM110" for item in warnings["items"])


def test_the_domain_only_reads(session):
    assert "convert" not in [item["name"] for item in provider().operations]
    assert all(item["effect"] == "read" for item in provider().operations)


def test_frd_result_nodes(session, tmp_path):
    (tmp_path / "r.frd").write_text(
        "    2C\n -1         7 1.00000E+00 2.00000E+00 3.00000E+00\n -3\n", encoding="ascii")
    result = session.call("entities", {"path": "r.frd", "kind": "nodes"})
    assert result["items"] == [{"node_id": 7, "coordinates": [1.0, 2.0, 3.0]}]


@pytest.mark.parametrize("line", ["*INCLUDE, INPUT=../mesh.inp", "*Node, input=nodes.txt"])
def test_deck_referring_to_other_files_is_refused(session, tmp_path, line):
    (tmp_path / "deck.inp").write_text(f"*HEADING\n{line}\n", encoding="ascii")
    with pytest.raises(Exception) as caught:
        session.call("summary", {"path": "deck.inp"})
    assert caught.value.code == "EXTERNAL_DATA"


def test_deck_counts(session, tmp_path):
    (tmp_path / "deck.inp").write_text("*NODE\n1,0,0,0\n2,1,0,0\n*ELEMENT, TYPE=B31\n1,1,2\n", encoding="ascii")
    result = session.call("summary", {"path": "deck.inp"})
    assert (result["node_count"], result["element_count"]) == (2, 1)


def test_external_xml_entity_is_not_read(session, tmp_path):
    (tmp_path / "secret.txt").write_text("secret", encoding="ascii")
    (tmp_path / "model.xml").write_text(
        f'<!DOCTYPE r [<!ENTITY x SYSTEM "{(tmp_path / "secret.txt").as_uri()}">]><r>&x;</r>', encoding="ascii")
    with pytest.raises(Exception) as caught:
        session.call("summary", {"path": "model.xml"})
    assert caught.value.code == "INVALID_FILE" and "secret" not in str(caught.value).replace("secret.txt", "")


@pytest.mark.parametrize(("name", "arguments", "code"), [
    ("summary", {"path": "shells.fem", "no_such_argument": 1}, "BAD_ARGUMENTS"),
    ("entities", {"path": "shells.fem", "kind": "nodes", "limit": 0}, "BAD_ARGUMENTS"),
    ("summary", {"path": "part.step"}, "NOT_SUPPORTED"),
    ("summary", {"path": "notes.txt"}, "UNSUPPORTED_FORMAT"),
    ("summary", {"path": "empty.fem"}, "INVALID_FILE"),
    ("convert", {"path": "shells.fem", "output_path": "copy.fem", "mode": "raw"}, "UNKNOWN_OPERATION"),
])
def test_refusals(session, tmp_path, name, arguments, code):
    for extra in ("part.step", "notes.txt", "empty.fem"):
        (tmp_path / extra).write_bytes(b"")
    with pytest.raises(Exception) as caught:
        session.call(name, arguments)
    assert caught.value.code == code


def test_conforms():
    pytest.importorskip("anyxmcp")
    from anyxmcp.check import check_target

    assert check_target("files", "anyfileio.mcp_provider:provider") == []


@pytest.mark.parametrize("deck", [
    "*NODE, NSET=N,\nINPUT=nodes.inc\n",
    "*NODE,\n NSET=N,\n\tinput = nodes.inc\n",
    "*INCLUDE,\nINPUT=mesh.inp\n",
])
def test_input_on_a_continuation_line_is_refused(session, tmp_path, deck):
    (tmp_path / "deck.inp").write_text(deck, encoding="ascii")
    with pytest.raises(Exception) as caught:
        session.call("summary", {"path": "deck.inp"})
    assert caught.value.code == "EXTERNAL_DATA"


def test_frd_results_of_two_datasets_are_not_merged(session, tmp_path):
    dataset = " -4  DISP        4    1\n -5  D1\n -5  D2\n -5  D3\n -5  ALL\n -1{:10d} 1.0E+00 0.0E+00 0.0E+00\n -3\n"
    (tmp_path / "r.frd").write_text(
        "    2C\n -1         7 1.0E+00 2.0E+00 3.0E+00\n -1         8 1.0E+00 2.0E+00 3.0E+00\n -3\n"
        + dataset.format(7) + dataset.format(8), encoding="ascii")
    assert _results(session)["DISP"]["decoded_blocks"] == 2
    with pytest.raises(Exception) as caught:
        session.call("entities", {"path": "r.frd", "kind": "nodes"})
    assert caught.value.code == "MULTIPLE_DATASETS"


def test_a_replaced_file_of_the_same_size_and_time_is_read_again(session, tmp_path):
    import os

    path = tmp_path / "shells.fem"
    before = path.stat()
    first = session.call("entities", {"path": "shells.fem", "kind": "materials"})["items"][0]
    assert first["elastic_modulus"] == 2.1e11
    text = path.read_bytes()
    changed = text.replace(b"2.100000D+11", b"2.200000D+11")
    assert changed != text and len(changed) == len(text)
    (tmp_path / "new.fem").write_bytes(changed)
    os.utime(tmp_path / "new.fem", ns=(before.st_atime_ns, before.st_mtime_ns))
    os.replace(tmp_path / "new.fem", path)
    second = session.call("entities", {"path": "shells.fem", "kind": "materials"})["items"][0]
    assert second["elastic_modulus"] == 2.2e11


@pytest.mark.parametrize("name", ["big.fem", "big.sif", "big.inp", "big.frd", "big.dat", "big.xml", "big.sat",
                                  "big.anygeometry.json"])
def test_the_input_size_limit_holds_for_every_format(session, tmp_path, monkeypatch, name):
    from anyfileio import mcp_provider

    monkeypatch.setattr(mcp_provider, "_BYTE_LIMIT", 1000, raising=False)
    (tmp_path / name).write_bytes(b" " * 1001)
    with pytest.raises(Exception) as caught:
        session.call("summary", {"path": name})
    assert caught.value.code == "TOO_LARGE"


@pytest.mark.parametrize("name", ["bomb.anygeometry.json.gz", "bomb.xml"])
def test_the_input_size_limit_holds_after_inflating(session, tmp_path, monkeypatch, name):
    import base64
    import gzip
    import io
    import zipfile

    from anyfileio import mcp_provider

    monkeypatch.setattr(mcp_provider, "_BYTE_LIMIT", 1000, raising=False)
    if name.endswith(".gz"):
        content = gzip.compress(b" " * 100_000)
    else:
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as zipped:
            zipped.writestr("model.sat", b" " * 100_000)
        content = (b'<DNV_structure_concept_protocol><model><units><model_units length="m"/></units>'
                   b'<structure_domain><geometry><sat_embedded_sequence encoding="base64" compression="zip">'
                   b"<cdata_segment>" + base64.b64encode(archive.getvalue()) + b"</cdata_segment>"
                   b"</sat_embedded_sequence></geometry></structure_domain></model></DNV_structure_concept_protocol>")
    assert len(content) <= 1000
    (tmp_path / name).write_bytes(content)
    with pytest.raises(Exception) as caught:
        session.call("summary", {"path": name})
    assert caught.value.code == "TOO_LARGE"


def test_sif_summary_reports_the_header_units(session, tmp_path):
    (tmp_path / "shells.sif").write_bytes((tmp_path / "shells.fem").read_bytes())
    fem = session.call("summary", {"path": "shells.fem"})
    assert session.call("summary", {"path": "shells.sif"})["header_units"] == fem["header_units"]


@pytest.mark.parametrize("line", ["2, 1.0, 2.0", "2, 1.0, x, 0.0", "2, 1.0, , 0.0"])
def test_a_deck_with_node_lines_the_reader_skips_is_refused(tmp_path, line):
    (tmp_path / "plane.inp").write_text(f"*NODE\n1, 0, 0, 0\n{line}\n")
    session = provider().open({"resolve_read": lambda path: tmp_path / path})
    with pytest.raises(Refusal) as caught:
        session.call("summary", {"path": "plane.inp"})
    assert caught.value.code == "UNREADABLE_NODES"


def test_a_deck_summary_names_no_guessed_shape(tmp_path):
    corners = "".join(f"{i + 1}, {i & 1}, {i >> 1 & 1}, {i >> 2}\n" for i in range(8))
    (tmp_path / "cube.inp").write_text("*NODE\n" + corners + "*ELEMENT, TYPE=C3D8\n1, 1,2,4,3,\n5,6,8,7\n")
    made = provider().open({"resolve_read": lambda path: tmp_path / path}).call("summary", {"path": "cube.inp"})
    assert (made["node_count"], made["element_count"]) == (8, 1) and "kind" not in made


def _frd(*blocks):
    text = "    2C\n -1         7 1.0E+00 2.0E+00 3.0E+00\n -3\n"
    for number, (name, increment, time, count) in enumerate(blocks, start=1):
        text += (f"    1PSTEP{number:26d}{increment:12d}{1:12d}\n"
                 f"  100CL  {100 + increment:3d}{time:12.9f}{1:12d}{'':20}{0:2d}{increment:5d}{'':10}{1:2d}\n"
                 f" -4  {name:8s}{count:5d}    1\n" + "".join(f" -5  C{i}\n" for i in range(count))
                 + f" -1{7:10d}" + " 1.0E+00" * count + "\n -3\n")
    return text


def test_frd_datasets_of_one_frame_share_a_node_row(session, tmp_path):
    (tmp_path / "r.frd").write_text(_frd(("DISP", 1, 1.0, 3), ("STRESS", 1, 1.0, 6)), encoding="ascii")
    row = session.call("entities", {"path": "r.frd", "kind": "nodes"})["items"][0]
    assert "displacement" in row and "stress" in row
    assert [(item["name"], item["step"], item["increment"], item["time"], item["decoded"])
            for item in _blocks(session)] == [("DISP", 1, 1, 1.0, True), ("STRESS", 1, 1, 1.0, True)]


def test_frd_datasets_of_different_increments_are_not_joined(session, tmp_path):
    (tmp_path / "r.frd").write_text(_frd(("DISP", 1, 0.5, 3), ("STRESS", 2, 1.0, 6)), encoding="ascii")
    assert [(item["increment"], item["time"]) for item in _blocks(session)] == [(1, 0.5), (2, 1.0)]
    with pytest.raises(Exception) as caught:
        session.call("entities", {"path": "r.frd", "kind": "nodes"})
    assert caught.value.code == "MULTIPLE_DATASETS"


@pytest.mark.parametrize(("kind", "nodes"), [
    ("T3D2", 2), ("T3D3", 3), ("B31", 2), ("B32R", 3), ("S3", 3), ("S4R", 4), ("S6", 6), ("S8R5", 8),
    ("C3D4", 4), ("C3D6", 6), ("C3D8R", 8), ("C3D10M", 10), ("C3D15", 15), ("C3D20R", 20), ("CPS3", 3),
    ("CPE4R", 4), ("CAX8", 8),
])
@pytest.mark.parametrize("header", ["*ELEMENT, TYPE={}", "*Element,\n type = {}"])
def test_a_trailing_comma_after_a_complete_element_ends_it(session, tmp_path, header, kind, nodes):
    connectivity = ",".join(str(i + 1) for i in range(nodes))
    deck = header.format(kind) + f"\n1,{connectivity},\n2,{connectivity}\n"
    split = header.format(kind) + f"\n1,{connectivity[:2]}\n{connectivity[2:]},\n2,{connectivity}\n"
    for text in (deck, split):
        (tmp_path / "deck.inp").write_text("*NODE\n1,0,0,0\n" + text, encoding="ascii")
        assert session.call("summary", {"path": "deck.inp"})["element_count"] == 2, text


def test_an_element_of_unknown_type_continues_after_a_trailing_comma(session, tmp_path):
    (tmp_path / "deck.inp").write_text("*NODE\n1,0,0,0\n*ELEMENT, TYPE=U1\n1,1,2,\n3,4\n", encoding="ascii")
    assert session.call("summary", {"path": "deck.inp"})["element_count"] == 1


@pytest.mark.parametrize("line", [
    "*NGEN", "*NCOPY, CHANGE NUMBER=10", "*NFILL", "*NMAP, TYPE=RECTANGULAR", "*ELGEN", "*ELCOPY", "*System",
    "*PART, NAME=P", "*Instance, name=A", "*END INSTANCE", "*Assembly, name=A", "*PARAMETER",
    "*NODE, SYSTEM=C", "*Node, nset=N, system = s", "*NODE,\n SYSTEM=C", "*IMPERFECTION, FILE=a",
    "*SYMMETRIC MODEL GENERATION, REVOLVE", "*PARAMETER SHAPE VARIATION",
])
def test_a_deck_that_generates_or_moves_its_mesh_is_refused(session, tmp_path, line):
    (tmp_path / "deck.inp").write_text(f"*NODE\n1,0,0,0\n{line}\n", encoding="ascii")
    with pytest.raises(Exception) as caught:
        session.call("summary", {"path": "deck.inp"})
    assert caught.value.code == "GENERATED_MESH"


def test_cartesian_nodes_and_sets_are_not_refused(session, tmp_path):
    (tmp_path / "deck.inp").write_text(
        "*NODE, SYSTEM=R\n1,0,0,0\n2,1,0,0\n*NSET, NSET=N, GENERATE\n1,2,1\n*TRANSFORM, NSET=N\n1,0,0,0,1,0\n",
        encoding="ascii")
    assert session.call("summary", {"path": "deck.inp"})["node_count"] == 2


_MESH = "*NODE\n1,0,0,0\n2,1,0,0\n*ELEMENT, TYPE=T3D2\n1,1,2\n"


def _summary(session, tmp_path, deck, encoding="ascii"):
    (tmp_path / "deck.inp").write_text(deck, encoding=encoding)
    return session.call("summary", {"path": "deck.inp"})


def _code(session, tmp_path, deck, encoding="ascii"):
    with pytest.raises(Exception) as caught:
        _summary(session, tmp_path, deck, encoding)
    return caught.value.code


@pytest.mark.parametrize(("line", "code"), [
    ("*RESTART, READ", "EXTERNAL_DATA"), ("*Restart, read, step=2", "EXTERNAL_DATA"),
    ("*RESTART, WRITE, READ", "EXTERNAL_DATA"),
    ("*IMPORT, UPDATE=YES, STATE=YES", "EXTERNAL_DATA"), ("*IMPORT NSET", "EXTERNAL_DATA"),
    ("*IMPORT ELSET", "EXTERNAL_DATA"), ("*POST OUTPUT, STEP=1", "EXTERNAL_DATA"),
    ("*REFINE MESH, LIMIT=0.1", "GENERATED_MESH"),
])
def test_a_deck_whose_mesh_comes_from_elsewhere_is_refused(session, tmp_path, line, code):
    assert _code(session, tmp_path, f"{line}\n*STEP\n*STATIC\n*END STEP\n") == code


@pytest.mark.parametrize(("line", "code"), [
    ("*SYSTE", "GENERATED_MESH"), ("*Ngen", "GENERATED_MESH"), ("*ELCOP", "GENERATED_MESH"),
    ("*INSTAN, NAME=A", "GENERATED_MESH"), ("*ASSEMB, NAME=A", "GENERATED_MESH"),
    ("*INCLU, INP=mesh.inp", "EXTERNAL_DATA"), ("*INCLU", "EXTERNAL_DATA"),
    ("*MATERIAL, NAME=A,\n*NGEN", "GENERATED_MESH"),
    ("*RESTAR, REA", "EXTERNAL_DATA"), ("*IMPOR", "EXTERNAL_DATA"),
    ("*NSET, NSET=A, INPU=ids.txt", "EXTERNAL_DATA"),
    ("*NSET, NSET=A, INPUT=", "EXTERNAL_DATA"),
    ("*NOD\n3,0,0,0", "ABBREVIATED_KEYWORD"), ("*ELEM, TYPE=T3D2\n2,1,2", "ABBREVIATED_KEYWORD"),
    ("* NODE\n3,0,0,0", "ABBREVIATED_KEYWORD"),
])
def test_shortened_keywords_are_not_overlooked(session, tmp_path, line, code):
    assert _code(session, tmp_path, f"{_MESH}{line}\n") == code


def test_a_deck_with_a_byte_order_mark_is_not_reported_empty(session, tmp_path):
    assert _code(session, tmp_path, _MESH, encoding="utf-8-sig") == "INVALID_FILE"


@pytest.mark.parametrize("name", ["TYP", "Ty", "T"])
def test_a_shortened_type_parameter_is_understood(session, tmp_path, name):
    deck = f"*NODE\n1,0,0,0\n2,1,0,0\n*ELEMENT, {name}=T3D2\n1,1,2,\n2,2,3\n"
    assert _summary(session, tmp_path, deck)["element_count"] == 2


def test_ordinary_keywords_stay_accepted(session, tmp_path):
    deck = (_MESH + "*NSET, NSET=A\n1\n*ELSET, ELSET=B\n1\n*RESTART, WRITE, FREQUENCY=1\n*STEP\n*STATIC\n"
            "*NODE FILE\nU\n*NODE PRINT, NSET=A\nRF\n*EL FILE\nS\n*NODE OUTPUT\nU\n*END STEP\n")
    made = _summary(session, tmp_path, deck)
    assert (made["node_count"], made["element_count"]) == (2, 1)


def test_a_deck_summary_says_what_it_counts(session, tmp_path):
    made = _summary(session, tmp_path, _MESH + "*TIE, NAME=A\nS1,S2\n*STEP\n*tie, name=B\nS3,S4\n*END STEP\n")
    assert "written" in made["scope"]
    assert made["other_keywords"] == {"total": 3, "items": ["*TIE", "*STEP", "*END STEP"]}


def test_a_deck_with_thousands_of_keywords_gives_a_bounded_reply(session, tmp_path):
    import json

    made = _summary(session, tmp_path, _MESH + "".join(f"*K{i:05d}{'X' * 200}\n" for i in range(5000)))
    assert made["other_keywords"]["total"] == 5000 and len(json.dumps(made)) < 20000


def _block(name, step, time, text="", analys=""):
    return (f"    1PSTEP{1:26d}{1:12d}{step:12d}\n"
            f"  100CL  101{time:12.9f}{1:12d}{text:20}{0:2d}{1:5d}{analys:10}{1:2d}\n"
            f" -4  {name:8s}    3    1\n -5  C1\n -5  C2\n -5  C3\n -1{7:10d} 1.0E+02 0.0E+00 0.0E+00\n -3\n")


_FRD_NODES = "    2C\n -1         7 1.0E+00 2.0E+00 3.0E+00\n -3\n"


def test_frd_free_text_does_not_split_a_frame(session, tmp_path):
    (tmp_path / "r.frd").write_text(
        _FRD_NODES + _block("DISP", 1, 1.0, "Displacements", "U") + _block("STRESS", 1, 1.0, "Stresses", "S"),
        encoding="ascii")
    assert len({(item["step"], item["time"]) for item in _blocks(session)}) == 1
    assert session.call("entities", {"path": "r.frd", "kind": "nodes"})["total"] == 1


def test_frd_summary_lists_blocks_the_node_reader_does_not_read(session, tmp_path):
    (tmp_path / "r.frd").write_text(_FRD_NODES + _block("DISP", 1, 1.0) + _block("NDTEMP", 2, 2.0),
                                    encoding="ascii")
    assert [(item["name"], item["step"], item["decoded"]) for item in _blocks(session)] == [
        ("DISP", 1, True), ("NDTEMP", 2, False)]
    assert {name: (row["blocks"], row["decoded_blocks"]) for name, row in _results(session).items()} == {
        "DISP": (1, 1), "NDTEMP": (1, 0)}
    assert "displacement" in session.call("entities", {"path": "r.frd", "kind": "nodes"})["items"][0]


def test_frd_forces_are_external_forces_not_reactions(session, tmp_path):
    (tmp_path / "r.frd").write_text(_FRD_NODES + _block("FORC", 1, 1.0), encoding="ascii")
    row = session.call("entities", {"path": "r.frd", "kind": "nodes"})["items"][0]
    assert row["external_nodal_force"] == [100.0, 0.0, 0.0] and "reaction_force" not in row
    made = session.call("summary", {"path": "r.frd"})
    assert made["external_force_nodes"] == 1 and "applied" in made["force_note"]
    assert made["results"]["items"][0]["decoded_blocks"] == 1
    assert "reaction" not in str({key: value for key, value in made.items() if key != "force_note"})


def _results(session):
    return {row["name"]: row for row in session.call("summary", {"path": "r.frd"})["results"]["items"]}


def _blocks(session):
    items, total = [], 1
    while len(items) < total:
        page = session.call("entities", {"path": "r.frd", "kind": "blocks", "limit": 20, "offset": len(items)})
        items, total = items + page["items"], page["total"]
    return items


def _result(name, step, increment=None, time=1.0, components=3, form=1):
    """A result block; without ``increment`` only the 100C record names the step."""

    head = "" if increment is None else f"    1PSTEP{1:26d}{increment:12d}{step:12d}\n"
    data = (f" -1{7:10d}" + " 1.0E+00" * components + "\n -3\n" if form < 2
            else "\x07\x00\x00\x00\x00\x00\x80?" * components)
    return (head + f"  100CL  101{time:12.9f}{1:12d}{'':20}{0:2d}{step:5d}{'':10}{form:2d}\n"
            f" -4  {name:8s}{components:5d}    1\n" + "".join(f" -5  C{i}\n" for i in range(components)) + data)


def _write_frd(tmp_path, *blocks):
    (tmp_path / "r.frd").write_bytes((_FRD_NODES + "".join(blocks)).encode("latin-1"))


def test_every_frd_block_can_be_reached(session, tmp_path):
    names = (("DISP", 3), ("STRESS", 6), ("NDTEMP", 1))
    _write_frd(tmp_path, *[_result(name, 1, number, number / 17, count)
                           for number in range(1, 18) for name, count in names])
    blocks = _blocks(session)
    assert len(blocks) == 51
    assert (blocks[-1]["name"], blocks[-1]["increment"]) == ("NDTEMP", 17)
    row = _results(session)["NDTEMP"]
    assert (row["blocks"], row["decoded_blocks"], row["first"]["increment"], row["last"]["increment"]) == (17, 0, 1, 17)


@pytest.mark.parametrize("temperature_step", [1, 2])
def test_frd_steps_recorded_only_in_the_100c_header_are_reported(session, tmp_path, temperature_step):
    _write_frd(tmp_path, _result("DISP", 1), _result("STRESS", 2, components=6),
               _result("NDTEMP", temperature_step, components=1))
    rows = _results(session)
    assert [rows[name]["first"]["step"] for name in ("DISP", "STRESS", "NDTEMP")] == [1, 2, temperature_step]
    assert rows["NDTEMP"]["last"]["step_from"] == "100C"
    assert _blocks(session)[2]["step"] == temperature_step


def _binary_block(name, step, rows, form=2):
    """A result block whose rows are int32 node numbers and float32 values, with no line ends."""

    import struct

    head = _result(name, step, 1, 0.5, form=form).split(" -1")[0]
    return head.encode() + b"".join(struct.pack("<i3f", node, *values) for node, values in rows)


@pytest.mark.parametrize("blocks", [
    # The first value ends in a line end followed by text; the next header is on the same line as data.
    [("DISP", 1, [(1, (0.0, 0.0, 0.7549139261245728))]), ("DISP", 3, [(1, (1.0, 0.0, 0.0))])],
    [("DISP", 1, [(1, (0.0, 0.0, 0.0))]), ("STRESS", 1, [])],
    [("DISP", 1, [])],
])
@pytest.mark.parametrize("ascii_too", [False, True])
def test_a_binary_frd_says_so_and_lists_nothing(session, tmp_path, blocks, ascii_too):
    _write_frd(tmp_path, *([_result("DISP", 1, 1, 0.5)] if ascii_too else []))
    with (tmp_path / "r.frd").open("ab") as stream:
        for block in blocks:
            stream.write(_binary_block(*block))
    made = session.call("summary", {"path": "r.frd"})
    assert made["binary"] is True and "ASCII" in made["note"]
    assert not {"results", "displacement_nodes", "external_force_nodes", "warnings"} & set(made)
    for name, arguments in (("entities", {"kind": "blocks"}), ("entities", {"kind": "nodes"}), ("diagnostics", {})):
        with pytest.raises(Exception) as caught:
            session.call(name, {"path": "r.frd", **arguments})
        assert caught.value.code == "BINARY_FILE"


def test_a_text_frd_with_a_foreign_letter_is_not_binary(session, tmp_path):
    _write_frd(tmp_path, _result("DISP", 1, 1, 0.5))
    file = tmp_path / "r.frd"
    file.write_bytes("    1UUSER   Bj\u00f8rn 2\n".encode("latin-1") + file.read_bytes())
    made = session.call("summary", {"path": "r.frd"})
    assert "binary" not in made and made["results"]["total"] == 1


def test_a_result_name_decoded_in_some_blocks_only(session, tmp_path):
    _write_frd(tmp_path, _result("DISP", 1, 1, 0.5), _result("DISP", 1, 2, 1.0, components=2))
    row = _results(session)["DISP"]
    assert (row["blocks"], row["decoded_blocks"]) == (2, 1)
    assert [item["decoded"] for item in _blocks(session)] == [True, False]
    # one decoded frame only: nothing is merged
    assert "displacement" in session.call("entities", {"path": "r.frd", "kind": "nodes"})["items"][0]


def test_blocks_are_listed_for_frd_files_only(session):
    with pytest.raises(Exception) as caught:
        session.call("entities", {"path": "shells.fem", "kind": "blocks"})
    assert caught.value.code == "NOT_AVAILABLE"


@pytest.mark.parametrize("line", [
    # parameters that shorten like INPUT but are another parameter of their keyword
    "*STEP, IN=100", "*STEP, I=100", "*STEP, INC=100", "*STEP, INCF=5", "*NSET, NSET=A, INTERNAL",
    "*NSET, NSET=A, I=x", "*ELSET, ELSET=B, IN=x", "*AMPLITUDE, NAME=A, I=x",
    # like READ and SYSTEM, on other keywords
    "*RESTART, WRITE", "*RESTART, WRITE, FREQUENCY=1", "*SOLID SECTION, ELSET=B, MATERIAL=S",
    "*STEP, SOLVER=ITERATIVE", "*NODE PRINT, NSET=A",
    # keywords, in full or in a short form that an ordinary keyword also has
    "*AMPLITUDE, NAME=A", "*A, NAME=A", "*ADAPTIVE MESH", "*ELASTIC", "*EL FILE", "*ELSET, ELSET=B",
    "*ELEMENT OUTPUT", "*END STEP", "*END LOAD CASE", "*END", "*ENERGY PRINT", "*EQUATION", "*EXPANSION",
    "*INITIAL CONDITIONS, TYPE=TEMPERATURE", "*INERTIA RELIEF", "*INCIDENT WAVE", "*INC", "*IM",
    "*IMPEDANCE", "*NSET, NSET=A", "*NODE FILE", "*NODAL THICKNESS", "*NORMAL", "*NO COMPRESSION",
    "*PARTICLE GENERATOR", "*PAR", "*PLASTIC", "*PRE-TENSION SECTION", "*P", "*RIGID BODY", "*RELEASE",
    "*RESPONSE SPECTRUM", "*RE", "*RETAINED NODAL DOFS", "*STATIC", "*STEP", "*S", "*SY", "*SYMM",
    "*SYMMETRIC RESULTS TRANSFER", "*SURFACE", "*SECTION PRINT", "*SUBMODEL",
])
def test_ordinary_keywords_and_parameters_are_not_refused(session, tmp_path, line):
    assert _summary(session, tmp_path, f"{_MESH}{line}\n")["node_count"] == 2


@pytest.mark.parametrize("line", ["*NODE, IN=nodes.txt", "*NODE, I=nodes.txt", "*ELEMENT, TYPE=T3D2, IN=e.txt",
                                  "*ELASTIC, INP=e.txt", "*RESTART, R"])
def test_a_unique_short_form_of_an_external_parameter_is_refused(session, tmp_path, line):
    assert _code(session, tmp_path, f"{_MESH}{line}\n") == "EXTERNAL_DATA"
