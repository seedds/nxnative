# dm/host unit tests in one command: make -C dm/host/tests run (takes seconds; build output goes to build/ and is not committed)
B = build
PYTHON ?= python3
# SAN: extra compiler flags for a sanitizer or coverage build (make asan, make tsan-threads and make coverage below set it, with B = a build folder of their own); empty otherwise
SAN ?=
CLANG = clang $(SAN)
# stderr that the plain run hides is kept in sanitizer builds: the sanitizers report there
QUIET = $(if $(findstring -fsanitize,$(SAN)),,2>/dev/null)
.DEFAULT_GOAL := run
# Runtime game profile header lives in dm/host/game_profile.h (GAME= is no longer required to compile host tests)
GINC = -I..
$(B)/t_fs $(B)/t_fs_case $(B)/t_fs_commit_list $(B)/t_fs_commit_list_tsan: ../romfs_image.h ../programs_tsv.h
GAME_H = ../game_profile.h
SAVE_SYNC_SHARDS = 0 1 2 3 4
RUN_SAVE_SYNC_SHARDS = $(addprefix run-save-sync-,$(SAVE_SYNC_SHARDS))
TSAN_SAVE_SYNC_SHARDS = $(addprefix tsan-run-save-sync-,$(SAVE_SYNC_SHARDS))
.PHONY: run-core run-fs run-save-sync-aux $(RUN_SAVE_SYNC_SHARDS) run-audio run-audio-aux run-condvar-old run-sched run-net run-media run-input
run: run-core run-fs run-save-sync-aux $(RUN_SAVE_SYNC_SHARDS) run-audio run-audio-aux run-condvar-old run-sched run-net run-media run-input
run-core: $(B)/t_game_profile $(B)/t_language $(B)/t_heap_size $(B)/t_touch $(B)/t_gesture $(B)/t_oe $(B)/t_friends $(B)/t_mii $(B)/t_fpslock $(B)/t_uecvar $(B)/t_oodle $(B)/t_ue_heap_span $(B)/t_audren_work $(B)/t_audren_layout $(B)/t_swkbd $(B)/t_err $(B)/t_altstack $(B)/t_crash_diag $(B)/t_memstat $(B)/t_bigstack $(B)/t_pctl $(B)/t_sf $(B)/t_audren_sv $(B)/t_time $(B)/t_shared_font $(B)/t_nv $(B)/t_objmap $(B)/t_stack_alloc $(B)/t_vi_history $(B)/t_account $(B)/t_fs_archive $(B)/t_nro $(B)/t_jit_capture $(B)/t_symbols $(B)/t_gates $(B)/t_server_environment $(B)/t_arm32_xlate $(B)/arm32_xlate | $(B)
	$(B)/t_game_profile
	$(B)/t_language
	$(B)/t_heap_size
	$(B)/t_touch
	$(B)/t_gesture
	$(B)/t_oe $(QUIET)
	$(B)/t_friends
	$(B)/t_mii
	$(B)/t_fpslock
	$(B)/t_uecvar
	$(B)/t_oodle
	$(B)/t_ue_heap_span
	$(B)/t_audren_work
	$(B)/t_audren_layout
	$(B)/t_swkbd
	$(B)/t_err
	$(B)/t_altstack
	$(B)/t_crash_diag
	TMPDIR="$(abspath $(B))" $(B)/t_memstat
	$(B)/t_bigstack
	$(B)/t_pctl
	$(B)/t_sf
	$(B)/t_audren_sv
	$(B)/t_time
	$(B)/t_shared_font
	$(B)/t_nv
	$(B)/t_objmap
	$(B)/t_stack_alloc
	$(B)/t_vi_history $(QUIET)
	$(B)/t_account
	$(B)/t_fs_archive
	$(B)/t_nro
	$(B)/t_jit_capture
	$(B)/t_symbols
	$(B)/t_gates
	$(B)/t_server_environment
	$(B)/t_arm32_xlate $(B)/arm32_xlate
run-fs: $(B)/t_fs $(B)/t_fs_mutation $(B)/t_fs_commit_list $(B)/t_fs_case $(B)/t_mii_sysdata $(B)/t_nfc $(B)/t_album $(B)/t_cheats | $(B)
	$(B)/t_fs $(QUIET)
	$(B)/t_fs_mutation $(QUIET)
	TMPDIR="$(abspath $(B))" $(B)/t_fs_commit_list
	TMPDIR="$(abspath $(B))" $(B)/t_fs_case $(QUIET)
	TMPDIR="$(abspath $(B))" $(B)/t_mii_sysdata $(QUIET)
	TMPDIR="$(abspath $(B))" $(B)/t_nfc
	TMPDIR="$(abspath $(B))" $(B)/t_album $(QUIET)
	TMPDIR="$(abspath $(B))" $(B)/t_cheats $(QUIET)
run-save-sync-aux: $(B)/t_save_sync_metadata $(B)/t_save_store_locks $(B)/t_save_sync_apple | $(B)
	TMPDIR="$(abspath $(B))" $(B)/t_save_sync_metadata $(QUIET)
	TMPDIR="$(abspath $(B))" $(B)/t_save_store_locks $(QUIET)
	TMPDIR="$(abspath $(B))" $(B)/t_save_sync_apple $(QUIET)
$(RUN_SAVE_SYNC_SHARDS): run-save-sync-%: $(B)/t_save_sync | $(B)
	@mkdir -p "$(abspath $(B))/tmp-save-sync-$*"
	TMPDIR="$(abspath $(B))/tmp-save-sync-$*" $(B)/t_save_sync --shard $* $(QUIET)
run-audio: $(B)/t_audio
	$(B)/t_audio
run-audio-aux: $(B)/t_output_stream $(B)/t_audio_spsc $(B)/t_audio_stats
	$(B)/t_output_stream
	$(B)/t_audio_spsc
	$(B)/t_audio_stats
run-condvar-old: $(B)/t_condvar_old
	$(B)/t_condvar_old
run-sched: $(B)/t_thread_leak $(B)/t_condvar $(B)/t_pollwait $(B)/t_clockwait $(B)/t_yield_pri $(B)/t_lockstep $(B)/t_lockstep_paths $(B)/t_lockstep_cntpct $(B)/t_lockstep_audren_sv $(B)/t_lockstep_audren_close $(B)/t_lockstep_time $(B)/t_lockstep_order $(B)/t_preempt $(B)/t_pause $(B)/t_pause_stress $(B)/t_hitch_dump $(B)/t_sync_wait $(B)/t_arbitrate_lock $(B)/t_system_event
	$(B)/t_thread_leak
	$(B)/t_condvar
	$(B)/t_pollwait
	$(B)/t_clockwait
	$(B)/t_yield_pri
	$(B)/t_lockstep
	$(B)/t_lockstep_paths
	$(B)/t_lockstep_cntpct
	$(B)/t_lockstep_audren_sv
	$(B)/t_lockstep_audren_close
	$(B)/t_lockstep_time
	$(B)/t_lockstep_order
	$(B)/t_preempt
	$(B)/t_preempt --all-peers
	$(B)/t_pause
	$(B)/t_pause_stress --seconds 1
	$(B)/t_hitch_dump
	$(B)/t_sync_wait $(QUIET)
	$(B)/t_arbitrate_lock
	$(B)/t_system_event
run-net: $(B)/t_net_eventfd $(B)/t_net_loopback $(B)/t_net $(B)/t_net_resolve $(B)/t_ldn $(B)/t_lan_discovery
	$(B)/t_net_eventfd
	$(B)/t_net_loopback
	$(B)/t_net
	$(B)/t_net --online
	$(B)/t_net_resolve
	$(B)/t_ldn
	$(B)/t_lan_discovery
run-media: $(B)/t_vorbis $(B)/t_vorbis_divides $(B)/t_movie_vpx $(B)/t_codec_opus $(B)/t_codec_video $(B)/t_movie_avc
	$(B)/t_vorbis
	$(B)/t_vorbis_divides
	$(B)/t_movie_vpx
	$(B)/t_codec_opus
	$(B)/t_codec_video
	$(B)/t_movie_avc
run-input: $(B)/t_motion $(B)/t_motion_apple $(B)/t_pad_apple $(B)/t_home_quit $(B)/t_home_quit_mac $(B)/t_err_dialog_mac $(B)/t_user_select_mac $(B)/t_ctrl_prompt $(B)/t_motion_pro $(B)/t_motion_pro_mac $(B)/t_jc1 $(B)/t_hid $(B)/t_hid_ctl $(B)/t_pad_hid $(B)/t_pad_gip $(B)/t_pad_xusb $(B)/t_pad_steam $(B)/t_pad_ds3 $(B)/t_pad_hid_mac $(B)/t_kbd_hid_mac $(B)/t_pad_gip_mac $(B)/t_pad_pro $(B)/t_stick_deadzone $(B)/t_switch2 $(B)/t_gmem_map $(B)/t_haptics $(B)/t_haptics_apple $(B)/t_front_role $(B)/t_front_input $(B)/t_input_map $(B)/t_front_present $(B)/t_front_hdr | $(B)
	$(B)/t_motion
	$(B)/t_motion_apple
	$(B)/t_pad_apple
	$(B)/t_home_quit
	$(B)/t_home_quit_mac
	$(B)/t_err_dialog_mac
	$(B)/t_user_select_mac
	$(B)/t_ctrl_prompt
	$(B)/t_motion_pro
	$(B)/t_motion_pro_mac
	$(B)/t_jc1
	TMPDIR="$(abspath $(B))" $(B)/t_hid
	TMPDIR="$(abspath $(B))" $(B)/t_hid_ctl
	$(B)/t_pad_hid
	$(B)/t_pad_gip
	$(B)/t_pad_xusb
	$(B)/t_pad_steam
	$(B)/t_pad_ds3
	$(B)/t_pad_hid_mac
	$(B)/t_kbd_hid_mac
	$(B)/t_pad_gip_mac
	$(B)/t_pad_pro
	$(B)/t_stick_deadzone
	$(B)/t_switch2
	$(B)/t_gmem_map
	$(B)/t_haptics
	$(B)/t_haptics_apple
	$(B)/t_front_role
	$(B)/t_front_input
	$(B)/t_input_map
	$(B)/t_front_present
	$(B)/t_front_hdr
