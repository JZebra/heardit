#!/usr/bin/env python3
"""
shazam-to-tidal: one-time setup for an iPhone Shortcut that recognises a song
(Shazam's "Recognize Music" action) and adds it straight to a Tidal playlist.

Everything runs on the phone afterwards; this script is only needed to:
  1. log in to Tidal once (OAuth 2.1 + PKCE) and get a refresh token,
  2. find or create the target playlist,
  3. write a signed .shortcut file with those values baked in.

Commands:
  python3 shazam_to_tidal.py setup        # interactive, does all of the above
  python3 shazam_to_tidal.py add "QUERY"  # test: search Tidal and add the top hit
  python3 shazam_to_tidal.py build        # rebuild the .shortcut from config.json

Only the Python standard library is used (works with macOS's /usr/bin/python3).
"""

import argparse
import base64
import hashlib
import http.server
import json
import os
import plistlib
import secrets
import subprocess
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
import uuid
import webbrowser
from pathlib import Path

AUTH_URL = "https://login.tidal.com/authorize"
TOKEN_URL = "https://auth.tidal.com/v1/oauth2/token"
API = "https://openapi.tidal.com/v2"
JSONAPI = "application/vnd.api+json"
SCOPES = "playlists.read playlists.write search.read user.read"
PORT = 8765
REDIRECT_URI = "http://localhost:%d/callback" % PORT

HERE = Path(__file__).resolve().parent
CONFIG_PATH = HERE / "config.json"
SHORTCUT_NAME = "Shazam to Tidal"
SHORTCUT_PATH = HERE / (SHORTCUT_NAME + ".shortcut")


# --------------------------------------------------------------------------
# HTTP helpers
# --------------------------------------------------------------------------

class ApiError(Exception):
    pass


def request(method, url, token=None, form=None, body=None, content_type=JSONAPI):
    headers = {"Accept": JSONAPI}
    data = None
    if token:
        headers["Authorization"] = "Bearer " + token
    if form is not None:
        data = urllib.parse.urlencode(form).encode()
        headers["Content-Type"] = "application/x-www-form-urlencoded"
        headers["Accept"] = "application/json"
    elif body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = content_type
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read()
            return resp.status, (json.loads(raw) if raw.strip() else None)
    except urllib.error.HTTPError as e:
        raw = e.read().decode(errors="replace")
        raise ApiError("%s %s -> HTTP %s: %s" % (method, url, e.code, raw[:800]))


def load_config():
    if not CONFIG_PATH.exists():
        sys.exit("No config.json yet. Run:  python3 shazam_to_tidal.py setup")
    return json.loads(CONFIG_PATH.read_text())


def save_config(cfg):
    CONFIG_PATH.write_text(json.dumps(cfg, indent=2) + "\n")
    os.chmod(CONFIG_PATH, 0o600)


# --------------------------------------------------------------------------
# OAuth 2.1 authorization code + PKCE
# --------------------------------------------------------------------------

def pkce_pair():
    verifier = base64.urlsafe_b64encode(secrets.token_bytes(48)).rstrip(b"=").decode()
    challenge = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


def wait_for_callback(expected_state):
    """Run a tiny local web server until Tidal redirects back with ?code=..."""
    result = {}
    done = threading.Event()

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path != "/callback":
                self.send_response(404)
                self.end_headers()
                return
            q = dict(urllib.parse.parse_qsl(parsed.query))
            result.update(q)
            ok = "code" in q and q.get("state") == expected_state
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            msg = ("Logged in to Tidal. You can close this tab and go back to the terminal."
                   if ok else "Login failed: %s" % (q.get("error_description") or q.get("error")
                                                     or "state mismatch"))
            self.wfile.write(("<html><body style='font:16px -apple-system;padding:2em'>"
                              "%s</body></html>" % msg).encode())
            done.set()

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", PORT), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        done.wait()
    finally:
        server.shutdown()
    return result


