"""Smart-home control: Sonos (local UPnP) and Philips Hue (local CLIP v2 API). Standard library only.

Config lives in <data>/home.json:
  {"hue": {"bridge": "192.168.1.20", "key": "<application key>"},
   "sonos": {"Living Room": "192.168.1.30", "Kitchen": "192.168.1.31"}}
Set up with:  python -m jarvisd home discover | home pair-hue | or just ask Jarvis to run the discover tools.
"""
from __future__ import annotations

import html
import json
import re
import socket
import ssl
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from .config import Config


class HomeError(RuntimeError):
    pass


def _cfg_path(cfg: Config) -> Path:
    return cfg.home / "home.json"


def load_home(cfg: Config) -> dict[str, Any]:
    p = _cfg_path(cfg)
    return json.loads(p.read_text()) if p.is_file() else {}


def save_home(cfg: Config, data: dict[str, Any]) -> None:
    p = _cfg_path(cfg)
    p.write_text(json.dumps(data, indent=2))
    try:
        p.chmod(0o600)
    except OSError:
        pass


# ---------------------------------------------------------------------------------- Sonos
def ssdp_search(st: str, timeout: float = 3.0) -> list[str]:
    msg = ("M-SEARCH * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\nMAN: \"ssdp:discover\"\r\nMX: 2\r\n"
           f"ST: {st}\r\n\r\n").encode()
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    s.settimeout(0.5)
    s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
    ips: list[str] = []
    try:
        for _ in range(2):
            s.sendto(msg, ("239.255.255.250", 1900))
        end = time.time() + timeout
        while time.time() < end:
            try:
                _, (ip, _port) = s.recvfrom(2048)
            except socket.timeout:
                continue
            if ip not in ips:
                ips.append(ip)
    except OSError as exc:
        raise HomeError(f"network discovery failed: {exc}") from exc
    finally:
        s.close()
    return ips


def _http(url: str, data: bytes | None = None, headers: dict | None = None, method: str | None = None,
          verify: bool = True, timeout: float = 6.0) -> bytes:
    ctx = None
    if url.startswith("https://") and not verify:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE   # LAN device with a private-CA certificate (Hue bridge)
    req = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as r:
            return r.read()
    except urllib.error.HTTPError as exc:
        raise HomeError(f"{url} -> HTTP {exc.code}: {exc.read()[:200].decode('utf-8', 'replace')}") from exc
    except (urllib.error.URLError, OSError) as exc:
        raise HomeError(f"cannot reach {url}: {getattr(exc, 'reason', exc)}") from exc


def sonos_room_name(ip: str, port: int = 1400) -> str:
    xml = _http(f"http://{ip}:{port}/xml/device_description.xml", timeout=4).decode("utf-8", "replace")
    m = re.search(r"<roomName>([^<]+)</roomName>", xml)
    return html.unescape(m.group(1)) if m else ip


def sonos_discover(cfg: Config) -> dict[str, str]:
    found = {}
    for ip in ssdp_search("urn:schemas-upnp-org:device:ZonePlayer:1"):
        try:
            found[sonos_room_name(ip)] = ip
        except HomeError:
            continue
    if found:
        data = load_home(cfg)
        data["sonos"] = found
        save_home(cfg, data)
    return found


def _soap(ip: str, service: str, action: str, args: dict[str, str], port: int = 1400) -> str:
    path = {"AVTransport": "/MediaRenderer/AVTransport/Control", "RenderingControl": "/MediaRenderer/RenderingControl/Control"}[service]
    urn = f"urn:schemas-upnp-org:service:{service}:1"
    body = "".join(f"<{k}>{html.escape(str(v))}</{k}>" for k, v in args.items())
    env = ('<?xml version="1.0"?><s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
           's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/"><s:Body>'
           f'<u:{action} xmlns:u="{urn}">{body}</u:{action}></s:Body></s:Envelope>')
    return _http(f"http://{ip}:{port}{path}", env.encode(), {"Content-Type": 'text/xml; charset="utf-8"',
                 "SOAPACTION": f'"{urn}#{action}"'}, "POST").decode("utf-8", "replace")