run: $(B)/t_arm32_xlate $(B)/arm32_xlate
$(B)/arm32_xlate: ../../tools/arm32_xlate.c ../arm32.h | $(B)
	$(CLANG) -O2 -Wall -Werror -Wno-unused-function -I.. -o $@ ../../tools/arm32_xlate.c
$(B)/t_arm32_xlate: t_arm32_xlate.c ../arm32_entry.S ../arm32.h | $(B)
	$(CLANG) -O1 -g -Wall -Werror -Wno-unused-function -I.. -o $@ t_arm32_xlate.c ../arm32_entry.S
run: $(B)/t_nro
run: $(B)/t_jit_capture
run: $(B)/t_album
$(B)/t_album: t_album.c ../hle_album.c ../hle.h ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -g -Wall -Werror -Wno-unused-function -I.. $(GINC) -o $@ t_album.c -framework CoreFoundation -framework CoreGraphics -framework ImageIO
run: $(B)/t_sync_wait
$(B)/t_sync_wait: t_sync_wait.c t_condvar_stub.c ../hle_thread.c ../hle_os.c ../hle.h ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -g -Wall -Werror -Wno-unused-function -DDM_TEST_GUEST_CLOCK -I.. $(GINC) -o $@ t_sync_wait.c t_condvar_stub.c ../hle_os.c
sync-wait: $(B)/t_sync_wait
	$(B)/t_sync_wait
.PHONY: sync-wait
run: $(B)/t_arbitrate_lock
$(B)/t_arbitrate_lock: t_arbitrate_lock.c t_condvar_stub.c ../hle_thread.c ../thread.c ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -g -Wall -Werror -Wno-unused-function -DDM_TEST_THREAD_ENTER -DDM_TEST_REAL_THREAD -I.. $(GINC) -o $@ t_arbitrate_lock.c t_condvar_stub.c ../thread.c
run: $(B)/t_symbols
run: $(B)/t_gates
$(B)/t_gates: t_gates.c ../hle.c ../hle.h ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -g -Wall -Werror -Wno-unused-function -Wno-deprecated-declarations -I.. $(GINC) -o $@ t_gates.c
.PHONY: gates
gates: $(B)/t_gates
	$(B)/t_gates
run: $(B)/t_server_environment
$(B)/t_server_environment: t_server_environment.c ../hle_offline.c ../hle_net.h ../net_socket.h ../hle.h ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -g -Wall -Werror -Wno-unused-function -I.. $(GINC) -o $@ t_server_environment.c
.PHONY: server-environment
server-environment: $(B)/t_server_environment
	$(B)/t_server_environment
$(B)/t_symbols: t_symbols.c ../hle.c ../loader.c ../hle.h ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -g -Wall -Werror -Wno-unused-function -Wno-deprecated-declarations -I.. $(GINC) -o $@ t_symbols.c
.PHONY: symbols
symbols: $(B)/t_symbols
	$(B)/t_symbols
run: $(B)/t_system_event
run: $(B)/t_audren_work
$(B)/t_audren_work: t_audren_work.c ../hle_audren.c ../hle.h ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -g -Wall -Werror -Wno-unused-function -I.. $(GINC) -o $@ t_audren_work.c
.PHONY: audren-work
audren-work: $(B)/t_audren_work
	$(B)/t_audren_work
run: $(B)/t_audren_layout
$(B)/t_audren_layout: t_audren_layout.c ../hle_audren.c ../hle.h ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -g -Wall -Werror -Wno-unused-function -I.. $(GINC) -o $@ t_audren_layout.c
.PHONY: audren-layout
audren-layout: $(B)/t_audren_layout
	$(B)/t_audren_layout
$(B)/t_system_event: t_system_event.c ../hle_thread.c ../hle_sdk16.c ../hle_misc.c ../hle_bigstack.c ../hle.h ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -g -Wall -Werror -Wno-unused-function -Wno-frame-address -I.. $(GINC) -o $@ t_system_event.c ../hle_misc.c ../hle_bigstack.c
.PHONY: system-event
system-event: $(B)/t_system_event
	$(B)/t_system_event
$(B)/t_nro: t_nro.c ../loader.c ../hle_ro.c ../hle.h ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -g -Wall -Wno-unused-function -Wno-deprecated-declarations -I.. $(GINC) -o $@ t_nro.c
$(B)/t_jit_capture: t_jit_capture.c ../hle_jit.c ../hle.h ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -g -Wall -Werror -Wno-unused-function -I.. $(GINC) -o $@ t_jit_capture.c
.PHONY: nro
nro: $(B)/t_nro
	$(B)/t_nro
# the cheat engine (hle_cheats.c, compiled with real hle_os.c so dm_guest_frame_tick -> dm_cheats_present resolves as in the host)
$(B)/t_cheats_os.o: ../hle_os.c ../hle.h ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -g -Wall -Werror -Wno-unused-function -Dnow_ns=hle_os_real_now_ns -I.. $(GINC) -c $< -o $@
$(B)/t_cheats: t_cheats.c $(B)/t_cheats_os.o ../hle_cheats.c ../code_write.h ../dm.h ../dm_input.h $(GAME_H) | $(B)
	$(CLANG) -O1 -g -Wall -Werror -Wno-unused-function -I.. $(GINC) -o $@ t_cheats.c $(B)/t_cheats_os.o
.PHONY: cheats
cheats: $(B)/t_cheats
	TMPDIR="$(abspath $(B))" $(B)/t_cheats
# archive members of mod folders (hle_fs.c vf_open, arh1.h): synthetic ARH1 archives, overlays, cache bounds and lifetimes
run: $(B)/t_fs_archive
$(B)/t_fs_archive: t_fs_archive.c t_fs_stub.c ../hle_fs.c ../arh1.h ../hle_account_users.c ../account_users.h ../romfs_image.h ../save_sync.c ../save_sync.h ../hle_bigstack.c ../hle.h ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -g -Wall -Werror -Wno-unused-function -I.. $(GINC) -o $@ t_fs_archive.c t_fs_stub.c ../hle_bigstack.c ../save_sync.c ../hle_account_users.c
$(B)/t_exl: t_exl.c memory_profile/game_profile.h ../hle_exl.c ../hle_svc.c ../code_write.h ../hle.h ../dm.h | $(B)
	$(CLANG) -O1 -g -Wall -Werror -Wno-unused-function -Imemory_profile -I.. -framework CoreFoundation -o $@ t_exl.c
.PHONY: exl
exl: $(B)/t_exl
	$(B)/t_exl
run: mods
$(B)/t_mods: t_mods.c memory_profile/game_profile.h ../hle_mods.c ../hle.h ../dm.h | $(B)
	$(CLANG) -O1 -g -Wall -Werror -Wno-unused-function -Imemory_profile -I.. -o $@ t_mods.c
.PHONY: mods
mods: $(B)/t_mods
	TMPDIR="$(abspath $(B))" $(B)/t_mods
run: exl
$(B)/t_game_profile: t_game_profile.c ../game_profile.c ../game_profile.h | $(B)
	$(CLANG) -O1 -g -Wall -Werror -Wno-unused-function -I.. -o $@ t_game_profile.c ../game_profile.c
$(B)/t_heap_size: t_heap_size.c ../hle_svc.c ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -Wall -Werror -Wno-unused-function -fsanitize=undefined -I.. $(GINC) -o $@ t_heap_size.c -framework CoreFoundation
.PHONY: heap_size
heap_size: $(B)/t_heap_size
	$(B)/t_heap_size
$(B)/t_touch: t_touch.c ../hle_touch.c ../front.h ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -Wno-unused-function -I.. $(GINC) -o $@ t_touch.c ../hle_touch.c
$(B)/t_gesture: t_gesture.c ../hle_touch.c ../front.h ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -Wall -Wno-unused-function -I.. $(GINC) -o $@ t_gesture.c ../hle_touch.c
$(B)/t_thread_leak: t_thread_leak.c ../thread.c ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -Wno-unused-function -I.. $(GINC) -o $@ t_thread_leak.c
$(B)/t_fs: t_fs.c t_fs_stub.c ../hle_fs.c ../hle_account_users.c ../account_users.h ../save_sync.c ../save_sync.h ../hle_bigstack.c ../hle.h ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -Wno-unused-function -I.. $(GINC) -o $@ t_fs.c t_fs_stub.c ../hle_bigstack.c ../save_sync.c ../hle_account_users.c

