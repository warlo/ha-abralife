# Testing guide

How to check that the integration works with your Abra home, before or
after installing it. Do the steps in order: each one catches a different kind
of problem, and the early ones are quicker to sort out.

| Step | What it proves | Time |
| --- | --- | --- |
| [1. Probe script](#1-check-your-account-with-the-probe-script) | Your account can sign in and read data through the API | 5 min |
| [2. Local Home Assistant](#2-run-a-throwaway-home-assistant) | The integration sets up and creates the right devices | 10 min |
| [3. Checklist](#3-test-checklist) | Values, updates, control and staying signed in | 15 min, then wait |
| [4. Your real Home Assistant](#4-install-on-your-real-home-assistant) | It works when installed through HACS | 5 min |

You need [git](https://git-scm.com/), and Python 3.12 or newer or
[Docker](https://www.docker.com/products/docker-desktop/). Step 2 needs
Docker.

```sh
git clone https://github.com/warlo/hass-abralife.git
cd hass-abralife
```

## 1. Check your account with the probe script

The probe signs in exactly like the integration does, without Home Assistant.

```sh
python3 -m venv .venv
.venv/bin/pip install aiohttp
.venv/bin/python scripts/abra_probe.py --dump abra-dump.json
```

Or with Docker instead of a local Python:

```sh
docker run --rm -it -v "$PWD":/work -w /work python:3.14-slim \
  sh -c "pip install -q aiohttp && python scripts/abra_probe.py --dump abra-dump.json"
```

Enter your Abra e-mail and password (and a code, if you use two-factor
authentication). The password is not shown or stored. You should see
something like:

```text
1. Signing in...
   OK. Signed in as y***@example.com.

2. Refreshing the token (Home Assistant does this every hour)...
   OK.

3. Loading homes, hubs and devices...
   OK. 1 home(s).

   Home 1 (HOUSE)
     Hub 'Linkbox+ WiFi'  connected=True  water guard=NORMAL
       - 'Main water valve'  type=WATER_VALVE  area=Utility room
           IsConnected: isConnected=True, reportedAt=2026-...
           OpenPercent: openPercent=100.0  (controllable)
       - 'Kitchen sink'  type=WATER_LEAK_DETECTOR  area=Kitchen
           Alarm: alarm=NO_ALARM, snoozed=False
           Temperature: temperature=16.0
           ...
     Alarms: 3
       - WaterAlarm: state=CLEARED triggered=None

All checks passed. The Home Assistant integration should work with this account.
```

**If it fails:**

| Output | Meaning |
| --- | --- |
| Step 1 says `FAILED: Incorrect username or password` | Check the details in the Abra app. If they work there, [open an issue](https://github.com/warlo/hass-abralife/issues) with the output. |
| Step 2 says `FAILED` | Sign-in works, but staying signed in doesn't. Please open an issue with the output. |
| Step 3 says `FAILED: the API refused this account` | The account signs in, but Abra's API returns no data for it. |
| A warning that Abra rejected the extended query | It still works, using a simpler query. Please open an issue so the query can be updated. |

**Look at the device list.** This is what Home Assistant will see. Compare it
with the Abra app and note anything wrong or missing.

The output masks your e-mail and leaves out home names, so you can paste it
in an issue. `abra-dump.json` is a fuller copy with serial numbers, MAC
addresses, e-mail and home names removed. Device and room names are kept, so
look through it before you share it.

## 2. Run a throwaway Home Assistant

`docker-compose.yml` starts the latest Home Assistant with this integration
mounted and debug logging on. It does not touch any other Home Assistant.

```sh
docker compose up -d
```

1. Open <http://localhost:8123> (the first start takes a minute).
2. Create a user. Any name and password; it only exists on your machine.
3. Go to **Settings > Devices & services > Add integration** and search for
   **Abra**. If it isn't listed, refresh the page once.
4. Sign in with your Abra account.

Follow the log in another terminal:

```sh
docker compose logs -f | grep -i abra
```

After changing the code, restart to load it:

```sh
docker compose restart
```

## 3. Test checklist

Tick these off in the local (or your real) Home Assistant.

### Read-only (control is off)

- [ ] **Devices:** Settings > Devices & services > Abra lists your homes, hubs
      and devices. Each device is in the right room (area).
- [ ] **Values:** compare a few devices with the Abra app: temperature,
      humidity, battery, valve open or closed.
- [ ] **Updates:** change something in the Abra app. It should change in Home
      Assistant within about a minute (the default update interval).
- [ ] **Alarms:** your home's device shows *Water alarm* as *Dry*, *Fire
      alarm* as *Clear* and *Security alarm* as *Safe* when nothing is wrong.
- [ ] **Control is blocked:** try to change something. You get "Device control
      is turned off..." and nothing changes.

### Control (turn it on first)

Abra > **Configure** > turn on **Allow controlling devices** > Submit.

- [ ] **Something harmless first**, such as a light or a plug, if you have one.
      Turn it on and off and check the device and the Abra app.
- [ ] **Thermostat:** change the target by 0.5 °C and check the Abra app.
- [ ] **Water valve**, only when you can be without water for a minute: close
      it, check the Abra app, open it again.
- [ ] **EV charger:** stop and start charging, change the charging current.

### Staying signed in

- [ ] **Restart:** restart Home Assistant. Abra loads again without asking for
      the password.
- [ ] **Token refresh:** leave it running for more than an hour. Values keep
      updating and there's no sign-in notification.
- [ ] **Long run:** keep it running for a few weeks. How long a login lasts is
      set by Abra; if Home Assistant asks you to sign in again, note after how
      many days and open an issue.

### Diagnostics

- [ ] Abra > ⋮ > **Download diagnostics** gives a JSON file without your
      e-mail, tokens, serial numbers or home name in it.

### Clean up the local Home Assistant

```sh
docker compose down
rm -rf .ha-config
```

## 4. Install on your real Home Assistant

1. HACS > ⋮ > **Custom repositories** > `https://github.com/warlo/hass-abralife`,
   type **Integration** > **Add**.
2. Search for **Abra** > **Download** > restart Home Assistant.
3. Settings > Devices & services > Add integration > **Abra**.

HACS installs releases (and the latest version of the main branch). To try
changes that aren't released yet, copy `custom_components/abralife` into the
`custom_components` folder of your Home Assistant configuration and restart.

## 5. Reporting a problem

[Open an issue](https://github.com/warlo/hass-abralife/issues/new/choose)
with:

1. What you did, what you expected, and what happened.
2. The diagnostics file (step 3), or the probe output.
3. The log lines around the problem (`docker compose logs | grep -i abra`
   for the local Home Assistant).

Look through logs before posting them, and remove anything personal.

## 6. Run the automated tests

The tests cover sign-in (including a check against an independent Cognito
SRP implementation), the API client, the config flow, every entity type,
commands and error handling. They run in Docker, so you don't need a local
Python setup:

```sh
docker run --rm -v "$PWD":/work -w /work python:3.14-slim sh -c \
  "pip install -q -r requirements_test.txt && ruff format --check . && ruff check . && pytest -q"
```

The same tests against the oldest supported Home Assistant (2025.3). Some of
its dependencies are compiled during install, hence the `gcc`:

```sh
docker run --rm -v "$PWD":/work -w /work python:3.13-slim sh -c \
  "apt-get update -qq && apt-get install -y -qq gcc && pip install -q -r requirements_test_min.txt && pytest -q"
```

Check the GraphQL queries against Abra's latest published schema:

```sh
docker run --rm -v "$PWD":/work -w /work python:3.14-slim sh -c \
  "pip install -q graphql-core aiohttp && python scripts/validate_graphql.py"
```

GitHub Actions runs all of this, plus Home Assistant's `hassfest` and the
HACS validator, on pushes to `main`, on pull requests and once a week.
