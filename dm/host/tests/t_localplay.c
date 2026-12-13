// The local play answer table (localplay.h): parsing, errors, override merge, mode lookup and the answer shapes.
#include "../localplay.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>

static int parse(const char *s, lp_table *t, char *err) { return lp_parse(s, strlen(s), t, err, 128); }

int main(void) {
    char err[128];
    lp_table t, o;
    const char *table =
        "{\"version\": \"t1\", \"note\": [1, {\"x\": null}], \"entries\": ["
        "{\"symbol\": \"A\", \"modes\": [\"vlan\"], \"result\": 0, \"out\": [{\"arg\": 0, \"type\": \"bool\", \"value\": true}], \"why\": \"w\"},"
        "{\"symbol\": \"B\", \"modes\": [\"vlan\", \"lan\"], \"result\": 674, \"out\": [{\"arg\": 1, \"type\": \"i32\", \"value\": -1}, {\"arg\": 2, \"type\": \"zero\", \"bytes\": 4}]},"
        "{\"symbol\": \"C\", \"modes\": [\"vlan\"], \"result\": 0, \"out\": [{\"arg\": 0, \"type\": \"uid_id\", \"from\": 1}, {\"arg\": 2, \"type\": \"u64\", \"value\": 51966}]}"
        "]}";
    assert(parse(table, &t, err) == 0);
    assert(!strcmp(t.version, "t1") && t.count == 3);
    assert(lp_lookup(&t, "A", LP_MODE_VLAN) && !lp_lookup(&t, "A", LP_MODE_OFF));
    assert(lp_lookup(&t, "B", LP_MODE_LAN)->result == 674);

    uint8_t flag = 9; int32_t count = 5; uint32_t buf = 0xffffffff; uint64_t id = 0, other = 0;
    uint64_t args[8] = {(uintptr_t)&flag};
    lp_apply(lp_lookup(&t, "A", LP_MODE_VLAN), args);
    assert(flag == 1);
    uint64_t args_b[8] = {0, (uintptr_t)&count, (uintptr_t)&buf};
    lp_apply(lp_lookup(&t, "B", LP_MODE_VLAN), args_b);
    assert(count == -1 && buf == 0);
    uint8_t uid1[16] = {1, 2, 3}, uid2[16] = {4, 5, 6};
    uint64_t args_c[8] = {(uintptr_t)&id, (uintptr_t)uid1, (uintptr_t)&other};
    lp_apply(lp_lookup(&t, "C", LP_MODE_VLAN), args_c);
    assert(id == lp_uid_id(uid1) && id != lp_uid_id(uid2) && id && other == 51966);

    // arg 8 is x8, where a function returning a large struct writes it.
    lp_table s8;
    assert(!parse("{\"version\": \"s\", \"entries\": [{\"symbol\": \"S\", \"modes\": [\"vlan\"], \"out\": [{\"arg\": 8, \"type\": \"zero\", \"bytes\": 16}]}]}", &s8, err));
    uint64_t indirect[2] = {7, 7};
    uint64_t args_s[9] = {[8] = (uintptr_t)indirect};
    lp_apply(lp_lookup(&s8, "S", LP_MODE_VLAN), args_s);
    assert(!indirect[0] && !indirect[1]);
    lp_free(&s8);

    assert(parse("{\"version\": \"o1\", \"entries\": [{\"symbol\": \"B\", \"modes\": [\"vlan\"], \"result\": 0}, {\"symbol\": \"D\", \"modes\": [\"off\"], \"result\": 1}]}", &o, err) == 0);
    lp_merge(&t, &o);
    assert(t.count == 4 && lp_lookup(&t, "B", LP_MODE_VLAN)->result == 0 && !lp_lookup(&t, "B", LP_MODE_LAN) && lp_lookup(&t, "D", LP_MODE_OFF));
    lp_free(&t);

    const char *bad[] = {
        "{\"entries\": []}",
        "{\"version\": \"x\", \"entries\": [{\"symbol\": \"A\", \"modes\": [\"moon\"], \"result\": 0}]}",
        "{\"version\": \"x\", \"entries\": [{\"symbol\": \"A\", \"modes\": [\"vlan\"], \"out\": [{\"arg\": 0, \"type\": \"struct\"}]}]}",
        "{\"version\": \"x\", \"entries\": [{\"symbol\": \"A\", \"modes\": [\"vlan\"], \"out\": [{\"arg\": 0, \"type\": \"uid_id\"}]}]}",
        "{\"version\": \"x\", \"entries\": [{\"modes\": [\"vlan\"]}]}",
        "{\"version\": \"x\", \"entries\": [",
        "{\"version\": \"x\"} trailing",
        "{\"version\": \"x\", \"trace\": [\"\"]}",
        "{\"version\": \"x\", \"trace\": [\"-\"]}",
        "{\"version\": \"x\", \"trace\": \"_ZN2nn\"}",
        "{\"version\": \"x\", \"entries\": [{\"symbol\": \"A\", \"modes\": [\"vlan\"], \"out\": [{\"arg\": 9, \"type\": \"u8\"}]}]}",
    };
    for (size_t i = 0; i < sizeof bad / sizeof *bad; i++) {
        err[0] = 0;
        assert(parse(bad[i], &t, err) == -1 && err[0] && t.count == 0);
    }
    // The trace list: prefixes in, "-" prefixes out; an override with a list replaces the table's, one without keeps it.
    lp_table base, over, none;
    assert(!parse("{\"version\": \"b\", \"trace\": [\"_ZN2nn\", \"-_ZN2nn2os\"]}", &base, err));
    assert(base.has_trace && base.ntrace == 2);
    assert(lp_traced(&base, "_ZN2nn3ldn10InitializeEv"));
    assert(!lp_traced(&base, "_ZN2nn2os9LockMutexEPNS0_9MutexTypeE"));
    assert(!lp_traced(&base, "_ZNK2nn7account3UidcvbEv"));
    assert(!parse("{\"version\": \"n\", \"entries\": []}", &none, err));
    lp_merge(&base, &none);
    assert(base.has_trace && base.ntrace == 2);
    assert(!parse("{\"version\": \"o\", \"trace\": [\"_ZN2nn3hid\"]}", &over, err));
    lp_merge(&base, &over);
    assert(base.ntrace == 1 && lp_traced(&base, "_ZN2nn3hid6GetNpadStateEv") && !lp_traced(&base, "_ZN2nn3ldn10InitializeEv"));
    lp_free(&base); lp_free(&over); lp_free(&none);
    // What counts as a failed Result for the "unanswered" report.
    assert(lp_failed_result("_ZN2nn7friends13GetFriendListEv", 0x2a2));
    assert(!lp_failed_result("_ZN2nn3ldn8GetStateEv", 4));
    assert(!lp_failed_result("_ZN2nn6socket6SocketEiii", 0x40));
    assert(!lp_failed_result("_ZN2nn6socket6SocketEiii", 0x201));
    assert(!lp_failed_result("_ZN2nn6socket12GetLastErrorEv", 0xb));
    assert(lp_failed_result("_ZN2nn6socket10InitializeEPvmmi", 0x2a2));
    assert(!lp_failed_result("_ZN2nn4nifm10InitializeEv", 0));
    assert(!lp_failed_result("_ZN2nn4nifm10InitializeEv", 1));
    assert(!lp_failed_result("_ZN2nn4nifm10InitializeEv", 0xffffffffu));
    printf("localplay table: ok\n");
    return 0;
}
