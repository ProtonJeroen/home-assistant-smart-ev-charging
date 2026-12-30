# Smart EV Charging for Home Assistant

<img src="custom_components/smart_ev_charging/brand/icon.png" alt="Smart EV Charging logo" width="96" height="96">

Smart EV Charging is a custom Home Assistant integration for planning EV charging around dynamic energy prices, departure deadlines, charger limits and learned battery behaviour.

## Project goals

The integration is designed around interchangeable providers:

- **Vehicle data** — initially a generic Home Assistant SOC entity, later WiCAN Pro and other vehicle sources.
- **Energy prices** — a generic Home Assistant price entity; Frank Energie is the first tested provider.
- **Charger control** — optional guarded control through selected Home Assistant scripts, with Easee as the first example.
- **Home Energy Manager** — Smart EV Charging exposes a generic requested-power signal so a central energy manager can decide how much power the EV may use.
- **Calculated SOH** — read-only battery capacity estimates based on metered charging sessions.

## Current scope — v0.7.0

Version 0.5 adds opt-in charger control, disabled by default.

Version 0.6 adds **Cheapest hours within 24 hours**, without a departure time.

Version 0.6.1 adds a translated **Charger control** sensor explaining control
blocks and failures separately from the planner status, and refreshes the
provider/control configuration form with full English and Dutch labels.

Version 0.6.2 includes the Smart EV Charging icon and logo in the integration's
`brand/` directory, at 256 px and 512 px for high-resolution displays. The design
matches the blue/green Home Energy Manager branding, with an EV and charger.
Home Assistant 2026.3 or newer loads these local images automatically; this
repository already requires Home Assistant 2026.9 or newer through HACS.
After updating the complete integration, restart Home Assistant and refresh
the browser/app if an older icon remains cached. No dashboard YAML or separate
image download is needed for the integration icon. This does not replace the
individual sensor icons or install a custom dashboard card.

It supports:

- selecting a vehicle SOC entity;
- configuring an initial usable battery capacity;
- target SOC;
- expected AC charging power;
- charging efficiency;
- departure date/time;
- a configurable safety margin before departure;
- calculated battery energy, grid energy and charge duration;
- latest safe start time;
- charging modes: Off, Charge now, Smart charge and Ready by departure;
- `preferred_charge_now` and `must_charge_now` signals;
- requested charging power in watts for future Home Energy Manager integration;
- a generic dynamic-price source using a Home Assistant sensor with a `prices` attribute;
- cheapest-slot planning across quarter-hour or hourly price intervals;
- current smart-charge block start and end while a selected block is active;
- next **future** planned charge start (the active block is no longer shown as the next start);
- charging-plan sensor whose state is the number of selected blocks and whose attributes contain all planned start/stop times, prices, minutes, energy and cost;
- total planned charging minutes;
- estimated charging cost;
- energy-weighted average charging price;
- planned slots exposed as attributes on the estimated-cost sensor;
- chart-ready electricity-price data with selected charge blocks marked separately;
- optional read-only charger data (status, connected state, actual power, current and session energy).

## Frank Energie

The maintained Frank Energie integration exposes its full price horizon in a `prices` attribute with entries containing `from`, `till` and `price`.

For Smart EV Charging, configure the **current all-in electricity price** sensor as the electricity price source.

After installing v0.4.0:

1. Open **Settings → Devices & services → Smart EV Charging**.
2. Open the integration menu and choose **Configure**.
3. Select the Frank Energie current all-in electricity-price sensor.
4. Set the charging mode to **Smart charge** and configure a departure time.

The planner only uses a smart schedule when price data continuously covers the planning window up to the requested ready time. If future prices are not published yet, the status remains **Waiting for price data**. The existing deadline fallback still takes priority, so once the latest safe start time is reached, charging becomes mandatory regardless of price availability.

## Smart plan behaviour

### Cheapest hours within 24 hours (without departure)

Select **Cheapest hours within 24 hours** as the charging mode, and set
**Cheap charging hours (24 hours)**, for example 4, 5 or 16 hours. The default is
4 hours; the setting accepts 0.25–24 hours in quarter-hour steps.

This mode ranks the price intervals from now until 24 hours from now, crossing
midnight as needed. Selected intervals need not be consecutive. The hours are
a maximum: if reaching target SOC needs less time, the planner selects only
that amount. Charging stops at target SOC or when valid vehicle data is lost,
using the existing guarded charger controller.

