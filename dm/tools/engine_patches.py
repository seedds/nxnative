# The rewriter's engine-wide function patches: fixes of middleware code (Unity, Unreal, ...) that hold for every game shipping that engine code, matched by function
# (dm/tools/nso_match.py) in every game's module of the named kind, whatever the profile and with no build ID. dm/tools/patch_nso.py applies them as it does
# sdk_patches.py's MATCH_CUTS (and engine-wide MATCH_STUBS): with a plain line (no red) where nothing matches, as most games ship other engines. A game's own
# patches.py holds what only that game needs; sdk_patches.py holds Nintendo's SDK. Profiles can also import a shared rule to opt in.

import os
import sys

_tools_dir = os.path.dirname(os.path.abspath(__file__))
if _tools_dir not in sys.path:
    sys.path.insert(0, _tools_dir)

from patches.engine_hal_basil import (
    _hal_basil_add_hash as _hal_basil_add_hash,
    _hal_basil_create_master_hash as _hal_basil_create_master_hash,
    _hal_basil_exec_hash as _hal_basil_exec_hash,
    _hal_basil_onsetup_fmt as _hal_basil_onsetup_fmt,
    _locate_hal_basil_init,
    hal_basil_initialize_base_system,
)
from patches.engine_idtech import (
    _locate_idtech_adaptive_present,
    _locate_idtech_immediate_tick_scale,
    _locate_idtech_offline_blas,
    idtech_adaptive_present,
    idtech_immediate_tick_scale,
)
from patches.engine_ktgl import (
    _boot_sysload_hold,
    _ktgl_upload_retry_tries as _ktgl_upload_retry_tries,
    _locate_boot_sysload_hold,
    _locate_ktgl_batch_inflate_tasks,
    _locate_ktgl_kids_read_ahead,
    _locate_ktgl_upload_buffer,
    ktgl_batch_inflate_tasks,
    ktgl_kids_read_ahead_reserve,
    ktgl_upload_buffer_retry,
)
from patches.engine_misc import (
    _locate_anvil_indirect_count_barrier,
    _locate_gsys_model_cmd_pool,
    _locate_saber_visibility_barrier,
    _locate_unreal_movie_end_marker,
    anvil_indirect_count_barrier,
    gsys_model_cmd_pool_round,
    saber_visibility_barrier,
    trinity_refresh_rate as trinity_refresh_rate,
    unreal_movie_end_marker,
)
from patches.engine_monolith import (
    locate_monolith_region_lock,
    locate_monolith_region_lock_s2,
)
from patches.engine_redengine import (
    _locate_redengine_histogram_clear_barrier_3x,
    _locate_redengine_histogram_clear_barrier_404,
    _locate_redengine_va_reserve,
    redengine_histogram_clear_barrier_37,
    redengine_histogram_clear_barrier_404,
)
from patches.engine_snowdrop import (
    _locate_snowdrop_histogram_clear_barrier,
    _locate_snowdrop_unused_slot_pool,
    snowdrop_histogram_clear_barrier,
)
from patches.engine_unity import (
    _locate_unity_fmod_output_stream_double_start,
    _locate_unity_renderer_cleanup,
    _unity_fmod_double_start,
    _unity_srp_recursive_str as _unity_srp_recursive_str,
    locate_unity_2018_threaded_stream_buffer,
    unity_wait_before_renderer_release,
)
from patches.game_bf2 import (
    bf2_camera_binding as bf2_camera_binding,
    bf2_camera_step as bf2_camera_step,
    bf2_simulation_binding as bf2_simulation_binding,
    bf2_simulation_step as bf2_simulation_step,
)
from patches.game_misc import (
    _locate_lunar_control_buffer as _locate_lunar_control_buffer,
    _locate_peace_walker_60_fps as _locate_peace_walker_60_fps,
    _locate_peace_walker_render_thread_sync as _locate_peace_walker_render_thread_sync,
    lets_go_frame_period_binding as lets_go_frame_period_binding,
    lets_go_frame_periods as lets_go_frame_periods,
    lunar_control_buffer_cursor as lunar_control_buffer_cursor,
    lunar_control_buffer_cursor_binding as lunar_control_buffer_cursor_binding,
    peace_walker_60_fps as peace_walker_60_fps,
    peace_walker_60_fps_binding as peace_walker_60_fps_binding,
    peace_walker_render_thread_sync as peace_walker_render_thread_sync,
    peace_walker_render_thread_sync_binding as peace_walker_render_thread_sync_binding,
    sonic_forces_render_binding as sonic_forces_render_binding,
    sonic_forces_render_divisor as sonic_forces_render_divisor,
    sora_allocator_reservation as sora_allocator_reservation,
    sora_allocator_reservation_binding as sora_allocator_reservation_binding,
)
from patches.game_smo import (
    smo_opening_init_order as smo_opening_init_order,
    smo_opening_init_order_binding as smo_opening_init_order_binding,
)
from patches.game_swsh import (
    sword_shield_battle_timing as sword_shield_battle_timing,
    sword_shield_path_binding as sword_shield_path_binding,
    sword_shield_path_lifetime as sword_shield_path_lifetime,
    sword_shield_scheduler as sword_shield_scheduler,
    sword_shield_scheduler_binding as sword_shield_scheduler_binding,
    sword_shield_timing_binding as sword_shield_timing_binding,
    sword_shield_ui_and_curves as sword_shield_ui_and_curves,
)
from patches.game_totk import (
    totk_screen_pick_finalization as totk_screen_pick_finalization,
    totk_screen_pick_finalization_binding as totk_screen_pick_finalization_binding,
)


