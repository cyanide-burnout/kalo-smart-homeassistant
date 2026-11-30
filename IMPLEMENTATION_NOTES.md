# Implementation notes

Engineering record for `kalo-smart-homeassistant` 0.4.0. Written for whoever
does the live Home Assistant testing next, and for whoever eventually proposes
this upstream.

## Implemented entities

Per home (room group, 1 on the validated account):

| Platform | Entity | Backend field | Notes |
| --- | --- | --- | --- |
| `switch` | `<home>_away` | `profile.name`, `profile.isInSync` | off writes the schedule profile; writes that change nothing are skipped |

Per room (4 on the validated account):

| Platform | Entity | Backend field | Notes |
| --- | --- | --- | --- |
| `climate` | `climate.<room>` | `averageTemperature`, `maximumTargetTemperature`, `isTurnedOff`, `radiatorStatus` | 0.5 °C step, HEAT/OFF only |
| `sensor` | `<room>_temperature` | `averageTemperature` | duplicates the climate attribute on purpose — see below |
| `sensor` | `<room>_humidity` | `averageHumidity` | |
| `switch` | `<room>_schedule` | `isScheduleActive` | |
| `binary_sensor` | `<room>_window` | `isWindowOpen` | device class `window` |
| `switch` | `<room>_open_window_detection` | `isWindowOpenDetectionEnabled` | `EntityCategory.CONFIG` |

Per thermostat (3 on the validated account):

| Platform | Entity | Backend field | Notes |
| --- | --- | --- | --- |
| `switch` | `<serial>_child_lock` | `childLock` | `EntityCategory.CONFIG` |
| `sensor` | `<serial>_device_temperature` | `temperature` | diagnostic, disabled by default |
| `sensor` | `<serial>_device_reported_target` | `targetTemperature` | diagnostic, disabled by default |
| `sensor` | `<serial>_device_humidity` | `humidity` | diagnostic, disabled by default |

Registry shape: one device per home, one device per room, one device per
thermostat with the room as its `via_device`. Unique ids are
`kalo_smart_<groupId>_<key>`, `kalo_smart_<roomId>_<key>` and
`kalo_smart_<serial>_<key>` — all backend-issued and stable. The home device was
added later and is not the rooms' `via_device`, so existing room and thermostat
devices kept their registry entries unchanged.

### Why the room measurements are duplicated

`averageTemperature` and `averageHumidity` are already `current_temperature`
and `current_humidity` on the climate entity, and are *also* sensors. That is
not an oversight:

* a history graph card plots one entity as one series — adding the climate
  entity draws current *and* target temperature together, under names like
  "Living Room Heating current temperature", which is not what anyone wants on
  a temperature chart;
* the recorder keeps attributes in state history but **never in long-term
  statistics**. Only an entity with a `state_class` gets hourly/daily
  aggregates, so without the sensors the room temperature would silently
  disappear from any view older than the recorder's purge window.

The sensors are the read path; the climate entity is the control path.

**Not implemented, deliberately:** battery sensor, availability/connectivity
sensor, valve position, weekly schedule editing, `PRESET`/`AUTO` HVAC modes,
custom services. The first three have no backing field in the API; the rest are
out of scope for v1.

## API methods used

All of them are on the vendored client; no entity builds a URL or a body.

| Client method | Request |
| --- | --- |
| `get_room_groups()` | `GET /resident-data/api/v1/room-groups` |
| `get_room_names(group)` | `GET /resident-data/api/v1/room-groups/{id}/room-names` |
| `get_rooms()` | `GET /homer/v2/rooms` |
| `get_devices()` | `GET /homer/v2/devices` |
| `set_temperature(room, °C)` | `PUT /homer/rooms/{id}/temperature`, bare JSON number |
| `turn_room_off(room)` | `PUT /homer/v2/rooms/{id}/operational-mode`, `{"mode":"OFF"}` |
| `set_schedule_active(room, bool)` | `POST /homer/schedulers/{id}/state`, bare JSON boolean |
| `set_open_window_detection(room, bool)` | `PUT /homer/rooms/{id}/openWindowDetection`, bare JSON boolean |
| `set_child_lock(device, bool)` | `PUT /homer/devices/{bare-16-hex-DevEUI}/childLock`, bare JSON boolean |
| `set_away(group, bool)` | `PUT /resident-data/api/v1/room-groups/{id}/profile`, `{"name":"PROFILE_APP_AWAY"}` or `{"name":"PROFILE_APP_SCHEDULE"}` |

