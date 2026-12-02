# Parity with a human player

> The API only hands out what the game's windows show a human, and only offers what the windows offer.

That is the project's guiding principle. It makes the matches fair (a bot can meet a human on equal terms), it makes
the bots interesting (they have to explore, scout and guess like we do), and it keeps the API honest: every field must
be something you can point to on the screen.

## What it means in practice

| You get | You do not get |
|---|---|
| your own units and cities in detail | others' units out of sight, their Go To destination, home city or stacking |
| a foreign unit drawn on the map: type, owner, veteran, damage, orders | units inside a foreign city, or below the top one in a stack |
| a foreign city at the size it had **when you last saw it** | the city's buildings, production or current size |
| explored terrain with the **last seen** improvements | unexplored map; what happened under the fog |
| other powers' attitude and treaties, *as the foreign minister puts it* | their treasury and research - without an embassy |
| everything in the advisors' windows | the game's random seed and the AI's internal state |

Actions follow the same rule. An order exists if it is in the Orders menu right now. The stack dialog shows nine units,
the city window eighteen - the tenth and nineteenth cannot be selected, neither by a human nor by a bot.

## The boundary is kept by the game process

The boundary lies in the DLL, not in the Python library: a bot that talks directly to the server learns no more than
one that uses the library. `READ` is only accepted within known regions, and units, cities, civilisations, map tiles
and the game header are served as **sanitised copies** - your own records whole, foreign ones only as far as the map
and the advisors show them, the rest zeroed. The library reads the game's structures and simply sees a world where the
hidden does not exist.

The same save file, read the same way:

| | Foreign units | Foreign cities | Others' gold |
|---|---|---|---|
| debug mode (`CIV2BOT_DEBUG=1`) | 65 | 18 | 1515 |
| bot mode | 5 | 3 | 0 |

The Cheat and Editor menus are refused by the server, and `POST`/`SEND` (arbitrary window messages) exist only in
debug mode.

## When the screen and the memory disagree

The screen wins. One example: others' *attitude* exists as a number in memory, but the foreign minister's words are
not a plain scaling of it, so the world snapshot carries no attitude number and the attitude is read from the foreign
minister's dialog, in the game's own words. The principle in the code reads: *when in doubt, leave it out*.
