# Trailwatch guide

The details behind the [README](../README.md).

## Finding and downloading photos and videos

Open **Trail cameras** in the sidebar.

- **Filters** at the top: the animal (or photos that need review, empty ones, reference
  photos, or everything), only those with videos, the camera, and the days (today, the
  last 7 or 30 days, or from one date to another).
- **Open a photo** to see it large. Tap it to zoom in, swipe or use the arrow keys for
  the next one, and use **Save photo**, **Save video** or **Get video** below it.
- **Download several**: tap **Select** (or hold a photo), then tap photos, **Select day**
  or **All**, and then **Download**. For a week or a month, choose the days first and then
  **All**. Several files arrive as one zip file with readable names, up to 5,000 files or
  4 GB at a time. In the browser of a phone, such as Safari, up to 30 files (150 MB) go to
  the share sheet instead, where **Save Images** puts them in your photo library. The Home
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
local model is not sure about, and everything new while the local model does not work. It
has to be able to look at images.

The **classifier server** is the separate
[camera-trap-classifier](https://github.com/corgicommander/camera-trap-classifier). It
uses the same models as the built-in one, and is there for computers too small for it.

Set the **country**, and in the United States the **state**: the model then rules out
animals that do not live there.

### How the built-in model works

SpeciesNet needs PyTorch, which cannot be installed on Home Assistant OS. Trailwatch
downloads the two official networks (MegaDetector v5a from GitHub, SpeciesNet v4.0.3a
from Kaggle, no account needed) and converts them for
[ncnn](https://github.com/Tencent/ncnn), a small library that does run there. On 788
archived photos from two cameras, it gave the same answer as Google's own program for 752.
Most of the others got a more or less precise name for the same animal. A photo takes about
1 second on an Apple Silicon Mac and 3 seconds on a four-core Intel or AMD computer.

They run in a helper process that starts when there is a photo, gives way to everything
else on the computer, and ends two minutes after the last one, so it uses no memory the
rest of the time. The **Built-in model** sensor shows its state. The files are in Home
Assistant's cache folder and not part of backups; if they are missing or damaged, they
are fetched again. They are deleted in the night after you choose another classifier, and
together with the integration.

### What the built-in model needs

A 64-bit computer with **free memory** while it looks at photos: about 1.4 GB on Apple
Silicon and Raspberry Pi 5, and 2.6 GB on Intel, AMD and older ARM processors such as the
Raspberry Pi 4. With less it works more slowly, down to 0.8 and 1.5 GB. Set-up needs 1.4 GB
of disk space, of which it keeps 0.4 GB. New photos wait until it is ready.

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
| **Phone notifications** | Which phones get alerts, the pause between alerts for the same animal, and lists of animals to never or only notify for. At first, `squirrel` and `vehicle` cause no alerts. `bird` means all birds except turkeys. |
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

If the picker does not offer it right after the installation, reload the browser page once.

## Videos

Reveal cameras record a short video but upload only a photo (its file name contains
`-V-`). The video is uploaded when it is requested: in the Reveal app, with **Get video**
in Trailwatch, or automatically if you turn on **Automatically request videos** under
**Configure → Downloads & storage**. Reveal handles **one request at a time**, so Trailwatch
keeps a queue and sends the next one when the video has arrived, or after an hour. What you
ask for yourself goes first, and of the automatic requests only the newest 20 wait. A request
is given up after 6 hours, so on a busy day not every video arrives. Uploading videos uses
camera battery.

## Good to know

- **Late photos**: photos taken more than a day ago are sorted, but cause no alert. If a
  camera never causes alerts, check its clock in the Reveal app.
- **When something is down**: photos that nobody could look at wait and are tried again
  for about 17 hours. Then they go to **Needs review**, and **Sort now** tries them again.
- **Older photos**: how far back Reveal's private API goes is not documented. If it
  gives none beyond the newest 100 per camera, only those can be archived.
- **Sorted by hand stays**: the classifier does not change a label you chose, unless you ask
  for it with an [action](#actions-and-events). Version 1.0 did not record who sorted a
  photo. Its labels are not replaced either, but a video that arrives now can add an animal
  to them.
- **Alerts on iPhone**: long-press an alert to see the photo. If it never appears, set
  iOS Settings → Notifications → Home Assistant → Show Previews to Always, and turn off
  Low Data Mode and Low Power Mode.

## Coming from 1.0

Nothing changes by itself: an installation with a classifier server keeps using it. To
switch, open **Configure → Classification** and choose **Built-in wildlife model**. When
it works, you can turn the server off. The [changelog](../CHANGELOG.md) lists what else is
different.

## Actions and events

| Action | Purpose |
|---|---|
| `tactacam_reveal.classify_media` | Classify one archived photo and sort it, even if you had sorted it by hand. With `sort: false` it only answers. |
| `tactacam_reveal.classify_archive` | Classify what is not sorted yet, photos and videos, optionally by camera and date. With `include_sorted`, also those sorted before, except by hand or by version 1.0; with `include_by_hand`, all except reference photos, which replaces your own labels. |
| `tactacam_reveal.sort_media`, `relabel` | Move a photo and its video to another label. |
| `tactacam_reveal.set_reference` | Use a photo as the camera's empty scene. |

| Event | When |
|---|---|
| `tactacam_reveal_new_media` | A photo or video was archived. |
| `tactacam_reveal_media_classified` | A new photo or video was looked at (not those of a `classify_archive` run). The event has the `category`, `labels`, `subject`, `reason`, `source` (`local`, `ai`, or `none` if nobody could look at it), the time it was `taken`, whether it is worth an alert (`notify`, and `suppressed` with the reason if not), and an `image_url` that works for 7 days without signing in. |

## Privacy

Your Reveal email and password are stored in Home Assistant, as with every integration.
Photos stay in your media folder. Only if you choose an AI Task entity are photos sent to
its provider: those the local model is not sure about, all new ones while the local model
does not work or if there is none, and those for which you tap **Ask AI**. The camera's
reference photos go with them. The diagnostics download leaves out your account, camera
names, notes and phones. Home
Assistant keeps the events above in its history, including the `image_url`; to avoid that,
exclude them in the settings of its
[recorder](https://www.home-assistant.io/integrations/recorder/#exclude).

## Tested with

Trailwatch is in use on **one setup**: 2 × Tactacam Reveal **Pro 4** with the Pro
plan, Home Assistant OS in a virtual machine on an Apple Silicon Mac, the Companion app
on an iPhone, and Claude as the AI Task, in the United States.

Version 1.1 has run there since December 27, 2026. Tested on that setup: the update from
1.0, checking Reveal for photos, the photo list, playing videos, a zip download, and the
built-in model on archived photos. **Not seen there yet**: a new photo from a camera, a phone
alert and a requested video. Those were only tested with a stand-in for the Reveal service.
Other camera models, Raspberry Pi and Android are untested. Reports are welcome.

## Running the tests

With Python 3.14:

```bash
pip install -r requirements_test.txt
pytest
```