`assemble_home_state()` does the room-group join without any extra request.
`get_home_state()` is not used, because the coordinator caches the metadata half
of it separately.

### The client is vendored, not a requirement

`custom_components/kalo_smart/api/` is `kalo-smart-client` 0.1.0 copied in
verbatim, and `manifest.json` declares no requirements. The client is not on
PyPI, so a `requirements` entry would simply fail to install. Its only
dependency, `httpx`, ships with Home Assistant.

This is the one place the integration knowingly departs from Home Assistant
convention. Publishing the client and swapping the vendored package for a
requirement is a two-line change (see the note at the top of `api/__init__.py`),
and would be a prerequisite for any upstream submission.

## Authentication behaviour

AWS Cognito `USER_SRP_AUTH` against pool `eu-central-1_OQPAAY4lb`, app client
`7r3k7jf5a5eg23cu275ha3vbi5` (public, no secret). The password is used to
compute an SRP proof and is never sent to KALO; it is stored in the config
entry so the integration can re-authenticate unattended.

**Access tokens live ~299 seconds**, not Cognito's 60-minute default. The client
reads `exp` from the JWT and caps its refresh margin at 20 % of the observed
lifetime, so a 299-second token refreshes about 60 seconds early instead of
burning 40 % of every token. A 401 additionally forces one refresh-and-replay.
`REFRESH_TOKEN_AUTH` is used for renewals; a full SRP login only happens at
setup or when the refresh token is rejected.

Cognito failures are split by error code, so that an unhealthy identity provider
does not look like a wrong password:

* `NotAuthorizedException`, `UserNotFoundException`, `UserNotConfirmedException`,
  `PasswordResetRequiredException` → `ConfigEntryAuthFailed` (reauth prompt);
* anything else (`InternalErrorException`, `TooManyRequestsException`, …) →
  `ConfigEntryNotReady` / `UpdateFailed` (retry).

MFA and forced password changes surface as `ChallengeRequired` and are reported
as an actionable error rather than a crash; the client cannot answer them.

## Polling / update strategy

KALO exposes no push channel to the tenant client, so freshness is a choice
about when to ask. That choice is the `update_mode` option:

| Stored value | Coordinator `update_interval` |
| --- | --- |
| `on_demand` | `None` — nothing is scheduled |
| `300` / `900` / `1800` / `3600` | that many seconds |

Default `1800`. Stored values are stable internal strings, never translated
labels; `resolve_update_interval()` in `const.py` is the single place that turns
an options mapping into an interval or `None`.

**No periodic interval below 5 minutes is offered.** Home Assistant runs 24×7,
so a one-minute background loop would mean roughly thirty times the daily
request volume of the default here, permanently, against an undocumented cloud
API. The floor is enforced by the option simply not existing — there is no
value to clamp.

Regardless of mode, a refresh happens:

* at setup and after a reload (`async_config_entry_first_refresh`);
* immediately after every successful write;
* once more ~60 s later, one shot, to catch LoRaWAN convergence;
* on `homeassistant.update_entity`, which `CoordinatorEntity.async_update`
  already routes to `async_request_refresh()`.

A cycle costs three requests (`room-groups`, `v2/rooms`, `v2/devices`) whatever
the account size. The room groups are read every cycle because they carry the
away profile; room names are cached and re-read every 6 h, or sooner if a room
references a group we have not seen.

`OptionsFlowWithReload` is what applies a mode change: completing the options
flow reloads the entry, the coordinator is rebuilt with the new interval, and
entities are re-added against the same unique ids. Note that a bare
`async_update_entry()` does *not* reload — only the flow does.

### Migration from 0.1.0

0.1.0 stored `update_interval` as an int (60/120/300/600). Those first two
choices no longer exist. `resolve_update_interval()` reads the legacy key when
`update_mode` is absent and rounds **up** to the nearest surviving mode, so a
migrated entry never polls more often than the user last agreed to (60/120/300 →
300, 600 → 900). The legacy key is read, never written; the options flow
pre-selects the migrated mode and writing it once replaces the key.

## Rate-limit / backoff behaviour

* `429` — `Retry-After` is honoured verbatim (capped at 900 s).
* `502`/`503`/`504` — the client retries once itself; a cycle that still fails
  counts as a failure.
* Repeated failures — `60 × 2^(n−1)` seconds, capped at 900 s.

