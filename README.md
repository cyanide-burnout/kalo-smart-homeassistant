# KALO Smart for Home Assistant

**Unofficial** Home Assistant integration for **KALO Smart** radiator
thermostats, using the undocumented KALO / beyonnex cloud API.

Not affiliated with, endorsed by, or supported by KALO, KALORIMETA, beyonnex
or MClimate. The API used by this integration is not publicly documented and
may change or disappear without notice.

---

## What it is

KALO Smart is the resident-facing app for LoRaWAN radiator thermostats
installed by a landlord or building operator. The resident-facing client
exposes no local API or push channel and retrieves state from a cloud service.

This integration uses that same cloud service with the user's own KALO account,
allowing Home Assistant to read and control the same rooms.

```text
Home Assistant
  → KALO / beyonnex "Homer" cloud API   (HTTPS, AWS Cognito)
    → building infrastructure           (LoRaWAN network server)
      → radiator thermostats
```

Everything is **room-centric**, because the backend is: setpoints are written
per room, not per thermostat. A room may contain several thermostats, or none
at all, and both cases are supported.

## Supported features

Per home:

| Entity | What it does |
| --- | --- |
| `switch.<home>_away` | Away mode, as in the KALO app: every thermostat of the home goes to frost protection |

Turning away mode **off returns every room of the home to its weekly
schedule**, which also ends any manual hold, exactly as the app's schedule
button does. Off on a home that is not away does nothing, and on while it is
already away does not restart the change. The switch's `in_sync` attribute is
`false` until the change has reached every thermostat, which takes minutes.

Per room:

| Entity | What it does |
| --- | --- |
| `climate.<room>` | Room temperature, target temperature in 0.5 °C steps, heat/off |
| `sensor.<room>_temperature` | Room temperature in °C |
| `sensor.<room>_humidity` | Room humidity in % |
| `switch.<room>_schedule` | Pause or resume the weekly KALO schedule |
| `binary_sensor.<room>_window` | KALO's open-window detection state |
| `switch.<room>_open_window_detection` | Enable or disable that detection |

Per physical thermostat:

| Entity | What it does |
| --- | --- |
| `switch.<serial>_child_lock` | Lock or unlock the thermostat's buttons |
| `sensor.<serial>_device_temperature` | Device-reported temperature *(diagnostic, disabled by default)* |
| `sensor.<serial>_device_reported_target` | Device-reported target *(diagnostic, disabled by default)* |
| `sensor.<serial>_device_humidity` | Device-reported humidity *(diagnostic, disabled by default)* |

The room temperature and humidity are also attributes of the climate entity.
They are exposed as separate sensors because attributes cannot be plotted on a
history graph on their own and never reach long-term statistics — only an
entity with a state class does. Use the sensors for graphs, dashboards,
automations and energy-style aggregation; use the climate entity to control the
room.

There is deliberately **no battery sensor and no "connected" state**: the API
never sends a battery level, a last-seen timestamp or any connectivity field,
so neither can be shown honestly.

Weekly schedule *editing* is out of scope for this release. The schedule can be
paused and resumed; changing its transitions still has to happen in the KALO
app.

## Installation

### HACS (custom repository)

1. In HACS, open the three-dot menu → **Custom repositories**.
2. Add `https://github.com/cyanide-burnout/kalo-smart-homeassistant` with category **Integration**.
3. Install **KALO Smart**, then restart Home Assistant.
4. **Settings → Devices & services → Add integration → KALO Smart**.

This integration is *not* in the default HACS store.

### Manual

Copy `custom_components/kalo_smart` into your Home Assistant `config/custom_components/`
directory and restart.

## Configuration

Configuration is through the UI only; there is no YAML setup. You are asked for
the **email address** and **password** of your KALO Smart account — the same
ones you use in the app.

The password is sent to Amazon Cognito as an SRP proof (it never travels as
plaintext to KALO) and is stored in the config entry so the integration can
re-authenticate on its own. If KALO ever rejects it, Home Assistant raises a
normal reauthentication prompt.

Accounts that need multi-factor authentication or a forced password change
cannot be set up here; complete those steps in the KALO app first.

## How state is kept fresh

KALO exposes **no push channel** to the tenant client — not to the phone app,
and not here. The only way to learn that a room's temperature changed is to
ask. So the integration either asks on a schedule, or only when it has a
reason to.

**Settings → Devices & services → KALO Smart → Configure** offers:

| Update mode | Background traffic |
| --- | --- |
| On demand only | none |
| Every 5 minutes | ~288 refreshes/day |
| Every 15 minutes | ~96 refreshes/day |
| **Every 30 minutes** (default) | ~48 refreshes/day |
| Every 60 minutes | ~24 refreshes/day |

Whatever you pick, state is **always** refreshed:

* at startup and after a reload;
* immediately after every successful change made from Home Assistant;
* once more about 60 seconds after such a change, to catch the thermostat
  following along over LoRaWAN — a single bounded follow-up, never a loop;
