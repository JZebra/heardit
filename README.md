# HeardIt

Press your iPhone's Action button: the song playing around you is recognised
and added to a TIDAL playlist straight away. A notification confirms it.

**Set it up:** <https://jzebra.github.io/heardit/>. Takes about a minute on
your iPhone; no Mac or developer account needed.

HeardIt is an independent project, not affiliated with or endorsed by TIDAL or
Apple. [Privacy policy](https://jzebra.github.io/heardit/privacy.html).

## Does this already exist?

Not as an instant, automatic flow (checked November 2026):

- **Shazam** only syncs songs it recognises to Apple Music or Spotify (the
  "My Shazam Tracks" playlist). TIDAL isn't supported.
- **Soundiiz / TuneMyMusic** can bring Shazam history into TIDAL, but only from
  a CSV you download from shazam.com and import by hand, or by chaining
  periodic syncs through Spotify/Apple Music. Neither is instant.
- No Shortcut or GitHub project was found that sends a recognised song to TIDAL.

## How it works

One iOS Shortcut, no server, no extra apps:

```
Action button
  └─ Recognize Music (Shazam, built into iOS)
       └─ TIDAL: refresh token → access token          (auth.tidal.com)
       └─ TIDAL: search "Title Artist", take top track (openapi.tidal.com)
       └─ TIDAL: add track to your playlist, skip dupes
       └─ Notification: "Added to HeardIt: Song — Artist"
```

Songs recognised this way still show up in your Shazam app history (iOS
syncs Music Recognition results with Shazam).

### Shared setup (what users do)

1. The setup page ([`docs/index.html`](docs/index.html), hosted on GitHub
   Pages) logs the user in to TIDAL with OAuth 2.1 + PKCE, entirely in the
   browser, and lets them pick or create a playlist.
2. It produces a **setup code**: base64 of
   `{"client_id","refresh_token","playlist_id","playlist_name","country"}`.
3. The generic [`docs/HeardIt.shortcut`](docs/HeardIt.shortcut) asks for that
   code when it's added (an Import Question) and decodes it on every run.

Every user logs in to their own TIDAL account through the one HeardIt app on
developer.tidal.com. Its Client ID is public by design; this login type uses
no secret. Tokens never leave the user's browser and phone.

### Personal setup (your own TIDAL developer app)

If you'd rather not use the shared app, `shazam_to_tidal.py` builds a Shortcut
with your own app's values built in:

1. At <https://developer.tidal.com/dashboard>, create an app with redirect URI
   `http://localhost:8765/callback` and scopes `playlists.read`,
   `playlists.write`, `search.read`, `user.read`. Copy its Client ID.
2. Run setup. It opens your browser to log in, then asks for a playlist name:

   ```bash
   python3 shazam_to_tidal.py setup
   ```

3. AirDrop the generated `HeardIt.shortcut` to your iPhone and tap
   **Add Shortcut**.

## Maintaining the shared version

- **Rebuild the generic Shortcut** after changing the builder:

  ```bash
  python3 shazam_to_tidal.py build-shared
  ```

- **Test the setup page locally.** This serves `docs/` at
  `http://localhost:8765/callback`, which must be a redirect URI on the app:

  ```bash
  python3 shazam_to_tidal.py serve
  ```

- **Test the Shortcut without listening.** `build-shared --test` (or
  `build --test`) makes a variant that takes the search text as input and
  posts a "TEST OK" or "TEST FAILED" notification. Add it on the Mac, paste a
  setup code, then run it and check the notification and the playlist:

  ```bash
  shortcuts run "HeardIt Shared Test" --input-path query.txt
  ```

  Delete the test Shortcut afterwards: it holds your setup code.

- **The TIDAL app** needs the redirect URI `https://jzebra.github.io/heardit/`
  and the privacy policy URL `https://jzebra.github.io/heardit/privacy.html`.
- **Branding:** TIDAL's guidelines require TIDAL attribution with a link back
  to tidal.com (the page footer has it) and no TIDAL marks in the app's name.
  If you add the official TIDAL logo, get it from TIDAL's brand resources.

## Notes

- **Matching:** iOS's recognition doesn't expose the song's ISRC, so the
  Shortcut searches TIDAL for "Title Artist" and takes the top track. This is
  right almost every time. Edge cases are live versions or tracks that aren't
  on TIDAL ("Not found on TIDAL" notification).
- **Duplicates** are skipped. Recognising the same song twice won't add it twice.
- **Re-importing:** adding a shortcut with the same name keeps both copies
  even if you pick Replace. Delete the old one first, then re-pick it for the
  Action button.
- **Security:** a setup code, a personal `HeardIt.shortcut` and `config.json`
  all contain a TIDAL refresh token with access to your playlists. Don't share
  them. (`config.json` and personal `.shortcut` files are gitignored.)
- **Debugging:** `python3 shazam_to_tidal.py add "Title Artist"` sends the
  exact requests the Shortcut sends. If it works there but not on the phone,
  the notification text says which step failed. With no song given, `add`
  puts a test song in your playlist (it isn't removed afterwards).
