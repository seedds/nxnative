# GRIME II 1.3.19000 (v0). The first-run license prefab loads through Unity's
# async queue. Bootstrap starts an inactive menu scene first, which blocks the
# queue if it reaches the activation gate before the license request completes.
from nso_asm import ADRP, B, BEQ, BL, CBNZW, MOVX, STRX


def order_first_run_loads(ctx):
    # Bootstrap.<Preload>.MoveNext sets preloadFinished before requesting the
    # scene. Keep that store so the splash can show the license. Use the game's
    # saved-acceptance check to keep parallel scene loading on repeat boots.
    load_site = 0x2d31dd8
    resume_site = 0x2d31128
    ctx.site(load_site, 'a8d903d0')    # adrp x8, the Addressables type slot
    ctx.site(resume_site, '1f150071')  # cmp w8, #5
    slot = ctx.address(load_site)
    here, emit = ctx.here, ctx.emit
    start = here()
    wait = start + 3 * 4
    load = wait + 5 * 4
    emit(MOVX(0, 31))
    emit(BL(here(), 0x2b0e760))       # GUI_EulaHandler.get_Accepted
    emit(CBNZW(0, here(), load))
    assert here() == wait
    emit(0x394122c8)                 # ldrb w8, [x22, #0x48] (splashFinished)
    emit(CBNZW(8, here(), load))
    emit(STRX(31, 19, 3))            # yield null (clear the current object)
    emit(0x528000c8)                 # mov w8, #6 (new coroutine state)
    emit(B(here(), 0x2d31f54))       # store state, return true
    assert here() == load
    emit(ADRP(8, here(), slot))
    emit(B(here(), load_site + 4))   # original scene load with activateOnLoad=false

    resume = here()
    emit(0x7100191f)                 # cmp w8, #6
    emit(BEQ(here(), resume + 4 * 4))
    emit(0x7100151f)                 # cmp w8, #5 (original state dispatch)
    emit(B(here(), resume_site + 4))
    emit(MOVX(22, 20))              # dispatch has the Bootstrap instance in x20
    emit(B(here(), wait))

    ctx.put(load_site, [B(load_site, start)], 'finish the first-run license before queuing the inactive menu scene')
    ctx.put(resume_site, [B(resume_site, resume)], 'resume first-run preload after its license wait')


STUBS = {'84f418985659f64a9a056a212ca8d5ed': order_first_run_loads}

BINDING = [
    {'what': 'First-run license loads before the inactive menu scene', 'now': 'build', 'goal': 'game', 'purpose': 'runtime',
     'why': "GRIME II's startup coroutines can each wait for the other; future builds could carry the patch via a verified function match of that state machine",
     'checked': 'fresh-save Mac boot through the agreement and title, and saved-acceptance boot with parallel scene loading'},
]
