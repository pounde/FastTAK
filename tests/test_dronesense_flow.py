"""Runs the DroneSense flow's function nodes under Node.js with Node-RED's
runtime objects stubbed, so the CoT and the MediaMTX API calls they produce
can be asserted without a running Node-RED.

Requires `node` on PATH (GitHub's ubuntu runners ship it).
"""

import json
import shutil
import subprocess
from pathlib import Path
from xml.etree import ElementTree

import pytest

REPO = Path(__file__).resolve().parents[1]
FLOW = json.loads((REPO / "nodered" / "flows-library" / "dronesense.json").read_text())
NODE = shutil.which("node")

HARNESS = r"""
const fs = require('fs');
const { EventEmitter } = require('events');
const { func, msg, env, flow, apiStatus, context } = JSON.parse(fs.readFileSync(0, 'utf8'));

const store = Object.assign({}, flow);
const ctxStore = Object.assign({}, context);
const logs = { error: [], warn: [], log: [] };
const calls = [];

const http = {
  request(opts, cb) {
    calls.push(opts);
    const req = new EventEmitter();
    req.setTimeout = () => {};
    req.write = () => {};
    req.destroy = () => {};
    req.end = () => {
      const res = new EventEmitter();
      res.statusCode = apiStatus;
      cb(res);
      res.emit('data', apiStatus === 200 ? '{"items":[]}' : '');
      res.emit('end');
    };
    return req;
  },
};

const fn = new Function('msg', 'env', 'flow', 'context', 'node', 'http', 'tls', 'crypto', func);
Promise.resolve(fn(
  msg,
  { get: (k) => env[k] },
  { get: (k) => store[k], set: (k, v) => { store[k] = v; } },
  { get: (k) => ctxStore[k], set: (k, v) => { ctxStore[k] = v; } },
  {
    error: (m) => logs.error.push(String(m)),
    warn: (m) => logs.warn.push(String(m)),
    log: (m) => logs.log.push(String(m)),
  },
  http, {}, require('crypto'),
)).then((out) => {
  const result = { out: out === undefined ? null : out, logs, flow: store, calls };
  process.stdout.write(JSON.stringify(result));
});
"""


def _func(node_id: str) -> str:
    return next(n for n in FLOW if n["id"] == node_id)["func"]


