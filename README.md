AI disclosure: This project was developed with the assistance of AI tools (Claude Opus 5.5, Claude Opus 5.6).

<!-- ha-marketplace:exclude-start -->
<img src="images/icon.png" alt="" width="80" align="right">
<!-- ha-marketplace:exclude-end -->

# Trailwatch

Home Assistant integration for Tactacam Reveal trail cameras. It archives your photos and
videos at home, recognizes the animals in them, and alerts your phone only when there is
something to see.

![The Trail cameras page, a download, and the review card on a phone](images/screenshots.webp)

> **Unofficial**, and not affiliated with Tactacam. It uses the Reveal web portal's private
> API, which can change at any time. Tested on my own Home Assistant with two Reveal Pro 4
> and an iPhone: new photos, animal recognition, alerts, videos and downloads all work.
> Version 1.1 is still new (December 2026). Not tested: other camera models, Raspberry Pi and
> Android ([details](docs/guide.md#tested-with)). The code hasn't had an independent review.

## What you get

- **Trail cameras page**: all photos and videos by day, with filters. Zoom, play, correct a
  label, or download one, a whole day or many at once as a zip.
- **Animal recognition** with Google's SpeciesNet, inside Home Assistant: free, without a
  server, and without sending photos to anyone. If you like, a paid AI service (an AI Task)
  gets those it is unsure about.
- **Phone alerts** for real sightings only, with rules per animal and camera.
- **Videos** with one tap, or automatically for the animals you choose (off at first).
- **Review card** for photos nobody was sure about, sensors for battery, signal and last
  sighting, and events for automations.

<!-- ha-marketplace:exclude-start -->
## Install

[![Open Trailwatch in the Home Assistant Marketplace or HACS](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=corgicommander&repository=ha-trailwatch&category=integration)

The button opens Trailwatch in Home Assistant's Marketplace or HACS (before version 2026.11)
and offers to add it as a custom repository, for which you need a GitHub account. Download
it there, and restart if you are asked to. Or copy `custom_components/tactacam_reveal` to
`config/custom_components/` and restart.
<!-- ha-marketplace:exclude-end -->

## Set up

Needs Home Assistant 2026.9 or newer and a Reveal account. The animal recognition needs a
64-bit computer with about 1.4 GB of free memory, or 2.6 GB on Intel, AMD and Raspberry Pi 4
([slower with less](docs/guide.md#what-the-built-in-model-needs)).

[![Start setting up Trailwatch](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=tactacam_reveal)

1. **Settings → Devices & services → Add integration → Trailwatch**: sign in with your
   Reveal account. The animal recognition downloads 500 MB once and is ready within minutes.
2. **Configure → Phone notifications**: choose a phone with the Home Assistant app.
3. Open **Trail cameras** in the sidebar. Once the recognition is ready, **Sort now** sorts
   what Reveal already had.

## Good to know

- Reveal sends one video at a time, and each costs camera battery.
- How far back older photos can be fetched is up to Reveal.
- Coming from 1.0? Your classifier server stays in use until you choose **Built-in wildlife
  model** under **Configure → Classification**.

[Guide](docs/guide.md) · [Changelog](CHANGELOG.md) · [Credits and licenses](NOTICE.md) · [MIT](LICENSE)
