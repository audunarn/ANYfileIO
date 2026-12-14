"""WAMIT wet-hull GDF and panel inspection record exchange."""
import json
from pathlib import Path

GDF_ULEN = 1.0
GDF_GRAV = 9.80665
FORMAT = "anymarine-panel-model-v1"


def _number(value):
    return repr(float(value) + 0.)


def gdf_text(hull, *, title=""):
    """Full WAMIT GDF of the wet hull. ULEN 1, no symmetry, triangles repeat the last vertex.

    Pass only the physical wet mesh. The numerical lid has no entry point here.
    """
    if not len(hull.faces):
        raise ValueError("The wet hull has no panels")
    if ((hull.sizes < 3) | (hull.sizes > 4)).any():
        raise ValueError("GDF supports only triangles and quadrilaterals")
    label = " ".join(title.split()) or "Wet hull"
    lines = [label, f"{_number(GDF_ULEN)} {_number(GDF_GRAV)}   ULEN GRAV", "0 0   ISX ISY",
             f"{len(hull.faces)}   NPAN"]
    for ids, size in zip(hull.faces, hull.sizes):
        ids = list(ids[:size]) + ([ids[size - 1]] if size == 3 else [])
        lines.append(" ".join(_number(x) for i in ids for x in hull.vertices[i]))
    return "\n".join(lines) + "\n"


def data_export(hull, lid=None, *, units="m"):
    """Complete inspection record of both meshes. This is not a solver input."""
    return dict(
        format=FORMAT, units=dict(length=units, area=units + "^2"),
        conventions="Vertex ids are zero-based. Panel ids are one-based per body. "
                    "Normals follow the right-hand rule on the stored vertex order.",
        gdf="The GDF export contains the hull only. The lid is a numerical surface.",
        hull=hull, lid=lid)


def data_text(hull, lid=None, *, units="m"):
    return json.dumps(data_export(hull, lid, units=units), allow_nan=False, separators=(",", ":")) + "\n"


def write_new(path, text):
    """Create a new UTF-8 file. FileExistsError when the path is taken, nothing is overwritten."""
    with Path(path).open("x", encoding="utf8", newline="\n") as stream:
        stream.write(text)
