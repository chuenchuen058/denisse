"""spotify_control: each command maps to the right Spotify Web API call, the
"not configured" path never builds a client, and API errors become friendly text.

    .venv\\Scripts\\python.exe scripts\\test_spotify_control.py
The Spotify client is a Mock; no network, no credentials, no OAuth login.
"""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DENISSE_VAULT", tempfile.mkdtemp(prefix="spotify_vault_"))
import runtime_config  # noqa: E402
import spotify_control  # noqa: E402

TRACK = {"name": "Song", "uri": "spotify:track:1", "artists": [{"name": "A"}, {"name": "B"}]}
COMMANDS = {  # tool function -> (client method it must call)
    "pause_music": "pause_playback",
    "resume_music": "start_playback",
    "skip_song": "next_track",
    "previous_song": "previous_track",
}


class Base(unittest.TestCase):
    def setUp(self):
        self.sp = Mock()
        p = patch.object(spotify_control, "_get_client", return_value=self.sp)
        p.start()
        self.addCleanup(p.stop)


class CommandMapping(Base):
    def test_simple_commands_call_their_api_method(self):
        for func, method in COMMANDS.items():
            with self.subTest(func):
                self.sp.reset_mock()
                out = getattr(spotify_control, func)()
                getattr(self.sp, method).assert_called_once_with()
                self.assertFalse(out.startswith("Spotify"), out)

    def test_play_song_searches_then_plays_first_hit(self):
        self.sp.search.return_value = {"tracks": {"items": [TRACK]}}
        out = spotify_control.play_song("some song")
        self.sp.search.assert_called_once_with(q="some song", type="track", limit=1)
        self.sp.start_playback.assert_called_once_with(uris=["spotify:track:1"])
        self.assertEqual(out, "Now playing Song by A, B.")

    def test_play_song_no_match_does_not_play(self):
        self.sp.search.return_value = {"tracks": {"items": []}}
        out = spotify_control.play_song("zzz")
        self.sp.start_playback.assert_not_called()
        self.assertIn("Couldn't find", out)

    def test_current_track_states(self):
        self.sp.current_playback.return_value = {"item": TRACK, "is_playing": True}
        self.assertEqual(spotify_control.current_track(), "Song by A, B -- playing.")
        self.sp.current_playback.return_value = {"item": TRACK, "is_playing": False}
        self.assertTrue(spotify_control.current_track().endswith("paused."))
        self.sp.current_playback.return_value = None
        self.assertEqual(spotify_control.current_track(), "Nothing is currently playing.")


class Errors(Base):
    def test_api_errors_become_friendly_text(self):
        cases = {"NO_ACTIVE_DEVICE": "active device", "PREMIUM_REQUIRED": "Premium",
                 "boom": "Spotify error: boom"}
        for raw, expect in cases.items():
            with self.subTest(raw):
                self.sp.pause_playback.side_effect = Exception(raw)
                self.assertIn(expect, spotify_control.pause_music())

    def test_error_in_search_is_caught(self):
        self.sp.search.side_effect = Exception("No active device found")
        self.assertIn("active device", spotify_control.play_song("x"))


class NotConfigured(unittest.TestCase):
    def test_no_credentials_means_no_client_and_clear_message(self):
        env = {k: v for k, v in os.environ.items()
               if k not in ("SPOTIFY_CLIENT_ID", "SPOTIFY_CLIENT_SECRET")}
        with patch.dict(os.environ, env, clear=True), \
             patch.object(spotify_control, "_client", None), \
             patch.object(spotify_control.spotipy, "Spotify") as sp_cls:
            funcs = list(COMMANDS) + ["current_track"]
            for func in funcs:
                self.assertIn("isn't set up", getattr(spotify_control, func)())
            self.assertIn("isn't set up", spotify_control.play_song("x"))
            sp_cls.assert_not_called()


class Login(unittest.TestCase):
    """What the one-time login is built from: config, not constants."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="spotify_cfg_"))
        self.cfg = self.dir / "config.json"
        self.cfg.write_text("{}", encoding="utf-8")
        for p in (patch.dict(os.environ, {"DENISSE_CONFIG": str(self.cfg), "SPOTIFY_CLIENT_ID": "id",
                                          "SPOTIFY_CLIENT_SECRET": "secret"}),
                  patch.object(spotify_control, "_client", None),
                  patch.object(spotify_control.spotipy, "Spotify"),
                  patch.object(spotify_control, "SpotifyOAuth")):
            self.oauth = p.start()
            self.addCleanup(p.stop)
        runtime_config.reload()
        self.addCleanup(runtime_config.reload)

    def configure(self, **values):
        self.cfg.write_text(json.dumps({"settings": {"runtime": {"spotify": values}}}), encoding="utf-8")
        runtime_config.reload()

    def test_shipped_login_values(self):
        # The shipped cache file is under the repo's own memory/: the folder
        # is not made here, only asked for.
        with patch.object(spotify_control.os, "makedirs") as makedirs:
            spotify_control._get_client()
        makedirs.assert_called_once_with(str(ROOT / "memory"), exist_ok=True)
        kw = self.oauth.call_args.kwargs
        self.assertEqual(kw["redirect_uri"], "http://127.0.0.1:8888/callback")
        self.assertEqual(kw["scope"], "user-modify-playback-state user-read-playback-state")
        self.assertEqual(kw["cache_path"], str(ROOT / "memory" / ".spotify_cache"))
        self.assertEqual((kw["client_id"], kw["client_secret"]), ("id", "secret"))

    def test_login_values_follow_config(self):
        cache = self.dir / "tokens" / "cache"
        self.configure(redirect_uri="http://127.0.0.1:9999/back", scope="user-read-playback-state",
                       cache_file=str(cache), wording={"paused": "Stopped for now."})
        client = spotify_control._get_client()
        kw = self.oauth.call_args.kwargs
        self.assertEqual(kw["redirect_uri"], "http://127.0.0.1:9999/back")
        self.assertEqual(kw["scope"], "user-read-playback-state")
        self.assertEqual(kw["cache_path"], str(cache))
        self.assertTrue(cache.parent.is_dir())
        self.assertIs(spotify_control._get_client(), client)  # built once
        self.oauth.assert_called_once()
        self.assertEqual(spotify_control.pause_music(), "Stopped for now.")
        # The constants' old names read the same configured values.
        self.assertEqual((spotify_control.REDIRECT_URI, spotify_control.SCOPE, spotify_control.CACHE_PATH),
                         ("http://127.0.0.1:9999/back", "user-read-playback-state", str(cache)))
        with self.assertRaises(AttributeError):
            spotify_control.NO_SUCH_NAME


class OddResults(Base):
    def test_search_with_no_tracks_section_is_no_match(self):
        for result in (None, {}, {"tracks": None}, {"tracks": {"items": None}}):
            with self.subTest(result=result):
                self.sp.search.return_value = result
                self.assertIn("Couldn't find", spotify_control.play_song("zzz"))
        self.sp.start_playback.assert_not_called()


if __name__ == "__main__":
    unittest.main()
