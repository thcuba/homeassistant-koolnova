# Tests

Everything runs on `unittest` + `unittest.mock` — no pytest. Two dependencies come from the
integration itself, and both are needed for the whole suite to run:

```bash
pip install requests voluptuous   # requests: the vendored client; voluptuous: config/options flow
python3 -m unittest discover -s tests -t .   # -t . makes the imports work without PYTHONPATH
```

Without `requests` the discovery drops eight modules and reports `Ran 65 tests` instead of ~260;
without `voluptuous` the seven config/options flow tests skip as `needs voluptuous`. Both are
*environment* problems, not regressions — check the `Ran` count and the skip list before blaming
the code.

Most Home Assistant modules are covered by the stubs installed in `test_binary_sensor.py`
(`_install_home_assistant_stubs`), so they run without a HA install. The exceptions are listed
below and skip as `needs Home Assistant`; the `tests-ha` CI job installs `homeassistant==2026.11.0`
and runs each module on its own so those tests are actually executed.

**Every HTTP call is mocked. Never put real credentials, tokens or hostnames in here** — an earlier
`tests/` directory held API exploration scripts with a plaintext password and had to be purged from
git history in v1.2.6.

| File | Guards against |
|---|---|
| `test_session.py` | the login payload field (`email`, not `username`) and the browser headers, i.e. the v1.3.0 → v1.3.1 regression and issue #4; the request throttle and the auth-failure cooldown that prevent IP bans |
| `test_client.py` | HTTP verbs and paths per endpoint (`PUT` for sensors, `PATCH` for topics) and response parsing |
| `test_const.py` | the mode/status/fan code tables and their auto-generated inverses |
| `test_const_coordinator.py` | the project-mode table, `TopicModes` filtering, the payload helpers built on top of them, and background hub discovery not blocking the initial refresh |
| `test_coordinator.py` | the sensor cache, the full/sensors-only cycle split and the hub reads |
| `test_climate.py` | the project entity: payload shape (`mode` alone, flag alone, `off`), starting from stopped, the `last_sync` verification and a dropped command |
| `test_climate_zone.py` | the zone and hub entities, which had no tests: the body of every command, the commands that must send nothing, the `status`/`speed` codes read back, availability, a cloud error notifying instead of raising, and hub entities added dynamically once background discovery completes |
| `test_climate_precision.py` | the temperature step/precision handling and rounding on both entities |
| `test_binary_sensor.py` | connectivity/status entities, and the HA stubs every other module reuses |
| `test_switch.py` | the on/off switch payloads |
| `test_sensor.py` | the zone sensors: which zones get an entity, units, unavailability — **needs a real Home Assistant** |
| `test_config_flow.py` | the user and options steps with modern selectors, the temperature range guard, `heat_source` — needs `voluptuous` |
| `test_integration.py` | the real client → session → `requests` stack against a local `http.server`, i.e. the URL constants and the wire format rather than HA's plumbing |
| `test_translations.py` | the translations keeping the structure of `strings.json` in every language |
| `test_no_committed_secrets.py` | a credential or a real email address committed anywhere in the tree |
| `test_version_sync.py` | tag ↔ `manifest.json` ↔ `hacs.json` staying in step — **needs the git tags**, so it self-skips in CI where `actions/checkout` does not fetch them |

See [../docs/DEVELOPMENT.md](../docs/DEVELOPMENT.md) for the release side.
