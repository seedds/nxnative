# Unit tests: make compiles and runs them (seconds)
# Source files are included by wildcard, same convention as GFX in the host Makefile (hle_nvn.c is #included directly by t_nvn.c, so it is excluded); adding new source files needs no change here
# Runtime game profile lives in dm/host/game_profile.h + game_profile.c (shared across all games; GAME= is optional and selects a game_profile.tsv at run time via DM_GAME_PROFILE)
GAME_H = ../../host/game_profile.h
ifneq ($(strip $(GAME)),)
GAME_PROFILE = ../../host/gen/$(GAME)/game_profile.tsv
export DM_GAME_PROFILE := $(abspath $(GAME_PROFILE))
$(GAME_PROFILE): host_msl_force
	$(MAKE) -C ../../host game_profile GAME=$(GAME)
endif

# The host's shaders compiled for the Mac (host_msl_gen.h, made by the host Makefile from dm/gfx/msl; nvn/host_msl.m loads them)
MSL_H = ../../host/gen/msl-macosx/host_msl_gen.h
CCACHE ?=
CLANG = $(CCACHE) clang
DEBUG ?= -g
# CI's build check compiles the tests it does not run with OPT=-O0: the same errors and the same link, without the optimizer's time
OPT ?= -O1
CFLAGS=$(OPT) $(DEBUG) -Wall -Wno-unused-function -I../../host -I../nvn/include -I$(dir $(MSL_H))
GFX=$(filter-out ../nvn/hle_nvn.c,$(sort $(wildcard ../nvn/*.c ../nvn/*.m ../nvn/*.S ../tex/*.c ../tex/*.m)))
GFX_H=$(filter-out ../nvn/dmsh_chain.h,$(wildcard ../nvn/*.h ../nvn/*.inc ../nvn/include/*.h ../tex/*.h)) ../../host/hle.h ../../host/registration.h $(GAME_H) $(MSL_H)
.DEFAULT_GOAL := t_nvn   # keep the default goal explicit before generated-header rules
$(MSL_H): $(wildcard ../msl/*.metal) ../tools/host_msl.py host_msl_force
	$(MAKE) -C ../../host host_msl
.PHONY: host_msl_force
host_msl_force:
FW=-framework Metal -framework MetalFX -framework Foundation -framework IOKit -framework QuartzCore -framework ImageIO -framework CoreGraphics -framework UniformTypeIdentifiers
# Host crash.c is linked in as well: the write-protect unit tests go through the same page-fault hook as production
# Tests that #include nvn_mtl.m link the rest of the NVN layer beside it (hle_nvn.c: memory pools, sparse pools, serials) and the host's large stack, with weak stubs of what they need of the host (t_host_stubs.c)
MTL_T_DEP=../nvn/hle_nvn.c ../../host/game_profile.c ../../host/crash.c ../../host/hle_bigstack.c t_host_stubs.c $(GFX) $(GFX_H)
MTL_T_SRC=../nvn/hle_nvn.c ../../host/game_profile.c ../../host/crash.c ../../host/hle_bigstack.c t_host_stubs.c $(filter-out ../nvn/nvn_mtl.m,$(GFX))
# Shared objects under build/obj: one object tree across all games, compiling MTL_T_SRC / REGISTRATION_SRC once instead of per game or per test.
OBJ_DIR = build/obj$(if $(DEBUG),,-nog)$(filter-out -O1,$(OPT))
to_obj = $(foreach s,$(1),$(patsubst ../%,$(2)/up/%,$(patsubst ../../%,$(2)/up2/%,$(if $(filter ../%,$(s)),$(s),$(2)/t/$(s)))).o)
MTL_T_OBJ = $(call to_obj,$(MTL_T_SRC),$(OBJ_DIR))
MTL_T_NOHLE_OBJ = $(filter-out $(OBJ_DIR)/up/nvn/hle_nvn.c.o,$(MTL_T_OBJ))
NVN_MTL_OBJ = $(OBJ_DIR)/up/nvn/nvn_mtl.m.o
$(OBJ_DIR)/up/%.o: ../% $(GFX_H)
	@mkdir -p $(dir $@)
	$(CLANG) $(CFLAGS) -fobjc-arc -c $< -o $@
$(OBJ_DIR)/up2/%.o: ../../% $(GFX_H)
	@mkdir -p $(dir $@)
	$(CLANG) $(CFLAGS) -fobjc-arc -c $< -o $@
$(OBJ_DIR)/t/t_host_stubs.c.o: t_host_stubs.c $(GFX_H)
	@mkdir -p $(dir $@)
	$(CLANG) $(CFLAGS) -fobjc-arc -c $< -o $@
$(OBJ_DIR)/t/%.o: % $(MTL_T_DEP)
	@mkdir -p $(dir $@)
	$(CLANG) $(CFLAGS) -fobjc-arc -c $< -o $@
$(OBJ_DIR)/vk/t/%.o: % ../vk/hle_vk.m $(MTL_T_DEP)
	@mkdir -p $(dir $@)
	$(CLANG) $(CFLAGS) -I../../third_party/vulkan-headers/include -fobjc-arc -c $< -o $@
TSAN_OBJ_FLAGS = $(CFLAGS) -fobjc-arc -fsanitize=thread
MTL_T_TSAN_OBJ = $(call to_obj,$(MTL_T_SRC),$(OBJ_DIR)/tsan)
MTL_T_TSAN_NOHLE_OBJ = $(filter-out $(OBJ_DIR)/tsan/up/nvn/hle_nvn.c.o,$(MTL_T_TSAN_OBJ))
NVN_MTL_TSAN_OBJ = $(OBJ_DIR)/tsan/up/nvn/nvn_mtl.m.o
$(OBJ_DIR)/tsan/up/%.o: ../% $(GFX_H)
	@mkdir -p $(dir $@)
	$(CLANG) $(TSAN_OBJ_FLAGS) -c $< -o $@
$(OBJ_DIR)/tsan/up2/%.o: ../../% $(GFX_H)
	@mkdir -p $(dir $@)
	$(CLANG) $(TSAN_OBJ_FLAGS) -c $< -o $@
$(OBJ_DIR)/tsan/t/t_host_stubs.c.o: t_host_stubs.c $(GFX_H)
	@mkdir -p $(dir $@)
	$(CLANG) $(TSAN_OBJ_FLAGS) -c $< -o $@
$(OBJ_DIR)/tsan/t/%.o: % $(MTL_T_DEP)
	@mkdir -p $(dir $@)
	$(CLANG) $(TSAN_OBJ_FLAGS) -c $< -o $@
ASAN_NG_FLAGS = $(CFLAGS) -fobjc-arc -fsanitize=address,undefined -mllvm -asan-globals=0
MTL_T_ASAN_NG_OBJ = $(call to_obj,$(MTL_T_SRC),$(OBJ_DIR)/asan-ng)
MTL_T_ASAN_NG_NOHLE_OBJ = $(filter-out $(OBJ_DIR)/asan-ng/up/nvn/hle_nvn.c.o,$(MTL_T_ASAN_NG_OBJ))
$(OBJ_DIR)/asan-ng/up/%.o: ../% $(GFX_H)
	@mkdir -p $(dir $@)
	$(CLANG) $(ASAN_NG_FLAGS) -c $< -o $@
$(OBJ_DIR)/asan-ng/up2/%.o: ../../% $(GFX_H)
	@mkdir -p $(dir $@)
	$(CLANG) $(ASAN_NG_FLAGS) -c $< -o $@
$(OBJ_DIR)/asan-ng/t/t_host_stubs.c.o: t_host_stubs.c $(GFX_H)
	@mkdir -p $(dir $@)
	$(CLANG) $(ASAN_NG_FLAGS) -c $< -o $@
$(OBJ_DIR)/asan-ng/t/%.o: % $(MTL_T_DEP)
	@mkdir -p $(dir $@)
	$(CLANG) $(ASAN_NG_FLAGS) -c $< -o $@
# CPU-only section walks, including every registration producer; ASan needs no prefix ignorelist.
REGISTRATION_SRC=../gl/hle_gl.m ../../host/hle.c ../../host/hle_table.c ../../host/hle_sf.c ../nvn/nvn_mtl.m $(MTL_T_SRC)
REGISTRATION_DEP=Makefile t_registration.m ../vk/hle_vk.m $(REGISTRATION_SRC) $(MTL_T_DEP)
REG_FLAGS=$(CFLAGS) -I../../third_party/vulkan-headers/include -fobjc-arc
REG_ASAN_FLAGS=$(CFLAGS) -fsanitize=address,undefined -fno-omit-frame-pointer -I../../third_party/vulkan-headers/include -fobjc-arc
REGISTRATION_OBJ=$(call to_obj,$(REGISTRATION_SRC),$(OBJ_DIR)/reg)
REGISTRATION_ASAN_OBJ=$(call to_obj,$(REGISTRATION_SRC),$(OBJ_DIR)/reg-asan)
$(OBJ_DIR)/reg/up/%.o: ../% Makefile $(GFX_H)
	@mkdir -p $(dir $@)
	$(CLANG) $(REG_FLAGS) -c $< -o $@
$(OBJ_DIR)/reg/up2/%.o: ../../% Makefile $(GFX_H)
	@mkdir -p $(dir $@)
	$(CLANG) $(REG_FLAGS) -c $< -o $@
$(OBJ_DIR)/reg/t/t_host_stubs.c.o: t_host_stubs.c Makefile $(GFX_H)
	@mkdir -p $(dir $@)
	$(CLANG) $(REG_FLAGS) -c $< -o $@
$(OBJ_DIR)/reg/t/t_registration.m.o: t_registration.m ../vk/hle_vk.m Makefile $(MTL_T_DEP)
	@mkdir -p $(dir $@)
	$(CLANG) $(REG_FLAGS) -c $< -o $@
$(OBJ_DIR)/reg/t/t_registration_dylib.m.o: t_registration.m ../vk/hle_vk.m Makefile $(MTL_T_DEP)
	@mkdir -p $(dir $@)
	$(CLANG) $(REG_FLAGS) -DDM_REGISTRATION_DYLIB -c $< -o $@
$(OBJ_DIR)/reg-asan/up/%.o: ../% Makefile $(GFX_H)
	@mkdir -p $(dir $@)
	$(CLANG) $(REG_ASAN_FLAGS) -c $< -o $@
$(OBJ_DIR)/reg-asan/up2/%.o: ../../% Makefile $(GFX_H)
	@mkdir -p $(dir $@)
	$(CLANG) $(REG_ASAN_FLAGS) -c $< -o $@
$(OBJ_DIR)/reg-asan/t/t_host_stubs.c.o: t_host_stubs.c Makefile $(GFX_H)
	@mkdir -p $(dir $@)
	$(CLANG) $(REG_ASAN_FLAGS) -c $< -o $@
$(OBJ_DIR)/reg-asan/t/t_registration.m.o: t_registration.m ../vk/hle_vk.m Makefile $(MTL_T_DEP)
	@mkdir -p $(dir $@)
	$(CLANG) $(REG_ASAN_FLAGS) -c $< -o $@
$(OBJ_DIR)/reg-asan/t/t_registration_dylib.m.o: t_registration.m ../vk/hle_vk.m Makefile $(MTL_T_DEP)
	@mkdir -p $(dir $@)
	$(CLANG) $(REG_ASAN_FLAGS) -DDM_REGISTRATION_DYLIB -c $< -o $@
$(OBJ_DIR)/up/nvn/dmsh_chain.c.o $(OBJ_DIR)/tsan/up/nvn/dmsh_chain.c.o $(OBJ_DIR)/asan-ng/up/nvn/dmsh_chain.c.o $(OBJ_DIR)/reg/up/nvn/dmsh_chain.c.o $(OBJ_DIR)/reg-asan/up/nvn/dmsh_chain.c.o: ../nvn/dmsh_chain.h
t_registration: $(OBJ_DIR)/reg/t/t_registration.m.o $(REGISTRATION_OBJ)
	clang $(REG_FLAGS) -o $@ $^ $(FW)
t_registration_host: Makefile t_registration.m ../../host/registration.h
	clang -O1 $(DEBUG) -Wall -Werror -DDM_REGISTRATION_HOST -x c -o $@ t_registration.m
libt_registration.dylib: $(OBJ_DIR)/reg/t/t_registration_dylib.m.o $(REGISTRATION_OBJ)
	clang $(REG_FLAGS) -dynamiclib -o $@ $^ $(FW)
.PHONY: check_t_registration
check_t_registration: t_registration t_registration_host libt_registration.dylib
	./t_registration
	./t_registration_host ./libt_registration.dylib
t_registration_asan: $(OBJ_DIR)/reg-asan/t/t_registration.m.o $(REGISTRATION_ASAN_OBJ)
	clang $(REG_ASAN_FLAGS) -o $@ $^ $(FW)
t_registration_asan_host: Makefile t_registration.m ../../host/registration.h
	clang -O1 $(DEBUG) -Wall -Werror -fsanitize=address,undefined -fno-omit-frame-pointer -DDM_REGISTRATION_HOST -x c -o $@ t_registration.m
libt_registration_asan.dylib: $(OBJ_DIR)/reg-asan/t/t_registration_dylib.m.o $(REGISTRATION_ASAN_OBJ)
	clang $(REG_ASAN_FLAGS) -dynamiclib -o $@ $^ $(FW)
.PHONY: registration-asan
registration-asan: t_registration_asan t_registration_asan_host libt_registration_asan.dylib
	ASAN_OPTIONS=halt_on_error=1 UBSAN_OPTIONS=halt_on_error=1 ./t_registration_asan
	ASAN_OPTIONS=halt_on_error=1 UBSAN_OPTIONS=halt_on_error=1 ./t_registration_asan_host ./libt_registration_asan.dylib
t_rt_unbind: $(OBJ_DIR)/t/t_rt_unbind.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_rt_unbind
check_t_rt_unbind: t_rt_unbind
	MTL_DEBUG_LAYER=1 DM_NVN_ENC_THREAD=0 ./t_rt_unbind
	MTL_DEBUG_LAYER=1 DM_NVN_ENC_THREAD=1 ./t_rt_unbind
	MTL_DEBUG_LAYER=1 DM_NVN_ENC_THREAD=0 DM_NVN_UNBIND_DEFER=0 ./t_rt_unbind
	MTL_DEBUG_LAYER=1 DM_NVN_ENC_THREAD=1 DM_NVN_UNBIND_DEFER=0 ./t_rt_unbind
	MTL_DEBUG_LAYER=1 DM_NVN_ENC_THREAD=0 DM_NVN_RT_SUBSET=0 ./t_rt_unbind
t_rt_continue_texu: $(OBJ_DIR)/t/t_rt_continue_texu.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_rt_continue_texu
check_t_rt_continue_texu: t_rt_continue_texu
	MTL_DEBUG_LAYER=1 DM_NVN_ENC_THREAD=0 ./t_rt_continue_texu
	MTL_DEBUG_LAYER=1 DM_NVN_ENC_THREAD=1 ./t_rt_continue_texu
	MTL_DEBUG_LAYER=1 DM_NVN_ENC_THREAD=0 DM_NVN_RT_TEXU=0 ./t_rt_continue_texu
t_rt_sub_depth: $(OBJ_DIR)/t/t_rt_sub_depth.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_rt_sub_depth
check_t_rt_sub_depth: t_rt_sub_depth
	MTL_DEBUG_LAYER=1 DM_NVN_ENC_THREAD=0 DM_NVN_RT_SUB_DEPTH=1 ./t_rt_sub_depth
	MTL_DEBUG_LAYER=1 DM_NVN_ENC_THREAD=1 DM_NVN_RT_SUB_DEPTH=1 ./t_rt_sub_depth
	MTL_DEBUG_LAYER=1 DM_NVN_ENC_THREAD=0 DM_NVN_RT_SUB_DEPTH=0 ./t_rt_sub_depth
	MTL_DEBUG_LAYER=1 DM_NVN_ENC_THREAD=1 DM_NVN_RT_SUB_DEPTH=0 ./t_rt_sub_depth
# The run list: every t_*.c and t_*.m but those in NOT_RUN. `make run` builds them all (in parallel with -j), then runs them one after another, each through its check_
# target: ./t_x by default, with the environment its RUN_ENV gives it (check_t_x: RUN_ENV = MTL_DEBUG_LAYER=1, beside its build rule), or a check_t_x recipe of its own when it
# runs several ways. A new test needs its source and its build rule; no list to add it to. NOT_RUN: helpers linked into other tests (t_host_stubs, t_present_rescue_focus, t_present_queue_front, t_gpu_lost_front, t_link_ticks_screen),
# fixtures test_image_atomic_bounds.py and test_global_memory.py build themselves (t_atomic_return, t_global_memory), t_geometry_primitive_id (the GPU half of test_dmsh_geometry.py, which gives it the directory of
# its translated fixtures), t_compute_loops (test_dmsh_compute_loops.py supplies its rewritten fixtures), t_gpuprof, which CI's CPU subset runs (.github/workflows/tests.yml), t_gpu_fault_kinds, whose cases fault the GPU on purpose, and t_metalwa (the GPU half of test_dmsh_metalwa.py)
NOT_RUN = t_host_stubs t_present_rescue_focus t_present_queue_front t_gpu_lost_front t_link_ticks_screen t_atomic_return t_global_memory t_geometry_primitive_id t_compute_loops t_gpuprof t_gpu_fault_kinds t_metalwa
RUN_TESTS = $(filter-out $(NOT_RUN),$(basename $(sort $(wildcard t_*.c t_*.m))))
check_t_%: t_% $(GAME_PROFILE)
	$(RUN_ENV) ./$<
.PHONY: run check_test_dmsh_pull check_test_tbdr_budget check_test_dmsh_ast_optimizer check_test_dmsh_native_functions
run: $(RUN_TESTS) $(GAME_PROFILE)
	@$(MAKE) --no-print-directory -j1 $(addprefix check_,$(RUN_TESTS)) check_test_dmsh_pull check_test_tbdr_budget check_test_dmsh_ast_optimizer check_test_dmsh_native_functions
check_test_dmsh_pull:
	python3 test_dmsh_pull.py
check_test_tbdr_budget:
	DM_GAME=$(or $(GAME),010015100B514000) python3 test_tbdr_budget.py
check_test_dmsh_ast_optimizer:
	DMSH_TEST_GPU=1 python3 test_dmsh_ast_optimizer.py
check_test_dmsh_native_functions:
	DMSH_TEST_GPU=1 python3 test_dmsh_native_functions.py
t_vertex_viewport_mask: $(OBJ_DIR)/t/t_vertex_viewport_mask.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_vertex_viewport_mask
check_t_vertex_viewport_mask: t_vertex_viewport_mask
	DMSH_TEST_GPU=1 DMSH_TEST_VIEWPORT_HOST="$(CURDIR)/t_vertex_viewport_mask" MTL_DEBUG_LAYER=1 python3 -m unittest test_vertex_viewport_mask.py
t_transform_feedback: $(OBJ_DIR)/t/t_transform_feedback.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_transform_feedback
check_t_transform_feedback: t_transform_feedback
	DM_TEST_TRANSFORM_FEEDBACK="$(CURDIR)/t_transform_feedback" MTL_DEBUG_LAYER=1 python3 -m unittest test_transform_feedback.py
# Per-frame arena blocks: shared between submissions, released above the keep count once idle, never while a pending submission holds them (t_arena_trim.m)
t_arena_trim: $(OBJ_DIR)/t/t_arena_trim.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_arena_trim
check_t_arena_trim: t_arena_trim
	DM_NVN_ENC_THREAD=0 MTL_DEBUG_LAYER=1 ./t_arena_trim
	DM_NVN_ENC_THREAD=1 MTL_DEBUG_LAYER=1 ./t_arena_trim
	DM_NVN_ARENA_TRIM=0 MTL_DEBUG_LAYER=1 ./t_arena_trim
	DM_NVN_ARENA_SHARE=0 MTL_DEBUG_LAYER=1 ./t_arena_trim
t_gfx_suspend: $(OBJ_DIR)/t/t_gfx_suspend.c.o $(MTL_T_NOHLE_OBJ) $(NVN_MTL_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
t_mtl_init: $(OBJ_DIR)/t/t_mtl_init.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_mtl_init
check_t_mtl_init: t_mtl_init
	./t_mtl_init
	DM_PRESENT_QUEUE=0 ./t_mtl_init
	DM_PRESENT_QUEUE=1 ./t_mtl_init
	DM_TEST_NO_METAL4=1 ./t_mtl_init
t_nvn: t_nvn.c ../nvn/hle_nvn.c ../../host/crash.c ../../host/hle_bigstack.c t_host_stubs.c $(GFX) $(GFX_H)
	clang $(CFLAGS) -DDM_TEST_NVN_SDK -fobjc-arc -o $@ t_nvn.c ../../host/crash.c ../../host/hle_bigstack.c t_host_stubs.c $(GFX) $(FW)
t_nvn_accel: $(OBJ_DIR)/t/t_nvn_accel.m.o $(MTL_T_NOHLE_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
check_t_nvn_accel: RUN_ENV = MTL_DEBUG_LAYER=1
$(OBJ_DIR)/t/t_nvn_accel_sbt.m.o: t_nvn_accel.m
t_nvn_accel_sbt: $(OBJ_DIR)/t/t_nvn_accel_sbt.m.o $(MTL_T_NOHLE_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
check_t_nvn_accel_sbt: RUN_ENV = MTL_DEBUG_LAYER=1
t_nvn_resource_stages: $(OBJ_DIR)/t/t_nvn_resource_stages.m.o $(MTL_T_NOHLE_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
check_t_nvn_resource_stages: RUN_ENV = MTL_DEBUG_LAYER=1
t_nvn_rt_state: $(OBJ_DIR)/t/t_nvn_rt_state.m.o $(MTL_T_NOHLE_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
check_t_nvn_rt_state: RUN_ENV = MTL_DEBUG_LAYER=1
$(OBJ_DIR)/t/t_rt_comp.c.o: ../nvn/nvn_rt.h
t_rt_comp: $(OBJ_DIR)/t/t_rt_comp.c.o $(MTL_T_NOHLE_OBJ) $(NVN_MTL_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
$(OBJ_DIR)/t/t_rt_stall.c.o: ../nvn/nvn_rt.h
t_rt_stall: $(OBJ_DIR)/t/t_rt_stall.c.o $(MTL_T_NOHLE_OBJ) $(NVN_MTL_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
t_dirty_slots: t_dirty_slots.c ../nvn/nvn_dirty.c ../../host/crash.c ../nvn/nvn_dirty.h $(GAME_H)
	clang $(CFLAGS) -o $@ t_dirty_slots.c ../../host/crash.c ../nvn/nvn_dirty.c
t_dirty_race: t_dirty_race.c ../nvn/nvn_dirty.c ../../host/crash.c ../nvn/nvn_dirty.h $(GAME_H)
	clang $(CFLAGS) -o $@ t_dirty_race.c ../../host/crash.c
t_dirty_init: t_dirty_init.c ../nvn/nvn_dirty.c ../../host/crash.c ../nvn/nvn_dirty.h $(GAME_H)
	clang $(CFLAGS) -o $@ t_dirty_init.c ../../host/crash.c ../nvn/nvn_dirty.c
t_dirty_init_tsan: t_dirty_init.c ../nvn/nvn_dirty.c ../../host/crash.c ../nvn/nvn_dirty.h $(GAME_H)
	clang $(CFLAGS) -fsanitize=thread -o $@ t_dirty_init.c ../../host/crash.c ../nvn/nvn_dirty.c
.PHONY: tsan-dirty-init
tsan-dirty-init: t_dirty_init_tsan
	TSAN_OPTIONS=halt_on_error=1:abort_on_error=0 ./t_dirty_init_tsan   # exit, not abort: the crash handler this test installs would report the abort
t_dirty_reuse: t_dirty_reuse.c ../nvn/nvn_dirty.c ../../host/crash.c ../nvn/nvn_dirty.h $(GAME_H)
	clang $(CFLAGS) -o $@ t_dirty_reuse.c ../../host/crash.c ../nvn/nvn_dirty.c
t_dirty_reuse_tsan: t_dirty_reuse.c ../nvn/nvn_dirty.c ../../host/crash.c ../nvn/nvn_dirty.h $(GAME_H)
	clang $(CFLAGS) -fsanitize=thread -o $@ t_dirty_reuse.c ../../host/crash.c ../nvn/nvn_dirty.c
.PHONY: tsan-dirty-reuse
tsan-dirty-reuse: t_dirty_reuse_tsan
	TSAN_OPTIONS=halt_on_error=1:abort_on_error=0 ./t_dirty_reuse_tsan 2000   # exit, not abort: the crash handler this test installs would report the abort
t_dirty_retire_race: t_dirty_retire_race.c ../nvn/nvn_dirty.c ../../host/crash.c ../nvn/nvn_dirty.h $(GAME_H)
	clang $(CFLAGS) -o $@ t_dirty_retire_race.c ../../host/crash.c
t_host_msl: t_host_msl.m ../nvn/host_msl.m ../nvn/host_msl.h $(MSL_H)
	clang -O1 -g -Wall -I$(dir $(MSL_H)) -fobjc-arc -o $@ t_host_msl.m ../nvn/host_msl.m -framework Metal -framework Foundation
t_builtin: t_builtin.m ../nvn/nvn_builtin.h ../nvn/host_msl.m $(MSL_H)
	clang -O1 -g -Wall -I$(dir $(MSL_H)) -fobjc-arc -o $@ t_builtin.m ../nvn/host_msl.m -framework Metal -framework Foundation
t_vin: t_vin.m
	clang -O1 -g -Wall -fobjc-arc -o $@ t_vin.m -framework Metal -framework Foundation
t_tbuf2d: t_tbuf2d.m ../nvn/nvn_tex.c ../nvn/nvn_tex.h ../nvn/nvn_rows.h
	clang -O1 -g -Wall -fobjc-arc -o $@ t_tbuf2d.m ../nvn/nvn_tex.c -framework Metal -framework Foundation
t_tbuf_align: t_tbuf_align.m
	clang -O1 -g -Wall -fobjc-arc -o $@ t_tbuf_align.m -framework Metal -framework Foundation
t_tbuf_access: $(OBJ_DIR)/t/t_tbuf_access.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
t_tbuf_live: $(OBJ_DIR)/t/t_tbuf_live.m.o $(MTL_T_NOHLE_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_tbuf_live
check_t_tbuf_live: t_tbuf_live
	MTL_DEBUG_LAYER=1 DM_NVN_ENC_THREAD=0 ./t_tbuf_live
	MTL_DEBUG_LAYER=1 DM_NVN_ENC_THREAD=1 ./t_tbuf_live
t_img_pool: $(OBJ_DIR)/t/t_img_pool.m.o $(MTL_T_NOHLE_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_img_pool
check_t_img_pool: t_img_pool
	MTL_DEBUG_LAYER=1 DM_NVN_ENC_THREAD=0 ./t_img_pool
	MTL_DEBUG_LAYER=1 DM_NVN_ENC_THREAD=1 ./t_img_pool
.PHONY: check_t_tbuf_access
check_t_tbuf_access: t_tbuf_access
	MTL_DEBUG_LAYER=1 DM_NVN_ENC_THREAD=0 ./t_tbuf_access shadow
	MTL_DEBUG_LAYER=1 DM_NVN_ENC_THREAD=0 ./t_tbuf_access rows
	MTL_DEBUG_LAYER=1 DM_NVN_ENC_THREAD=1 ./t_tbuf_access shadow
	MTL_DEBUG_LAYER=1 DM_NVN_ENC_THREAD=1 ./t_tbuf_access rows
t_sparse_layout: t_sparse_layout.c ../nvn/nvn_tex.c ../nvn/nvn_tex.h ../tex/nvn_deswizzle.c ../tex/nvn_deswizzle.h
	clang $(CFLAGS) -o $@ t_sparse_layout.c ../nvn/nvn_tex.c ../tex/nvn_deswizzle.c
t_deswz_gpu: t_deswz_gpu.m ../tex/nvn_deswizzle.c ../tex/nvn_deswizzle_gpu.m ../tex/nvn_deswizzle.h ../tex/nvn_deswizzle_gpu.h ../nvn/nvn_tex.c ../nvn/nvn_tex.h ../nvn/host_msl.m $(MSL_H)
	clang $(CFLAGS) -fobjc-arc -o $@ t_deswz_gpu.m ../tex/nvn_deswizzle.c ../tex/nvn_deswizzle_gpu.m ../nvn/nvn_tex.c ../nvn/host_msl.m -framework Metal -framework Foundation
t_tex_layout: t_tex_layout.c ../nvn/nvn_tex.c ../nvn/nvn_tex.h
	clang -O1 -Wall -o $@ t_tex_layout.c ../nvn/nvn_tex.c
t_refl: t_refl.m ../nvn/nvn_refl.m ../nvn/nvn_refl.h
	clang -O1 -g -Wall -I../nvn -fobjc-arc -o $@ t_refl.m ../nvn/nvn_refl.m -framework Metal -framework Foundation
t_hmap: t_hmap.c ../nvn/nvn_hmap.h
	clang -O1 -Wall -o $@ t_hmap.c
t_ft_hash: t_ft_hash.c ../nvn/nvn_ft_hash.h
	clang -O1 -Wall -Wextra -Werror -o $@ t_ft_hash.c
t_aniso: t_aniso.c ../nvn/nvn_aniso.h
	clang -O1 -Wall -Wextra -Werror -o $@ t_aniso.c
t_aniso_replay: $(OBJ_DIR)/t/t_aniso_replay.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_aniso_replay
check_t_aniso_replay: t_aniso_replay
	MTL_DEBUG_LAYER=1 DM_NVN_ANISO=16 ./t_aniso_replay
	MTL_DEBUG_LAYER=1 DM_NVN_ANISO=0 ./t_aniso_replay
t_rect_tex: $(OBJ_DIR)/t/t_rect_tex.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_rect_tex
check_t_rect_tex: t_rect_tex
	MTL_DEBUG_LAYER=1 DM_NVN_ANISO=0 ./t_rect_tex
	MTL_DEBUG_LAYER=1 DM_NVN_ANISO=16 ./t_rect_tex
t_lod_clamp: $(OBJ_DIR)/t/t_lod_clamp.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_lod_clamp
check_t_lod_clamp: t_lod_clamp
	MTL_DEBUG_LAYER=1 DM_NVN_ANISO=0 ./t_lod_clamp
	MTL_DEBUG_LAYER=1 DM_NVN_ANISO=16 ./t_lod_clamp
t_pace: t_pace.c ../nvn/nvn_pace.h
	clang -O1 -Wall -o $@ t_pace.c
t_timestamp: t_timestamp.c ../nvn/nvn_timestamp.h
	$(CC) -std=c11 -O2 -g -Wall -Wextra -Werror -o $@ $<
$(OBJ_DIR)/t/t_counter_clock.m.o: ../../host/dm.h
t_counter_clock: $(OBJ_DIR)/t/t_counter_clock.m.o $(OBJ_DIR)/up2/host/hle_os.c.o $(MTL_T_NOHLE_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
t_fstep: t_fstep.c ../nvn/nvn_fstep.h
	clang -O1 -Wall -o $@ t_fstep.c
t_thread_rt: t_thread_rt.c ../nvn/nvn_rt.h
	clang -O1 -Wall -o $@ t_thread_rt.c
t_link_drain: t_link_drain.c ../nvn/nvn_link_drain.h ../nvn/nvn_link_latch.h
	clang -O1 -Wall -o $@ t_link_drain.c
t_link_latch_cb: $(OBJ_DIR)/t/t_link_latch_cb.m.o $(OBJ_DIR)/t/t_link_ticks_screen.c.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
t_link_latch: t_link_latch.c ../nvn/nvn_link_latch.h
	clang -O1 -Wall -o $@ t_link_latch.c
t_gpu_keep: t_gpu_keep.c ../nvn/nvn_gpu_keep.h
	clang -O1 -Wall -o $@ t_gpu_keep.c
t_present_history: t_present_history.c ../nvn/nvn_present_history.h
	clang -O2 -Wall -Wextra -Werror -o $@ t_present_history.c
t_present_history_tsan: t_present_history.c ../nvn/nvn_present_history.h
	clang -O1 -g -fsanitize=thread -Wall -Wextra -Werror -o $@ t_present_history.c
.PHONY: present-history-tsan
present-history-tsan: t_present_history_tsan
	./t_present_history_tsan
t_thermal: $(OBJ_DIR)/t/t_thermal.c.o $(MTL_T_OBJ) $(NVN_MTL_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
t_thermal_tsan: $(OBJ_DIR)/tsan/t/t_thermal.c.o $(MTL_T_TSAN_OBJ) $(NVN_MTL_TSAN_OBJ)
	clang $(TSAN_OBJ_FLAGS) -o $@ $^ $(FW)
.PHONY: check_t_thermal thermal-tsan
check_t_thermal: t_thermal
	./t_thermal
	DM_THERMAL_CAP=0 ./t_thermal
thermal-tsan: t_thermal_tsan
	./t_thermal_tsan
	DM_THERMAL_CAP=0 ./t_thermal_tsan
t_cb_unbound: $(OBJ_DIR)/t/t_cb_unbound.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
check_t_cb_unbound: RUN_ENV = MTL_DEBUG_LAYER=1
t_perf_order: $(OBJ_DIR)/t/t_perf_order.m.o $(MTL_T_NOHLE_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
t_perf_order_tsan: $(OBJ_DIR)/tsan/t/t_perf_order.m.o $(MTL_T_TSAN_NOHLE_OBJ)
	clang $(TSAN_OBJ_FLAGS) -o $@ $^ $(FW)
.PHONY: perf-order-cpu
perf-order-cpu: t_perf_order
	@for fast in 0 1; do for waits in 0 1; do \
		DM_NVN_FAST_WAKE=$$fast DM_NVN_WAITS=$$waits ./t_perf_order --cpu || exit $$?; \
	done; done
.PHONY: perf-order-tsan
perf-order-tsan: t_perf_order_tsan
	./t_perf_order_tsan --cpu
.PHONY: check_t_perf_order
check_t_perf_order: t_perf_order
	MTL_DEBUG_LAYER=1 ./t_perf_order
	DM_NVN_ENC_THREAD=1 MTL_DEBUG_LAYER=1 ./t_perf_order
	DM_NVN_BARRIER=full MTL_DEBUG_LAYER=1 ./t_perf_order
	DM_NVN_BARRIER_PRIM=0 MTL_DEBUG_LAYER=1 ./t_perf_order
	DM_NVN_FAST_WAKE=0 DM_NVN_SLICE_MERGE=0 DM_NVN_CS_HOIST=0 MTL_DEBUG_LAYER=1 ./t_perf_order
	DM_NVN_SLICE_MRT=0 DM_NVN_LEVEL_GROUP=0 MTL_DEBUG_LAYER=1 ./t_perf_order
	DM_NVN_FACE_MERGE=0 MTL_DEBUG_LAYER=1 ./t_perf_order
t_link_ticks: $(OBJ_DIR)/t/t_link_ticks.m.o $(OBJ_DIR)/t/t_link_ticks_screen.c.o $(MTL_T_NOHLE_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
t_cpu_tex: $(OBJ_DIR)/t/t_cpu_tex.m.o $(MTL_T_NOHLE_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_cpu_tex
check_t_cpu_tex: t_cpu_tex
	MTL_DEBUG_LAYER=1 ./t_cpu_tex --metal
t_vc_lifetime: $(OBJ_DIR)/t/t_vc_lifetime.m.o $(MTL_T_NOHLE_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
check_t_vc_lifetime: RUN_ENV = MTL_DEBUG_LAYER=1
t_read_owner: $(OBJ_DIR)/t/t_read_owner.m.o $(MTL_T_NOHLE_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_read_owner
check_t_read_owner: t_read_owner
	MTL_DEBUG_LAYER=1 DM_NVN_WAITS=1 ./t_read_owner
t_tess_hoist: $(OBJ_DIR)/t/t_tess_hoist.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_tess_hoist
check_t_tess_hoist: t_tess_hoist
	MTL_DEBUG_LAYER=1 DM_NVN_TESS_HOIST=1 ./t_tess_hoist
	MTL_DEBUG_LAYER=1 DM_NVN_TESS_HOIST=0 ./t_tess_hoist
# DM_NVN_CAPTURE: the replayer (a tool, not a test: it needs a capture, docs/agents/05-debugging.md) and the CPU-only test of the capture format and record relocation
nvn_replay: $(OBJ_DIR)/t/nvn_replay.m.o $(MTL_T_NOHLE_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
t_capture: t_capture.c ../nvn/nvn_capture.c ../nvn/nvn_capture.h ../nvn/nvn_obj.h
	clang $(CFLAGS) -o $@ t_capture.c ../nvn/nvn_capture.c
.PHONY: check_t_capture
check_t_capture: t_capture
	./t_capture
# On the GPU: two synthetic frames through the capture hooks, the second one captured, then replayed by nvn_replay (same digest, twice)
t_large_mdi: $(OBJ_DIR)/t/t_large_mdi.m.o $(MTL_T_NOHLE_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
t_mdx_prescan: $(OBJ_DIR)/t/t_mdx_prescan.m.o $(MTL_T_NOHLE_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
t_capture_live: $(OBJ_DIR)/t/t_capture_live.m.o $(MTL_T_NOHLE_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_capture_live
check_t_capture_live: t_capture_live nvn_replay
	@d=$$(mktemp -d); ./t_capture_live $$d/live.nvncap && { ./nvn_replay $$d/live.nvncap --repeat 2 > $$d/out.txt; rc=$$?; cat $$d/out.txt; \
	  if [ $$rc -eq 0 ]; then ./nvn_replay $$d/live.nvncap --warm 2 >> $$d/out.txt; rc=$$?; fi; \
	  if [ $$rc -eq 0 ] && ! grep -q "built for the Switch 2 (NVN2, timestamp_ns=1)" $$d/out.txt; then echo "FAIL: the replay did not apply the capture's Switch 2 state (sdk_ounce / timestamp_ns)"; rc=1; fi; }; rc=$${rc:-1}; rm -rf $$d; exit $$rc
t_cube_placeholder: $(OBJ_DIR)/t/t_cube_placeholder.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_cube_placeholder
check_t_cube_placeholder: t_cube_placeholder
	MTL_DEBUG_LAYER=1 ./t_cube_placeholder
t_ms_slot: $(OBJ_DIR)/t/t_ms_slot.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_ms_slot
check_t_ms_slot: t_ms_slot
	MTL_DEBUG_LAYER=1 ./t_ms_slot
t_cbs_fault: $(OBJ_DIR)/t/t_cbs_fault.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_cbs_fault
check_t_cbs_fault: t_cbs_fault
	./t_cbs_fault
# What macOS records for each kind of bad GPU read (issue #1289); faults the GPU on purpose, so it is run by hand, not in the run list
t_gpu_fault_kinds: t_gpu_fault_kinds.m
	clang -O1 -g -Wall -fobjc-arc -o $@ t_gpu_fault_kinds.m -framework Metal -framework Foundation
t_bc_alias: $(OBJ_DIR)/t/t_bc_alias.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
check_t_bc_alias: RUN_ENV = MTL_DEBUG_LAYER=1
t_texel_alias: $(OBJ_DIR)/t/t_texel_alias.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
check_t_texel_alias: RUN_ENV = MTL_DEBUG_LAYER=1
t_tex_fit_root: $(OBJ_DIR)/t/t_tex_fit_root.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_tex_fit_root
check_t_tex_fit_root: t_tex_fit_root
	MTL_DEBUG_LAYER=1 ./t_tex_fit_root
t_addr_known: $(OBJ_DIR)/t/t_addr_known.m.o $(MTL_T_NOHLE_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
# The address → pool cache's region table (pc_get / pc_put): another page of a region already seen, a pool's bounds, and no entry kept across a change of the pools
t_pool_region: $(OBJ_DIR)/t/t_pool_region.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
# The per-draw walks' binding lists (sh_lists_make): every kind the walks act on, in rf.b's order
t_binding_lists: $(OBJ_DIR)/t/t_binding_lists.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
t_file_wire: $(OBJ_DIR)/t/t_file_wire.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
t_gpu_only_addr: $(OBJ_DIR)/t/t_gpu_only_addr.m.o $(MTL_T_NOHLE_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
t_sparse_seg: $(OBJ_DIR)/t/t_sparse_seg.m.o $(MTL_T_NOHLE_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
check_t_sparse_seg: RUN_ENV = MTL_DEBUG_LAYER=1
t_pool_chunks: $(OBJ_DIR)/t/t_pool_chunks.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
t_pool_retire: $(OBJ_DIR)/t/t_pool_retire.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
check_t_pool_retire: RUN_ENV = MTL_DEBUG_LAYER=1
t_gmem_words: $(OBJ_DIR)/t/t_gmem_words.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_gmem_words
check_t_gmem_words: t_gmem_words
	MTL_DEBUG_LAYER=1 ./t_gmem_words
t_pool_notes: $(OBJ_DIR)/t/t_pool_notes.m.o $(MTL_T_NOHLE_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
check_t_pool_notes: RUN_ENV = MTL_DEBUG_LAYER=1
t_pool_replay: $(OBJ_DIR)/t/t_pool_replay.m.o $(MTL_T_NOHLE_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
check_t_pool_replay: RUN_ENV = MTL_DEBUG_LAYER=1
t_pool_stats: $(OBJ_DIR)/t/t_pool_stats.m.o $(MTL_T_NOHLE_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
# The power line's read of the pool tables against their rebuilds on another thread (issue #3300): an unlocked read is a data race report of the ThreadSanitizer build,
# which the run list's check runs too (the plain build alone cannot see the race)
t_pool_stats_tsan: $(OBJ_DIR)/tsan/t/t_pool_stats.m.o $(MTL_T_TSAN_NOHLE_OBJ)
	clang $(TSAN_OBJ_FLAGS) -o $@ $^ $(FW)
.PHONY: check_t_pool_stats pool-stats-tsan
check_t_pool_stats: t_pool_stats pool-stats-tsan
	MTL_DEBUG_LAYER=1 ./t_pool_stats
pool-stats-tsan: t_pool_stats_tsan
	TSAN_OPTIONS=halt_on_error=1:abort_on_error=0 ./t_pool_stats_tsan   # exit, not abort: the crash handler would report the abort
t_htab_update: $(OBJ_DIR)/t/t_htab_update.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_htab_update
check_t_htab_update: t_htab_update
	MTL_DEBUG_LAYER=1 ./t_htab_update
	MTL_DEBUG_LAYER=1 DM_NVN_UB_PARTIAL=0 ./t_htab_update
t_pool_standin_sparse: $(OBJ_DIR)/t/t_pool_standin_sparse.m.o $(MTL_T_NOHLE_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
check_t_pool_standin_sparse: RUN_ENV = MTL_DEBUG_LAYER=1
t_sparse_tiles: $(OBJ_DIR)/t/t_sparse_tiles.m.o $(MTL_T_NOHLE_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
t_readback: $(OBJ_DIR)/t/t_readback.m.o $(MTL_T_NOHLE_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_readback
check_t_readback: t_readback
	DM_NVN_FAST_WAKE=1 MTL_DEBUG_LAYER=1 ./t_readback
	DM_NVN_FAST_WAKE=0 MTL_DEBUG_LAYER=1 ./t_readback
t_present_crop: $(OBJ_DIR)/t/t_present_crop.m.o $(MTL_T_NOHLE_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_present_crop
check_t_present_crop: t_present_crop
	DM_PRESENT_LINK=0 MTL_DEBUG_LAYER=1 ./t_present_crop --external-screenshots
	DM_PRESENT_SNAP=0 DM_NVN_ENC_THREAD=0 ./t_present_crop
	DM_PRESENT_SNAP=0 DM_NVN_ENC_THREAD=1 ./t_present_crop
	DM_PRESENT_SNAP=1 DM_NVN_ENC_THREAD=0 ./t_present_crop
	DM_PRESENT_SNAP=1 DM_NVN_ENC_THREAD=1 ./t_present_crop
$(OBJ_DIR)/t/t_present_rescue.m.o: ../../host/front_mac_present.h
t_present_rescue: $(OBJ_DIR)/t/t_present_rescue.m.o $(OBJ_DIR)/t/t_present_rescue_focus.c.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_present_rescue
check_t_present_rescue: t_present_rescue
	MTL_DEBUG_LAYER=1 ./t_present_rescue --metal
t_present_alloc: $(OBJ_DIR)/t/t_present_alloc.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_present_alloc
check_t_present_alloc: t_present_alloc
	DM_STEAM_OVERLAY_PRESENT=0 MTL_DEBUG_LAYER=1 ./t_present_alloc
	DM_STEAM_OVERLAY_PRESENT=1 MTL_DEBUG_LAYER=1 ./t_present_alloc
t_present_probes: $(OBJ_DIR)/t/t_present_probes.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_present_probes
check_t_present_probes: t_present_probes
	MTL_DEBUG_LAYER=1 DM_NVN_ENC_THREAD=0 DM_PRESENT_QUEUE=0 ./t_present_probes
	MTL_DEBUG_LAYER=1 DM_NVN_ENC_THREAD=1 DM_PRESENT_QUEUE=0 ./t_present_probes
	MTL_DEBUG_LAYER=1 DM_NVN_ENC_THREAD=0 DM_PRESENT_QUEUE=1 ./t_present_probes
	MTL_DEBUG_LAYER=1 DM_NVN_ENC_THREAD=1 DM_PRESENT_QUEUE=1 ./t_present_probes
$(OBJ_DIR)/t/t_present_queue.m.o: ../../host/front_mac_present.h
t_present_queue: $(OBJ_DIR)/t/t_present_queue.m.o $(OBJ_DIR)/t/t_present_queue_front.c.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_present_queue
check_t_present_queue: t_present_queue
	MTL_DEBUG_LAYER=1 DM_NVN_ENC_THREAD=0 DM_PRESENT_QUEUE=1 ./t_present_queue
	MTL_DEBUG_LAYER=1 DM_NVN_ENC_THREAD=1 DM_PRESENT_QUEUE=1 ./t_present_queue
	MTL_DEBUG_LAYER=1 DM_NVN_ENC_THREAD=0 DM_PRESENT_QUEUE=1 ./t_present_queue snap
	MTL_DEBUG_LAYER=1 DM_NVN_ENC_THREAD=1 DM_PRESENT_QUEUE=1 ./t_present_queue snap
	MTL_DEBUG_LAYER=1 DM_NVN_ENC_THREAD=0 ./t_present_queue auto
	MTL_DEBUG_LAYER=1 DM_NVN_ENC_THREAD=1 ./t_present_queue auto
# Presents through MetalFX's Metal 4 spatial scaler, which macOS 26's Metal validation stops on a setting with no public API ("_outputTextureBarrierStages not set"): validated from macOS 27
MFX_PRESENT_DEBUG = $(if $(filter 26.%,$(shell sw_vers -productVersion)),,MTL_DEBUG_LAYER=1)
t_present_copy: $(OBJ_DIR)/t/t_present_copy.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_present_copy
check_t_present_copy: t_present_copy
	$(MFX_PRESENT_DEBUG) DM_NVN_ENC_THREAD=0 DM_PRESENT_QUEUE=1 ./t_present_copy
	$(MFX_PRESENT_DEBUG) DM_NVN_ENC_THREAD=1 DM_PRESENT_QUEUE=1 ./t_present_copy
	MTL_DEBUG_LAYER=1 DM_NVN_ENC_THREAD=0 DM_PRESENT_QUEUE=0 ./t_present_copy
t_present_hdr_copy: $(OBJ_DIR)/t/t_present_hdr_copy.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_present_hdr_copy
check_t_present_hdr_copy: t_present_hdr_copy
	MTL_DEBUG_LAYER=1 DM_NVN_ENC_THREAD=0 DM_PRESENT_QUEUE=1 ./t_present_hdr_copy
	MTL_DEBUG_LAYER=1 DM_NVN_ENC_THREAD=1 DM_PRESENT_QUEUE=1 ./t_present_hdr_copy
	MTL_DEBUG_LAYER=1 DM_NVN_ENC_THREAD=0 DM_PRESENT_QUEUE=0 ./t_present_hdr_copy
t_present_lifetime: $(OBJ_DIR)/t/t_present_lifetime.m.o $(MTL_T_NOHLE_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_present_lifetime
check_t_present_lifetime: t_present_lifetime
	MTL_DEBUG_LAYER=1 DM_PRESENT_SNAP=0 DM_PRESENT_QUEUE=0 DM_NVN_ENC_THREAD=0 ./t_present_lifetime
	MTL_DEBUG_LAYER=1 DM_PRESENT_SNAP=0 DM_PRESENT_QUEUE=0 DM_NVN_ENC_THREAD=1 ./t_present_lifetime
	MTL_DEBUG_LAYER=1 DM_PRESENT_SNAP=0 DM_PRESENT_QUEUE=1 DM_NVN_ENC_THREAD=0 ./t_present_lifetime
	MTL_DEBUG_LAYER=1 DM_PRESENT_SNAP=1 DM_PRESENT_QUEUE=0 DM_NVN_ENC_THREAD=0 ./t_present_lifetime
	MTL_DEBUG_LAYER=1 DM_PRESENT_SNAP=1 DM_PRESENT_QUEUE=1 DM_NVN_ENC_THREAD=1 ./t_present_lifetime
# A GPU whose access macOS revoked (DM_TEST_GPU_LOST, set by the test): the front end told once, the game's waits released, presents stopped
t_gpu_lost: $(OBJ_DIR)/t/t_gpu_lost.m.o $(OBJ_DIR)/t/t_gpu_lost_front.c.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
check_t_gpu_lost: RUN_ENV = MTL_DEBUG_LAYER=1
t_present_snap: $(OBJ_DIR)/t/t_present_snap.m.o $(MTL_T_NOHLE_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
t_framegen: $(OBJ_DIR)/t/t_framegen.m.o $(MTL_T_NOHLE_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_framegen
check_t_framegen: t_framegen
	$(MFX_PRESENT_DEBUG) ./t_framegen
	$(MFX_PRESENT_DEBUG) ./t_framegen size
.PHONY: check_t_present_snap
check_t_present_snap: t_present_snap
	DM_NVN_ENC_THREAD=1 MTL_DEBUG_LAYER=1 ./t_present_snap suspend
	DM_NVN_ENC_THREAD=1 MTL_DEBUG_LAYER=1 ./t_present_snap pacing
	DM_NVN_ENC_THREAD=1 MTL_DEBUG_LAYER=1 ./t_present_snap copy
	DM_NVN_ENC_THREAD=0 MTL_DEBUG_LAYER=1 ./t_present_snap pacing
	DM_NVN_ENC_THREAD=1 MTL_DEBUG_LAYER=1 ./t_present_snap resize
	DM_NVN_ENC_THREAD=0 MTL_DEBUG_LAYER=1 ./t_present_snap resize
	DM_NVN_ENC_THREAD=0 MTL_DEBUG_LAYER=1 ./t_present_snap queued
	DM_PRESENT_LINK=0 MTL_DEBUG_LAYER=1 ./t_present_snap screen
	DM_PRESENT_LINK=0 MTL_DEBUG_LAYER=1 ./t_present_snap screen_snap
	DM_NVN_ENC_THREAD=1 MTL_DEBUG_LAYER=1 ./t_present_snap queued
	DM_NVN_ENC_THREAD=0 MTL_DEBUG_LAYER=1 ./t_present_snap ticket
	DM_NVN_ENC_THREAD=1 MTL_DEBUG_LAYER=1 ./t_present_snap ticket
t_reorder_chain: $(OBJ_DIR)/t/t_reorder_chain.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
check_t_reorder_chain: RUN_ENV = MTL_DEBUG_LAYER=1
t_ub: $(OBJ_DIR)/t/t_ub.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
t_gpuprof: $(OBJ_DIR)/t/t_gpuprof.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
t_sub_overlap: $(OBJ_DIR)/t/t_sub_overlap.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
t_dispatch_own: $(OBJ_DIR)/t/t_dispatch_own.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
t_dispatch_pipeline: $(OBJ_DIR)/t/t_dispatch_pipeline.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
check_t_dispatch_pipeline: RUN_ENV = MTL_DEBUG_LAYER=1 DM_NDVE_ENGINE=1
.PHONY: check_t_dispatch_own
check_t_dispatch_own: t_dispatch_own
	@set -e; for enc in 0 1; do \
	    DM_NVN_ENC_THREAD=$$enc MTL_DEBUG_LAYER=1 ./t_dispatch_own; \
	done
t_dispatch_barrier: $(OBJ_DIR)/t/t_dispatch_barrier.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
t_compute_loops: $(OBJ_DIR)/t/t_compute_loops.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
# Compute loop hit readback under DM_NVN_FAST_WAKE arena reuse, and deferred OP_UPDATE_UB ordering before NVN_RB_SBUFQ / NVN_RB_SBUFU dispatches
t_loop_state: $(OBJ_DIR)/t/t_loop_state.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_loop_state
check_t_loop_state: t_loop_state
	MTL_DEBUG_LAYER=1 DM_NVN_ENC_THREAD=0 DM_NVN_ARENA_SHARE=0 ./t_loop_state
	MTL_DEBUG_LAYER=1 DM_NVN_ENC_THREAD=1 DM_NVN_ARENA_SHARE=0 ./t_loop_state
	MTL_DEBUG_LAYER=1 DM_NVN_ENC_THREAD=1 ./t_loop_state
.PHONY: check_t_dispatch_barrier
check_t_dispatch_barrier: t_dispatch_barrier
	@set -e; for mode in full game; do for enc in 0 1; do \
	    DM_NVN_DISPATCH_BARRIER=$$mode DM_NVN_ENC_THREAD=$$enc MTL_DEBUG_LAYER=1 ./t_dispatch_barrier; \
	done; done; for r in 0 1; do DM_NVN_DISPATCH_RANGELESS=$$r MTL_DEBUG_LAYER=1 ./t_dispatch_barrier; done
t_args_gen: $(OBJ_DIR)/t/t_args_gen.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
check_t_args_gen: RUN_ENV = MTL_DEBUG_LAYER=1
t_vbuf: $(OBJ_DIR)/t/t_vbuf.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_vbuf
check_t_vbuf: t_vbuf
	MTL_DEBUG_LAYER=1 ./t_vbuf
t_geometry: $(OBJ_DIR)/t/t_geometry.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
check_t_geometry: RUN_ENV = MTL_DEBUG_LAYER=1
t_feedback: $(OBJ_DIR)/t/t_feedback.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
t_gpu_timing: $(OBJ_DIR)/t/t_gpu_timing.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
t_rast_discard: $(OBJ_DIR)/t/t_rast_discard.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
t_queue_origin: $(OBJ_DIR)/t/t_queue_origin.m.o $(MTL_T_NOHLE_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_queue_origin
check_t_queue_origin: t_queue_origin
	MTL_DEBUG_LAYER=1 ./t_queue_origin
	DM_NVN_ENC_THREAD=1 MTL_DEBUG_LAYER=1 ./t_queue_origin
	DM_NVN_BARRIER=game MTL_DEBUG_LAYER=1 ./t_queue_origin
t_rt_lifetime: $(OBJ_DIR)/t/t_rt_lifetime.m.o $(MTL_T_NOHLE_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_rt_lifetime
check_t_rt_lifetime: t_rt_lifetime
	DM_NVN_ENC_THREAD=0 MTL_DEBUG_LAYER=1 ./t_rt_lifetime
	DM_NVN_ENC_THREAD=1 MTL_DEBUG_LAYER=1 ./t_rt_lifetime
.PHONY: check_t_rast_discard
check_t_rast_discard: t_rast_discard
	MTL_DEBUG_LAYER=1 ./t_rast_discard
	MTL_DEBUG_LAYER=1 DM_NVN_VBAR_PASS=0 ./t_rast_discard
t_cpu_storage: $(OBJ_DIR)/t/t_cpu_storage.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
check_t_cpu_storage: RUN_ENV = MTL_DEBUG_LAYER=1
t_wt_fallback: $(OBJ_DIR)/t/t_wt_fallback.m.o $(MTL_T_NOHLE_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_wt_fallback
check_t_wt_fallback: t_wt_fallback   # the staging on; the staging off, every write the storage's
	MTL_DEBUG_LAYER=1 ./t_wt_fallback 1
	DM_NVN_WT_SUBREGION=0 MTL_DEBUG_LAYER=1 ./t_wt_fallback 0
t_copy_missing: $(OBJ_DIR)/t/t_copy_missing.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_copy_missing
check_t_copy_missing: t_copy_missing
	MTL_DEBUG_LAYER=1 ./t_copy_missing 0
	MTL_DEBUG_LAYER=1 ./t_copy_missing 1
	MTL_DEBUG_LAYER=1 ./t_copy_missing 2
	MTL_DEBUG_LAYER=1 ./t_copy_missing 3
t_copy_view_format: $(OBJ_DIR)/t/t_copy_view_format.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_copy_view_format
check_t_copy_view_format: t_copy_view_format
	MTL_DEBUG_LAYER=1 ./t_copy_view_format 0
	MTL_DEBUG_LAYER=1 ./t_copy_view_format 1
	MTL_DEBUG_LAYER=1 ./t_copy_view_format 2
t_initial_uncached: $(OBJ_DIR)/t/t_initial_uncached.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
check_t_initial_uncached: RUN_ENV = MTL_DEBUG_LAYER=1
t_stale_float: $(OBJ_DIR)/t/t_stale_float.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_stale_float
check_t_stale_float: t_stale_float
	MTL_DEBUG_LAYER=1 ./t_stale_float
	DM_NVN_STALE_FLOAT=1 MTL_DEBUG_LAYER=1 ./t_stale_float
t_upload_idle: $(OBJ_DIR)/t/t_upload_idle.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_upload_idle
check_t_upload_idle: t_upload_idle
	env -u DM_NVN_UPLOAD_IDLE_MS DM_NVN_UPLOAD_REUSE=1 MTL_DEBUG_LAYER=1 ./t_upload_idle
	DM_NVN_UPLOAD_IDLE_MS=0 DM_NVN_UPLOAD_REUSE=1 MTL_DEBUG_LAYER=1 ./t_upload_idle
	DM_NVN_UPLOAD_IDLE_MS=2000 DM_NVN_UPLOAD_REUSE=1 DM_NVN_ENC_THREAD=0 MTL_DEBUG_LAYER=1 ./t_upload_idle
	DM_NVN_UPLOAD_IDLE_MS=2000 DM_NVN_UPLOAD_REUSE=1 DM_NVN_ENC_THREAD=1 MTL_DEBUG_LAYER=1 ./t_upload_idle
t_upload_slots: $(OBJ_DIR)/t/t_upload_slots.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_upload_slots
check_t_upload_slots: t_upload_slots
	MTL_DEBUG_LAYER=1 ./t_upload_slots
	DM_NVN_UPLOAD_REUSE=0 MTL_DEBUG_LAYER=1 ./t_upload_slots
t_sbw: $(OBJ_DIR)/t/t_sbw.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_sbw
check_t_sbw: t_sbw
	./t_sbw
t_ubp_running: $(OBJ_DIR)/t/t_ubp_running.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_ubp_running
check_t_ubp_running: t_ubp_running
	./t_ubp_running
t_ubd_pf: $(OBJ_DIR)/t/t_ubd_pf.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_ubd_pf
check_t_ubd_pf: t_ubd_pf
	./t_ubd_pf
# CPU only (no Metal device), with AddressSanitizer and UBSan: lookups fill g_ubp_idx up to the bound pend_room keeps (CI runs it). Globals are not instrumented: hle_nvn.c walks its entry table across neighbouring globals
t_pend_index: $(OBJ_DIR)/asan-ng/t/t_pend_index.m.o $(MTL_T_ASAN_NG_OBJ)
	clang $(CFLAGS) -fobjc-arc -fsanitize=address,undefined -o $@ $^ $(FW)
t_bind_stages: $(OBJ_DIR)/asan-ng/t/t_bind_stages.m.o $(MTL_T_ASAN_NG_NOHLE_OBJ)
	clang $(CFLAGS) -fobjc-arc -fsanitize=address,undefined -o $@ $^ $(FW)
# Record-time program identity (unmapped guest pages, same-address reuse, >4096 programs, delayed submit after finalize): CPU only
t_prog_bind_identity: $(OBJ_DIR)/asan-ng/t/t_prog_bind_identity.m.o $(MTL_T_ASAN_NG_NOHLE_OBJ)
	clang $(CFLAGS) -fobjc-arc -fsanitize=address,undefined -o $@ $^ $(FW)
# The keys of the shaders a library lacks, kept for the next --seen-shaders build (DM_NVN_MISSING_KEYS): CPU only
t_missing_keys: $(OBJ_DIR)/asan-ng/t/t_missing_keys.m.o $(MTL_T_ASAN_NG_NOHLE_OBJ)
	clang $(CFLAGS) -fobjc-arc -fsanitize=address,undefined -o $@ $^ $(FW)
t_direct_upload: $(OBJ_DIR)/t/t_direct_upload.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_direct_upload
check_t_direct_upload: t_direct_upload
	MTL_DEBUG_LAYER=1 ./t_direct_upload
	DM_TEST_UP_LOST=13 MTL_DEBUG_LAYER=1 ./t_direct_upload
$(OBJ_DIR)/t/t_geometry_hazards.m.o: t_geometry.m
t_geometry_hazards: $(OBJ_DIR)/t/t_geometry_hazards.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_geometry_hazards
check_t_geometry_hazards: t_geometry_hazards
	DM_NVN_CUT=1 MTL_DEBUG_LAYER=1 ./t_geometry_hazards
	DM_NVN_CUT=0 MTL_DEBUG_LAYER=1 ./t_geometry_hazards
$(OBJ_DIR)/t/t_geometry_feedback.m.o: t_geometry.m
t_geometry_feedback: $(OBJ_DIR)/t/t_geometry_feedback.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
check_t_geometry_feedback: RUN_ENV = MTL_DEBUG_LAYER=1
$(OBJ_DIR)/t/t_geometry_primitive_id.m.o: t_geometry.m
t_geometry_primitive_id: $(OBJ_DIR)/t/t_geometry_primitive_id.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
# Mesh draws and their runs through mtl_exec (nvn_geometry.inc geo_mesh_take), with the shaders test_dmsh_geometry.py writes: in runs, single, and in runs on the encoding thread (iOS's default)
$(OBJ_DIR)/t/t_geometry_mesh.m.o: t_geometry.m ../tools/dmsh_mesh.py
t_geometry_mesh: $(OBJ_DIR)/t/t_geometry_mesh.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_geometry_mesh
check_t_geometry_mesh: t_geometry_mesh
	@set -e; work=$$(mktemp -d); trap 'rm -rf "$$work"' EXIT; python3 test_dmsh_geometry.py --fixture "$$work"; MTL_DEBUG_LAYER=1 ./t_geometry_mesh "$$work"; DM_NVN_GEO_MESH_RUN=0 MTL_DEBUG_LAYER=1 ./t_geometry_mesh "$$work"; DM_NVN_ENC_THREAD=1 MTL_DEBUG_LAYER=1 ./t_geometry_mesh "$$work"
.PHONY: check_t_feedback
check_t_feedback: t_feedback
	@set -e; work=$$(mktemp -d); trap 'rm -rf "$$work"' EXIT; python3 test_dmsh_fetch.py --fixture "$$work"; DM_NVN_ENC_THREAD=0 MTL_DEBUG_LAYER=1 ./t_feedback "$$work"; DM_NVN_ENC_THREAD=0 DM_NVN_CUT_BUSY=2 MTL_DEBUG_LAYER=1 ./t_feedback "$$work"; DM_NVN_ENC_THREAD=0 DM_NVN_CUT_BUSY=0 MTL_DEBUG_LAYER=1 ./t_feedback "$$work"; DM_NVN_ENC_THREAD=1 MTL_DEBUG_LAYER=1 ./t_feedback "$$work"; DM_NVN_ENC_THREAD=1 DM_NVN_CUT_BUSY=2 MTL_DEBUG_LAYER=1 ./t_feedback "$$work"
t_mip_extent: $(OBJ_DIR)/t/t_mip_extent.m.o $(MTL_T_NOHLE_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_mip_extent
check_t_mip_extent: t_mip_extent
	MTL_DEBUG_LAYER=1 ./t_mip_extent
t_rec_draws: $(OBJ_DIR)/t/t_rec_draws.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
t_ubc_wait: $(OBJ_DIR)/t/t_ubc_wait.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
t_pso_pending: $(OBJ_DIR)/t/t_pso_pending.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
t_pso_look_wait: $(OBJ_DIR)/t/t_pso_look_wait.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
check_t_pso_look_wait: RUN_ENV = MTL_DEBUG_LAYER=1
t_pso_demand_record: $(OBJ_DIR)/t/t_pso_demand_record.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_pso_demand_record
check_t_pso_demand_record: t_pso_demand_record
	MTL_DEBUG_LAYER=1 ./t_pso_demand_record
	MTL_DEBUG_LAYER=1 ./t_pso_demand_record --off
	MTL_DEBUG_LAYER=1 ./t_pso_demand_record --cap
t_shmap_warm: $(OBJ_DIR)/t/t_shmap_warm.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
t_pso_bg_look: $(OBJ_DIR)/t/t_pso_bg_look.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_pso_bg_look
check_t_pso_bg_look: t_pso_bg_look
	MTL_DEBUG_LAYER=1 ./t_pso_bg_look
t_pso_depth_stencil: $(OBJ_DIR)/t/t_pso_depth_stencil.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_pso_depth_stencil
check_t_pso_depth_stencil: t_pso_depth_stencil
	DM_PSO_MTL4=0 MTL_DEBUG_LAYER=1 ./t_pso_depth_stencil
	DM_PSO_MTL4=1 MTL_DEBUG_LAYER=1 ./t_pso_depth_stencil
	DM_NVN_ENC_THREAD=1 DM_PSO_MTL4=0 MTL_DEBUG_LAYER=1 ./t_pso_depth_stencil
	DM_NVN_ENC_THREAD=1 DM_PSO_MTL4=1 MTL_DEBUG_LAYER=1 ./t_pso_depth_stencil
$(OBJ_DIR)/t/t_pull.m.o: ../tools/dmsh_pull.metal
t_pull: $(OBJ_DIR)/t/t_pull.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
check_t_pull: RUN_ENV = MTL_DEBUG_LAYER=1
t_pull_inv: t_pull_inv.m ../tools/dmsh_pull.py ../tools/dmsh_pull.metal
	clang -O1 -g -Wall -fobjc-arc -o $@ t_pull_inv.m -framework Metal -framework Foundation
check_t_pull_inv: RUN_ENV = MTL_DEBUG_LAYER=1
t_wline: t_wline.m ../tools/dmsh_pull.py ../tools/dmsh_pull.metal
	clang -O1 -g -Wall -fobjc-arc -o $@ t_wline.m -framework Metal -framework Foundation
check_t_wline: RUN_ENV = MTL_DEBUG_LAYER=1
t_vs_unit: t_vs_unit.m ../tools/dmsh_side.py ../tools/dmsh_pull.py ../tools/dmsh_pull.metal ../tools/dmsh_vin.py ../tools/dmsh_entry.py ../tools/dmsh_geometry.py
	clang -O1 -g -Wall -fobjc-arc -o $@ t_vs_unit.m -framework Metal -framework Foundation
check_t_vs_unit: RUN_ENV = MTL_DEBUG_LAYER=1
t_gpuarchiver: t_gpuarchiver.m ../nvn/nvn_gpuarchiver.h ../nvn/nvn_gpuarchiver.m
	clang -O1 -g -Wall -fobjc-arc -o $@ t_gpuarchiver.m ../nvn/nvn_gpuarchiver.m -framework Foundation
t_arch_file: t_arch_file.m ../nvn/nvn_arch_file.h ../nvn/nvn_arch_file.m
	clang -O1 -g -Wall -fobjc-arc -o $@ t_arch_file.m ../nvn/nvn_arch_file.m -framework Foundation
t_device: t_device.m ../nvn/nvn_device.h ../nvn/nvn_device.m
	clang -O1 -g -Wall -fobjc-arc -I../../host -o $@ t_device.m ../nvn/nvn_device.m -framework Metal -framework Foundation
t_mem: t_mem.m ../nvn/nvn_mem.h ../nvn/nvn_mem.m ../nvn/nvn_owner.h ../nvn/nvn_owner.m ../nvn/nvn_device.h ../nvn/nvn_device.m ../nvn/nvn_tex.c ../nvn/nvn_tex.h ../nvn/nvn_hmap.h ../nvn/nvn_obj.h $(GAME_H)
	clang $(CFLAGS) -fobjc-arc -o $@ t_mem.m ../nvn/nvn_mem.m ../nvn/nvn_owner.m ../nvn/nvn_device.m ../nvn/nvn_tex.c -framework Metal -framework Foundation
t_shader: t_shader.m ../nvn/nvn_shader.h ../nvn/nvn_shader.m ../nvn/nvn_live.inc ../nvn/nvn_refl.h ../nvn/nvn_refl.m ../nvn/dmsh_chain.c ../nvn/nvn_mem.h ../nvn/nvn_mem.m ../nvn/nvn_owner.h ../nvn/nvn_owner.m ../nvn/nvn_device.h ../nvn/nvn_device.m ../nvn/nvn_tex.c ../nvn/nvn_tex.h ../nvn/nvn_hmap.h ../nvn/nvn_obj.h ../../host/game_profile.c $(GAME_H)
	clang $(CFLAGS) -fobjc-arc -o $@ t_shader.m ../nvn/nvn_shader.m ../nvn/nvn_refl.m ../nvn/dmsh_chain.c ../nvn/nvn_mem.m ../nvn/nvn_owner.m ../nvn/nvn_device.m ../nvn/nvn_tex.c ../../host/game_profile.c -framework Metal -framework Foundation
t_tex_mtl: t_tex_mtl.m ../nvn/nvn_tex_mtl.h ../nvn/nvn_tex_mtl.m ../nvn/nvn_mem.h ../nvn/nvn_mem.m ../nvn/nvn_owner.h ../nvn/nvn_owner.m ../nvn/nvn_device.h ../nvn/nvn_device.m ../nvn/nvn_dirty.c ../nvn/nvn_dirty.h ../nvn/nvn_tex.c ../nvn/nvn_tex.h ../tex/nvn_fmt_mtl.c ../tex/nvn_deswizzle.c ../nvn/nvn_hmap.h ../nvn/nvn_obj.h ../../host/crash.c $(GAME_H)
	clang $(CFLAGS) -fobjc-arc -o $@ t_tex_mtl.m ../nvn/nvn_tex_mtl.m ../nvn/nvn_mem.m ../nvn/nvn_owner.m ../nvn/nvn_device.m ../nvn/nvn_dirty.c ../nvn/nvn_tex.c ../tex/nvn_fmt_mtl.c ../tex/nvn_deswizzle.c ../../host/crash.c -framework Metal -framework Foundation
t_pso: t_pso.m ../nvn/nvn_pso.h ../nvn/nvn_pso.m ../nvn/nvn_pso_skey.h ../nvn/nvn_shader.h ../nvn/nvn_shader.m ../nvn/nvn_live.inc ../nvn/nvn_tex_mtl.h ../nvn/nvn_tex_mtl.m ../nvn/nvn_mem.h ../nvn/nvn_mem.m ../nvn/nvn_owner.h ../nvn/nvn_owner.m ../nvn/nvn_device.h ../nvn/nvn_device.m ../nvn/nvn_arch_file.h ../nvn/nvn_arch_file.m ../nvn/nvn_arch_trim.h ../nvn/nvn_arch_trim.c ../nvn/nvn_gpuarchiver.h ../nvn/nvn_gpuarchiver.m ../nvn/nvn_refl.h ../nvn/nvn_refl.m ../nvn/dmsh_chain.c ../nvn/nvn_dirty.c ../nvn/nvn_dirty.h ../nvn/nvn_tex.c ../nvn/nvn_tex.h ../tex/nvn_fmt_mtl.c ../tex/nvn_deswizzle.c ../nvn/nvn_hmap.h ../nvn/nvn_obj.h ../../host/game_profile.c ../../host/crash.c $(GAME_H)
	clang $(CFLAGS) -fobjc-arc -o $@ t_pso.m ../nvn/nvn_pso.m ../nvn/nvn_shader.m ../nvn/nvn_tex_mtl.m ../nvn/nvn_mem.m ../nvn/nvn_owner.m ../nvn/nvn_device.m ../nvn/nvn_arch_file.m ../nvn/nvn_arch_trim.c ../nvn/nvn_gpuarchiver.m ../nvn/nvn_refl.m ../nvn/dmsh_chain.c ../nvn/nvn_dirty.c ../nvn/nvn_tex.c ../tex/nvn_fmt_mtl.c ../tex/nvn_deswizzle.c ../../host/game_profile.c ../../host/crash.c -framework Metal -framework Foundation -lz
t_present: t_present.m ../nvn/nvn_present.h ../nvn/nvn_present.m ../nvn/nvn_fg.inc ../nvn/nvn_pso.h ../nvn/nvn_pso.m ../nvn/nvn_pso_skey.h ../nvn/nvn_shader.h ../nvn/nvn_shader.m ../nvn/nvn_live.inc ../nvn/nvn_tex_mtl.h ../nvn/nvn_tex_mtl.m ../nvn/nvn_mem.h ../nvn/nvn_mem.m ../nvn/nvn_owner.h ../nvn/nvn_owner.m ../nvn/nvn_device.h ../nvn/nvn_device.m ../nvn/nvn_arch_file.h ../nvn/nvn_arch_file.m ../nvn/nvn_arch_trim.h ../nvn/nvn_arch_trim.c ../nvn/nvn_gpuarchiver.h ../nvn/nvn_gpuarchiver.m ../nvn/nvn_refl.h ../nvn/nvn_refl.m ../nvn/dmsh_chain.c ../nvn/nvn_dirty.c ../nvn/nvn_dirty.h ../nvn/nvn_tex.c ../nvn/nvn_tex.h ../tex/nvn_fmt_mtl.c ../tex/nvn_deswizzle.c ../nvn/nvn_hmap.h ../nvn/nvn_obj.h ../nvn/nvn_link_drain.h ../nvn/nvn_link_latch.h ../nvn/nvn_gpu_keep.h ../nvn/nvn_present_history.h ../../host/front.h ../../host/front_mac_present.h ../../host/game_profile.c ../../host/crash.c $(GAME_H)
	clang $(CFLAGS) -fobjc-arc -o $@ t_present.m ../nvn/nvn_present.m ../nvn/nvn_pso.m ../nvn/nvn_shader.m ../nvn/nvn_tex_mtl.m ../nvn/nvn_mem.m ../nvn/nvn_owner.m ../nvn/nvn_device.m ../nvn/nvn_arch_file.m ../nvn/nvn_arch_trim.c ../nvn/nvn_gpuarchiver.m ../nvn/nvn_refl.m ../nvn/dmsh_chain.c ../nvn/nvn_dirty.c ../nvn/nvn_tex.c ../tex/nvn_fmt_mtl.c ../tex/nvn_deswizzle.c ../../host/game_profile.c ../../host/crash.c -framework Metal -framework MetalFX -framework Foundation -framework QuartzCore -framework ImageIO -framework CoreGraphics -framework UniformTypeIdentifiers -lz
t_pso_archive: $(OBJ_DIR)/t/t_pso_archive.m.o $(OBJ_DIR)/up2/host/hle_lifecycle.c.o $(MTL_T_OBJ) | t_gpuarchiver
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_pso_archive
check_t_pso_archive: t_pso_archive
	MTL_DEBUG_LAYER=1 ./t_pso_archive
	MTL_DEBUG_LAYER=1 ./t_pso_archive --active-flush
	MTL_DEBUG_LAYER=1 ./t_pso_archive --adopt-prebuilt
	MTL_DEBUG_LAYER=1 ./t_pso_archive --bundle-recovery
	MTL_DEBUG_LAYER=1 python3 test_pso_archive.py "$(CURDIR)/t_pso_archive"
$(OBJ_DIR)/t/t_pso_bundle.m.o: ../tools/pso_offline.py
t_pso_bundle: $(OBJ_DIR)/t/t_pso_bundle.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
t_pso_admission: $(OBJ_DIR)/t/t_pso_admission.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
t_library_data: $(OBJ_DIR)/t/t_library_data.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
t_pkg_edges_oom: $(OBJ_DIR)/t/t_pkg_edges_oom.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_pso_admission
check_t_pso_admission: t_pso_admission
	@for mode in aggregate fragmented empty unknown map-fail exact ample native os-rules bundle-os-mismatch device-os-mismatch; do ./t_pso_admission $$mode || exit $$?; done
t_pso_stall: $(OBJ_DIR)/t/t_pso_stall.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
check_t_pso_stall: RUN_ENV = MTL_DEBUG_LAYER=1
t_pso_race: $(OBJ_DIR)/t/t_pso_race.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_pso_race
check_t_pso_race: t_pso_race
	./t_pso_race -n 400
check_t_pso_bundle: RUN_ENV = MTL_DEBUG_LAYER=1
t_pso_prewarm: $(OBJ_DIR)/t/t_pso_prewarm.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_pso_prewarm
check_t_pso_prewarm: t_pso_prewarm
	MTL_DEBUG_LAYER=1 ./t_pso_prewarm
t_pso_warm: $(OBJ_DIR)/t/t_pso_warm.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_pso_warm
check_t_pso_warm: t_pso_warm
	DM_PSO_MTL4=0 MTL_DEBUG_LAYER=1 ./t_pso_warm
	DM_PSO_MTL4=1 MTL_DEBUG_LAYER=1 ./t_pso_warm
t_pso_skey: t_pso_skey.m ../nvn/nvn_pso_skey.h ../nvn/nvn_obj.h
	clang $(CFLAGS) -fobjc-arc -o $@ t_pso_skey.m -framework Foundation
t_view_swizzle: $(OBJ_DIR)/t/t_view_swizzle.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
check_t_view_swizzle: RUN_ENV = MTL_DEBUG_LAYER=1
# Tessellation's layout and expansion kernel on the GPU (nvn_tess.inc, dmsh_tess.py), from the shipped MSL test_dmsh_tess.py writes
t_tess: t_tess.m
	clang $(CFLAGS) -fobjc-arc -o $@ t_tess.m -framework Metal -framework Foundation
.PHONY: check_t_tess
check_t_tess: t_tess
	DM_TEST_TESS="$(CURDIR)/t_tess" MTL_DEBUG_LAYER=1 python3 -m unittest test_dmsh_tess.py
t_view_reuse: $(OBJ_DIR)/t/t_view_reuse.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
check_t_view_reuse: RUN_ENV = MTL_DEBUG_LAYER=1
t_border: $(OBJ_DIR)/t/t_border.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_border
check_t_border: t_border
	MTL_DEBUG_LAYER=1 ./t_border
	DM_TEST_BORDER="$(CURDIR)/t_border" MTL_DEBUG_LAYER=1 python3 -m unittest test_dmsh_border.py
t_view_levels: $(OBJ_DIR)/t/t_view_levels.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
check_t_view_levels: RUN_ENV = MTL_DEBUG_LAYER=1
t_res_commit: $(OBJ_DIR)/t/t_res_commit.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
check_t_res_commit: RUN_ENV = MTL_DEBUG_LAYER=1
t_res_cb: $(OBJ_DIR)/t/t_res_cb.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_res_cb
check_t_res_cb: t_res_cb
	@set -e; for enc in 0 1; do for pq in 0 1; do DM_NVN_ENC_THREAD=$$enc DM_PRESENT_QUEUE=$$pq MTL_DEBUG_LAYER=1 ./t_res_cb; done; done
t_upload_src: $(OBJ_DIR)/t/t_upload_src.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_upload_src
check_t_upload_src: t_upload_src
	DM_NVN_UPLOAD_SRC_MB=0 MTL_DEBUG_LAYER=1 ./t_upload_src
	DM_NVN_UPLOAD_SRC_MB=96 MTL_DEBUG_LAYER=1 ./t_upload_src
t_upload_budget: $(OBJ_DIR)/t/t_upload_budget.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
check_t_upload_budget: t_upload_budget
	MTL_DEBUG_LAYER=1 ./t_upload_budget
	DM_NVN_ENC_THREAD=1 MTL_DEBUG_LAYER=1 ./t_upload_budget
.PHONY: check_t_upload_budget
t_linear_readback: $(OBJ_DIR)/t/t_linear_readback.m.o $(MTL_T_NOHLE_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
t_tiled_resolve: $(OBJ_DIR)/t/t_tiled_resolve.m.o $(MTL_T_NOHLE_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_tiled_resolve
check_t_tiled_resolve: t_tiled_resolve
	DM_NVN_ENC_THREAD=0 MTL_DEBUG_LAYER=1 ./t_tiled_resolve
	DM_NVN_ENC_THREAD=1 MTL_DEBUG_LAYER=1 ./t_tiled_resolve
t_dispatch_zero: $(OBJ_DIR)/t/t_dispatch_zero.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_dispatch_zero
check_t_dispatch_zero: t_dispatch_zero
	MTL_DEBUG_LAYER=1 ./t_dispatch_zero

t_compressed_copy: $(OBJ_DIR)/t/t_compressed_copy.m.o $(MTL_T_NOHLE_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_compressed_copy
check_t_compressed_copy: t_compressed_copy
	DM_NVN_ENC_THREAD=0 MTL_DEBUG_LAYER=1 ./t_compressed_copy
	DM_NVN_ENC_THREAD=1 MTL_DEBUG_LAYER=1 ./t_compressed_copy
	DM_NVN_ENC_THREAD=0 MTL_SHADER_VALIDATION=1 MTL_SHADER_VALIDATION_REPORT_TO_STDERR=1 MTL_SHADER_VALIDATION_ABORT_ON_FAULT=1 ./t_compressed_copy
	DM_NVN_ENC_THREAD=1 MTL_SHADER_VALIDATION=1 MTL_SHADER_VALIDATION_REPORT_TO_STDERR=1 MTL_SHADER_VALIDATION_ABORT_ON_FAULT=1 ./t_compressed_copy

t_copy_alias: $(OBJ_DIR)/t/t_copy_alias.m.o $(MTL_T_NOHLE_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_copy_alias
check_t_copy_alias: t_copy_alias
	DM_NVN_ENC_THREAD=0 MTL_DEBUG_LAYER=1 ./t_copy_alias
	DM_NVN_ENC_THREAD=1 MTL_DEBUG_LAYER=1 ./t_copy_alias
.PHONY: check_t_linear_readback
check_t_linear_readback: t_linear_readback
	MTL_DEBUG_LAYER=1 ./t_linear_readback
t_pfv: $(OBJ_DIR)/t/t_pfv.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
t_dlss_scaler: $(OBJ_DIR)/t/t_dlss_scaler.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
check_t_dlss_scaler: RUN_ENV = MTL_DEBUG_LAYER=1
t_int_float_view: $(OBJ_DIR)/t/t_int_float_view.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
check_t_int_float_view: RUN_ENV = MTL_DEBUG_LAYER=1
t_keysnap: $(OBJ_DIR)/t/t_keysnap.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_keysnap
check_t_keysnap: t_keysnap
	MTL_DEBUG_LAYER=1 DM_NVN_ENC_THREAD=0 ./t_keysnap
	MTL_DEBUG_LAYER=1 DM_NVN_ENC_THREAD=1 ./t_keysnap
t_texdump: $(OBJ_DIR)/t/t_texdump.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_texdump
check_t_texdump: t_texdump
	./t_texdump
	MTL_DEBUG_LAYER=1 ./t_texdump --metal
	MTL_DEBUG_LAYER=1 DM_NVN_FACE_MERGE=0 ./t_texdump --metal
	MTL_DEBUG_LAYER=1 DM_NVN_FACE_SPLIT=0 DM_NVN_SLICE_MERGE=0 ./t_texdump --metal
check_t_pfv: RUN_ENV = MTL_DEBUG_LAYER=1
t_integer_blend: $(OBJ_DIR)/t/t_integer_blend.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
t_missing_src1: $(OBJ_DIR)/t/t_missing_src1.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
t_clear_msaa: $(OBJ_DIR)/t/t_clear_msaa.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
check_t_clear_msaa: RUN_ENV = MTL_DEBUG_LAYER=1
check_t_integer_blend: RUN_ENV = MTL_DEBUG_LAYER=1
check_t_missing_src1: t_missing_src1
	@set -e; for m in 1 0; do DM_PSO_MTL4=$$m MTL_DEBUG_LAYER=1 ./t_missing_src1; done
t_omap_mask: $(OBJ_DIR)/t/t_omap_mask.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
check_t_omap_mask: RUN_ENV = MTL_DEBUG_LAYER=1
t_primitive_restart: $(OBJ_DIR)/t/t_primitive_restart.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
check_t_primitive_restart: RUN_ENV = MTL_DEBUG_LAYER=1
t_depth16_clear: $(OBJ_DIR)/t/t_depth16_clear.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
check_t_depth16_clear: RUN_ENV = MTL_DEBUG_LAYER=1
t_clear_ds: $(OBJ_DIR)/t/t_clear_ds.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
check_t_clear_ds: RUN_ENV = MTL_DEBUG_LAYER=1
t_lazy_clear_order: $(OBJ_DIR)/t/t_lazy_clear_order.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
check_t_lazy_clear_order: RUN_ENV = MTL_DEBUG_LAYER=1
t_zero_depth: $(OBJ_DIR)/t/t_zero_depth.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
check_t_zero_depth: RUN_ENV = MTL_DEBUG_LAYER=1
t_zero_colour: $(OBJ_DIR)/t/t_zero_colour.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
check_t_zero_colour: RUN_ENV = MTL_DEBUG_LAYER=1
t_clear_layers: $(OBJ_DIR)/t/t_clear_layers.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
check_t_clear_layers: RUN_ENV = MTL_DEBUG_LAYER=1
t_dup_slot: $(OBJ_DIR)/t/t_dup_slot.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_dup_slot
check_t_dup_slot: t_dup_slot
	@for compiler in 0 1; do for enc in 0 1; do \
	    DM_PSO_MTL4=$$compiler DM_NVN_ENC_THREAD=$$enc MTL_DEBUG_LAYER=1 ./t_dup_slot || exit $$?; \
	done; done
t_clear_tex: $(OBJ_DIR)/t/t_clear_tex.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_clear_tex
check_t_clear_tex: t_clear_tex
	MTL_DEBUG_LAYER=1 ./t_clear_tex
t_nvn_d24s8_copy: $(OBJ_DIR)/t/t_nvn_d24s8_copy.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_nvn_d24s8_copy
check_t_nvn_d24s8_copy: t_nvn_d24s8_copy
	@for enc in 0 1; do \
	    DM_NVN_ENC_THREAD=$$enc MTL_DEBUG_LAYER=1 ./t_nvn_d24s8_copy || exit $$?; \
	done
t_attachment_capacity: $(OBJ_DIR)/t/t_attachment_capacity.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_attachment_capacity
check_t_attachment_capacity: t_attachment_capacity
	@for compiler in 0 1; do for enc in 0 1; do \
	    DM_PSO_MTL4=$$compiler DM_NVN_ENC_THREAD=$$enc MTL_DEBUG_LAYER=1 ./t_attachment_capacity || exit $$?; \
	done; done
t_image_attachment_store: $(OBJ_DIR)/t/t_image_attachment_store.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
check_t_image_attachment_store: RUN_ENV = MTL_DEBUG_LAYER=1
t_image_primitive_id: $(OBJ_DIR)/t/t_image_primitive_id.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
t_unwritten_store: $(OBJ_DIR)/t/t_unwritten_store.m.o $(MTL_T_NOHLE_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
check_t_unwritten_store: RUN_ENV = MTL_DEBUG_LAYER=1 MTL_DEBUG_LAYER_VALIDATE_LOAD_ACTIONS=1
t_upgrade_alias: $(OBJ_DIR)/t/t_upgrade_alias.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
check_t_upgrade_alias: RUN_ENV = MTL_DEBUG_LAYER=1
t_alias_takeover: $(OBJ_DIR)/t/t_alias_takeover.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
t_reg_index: $(OBJ_DIR)/t/t_reg_index.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
t_pkg_share: $(OBJ_DIR)/t/t_pkg_share.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
t_dead_targets: $(OBJ_DIR)/t/t_dead_targets.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
check_t_dead_targets: RUN_ENV = MTL_DEBUG_LAYER=1
check_t_alias_takeover: RUN_ENV = MTL_DEBUG_LAYER=1
# The resource owner alone: nvn_owner.m (and the texture layouts it sizes shared entries with) with this test's stand-ins for the replay layer's hooks, no nvn_mtl.m
t_serial_owner: t_serial_owner.m ../nvn/nvn_owner.m ../nvn/nvn_owner.h ../nvn/nvn_device.m ../nvn/nvn_device.h ../nvn/nvn_tex.c ../nvn/nvn_tex.h ../nvn/nvn_hmap.h ../nvn/nvn_obj.h $(GAME_H)
	clang $(CFLAGS) -fobjc-arc -o $@ t_serial_owner.m ../nvn/nvn_owner.m ../nvn/nvn_device.m ../nvn/nvn_tex.c -framework Metal -framework Foundation
t_partial_upload: $(OBJ_DIR)/t/t_partial_upload.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
check_t_partial_upload: RUN_ENV = MTL_DEBUG_LAYER=1
t_srgb_alias: $(OBJ_DIR)/t/t_srgb_alias.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
check_t_srgb_alias: RUN_ENV = MTL_DEBUG_LAYER=1
t_image_alias: $(OBJ_DIR)/t/t_image_alias.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_image_alias
check_t_image_alias: t_image_alias
	DM_NVN_ENC_THREAD=0 MTL_DEBUG_LAYER=1 ./t_image_alias
	DM_NVN_ENC_THREAD=1 MTL_DEBUG_LAYER=1 ./t_image_alias
t_rt_recycle: $(OBJ_DIR)/t/t_rt_recycle.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_rt_recycle
check_t_rt_recycle: t_rt_recycle
	DM_NVN_ENC_THREAD=0 MTL_DEBUG_LAYER=1 ./t_rt_recycle
	DM_NVN_ENC_THREAD=1 MTL_DEBUG_LAYER=1 ./t_rt_recycle
	DM_NVN_RT_RECYCLE=0 MTL_DEBUG_LAYER=1 ./t_rt_recycle
t_pkg_spare: $(OBJ_DIR)/t/t_pkg_spare.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
t_pkg_evict: $(OBJ_DIR)/t/t_pkg_evict.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
t_mem_census: $(OBJ_DIR)/t/t_mem_census.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_mem_census
check_t_mem_census: t_mem_census
	DM_NVN_ENC_THREAD=0 MTL_DEBUG_LAYER=1 ./t_mem_census
	DM_NVN_ENC_THREAD=1 MTL_DEBUG_LAYER=1 ./t_mem_census
t_storage_pair: $(OBJ_DIR)/t/t_storage_pair.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_storage_pair
check_t_storage_pair: t_storage_pair
	DM_NVN_ENC_THREAD=0 MTL_DEBUG_LAYER=1 ./t_storage_pair
	DM_NVN_ENC_THREAD=1 MTL_DEBUG_LAYER=1 ./t_storage_pair
	DM_NVN_RT_RECYCLE=0 MTL_DEBUG_LAYER=1 ./t_storage_pair
# A game's upscaler drawn by MetalFX (any profile; the profile's upscaler shaders, from its shader map, when it has some); with and without the switch, and on the encoding thread
t_mfx_evict: $(OBJ_DIR)/t/t_mfx_evict.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_mfx_evict
check_t_mfx_evict: t_mfx_evict
	DM_NVN_ENC_THREAD=0 ./t_mfx_evict
	DM_NVN_ENC_THREAD=1 ./t_mfx_evict
$(OBJ_DIR)/t/t_upscaler_mfx.m.o: t_mfx_passes.h
t_upscaler_mfx: $(OBJ_DIR)/t/t_upscaler_mfx.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_upscaler_mfx
# (MetalFX's Metal 4 scaler stops under Metal validation on a barrier-stage setting of its own that has no public API, "_outputTextureBarrierStages not set": its run is without it)
check_t_upscaler_mfx: t_upscaler_mfx
	DM_NVN_ENC_THREAD=0 DM_UPSCALER=metalfx ./t_upscaler_mfx
	DM_NVN_ENC_THREAD=1 DM_UPSCALER=metalfx ./t_upscaler_mfx
	DM_NVN_ENC_THREAD=1 DM_UPSCALER=metalfx DM_NVN_BARRIER=game ./t_upscaler_mfx
	MTL_DEBUG_LAYER=1 ./t_upscaler_mfx
# NVN2's DLSS on MetalFX's temporal scaler, with and without the encoding thread (MetalFX encodes into the real command buffer; validation stops its Metal 4 scalers, as above)
$(OBJ_DIR)/t/t_dlss_mfx.m.o: t_mfx_passes.h
t_dlss_mfx: $(OBJ_DIR)/t/t_dlss_mfx.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_dlss_mfx
# With zombie objects: a scaler released under its encoders is then a message to a deallocated instance at the commit, every time (without them it depends on what took its memory)
check_t_dlss_mfx: t_dlss_mfx
	NSZombieEnabled=YES DM_NVN_ENC_THREAD=0 ./t_dlss_mfx
	NSZombieEnabled=YES DM_NVN_ENC_THREAD=1 ./t_dlss_mfx
	NSZombieEnabled=YES DM_NVN_ENC_THREAD=1 DM_NVN_BARRIER=game ./t_dlss_mfx
t_pso_msaa: $(OBJ_DIR)/t/t_pso_msaa.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_pso_msaa
check_t_pso_msaa: t_pso_msaa
	DM_PSO_MTL4=1 MTL_DEBUG_LAYER=1 ./t_pso_msaa
	DM_PSO_MTL4=0 MTL_DEBUG_LAYER=1 ./t_pso_msaa
	DM_NVN_ENC_THREAD=1 DM_PSO_MTL4=1 MTL_DEBUG_LAYER=1 ./t_pso_msaa
t_pso_whole: $(OBJ_DIR)/t/t_pso_whole.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_pso_whole
check_t_pso_whole: t_pso_whole
	MTL_DEBUG_LAYER=1 ./t_pso_whole
t_buffer_image_bias: $(OBJ_DIR)/t/t_buffer_image_bias.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
check_t_buffer_image_bias: RUN_ENV = MTL_DEBUG_LAYER=1
t_tbuf_handle: $(OBJ_DIR)/t/t_tbuf_handle.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
check_t_tbuf_handle: RUN_ENV = MTL_DEBUG_LAYER=1
t_descriptor_pools: $(OBJ_DIR)/t/t_descriptor_pools.m.o $(MTL_T_NOHLE_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
check_t_descriptor_pools: RUN_ENV = MTL_DEBUG_LAYER=1
t_image_usage: $(OBJ_DIR)/t/t_image_usage.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
check_t_image_usage: RUN_ENV = MTL_DEBUG_LAYER=1
t_image_type: $(OBJ_DIR)/t/t_image_type.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
check_t_image_type: RUN_ENV = MTL_DEBUG_LAYER=1
t_image_srgb: $(OBJ_DIR)/t/t_image_srgb.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
check_t_image_srgb: RUN_ENV = MTL_DEBUG_LAYER=1
t_texinfo_view: $(OBJ_DIR)/t/t_texinfo_view.c.o $(MTL_T_OBJ) $(NVN_MTL_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
t_stencil_view: $(OBJ_DIR)/t/t_stencil_view.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
check_t_stencil_view: RUN_ENV = MTL_DEBUG_LAYER=1
# The Vulkan layer (#included) over the whole NVN layer, whose device and present path it uses
t_vk_fan: $(OBJ_DIR)/vk/t/t_vk_fan.m.o $(MTL_T_OBJ) $(NVN_MTL_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
check_t_vk_fan: RUN_ENV = MTL_DEBUG_LAYER=1
t_vk_desc: $(OBJ_DIR)/vk/t/t_vk_desc.m.o $(MTL_T_OBJ) $(NVN_MTL_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
t_vk_cmds: $(OBJ_DIR)/vk/t/t_vk_cmds.m.o $(MTL_T_OBJ) $(NVN_MTL_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
t_vk_compute: $(OBJ_DIR)/vk/t/t_vk_compute.m.o $(MTL_T_OBJ) $(NVN_MTL_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
t_vk_argbuf: $(OBJ_DIR)/vk/t/t_vk_argbuf.m.o $(MTL_T_OBJ) $(NVN_MTL_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
$(OBJ_DIR)/t/t_gl_imports.m.o: ../gl/hle_gl.m ../gl/gl_aliases.h ../../host/hle.h
t_gl_imports: $(OBJ_DIR)/t/t_gl_imports.m.o $(OBJ_DIR)/up2/host/hle.c.o $(MTL_T_OBJ) $(NVN_MTL_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_gl_imports gl-imports gl-imports-cpu gl-arguments
check_t_gl_imports: t_gl_imports
	MTL_DEBUG_LAYER=1 ./t_gl_imports
	MTL_DEBUG_LAYER=1 ./t_gl_imports --stubs
gl-arguments: t_gl_imports
	@set -e; work=$$(mktemp -d); trap 'rm -rf "$$work"' EXIT; python3 ../../tools/tests/test_gl_shaders.py --fixture "$$work"; MTL_DEBUG_LAYER=1 ./t_gl_imports --fixture "$$work"
	@set -e; work=$$(mktemp -d); trap 'rm -rf "$$work"' EXIT; mkdir "$$work/capture"; \
	    MTL_DEBUG_LAYER=1 DM_MSL_DIR="$$work" DM_TEMP="$$work" DM_GL_CAPTURE="$$work/capture" \
	    DM_GL_CAPTURE_COMPILER="$(abspath ../tools/gl_shaders.py)" ./t_gl_imports --capture
gl-imports: check_t_gl_imports
gl-imports-cpu: t_gl_imports
	MTL_DEBUG_LAYER=1 ./t_gl_imports --cpu
	MTL_DEBUG_LAYER=1 ./t_gl_imports --cpu --stubs
check_t_vk_desc: RUN_ENV = MTL_DEBUG_LAYER=1
# An attachment opened with LOAD_OP_DONT_CARE keeps what the image held, colour, depth and stencil (Re:ZERO's post chain)
t_vk_dontcare: $(OBJ_DIR)/vk/t/t_vk_dontcare.m.o $(MTL_T_OBJ) $(NVN_MTL_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
# The validation layer fills every DontCare load with a pattern, so a DontCare load fails the check whatever the tile memory happens to hold
check_t_vk_dontcare: RUN_ENV = MTL_DEBUG_LAYER=1 MTL_DEBUG_LAYER_VALIDATE_LOAD_ACTIONS=1
# Consecutive passes on the same attachments share a render encoder (Kingdom Hearts II's effects), and draw the same with DM_VK_PASS_JOIN=0
t_vk_pass_join: $(OBJ_DIR)/vk/t/t_vk_pass_join.m.o $(MTL_T_OBJ) $(NVN_MTL_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_vk_pass_join
check_t_vk_pass_join: t_vk_pass_join
	MTL_DEBUG_LAYER=1 ./t_vk_pass_join
	MTL_DEBUG_LAYER=1 ./t_vk_pass_join --off
# A Vulkan 1D image is a one-row 2D texture: drawn into, mipmapped, layered and depth, under the validation layer that aborts on each with a Metal 1D texture
# Swap chain images are released once the presents that showed them are done, over more recreations than the window-texture list holds
t_vk_swapchain_life: $(OBJ_DIR)/vk/t/t_vk_swapchain_life.m.o $(MTL_T_OBJ) $(NVN_MTL_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
t_vk_1d: $(OBJ_DIR)/vk/t/t_vk_1d.m.o $(MTL_T_OBJ) $(NVN_MTL_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
check_t_vk_1d: RUN_ENV = MTL_DEBUG_LAYER=1
# A clear reads the member of VkClearColorValue the format names: uint32, int32 or float32, by a render pass's LOAD_OP_CLEAR and by vkCmdClearColorImage
t_vk_clear_int: $(OBJ_DIR)/vk/t/t_vk_clear_int.m.o $(MTL_T_OBJ) $(NVN_MTL_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
check_t_vk_clear_int: RUN_ENV = MTL_DEBUG_LAYER=1
# Converted linear images (R4G4, B4G4R4A4, B5G6R5, B5G5R5A1) upload unconditionally on the first submit even when guest bytes match 0xA5, then skip unchanged submits; memory freed before its images is not read
t_vk_conv_upload: $(OBJ_DIR)/vk/t/t_vk_conv_upload.m.o $(MTL_T_OBJ) $(NVN_MTL_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
check_t_vk_conv_upload: RUN_ENV = MTL_DEBUG_LAYER=1
t_vk_clear_attachments: $(OBJ_DIR)/vk/t/t_vk_clear_attachments.m.o $(MTL_T_OBJ) $(NVN_MTL_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
check_t_vk_clear_attachments: RUN_ENV = MTL_DEBUG_LAYER=1 MTL_DEBUG_LAYER_VALIDATE_LOAD_ACTIONS=1
check_t_vk_cmds: RUN_ENV = MTL_DEBUG_LAYER=1
check_t_vk_compute: RUN_ENV = MTL_DEBUG_LAYER=1 MTL_SHADER_VALIDATION=1
check_t_vk_argbuf: RUN_ENV = MTL_DEBUG_LAYER=1 MTL_SHADER_VALIDATION=1
t_vk_renderdragon: $(OBJ_DIR)/vk/t/t_vk_renderdragon.m.o $(MTL_T_OBJ) $(NVN_MTL_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
check_t_vk_renderdragon: RUN_ENV = MTL_DEBUG_LAYER=1
t_vk_geom: $(OBJ_DIR)/vk/t/t_vk_geom.m.o $(MTL_T_OBJ) $(NVN_MTL_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
check_t_vk_geom: RUN_ENV = MTL_DEBUG_LAYER=1 MTL_SHADER_VALIDATION=1
# Runtime SPIR-V -> MSL fallback (vk_spirv.cpp + vendored SPIRV-Cross): graphics, push constants, dual-source, compute, multi-entry, fix_strides.
SPIRV_CROSS_LIB = ../../host/gen/spirv_cross/libspirv_cross.a
$(SPIRV_CROSS_LIB): host_msl_force
	$(MAKE) -C ../../host gen/spirv_cross/libspirv_cross.a
$(OBJ_DIR)/vk/vk_spirv.cpp.o: ../vk/vk_spirv.cpp ../vk/vk_spirv.h
	@mkdir -p $(dir $@)
	$(CCACHE) clang++ $(CFLAGS) -std=c++17 -I../../third_party/spirv-cross -c $< -o $@
t_vk_spirv: $(OBJ_DIR)/vk/t/t_vk_spirv.m.o $(OBJ_DIR)/vk/vk_spirv.cpp.o $(SPIRV_CROSS_LIB) $(MTL_T_OBJ) $(NVN_MTL_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ -lc++ $(FW)
check_t_vk_spirv: RUN_ENV = MTL_DEBUG_LAYER=1 MTL_SHADER_VALIDATION=1
# Float32 missing components retain float padding through integer shader inputs.
t_float_pad: $(OBJ_DIR)/t/t_float_pad.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
check_t_float_pad: RUN_ENV = MTL_DEBUG_LAYER=1
t_default_attrib: $(OBJ_DIR)/t/t_default_attrib.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
check_t_default_attrib: RUN_ENV = MTL_DEBUG_LAYER=1
# Attributes past their layout's stride (metal-tt's rule): overflowing strided streams use MTLBufferLayoutStrideDynamic, constant streams cover all their attributes.
t_vertex_fit: $(OBJ_DIR)/t/t_vertex_fit.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_vertex_fit
check_t_vertex_fit: t_vertex_fit
	MTL_DEBUG_LAYER=1 DM_NVN_ENC_THREAD=0 ./t_vertex_fit
	MTL_DEBUG_LAYER=1 DM_NVN_ENC_THREAD=1 ./t_vertex_fit
# Kept vertex conversions: kept from the second submission, equal to vconv_elem, dropped by a write to the source (game, host or GPU), left by a write beside it.
t_vconv_keep: $(OBJ_DIR)/t/t_vconv_keep.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
# Index-range cache GPU-write reverse index (ix_range / vc_gpu_write): exact half-open byte overlap, 4 KB / 1 MB boundaries, wide writes, re-protection, unlinking, and IR_MAX clear.
t_ir_gpu_write: $(OBJ_DIR)/t/t_ir_gpu_write.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
# The alpha test through the replay (t_alpha.m), with its shaders from test_dmsh_alpha.py
t_alpha: $(OBJ_DIR)/t/t_alpha.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
check_t_alpha: t_alpha
	@set -e; work=$$(mktemp -d); trap 'rm -rf "$$work"' EXIT; python3 test_dmsh_alpha.py --fixture "$$work"; MTL_DEBUG_LAYER=1 ./t_alpha "$$work"
# NVIDIA's "zero times anything is zero" float blending through the replay (t_blend_zero.m), with its shader from test_dmsh_blend_zero.py; then Apple's blender as it is
t_blend_zero: $(OBJ_DIR)/t/t_blend_zero.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
check_t_blend_zero: t_blend_zero
	@set -e; work=$$(mktemp -d); trap 'rm -rf "$$work"' EXIT; python3 test_dmsh_blend_zero.py --fixture "$$work"; MTL_DEBUG_LAYER=1 ./t_blend_zero "$$work"; DM_NVN_BLEND_ZERO=0 MTL_DEBUG_LAYER=1 ./t_blend_zero "$$work"
# NVIDIA's rounding of a float colour into normalized and 16-bit float targets through the replay (t_rop_round.m), with its shader from test_dmsh_blend_zero.py; probed, forced F16 shader guard, and Apple's conversion as it is
t_rop_round: $(OBJ_DIR)/t/t_rop_round.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
check_t_rop_round: t_rop_round
	@set -e; work=$$(mktemp -d); trap 'rm -rf "$$work"' EXIT; python3 test_dmsh_blend_zero.py --fixture-rop "$$work"; MTL_DEBUG_LAYER=1 ./t_rop_round "$$work"; DM_NVN_ROP_F16=1 MTL_DEBUG_LAYER=1 ./t_rop_round "$$work"; DM_NVN_ROP_ROUND=0 MTL_DEBUG_LAYER=1 ./t_rop_round "$$work"
# Typed outputs through the pipeline path (t_typed_outputs.m), with its libraries from test_dmsh_typed.py, on the Metal 4 path and the MTLDevice's
t_typed_outputs: $(OBJ_DIR)/t/t_typed_outputs.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
check_t_typed_outputs: t_typed_outputs
	@set -e; work=$$(mktemp -d); trap 'rm -rf "$$work"' EXIT; python3 test_dmsh_typed.py --fixture "$$work"; for m in 1 0; do DM_PSO_MTL4=$$m MTL_DEBUG_LAYER=1 ./t_typed_outputs "$$work"; done
# Logic operations through the replay (t_logic.m), with its shaders from test_dmsh_logic.py
t_logic: $(OBJ_DIR)/t/t_logic.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
check_t_logic: t_logic
	@set -e; work=$$(mktemp -d); trap 'rm -rf "$$work"' EXIT; python3 test_dmsh_logic.py --fixture "$$work"; MTL_DEBUG_LAYER=1 ./t_logic "$$work"
# gl_FragCoord.z against the depth the rasterizer stored for the same triangle, through dmsh_rewrite.py frag_z_snap's dm_zsnap (from test_dmsh_zsnap.py)
t_zsnap: t_zsnap.m
	clang -O1 -g -Wall -fobjc-arc -o $@ t_zsnap.m -framework Metal -framework Foundation
check_t_zsnap: t_zsnap
	@set -e; work=$$(mktemp -d); trap 'rm -rf "$$work"' EXIT; python3 test_dmsh_zsnap.py --fixture "$$work"; MTL_DEBUG_LAYER=1 ./t_zsnap "$$work"
# MUFU.SIN / COS lowered from turns through the fraction (InstEmitAmpereAlu.cs ATurnsToRadians), on the GPU against a double-precision reference
t_mufu_turns: t_mufu_turns.m
	clang -O1 -g -Wall -fobjc-arc -o $@ t_mufu_turns.m -framework Metal -framework Foundation
# Compute threads that return before a barrier count as arrived on the Mac's GPU, as on NVIDIA's (no translator change needed)
t_barrier_exit: t_barrier_exit.m
	clang -O1 -g -Wall -fobjc-arc -o $@ t_barrier_exit.m -framework Metal -framework Foundation
# Native task/mesh draws must render on the first pipeline use, with direct and threaded Metal encoding.
t_mesh_first_use: $(OBJ_DIR)/t/t_mesh_first_use.m.o $(MTL_T_NOHLE_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_mesh_first_use
check_t_mesh_first_use: t_mesh_first_use
	DM_NVN_ENC_THREAD=0 MTL_DEBUG_LAYER=1 ./t_mesh_first_use
	DM_NVN_ENC_THREAD=1 MTL_DEBUG_LAYER=1 ./t_mesh_first_use

t_wait_event: $(OBJ_DIR)/t/t_wait_event.m.o $(MTL_T_NOHLE_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)

t_queue_lifetime: $(OBJ_DIR)/t/t_queue_lifetime.m.o $(MTL_T_NOHLE_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)

.PHONY: check_t_wait_event check_t_queue_lifetime
check_t_wait_event: t_wait_event
	MTL_DEBUG_LAYER=1 DM_NVN_ENC_THREAD=0 ./$<
	MTL_DEBUG_LAYER=1 DM_NVN_ENC_THREAD=1 ./$<
check_t_queue_lifetime: t_queue_lifetime
	MTL_DEBUG_LAYER=1 DM_NVN_ENC_THREAD=0 ./$<
	MTL_DEBUG_LAYER=1 DM_NVN_ENC_THREAD=1 ./$<

t_render_enable_queue: $(OBJ_DIR)/t/t_render_enable_queue.m.o $(MTL_T_NOHLE_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_render_enable_queue
check_t_render_enable_queue: t_render_enable_queue
	MTL_DEBUG_LAYER=1 DM_NVN_ENC_THREAD=0 ./$<
	MTL_DEBUG_LAYER=1 DM_NVN_ENC_THREAD=1 ./$<

t_vis_need: $(OBJ_DIR)/t/t_vis_need.m.o $(MTL_T_NOHLE_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_vis_need
check_t_vis_need: t_vis_need
	MTL_DEBUG_LAYER=1 ./$<

t_render_counter_overlap: $(OBJ_DIR)/t/t_render_counter_overlap.m.o $(MTL_T_NOHLE_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_render_counter_overlap
check_t_render_counter_overlap: t_render_counter_overlap
	MTL_DEBUG_LAYER=1 DM_NVN_ENC_THREAD=0 ./$<
	MTL_DEBUG_LAYER=1 DM_NVN_ENC_THREAD=1 ./$<
t_tg_spill: $(OBJ_DIR)/t/t_tg_spill.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_tg_spill
check_t_tg_spill: t_tg_spill
	MTL_DEBUG_LAYER=1 ./$<

# A read ID keeps its read mark when it gets another texture: first-table GPU pixels, finalized IDs, IDs waiting for the read budget.
t_pool_seen_replace: $(OBJ_DIR)/t/t_pool_seen_replace.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_pool_seen_replace
check_t_pool_seen_replace: t_pool_seen_replace
	MTL_DEBUG_LAYER=1 DM_NVN_ENC_THREAD=0 ./t_pool_seen_replace
	MTL_DEBUG_LAYER=1 DM_NVN_ENC_THREAD=1 ./t_pool_seen_replace

# A texture the pool walk leaves out for good holds a stand-in of its own smallest levels until its first read (issue #1969)
t_pool_standin: $(OBJ_DIR)/t/t_pool_standin.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_pool_standin
check_t_pool_standin: t_pool_standin
	MTL_DEBUG_LAYER=1 DM_NVN_ENC_THREAD=0 ./t_pool_standin
	MTL_DEBUG_LAYER=1 DM_NVN_ENC_THREAD=1 ./t_pool_standin
	MTL_DEBUG_LAYER=1 DM_NVN_ENC_THREAD=0 DM_NVN_POOL_STANDIN=0 ./t_pool_standin

# A virtual pool's first whole mapping aliases it only while no address of its own range has left the host; sampler IDs past the pool are empty slots (issue #2513, PR #2519)
t_vpool_first_map: $(OBJ_DIR)/t/t_vpool_first_map.m.o $(MTL_T_NOHLE_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_vpool_first_map
check_t_vpool_first_map: t_vpool_first_map
	MTL_DEBUG_LAYER=1 ./t_vpool_first_map

# Storage buffers by address (SBUFU / SBUFQ) bounded by the memory the host bound there (nvn_mtl.m sblen_put; GitHub issue #2618)
t_storage_bounds: $(OBJ_DIR)/t/t_storage_bounds.m.o $(MTL_T_NOHLE_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_storage_bounds
check_t_storage_bounds: t_storage_bounds
	MTL_DEBUG_LAYER=1 ./t_storage_bounds

# A texture pool table of another layered type than the ID's texture holds a view of it when a shader read the ID through that type (pool_fit): a 2D sprite read as a 2D array, a cube read as a cube
t_pool_typebridge: $(OBJ_DIR)/t/t_pool_typebridge.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_pool_typebridge
check_t_pool_typebridge: t_pool_typebridge
	MTL_DEBUG_LAYER=1 DM_NVN_ENC_THREAD=0 ./t_pool_typebridge
	MTL_DEBUG_LAYER=1 DM_NVN_ENC_THREAD=1 ./t_pool_typebridge

# Sparse mappings reach texture ID views, pool tables and handle tables as notes of the textures they change (treg_sparse_notes), read back on the GPU
t_sparse_pool_cache: $(OBJ_DIR)/t/t_sparse_pool_cache.m.o $(MTL_T_NOHLE_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
check_t_sparse_pool_cache: RUN_ENV = MTL_DEBUG_LAYER=1
t_sparse_copy: $(OBJ_DIR)/t/t_sparse_copy.m.o $(MTL_T_NOHLE_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
check_t_sparse_copy: RUN_ENV = MTL_DEBUG_LAYER=1
t_ubd_alias: $(OBJ_DIR)/t/t_ubd_alias.m.o $(MTL_T_NOHLE_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
check_t_ubd_alias: RUN_ENV = MTL_DEBUG_LAYER=1

# Depth bounds (t_depth_bounds.m): real Apple10+ hardware rejection/pass + encoder-call caching, on and off the encode thread
t_depth_bounds: $(OBJ_DIR)/t/t_depth_bounds.m.o $(MTL_T_NOHLE_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_depth_bounds
check_t_depth_bounds: t_depth_bounds
	MTL_DEBUG_LAYER=1 DM_NVN_ENC_THREAD=0 ./$<
	MTL_DEBUG_LAYER=1 DM_NVN_ENC_THREAD=1 ./$<

# Per-run misaligned sparse mappings, sparse alias visibility, >32 handle splits, BC+IMAGE sparse textures, geometry scratch reuse + trim
t_sparse_shadow: $(OBJ_DIR)/t/t_sparse_shadow.m.o $(MTL_T_NOHLE_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_sparse_shadow
check_t_sparse_shadow: t_sparse_shadow
	MTL_DEBUG_LAYER=1 ./t_sparse_shadow

# Cached texture view type and pixel format on treg_t (tex_fast_rid_meta)
t_treg_meta: $(OBJ_DIR)/t/t_treg_meta.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_treg_meta
check_t_treg_meta: t_treg_meta
	MTL_DEBUG_LAYER=1 ./t_treg_meta

# Pool-table copy-on-write, cross-submission POOL_SUB_MS validation, and placed-texture res_check (Refs #1810)
t_pool_cow_residency: $(OBJ_DIR)/t/t_pool_cow_residency.m.o $(MTL_T_NOHLE_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_pool_cow_residency
check_t_pool_cow_residency: t_pool_cow_residency
	MTL_DEBUG_LAYER=1 DM_NVN_ENC_THREAD=0 ./t_pool_cow_residency
	MTL_DEBUG_LAYER=1 DM_NVN_ENC_THREAD=1 ./t_pool_cow_residency

# CPU phase profiler (DM_NVN_CPUPROF=1): reports from the replay thread at mtl_sub_commit, not from mtl_stats on the presenting thread (PR #1999)
t_cpuprof: $(OBJ_DIR)/t/t_cpuprof.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_cpuprof
check_t_cpuprof: t_cpuprof
	MTL_DEBUG_LAYER=1 DM_NVN_CPUPROF=1 DM_NVN_ENC_THREAD=0 ./t_cpuprof
	MTL_DEBUG_LAYER=1 DM_NVN_CPUPROF=1 DM_NVN_ENC_THREAD=1 ./t_cpuprof

# Per-shader negative caches for fb_prepare, fb_depth_rule, ubd_conflict_textures, ubd_conflict_sh, and ubd_conflict
t_scan_cache: $(OBJ_DIR)/t/t_scan_cache.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_scan_cache
check_t_scan_cache: t_scan_cache
	MTL_DEBUG_LAYER=1 ./t_scan_cache

# Per-draw replay caches: cbsize_table_u, encode_args_patch_cb, g_args_geo_only, g_ed_dirty, per-program PSO cache, g_vbuf_dirty, border_need, vbuf_prepare, vconv_bind, udc_note_draw
t_draw_cache: $(OBJ_DIR)/t/t_draw_cache.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_draw_cache
check_t_draw_cache: t_draw_cache
	MTL_DEBUG_LAYER=1 ./t_draw_cache

# Vertex and index uploads between draws in the same render pass.
t_draw_upload: $(OBJ_DIR)/t/t_draw_upload.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_draw_upload
check_t_draw_upload: t_draw_upload
	MTL_DEBUG_LAYER=1 DM_NVN_ENC_THREAD=0 ./t_draw_upload
	MTL_DEBUG_LAYER=1 DM_NVN_ENC_THREAD=1 ./t_draw_upload

# Multi-device NVN depth mode lifecycle and depth-keyed shader caching (issue #3382)
t_depth_mode: $(OBJ_DIR)/t/t_depth_mode.m.o $(MTL_T_NOHLE_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_depth_mode
check_t_depth_mode: t_depth_mode
	./t_depth_mode

# Indirect conversion cache across native task/mesh draws, sb_ro storage buffers, draw shader writes + barriers, and sparse aliases
t_ixc_mesh: $(OBJ_DIR)/t/t_ixc_mesh.m.o $(MTL_T_NOHLE_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_ixc_mesh
check_t_ixc_mesh: t_ixc_mesh
	MTL_DEBUG_LAYER=1 DM_NVN_ENC_THREAD=0 ./t_ixc_mesh
	MTL_DEBUG_LAYER=1 DM_NVN_ENC_THREAD=1 ./t_ixc_mesh

# Relaxed draw-pass alias-scope tracking (ad_pass, ad_note, ad_draw in nvn_mtl.m)
t_alias_scope: $(OBJ_DIR)/t/t_alias_scope.m.o $(MTL_T_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_alias_scope
check_t_alias_scope: t_alias_scope
	MTL_DEBUG_LAYER=1 ./t_alias_scope
	MTL_DEBUG_LAYER=1 DM_NVN_BARRIER=game ./t_alias_scope
	MTL_DEBUG_LAYER=1 DM_NVN_BARRIER=full ./t_alias_scope

# Submit-time and encode-time uniform snapshots (DM_NVN_UB_SNAP, issue #678)
t_ub_snap: $(OBJ_DIR)/t/t_ub_snap.m.o $(MTL_T_NOHLE_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_ub_snap
check_t_ub_snap: t_ub_snap
	MTL_DEBUG_LAYER=1 DM_NVN_UB_SNAP=2 DM_NVN_ENC_THREAD=0 ./t_ub_snap
	MTL_DEBUG_LAYER=1 DM_NVN_UB_SNAP=2 DM_NVN_ENC_THREAD=1 ./t_ub_snap
	MTL_DEBUG_LAYER=1 DM_NVN_UB_SNAP=1 DM_NVN_ENC_THREAD=1 ./t_ub_snap
	MTL_DEBUG_LAYER=1 DM_NVN_UB_SNAP=0 DM_NVN_ENC_THREAD=1 ./t_ub_snap

# Short-bound uniform buffer padding (ub_padded) GPU-write coherence (issue #4510)
t_ub_padded: $(OBJ_DIR)/t/t_ub_padded.m.o $(MTL_T_NOHLE_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_ub_padded
check_t_ub_padded: t_ub_padded
	MTL_DEBUG_LAYER=1 DM_NVN_UB_PARTIAL=1 ./t_ub_padded
	MTL_DEBUG_LAYER=1 DM_NVN_UB_PARTIAL=0 DM_NVN_UB_DEFER=0 ./t_ub_padded
	MTL_DEBUG_LAYER=1 DM_NVN_UB_SNAP=0 ./t_ub_padded

# Submit-time buffer-to-texture upload snapshots (DM_NVN_B2T_SNAP, issue #3711)
t_b2t_snap: $(OBJ_DIR)/t/t_b2t_snap.m.o $(MTL_T_NOHLE_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_b2t_snap
check_t_b2t_snap: t_b2t_snap
	MTL_DEBUG_LAYER=1 DM_RES_CHECK=1 DM_NVN_B2T_SNAP=1 DM_NVN_ENC_THREAD=0 ./t_b2t_snap
	MTL_DEBUG_LAYER=1 DM_RES_CHECK=1 DM_NVN_B2T_SNAP=1 DM_NVN_ENC_THREAD=1 ./t_b2t_snap
	MTL_DEBUG_LAYER=1 DM_RES_CHECK=1 DM_NVN_B2T_SNAP=1 DM_NVN_UB_SNAP=0 DM_NVN_ENC_THREAD=1 ./t_b2t_snap
	MTL_DEBUG_LAYER=1 DM_RES_CHECK=1 DM_NVN_B2T_SNAP=0 DM_NVN_ENC_THREAD=1 ./t_b2t_snap

# Submit-time compute storage-buffer snapshots (DM_NVN_SB_SNAP, issue #3983)
t_sb_snap: $(OBJ_DIR)/t/t_sb_snap.m.o $(MTL_T_NOHLE_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_sb_snap
check_t_sb_snap: t_sb_snap
	MTL_DEBUG_LAYER=1 DM_RES_CHECK=1 DM_NVN_SB_SNAP=1 DM_NVN_ENC_THREAD=0 ./t_sb_snap
	MTL_DEBUG_LAYER=1 DM_RES_CHECK=1 DM_NVN_SB_SNAP=1 DM_NVN_ENC_THREAD=1 ./t_sb_snap
	MTL_DEBUG_LAYER=1 DM_RES_CHECK=1 DM_NVN_SB_SNAP=1 DM_NVN_UB_SNAP=0 DM_NVN_ENC_THREAD=1 ./t_sb_snap
	MTL_DEBUG_LAYER=1 DM_RES_CHECK=1 DM_NVN_SB_SNAP=0 DM_NVN_ENC_THREAD=1 ./t_sb_snap

# InvalidateMappedRange synchronization with pending GPU writes (issues #4049, #4146)
t_invalidate_sync: $(OBJ_DIR)/t/t_invalidate_sync.m.o $(MTL_T_NOHLE_OBJ)
	clang $(CFLAGS) -fobjc-arc -o $@ $^ $(FW)
.PHONY: check_t_invalidate_sync
check_t_invalidate_sync: t_invalidate_sync
	MTL_DEBUG_LAYER=1 DM_RES_CHECK=1 DM_NVN_INVALIDATE_WAIT=1 DM_NVN_SB_SNAP=1 ./t_invalidate_sync
	MTL_DEBUG_LAYER=1 DM_RES_CHECK=1 DM_NVN_INVALIDATE_WAIT=1 DM_NVN_SB_SNAP=0 ./t_invalidate_sync
	MTL_DEBUG_LAYER=1 DM_RES_CHECK=1 DM_NVN_INVALIDATE_WAIT=0 DM_NVN_SB_SNAP=1 ./t_invalidate_sync

# Pre-Apple10 LDTRAM per-vertex mesh fallback: dmsh_pvm + per_vertex_prim + mdx.metal indirect grid on Metal 3 and Metal 4 (issues #3102, #4199)
t_pv_mesh: t_pv_mesh.m ../tools/dmsh_pvm.py ../tools/dmsh_rewrite.py ../msl/mdx.metal
	clang -O1 $(DEBUG) -Wall -Wno-unused-function -fobjc-arc -o $@ t_pv_mesh.m -framework Metal -framework Foundation
.PHONY: check_t_pv_mesh
check_t_pv_mesh: t_pv_mesh
	MTL_DEBUG_LAYER=1 ./t_pv_mesh
t_pv_mesh_sib: t_pv_mesh_sib.m ../tools/dmsh_pvm.py ../tools/dmsh_rewrite.py ../msl/mdx.metal
	clang -O1 $(DEBUG) -Wall -Wno-unused-function -fobjc-arc -o $@ t_pv_mesh_sib.m -framework Metal -framework Foundation
.PHONY: check_t_pv_mesh_sib
check_t_pv_mesh_sib: t_pv_mesh_sib
	MTL_DEBUG_LAYER=1 ./t_pv_mesh_sib

# Native Yaz0 decoder used by shader_split.py (dm/gfx/tools/yaz0.c): CPU test and exact-buffer ASan/UBSan target (also brings yaz0.c into lint_c.py compdb)
t_yaz0: t_yaz0.c ../tools/yaz0.c
	clang -O2 -g -Wall -Wextra -o $@ t_yaz0.c ../tools/yaz0.c
t_yaz0_asan: t_yaz0.c ../tools/yaz0.c
	clang -O1 -g -Wall -Wextra -fsanitize=address,undefined -fno-omit-frame-pointer -o $@ t_yaz0.c ../tools/yaz0.c
.PHONY: yaz0-asan
yaz0-asan: t_yaz0_asan
	ASAN_OPTIONS=halt_on_error=1 UBSAN_OPTIONS=halt_on_error=1:print_stacktrace=1 ./t_yaz0_asan

.PHONY: clean
clean:
	rm -rf build
