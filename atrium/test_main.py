"""python -m unittest atrium.test_main -v

The command line of python -m atrium (atrium/__main__.py): what it does with arguments it cannot
read. Nothing here runs a command's work."""
import contextlib
import datetime as dt
import io
import unittest
from unittest import mock

from atrium import __main__ as cli
from atrium import digest


class WeekArgumentTest(unittest.TestCase):
    def test_a_week_that_is_not_a_date_is_a_usage_error(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as cm:
            cli.main(["digest", "--week", "next monday"])
        self.assertEqual(cm.exception.code, 2)
        self.assertIn("not a YYYY-MM-DD date", err.getvalue())

    def test_a_week_reaches_the_weekly_digest_as_a_date(self):
        out = io.StringIO()
        with mock.patch.object(digest, "weekly", return_value="ok") as weekly, \
                mock.patch("sys.stdout", out), mock.patch.object(out, "reconfigure", create=True):
            self.assertEqual(cli.main(["digest", "--week", "2026-12-14", "--dry"]), 0)
        weekly.assert_called_once_with(dry=True, week=dt.date(2026, 12, 14))


if __name__ == "__main__":
    unittest.main()
