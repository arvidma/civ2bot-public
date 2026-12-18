#!/usr/bin/env python3
"""The log of the matches: the one way to read it, and to say what is kept.

  tools/logs.py follow [--match M] [--source seat2] [filters]   the records as they come (every level can be followed)
  tools/logs.py turn TURN [--match M] [--source seat2] [filters] one turn: the bot's plan, its actions, the summary
  tools/logs.py summary [--match M] [--source seat2] [--turns A-B]  each turn's actions, their time, the commands and the time waiting for replies
  tools/logs.py query [--match M] [filters] [--json]            the records the filters select
  tools/logs.py rules [show | check | add SELECTORS LEVEL | remove N]   what the log server keeps
  tools/logs.py topics                                           the streams and the topics declared in each
  tools/logs.py matches                                          the matches with a log
  tools/logs.py serve | start | status                           the log server: run here, start detached, its state
  tools/logs.py budget                                           each match's disk use against its budget
  tools/logs.py standing [--match M] [--source seatN] [--measure M,...] [--stage N]   how the Strategist stood:
                     every match - median ranks per level and stage of the game; one match - each seat turn by turn

Filters: --level LEVEL (the least), --stream STREAM, --topic TOPIC, --bot NAME, --turns A-B. The names are the
constants' (logs.Level, logs.Stream, the topics declared: `tools/logs.py topics`); a name that is not one of them is
refused with the names that are. --match is the match's name (tools/arena.py --game-name); without it, the match
whose log was written last. The log and its rules: docs/guides/logging.md.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "python" / p) for p in ("civ2bot", "civ2arena")]   # the projects it imports

from civ2bot.logs import ApiTopic, Ending, Level, Stream  # noqa: E402
from civ2arena import logserver, logstore  # noqa: E402
from civ2arena.arena import ARENA_DIR  # noqa: E402
from civ2arena.logstore import Entry, Query, Rule, RulesError  # noqa: E402
from civ2arena import standing  # noqa: E402
from civ2bot.advisors import Measure  # noqa: E402


def level_name(text: str) -> Level:
    try:
        return Level[text.upper()]
    except KeyError:
        raise argparse.ArgumentTypeError(f"{text!r} is no level; the levels: {', '.join(Level.__members__)}") from None


def stream_name(text: str) -> Stream:
    try:
        return Stream[text.upper()]
    except KeyError:
        raise argparse.ArgumentTypeError(f"{text!r} is no stream; the streams: {', '.join(Stream.__members__)}") from None


def turn_range(text: str) -> tuple[int, int]:
    a, _, b = text.partition("-")
    try:
        return int(a), int(b or a)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r}: a turn or a range of turns, A-B") from None


def check_topic(topic: str | None, stream: Stream | None) -> str | None:
    if topic is None:
        return None
    topic = topic.upper().replace(" ", "_")
    known = logstore.declared_topics()
    names = known[stream] if stream is not None else set().union(*known.values())
    if topic not in names:
        where = f"stream {stream.name}" if stream is not None else "any stream"
        raise SystemExit(f"error: topic {topic!r} is not declared in {where}; known: {', '.join(sorted(names))}")
    return topic


def the_match(name: str | None) -> str:
    if name is not None:
        return logstore.match_name(name)
    found = [m for m in logstore.matches() if not m.startswith("_server")]
    if not found:
        raise SystemExit("error: no match has a log yet (arena/logs/ is empty)")
    return found[0]


def query_of(args: argparse.Namespace) -> Query:
    return Query(the_match(args.match), args.source, args.level, args.stream, check_topic(args.topic, args.stream),
                 args.bot, args.turns)


def show(e: Entry, many_sources: bool, fields: bool = True) -> str:
    who = f"{e.source:<10} " if many_sources else ""
    text = who + e.record.as_text(with_data=fields)
    tb = e.record.data.get("traceback") or e.record.data.get("stacks")
    if isinstance(tb, str):
        text += "\n    " + tb.rstrip().replace("\n", "\n    ")
    return text


# --- commands ------------------------------------------------------------------------------------------------

def measure_names(text: str) -> tuple[Measure, ...]:
    """--measure: the Demographics' measures by their constants' names (or the tables' short names), comma-separated."""
    short = {v: m for m, v in standing.SHORT.items()}
    out = []
    for word in (w.strip() for w in text.split(",") if w.strip()):
        found = Measure.__members__.get(word.upper().replace(" ", "_")) or short.get(word.lower())
        if found is None:
            raise argparse.ArgumentTypeError(f"{word!r} is not a measure; known: {', '.join(Measure.__members__)}")
        out.append(found)
    return tuple(out)


def cmd_standing(args: argparse.Namespace) -> int:
    measures = args.measure or tuple(Measure)
    if args.match is None:
        found = standing.gather(source=args.source)
        if not found:
            print("no standing has been logged yet")
            return 1
        seats = {(s.match, s.seat) for s in found}
        print(f"{len(seats)} strategist seats in {len({m for m, _ in seats})} matches: the median rank per measure "
              f"(1 = first), score and peoples known, per level and {args.stage} turns of the game")
        for line in standing.stage_table(standing.by_stage(found, measures, args.stage), measures, args.stage):
            print(line)
        return 0
    match = logstore.match_name(args.match)
    found = standing.gather([match], args.source)
    if not found:
        print(f"{match}: no standing logged")
        return 1
    for seat in sorted({s.seat for s in found}):
        rows = [s for s in found if s.seat == seat]
        level = rows[0].difficulty.value if rows[0].difficulty else "level unknown"
        print(f"{match} {seat} ({level})")
        for line in standing.seat_rows(rows, measures):
            print(line)
        print()
    return 0


def cmd_follow(args: argparse.Namespace) -> int:
    q = query_of(args)
    print(f"following {q.match}" + (f" {q.source}" if q.source else "") + " (ctrl-c ends)", file=sys.stderr)
    try:
        for e in logstore.follow(q):
            print(show(e, q.source is None, not args.brief), flush=True)
    except KeyboardInterrupt:
        pass
    return 0


def cmd_turn(args: argparse.Namespace) -> int:
    args.turns = (args.turn, args.turn)
    q = query_of(args)
    entries = logstore.read(q)
    if not entries:
        print(f"nothing of turn {args.turn} in {q.match}" + (f" {q.source}" if q.source else ""))
        return 1
    for e in entries:
        print(show(e, q.source is None, not args.brief))
    return 0


def cmd_summary(args: argparse.Namespace) -> int:
    q = Query(the_match(args.match), args.source, Level.INFO, Stream.API, ApiTopic.SUMMARY.name, None, args.turns)
    rows = logstore.read(q)
    if not rows:
        print("no turn summaries (the library writes one when a bot's turn changes)")
        return 1
    print(f"{'source':<10} {'turn':>5} {'actions':>8} {'not done':>9} {'acting s':>9} {'commands':>9} {'replies s':>10}"
          f"  slowest")
    for e in rows:
        d = e.record.data
        actions = d.get("actions", {})
        n = sum(a["count"] for a in actions.values()) if isinstance(actions, dict) else 0
        not_done = sum(c for a in actions.values() for k, c in a.get("endings", {}).items()
                       if k not in (Ending.DONE.name, Ending.SPENT.name)) \
            if isinstance(actions, dict) else 0
        commands = d.get("commands", {})
        calls = sum(c["count"] for c in commands.values()) if isinstance(commands, dict) else 0
        acting, replies = float(str(d.get("action_seconds", 0))), float(str(d.get("reply_seconds", 0)))
        slow = d.get("slowest", [])
        top = f"{slow[0]['action']} {slow[0]['seconds']} s" if isinstance(slow, list) and slow else ""
        print(f"{e.source:<10} {e.record.turn or 0:>5} {n:>8} {not_done:>9} {acting:>9.1f} {calls:>9} {replies:>10.1f}  {top}")
    return 0


def cmd_query(args: argparse.Namespace) -> int:
    q = query_of(args)
    for e in logstore.read(q):
        if args.json:
            print(json.dumps({"match": e.match, "source": e.source, **json.loads(e.record.to_json())},
                             ensure_ascii=False))
        else:
            print(show(e, q.source is None, not args.brief))
    return 0


def cmd_rules(args: argparse.Namespace) -> int:
    try:
        rules = logstore.read_rules()
    except RulesError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    own = [r for r in rules if r not in logstore.DEFAULT_RULES]
    if args.action in (None, "show"):
        print("defaults:")
        for r in logstore.DEFAULT_RULES:
            print(f"     {r}")
        print(f"{logstore.RULES_FILE.relative_to(ROOT)}:" + ("" if own else " (none)"))
        for i, r in enumerate(own, 1):
            print(f"  {i:>2} {r}")
        return 0
    if args.action == "check":
        print(f"{len(own)} rules, every name known")
        return 0
    if args.action == "add":
        if not args.level:
            print("error: rules add needs --level", file=sys.stderr)
            return 2
        stream = args.stream
        rule = Rule(args.level, args.match, args.source, stream, args.bot, check_topic(args.topic, stream))
        own.append(rule)
    elif args.action == "remove":
        if args.number is None or not 1 <= args.number <= len(own):
            print(f"error: give the number of a rule (1-{len(own)}): tools/logs.py rules show", file=sys.stderr)
            return 2
        own.pop(args.number - 1)
    try:
        logstore.write_rules(own)
    except RulesError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    print("the log server takes the rules up within a second:")
    return cmd_rules(argparse.Namespace(action="show"))


def cmd_topics(args: argparse.Namespace) -> int:
    for stream, names in logstore.declared_topics().items():
        print(f"{stream.name:<11} {', '.join(sorted(names)) or '(none declared yet)'}")
    return 0


def cmd_matches(args: argparse.Namespace) -> int:
    for m in logstore.matches():
        print(f"{m:<20} {', '.join(logstore.sources(m))}")
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    pid = logserver.running_pid()
    print(f"log server: {'running, pid ' + str(pid) if pid is not None else 'not running (tools/logs.py start)'}")
    waiting = 0
    for d in sorted(ARENA_DIR.iterdir()) if ARENA_DIR.is_dir() else ():
        box = d / "log"
        if logstore.SOURCE_DIR.fullmatch(d.name) and box.is_dir():
            size = sum(p.stat().st_size for p in box.glob("*.jsonl"))
            waiting += size
            print(f"  outbox {d.name:<24} {len(list(box.glob('*.jsonl')))} file(s), {size // 1024} KiB")
    return 0


def cmd_budget(args: argparse.Namespace) -> int:
    """Each match's logs, data directories and saves against the budget: MATCH_BUDGET while it runs, FINISHED_BUDGET
    once it has ended in order (its log compressed: no recorder left)."""
    print(f"{'match':<24} {'kept':>8} {'recorder':>9} {'data':>8} {'saves':>8} {'total':>8}  (MB)")
    for m in logstore.matches():
        if m.startswith("_server"):
            continue
        u = logstore.usage(m)
        finished = u.recorder == 0 and not logstore.data_dirs(m)
        limit = logstore.FINISHED_BUDGET if finished else logstore.MATCH_BUDGET
        over = "  OVER " + ("the finished budget" if finished else "the budget") if u.total > limit else ""
        print(f"{m:<24} {u.kept / 1e6:>8.1f} {u.recorder / 1e6:>9.1f} {u.data / 1e6:>8.1f} {u.saves / 1e6:>8.1f} "
              f"{u.total / 1e6:>8.1f}{over}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    filters = argparse.ArgumentParser(add_help=False)
    filters.add_argument("--match", help="the match's name (tools/arena.py --game-name); '' for the one without")
    filters.add_argument("--source", help="seatN, referee or supervisor (default: every source)")
    filters.add_argument("--level", type=level_name, default=Level.TRACE, help="the least level shown")
    filters.add_argument("--stream", type=stream_name)
    filters.add_argument("--topic")
    filters.add_argument("--bot")
    filters.add_argument("--brief", action="store_true", help="without the fields")
    f = sub.add_parser("follow", parents=[filters], help="the records as they come")
    f.set_defaults(fn=cmd_follow, turns=None)
    t = sub.add_parser("turn", parents=[filters], help="one turn, every record kept or recorded")
    t.add_argument("turn", type=int)
    t.set_defaults(fn=cmd_turn)
    s = sub.add_parser("summary", help="each turn's actions and commands")
    s.add_argument("--match")
    s.add_argument("--source")
    s.add_argument("--turns", type=turn_range)
    s.set_defaults(fn=cmd_summary)
    q = sub.add_parser("query", parents=[filters], help="the records the filters select")
    q.add_argument("--turns", type=turn_range)
    q.add_argument("--json", action="store_true", help="one JSON object a line")
    q.set_defaults(fn=cmd_query)
    r = sub.add_parser("rules", help="what the log server keeps")
    r.add_argument("action", nargs="?", choices=["show", "check", "add", "remove"])
    r.add_argument("number", nargs="?", type=int, help="remove: the rule's number (rules show)")
    r.add_argument("--match")
    r.add_argument("--source")
    r.add_argument("--stream", type=stream_name)
    r.add_argument("--bot")
    r.add_argument("--topic")
    r.add_argument("--level", type=level_name)
    r.set_defaults(fn=cmd_rules)
    sub.add_parser("topics", help="the streams and their declared topics").set_defaults(fn=cmd_topics)
    sub.add_parser("matches", help="the matches with a log").set_defaults(fn=cmd_matches)
    sub.add_parser("serve", help="run the log server in this process").set_defaults(fn=lambda a: logserver.serve())
    sub.add_parser("start", help="start the log server detached, if it is not running").set_defaults(
        fn=lambda a: print(f"log server: pid {logserver.ensure_running()}") or 0)
    sub.add_parser("status", help="the log server and the outboxes waiting").set_defaults(fn=cmd_status)
    sub.add_parser("budget", help="each match's disk use against its budget").set_defaults(fn=cmd_budget)
    st = sub.add_parser("standing", help="how the Strategist stood: per level and stage over every match, or one "
                                         "match's seats turn by turn")
    st.add_argument("--match", help="one match: its seats turn by turn (without it: every match, summed up)")
    st.add_argument("--source", help="one seat (seatN)")
    st.add_argument("--measure", type=measure_names, help="the measures shown, e.g. GNP,LITERACY (default all)")
    st.add_argument("--stage", type=int, default=standing.STAGE_TURNS, help="turns in a stage of the summary")
    st.set_defaults(fn=cmd_standing)
    args = ap.parse_args()
    if getattr(args, "turns", None) is None and "turns" not in vars(args):
        args.turns = None
    result: int = args.fn(args)
    return result


if __name__ == "__main__":
    os.umask(0o002)
    sys.exit(main())