MATCH_CUTS = {'main': [
    # Unity 6000.0's Switch 2 FMOD backend (OutputAudioStream::init) calls GetOutputStreamState / StartOutputStream / OutputPolled::start before returning, and
    # FMOD::SystemI::init then calls OutputAudioStream::startCallback() which calls OutputPolled::start() a second time on the same OutputPolled object. Both
    # 'FMOD mixer thread's are pinned to Horizon core 1 at priority 30, so Horizon serializes them; on Darwin pthreads they race in OutputPolled::mixThread,
    # sharing one mix buffer and dropping ~50% of 1024-frame blocks in WriteOutputStream (constant 46.875 Hz static with 0 underruns; GitHub issue #4617).
    # NOPping those 7 instructions in OutputAudioStream::init matches Unity 6000.3.7f1's upstream fix (Harvest Moon: Echoes of Teradea).
    # Checked: Dave the Diver Switch 2 v1.0.5.1111 (Unity 6000.0.52f1, main+0x1e1a4ec) and Overcooked 2 Switch 2 1.0.19 (Unity 6000.0.46f1, main+0x234502c);
    # Harvest Moon: Echoes of Teradea 1.1.0 (Unity 6000.3.7f1) has no premature start in init and is cleanly skipped.
    {'name': _unity_fmod_double_start, 'locate': _locate_unity_fmod_output_stream_double_start},

    # Gust's Atelier Lydie & Suelle boot scene (original and DX) stalls in state 2 waiting on the 1.0 s "Loading System Data" banner timer when SaveLoadNX_ExecuteSystemLoad
    # finishes reading SYSTEM_DATA in under one 60 Hz frame on fast storage so the banner never opens. NOPping the timer-wait cbnz lets state 2 run dialog->Close() (a no-op
    # when unopened) and advance to state 3.
    # Checked: Atelier Lydie & Suelle DX 1.0.0 (main+0x132620) and 1.0.3 (main+0x1329b0; 5/5 Mac boots), original 1.0.0 (main+0x115fb0) and 1.0.7 (main+0x121840; 6/6 Mac boots);
    # no match on Atelier Ryza, Atelier Ryza 2, Atelier Lulua, or Layton's Mystery Journey.
    {'name': _boot_sysload_hold, 'locate': _locate_boot_sysload_hold},

    # Unity 2018's ThreadedStreamBuffer, the ring buffer every Unity worker thread is fed through (UnityGfxDeviceWorker, BatchDeleteObjects, ...), wakes a sleeping side with a Dekker
    # handshake on two words. The reader that finds nothing to read sets its "reader sleeping" flag (+0x118) with a store-release and loads the write position (+0x80) again before
    # sleeping on its semaphore; a writer stores the write position with a store-release and then checks that flag. The mirror pair: a writer short of space sets "writer sleeping"
    # (+0xd8) and loads the read position (+0x40) again, and the reader stores the read position and checks that flag. The second access of each side is a plain ldr, and AArch64
    # lets a plain load complete before an earlier store-release is visible (store → load order needs a load-acquire or a barrier), so both sides can read the old value and neither
    # wakes the other. The Switch's Cortex-A57 did not show it; on Apple cores it happened within seconds in 3 of 5 Mac runs of FINAL FANTASY CRYSTAL CHRONICLES Remastered Edition:
    # the main thread posts a command to UnityGfxDeviceWorker and waits on that command's semaphore while the worker sleeps on its own with the command in the buffer, every other
    # thread then waits on the main thread and the game never presents a frame. Each of those plain loads becomes a load-acquire (ldar), which a store-release before it orders after
    # the store: 14 of 14 runs booted and kept presenting (the game's note). The cause is in the engine's code, which the rewriter changes deliberately.
    # Checked 2026-11-09: FINAL FANTASY CRYSTAL CHRONICLES Remastered Edition 1.0.3 (Unity 2018.4.2f1) and 1.0.0, and Raging Loop 1.0.0 (Unity 2018.3.10f1).
    # Checked 2026-11-20: Untitled Goose Game 1.1.2 (Unity 2018.4.1f1) and Thronebreaker 1.0.2 (Unity 2018.4.2f1).
    # Checked 2026-12-23: Katamari Damacy REROLL 1.2 (Unity 2018.1.2f1): the same four functions with other registers, the two stack slots swapped and a spin limit of 1,000; without
    # the load-acquires it stopped before its first frame in 3 of 6 starts on an M2 Max, with them it started 4 of 4 times. The same rule finds all eight loads in R-Type Dimensions EX 1.2.0
    # (Unity 2018.1.9f1) and Bad North 2.00 (Unity 2018.4.0f1), which the earlier instruction words missed too; those two were not seen to stop.
    # Unity 2017.4 (Cuphead, AI: THE SOMNIUM FILES, RS3) and Ori 1.2.1 have other code there, cleanly skipped (MatchError).
    {'name': 'Unity 2018 ThreadedStreamBuffer: load-acquires after its store-releases',
     'locate': locate_unity_2018_threaded_stream_buffer},

    # REDengine 3 (The Witcher 3: Wild Hunt) reserves a 48 GiB address region in DT_INIT_ARRAY[0] without checking the result, then bumps four sub-ranges sequentially out of it:
    # 8 GiB for the small-block slab allocator (which pre-commits exactly 340 x 1 MiB slabs = 340 MiB once and recycles them), 32 GiB for the main TLSF heap (initial commit
    # 0x6e900000 = 1.7275 GiB, growing in 4 MiB steps, TLSF table sized dynamically from end - start), 33.7 MiB (0x21b0000) for a fixed TLSF pool, and 40 MiB for a 2 x 20 MiB pool.
    # Nothing places fixed offsets inside the 48 GiB region. On iOS without the extended-virtual-addressing entitlement, the 48 GiB reservation fails and the first 1 MiB commit
    # traps with 0xe03. Shrinking the reservation to 2.75 GiB (384 MiB small-block + 2.25 GiB TLSF + 73.7 MiB fixed pools = 2.697 GiB) leaves >530 MiB of TLSF growth headroom
    # (more than the Switch's 3.21 GiB app pool can physically commit beside the fixed and GPU pools) and ~615 MiB of room for separate regions inside the standard 4.375 GiB iPhone
    # alias region. Marked alias_only so the Mac loader restores the original 48 / 8 / 32 GiB instructions under its 64 GiB alias region (GitHub issue #3384).
    # Motor / id Tech 7+ on Switch 2 ("Kiwi") ships pre-baked compressed NVIDIA hardware BVH BLASes (r_accelerationStructureEnableOfflineKiwi=1),
    # decompressed on CPU and relocated via nvnCommandBufferRelocateAccelerationStructure. Opaque NVIDIA BVH blobs cannot run on Apple Silicon Metal GPUs;
    # forcing the CVar's GetBool() readers to 0 falls back to the engine's own runtime nvnCommandBufferBuildAccelerationStructures path from model geometry.
    {'name': 'Motor/id Tech offline NVIDIA BLAS disable (build Metal BLASes at runtime)',
     'locate': _locate_idtech_offline_blas},

    {'name': 'REDengine 3 virtual address reservation: 48 GiB → 2.75 GiB for iOS alias region',
     'alias_only': True,
     'locate': _locate_redengine_va_reserve},

    # Snowdrop's memory-system startup in Mario + Rabbids Sparks of Hope (main+0x94260 in 1.6.2225577, main+0x940b0 in 1.0.2011220) reserves a pool of
    # 4,194,304 272-byte slots (1.0625 GiB) before Snowdrop's three-pool page allocator runs. No code allocates from it (only startup and teardown reference
    # the pool, and gameplay commits none of it), yet inside an iPhone's 4.375 GiB alias region it pushes Snowdrop's 3.75 GiB three-pool reservation past the
    # end of the alias region (4.88 GiB total at static init, crashing at main+0x164990 before nnMain, GitHub issue #1635; and with a 3 GiB layout, starving
    # UI node contexts of address space, GitHub issue #483). Shrinking it to 65,536 slots (17 MiB) keeps the pool intact while leaving headroom for the three
    # page pools and UI contexts across updates and regional SKUs. Marked alias_only so 64 GiB Mac hosts restore the original instruction at load.
    {'name': 'Snowdrop unused 272-byte slot pool: 4,194,304 → 65,536 slots for iOS alias region',
     'alias_only': True,
     'locate': _locate_snowdrop_unused_slot_pool},

    # Monolith creates several ml::Memory::Region heaps (including CloudData and LayerData) through Region::create's wrapper with isThreadSafe=0 (w3=wzr) and immediately
    # queues concurrent async DevFileThread loads into them. On Switch all four DevFileThread workers share Core 1 at equal priority 46 so mspace_malloc never overlaps; on
    # nxnative they run on separate cores, corrupting CloudData's dlmalloc treebin at startup, shd_cloud.wishp for a delayed CLD_MDL_CALC null dereference, or LayerData's
    # shader/texture buffers for a FlushDataCache SIGBUS (GitHub issue #796; 9/25 unpatched XCDE 1.1.2 Mac boots crashed → 0/30 patched). Checked offline on Xenoblade
    # Chronicles: Definitive Edition 1.1.2 (main+0x6f6758) and Xenoblade Chronicles 2: Torna 1.0.0 (main+0x893c20) and 2.0.1 (main+0x6e8eec).
    # Switch 2 Monolith builds (Xenoblade Chronicles 2 – Nintendo Switch 2 Edition 3.0.1, main+0xbd8a6c and main+0xbd8470) strip all region debug names, expand Region::create
    # for the 60 GB virtual allocator, and have 15+ unlocked callers call Region::create_impl directly; implementation 2 anchors on /monolib/shader/cloud/shd_cloud.wishp and
    # enables bit 1 in both Region::create_impl and Region::register atomically.
    {'name': 'Monolith ml::Memory::Region: enable recursive mutex for concurrent DevFileThread loads',
     'locate': locate_monolith_region_lock},
    {'name': 'Monolith ml::Memory::Region: enable recursive mutex for concurrent DevFileThread loads',
     'locate': locate_monolith_region_lock_s2},
]}