The window rolls forward on each recalculation; this is not a fixed calendar
day, a daily energy quota or a promise to reach target SOC within 24 hours.
If the hours cap is too small, the target may take longer to reach. The plan
and chart update when SOC, prices, power, settings or time change.

An existing departure setting and its safety margin are ignored in this mode.
There is no mandatory deadline fallback outside the selected cheap slots.
Complete price coverage for the next 24 elapsed hours is required; until then,
the integration shows **Waiting for price data** and requests no charging.
Time calculations use UTC so the horizon stays 24 hours across clock changes.

In Dutch, select **Goedkoopste uren binnen 24 uur** and set
**Goedkope laaduren (24 uur)**. For example: choose 4 hours, target SOC 90%,
and leave departure empty. The planner then selects at most four hours of the
cheapest available charging time, shortened if less is needed to reach 90%.

### Smart charge with departure

The planner:

1. calculates the remaining grid energy and required charge duration;
2. limits the planning window to now through departure minus the safety margin;
3. ranks all available price intervals by price;
4. selects enough of the cheapest intervals to meet the required duration;
5. allows non-contiguous charging periods;
6. may use only part of the final price interval when the remaining required duration is shorter than the whole slot.

For example, if 223 minutes of charging are required, the planner can select fourteen complete 15-minute intervals plus 13 minutes of one additional interval.

## Planned architecture

```text
Home Assistant
      |
      +-- Home Energy Manager
      |       |
      |       +-- Grid / PV / home battery / price decisions
      |       |
      |       +---- power permission ----+
      |                                  |
      +---------------------------+      |
                                  v      v
                         Smart EV Charging
                          |      |       |
                          |      |       +-- Price provider
                          |      |
                          |      +---------- Charger provider
                          |
                          +----------------- Vehicle provider
```

Smart EV Charging decides **what the vehicle needs and when**.  
The Home Energy Manager decides **how much power is available**.

## Safety

Charger control is disabled by default. Read the guarded control section before enabling it.

## Status

Early development / experimental.


## Plan visibility

Version 0.3.1 adds dedicated planning entities so a dashboard can show the schedule without reading raw attributes manually.

- **Current charge block start** — available only while a selected smart-price block is active.
- **Current charge block end** — when the current selected block will stop.
- **Next future charge start** — strictly the next selected block after the current moment; it no longer points at a block that is already active.
- **Charging plan** — the state is the number of selected blocks. Its attributes contain the full ordered slot list.
- **Planned charge duration** — total selected minutes.

The charging-plan attributes also contain the selected price source, coverage status, required/planned minutes, current block start/end and next future start.


## Price and charging bar chart

Version 0.4 adds a **Price and charge chart** sensor. Its `bars` attribute contains the known price horizon split into chart segments with:

- `from`
- `till`
- `midpoint`
- `price`
- `charging`

Planned smart-charge segments are marked with `charging: true`. This makes it possible to render the normal electricity price in yellow bars and the selected charging blocks in green bars.

An example for the HACS **ApexCharts Card** is included at:

`docs/apexcharts-price-plan-card.yaml`

Copy the YAML into a manual dashboard card and replace:

`sensor.REPLACE_ME_price_chart`

with the entity ID of the **Price and charge chart** sensor created for your vehicle.

## Easee read-only connection

Smart EV Charging intentionally reads charger data through existing Home Assistant entities instead of depending directly on one charger integration. This keeps the charger interface generic and lets Easee be the first provider without hard-coding Easee into the planner.

Open:

**Settings → Devices & services → Smart EV Charging → Configure**

You can optionally select:

- **Charger status entity** — for the Easee status sensor;
- **Vehicle connected entity** — when a suitable binary sensor is available;
- **Charger power entity** — actual Easee charging power;
- **Charger current entity** — actual charging current;
- **Session energy entity** — energy delivered in the current Easee session.

The integration normalizes:

- power to W;
- current to A;
- session energy to kWh.

These telemetry entities remain read-only; optional control is configured separately below.

For the current Easee dashboard shown during development, the most useful first mappings are the entities behind **Status**, **Vermogen** and **Sessie energie**. Current and connected-state sources are optional and can be added when suitable entities are available.

## Guarded charger control (0.5.0)

