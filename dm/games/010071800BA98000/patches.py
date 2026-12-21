"""Darksiders II native touch-camera observation for the verified main NSO build."""

OBS = {
    # TargetCameraState update: x20 is the camera-state pointer; replay ldr x0, [x0, #0x30].
    "173e2edea9e5d9408b125f2cb3436422": [
        (0x108EE04, 31, "f9401800", "Darksiders II native touch camera: x20 is TargetCameraState*"),
    ],
}

# This observation is deliberately build-bound: its instruction and camera-state layout
# were verified only against the exact main build above. Do not generalize it to updates
# until the camera update function and state fields have been rechecked.
BINDING = [
    {'what': 'Darksiders II native touch-camera observation', 'now': 'build', 'goal': 'unreviewed',
     'purpose': 'runtime',
     'why': 'the observation uses a fixed main offset and the verified build-specific camera-state layout; no other Darksiders II build has been checked'},
]