MATCH_STUBS = {'main': [
    {'name': 'Unreal movie end marker timing',
     'anchor': 'UE4 Switch movie::Decoder::AcquireOutputBufferIndex handler with shared video interval and EOS check',
     'locate': _locate_unreal_movie_end_marker,
     'stub': unreal_movie_end_marker,
     'reviewed': [
         {'site_off': 0x78, 'raw_off': 0x70, 'flags_sp': 0xc, 'scratch_reg': 9, 'site_word': 0x3954daa9},  # Travis Strikes Again 0.1 & 1.2.1
     ]},
    {'name': 'Saber visibility barrier',
     'anchor': 'Saber visibility pass-6/0/2/3 dispatches and NVN command-buffer barrier GOT',
     'locate': _locate_saber_visibility_barrier,
     'stub': saber_visibility_barrier,
     'others': ['direct', 'indirect', 'barrier'],
     'reviewed': [
         {'clear_off': 0x40c, 'pass0_off': 0x44c, 'test_off': 0x4b8, 'renderer_off': 0x638, 'barrier_off': 0x70},  # WWZ 1.0.8
         {'clear_off': 0x40c, 'pass0_off': 0x44c, 'test_off': 0x4b8, 'renderer_off': 0xe68, 'barrier_off': 0x70},  # WWZ 1.0.0
     ]},
    {'name': 'id Tech adaptive gameplay present interval',
     'anchor': 'id Tech 6 CVar GOTs (r_swapInterval, com_fixedTic, com_adaptiveTick) and idSessionLocal::GetState',
     'locate': _locate_idtech_adaptive_present,
     'stub': idtech_adaptive_present,
     'others': ['clock', 'session getter'],
     'reviewed': [
         {
             'site_off': 0xf4, 'orig_word': 'e8031f32', 'tst_word': 0x7200029f,
             'r_floor': 8, 'r_req': 9, 'r_flag': 20, 'scratch': (10, 11, 12),
             'fixed_tic': 0x4882c78, 'adaptive_tick': 0x48817d8, 'session': 0x487c830, 'timing': 0x487cad0,
             'cvar_val_off': 0x30, 'timing_flag_off': 0x24, 'vtable_off': 0x60, 'state_off': 0xf0, 'live_play': 20,
         },  # DOOM (2016) 1.4.1
     ]},
    {'name': 'id Tech immediate adaptive tick scale',
     'anchor': 'id Tech 6 com_adaptiveTickMaxHz microsecond immediate ticker and 0.96f fmadd literal',
     'locate': _locate_idtech_immediate_tick_scale,
     'stub': idtech_immediate_tick_scale,
     'reviewed': [
         {'site_off': 0x78, 'orig_word': '013d4ebd', 's_reg': 1},  # DOOM (2016) 1.4.1
         {'site_off': 0xac, 'orig_word': '22194bbd', 's_reg': 2},  # DOOM (2016) 1.0
     ]},
    {'name': 'gsys ModelResource command pool request rounded to backing pool size',
     'anchor': 'gsys::ModelResource::create +0x203 align-4 command-pool alloc -> GPUMemBlockBase::allocImpl -> agl::GPUMemMgr::alloc',
     'locate': _locate_gsys_model_cmd_pool,
     'stub': gsys_model_cmd_pool_round,
     'others': ['GPUMemBlockBase::allocImpl', 'GPUMemMgr::alloc'],
     'reviewed': [
         {'site_off': 0xc1c, 'src_reg': 8, 'adrp_off': 0x2c, 'ldr_off': 0x34, 'flags_off': 0x80, 'min_pool_off': 0x78},  # BotW 1.9.0
     ]},
    {'name': 'KTGL compressed stream parallel inflate batching',
     'anchor': 'KTGL unbatched 16 KiB parallel compressed-stream inflate reader',
     'locate': _locate_ktgl_batch_inflate_tasks,
     'stub': ktgl_batch_inflate_tasks,
     'reviewed': [
         {'cap_off': 0x84, 'loop_off': 0x140, 'next_off': 0x2a0, 'r_chunks': 26, 'r_rem': 24, 'r_total': 23, 'r_done': 19, 'loop_word': '981a60f9'},  # Hyrule Warriors: Age of Imprisonment v0 / v196608
     ]},
    {'name': 'KIDS resource scheduler read-ahead heap reserve',
     'anchor': 'KIDSResourceScheduler async read-ahead atomic limit check and heap->Allocate(vtable +0x30)',
     'locate': _locate_ktgl_kids_read_ahead,
     'stub': ktgl_kids_read_ahead_reserve,
     'reviewed': [
         {'call_off': 0x26c, 'alloc_reg': 8},  # Hyrule Warriors: Age of Calamity 1.4.1 (v458752)
         {'call_off': 0x168, 'alloc_reg': 8},  # Atelier Yumia v0 / v327680
         {'call_off': 0x164, 'alloc_reg': 8},  # DYNASTY WARRIORS: ORIGINS v0
         {'call_off': 0x144, 'alloc_reg': 8},  # Wo Long: Fallen Dynasty Complete Edition v0
     ]},
    {'name': 'KTGL texture upload buffer OOM retry',
     'anchor': 'KTGL NVN upload buffer allocation (size + 0x1c8, pool flags 0x22) and nn::os::SleepThread PLT',
     'locate': _locate_ktgl_upload_buffer,
     'others': ('SleepThread',),
     'stub': ktgl_upload_buffer_retry,
     'reviewed': [
         {'call_off': 0x118, 'alloc_reg': 8},  # Hyrule Warriors: Age of Calamity 1.4.1 (v458752)
         {'call_off': 0xac, 'alloc_reg': 8},   # Atelier Lydie & Suelle DX v0 / v196608
         {'call_off': 0xb8, 'alloc_reg': 8},   # Atelier Yumia v0 / v327680
         {'call_off': 0xbc, 'alloc_reg': 8},   # DYNASTY WARRIORS: ORIGINS v0
         {'call_off': 0xc8, 'alloc_reg': 9},   # Wo Long: Fallen Dynasty Complete Edition v0
     ]},
    {'name': 'HAL Basil BaseSystem initialization precedes Info setup',
     'anchor': 'HAL Basil Parallel.Manager Add/ExecuteAndWait registration hashes, task runner, and UiSys.Master OnSetup',
     'locate': _locate_hal_basil_init,
     'stub': hal_basil_initialize_base_system,
     'others': ['execute and wait', 'task runner', 'create master', 'ui onsetup'],
     'scratch': 128,
     'reviewed': [
         {'args_offset': 0x80, 'add_prologue': 'ff0302d1', 'execute_prologue': 'f657bda9', 'runner_prologue': 'ff4307d1', 'onsetup_call_off': 0x98},  # Kirby and the Forgotten Land
         {'args_offset': 0x88, 'add_prologue': 'ff0302d1', 'execute_prologue': 'fd7bbda9', 'runner_prologue': 'ff4307d1', 'onsetup_call_off': 0x98},  # Kirby's Dream Buffet / RTDLD
     ]},
    {'name': 'Unity renderer cleanup after culling',
     'anchor': 'Unity 2019.3 SRP render-cameras wrapper, cleanup_frame cull-results array, and fence drain',
     'locate': _locate_unity_renderer_cleanup,
     'stub': unity_wait_before_renderer_release,
     'others': ['render cameras', 'release renderers', 'cleanup frame', 'free cull results', 'destroy cull state', 'wait for culling'],
     'reviewed': [
         {'render_call_off': 0x14, 'arr_off': 0x10138, 'cnt_off': 0x10148},  # Fitness Boxing 2 1.0.0 & 1.2.0 (2019.3.2f1), Cultist Simulator (2019.3.15f1)
     ]},
    {'name': 'Anvil indirect culling count barrier',
     'anchor': 'FillBatchInstanceBufferLayout clear binder and cull binder in Anvil culling pass',
     'locate': _locate_anvil_indirect_count_barrier,
     'stub': anvil_indirect_count_barrier,
     'others': ('clear', 'cull'),
     'reviewed': [
         {'clear_call': 0x4c, 'cull_call': 0x7c, 'ctx_reg': 19, 'cmd_off': 0x258, 'cbuf_off': 0x18, 'barrier': 0x8c53978},  # Immortals Fenyx Rising 1.3.4
     ]},
    {'name': 'REDengine 3 luminance histogram clear barrier',
     'anchor': 'REDengine 3 4.04 ClearBuffer helper and nvnCommandBufferBarrier(0x21) tail-call wrapper',
     'locate': _locate_redengine_histogram_clear_barrier_404,
     'stub': redengine_histogram_clear_barrier_404,
     'others': ('barrier',),
     'reviewed': [
         {'ret_off': 0xb8},  # The Witcher 3: Wild Hunt 4.04b (0100E67012924000 v262144)
     ]},
    {'name': 'REDengine 3 luminance histogram clear barrier',
     'anchor': 'REDengine 3.x inlined histogram fill dispatch and post-fill nvnCommandBufferBarrier(0x21)',
     'locate': _locate_redengine_histogram_clear_barrier_3x,
     'stub': redengine_histogram_clear_barrier_37,
     'reviewed': [
         {'fill_off': 0x6f4, 'dev_off': 0x708, 'lookup_off': 0x798, 'barrier_off': 0x7c0,
          'lookup': (0x5286e309, 0x72a00029, 0x52845e0a, 0xb8696909, 0x51000529, 0x9baa2128, 0x529e6c09, 0x72a00ec9, 0xf8696908)},
     ]},
    {'name': 'Snowdrop luminance histogram clear barrier',
     'anchor': 'Gfx_Histogram::Compute histogram_compute_clear -> histogram_compute dispatch pair and NVN barrier GOT',
     'locate': _locate_snowdrop_histogram_clear_barrier,
     'stub': snowdrop_histogram_clear_barrier,
     'reviewed': [
         {'clear_call': 0x1a4, 'fill_call': 0x1f4, 'ctx_reg': 20, 'disp_reg': 8, 'fill_disp_reg': 8,
          'cbuf_off': 0x2828, 'bar_got': 0x73b98ac},  # Mario + Rabbids Sparks of Hope 1.6.2225577 (v393216)
         {'clear_call': 0x1a4, 'fill_call': 0x1f4, 'ctx_reg': 20, 'disp_reg': 8, 'fill_disp_reg': 8,
          'cbuf_off': 0x2828, 'bar_got': 0x6af55e4},  # Mario + Rabbids Sparks of Hope 1.0.2011220 (v0)
     ]},
]}
