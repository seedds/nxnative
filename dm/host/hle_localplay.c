// The local play answer table's parser and its answers (localplay.h). Plain C without host headers, so its unit test (tests/t_localplay.c) runs anywhere.
#include "localplay.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef struct { const char *p, *end; char *err; size_t errn; const char *start; } lp_in;

static int fail(lp_in *in, const char *what) {
    if (in->err && in->errn && !in->err[0]) snprintf(in->err, in->errn, "%s at byte %ld", what, (long)(in->p - in->start));
    return -1;
}
static void ws(lp_in *in) { while (in->p < in->end && (*in->p == ' ' || *in->p == '\n' || *in->p == '\r' || *in->p == '\t')) in->p++; }
static int eat(lp_in *in, char c) { ws(in); if (in->p < in->end && *in->p == c) { in->p++; return 1; } return 0; }

static int str(lp_in *in, char **out) {
    if (!eat(in, '"')) return fail(in, "expected a string");
    const char *s = in->p;
    while (in->p < in->end && *in->p != '"') { if (*in->p == '\\') in->p++; in->p++; }
    if (in->p >= in->end) return fail(in, "unterminated string");
    size_t n = (size_t)(in->p - s);
    in->p++;
    if (out) {
        char *d = malloc(n + 1), *w = d;
        for (size_t i = 0; i < n; i++) { if (s[i] == '\\' && i + 1 < n) i++; *w++ = s[i]; }
        *w = 0; *out = d;
    }
    return 0;
}
static int num(lp_in *in, uint64_t *out) {
    ws(in);
    char *e; const char *s = in->p;
    if (in->p < in->end && *in->p == '-') { long long v = strtoll(s, &e, 0); if (e == s) return fail(in, "expected a number"); *out = (uint64_t)v; }
    else { unsigned long long v = strtoull(s, &e, 0); if (e == s) return fail(in, "expected a number"); *out = v; }
    in->p = e; return 0;
}
static int skip(lp_in *in);
static int skip_container(lp_in *in, char open, char close) {
    if (!eat(in, open)) return fail(in, "expected a value");
    if (eat(in, close)) return 0;
    do {
        if (open == '{') { if (str(in, NULL) || !eat(in, ':')) return fail(in, "expected a key"); }
        if (skip(in)) return -1;
    } while (eat(in, ','));
    return eat(in, close) ? 0 : fail(in, "expected , or the end of a list");
}
static int skip(lp_in *in) {
    ws(in);
    if (in->p >= in->end) return fail(in, "unexpected end");
    char c = *in->p;
    if (c == '"') return str(in, NULL);
    if (c == '{') return skip_container(in, '{', '}');
    if (c == '[') return skip_container(in, '[', ']');
    if (!strncmp(in->p, "true", 4)) { in->p += 4; return 0; }
    if (!strncmp(in->p, "false", 5)) { in->p += 5; return 0; }
    if (!strncmp(in->p, "null", 4)) { in->p += 4; return 0; }
    uint64_t v; return num(in, &v);
}

static int shape(const char *s) {
    static const char *const names[] = {"u8", "i32", "u32", "u64", "zero", "uid_id"};
    if (!strcmp(s, "bool")) return LP_OUT_U8;
    for (int i = 0; i < 6; i++) if (!strcmp(s, names[i])) return i;
    return -1;
}

static int out_item(lp_in *in, lp_out *o) {
    memset(o, 0, sizeof *o); o->arg = -1; o->type = -1; o->from = -1;
    if (!eat(in, '{')) return fail(in, "expected an out object");
    if (eat(in, '}')) return fail(in, "empty out object");
    do {
        char *k = NULL; if (str(in, &k) || !eat(in, ':')) { free(k); return fail(in, "expected a key"); }
        int r = 0; uint64_t v = 0;
        if (!strcmp(k, "arg")) { r = num(in, &v); o->arg = (int)v; }
        else if (!strcmp(k, "from")) { r = num(in, &v); o->from = (int)v; }
        else if (!strcmp(k, "value")) { ws(in); if (!strncmp(in->p, "true", 4)) { in->p += 4; o->value = 1; } else if (!strncmp(in->p, "false", 5)) { in->p += 5; o->value = 0; } else r = num(in, &o->value); }
        else if (!strcmp(k, "bytes")) { r = num(in, &v); o->bytes = (uint32_t)v; }
        else if (!strcmp(k, "type")) { char *t = NULL; r = str(in, &t); if (!r) { o->type = shape(t); if (o->type < 0) { free(t); free(k); return fail(in, "unknown out type"); } } free(t); }
        else r = skip(in);
        free(k);
        if (r) return -1;
    } while (eat(in, ','));
    if (!eat(in, '}')) return fail(in, "expected , or } in an out object");
    if (o->arg < 0 || o->arg > 8 || o->type < 0) return fail(in, "an out needs arg 0-8 and type");
    if (o->type == LP_OUT_UID_ID && (o->from < 0 || o->from > 7)) return fail(in, "uid_id needs from 0-7");
    if (o->type == LP_OUT_ZERO && (!o->bytes || o->bytes > 0x10000)) return fail(in, "zero needs bytes 1-65536");
    return 0;
}

