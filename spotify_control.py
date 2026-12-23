"""
Denisse -- Spotify playback control (play/pause/skip/search), via the
official Web API through the `spotipy` package.

Opt-in like Inworld's voice: with no SPOTIFY_CLIENT_ID/SECRET set, every
function here just returns a clear "not configured" message instead of
touching the network. Requires a free Spotify Developer app (client ID +
secret, see .env.example) and a Spotify Premium account -- the Web API's
playback-control endpoints (play/pause/skip) are Premium-only; a free
account can search but the "no active device"-style errors will show up
for actual playback.

First real call opens a one-time browser login (spotipy's standard OAuth
flow) so you can authorize Denisse against your own Spotify account; the
resulting token is cached at memory/.spotify_cache and silently refreshed
after that -- no repeated logins. The redirect URI that login returns to
has to match one registered on the Spotify Developer app, so it, the scope,
the cache file and every sentence returned are data: runtime.defaults.json
"spotify", overridden in config.json settings.runtime (AGENTS.md Rule 0).

Also needs the Spotify app itself open and playing (or at least active)
on some device -- "Spotify Connect" only controls a device that's already
running, it doesn't launch one. Pair with the existing open_application
tool if Spotify isn't open yet.
"""

import os

import spotipy
from spotipy.oauth2 import SpotifyOAuth

import runtime_config

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# The reason codes and message Spotify's Web API puts in a playback error
# (its protocol, not wording): which of them means what to tell him.
_API_ERRORS = (("no_active_device", ("NO_ACTIVE_DEVICE", "No active device")),
               ("premium_required", ("PREMIUM_REQUIRED",)))

_client = None


def _cfg() -> dict:
    return runtime_config.get("spotify")


def _say(key, /, **fields) -> str:
    return runtime_config.wording("spotify", key, **fields)


def cache_path() -> str:
    """The login token cache: config's cache_file, under the repo unless absolute."""
    p = os.path.expanduser(_cfg()["cache_file"])
    return os.path.normpath(p if os.path.isabs(p) else os.path.join(BASE_DIR, p))


# The names these values had as module constants, still readable as
# spotify_control.SCOPE etc. by anything that imports them; each is the
# configured value at the moment it is read.
_CONFIG_NAMES = {"REDIRECT_URI": lambda: _cfg()["redirect_uri"], "SCOPE": lambda: _cfg()["scope"],
                 "CACHE_PATH": cache_path}


def __getattr__(name):
    if name in _CONFIG_NAMES:
        return _CONFIG_NAMES[name]()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def _get_client() -> "spotipy.Spotify | None":
    global _client
    if _client is not None:
        return _client
    client_id = os.environ.get("SPOTIFY_CLIENT_ID")
    client_secret = os.environ.get("SPOTIFY_CLIENT_SECRET")
    if not client_id or not client_secret:
        return None
    cache = cache_path()
    os.makedirs(os.path.dirname(cache), exist_ok=True)
    auth = SpotifyOAuth(
        client_id=client_id,
        client_secret=client_secret,
        redirect_uri=_cfg()["redirect_uri"],
        scope=_cfg()["scope"],
        cache_path=cache,
    )
    _client = spotipy.Spotify(auth_manager=auth)
    return _client


def _not_configured() -> str:
    return _say("not_configured")


def _friendly_error(e: Exception) -> str:
    msg = str(e)
    for key, markers in _API_ERRORS:
        if any(m in msg for m in markers):
            return _say(key)
    return _say("error", error=msg)


def _artists(item: dict) -> str:
    return _say("artist_separator").join(a["name"] for a in item["artists"])


def play_song(query: str) -> str:
    """Search for a track and start playing it on whatever device is
    currently active in Spotify."""
    sp = _get_client()
    if sp is None:
        return _not_configured()
    try:
        results = sp.search(q=query, type="track", limit=_cfg()["search_limit"])
        items = ((results or {}).get("tracks") or {}).get("items") or []
        if not items:
            return _say("no_match", query=query)
        track = items[0]
        sp.start_playback(uris=[track["uri"]])
        return _say("now_playing", name=track["name"], artists=_artists(track))
    except Exception as e:
        return _friendly_error(e)


def _command(method: str, done: str) -> str:
    """One no-argument playback call; `done` is the wording key for success."""
    sp = _get_client()
    if sp is None:
        return _not_configured()
    try:
        getattr(sp, method)()
        return _say(done)
    except Exception as e:
        return _friendly_error(e)


def pause_music() -> str:
    return _command("pause_playback", "paused")


def resume_music() -> str:
    return _command("start_playback", "resumed")


def skip_song() -> str:
    return _command("next_track", "skipped")


def previous_song() -> str:
    return _command("previous_track", "previous")


def current_track() -> str:
    sp = _get_client()
    if sp is None:
        return _not_configured()
    try:
        playback = sp.current_playback()
        if not playback or not playback.get("item"):
            return _say("nothing_playing")
        item = playback["item"]
        state = _say("state_playing" if playback.get("is_playing") else "state_paused")
        return _say("current", name=item["name"], artists=_artists(item), state=state)
    except Exception as e:
        return _friendly_error(e)
