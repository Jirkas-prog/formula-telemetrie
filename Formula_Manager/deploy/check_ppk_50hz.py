"""Check timestamp preservation through SBF -> RINEX -> PPK -> SQLite (Linux).

The first two epochs of RTKLIB's reference pair provide the observations.
Intermediate epochs are synthetic. This test makes no claim about position accuracy.
"""
import argparse
import binascii
import hashlib
import json
import struct
import tempfile
import urllib.request
from pathlib import Path

from check_ppk import FIXTURES, PPK, wait

SOURCE = "https://raw.githubusercontent.com/tomojitakasu/RTKLIB/180043ee24b6d2b168f98b64be15f69d50046b1a/test/data/rinex/"
WEEK = 1316
START_MS = 518400000
L1_WAVELENGTH = 299792458 / 1575420000


def endpoints(data):
    lines = data.decode("ascii").splitlines()
    start = next(i+1 for i,line in enumerate(lines) if line[60:].strip()=="END OF HEADER")
    count = int(lines[start][29:32])
    epochs = []
    for i in (start, start+1+count):
        satellites = [int(lines[i][j+1:j+3]) for j in range(32,32+3*count,3)]
        assert int(lines[i][29:32]) == count
        epochs.append({sat: [float(line[j:j+14]) for j in (0,16,32,48)]
                       for sat,line in zip(satellites,lines[i+1:i+1+count])})
    assert epochs[0].keys() == epochs[1].keys()
    return lines[:start], lines[start], epochs


def interpolate(epochs, sat, seconds):
    return [a+(b-a)*seconds/30 for a,b in zip(epochs[0][sat],epochs[1][sat])]


def rover_sbf(data):
    _, _, obs = endpoints(data)
    frames = bytearray()
    for ms in range(0,2000,20):
        payload = bytearray(struct.pack("<IH6B",START_MS+ms,WEEK,len(obs[0]),20,12,0,0,0))
        for prn in obs[0]:
            phase, code, _, _ = interpolate(obs,prn,ms/1000)
            code_mm = round(code*1000)
            # Shift the constant integer ambiguity into the SBF carrier-offset range.
            phase_origin,code_origin = obs[0][prn][:2]
            phase += round(code_origin/L1_WAVELENGTH-phase_origin)
            offset = round(1000*(phase-code_mm/1000/L1_WAVELENGTH))
            payload.extend(struct.pack("<BBBBIiHbBHBB",prn,0,prn,code_mm>>32,code_mm&0xffffffff,
                                       -2147483648,offset%65536,offset//65536,140,1000,0,0))
        body = struct.pack("<HH",4027,len(payload)+8)+payload
        frames.extend(b"$@"+struct.pack("<H",binascii.crc_hqx(body,0))+body)
    return bytes(frames)


def base_rinex(data):
    header, stamp, obs = endpoints(data)
    lines = [f"{1:10.4f}"+line[10:] if line[60:].strip()=="INTERVAL" else line for line in header]
    for sec in range(3):
        lines.append(stamp[:15]+f"{sec:11.7f}"+stamp[26:])
        for sat in obs[0]:
            lines.append("".join(f"{v:14.3f}  " for v in interpolate(obs,sat,sec)))
    return ("\n".join(lines)+"\n").encode("ascii")


def check(root, fixtures):
    ppk = PPK(root)
    names = ("07590920.05o","30400920.05o","07590920.05n")
    files = []
    for name in names:
        if fixtures:
            data = (fixtures/name).read_bytes()
        else:
            with urllib.request.urlopen(SOURCE+name, timeout=30) as f:
                data = f.read()
        assert hashlib.sha256(data).hexdigest()==FIXTURES[name]
        files.append(data)
    inputs = (("rover.sbf",rover_sbf(files[0])), ("base.obs",base_rinex(files[1])), ("gps.nav",files[2]))
    ids = []
    for name,data in inputs:
        (ppk.inbox/name).write_bytes(data)
        wait(ppk,"import",dict(target="inbox",path=name))
        with ppk.db() as db:
            ids.append(db.execute("SELECT id FROM assets WHERE name=?",(name,)).fetchone()[0])
    expected = [(WEEK,START_MS+ms) for ms in range(0,2000,20)]
    for direction in ("forward","combined"):
        job = wait(ppk,"solve",dict(rover=ids[0],base=ids[1],nav=[ids[2]],reference="header",direction=direction))
        with ppk.db() as db:
            rows = db.execute("SELECT gps_week,tow_ms FROM epochs WHERE job=? ORDER BY gps_week,tow_ms",(job,))
            actual = list(map(tuple,rows))
            solver = json.loads(db.execute("SELECT solver FROM jobs WHERE id=?",(job,)).fetchone()[0])
        assert actual == expected, f"{direction}: {len(actual)}/100 epoch, chybí {sorted(set(expected)-set(actual))[:4]}"
        print(f"{direction}: {len(actual)}/100 epoch v SQLite, krok 20 ms, {solver['program']}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixtures",type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        check(Path(tmp),args.fixtures)
