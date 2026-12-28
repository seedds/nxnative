// The shader library ABI: what the offline build (dm/gfx/tools/dmsh_build.py) and the host (nvn_mtl.m, nvn_refl.m, hle_nvn.c) must agree on, written down once.
// The build reads this file through dm/gfx/tools/dmsh_abi.py, a strict reader of exactly this form: comment lines, #pragma once and "#define DMSH_<NAME> <value>" with a hex or
// decimal integer or a "string" as the value and an optional // comment after it. Anything else stops the build. A value here is part of the translation chain (dmsh_chain.py FILES):
// after changing one, run dmsh_chain.py --header and rebuild the shaders. dm/tools/tests/test_dmsh_abi.py checks the tables fit together, that Program.cs (the translator, which keeps
// its own copy of the c2 layout) agrees, and that the numbers and kind names do not come back as literals in the host or the build.
#pragma once

// The NVN driver's constant segments: one layout in every game (NVN 53 and 55 drivers, SDK 6 to 21: the handles of every shader of every profile fit it). A shader reads them as
// c[0] and c[2]; the build records which rows it reads (drv_reads), and the host fills one DMSH_DRV_SIZE buffer per segment it reads from the current bindings (nvn_mtl.m encode_args).
#define DMSH_DRV_SIZE 0xA00              // bytes of a driver segment buffer the host fills

// c2: the handle tables, one 32-bit handle word every DMSH_C2_ROW bytes
#define DMSH_C2_ROW 8                    // bytes from one slot's handle word to the next
#define DMSH_C2_TEX 0x20                 // combined handles (nvnCommandBufferBindTexture), slot r at 0x20 + 8 r. The driver has 32 such slots, but a game may bind higher ones, whose words lie in the image table (Hades II binds slot 34)
#define DMSH_C2_TEX_SLOTS 41             // combined slots up to the separate texture table: past slot 31 a slot shares its word with an image slot (nvn_mtl.m tex_slot_h)
#define DMSH_C2_IMG 0x120                // images (nvnCommandBufferBindImage), slot r at 0x120 + 8 r
#define DMSH_C2_IMG_SLOTS 8              // image slots in that table
#define DMSH_C2_SEPTEX 0x168             // separate textures (nvnCommandBufferBindSeparateTexture), slot r at 0x168 + 8 r; Unity, Unreal and RE Engine bind these
#define DMSH_C2_SAMP 0x568               // separate samplers (nvnCommandBufferBindSeparateSampler), slot r at 0x568 + 8 r
#define DMSH_C2_SEP_SLOTS 128            // slots of each separate table (textures, samplers)
#define DMSH_SEPTEX_SLOT0 128            // the texture slot the reflection gives separate texture 0: separate texture r is slot 128 + r, where the host binds it (nvn_obj.h NVN_SEPTEX_SLOT0)