static int entry(lp_in *in, lp_entry *e) {
    memset(e, 0, sizeof *e);
    if (!eat(in, '{')) return fail(in, "expected an entry object");
    if (eat(in, '}')) return fail(in, "empty entry");
    do {
        char *k = NULL; if (str(in, &k) || !eat(in, ':')) { free(k); return fail(in, "expected a key"); }
        int r = 0;
        if (!strcmp(k, "symbol")) r = str(in, &e->symbol);
        else if (!strcmp(k, "result")) r = num(in, &e->result);
        else if (!strcmp(k, "modes")) {
            if (!eat(in, '[')) r = fail(in, "modes is a list");
            else if (!eat(in, ']')) {
                do { char *m = NULL; r = str(in, &m); if (r) break; unsigned b = lp_mode_of(m); free(m); if (!b) { r = fail(in, "unknown mode"); break; } e->modes |= b; } while (eat(in, ','));
                if (!r && !eat(in, ']')) r = fail(in, "expected ] after modes");
            }
        } else if (!strcmp(k, "out")) {
            if (!eat(in, '[')) r = fail(in, "out is a list");
            else if (!eat(in, ']')) {
                do { if (e->nout == LP_MAX_OUT) { r = fail(in, "more than 8 outs"); break; } r = out_item(in, &e->out[e->nout]); if (r) break; e->nout++; } while (eat(in, ','));
                if (!r && !eat(in, ']')) r = fail(in, "expected ] after out");
            }
        } else r = skip(in);
        free(k);
        if (r) return -1;
    } while (eat(in, ','));
    if (!eat(in, '}')) return fail(in, "expected , or } in an entry");
    if (!e->symbol || !e->symbol[0]) return fail(in, "an entry needs a symbol");
    if (!e->modes) return fail(in, "an entry needs modes");
    return 0;
}

int lp_parse(const char *text, size_t n, lp_table *t, char *err, size_t errn) {
    memset(t, 0, sizeof *t);
    if (err && errn) err[0] = 0;
    lp_in in = {text, text + n, err, errn, text};
    if (!eat(&in, '{')) return fail(&in, "the table is a JSON object");
    int cap = 0;
    if (!eat(&in, '}')) do {
        char *k = NULL; if (str(&in, &k) || !eat(&in, ':')) { free(k); lp_free(t); return fail(&in, "expected a key"); }
        int r = 0;
        if (!strcmp(k, "version")) { char *v = NULL; r = str(&in, &v); if (!r) snprintf(t->version, sizeof t->version, "%s", v); free(v); }
        else if (!strcmp(k, "entries")) {
            if (!eat(&in, '[')) r = fail(&in, "entries is a list");
            else if (!eat(&in, ']')) {
                do {
                    if (t->count == cap) { cap = cap ? cap * 2 : 16; t->entries = realloc(t->entries, (size_t)cap * sizeof *t->entries); }
                    r = entry(&in, &t->entries[t->count]);
                    if (r) { free(t->entries[t->count].symbol); break; }
                    t->count++;
                } while (eat(&in, ','));
                if (!r && !eat(&in, ']')) r = fail(&in, "expected ] after entries");
            }
        } else if (!strcmp(k, "trace")) {
            t->has_trace = 1;
            if (!eat(&in, '[')) r = fail(&in, "trace is a list of symbol prefixes");
            else if (!eat(&in, ']')) {
                do {
                    char *v = NULL;
                    if ((r = str(&in, &v))) break;
                    if (!v[0] || (v[0] == '-' && !v[1])) { free(v); r = fail(&in, "a trace prefix is empty"); break; }
                    t->trace = realloc(t->trace, (size_t)(t->ntrace + 1) * sizeof *t->trace);
                    t->trace[t->ntrace++] = v;
                } while (eat(&in, ','));
                if (!r && !eat(&in, ']')) r = fail(&in, "expected ] after trace");
            }
        } else r = skip(&in);
        free(k);
        if (r) { lp_free(t); return -1; }
    } while (eat(&in, ','));
    if (!eat(&in, '}')) { lp_free(t); return fail(&in, "expected , or } at the top"); }
    ws(&in);
    if (in.p != in.end) { lp_free(t); return fail(&in, "text after the table"); }
    if (!t->version[0]) { lp_free(t); in.p = in.start; return fail(&in, "the table needs a version"); }
    return 0;
}

