import json
from types import SimpleNamespace

import numpy as np
import pytest

from anyfileio.panel_mesh import data_text, gdf_text, write_new


def test_single_triangle_no_symmetry_and_exclusive_create(tmp_path):
    triangle = SimpleNamespace(vertices=np.eye(3), faces=np.array([[0, 1, 2, -1]]), sizes=np.array([3]))
    path = tmp_path / "triangle.gdf"
    write_new(path, gdf_text(triangle))
    lines = path.read_text().splitlines()
    assert lines[2].split()[:2] == ["0", "0"]
    assert lines[4].split()[6:9] == lines[4].split()[9:12]
    with pytest.raises(FileExistsError):
        write_new(path, "changed")
    assert json.loads(data_text({"role": "hull"}))["lid"] is None
