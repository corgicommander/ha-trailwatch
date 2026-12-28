<img src="images/icon.png" alt="" width="96" align="right">

# Trailwatch

A Home Assistant integration for **Tactacam Reveal** cellular trail cameras. It keeps
a local archive of your photos and videos, sorts them by what is in them (deer, turkey,
person, empty frame, …), sends phone alerts only for real sightings, and has a page of
its own to look through everything and download it.

Everything is in this one integration. The wildlife model that recognizes the animals
(Google SpeciesNet) runs inside Home Assistant: no second computer, no server and no
AI subscription are needed.

> **Unofficial.** Trailwatch is not affiliated with, endorsed by or supported by
> Tactacam. It signs in to your Reveal account the same way the Reveal web portal
> does and uses that portal's private web API, which Tactacam can change at any
> time. Use it with your own account only. "Tactacam" and "Reveal" are trademarks
> of their owners and are used here only to say which cameras this works with.

## Features

- **Trail cameras page** in the sidebar: all photos and videos by day, with filters for
  the animal, videos, the camera and the days. Open one to zoom, play its video, correct
  its label, or save it. Select many, a whole day or everything of a period, and download
  them together.
- **Built-in wildlife model**: decides most photos for free and at home. An optional
  AI Task entity (for example Claude or OpenAI) gets the ones it is not sure about, and
  an optional stronger one gives a second opinion.
- **Phone alerts** for real sightings only, with lists of animals to leave out, rules
  per camera, and a pause between alerts for the same animal. Tapping an alert opens
  the photo, where you can save it, ask for its video or correct its label.
- **Videos**: Reveal uploads a video only when it is requested. Trailwatch can request
  them automatically for the animals you choose, one at a time as Reveal requires. It
  stores each one with its photo and looks through it as well.
- **Review card** ("Trailwatch Review") for your dashboard, to sort the photos nobody
  was sure about: one tap per photo, with undo.
- **Entities** per camera (battery, signal, last sighting with photo, sightings today)
  and for the account (progress, photos to review, video requests, usage and estimated
  AI cost).

## Requirements

- Home Assistant **2026.9** or newer.
- A Tactacam Reveal account with at least one camera.
- For the built-in model: a 64-bit computer with **free memory** while it looks at
  photos: about 1.4 GB on Apple Silicon and Raspberry Pi 5, and 2.6 GB on Intel, AMD and
  older ARM processors such as the Raspberry Pi 4. With less it works more slowly, down
  to 0.8 and 1.5 GB. Set-up needs 1.4 GB of disk space, of which it keeps 0.4 GB.
- For phone alerts: the Home Assistant Companion app.

## Installation

1. In HACS, open ⋮ → **Custom repositories** and add
   `https://github.com/corgicommander/ha-trailwatch` as type **Integration**.
2. Install **Trailwatch** and restart Home Assistant.
3. Open **Settings → Devices & services → Add integration → Trailwatch**. Sign in with
   your Reveal email and password, then choose who looks at the photos. The built-in
   model is already selected.
4. For alerts, choose your phone under **Configure → Phone notifications**.

Without HACS, copy `custom_components/tactacam_reveal` into the `custom_components`
folder of your Home Assistant configuration and restart.

What happens then:

- The photos that Reveal already has are archived without alerts. The **Trail cameras**
  page offers to sort them.
- The built-in model downloads about 500 MB once and prepares itself, which takes a few
  minutes. New photos wait until it is ready.

### Coming from 1.0

Nothing changes by itself: an installation with a classifier server keeps using it. To
switch, open **Configure → Classification** and choose **Built-in wildlife model**. When
it works, you can turn the server off. The [changelog](CHANGELOG.md) lists what else is
different.

## Finding and downloading photos and videos

Open **Trail cameras** in the sidebar.

- **Filters** at the top: the animal (or photos that need review, empty ones, reference
  photos, or everything), only those with videos, the camera, and the days (today, the
  last 7 or 30 days, or from one date to another).