run: $(B)/t_fs_mutation
$(B)/t_fs_mutation: t_fs_mutation.c t_fs_stub.c ../hle_fs.c ../hle_account_users.c ../account_users.h ../romfs_image.h ../save_sync.c ../save_sync.h ../hle_bigstack.c ../hle.h ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -g -Wall -Werror -Wno-unused-function -I.. $(GINC) -o $@ t_fs_mutation.c t_fs_stub.c ../hle_bigstack.c ../save_sync.c ../hle_account_users.c
# Inject only the folder handle allocation; directory I/O remains real.
$(B)/t_fs_directory: t_fs_directory.c t_fs_stub.c ../hle_fs.c ../hle_account_users.c ../account_users.h ../romfs_image.h ../save_sync.c ../save_sync.h ../hle_bigstack.c ../hle.h ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -g -Wall -Werror -Wno-unused-function -I.. $(GINC) -o $@ t_fs_directory.c t_fs_stub.c ../hle_bigstack.c ../save_sync.c ../hle_account_users.c
.PHONY: fs-directory
fs-directory: $(B)/t_fs_directory
	TMPDIR="$(abspath $(B))" $(B)/t_fs_directory
run: fs-directory
$(B)/t_fs_commit_list: t_fs_commit_list.c t_fs_stub.c ../hle_fs.c ../hle_account_users.c ../account_users.h ../save_sync.c ../save_sync.h ../hle_bigstack.c ../hle.h ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -Wall -Wno-unused-function -I.. $(GINC) -o $@ t_fs_commit_list.c t_fs_stub.c ../hle_bigstack.c ../save_sync.c ../hle_account_users.c
$(B)/t_fs_commit_list_tsan: t_fs_commit_list.c t_fs_stub.c ../hle_fs.c ../hle_account_users.c ../account_users.h ../save_sync.c ../save_sync.h ../hle_bigstack.c ../hle.h ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -g -fsanitize=thread -Wall -Wno-unused-function -I.. $(GINC) -o $@ t_fs_commit_list.c t_fs_stub.c ../hle_bigstack.c ../save_sync.c ../hle_account_users.c
.PHONY: fs-tsan
fs-tsan: $(B)/t_fs_commit_list_tsan
	TMPDIR="$(abspath $(B))" $(B)/t_fs_commit_list_tsan
run: $(B)/t_mii_sysdata
$(B)/t_mii_sysdata: t_mii_sysdata.c ../hle_fs.c ../hle_account_users.c ../account_users.h ../hle_mii.c ../save_sync.c ../save_sync.h ../hle_bigstack.c ../hle.h ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -Wall -Wno-unused-function -I.. $(GINC) -o $@ t_mii_sysdata.c ../hle_bigstack.c ../save_sync.c ../hle_account_users.c -lz
$(B)/t_fs_case: t_fs_case.c ../hle_fs.c ../hle_account_users.c ../account_users.h ../save_sync.c ../save_sync.h ../hle_bigstack.c ../hle.h ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -Wno-unused-function -I.. $(GINC) -o $@ t_fs_case.c ../hle_bigstack.c ../save_sync.c ../hle_account_users.c
run: $(B)/t_save_sync $(B)/t_save_sync_metadata $(B)/t_save_store_locks $(B)/t_save_sync_apple
$(B)/t_save_sync: t_save_sync.c t_fs_stub.c ../game_profile.c ../hle_fs.c ../hle_account_users.c ../account_users.h ../save_sync.c ../save_sync.h ../hle_bigstack.c ../hle.h ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -Wall -Wno-unused-function -I.. $(GINC) -o $@ t_save_sync.c t_fs_stub.c ../game_profile.c ../hle_bigstack.c ../save_sync.c ../hle_account_users.c
$(B)/t_save_sync_metadata: t_save_sync_metadata.c ../save_sync.c ../save_sync.h | $(B)
	$(CLANG) -O1 -Wall -Wno-unused-function -I.. -o $@ t_save_sync_metadata.c
$(B)/t_save_store_locks: t_save_store_locks.c ../save_sync.c ../save_sync.h | $(B)
	$(CLANG) -O1 -Wall -Werror -Wno-unused-function -I.. -o $@ t_save_store_locks.c ../save_sync.c
$(B)/t_save_sync_apple: t_save_sync_apple.m ../save_sync.c ../save_sync_apple.m ../save_sync.h | $(B)
	$(CLANG) -O1 -fobjc-arc -Wall -Werror -Wno-unused-function -I.. -o $@ t_save_sync_apple.m ../save_sync.c ../save_sync_apple.m -framework Foundation
.PHONY: save-sync
save-sync: $(RUN_SAVE_SYNC_SHARDS) run-save-sync-aux
AUDIO_INPUT_STUB = ../audio_input.c audio_input_platform_stub.c
AUDIO_INPUT_DEPS = $(AUDIO_INPUT_STUB) ../audio_input.h
$(B)/t_audio: t_audio.c ../hle_audio.c $(AUDIO_INPUT_DEPS) ../hle_bigstack.c ../hle.h ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -Wno-unused-function -I.. $(GINC) -o $@ t_audio.c ../hle_bigstack.c $(AUDIO_INPUT_STUB) -framework AudioToolbox -framework CoreAudio -framework CoreFoundation
$(B)/t_mii: t_mii.c ../hle_mii.c ../hle.h ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -g -Wall -Werror -Wno-unused-function -fsanitize=address,undefined -I.. $(GINC) -o $@ t_mii.c
$(B)/t_output_stream: t_output_stream.c ../hle_audio.c $(AUDIO_INPUT_DEPS) ../hle_bigstack.c ../hle.h ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -Wall -Wno-unused-function -I.. $(GINC) -o $@ t_output_stream.c ../hle_bigstack.c $(AUDIO_INPUT_STUB) -framework AudioToolbox -framework CoreAudio -framework CoreFoundation
$(B)/t_audio_spsc: t_audio_spsc.c ../hle_audio.c $(AUDIO_INPUT_DEPS) ../hle_bigstack.c ../hle.h ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -Wno-unused-function -I.. $(GINC) -o $@ t_audio_spsc.c ../hle_bigstack.c $(AUDIO_INPUT_STUB) -framework AudioToolbox -framework CoreAudio -framework CoreFoundation
$(B)/t_audio_stats: t_audio_stats.c ../hle_audio.c $(AUDIO_INPUT_DEPS) ../hle_bigstack.c ../hle.h ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -Wall -Werror -Wno-unused-function -I.. $(GINC) -o $@ t_audio_stats.c ../hle_bigstack.c $(AUDIO_INPUT_STUB) -framework AudioToolbox -framework CoreAudio -framework CoreFoundation
run: $(B)/t_audio_stats
$(B)/t_audio_device: t_audio_device.c ../hle_audio.c $(AUDIO_INPUT_DEPS) ../hle_bigstack.c ../hle.h ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -g -Wall -Werror -Wno-unused-function -I.. $(GINC) -o $@ t_audio_device.c ../hle_bigstack.c $(AUDIO_INPUT_STUB) -framework AudioToolbox -framework CoreAudio -framework CoreFoundation
.PHONY: audio-live
$(B)/t_audio_live: t_audio_live.c ../hle_audio.c $(AUDIO_INPUT_DEPS) ../hle_bigstack.c ../hle.h ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -g -Wall -Werror -Wno-unused-function -I.. $(GINC) -o $@ t_audio_live.c ../hle_bigstack.c $(AUDIO_INPUT_STUB) -framework AudioToolbox -framework CoreAudio -framework CoreFoundation -lm
audio-live: $(B)/t_audio_live   # real output on DM_AUDIO_DEVICE: not in `run`
.PHONY: audio-device
audio-device: $(B)/t_audio_device
	$(B)/t_audio_device
run: audio-device
$(B)/t_audio_spsc_tsan: t_audio_spsc.c ../hle_audio.c $(AUDIO_INPUT_DEPS) ../hle_bigstack.c ../hle.h ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -g -O1 -fsanitize=thread -Wno-unused-function -I.. $(GINC) -o $@ t_audio_spsc.c ../hle_bigstack.c $(AUDIO_INPUT_STUB) -framework AudioToolbox -framework CoreAudio -framework CoreFoundation
$(B)/t_audio_input: t_audio_input.c ../audio_input.c ../audio_input.h | $(B)
	$(CLANG) -O1 -g -Wall -Werror -I.. -o $@ t_audio_input.c
.PHONY: audio-input
audio-input: $(B)/t_audio_input
	$(B)/t_audio_input
run: audio-input
$(B)/t_audio_in: t_audio_in.c ../hle_audio.c ../audio_input.c ../audio_input.h ../hle_bigstack.c ../hle.h ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -g -Wall -Werror -Wno-unused-function -I.. $(GINC) -o $@ t_audio_in.c ../hle_bigstack.c ../audio_input.c -framework AudioToolbox -framework CoreAudio -framework CoreFoundation
.PHONY: audio-in
audio-in: $(B)/t_audio_in
	$(B)/t_audio_in
run: audio-in
$(B)/t_dualsense_mic: t_dualsense_mic.c ../dualsense_mic_mac.c ../dualsense_mic.h | $(B)
	$(CLANG) -O1 -g -Wall -Werror -I.. -o $@ t_dualsense_mic.c ../dualsense_mic_mac.c
.PHONY: dualsense-mic
dualsense-mic: $(B)/t_dualsense_mic
	$(B)/t_dualsense_mic
