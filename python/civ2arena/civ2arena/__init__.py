"""civ2arena: running matches of bots - the compose file and its seats, the supervisor's rules, the log server and
its store, the results and standings, the machine's capacity and the spectators' scoreboard. It runs on the host and
drives the containers; the bots themselves run in their sandboxes with civ2bot alone."""

__version__ = "0.11.0"         # released together with civ2bot and the Strategist (tools/unit.py checks)
