# Troubleshooting

Common problems when using the integration. If you are going to touch the code, read
[DEVELOPMENT.md](DEVELOPMENT.md) and [API.md](API.md) first.

## First of all: do not retry in a loop

Koolnova **bans your IP automatically** if their API receives more than one request every
30 seconds, or if it detects repeated failed logins. When something fails, do not reload the
integration over and over and do not lower the update interval: wait a few minutes between
attempts. A ban shows up as connection errors that persist even though the credentials are correct.

From now on the integration also **spaces its own requests**: no two HTTP calls leave less than
12 s apart, login included, and the brake is shared by every entity and service, so a multi-zone
command is sent one zone at a time (`Request throttle: waiting …` in the debug log). This removes
the bursts, which were the shape of traffic most likely to look like abuse — but it does not make
heavy automation free, and 12 s stays below the 30 s ban threshold on purpose, to keep commands
tolerable.

Startup is fast even with a throttled API: the initial refresh only waits for projects and sensors.
Hub discovery (one `/modules/` request plus one state request per hub) runs in the background
after the integration is loaded, so hub entities can appear some seconds later. If hubs never
appear, check the debug log for `Could not discover hubs`.

## The integration cannot connect / 404 errors in the logs

A `404` from this API almost never means the route does not exist: it means the request did not
look like it came from a browser. The API requires a modern Chrome `User-Agent` and the
`sec-ch-ua*` / `sec-fetch-*` headers (see `koolnova_api/const.py`).

If it starts failing out of nowhere without any change on your side, Koolnova has most likely
tightened that filter again — it happened in May 2026 (issue #4). Please open an issue.

## "Authentication failed" during setup

- Check your username and password by signing in to the official Koolnova app.
- Login uses the `email` field; if you modified the client to send `username`, the API answers
  `400 "Unable to log in with provided credentials"` (see [API.md](API.md#authentication)).
- After a failed login the integration waits 5 minutes before retrying, on purpose. It is not
  stuck.

## "No projects found"

The account has no active project. Create one in the Koolnova app first.

## Entities show as "unavailable"

In order of likelihood:

1. The project is offline (`is_online: false`) — check it in the official app.
2. The coordinator cannot update: check the logs.
3. Authentication problem or expired token; restart Home Assistant.

If it persists, delete the integration from the UI, restart HA and add it again.

## Changes are not applied

- **Temperature out of range**: adjust `min_temp` / `max_temp` in the integration options.
- The state HA shows comes from the last cached read; with a 30 s interval it can lag behind a
  change made from the official app.

## "Set to heat but nothing blows hot air"

The cloud drives **two circuits** — air and underfloor — and the app offers their combinations as
separate entries: `1` cool air, `2` hot air, `3` heat floor, `5` cool floor + cool air, `6` heat floor
+ hot air (`4` is not identified yet). Home Assistant has only one `heat` and one `cool`, so the
circuit has to be chosen separately, and there are two ways to do it:

- **the presets on the project entity** (`cool_air`, `hot_air`, `heat_floor`, `cool_both`,
  `heat_both`) send that exact entry — use these to get what the app shows;
- **`heat` / `cool` from the mode selector** send the entry matching the **Project heat source**
  option (see [API.md](API.md#project-mode-mode)).

If the units do not blow hot air:

1. look at the `heat_source` attribute on the project entity: it reports which circuit the cloud says
   is active;
2. pick the preset that matches what the app shows, or set **Settings → Devices & services →
   Koolnova → Configure → Project heat source** to `air` if your installation has ducted units only
   (default is already `air`); choose `both` if air and floor work together;
3. if it still does not match, compare `project_mode_raw` with what the official app shows and report
   both values — the table comes from the app and is not verified against the cloud yet.

If the installation cannot be switched off, check the `is_stop` attribute: stopping is a flag in the
project payload, not a mode, so a stopped project still reports the last `mode` it had.

Zone entities are not affected: zone modes use a different encoding (`status`: `00` cool, `01` heat,
`02` off, `03` auto).

## HACS: "No content to download"

The release tag and the `"version"` field in `manifest.json` do not match. That is a packaging
mistake, not something you did: please report it.

## Collecting information for an issue

Enable debug logging in `configuration.yaml`:

```yaml
logger:
  logs:
    custom_components.koolnova: debug
```

Restart HA, reproduce the problem, and attach your Home Assistant version, the integration version
and the relevant logs to the
[issue](https://github.com/thcuba/homeassistant-koolnova/issues).

> Debug logs no longer include your password or token as of v1.3.0, but they **do** include your
> project and zone names. Review them before posting.

## Support
- **Issues** ? https://github.com/thcuba/homeassistant-koolnova/issues
- Include relevant logs.
- Specify HA & integration versions.