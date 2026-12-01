// Check the screen shape DM_SCREEN_ASPECT gives a build (../screen_shape.h, loader.c dm_fps_state_apply): a taller shape only for a build that declares the SCREEN_ASPECT
// capability, 16:9 and a refusal for one that does not.
#include "../screen_shape.h"
#include <math.h>
#include <stdio.h>

static int checks, fails;
#define CHECK(c, msg) do { checks++; if (!(c)) { fails++; fprintf(stderr, "FAIL: %s (line %d)\n", msg, __LINE__); } } while (0)

int main(void) {
    float a; uint32_t oh;
    // 16:9 asked for, with or without the capability
    static const char *const plain[] = {NULL, "", "0", "auto"};
    for (int i = 0; i < 4; i++)
        for (int d = 0; d <= 1; d++) CHECK(dm_screen_shape(plain[i], d, &a, &oh) == DM_SHAPE_16_9 && oh == 0 && a == 0, "unset, empty, 0 or auto -> 16:9");
    // A taller shape on a build that declares the capability: 1920 wide, the height a multiple of 48
    CHECK(dm_screen_shape("1.6", 1, &a, &oh) == DM_SHAPE_TALLER && oh == 1200 && fabsf(a - 1.6f) < 1e-6f, "1.6, declared -> 1920x1200");
    CHECK(dm_screen_shape("1.547", 1, &a, &oh) == DM_SHAPE_TALLER && oh == 1248, "1.547 (a 16-inch MacBook Pro's whole screen), declared -> 1920x1248");
    CHECK(dm_screen_shape("1.43", 1, &a, &oh) == DM_SHAPE_TALLER && oh == 1344, "1.43, declared -> 1920x1344");
    CHECK(dm_screen_shape("1.3", 1, &a, &oh) == DM_SHAPE_TALLER && oh == 1488, "1.3, declared -> 1920x1488");
    CHECK(dm_screen_shape("1.769", 1, &a, &oh) == DM_SHAPE_TALLER && oh == 1104, "1.769, declared -> 1920x1104");
    // The same values on a build without the capability: no height, so the page, the present and the Mac window stay 16:9
    CHECK(dm_screen_shape("1.6", 0, &a, &oh) == DM_SHAPE_NO_STUBS && oh == 0 && fabsf(a - 1.6f) < 1e-6f, "1.6, not declared -> refused, 16:9");
    CHECK(dm_screen_shape("1.547", 0, &a, &oh) == DM_SHAPE_NO_STUBS && oh == 0, "1.547, not declared -> refused, 16:9");
    CHECK(dm_screen_shape("1.43", 0, &a, &oh) == DM_SHAPE_NO_STUBS && oh == 0, "1.43, not declared -> refused, 16:9");
    // Values outside loader.c's range, or not a number: refused as before, with or without the capability
    static const char *const bad[] = {"1.77", "1.29", "2", "abc", "1.6x", "-1.6"};
    for (int i = 0; i < 6; i++)
        for (int d = 0; d <= 1; d++) CHECK(dm_screen_shape(bad[i], d, &a, &oh) == DM_SHAPE_BAD && oh == 0, "out of range or not a number -> refused, 16:9");

    printf("screen shape: %d checks, %d failed\n", checks, fails);
    return fails != 0;
}