def login(client_id, paste=False, redirect_uri=REDIRECT_URI):
    if redirect_uri != REDIRECT_URI:
        paste = True  # the local callback server only listens on REDIRECT_URI
    verifier, challenge = pkce_pair()
    state = secrets.token_urlsafe(16)
    url = AUTH_URL + "?" + urllib.parse.urlencode({
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "scope": SCOPES,
        "code_challenge_method": "S256",
        "code_challenge": challenge,
        "state": state,
    })
    if paste:
        print("\nOpen this URL, log in, then copy the full address of the page it lands on")
        print("(it starts with %s, even if the page itself fails to load):\n\n%s\n" % (redirect_uri, url))
        landed = input("Paste that address here: ").strip()
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(landed).query))
    else:
        print("\nOpening your browser to log in to Tidal...")
        print("If it doesn't open, visit:\n  %s\n" % url)
        webbrowser.open(url)
        q = wait_for_callback(state)

    if "code" not in q:
        sys.exit("Login failed: %s" % (q.get("error_description") or q.get("error") or q))
    if q.get("state") != state:
        sys.exit("Login failed: state mismatch (possible stale or forged redirect).")

    _, tok = request("POST", TOKEN_URL, form={
        "grant_type": "authorization_code",
        "client_id": client_id,
        "code": q["code"],
        "redirect_uri": redirect_uri,
        "code_verifier": verifier,
    })
    if "refresh_token" not in tok:
        sys.exit("Token response had no refresh_token: %s" % tok)
    return tok


def access_token(cfg):
    """Same call the Shortcut makes on every run."""
    _, tok = request("POST", TOKEN_URL, form={
        "grant_type": "refresh_token",
        "refresh_token": cfg["refresh_token"],
        "client_id": cfg["client_id"],
    })
    if tok.get("refresh_token") and tok["refresh_token"] != cfg["refresh_token"]:
        # Tidal documents non-rotating refresh tokens. If that ever changes, the
        # token baked into the Shortcut would go stale; warn loudly.
        print("WARNING: Tidal returned a new refresh token. Rebuild the shortcut "
              "(python3 shazam_to_tidal.py build) and re-import it.")
        cfg["refresh_token"] = tok["refresh_token"]
        save_config(cfg)
    return tok["access_token"]


# --------------------------------------------------------------------------
# Tidal API calls (mirrors what the Shortcut does)
# --------------------------------------------------------------------------

def get_me(token):
    _, doc = request("GET", API + "/users/me", token=token)
    return doc["data"]


def find_playlist(token, name, country):
    url = API + "/playlists?" + urllib.parse.urlencode(
        {"filter[owners.id]": "me", "countryCode": country})
    while url:
        _, doc = request("GET", url, token=token)
        for pl in doc.get("data", []):
            if pl.get("attributes", {}).get("name", "").strip().lower() == name.strip().lower():
                return pl["id"]
        nxt = (doc.get("links") or {}).get("next")
        url = (API + nxt if nxt and nxt.startswith("/") else nxt) if nxt else None
    return None


def create_playlist(token, name):
    _, doc = request("POST", API + "/playlists", token=token, body={"data": {
        "type": "playlists",
        "attributes": {
            "name": name,
            "description": "Songs recognised with Shazam on my iPhone",
            "accessType": "UNLISTED",
        },
    }})
    return doc["data"]["id"]


# include=tracks is required: without it the searchResults resource comes back
# with no relationships, i.e. no track ids. The query must stay last because
# the Shortcut appends the URL-encoded "Title Artist" to this prefix.
SEARCH_PREFIX = API + "/searchResults?countryCode={country}&include=tracks&filter%5Bquery%5D="


def search_url(query, country):
    # The searchResults id is opaque now; /searchResults/{query}/... returns
    # 400 INVALID_RESOURCE_ID. Search by filter[query] instead.
    return SEARCH_PREFIX.format(country=country) + urllib.parse.quote(query, safe="")


def search_track(token, query, country):
    # Exactly the URL the Shortcut requests, so a pass here means the same for it.
    _, doc = request("GET", search_url(query, country), token=token)
    data = doc.get("data") or []
    if isinstance(data, dict):
        data = [data]
    rel = data[0].get("relationships", {}).get("tracks", {}).get("data", []) if data else []
    ids = [t["id"] for t in rel if t.get("type") == "tracks"]
    if not ids:
        return None, None
    titles = {}
    for inc in doc.get("included", []):
        a = inc.get("attributes", {})
        titles[inc["id"]] = a.get("title")
    return ids[0], titles.get(ids[0])


def add_to_playlist(token, playlist_id, track_id):
    return request("POST", "%s/playlists/%s/relationships/items" % (API, playlist_id),
                   token=token, body={
                       "data": [{"id": track_id, "type": "tracks"}],
                       "meta": {"onDuplicates": "SKIP"},
                   })


