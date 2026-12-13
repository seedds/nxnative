# MGS4, MGS1 sequence (`0100D0B01C4F4003`)

Program 3 of [Metal Gear Solid 4](../0100D0B01C4F4000/README.md), update
1.4.4 (v393216), SDK 18.3.2. This program includes the regional MGS1 disc
images. The standard GLSLC capture boot gets two runtime shaders from
`subsdk0`. Together with the embedded shaders the Mac build prepared 486.

A standalone M4 Pro boot showed the dock, Snake and the radar at frame 600
(59.6 fps). Frame 8 reported unbound fragment uniform slot 0 for
`e0bd3c058f241f7f`. The [host supplies zeros](../../../docs/reference/rendering.md#an-unbound-uniform-slot-reads-the-zero-bank).
No visible fault was identified in the dock scene. The transition from the
campaign and the return to it remain untested.