run: dualsense-mic
run: $(B)/t_fpslock
$(B)/t_fpslock: t_fpslock.c ../hle_fpslock.c ../hle.h ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -g -Wno-unused-function $(GINC) -o $@ t_fpslock.c
run: $(B)/t_ue_heap_span
$(B)/t_ue_heap_span: t_ue_heap_span.c ../hle_uemalloc.c ../hle.h ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -g -Wall -Werror -Wno-unused-function $(GINC) -o $@ t_ue_heap_span.c
run: $(B)/t_uecvar
$(B)/t_uecvar: t_uecvar.c ../hle_uecvar.c ../hle.h ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -g -Wno-unused-function $(GINC) -o $@ t_uecvar.c
run: $(B)/t_oodle
$(B)/t_oodle: t_oodle.c ../hle_oodle.c ../hle.h ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -g -Wall -Werror -Wno-unused-function $(GINC) -o $@ t_oodle.c
$(B)/t_swkbd: t_swkbd.c ../hle_swkbd.c ../hle.h ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -Wno-unused-function -I.. $(GINC) -o $@ t_swkbd.c ../hle_swkbd.c
run: $(B)/t_err
$(B)/t_err: t_err.c ../hle_err.c ../hle_bigstack.c ../front.h ../hle.h ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -g -Wall -Werror -Wno-unused-function -I.. $(GINC) -o $@ t_err.c ../hle_err.c ../hle_bigstack.c
run: $(B)/t_bigstack
run: web-stack web-apple
.PHONY: web-stack web-apple
web-stack: $(B)/t_web_stack
	$(B)/t_web_stack
$(B)/t_web_stack: t_web_stack.c ../hle_web.c ../hle_bigstack.c ../hle.h ../dm.h ../front.h ../dm_input.h $(GAME_H) | $(B)
	$(CLANG) -O1 -g -Wall -Werror -Wno-unused-function -I.. $(GINC) -o $@ t_web_stack.c ../hle_bigstack.c
web-apple: $(B)/t_web_apple
	$(B)/t_web_apple
$(B)/t_web_apple: t_web_apple.m ../web_apple.m ../dm.h ../dm_input.h ../front.h $(GAME_H) | $(B)
	$(CLANG) -O1 -g -fobjc-arc -Wall -Werror -Wno-unused-function -I.. $(GINC) -o $@ t_web_apple.m -framework Cocoa -framework WebKit -framework JavaScriptCore
$(B)/t_bigstack: t_bigstack.c ../hle_bigstack.c ../hle.h ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -Wall -Wno-unused-function -I.. $(GINC) -o $@ t_bigstack.c ../hle_bigstack.c
run: watch-sample
$(B)/t_watch_sample: t_watch_sample.c ../crash.c ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -g -Wall -Werror -Wno-unused-function -I.. $(GINC) -o $@ t_watch_sample.c
.PHONY: watch-sample
watch-sample: $(B)/t_watch_sample
	$(B)/t_watch_sample
run: stall-log
$(B)/t_stall_log: t_stall_log.c ../crash.c ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -g -Wall -Werror -Wno-unused-function -I.. $(GINC) -o $@ t_stall_log.c
.PHONY: stall-log
stall-log: $(B)/t_stall_log
	$(B)/t_stall_log
$(B)/t_altstack: t_altstack.c t_altstack_stub.c ../crash.c ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -Wno-unused-function -I.. $(GINC) -o $@ t_altstack.c t_altstack_stub.c ../crash.c
$(B)/t_crash_diag: t_crash_diag.m t_altstack_stub.c ../crash.c ../memstat.m t_dyld_cache.h ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -fobjc-arc -Wall -Werror -Wno-unused-function -I.. $(GINC) -o $@ t_crash_diag.m t_altstack_stub.c ../crash.c ../memstat.m -framework Foundation -framework Metal
run: session-events
.PHONY: session-events
session-events: $(B)/t_session_events
	TMPDIR="$(abspath $(B))" $(B)/t_session_events
$(B)/t_session_events: t_session_events.c t_altstack_stub.c ../crash.c ../session_events.c ../session_events.h ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -g -Wall -Werror -Wno-unused-function -I.. $(GINC) -o $@ t_session_events.c t_altstack_stub.c ../crash.c ../session_events.c -framework CoreFoundation
$(B)/t_memstat: t_memstat.m ../memstat.m t_dyld_cache.h ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -fobjc-arc -Wall -Werror -Wno-unused-function -I.. $(GINC) -o $@ t_memstat.m ../memstat.m -framework Foundation -framework Metal
NET_SRC = ../hle_net.c ../hle_net.h ../hle_net_backend.c ../hle_net_resolve.c ../net_socket.h ../hle.h ../dm.h $(GAME_H)
$(B)/t_net_eventfd: t_net_eventfd.c t_net_host_stub.c $(NET_SRC) | $(B)
	$(CLANG) -O1 -g -Wall -Werror -Wno-unused-function $(if $(findstring -fsanitize,$(SAN)),,-fsanitize=address,undefined) -I.. $(GINC) -o $@ t_net_eventfd.c ../hle_net_backend.c ../hle_net_resolve.c t_net_host_stub.c
run: $(B)/t_net_loopback
$(B)/t_net_loopback: t_net_loopback.c t_net_host_stub.c $(NET_SRC) | $(B)
	$(CLANG) -O1 -g -Wall -Werror -Wno-unused-function $(if $(findstring -fsanitize,$(SAN)),,-fsanitize=address,undefined) -I.. $(GINC) -o $@ t_net_loopback.c ../hle_net_backend.c ../hle_net_resolve.c t_net_host_stub.c
# Network mode (DM_NETWORK=lan / DM_NETWORK=online): the guest's sockets on real loopback host sockets
run: $(B)/t_net
$(B)/t_net: t_net.c $(NET_SRC) | $(B)
	$(CLANG) -O1 -g -Wall -Werror -Wno-unused-function $(if $(findstring -fsanitize,$(SAN)),,-fsanitize=address,undefined) -I.. $(GINC) -o $@ t_net.c ../hle_net_backend.c ../hle_net_resolve.c
run: $(B)/t_net_resolve
$(B)/t_net_resolve: t_net_resolve.c ../hle_net_resolve.c ../net_socket.h ../hle_net.h ../hle.h ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -g -Wall -Werror -Wno-unused-function $(if $(findstring -fsanitize,$(SAN)),,-fsanitize=address,undefined) -I.. $(GINC) -o $@ t_net_resolve.c
# Local TLS context setup in offline and LAN modes, plus TLS transport against a loopback server.
run: ssl
.PHONY: ssl
ssl: $(B)/t_ssl
	$(PYTHON) test_ssl_transport.py $(B)/t_ssl $(QUIET)
$(B)/t_ssl: t_ssl.m ../hle_ssl.c ../hle_ssl_apple.m ../ssl_backend.h test_ssl_transport.py $(NET_SRC) | $(B)
	$(CLANG) -O1 -g -fobjc-arc -Wall -Werror -Wno-unused-function $(if $(findstring -fsanitize,$(SAN)),,-fsanitize=address,undefined) -I.. $(GINC) -o $@ t_ssl.m ../hle_net_backend.c ../hle_net_resolve.c ../hle_ssl_apple.m -framework Foundation -framework Security
# HTTP discovery's TXT rule for DM_NETWORK=lan: the same title, or a LocalCommunicationId both games' control data list
run: $(B)/t_lan_discovery
$(B)/t_lan_discovery: t_lan_discovery.m ../lan_discovery.m ../dm_lan_peers.h ../net_socket.h ../hle.h ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -g -fobjc-arc -Wall -Werror -Wno-unused-function $(if $(findstring -fsanitize,$(SAN)),,-fsanitize=address,undefined) -I.. $(GINC) -o $@ t_lan_discovery.m -framework Foundation -framework Network
run: $(B)/t_ldn
$(B)/t_ldn: t_ldn.c ../hle_ldn.c ../net_socket.h ../hle.h ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -g -Wall -Werror -Wno-unused-function $(if $(findstring -fsanitize,$(SAN)),,-fsanitize=address,undefined) -I.. $(GINC) -o $@ t_ldn.c

$(B)/t_pctl: t_pctl.c ../hle_misc.c ../hle.h ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -Wall -Werror -Wno-unused-function -I.. $(GINC) -o $@ t_pctl.c
$(B)/t_sf: t_sf.c ../hle_sf.c ../hle_irs.c ../hle_hid_sv.c ../hle_bt_sv.c ../hle.h ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -Wall -Werror -Wno-unused-function -I.. $(GINC) -o $@ t_sf.c
$(B)/t_audren_sv: t_audren_sv.c ../hle_sf.c ../hle_audren_sv.c ../hle.h ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -g -Wall -Werror -Wno-unused-function -fsanitize=address,undefined -I.. $(GINC) -o $@ t_audren_sv.c
$(B)/t_shared_font: t_shared_font.c ../hle_sdk16.c ../hle.h ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -Wall -Werror -Wno-unused-function -Wno-frame-address -I.. $(GINC) -o $@ t_shared_font.c
# nn::vi::ListFrameHistory: the SDK's FrameInfo, newest first, from the present queue's progress
run: $(B)/t_vi_history
$(B)/t_vi_history: t_vi_history.c ../../gfx/hle_vi.c ../hle.h ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -g -Wall -Werror -Wno-unused-function -I.. $(GINC) -o $@ t_vi_history.c
run: $(B)/t_nv
$(B)/t_nv: t_nv.c ../../gfx/hle_nv.c ../hle.h ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -g -Wall -Werror -Wno-unused-function -I.. $(GINC) -o $@ t_nv.c
# The guest object side table: linear probing with backward-shift deletion keeps every key once and reachable
run: $(B)/t_objmap
$(B)/t_objmap: t_objmap.c ../hle_os.c ../hle.h ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -g -Wall -Werror -Wno-unused-function -I.. $(GINC) -o $@ t_objmap.c
run: $(B)/t_stack_alloc
$(B)/t_stack_alloc: t_stack_alloc.c ../hle_stack_alloc.c ../hle_bigstack.c ../hle.h ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -g -Wall -Werror -Wno-unused-function -I.. $(GINC) -o $@ t_stack_alloc.c ../hle_bigstack.c
# nn::nfc answered without nfc:user (NFC disabled), beside the nfp no-tag answers
run: $(B)/t_nfc
$(B)/t_nfc: t_nfc.c ../hle_sdk16.c ../hle.h ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -g -Wall -Werror -Wno-unused-function -Wno-frame-address -I.. $(GINC) -o $@ t_nfc.c
.PHONY: nfc
nfc: $(B)/t_nfc
	TMPDIR="$(abspath $(B))" $(B)/t_nfc
