# METAL GEAR SOLID 4: Guns of the Patriots - Master Collection Version (`0100D0B01C4F4000`)

Japanese release, update 1.4.4 (v393216). Use the base and update together.
The base has only the launcher and database. The update supplies the two
playable programs. Start the NSP script on the folder without `--program`
to keep all four in one application with a shared save.

| Program | Role | SDK |
|---|---|---|
| 0 | Unity 6000.0.25f1 IL2CPP launcher, FMOD and NintendoSDK_movie | 18.3.2 |
| 1 | [Metal Gear Solid 4 Database](../0100D0B01C4F4001/README.md) | 18.3.1 |
| 2 | [Guns of the Patriots](../0100D0B01C4F4002/README.md) | 18.3.2 |
| 3 | [MGS1 sequence](../0100D0B01C4F4003/README.md) | 18.3.2 |

The launcher uses NVN with near depth zero and maps memory directly
(16 MiB system resource). Its 752 shaders come from Unity assets and
`main`. The standard Unity profile layout works without game patches.

## Mac route

Press A on the title screen, choose Game Selection and confirm. With the
supplied Japanese content, even with the launcher in English, the game
starts in Japanese. See [program 2](../0100D0B01C4F4002/README.md) for the
Virtual Range route. The database opens from the second launcher item.

## Validation

On an M4 Pro the launcher started program 2, which reached the Virtual
Range. The database and MGS1 checks
were standalone. Campaign progression, additional language content and iOS
remain untested.
