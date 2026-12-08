# Shazam → Tidal

Press the iPhone Action button, the song playing around you is recognised, and
it is added to a Tidal playlist straight away. A notification confirms it.

## Does this already exist?

Not as an instant, automatic flow (checked November 2026):

- **Shazam** only syncs songs it recognises to Apple Music or Spotify (the
  "My Shazam Tracks" playlist). Tidal isn't supported.
- **Soundiiz / TuneMyMusic** can bring Shazam history into Tidal, but only from
  a CSV you download from shazam.com and import by hand, or by chaining
  periodic syncs through Spotify/Apple Music. Neither is instant.
- No Shortcut or GitHub project was found that sends a recognised song to Tidal.

## How this works

One iOS Shortcut, no server, no extra apps:

```
Action button
  └─ Recognize Music (Shazam, built into iOS)
       └─ Tidal: refresh token → access token          (auth.tidal.com)
       └─ Tidal: search "Title Artist", take top track (openapi.tidal.com)
       └─ Tidal: add track to your playlist, skip dupes
       └─ Notification: "Added to Shazam: Song — Artist"
```

Songs recognised this way still show up in your Shazam app history (iOS
syncs Music Recognition results with Shazam).

`shazam_to_tidal.py` is only used once, on a Mac, to log in to Tidal and
generate the Shortcut with your login and playlist built in.

## Setup (about 5 minutes)

### 1. Create a Tidal developer app (free)

1. Go to <https://developer.tidal.com/dashboard> and log in with your normal
   Tidal account. Accept the guidelines.
2. **Create app**, name it something like "Shazam to Tidal".
3. In the app's **Settings**:
   - Add redirect URI: `http://localhost:8765/callback`
   - Enable scopes: `playlists.read`, `playlists.write`, `search.read`, `user.read`
4. Copy the **Client ID** from the Overview tab. You won't need the Client Secret.

### 2. Run setup on your Mac

```bash
cd ~/src/shazam-to-tidal
```

```bash
python3 shazam_to_tidal.py setup
```

It asks for the Client ID, opens your browser to log in to Tidal, then asks for
a playlist name (default **Shazam**; created if it doesn't exist). It writes
`Shazam to Tidal.shortcut` and shows it in Finder.

If the browser login page won't accept the localhost redirect, run
`python3 shazam_to_tidal.py setup --paste` and paste the address you land on.

Check it works before touching the phone:

```bash
python3 shazam_to_tidal.py add "Mr. Brightside The Killers"
```

### 3. Put the Shortcut on your iPhone

1. If you've imported an earlier version, delete every "Shazam to Tidal"
   copy in the Shortcuts app first (including "… 1", "… 2"). Importing a
   shortcut with the same name keeps both even if you pick Replace.
2. AirDrop `Shazam to Tidal.shortcut` to your iPhone (or double-click it on
   the Mac; Shortcuts syncs it to the phone over iCloud).
3. Tap **Add Shortcut**.
4. Run it once from the Shortcuts app while music plays. Allow microphone
   access, and choose **Always Allow** when it asks to connect to
   `auth.tidal.com` and `openapi.tidal.com`.

### 4. Map the Action button

Settings → **Action Button** → swipe to **Shortcut** → choose
**Shazam to Tidal**.

## Notes

- **Matching:** iOS's recognition doesn't expose the song's ISRC, so the
  Shortcut searches Tidal for "Title Artist" and takes the top track. This is
  right almost every time. Edge cases are live versions or tracks that aren't
  on Tidal ("Not found on Tidal" notification).
- **Duplicates** are skipped. Recognising the same song twice won't add it twice.
- **Security:** the Shortcut file and `config.json` contain a Tidal refresh
  token with access to your playlists. Don't share them. To revoke access,
  disable or delete the app in the Tidal developer dashboard.
- **Changing playlist:** run `setup` again (it reuses your Client ID), then
  delete the old Shortcut, import the new one, and re-pick it for the Action
  button.
- **Debugging:** `python3 shazam_to_tidal.py add "Title Artist"` sends the
  exact requests the Shortcut sends. If it works there but not on the phone,
  the notification text says which step failed.
- `python3 shazam_to_tidal.py build` regenerates the Shortcut from
  `config.json` without logging in again.
