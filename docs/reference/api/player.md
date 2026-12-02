# Player

The entry point to the bot API. The domains are reached as attributes (`p.world`, `p.units` ...); the general layer is also here: dialogs, menus, windows, clicks, save/load.

::: civ2bot.player

`Civ2Client` is the layer below `Player`: the line protocol to the bot server, which a bot reaches through `p.client`
for what the domains do not cover (`version()`).

::: civ2bot.client.Civ2Client
