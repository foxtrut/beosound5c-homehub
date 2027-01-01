#!/usr/bin/env python3
"""
BeoSound 5c — Dashboard (DASHBOARD on the arc, OVERBLIK in Danish).

One page of at-a-glance information instead of something to browse: what is
playing, today's and tomorrow's electricity price hour by hour, the next
waste collections at the configured address, and how the
device itself is doing (uptime, CPU temperature, load, memory, disk, network
address). The clock and date on the page come from the browser, so this
service only serves what the browser cannot see itself.

The device data is gathered on request from /proc and the router's
/router/status. Electricity prices come from Strømligning's public API
(stromligning.dk, no key), all-in prices per kWh — spot price, the net
company's tariffs, taxes and VAT — for one net company. They are fetched when
the page asks and at most every 15 minutes; nothing is polled in the
background, so an idle dashboard costs nothing. Tomorrow's prices are
Strømligning's forecast until the real ones are published (around 13:00), the
same "prognose" stromligning.dk shows. Every field is optional: on a machine
without /proc (a Mac running the services for development), with the router
down or without a net company configured, the page leaves that part out.

Waste collections come from the API behind Kredsløb's tømmekalender (Aarhus;
no key), fetched the same way but at most every 6 hours. The API is not
documented, so it may change without notice; the page then says the calendar
is unavailable instead of silently showing nothing.

Config (config.json):
    "dashboard": { "electricity_supplier": "dinel_c", "electricity_area": "DK1",
                   "waste_address": "<address id>" }
The supplier is the net company's id on stromligning.dk (the "netselskab="
in its URLs); the area is DK1 (west of the Great Belt) or DK2 (east).

Port: 8795
"""

import asyncio
import logging
import os
import re
import shutil
import socket
import sys
import time
from datetime import datetime, timedelta

import aiohttp
from aiohttp import web

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from lib.config import cfg  # noqa: E402
from lib.endpoints import ROUTER_STATUS  # noqa: E402
from lib.source_base import SourceBase  # noqa: E402

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [DASHBOARD] %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger(__name__)

PROC = "/proc"
THERMAL_ZONE = "/sys/class/thermal/thermal_zone0/temp"

PRICES_URL = "https://stromligning.dk/api/prices"
PRICES_TTL = 15 * 60          # seconds a fetched price list is served from cache
PRICES_RETRY = 2 * 60         # after a failed fetch, wait this long before the next try

WASTE_URL = "https://portal-api.kredslob.dk/api/calendar/address/"
WASTE_TTL = 6 * 3600
WASTE_RETRY = 5 * 60
WASTE_SHOWN = 3               # upcoming collection days on the page
_UUID = r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}"


def _read(path):
    try:
        with open(path) as f:
            return f.read()
    except OSError:
        return None


def read_uptime(proc=PROC):
    """Seconds since boot, or None."""
    text = _read(os.path.join(proc, "uptime"))
    try:
        return int(float(text.split()[0]))
    except (AttributeError, IndexError, ValueError):
        return None


def read_load(proc=PROC):
    """1/5/15-minute load averages, or None."""
    text = _read(os.path.join(proc, "loadavg"))
    try:
        return [float(v) for v in text.split()[:3]]
    except (AttributeError, ValueError):
        return None


