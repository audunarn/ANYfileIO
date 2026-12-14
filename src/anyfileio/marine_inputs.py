"""Read full-scale wet panel files and selected native Orcina data. No solver imports."""
from hashlib import sha256
from pathlib import Path
import math
import json

import numpy as np


def read_gdf(path):
    """Metre WAMIT low-order panels. Preserve declared symmetry for the mesher."""
    path = Path(path)
    if path.suffix.lower() != ".gdf" or path.stat().st_size > 64*1024**2:
        raise ValueError("Choose a low-order GDF up to 64 MiB")
    lines = path.read_bytes().splitlines()
    if len(lines) < 5:
        raise ValueError("Incomplete GDF header or panel coordinates")
    if float(lines[1].split()[0]) != 1:
        raise ValueError("Expected a GDF in metres with ULEN 1")
    symmetry = tuple(map(int, lines[2].split()[:2]))
    if len(symmetry) != 2 or not set(symmetry) <= {0, 1}:
        raise ValueError("Invalid GDF symmetry flags")
    count = int(lines[3].split()[0])
    if not 0 < count <= 250000:
        raise ValueError("Expected 1 to 250,000 GDF panels")
    coords = np.fromiter((float(x.replace(b"D", b"E").replace(b"d", b"e"))
                          for row in lines[4:] for x in row.split()), dtype=float)
    if coords.size != count*12 or not np.isfinite(coords).all():
        raise ValueError("Each panel must have four finite XYZ points")
    return coords.reshape(count, 4, 3), symmetry


def _digest(path):
    h = sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024*1024), b""):
            h.update(block)
    return h.hexdigest()


def _number(x):
    x = float(x)
    if not math.isfinite(x) or abs(x) > 1e300:
        raise ValueError("Missing or invalid Orcina value")
    return x


def _si(obj):
    if (obj.UnitsSystem, obj.LengthUnits, obj.MassUnits, obj.ForceUnits) != ("SI", "m", "te", "kN"):
        raise ValueError("Expected Orcina SI results in m, te and kN")


def _restoring(h, mass, gravity):
    return dict(matrix_si=[[_number(v)*1000 for v in row] for row in h],
                mass_kg=_number(mass)*1000, gravity=_number(gravity))


def _flex_table(t, vessel):
    t.SelectedRAOs = "Displacement"
    def origin(prefix):
        return [None if abs(x) > 1e300 else _number(x)
                for x in (getattr(t, prefix+axis) for axis in "XYZ")]
    data = dict(vessel=vessel.name, vessel_type=t.name, draught=vessel.Draught,
                wave_axis=t.WavesReferredToBy, rotation_units=t.RAOResponseUnits,
                phase_units=t.RAOPhaseUnits, phase_convention=t.RAOPhaseConvention,
                symmetry=t.RAOSymmetry, origin_m=origin("RAOOrigin"),
                phase_origin_m=origin("RAOPhaseOrigin"), directions=[])
    for i in range(t.NumberOfRAODirections):
        t.SelectedRAODirectionIndex = i
        axis = [None if abs(v) > 1e300 else _number(v) for v in t.RAOPeriodOrFrequency]
        if not axis:
            raise ValueError("Empty displacement RAO direction")
        row = dict(heading_deg=_number(t.RAODirection), period_or_frequency=axis)
        for dof in ("Surge", "Sway", "Heave", "Roll", "Pitch", "Yaw"):
            for field in ("Amplitude", "Phase"):
                values = [_number(v) for v in getattr(t, "RAO"+dof+field)]
                if len(values) != len(axis):
                    raise ValueError("Incomplete displacement RAO table")
                row[dof+field] = values
        data["directions"].append(row)
    if not data["directions"]:
        raise ValueError("No displacement RAO directions on this vessel type")
    return data


def orcina_data(path, *, mode, api=None, vessel=None):
    """Only access the requested native fields. Never run or save a simulation."""
    if api is None:
        import OrcFxAPI as api
    path = Path(path)
    digest = _digest(path)
    suffix = path.suffix.lower()
    if suffix == ".sim":
        model = api.Model(threadCount=1)
        model.LoadSimulation(str(path))
        ships = [v for v in model.objects if v.type == api.ObjectType.Vessel]
        if mode == "vessels":
            out = dict(vessels=[v.name for v in ships])
        else:
            _si(model.general)
            if vessel is not None:
                ships = [v for v in ships if v.name == vessel]
            if len(ships) != 1:
                raise ValueError("Choose one OrcaFlex vessel")
            v = ships[0]
            t = model[v.VesselType]
            t.SelectedDraught = v.Draught
            if mode == "flex":
                out = _flex_table(t, v)
            elif mode == "restoring":
                k = [getattr(t, "HydrostaticStiffness"+j) for j in ("z", "Rx", "Ry")]
                out = _restoring(k, t.Mass, model.general.g)
                out.update(vessel=v.name, draught=v.Draught)
            else:
                raise ValueError("Select the matching .owr for wave panel pressures")
    elif suffix == ".owd" and mode == "grid":
        d = api.Diffraction(threadCount=1)
        d.LoadData(str(path))
        out = dict(headings_deg=[_number(v) for v in d.WaveHeading])
    elif suffix == ".owr":
        d = api.Diffraction(threadCount=1)
        d.LoadResults(str(path))
        if d.state != api.DiffractionState.CalculationComplete:
            raise ValueError("Incomplete OrcaWave calculation")
        if mode == "scan":
            panels = d.panelGeometry
            if panels is None:
                raise ValueError("No panel geometry. Enable intermediate results in OrcaWave.")
            ids = {int(x) for x in panels["objectId"] if x >= 0}
            out = dict(headings_deg=[_number(x) for x in d.headings], body_ids=sorted(ids))
        elif mode == "restoring":
            _si(d)
            if d.NumberOfBodies != 1 or len(d.hydrostaticResults) != 1:
                raise ValueError("Initial restoring requires one diffraction body")
            h = d.hydrostaticResults[0]
            out = _restoring(h["restoringMatrix"][2:5, 2:5], h["mass"], d.g)
            out.update(volume_m3=_number(h["volume"]), density_kg_m3=_number(d.WaterDensity)*1000,
                       cg_m=list(map(_number, h["centreOfMass"])), cb_m=list(map(_number, h["centreOfBuoyancy"])))
        else:
            raise ValueError("Select a .sim for native vessel tables")
    else:
        raise ValueError("Choose .owr or .sim results")
    if _digest(path) != digest:
        raise ValueError("Source changed during import")
    return dict(out, source_sha256=digest, provider_version=str(api.DLLVersion()))


def write_flex_table(path, record):
    """Keep the simulator conventions. This is not a normalized comparison."""
    text = json.dumps(dict(record, format="orcaflex-native-displacement-v1",
                           units="SI m, te, kN", null_values="Orcina default or special axis value"),
                      allow_nan=False, indent=2)
    with Path(path).open("x", encoding="utf8") as f:
        f.write(text)