// c0: tables of DMSH_C0_ROW-byte entries (address 64 bits, size 32 bits), and a few single words
#define DMSH_C0_ROW 0x10                 // bytes of one table entry
#define DMSH_C0_SSBO_SLOTS 16            // storage buffer slots of a stage's table
#define DMSH_C0_SSBO_VS 0x110            // vertex stage storage buffer table: slot r at 0x110 + 0x10 r
#define DMSH_C0_SSBO_DS 0x310            // domain (tessellation evaluation) stage storage buffer table (ELDEN RING Tarnished Edition: c0 0x310..0x340); the hull stage's base was never seen
#define DMSH_C0_SSBO_CS 0x310            // compute stage storage buffer table (separate compute pipeline; shares offset 0x310 with domain)
#define DMSH_C0_SSBO_GS 0x410            // geometry stage storage buffer table (NieR:Automata)
#define DMSH_C0_SSBO_PS 0x510            // pixel stage storage buffer table
#define DMSH_C0_SSBO_TS 0x670            // NVN2 task stage storage buffer table: Mario Kart World's task shaders read c0 0x670 and 0x680, and the game binds their buffers at slots 0 and 1
#define DMSH_C0_SSBO_MS 0x770            // NVN2 mesh stage storage buffer table: its mesh shaders read c0 0x770, 0x780, 0x790 and 0x7b0, and it binds slots from 0
#define DMSH_MESH_DRAW_SLOT 29           // a task or object function's buffer: the draw's {count, first} workgroups, NVN's DrawMeshTasksIndirect record (dmsh_meshstage.py, nvn_geometry.inc mtk_encode)
#define DMSH_PVM_DRAW_SLOT 12            // pre-Apple10 LDTRAM mesh fallback: draw descriptor dm_pv_draw (dmsh_pvm.py, nvn_pv_mesh.inc), beside the pulling layout at slot 16
#define DMSH_MESH_GRID 1024              // Metal's limit of threadgroups in a mesh grid: a mesh shader with no task shader is drawn by an object function launching blocks of this many (dmsh_meshstage.py)
#define DMSH_MESH_PAYLOAD_MAX 16384      // Metal's limit of an object function's payload: a task shader's larger payload goes through a device buffer (dmsh_meshstage.py payload_spill)
#define DMSH_MESH_SPILL_SLOT 11          // that buffer, at this index of the object and vertex (mesh) tables: word 0 its slice count, then one slice of the payload's words rounded to 4 per task workgroup (nvn_geometry.inc mtk_encode)
// A mesh function whose stage array is 6000 to 16384 bytes (a 32-thread group; dmsh_meshstage.py to_stage, reflection key mesh_spill) keeps it in a device slice, not in threadgroup memory:
// buffer DMSH_MESH_SCRATCH_SLOT of the mesh stage, which shares the vertex argument table. A mesh draw binds slot 0 (the arguments) and this one; vertex draws use the others (1-12
// converted streams, 8-11 transform feedback, 12-13 geometry, 14-29 streams, 30 the zero buffer) and rebind what they read, as nvn_mtl.m enc_r_vbuf tracks every write.
// The buffer (shared storage, nvn_geometry.inc mesh_scratch) is DMSH_MESH_SCRATCH_HEAD bytes of 32-bit words and then a power-of-two count of slices of DMSH_MESH_SCRATCH_STRIDE bytes, at most
// DMSH_MESH_SCRATCH_SLICES. Head words: _TICKET the groups' ticket counter (any start value); _MASK the slice count - 1 (the host's); _TAG at least the fence of every submission the GPU runs that
// draws a spilled mesh, written before its commit; _DONE the last fence whose submission completed, failed ones too (the host's post_complete); _OVER the groups that found no slice. From byte
// _FLAGS a word a slice: 0 free, else its owner's tag. Lane 0 takes a ticket and claims the slice at ticket & mask when its flag is 0 or a tag no newer than _DONE (a group a failed submission
// cut off: its submission is over, so it runs no more), compare-and-swap to its own tag; up to DMSH_MESH_SCRATCH_TRIES tickets. The group clears the flag after its last read behind a
// device-scope fence, so a slice is handed out again only once its group finished, however long it ran and however many groups started meanwhile. A group that claims none adds 1 to
// _OVER and draws nothing, never touching a slice it does not own; the host reports it. Tags compare by their signed 32-bit difference (fences 2^31 apart do not meet in a slice).
#define DMSH_MESH_SCRATCH_SLOT 7
#define DMSH_MESH_SCRATCH_TICKET 0
#define DMSH_MESH_SCRATCH_MASK 1
#define DMSH_MESH_SCRATCH_TAG 2
#define DMSH_MESH_SCRATCH_DONE 3
#define DMSH_MESH_SCRATCH_OVER 4
#define DMSH_MESH_SCRATCH_FLAGS 64
#define DMSH_MESH_SCRATCH_SLICES 16384
#define DMSH_MESH_SCRATCH_HEAD 65600
#define DMSH_MESH_SCRATCH_STRIDE 16384
#define DMSH_MESH_SCRATCH_TRIES 64
#define DMSH_C0_DISPATCH 0x200           // compute: the dispatch's workgroup counts x, y, z (32 bits each; Link's Awakening's light culling)
#define DMSH_C0_DISPATCH_NVN2 4          // NVN2 compute keeps them here, below its per-shader layout at 0x10 (x and y read by Fire Emblem Fortune's Weave's light culling; z by their order)
#define DMSH_C0_MESH_DIM 0x8e0           // NVN2 mesh stage: draw grid dimensions x, y, z (32 bits each; FINAL FANTASY VII REBIRTH's mesh shaders compute linear_id % c0[0x8e0] for gl_WorkGroupID.x)
#define DMSH_C0_AS 0x900                 // NVN2 acceleration structure address table in c0: slot r at 0x900 + 8 r (32 slots, 0x100 bytes; Ampere TTU inline RayQuery)
#define DMSH_C0_AS_SLOTS 32              // acceleration structure slots per stage (nvnCommandBufferBindAccelerationStructure)
#define DMSH_C0_CS_UBO 0x210             // compute: uniform slot r's address and size at 0x210 + 0x10 r, read through global memory (the build's ubo_ptr bindings); it ends where the storage buffer table starts
#define DMSH_C0_CS_UBO_SLOTS 16          // uniform slots of that table

