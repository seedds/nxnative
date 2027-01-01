# Baten Kaitos: Eternal Wings and the Lost Ocean (`0100C07018CA6001`)

Program 1 of [Baten Kaitos I & II HD Remaster](../0100C07018CA6000/README.md), update 1.0.3. Its RomFS holds the Baten Kaitos I assets and its own Unity shader variants.

With the `1 GiB` `stdalloc_cap` and `0xCD500000` application pool under `DM_ALIAS_SIZE=0x118000000` (with Horizon pool enforcement active), the Mac run reached alias `+2.27 GiB` and `1.25 GiB` mapped at frame `1500` (the earlier `app_pool 0x40000000` failed under pool enforcement at `0.92 GiB`). Earlier Mac playthrough reached Kalas's conversation with Larikush in the first room after the intro and name entry. See the collection note for the shared settings and build command.
