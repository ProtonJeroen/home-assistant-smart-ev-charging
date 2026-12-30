"""Binary sensors for Smart EV Charging."""

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import SmartEVChargingConfigEntry
from .coordinator import SmartEVChargingRuntime
from .entity import SmartEVChargingEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SmartEVChargingConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Smart EV Charging binary sensors."""
    runtime = entry.runtime_data
    entities: list[BinarySensorEntity] = [
        SmartEVPreferredChargeNowBinarySensor(runtime),
        SmartEVMustChargeNowBinarySensor(runtime),
        DepartureRiskSensor(runtime),
    ]
    if runtime.charger_connected_entity_id:
        entities.append(SmartEVChargerConnectedBinarySensor(runtime))

    async_add_entities(entities)


class SmartEVPreferredChargeNowBinarySensor(
    SmartEVChargingEntity, BinarySensorEntity
):
    """Whether the active strategy prefers charging right now."""

    _attr_translation_key = "preferred_charge_now"

    def __init__(self, runtime: SmartEVChargingRuntime) -> None:
        super().__init__(runtime, "preferred_charge_now")

    @property
    def is_on(self) -> bool:
        return self.runtime.preferred_charge_now


class SmartEVMustChargeNowBinarySensor(SmartEVChargingEntity, BinarySensorEntity):
    """Whether charging can no longer safely be delayed."""

    _attr_translation_key = "must_charge_now"

    def __init__(self, runtime: SmartEVChargingRuntime) -> None:
        super().__init__(runtime, "must_charge_now")

    @property
    def is_on(self) -> bool:
        return self.runtime.must_charge_now


class SmartEVChargerConnectedBinarySensor(
    SmartEVChargingEntity, BinarySensorEntity
):
    """Read-only charger/vehicle connected state."""

    _attr_translation_key = "charger_connected"

    def __init__(self, runtime: SmartEVChargingRuntime) -> None:
        super().__init__(runtime, "charger_connected")

    @property
    def available(self) -> bool:
        return self.runtime.charger_connected is not None

    @property
    def is_on(self) -> bool | None:
        return self.runtime.charger_connected


class DepartureRiskSensor(SmartEVChargingEntity, BinarySensorEntity):
    """Warn when measured progress puts the departure target at risk."""

    _attr_translation_key = "departure_risk"
    _attr_device_class = BinarySensorDeviceClass.PROBLEM

    def __init__(self, runtime: SmartEVChargingRuntime) -> None:
        super().__init__(runtime, "departure_risk")

    @property
    def is_on(self) -> bool:
        return self.runtime.departure_warning is not None

    @property
    def extra_state_attributes(self):
        return {
            "reason": self.runtime.departure_warning,
            "using_saved_prices": self.runtime.using_saved_prices,
            "measured_power_w": self.runtime.charger_power_w,
            "requested_power_w": self.runtime.requested_power_w,
        }
