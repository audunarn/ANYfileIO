from __future__ import annotations

from pathlib import Path

import pytest

from anyfileio import read_sesam_fem_document
from anyfileio.mcp_provider import provider
from test_sesam import _mixed_shell_fem


@pytest.fixture
def session(tmp_path):
    (tmp_path / "shells.fem").write_text(_mixed_shell_fem(), encoding="ascii")

    def resolve_read(path):
        return tmp_path / path

    def resolve_write(path, overwrite=False):
        return tmp_path / path

    made = provider().open({"resolve_read": resolve_read, "resolve_write": resolve_write})
    yield made
    made.close()


def test_formats_lists_cad_availability(session):
    result = session.call("formats", {})
    assert result["cad_backend"] in ("missing", "incompatible", "broken", "duplicate", "ready")
    by_name = {item["format"]: item for item in result["formats"]}
    assert "convert" in by_name["sesam-fem"]["here"] and by_name["step"]["here"] == []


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


def test_convert_writes_a_readable_file(session, tmp_path):
    result = session.call("convert", {"path": "shells.fem", "output_path": "copy.fem", "mode": "canonical"})
    copy = read_sesam_fem_document(tmp_path / "copy.fem")
    assert len(copy.nodes) == 4 and result["bytes_written"] == (tmp_path / "copy.fem").stat().st_size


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
    ("convert", {"path": "shells.fem", "output_path": "copy.inp", "mode": "raw"}, "NOT_SUPPORTED"),
])
def test_refusals(session, tmp_path, name, arguments, code):
    for extra in ("part.step", "notes.txt", "empty.fem"):
        (tmp_path / extra).write_bytes(b"")
    with pytest.raises(Exception) as caught:
        session.call(name, arguments)
    assert caught.value.code == code


def test_conforms():
    pytest.importorskip("anymcp")
    from anymcp.check import check_target

    assert check_target("files", "anyfileio.mcp_provider:provider") == []