// NVN2 push constants (nvnCommandBufferPushGraphicsConstants / PushComputeConstants): the bytes the game pushes, read by its shaders as c[24] (the translator maps NVN2
// compute's c0 push region there); one block for the graphics stages, one for compute
#define DMSH_PUSH_BANK 24
#define DMSH_PUSH_SIZE 0x100             // bytes of a block

// Uniform bounds: a read of a game uniform slot (c[3 + reg]) past the size the game bound gives 0, as Maxwell's constant buffers do (TranslationFlags.MetalUniformBounds). For the reads
// at fixed offsets the host does it: the reflection gives each slot's bytes read so ("fixed"), and a binding shorter than that is encoded with zeros up to there (nvn_mtl.m ub_padded).
// A read at a computed offset is compared in the shader with the slot's bound size, from a table in a bank of its own (Ryujinx Constants.NxUniformSizesBank) that the host fills from
// the current bindings; only a shader with such a read has the table
#define DMSH_CBSIZE_BANK 25
#define DMSH_CBSIZE_SLOTS 14             // a u32 for each of uniform slots 0 to 13, as four uint4: 64 bytes
// Buffer texture offsets: Metal makes a buffer texture only at an aligned offset of its buffer, and an Apple GPU addresses a view below that alignment from the boundary below
// its offset, so every access landed that many bytes early. The host makes each such texture's view from that boundary, wider by the elements in between, and gives their count
// in a table in a bank of its own (Ryujinx Constants.NxBufferImageBiasBank), which the shader adds to each coordinate of a buffer image or of a buffer texture read through a
// texture slot (and takes from its size query), an array of buffer textures one per element, the entry of the element an access indexes; only a shader with one of them has it,
// as long as its entries (the TBIAS binding's "n"). Wrapped 1D fetches take a second group after their lead entries: each logical width, 0 for an ordinary 1D texture.
#define DMSH_TBIAS_BANK 26
#define DMSH_TBIAS_SLOTS 512             // the most entries a table holds, a u32 each, as uint4s (a binding's entry: its "tbx"; an array's first element's)
// Storage bounds: a storage buffer whose address the shader takes from a game uniform slot or the push constants (SBUFU, SBUFQ) has no size, and on the console the shader reads the GPU's
// page table as far as it indexes, an unmapped page reading 0. Its accesses are compared with the memory the host bound there (Ryujinx TranslationFlags.MetalStorageBounds): out of it a
// load gives 0 and a store or an atomic is dropped. The host gives each such binding two u32 in a table in a bank of its own (Ryujinx Constants.NxStorageLengthsBank): the words readable
// before the address B, then B plus the words from it on, at u32 2s and 2s + 1 for the binding's storage slot s (its "sbx"); only a shader with such a buffer has the table (GitHub issue #2618)
#define DMSH_SBLEN_BANK 27
#define DMSH_SBLEN_SLOTS 32              // storage slots of a table, two u32 each, as uint4s: 256 bytes
#define DMSH_SBLEN_BYTES 768             // 256 bytes of bounds followed by one uint4 per slot: page table GPU address (lo, hi), first-page word bias, end word
// The push call's word before the offset names a block of the stage group; c[24] holds block b at b * DMSH_PUSH_SIZE. Block 0 holds the group's constants. Every stage of the
// group reads block b as bank c[DMSH_PUSH_BANK + b], which the translator maps to c[24] + b * DMSH_PUSH_SIZE (InstEmitAmpere.cs APushBlock); compute also reads block 1 where its
// c0 layout counts it (control +0xaa, in words, right after block 0's +0xa9). The game chooses the blocks: PRAGMATA pushes 16-byte buffer entries (a 64-bit GPU address, then a
// size) or 8-byte handles into blocks 1, 2 and 5 before its dispatches and draws, Cyberpunk 2077 an 8-byte address into block 7, and their shaders load and store through them
#define DMSH_PUSH_BLOCKS 8              // native groups each contain eight 256-byte banks; RT consumes the compute group's full 0x800 bytes
#define DMSH_C0_POINT_SIZE 0x610         // graphics stages: the largest point size, to which GLSLC clamps a shader-written gl_PointSize (Super Mario Odyssey's point sprites)
#define DMSH_C0_SAMPLE_TABLE 0x620       // pixel stage: GLSLC's sample position table, one byte per (pixel of the location grid, sample): x and y in 1/16 pixel, low and high nibble
#define DMSH_C0_SAMPLE_BYTES 16          // bytes of that table
#define DMSH_C0_SAMPLE_INFO 0x630        // pixel stage: the table's index words: sample index mask, log2 of the sample count, grid x mask (also the shift of y), grid y mask (Metroid Prime Remastered)
#define DMSH_C0_BASE_INSTANCE 0x644      // graphics stages: the draw's base instance, which GLSLC adds to Maxwell's instance ID (Pokémon Legends: Z-A's occlusion boxes)