def _run(node_id: str, *, msg=None, env=None, flow=None, context=None, api_status=200) -> dict:
    if NODE is None:
        pytest.fail("node is not on PATH; install Node.js to run the flow tests")
    payload = {
        "func": _func(node_id),
        "msg": msg or {},
        "env": env or {},
        "flow": flow or {},
        "context": context or {},
        "apiStatus": api_status,
    }
    result = subprocess.run(
        [NODE, "-e", HARNESS],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


DRONE = {
    "id": "d1",
    "latitude": 38.9,
    "longitude": -77.0,
    "isDrone": True,
    "callSign": "D1",
    "sensors": [{"id": "s1", "name": "cam", "rtsp_url": "rtsps://relay.example:443/x"}],
}


def _build(env):
    return _run("ds-build", msg={"payload": [DRONE], "missionLabel": "M"}, env=env)


def _platform_cot(result) -> str:
    return next(m["payload"] for m in result["out"][0] if 'uid="ds-d1"' in m["payload"])


def test_video_url_carries_the_viewer_credential():
    result = _build({"SERVER_ADDRESS": "tak.example.org", "MEDIAMTX_VIEWER_PASSWORD": "abc123"})
    cot = _platform_cot(result)
    assert 'url="rtsp://viewer:abc123@tak.example.org:8554/ds/s1?tcp"' in cot


def test_connection_entry_address_carries_the_viewer_credential():
    # ATAK connects from ConnectionEntry, which has no username/password attributes.
    result = _build({"SERVER_ADDRESS": "tak.example.org", "MEDIAMTX_VIEWER_PASSWORD": "abc123"})
    assert 'address="viewer:abc123@tak.example.org"' in _platform_cot(result)


def test_missing_viewer_password_emits_no_video_but_keeps_the_proxy_path():
    result = _build({"SERVER_ADDRESS": "tak.example.org"})
    cot = _platform_cot(result)
    assert "<__video/>" in cot
    assert "rtsp://" not in cot
    assert "ds/s1" in result["flow"]["dsDesired"]
    assert any("MEDIAMTX_VIEWER_PASSWORD" in e for e in result["logs"]["error"])


@pytest.mark.parametrize(
    "field",
    [
        "latitude",
        "longitude",
        "altitudeMsl",
        "altitudeAgl",
        "geoidN",
        "heading",
        "speed",
        "spoiLat",
        "spoiLng",
    ],
)
def test_non_numeric_upstream_values_never_reach_the_xml(field):
    drone = {**DRONE, "spoiLat": 38.8, "spoiLng": -77.1, field: '1"/><evil x="'}
    result = _run("ds-build", msg={"payload": [drone]}, env={"SERVER_ADDRESS": "tak.example.org"})
    assert result["out"][0] is not None
    assert not any("evil" in m["payload"] for m in result["out"][0])


def test_marker_without_usable_coordinates_is_dropped():
    drone = {**DRONE, "latitude": "not-a-number"}
    result = _run("ds-build", msg={"payload": [drone]}, env={"SERVER_ADDRESS": "tak.example.org"})
    assert result["out"][0] == []


def test_valid_telemetry_reaches_the_cot():
    drone = {**DRONE, "altitudeMsl": 120.5, "geoidN": -33.0, "heading": 90, "speed": "4.5"}
    result = _run("ds-build", msg={"payload": [drone]}, env={"SERVER_ADDRESS": "tak.example.org"})
    cot = _platform_cot(result)
    assert 'lat="38.9" lon="-77" hae="87.5"' in cot
    assert 'course="90" slope="0.0" speed="4.5"' in cot


def test_remarks_leave_out_the_upstream_relay_url():
    cot = _platform_cot(_build({"SERVER_ADDRESS": "tak.example.org"}))
    assert "relay.example" not in cot


def test_remarks_keep_the_web_link():
    sensor = {**DRONE["sensors"][0], "video_url": "https://view.example/s1"}
    drone = {**DRONE, "sensors": [sensor]}
    result = _run("ds-build", msg={"payload": [drone]}, env={"SERVER_ADDRESS": "tak.example.org"})
    assert "Web: https://view.example/s1" in _platform_cot(result)


def _build_one(item):
    return _run("ds-build", msg={"payload": [item]}, env={"SERVER_ADDRESS": "t"})["out"][0]


def test_hae_is_unknown_without_geoid_separation():
    cot = _platform_cot({"out": [_build_one({**DRONE, "altitudeMsl": 120.5})]})
    assert 'hae="9999999.0"' in cot
    assert "120.5" not in cot


def test_hae_is_unknown_without_altitude():
    cot = _platform_cot({"out": [_build_one({**DRONE, "geoidN": -33.0})]})
    assert 'hae="9999999.0"' in cot


def test_spi_height_is_unknown():
    drone = {**DRONE, "spoiLat": 38.8, "spoiLng": -77.1, "altitudeMsl": 50, "geoidN": -33.0}
    spi = next(m["payload"] for m in _build_one(drone) if "b-m-p-s-p-i" in m["payload"])
    assert 'hae="9999999.0"' in spi


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        ({"droneName": "M30T-4", "callSign": "Pat", "model": "Matrice 30T"}, "M30T-4"),
        ({"callSign": "Pat", "model": "Matrice 30T"}, "Pat"),
        ({"model": "Matrice 30T"}, "Matrice 30T"),
        ({}, "d1"),
    ],
)
def test_drone_callsign_fallback(fields, expected):
    drone = {k: v for k, v in DRONE.items() if k != "callSign"} | fields
    cot = _platform_cot({"out": [_build_one(drone)]})
    assert f'<contact callsign="{expected}"/>' in cot


def test_ground_sensor_keeps_callsign_and_has_no_pilot_line():
    item = {**DRONE, "isDrone": False, "droneName": "ignored", "callSign": "Roof Cam"}
    cot = _platform_cot({"out": [_build_one(item)]})
    assert '<contact callsign="Roof Cam"/>' in cot
    assert "Pilot:" not in cot


def test_drone_remarks_carry_pilot_and_agl():
    drone = {**DRONE, "droneName": "M30T-4", "callSign": "Pat", "altitudeAgl": 36.3}
    cot = _platform_cot({"out": [_build_one(drone)]})
    assert "Pilot: Pat" in cot
    assert "AGL: 36 m" in cot


def test_drone_name_is_escaped_everywhere():
    drone = {**DRONE, "droneName": 'A"<B', "spoiLat": 38.8, "spoiLng": -77.1}
    assert all('A"<B' not in m["payload"] for m in _build_one(drone))


