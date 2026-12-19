"""spotify_control.py: every public function, success and failure, with spotipy mocked.

No network, no OAuth, no cache file: _get_client is patched or the env is empty.
"""
import unittest
from unittest.mock import MagicMock, patch

import spotify_control as sc


def reset_client():
    sc._client = None


class NotConfigured(unittest.TestCase):
    def setUp(self):
        reset_client()
        self.addCleanup(reset_client)
        env = patch.dict(sc.os.environ, {}, clear=True)
        env.start()
        self.addCleanup(env.stop)

    def test_every_function_says_not_configured_without_touching_spotipy(self):
        with patch.object(sc.spotipy, "Spotify") as spotify, patch.object(sc, "SpotifyOAuth") as oauth:
            outs = [sc.play_song("x"), sc.pause_music(), sc.resume_music(),
                    sc.skip_song(), sc.previous_song(), sc.current_track()]
        for out in outs:
            self.assertIn("SPOTIFY_CLIENT_ID", out)
        spotify.assert_not_called()
        oauth.assert_not_called()


class GetClient(unittest.TestCase):
    def setUp(self):
        reset_client()
        self.addCleanup(reset_client)

    def test_builds_once_and_caches_when_configured(self):
        env = {"SPOTIFY_CLIENT_ID": "id", "SPOTIFY_CLIENT_SECRET": "sec"}
        with patch.dict(sc.os.environ, env), patch.object(sc.os, "makedirs"), \
                patch.object(sc, "SpotifyOAuth") as oauth, patch.object(sc.spotipy, "Spotify") as spotify:
            first = sc._get_client()
            second = sc._get_client()
        self.assertIs(first, second)
        spotify.assert_called_once()
        self.assertEqual(oauth.call_args.kwargs["client_id"], "id")
        self.assertEqual(oauth.call_args.kwargs["scope"], sc.SCOPE)

    def test_missing_secret_means_no_client(self):
        with patch.dict(sc.os.environ, {"SPOTIFY_CLIENT_ID": "id"}, clear=True):
            self.assertIsNone(sc._get_client())


class FriendlyError(unittest.TestCase):
    def test_known_and_unknown_errors(self):
        self.assertIn("active device", sc._friendly_error(Exception("NO_ACTIVE_DEVICE")))
        self.assertIn("active device", sc._friendly_error(Exception("No active device found")))
        self.assertIn("Premium", sc._friendly_error(Exception("PREMIUM_REQUIRED")))
        self.assertEqual(sc._friendly_error(Exception("kaput")), "Spotify error: kaput")


class WithClient(unittest.TestCase):
    def setUp(self):
        self.sp = MagicMock()
        p = patch.object(sc, "_get_client", return_value=self.sp)
        p.start()
        self.addCleanup(p.stop)

    def track(self):
        return {"name": "Song", "uri": "spotify:track:1",
                "artists": [{"name": "A"}, {"name": "B"}]}

    def test_play_song_success(self):
        self.sp.search.return_value = {"tracks": {"items": [self.track()]}}
        self.assertEqual(sc.play_song("song"), "Now playing Song by A, B.")
        self.sp.start_playback.assert_called_once_with(uris=["spotify:track:1"])

    def test_play_song_no_match_does_not_start_playback(self):
        self.sp.search.return_value = {"tracks": {"items": []}}
        self.assertIn("Couldn't find", sc.play_song("zzz"))
        self.sp.start_playback.assert_not_called()

    def test_play_song_api_error_is_friendly(self):
        self.sp.search.return_value = {"tracks": {"items": [self.track()]}}
        self.sp.start_playback.side_effect = Exception("NO_ACTIVE_DEVICE")
        self.assertIn("active device", sc.play_song("song"))

    def test_simple_controls_success(self):
        cases = [(sc.pause_music, "pause_playback", "Paused."),
                 (sc.resume_music, "start_playback", "Resumed."),
                 (sc.skip_song, "next_track", "Skipped to the next track."),
                 (sc.previous_song, "previous_track", "Went back to the previous track.")]
        for fn, method, text in cases:
            with self.subTest(fn=fn.__name__):
                self.assertEqual(fn(), text)
                getattr(self.sp, method).assert_called_once()

    def test_simple_controls_report_errors(self):
        cases = [(sc.pause_music, "pause_playback"), (sc.resume_music, "start_playback"),
                 (sc.skip_song, "next_track"), (sc.previous_song, "previous_track")]
        for fn, method in cases:
            with self.subTest(fn=fn.__name__):
                getattr(self.sp, method).side_effect = Exception("PREMIUM_REQUIRED")
                self.assertIn("Premium", fn())

    def test_current_track_playing_paused_and_idle(self):
        item = {"name": "Song", "artists": [{"name": "A"}]}
        self.sp.current_playback.return_value = {"item": item, "is_playing": True}
        self.assertEqual(sc.current_track(), "Song by A -- playing.")
        self.sp.current_playback.return_value = {"item": item, "is_playing": False}
        self.assertEqual(sc.current_track(), "Song by A -- paused.")
        self.sp.current_playback.return_value = None
        self.assertEqual(sc.current_track(), "Nothing is currently playing.")
        self.sp.current_playback.return_value = {"item": None}
        self.assertEqual(sc.current_track(), "Nothing is currently playing.")

    def test_current_track_error(self):
        self.sp.current_playback.side_effect = Exception("boom")
        self.assertEqual(sc.current_track(), "Spotify error: boom")


if __name__ == "__main__":
    unittest.main()