static void trace_free(lp_table *t) {
    for (int i = 0; i < t->ntrace; i++) free(t->trace[i]);
    free(t->trace);
    t->trace = NULL; t->ntrace = 0; t->has_trace = 0;
}

void lp_free(lp_table *t) {
    for (int i = 0; i < t->count; i++) free(t->entries[i].symbol);
    free(t->entries);
    t->entries = NULL; t->count = 0;
    trace_free(t);
}

int lp_traced(const lp_table *t, const char *symbol) {
    int in = 0;
    for (int i = 0; i < t->ntrace; i++) {
        const char *p = t->trace[i];
        int drop = p[0] == '-';
        if (strncmp(symbol, p + drop, strlen(p + drop))) continue;
        if (drop) return 0;
        in = 1;
    }
    return in;
}

void lp_merge(lp_table *base, lp_table *over) {
    for (int i = 0; i < over->count; i++) {
        int j = 0;
        while (j < base->count && strcmp(base->entries[j].symbol, over->entries[i].symbol)) j++;
        if (j == base->count) base->entries = realloc(base->entries, (size_t)(base->count + 1) * sizeof *base->entries), base->count++;
        else free(base->entries[j].symbol);
        base->entries[j] = over->entries[i];
    }
    free(over->entries); over->entries = NULL; over->count = 0;
    if (over->has_trace) {
        trace_free(base);
        base->trace = over->trace; base->ntrace = over->ntrace; base->has_trace = 1;
        over->trace = NULL; over->ntrace = 0; over->has_trace = 0;
    }
}

const lp_entry *lp_lookup(const lp_table *t, const char *symbol, unsigned mode) {
    for (int i = 0; t && i < t->count; i++)
        if ((t->entries[i].modes & mode) && !strcmp(t->entries[i].symbol, symbol)) return &t->entries[i];
    return NULL;
}

uint64_t lp_uid_id(const void *uid16) {
    uint64_t a = 0, b = 0;
    if (uid16) { memcpy(&a, uid16, 8); memcpy(&b, (const char *)uid16 + 8, 8); }
    uint64_t v = (a * 0x9e3779b97f4a7c15ull ^ b) ^ 0x6e7832612d726f6dull;
    v ^= v >> 31; v *= 0xbf58476d1ce4e5b9ull; v ^= v >> 29;
    return v ? v : 1;
}

void lp_apply(const lp_entry *e, const uint64_t *args) {
    for (int i = 0; i < e->nout; i++) {
        const lp_out *o = &e->out[i];
        void *p = (void *)(uintptr_t)args[o->arg];
        if (!p) continue;
        switch (o->type) {
            case LP_OUT_U8: { uint8_t v = (uint8_t)o->value; memcpy(p, &v, 1); break; }
            case LP_OUT_I32: case LP_OUT_U32: { uint32_t v = (uint32_t)o->value; memcpy(p, &v, 4); break; }
            case LP_OUT_U64: memcpy(p, &o->value, 8); break;
            case LP_OUT_ZERO: memset(p, 0, o->bytes); break;
            case LP_OUT_UID_ID: { uint64_t v = lp_uid_id((const void *)(uintptr_t)args[o->from]); memcpy(p, &v, 8); break; }
        }
    }
}

unsigned lp_mode_of(const char *m) {
    if (!m || !*m || !strcmp(m, "off")) return LP_MODE_OFF;
    if (!strcmp(m, "lan")) return LP_MODE_LAN;
    if (!strcmp(m, "online")) return LP_MODE_ONLINE;
    if (!strcmp(m, "vlan")) return LP_MODE_VLAN;
    return 0;
}