GEOID_POINTS = [  # (lat, lon, full-resolution EGM96 N from nodered/tools/build_geoid_node.py)
    (0.0, 0.0, 17.16),
    (40.7936, -73.7751, -32.19),
    (38.9, -77.0, -33.29),
    (39.74, -104.99, -16.98),  # Denver: mountains, worst case for a coarse grid
]


def _geoid(lat, lon):
    out = _run("ds-geoid", msg={"payload": [{"latitude": lat, "longitude": lon}]})["out"]
    return out["payload"][0]["geoidN"]


@pytest.mark.parametrize(("lat", "lon", "expected"), GEOID_POINTS)
def test_geoid_matches_full_resolution_egm96(lat, lon, expected):
    assert abs(_geoid(lat, lon) - expected) <= 1.0


@pytest.mark.parametrize(
    ("lat", "lon"), [(90, 0), (-90, 0), (10, 180), (10, -180), (10, 179.99), (10, 359.5)]
)
def test_geoid_handles_poles_and_antimeridian(lat, lon):
    n = _geoid(lat, lon)
    assert isinstance(n, int | float)
    assert -110 < n < 90


def test_geoid_ignores_a_grid_restored_from_a_persistent_context_store():
    # localfilesystem context stores a Buffer as JSON; it comes back as a plain object.
    stale = {"egm96": {"type": "Buffer", "data": [0, 0, 0, 0]}}
    msg = {"payload": [{"latitude": 0.0, "longitude": 0.0}]}
    out = _run("ds-geoid", msg=msg, context=stale)["out"]
    assert abs(out["payload"][0]["geoidN"] - 17.16) <= 1.0


def test_geoid_skips_items_without_coordinates():
    out = _run("ds-geoid", msg={"payload": [{"latitude": "x", "longitude": 1}, {}]})["out"]
    assert all("geoidN" not in item for item in out["payload"])


def test_geoid_passes_non_array_payload_through():
    out = _run("ds-geoid", msg={"payload": {"error": "boom"}})["out"]
    assert out["payload"] == {"error": "boom"}


def test_geoid_node_sits_between_api_and_build():
    nodes = {n["id"]: n for n in FLOW}
    assert nodes["ds-http"]["wires"] == [["ds-geoid"]]
    assert nodes["ds-geoid"]["wires"] == [["ds-build"]]
    assert nodes["ds-geoid"]["libs"] == []


def test_airframe_names_dronesense_as_its_source():
    """A plugin tells DroneSense airframes from other UAS feeds by this tag."""
    drone = {**DRONE, "spoiLat": 38.91, "spoiLng": -77.01}
    events = _run("ds-build", msg={"payload": [drone]}, env={"SERVER_ADDRESS": "tak.example.org"})
    platform, spi = (m["payload"] for m in events["out"][0])
    assert '<derived_from value="_dronesense"/>' in platform
    assert "derived_from" not in spi


def test_ground_units_carry_no_source_tag():
    operator = {**DRONE, "isDrone": False, "sensors": []}
    result = _run(
        "ds-build", msg={"payload": [operator]}, env={"SERVER_ADDRESS": "tak.example.org"}
    )
    assert "derived_from" not in _platform_cot(result)


def test_every_emitted_event_is_well_formed_xml():
    drone = {**DRONE, "spoiLat": 38.91, "spoiLng": -77.01}
    operator = {**DRONE, "id": "op1", "isDrone": False}
    env = {"SERVER_ADDRESS": "tak.example.org", "MEDIAMTX_VIEWER_PASSWORD": "abc123"}
    result = _run("ds-build", msg={"payload": [drone, operator], "missionLabel": "M"}, env=env)
    for message in result["out"][0]:
        ElementTree.fromstring(message["payload"].encode())


def test_reconcile_authenticates_to_the_api():
    result = _run("ds-reconcile", env={"MEDIAMTX_API_PASSWORD": "apipw"})
    assert result["calls"], "reconcile made no API call"
    assert all(c.get("auth") == "api:apipw" for c in result["calls"])


def test_reconcile_names_a_credential_rejection():
    result = _run("ds-reconcile", env={"MEDIAMTX_API_PASSWORD": "wrong"}, api_status=401)
    assert any("rejected credentials" in w for w in result["logs"]["warn"])
