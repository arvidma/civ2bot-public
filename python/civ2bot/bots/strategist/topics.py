"""What the Strategist's log is about: the topics of its records (stream BOT; civ2bot.logs)."""
from __future__ import annotations

from enum import Enum


class Topic(Enum):
    STRATEGY = "strategy"        # the posture, the grand strategy's allocation, the last resort (berserk) weighed
    PLAN = "plan"                # the turn's plan, one record at the turn's end with everything in fields
    ECONOMY = "economy"          # rates, the luxury the peace wants, upkeep, gold short
    BUILD = "build"              # what the cities build and why, purchases, emergency guards
    CITIES = "cities"            # citizens arranged, cities fed and calmed, celebrations and rapture
    SETTLE = "settle"            # the settlement plan: sites and their worth
    DEFENCE = "defence"          # what each city needs against what it has, the guard posts
    OPERATION = "operation"      # campaigns: planned, staged, timed, turned, ended; theatres and waypoints
    STRIKE = "strike"            # assaults planned and fought, their odds and outcomes, counterstrikes
    UNITS = "units"              # each unit's task, orders and steps
    FERRY = "ferry"              # ships carrying units: plans, legs, reassignments
    AIR = "air"                  # air power: bases and sorties
    DIPLOMACY = "diplomacy"      # attitudes, audiences, negotiations, the image of the other players, embassies
    ESPIONAGE = "espionage"      # agents' missions: investigations, sabotage, revolts incited
    SPACE = "space"              # the space race: our ship, theirs, the launch
    TRADE = "trade"              # caravans and freight: routes, deliveries, goods
    WONDERS = "wonders"          # the wonders of the world
    RESEARCH = "research"        # the research goal and the advances chosen
    GOVERNMENT = "government"    # the government wanted, revolutions
    EVENTS = "events"            # the game's notices that called for no decision of ours
    METRICS = "metrics"          # the turn's figures, one record a turn with the same fields (tools/bench.py reads them)
    STANDING = "standing"        # how we stand, as the World menu shows it: the score, the demographics' ranks
    ADVISORS = "advisors"        # the advisors' reports read in long runs, so that each is exercised
    TURN = "turn"                # the turn's start and end, its time, the moves tally, reads that failed
    MEMORY = "memory"            # the memory taken up after a restart
