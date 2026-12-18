"""What the game asks for a purchase: one estimate for every part of the bot that counts on gold - the broker's
purchases, the spaceship's parts, the last resort's attackers and transports. Two models of one price let the last
resort count a Cannon at 120 gold where the broker paid 320 for it. The formula is the library's
(`production.estimated_price`)."""
from __future__ import annotations

from civ2bot.production import estimated_price as estimated_price, unit_price as unit_price   # the game's purchase price

#: gold a spaceship part's shield costs, bought with shields already in the box (a part bought from an empty one costs
#: twice as much, and no city that builds parts buys one from an empty box)
PART_GOLD_PER_SHIELD = estimated_price(80, 1, wonder=True) / 80
