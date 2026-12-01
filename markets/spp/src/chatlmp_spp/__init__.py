"""Chat LMP market package for SPP (Southwest Power Pool, Integrated Marketplace): the plug-in `spp`.

- `chatlmp_spp.plugin`: `PLUGIN` (a core plug-in that requires `markets`) and `MARKET` (the registry's market).
- `chatlmp_spp.market`: `build(day)`, the `chatlmp_markets.Market` built from the parameter tables on a day.
- `chatlmp_spp.tables`: the dated parameter tables in `params/` and a typed reader.
- `chatlmp_spp.rules`: SPP's rule modules; `chatlmp_spp.backcast.ladder`: the back-cast ladder.
- `chatlmp_spp.data`: one adapter per portal product family, into typed records with canonical UTC interval ends.
- `chatlmp_spp.files`: the portal products the package reads (file names, headers, portal pages), your files folder
  and the terms; `chatlmp spp import --files PATH` copies your downloads there (`<data>/spp/files`). The package ships
  no downloader.

Importing this package reads no table and does not import the core.
"""
