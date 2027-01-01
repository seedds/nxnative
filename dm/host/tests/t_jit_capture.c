// nn::jit capture (hle_jit.c, DM_JIT_CAPTURE): two environments, the second most likely at the first one's code memory address, as two runs of a game can be, are two capture
// sessions. Each request's file and its row in the session's spans file carry that session's number, by which dm/tools/jit_capture.py puts the code of one session together.
#include "../hle_jit.c"
#include <dirent.h>
#undef NDEBUG
#include <assert.h>

static module_t g_plugin = {.name = "plugin"}; module_t *g_mod = &g_plugin; int g_nmod = 1;
module_t *nro_find(const uint8_t sha256[32]) { (void)sha256; return &g_plugin; }
void nro_load_alone(module_t *m) { (void)m; }
void nro_unload_alone(module_t *m) { (void)m; }
module_t *module_of(const void *p) { (void)p; return NULL; }
int dm_guest_as_contains(uintptr_t a) { (void)a; return 0; }
const char *dm_jit_serve_dir(void) { return NULL; }
uint8_t *dm_jit_layout_base(void) { return NULL; }
uint64_t now_ns(void) { return 0; }

static uint64_t version(void) { return 1; }
static void configure(uint32_t *flags) { (void)flags; }
static void prepared(jit_config *cfg) { (void)cfg; }
static uint64_t generate(int *ret, jit_range *o0, jit_range *o1, jit_config *cfg, uint64_t cmd, const void *in, size_t in_size, const jit_range *c0, const jit_range *c1, const void *data,
                         size_t data_size, void *out, size_t out_size) {
    (void)cmd; (void)in; (void)in_size; (void)c1; (void)data; (void)data_size; (void)out; (void)out_size;
    *(uint32_t *)(cfg->sys_rx.offset + c0->offset) = 0xd65f03c0; *o0 = (jit_range){c0->offset, 4}; *o1 = (jit_range){0, 0}; *ret = 0; return 0;
}
void *module_sym(module_t *m, const char *name) {
    (void)m;
    if (!strcmp(name, "nnjitpluginGetVersion")) return (void *)version;
    if (!strcmp(name, "nnjitpluginConfigure")) return (void *)configure;
    if (!strcmp(name, "nnjitpluginOnPrepared")) return (void *)prepared;
    return strcmp(name, "nnjitpluginGenerateCode") ? NULL : (void *)generate;
}

// The number in the one <key>.jit in dir (its region jit_run), which is removed
static uint64_t captured_run(const char *dir) {
    DIR *d = opendir(dir); assert(d); uint64_t run = 0; int n = 0;
    for (struct dirent *e; (e = readdir(d));) {
        if (strlen(e->d_name) != 36 || strcmp(e->d_name + 32, ".jit")) continue;
        char p[1100]; snprintf(p, sizeof p, "%s/%s", dir, e->d_name); static uint8_t b[4096]; FILE *f = fopen(p, "rb"); assert(f);
        size_t size = fread(b, 1, sizeof b, f); fclose(f); unlink(p);
        uint8_t *r = memmem(b, size, "jit_run", 8); assert(r); memcpy(&run, r + 16, 8); n++;
    }
    closedir(d); assert(n == 1); return run;
}

int main(void) {
    char dir[] = "/tmp/t_jit_capture.XXXXXX"; assert(mkdtemp(dir)); setenv("DM_JIT_CAPTURE", dir, 1);
    static uint8_t nro[0x80]; memcpy(nro + 0x10, "NRO0", 4); *(uint32_t *)(nro + 0x18) = sizeof nro;
    uint8_t *work = aligned_alloc(2 << 20, 6 << 20); assert(work);
    uint64_t cfg[2] = {2 << 20, 2 << 20}, plug[5] = {(uint64_t)nro, sizeof nro, 0, 0, 2 << 20}, run[2];
    for (uint32_t s = 0; s < 2; s++) {
        void *h; assert(!h_jit_Create(&h, cfg, plug, work, 6 << 20)); jit_env *e = h;
        uint32_t data[2] = {0x80001000 + s, 1}, in[2] = {s, 7}, out[2] = {0}; jit_range c0 = {0x100, 0x1000}, c1 = {0}, o0, o1;
        assert(!h_jit_Generate(&o0, &o1, e, 4, in, sizeof in, &c0, &c1, data, sizeof data, out, sizeof out));
        printf("session %u: code memory %#llx, number %#llx\n", s, (unsigned long long)e->rx, (unsigned long long)e->run);
        run[s] = captured_run(dir); assert(run[s] == e->run);
        char p[1100]; snprintf(p, sizeof p, "%s/spans_%llx.tsv", dir, (unsigned long long)run[s]); FILE *f = fopen(p, "r"); assert(f);
        unsigned long long id, cmd; assert(fscanf(f, "%llx\t%llu\t", &id, &cmd) == 2 && id == run[s] && cmd == 4); fclose(f); unlink(p);
        h_jit_Destroy(e);
    }
    assert(run[0] != run[1]); assert(!rmdir(dir)); free(work);
    puts("t_jit_capture: ok"); return 0;
}
