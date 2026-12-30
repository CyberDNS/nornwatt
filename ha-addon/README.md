<!--
  Template of the README shown on the Nornwatt add-on page in Home Assistant.

  scripts/addon_readme.py turns it into <add-on folder>/README.md of each channel
  in CyberDNS/hassio-addons-repository: sync-hassio-addons.yml for dev (every build
  of a release branch) and edge (every release), the "Promote to prod" workflow there for prod.
  Edit it here, never in the add-on repository: the next sync overwrites it.

  {{about}} is the user part of the repository's README.md (everything above
  "How it is built", without "Start in three steps", which "Getting started"
  below covers for the add-on), with relative links made absolute.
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

## Release channels

| Add-on          | Stability        | Updated                                       |
| --------------- | ---------------- | --------------------------------------------- |
| Nornwatt (dev)  | Trial / unstable | with every build of the next version on trial |
| Nornwatt (edge) | Pre-release      | on every published release                    |
| Nornwatt        | Stable           | when a release is promoted after edge         |

Each channel is a separate add-on with its own configuration and data. To switch
channels without starting over, export the installation under **Settings → Backup &
move**, stop that add-on, and import the file in the other one
([Switching channels](https://nornwatt.com/docs/getting-started/switching-channels/)).

## Issues

Please open issues on the [Nornwatt project page](https://github.com/CyberDNS/nornwatt/issues).  
Do **not** open issues on this add-on repository.

[aarch64-shield]: https://img.shields.io/badge/aarch64-yes-green.svg
[amd64-shield]: https://img.shields.io/badge/amd64-yes-green.svg