$(B)/t_language: t_language.c ../game_profile.c ../hle_sdk16.c ../hle.h ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -g -Wall -Werror -Wno-unused-function -Wno-frame-address -fsanitize=address,undefined -I.. $(GINC) -o $@ t_language.c ../game_profile.c
$(B)/t_motion: t_motion.c ../motion_fusion.h | $(B)
	$(CLANG) -O1 -Wall -Werror -Wno-unused-function -o $@ t_motion.c -lm
run: $(B)/t_motion_apple
$(B)/t_motion_apple: t_motion_apple.m ../motion_apple.h ../dm_input.h | $(B)
	$(CLANG) -O1 -g -fobjc-arc -Wall -Werror -I.. -o $@ t_motion_apple.m -framework Foundation -framework GameController
run: $(B)/t_pad_apple
$(B)/t_pad_apple: t_pad_apple.m ../pad_apple.h ../dm_input.h | $(B)
	$(CLANG) -O1 -g -fobjc-arc -Wall -Werror -I.. -o $@ t_pad_apple.m -framework Foundation -framework GameController
run: $(B)/t_account
$(B)/t_account: t_account.c ../hle_account.c ../hle_account_users.c ../account_users.h ../front.h ../hle_bigstack.c ../hle.h ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -g -Wall -Werror -Wno-unused-function $(GINC) -o $@ t_account.c ../hle_account_users.c ../hle_bigstack.c
run: account-saves
.PHONY: account-saves
account-saves: $(B)/t_account_save
	$(B)/t_account_save
$(B)/t_account_save: t_account_save.c t_fs_stub.c ../hle_account.c ../hle_account_users.c ../account_users.h ../hle_fs.c ../hle_bigstack.c ../save_sync.c ../hle.h ../front.h $(GAME_H) | $(B)
	$(CLANG) -O1 -g -Wall -Werror -Wno-unused-function -I.. $(GINC) -o $@ t_account_save.c t_fs_stub.c ../hle_account_users.c ../hle_bigstack.c ../save_sync.c
run: $(B)/t_home_quit $(B)/t_home_quit_mac
$(B)/t_home_quit: t_home_quit.c ../home_quit.h | $(B)
	$(CLANG) -O1 -g -Wall -Werror -I.. -o $@ t_home_quit.c
$(B)/t_home_quit_mac: t_home_quit_mac.m ../home_quit_mac.h | $(B)
	$(CLANG) -O1 -g -fobjc-arc -Wall -Werror -Wno-unused-function -I.. -o $@ t_home_quit_mac.m -framework Cocoa -framework QuartzCore
run: $(B)/t_err_dialog_mac
$(B)/t_err_dialog_mac: t_err_dialog_mac.m ../err_dialog_mac.h ../modal_alert_mac.h ../front_mac_input.h | $(B)
	$(CLANG) -O1 -g -fobjc-arc -Wall -Werror -Wno-unused-function -I.. -o $@ t_err_dialog_mac.m -framework Cocoa
run: $(B)/t_user_select_mac
$(B)/t_user_select_mac: t_user_select_mac.m ../user_select_mac.h ../modal_alert_mac.h ../front.h | $(B)
	$(CLANG) -O1 -g -fobjc-arc -Wall -Werror -Wno-unused-function -I.. -o $@ t_user_select_mac.m -framework Cocoa
run: $(B)/t_ctrl_prompt
$(B)/t_ctrl_prompt: t_ctrl_prompt.c ../ctrl_prompt.h | $(B)
	$(CLANG) -O1 -g -Wall -Werror -fsanitize=address,undefined -I.. -o $@ t_ctrl_prompt.c
run: $(B)/t_motion_pro $(B)/t_motion_pro_mac $(B)/t_pad_hid_mac $(B)/t_kbd_hid_mac $(B)/t_jc1
$(B)/t_jc1: t_jc1.c ../pad_jc1.h ../pad_pro.h ../stick_deadzone.h ../hle_haptics.h ../dm_input.h | $(B)
	$(CLANG) -O1 -g -Wall -Werror -Wno-unused-function -fsanitize=address,undefined -I.. -o $@ t_jc1.c
$(B)/t_motion_pro: t_motion_pro.c ../motion_pro.h ../motion_fusion.h | $(B)
	$(CLANG) -O1 -g -Wall -Werror -fsanitize=address,undefined -o $@ t_motion_pro.c
$(B)/t_pad_hid_mac: t_pad_hid_mac.m ../pad_hid_mac.h ../pad_hid.h ../pad_steam.h ../pad_ds3.h ../pad_pro.h ../pad_jc1.h ../stick_deadzone.h ../hle_haptics.h ../motion_pro.h ../motion_fusion.h ../dm_input.h | $(B)
	$(CLANG) -O1 -g -fobjc-arc -Wall -Werror -Wno-unused-function -fsanitize=address,undefined -I.. -o $@ t_pad_hid_mac.m -framework Foundation -framework GameController -framework IOKit
$(B)/t_kbd_hid_mac: t_kbd_hid_mac.m ../kbd_hid_mac.h ../ctrl_prompt.h ../pad_slots.h ../input_map.h ../dm_input.h | $(B)
	$(CLANG) -O1 -g -fobjc-arc -Wall -Werror -Wno-unused-function -fsanitize=address,undefined -I.. -o $@ t_kbd_hid_mac.m -framework Foundation -framework IOKit
$(B)/t_motion_pro_mac: t_motion_pro_mac.m ../motion_pro_mac.h ../motion_pro.h ../motion_fusion.h ../pad_pro.h ../stick_deadzone.h ../dm_input.h | $(B)
	$(CLANG) -O1 -g -fobjc-arc -Wall -Werror -Wno-unused-function -fsanitize=address,undefined -I.. -o $@ t_motion_pro_mac.m -framework Foundation -framework GameController -framework IOKit
$(B)/t_hid: t_hid.c ../hle_hid.c ../motion_fusion.h ../hle_haptics.c ../hle_haptics.h ../pad_slots.h ../dm_input.h ../hle_bigstack.c ../hle.h ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -Wall -Werror -Wno-unused-function -I.. $(GINC) -o $@ t_hid.c ../hle_haptics.c ../hle_bigstack.c
$(B)/t_hid_ctl: t_hid_ctl.c t_hid.c ../hle_hid.c ../motion_fusion.h ../hle_haptics.c ../hle_haptics.h ../pad_slots.h ../dm_input.h ../hle_bigstack.c ../hle.h ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -Wall -Werror -Wno-unused-function -I.. $(GINC) -o $@ t_hid_ctl.c ../hle_haptics.c ../hle_bigstack.c
$(B)/t_hid_tsan: t_hid.c ../hle_hid.c ../motion_fusion.h ../hle_haptics.c ../hle_haptics.h ../pad_slots.h ../dm_input.h ../hle_bigstack.c ../hle.h ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -g -fsanitize=thread -Wall -Werror -Wno-unused-function -I.. $(GINC) -o $@ t_hid.c ../hle_haptics.c ../hle_bigstack.c
# The default application task role lifts the QoS ceiling for a Mac host without a window.
run: $(B)/t_front_role
$(B)/t_front_role: t_front_role.c ../front_role.h | $(B)
	$(CLANG) -O1 -g -Wall -Werror -I.. -o $@ t_front_role.c
# Mac input focus routing policy (DM_PAD_BACKGROUND, issue #3206).
run: $(B)/t_front_input
$(B)/t_front_input: t_front_input.c ../front_mac_input.h | $(B)
	$(CLANG) -O1 -g -Wall -Werror -I.. -o $@ t_front_input.c

run: $(B)/t_input_map
$(B)/t_input_map: t_input_map.c ../input_map.h ../dm_input.h | $(B)
	$(CLANG) -O1 -g -Wall -Werror -I.. -o $@ t_input_map.c
# Mac presentation layer opacity policy (mirrored fullscreen workaround, issue #1821).
run: $(B)/t_front_present
$(B)/t_front_present: t_front_present.c ../front_mac_present.h | $(B)
	$(CLANG) -O1 -g -Wall -Werror -I.. -o $@ t_front_present.c
# Apple CAMetalLayer SDR <-> HDR color-space round trip (front_hdr_apple.h).
run: $(B)/t_front_hdr
$(B)/t_front_hdr: t_front_hdr.m ../front_hdr_apple.h ../front_mac_prefs.h | $(B)
	$(CLANG) -O1 -g -fobjc-arc -Wall -Werror -I.. -o $@ t_front_hdr.m -framework Foundation -framework QuartzCore -framework Metal -framework CoreGraphics -framework CoreFoundation
$(B)/t_haptics: t_haptics.c ../hle_haptics.c ../hle_haptics.h ../dm_input.h | $(B)
	$(CLANG) -O1 -g -Wall -Werror -I.. -o $@ t_haptics.c ../hle_haptics.c
$(B)/t_haptics_apple: t_haptics_apple.m ../haptics_apple.m ../haptics_apple.h ../hle_haptics.c ../hle_haptics.h ../pad_jc1.h ../pad_pro.h | $(B)
	$(CLANG) -O1 -g -fobjc-arc -Wall -Werror -I.. -o $@ t_haptics_apple.m ../hle_haptics.c -framework Cocoa -framework GameController -framework CoreHaptics -framework IOKit