def _tag(xml: str, name: str) -> str:
    m = re.search(rf"<{name}>(.*?)</{name}>", xml, re.S)
    return html.unescape(m.group(1)) if m else ""


def _room(cfg: Config, room: str | None) -> tuple[str, str, int]:
    speakers = load_home(cfg).get("sonos") or {}
    if not speakers:
        raise HomeError("no Sonos speakers known - run sonos_discover first")
    if not room:
        name = next(iter(speakers))
    else:
        low = {k.lower(): k for k in speakers}
        hits = [low[k] for k in low if room.lower() in k or k in room.lower()]
        if len(hits) != 1:
            raise HomeError(f"which room? I know: {', '.join(speakers)}")
        name = hits[0]
    ip = speakers[name]
    port = 1400
    if ":" in ip:
        ip, p = ip.rsplit(":", 1)
        port = int(p)
    return name, ip, port


def sonos_control(cfg: Config, room: str | None, action: str, value: int | None = None) -> str:
    name, ip, port = _room(cfg, room)
    av = lambda a, **k: _soap(ip, "AVTransport", a, {"InstanceID": 0, **k}, port)   # noqa: E731
    rc = lambda a, **k: _soap(ip, "RenderingControl", a, {"InstanceID": 0, "Channel": "Master", **k}, port)  # noqa: E731
    vol = lambda: int(_tag(rc("GetVolume"), "CurrentVolume") or 0)   # noqa: E731
    if action == "play":
        av("Play", Speed=1)
    elif action == "pause":
        av("Pause")
    elif action == "next":
        av("Next")
    elif action == "previous":
        av("Previous")
    elif action == "volume_set":
        if value is None:
            raise HomeError("volume_set needs a value 0-100")
        rc("SetVolume", DesiredVolume=max(0, min(100, int(value))))
    elif action in ("volume_up", "volume_down"):
        step = int(value) if value is not None else 10
        rc("SetVolume", DesiredVolume=max(0, min(100, vol() + (step if action == "volume_up" else -step))))
    elif action in ("mute", "unmute"):
        rc("SetMute", DesiredMute=1 if action == "mute" else 0)
    elif action in ("status", "now_playing"):
        state = _tag(av("GetTransportInfo"), "CurrentTransportState")
        meta = _tag(av("GetPositionInfo"), "TrackMetaData")
        title, artist = _tag(meta, "dc:title"), _tag(meta, "dc:creator")
        return f"{name}: {state.lower().replace('_', ' ')}, volume {vol()}" + (f", '{title}' by {artist}" if title else ", nothing loaded")
    else:
        raise HomeError("action must be play, pause, next, previous, volume_set, volume_up, volume_down, mute, unmute, status")
    return f"{name}: {action} ok" + (f" (volume now {vol()})" if action.startswith("volume") else "")


# ---------------------------------------------------------------------------------- Hue
COLORS = {"red": (0.675, 0.322), "orange": (0.58, 0.38), "yellow": (0.43, 0.50), "green": (0.17, 0.70),
          "cyan": (0.17, 0.34), "blue": (0.17, 0.05), "purple": (0.27, 0.11), "pink": (0.45, 0.22), "magenta": (0.38, 0.16)}