// Binding kinds: the "kind" of each binding in a shader's <key>_b.json, as the build writes it and the host reads it (nvn_refl.m turns each into an NVN_RB_* code, nvn_refl.h)
#define DMSH_KIND_CBUF "cbuf"            // uniform buffer slot reg (c[3 + reg]); fixed = its bytes the shader reads at fixed offsets
#define DMSH_KIND_C1 "c1"                // the shader's own constant segment c[1] (its bytes are the json's c1)
#define DMSH_KIND_DRVCB "drvcb"          // a driver segment, c[bank] (bank 0 or 2): NVN_RB_DRV0 / NVN_RB_DRV2
#define DMSH_KIND_CBSIZE "cbsize"        // the uniform slots' bound sizes, c[DMSH_CBSIZE_BANK]: NVN_RB_CBSIZE
#define DMSH_KIND_TBIAS "tbias"          // the buffer images' element offsets, c[DMSH_TBIAS_BANK]: NVN_RB_TBIAS
#define DMSH_KIND_SBLEN "sblen"          // the bounded storage buffers' lengths, c[DMSH_SBLEN_BANK]: NVN_RB_SBLEN
#define DMSH_KIND_SUPPORT "support"      // the translator's support buffer
#define DMSH_KIND_GEOMETRY "geometry"    // one of the geometry lowering's helper buffers, reg = its index (dmsh_geometry.py HELPERS)
#define DMSH_KIND_SBUF "sbuf"            // storage buffer slot reg, its address in the stage's c0 table; rw = the shader writes it
#define DMSH_KIND_SBUF_UBO "sbuf_ubo"    // a storage buffer whose address the game keeps in its own uniform slot reg at byte off
#define DMSH_KIND_SBUF_PUSH "sbuf_push"  // a storage buffer whose address the game pushed: c[24] (both push blocks, DMSH_PUSH_BLOCKS) at byte off. Both kinds: sbx = its slot in the length table (DMSH_SBLEN_BANK), if bounded
#define DMSH_KIND_UBO_PTR "ubo_ptr"      // compute: uniform slot reg read through its address in c0 (DMSH_C0_CS_UBO)
#define DMSH_KIND_TEX "tex"              // texture slot reg (combined, or DMSH_SEPTEX_SLOT0 + r for a separate texture)
#define DMSH_KIND_TBUF "tbuf"            // a buffer texture in texture slot reg
#define DMSH_KIND_IMG "img"              // image slot reg; atomic = the shader runs image atomics on it
#define DMSH_KIND_SAMP "samp"            // separate sampler slot reg
#define DMSH_KIND_SAMP_TEX "samp_tex"    // the sampler of the combined handle in texture slot reg
#define DMSH_KIND_SAMP_ID "samp_id"      // a sampler ID that is a constant in the shader (reg = the ID)
#define DMSH_KIND_TEX_UBO "tex_ubo"      // bindless: the texture handle is in uniform slot reg at byte off
#define DMSH_KIND_SAMP_UBO "samp_ubo"    // bindless: the sampler handle is in uniform slot reg at byte off
#define DMSH_KIND_IMG_UBO "img_ubo"      // bindless: the image handle is in uniform slot reg at byte off
#define DMSH_KIND_IMG_PUSH "img_push"    // bindless: the image handle is in NVN2 push constants (c[24], DMSH_PUSH_BLOCKS) at byte off
#define DMSH_KIND_TBUF_UBO "tbuf_ubo"    // bindless: the handle of a buffer texture is in uniform slot reg at byte off
#define DMSH_SREG_C2 255                 // a samp_ubo's sreg: its other word, the sampler's, is the driver table's at c2 byte soff, not in a uniform buffer
#define DMSH_KIND_TEX_C2A "tex_c2a"      // an array of c2 handles the shader indexes at run time: element k = the texture whose c2 word lies at off + 8 k
#define DMSH_KIND_SAMP_C2A "samp_c2a"    // the same for samplers
#define DMSH_KIND_TEX_C2D "tex_c2d"      // a dynamic slot array whose handle the translator proved comes only from c2's tables within slots 0..31: element k = slot k
#define DMSH_KIND_SAMP_C2D "samp_c2d"    // the same for samplers
#define DMSH_KIND_TEX_POOL "tex_pool"    // the game's texture pool, indexed by the handle's texture ID (a handle traced to no slot; dmsh_reflect.py pool_arrays): elem = the element type
#define DMSH_KIND_TEX_QUERY "tex_query"  // registered texture view metadata, indexed by the 20-bit texture ID of a dynamic TXQ
#define DMSH_TEX_QUERY_MEMBER "nvn_texture_query"
#define DMSH_KIND_TEX_META "tex_meta"    // registered texture view metadata for one c[2] texture/image slot of an untyped static TXQ
#define DMSH_TEX_META_PREFIX "nvn_texq_"
#define DMSH_TEX_QUERY_WORDS 6           // u32 bound (tex_query only), then per ID or slot: width, height, depth/layers, mip levels, sample count, mipmapped coordinate mask. Last row is all zero.
#define DMSH_KIND_SAMP_POOL "samp_pool"  // the sampler pool, indexed by the handle's sampler ID
#define DMSH_KIND_IMG_POOL "img_pool"    // the image pool, indexed by the handle's image ID (an image handle traced to no slot; dmsh_reflect.py pool_arrays): elem = the element type
#define DMSH_KIND_TEX_HTAB "tex_htab"    // a table the host builds of the handles in uniform slot reg from byte off, element k = the handle at off + 8k (nvn_mtl.m htab_gpu), laid out as a pool: elem = the element type
#define DMSH_KIND_SAMP_HTAB "samp_htab"  // its samplers; soff and sreg as DMSH_KIND_SAMP_UBO's
#define DMSH_KIND_BORDER "border"        // the shader's border colour block (dmsh_rewrite.py border_emu): a mask of the samplers to correct, then each one's factors