$(B)/t_time: t_time.c ../hle_time.c ../hle_table.c ../hle.h ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -Wall -Werror -Wno-unused-function -I.. $(GINC) -o $@ t_time.c ../hle_table.c -framework CoreFoundation
$(B)/t_oe: t_oe.c ../hle_oe.c ../hle.h ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -Wno-unused-function -I.. $(GINC) -o $@ t_oe.c
$(B)/t_friends: t_friends.c ../hle_friends.c ../hle.h ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -Wno-unused-function -I.. $(GINC) -o $@ t_friends.c
$(B)/t_condvar: t_condvar.c t_condvar_stub.c ../hle_thread.c ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -Wno-unused-function -DDM_TEST_HOOKS -I.. $(GINC) -o $@ t_condvar.c t_condvar_stub.c ../hle_thread.c
$(B)/t_condvar_old: t_condvar.c t_condvar_stub.c ../hle_thread.c ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -Wno-unused-function -DDM_TEST_HOOKS -DDM_TEST_CV_OLD_ORDER -I.. $(GINC) -o $@ t_condvar.c t_condvar_stub.c ../hle_thread.c
$(B)/t_pollwait: t_pollwait.c t_condvar_stub.c ../hle_thread.c ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -g -Wall -Werror -Wno-unused-function -I.. $(GINC) -o $@ t_pollwait.c t_condvar_stub.c
$(B)/t_clockwait: t_clockwait.c t_condvar_stub.c ../hle_thread.c ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -g -Wall -Werror -Wno-unused-function -I.. $(GINC) -o $@ t_clockwait.c t_condvar_stub.c
$(B)/t_yield_pri: t_yield_pri.c t_condvar_stub.c ../hle_thread.c ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -g -Wall -Werror -Wno-unused-function -I.. $(GINC) -o $@ t_yield_pri.c t_condvar_stub.c
$(B)/t_lockstep: t_lockstep.c t_condvar_stub.c ../hle_thread.c ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -g -Wall -Werror -Wno-unused-function -DDM_TEST_LOCKSTEP_CLOCK -I.. $(GINC) -o $@ t_lockstep.c t_condvar_stub.c
$(B)/t_lockstep_cntpct: t_lockstep_cntpct.c ../hle_arm32.c ../arm32.h ../hle.h ../dm.h ../gen/arm32_bridges_gen.h $(GAME_H) | $(B)
	$(CLANG) -O1 -g -Wall -Werror -Wno-unused-function -I.. -I../gen $(GINC) -o $@ t_lockstep_cntpct.c
../gen/arm32_bridges_gen.h: FORCE
	$(MAKE) -C .. gen/arm32_bridges_gen.h
$(B)/t_lockstep_audren_close: t_lockstep_audren_close.c t_condvar_stub.c ../hle_thread.c ../hle_guestthread.c ../hle_sf.c ../hle_audren_sv.c ../hle.h ../dm.h ../arm32.h $(GAME_H) | $(B)
	$(CLANG) -O1 -g -Wall -Werror -Wno-unused-function -DDM_TEST_LOCKSTEP_CLOCK -I.. $(GINC) -o $@ t_lockstep_audren_close.c t_condvar_stub.c
$(B)/t_lockstep_audren_sv: t_lockstep_audren_sv.c t_condvar_stub.c ../hle_thread.c ../hle_guestthread.c ../hle_sf.c ../hle_audren_sv.c ../hle.h ../dm.h ../arm32.h $(GAME_H) | $(B)
	$(CLANG) -O1 -g -Wall -Werror -Wno-unused-function -DDM_TEST_LOCKSTEP_CLOCK -I.. $(GINC) -o $@ t_lockstep_audren_sv.c t_condvar_stub.c
$(B)/t_lockstep_time: t_lockstep_time.c t_condvar_stub.c ../hle_thread.c ../hle_time.c ../hle.h ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -g -Wall -Werror -Wno-unused-function -DDM_TEST_LOCKSTEP_CLOCK -I.. $(GINC) -o $@ t_lockstep_time.c t_condvar_stub.c -framework CoreFoundation
$(B)/t_lockstep_order: t_lockstep_order.c t_condvar_stub.c ../hle_thread.c ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -g -Wall -Werror -Wno-unused-function -DDM_TEST_LOCKSTEP_CLOCK -I.. $(GINC) -o $@ t_lockstep_order.c t_condvar_stub.c
$(B)/t_lockstep_paths: t_lockstep_paths.c t_condvar_stub.c ../hle_thread.c ../hle_guestthread.c ../hle.h ../dm.h ../arm32.h $(GAME_H) | $(B)
	$(CLANG) -O1 -g -Wall -Werror -Wno-unused-function -DDM_TEST_LOCKSTEP_CLOCK -I.. $(GINC) -o $@ t_lockstep_paths.c t_condvar_stub.c
$(B)/t_scheduler_config: t_scheduler_config.c t_condvar_stub.c ../hle_thread.c ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -g -Wall -Werror -Wno-unused-function -I.. $(GINC) -o $@ t_scheduler_config.c t_condvar_stub.c
.PHONY: scheduler-config scheduler-config-tsan
scheduler-config: $(B)/t_scheduler_config
	$(B)/t_scheduler_config default
	$(B)/t_scheduler_config custom
	$(B)/t_scheduler_config off
	$(B)/t_scheduler_config empty
	$(B)/t_scheduler_config large
	$(B)/t_scheduler_config invalid
	$(B)/t_scheduler_config backoff
scheduler-config-tsan:
	$(MAKE) B=$(B)/scheduler-tsan SAN="$(TSAN_FLAGS)" scheduler-config
run: scheduler-config
tsan-threads-run: scheduler-config
$(B)/t_preempt: t_preempt.c t_condvar_stub.c ../hle_thread.c ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -g -Wall -Werror -Wno-unused-function -I.. $(GINC) -o $@ t_preempt.c t_condvar_stub.c
# the pause tests supply module_of (the stub's reports no guest code) through DM_TEST_MODULE_OF
$(B)/t_pause: t_pause.c t_condvar_stub.c ../hle_thread.c ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -g -Wall -Werror -Wno-unused-function -DDM_TEST_MODULE_OF -I.. $(GINC) -o $@ t_pause.c t_condvar_stub.c
$(B)/t_pause_stress: t_pause_stress.c t_condvar_stub.c ../hle_thread.c ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -g -Wall -Werror -Wno-unused-function -DDM_TEST_MODULE_OF -I.. $(GINC) -o $@ t_pause_stress.c t_condvar_stub.c
$(B)/t_hitch_dump: t_hitch_dump.c t_condvar_stub.c ../hle_thread.c ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -g -Wall -Werror -Wno-unused-function -I.. $(GINC) -o $@ t_hitch_dump.c t_condvar_stub.c
.PHONY: preempt
preempt: $(B)/t_preempt
	$(B)/t_preempt
	$(B)/t_preempt --all-peers
# the stop-the-world stress for longer: make pause-stress [PAUSE_STRESS_SECONDS=N] (run does 1 s, where the stale pause showed in the first few dozen of about 3,700 cycles)
PAUSE_STRESS_SECONDS ?= 30
.PHONY: pause-stress
pause-stress: $(B)/t_pause_stress
	$(B)/t_pause_stress --seconds $(PAUSE_STRESS_SECONDS)
run: $(B)/t_preempt
# the Vorbis tests build their own packets and need no game profile (they build without GAME)
$(B)/t_vorbis: t_vorbis.c ../../third_party/stb_vorbis/stb_vorbis.c | $(B)
	$(CLANG) -O1 -g -Wno-unused-function -Wno-tautological-compare -o $@ t_vorbis.c
$(B)/t_vorbis_divides: t_vorbis.c ../../third_party/stb_vorbis/stb_vorbis.c | $(B)
	$(CLANG) -O1 -g -DSTB_VORBIS_DIVIDES_IN_RESIDUE -Wno-unused-function -Wno-tautological-compare -o $@ t_vorbis.c
run: $(B)/t_movie_vpx
run: $(B)/t_codec_opus
run: $(B)/t_codec_video
run: $(B)/t_movie_avc
$(B)/t_movie_avc: t_movie_avc.c movie_client.h ../hle_movie.c ../hle_movie_avc.c ../hle_movie_avc.h ../hle_movie_vt.h $(GAME_H) ../gen/vpx/libvpx.a | $(B)
	$(CLANG) -O1 -g -Wno-unused-function -Wno-tautological-compare $(GINC) -I../../third_party/libvpx -I../../third_party/libvpx/config -I../../third_party/stb_vorbis -Wl,-dead_strip -o $@ t_movie_avc.c ../gen/vpx/libvpx.a \
		-framework AudioToolbox -framework CoreAudio -framework VideoToolbox -framework CoreMedia -framework CoreVideo -framework CoreFoundation
$(B)/t_movie_vpx: t_movie_vpx.c movie_client.h ../hle_movie.c $(GAME_H) ../gen/vpx/libvpx.a | $(B)
	$(CLANG) -O1 -g -Wno-unused-function -Wno-tautological-compare $(GINC) -I../../third_party/libvpx -I../../third_party/libvpx/config -I../../third_party/stb_vorbis -Wl,-dead_strip -o $@ t_movie_vpx.c ../gen/vpx/libvpx.a -framework AudioToolbox -framework CoreAudio -framework CoreFoundation