- **Open a photo** to see it large. Tap it to zoom in, swipe or use the arrow keys for
  the next one, and use **Save photo**, **Save video** or **Get video** below it.
- **Download several**: tap **Select** (or hold a photo), then tap photos, **Select day**
  or **All**, and then **Download**. For a week or a month, choose the days first and then
  **All**. Several files arrive as one zip file with readable
  names. In the browser of a phone, such as Safari, up to 30 files (150 MB) go to the
  share sheet instead, where **Save Images** puts them in your photo library. The Home
  Assistant app has no share sheet for several files, so there it is always a zip file.

The files themselves are in Home Assistant's media folder, under
`tactacam_reveal/<camera>/<category>/`. You can also browse them under **Media → Tactacam
Reveal**.

## Who looks at the photos

| | Built-in model | Classifier server | AI Task only |
|---|---|---|---|
| Set-up | Nothing | Run a program on another computer | An AI provider's integration |
| Cost | Free | Free | Paid for every photo and video |
| Photos leave your home | No | No | Yes, to the AI provider |
| Videos | Six frames of each | Six frames of each | One frame of each |

The first two can be combined with an **AI Task** entity, which then only gets what the
local model is not sure about. It has to be able to look at images.

The **classifier server** is the separate
[camera-trap-classifier](https://github.com/corgicommander/camera-trap-classifier). It
uses the same models as the built-in one, and is there for computers too small for it.

Set the **country**, and in the United States the **state**: the model then rules out
animals that do not live there.

### How the built-in model works

SpeciesNet needs PyTorch, which cannot be installed on Home Assistant OS. Trailwatch
downloads the two official networks (MegaDetector v5a from GitHub, SpeciesNet v4.0.3a
from Kaggle, no account needed) and converts them for
[ncnn](https://github.com/Tencent/ncnn), a small library that does run there. In a
comparison with Google's own program on 136 photos, 174 of 180 animals, people and
vehicles got exactly the same answer, and the other six only a more or less precise name.
A photo takes about 3 seconds on a four-core Intel or AMD computer.

They run in a helper process that starts when there is a photo, gives way to everything
else on the computer, and ends two minutes after the last one, so it uses no memory the
rest of the time. The **Built-in model** sensor shows its state. The files are in Home
Assistant's cache folder and not part of backups; if they are missing or damaged, they
are fetched again. They are deleted in the night after you choose another classifier, and
together with the integration.

### Helping the AI with a tricky scene

Use a photo of the empty scene as a **Reference** (the review card has a button for it).
The AI compares new photos with the two newest ones. Notes such as "the round grey rock
is not a turtle" go into **Configure → Per-camera settings**.

## Settings

Open the integration and choose **Configure**:

| Page | What it controls |
|---|---|
| **Downloads & storage** | How often to look for new photos, whether to download photos and videos, automatic video requests (a second page asks for which animals; blank means all that Reveal keeps up with), and after how many days empty photos are deleted. |
| **Classification** | Who looks at the photos, country and state, the confidence needed, the AI Task entities and instructions for them, and other names for animals (for example `woodchuck=groundhog`). |
| **Phone notifications** | Which phones get alerts, the pause between alerts for the same animal, and lists of animals to never or only notify for. `bird` means all birds except turkeys. |
| **Per-camera settings** | Turn sorting or alerts off for a camera, and lists and scene notes of its own. |

To change your Reveal password, use ⋮ → **Reconfigure** on the integration's page. If
Reveal no longer accepts the saved one, Home Assistant asks for the new one.

## Review card

Add **Trailwatch Review** from the dashboard card picker, or:

```yaml
type: custom:tactacam-review-card
```

It shows the next photo nobody was sure about and what the classifier made of it. Tap a
label to sort it; **Undo** takes that back. On a computer, click the card once; then the
arrow keys go back and forth and `E` means empty.

## Videos

Reveal cameras record a short video but upload only a photo (its file name contains
`-V-`). The video is uploaded when it is requested: in the Reveal app, with **Get video**
in Trailwatch, or automatically. Reveal handles **one request at a time**, so Trailwatch
keeps a queue and sends the next one when the video has arrived, or after an hour. What
you ask for yourself goes first. Of the automatic requests the newest 20 wait, for up to
6 hours, so on a busy day not every video arrives. Uploading videos uses camera battery.

## Good to know

- **Late photos**: photos taken more than a day ago are sorted, but cause no alert. If a
  camera never causes alerts, check its clock in the Reveal app.
- **When something is down**: photos that nobody could look at wait and are tried again
  for about 17 hours. Then they go to **Needs review**, and **Sort now** tries them again.
- **Older photos**: how far back Reveal's private API goes is not documented. If it
  gives none beyond the newest 100 per camera, only those can be archived.
- **Sorted by hand stays**: a label you chose is never changed by the classifier. Version
  1.0 did not record who sorted a photo. Its labels are not replaced either, but a video
  that arrives now can add an animal to them.
- **Alerts on iPhone**: long-press an alert to see the photo. If it never appears, set
  iOS Settings → Notifications → Home Assistant → Show Previews to Always, and turn off
  Low Data Mode and Low Power Mode.

## Actions and events

| Action | Purpose |
|---|---|
| `tactacam_reveal.classify_media` | Classify one archived photo, and sort it if you like. |
| `tactacam_reveal.classify_archive` | Classify what is not sorted yet, photos and videos, optionally by camera and date. With `include_sorted`, also those sorted before, except by hand; with `include_by_hand`, all of them. |
| `tactacam_reveal.sort_media`, `relabel` | Move a photo and its video to another label. |
| `tactacam_reveal.set_reference` | Use a photo as the camera's empty scene. |

| Event | When |
|---|---|
| `tactacam_reveal_new_media` | A photo or video was archived. |
| `tactacam_reveal_media_classified` | A new photo or video was looked at (not those of a `classify_archive` run). The event has the `category`, `labels`, `subject`, `reason`, `source` (`local`, `ai`, or `none` if nobody could decide), the time it was `taken`, whether it is worth an alert (`notify`, and `suppressed` with the reason if not), and an `image_url` that works for 7 days without signing in. |

## Privacy

Your Reveal email and password are stored in Home Assistant, as with every integration.
Photos stay in your media folder. Only if you choose an AI Task entity are photos sent
to its provider: those the local model is not sure about, or all without one. The
diagnostics download leaves out your account, camera names, notes and phones. Home
Assistant keeps the events above in its history, including the `image_url`; to avoid that,
exclude them in the settings of its
[recorder](https://www.home-assistant.io/integrations/recorder/#exclude).

## Tested with

Version 1.0 has been in use on **one setup**: 2 × Tactacam Reveal **Pro 4** with the Pro
plan, Home Assistant OS in a virtual machine on an Apple Silicon Mac, the Companion app
on an iPhone, and Claude as the AI Task, in the United States.

Version 1.1 was tested with automatic tests, in the official Home Assistant container and
in a browser, with a stand-in for the Reveal service. It has **not been used with real
cameras yet**. Other camera models, Raspberry Pi and Android are untested. Reports are
welcome.

## How this was made

Trailwatch was written by **[Claude Code](https://claude.com/claude-code)**
(Anthropic's AI coding agent) working with the repository owner. Read the code before
relying on it, and please report anything that does not work.

To run the tests, with Python 3.14:

```bash
pip install -r requirements_test.txt
pytest
```

## License

MIT, see [LICENSE](LICENSE). The decision rules in `speciesnet/ensemble.py` are rewritten
from [SpeciesNet](https://github.com/google/cameratrapai) (Apache License 2.0), and the
icons in the pages are [Material Design Icons](https://pictogrammers.com) (Apache License
2.0). The model files are downloaded from their authors:
[MegaDetector](https://github.com/agentmorris/MegaDetector) and
[SpeciesNet](https://www.kaggle.com/models/google/speciesnet).
