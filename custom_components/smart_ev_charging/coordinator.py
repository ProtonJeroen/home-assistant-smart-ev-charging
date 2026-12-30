"""Runtime state and calculations for Smart EV Charging."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from math import isfinite
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers.event import (
    async_track_state_change_event,
    async_track_time_interval,
)
from homeassistant.util import dt as dt_util

from .const import (
    CHARGER_OPTION_KEYS,
    CONF_BATTERY_CAPACITY_KWH,
    CONF_CHARGER_CONNECTED_ENTITY,
    CONF_CHARGER_CURRENT_ENTITY,
    CONF_CHARGER_POWER_ENTITY,
    CONF_CHARGER_SESSION_ENERGY_ENTITY,
    CONF_CHARGER_STATUS_ENTITY,
    CONF_CHARGE_EFFICIENCY,
    CONF_CHARGE_POWER_KW,
    CONF_CHARGING_MODE,
    CONF_CHEAP_HOURS,
    CONF_DEPARTURE,
    CONF_PRICE_ENTITY,
    CONF_SAFETY_MARGIN_MINUTES,
    CONF_SOC_ENTITY,
    CONF_TARGET_SOC,
    DEFAULT_CHARGE_EFFICIENCY,
    DEFAULT_CHARGE_POWER_KW,
    DEFAULT_CHARGING_MODE,
    DEFAULT_CHEAP_HOURS,
    DEFAULT_SAFETY_MARGIN_MINUTES,
    DEFAULT_TARGET_SOC,
    MODE_CHARGE_NOW,
    MODE_OFF,
    MODE_READY_BY_DEPARTURE,
    MODE_SMART,
    MODE_SMART_24H,
    PRICE_ATTRIBUTE,
    STATUS_CHARGE_NOW,
    STATUS_DEPARTURE_NOT_SET,
    STATUS_MUST_CHARGE_DEADLINE,
    STATUS_OFF,
    STATUS_PRICE_SOURCE_NOT_CONFIGURED,
    STATUS_SMART_CHARGE_SLOT,
    STATUS_TARGET_REACHED,
    STATUS_VEHICLE_DATA_UNAVAILABLE,
    STATUS_WAITING_FOR_LATEST_START,
    STATUS_WAITING_FOR_PRICE_DATA,
    STATUS_WAITING_FOR_SMART_SLOT,
)
from .battery_health import BatteryHealth
from .charger_control import ChargerControl
from .models import ChargingEstimate, ChargingPlan, ChargingRequest, PriceSlot
from .planner import (
    calculate_charging_estimate,
    calculate_rolling_plan,
    calculate_smart_plan,
    price_coverage_complete,
)
from .price import parse_price_slots


class SmartEVChargingRuntime:
    """Runtime data for one configured vehicle."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        self.control = ChargerControl(self)
        self.battery_health = BatteryHealth()
        self._health_store = None
        self._price_key = None
        self._complete_prices: tuple[PriceSlot, ...] = ()
        self._request_since: datetime | None = None
        self._progress_since: datetime | None = None
        self._progress_soc: float | None = None
        self._no_power_since: datetime | None = None
        self._listeners: set[Callable[[], None]] = set()
        self._tracked_external_entity_ids = self._configured_external_entity_ids()
        self._settings: dict[str, float | str | None] = {
            CONF_TARGET_SOC: float(
                entry.options.get(CONF_TARGET_SOC, DEFAULT_TARGET_SOC)
            ),
            CONF_CHARGE_POWER_KW: float(
                entry.options.get(CONF_CHARGE_POWER_KW, DEFAULT_CHARGE_POWER_KW)
            ),
            CONF_CHARGE_EFFICIENCY: float(
                entry.options.get(
                    CONF_CHARGE_EFFICIENCY, DEFAULT_CHARGE_EFFICIENCY
                )
            ),
            CONF_CHEAP_HOURS: float(
                entry.options.get(CONF_CHEAP_HOURS, DEFAULT_CHEAP_HOURS)
            ),
            CONF_DEPARTURE: entry.options.get(CONF_DEPARTURE),
            CONF_SAFETY_MARGIN_MINUTES: float(
                entry.options.get(
                    CONF_SAFETY_MARGIN_MINUTES, DEFAULT_SAFETY_MARGIN_MINUTES
                )
            ),
            CONF_CHARGING_MODE: str(
                entry.options.get(CONF_CHARGING_MODE, DEFAULT_CHARGING_MODE)
            ),
        }

    async def async_start(self) -> None:
        """Listen for source changes and time-based strategy transitions."""
        from homeassistant.helpers.storage import Store

        self._health_store = Store(self.hass, 1, f"smart_ev_charging.health.{self.entry.entry_id}")
        self.battery_health.restore(await self._health_store.async_load(), self.health_context)
        self.entry.async_on_unload(self.control.cancel)
        self._update_battery_health()
        self._track_progress()
        self.control.schedule()
        tracked_entities = sorted(self._tracked_external_entity_ids)

        self.entry.async_on_unload(
            async_track_state_change_event(
                self.hass,
                tracked_entities,
                self._async_source_changed,
            )
        )
        self.entry.async_on_unload(
            async_track_time_interval(
                self.hass,
                self._async_time_changed,
                timedelta(minutes=1),
            )
        )

    @callback
    def _async_source_changed(self, event: Event) -> None:
        self._notify()

    @callback
    def _async_time_changed(self, now: datetime) -> None:
        self._notify()

    @callback
    def async_add_listener(self, listener: Callable[[], None]) -> Callable[[], None]:
        self._listeners.add(listener)

        @callback
        def remove() -> None:
            self._listeners.discard(listener)

        return remove

    @callback
    def _notify(self) -> None:
        self._update_battery_health()
        self._track_progress()
        self.control.schedule()
        self._notify_listeners()

    @callback
    def _notify_listeners(self) -> None:
        for listener in tuple(self._listeners):
            listener()

    @property
    def health_context(self) -> list:
        return [
            self.battery_capacity_kwh, self.charge_efficiency,
            self._configured_option_entity_id(CONF_SOC_ENTITY),
            self.charger_connected_entity_id, self.charger_session_energy_entity_id,
            self.charger_power_entity_id, self.charger_status_entity_id,
        ]

    def _recent_report(self, entity_id: str | None) -> bool:
        state = self._source_state(entity_id)
        reported = getattr(state, "last_reported", None)
        return reported is not None and dt_util.now() - reported <= timedelta(minutes=15)

    def _update_battery_health(self) -> None:
        context = self.health_context
        soc = self.current_soc if self._recent_report(self._configured_option_entity_id(CONF_SOC_ENTITY)) else None
        energy = (self.charger_session_energy_kwh
                  if self._recent_report(self.charger_session_energy_entity_id) else None)
        charging = None
        power = self.charger_power_w
        if (self._recent_report(self.charger_power_entity_id)
                and power is not None and isfinite(power) and power >= 0):
            charging = power > 0
        elif self._recent_report(self.charger_status_entity_id):
            if self.charger_status == "charging":
                charging = True
            elif self.charger_status in ("awaiting_start", "completed", "paused", "stopped"):
                charging = False

        changed = self.battery_health.observe(
            self.charger_connected, soc, energy, context, charging=charging
        )
        if changed and self._health_store is not None:
            self._health_store.async_delay_save(self.battery_health.export, 5)

    async def async_save_battery_health(self) -> None:
        """Flush pending history writes before reloading this entry."""
        if self._health_store is not None:
            await self._health_store.async_save(self.battery_health.export())

    @property
    def current_soc(self) -> float | None:
        state = self.hass.states.get(self._configured_option_entity_id(CONF_SOC_ENTITY))
        if state is None or state.state in (STATE_UNKNOWN, STATE_UNAVAILABLE):
            return None
        try:
            value = float(state.state)
        except (TypeError, ValueError):
            return None
        return value if 0 <= value <= 100 else None

    @property
    def battery_capacity_kwh(self) -> float:
        return float(self.entry.data[CONF_BATTERY_CAPACITY_KWH])

    @property
    def target_soc(self) -> float:
        return float(self._settings[CONF_TARGET_SOC])

    @property
    def charge_power_kw(self) -> float:
        return float(self._settings[CONF_CHARGE_POWER_KW])

    @property
    def cheap_hours(self) -> float:
        return float(self._settings[CONF_CHEAP_HOURS])

    @property
    def charge_efficiency(self) -> float:
        return float(self._settings[CONF_CHARGE_EFFICIENCY])

    @property
    def safety_margin_minutes(self) -> float:
        return float(self._settings[CONF_SAFETY_MARGIN_MINUTES])

    @property
    def charging_mode(self) -> str:
        return str(self._settings[CONF_CHARGING_MODE])

    def _configured_option_entity_id(self, key: str) -> str | None:
        """Return an optional source entity from options or initial data."""
        value = self.entry.options.get(key, self.entry.data.get(key))
        return str(value) if value else None

    def _configured_price_entity_id(self) -> str | None:
        """Return the currently configured generic price source entity."""
        return self._configured_option_entity_id(CONF_PRICE_ENTITY)

    def _configured_external_entity_ids(self) -> set[str]:
        """Return external entities that must trigger runtime refreshes."""
        entity_ids: set[str] = set()
        soc_entity = self._configured_option_entity_id(CONF_SOC_ENTITY)
        if soc_entity:
            entity_ids.add(soc_entity)

        price_entity = self._configured_price_entity_id()
        if price_entity:
            entity_ids.add(price_entity)

        for key in CHARGER_OPTION_KEYS:
            entity_id = self._configured_option_entity_id(key)
            if entity_id:
                entity_ids.add(entity_id)

        return entity_ids

    @property
    def configured_external_entity_ids(self) -> set[str]:
        """Return the current set of configured external entities."""
        return self._configured_external_entity_ids()

    @property
    def tracked_external_entity_ids(self) -> set[str]:
        """Return external entities registered for state tracking."""
        return set(self._tracked_external_entity_ids)

    @property
    def price_entity_id(self) -> str | None:
        """Return the currently configured generic price source entity."""
        return self._configured_price_entity_id()

    @property
    def charger_status_entity_id(self) -> str | None:
        return self._configured_option_entity_id(CONF_CHARGER_STATUS_ENTITY)

    @property
    def charger_connected_entity_id(self) -> str | None:
        return self._configured_option_entity_id(CONF_CHARGER_CONNECTED_ENTITY)

    @property
    def charger_power_entity_id(self) -> str | None:
        return self._configured_option_entity_id(CONF_CHARGER_POWER_ENTITY)

    @property
    def charger_current_entity_id(self) -> str | None:
        return self._configured_option_entity_id(CONF_CHARGER_CURRENT_ENTITY)

    @property
    def charger_session_energy_entity_id(self) -> str | None:
        return self._configured_option_entity_id(
            CONF_CHARGER_SESSION_ENERGY_ENTITY
        )

    def _source_state(self, entity_id: str | None):
        """Return a usable Home Assistant source state."""
        if not entity_id:
            return None
        state = self.hass.states.get(entity_id)
        if state is None or state.state in (STATE_UNKNOWN, STATE_UNAVAILABLE):
            return None
        return state

    def _numeric_source_value(self, entity_id: str | None) -> tuple[float, str] | None:
        """Return a numeric source value and its unit."""
        state = self._source_state(entity_id)
        if state is None:
            return None
        try:
            value = float(state.state)
        except (TypeError, ValueError):
            return None
        unit = str(state.attributes.get("unit_of_measurement") or "")
        return value, unit

    @property
    def charger_status(self) -> str | None:
        state = self._source_state(self.charger_status_entity_id)
        return state.state if state is not None else None

    @property
    def charger_connected(self) -> bool | None:
        state = self._source_state(self.charger_connected_entity_id)
        if state is None:
            return None
        if state.state == "on":
            return True
        if state.state == "off":
            return False
        return None

    @property
    def charger_power_w(self) -> float | None:
        source = self._numeric_source_value(self.charger_power_entity_id)
        if source is None:
            return None
        value, unit = source
        if unit == "kW":
            return value * 1000.0
        if unit in ("MW",):
            return value * 1_000_000.0
        return value

    @property
    def charger_current_a(self) -> float | None:
        source = self._numeric_source_value(self.charger_current_entity_id)
        if source is None:
            return None
        value, unit = source
        if unit == "mA":
            return value / 1000.0
        return value

    @property
    def charger_session_energy_kwh(self) -> float | None:
        source = self._numeric_source_value(self.charger_session_energy_entity_id)
        if source is None:
            return None
        value, unit = source
        if unit == "Wh":
            return value / 1000.0
        if unit == "MWh":
            return value * 1000.0
        return value

    @property
    def departure(self) -> datetime | None:
        value = self._settings.get(CONF_DEPARTURE)
        return dt_util.parse_datetime(str(value)) if value else None

    @property
    def target_ready_time(self) -> datetime | None:
        """Return the time by which charging should be finished."""
        departure = self.departure
        if departure is None:
            return None
        return departure - timedelta(minutes=self.safety_margin_minutes)

    @property
    def target_reached(self) -> bool:
        soc = self.current_soc
        return soc is not None and soc >= self.target_soc

    @property
    def charging_estimate(self) -> ChargingEstimate | None:
        soc = self.current_soc
        if soc is None:
            return None
        return calculate_charging_estimate(
            ChargingRequest(
                current_soc=soc,
                target_soc=self.target_soc,
                usable_capacity_kwh=self.battery_capacity_kwh,
                charge_power_kw=self.charge_power_kw,
                efficiency=self.charge_efficiency / 100.0,
            )
        )

    @property
    def latest_start(self) -> datetime | None:
        if self.charging_mode == MODE_SMART_24H:
            return None
        estimate = self.charging_estimate
        ready_time = self.target_ready_time
        if estimate is None or ready_time is None:
            return None
        return ready_time - timedelta(minutes=estimate.duration_minutes)

    @property
    def live_price_slots(self):
        """Return normalized price slots from the selected HA entity."""
        entity_id = self.price_entity_id
        if not entity_id:
            return ()

        state = self.hass.states.get(entity_id)
        if state is None or state.state in (STATE_UNKNOWN, STATE_UNAVAILABLE):
            return ()

        timezone = (
            dt_util.get_time_zone(self.hass.config.time_zone)
            or dt_util.DEFAULT_TIME_ZONE
        )
        return parse_price_slots(
            state.attributes.get(PRICE_ATTRIBUTE),
            timezone,
        )

    def _planning_prices(self) -> tuple[tuple[PriceSlot, ...], bool]:
        """Keep a complete forecast across transient gaps, only for this deadline."""
        live = self.live_price_slots
        ready = self.target_ready_time
        now = dt_util.now()
        key = (self.charging_mode, self.price_entity_id, ready)
        if key != self._price_key:
            self._price_key = key
            self._complete_prices = ()
        if self.charging_mode != MODE_SMART or ready is None or ready <= now:
            self._complete_prices = ()
            return live, False

        # Never count the same minutes twice during overlapping publications.
        relevant = [slot for slot in live if slot.start < ready and slot.end > now]
        if any(a.end > b.start for a, b in zip(relevant, relevant[1:])):
            live = ()
        if live and price_coverage_complete(live, now, ready):
            self._complete_prices = live
        elif self._complete_prices:
            return self._complete_prices, True
        return live, False

    @property
    def price_slots(self) -> tuple[PriceSlot, ...]:
        return self._planning_prices()[0]

    @property
    def using_saved_prices(self) -> bool:
        return self._planning_prices()[1]

    def _track_progress(self) -> None:
        """Sample on updates, never advance timers just by reading a sensor."""
        now = dt_util.now()
        soc = self.current_soc
        if (self.charging_mode not in (MODE_SMART, MODE_READY_BY_DEPARTURE)
                or self.departure is None or soc is None or not self.preferred_charge_now):
            self._request_since = self._progress_since = self._no_power_since = None
            self._progress_soc = None
            return
        if self._request_since is None:
            self._request_since = now
        if self._progress_soc is None or soc > self._progress_soc:
            self._progress_soc = soc
            self._progress_since = now
        power = self.charger_power_w
        if power is not None and isfinite(power) and power > 0:
            self._no_power_since = None
        else:
            self._no_power_since = self._no_power_since or now

    @property
    def departure_warning(self) -> str | None:
        """Report risk without bypassing control gates or changing requested power."""
        departure = self.departure
        if (self.charging_mode not in (MODE_SMART, MODE_READY_BY_DEPARTURE)
                or departure is None or self.target_reached):
            return None
        estimate = self.charging_estimate
        if estimate is None:
            return "soc_unavailable"
        now = dt_util.now()
        remaining = (departure - now).total_seconds() / 3600
        if remaining < estimate.duration_minutes / 60:
            return "insufficient_time"
        if self._request_since is None or now - self._request_since < timedelta(minutes=5):
            return None
        if self.charger_power_entity_id:
            power = self.charger_power_w
            if self._no_power_since is not None:
                if now - self._no_power_since >= timedelta(minutes=5):
                    return "no_power" if power == 0 else "power_unavailable"
            elif power is not None and power * remaining < estimate.grid_energy_kwh * 1000:
                return "low_power"
        # Allow at least two percentage points of expected progress for coarse SOC.
        minutes = max(15, 120 * self.battery_capacity_kwh /
                      (self.charge_power_kw * self.charge_efficiency))
        if self._progress_since and now - self._progress_since >= timedelta(minutes=minutes):
            return "no_soc_progress"
        return None

    @property
    def smart_plan(self) -> ChargingPlan | None:
        """Return the cheapest charge plan for the known price horizon."""
        estimate = self.charging_estimate
        if self.charging_mode == MODE_SMART_24H:
            if estimate is None or not self.price_entity_id:
                return None
            return calculate_rolling_plan(
                self.price_slots,
                dt_util.now(),
                self.cheap_hours,
                estimate.duration_minutes,
                self.charge_power_kw,
            )
        ready_time = self.target_ready_time
        if estimate is None or ready_time is None or not self.price_entity_id:
            return None

        now = dt_util.now()
        if ready_time <= now:
            return None

        return calculate_smart_plan(
            self.price_slots,
            now,
            ready_time,
            estimate.duration_minutes,
            self.charge_power_kw,
        )

    @property
    def smart_plan_ready(self) -> bool:
        """Return whether the plan has complete price coverage and enough time."""
        plan = self.smart_plan
        if plan is None:
            return False

        return (
            plan.coverage_complete
            and plan.planned_minutes + 0.1 >= plan.required_minutes
        )

    @property
    def active_charge_slot(self):
        """Return the currently active selected smart-charge slot, if any."""
        if not self.smart_plan_ready:
            return None

        plan = self.smart_plan
        if plan is None:
            return None

        now = dt_util.now()
        return next(
            (slot for slot in plan.slots if slot.start <= now < slot.end),
            None,
        )

    @property
    def current_charge_start(self) -> datetime | None:
        """Return the start of the currently active smart-charge slot."""
        slot = self.active_charge_slot
        return slot.start if slot is not None else None

    @property
    def current_charge_end(self) -> datetime | None:
        """Return the end of the currently active smart-charge slot."""
        slot = self.active_charge_slot
        return slot.end if slot is not None else None

    @property
    def next_charge_start(self) -> datetime | None:
        """Return the next future selected smart-charge slot start.

        An active slot is deliberately excluded, so this entity always means
        the next start after the current moment.
        """
        if not self.smart_plan_ready:
            return None

        plan = self.smart_plan
        if plan is None:
            return None

        now = dt_util.now()
        return next((slot.start for slot in plan.slots if slot.start > now), None)

    @property
    def planned_slot_count(self) -> int | None:
        """Return the number of selected smart-charge slots."""
        if not self.smart_plan_ready:
            return None
        plan = self.smart_plan
        return len(plan.slots) if plan is not None else None

    @property
    def planned_minutes(self) -> float | None:
        """Return total planned smart-charge minutes."""
        if not self.smart_plan_ready:
            return None
        plan = self.smart_plan
        return plan.planned_minutes if plan is not None else None

    @property
    def estimated_charge_cost(self) -> float | None:
        """Return estimated grid-energy cost for the smart plan."""
        if not self.smart_plan_ready:
            return None
        plan = self.smart_plan
        return plan.estimated_cost if plan is not None else None

    @property
    def average_charge_price(self) -> float | None:
        """Return energy-weighted average price of the smart plan."""
        if not self.smart_plan_ready:
            return None
        plan = self.smart_plan
        return plan.average_price if plan is not None else None

    @property
    def plan_attributes(self) -> dict[str, Any]:
        """Return diagnostic and dashboard attributes for the smart plan."""
        plan = self.smart_plan
        if plan is None:
            return {
                "price_source": self.price_entity_id,
                "coverage_complete": False,
                "slots": [],
            }

        active = self.active_charge_slot
        return {
            "price_source": self.price_entity_id,
            "coverage_complete": plan.coverage_complete,
            "using_saved_prices": self.using_saved_prices,
            "required_minutes": round(plan.required_minutes, 1),
            "planned_minutes": round(plan.planned_minutes, 1),
            "planned_slot_count": len(plan.slots),
            "current_slot_start": (
                active.start.isoformat() if active is not None else None
            ),
            "current_slot_end": (
                active.end.isoformat() if active is not None else None
            ),
            "next_charge_start": (
                self.next_charge_start.isoformat()
                if self.next_charge_start is not None
                else None
            ),
            "slots": [
                {
                    "from": slot.start.isoformat(),
                    "till": slot.end.isoformat(),
                    "price": round(slot.price, 5),
                    "minutes": round(slot.minutes, 1),
                    "energy_kwh": round(slot.energy_kwh, 3),
                    "cost": round(slot.cost, 3),
                }
                for slot in plan.slots
            ],
        }

    @property
    def price_chart_bars(self) -> list[dict[str, Any]]:
        """Return price bars split at planned charging boundaries.

        Each segment has a price and a charging flag, allowing dashboard cards
        to render normal price bars in yellow and selected charging blocks in
        green without duplicating the price scale.
        """
        price_slots = self.price_slots
        if not price_slots:
            return []

        plan = self.smart_plan if self.smart_plan_ready else None
        planned_slots = plan.slots if plan is not None else ()
        bars: list[dict[str, Any]] = []

        for price_slot in price_slots:
            boundaries = {price_slot.start, price_slot.end}

            for planned in planned_slots:
                overlap_start = max(price_slot.start, planned.start)
                overlap_end = min(price_slot.end, planned.end)
                if overlap_end > overlap_start:
                    boundaries.add(overlap_start)
                    boundaries.add(overlap_end)

            ordered = sorted(boundaries)
            for start, end in zip(ordered, ordered[1:], strict=False):
                if end <= start:
                    continue

                charging = any(
                    planned.start < end and planned.end > start
                    for planned in planned_slots
                )
                midpoint = start + (end - start) / 2

                bars.append(
                    {
                        "from": start.isoformat(),
                        "till": end.isoformat(),
                        "midpoint": midpoint.isoformat(),
                        "price": round(price_slot.price, 5),
                        "charging": charging,
                    }
                )

        return bars

    @property
    def must_charge_now(self) -> bool:
        """Return whether charging can no longer safely be delayed."""
        if (
            self.charging_mode == MODE_OFF
            or self.current_soc is None
            or self.target_reached
        ):
            return False

        if self.charging_mode == MODE_CHARGE_NOW:
            return True

        if self.charging_mode == MODE_SMART_24H:
            return False

        latest_start = self.latest_start
        if latest_start is None:
            return False

        return dt_util.now() >= latest_start

    @property
    def preferred_charge_now(self) -> bool:
        """Return whether the active strategy prefers charging right now."""
        if (
            self.charging_mode == MODE_OFF
            or self.current_soc is None
            or self.target_reached
        ):
            return False

        if self.charging_mode == MODE_CHARGE_NOW:
            return True

        if self.must_charge_now:
            return True

        if (
            self.charging_mode not in (MODE_SMART, MODE_SMART_24H)
            or not self.smart_plan_ready
        ):
            return False

        plan = self.smart_plan
        if plan is None:
            return False

        now = dt_util.now()
        return any(slot.start <= now < slot.end for slot in plan.slots)

    @property
    def requested_power_w(self) -> int:
        """Return requested charging power for the Home Energy Manager."""
        if not (self.preferred_charge_now or self.must_charge_now):
            return 0
        return round(self.charge_power_kw * 1000)

    @property
    def status(self) -> str:
        """Return a stable strategy status for the UI and HEM."""
        if self.charging_mode == MODE_OFF:
            return STATUS_OFF

        if self.current_soc is None:
            return STATUS_VEHICLE_DATA_UNAVAILABLE

        if self.target_reached:
            return STATUS_TARGET_REACHED

        if self.charging_mode == MODE_CHARGE_NOW:
            return STATUS_CHARGE_NOW

        if self.departure is None and self.charging_mode != MODE_SMART_24H:
            return STATUS_DEPARTURE_NOT_SET

        if self.must_charge_now:
            return STATUS_MUST_CHARGE_DEADLINE

        if self.charging_mode in (MODE_SMART, MODE_SMART_24H):
            if not self.price_entity_id:
                return STATUS_PRICE_SOURCE_NOT_CONFIGURED
            if not self.smart_plan_ready:
                return STATUS_WAITING_FOR_PRICE_DATA
            if self.preferred_charge_now:
                return STATUS_SMART_CHARGE_SLOT
            return STATUS_WAITING_FOR_SMART_SLOT

        if self.charging_mode == MODE_READY_BY_DEPARTURE:
            return STATUS_WAITING_FOR_LATEST_START

        return STATUS_OFF

    @callback
    def set_setting(
        self, key: str, value: float | str | datetime | None
    ) -> None:
        stored = value.isoformat() if isinstance(value, datetime) else value
        self._settings[key] = stored

        options = dict(self.entry.options)
        if stored is None:
            options.pop(key, None)
        else:
            options[key] = stored

        self.hass.config_entries.async_update_entry(self.entry, options=options)
        self._notify()
