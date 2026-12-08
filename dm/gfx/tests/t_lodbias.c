// DM_NVN_LODBIAS's choice of samplers (nvn_lodbias.h): surface samplers get the offset on the game's bias, the rest keep the game's bias
#include <stdio.h>
#include <stdlib.h>
#include "../nvn/nvn_lodbias.h"

static int fails;
#define CHECK(c, what) do { if (!(c)) { printf("FAIL %s\n", what); fails++; } } while (0)

int main(void) {
    CHECK(nvn_lodbias(5, 1, 0, 0, 0, 16, 0, -1) == -1, "trilinear surface sampler takes the offset");
    CHECK(nvn_lodbias(3, 1, 0, 0, 0, 16, 0.5f, -1) == -0.5f, "linear with the nearest mip takes it too, added to the game's bias");
    CHECK(nvn_lodbias(5, 1, 0, 0, 0, 16, 0.25f, 0) == 0.25f, "off: the game's bias");
    CHECK(nvn_lodbias(5, 1, 0, 0, 0, 16, 0, 1) == 1, "a positive offset picks coarser mips");
    CHECK(nvn_lodbias(1, 1, 0, 0, 0, 16, 0, -1) == 0, "no mips: unchanged");
    CHECK(nvn_lodbias(4, 1, 0, 0, 0, 16, 0, -1) == 0, "nearest minification: unchanged");
    CHECK(nvn_lodbias(5, 0, 0, 0, 0, 16, 0, -1) == 0, "nearest magnification (a lookup): unchanged");
    CHECK(nvn_lodbias(5, 1, 1, 0, 0, 16, 0, -1) == 0, "depth comparison (shadow map): unchanged");
    CHECK(nvn_lodbias(5, 1, 0, 2, 0, 16, 0, -1) == 0, "max reduction (depth pyramid): unchanged");
    CHECK(nvn_lodbias(5, 1, 0, 0, 2, 2, 0, -1) == 0, "clamped to one LOD: unchanged");
    CHECK(nvn_lodbias(5, 1, 0, 0, -1, 0, 0, -1) == 0, "negative lod_min with lod_max 0 clamps to a single LOD: unchanged");
    CHECK(nvn_lodbias(5, 1, 0, 0, 0, 16, -15.5f, -1) == -16 && nvn_lodbias(5, 1, 0, 0, 0, 16, 15.5f, 1) == 15.99f &&
          nvn_lodbias(1, 1, 0, 0, 0, 16, -20, 0) == -16, "the result stays in Metal's range [-16, 15.99], the game's own bias too");
    CHECK(nvn_lodbias_env(NULL) == 0 && nvn_lodbias_env("") == 0 && nvn_lodbias_env("0") == 0 &&
          nvn_lodbias_env("-0.5") == -0.5f && nvn_lodbias_env("-1") == -1 && nvn_lodbias_env("-2") == -2 && nvn_lodbias_env("1.5") == 1.5f &&
          nvn_lodbias_env("-2.5") == 0 && nvn_lodbias_env("3") == 0 && nvn_lodbias_env("-1x") == 0 && nvn_lodbias_env("x") == 0 && nvn_lodbias_env("nan") == 0,
          "the switch takes numbers from -2 to 2, anything else is off");
    printf("lodbias: %s\n", fails ? "FAILED" : "passed");
    return fails != 0;
}
