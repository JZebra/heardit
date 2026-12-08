#!/usr/bin/env python3
"""
HeardIt: an iPhone Shortcut that recognises the song playing around you (iOS's
built-in Shazam "Recognize Music" action) and adds it to a TIDAL playlist.

Two ways to set it up:

  Shared (for everyone, no Mac or developer account needed):
    the setup page in docs/ logs the user in to TIDAL and gives them a setup
    code; the generic docs/HeardIt.shortcut asks for that code when added.
    This script builds that generic file:
      python3 shazam_to_tidal.py build-shared

  Personal (your own TIDAL developer app, values baked into the Shortcut):
      python3 shazam_to_tidal.py setup        # log in, pick playlist, build
      python3 shazam_to_tidal.py build        # rebuild from config.json

Testing:
      python3 shazam_to_tidal.py add "QUERY"  # same requests the Shortcut makes
      python3 shazam_to_tidal.py code         # setup code for config.json
      python3 shazam_to_tidal.py build-shared --test   # takes text input, runnable
                                                       # with `shortcuts run`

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

APP_NAME = "HeardIt"
# Where the setup page (docs/) is published; shown to users in the Shortcut.
SITE_URL = "https://jzebra.github.io/heardit/"

HERE = Path(__file__).resolve().parent
CONFIG_PATH = HERE / "config.json"
SHORTCUT_NAME = APP_NAME
SHORTCUT_PATH = HERE / (SHORTCUT_NAME + ".shortcut")              # personal, gitignored
SHARED_SHORTCUT_PATH = HERE / "docs" / (APP_NAME + ".shortcut")   # generic, committed
# Settings the Shortcut needs; also the keys of the setup code's JSON.
CONFIG_KEYS = ("client_id", "refresh_token", "playlist_id", "playlist_name", "country")
# What `add` adds when given no song. Never named in its output, and not removed.
TEST_SONG = "Never Gonna Give You Up Rick Astley"
TEST_NOTICE = "Adding a test song to the playlist"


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
# the Shortcut appends the URL-encoded "Title Artist".
# (The old /searchResults/{query}/... form now returns 400 INVALID_RESOURCE_ID.)
SEARCH_BASE = API + "/searchResults?countryCode="
SEARCH_QUERY = "&include=tracks&filter%5Bquery%5D="


def search_url(query, country):
    return SEARCH_BASE + country + SEARCH_QUERY + urllib.parse.quote(query, safe="")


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


def setup_code(cfg):
    """The same code the setup web page produces: base64(JSON of CONFIG_KEYS)."""
    payload = {k: cfg[k] for k in CONFIG_KEYS}
    raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode()
    return base64.b64encode(raw).decode()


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


def new_uuid():
    return str(uuid.uuid4()).upper()


def get_key(action_uuid, input_att, key):
    return action("getvalueforkey", UUID=action_uuid, WFDictionaryKey=key,
                  WFGetDictionaryValueType="Value", WFInput=var(input_att))


def if_cond(subject_att, condition, then_actions):
    """If <subject> has any value (100) / does not have any value (101): ... End If"""
    gid = new_uuid()
    return ([action("conditional", GroupingIdentifier=gid, WFControlFlowMode=0,
                    WFCondition=condition, WFInput={"Type": "Variable", "Variable": var(subject_att)})]
            + then_actions
            + [action("conditional", GroupingIdentifier=gid, WFControlFlowMode=2, UUID=new_uuid())])


def notify(title, *body):
    title = title if isinstance(title, tuple) else (title,)
    return action("notification", WFNotificationActionTitle=text(*title),
                  WFNotificationActionBody=text(*body), WFNotificationActionSound=True)


def stop_and_output(*parts):
    return action("output", WFOutput=text(*parts), WFNoOutputSurfaceBehavior="Respond")


def build_shortcut_plist(cfg=None, shared=False, test=False):
    """
    personal (default): cfg values are baked into the actions.
    shared:  values come from a setup code asked for on import (Import Question),
             so one signed file works for everyone.
    test:    the search text comes from Shortcut Input instead of listening, and
             the result is returned as output, so it can be run with
             `shortcuts run NAME --input-path q.txt --output-path out.txt`.
    """
    acts, questions = [], []

    def fail(title, *body):
        if test:
            # Notify too: `shortcuts run` doesn't always capture output that's
            # returned from inside an If block.
            return [notify("TEST FAILED: " + title, *body),
                    stop_and_output("FAILED: ", title, " | ", *body)]
        return [notify(title, *body), action("exit")]

    # 1. Settings: literals, or decoded from the setup code.
    if shared:
        code, clean, dec, cdict = (new_uuid() for _ in range(4))
        acts.append(action("gettext", UUID=code, WFTextActionText=text("")))
        questions.append({"ActionIndex": 0, "Category": "Parameter", "DefaultValue": "",
                          "ParameterKey": "WFTextActionText",
                          "Text": "Paste your setup code from %s" % SITE_URL})
        acts.append(action("text.replace", UUID=clean, WFInput=text(out(code, "Text")),
                           WFReplaceTextFind=r"\s+", WFReplaceTextReplace="",
                           WFReplaceTextRegularExpression=True))
        acts.append(action("base64encode", UUID=dec, WFEncodeMode="Decode",
                           WFInput=var(out(clean, "Updated Text"))))
        acts.append(action("detect.dictionary", UUID=cdict, WFInput=var(out(dec, "Base64 Encoded"))))
        V = {}
        for k in CONFIG_KEYS:
            u = new_uuid()
            acts.append(get_key(u, out(cdict, "Dictionary"), k))
            V[k] = out(u, "Dictionary Value")
        acts += if_cond(V["refresh_token"], 101, fail(
            "%s needs a setup code" % APP_NAME,
            "Get one at %s, then delete this shortcut and add it again." % SITE_URL))
    else:
        V = {k: cfg[k] for k in CONFIG_KEYS}

    # 2. What to search for: the recognised song, or (test) the input text.
    query = new_uuid()
    if test:
        acts.append(notify(TEST_NOTICE))
        acts.append(action("gettext", UUID=query, WFTextActionText=text({"Type": "ExtensionInput"})))
        label = (out(query, "Text"),)
    else:
        shazam = new_uuid()
        # Same engine as the Shazam app / Control Center Music Recognition.
        acts.append(action("shazamMedia", UUID=shazam,
                           WFShazamMediaActionShowWhenRun=True,
                           WFShazamMediaActionErrorIfNotRecognized=False))
        acts += if_cond(out(shazam, "Shazam Media"), 101,
                        fail("No song recognised", "Try again a bit closer to the music."))
        title = out(shazam, "Shazam Media", "Title")
        artist = out(shazam, "Shazam Media", "Artist")
        acts.append(action("gettext", UUID=query, WFTextActionText=text(title, " ", artist)))
        label = (title, " — ", artist)
    enc = new_uuid()
    acts.append(action("urlencode", UUID=enc, WFEncodeMode="Encode",
                       WFInput=text(out(query, "Text"))))

    # 3. Exchange the long-lived refresh token for a 24h access token.
    tok, at = new_uuid(), new_uuid()
    acts.append(action("downloadurl", UUID=tok, WFURL=TOKEN_URL, WFHTTPMethod="POST",
                       ShowHeaders=True, WFHTTPBodyType="Form",
                       WFFormValues=dict_field([("grant_type", "refresh_token"),
                                                ("refresh_token", V["refresh_token"]),
                                                ("client_id", V["client_id"])])))
    acts.append(get_key(at, out(tok, "Contents of URL"), "access_token"))
    acts += if_cond(out(at, "Dictionary Value"), 101,
                    fail("TIDAL login failed", out(tok, "Contents of URL")))
    bearer = ("Bearer ", out(at, "Dictionary Value"))

    # 4. Search TIDAL and take the top track: data[0].relationships.tracks.data[0].id
    srch, sdict, serr = new_uuid(), new_uuid(), new_uuid()
    acts.append(action("downloadurl", UUID=srch, WFHTTPMethod="GET", ShowHeaders=True,
                       WFURL=text(SEARCH_BASE, V["country"], SEARCH_QUERY, out(enc, "URL Encoded Text")),
                       WFHTTPHeaders=dict_field([("Authorization", bearer), ("Accept", JSONAPI)])))
    # TIDAL answers application/vnd.api+json; coerce it to a dictionary explicitly.
    acts.append(action("detect.dictionary", UUID=sdict, WFInput=var(out(srch, "Contents of URL"))))
    acts.append(get_key(serr, out(sdict, "Dictionary"), "errors"))
    acts += if_cond(out(serr, "Dictionary Value"), 100,
                    fail("TIDAL search failed", out(srch, "Contents of URL")))
    prev = out(sdict, "Dictionary")
    for step in ["data", 0, "relationships", "tracks", "data", 0, "id"]:
        u = new_uuid()
        if step == 0:
            acts.append(action("getitemfromlist", UUID=u, WFItemSpecifier="First Item", WFInput=var(prev)))
            prev = out(u, "Item from List")
        else:
            acts.append(get_key(u, prev, step))
            prev = out(u, "Dictionary Value")
    track_id = prev
    acts += if_cond(track_id, 101, fail("Not found on TIDAL", *label))

    # 5. Add it to the playlist (skip if it's already there).
    body, add, adict, errs = (new_uuid() for _ in range(4))
    acts.append(action("gettext", UUID=body, WFTextActionText=text(
        '{"data":[{"id":"', track_id, '","type":"tracks"}],"meta":{"onDuplicates":"SKIP"}}')))
    acts.append(action("downloadurl", UUID=add, WFHTTPMethod="POST", ShowHeaders=True,
                       WFURL=text(API + "/playlists/", V["playlist_id"], "/relationships/items"),
                       WFHTTPHeaders=dict_field([("Authorization", bearer),
                                                 ("Content-Type", JSONAPI),
                                                 ("Accept", JSONAPI)]),
                       WFHTTPBodyType="File", WFRequestVariable=var(out(body, "Text"))))
    acts.append(action("detect.dictionary", UUID=adict, WFInput=var(out(add, "Contents of URL"))))
    acts.append(get_key(errs, out(adict, "Dictionary"), "errors"))

    # 6. Report.
    gid = new_uuid()
    acts.append(action("conditional", GroupingIdentifier=gid, WFControlFlowMode=0, WFCondition=100,
                       WFInput={"Type": "Variable", "Variable": var(out(errs, "Dictionary Value"))}))
    acts += fail("Couldn't add to TIDAL", out(add, "Contents of URL"))
    acts.append(action("conditional", GroupingIdentifier=gid, WFControlFlowMode=1))
    if test:
        acts.append(notify(("TEST OK: test song added to ", V["playlist_name"])))
        acts.append(stop_and_output("ADDED ", track_id, " to ", V["playlist_name"], " | ",
                                    out(add, "Contents of URL")))
    else:
        acts.append(notify(("Added to ", V["playlist_name"]), *label))
    acts.append(action("conditional", GroupingIdentifier=gid, WFControlFlowMode=2, UUID=new_uuid()))

    return {
        "WFWorkflowActions": acts,
        "WFWorkflowClientVersion": "4610",
        "WFWorkflowMinimumClientVersion": 900,
        "WFWorkflowMinimumClientVersionString": "900",
        "WFWorkflowIcon": {"WFWorkflowIconStartColor": 4282601983,
                           "WFWorkflowIconGlyphNumber": 59446},
        "WFWorkflowImportQuestions": questions,
        "WFWorkflowInputContentItemClasses": (["WFStringContentItem", "WFGenericFileContentItem"]
                                              if test else []),
        "WFWorkflowOutputContentItemClasses": ["WFStringContentItem"] if test else [],
        "WFWorkflowTypes": [],
        "WFQuickActionSurfaces": [],
        "WFWorkflowHasShortcutInputVariables": test,
        "WFWorkflowHasOutputFallback": False,
    }


def build_shortcut(cfg, out_path, shared=False, test=False):
    """Write a signed .shortcut. The file name (minus extension) becomes its name on import."""
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    unsigned = out_path.with_name(".unsigned-" + out_path.name)
    with open(unsigned, "wb") as f:
        plistlib.dump(build_shortcut_plist(cfg, shared=shared, test=test), f, fmt=plistlib.FMT_BINARY)
    try:
        subprocess.run(["shortcuts", "sign", "--mode", "anyone",
                        "--input", str(unsigned), "--output", str(out_path)],
                       check=True, capture_output=True, text=True)
    except subprocess.CalledProcessError as e:
        sys.exit("Signing failed (needs macOS and an iCloud sign-in):\n%s" % (e.stderr or e.stdout))
    finally:
        unsigned.unlink(missing_ok=True)
    # The shared file holds no secrets; a personal one holds your refresh token.
    os.chmod(out_path, 0o644 if shared else 0o600)
    return out_path


# --------------------------------------------------------------------------
# Commands
# --------------------------------------------------------------------------

def cmd_setup(args):
    cfg = json.loads(CONFIG_PATH.read_text()) if CONFIG_PATH.exists() else {}
    print("%s personal setup (your own TIDAL developer app)\n" % APP_NAME)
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

    path = build_shortcut(cfg, SHORTCUT_PATH)
    print("\nDone. Shortcut written to:\n  %s\n" % path)
    print("Next: AirDrop that file to your iPhone, tap 'Add Shortcut', then set")
    print("Settings > Action Button > Shortcut > '%s'." % SHORTCUT_NAME)
    print("\nTest without the phone (adds a test song):  python3 shazam_to_tidal.py add")
    if sys.platform == "darwin":
        subprocess.run(["open", "-R", str(path)])


def mac_notify(message):
    if sys.platform == "darwin":
        subprocess.run(["osascript", "-e", "display notification %s with title %s"
                        % (json.dumps(message), json.dumps(APP_NAME))], capture_output=True)


def cmd_add(args):
    cfg = load_config()
    surprise = args.query is None
    query = TEST_SONG if surprise else args.query
    if surprise:
        print(TEST_NOTICE)
        mac_notify(TEST_NOTICE)
    token = access_token(cfg)
    tid, title = search_track(token, query, cfg["country"])
    if not tid:
        sys.exit("Not found on TIDAL: %s" % ("the test song" if surprise else query))
    status, doc = add_to_playlist(token, cfg["playlist_id"], tid)
    skipped = ((doc or {}).get("meta") or {}).get("skipped")
    what = "the test song" if surprise else "track %s (%s)" % (tid, title)
    print("%s %s -> playlist '%s' [HTTP %s]" % (
        "Already had" if skipped else "Added", what, cfg["playlist_name"], status))


def cmd_build(args):
    path = HERE / (APP_NAME + " Test.shortcut") if args.test else SHORTCUT_PATH
    print("Shortcut written to %s" % build_shortcut(load_config(), path, test=args.test))


def cmd_build_shared(args):
    if args.test:
        path = build_shortcut(None, HERE / (APP_NAME + " Shared Test.shortcut"), shared=True, test=True)
    else:
        path = build_shortcut(None, SHARED_SHORTCUT_PATH, shared=True)
    print("Shortcut written to %s" % path)


def cmd_code(args):
    print(setup_code(load_config()))


def cmd_serve(args):
    """Serve docs/ locally. /callback is the page itself, so the redirect URI
    http://localhost:8765/callback (registered on the TIDAL app) works for testing."""
    docs = str(HERE / "docs")

    class Handler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *a, **kw):
            super().__init__(*a, directory=docs, **kw)

        def do_GET(self):
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path == "/callback":
                self.path = "/index.html" + ("?" + parsed.query if parsed.query else "")
            return super().do_GET()

        def log_message(self, *a):
            pass

    print("Setup page: %s  (Ctrl-C to stop)" % REDIRECT_URI, flush=True)
    http.server.ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()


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
    a.add_argument("query", nargs="?",
                   help='"Title Artist" to search for (default: a surprise test song)')
    a.set_defaults(func=cmd_add)
    b = sub.add_parser("build", help="rebuild your personal .shortcut from config.json")
    b.add_argument("--test", action="store_true", help="text-input variant for `shortcuts run`")
    b.set_defaults(func=cmd_build)
    bs = sub.add_parser("build-shared", help="build the generic docs/%s.shortcut" % APP_NAME)
    bs.add_argument("--test", action="store_true", help="text-input variant for `shortcuts run`")
    bs.set_defaults(func=cmd_build_shared)
    c = sub.add_parser("code", help="print a setup code for config.json (for testing)")
    c.set_defaults(func=cmd_code)
    sv = sub.add_parser("serve", help="serve the setup page at %s for testing" % REDIRECT_URI)
    sv.set_defaults(func=cmd_serve)
    args = p.parse_args()
    try:
        args.func(args)
    except ApiError as e:
        sys.exit(str(e))
    except KeyboardInterrupt:
        sys.exit("\nCancelled.")


if __name__ == "__main__":
    main()
