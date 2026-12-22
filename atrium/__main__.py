"""python -m atrium <command>

  context [--lane LANE]  print the shared context pack (lanes and default: atrium/config.json)
  credits [--days N]     list decision lines in the vault that don't say who decided (exit 1 if any)
  snapshot [--out DIR]   write the Atrium Hub page's tables (default .review/hub)
  capture                Claude Code hook (stdin): save the session into the vault
  digest [--since HOURS] [--dry]
                         save what happened on this laptop since the last digest into the vault
  digest --weekly [--week YYYY-MM-DD] [--dry]
                         save each project's digest of the last finished week (or the week of
                         that date), once per project and week
  digest --results [--week YYYY-MM-DD] [--dry]
                         save the weekly results digest (what got measured or shipped, with numbers)
  digest --morning [--dry]
                         after a night with idle refills, what Orchestra's autopilot picked
                         and how it went, once a day into the day's chat note
  hub-save FILE          save the hub chat's digest (markdown FILE) into the vault
  suggest [--dry-run]    print the Do next card's 3 suggestions for now (writes nothing)
  live [--port N] [--open]
                         serve the live Atrium page on this laptop (loopback only, read-only)
  import-chats --link-existing [--dry-run] [--vault DIR]
                         link existing chat notes to their day/handoff/project notes, and list
                         them in their day notes (any other args: python -m atrium.import_chats)
"""
import argparse
import datetime as dt
import sys

from . import conf, context, credits, snapshot


def _day(s: str) -> dt.date:
    """--week's value; a date that cannot be read is argparse's usage error, not a traceback."""
    try:
        return dt.date.fromisoformat(s)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a YYYY-MM-DD date: {s!r}") from None


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else list(argv)
    if argv[:1] == ["import-chats"]:
        from . import import_chats
        return import_chats.main(argv[1:])
    ap = argparse.ArgumentParser(prog="python -m atrium", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("context")
    c.add_argument("--lane", default=conf.section("context")["default_lane"], choices=context.LANES)
    k = sub.add_parser("credits"); k.add_argument("--days", type=int, default=conf.section("credits")["default_days"])
    sn = sub.add_parser("snapshot"); sn.add_argument("--out", default=None)
    sub.add_parser("capture")
    dg = sub.add_parser("digest")
    dg.add_argument("--since", type=float, default=None, metavar="HOURS")
    dg.add_argument("--dry", action="store_true")
    dg.add_argument("--weekly", action="store_true")
    dg.add_argument("--week", default=None, type=_day, metavar="YYYY-MM-DD")
    dg.add_argument("--morning", action="store_true")
    dg.add_argument("--results", action="store_true")
    hs = sub.add_parser("hub-save"); hs.add_argument("file")
    sg = sub.add_parser("suggest"); sg.add_argument("--dry-run", action="store_true")
    lv = sub.add_parser("live"); lv.add_argument("--port", type=int, default=None)
    lv.add_argument("--open", action="store_true")
    a = ap.parse_args(argv)
    if a.cmd == "context":
        sys.stdout.reconfigure(encoding="utf-8")
        print(context.show(a.lane))
        return 0
    if a.cmd == "capture":
        from . import capture
        return capture.main()
    if a.cmd == "digest":
        from . import digest
        sys.stdout.reconfigure(encoding="utf-8")
        if a.morning:
            print(digest.morning(dry=a.dry))
        elif a.results:
            from . import results
            print(results.run(dry=a.dry, week=a.week))
        elif a.weekly or a.week:
            print(digest.weekly(dry=a.dry, week=a.week))
        else:
            print(digest.run(since_hours=a.since, dry=a.dry))
        return 0
    if a.cmd == "suggest":
        from . import suggest
        return suggest.main(dry_run=a.dry_run)
    if a.cmd == "live":
        from . import live
        return live.serve(port=a.port, open_browser=a.open)
    if a.cmd == "hub-save":
        from pathlib import Path
        from . import chatlog
        out = chatlog.save("hub", Path(a.file).read_text(encoding="utf-8"))
        print(f"saved {out['note']}" + (f" (not committed: {out['error']})" if out["error"] else ""))
        return 0 if out["committed"] else 1
    if a.cmd == "snapshot":
        from pathlib import Path
        from . import usage_ledger as tokens
        print(snapshot.write(Path(a.out) if a.out else None))
        tokens.save()  # the tokens ledger in .review, so totals outlive the session logs
        return 0
    bad = credits.check(a.days)
    for f, n, line in bad:
        print(f"{f}:{n}: {line}")
    print(conf.section("credits")["summary"].format(n=len(bad)))
    return 1 if bad else 0


if __name__ == "__main__":
    from pathlib import Path
    sys.path.append(str(Path(__file__).resolve().parent.parent))  # no_window.py, at the repo root
    import no_window  # no console window for git and the like
    no_window.install()
    sys.exit(main())
