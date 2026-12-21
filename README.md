<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="branding/nornwatt-logo-on-dark.svg">
    <img alt="Nornwatt" src="branding/nornwatt-logo-on-light.svg" height="64">
  </picture>
</p>

<p align="center">
  Open-source, vendor-neutral energy management for your home.<br>
  Plans your battery, car and heating around solar, prices and your household, and controls them.
</p>

<p align="center">
  <a href="https://nornwatt.com"><b>nornwatt.com</b></a> ·
  <a href="https://nornwatt.com/docs/getting-started/installation/">Install</a> ·
  <a href="https://nornwatt.com/docs/">Documentation</a> ·
  <a href="https://nornwatt.com/docs/devices/">Supported devices</a>
</p>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/home-dark.png">
  <img alt="The Nornwatt home page: live power flow, today's figures and savings, batteries and cars" src="docs/images/home-light.png">
</picture>

## What it does

Nornwatt is an energy manager for a home with solar panels, a battery, an electric car, a heat pump or other large
loads. It plans when each of them should run and, if you let it, controls them. It runs on your own hardware next to
Home Assistant and is not tied to any brand: no account, no cloud service, no subscription.

- **Plans ahead.** Nornwatt measures your meter, solar, batteries and chargers and forecasts prices, solar and
  consumption. Every 15 minutes an optimizer plans the coming hours and days from that: when to charge or discharge
  the battery, charge the car, run the heater or the cooler.
- **Controls your devices, or only watches.** Each device starts in observe mode and is handed over when you are
  ready. If Nornwatt stops, every device goes back to its own logic.
- **Works with what you have.** Anything Home Assistant can read or command, plus direct support for
  [SMA and Zendure batteries](https://nornwatt.com/docs/devices/batteries/),
  [openWB and OCPP chargers](https://nornwatt.com/docs/devices/chargers/),
  [Tasmota and Tibber Pulse meters](https://nornwatt.com/docs/devices/meters/),
  [Tibber and ENTSO-E prices](https://nornwatt.com/docs/tariffs/) and
  [Forecast.Solar](https://nornwatt.com/docs/forecasts/). All of it: [supported devices](https://nornwatt.com/docs/devices/).
- **Learns your house.** Consumption from Home Assistant's history, thermal models of heating and cooling, the real
  efficiency of each battery: the forecasts come from your own house.
- **Shows what it saves** against a simulated house without planning, on the same consumption, solar production and
  prices, in the app and as Home Assistant sensors.
- **Explains itself.** Every slot of the plan carries a reason per device: why it charges, discharges or holds.

## What you need

- **Home Assistant**, to run Nornwatt as an add-on. Nornwatt can also run as a container next to a Home Assistant on
  another machine.
- **A meter at the grid connection** that Nornwatt can read. This is the first device you add.
- **A tariff**: a dynamic one (Tibber, or any European day-ahead price through ENTSO-E) or fixed prices.
- For the Nornwatt entities in Home Assistant (savings, prices, the cars' weekly plans): an **MQTT broker**.

## Start in three steps

1. Add the add-on repository `https://github.com/CyberDNS/hassio-addons-repository` to Home Assistant.
2. Install **Nornwatt** and start it. No configuration file is needed.
3. Open **Nornwatt** in the sidebar and add your grid meter, then your tariff.

Step by step, also for a container: [Installation](https://nornwatt.com/docs/getting-started/installation/).

## The name

In Norse myth three **Norns** sit at the well beneath the world tree and spin the threads of fate: **Urd**, what
has been, **Verdandi**, what is coming to be, and **Skuld**, what shall be. Nornwatt looks at the energy in your
home in the same three ways and brings them together into one plan. That is what the logo shows: three threads
running into one bolt.

## How it is built

This repository is the source code of Nornwatt. To install and use it, go to [nornwatt.com](https://nornwatt.com).

| Part | Technology |
|---|---|
| Core | Python 3.14, `asyncio`, Pydantic. One process: a polling loop, a planner and a control loop. |
| Optimizer | A mixed-integer linear program (PuLP with the HiGHS solver) over the coming hours and days |
| Devices, tariffs, forecasts | Plugins in `src/nornwatt/plugins/`, each with a schema that also drives the config UI; presets for Home Assistant integrations in `src/nornwatt/presets/` |
| Web UI and API | FastAPI serving a Vue 3 app (Vite, Tailwind CSS, Plotly), a REST API and a read-only MCP endpoint |
| Storage | SQLite for history, plans and learned models. The configuration is one `config.yaml`. |
| Home Assistant | REST and websocket API for reading and commanding, MQTT discovery for Nornwatt's own entities |
| Delivery | A container image, published as a Home Assistant add-on through [CyberDNS/hassio-addons-repository](https://github.com/CyberDNS/hassio-addons-repository) |

More: [VISION.md](VISION.md) · [ARCHITECTURE.md](ARCHITECTURE.md) · [DOMAIN_MODEL.md](DOMAIN_MODEL.md) ·
[ROADMAP.md](ROADMAP.md) · [RELEASE.md](RELEASE.md)

## Development

```bash
uv sync --extra dev
uv run pytest
```

Running the tests and building the web UI: [docs/development.md](docs/development.md). The website and user
documentation are in [CyberDNS/nornwatt.com](https://github.com/CyberDNS/nornwatt.com).

## Support

- **Something doesn't work?** Open a [problem report](https://github.com/CyberDNS/nornwatt/issues/new?template=bug_report.yml).
- **Your device isn't supported yet?** Open a [device request](https://github.com/CyberDNS/nornwatt/issues/new?template=device_request.yml).
- **Questions and ideas:** [GitHub Discussions](https://github.com/CyberDNS/nornwatt/discussions).

Please don't post passwords, tokens or IP addresses in issues: they are public.

## License

Nornwatt is licensed under the [Apache License 2.0](LICENSE).

The name "Nornwatt" and the logo (see [branding](branding/)) are not covered by that
license. You may use them to refer to this project; a fork or a product built on Nornwatt
needs its own name and logo.
