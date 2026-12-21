"""Darksiders II Deathinitive Edition native camera touch for one verified main build."""

OBS = {
    # TargetCameraState update: x20 points to the camera state; original instruction is ldr x0, [x0, #0x30].
    "173e2edea9e5d9408b125f2cb3436422": [
        (0x108EE04, 31, "f9401800", "Darksiders II native touch camera: x20 is TargetCameraState*"),
    ],
}