The computed backoff is applied only when it exceeds the configured interval;
below that, the ordinary schedule already waits long enough. In on-demand mode
it is skipped entirely — with nothing scheduled there is no next attempt to
postpone, and the next request will be one the user asked for. Backoff is passed
to Home Assistant via `UpdateFailed(retry_after=…)`, which delays exactly the
next attempt. **The configured `update_interval` is never rewritten**, so one
bad afternoon cannot permanently slow down a working installation.

Failure counting resets on the first success.

## Coordinator behaviour

Dynamic state (`room-groups`, `v2/rooms`, `v2/devices`) is read every cycle.
The `room-names` map is cached and re-read every 6 h.

Naming priority: `displayName` → the `room-names` map → a translated
`usageType` → `Room <id>`.

**Corrected by the live run.** An earlier read-only pass, against an account
whose rooms had never been named, saw `displayName: ""` and `room-names: {}`
everywhere and concluded that room names were simply unavailable. They are not:
on an account where the rooms *have* been named, `displayName` is populated,
arrives inline with `v2/rooms` on every cycle, and tracks renames made in the
KALO app within one refresh. That is also why caching the `room-names` map for
six hours is safe — names do change, but they reach us through `v2/rooms`, not
through the cached map. Rooms the user never named still fall through to the
`usageType` label.

The labels live in `translations/{en,de}.json` under the `common` category and
are loaded once per setup with `async_get_translations`. `common` is used
because hassfest validates `strings.json` against a fixed set of top-level keys
and rejects anything else; it takes a flat slug -> string map, which is all
these labels need. A usage type with no label — the live API returns
`CORRIDOR`, which is outside the set this integration carries labels for —
falls back to a title-cased form of the raw value rather than to a UUID.

## Desired vs reported state handling

`Room.maximumTargetTemperature` is the climate entity's target — always.
`Device.targetTemperature` is exposed only as a disabled diagnostic sensor.

This is the single most important mapping decision in the integration. Live
testing showed a room accept 20.5 °C while its thermostat still reported 21.0 °C
a minute later, with no field changing in between. Whether that is LoRaWAN lag
or device-side quantisation to whole degrees is still unresolved — but either
way, the room value is what the backend acts on, and letting a lagging device
reading overwrite the entity's target would make the UI fight the user.

`tests/test_climate.py::test_target_is_the_room_not_the_device` pins this.

## Manual setpoint / schedule interaction

A setpoint write pauses the room's schedule server-side
(`isScheduleActive: true → false`), and with
`manualModeSwitchBack.switchBackMode == MANUAL_MODE_SWITCH_BACK_MODE_INFINITE`
it never resumes on its own.

The integration mirrors that rather than fighting it:

* `async_set_temperature` optimistically sets `is_schedule_active = False`, so
  the schedule switch flips immediately instead of lying until the next poll;
* nothing ever re-enables the schedule automatically — that would silently
  discard the temperature the user just set;
* `switch.<room>_schedule` is the documented way back.

Because the API confirms no "operational mode ON", `climate.turn_on` re-writes
the room's existing target temperature, which is the only validated way out of
`OFF`. If the room has no target to restore it raises rather than guessing.

## Deliberate choices

Three:

1. **`hvac_action` for a room that is off** is `HVACAction.OFF`, not the
   `IDLE` that `radiatorStatus` alone would give. The status mapping is
   applied as is; the override only applies when `isTurnedOff` is true,
   where reporting `IDLE` alongside `HVACMode.OFF` would be internally
   inconsistent for dashboards.
2. **Device-less rooms report `None`, not `0`,** for temperature and humidity.
   The backend sends a flat `0` for a room with no sensors, which is an absence
   of a measurement rather than a freezing room.
3. **The client is vendored** rather than declared as a requirement (above).

## Climate temperature semantics

`climate.current_temperature` is `Room.averageTemperature` from the most recent
completed refresh, and nothing forces a refresh to make it look live. In
on-demand mode it can be arbitrarily stale; at 30 minutes it is up to half an
hour old. This is intended: polling harder would buy cloud traffic, not
control, since the valve responds over LoRaWAN in minutes regardless. The README
tells users who need a live room temperature to read it from a local sensor.

## Brand icon

`custom_components/kalo_smart/brand/` holds `icon.png` (256x256) and
`icon@2x.png` (512x512). **That is all a current Home Assistant needs** — no
pull request anywhere, no CDN.

Modern Home Assistant serves brand images from its own backend. The frontend
asks for a local, token-gated endpoint (`src/util/brands-url.ts`):