def read_memory(proc=PROC):
    """{"total_mb", "used_pct"} from /proc/meminfo, or None.

    "Used" is total minus MemAvailable — page cache the kernel would give back
    is not counted, which is what `free` calls available too."""
    text = _read(os.path.join(proc, "meminfo"))
    if not text:
        return None
    fields = {}
    for line in text.splitlines():
        name, _, rest = line.partition(":")
        try:
            fields[name] = int(rest.split()[0])
        except (IndexError, ValueError):
            continue
    total = fields.get("MemTotal")
    avail = fields.get("MemAvailable")
    if not total or avail is None:
        return None
    return {"total_mb": total // 1024, "used_pct": round(100 * (total - avail) / total)}


def read_cpu_temp(path=THERMAL_ZONE):
    """SoC temperature in °C (one decimal), or None."""
    text = _read(path)
    try:
        return round(int(text.strip()) / 1000, 1)
    except (AttributeError, ValueError):
        return None


def read_disk(path="/"):
    """{"total_gb", "free_gb", "used_pct"} for the root filesystem, or None."""
    try:
        usage = shutil.disk_usage(path)
    except OSError:
        return None
    gb = 1024 ** 3
    return {
        "total_gb": round(usage.total / gb, 1),
        "free_gb": round(usage.free / gb, 1),
        "used_pct": round(100 * usage.used / usage.total) if usage.total else 0,
    }


def local_ip():
    """The address other machines on the LAN reach this device on, or None.

    Connecting a UDP socket sends nothing; it only makes the kernel pick the
    outgoing interface, whose address is the one we want."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))  # TEST-NET-1, never routed anywhere
            return s.getsockname()[0]
    except OSError:
        return None


def summarise_playing(status):
    """The bits of /router/status the dashboard shows, or None when idle."""
    if not isinstance(status, dict):
        return None
    media = status.get("media") or {}
    state = media.get("state") or "idle"
    if state not in ("playing", "paused") or not media.get("title"):
        return None
    return {
        "state": state,
        "title": media.get("title", ""),
        "artist": media.get("artist", ""),
        "album": media.get("album", ""),
        "source": status.get("active_source_name") or "",
    }


def hourly_prices(prices, day):
    """Hour-by-hour all-in prices (kr/kWh) for one local date ("YYYY-MM-DD").

    Strømligning answers in 15-minute steps for published prices and hourly
    steps for its forecast; an hour's price is the mean of its steps, which is
    what stromligning.dk's hourly table shows. Returns a list of
    {"hour", "price", "forecast"}, sorted by hour; empty when the day is not
    in the list."""
    steps = {}
    forecast = {}
    for p in prices or []:
        local = str(p.get("localDate", ""))
        try:
            total = float(p["price"]["total"])
            hour = int(local[11:13])
        except (KeyError, TypeError, ValueError):
            continue
        if local[:10] != day:
            continue
        steps.setdefault(hour, []).append(total)
        forecast[hour] = forecast.get(hour, False) or bool(p.get("forecast"))
    return [
        {"hour": h, "price": round(sum(v) / len(v), 4), "forecast": forecast[h]}
        for h, v in sorted(steps.items())
    ]


def electricity_days(prices, now=None):
    """Today and tomorrow, by the device's local clock, as
    [{"date", "hours": [...]}, ...] — days without prices are left out."""
    today = datetime.fromtimestamp(now if now is not None else time.time()).date()
    days = []
    for day in (today.isoformat(), (today + timedelta(days=1)).isoformat()):
        hours = hourly_prices(prices, day)
        if hours:
            days.append({"date": day, "hours": hours})
    return days


def waste_address_id(configured):
    """The address id in dashboard.waste_address: the bare id, or a
    kredslob.dk link holding it as addressId=. "" when there is none."""
    text = str(configured or "")
    match = (re.search(rf"addressId=({_UUID})", text, re.IGNORECASE)
             or re.search(rf"({_UUID})", text))
    return match.group(1).lower() if match else ""


def upcoming_waste(stands, now=None, count=WASTE_SHOWN):
    """The next collection days from today on, by the device's local clock, as
    [{"date", "fractions": [...]}, ...]. An address can have several stands
    (places with bins); what is collected on the same day is merged."""
    today = datetime.fromtimestamp(now if now is not None else time.time()).date().isoformat()
    days = {}
    for stand in stands or []:
        for load in stand.get("plannedLoads") or []:
            date = str(load.get("date") or "")[:10]
            if len(date) < 10 or date < today:
                continue
            fractions = days.setdefault(date, [])
            fractions.extend(f for f in load.get("fractions") or [] if f not in fractions)
    return [{"date": d, "fractions": days[d]} for d in sorted(days)[:count]]


class DashboardService(SourceBase):
    id = "dashboard"
    name = "Dashboard"
    port = 8795
    player = "local"
    action_map = {}

    def __init__(self):
        super().__init__()
        self._prices = None        # last good price list from Strømligning
        self._prices_at = 0.0      # monotonic time of that fetch
        self._prices_tried = float("-inf")  # monotonic time of the last attempt
        self._supplier_name = ""
        self._prices_lock = asyncio.Lock()
        self._waste = None         # last good answer from Kredsløb
        self._waste_at = 0.0
        self._waste_tried = float("-inf")
        self._waste_lock = asyncio.Lock()

    def _electricity_config(self):
        supplier = str(cfg("dashboard", "electricity_supplier", default="") or "").strip()
        area = str(cfg("dashboard", "electricity_area", default="DK1") or "DK1").strip().upper()
        return supplier, area

    def _waste_config(self):
        """(whether an address is configured at all, its id or "")."""
        configured = str(cfg("dashboard", "waste_address", default="") or "").strip()
        return bool(configured), waste_address_id(configured)

    async def on_start(self):
        supplier, area = self._electricity_config()
        log.info("Dashboard on port %d; electricity prices: %s", self.port,
                 f"{supplier} ({area})" if supplier else "off (no dashboard.electricity_supplier)")
        configured, address_id = self._waste_config()
        log.info("Waste collections: %s", "on" if address_id else
                 "off (no address id in dashboard.waste_address)" if configured else "off")
        await self.register("available")

    async def on_stop(self):
        await self.register("gone")

    def add_routes(self, app):
        app.router.add_get("/api/dashboard", self._handle_dashboard)

    async def _router_status(self):
        try:
            async with self._http_session.get(
                ROUTER_STATUS, timeout=aiohttp.ClientTimeout(total=1.5),
            ) as resp:
                if resp.status == 200:
                    return await resp.json()
        except Exception as e:
            log.debug("Router status unavailable: %s", e)
        return None

    async def _fetch_prices(self, supplier, area):
        params = {"priceArea": area, "supplierId": supplier, "forecast": "true"}
        async with self._http_session.get(
            PRICES_URL, params=params, timeout=aiohttp.ClientTimeout(total=10),
        ) as resp:
            resp.raise_for_status()
            data = await resp.json()
        prices = data.get("prices")
        if not isinstance(prices, list):
            raise ValueError("no price list in the answer")
        name = (data.get("supplier") or {}).get("name") or supplier
        return prices, name

    async def _electricity(self):
        """Today's and tomorrow's prices, from cache when it is fresh enough.
        A failed fetch keeps serving the last good list."""
        supplier, area = self._electricity_config()
        if not supplier:
            return None
        async with self._prices_lock:
            now = time.monotonic()
            stale = self._prices is None or now - self._prices_at > PRICES_TTL
            if stale and now - self._prices_tried > PRICES_RETRY:
                self._prices_tried = now
                try:
                    self._prices, self._supplier_name = await self._fetch_prices(supplier, area)
                    self._prices_at = now
                except Exception as e:
                    log.warning("Electricity prices unavailable: %s", e)
        if self._prices is None:
            return None
        return {"area": area, "supplier": self._supplier_name or supplier,
                "days": electricity_days(self._prices)}

    async def _fetch_waste(self, address_id):
        async with self._http_session.get(
            WASTE_URL + address_id, timeout=aiohttp.ClientTimeout(total=10),
        ) as resp:
            resp.raise_for_status()
            stands = await resp.json()
        if not isinstance(stands, list):
            raise ValueError("no list of stands in the answer")
        return stands

    async def _waste_collections(self):
        """The next collections, cached like the prices. "pickups" is None when
        Kredsløb has never answered, and [] when nothing is planned. An
        address typed without its id is reported, not silently left out."""
        configured, address_id = self._waste_config()
        if not configured:
            return None
        if not address_id:
            return {"pickups": None, "error": "no_address_id"}
        async with self._waste_lock:
            now = time.monotonic()
            stale = self._waste is None or now - self._waste_at > WASTE_TTL
            if stale and now - self._waste_tried > WASTE_RETRY:
                self._waste_tried = now
                try:
                    self._waste = await self._fetch_waste(address_id)
                    self._waste_at = now
                except Exception as e:
                    log.warning("Waste collections unavailable: %s", type(e).__name__)
        return {"pickups": None if self._waste is None else upcoming_waste(self._waste)}

    async def snapshot(self):
        status, electricity, waste = await asyncio.gather(
            self._router_status(), self._electricity(), self._waste_collections())
        return {
            "device": cfg("device", default="BeoSound 5c"),
            "hostname": socket.gethostname(),
            "ip": local_ip(),
            "time": int(time.time()),
            "uptime_s": read_uptime(),
            "load": read_load(),
            "memory": read_memory(),
            "cpu_temp_c": read_cpu_temp(),
            "disk": read_disk(),
            "volume": round(status["volume"]) if status and status.get("volume") is not None else None,
            "output": (status or {}).get("output_device"),
            "playing": summarise_playing(status),
            "electricity": electricity,
            "waste": waste,
        }

    async def _handle_dashboard(self, request):
        return web.json_response(await self.snapshot(), headers=self._cors_headers())

    async def handle_status(self):
        return {"source": self.id, "name": self.name}

    async def handle_resync(self):
        await self.register("available")
        return {"status": "ok", "resynced": True}

    async def handle_command(self, cmd, data):
        return {}


if __name__ == "__main__":
    service = DashboardService()
    asyncio.run(service.run())
