"""Reproduce the two PPK solutions on the RTKLIB reference pair (Linux, Python 3)."""
import argparse
import hashlib
import importlib.util
import json
import math
import shutil
import subprocess
import statistics
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROJECT = HERE.parents[1] / "Formula_Manager"
if not (PROJECT / "ppk.py").is_file():
    PROJECT = HERE.parents[1] / "Doplňkové_materiály" / "Formula_Manager"
sys.path.insert(0, str(PROJECT))
sys.path.insert(0, str(PROJECT / "deploy"))
from check_ppk import FIXTURES, wait
from ppk import PPK, SOLVER_OPTIONS, rinex_xyz

UPSTREAM = "https://raw.githubusercontent.com/tomojitakasu/RTKLIB/180043ee24b6d2b168f98b64be15f69d50046b1a/test/data/rinex/"


def ecef(row):
    phi, lam = map(math.radians, (row["lat"], row["lon"]))
    h = row["height_m"]
    f = 1 / 298.257223563
    e2 = f * (2-f)
    n = 6378137 / math.sqrt(1-e2*math.sin(phi)**2)
    return ((n+h)*math.cos(phi)*math.cos(lam), (n+h)*math.cos(phi)*math.sin(lam),
            ((1-e2)*n+h)*math.sin(phi))


def enu(xyz, origin, lat, lon):
    x, y, z = (a-b for a, b in zip(xyz, origin))
    p, l = map(math.radians, (lat, lon))
    q = math.cos(l)*x + math.sin(l)*y
    return (-math.sin(l)*x + math.cos(l)*y, -math.sin(p)*q + math.cos(p)*z,
            math.cos(p)*q + math.sin(p)*z)


def solve_pair(root, fixtures):
    ppk = PPK(root)
    ids = []
    for name, sha in FIXTURES.items():
        path = ppk.inbox / name
        if fixtures:
            shutil.copyfile(fixtures / name, path)
        else:
            with urllib.request.urlopen(UPSTREAM + name, timeout=30) as f:
                path.write_bytes(f.read())
        assert hashlib.sha256(path.read_bytes()).hexdigest() == sha
        wait(ppk, "import", dict(target="inbox", path=name))
        with ppk.db() as db:
            ids.append(db.execute("SELECT id FROM assets WHERE sha256=?", (sha,)).fetchone()[0])
    rover, base, nav = ids
    results = {}
    epochs = {}
    for direction in ("forward", "combined"):
        job = wait(ppk, "solve", dict(rover=rover, base=base, nav=[nav], reference="header", direction=direction))
        with ppk.db() as db:
            rows = list(db.execute("SELECT * FROM epochs WHERE job=? ORDER BY gps_week,tow_ms", (job,)))
            detail = db.execute("SELECT reference,solver,note FROM jobs WHERE id=?", (job,)).fetchone()
        first = dict(rows[0])
        base_xyz = list(map(float, json.loads(detail["reference"])[1:]))
        xyz = [ecef(row) for row in rows]
        center = list(map(statistics.mean, zip(*xyz)))
        displacements = [enu(point, center, first["lat"], first["lon"]) for point in xyz]
        results[direction] = dict(note=detail["note"], solver=json.loads(detail["solver"]),
            first=first, last_tow_ms=rows[-1]["tow_ms"], baseline_first_m=math.dist(xyz[0], base_xyz),
            horizontal_rms_about_center_m=math.sqrt(statistics.mean(e*e+n*n for e,n,u in displacements)),
            vertical_rms_about_center_m=math.sqrt(statistics.mean(u*u for e,n,u in displacements)))
        epochs[direction] = {(row["gps_week"], row["tow_ms"]): point for row, point in zip(rows,xyz)}
    shared = epochs["forward"].keys() & epochs["combined"].keys()
    diffs = [math.dist(epochs["forward"][key], epochs["combined"][key]) for key in shared]
    results["comparison"] = dict(common=len(shared), max_delta_3d_m=max(diffs), median_delta_3d_m=statistics.median(diffs))
    return results


def benchmark_solver(root):
    paths = [root / "imports" / name for name in FIXTURES]
    reference = list(map(str, rinex_xyz(paths[1])))
    times = {"forward": [], "combined": []}
    for it in range(8):
        for direction in (list(times) if it % 2 == 0 else list(reversed(times))):
            cmd = ["rnx2rtkp", *SOLVER_OPTIONS]
            if direction == "combined":
                cmd.append("-c")
            start = time.perf_counter()
            subprocess.run([*cmd, "-r", *reference, "-o", root/"bench.pos", *paths],
                           check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            times[direction].append(time.perf_counter()-start)
    return dict(seconds=times, medians_s={k: statistics.median(v) for k,v in times.items()})


def benchmark(root, old_path):
    spec = importlib.util.spec_from_file_location("original_ppk", old_path)
    old = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(old)
    managers = []
    times = [[], []]
    changes = []
    for index, cls in enumerate((old.PPK, PPK)):
        data = root / str(index)
        data.mkdir()
        manager = cls(data)
        name = "io-fixture.sbf"
        with (manager.inbox/name).open("wb") as stream:
            block = b"$@" + bytes(1024*1024-2)
            for _ in range(32):
                stream.write(block)
        params = dict(target="inbox", path=name)
        with manager.db() as db:
            manager._import(db, params)
        managers.append(manager)
    for it in range(6):
        for i in ((0, 1) if it % 2 == 0 else (1, 0)):
            start = time.perf_counter()
            with managers[i].db() as db:
                message = managers[i]._import(db, params)
                assert "již je" in message
                changes.append((i, db.total_changes))
            times[i].append(time.perf_counter()-start)
    return dict(bytes=32*1024**2, seconds=times, medians_s=list(map(statistics.median,times)),
                row_changes_per_attempt=[sorted({n for j,n in changes if j==i}) for i in (0,1)])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixtures", type=Path, help="Local copies of the three original RINEX files")
    parser.add_argument("--predchozi", type=Path, help="Also benchmark duplicate import against original ppk.py")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        output = solve_pair(root, args.fixtures)
        if args.predchozi:
            output["solver_runtime"] = benchmark_solver(root)
            output["duplicate_import"] = benchmark(root, args.predchozi)
        print(json.dumps(output, ensure_ascii=False, indent=2))