$(B)/t_codec_opus: t_codec_opus.c ../hle_codec.c ../hle.h ../dm.h $(GAME_H) ../gen/opus/libopus.a | $(B)
	$(CLANG) -O1 -g -Wall -Werror -Wno-unused-function -I.. $(GINC) -I../../third_party/opus/include -o $@ t_codec_opus.c ../gen/opus/libopus.a
$(B)/t_codec_video: t_codec_video.c movie_vt_data.h ../hle_codec_video.c ../hle_movie.c ../hle_movie_avc.c ../hle_movie_avc.h ../hle_movie_av1.c ../hle_movie_av1.h ../hle_movie_vt.h ../hle_movie_yuv.h $(GAME_H) ../gen/vpx/libvpx.a ../gen/dav1d/libdav1d.a | $(B)
	$(CLANG) -O1 -g -Wall -Werror -Wno-unused-function -Wno-tautological-compare -fsanitize=address,undefined $(GINC) -I../../third_party/libvpx -I../../third_party/libvpx/config -I../../third_party/dav1d/include -I../../third_party/stb_vorbis -o $@ t_codec_video.c ../gen/vpx/libvpx.a ../gen/dav1d/libdav1d.a \
		-framework AudioToolbox -framework CoreAudio -framework VideoToolbox -framework CoreMedia -framework CoreVideo -framework CoreFoundation
../gen/vpx/libvpx.a: FORCE
	$(MAKE) -C .. gen/vpx/libvpx.a
../gen/dav1d/libdav1d.a: FORCE
	$(MAKE) -C .. gen/dav1d/libdav1d.a
../gen/opus/libopus.a: FORCE
	$(MAKE) -C .. gen/opus/libopus.a
.PHONY: FORCE
FORCE:
$(B):
	mkdir -p $@
.PHONY: run tsan
$(B)/t_resolution: t_resolution.c ../hle_fpslock.c ../hle.h ../dm.h $(GAME_H) | $(B)
	clang -O1 -Wall -Werror -Wno-unused-function -fsanitize=undefined -I.. $(GINC) -o $@ t_resolution.c
.PHONY: resolution
run: resolution
resolution: $(B)/t_resolution
	@for fps in 0 30 60; do for mode in 0 1 unset invalid; do $(B)/t_resolution $$mode $$fps native || exit 1; done; done
	$(B)/t_resolution 1 60 old
	$(B)/t_resolution 1 30 wrong
	@for fps in 0 30 60; do for mode in 0 1 unset invalid; do $(B)/t_resolution $$mode $$fps asia || exit 1; done; done
tsan: $(B)/t_audio_spsc_tsan $(B)/t_hid_tsan
	$(B)/t_audio_spsc_tsan
	TMPDIR="$(abspath $(B))" $(B)/t_hid_tsan

MEM_FLAGS = -O1 -Wall -Werror -Wno-unused-function -Imemory_profile -I.. -framework CoreFoundation
MEM_DEPS = t_svc_memory.c memory_profile/game_profile.h ../hle_svc.c ../hle_guestthread.c ../hle.h ../dm.h
$(B)/t_svc_memory: $(MEM_DEPS) | $(B)
	$(CLANG) $(MEM_FLAGS) -fsanitize=undefined -o $@ t_svc_memory.c
$(B)/t_svc_memory_aligned: $(MEM_DEPS) | $(B)
	$(CLANG) $(MEM_FLAGS) -fsanitize=undefined -DDM_GAME_MEM_ALIAS_ALIGN=0x100000000ull -o $@ t_svc_memory.c
$(B)/t_svc_memory_39bit: $(MEM_DEPS) | $(B)
	$(CLANG) $(MEM_FLAGS) -fsanitize=undefined -DDM_GAME_MEM_39BIT=1 -o $@ t_svc_memory.c
$(B)/t_svc_memory_unlimited: $(MEM_DEPS) | $(B)
	$(CLANG) $(MEM_FLAGS) -fsanitize=undefined -DDM_SVC_NO_MAP_LIMIT -o $@ t_svc_memory.c
$(B)/t_svc_memory_ounce: $(MEM_DEPS) | $(B)
	$(CLANG) $(MEM_FLAGS) -fsanitize=undefined -DTEST_SDK_OUNCE=1 -o $@ t_svc_memory.c
$(B)/t_svc_memory_ounce_unlimited: $(MEM_DEPS) | $(B)
	$(CLANG) $(MEM_FLAGS) -fsanitize=undefined -DDM_SVC_NO_MAP_LIMIT -DTEST_SDK_OUNCE=1 -o $@ t_svc_memory.c
$(B)/t_svc_memory_16k: $(MEM_DEPS) | $(B)
	$(CLANG) $(MEM_FLAGS) -fsanitize=address,undefined -DTEST_PAGE_16K -o $@ t_svc_memory.c
$(B)/t_svc_memory_tsan: $(MEM_DEPS) | $(B)
	$(CLANG) $(MEM_FLAGS) -fsanitize=thread -o $@ t_svc_memory.c
$(B)/t_svc_memory_dirty: $(MEM_DEPS) ../../gfx/nvn/nvn_dirty.c ../../gfx/nvn/nvn_dirty.h | $(B)
	$(CLANG) $(MEM_FLAGS) -DTEST_REAL_DIRTY -o $@ t_svc_memory.c ../../gfx/nvn/nvn_dirty.c
.PHONY: memory memory-base memory-default memory-39bit memory-unlimited memory-ounce memory-ounce-unlimited memory-16k memory-tsan memory-dirty memory-profile
memory-default: $(B)/t_svc_memory
	$(B)/t_svc_memory
memory-39bit: $(B)/t_svc_memory $(B)/t_svc_memory_aligned $(B)/t_svc_memory_39bit
	$(B)/t_svc_memory_39bit
	DM_ALIAS_SIZE=0x10000000 $(B)/t_svc_memory_39bit --alias-probe
	DM_STACK_SIZE=0x01400000 $(B)/t_svc_memory --stack-probe
	DM_ALIAS_SIZE=0x10000000 $(B)/t_svc_memory_aligned --alias-probe
	DM_STACK_SIZE=0x01400000 $(B)/t_svc_memory_aligned --stack-probe
memory-base: memory-default memory-39bit
memory-unlimited: $(B)/t_svc_memory_unlimited
	$(B)/t_svc_memory_unlimited
memory-ounce: $(B)/t_svc_memory_ounce
	$(B)/t_svc_memory_ounce
	DM_ALIAS_SIZE=0x10000000 $(B)/t_svc_memory_ounce --alias-probe
memory-ounce-unlimited: $(B)/t_svc_memory_ounce_unlimited
	$(B)/t_svc_memory_ounce_unlimited
memory-16k: $(B)/t_svc_memory_16k
	$(B)/t_svc_memory_16k
memory: memory-base memory-unlimited memory-ounce memory-ounce-unlimited memory-16k
memory-tsan: $(B)/t_svc_memory_tsan
	$(B)/t_svc_memory_tsan
	DM_STACK_SIZE=0x01400000 $(B)/t_svc_memory_tsan --stack-probe
memory-dirty: $(B)/t_svc_memory_dirty
	$(B)/t_svc_memory_dirty
memory-profile: $(B)/t_svc_memory
	DM_TEST_BUILD=$(B) $(PYTHON) test_memory_profile.py
# The same test with the guest's memory in files (DM_GUEST_FILE, hle_svc.c), one file and then 64 MB files, made in isolated build subdirectories so they can run in parallel
# (0: the files could not be made there, and the guest stayed anonymous)
GUEST_FILE_ENV = DM_GUEST_FILE=1 DM_GUEST_FILE_MIN_FREE=0
.PHONY: memory-file memory-file-single memory-file-64m memory-file-16k
memory-file-single: $(B)/t_svc_memory | $(B)
	@mkdir -p "$(abspath $(B))/gf-single"
	$(GUEST_FILE_ENV) DM_GUEST_FILE_DIR="$(abspath $(B))/gf-single" $(B)/t_svc_memory
memory-file-64m: $(B)/t_svc_memory | $(B)
	@mkdir -p "$(abspath $(B))/gf-64m"
	$(GUEST_FILE_ENV) DM_GUEST_FILE_DIR="$(abspath $(B))/gf-64m" DM_GUEST_FILE_CHUNK=64M $(B)/t_svc_memory
memory-file-16k: $(B)/t_svc_memory_16k | $(B)
	@mkdir -p "$(abspath $(B))/gf-16k"
	$(GUEST_FILE_ENV) DM_GUEST_FILE_DIR="$(abspath $(B))/gf-16k" DM_GUEST_FILE_CHUNK=64M $(B)/t_svc_memory_16k
memory-file: memory-file-single memory-file-64m memory-file-16k
run: memory memory-dirty memory-profile memory-file

# A native blocking notification wait must release the thread's guest core.
$(B)/t_notify_sched: t_notify_sched.c t_condvar_stub.c ../hle_thread.c ../hle_oe.c ../hle.h ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -g -Wall -Werror -Wno-unused-function -DDM_TEST_THREAD_ENTER -I.. $(GINC) -o $@ t_notify_sched.c t_condvar_stub.c
.PHONY: notify-scheduler
notify-scheduler: $(B)/t_notify_sched
	$(B)/t_notify_sched
	$(B)/t_notify_sched --all-peers
run: notify-scheduler

# Same-core handoff notification and timed recheck, using real thread SVCs.
$(B)/t_handoff_wait: t_handoff_wait.c t_condvar_stub.c ../hle_thread.c ../dm.h $(GAME_H) | $(B)
	$(CLANG) -O1 -g -Wall -Werror -Wno-unused-function -DDM_TEST_THREAD_ENTER -I.. $(GINC) -o $@ t_handoff_wait.c t_condvar_stub.c