### Control explanations and translated configuration (0.6.1)

The **Charger control** sensor (**Laadbediening** in Dutch) explains why the
controller is requesting charging, waiting, or blocked. Examples include:

- waiting for a cheap charging slot or complete price data;
- vehicle SOC unavailable, vehicle disconnected, or connection unknown;
- missing control script or invalid charger telemetry;
- target SOC reached, charging mode off, or control disabled;
- command failure or failed stop request requiring a charger check.

**Charging requested** means the decision layer allows charging; it does not
confirm that the car is receiving power. **Charger reports charging** requires
the configured charger-status source to report `charging`. Other integrations
using different status values remain at requested; actual power is shown by
the existing power sensor. The explanation is a separate sensor so the existing
planner **Status** and its automation values remain unchanged.

Attributes include the strategy status, requested power, last acknowledged
current limit, runtime ownership and next scheduled start. An acknowledged
current limit is not a measured current. Command failures are published after
service completion and cleared on the next successful control evaluation.

After updating, restart Home Assistant and reopen **Configure**. The form is
now **Price source and charger control** / **Prijsbron en laadpaalbediening**,
with labels for start, pause and current-limit scripts and active phases.
Translations ship in `translations/en.json` and `translations/nl.json`.
If the browser still displays old text, reload the page fully; check that the
complete integration directory, including both translation files, was updated.

Existing script and sensor selections are retained. The new sensor is created
automatically; add it to a dashboard if desired. Disabled control still sends
no commands, including no stop request: this release does not change that gate.

### Configure control

In **Configure**, select three distinct existing `script` entities: start/resume,
stop/pause, and current limit. The current script must accept `current` in amperes.
Also select a **Vehicle connected** binary sensor and the actual number of active
charging phases (1 or 3). Then explicitly enable **Charger control enabled**.
No charger brand is imported or discovered by the integration.

Layer 1 uses `preferred_charge_now OR must_charge_now` and positive
`requested_power` from the existing decision layer. Layer 2 sets the limit before
starting: `floor(requested_power / (230 V * phases))`, capped at 16 A. A request
below 6 A pauses an owned session rather than rounding up and exceeding power.
The phase setting must match actual charging; automatic phase switching is not
supported. This is nominal-voltage scheduling, not household load balancing.
Existing charger/circuit protections remain responsible for electrical safety.

Missing, non-finite, out-of-range SOC/target, disconnected/unknown vehicle state,
missing control scripts/services, or invalid selected charger telemetry block
start/current commands. Target reached, no charging demand or invalid inputs
pause a session previously started by this runtime. With control enabled, charger-reported `charging` is also paused when the
planner does not permit charging, even if Easee started automatically on plug-in
or Home Assistant has restarted. This requires valid SOC/target and a confirmed
connected vehicle, plus an available pause script/service. A start failure
triggers a best-effort stop because the command may have reached the charger.
Failures are logged and retried on a later source update or minute tick.
Commands run serially and unchanged requests are deduplicated. Inputs are checked
again after setting current before starting.

**Disabling control is an absolute no-command gate**, including stop commands.
Pause first if needed, then disable. Unloading/restarting Home Assistant cancels
pending work and forgets session ownership; it cannot guarantee a physical stop
when Home Assistant, the network, or Easee Cloud is unavailable. Changing tracked
telemetry selections reloads the integration and also resets ownership.
Once valid sources recover, unwanted charger-reported charging is reconciled
on the next source update or minute tick.
Configure charger-side safeguards separately. Do not run competing charging
automations or Easee schedules alongside this controller. Selected scripts must
be short, synchronous service wrappers without delays, queues or
`continue_on_error`. Service completion acknowledges a request, not physical
charging; check actual charger telemetry during commissioning.

### Easee setup