* whenever you call `homeassistant.update_entity` yourself.

So the update mode only governs how quickly Home Assistant notices changes made
**elsewhere**: in the KALO app, by the weekly schedule, or by someone turning
the dial on the radiator.

**On demand only** generates no background traffic at all. Pick it if you use
KALO purely for heating *control* — setting temperatures, pausing schedules —
and don't need Home Assistant to track the room's state between your own
commands.

The default is 30 minutes to avoid generating unnecessary continuous traffic
against an undocumented cloud API. Home Assistant runs 24×7, so a one-minute
interval would work out at ~1,440 account refreshes a day, permanently. The
integration deliberately does not offer any periodic interval below 5
minutes.

### The freshness tradeoff

`climate.current_temperature` shows the room temperature from the **last
completed refresh**. In on-demand mode that may be hours old; at 30 minutes it
is up to half an hour old. This is expected, and the integration will not poll
harder to hide it — a radiator valve on a LoRaWAN network responds in minutes
anyway, so a faster poll would buy traffic, not control.

If an automation needs a room temperature that is genuinely current, read it
from an independent local sensor (Zigbee, BLE, ESPHome) and leave KALO to do
what it is good at: moving the valve.

The same applies to humidity, window state and schedule state — all of them are
snapshots from the last refresh.

### Cost of a refresh

One refresh reads the whole account in three requests (homes, rooms, devices),
no matter how many rooms and thermostats you have. No entity polls on its own.
Room names are cached and re-read every few hours instead of every cycle; the
homes are read every cycle because they carry the away mode.

If the cloud returns `429 Too Many Requests`, the integration honours
`Retry-After`; repeated 5xx failures back off exponentially. Neither changes
your configured mode — the backoff only ever delays the next attempt.

## Manual setpoint behaviour — please read

Setting a temperature **pauses that room's weekly schedule**, and it stays
paused. This is the backend's own behaviour, not a choice made here: a manual
setpoint switches the room to an indefinite manual hold.

So:

* `climate.set_temperature` = manual hold until you say otherwise;
* `switch.<room>_schedule` is how you go back to the schedule.

The integration will never re-enable the schedule for you, because doing so
would silently discard the temperature you just set. If you automate setpoints
(a "night" scene, for instance), remember to turn the schedule switch back on
when you want the schedule to take over again.

## Latency, and why two temperatures can disagree

The room's target you set in Home Assistant is the cloud's value, and it
updates immediately. The physical thermostat receives it over LoRaWAN, which
takes longer — sometimes more than one poll cycle. During that window the
device-reported target (available as a disabled diagnostic sensor) still shows
the old value.

The climate entity always reports the **room** target, never the device's. On
the validated account a fractional room target of 20.5 °C sat next to a
device-reported 21.0 °C, and it is not yet established whether the thermostat
was merely slow or quantises to whole degrees. Either way, the room value is
the one the backend acts on, so it is the one shown.

`hvac_action` comes from the room's coarse radiator status (off / lew / warm /
hot). No valve percentage is shown, because the API does not report one.

## Rooms without thermostats

A KALO account can contain a room that has state, a target and a schedule but
no physical thermostat. Such rooms may not be visible or manageable in the
official app. This integration keeps them, because they are controllable, but
reports their temperature and humidity as *unknown* rather than as a fake 0 °C.
No thermostat entities are created for such a room.

## Troubleshooting

Enable debug logging:

```yaml
logger:
  default: warning
  logs:
    custom_components.kalo_smart: debug
```

Debug logs contain request paths, status codes, timings and room/device counts.
They never contain your password, your tokens or an `Authorization` header.

**Download diagnostics** (on the integration's page) for a sanitized report:
counts, usage types, the field names the backend actually sent, and the room
and device payloads with every identifier redacted. It is safe to attach to an
issue.

## Disclaimer

Unofficial integration built on an undocumented API and validated against a
production KALO Smart account. It may break at any time. Use it at your own
risk, and do not expect support from KALO for anything you do with it.

**This integration does not guarantee frost protection (*Frostschutz*) or
precise real-time climate management.** Several of its normal behaviours can
leave a room cold until someone intervenes: a manual setpoint pauses the weekly
schedule indefinitely, `climate.turn_off` keeps a room off until something
turns it back on, and in on-demand mode nothing is polled at all. The cloud
service it depends on can also be unreachable without notice. If you are under
any obligation to keep a dwelling heated, do not make this integration the only
thing preventing a cold flat — leave the KALO schedule in charge, or keep an
independent thermostat or sensor-driven fallback.

## Logo

The integration uses KALO's app icon solely to identify the service it connects
to, in the same way that Home Assistant's brands repository uses manufacturer
and product marks to identify integrations.

The icon remains the property of its respective rights holder and is **not**
licensed under this project's MIT License.

Its use does not imply any affiliation with, sponsorship by, or endorsement by
KALO or any other rights holder.

If requested by the rights holder, the icon will be removed or replaced.

## License

MIT — see [LICENSE](LICENSE).