# --------------------------------------------------------------------------
# Shortcut (.shortcut plist) builder
# --------------------------------------------------------------------------

def _u16len(s):
    return len(s.encode("utf-16-le")) // 2


def out(action_uuid, name, prop=None):
    """Reference to an earlier action's output (optionally one of its properties)."""
    att = {"Type": "ActionOutput", "OutputUUID": action_uuid, "OutputName": name}
    if prop:
        att["Aggrandizements"] = [{"Type": "WFPropertyVariableAggrandizement",
                                   "PropertyName": prop}]
    return att


def var(att):
    return {"Value": att, "WFSerializationType": "WFTextTokenAttachment"}


def text(*parts):
    """Text field mixing literal strings and variable references."""
    s, ranges = "", {}
    for p in parts:
        if isinstance(p, str):
            s += p
        else:
            ranges["{%d, 1}" % _u16len(s)] = p
            s += "￼"
    return {"Value": {"string": s, "attachmentsByRange": ranges},
            "WFSerializationType": "WFTextTokenString"}


def dict_field(pairs):
    items = []
    for k, v in pairs:
        v = v if isinstance(v, tuple) else (v,)
        items.append({"WFItemType": 0, "WFKey": text(k), "WFValue": text(*v)})
    return {"Value": {"WFDictionaryFieldValueItems": items},
            "WFSerializationType": "WFDictionaryFieldValue"}


def action(ident, **params):
    return {"WFWorkflowActionIdentifier": "is.workflow.actions." + ident,
            "WFWorkflowActionParameters": params}


def get_key(action_uuid, input_att, key):
    return action("getvalueforkey", UUID=action_uuid, WFDictionaryKey=key,
                  WFGetDictionaryValueType="Value", WFInput=var(input_att))


def if_cond(subject_att, condition, then_actions):
    """If <subject> has any value (100) / does not have any value (101): ... End If"""
    gid = str(uuid.uuid4()).upper()
    return ([action("conditional", GroupingIdentifier=gid, WFControlFlowMode=0,
                    WFCondition=condition, WFInput={"Type": "Variable", "Variable": var(subject_att)})]
            + then_actions
            + [action("conditional", GroupingIdentifier=gid, WFControlFlowMode=2,
                      UUID=str(uuid.uuid4()).upper())])


def if_no_value(subject_att, then_actions):
    return if_cond(subject_att, 101, then_actions)


def notify(title, *body):
    return action("notification", WFNotificationActionTitle=text(title),
                  WFNotificationActionBody=text(*body), WFNotificationActionSound=True)


