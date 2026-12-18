"""Offline checks for spotify_control.py: every Spotify client and OAuth call is
mocked, so no network, token cache or real account is touched. Covers the
"not configured" path, play/pause/resume/skip/previous/current_track, search
misses, and that a failing request becomes a message instead of an exception.

    python tests/test_spotify_control.py
"""
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import spotify_control as sc  # noqa: E402

TRACK = {"name": "Song", "uri": "spotify:track:1",
         "artists": [{"name": "A"}, {"name": "B"}]}


class Base(unittest.TestCase):
    def setUp(self):
        self.sp = mock.MagicMock()
        p = mock.patch.object(sc, "_get_client", return_value=self.sp)
        p.start()
        self.addCleanup(p.stop)


class NotConfiguredTests(unittest.TestCase):
    def test_every_action_says_not_configured_without_client(self):
        with mock.patch.object(sc, "_get_client", return_value=None):
            for fn, args in [(sc.play_song, ("x",)), (sc.pause_music, ()),
                             (sc.resume_music, ()), (sc.skip_song, ()),
                             (sc.previous_song, ()), (sc.current_track, ())]:
                with self.subTest(fn=fn.__name__):
                    self.assertEqual(fn(*args), sc._not_configured())

    def test_get_client_none_when_credentials_missing(self):
        with mock.patch.object(sc, "_client", None), \
                mock.patch.dict(sc.os.environ, {}, clear=True), \
                mock.patch.object(sc, "SpotifyOAuth") as oauth:
            self.assertIsNone(sc._get_client())
            oauth.assert_not_called()

    def test_get_client_builds_and_caches_with_credentials(self):
        env = {"SPOTIFY_CLIENT_ID": "id", "SPOTIFY_CLIENT_SECRET": "sec"}
        with mock.patch.object(sc, "_client", None), \
                mock.patch.dict(sc.os.environ, env, clear=True), \
                mock.patch.object(sc.os, "makedirs") as mk, \
                mock.patch.object(sc, "SpotifyOAuth") as oauth, \
                mock.patch.object(sc.spotipy, "Spotify") as spot:
            first = sc._get_client()
            second = sc._get_client()
            self.assertIs(first, spot.return_value)
            self.assertIs(first, second)
            oauth.assert_called_once()
            self.assertEqual(oauth.call_args.kwargs["client_id"], "id")
            mk.assert_called_once()
            spot.assert_called_once()


class ErrorMessageTests(unittest.TestCase):
    def test_no_active_device(self):
        for text in ("NO_ACTIVE_DEVICE", "No active device found"):
            self.assertIn("active device", sc._friendly_error(Exception(text)))

    def test_premium_required(self):
        self.assertIn("Premium", sc._friendly_error(Exception("PREMIUM_REQUIRED")))

    def test_other_error_passes_text_through(self):
        self.assertEqual(sc._friendly_error(Exception("boom")), "Spotify error: boom")


class PlaySongTests(Base):
    def test_plays_first_result(self):
        self.sp.search.return_value = {"tracks": {"items": [TRACK]}}
        self.assertEqual(sc.play_song("song"), "Now playing Song by A, B.")
        self.sp.search.assert_called_once_with(q="song", type="track", limit=1)
        self.sp.start_playback.assert_called_once_with(uris=["spotify:track:1"])

    def test_no_match_does_not_start_playback(self):
        for payload in ({"tracks": {"items": []}}, {}):
            self.sp.search.return_value = payload
            self.assertIn("Couldn't find", sc.play_song("zzz"))
        self.sp.start_playback.assert_not_called()

    def test_failed_search_is_reported_not_raised(self):
        self.sp.search.side_effect = ConnectionError("network down")
        self.assertEqual(sc.play_song("x"), "Spotify error: network down")

    def test_no_active_device_on_playback(self):
        self.sp.search.return_value = {"tracks": {"items": [TRACK]}}
        self.sp.start_playback.side_effect = Exception("NO_ACTIVE_DEVICE")
        self.assertIn("Spotify app is open", sc.play_song("song"))


class TransportTests(Base):
    def test_simple_commands(self):
        cases = [(sc.pause_music, "pause_playback", "Paused."),
                 (sc.resume_music, "start_playback", "Resumed."),
                 (sc.skip_song, "next_track", "Skipped to the next track."),
                 (sc.previous_song, "previous_track",
                  "Went back to the previous track.")]
        for fn, method, expected in cases:
            with self.subTest(fn=fn.__name__):
                self.assertEqual(fn(), expected)
                getattr(self.sp, method).assert_called_once_with()

    def test_failures_become_messages(self):
        for fn, method in [(sc.pause_music, "pause_playback"),
                           (sc.resume_music, "start_playback"),
                           (sc.skip_song, "next_track"),
                           (sc.previous_song, "previous_track"),
                           (sc.current_track, "current_playback")]:
            with self.subTest(fn=fn.__name__):
                getattr(self.sp, method).side_effect = Exception("PREMIUM_REQUIRED")
                self.assertIn("Premium", fn())


class CurrentTrackTests(Base):
    def test_playing_and_paused(self):
        self.sp.current_playback.return_value = {"item": TRACK, "is_playing": True}
        self.assertEqual(sc.current_track(), "Song by A, B -- playing.")
        self.sp.current_playback.return_value = {"item": TRACK, "is_playing": False}
        self.assertEqual(sc.current_track(), "Song by A, B -- paused.")

    def test_nothing_playing(self):
        for payload in (None, {}, {"item": None}):
            self.sp.current_playback.return_value = payload
            self.assertEqual(sc.current_track(), "Nothing is currently playing.")


if __name__ == "__main__":
    unittest.main()
