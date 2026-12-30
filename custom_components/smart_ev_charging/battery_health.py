"""Conservative, read-only capacity estimates from completed plug-in sessions."""
from __future__ import annotations

import math
from statistics import median, pstdev


class BatteryHealth:
    """Never infer efficiency and capacity from the same observation."""

    def __init__(self):
        self._reset(None)

    def _reset(self, context):
        self.samples = []
        self.context = context
        self.active = None
        self.blocked = False
        self.baseline = None
        self.recorded = False
        self.paused = False
        self.reason = "collecting"

    def restore(self, data, context):
        self._reset(context)
        if not isinstance(data, dict) or data.get("context") != context:
            return
        # A saved stop already counts. Do not start a second sample after reload.
        self.recorded = data.get("recorded") is True
        self.blocked = self.recorded
        values = data.get("samples", [])
        if isinstance(values, list):
            self.samples = [float(v) for v in values if isinstance(v, (int, float))
                            and math.isfinite(v) and context[0] * .4 <= v <= context[0] * 1.2][-20:]

    def export(self):
        # In-progress sessions are intentionally not restored across data gaps.
        return {"context": self.context, "samples": self.samples, "recorded": self.recorded}

    @property
    def capacity(self):
        return median(self.samples) if len(self.samples) >= 3 else None

    @property
    def spread(self):
        return 100 * pstdev(self.samples) / median(self.samples) if len(self.samples) >= 2 else None

    @property
    def quality(self):
        if len(self.samples) < 3:
            return "collecting"
        if len(self.samples) >= 5 and self.spread <= 5:
            return "consistent_estimate"
        return "provisional_estimate"

    def _checkpoint(self, context):
        """Save one estimate per plug-in, replacing it after later blocks."""
        if self.active is None:
            return False
        start_soc, start_energy, end_soc, end_energy = self.active
        delta = end_soc - start_soc
        if delta < 30 or end_energy <= start_energy:
            self.reason = "soc_span_too_small"
            return False
        nominal, efficiency, *_ = context
        capacity = (end_energy - start_energy) * efficiency / delta
        if not nominal * .4 <= capacity <= nominal * 1.2:
            self.reason = "implausible_capacity"
            return False
        history = self.samples[:-1] if self.recorded else self.samples
        self.samples = (history + [capacity])[-20:]
        self.recorded = True
        self.reason = "accepted"
        return True

    def observe(self, connected, soc, energy, context, *, charging=None):
        """Use actual power/status, or a rising session counter without telemetry."""
        changed = False
        if context != self.context:
            self._reset(context)
            changed = True
        if connected is False:
            if not self.paused and not self.blocked:
                self._checkpoint(context)
            changed = changed or self.recorded
            self.active = self.baseline = None
            self.blocked = self.recorded = self.paused = False
            return changed
        if self.blocked:
            return changed

        nominal, efficiency, *_ = context
        valid = (connected is True and soc is not None and energy is not None
                 and math.isfinite(soc) and 0 <= soc <= 100
                 and math.isfinite(energy) and energy >= 0
                 and math.isfinite(nominal) and nominal > 0
                 and math.isfinite(efficiency) and 0 < efficiency <= 100)

        if self.active is None:
            if not valid:
                self.baseline = None
                self.reason = "source_data_unavailable"
                return changed
            # A parked car may sleep for hours. Start only with evidence of charge.
            if charging is False or (charging is None and
                                     (self.baseline is None or energy <= self.baseline[1])):
                self.baseline = (soc, energy)
                self.reason = "waiting_for_charge"
                return changed
            start_soc, start_energy = self.baseline or (soc, energy)
            if energy < start_energy or soc < start_soc:
                start_soc, start_energy = soc, energy
            self.active = (start_soc, start_energy, soc, energy)
            self.reason = "session_in_progress"
            return changed

        start_soc, start_energy, last_soc, last_energy = self.active
        if charging is False and connected is True:
            # Freeze the last valid pair before parked telemetry goes stale.
            # Final energy and SOC reports can arrive after the power drops.
            advanced = (valid and energy >= last_energy and soc >= last_soc
                        and (energy > last_energy or soc > last_soc))
            if advanced:
                self.active = (start_soc, start_energy, soc, energy)
            if not self.paused or advanced:
                changed = self._checkpoint(context) or changed
                self.paused = True
            return changed
        if self.paused and charging is None:
            return changed
        if not valid:
            if self.paused and connected is True:
                return changed
            self.blocked = True
            self.active = None
            self.reason = "source_data_unavailable"
        elif energy < last_energy or soc < last_soc:
            self.active = None
            self.blocked = True
            self.reason = "counter_reset_or_soc_decreased"
        else:
            self.paused = False
            self.active = (start_soc, start_energy, soc, energy)
            self.reason = "session_in_progress"
        return changed