The maintained [Easee integration services](https://github.com/nordicopen/easee_hass/blob/master/custom_components/easee/services.yaml)
provide `easee.action_command` (`resume` / `pause`) and
`easee.set_charger_dynamic_limit` (`current`, optional `time_to_live`).
The current upstream integration has no native number platform for this limit.
Home Assistant [script actions](https://www.home-assistant.io/integrations/script/)
let us select existing services without hard-coding charger-specific fields.

Copy `docs/easee-control-scripts.yaml` into `scripts.yaml`, replace the device ID,
reload scripts, and select these three script entities in Configure. Use a real
connected binary sensor, or a template derived from your verified Easee status
values that becomes unavailable when its source is unavailable. Do not treat
unknown status as connected. Keep control disabled until mappings are verified.

Tests use an Easee-named script adapter with mocked Home Assistant services;
no real Easee charger or live Home Assistant instance was available for hardware
validation. Run `python -m unittest discover -s tests -v` for control contracts.
For commissioning, observe a low-current start, waiting-slot pause, deadline
start, SOC loss, disconnected vehicle and target reached, then disable control.


## Available-price-horizon smart charging (v0.6.4)

The rolling smart charging mode now selects the cheapest intervals from **all
future prices currently published** by the configured provider, rather than
only the next 24 hours. There is no maximum waiting time. The duration is
based on the energy needed to reach target SOC; the old `cheap_hours` setting
is retained for compatibility but is not used as a charging-duration cap in
this mode. A complete, gap-free price horizon is required before a smart plan
is activated. When new prices arrive the plan is recalculated.

Departure-based planning remains limited by departure minus the safety margin.
`Charge now` remains immediate. Charger safety controls are unchanged.

## Departure recovery and monitoring (v0.6.6)

In Smart charge with departure, the planner keeps the most recent complete
price forecast in memory for the same price source and ready time. If an
update is unavailable, has gaps or contains overlapping intervals, the
planner uses that forecast for the remaining window. It still recalculates
from the current SOC, time, target and charging settings. The plan attribute
`using_saved_prices` identifies this fallback. A complete new forecast
can move charging to cheaper slots. Reloading or restarting clears the cache.

Before the first complete forecast, Smart charge waits for prices until
the latest safe start. Both departure modes can then request charging
without prices. A valid SOC and all charger control checks remain required.
The mode without departure does not use this fallback.

The **Departure charge target at risk** problem binary sensor can trigger
a Home Assistant notification automation. Its `reason` attribute reports:

- `soc_unavailable` or `insufficient_time` when SOC is missing or even the
  configured charging rate cannot reach the target by departure.
- `no_power` or `power_unavailable` after five minutes without positive
  readings from a configured power sensor during a continuous request.
- `low_power` if, after five minutes of requesting charge, the latest measured
  rate would miss departure even if sustained until then.
- `no_soc_progress` after at least 15 minutes without a SOC increase during
  a request (longer if two percentage points normally take longer).

These warnings are advisory. They do not override the charger or send push
notifications on their own. Monitor the control status for blocked commands.

## Calculated battery SOH / Berekende SOH (v0.7.0)

Configure vehicle SOC, a connected binary sensor, and cumulative **session**
energy from the charger. For scheduled charging, also configure measured
charger power (preferred) or status so stops can be detected before the
vehicle sleeps. No charger control is required.

- The sensor uses the selected SOC source, even after an options change.
  It starts measuring on positive power, charging status or, if neither is
  available, a rise in session energy between fresh readings.
- At zero power or a recognized stopped status, a valid estimate is saved.
  Late meter readings can update it. After a pause, charging continues from
  the original baseline and replaces the same sample. Disconnect closes
  the session. With energy alone, disconnect is the finalization signal.
- SOC and energy reports older than 15 minutes are treated as missing.
  Waiting before charging and sleeping during a detected pause are allowed.
  Missing data during active charging, falling SOC or a counter reset can
  invalidate the remaining session. A previously saved stop is retained.
- The last 20 valid capacities are stored locally. In-progress baselines
  are not restored. If a stop was already counted before a restart, a
  disconnect is required before another sample can be recorded. Changing
  sources, reference capacity or efficiency clears incompatible history.

For at least 30 percentage points of SOC gain, estimated usable kWh equals
the increase in metered kWh times configured efficiency (%) divided by the
SOC gain in percentage points. Values outside 40–120% of the configured
original usable capacity are discarded. Example: 11.5 kWh at 92% for a
40-point gain gives 26.45 kWh, or 94.5% of a 28 kWh reference.

The sensor is unavailable until three samples are accepted. It uses their
median capacity relative to the reference. Five or more samples with
relative spread at most 5% qualify as consistent. This measures repeatability,
not accuracy. Efficiency, auxiliary loads and SOC rounding affect estimates.
Attributes include sample count, spread, capacity, quality and last observation.
The estimate never changes charging decisions, limits or planning capacity.