#define DMSH_KIND_GMEM_MAP "gmem_map"    // the memory pool table for global memory the translator traced to no storage buffer (an address the shader loaded from memory): the host binds its table (nvn_mtl.m gmem_map)
#define DMSH_KIND_AS "as_slot"           // stage acceleration structure slot reg (nvnCommandBufferBindAccelerationStructure): NVN_RB_AS

// Native RT kernels use their own descriptor arena and scheduler resources;
// these are not ordinary game UBO slots. Handles remain opaque16-byte tokens.
#define DMSH_KIND_RT_SCENE "rt_scene"
#define DMSH_KIND_RT_PARAMETERS "rt_parameters"
#define DMSH_KIND_RT_ERRORS "rt_errors"
#define DMSH_KIND_RT_INSTANCE_SBT "rt_instance_sbt"
#define DMSH_KIND_RT_BANK0 "rt_bank0"
#define DMSH_KIND_RT_BANK3 "rt_bank3"
#define DMSH_KIND_RT_VFT "rt_vft"
#define DMSH_RT_CORE_BYTES 0x140
#define DMSH_RT_DESCRIPTOR_BYTES 0x1430
#define DMSH_RT_DESCRIPTOR_C0_BYTES 0x430
#define DMSH_RT_DESCRIPTOR_HANDLES 0x430
#define DMSH_RT_DESCRIPTOR_PUSH 0xB98
#define DMSH_RT_HANDLE_BYTES 16
#define DMSH_RT_RECORD_ALIGN 32
#define DMSH_RT_LOCAL_BIAS 0x10000
#define DMSH_RT_IMAGE_CLASSES 16
#define DMSH_RT_IMAGE_SLOTS 8
#define DMSH_RT_MEMBERSHIP 24

