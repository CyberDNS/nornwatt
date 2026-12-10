<!--
  Template of the README shown on the Nornwatt add-on page in Home Assistant.

  scripts/addon_readme.py turns it into <add-on folder>/README.md of each channel
  in CyberDNS/hassio-addons-repository: sync-hassio-addons.yml for dev (every push
  to main) and edge (every release), the "Promote to prod" workflow there for prod.
  Edit it here, never in the add-on repository: the next sync overwrites it.

  {{about}} is the logo, the screenshot and the "What it is" section of the
  repository's README.md, with relative links made absolute.
  {{name}}, {{slug}}, {{channel_note}}, {{channel_source}} are set per channel.
-->
# Home Assistant Add-on: {{name}}

{{channel_note}}

![Supports aarch64 Architecture][aarch64-shield] ![Supports amd64 Architecture][amd64-shield]

{{about}}

{{channel_source}}

## Getting started

1. Add this repository as a custom add-on repository in the Home Assistant UI:  
   **Settings → Add-ons → Add-on Store → ⋮ → Repositories → `https://github.com/CyberDNS/hassio-addons-repository`**
2. Install **{{name}}**.
3. Start the add-on and open it from the sidebar (**Nornwatt**, via Ingress).
   No `config.yaml` and no access token are needed: the add-on connects to this Home Assistant
   by itself and opens on a start page. Add your devices and tariff under **Settings**.

The full guide is at [nornwatt.com](https://nornwatt.com/docs/getting-started/installation/).

## Configuration

Everything can be configured in the web UI (**Settings**). It is stored in `config.yaml` (and `secrets.yaml`) in the add-on's configuration folder (`/addon_configs/<repository>_{{slug}}/`), which you can also edit by hand. A mistake in the file never stops the add-on: it starts anyway and lists the problems in the web UI, where they can be fixed. See the [Nornwatt documentation](https://nornwatt.com/docs/) for the full configuration reference.

## Moving from Energy Assistant

Nornwatt is the new name of Energy Assistant. Home Assistant treats it as a new add-on
(slug `{{slug}}` instead of `{{old_slug}}`), so its data does not move by itself:

1. Stop the old **Energy Assistant** add-on and install **{{name}}**.
2. Copy `config.yaml` and `secrets.yaml` from `/addon_configs/<repository>_{{old_slug}}/` to
   `/addon_configs/<repository>_{{slug}}/` (e.g. with the Samba or SSH add-on).
3. To keep the history, copy `energy-assistant.db` from the old add-on's data folder
   (`/data` inside the container, `/mnt/data/supervisor/addons/data/<repository>_{{old_slug}}/` on the host)
   into the new one. Nornwatt renames it to `nornwatt.db` on its first start.
4. Start Nornwatt. On its first connection to MQTT it removes the old Energy Assistant
   entities from Home Assistant; the new ones are named `…nornwatt…`. Update automations and
   dashboards that used `sensor.energy_assistant_…` entities.
5. Uninstall the old add-on.

## Release channels

| Add-on          | Stability          | Updated                                    |
| --------------- | ------------------ | ------------------------------------------ |
| Nornwatt (dev)  | Nightly / unstable | on every merge to `main`                   |
| Nornwatt (edge) | Pre-release        | on every published release                 |
| Nornwatt        | Stable             | when a release is promoted after edge      |

Each channel is a separate add-on with its own configuration and data. To switch
channels without starting over, export the installation under **Settings → Backup &
move**, stop that add-on, and import the file in the other one
([Switching channels](https://nornwatt.com/docs/getting-started/switching-channels/)).

## Issues

Please open issues on the [Nornwatt project page](https://github.com/CyberDNS/nornwatt/issues).  
Do **not** open issues on this add-on repository.

[aarch64-shield]: https://img.shields.io/badge/aarch64-yes-green.svg
[amd64-shield]: https://img.shields.io/badge/amd64-yes-green.svg
