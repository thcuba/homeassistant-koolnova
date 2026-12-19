# Changelog

Every published version of the integration. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and versioning follows
[SemVer](https://semver.org/): the git tag and the `"version"` field in `manifest.json` are always
identical (see [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md#publishing-a-release)).

## [Unreleased]

### Added

- **The integration now reads which project modes the installation actually runs.** The cloud
  exposes a `TopicModes` entry in `topic.configurations`: a positional string of `0`/`1` where the
  character at index *N* is the flag for project mode code *N*. Only the enabled modes are offered
  on the climate entity, and a code is only sent if the installation reports it as enabled —
  picking "heat" on an installation wired for ducted air alone no longer PATCHes a mode it cannot
  run. Ported from upstream (`luisgsluis`) 4.0.0, but **additively**: presets and the `heat_source`
  option remain the way to choose a circuit, where upstream replaced them with a `(mode,
  TopicModes)` lookup. The two new attributes — `project_mode_code` (the raw string) and
  `system_modes` (its HA-mode view) — make the narrowing visible without reading the API.
  When `TopicModes` is missing nothing is known, so nothing is narrowed and the entity behaves
  exactly as before. `filter_project_hvac_modes()` also never returns an empty list, so a
  contradictory string cannot leave the entity with no mode to offer.
  See [docs/API.md](docs/API.md#enabled-modes-topicmodes).
- **The minimum Home Assistant version is now `2026.11.0`** (`hacs.json`), up from `2025.12.0`.
  The entity now uses the `native_*` temperature API, which is what that floor is for.
- **Continuous integration is split in two.** `tests.yml` runs the suite on its own, once on
  Python 3.13 without Home Assistant (module-level stubs stand in for the HA imports, except in
  `test_sensor`, which needs a real one) and once on 3.14 against a
  real `homeassistant==2026.11.0`, failing per test module if anything is skipped as
  "needs Home Assistant" or reports a non-`OK` verdict. `validate.yml` keeps HACS/hassfest.
- **The zone and hub climate entities now have tests, and they had none.** They are the entities a
  user actually commands — a zone temperature, a fan speed, an on/off — and each command is a
  PATCH to the cloud, so a wrong field name or a wrong code reaches the installation while Home
  Assistant cheerfully reports the value it just wrote. `tests/test_climate_zone.py` pins the body
  of every command (`setpoint_temperature`, `speed`, the zone `status`; `State`/`Mode` for the
  hub), the rounding to the configured step, and above all the commands that must send
  **nothing**: an out-of-range temperature, a fan label outside the table, an HVAC mode the
  options do not offer. It also covers the read side (a `status` code the options do not offer
  reads as `off`, availability follows the project's `is_online`, the raw codes stay visible in
  the attributes) and a cloud error, which must notify instead of raising into the event loop.
  Coverage of `climate.py` goes from 35% to 64% without touching the integration.

### Changed

- **Avvio più rapido: la scoperta degli hub non blocca più il setup.** Il primo refresh caricava
  anche `/modules/` e una `GET /hub/{id}/state` per ogni hub, tutti serializzati dal freno di 12 s:
  con N hub il setup restava fermo circa `(N + 3) x 12 s` prima che qualsiasi entità comparisse.
  Ora il refresh iniziale carica solo progetti e sensori, mentre la scoperta degli hub parte in
  background dopo il caricamento delle piattaforme e le entità hub vengono aggiunte quando arriva
  il risultato (`climate.async_setup_entry` ascolta il coordinator). Il freno resta a 12 s e il
  ciclo completo periodico continua ad aggiornare anche gli hub; il fallback `/devices/` non
  ripete la scoperta. Il tempo di attesa prima delle entità progetto/zone scende a circa due
  richieste (login più progetti e sensori), gli hub compaiono dopo circa `(N + 1) x 12 s`.
- **Il `ThreadPoolExecutor` degli hub è stato rimosso, e con lui il suo test.** Era nato l'11 ottobre
  per risolvere un N+1 vero (un `get_hub_state` per hub, uno dopo l'altro), quando le richieste
  potevano davvero sovrapporsi. Dal freno di 10 s (#107) e soprattutto dalla sua serializzazione
  (#111) due chiamate non possono più essere in volo insieme: i thread di `_fetch_hubs` si mettono in
  coda sullo stesso freno e il tempo totale è N × `MIN_REQUEST_INTERVAL` in ogni caso. `_fetch_hubs` è
  ora un ciclo semplice, che dice cosa succede davvero invece di promettere un parallelismo che il
  freno annulla. `tests/test_coordinator_hub_performance.py` è eliminato: stampava un benchmark ma
  asseriva soltanto il numero di hub, e con il client mockato il freno non entrava nel quadro —
  passava identico anche con la lettura sequenziale.
- **Il freno delle richieste passa da 10 s a 12 s.** Koolnova banna l'IP sopra una
  richiesta ogni 30 s di media e non perdona singole infrazioni: il freno sale, non
  scende, e c'e' un test che impedisce di abbassarlo in silenzio.
- **Rimosso `/devices/` dal ciclo delle richieste.** L'umidità di ogni stanza veniva letta
  da un secondo endpoint, che costa un intervallo di 12 s a ogni ciclo completo (e a ogni
  setup): un spreco, perché il booleano `topic_info.humidity` è falso su quasi tutti gli
  account e il dato numerico arriva già nel payload delle zone (`topics/sensors/`), che il
  client trasforma in `Room_humidity`. Eliminati `get_sensor_humidity_map()` e il suo test.
  `Room_humidity` e `Room_co2` restano, alimentati dal payload principale.

### Fixed

- **La documentazione del freno dice 12 s, non più 10 s.** `README.md` (due punti),
  `docs/DEVELOPMENT.md` e `docs/TROUBLESHOOTING.md` citavano ancora il valore precedente alla #115,
  quindi chi leggeva la doc per capire perché l'integrazione manda i comandi uno alla volta trovava un
  numero che il codice non usa più. `docs/DEVELOPMENT.md` citava anche il `ThreadPoolExecutor` appena
  rimosso.
- **The integration no longer gets a PATCH the cloud silently drops, and a command that was not
  applied is no longer believed.** Measured on a real installation: after a stop, the project still
  carries its last `mode`, so leaving `off` asks for a mode identical to the stored one — and the
  cloud answers `200` with the values echoed back while leaving `last_sync` untouched and the
  system stopped. Two consequences, both fixed here. The stop flag now travels **alone** when the
  mode does not change (exactly what the app's Start appears to do) and together with the mode when
  it does, so it is still **one** request per command and the API rate limit is untouched. And the
  response is no longer taken as proof: `last_sync` deciding whether the command was applied, so a
  dropped command neither replaces the cached state nor goes unnoticed — it is logged and surfaced
  as a notification, instead of having Home Assistant report a mode the installation is not
  running for up to an hour.
- **Leaving `off` no longer depends on a cache that can be an hour old.** The stop flag was
  cleared only when the cached `is_stop` said the installation was stopped, and projects are
  re-read only once per `project_update_frequency` coordinator cycles — 60 × 60 s with the current
  options, and the same hour with the defaults (20 × 180 s). A stale cache therefore sent
  `{"mode": N}` alone and nothing cleared the stop: the installation stayed stopped with the new
  mode merely set, which is the symptom reported by @DaniCai130 after `off` → `heat`.
  `is_stop: false` is now sent unconditionally with a running mode. It stays **one** request, so
  nothing changes for the API rate limit, and the behaviour was verified on a real installation,
  where the system left the stopped state and became *ready*.
- **Seven tests were skipped on every run and nobody noticed, because a skip is a success.**
  `unittest` counts a skipped test as passing, so the `Tests` job stayed green while
  `test_config_flow`'s seven selector tests never ran: they need `voluptuous` to import, not Home
  Assistant, and that job installed `requests` alone. Twenty-three tests were skipped there in
  total — those seven, the fourteen that genuinely need a real Home Assistant, and the two
  version tests, which self-skip because `actions/checkout` does not fetch the tags. The
  dependency is now installed in that job, the skip message reads `needs voluptuous` instead of
  blaming a Home Assistant environment, and the job **fails on any skip it does not expect**:
  only `needs Home Assistant`, `nessun tag nel repo` and `HEAD non e' un tag` are allowed, so the
  next accidental skip is a red build instead of a silent hole. `tests/README.md` no longer claims
  the Home Assistant side is uncovered: it lists what each file guards and which two modules need
  a real installation.
- **The project entity no longer offers `auto`.** There is no `auto` code in the project payload,
  so selecting it sent nothing at all and the only trace was a line in the log — reported by
  @DaniCai130, who tested 2.0.13 against the app ("auto → no effect: the project stays in the
  previous mode"). `PROJECT_HVAC_MODES` is now derived from `KOOLNOVA_PROJECT_MODE_CODE` (cool,
  heat) plus `off`: the options selector lists only those, and saved options carrying anything else
  are filtered out, falling back to the default rather than leaving the entity with no mode to
  offer. **Zones keep `auto`** — their `status 03` really exists — and so does the fan: `auto` as a
  fan speed is a different field and works, as @DaniCai130 pointed out.
- **Two `test_config_flow` tests errored on every run**, and had for several releases.
  `vol.Schema.__init__` preserves `vol.Marker` objects as keys, so
  `schema.schema["key"]` returns the *validator*, not the marker — and `marker.default` is a
  zero-argument callable returning the value, not the value. The assertions read the default off
  the wrong object. A `_heat_source_default()` helper now walks the markers and calls `default()`.
- **The coordinator now passes its `config_entry` to `DataUpdateCoordinator`.** It was relying on
  the deprecated ContextVar fallback, which makes Home Assistant call `frame.report_usage()` — and
  that raises `RuntimeError: Frame helper not set up` anywhere the frame helper is not initialised.
  Constructing the coordinator outside a running HA instance therefore worked only by accident, and
  stopped working as soon as the suite ran against a real Home Assistant. Now the entry is passed
  explicitly, which is the supported API and needs no frame helper.
- **`tests/test_switch.py` could not be imported on its own.** It stubbed `homeassistant.components`
  and `homeassistant.components.climate` but not the `homeassistant.config_entries`, `.const`,
  `.core`, `.exceptions` and `.helpers.update_coordinator` modules that importing
  `custom_components.koolnova` pulls in, so it only passed when another test module had already
  registered them in `sys.modules` — which is exactly what `unittest discover` did. Every stub is
  now installed by the module itself and guarded with a `not in sys.modules` check, so a real Home
  Assistant import still wins when HA is installed.

## [2.0.13] — 2026-11-20

### Changed

- **The integration now spaces its own requests: at least 10 s between any two API calls.** The
  ban Koolnova applies is per IP and is triggered by bursts, and the bursts were real: a full
  refresh issues `projects/` + `topics/sensors/` + `modules/` + one `hub/{id}/state` per hub back to
  back (the hubs through a `ThreadPoolExecutor`), and `koolnova.set_all_zones_mode` fires one PATCH
  per zone at the same instant through `asyncio.gather`. `update_interval` only spaced whole cycles,
  so none of that shaping existed. `KoolnovaClientSession` now holds a process-wide brake
  (`MIN_REQUEST_INTERVAL = 10 s`) applied to every call, login included, and serialised: requests
  that start together leave one at a time. The lock is held during the wait, because spacing
  without serialising would still let two calls overlap. A multi-zone command is therefore slower —
  five zones become ~40 s instead of instant — which is the intended trade-off, and `docs/API.md`
  says plainly that 10 s is not by itself the 30 s ban threshold.
- `docs/TROUBLESHOOTING.md` was not valid UTF-8 (one cp1252 byte); it is now.

### Changed

- **The release check now refuses a tag whose commit is not on `main`.** The version comparison reads
  the `manifest.json` *inside* the tag, so a tag cut on a side branch with a matching manifest passed —
  and HACS would have served code that was never merged. The tag build runs
  `check_version.py --tag <tag> --require-on-main origin/main` (the option is opt-in, so local use and
  the pull-request job are unchanged).
- **A version can be validated before tagging**, from *Actions → Release version → Run workflow*. It
  reuses the same comparison and creates nothing: no tag, no release.

## [2.0.12] — 2026-11-16

### Added

- **Modern selectors in config and options flows.** Credentials use `TextSelector` with email and password types; configuration options use `NumberSelector` with units (seconds, cycles, °C) and sliders for temperatures, and `SelectSelector` for precision and HVAC modes.
- **`Project heat source` option** (`air`, the default, `floor` or `both`): selects which circuit(s)
  `heat` and `cool` address, since the app lists cool air, hot air, heat floor, heat floor + hot air,
  cool floor + cool air and auto as separate entries. The project entity also exposes
  `project_mode_raw`, `heat_source` and `configured_heat_source`, so the code table can be checked
  from Home Assistant without reading the API by hand.
- **The five app modes as presets on the project entity** (`cool_air`, `hot_air`, `heat_floor`,
  `cool_both`, `heat_both`): each preset is a (mode, circuit) pair and sends its code directly, so the
  mode the app shows can be picked without going through the options first.
- **`koolnova.set_all_zones_mode` service**: sets the HVAC mode of every zone in every project in one
  go. This is the action that used to hide in the preset slot.

### Changed

- **Presets no longer command the zones in bulk.** The project entity presets used to apply a mode to
  all zones; they now carry the modes the app offers, and the bulk command is
  `koolnova.set_all_zones_mode`.

### Fixed

- **"Off" no longer switches the heating on.** The project mode table mapped `off` to `2`, which the
  app reads as **hot air**: switching the installation off started the heating (issue #96). There is
  no "off" code at all — the installation stops through the `is_stop` flag — so the entity now reads
  that flag first, sets it to stop the project, and clears it again when a mode is requested.
- **The mode table now matches the app:** `1 cool air · 2 hot air · 3 heat floor · 5 cool floor +
  cool air · 6 heat floor + hot air`. The code to send is chosen by `(mode, heat source)` because
  three codes collapse onto `heat` and two onto `cool`. Cooling on the underfloor circuit alone has no
  entry and fails loudly instead of silently picking another circuit.
- **Code `6` is "heat floor + hot air", not "auto".** Verified on a real installation: selecting the
  mode that looked like auto made the app report the combined heating. There is no auto entry at all,
  and code `4` remains unidentified, so it is left unmapped and logged with its raw value.
- **An unmapped project mode logs a warning with its raw value** instead of being silently reported
  as `off`.

### Changed

- **Minimum request timeout lowered to 45 s** (was 50 s). 45 s is the value recommended by
  Koolnova support, so the hard floor is now 45 s; the default stays 50 s.
- **Behaviour change for existing installations:** `heat` and `cool` on the project entity now send
  the entry of the configured heat source, which defaults to `air`. Anyone heating through an
  underfloor circuit must set *Project heat source* to `floor` (or `both`).

## [2.0.10] — 2026-11-05

### Added

- **Per-zone humidity sensors** (thanks to @50bbx). `GET /topics/sensors/` returns a `humidity`
  field (relative humidity, %) for each zone. Every zone that reports a value gets a
  `sensor.koolnova_<room>_humidity` entity (device class `humidity`, state class `measurement`).
  No extra API calls: the value comes from the sensors request the integration already makes. See
  [docs/API.md](docs/API.md).
- **Per-zone CO₂ sensors.** Same mechanism for the `co2` field: `sensor.koolnova_<room>_co2`
  (device class `carbon_dioxide`, ppm), only for zones that report a value.

### Changed

- Humidity and CO₂ entities are created **as soon as a zone starts reporting a value**, not only at
  startup. Previously a probe that began reporting after Home Assistant started needed an
  integration reload to show up. Zones that return `null` still get no entity.

## [2.0.4] — 2026-10-04

### Changed

- **50 s minimum Koolnova request timeout.** The default request timeout is now **50 s** (the value
  recommended by Koolnova support) and requests to the Koolnova servers are hard-floored so they
  never time out below 50 s, even if a lower `request_timeout` is configured. Timeouts on Home
  Assistant calls are unaffected. See [docs/API.md](docs/API.md).

## [2.0.3] — 2026-08-18

### Added

- **Configurable API request timeout.** The per-request HTTP timeout for Koolnova API calls (auth
  and data endpoints alike) was hardcoded at 60 s. It is now a *Configure* option on the
  integration, defaulting to **45 s** — the value recommended by Koolnova support — with a
  configurable range of 5–300 s. The change applies without a full entry reload: the new timeout is
  pushed to the live HTTP session. See [docs/API.md](docs/API.md).

## [2.0.2] — 2026-08-17

### Added

- **`compressor_mode` attribute** on the project entity: the raw cool/heat selection, independent
  of on/off. `hvac_mode`/`state` fold on/off into the report (`off` whenever most zones are off,
  regardless of the last selected mode), which made it impossible for a dashboard to tell "off in
  cool mode" from "off in heat mode" — e.g. to conditionally show/hide a card by mode without it
  also disappearing whenever the project is off. `compressor_mode` always reflects the last
  cool/heat selection.
- **[docs/DASHBOARDS.md](docs/DASHBOARDS.md)**: example Lovelace dashboards — one with plain Home
  Assistant cards, one with [Mushroom](https://github.com/piitaya/lovelace-mushroom) — plus patterns
  for shared per-floor fan hardware and mode-based conditional visibility. Linked from the README.

## [2.0.1] — 2026-08-17

### Added

- **Global on/off for the project entity.** `KoolnovaProjectEntity` (`climate.koolnova_<project>`,
  e.g. "Control Global") now supports `TURN_ON`/`TURN_OFF`: turning on pushes `auto` status to every
  zone, turning off pushes `off` status to every zone — the same per-zone mechanism already used by
  `async_set_preset_mode`. The project's own `mode`/`is_stop` fields are echoed back by the API but
  were confirmed not to drive the hardware, so they are no longer written by these actions.

### Fixed

- The project entity's `hvac_mode` no longer clamps to `off` whenever the real mode falls outside
  the configured (selectable) `project_hvac_modes`. It now reports `off` based on the aggregated
  zone status (same aggregate as `preset_mode`) and the compressor mode (`cool`/`heat`) otherwise,
  so the on/off toggle in the UI reflects what actually happened instead of always showing off.

## [2.0.0] — 2026-08-16

### Added

- **Hub control on legacy accounts.** A `KoolnovaHubEntity` climate entity is created per physical
  hub with ON/OFF (AUTO/OFF) and the behavior mode (manual / auto / planning). Only present when the
  account actually has a hub (the `/modules/` endpoint answers nothing on newer zone-based systems).
  The reverse-engineered hub endpoints (`/modules/`, `/hub/{id}/state`, `/hub/{id}/mode/…`,
  `/hub/{id}/Manual/…`) are documented in [docs/API.md](docs/API.md).
- **Connectivity binary sensor per project** (`binary_sensor.koolnova_connectivity_status`), a
  proper on/off entity ready for automations alongside the existing connectivity sensor.
- **Per-zone on/off**: a `switch` entity per room (`switch.koolnova_<room>_power`) turns the zone
  on/off directly from the dashboard (OFF = status `02`, ON = AUTO). Zone `climate` entities also
  support `TURN_ON`/`TURN_OFF`, and their HVAC modes are relabelled in the UI as **On/Off** instead
  of Auto/Off (the codes sent to the API are unchanged).
- **Italian translation** (`translations/it.json`).
- **`/devices/` fallback**: when the main `topics` endpoints fail, the coordinator retries through
  `/devices/` so the integration degrades instead of going unavailable.

### Changed

- **Resilient API client.** `rest_request` now retries with exponential backoff on network errors,
  timeouts, rate limiting (429, honouring `Retry-After`) and server errors (5xx); a 401 refreshes
  the session token once and retries; every request gets a 60 s timeout instead of hanging forever.
  The anti-ban protections from earlier releases (minimum 30 s poll interval, cooldown after a
  failed login) are unchanged.
- **Internal:** the `koolnova_update_completed` event now also carries `hubs_count`.

## [1.4.0] — 2026-08-01

### Changed — breaking

- **The connectivity entity's attributes were renamed to snake_case identifiers.** They used to be
  display strings with Spanish text and accents baked in, which forced that language on every
  dashboard and template that read them.

  | Before | Now |
  |---|---|
  | `Señal WiFi` | `wifi_signal` |
  | `Online` | `online` |
  | `Última actualización` | `last_update` |
  | `Última actualización <room>` (one per room) | `rooms_last_update`, a mapping keyed by room name |

  The display text now lives in the translation files, so Home Assistant shows the attributes
  localised in English and Spanish instead of hard-coding either.

  **If you read these attributes**, update your templates:

  ```jinja
  {{ state_attr('<entity>', 'wifi_signal') }}
  {{ state_attr('<entity>', 'last_update') }}
  {{ state_attr('<entity>', 'rooms_last_update')['Kitchen'] }}
  ```

  The per-room attributes were merged into one mapping because dynamically named attributes cannot
  be declared in the translation files, and so could never be localised.

### Added

- Attribute translations for the connectivity entity (`state_attributes` in `strings.json` and
  `translations/{en,es}.json`), declared under both the `climate` and `sensor` domains.
- Tests covering the translation files and the attribute keys, so display strings cannot creep back
  into the keys.

## [1.3.2] — 2026-07-06

### Added
- Brand icon and logo served by the integration itself from
  `custom_components/koolnova/brand/`. Since HA 2026.3 these local images take priority over the
  brands CDN, so the integration shows its logo without depending on `home-assistant/brands` —
  which **no longer accepts custom integrations** (its bot closes the PR automatically, following
  the February 2026 `brands-proxy-api` change).

## [1.3.1] — 2026-07-05

### Fixed
- **Login regression introduced in 1.3.0.** 1.3.0 sent the user identifier in the `username` field
  of the `/auth/v2/login/` payload; the API answers `400 "Unable to log in with provided
  credentials"` for `username` and `200` for `email`. Reverted to `email`.

  The original `404` in issue #4 was never caused by the field name but by the missing
  browser-like headers — which 1.3.0 did add correctly and are kept here.

## [1.3.0] — 2026-07-04

### Fixed
- **Broken authentication (issue #4).** Since May 2026 the API answers `404` on `/auth/v2/login/`
  to requests that do not look like they come from a browser. The client now sends a modern Chrome
  `User-Agent` plus the `sec-ch-ua*` / `sec-fetch-*` headers.
- `hacs.json` contained keys that are not allowed, which made the `hacsjson` check fail; the
  validation workflow passes again (`brands` is skipped since this is a custom repository).

### Security
- Ban protection: Koolnova bans your IP automatically if polled more often than once every 30 s
  (confirmed by their support). The minimum and default interval are now 30 s, and the coordinator
  clamps configurations created before that limit existed.
- Ban protection: 5-minute cooldown after a failed login before retrying; repeated failed logins
  also trigger an IP ban.
- Debug logs no longer include the login payload (it contained the password) or the token.

### Removed
- Dead code inherited from the original project (pool and hub methods, ~110 lines) and the implicit
  `dateutil` dependency.

### Unchanged
- Default HVAC modes stay as they were.

## [1.2.6] — 2026-07-04

### Security
- Removed the `tests/` directory and purged it from git history: it contained API exploration
  scripts with plaintext credentials. Commit history was rewritten.

### Added
- HACS/hassfest validation workflow (`.github/workflows/validate.yml`).
- `CLAUDE.md` with the repository working rules.

### Fixed
- Broken link to the troubleshooting documentation in the README.

## [1.2.0]

### Fixed
- **404 errors on every API call.** The local module was named `koolnovaapi` and collided with the
  `koolnova-api` PyPI package. It was renamed to `koolnova_api` (underscore), vendored inside the
  repository, given an `__init__.py`, and is now always imported relatively. The integration no
  longer has external dependencies.

## [1.1.0]

### Added
- Global project control alongside per-zone control.

### Fixed
- Errors when updating sensors.
- Optimised HVAC mappings and coordinator polling.

## [1.0.0]

Initial release: projects and zones as `climate` entities, with temperature and mode control.

[2.0.0]: https://github.com/luisgsluis/homeassistant-koolnova/releases/tag/v2.0.0
[1.4.0]: https://github.com/luisgsluis/homeassistant-koolnova/releases/tag/v1.4.0
[1.3.2]: https://github.com/luisgsluis/homeassistant-koolnova/releases/tag/v1.3.2
[1.3.1]: https://github.com/luisgsluis/homeassistant-koolnova/releases/tag/v1.3.1
[1.3.0]: https://github.com/luisgsluis/homeassistant-koolnova/releases/tag/v1.3.0
[1.2.6]: https://github.com/luisgsluis/homeassistant-koolnova/releases/tag/v1.2.6
[1.2.0]: https://github.com/luisgsluis/homeassistant-koolnova/commits/main
[1.1.0]: https://github.com/luisgsluis/homeassistant-koolnova/commits/main
[1.0.0]: https://github.com/luisgsluis/homeassistant-koolnova/commits/main
