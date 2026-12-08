# Digimon Story Time Stranger selects 30 fps twice in its startup code. Both calls use the MVGL rate setter with a variable time step.
# Select 60 through the same setter. The engine already computes the CPU frame budget and present interval from that rate.
# The separate Frame Rate option handler still passes its selected value to the setter.
#
# Its PoseManager (three PoseWorker threads) also drops its queue mutex (mutex_A, +0x10) too early in two places:
# 1. WorkerRun (1.2.2 main+0xb7f3b0): when the last worker parks with pending == 0 and sleeping_workers.size() == 3, it sets state = 0 and
#    unlocks mutex_A (+0x168) before locking main_cv_mu (+0x1e4) and clearing main_waiting (+0x04). If a new >=8-job batch starts and main enters
#    WaitAll (setting main_waiting = 1) in that gap, the stale worker clears main_waiting and signals main_cv early, so main runs QueueReset
#    (&queue1, &queue2) unlocked while workers are draining the new batch — either zero-filling queue1 during vec.resize (worker pops NULL and
#    faults at str x25, [x28, #0x380]) or clearing vec.end = vec.begin without decrementing pending (all three workers livelock forever in their
#    mutex_A/mutex_B loop and main blocks forever in WaitAll). Keeping mutex_A held across main_cv_mu preserves strict lock order
#    (WaitAll drops mutex_A before taking main_cv_mu and never takes mutex_A/mutex_B under main_cv_mu).
# 2. Enqueue (1.2.2 main+0xb7ebc0): when state == 0, it unlocks mutex_A (+0x94), reads queue2 size unlocked, writes state = 1 unlocked, and
#    re-locks mutex_A (+0xd0). Keeping mutex_A held across the threshold check and state transition avoids concurrent Enqueue races.
rate = 'Time Stranger 60 fps startup'
pose = 'PoseManager lock scope'
MATCH_CUTS = {'main': [
    # Base game (v0)
    {'name': rate, 'functions': [
        {'size': 0x15c, 'fingerprints': ['7110cb089d184ee746e07423bb977cffb752eb48c3da1cc8d850b00c2459f9e9'],
         'cuts': [(0x104, 'c0038052', '80078052', 'Startup frame rate 30 to 60')]},
        {'size': 0x244, 'fingerprints': ['dbb2d06034e0749b2c8291532054ef15cb87d2e200fc89a7b991ff44fcb8e46b'],
         'cuts': [(0x114, 'c0038052', '80078052', 'Post-initialization frame rate 30 to 60')]},
    ]},
    # Update 1.2.2 (v262144)
    {'name': rate, 'functions': [
        {'size': 0x164, 'fingerprints': ['fca7db2835ba24b05775832221215fb6140c3905a62c48f4c9362b29241eb826'],
         'cuts': [(0x10c, 'c0038052', '80078052', 'Startup frame rate 30 to 60')]},
        {'size': 0x234, 'fingerprints': ['9b66b33d307e1a75c8664fc3bba2c1d7a0c65d239a2ee036e69778a8d69f0d7d'],
         'cuts': [(0x104, 'c0038052', '80078052', 'Post-initialization frame rate 30 to 60')]},
    ]},
    # Base game (v0) and Update 1.2.2 (v262144); v1.2.1 shares the same function layout
    {'name': pose, 'functions': [
        {'size': 0x124, 'fingerprints': ['c51f44f62b48ac83c67f2cc3001751fc29a7e29afbeacfb32be11e63079b2577'],
         'cuts': [
             (0x90, 'e00313aa', '02000014', 'Keep mutex_A locked across queue2 length check'),
             (0xb4, 'f44f42a9', '17000014', 'Unlock mutex_A before returning when queue2 < 8'),
             (0xcc, 'e00313aa', '02000014', 'Skip redundant Lock(mutex_A) while already holding it'),
         ]},
        {'size': 0x794, 'fingerprints': ['cc0baec53b49a68e5aa75555d9ac03e2a16166066422224b4ecf234d5c2eec4c'],
         'cuts': [
             (0x164, 'a0835bf8', '02000014', 'Keep mutex_A locked while signalling main_cv_mu'),
             (0x194, '03000014', '1f2003d5', 'Unlock mutex_A after releasing main_cv_mu'),
         ]},
    ]},
]}

BINDING = [
    {'what': rate, 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
     'checked': 'both startup callers and the engine limiter verified by disassembly on v0 and 1.2.2. Cyber Sleuth 1.0.3 shares neither caller nor the limiter fingerprint',
     'why': "the game selects 30 fps through MVGL's engine setter. The host already respects its one-refresh present interval"},
    {'what': pose, 'now': 'game', 'goal': 'game', 'purpose': 'race',
     'checked': 'PoseManager::WorkerRun, Enqueue, WaitAll, QueueReset and destructor verified by disassembly on v0 and 1.2.2; no other extracted game on the drive contains PoseWorker',
     'why': 'game-level lock-scope races in MVGL PoseManager release mutex_A before signalling main_cv_mu and before checking queue2 / setting state = 1; Horizon mutex and condvar semantics are already satisfied'},
]
