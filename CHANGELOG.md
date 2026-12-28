# Changelog

## 1.1.2

- The README and guide say what has been tested with real cameras, now including alerts and
  requested videos. The integration itself is unchanged.

## 1.1.1

- **Built-in model: turtles and other animals were filed as "bird".** It added up the scores
  of all 2,498 names it knows, more than half of them birds. SpeciesNet only adds up its
  five best guesses, and now Trailwatch does too. If you use the built-in model, look through
  what 1.1.0 sorted as `bird`. The classifier server wasn't affected.
- If the main animal in a photo has no name and only a fainter one does, the AI is asked
  (if you've set one up).
- Photo page: when a photo is in the archive twice, the sorted copy is shown, with its label
  and video.
- Good to know since 1.1.0: "Sightings today" has a `last_reset` attribute. A dashboard card
  that lists all attributes shows it too, unless you leave it out.

## 1.1.0

### New

- **Built-in wildlife model.** SpeciesNet runs inside Home Assistant now, so no classifier
  server is needed. Existing installations keep their server until you choose
  **Built-in wildlife model** under Configure → Classification.
- **Trail cameras page** in the sidebar: look through all photos and videos by day, with
  filters, zoom and video playback, correct labels, and download one, many, or everything
  of a period.
- **Fetch older photos**: at the end of that page, and as a button of the integration. The
  first sync also goes back further than the newest 100 photos per camera, as far as
  Reveal allows.
- **Undo** and a zoomable photo in the review card. Labels can also be corrected from an
  alert.
- When you ask for a video, your phone tells you once it is there.
- The Reveal password can be changed (⋮ → Reconfigure), and Home Assistant asks for it
  when Reveal no longer accepts the saved one.
- Repairs notices when the classifier server refuses photos, for example because of a
  wrong token, when a phone chosen for alerts is gone, and when the built-in model does
  not work.

### Fixed

- **Photos could be sorted under the wrong label**: a double tap also sorted the next
  photo, and the answer to Ask AI went to whichever photo was shown when it arrived.
- **Sightings could be lost**: a photo was never looked at again when the AI or the
  classifier failed, or when Home Assistant restarted at that moment. It now waits and
  is tried again for about 17 hours, then goes to Needs review.
- After a long outage, new photos beyond the newest 100 of a camera were never fetched.
- A photo that arrives only in part no longer counts as empty.
- An unsure or unusable AI answer counted as an empty photo. It goes to Needs review now.
- Videos were downloaded and stored a second time when the classifier server was slow to
  answer at start-up, and when the integration was added again.
- Old photos caused alerts as if they had just been taken. Alerts are only sent for
  photos of the last 24 hours, newest first, and say when an older one was taken.
- Animals with names of several words ("mountain lion") were split into two animals.
- Alert lists only matched exact labels. "people", "raccoons" and "bird" (for all birds
  except turkeys) work now, and so do other names such as cougar or groundhog.
- Renaming a camera in the Reveal app no longer loses its settings, counters and
  reference photos.
- "Sightings today" and the monthly counters start again at midnight, and their long-term
  statistics add up. Photos nobody could decide no longer count as saved AI calls.
- Only the two oldest reference photos were used. It is the two newest now.
- Everything in a video counts, not only its most telling frame, and an alert caused by a
  video shows what was seen in it.
- A network problem during sign-in was reported as a wrong password.
- "Never notify for" and "Label aliases" can be emptied.
- A slow video, a slow AI provider or a sleeping classifier server no longer holds up new
  photos or the start of Home Assistant.
- Serial numbers and locations of cameras no longer appear in diagnostics, logs and the
  recorded history, and links that open photos no longer in diagnostics and logs.

### Changed

- Names of several words are written with an underscore in folders and labels
  (`mountain_lion`). `puma` and `cougar` become `mountain_lion`, `possum` becomes
  `opossum`, `groundhog` becomes `woodchuck`, `hog` becomes `boar`, `cattle` becomes `cow`,
  and cars, trucks and ATVs become `vehicle`. A label alias overrides this. Photos that are
  sorted already stay where they are.
- `tactacam_reveal.classify_archive` can only be used by administrators and automations.
  `include_sorted` leaves photos alone that you sorted by hand, and those sorted before
  this version, because nobody kept track of who sorted them. The new `include_by_hand`
  includes all of them. The other actions need the permission to control the integration's
  entities.
- When archived photos are classified again, their videos are looked at as well.
- With **Sort new photos and videos** turned off, videos are no longer sorted either, and
  the processing buttons skip cameras for which sorting is off.
- Events have a new field `taken`: when the photo was taken, with the time zone.
- The camera entities' `location` is no longer recorded in the history.

## 1.0.2

- Photo page: Share/Save works in the Home Assistant app again (download fallback when
  the app's web view has no Web Share API; 1.0.1 only showed "Sharing is not available").
- Photo page: no extra gap above the title in the Companion app.

## 1.0.1

- Ship the Trailwatch icon with the integration (`brand/`), shown by Home Assistant
  2026.9+ on the integration and device pages.

## 1.0.0 (first public release)

- Archive, classification (local SpeciesNet server and/or AI Task, stronger AI second
  opinion), phone alerts with quiet labels, per-camera rules and cooldown.
- Requested videos: download, pairing with their photo by clip number,
  classification (server frame sampling, or one ffmpeg frame for AI-only setups).
- Automatic video requests for chosen animals, queued one at a time.
- Trailwatch Review card and the photo page opened by phone alerts
  (Share/Save, Request video, Close).
- Usage sensors: local vs cloud decisions, AI calls, estimated savings and cost.
