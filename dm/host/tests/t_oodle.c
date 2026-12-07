// Oodle tool-mode printf silencing (hle_oodle.c oodle_silence_printf): direct (adrp+add+ldr, adrp+ldr) and GOT-indirected (adrp+ldr+ldr)
// loads before oodlelzcompressors.cpp error sites, helper-function fallback, and fail-closed rejection on disagreeing or out-of-bounds slots.
#include "../hle_oodle.c"
#include <assert.h>
#include <sys/mman.h>

static module_t test_modules[1];
module_t *g_mod = test_modules;
int g_nmod = 1;
void *module_sym(module_t *m, const char *name) { (void)m; (void)name; return NULL; }

// Minimal ARM64 encoders for synthetic .text images
static uint32_t enc_adrp(unsigned rd, uint64_t pc, uint64_t target) {
    int64_t diff = ((int64_t)(target & ~0xFFFull) - (int64_t)(pc & ~0xFFFull)) >> 12;
    uint32_t imm = (uint32_t)diff & 0x1FFFFFu;
    return 0x90000000u | ((imm & 3u) << 29) | (((imm >> 2) & 0x7FFFFu) << 5) | (rd & 31u);
}
static uint32_t enc_add_imm(unsigned rd, unsigned rn, uint32_t imm12) {
    return 0x91000000u | ((imm12 & 0xFFFu) << 10) | ((rn & 31u) << 5) | (rd & 31u);
}
static uint32_t enc_ldr_uimm(unsigned rt, unsigned rn, uint32_t off) {
    assert((off & 7u) == 0);
    return 0xF9400000u | (((off >> 3) & 0xFFFu) << 10) | ((rn & 31u) << 5) | (rt & 31u);
}
static uint32_t enc_cbz(unsigned rt, uint64_t pc, uint64_t target) {
    int64_t rel = ((int64_t)target - (int64_t)pc) >> 2;
    return 0xB4000000u | (((uint32_t)rel & 0x7FFFFu) << 5) | (rt & 31u);
}
static uint32_t enc_movz_w(unsigned rd, uint32_t imm16) {
    return 0x52800000u | ((imm16 & 0xFFFFu) << 5) | (rd & 31u);
}
static uint32_t enc_b(uint64_t pc, uint64_t target) {
    int64_t rel = ((int64_t)target - (int64_t)pc) >> 2;
    return 0x14000000u | ((uint32_t)rel & 0x3FFFFFFu);
}
static void put32(uint8_t *b, uint64_t off, uint32_t v) { memcpy(b + off, &v, 4); }
static void put64(uint8_t *b, uint64_t off, uint64_t v) { memcpy(b + off, &v, 8); }

enum {
    MOD_SIZE = 0x10000,
    TEXT_END = 0x4000,
    RO_OFF   = 0x4000,
    DATA_OFF = 0x8000,
    MOD0_OFF = 0x100,
    EH_OFF   = 0x4100,
    STR_CPP  = 0x4200,
    FN_DEC   = 0x1000,
    FN_HELP  = 0x2000,
    FN_PRTF  = 0x3000,
    GOT_OFF  = 0x8020,
    SLOT_A   = 0x81c8,
    SLOT_B   = 0x8200,
};

