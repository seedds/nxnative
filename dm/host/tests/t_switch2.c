// Switch 2 controllers over Bluetooth LE (switch2_proto.h): reports and replies recorded from a left and a right Joy-Con 2 (macOS 27), command framing, the advertisement,
// stick calibration, and how one or two controllers make a pad
#include <stdio.h>
#include <stdlib.h>
#include "../switch2_proto.h"

static int checks, fails;
#define CHECK(c) do { checks++; if (!(c)) { fails++; printf("FAIL %s:%d %s\n", __FILE__, __LINE__, #c); } } while (0)

static size_t unhex(const char *h, uint8_t *out) { size_t n = 0; for (; h[0] && h[1]; h += 2) { unsigned v; sscanf(h, "%2x", &v); out[n++] = (uint8_t)v; } return n; }

int main(void) {
    uint8_t b[128]; size_t n; s2_report r = {0};
    // The first report of the left Joy-Con (stick at rest; nothing pressed)
    n = unhex("b3240000000000e0ff0f14d882fff77f000000000000000000edff12ffd6fda70d0015080000000000012ee30200fdff000000000000000000000000000000", b);
    CHECK(n == 63 && s2_report_parse(b, n, &r));
    CHECK(r.buttons == 0xE0000000u && r.lx == 2068 && r.ly == 2093 && r.rx == 2047 && r.ry == 2047 && r.battery_mv == s2_u16(b + 0x1F) && r.battery_mv > 3000 && r.battery_mv < 4400);
    CHECK(!s2_report_parse(b, 0x3B, &r) && !s2_report_parse(b, 0x60, &r) && !s2_report_parse(NULL, 63, &r));
    // The left Joy-Con with the d-pad's Down pressed, the right Joy-Con with A pressed
    n = unhex("48520000000001e0ff0f13e882fff77f000000000000000000b1ff5bfef1fda70d00110800000000000116a9b300fdff8d005d0aef0bf0ffefffe7ff000000", b);
    CHECK(s2_report_parse(b, n, &r) && (r.buttons & S2_DOWN) && !(r.buttons & S2_UP));
    CHECK(r.raw[0] == s2_s16(b + 0x30) && r.raw[5] == s2_s16(b + 0x3A));
    CHECK(r.clock_ms == 0x5248u);   // the first four bytes: the controller's clock in milliseconds

    // The factory gyro offset: a right Joy-Con 2's block (temperature 26.3, offset in rad/s), in counts at the block's own 0.070 degrees per second per count
    {
        uint8_t cal[16]; unhex("8882d24154afec3a4d5abbbce3ccfcbb", cal);
        float off[3] = {0};
        CHECK(s2_gyro_cal_parse(cal, 16, off) && fabsf(off[0] - 1.48f) < 0.05f && fabsf(off[1] + 18.72f) < 0.05f && fabsf(off[2] + 6.31f) < 0.05f);
        CHECK(!s2_gyro_cal_parse(cal, 15, off) && !s2_gyro_cal_parse(NULL, 16, off));
        uint8_t bad[16]; memcpy(bad, cal, 16); memset(bad + 4, 0xff, 4); CHECK(!s2_gyro_cal_parse(bad, 16, off));   // a NaN
        float big[4] = {25.f, 0.1f, 0.f, 0.f}; CHECK(!s2_gyro_cal_parse((const uint8_t *)big, 16, off));       // 5.7 degrees per second: not an offset
        CHECK(s2_gyro_cal_usable(0x2066) && !s2_gyro_cal_usable(0x2067) && !s2_gyro_cal_usable(0x2069));   // the right Joy-Con 2's only, for now
    }
    // The measured gyro scale: a 90 degree tilt at the measured 0.0607 degrees per second per count is 90 degrees, not the 104 the nominal 0.070 gave
    CHECK(fabsf(S2_GYRO_DPS - 0.0607f) < 1e-6f && fabsf(90.f / S2_GYRO_DPS * 0.070f - 103.8f) < 0.2f);

    // Sample times from the controller's clock
    {
        s2_clock c = {0}; unsigned lost = 9; const uint64_t ms = 1000000ull, base = 5000000000ull;
        CHECK(s2_clock_sample(&c, 1000, base, &lost) == base && lost == 0);   // the first report: its arrival
        // a burst: three reports arrive within 1 ms but were sampled 30 ms apart
        uint64_t t1 = s2_clock_sample(&c, 1030, base + 61 * ms, &lost), t2 = s2_clock_sample(&c, 1060, base + 61 * ms + 300000, &lost), t3 = s2_clock_sample(&c, 1090, base + 62 * ms, &lost);
#define NEAR_MS(a, b) ((a) + 200000 > (b) && (b) + 200000 > (a))   // within 0.2 ms: the anchor rises 1 ms a second
        CHECK(NEAR_MS(t1, base + 30 * ms) && NEAR_MS(t2, base + 60 * ms) && t3 == base + 62 * ms);   // 30 ms apart until the arrival caps it (never in the future)
        // a 90 ms step: two reports lost, the gap kept; the second report in a row earlier than the anchor (-28 ms, then -20) moves it, to the later of the two
        uint64_t t4 = s2_clock_sample(&c, 1180, base + 160 * ms, &lost); CHECK(t4 == base + 160 * ms && lost == 2);
        uint64_t same = s2_clock_sample(&c, 1180, base + 161 * ms, &lost); CHECK(same > t4 && same < t4 + ms);   // the same millisecond: still after it
        CHECK(s2_clock_sample(&c, 1210, base + 400 * ms, &lost) == base + 340 * ms);   // arriving late: held to 60 ms behind the arrival
        CHECK(s2_clock_sample(&c, 9000, base + 9000 * ms, &lost) == base + 9000 * ms && lost == 0);   // seconds of silence: starts over at the arrival
        CHECK(s2_clock_sample(&c, 100, base + 9030 * ms, &lost) == base + 9030 * ms);   // the clock went back: starts over too
        // A low-latency link (15 ms): a 30 ms step is one report lost, 45 ms two. Under the old fixed 30 ms both counted as none or one
        s2_clock f = {0};
        CHECK(s2_clock_interval(&f) == 30 && s2_clock_reports(&f, 1000) == 33);   // before the first step: the default interval
        s2_clock_sample(&f, 2000, base, &lost); s2_clock_sample(&f, 2015, base + 15 * ms, &lost);
        CHECK(lost == 0 && s2_clock_interval(&f) == 15 && s2_clock_reports(&f, 1000) == 66);
        s2_clock_sample(&f, 2045, base + 45 * ms, &lost); CHECK(lost == 1);
        s2_clock_sample(&f, 2090, base + 90 * ms, &lost); CHECK(lost == 2);
        s2_clock_sample(&f, 2093, base + 93 * ms, &lost); CHECK(lost == 0 && s2_clock_interval(&f) == 15);   // a step under S2_CLOCK_MIN_MS is not an interval
        // A single short outlier (e.g. during a link-parameter update) or occasional host-clock bursts (side reports) do not drag the interval down
        { s2_clock b = {0}; uint32_t bt = 1000; s2_clock_sample(&b, bt, base, &lost);
          const uint32_t bs[16] = {30, 30, 30, 7, 30, 30, 6, 30, 30, 30, 8, 30, 30, 30, 30, 30};
          for (int i = 0; i < 16; i++) { bt += bs[i]; s2_clock_sample(&b, bt, base + (bt - 1000) * ms, &lost); }
          CHECK(s2_clock_interval(&b) == 30 && s2_clock_reports(&b, 1000) == 33);
          // Connecting at 30 ms then moving to 15 ms: follows within a window
          for (unsigned i = 0; i < S2_CLOCK_WINDOW; i++) { bt += 15; s2_clock_sample(&b, bt, base + (bt - 1000) * ms, &lost); }
          CHECK(s2_clock_interval(&b) == 15 && s2_clock_reports(&b, 1000) == 66); }
        // The host moves the link back to 30 ms: within a window the interval follows, and a 30 ms step is no longer a loss
        for (unsigned i = 1; i <= S2_CLOCK_WINDOW; i++) s2_clock_sample(&f, 2093 + 30 * i, base + (93 + 30 * i) * ms, &lost);
        CHECK(s2_clock_interval(&f) == 30 && lost == 0);
        // The controller's clock jitters by a millisecond: neither a long step nor a short one is a loss; a doubled step still is
        s2_clock j = {0}; const uint32_t steps[] = {15, 16, 14, 15, 16, 15};
        uint32_t at = 3000; s2_clock_sample(&j, at, base, &lost); unsigned jl = 0;
        for (int i = 0; i < 6; i++) { at += steps[i]; s2_clock_sample(&j, at, base + (at - 3000) * ms, &lost); jl += lost; }
        CHECK(jl == 0 && s2_clock_interval(&j) == 15);
        at += 30; s2_clock_sample(&j, at, base + (at - 3000) * ms, &lost); CHECK(lost == 1);
        // steady reports with jittered arrivals integrate a constant rotation exactly: 34 reports of 30 ms at 100 counts
        s2_clock d = {0}; uint64_t prev = 0; double deg = 0;
        for (int i = 0; i < 34; i++) {
            uint64_t arr = base + (uint64_t)i * 30 * ms + (uint64_t)((i * 7919) % 25) * ms;   // 0..24 ms late
            uint64_t t = s2_clock_sample(&d, 2000 + 30 * (unsigned)i, arr, NULL);
            if (prev) deg += 100 * S2_GYRO_DPS * (double)(t - prev) / 1e9;
            prev = t;
        }
        CHECK(fabs(deg - 100 * S2_GYRO_DPS * 0.99) < 0.06 * 100 * S2_GYRO_DPS);   // 33 intervals of 30 ms: 0.99 s of rotation, the arrival jitter mostly gone
        // the anchor is a report with about the least latency, not the first: a first report 20 ms late, then reports 2..12 ms late, sample at the low end of their latency
        s2_clock e = {0}; uint64_t worst = 0;
        for (int i = 0; i < 100; i++) {
            uint64_t sent = base + (uint64_t)i * 30 * ms, arr = sent + (i ? 2 * ms + (uint64_t)((i * 7919) % 11) * ms : 20 * ms);
            uint64_t t = s2_clock_sample(&e, 3000 + 30 * (unsigned)i, arr, NULL);
            if (i > 10 && t - sent > worst) worst = t - sent;
        }
        CHECK(worst >= 2 * ms && worst < 8 * ms);   // two quick reports in a row set it: under 8 ms of the 2..12, far from the first report's 20
        // a controller clock 500 ppm slow (its 30 ms are 30.015 of the host's) for a minute: the anchor follows, the samples stay near their arrival instead of drifting to 60 ms
        s2_clock g = {0}; uint64_t lag_max = 0;
        for (int i = 0; i < 2000; i++) {
            uint64_t sent = base + (uint64_t)i * 30015000ull, arr = sent + 2 * ms + (uint64_t)((i * 7919) % 6) * ms;
            uint64_t t = s2_clock_sample(&g, 3000 + 30 * (unsigned)i, arr, NULL);
            if (i > 100 && arr - t > lag_max) lag_max = arr - t;
        }
        CHECK(lag_max < 8 * ms);   // the arrival jitter (up to 5 ms) and the anchor's rise, not the drift (30 ms over the minute)
        // one report with an unusually short latency (1 ms, the others 5 ms) does not move the anchor: the samples after it stay 5 ms before their arrival
        s2_clock o = {0}; int moved = 0; uint64_t sp_min = ~0ull, prev_o = 0;
        for (int i = 0; i < 200; i++) {
            uint64_t sent = base + (uint64_t)i * 30 * ms, arr = sent + (i == 100 ? 1 : 5) * ms;
            uint64_t t = s2_clock_sample(&o, 3000 + 30 * (unsigned)i, arr, NULL);
            if (i > 100 && (t > arr || arr - t > 100000)) moved++;   // within 0.1 ms of the arrival (the 1 ms a second rise, re-pinned by each report)
            if (prev_o && t - prev_o < sp_min) sp_min = t - prev_o;
            prev_o = t;
        }
        CHECK(!moved && sp_min >= 26 * ms);   // and the early one itself only takes its arrival (26 ms after the last), no sample microseconds apart
        // a controller clock 1000 ppm fast (its 30 ms are 29.97 of the host's), arrivals 2..7 ms late: the times step evenly, not each one its own arrival
        s2_clock fc = {0}; unsigned uneven = 0; uint64_t prev_f = 0;
        for (int i = 0; i < 2000; i++) {
            uint64_t sent = base + (uint64_t)i * 29970000ull, arr = sent + 2 * ms + (uint64_t)((i * 7919) % 6) * ms;
            uint64_t t = s2_clock_sample(&fc, 3000 + 30 * (unsigned)i, arr, NULL);
            if (i > 100 && (t - prev_f < 27 * ms || t - prev_f > 33 * ms)) uneven++;
            prev_f = t;
        }
        CHECK(uneven < 100);   // under 5% of the steps more than 3 ms off 30
        // connecting: a first burst read with the first report's anchor (three reports at once, 60 ms late), then 2 ms reports: only that burst's samples crowd
        s2_clock cb = {0}; unsigned crowded = 0; uint64_t prev_b = 0;
        for (int i = 0; i < 50; i++) {
            uint64_t sent = base + (uint64_t)i * 30 * ms, arr = i < 3 ? base + 62 * ms : sent + 2 * ms;
            uint64_t t = s2_clock_sample(&cb, 3000 + 30 * (unsigned)i, arr, NULL);
            if (prev_b && t - prev_b < 15 * ms) crowded++;
            prev_b = t;
        }
        CHECK(crowded <= 3);
    }
    n = unhex("722e0000080000e0ff0ffff77ff2a77d000000000000000000a000160002ff880d002608000000000001af628a00fdff000000000000000000000000000000", b);
    CHECK(s2_report_parse(b, n, &r) && r.buttons == (0xE0000000u | S2_A) && r.rx == 2034 && r.ry == 2010 && r.lx == 2047 && r.ly == 2047);

    // Command frames
    uint8_t f[64], p[8];
    s2_memory_payload(p, 0x40, S2_ADDR_INFO);
    CHECK(p[0] == 0x40 && p[1] == 0x7E && p[4] == 0x00 && p[5] == 0x30 && p[6] == 0x01 && p[7] == 0);
    CHECK(s2_command(f, sizeof f, S2_CMD_MEMORY, S2_SUB_MEMORY_READ, p, 8) == 16 && f[0] == 0x02 && f[1] == 0x91 && f[2] == 0x01 && f[3] == 0x04 && f[5] == 8 && f[8] == 0x40);
    CHECK(s2_command(f, 7, 1, 1, NULL, 0) == 0 && s2_command(f, 8, 1, 1, NULL, 0) == 8);
    uint8_t rep[] = {0x0c, 0x01, 0x01, 0x04, 0x10, 0x78, 0, 0, 0, 0, 0, 0};
    CHECK(s2_reply_is(rep, sizeof rep, 0x0c) && !s2_reply_is(rep, sizeof rep, 0x09) && !s2_reply_is(rep, 7, 0x0c));
    rep[1] = 3; CHECK(!s2_reply_is(rep, sizeof rep, 0x0c));

    // Advertisements as captured: payload after the company id 0x0553; pairing mode (no host)
    s2_advert a = {0};
    n = unhex("0100037e0566200001000000000000000f00000000000000", b);
    CHECK(s2_advert_parse(b, n, &a) && a.vid == 0x057E && a.pid == S2_PID_JOYCON_R && a.pairing);
    n = unhex("0100037e0567200001000000000000000f00000000000000", b);
    CHECK(s2_advert_parse(b, n, &a) && a.pid == S2_PID_JOYCON_L);
    b[12] = 0x42; CHECK(s2_advert_parse(b, n, &a) && !a.pairing);   // a reconnect host
    b[3] = 0x7f; CHECK(!s2_advert_parse(b, n, &a));
    CHECK(!s2_advert_parse(b, 15, &a));

    // What the host does with them. This Mac's address c8:89:f3:b1:20:2f, little endian, as the right Joy-Con's wake advertisement carried it after bonding (2026-11-05)
    const uint8_t mac[6] = {0x2f, 0x20, 0xb1, 0xf3, 0x89, 0xc8}, other[6] = {0x11, 0x22, 0x33, 0x44, 0x55, 0x66};
    n = unhex("0100037e0566200001002f20b1f389c80f00000000000000", b);
    CHECK(s2_advert_parse(b, n, &a) && !a.pairing && !memcmp(a.host, mac, 6));
    CHECK(s2_advert_use(&a, mac) == S2_ADV_WAKE);
    CHECK(s2_advert_use(&a, other) == S2_ADV_IGNORE);   // woken for another host (a Switch 2 nearby): left alone
    CHECK(s2_advert_use(&a, NULL) == S2_ADV_IGNORE);    // this host's address unknown: a wake can be nobody's but its own host's
    n = unhex("0100037e0566200001000000000000000f00000000000000", b);
    CHECK(s2_advert_parse(b, n, &a) && a.pairing && s2_advert_use(&a, mac) == S2_ADV_PAIR && s2_advert_use(&a, NULL) == S2_ADV_TAKE);   // Sync held

    // Bonding: the host address command (0x00, 0x02, the address twice) and a key (0x00, then 16 bytes), framed as sent
    uint8_t hp[S2_PAIR_HOST_LEN], kp[S2_PAIR_KEY_LEN], key[16];
    for (int i = 0; i < 16; i++) key[i] = (uint8_t)(0xA0 + i);
    s2_pair_host_payload(hp, mac); s2_pair_key_payload(kp, key);
    n = unhex("1591010100" "0e0000" "00022f20b1f389c82f20b1f389c8", b);
    CHECK(s2_command(f, sizeof f, S2_CMD_PAIR, S2_SUB_PAIR_HOST, hp, sizeof hp) == n && !memcmp(f, b, n));
    CHECK(kp[0] == 0 && kp[1] == 0xA0 && kp[16] == 0xAF);
    CHECK(s2_command(f, sizeof f, S2_CMD_PAIR, S2_SUB_PAIR_KEY1, kp, sizeof kp) == 8 + 17 && f[3] == 0x04 && f[5] == 17);
    uint8_t done_rep[] = {0x15, 0x01, 0x01, 0x03, 0x10, 0x78, 0x00, 0x00, 0x01};   // the controller's answer to the last step, as recorded
    CHECK(s2_reply_is(done_rep, sizeof done_rep, S2_CMD_PAIR));

    // The info block of the right Joy-Con (after the reply's 16 header bytes): serial at 2, ids at 18 and 20
    uint16_t vid, pid; char serial[15];
    n = unhex("0100484357353130303432333437323400007e0566200108023232", b);
    CHECK(s2_info_parse(b, n, &vid, &pid, serial) && vid == 0x057E && pid == S2_PID_JOYCON_R && !strncmp(serial, "HCW", 3) && strlen(serial) == 14);
    CHECK(!s2_info_parse(b, 10, &vid, &pid, serial));

    // Calibration of the right Joy-Con (factory, first slot): centre 2095, 1999; travel 1175, 1225 up and 1181, 1129 down
    s2_cal c; n = unhex("2ff87c97944c9d9446ffff", b);
    CHECK(!s2_cal_blank(b, n) && s2_cal_parse(b, n, &c) && c.cx == 2095 && c.cy == 1999 && c.maxx == 1175 && c.maxy == 1225 && c.minx == 1181 && c.miny == 1129);
    float x, y;
    s2_cal_apply(&c, 3270, 1999, &x, &y); CHECK(x == 1.f && y == 0.f);
    s2_cal_apply(&c, 2095 + 20, 1999 - 20, &x, &y); CHECK(x == 0.f && y == 0.f);       // inside the dead zone
    s2_cal_apply(&c, 2095 - 1181, 1999 + 2000, &x, &y); CHECK(x == -1.f && y == 1.f);   // past the travel clamps
    s2_cal_apply(NULL, 2048, 2048, &x, &y); CHECK(x == 0.f && y == 0.f);
    s2_cal blank; n = unhex("ffffffffffffffffffffff", b); s2_cal_default(&blank);
    CHECK(s2_cal_blank(b, n) && !s2_cal_parse(b, n, &blank) && !blank.valid);
    s2_cal_apply(&blank, 2048 + 1200, 2048, &x, &y); CHECK(x == 1.f);   // an uncalibrated stick uses the typical travel

    // The dead zone (issue #2245). A stick of 1200 counts each way with no dead zone of its own takes S2_DEAD_SHARE, 120 counts. With 40 counts per axis and no scale (before),
    // 41 counts read 41 / 1200 = 3.4 % and a Pro Controller 2's right stick at rest 60 counts off its centre read 5 %; now both read 0, and the output grows from 0 past the edge
    { s2_cal r = {2048, 2048, 1200, 1200, 1200, 1200, 1, 0};
      s2_cal_apply(&r, 2048 + 41, 2048, &x, &y); CHECK(x == 0.f && y == 0.f);
      s2_cal_apply(&r, 2048 + 60, 2048 - 60, &x, &y); CHECK(x == 0.f && y == 0.f);   // 85 counts from the centre, inside the round dead zone
      s2_cal_apply(&r, 2048 + 121, 2048, &x, &y); CHECK(x > 0.f && x < 0.002f && y == 0.f);
      s2_cal_apply(&r, 2048 + 600, 2048, &x, &y); CHECK(fabsf(x - 0.4f / 0.9f) < 1e-5f);
      s2_cal_apply(&r, 2048 + 200, 2048 + 60, &x, &y); CHECK(x > 0.f && y > 0.f && fabsf(y / x - 0.3f) < 1e-4f);   // round: the small y stays, in proportion (a dead zone per axis zeroed it)
      s2_cal_apply(&r, 2048 - 1200, 2048 + 1200, &x, &y); CHECK(x == -1.f && y == 1.f); }   // a corner still reaches full x and y

    // Stick parameters: a Pro Controller 2's first factory block (ndeadly/switch2_controller_research, memory_layout.md 0x13080 and its calibration at 0x130A8): dead zone 160 counts,
    // 10.3 % of its travel of 1510 to 1594, its own
    n = unhex("01add99a555665a0000aa0000ae2200ee2200e9aadd99aadd90aa5500aa5502ff6622ff6620affff" "b36783" "2e665e" "3a065f", b);
    CHECK(n == S2_STICK_BLOCK && s2_params_dead(b, n) == 160.f);
    CHECK(s2_cal_from_flash(b, n, NULL, 0, &c) == 1 && c.cx == 1971 && c.cy == 2102 && c.maxx == 1582 && c.maxy == 1510 && c.minx == 1594 && c.miny == 1520 && c.dead == 160.f);
    CHECK(fabsf(s2_cal_dead_own(&c) - 160.f / 1551.5f) < 1e-5f && s2_cal_dead_share(&c) == s2_cal_dead_own(&c));
    s2_cal_apply(&c, 1971 + 150, 2102, &x, &y); CHECK(x == 0.f);   // 150 counts: inside its 160
    s2_cal_apply(&c, 1971 + 170, 2102, &x, &y); CHECK(x > 0.f);
    // A user calibration (magic skipped) replaces the centre and travel and keeps the dead zone; a blank one leaves the factory's
    { uint8_t u[16]; size_t un = unhex("2ff87c97944c9d9446ffff", u);
      CHECK(s2_cal_from_flash(b, n, u, un, &c) == 2 && c.cx == 2095 && c.maxx == 1175 && c.dead == 160.f);
      un = unhex("ffffffffffffffffffffff", u);
      CHECK(s2_cal_from_flash(b, n, u, un, &c) == 1 && c.cx == 1971 && c.dead == 160.f); }
    // A Joy-Con 2's (GP2040-CE, Switch2ProDescriptors.h, the left Joy-Con's 0x13080): 147 counts, 12.2 % of its travel
    n = unhex("02accaaa533555933009933009d2200dd2200dccacd9ccacd9d4422dd4422d8ff4488ff4480fffff" "fd2785" "a6444a" "ba644c", b);
    CHECK(n == S2_STICK_BLOCK && s2_cal_from_flash(b, n, NULL, 0, &c) == 1 && c.dead == 147.f && s2_cal_dead_own(&c) > 0.12f && s2_cal_dead_own(&c) < 0.125f);
    // No block, a blank one, or a value no dead zone could be: the default share
    CHECK(s2_cal_from_flash(NULL, 0, NULL, 0, &c) == 0 && c.dead == 0 && !c.valid && s2_cal_dead_share(&c) == S2_DEAD_SHARE);
    memset(b, 0xFF, S2_STICK_BLOCK); CHECK(s2_params_dead(b, S2_STICK_BLOCK) == 0.f && s2_cal_from_flash(b, S2_STICK_BLOCK, NULL, 0, &c) == 0);
    { s2_cal r = {2048, 2048, 1200, 1200, 1200, 1200, 1, 20}; CHECK(s2_cal_dead_own(&r) == 0 && s2_cal_dead_share(&r) == S2_DEAD_SHARE);   // 1.7 %
      r.dead = 600; CHECK(s2_cal_dead_own(&r) == 0 && s2_cal_dead_share(&r) == S2_DEAD_SHARE); }                                      // 50 %

    // Stick centre override and rest-centre auto-calibration (DM_SW2_STICK_CENTER_L / _R)
    { s2_stick_center cfg = {S2_CENTER_RAW, 1111, 2222};
      CHECK(s2_stick_center_parse("auto", &cfg) && cfg.mode == S2_CENTER_AUTO);
      CHECK(s2_stick_center_parse("AUTO", &cfg) && cfg.mode == S2_CENTER_AUTO);
      CHECK(s2_stick_center_parse("0.007,0.057", &cfg) && cfg.mode == S2_CENTER_OFFSET && fabsf(cfg.x - 0.007f) < 1e-6f && fabsf(cfg.y - 0.057f) < 1e-6f);
      CHECK(s2_stick_center_parse("-0.5,0.5", &cfg) && cfg.mode == S2_CENTER_OFFSET && cfg.x == -0.5f && cfg.y == 0.5f);
      CHECK(s2_stick_center_parse("0,0", &cfg) && cfg.mode == S2_CENTER_OFFSET && cfg.x == 0.f && cfg.y == 0.f);
      CHECK(s2_stick_center_parse("1968.8,2200.7", &cfg) && cfg.mode == S2_CENTER_RAW && fabsf(cfg.x - 1968.8f) < 1e-3f && fabsf(cfg.y - 2200.7f) < 1e-3f);
      CHECK(s2_stick_center_parse("500,3595", &cfg) && cfg.mode == S2_CENTER_RAW);
      // Invalid inputs fail without clobbering *cfg
      s2_stick_center saved = cfg;
      CHECK(!s2_stick_center_parse(NULL, &cfg) && !s2_stick_center_parse("", &cfg) && !s2_stick_center_parse("auto ", &cfg));
      CHECK(!s2_stick_center_parse(" 0.1,0.2", &cfg) && !s2_stick_center_parse("0.1, 0.2", &cfg) && !s2_stick_center_parse("0.1,0.2x", &cfg));
      CHECK(!s2_stick_center_parse("0.1,0.2,0.3", &cfg) && !s2_stick_center_parse("1,1", &cfg) && !s2_stick_center_parse("2000,0.1", &cfg));
      CHECK(!s2_stick_center_parse("499,2048", &cfg) && !s2_stick_center_parse("3596,2048", &cfg) && !s2_stick_center_parse("nan,0", &cfg) && !s2_stick_center_parse("inf,0", &cfg));
      CHECK(cfg.mode == saved.mode && cfg.x == saved.x && cfg.y == saved.y);

      // Recentering keeps physical full-deflection endpoints and the stick's own dead zone intact (Pro Controller 2: factory 1950,2106 -> rest 1969,2201)
      s2_cal rc = {1950, 2106, 1580, 1510, 1590, 1520, 1, 160};
      float dead_before = s2_cal_dead_own(&rc);
      s2_stick_center raw_cfg = {S2_CENTER_RAW, 1969.f, 2201.f};
      CHECK(s2_cal_apply_center(&rc, &raw_cfg) && rc.cx == 1969.f && rc.cy == 2201.f && rc.dead == 160.f);
      CHECK(fabsf(s2_cal_dead_own(&rc) - dead_before) < 1e-5f);
      s2_cal_apply_dead(&rc, 1969, 2201, 0.f, &x, &y); CHECK(x == 0.f && y == 0.f);                  // centred even with dead zone off
      s2_cal_apply_dead(&rc, 1950 + 1580, 2106 + 1510, 0.f, &x, &y); CHECK(x == 1.f && y == 1.f);    // physical max still reaches +1
      s2_cal_apply_dead(&rc, 1950 - 1590, 2106 - 1520, 0.f, &x, &y); CHECK(x == -1.f && y == -1.f);  // physical min still reaches -1

      // Normalized offset uses maxx/maxy for positive shifts and minx/miny for negative shifts, and preserves dead on uncalibrated sticks
      s2_cal oc = {2000, 2000, 1000, 1200, 800, 1000, 1, 120};
      s2_stick_center off_cfg = {S2_CENTER_OFFSET, -0.1f, 0.1f};
      CHECK(s2_cal_apply_center(&oc, &off_cfg) && fabsf(oc.cx - 1920.f) < 1e-4f && fabsf(oc.cy - 2120.f) < 1e-4f && oc.dead == 120.f);
      s2_cal uc; s2_cal_default(&uc); uc.dead = 150.f;
      CHECK(s2_cal_apply_center(&uc, &raw_cfg) && uc.valid && uc.cx == 1969.f && uc.cy == 2201.f && uc.dead == 150.f);
      s2_cal_recenter(&uc, 3900.f, 100.f); CHECK(uc.maxx >= 200.f && uc.miny >= 200.f);              // travel floor holds

      // Rest-centre auto-calibration: learns steady resting samples near factory centre, ignores held/moving sticks, locks in once done
      s2_cal ac = {1950, 2106, 1580, 1510, 1590, 1520, 1, 160};
      s2_stick_rest sr; memset(&sr, 0, sizeof sr);
      for (int i = 0; i < S2_STICK_REST_N; i++) CHECK(!s2_stick_rest_update(&sr, &ac, 2600, 2106));  // held > S2_STICK_REST_RANGE off centre: ignored
      CHECK(!sr.done && ac.cx == 1950.f);
      for (int i = 0; i < S2_STICK_REST_N * 2; i++) CHECK(!s2_stick_rest_update(&sr, &ac, (uint16_t)(1960 + (i % 2 ? 40 : 0)), 2200));   // moving > S2_STICK_REST_SPAN: never locks
      CHECK(!sr.done && ac.cx == 1950.f);
      for (int i = 0; i < S2_STICK_REST_N - 1; i++) CHECK(!s2_stick_rest_update(&sr, &ac, (uint16_t)(1968 + (i & 1)), (uint16_t)(2200 + (i & 1))));
      CHECK(!sr.done && s2_stick_rest_update(&sr, &ac, 1969, 2201) && sr.done);
      CHECK(fabsf(ac.cx - 1968.5f) < 0.2f && fabsf(ac.cy - 2200.5f) < 0.2f && ac.dead == 160.f);
      CHECK(!s2_stick_rest_update(&sr, &ac, 2048, 2048));                                            // locked in: further reports do not shift centre
      CHECK(fabsf(ac.cx - 1968.5f) < 0.2f); }

    // Pads
    s2_pad_state pad; uint64_t m; int32_t st[4];
    memset(&pad, 0, sizeof pad); CHECK(!s2_pad_input(&pad, &m, st) && !s2_pad_motion_dev(&pad, 1));
    // A Pro Controller 2: its own buttons, both sticks
    pad.pro.have = 1; pad.pro.pid = S2_PID_PRO; s2_cal_default(&pad.pro.cal[0]); s2_cal_default(&pad.pro.cal[1]);
    pad.pro.r.buttons = S2_A | S2_ZL | S2_SL_L; pad.pro.r.lx = 2048 + 1200; pad.pro.r.ly = 2048; pad.pro.r.rx = 2048; pad.pro.r.ry = 2048 - 600;
    CHECK(s2_pad_input(&pad, &m, st) && m == (DM_BTN_A | DM_BTN_ZL) && st[0] == DM_STICK_MAX && st[1] == 0 && st[2] == 0 && abs(st[3] + (int32_t)lrintf(0.4f / 0.9f * DM_STICK_MAX)) <= 1);
    CHECK(s2_pad_motion_dev(&pad, 1) == &pad.pro && s2_pad_motion_dev(&pad, 0) == &pad.pro);
    // Two Joy-Cons: the left's d-pad and stick, the right's face buttons and stick
    memset(&pad, 0, sizeof pad);
    pad.left.have = 1; pad.left.pid = S2_PID_JOYCON_L; s2_cal_default(&pad.left.cal[0]); pad.left.r.buttons = S2_UP | S2_L | S2_SR_L; pad.left.r.lx = 2048 - 1200; pad.left.r.ly = 2048;
    pad.right.have = 1; pad.right.pid = S2_PID_JOYCON_R; s2_cal_default(&pad.right.cal[0]); pad.right.r.buttons = S2_B | S2_ZR | S2_PLUS | S2_SL_R; pad.right.r.rx = 2048; pad.right.r.ry = 2048 + 1200;
    pad.left.r.rx = pad.left.r.ry = 4095; pad.right.r.lx = pad.right.r.ly = 4095;   // the other fields of a Joy-Con's report are not its stick
    CHECK(s2_pad_input(&pad, &m, st) && m == (DM_BTN_UP | DM_BTN_L | DM_BTN_B | DM_BTN_ZR | DM_BTN_PLUS));   // rail buttons are not shoulders in a pair
    CHECK(st[0] == -DM_STICK_MAX && st[1] == 0 && st[2] == 0 && st[3] == DM_STICK_MAX);
    CHECK(s2_pad_motion_dev(&pad, 1) == &pad.right && s2_pad_motion_dev(&pad, 0) == &pad.left);
    // One Joy-Con alone is held sideways: rail buttons are L / R, its stick the left stick
    pad.left.have = 0; CHECK(s2_pad_input(&pad, &m, st) && m == (DM_BTN_B | DM_BTN_ZR | DM_BTN_PLUS | DM_BTN_L) && st[0] == 0 && st[1] == DM_STICK_MAX && st[2] == 0 && st[3] == 0);
    CHECK(s2_pad_motion_dev(&pad, 0) == &pad.right);
    pad.right.have = 0; pad.left.have = 1; CHECK(s2_pad_input(&pad, &m, st) && m == (DM_BTN_UP | DM_BTN_L | DM_BTN_R) && st[0] == -DM_STICK_MAX);

    // Motion. A right Joy-Con 2 held upright, face up and still: gravity reads +1 G on raw z, which is the Switch frame's (0, 0, -1)
    int16_t raw[6] = {100, 200, 4096, 10, 20, 30}; float acc[3], rot[3];
    s2_motion(raw, s2_map_pair, NULL, S2_GYRO_RAD, acc, rot);
    CHECK(fabsf(acc[0] + 100.f / 4096.f) < 1e-6f && fabsf(acc[1] + 200.f / 4096.f) < 1e-6f && fabsf(acc[2] + 1.f) < 1e-6f);
    CHECK(fabsf(rot[0] - 10 * S2_GYRO_RAD) < 1e-6f && fabsf(rot[1] - 20 * S2_GYRO_RAD) < 1e-6f && fabsf(rot[2] - 30 * S2_GYRO_RAD) < 1e-6f);   // identity for rotation
    float bias[3] = {10, -20, 5}; s2_motion(raw, s2_map_pair, bias, S2_GYRO_RAD, acc, rot);
    CHECK(fabsf(rot[0]) < 1e-6f && fabsf(rot[1] - 40 * S2_GYRO_RAD) < 1e-6f && fabsf(rot[2] - 25 * S2_GYRO_RAD) < 1e-6f && fabsf(acc[2] + 1.f) < 1e-6f);   // the offset leaves acceleration alone
    // The recorded movements: tilting the top away from you is gyro x -83 degrees (rot x < 0 = nose down), turning left gyro z +115 (rot z > 0), right side down gyro y +104 (rot y > 0)
    // Right alone is the Pro Controller 1's map: raw x toward the shoulders, y left, z out of the face
    int16_t sw[6] = {0, 0, 4096, 0, 0, 0}; s2_motion(sw, s2_map_right_alone, NULL, S2_GYRO_RAD, acc, rot); CHECK(fabsf(acc[2] + 1.f) < 1e-6f);
    sw[2] = 0; sw[0] = 4096; s2_motion(sw, s2_map_right_alone, NULL, S2_GYRO_RAD, acc, rot); CHECK(fabsf(acc[1] + 1.f) < 1e-6f && fabsf(acc[0]) < 1e-6f);   // its raw x (the top) pointing up: gravity along -y?
    memset(&pad, 0, sizeof pad); pad.right.have = 1;
    CHECK(s2_pad_map(&pad, &pad.right) == s2_map_right_alone);
    pad.left.have = 1; CHECK(s2_pad_map(&pad, &pad.right) == s2_map_pair && s2_pad_map(&pad, &pad.left) == s2_map_pair);
    pad.right.have = 0; CHECK(s2_pad_map(&pad, &pad.left) == s2_map_left_alone);
    pad.pro.have = 1; CHECK(s2_pad_map(&pad, &pad.pro) == s2_map_pro);
    // A Pro Controller 2's recorded samples (issue #2245): flat and still, gravity straight down; held with its top tipped up toward the screen, gravity toward the player (-y)
    // and down, with no roll (the Pro Controller 1's map made that about 50 degrees of roll)
    { int16_t pf[6] = {-164, -584, 4193, 0, 0, 0}, ph[6] = {-73, 3227, 2597, 0, 0, 0};
      s2_motion(pf, s2_map_pro, NULL, S2_GYRO_RAD, acc, rot); CHECK(fabsf(acc[2] + 1.02f) < 0.02f && fabsf(acc[0]) < 0.05f && fabsf(acc[1]) < 0.15f);
      s2_motion(ph, s2_map_pro, NULL, S2_GYRO_RAD, acc, rot); CHECK(acc[1] < -0.7f && acc[2] < -0.5f && fabsf(acc[0]) < 0.05f);
      s2_motion(ph, s2_map_right_alone, NULL, S2_GYRO_RAD, acc, rot); CHECK(fabsf(acc[0]) > 0.7f); }   // the old map: sideways
    // Rest offset: a second of nearly constant samples is learned, motion resets, a large offset is not rest
    s2_rest rs; memset(&rs, 0, sizeof rs); int16_t q[6] = {0, 0, 4096, 18, -20, -4};
    for (int i = 0; i < S2_REST_N - 1; i++) { q[3] = 18 + (i & 1); s2_rest_update(&rs, q); }
    CHECK(!rs.have); q[3] = 18; s2_rest_update(&rs, q);
    CHECK(rs.have && fabsf(rs.bias[0] - 18.5f) < 1.f && fabsf(rs.bias[1] + 20.f) < 0.01f && fabsf(rs.bias[2] + 4.f) < 0.01f);
    for (int i = 0; i < S2_REST_N * 2; i++) { q[3] = i % 2 ? 500 : -500; s2_rest_update(&rs, q); }   // shaking: never learned
    CHECK(fabsf(rs.bias[0] - 18.5f) < 1.f);
    s2_rest big; memset(&big, 0, sizeof big); int16_t z[6] = {0, 0, 4096, 200, 0, 0};
    for (int i = 0; i < S2_REST_N; i++) s2_rest_update(&big, z);
    CHECK(!big.have);   // 200 counts (14 degrees per second) is a turn, not rest
    // At 15 ms a report the second of rest is 66 samples: 65 still ones are not rest yet
    s2_rest fast; memset(&fast, 0, sizeof fast); fast.need = 66; int16_t still[6] = {0, 0, 4096, 18, -20, -4};
    for (int i = 0; i < 65; i++) s2_rest_update(&fast, still);
    CHECK(!fast.have); s2_rest_update(&fast, still); CHECK(fast.have && fabsf(fast.bias[0] - 18.f) < 0.01f);
    int8_t mp[6] = {1, 2, 3, 4, 5, 6};
    CHECK(s2_map_parse("3,-2,1,6,-5,4", mp) && mp[0] == 3 && mp[1] == -2 && mp[2] == 1 && mp[3] == 6 && mp[4] == -5 && mp[5] == 4);
    CHECK(!s2_map_parse("1,2,3,4,5", mp) && !s2_map_parse("1,2,3,4,5,7", mp) && !s2_map_parse("1,2,3,4,5,0", mp) && !s2_map_parse("1,2,3,4,5,6,7", mp) && !s2_map_parse("x", mp) && !s2_map_parse(NULL, mp) && mp[0] == 3);

    // Rumble: the frequency code is logarithmic (code 333 at 110 Hz, 96 an octave); 320 Hz is 0x1E1, the high-band default other drivers send
    CHECK(s2_freq_code(110) == 333 && s2_freq_code(220) == 429 && s2_freq_code(160) == 385 && s2_freq_code(320) == 0x1E1);
    CHECK(s2_freq_code(1) == 0 && s2_freq_code(1e6f) == 1023 && s2_freq_code(NAN) == 0 && fabsf(s2_freq_hz(429) - 220.f) < 0.01f);
    // A sample: low frequency, low amplitude, high frequency, high amplitude, 10 bits each, little endian
    s2_haptic hz = {385, 1023, 481, 1023}; uint8_t s5[5]; s2_haptic_pack(&hz, s5);
    uint64_t packed = (uint64_t)s5[0] | (uint64_t)s5[1] << 8 | (uint64_t)s5[2] << 16 | (uint64_t)s5[3] << 24 | (uint64_t)s5[4] << 32;
    CHECK((packed & 0x3FF) == 385 && (packed >> 10 & 0x3FF) == 1023 && (packed >> 20 & 0x3FF) == 481 && (packed >> 30 & 0x3FF) == 1023);
    uint8_t pk[33];
    s2_haptic quiet = s2_haptic_from(0, 160, 0, 320); CHECK(!s2_haptic_on(&quiet) && quiet.lf_hz == 385 && quiet.hf_hz == 481);
    s2_haptic full = s2_haptic_from(1, 160, 1, 320); CHECK(full.lf_amp == 1023 && full.hf_amp == 1023 && s2_haptic_on(&full));
    s2_haptic wild = s2_haptic_from(5, 9000, -1, 0); CHECK(wild.lf_amp == 1023 && wild.lf_hz == s2_freq_code(9000) && wild.hf_amp == 0 && wild.hf_hz == 0);   // as the console codes them
    s2_haptic nan = s2_haptic_from(NAN, NAN, 0.25f, INFINITY); CHECK(nan.lf_amp == 0 && nan.lf_hz == 0 && nan.hf_amp == 256 && nan.hf_hz == 1023);
    // The console's rounding: truncate, then the nearer of that code and the next, in hertz (amplitude: in 0..1)
    CHECK(s2_amp_code(0.25f) == 256 && s2_amp_code(0.5f) == 511 /* 511.5: a tie keeps the lower */ && s2_amp_code(0.0004f) == 0 && s2_amp_code(0.0006f) == 1 && s2_amp_code(2.f) == 1023 && s2_amp_code(-1.f) == 0);
    CHECK(fabsf(s2_freq_hz(s2_freq_code(482.6f)) - 482.6f) <= fabsf(s2_freq_hz((uint16_t)(s2_freq_code(482.6f) + 1)) - 482.6f));
    { s2_haptic three[3] = {hz, quiet, full}; uint8_t q5[5]; s2_haptic_pack(&quiet, q5);   // three samples, played in turn
      CHECK(s2_rumble_packet3(pk, three, three, 2) == 33 && pk[1] == 0x72 && !memcmp(pk + 2, s5, 5) && !memcmp(pk + 7, q5, 5) && pk[17] == 0x72); }   // 0x40 | 3 samples << 4 | sequence
    { float lo = 0.8f, hi = 0.7f; s2_rumble_cap(&lo, &hi); CHECK(fabsf(lo + hi - 0.98f) < 1e-5f && fabsf(lo / hi - 0.8f / 0.7f) < 1e-4f);   // over 1: scaled to 0.98 together
      lo = 0.5f; hi = 0.1f; s2_rumble_cap(&lo, &hi); CHECK(fabsf(lo - 0.49f) < 1e-6f && fabsf(hi - 0.098f) < 1e-6f); }
    // Which motor each controller plays: a pair's Joy-Cons their own side, a Joy-Con alone the stronger of both in each band, a Pro Controller 2 one per block
    s2_haptic mot[2] = {{100, 500, 200, 10}, {150, 20, 250, 700}}, ra, rb;
    memset(&pad, 0, sizeof pad); pad.left.have = pad.right.have = 1;
    s2_rumble_pick(&pad, &pad.left, mot, &ra, &rb); CHECK(ra.lf_amp == 500 && rb.hf_amp == 10);
    s2_rumble_pick(&pad, &pad.right, mot, &ra, &rb); CHECK(ra.lf_amp == 20 && ra.hf_amp == 700 && rb.hf_hz == 250);
    pad.left.have = 0;
    s2_rumble_pick(&pad, &pad.right, mot, &ra, &rb); CHECK(ra.lf_amp == 500 && ra.lf_hz == 100 && ra.hf_amp == 700 && ra.hf_hz == 250 && rb.lf_amp == 500);
    memset(&pad, 0, sizeof pad); pad.pro.have = 1;
    s2_rumble_pick(&pad, &pad.pro, mot, &ra, &rb); CHECK(ra.lf_amp == 500 && rb.lf_amp == 20);
    CHECK(s2_rumble_motors(&pad, &pad.pro) == 3);
    memset(&pad, 0, sizeof pad); pad.left.have = pad.right.have = 1;
    CHECK(s2_rumble_motors(&pad, &pad.left) == 1 && s2_rumble_motors(&pad, &pad.right) == 2);
    pad.left.have = 0; CHECK(s2_rumble_motors(&pad, &pad.right) == 3);
    // Rumble timing: each value plays once, in the first 5 ms slot ending after it was set
    {   const uint64_t ms = 1000000; s2_rumble_log lg; memset(&lg, 0, sizeof lg); s2_rumble_cursor c; memset(&c, 0, sizeof c);
        s2_haptic on2[2] = {{385, 600, 481, 0}, {385, 0, 481, 0}}, off2[2] = {{385, 0, 481, 0}, {385, 0, 481, 0}}, r2[2] = {{385, 0, 481, 0}, {385, 900, 481, 0}};
        s2_rumble_log_add(&lg, 101 * ms, on2); s2_rumble_log_add(&lg, 106 * ms, off2);   // a one-step pulse: on at 101 ms, off at 106 ms
        s2_rumble_resync(&c, 120 * ms, 5 * ms); CHECK(c.end == 100 * ms);   // three slots up to 115 ms
        unsigned got = 0; for (int k = 0; k < 3; k++) { s2_rumble_slot(&lg, &c, 1); got |= (unsigned)(c.now[0].lf_amp == 600) << k; }
        CHECK(got == 1 && c.end == 115 * ms && c.next == 2);   // played in the first slot only: one sample, not until the packet's end
        s2_rumble_log_add(&lg, 116 * ms, r2);   // only the right motor changes: no slot for a left Joy-Con of a pair
        s2_rumble_slot(&lg, &c, 1); CHECK(c.next == 3 && c.now[1].lf_amp == 0 && c.end == 120 * ms);
        s2_rumble_log_add(&lg, 121 * ms, on2); s2_rumble_log_add(&lg, 122 * ms, off2);   // two in one slot: the second waits for the next
        s2_rumble_slot(&lg, &c, 3); CHECK(c.now[0].lf_amp == 600); s2_rumble_slot(&lg, &c, 3); CHECK(c.now[0].lf_amp == 0 && c.end == 130 * ms);
        s2_rumble_slot(&lg, &c, 3); CHECK(c.now[0].lf_amp == 0 && c.end == 135 * ms);   // nothing new: the value before repeats
        for (int i = 0; i < 10; i++) s2_rumble_log_add(&lg, (136 + i) * ms, i & 1 ? off2 : on2);   // a pile-up: no value waits more than five slots
        for (int k = 0; k < 12; k++) s2_rumble_slot(&lg, &c, 3);
        CHECK(c.next == lg.n);
        s2_rumble_resync(&c, 1000 * ms, 5 * ms); CHECK(c.end == 980 * ms);   // a tick long after: starts again
        s2_rumble_resync(&c, 1010 * ms, 5 * ms); CHECK(c.end == 980 * ms); }   // within a packet: the slots carry on

    // A Joy-Con on its own: its side's buttons with the rail buttons as NpadButtons 24..27
    CHECK(s2_joy_buttons(S2_A | S2_SL_R | S2_SR_R | S2_UP, 1) == (DM_BTN_A | DM_BTN_RSL | DM_BTN_RSR));
    CHECK(s2_joy_buttons(S2_UP | S2_SL_L | S2_A, 0) == (DM_BTN_UP | DM_BTN_LSL));
    // The choosing gestures, held three seconds: SL + SR on a Joy-Con of a pair splits it; L (left) or R (right) on one alone joins; a short or broken hold does nothing
    CHECK(s2_gesture(S2_SL_R | S2_SR_R, 1, 1) == S2_GESTURE_SPLIT && s2_gesture(S2_SL_R, 1, 1) == S2_GESTURE_NONE && s2_gesture(S2_SL_L | S2_SR_L, 0, 1) == S2_GESTURE_SPLIT);
    CHECK(s2_gesture(S2_SL_R | S2_SR_R, 1, 0) == S2_GESTURE_NONE && s2_gesture(S2_R, 1, 0) == S2_GESTURE_JOIN && s2_gesture(S2_L, 0, 0) == S2_GESTURE_JOIN);
    CHECK(s2_gesture(S2_R, 1, 1) == S2_GESTURE_NONE && s2_gesture(S2_L | S2_SL_L, 0, 0) == S2_GESTURE_NONE && s2_gesture(S2_R, 0, 0) == S2_GESTURE_NONE);
    s2_hold hold = {0}; uint64_t t0 = 5000000000ull;
    CHECK(!s2_hold_update(&hold, S2_GESTURE_SPLIT, t0) && !s2_hold_update(&hold, S2_GESTURE_SPLIT, t0 + 2900000000ull));
    CHECK(s2_hold_update(&hold, S2_GESTURE_SPLIT, t0 + S2_GESTURE_NS) && hold.kind == S2_GESTURE_SPLIT && !hold.done);
    CHECK(!s2_hold_update(&hold, S2_GESTURE_NONE, t0 + 3100000000ull) && !s2_hold_update(&hold, S2_GESTURE_SPLIT, t0 + 3200000000ull));   // let go: it starts again
    CHECK(!s2_hold_update(&hold, S2_GESTURE_SPLIT, t0 + 6100000000ull) && s2_hold_update(&hold, S2_GESTURE_SPLIT, t0 + 6200000000ull));

    // The mouse sensor's counters wrap at 16 bits; lifted, the sensor sees no surface
    CHECK(s2_mouse_delta(10, 5) == 5 && s2_mouse_delta(-32760, 32760) == 16 && s2_mouse_delta(32760, -32760) == -16);
    { s2_report mr = {0}; CHECK(!s2_mouse_present(&mr)); mr.mouse_s = 150; CHECK(s2_mouse_present(&mr) && s2_mouse_on_surface(&mr)); mr.mouse_s = 3200; CHECK(!s2_mouse_on_surface(&mr)); }   // sensor off: all zero, no sample

    // Home, A and B for the Home hold-to-quit prompt: Home from any of the pad's controllers, A and B from the right side
    memset(&pad, 0, sizeof pad); int ha = 0, hb = 0;
    pad.left.have = pad.right.have = 1; pad.left.r.buttons = 0xE0000000u; pad.right.r.buttons = 0xE0000000u | S2_HOME | S2_A;
    s2_pad_ab(&pad, &ha, &hb); CHECK(s2_pad_home(&pad) && ha && !hb);
    pad.right.r.buttons = 0xE0000000u; pad.left.r.buttons = 0xE0000000u | S2_HOME; ha = hb = 0;
    s2_pad_ab(&pad, &ha, &hb); CHECK(s2_pad_home(&pad) && !ha && !hb);
    pad.left.r.buttons = 0xE0000000u | S2_CAPTURE; CHECK(s2_pad_capture(&pad));
    memset(&pad, 0, sizeof pad); CHECK(!s2_pad_home(&pad) && !s2_pad_capture(&pad));
    // The console's command path (s2_command_vc): the report ID, an idle 16-byte rumble block, then the command as s2_command frames it
    {
        uint8_t f[64], pl[8]; s2_memory_payload(pl, 0x40, S2_ADDR_INFO);
        size_t k = s2_command_vc(f, sizeof f, S2_CMD_MEMORY, S2_SUB_MEMORY_READ, pl, 8);
        uint8_t want[16]; unhex("0291010400080000407e000000300100", want);
        CHECK(k == S2_VC_PREFIX + 16 && f[0] == 0 && f[16] == 0 && !memcmp(f + S2_VC_PREFIX, want, 16));
        uint8_t z[16] = {0}; CHECK(!memcmp(f + 1, z, 16));
        CHECK(!s2_command_vc(f, S2_VC_PREFIX + 7, S2_CMD_MEMORY, S2_SUB_MEMORY_READ, pl, 8) && !s2_command_vc(NULL, 64, 1, 1, NULL, 0));
    }
    // Side reports from a NYXI Hyperion 3 (it answers only on the console's channel and sends only its side report), rewritten as the common report. Two reports of the right
    // Joy-Con lying still, 0.15 s apart (120 ticks of its 800 Hz clock), then two while it was being turned; the expected rates come from an independent decoder of the same bytes
    {
        const float grad = S2_GYRO_DPS * 3.14159265358979323846f / 180.f;
        uint8_t s0[63], s1[63], c[63]; s2_side_motion sm = {0}; s2_report rr;
        unhex("fa1c00000700f87f000000000000001e7680010c00766c72012ed5bf80d3e68000001b0b000041000000680b00000000000000000000000000000000000000", s0);
        unhex("ff1c00000700f87f000000000000001eee80010c004280720194dcbf805fea800000120b000031000000610b00000000000000000000000000000000000000", s1);
        CHECK(s2_side_to_common(s0, 63, 1, 1000, grad, &sm, c) && s2_report_parse(c, 63, &rr));
        CHECK(sm.have && rr.raw[3] == 0 && rr.raw[4] == 0 && rr.raw[5] == 0);   // the first report: no rate yet
        CHECK(rr.buttons == 0xE0000000u && rr.rx == 2048 && rr.ry == 2047 && rr.lx == 0 && rr.clock_ms == 1000);   // the stick at rest in the right Joy-Con's slot
        CHECK(s2_side_to_common(s1, 63, 1, 1150, grad, &sm, c) && s2_report_parse(c, 63, &rr));
        CHECK(rr.raw[0] == 2834 && rr.raw[1] == 49 && rr.raw[2] == 2913);   // about 1 g, tilted
        CHECK(abs(rr.raw[3]) <= 3 && abs(rr.raw[4]) <= 3 && abs(rr.raw[5]) <= 3);   // at rest
        float n = sqrtf(sm.q[0] * sm.q[0] + sm.q[1] * sm.q[1] + sm.q[2] * sm.q[2] + sm.q[3] * sm.q[3]); CHECK(fabsf(n - 1.f) < 1e-3f);
        uint8_t t0[63], t1[63]; s2_side_motion tm = {0};
        unhex("a81c00000700f87f000000000000001ec688010c01cc10e401a7ca9c808fb3ac0000b5f9000055010000d9f100000000000000000000000000000000000000", t0);
        unhex("ad1c00000700f87f000000000000001e3e89010c016c23a001259e5380f134fe0000c5fb0000800d00000d0000000000000000000000000000000000000000", t1);
        CHECK(s2_side_to_common(t0, 63, 1, 0, grad, &tm, c) && s2_side_to_common(t1, 63, 1, 150, grad, &tm, c) && s2_report_parse(c, 63, &rr));
        CHECK(abs(rr.raw[3] + 6309) <= 3 && abs(rr.raw[4] + 3847) <= 3 && abs(rr.raw[5] - 2220) <= 3);
        CHECK(rr.raw[0] == -1083 && rr.raw[1] == 3456 && rr.raw[2] == 13);
        // a gap of seconds (or a first report after a reconnect) gives no rate rather than a jump
        s2_side_motion gap = tm; gap.st = (gap.st + 2000) & 0xFFF;
        CHECK(s2_side_to_common(t1, 63, 1, 0, grad, &gap, c) && s2_report_parse(c, 63, &rr) && rr.raw[3] == 0 && rr.raw[4] == 0 && rr.raw[5] == 0);
        // buttons: the right Joy-Con's A (byte 2 bit 1), Home (byte 3 bit 0) and SL (byte 3 bit 7); the left one's Down and ZL, its stick in the left slot
        uint8_t b2[63]; memcpy(b2, s1, 63); b2[2] = 0x02; b2[3] = 0x81;
        CHECK(s2_side_to_common(b2, 63, 1, 0, grad, NULL, c) && s2_report_parse(c, 63, &rr) && (rr.buttons & S2_A) && (rr.buttons & S2_HOME) && (rr.buttons & S2_SL_R) && !(rr.buttons & S2_B));
        memcpy(b2, s1, 63); b2[2] = 0x21; b2[3] = 0; b2[0x0E] = 0; b2[0x0F] = 0;
        CHECK(s2_side_to_common(b2, 63, 0, 0, grad, NULL, c) && s2_report_parse(c, 63, &rr) && (rr.buttons & S2_DOWN) && (rr.buttons & S2_ZL) && !(rr.buttons & S2_A));
        CHECK(rr.lx == 2048 && rr.ly == 2047 && rr.rx == 0 && rr.raw[0] == 0);   // no motion length: no motion
        CHECK(!s2_side_to_common(s1, 7, 1, 0, grad, NULL, c) && !s2_side_to_common(NULL, 63, 1, 0, grad, NULL, c));
        CHECK(s2_side_to_common(s1, 0x2C, 1, 0, grad, NULL, c) && s2_report_parse(c, 63, &rr) && rr.raw[0] == 0);   // cut short: buttons and stick, no motion
        CHECK(s2_clamp16(NAN) == 0 && s2_clamp16(50000.f) == 32767 && s2_clamp16(-50000.f) == -32767);
    }
    printf("t_switch2: %d checks, %d failed\n", checks, fails);
    return fails != 0;
}