def build_shortcut_plist(cfg):
    U = lambda: str(uuid.uuid4()).upper()
    shazam, query, enc, tok, at, srch, sdict, serr, body, add, adict, errs = (U() for _ in range(12))

    media = out(shazam, "Shazam Media")
    title = out(shazam, "Shazam Media", "Title")
    artist = out(shazam, "Shazam Media", "Artist")
    bearer = ("Bearer ", out(at, "Dictionary Value"))

    acts = []
    # 1. Listen and recognise (same engine as the Shazam app / Control Center).
    acts.append(action("shazamMedia", UUID=shazam,
                       WFShazamMediaActionShowWhenRun=True,
                       WFShazamMediaActionErrorIfNotRecognized=False))
    acts += if_no_value(media, [notify("No song recognised", "Try again a bit closer to the music."),
                                action("exit")])

    # 2. Build the search text "Title Artist" and URL-encode it.
    acts.append(action("gettext", UUID=query, WFTextActionText=text(title, " ", artist)))
    acts.append(action("urlencode", UUID=enc, WFEncodeMode="Encode",
                       WFInput=text(out(query, "Text"))))

    # 3. Exchange the long-lived refresh token for a 24h access token.
    acts.append(action("downloadurl", UUID=tok, WFURL=TOKEN_URL, WFHTTPMethod="POST",
                       ShowHeaders=True, WFHTTPBodyType="Form",
                       WFFormValues=dict_field([("grant_type", "refresh_token"),
                                                ("refresh_token", cfg["refresh_token"]),
                                                ("client_id", cfg["client_id"])])))
    acts.append(action("getvalueforkey", UUID=at, WFDictionaryKey="access_token",
                       WFGetDictionaryValueType="Value",
                       WFInput=var(out(tok, "Contents of URL"))))
    acts += if_no_value(out(at, "Dictionary Value"),
                        [notify("Tidal login failed", out(tok, "Contents of URL")), action("exit")])

    # 4. Search Tidal, take the top track:
    #    data[0].relationships.tracks.data[0].id
    acts.append(action("downloadurl", UUID=srch, WFHTTPMethod="GET", ShowHeaders=True,
                       WFURL=text(SEARCH_PREFIX.format(country=cfg["country"]),
                                  out(enc, "URL Encoded Text")),
                       WFHTTPHeaders=dict_field([("Authorization", bearer),
                                                 ("Accept", JSONAPI)])))
    # Tidal answers application/vnd.api+json; coerce it to a dictionary explicitly.
    acts.append(action("detect.dictionary", UUID=sdict, WFInput=var(out(srch, "Contents of URL"))))
    acts.append(get_key(serr, out(sdict, "Dictionary"), "errors"))
    acts += if_cond(out(serr, "Dictionary Value"), 100,
                    [notify("Tidal search failed", out(srch, "Contents of URL")), action("exit")])
    prev = out(sdict, "Dictionary")
    for step in ["data", 0, "relationships", "tracks", "data", 0, "id"]:
        u = U()
        if step == 0:
            acts.append(action("getitemfromlist", UUID=u, WFItemSpecifier="First Item",
                               WFInput=var(prev)))
            prev = out(u, "Item from List")
        else:
            acts.append(get_key(u, prev, step))
            prev = out(u, "Dictionary Value")
    track_id = prev
    acts += if_cond(track_id, 101,
                    [notify("Not found on Tidal", title, " — ", artist), action("exit")])

    # 5. Add it to the playlist (skip if it's already there).
    acts.append(action("gettext", UUID=body, WFTextActionText=text(
        '{"data":[{"id":"', track_id,
        '","type":"tracks"}],"meta":{"onDuplicates":"SKIP"}}')))
    acts.append(action("downloadurl", UUID=add, WFHTTPMethod="POST", ShowHeaders=True,
                       WFURL="%s/playlists/%s/relationships/items" % (API, cfg["playlist_id"]),
                       WFHTTPHeaders=dict_field([("Authorization", bearer),
                                                 ("Content-Type", JSONAPI),
                                                 ("Accept", JSONAPI)]),
                       WFHTTPBodyType="File", WFRequestVariable=var(out(body, "Text"))))
    acts.append(action("detect.dictionary", UUID=adict, WFInput=var(out(add, "Contents of URL"))))
    acts.append(get_key(errs, out(adict, "Dictionary"), "errors"))

    # 6. Tell the user what happened.
    gid = U()
    acts.append(action("conditional", GroupingIdentifier=gid, WFControlFlowMode=0, WFCondition=100,
                       WFInput={"Type": "Variable", "Variable": var(out(errs, "Dictionary Value"))}))
    acts.append(notify("Couldn't add to Tidal", out(add, "Contents of URL")))
    acts.append(action("conditional", GroupingIdentifier=gid, WFControlFlowMode=1))
    acts.append(notify("Added to %s" % cfg["playlist_name"], title, " — ", artist))
    acts.append(action("conditional", GroupingIdentifier=gid, WFControlFlowMode=2, UUID=U()))

    return {
        "WFWorkflowActions": acts,
        "WFWorkflowClientVersion": "4610",
        "WFWorkflowMinimumClientVersion": 900,
        "WFWorkflowMinimumClientVersionString": "900",
        "WFWorkflowIcon": {"WFWorkflowIconStartColor": 4282601983,
                           "WFWorkflowIconGlyphNumber": 59446},
        "WFWorkflowImportQuestions": [],
        "WFWorkflowInputContentItemClasses": [],
        "WFWorkflowOutputContentItemClasses": [],
        "WFWorkflowTypes": [],
        "WFQuickActionSurfaces": [],
        "WFWorkflowHasShortcutInputVariables": False,
        "WFWorkflowHasOutputFallback": False,
    }


