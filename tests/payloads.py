"""Payloads shaped exactly like the production API responses.

Field names, casing and quirks are copied from responses captured against
the live API:

* ``displayName`` is always empty, so ``usageType`` is the only naming signal;
* ``RoomGroup`` carries no ``roomIds`` — rooms point at their group instead;
* ``radiatorStatus`` comes back UPPERCASE;
* devices carry no ``battery``, ``manufacturer`` or connectivity fields;
* the living room's device reports 21.0 while the room's target is 20.5 —
  the desired-vs-reported split that must never leak into the climate entity.
"""

from __future__ import annotations

from typing import Any

GROUP_ID = "10000000-0000-4000-8000-000000000000"

LIVING_ROOM_ID = "20000000-0000-4000-8000-000000000001"
BEDROOM_ID = "20000000-0000-4000-8000-000000000002"
BATHROOM_ID = "20000000-0000-4000-8000-000000000003"
CORRIDOR_ID = "20000000-0000-4000-8000-000000000004"

LIVING_ROOM_SERIAL = "VA0000000001"
BEDROOM_SERIAL_A = "VA0000000002"
BEDROOM_SERIAL_B = "VA0000000003"
BATHROOM_SERIAL = "VA0000000004"

_SCHEDULE: dict[str, Any] = {
    day: {
        "transitions": [
            {"minutesAfterMidnight": 0, "setPointCelsius": 18.0},
            {"minutesAfterMidnight": 420, "setPointCelsius": 21.0},
            {"minutesAfterMidnight": 1320, "setPointCelsius": 18.0},
        ]
    }
    for day in (
        "MONDAY",
        "TUESDAY",
        "WEDNESDAY",
        "THURSDAY",
        "FRIDAY",
        "SATURDAY",
        "SUNDAY",
    )
}


def _room(
    room_id: str,
    usage_type: str,
    *,
    average_temperature: float,
    average_humidity: float,
    target: float,
    radiator_status: str = "OFF",
    schedule_active: bool = True,
    turned_off: bool = False,
    window_open: bool = False,
    window_detection: bool = True,
) -> dict[str, Any]:
    return {
        "id": room_id,
        "floorLevel": "",
        "displayName": "",
        "usageType": usage_type,
        "roomGroupId": GROUP_ID,
        "averageTemperature": average_temperature,
        "averageHumidity": average_humidity,
        "maximumTargetTemperature": target,
        "minimumTemperature": 6.0,
        "maximumTemperature": 28.0,
        "radiatorStatus": radiator_status,
        "isScheduleActive": schedule_active,
        "isTurnedOff": turned_off,
        "isWindowOpen": window_open,
        "isWindowOpenDetectionEnabled": window_detection,
        "manualModeSwitchBack": {
            "switchBackMode": "MANUAL_MODE_SWITCH_BACK_MODE_INFINITE",
            "durationInSeconds": 3600,
        },
        "schedule": _SCHEDULE,
    }


def _device(
    serial: str,
    eui: str,
    room_id: str,
    *,
    temperature: float,
    target: float,
    humidity: float,
    child_lock: bool = False,
) -> dict[str, Any]:
    thing_id = f"io.beyonnex.smartheating.srt:eui{eui}"
    return {
        "serial": serial,
        "thingId": thing_id,
        # The live API echoes thingId here rather than sending a real name.
        "displayName": thing_id,
        "type": "SMART_RADIATOR_THERMOSTAT",
        "temperature": temperature,
        "targetTemperature": target,
        "humidity": humidity,
        "childLock": child_lock,
        "roomId": room_id,
    }


def room_groups() -> list[dict[str, Any]]:
    """One apartment, with no ``roomIds`` — exactly as production answers."""
    return [
        {
            "id": GROUP_ID,
            "displayName": "Home in Berlin",
            "tenancyType": "MAIN_TENANT",
            "userType": "MAIN_USER",
            "profile": {"name": "PROFILE_APP_SCHEDULE", "isInSync": False},
        }
    ]


def rooms() -> list[dict[str, Any]]:
    """Four rooms: one plain, one with two thermostats, one off, one empty."""
    return [
        _room(
            LIVING_ROOM_ID,
            "LIVING_ROOM",
            average_temperature=25.42,
            average_humidity=46.0,
            target=20.5,
            radiator_status="warm",
            # A manual setpoint has already paused this room's schedule.
            schedule_active=False,
        ),
        _room(
            BEDROOM_ID,
            "BEDROOM",
            average_temperature=21.13,
            average_humidity=48.0,
            target=21.0,
        ),
        _room(
            BATHROOM_ID,
            "BATHROOM",
            average_temperature=23.0,
            average_humidity=55.0,
            target=22.0,
            schedule_active=False,
            turned_off=True,
            window_open=True,
        ),
        # A real room on the validated account: state, target and schedule, but
        # no physical thermostat, so its averages read a flat zero.
        _room(
            CORRIDOR_ID,
            "CORRIDOR",
            average_temperature=0.0,
            average_humidity=0.0,
            target=20.0,
        ),
    ]


def devices() -> list[dict[str, Any]]:
    """Four thermostats — two of them in the same room."""
    return [
        _device(
            LIVING_ROOM_SERIAL,
            "0011223344556601",
            LIVING_ROOM_ID,
            temperature=25.42,
            # Lags the room's 20.5 target, and may never catch up.
            target=21.0,
            humidity=46.0,
        ),
        _device(
            BEDROOM_SERIAL_A,
            "0011223344556602",
            BEDROOM_ID,
            temperature=21.25,
            target=21.0,
            humidity=50.0,
        ),
        _device(
            BEDROOM_SERIAL_B,
            "0011223344556603",
            BEDROOM_ID,
            temperature=21.01,
            target=21.0,
            humidity=48.0,
        ),
        _device(
            BATHROOM_SERIAL,
            "0011223344556604",
            BATHROOM_ID,
            temperature=23.0,
            target=22.0,
            humidity=55.0,
            child_lock=True,
        ),
    ]