// Raw global memory: the translator reserves that table as a storage buffer under this constant buffer slot, which no game has (Ryujinx GlobalToStorage.GmemMapCbSlot),
// finds the pool holding an address through a unified 2-level (1 MiB L1 / 4 KiB L2, 128-bit {delta, hi|(map_idx<<48)} leaves) directory appended after the entries (falling back
// to a 4-level 9+9+9+9 radix directory when pool VA span exceeds 1 TiB), and accesses the address plus the pool's delta through a physical storage buffer pointer (or a 16 KiB zero bank on a read miss)
#define DMSH_GMEM_MAP_CB_SLOT 0xFF
#define DMSH_GMEM_MAP_LOG2 14
#define DMSH_GMEM_MAP_ENTRIES 16384      // entries of the table (GlobalToStorage.GmemMapLog2 = 14), sorted by start: entry 0 is empty (start 0, end 0) and unused entries start at ~0
#define DMSH_GMEM_MAP_ENTRY 32           // bytes of an entry: start, end (exclusive) and delta (the pool's Metal GPU address minus its guest address), 64 bits each, then reserved word and byte span if the range fits in one 4 GiB window (0 otherwise)
// Unified raw global memory header appended at word 131072 (entries * 8; nvn_gmem_map.h, nvn_mtl.m gmem_map_ex):
// 12 uint32 words (48 B): [0..1]=zero_bank GPU addr, [2..3]=l1_base (1 MiB-aligned), [4..5]=l1_span (l1_ncells << 20, or 0 on wide-VA radix fallback),
// [6]=l1_word_off, [7..8]=l2_gpu_addr (16 B-aligned), [9]=radix_word_off (0 on normal <=1 TiB L1/L2 path, else L0 root word offset of the 4-level 512-way radix fallback covering 0..256 TiB), [10..11]=reserved
#define DMSH_GMEM_HDR_WORD 131072
#define DMSH_GMEM_HDR_WORDS 12
// Where such a store or atomic lands is known only when the GPU runs it, so each one also sets the bit of its table entry in a write log, reserved under the same slot at offset 1
// (Ryujinx GlobalToStorage.GmemLogCbOffset): a bitmap of the entries of the table bound beside it, bit i in 32-bit word i / 32. The host learns the pools from it
#define DMSH_KIND_GMEM_LOG "gmem_log"    // that write log: the host gives each draw or dispatch its own, cleared (nvn_mtl.m gml_take)
#define DMSH_GMEM_LOG_CB_OFFSET 1
// Reflection-only raw pointer sources: [NVN storage slot, byte offset] on gmem_map's "pointers". Before each binding the host reads these words and admits their actual pools
// to the existing table (nvn_mtl.m gmem_discover). No extra GPU binding or lookup path; unsupported sources keep relying on the table's addressed ranges.
#define DMSH_GPTR_MAX 64

// A pool binding points at a buffer the host keeps (nvn_mtl.m pool_gpu): a 32-bit bound n (the highest index the shader may read), then from DMSH_POOL_HEAD one 8-byte resource ID per ID
#define DMSH_POOL_HEAD 16                // bytes before element 0 of a pool buffer: the bound n, 4 bytes of padding, and the 64-bit GPU address of the read bitmap: bit i in 32-bit word i / 32 is set by a shader that reads texture ID i (dmsh_reflect.py pool_arrays, nvn_mtl.m pool_seen_scan); 0 in a table of a uniform buffer's handles (htab_gpu), whose reads are not marked
#define DMSH_POOL_BIAS 4                 // BUFFER tables: header word containing the byte offset of n+1 u32 element leads after the n+1 resource IDs; 0 for other tables
#define DMSH_POOL_ROW_WORDS 5            // a wrapped 1D fetch binding: bound (low 32 bits), GPU addresses of the 2D table and the float / uint / sint sampled BUFFER tables
#define DMSH_POOL_BUFFER_ABSENT 0xffffffff  // sampled BUFFER table: this ID does not name a compatible buffer texture
#define DMSH_KIND_UNKNOWN "?"            // a binding the build could not place: the host refuses the shader

// Software polygon-offset-before-clamp parameters (dm/gfx/msl/bias_clamp.metal, nvn_mtl.m bc_bind): z_near, z_scale, z_lo, z_hi, units, factor, clamp, r_fixed
#define DMSH_BIAS_BUFFER 27

// The alpha test's state (dm/gfx/tools/dmsh_alpha.py, the _a entry points of the <key>_bx libraries): uint function (NVN_ALPHA_FUNC_*), float reference, at this fragment buffer index (nvn_mtl.m at_bind)
#define DMSH_ALPHA_BUFFER 30             // the fragment argument table's last binding; translated shaders use only buffer 0 there

// NVIDIA's "zero times anything is zero" float blend option, which NVN's driver switches on (SET_BLEND_FLOAT_OPTION; dm/gfx/tools/dmsh_rewrite.py blend_zero): a uint at this fragment buffer
// index, DMSH_BLEND_ZERO_BITS bits per colour output from bit 0: 0 = the output's source colour weight is not known to be zero, 1 = it is zero where the output's alpha is 0 (SRC_ALPHA),
// 2 = where its alpha is 1 (ONE_MINUS_SRC_ALPHA) (nvn_mtl.m bz_bind). A factor of ZERO needs none: Apple's blender leaves that term out (dm/gfx/tests/t_blend_zero.m)
// A second uint after it rounds colour outputs as NVIDIA's colour unit converts them into a normalized or 16-bit float target (dmsh_rewrite.py blend_zero, nvn_mtl.m rop_word):
// DMSH_BLEND_ROUND_BITS bits per colour output from bit 0, DMSH_ROUND_* the target's channel widths; 0 = stored as Apple converts it (blended, 32-bit or packed float, sRGB, signed, another width, or a GPU whose hardware already converts 16-bit float targets toward zero)
#define DMSH_BLEND_BUFFER 28
#define DMSH_BLEND_ZERO_BITS 2
#define DMSH_BLEND_ROUND_BITS 3
#define DMSH_ROUND_8 1                   // 8 bits a channel (255)
#define DMSH_ROUND_16 2                  // 16 bits a channel (65535)
#define DMSH_ROUND_10_2 3                // 10 bits rgb, 2 bits alpha (1023, 3)
#define DMSH_ROUND_F16 4                 // a 16-bit float channel: the float converted toward zero (NVIDIA's rule; iOS/iPadOS GPUs such as M4/A19 Pro round to nearest even)