def build_shortcut(cfg):
    unsigned = HERE / ".unsigned.shortcut"
    with open(unsigned, "wb") as f:
        plistlib.dump(build_shortcut_plist(cfg), f, fmt=plistlib.FMT_BINARY)
    try:
        subprocess.run(["shortcuts", "sign", "--mode", "anyone",
                        "--input", str(unsigned), "--output", str(SHORTCUT_PATH)],
                       check=True, capture_output=True, text=True)
    except subprocess.CalledProcessError as e:
        sys.exit("Signing failed (needs macOS and an iCloud sign-in):\n%s" % (e.stderr or e.stdout))
    finally:
        unsigned.unlink(missing_ok=True)
    os.chmod(SHORTCUT_PATH, 0o600)
    return SHORTCUT_PATH


# --------------------------------------------------------------------------
# Commands
# --------------------------------------------------------------------------

def cmd_setup(args):
    cfg = json.loads(CONFIG_PATH.read_text()) if CONFIG_PATH.exists() else {}
    print("Shazam -> Tidal setup\n")
    print("You need a (free) app at https://developer.tidal.com/dashboard with:")
    print("  - Redirect URI:  %s" % args.redirect_uri)
    print("  - Scopes:        %s\n" % SCOPES)
    default_id = cfg.get("client_id", "")
    cid = args.client_id or input(
        "Client ID%s: " % (" [%s]" % default_id if default_id else "")).strip() or default_id
    if not cid:
        sys.exit("A Client ID is required.")

    tok = login(cid, paste=args.paste, redirect_uri=args.redirect_uri)
    cfg.update(client_id=cid, refresh_token=tok["refresh_token"])
    token = tok["access_token"]

    try:
        me = get_me(token)
        cfg["country"] = me.get("attributes", {}).get("country") or "US"
        print("Logged in as %s (%s)." % (me.get("attributes", {}).get("username", "?"), cfg["country"]))
    except ApiError as e:
        cfg.setdefault("country", "US")
        print("Couldn't read your profile (%s); using country %s." % (e, cfg["country"]))

    default_name = cfg.get("playlist_name", "Shazam")
    name = args.playlist or input("Playlist name [%s]: " % default_name).strip() or default_name
    pid = find_playlist(token, name, cfg["country"])
    if pid:
        print("Using existing playlist '%s'." % name)
    else:
        pid = create_playlist(token, name)
        print("Created playlist '%s'." % name)
    cfg.update(playlist_id=pid, playlist_name=name)
    save_config(cfg)

    path = build_shortcut(cfg)
    print("\nDone. Shortcut written to:\n  %s\n" % path)
    print("Next: AirDrop that file to your iPhone, tap 'Add Shortcut', then set")
    print("Settings > Action Button > Shortcut > '%s'." % SHORTCUT_NAME)
    print("\nTest without the phone:  python3 shazam_to_tidal.py add \"Mr. Brightside The Killers\"")
    if sys.platform == "darwin":
        subprocess.run(["open", "-R", str(path)])


def cmd_add(args):
    cfg = load_config()
    token = access_token(cfg)
    tid, title = search_track(token, args.query, cfg["country"])
    if not tid:
        sys.exit("Not found on Tidal: %s" % args.query)
    status, doc = add_to_playlist(token, cfg["playlist_id"], tid)
    skipped = ((doc or {}).get("meta") or {}).get("skipped")
    print("%s track %s (%s) -> playlist '%s' [HTTP %s]" % (
        "Already in" if skipped else "Added", tid, title, cfg["playlist_name"], status))


def cmd_build(args):
    print("Shortcut written to %s" % build_shortcut(load_config()))


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("setup", help="log in, pick playlist, build the shortcut")
    s.add_argument("--paste", action="store_true",
                   help="paste the redirect URL instead of running a local callback server")
    s.add_argument("--redirect-uri", default=REDIRECT_URI,
                   help="redirect URI registered on your Tidal app (non-default implies --paste)")
    s.add_argument("--client-id", help="Tidal app Client ID (otherwise prompted)")
    s.add_argument("--playlist", help="playlist name to use or create (otherwise prompted)")
    s.set_defaults(func=cmd_setup)
    a = sub.add_parser("add", help="search Tidal and add the top hit (test)")
    a.add_argument("query")
    a.set_defaults(func=cmd_add)
    b = sub.add_parser("build", help="rebuild the .shortcut from config.json")
    b.set_defaults(func=cmd_build)
    args = p.parse_args()
    try:
        args.func(args)
    except ApiError as e:
        sys.exit(str(e))
    except KeyboardInterrupt:
        sys.exit("\nCancelled.")


if __name__ == "__main__":
    main()
