# Abra (Abralife) for Home Assistant

[![HACS Custom](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://hacs.xyz/docs/faq/custom_repositories)
[![Validate](https://github.com/warlo/hass-abralife/actions/workflows/validate.yml/badge.svg)](https://github.com/warlo/hass-abralife/actions/workflows/validate.yml)
[![Tests](https://github.com/warlo/hass-abralife/actions/workflows/tests.yml/badge.svg)](https://github.com/warlo/hass-abralife/actions/workflows/tests.yml)

Bring your [Abra](https://abralife.com) smart home into Home Assistant,
including **Abra Waterguard** leak protection: the main water valve, Waterguard
water sensors and sensor tape. Smoke detectors, thermostats, lights, plugs,
locks, EV chargers and home alarms work too.

The integration signs in with your normal Abra account and talks to the same
cloud API as the Abra app. You don't need a separate bridge, Node.js or an API
key.

> This is an unofficial, community integration. It is not made or supported
> by Abra / Abralife.

## What you get

| In Abra | In Home Assistant |
| --- | --- |
| Waterguard main water valve | **Valve** you can open and close (shut off the water), plus *Valves connected* where reported |
| Waterguard water sensors and sensor tape | **Moisture** alarm, plus temperature, humidity, battery and *Sensor cable* |
| Waterguard status on the hub | *Water guard mode* and *Water guard warning* |
| Smoke and other detectors | **Alarm** binary sensor (smoke or safety) |
| Temperature, humidity, CO₂, VOC, air quality | **Sensors** with history and statistics |
| Battery level and low-battery warning | *Battery* sensor and *Battery* binary sensor |
| Thermostats and heaters | **Climate** entity (target temperature, on/off if supported), *Heat* binary sensor |
| Lights | **Light** with on/off, brightness and colour where supported |
| Plugs, relays and switches | **Switch**, plus *Power* when the device reports it |
| Door locks | **Lock** |
| Blinds and other devices with a position | **Cover** |
| EV charger | *Charging* switch, *Charging current* slider, status, session energy, cost and start time |
| Motion sensors | *Last motion* timestamp |
| Hubs | *Connectivity*, *Water guard mode*, *Water guard warning*, *Last seen* |
| Home alarms (water, fire, security) | Binary sensor per alarm, a *Resolve* button, and *Armed* switch for security alarms |
| Most devices | *Connectivity*, *Last seen* and *Fault* (diagnostic), where the device reports them |

Devices are grouped by hub and home and get the room (area) they have in Abra.
If Abra says a value can't be changed, for example because of your role in a
shared home, it shows up as a read-only sensor instead of a control.

### Tested devices

Verified with a real Abra home:

- Linkbox+ WiFi hub with Waterguard
- Waterguard water valve (main shut-off)
- Waterguard Water Sensor
- Linkbox+ Sensortape
- Elko Smart Smoke Alarm (W599001)

Other device types follow Abra's published API and are covered by automated
tests, but haven't been tried on real hardware yet. If you have one, please
report how it works.

## Requirements

- Home Assistant 2025.3 or newer.
- An Abra account, the same one you use in the Abra app. Two-factor
  authentication (SMS, e-mail or authenticator app codes) is supported.

## Install

### With HACS (recommended)

[![Open your Home Assistant instance and open this repository in HACS.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=warlo&repository=hass-abralife&category=integration)

Or by hand:

1. In Home Assistant, open **HACS**.
2. Open the menu (⋮, top right) and choose **Custom repositories**.
3. Enter `https://github.com/warlo/hass-abralife`, choose type
   **Integration**, and select **Add**.
4. Search for **Abra** in HACS and select **Download**.
5. Restart Home Assistant.

### Manually

1. Download the latest
   [release](https://github.com/warlo/hass-abralife/releases).
2. Copy the `custom_components/abralife` folder into the `custom_components`
   folder of your Home Assistant configuration (create it if it doesn't exist).
3. Restart Home Assistant.

## Set up

[![Open your Home Assistant instance and start setting up Abra.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=abralife)

1. Go to **Settings > Devices & services > Add integration** and search for
   **Abra**.
2. Enter the e-mail and password you use in the Abra app.
3. If your account uses two-factor authentication, enter the code you receive.

Every home on the account is added with its hubs, devices and alarms (homes
with none of these are skipped). Devices you later add in Abra appear
automatically, and devices you remove from Abra are removed from Home
Assistant too.

## Options

Open **Settings > Devices & services > Abra > Configure**:

| Option | Default | What it does |
| --- | --- | --- |
| Update interval | 60 seconds | How often Home Assistant fetches data from Abra (30 to 3600 s). |
| Allow controlling devices | Off | Lets Home Assistant switch devices, open and close water valves, unlock locks, and resolve or arm alarms. |

Control is **off by default**, as Abra recommends. While it is off you can see
everything, but trying to change something shows an error that tells you
where to turn it on. Think before automating the water valve or locks.

## How it works

- **Sign-in:** Abra uses Amazon Cognito. The integration signs in with the same
  secure (SRP) method as the Abra app, so your password is never sent in clear
  text, and it is not stored. Home Assistant keeps your e-mail address (to
  fill in the sign-in form if you need to sign in again) and a *refresh
  token*.
- **Staying signed in:** the refresh token is used to get a new access token
  every hour. If Abra stops accepting it (how long it lasts is set by Abra),
  Home Assistant shows a notification asking you to sign in again.
- **Data:** every update interval, the integration reads your homes, hubs,
  devices and alarms from Abra's GraphQL API in one request (plus one per home
  for alarms).
- **Commands** are sent right away. Valves, switches, lights, thermostats and
  the like show the new state immediately and keep showing it until the
  device confirms it (or 2 minutes pass). Home Assistant checks again after 5,
  20 and 60 seconds.

## Troubleshooting

**"Wrong e-mail or password"**: check that you can sign in to the Abra app
with the same details.

**"Abra's API refused access for this account"**: sign-in worked, but the API
did not return data. Open an issue and include the log.

**A device or value is missing or wrong**: Abra supports many device types and
this integration has only been tested with some. Please open an
[issue](https://github.com/warlo/hass-abralife/issues) and attach the
diagnostics file: **Settings > Devices & services > Abra > ⋮ > Download
diagnostics**. Tokens, e-mail addresses, serial numbers and MAC addresses are
removed from that file.

**Debug logging**: **Settings > Devices & services > Abra > ⋮ > Enable debug
logging**, reproduce the problem, then disable it again to download the log.
Or add this to `configuration.yaml`:

```yaml
logger:
  logs:
    custom_components.abralife: debug
```

**Check your account outside Home Assistant**: see
[TESTING.md](https://github.com/warlo/hass-abralife/blob/main/TESTING.md#1-check-your-account-with-the-probe-script).

## Limitations

- **Cloud polling.** Changes made in the Abra app or by a device show up at the
  next update (60 s by default). Abra's API has live subscriptions, but they
  are not used yet.
- **Device coverage.** Entities are created from the data each device reports,
  using Abra's published API schema. Some device types have not been tested on
  real hardware yet; reports are welcome.
- **Unofficial API use.** Abra can change its API at any time. The integration
  falls back to the query Abra's own SDK uses if the server rejects the
  extended one, but larger changes may need an update.
- **Signing in again.** How long a login lasts is decided by Abra. If it
  expires, Home Assistant asks you to sign in again; your devices and their
  history stay.

## Development

Contributions are welcome. See
[TESTING.md](https://github.com/warlo/hass-abralife/blob/main/TESTING.md#6-run-the-automated-tests)
for running the tests.

## License

[MIT](https://github.com/warlo/hass-abralife/blob/main/LICENSE)
