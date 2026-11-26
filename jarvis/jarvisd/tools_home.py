"""Smart-home tools (Sonos, Hue)."""
from __future__ import annotations

from typing import Any

from . import home
from .toolkit import ctx, tool


@tool("sonos_discover", "Find Sonos speakers on the network and remember their room names.")
def sonos_discover() -> Any:
    found = home.sonos_discover(ctx().cfg)
    return found or "no Sonos speakers found (is the server on the same network as them?)"


@tool("sonos_control",
      "Control a Sonos room: play, pause, next, previous, volume_set (value 0-100), volume_up/volume_down "
      "(value = step, default 10), mute, unmute, status (what's playing + volume).",
      {"action": {"type": "string", "enum": ["play", "pause", "next", "previous", "volume_set", "volume_up", "volume_down",
                                             "mute", "unmute", "status"]},
       "room": {"type": "string", "description": "Room name; omit for the first/default speaker."},
       "value": {"type": "integer"}}, ["action"])
def sonos_control(action: str, room: str | None = None, value: int | None = None) -> str:
    return home.sonos_control(ctx().cfg, room, action, value)


@tool("hue_discover", "Find Philips Hue bridges on the network (pairing then needs the bridge's physical button).")
def hue_discover() -> Any:
    return home.hue_discover() or "no Hue bridge found"


@tool("lights_list", "List the lights, rooms and scenes.")
def lights_list() -> Any:
    h = home.Hue(ctx().cfg)
    return {"lights": [{"name": l.get("metadata", {}).get("name"), "on": l.get("on", {}).get("on"),
                        "brightness": round(l.get("dimming", {}).get("brightness", 0))} for l in h.lights()],
            "rooms": [r.get("metadata", {}).get("name") for r in h.rooms()], "scenes": h.scenes()}


@tool("lights_set",
      "Change lights. name = a room ('Living room'), a light, or omit for ALL lights. on/off, brightness 1-100, "
      "warmth_kelvin (2200 warm .. 6500 cool), colour by name (red, orange, yellow, green, cyan, blue, purple, pink, magenta).",
      {"name": {"type": "string"}, "on": {"type": "boolean"}, "brightness": {"type": "integer"},
       "warmth_kelvin": {"type": "integer"}, "color": {"type": "string"}})
def lights_set(name: str | None = None, on: bool | None = None, brightness: int | None = None,
               warmth_kelvin: int | None = None, color: str | None = None) -> str:
    return home.Hue(ctx().cfg).set(name, on, brightness, warmth_kelvin, color)


@tool("scene_activate", "Activate a Hue scene by name (optionally in a given room).",
      {"scene": {"type": "string"}, "room": {"type": "string"}}, ["scene"])
def scene_activate(scene: str, room: str | None = None) -> str:
    return home.Hue(ctx().cfg).activate_scene(scene, room)