```ts
const base = `/api/brands/integration/${domain}/${darkOptimized ? "dark_" : ""}${type}.png`;
// + ?token=<from the `brands/access_token` websocket command>
```

and the `brands` integration resolves it, trying the custom integration first
(`homeassistant/components/brands/__init__.py`):

```python
brand_dir = Path(integration.file_path) / "brand"
```

before falling back to its disk cache and then the CDN. Eligibility is
auto-detected in `loader.py` — `has_branding` is simply
`"brand" in self._top_level_files` — so the directory existing is the entire
opt-in. Nothing goes in `manifest.json`.

A directory of PNGs inside the integration package is inert as far as loading
goes: it holds no Python module, so Home Assistant never looks at it.

### Version caveat

This landed after **2026.2**, which is the version pinned in this repository's
test environment — that build still hard-codes
`https://brands.home-assistant.io/_/{domain}/icon.png` in the frontend and has
no `brands` component at all. Verify against the version actually being run
before concluding anything about how icons resolve; the two are completely
different mechanisms.

### The brands repository, now optional

[home-assistant/brands](https://github.com/home-assistant/brands) is still
worth submitting to, but only for older installations, whose frontend goes
straight to the CDN and will otherwise show the generated "icon not available"
placeholder. (The CDN answers **HTTP 200** with that placeholder for unknown
domains rather than 404ing, so a 200 there proves nothing.)

```bash
cp custom_components/kalo_smart/brand/icon*.png \
   <brands-repo>/custom_integrations/kalo_smart/
```

The images already meet that repository's requirements: 1:1, trimmed to the
edges, transparent corners, losslessly optimised PNG.

HACS is satisfied either way: `validate/brands.py` accepts a repository that
ships `<content path>/brand/icon.png` *or* one whose domain appears in
`brands.home-assistant.io/domains.json`. This repository does the former.

### Provenance

KALO branding asset, used solely for service identification. The canonical
statement about its use is the **Logo** section of the [README](README.md);
keep that as the single source of truth rather than restating the terms here.

## Known limitations

* `hacs.json` requires Home Assistant **2025.12.0**. That is the release in
  which `UpdateFailed(retry_after=…)` landed, the newest API this integration
  uses; `OptionsFlowWithReload` arrived in 2025.8 and
  `AddConfigEntryEntitiesCallback` in 2025.4. Determined by checking the source
  at each release tag, not guessed. **The floor itself is untested**: the
  offline suite pins 2026.2, and the one live instance it has run on is newer
  than that (it serves brand images from the local `/api/brands/` endpoint,
  which 2026.2 does not have). Nobody has started it on 2025.12.
* Only `SMART_RADIATOR_THERMOSTAT` is handled. The API's device enum also lists
  meters, gateways and smoke detectors; none existed on the validated account,
  so none are mapped.
* No availability signal exists. Entities are unavailable only when the
  coordinator fails or the room/device vanishes from the payload — a thermostat
  with a dead battery is indistinguishable from a healthy one.
* `radiatorStatus` was only ever observed as `OFF` live. The heating mapping
  for `lew`/`warm`/`hot` is inferred rather than observed, and is unverified
  against real hardware.
* The `PUT .../temperature` response (`200`, body `1`) is treated as success and
  otherwise ignored; whether the integer counts affected devices is still open.
* `operational-mode` and `openWindowDetection` response shapes have never been
  observed live — only their request forms are validated. The mock returns
  `204`, which the client tolerates, but so would `200`.
* Multi-account (several config entries) is supported by construction but
  untested.

## Test suite

101 tests, all offline. They drive the *real* vendored client over an
`httpx.MockTransport`, so URL construction, bare-scalar bodies, the Cognito SRP
handshake, token refresh and the RFC-7807 error envelope are all exercised
rather than stubbed.

No Home Assistant *server* is involved — `homeassistant` is installed as a
library and the harness runs it in-process. A virtualenv is not portable
between operating systems, so create one per machine (Python 3.13+, which is
what Home Assistant 2026.x requires):

```bash
python3 -m venv .venv-linux
.venv-linux/bin/pip install -qU pip pytest-homeassistant-custom-component
```

```bash
.venv-linux/bin/python -m pytest        # the offline suite
.venv-linux/bin/python -m pytest -m live  # opt-in read-only live checks
```

On Debian/Ubuntu `python3 -m venv` needs the `python3-venv` package. The
`.gitignore` covers `.venv/` and `.venv-*/`, so several can coexist in one
working copy.

Coverage:

| Required | Where |
| --- | --- |
| Config flow: success / invalid / cannot connect / reauth | `test_config_flow.py` |
| Coordinator: default mode is 30 minutes | `test_default_mode_is_thirty_minutes` |
| Coordinator: 5/15/30/60-minute modes each poll at their interval | `test_periodic_modes_poll_at_their_interval` |
| Coordinator: on-demand generates no periodic traffic | `test_on_demand_mode_never_polls_in_the_background` (2 h of clock time, zero requests) |
| Coordinator: on-demand still fetches at startup | `test_on_demand_mode_still_fetches_at_startup` |
| Coordinator: on-demand refreshes on request | `test_on_demand_mode_refreshes_when_asked` |
| Coordinator: option change takes effect after reload | `test_changing_the_mode_takes_effect_after_reload` |
| Config: pre-0.2.0 entry migrates without polling faster | `test_pre_0_2_0_entry_keeps_polling_no_faster_than_before` |
| Coordinator: one shared update per account | `test_one_cycle_reads_the_whole_account_once` (asserts exactly 3 requests) |
| Coordinator: transient failure, 429 | `test_transient_failure…`, `test_rate_limit_honours_retry_after` |
| Coordinator: room without device, several devices per room | `test_room_without_a_device_is_supported`, `test_multiple_devices_in_one_room` |
| Climate: mappings, min/max, 0.5 step, set, OFF, radiator status | `test_climate.py` |
| Away: profile read every cycle, on/off writes, no-op writes skipped | `test_away_switch_*`, `test_away_set_in_the_app_shows_up_on_the_next_cycle` |
| Climate: manual setpoint pauses the schedule | `test_manual_setpoint_pauses_the_schedule` |
| Refresh: write refreshes immediately, in every mode | `test_write_refreshes_immediately_in_every_mode` |
| Refresh: no permanent fast polling after a write | `test_write_schedules_exactly_one_convergence_refresh`, `test_on_demand_mode_goes_quiet_again_after_a_write` (1 h of silence after the follow-up) |
| Desired vs reported (20.5 vs 21.0) | `test_target_is_the_room_not_the_device` |
| Switches: schedule, window detection, child lock | `test_switch.py` |

The child-lock mock reproduces the backend's HTTP 500 for the `eui`-prefixed
identifier, so a regression back to the prefixed form fails
the suite instead of failing silently in production.

## Live test results

**First live run: 2026-08-23**, against a real account on a real Home Assistant
instance. Read paths only — nothing below exercised a write.

### Confirmed working

| | |
| --- | --- |
| Config flow, Cognito SRP login | worked first attempt |
| Discovery | 4 rooms and 3 thermostats → 7 registry devices |
| Entities | 32 created (36 once the room temperature sensor was added) |
| Room naming | names came from the API and tracked a rename made in the KALO app |
| Device-less room | present and controllable, measurements *unknown* rather than 0 °C, no thermostat entities |
| Brand icon | served locally out of `custom_components/kalo_smart/brand/`, with no CDN and no pull request involved |

### Corrections this run forced

* Room `displayName` is populated and live-updating (see *Coordinator
  behaviour*); the earlier "room names are unavailable" conclusion was an
  artefact of testing an account with no names set.
* The room temperature existed only as a climate attribute, which cannot be
  plotted on its own and never reaches long-term statistics. Added
  `sensor.<room>_temperature`.

### Writes

`climate.set_temperature` **works end to end from Home Assistant** (confirmed
2026-08-23). That exercises the whole write path — the bare-number body, the
room-level endpoint, the optimistic update and the immediate refresh — so the
plumbing every other write shares is now proven, not just mocked.

Still open:

1. Does the setpoint write pause the room's schedule, as the protocol-level
   testing said it does? The switch flipping to `off` is the observable.
2. Does turning the schedule back on restore scheduled operation immediately,
   or only at the next transition?
3. Does `climate.turn_off` work, and does `turn_on` (a setpoint re-write)
   actually undo it? **This is now the least-validated write in the
   integration** — `operational-mode` has never been exercised live in either
   direction.
4. Child lock and open-window detection.
5. Does the token survive hours of polling without a reauth prompt?
6. Does long-running polling at the selected interval stay stable without rate
   limiting?
7. Away mode: the profile write has not been exercised live; the response code
   and how long `isInSync` takes to turn true are still to be observed.

No test in this repository writes to a live account. The read-only
`tests/test_live.py` needs both `-m live` and `KALO_EMAIL`/`KALO_PASSWORD`.
