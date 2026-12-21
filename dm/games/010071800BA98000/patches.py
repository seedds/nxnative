"""Darksiders II native touch-camera observation for the verified main NSO build."""

OBS = {
    # TargetCameraState update: x20 is the camera-state pointer; replay ldr x0, [x0, #0x30].
    "173e2edea9e5d9408b125f2cb3436422": [
        (0x108EE04, 31, "f9401800", "Darksiders II native touch camera: x20 is TargetCameraState*"),
    ],
}