static uint8_t *make_mod(module_t *m) {
    uint8_t *b = mmap(NULL, MOD_SIZE, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
    assert(b != MAP_FAILED);
    memset(m, 0, sizeof *m);
    strcpy(m->name, "main");
    m->base = b; m->size = MOD_SIZE; m->guest_size = MOD_SIZE;
    m->text_end = TEXT_END; m->ro_off = RO_OFF; m->data_off = DATA_OFF;
    // MOD0 header at MOD0_OFF with eh_frame_hdr offset
    put32(b, 4, MOD0_OFF);
    memcpy(b + MOD0_OFF, "MOD0", 4);
    put32(b, MOD0_OFF + 16, (uint32_t)(EH_OFF - MOD0_OFF));
    // .eh_frame_hdr: version=1, ptr_enc=udata4(3), fde_cnt_enc=udata4(3), table_enc=udata4(3)
    b[EH_OFF + 0] = 1; b[EH_OFF + 1] = 3; b[EH_OFF + 2] = 3; b[EH_OFF + 3] = 3;
    put32(b, EH_OFF + 4, 0);   // eh_frame_ptr
    put32(b, EH_OFF + 8, 3);   // 3 functions: FN_DEC, FN_HELP, FN_PRTF
    put32(b, EH_OFF + 12, FN_DEC);  put32(b, EH_OFF + 16, 0);
    put32(b, EH_OFF + 20, FN_HELP); put32(b, EH_OFF + 24, 0);
    put32(b, EH_OFF + 28, FN_PRTF); put32(b, EH_OFF + 32, 0);
    // __FILE__ string in .rodata
    strcpy((char *)(b + STR_CPP), "v:\\devel\\projects\\oodle2\\core\\oodlelzcompressors.cpp");
    return b;
}

static void emit_cpp_ref(uint8_t *b, uint64_t pc) {
    put32(b, pc + 0, enc_adrp(1, pc + 0, STR_CPP));
    put32(b, pc + 4, enc_add_imm(1, 1, STR_CPP & 0xFFFu));
}

static void test_direct_adrp_add_ldr(void) {
    module_t m; uint8_t *b = make_mod(&m);
    put64(b, SLOT_A, (uintptr_t)(b + FN_PRTF));
    // Site 1: adrp+add+ldr+cbz immediately before __FILE__
    uint64_t pc = FN_DEC;
    put32(b, pc + 0x00, enc_adrp(8, pc + 0x00, SLOT_A));
    put32(b, pc + 0x04, enc_add_imm(8, 8, SLOT_A & 0xFFFu));
    put32(b, pc + 0x08, enc_ldr_uimm(8, 8, 0));
    put32(b, pc + 0x0c, enc_cbz(8, pc + 0x0c, pc + 0x20));
    emit_cpp_ref(b, pc + 0x10);
    // Site 2: intervening mov w0, #1 between cbz and adrp x1 (as in Yoshi main+0x68f6294)
    pc = FN_DEC + 0x40;
    put32(b, pc + 0x00, enc_adrp(9, pc + 0x00, SLOT_A));
    put32(b, pc + 0x04, enc_add_imm(9, 9, SLOT_A & 0xFFFu));
    put32(b, pc + 0x08, enc_ldr_uimm(9, 9, 0));
    put32(b, pc + 0x0c, enc_cbz(9, pc + 0x0c, pc + 0x24));
    put32(b, pc + 0x10, enc_movz_w(0, 1));
    emit_cpp_ref(b, pc + 0x14);

    assert(oodle_silence_printf(&m, FN_DEC) == 1);
    assert(*(void **)(b + SLOT_A) == NULL);
    munmap(b, MOD_SIZE);
}

static void test_direct_adrp_ldr(void) {
    module_t m; uint8_t *b = make_mod(&m);
    put64(b, SLOT_A, (uintptr_t)(b + FN_PRTF));
    uint64_t pc = FN_DEC;
    put32(b, pc + 0x00, enc_adrp(8, pc + 0x00, SLOT_A));
    put32(b, pc + 0x04, enc_ldr_uimm(8, 8, SLOT_A & 0xFFFu));
    put32(b, pc + 0x08, enc_cbz(8, pc + 0x08, pc + 0x1c));
    emit_cpp_ref(b, pc + 0x0c);

    assert(oodle_silence_printf(&m, FN_DEC) == 1);
    assert(*(void **)(b + SLOT_A) == NULL);
    munmap(b, MOD_SIZE);
}

static void test_got_indirected(void) {
    module_t m; uint8_t *b = make_mod(&m);
    put64(b, GOT_OFF, (uintptr_t)(b + SLOT_A));
    put64(b, SLOT_A, (uintptr_t)(b + FN_PRTF));
    uint64_t pc = FN_DEC;
    put32(b, pc + 0x00, enc_adrp(8, pc + 0x00, GOT_OFF));
    put32(b, pc + 0x04, enc_ldr_uimm(8, 8, GOT_OFF & 0xFFFu));
    put32(b, pc + 0x08, enc_ldr_uimm(8, 8, 0));
    put32(b, pc + 0x0c, enc_cbz(8, pc + 0x0c, pc + 0x20));
    emit_cpp_ref(b, pc + 0x10);

    assert(oodle_silence_printf(&m, FN_DEC) == 1);
    assert(*(void **)(b + SLOT_A) == NULL);
    assert(*(void **)(b + GOT_OFF) == (void *)(b + SLOT_A));   // GOT itself is untouched
    munmap(b, MOD_SIZE);
}

static void test_helper_fallback(void) {
    module_t m; uint8_t *b = make_mod(&m);
    put64(b, SLOT_A, (uintptr_t)(b + FN_PRTF));
    // FN_DEC has no oodlelzcompressors.cpp reference; FN_HELP does
    uint64_t pc = FN_HELP;
    put32(b, pc + 0x00, enc_adrp(8, pc + 0x00, SLOT_A));
    put32(b, pc + 0x04, enc_add_imm(8, 8, SLOT_A & 0xFFFu));
    put32(b, pc + 0x08, enc_ldr_uimm(8, 8, 0));
    put32(b, pc + 0x0c, enc_cbz(8, pc + 0x0c, pc + 0x20));
    emit_cpp_ref(b, pc + 0x10);

    assert(oodle_silence_printf(&m, FN_DEC) == 1);
    assert(*(void **)(b + SLOT_A) == NULL);
    munmap(b, MOD_SIZE);
}

static void test_fail_closed_disagreeing(void) {
    module_t m; uint8_t *b = make_mod(&m);
    put64(b, SLOT_A, (uintptr_t)(b + FN_PRTF));
    put64(b, SLOT_B, (uintptr_t)(b + FN_PRTF));
    uint64_t pc = FN_DEC;
    put32(b, pc + 0x00, enc_adrp(8, pc + 0x00, SLOT_A));
    put32(b, pc + 0x04, enc_add_imm(8, 8, SLOT_A & 0xFFFu));
    put32(b, pc + 0x08, enc_ldr_uimm(8, 8, 0));
    put32(b, pc + 0x0c, enc_cbz(8, pc + 0x0c, pc + 0x20));
    emit_cpp_ref(b, pc + 0x10);

    pc = FN_DEC + 0x40;
    put32(b, pc + 0x00, enc_adrp(8, pc + 0x00, SLOT_B));
    put32(b, pc + 0x04, enc_add_imm(8, 8, SLOT_B & 0xFFFu));
    put32(b, pc + 0x08, enc_ldr_uimm(8, 8, 0));
    put32(b, pc + 0x0c, enc_cbz(8, pc + 0x0c, pc + 0x20));
    emit_cpp_ref(b, pc + 0x10);

    assert(oodle_silence_printf(&m, FN_DEC) == 0);
    assert(*(void **)(b + SLOT_A) == (void *)(b + FN_PRTF));
    assert(*(void **)(b + SLOT_B) == (void *)(b + FN_PRTF));
    munmap(b, MOD_SIZE);
}

static void test_fail_closed_bounds_and_branch(void) {
    module_t m; uint8_t *b = make_mod(&m);
    // Case 1: slot value points outside .text (into .data)
    put64(b, SLOT_A, (uintptr_t)(b + SLOT_B));
    uint64_t pc = FN_DEC;
    put32(b, pc + 0x00, enc_adrp(8, pc + 0x00, SLOT_A));
    put32(b, pc + 0x04, enc_add_imm(8, 8, SLOT_A & 0xFFFu));
    put32(b, pc + 0x08, enc_ldr_uimm(8, 8, 0));
    put32(b, pc + 0x0c, enc_cbz(8, pc + 0x0c, pc + 0x20));
    emit_cpp_ref(b, pc + 0x10);
    assert(oodle_silence_printf(&m, FN_DEC) == 0);
    assert(*(void **)(b + SLOT_A) == (void *)(b + SLOT_B));

    // Case 2: slot in .rodata (not writable data)
    uint64_t ro_slot = RO_OFF + 0x300;
    put64(b, ro_slot, (uintptr_t)(b + FN_PRTF));
    put32(b, pc + 0x00, enc_adrp(8, pc + 0x00, ro_slot));
    put32(b, pc + 0x04, enc_add_imm(8, 8, ro_slot & 0xFFFu));
    assert(oodle_silence_printf(&m, FN_DEC) == 0);
    assert(*(void **)(b + ro_slot) == (void *)(b + FN_PRTF));

    // Case 3: branch between adrp and add prevents matching across basic blocks
    put64(b, SLOT_A, (uintptr_t)(b + FN_PRTF));
    put32(b, pc + 0x00, enc_adrp(8, pc + 0x00, SLOT_A));
    put32(b, pc + 0x04, enc_b(pc + 0x04, pc + 0x40));
    put32(b, pc + 0x08, enc_add_imm(8, 8, SLOT_A & 0xFFFu));
    put32(b, pc + 0x0c, enc_ldr_uimm(8, 8, 0));
    put32(b, pc + 0x10, enc_cbz(8, pc + 0x10, pc + 0x24));
    emit_cpp_ref(b, pc + 0x14);
    assert(oodle_silence_printf(&m, FN_DEC) == 0);
    assert(*(void **)(b + SLOT_A) == (void *)(b + FN_PRTF));
    munmap(b, MOD_SIZE);
}

int main(void) {
    test_direct_adrp_add_ldr();
    test_direct_adrp_ldr();
    test_got_indirected();
    test_helper_fallback();
    test_fail_closed_disagreeing();
    test_fail_closed_bounds_and_branch();
    puts("Oodle printf silencer: direct, merged, GOT, helper fallback and fail-closed checks passed");
}