// Border colours Metal has no sampler state for (it has transparent black, opaque black and opaque white): the build gives each sampler member a shader samples through a twin,
// <member>_w, and the shader a block it reads per sample, r + (twin sample - r) * k when the sampler's bit is set (dmsh_rewrite.py border_emu, nvn_border.h)
#define DMSH_BORDER_SAMPLERS 32          // sampler members one shader corrects (the bits of the block's mask word at byte 0; members past these keep Metal's nearest colour)
#define DMSH_BORDER_RMIN 4               // byte offset of the word whose bits mark min reduction samplers the GPU lacks (dmsh_rewrite.py REDUCE_HELPERS, nvn_mtl.m samp_red_emu); k = {LOD bias, min, max}
#define DMSH_BORDER_RMAX 8               // the same for max reduction
#define DMSH_BORDER_K 0x10               // byte offset of sampler bit i's factors k (a float4) in the block: DMSH_BORDER_K + 16 i
#define DMSH_BORDER_TWIN "_w"            // the suffix of a twin sampler member's name
#define DMSH_BORDER_MEMBER "dm_border"   // the name of the block's member in the argument buffer
// The corrections' function constant (bool, every stage): true turns them off, for a pipeline whose draw or dispatch binds no sampler with a
// twin (nvn_mtl.m border_need, fn_off). The twin samples go, and the registers they kept: Ocarina of Time's 1080p material passes spilled 300-400 bytes a thread with them. Undefined, every sample corrects as its bit says
#define DMSH_BORDER_FC 216
// The blend/ROP fix-up's function constants (uint, pixel shaders with dm_blend0, dmsh_rewrite.py blend_zero): exact per-pipeline bz_word (DMSH_BLEND_ZERO_FC) and rop_word
// (DMSH_BLEND_ROUND_FC) for steady-state pipelines (nvn_mtl.m pso_off / fn_off), so 0/0 compiles dm_blend0 and the DMSH_BLEND_BUFFER load away completely and non-zero words
// constant-fold per output (dropping dead dm_bz, dead dm_f32_to_f16 and unrounded outputs). DMSH_BLEND_FC_DYNAMIC (bit 31 set) or undefined reads runtime dm_blend at
// DMSH_BLEND_BUFFER (pair archives keep DMSH_BLEND_FC_DYNAMIC so one pulling base serves every draw of a shader pair)
#define DMSH_BLEND_ZERO_FC 217
#define DMSH_BLEND_ROUND_FC 221
#define DMSH_BLEND_FC_DYNAMIC 0x80000000
// Software polygon-offset-before-clamp depth-convention function constant (bool, <key>_bd entries in dmsh_side.py): false (default) applies the GL [-1,1]->[0,1] depth remap (VS_DEPTH);
// true keeps NVN ZERO_TO_ONE depth unchanged (nvn_mtl.m FN_OFF_BIAS_Z0). Sharing one entry point across both conventions halves <key>_bd bitcode size.
#define DMSH_BIAS_Z0_FC 222
// Texture-pool read-tracking function constant (bool, shaders with dm_pool_mark, dmsh_reflect.py POOL_MARK): true compiles out the bitmap load and atomic OR when the host does not need
// GPU-side read marks (no budget-deferred, stand-in, or evicted pool entries and outside periodic usage probes). Removing the device atomic restores Apple Silicon TBDR hidden surface removal
// on opaque pool fragments and hardware early-Z rejection on discarding pool fragments, and removes the per-sample bitmap load across all stages (nvn_mtl.m pool_mark_off, FN_OFF_POOL_MARK)
#define DMSH_POOL_MARK_FC 218
// Sized sparse storage fallback function constant (bool, shaders with dmsh_sparse_storage_* helpers, dmsh_rewrite.py sparse_storage_inline): true compiles out the sparse page-table
// fallback when every bounded storage/uniform binding fits inside its direct Metal buffer (nvn_mtl.m sbuf_sparse_need_sh, FN_OFF_SPARSE). False or undefined keeps the sparse fallback.
#define DMSH_SPARSE_OFF_FC 219
// Metal compiler workarounds (dm/gfx/tools/dmsh_metalwa.py): bool, opt-in KosmicKrisp KK_WORKAROUND_3 ballot rewrite (default false). The host (nvn_mtl.m mwa_on)
// and pso_offline.py leave it false by default (issue #3405: enabling KK3 on macOS 26.7.3 / M2 Max corrupted Ocarina of Time) so KK3 shaders stay in offline archives; DM_NVN_METALWA=1 opts in
#define DMSH_MWA_FC 220
// Bounded c[0] storage-buffer length-table elision (bool, shaders whose bounded storage buffers are all c[0] SBUFP / UBOP, dmsh_rewrite.py sb_fits): true compiles out the
// DMSH_SBLEN_BANK length-table tests when every bounded binding fits inside its direct Metal buffer (nvn_mtl.m sb_note, FN_OFF_SB). False or undefined keeps every test.
#define DMSH_SB_FITS_FC 223
// The logic operation's state (dm/gfx/tools/dmsh_logic.py, the _l entry points of the <key>_bx libraries): uint operation (NVN_LOGIC_OP_*), 12 bytes of padding, a uint4 channel mask per colour target, at this fragment buffer index (nvn_mtl.m lo_bind)
#define DMSH_LOGIC_BUFFER 29
// Its function constants: bool, colour target n is attached (the variant reads it only then), at this index + n (nvn_mtl.m lo_fn specializes the entry point per pass's targets)
#define DMSH_LOGIC_FC 200
// The typed-output entry point's function constants (dm/gfx/tools/dmsh_entry.py fs_uint): bool, colour output n goes to an unsigned (DMSH_UINT_FC + n) or a signed (DMSH_SINT_FC + n)
// integer target: main0_u returns that output as the integer vector of the same bits, and as a float where neither is set; bool, the alpha test runs (DMSH_TYPED_ALPHA_FC: its state at
// DMSH_ALPHA_BUFFER, dmsh_alpha.py), the logic operation (DMSH_TYPED_LOGIC_FC: its state at DMSH_LOGIC_BUFFER, the targets it reads by DMSH_LOGIC_FC + n, dmsh_logic.py), dual-source
// blending (DMSH_TYPED_DUAL_FC: colour output 1 returned as [[color(0), index(1)]], outputs 1..7 absent), and depth output (DMSH_TYPED_DEPTH_FC: true keeps [[depth(...)]], false omits
// it so classic MTLDevice pipelines can draw a depth-writing fragment shader into a pass without a depth attachment). nvn_mtl.m typed_fn specializes it per pipeline's targets and state
#define DMSH_UINT_FC 208
#define DMSH_SINT_FC 224
#define DMSH_TYPED_ALPHA_FC 232
#define DMSH_TYPED_LOGIC_FC 233
#define DMSH_TYPED_DUAL_FC 234
#define DMSH_TYPED_DEPTH_FC 235
// Wide-VA (> 1 TiB pool span) 4-level radix fallback function constant (bool, raw global memory shaders with dmsh_raw_find, dmsh_rewrite.py raw_noinline):
// false (default, and when undefined) dead-strips the 4-level radix tree at Metal pipeline compile time so all normal <= 1 TiB games compile only the compact 2-level L1/L2 lookup;
// true enables the 4-level radix fallback when nvn_gmem_plan sets plan.need_radix = 1 (nvn_mtl.m FN_OFF_GMEM_WIDE, g_gmem_need_radix).
#define DMSH_GMEM_WIDE_FC 236
// Compute shared memory past Metal's limit (dm/gfx/tools/dmsh_rewrite.py tg_spill): a kernel whose threadgroup arrays exceed DMSH_TG_MAX bytes takes them from a device buffer at this compute
// buffer index, one slice of the reflection's tg_spill bytes per workgroup, at the workgroup's index in the whole grid (nvn_mtl.m dispatch binds a slice for every workgroup of the dispatch)
#define DMSH_TG_SLOT 30
#define DMSH_TG_MAX 0x8000
// Compute loop containment (#2664): a state at this compute buffer slot holds the submission's GPU abort address (u64) and this kernel's capped loop site
// (atomic u32, initially UINT32_MAX). Only a kernel reaching its own per-function budget records a site; aborting another kernel's loop does not report a cap hit.
#define DMSH_LOOP_SLOT 28
#define DMSH_LOOP_BYTES 16
#define DMSH_LOOP_HIT 8