.PHONY: handoff-wait
handoff-wait: $(B)/t_handoff_wait
	$(B)/t_handoff_wait
	$(B)/t_handoff_wait --all-peers
run: handoff-wait

# Sanitizer builds (../../sanitizers/sanitizers.mk): make asan runs every test of run under ASan and UBSan; make tsan-threads runs the tests that start threads under TSan
# (t_audio_spsc, t_hid and t_svc_memory have their own TSan targets above: tsan, memory-tsan)
include ../../sanitizers/sanitizers.mk
.PHONY: asan tsan-threads tsan-threads-run tsan-run-save-sync $(TSAN_SAVE_SYNC_SHARDS) tsan-run-net tsan-run-fs tsan-run-audio tsan-run-movie tsan-run-sched
asan:
	@$(call san_fresh,$(B)/asan,$(ASAN_FLAGS))
	$(ASAN_ENV) $(MAKE) B=$(B)/asan SAN="$(ASAN_FLAGS)" run
TSAN_T = t_audio t_audio_in t_audio_stats t_audio_device t_thread_leak t_oe t_fs_commit_list t_fs_case t_save_sync t_condvar t_condvar_old t_preempt t_hitch_dump t_system_event t_notify_sched t_handoff_wait t_altstack t_sync_wait t_arbitrate_lock t_ue_heap_span
TSAN_T += t_net_eventfd t_net_loopback t_net t_net_resolve t_ssl t_ldn t_account t_nfc t_movie_avc
tsan-threads:
	@$(call san_fresh,$(B)/tsan,$(TSAN_FLAGS))
	$(TSAN_ENV) $(MAKE) B=$(B)/tsan SAN="$(TSAN_FLAGS)" tsan-threads-run
$(TSAN_SAVE_SYNC_SHARDS): tsan-run-save-sync-%: $(B)/t_save_sync | $(B)
	@mkdir -p "$(abspath $(B))/tmp-save-sync-$*"
	TMPDIR="$(abspath $(B))/tmp-save-sync-$*" $(B)/t_save_sync --shard $*
tsan-run-save-sync: $(TSAN_SAVE_SYNC_SHARDS)
tsan-run-net: $(B)/t_net_eventfd $(B)/t_net_loopback $(B)/t_net $(B)/t_net_resolve $(B)/t_ssl $(B)/t_ldn
	$(B)/t_net_eventfd
	$(B)/t_net_loopback
	$(B)/t_net
	$(B)/t_net --online
	$(B)/t_net_resolve
	$(PYTHON) test_ssl_transport.py $(B)/t_ssl
	$(B)/t_ldn
tsan-run-fs: $(B)/t_account $(B)/t_nfc $(B)/t_fs_commit_list $(B)/t_fs_case | $(B)
	@mkdir -p "$(abspath $(B))/tmp-fs"
	$(B)/t_account
	TMPDIR="$(abspath $(B))/tmp-fs" $(B)/t_nfc
	TMPDIR="$(abspath $(B))/tmp-fs" $(B)/t_fs_commit_list
	TMPDIR="$(abspath $(B))/tmp-fs" $(B)/t_fs_case
tsan-run-audio: $(B)/t_audio $(B)/t_audio_in $(B)/t_audio_stats $(B)/t_audio_device
	$(B)/t_audio
	$(B)/t_audio_in
	$(B)/t_audio_stats
	$(B)/t_audio_device
# Configure against a late packet only: output_notifications in the same test counts events exactly, and TSan's timing can deliver one twice
tsan-run-movie: $(B)/t_movie_avc
	CONFIGURE_ONLY=1 $(B)/t_movie_avc
tsan-run-sched: $(B)/t_thread_leak $(B)/t_oe $(B)/t_condvar $(B)/t_condvar_old $(B)/t_preempt $(B)/t_hitch_dump $(B)/t_system_event $(B)/t_notify_sched $(B)/t_handoff_wait $(B)/t_altstack $(B)/t_sync_wait $(B)/t_arbitrate_lock $(B)/t_ue_heap_span
	$(B)/t_thread_leak
	$(B)/t_oe
	$(B)/t_condvar
	$(B)/t_condvar_old
	$(B)/t_preempt
	$(B)/t_preempt --all-peers
	$(B)/t_hitch_dump
	$(B)/t_system_event
	$(B)/t_notify_sched
	$(B)/t_notify_sched --all-peers
	$(B)/t_handoff_wait
	$(B)/t_handoff_wait --all-peers
	$(B)/t_altstack
	$(B)/t_sync_wait
	$(B)/t_arbitrate_lock
	$(B)/t_ue_heap_span
	DM_QOS_MAP=1 $(B)/t_notify_sched
	DM_QOS_MAP=1 $(B)/t_notify_sched --all-peers
tsan-threads-run: $(TSAN_SAVE_SYNC_SHARDS) tsan-run-net tsan-run-fs tsan-run-audio tsan-run-movie tsan-run-sched
$(B)/t_pad_hid: t_pad_hid.c ../pad_hid.h ../stick_deadzone.h ../dm_input.h | $(B)
	$(CLANG) -O1 -g -Wall -Werror -Wno-unused-function -fsanitize=address,undefined -I.. -o $@ t_pad_hid.c
run: $(B)/t_pad_gip $(B)/t_pad_xusb $(B)/t_pad_gip_mac
$(B)/t_pad_gip: t_pad_gip.c ../pad_gip.h ../pad_hid.h ../stick_deadzone.h ../dm_input.h | $(B)
	$(CLANG) -O1 -g -Wall -Werror -Wno-unused-function -fsanitize=address,undefined -I.. -o $@ t_pad_gip.c
$(B)/t_pad_xusb: t_pad_xusb.c ../pad_xusb.h ../pad_hid.h ../stick_deadzone.h ../dm_input.h | $(B)
	$(CLANG) -O1 -g -Wall -Werror -Wno-unused-function -fsanitize=address,undefined -I.. -o $@ t_pad_xusb.c
$(B)/t_pad_gip_mac: t_pad_gip_mac.m ../pad_gip_mac.h ../pad_gip.h ../pad_xusb.h ../pad_hid.h ../stick_deadzone.h ../pad_slots.h ../dm_input.h | $(B)
	$(CLANG) -O1 -g -fobjc-arc -Wall -Werror -Wno-unused-function -fsanitize=address,undefined -I.. -o $@ t_pad_gip_mac.m -framework Foundation -framework IOKit -framework IOUSBHost
run: $(B)/t_pad_ds3
$(B)/t_pad_ds3: t_pad_ds3.c ../pad_ds3.h ../pad_hid.h ../stick_deadzone.h ../dm_input.h | $(B)
	$(CLANG) -O1 -g -Wall -Werror -Wno-unused-function -fsanitize=address,undefined -I.. -o $@ t_pad_ds3.c
run: $(B)/t_pad_steam
$(B)/t_pad_steam: t_pad_steam.c ../pad_steam.h ../pad_hid.h ../stick_deadzone.h ../dm_input.h | $(B)
	$(CLANG) -O1 -g -Wall -Werror -Wno-unused-function -fsanitize=address,undefined -I.. -o $@ t_pad_steam.c
run: $(B)/t_pad_pro $(B)/t_stick_deadzone
$(B)/t_pad_pro: t_pad_pro.c ../pad_pro.h ../stick_deadzone.h ../dm_input.h | $(B)
	$(CLANG) -O1 -g -Wall -Werror -Wno-unused-function -fsanitize=address,undefined -I.. -o $@ t_pad_pro.c
$(B)/t_stick_deadzone: t_stick_deadzone.c ../stick_deadzone.h ../pad_hid.h ../pad_gip.h ../pad_xusb.h ../pad_pro.h ../pad_jc1.h ../switch2_proto.h ../dm_input.h | $(B)
	$(CLANG) -O1 -g -Wall -Werror -Wno-unused-function -fsanitize=address,undefined -I.. -o $@ t_stick_deadzone.c
$(B)/t_switch2: t_switch2.c ../switch2_proto.h ../stick_deadzone.h ../dm_input.h | $(B)
	$(CLANG) -O1 -g -Wall -Werror -Wno-unused-function -fsanitize=address,undefined -I.. -o $@ t_switch2.c
run: $(B)/t_gmem_map
$(B)/t_gmem_map: t_gmem_map.c ../../gfx/nvn/nvn_gmem_map.h ../../gfx/nvn/dmsh_abi.h | $(B)
	$(CLANG) -O1 -g -Wall -Werror -Wno-unused-function $(if $(findstring -fsanitize,$(SAN)),,-fsanitize=address,undefined) -I../../gfx/nvn -o $@ t_gmem_map.c

# Line coverage (../../sanitizers/coverage.mk): make coverage builds every test of run into $(B)/cov with COV_FLAGS, runs them and writes $(B)/cov/coverage.lcov.
# It measures, it does not test: make -i runs every test even after one fails (the plain run reports that), so the coverage of the others is kept.
include ../../sanitizers/coverage.mk
.PHONY: coverage
coverage:
	@$(call san_fresh,$(B)/cov,$(COV_FLAGS))
	rm -rf $(B)/cov/prof
	LLVM_PROFILE_FILE="$(call cov_profile,$(B)/cov)" $(MAKE) -i B=$(B)/cov SAN="$(COV_FLAGS)" run
	@$(call cov_export,$(B)/cov)
# loader.c includes the frame step's header (FSTEP_UNIT_OFF, nvn_fstep_target_put)
$(B)/t_symbols $(B)/t_nro: ../../gfx/nvn/nvn_fstep.h
