// The Mac mouse as a stick (mouse_stick.h): DM_MOUSE_STICK / DM_MOUSE_SPEED / DM_MOUSE_BUTTONS parsing, the tilt a movement gives, its settling to rest and the deadzone.
#include "../mouse_stick.h"
#include <stdio.h>

static int checks, fails;
#define CHECK(c, msg) do { checks++; if (!(c)) { fails++; fprintf(stderr, "FAIL: %s (line %d)\n", msg, __LINE__); } } while (0)

int main(void) {
    mouse_stick m; mouse_stick_default(&m);
    CHECK(m.stick == MS_OFF && m.speed == 1.f && !m.invert_y, "default: off, speed 1, not inverted");
    CHECK(m.btn[0] == DM_BTN_ZR && m.btn[1] == DM_BTN_ZL && m.btn[2] == DM_BTN_RS, "default buttons: left ZR, right ZL, middle RS");
    CHECK(mouse_stick_mode(&m, NULL) && m.stick == MS_OFF, "unset is off");
    CHECK(mouse_stick_mode(&m, "Right") && m.stick == MS_RIGHT, "right, any case");
    CHECK(mouse_stick_mode(&m, "left") && m.stick == MS_LEFT, "left");
    CHECK(mouse_stick_mode(&m, "off") && m.stick == MS_OFF, "off");
    CHECK(!mouse_stick_mode(&m, "camera") && m.stick == MS_OFF, "an unknown mode is refused and changes nothing");
    CHECK(mouse_stick_speed(&m, "2.5") && m.speed == 2.5f, "a speed parses");
    CHECK(!mouse_stick_speed(&m, "20") && !mouse_stick_speed(&m, "0") && !mouse_stick_speed(&m, "fast") && m.speed == 2.5f, "out of range or not a number: refused, kept");
    CHECK(mouse_stick_speed(&m, "") && m.speed == 2.5f, "empty keeps the speed");

    mouse_stick_default(&m);
    CHECK(mouse_stick_buttons(&m, "left=A,right=none,middle=zl") == 0, "buttons parse");
    CHECK(m.btn[0] == DM_BTN_A && m.btn[1] == 0 && m.btn[2] == DM_BTN_ZL, "left A, right unbound, middle ZL (names any case)");
    mouse_stick_default(&m);
    CHECK(mouse_stick_buttons(&m, "left=B,thumb=A,right=LUp,middle") == 3, "an unknown mouse button, a stick direction and a missing value are each malformed");
    CHECK(m.btn[0] == DM_BTN_B && m.btn[1] == DM_BTN_ZL && m.btn[2] == DM_BTN_RS, "the valid entry applies, the malformed ones leave the defaults");

    mouse_stick_default(&m); m.stick = MS_RIGHT;
    ms_tilt t = {0, 0};
    for (int i = 0; i < 20; i++) t = mouse_stick_tick(&m, MS_FULL_POINTS, 0, t);
    CHECK(t.x > DM_STICK_MAX * 99 / 100 && t.y == 0, "a steady full-speed movement right settles to full tilt right");
    t = (ms_tilt){0, 0};
    for (int i = 0; i < 20; i++) t = mouse_stick_tick(&m, 0, -MS_FULL_POINTS / 2, t);   // AppKit's deltaY: up is negative
    CHECK(t.y > DM_STICK_MAX * 49 / 100 && t.y < DM_STICK_MAX * 51 / 100 && t.x == 0, "moving up at half speed tilts up by half");
    m.invert_y = 1; t = (ms_tilt){0, 0};
    for (int i = 0; i < 20; i++) t = mouse_stick_tick(&m, 0, -MS_FULL_POINTS / 2, t);
    CHECK(t.y < 0, "inverted: moving up tilts down");
    m.invert_y = 0;
    t = mouse_stick_tick(&m, 1000, 1000, (ms_tilt){0, 0});
    CHECK(t.x <= DM_STICK_MAX && t.y >= -DM_STICK_MAX, "a huge movement is clamped");
    t = (ms_tilt){DM_STICK_MAX, DM_STICK_MAX}; int ticks = 0;
    while ((t.x || t.y) && ticks < 100) { t = mouse_stick_tick(&m, 0, 0, t); ticks++; }
    CHECK(t.x == 0 && t.y == 0 && ticks <= 8, "a stop settles to rest within a few ticks");
    t = mouse_stick_tick(&m, 0.1, 0, (ms_tilt){0, 0});
    CHECK(t.x == 0, "a tiny movement stays in the deadzone");
    m.speed = 2.f; t = mouse_stick_tick(&m, MS_FULL_POINTS / 4, 0, (ms_tilt){0, 0});
    mouse_stick m1 = m; m1.speed = 1.f; ms_tilt t1 = mouse_stick_tick(&m1, MS_FULL_POINTS / 4, 0, (ms_tilt){0, 0});
    CHECK(t.x > t1.x * 19 / 10 && t.x < t1.x * 21 / 10, "speed 2 tilts twice as far");

    CHECK(ms_more(100, -200) == -200 && ms_more(-300, 200) == -300 && ms_more(0, 0) == 0, "the stronger deflection wins");
    printf("t_mouse_stick: %d checks, %d failed\n", checks, fails);
    return fails != 0;
}