class Hue:
    def __init__(self, cfg: Config):
        h = load_home(cfg).get("hue") or {}
        if not h.get("bridge") or not h.get("key"):
            raise HomeError("Hue is not set up - press the bridge button and run: python -m jarvisd home pair-hue")
        self.base = (h["bridge"] if h["bridge"].startswith("http") else f"https://{h['bridge']}") + "/clip/v2"
        self.key = h["key"]

    def _call(self, method: str, path: str, body: dict | None = None) -> list[dict]:
        out = _http(self.base + path, json.dumps(body).encode() if body is not None else None,
                    {"hue-application-key": self.key, "Content-Type": "application/json"}, method, verify=False)
        data = json.loads(out or b"{}")
        if data.get("errors"):
            raise HomeError("Hue: " + "; ".join(e.get("description", "error") for e in data["errors"]))
        return data.get("data", [])

    def lights(self) -> list[dict]:
        return self._call("GET", "/resource/light")

    def rooms(self) -> list[dict]:
        return self._call("GET", "/resource/room") + self._call("GET", "/resource/zone")

    def _targets(self, name: str | None) -> list[tuple[str, str]]:
        """Resolve a light/room name to [(resource_type, id)]. No name = every light."""
        if not name or name.lower() in ("all", "everything", "all lights", "house", "home"):
            return [("light", l["id"]) for l in self.lights()]
        n = name.lower().strip()
        for r in self.rooms():
            if r.get("metadata", {}).get("name", "").lower() == n:
                g = next((s for s in r.get("services", []) if s["rtype"] == "grouped_light"), None)
                if g:
                    return [("grouped_light", g["rid"])]
        lights = [l for l in self.lights() if n in l.get("metadata", {}).get("name", "").lower()]
        if lights:
            return [("light", l["id"]) for l in lights]
        raise HomeError(f"no light or room called {name!r}. Known: " + ", ".join(
            sorted({r.get("metadata", {}).get("name", "?") for r in self.rooms()} | {l.get("metadata", {}).get("name", "?") for l in self.lights()})))

    def set(self, name: str | None, on: bool | None = None, brightness: int | None = None,
            warmth_kelvin: int | None = None, color: str | None = None) -> str:
        body: dict[str, Any] = {}
        if on is not None:
            body["on"] = {"on": bool(on)}
        if brightness is not None:
            body["dimming"] = {"brightness": float(max(1, min(100, brightness)))}
            body.setdefault("on", {"on": True})
        if warmth_kelvin is not None:
            body["color_temperature"] = {"mirek": int(max(153, min(500, 1_000_000 / max(1000, warmth_kelvin))))}
        if color:
            xy = COLORS.get(color.lower())
            if not xy:
                raise HomeError(f"colours I know: {', '.join(COLORS)}")
            body["color"] = {"xy": {"x": xy[0], "y": xy[1]}}
            body.setdefault("on", {"on": True})
        if not body:
            raise HomeError("nothing to change")
        tg = self._targets(name)
        for rtype, rid in tg:
            self._call("PUT", f"/resource/{rtype}/{rid}", body)
        return f"updated {name or 'all lights'}"

    def scenes(self) -> list[str]:
        return sorted({s.get("metadata", {}).get("name", "?") for s in self._call("GET", "/resource/scene")})

    def activate_scene(self, name: str, room: str | None = None) -> str:
        rooms = {r["id"]: r.get("metadata", {}).get("name", "").lower() for r in self.rooms()}
        hits = [s for s in self._call("GET", "/resource/scene") if s.get("metadata", {}).get("name", "").lower() == name.lower()]
        if room:
            hits = [s for s in hits if rooms.get(s.get("group", {}).get("rid"), "") == room.lower()] or hits
        if not hits:
            raise HomeError(f"no scene {name!r}. Scenes: {', '.join(self.scenes())}")
        self._call("PUT", f"/resource/scene/{hits[0]['id']}", {"recall": {"action": "active"}})
        return f"scene {name} on"


def hue_discover() -> list[str]:
    try:
        data = json.loads(_http("https://discovery.meethue.com", timeout=6))
        return [d["internalipaddress"] for d in data if d.get("internalipaddress")]
    except (HomeError, ValueError):
        return []


def hue_pair(cfg: Config, bridge: str) -> str:
    """Call right after pressing the physical button on the bridge."""
    base = bridge if bridge.startswith("http") else f"http://{bridge}"
    out = json.loads(_http(base + "/api", json.dumps({"devicetype": "jarvis#home", "generateclientkey": True}).encode(),
                           {"Content-Type": "application/json"}, "POST"))
    res = out[0] if isinstance(out, list) and out else {}
    if "error" in res:
        raise HomeError("Hue says: " + res["error"].get("description", "error") + " (press the bridge's round button first)")
    key = res.get("success", {}).get("username")
    if not key:
        raise HomeError(f"unexpected pairing reply: {out}")
    data = load_home(cfg)
    data["hue"] = {"bridge": bridge, "key": key}
    save_home(cfg, data)
    return key
