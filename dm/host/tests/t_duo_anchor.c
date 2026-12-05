// The composition classifier this profile's duo_anchor.c runs over nn::ui2d panes, over synthetic panes: duo_anchor never scales a background (the draw-time
// backdrop owns cover), its app-canvas cover grows a scaled canvas to the picture's height, a container and its text stay as they are, an edge widget moves
// only in a native layout, and 16:9 keeps every matrix. No game files: the source is compiled into this test and the pane layout is the one duo_anchor.c
// documents (parent +0x18, first child +0x28, size +0x50, global matrix +0x70, name +0xb0). The 16:9 vectors cover duo_calc's own code path.
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <math.h>

// duo_anchor.c: the parameters come from the frame step state page (+0x80)
extern void duo_calc(char *pane, const float *st, const void *fn_null_draw);

static void fn_draw(void) {}
static void fn_null(void) {}

enum { PANE = 0x200 };
static unsigned char *pane_new(const char *name, const void *draw) {
    unsigned char *p = calloc(1, PANE);
    void **vt = calloc(22, sizeof *vt);
    vt[21] = (void *)draw;
    *(void **)p = vt;
    *(unsigned char **)(p + 0x28) = p + 0x20;   // the child list empty
    if (name) { size_t n = strlen(name); if (n > 15) n = 15; memcpy(p + 0xb0, name, n); }
    return p;
}
static void putf(void *p, int off, float v) { memcpy((char *)p + off, &v, 4); }
static float getf(const void *p, int off) { float v; memcpy(&v, (const char *)p + off, 4); return v; }
static void attach(unsigned char *par, unsigned char *child) {
    *(unsigned char **)(child + 0x18) = par;
    if (*(unsigned char **)(par + 0x28) == par + 0x20) *(unsigned char **)(par + 0x28) = child;
}
static unsigned char *child_new(unsigned char *root, const char *name, const void *draw, float w, float h, float x, float y) {
    unsigned char *p = pane_new(name, draw);
    attach(root, p);
    putf(p, 0x50, w); putf(p, 0x54, h); putf(p, 0x70, 1); putf(p, 0x84, 1); putf(p, 0x7c, x); putf(p, 0x8c, y);
    return p;
}
// A layout as the game builds it: RootPane over the layout's own node, whose children are the panes (duo_anchor.c leaves a layout whose
// direct child is the root alone: panes sit one level further in)
static unsigned char *root_new(float w, float h) {
    unsigned char *p = pane_new("RootPane", fn_null);
    putf(p, 0x50, w); putf(p, 0x54, h); putf(p, 0x70, 1); putf(p, 0x84, 1);
    return p;
}
static unsigned char *layout_new(float w, float h) {
    unsigned char *root = root_new(w, h);
    return child_new(root, "L_Layout", fn_null, w, h, 0, 0);
}

static unsigned char state[0x100];   // the fields duo_calc reads and stamps: parameters +0x80..+0x9b, present +0xa8, the keyboard stamp +0xb0
static float *const st = (float *)(state + 0x80);
// The parameters loader.c writes for the standing phone: shift 0, stretch 1.932, a full-screen pane 1270 x 710 in 720 units. A forced shift is
// 335.5 (a 1391-unit space's half-height less 360) and must still not scale a background.
static void state_reset(float shift, float stretch) {
    memset(state, 0, sizeof state);
    float s[7] = {shift, stretch, 280, 100, 1270, 710, 1300};
    memcpy(state + 0x80, s, sizeof s);
    float ratio = 0.92f; memcpy(state + 0x58, &ratio, 4);
    unsigned present = 100; memcpy(state + 0xa8, &present, 4);
}
static int cases, fails;
static void check(int ok, const char *why) {
    cases++;
    if (ok) printf("✓ %s\n", why); else { printf("✗ %s\n", why); fails++; }
}

int main(void) {
    unsigned char *lay, *p;

    // The real loader parameters: the standing phone shifts nothing, so a full-screen backdrop stays as the game laid it out
    state_reset(0.0f, 1.932f);
    lay = layout_new(1920, 1080);
    p = child_new(lay, "P_BG", fn_draw, 1920, 1080, 0, 0);
    duo_calc((char *)p, st, fn_null);
    check(getf(p, 0x70) == 1.0f && getf(p, 0x84) == 1.0f, "the real standing-phone parameters leave a full-screen backdrop unscaled");

    // Forcing the old shift does not bring a background scale back: the draw-time backdrop owns cover, and one layer covers a backdrop
    state_reset(335.5f, 1.932f);
    lay = layout_new(1920, 1080);
    p = child_new(lay, "P_BG", fn_draw, 1920, 1080, 0, 0);
    duo_calc((char *)p, st, fn_null);
    check(getf(p, 0x70) == 1.0f && getf(p, 0x84) == 1.0f, "a forced shift leaves a full-screen backdrop unscaled too");
    check(getf(p, 0x7c) == 0.0f && getf(p, 0x8c) == 0.0f, "the backdrop keeps its centred place");

    // A container as large as the layout is not a backdrop: it and its text stay at their own scale
    state_reset(335.5f, 1.932f);
    lay = layout_new(1920, 1080);
    unsigned char *box = child_new(lay, "Box", fn_null, 1920, 1080, 0, 0);
    unsigned char *text = child_new(box, "T_Text", fn_draw, 300, 60, 0, 0);
    duo_calc((char *)box, st, fn_null);
    duo_calc((char *)text, st, fn_null);
    check(getf(box, 0x70) == 1.0f && getf(box, 0x84) == 1.0f, "a full-screen container is not scaled");
    check(getf(text, 0x70) == 1.0f && getf(text, 0x84) == 1.0f, "the text in a container is not scaled");

    // A tall narrow drawing leaf (the tailor's halves) is a backdrop as well: it is left alone and, being centred, never moves
    state_reset(335.5f, 1.932f);
    lay = layout_new(1920, 1080);
    p = child_new(lay, "P_BG_03", fn_draw, 960, 1080, 0, 0);
    duo_calc((char *)p, st, fn_null);
    check(getf(p, 0x70) == 1.0f && getf(p, 0x84) == 1.0f, "a tall narrow leaf is not stretched by duo_anchor");
    check(getf(p, 0x8c) == 0.0f, "the centred tall narrow leaf keeps its place");

    // An edge widget moves out by the extra half-height (335.5 x 1.5 = 503.25), with its set of edge distances (270 x 1.5)
    state_reset(335.5f, 1.932f);
    lay = layout_new(1920, 1080);
    p = child_new(lay, "W_Edge", fn_draw, 100, 100, 0, -500);
    duo_calc((char *)p, st, fn_null);
    check(fabsf(getf(p, 0x8c) - (-1003.25f)) < 1e-3f, "a bottom edge widget moves out by the picture's extra half-height");

    // While the game's keyboard is up the interface is docked by its projection: the edge rule leaves the widget where the layout has it
    state_reset(335.5f, 1.932f);
    lay = layout_new(1920, 1080);
    p = child_new(lay, "W_Edge", fn_draw, 100, 100, 0, -500);
    { unsigned stamp = 99; memcpy(state + 0xb0, &stamp, 4); }   // the keyboard was calculated on the previous present
    duo_calc((char *)p, st, fn_null);
    check(getf(p, 0x8c) == -500.0f, "a docked keyboard leaves the bottom widget at the layout's place");

    // A layout its root placed (a balloon over a character) is not on the screen's edges
    state_reset(335.5f, 1.932f);
    unsigned char *root = root_new(1920, 1080);
    putf(root, 0x30, 100);   // the root's own translation: the layout is placed at a point of the scene
    unsigned char *placed = child_new(root, "L_Placed", fn_null, 1920, 1080, 0, 0);
    p = child_new(placed, "W_Balloon", fn_draw, 100, 100, 0, -500);
    duo_calc((char *)p, st, fn_null);
    check(getf(p, 0x8c) == -500.0f, "a root-placed layout's widget does not move");

    // The app's own canvas background (the map's, the critterpedia's, the passport's 1280x1000 canvas at a taller picture): a full-screen leaf
    // wider than the layout grows uniformly about its centre until it fills the picture's height; the draw-time hook cannot take it because the
    // leaf is drawn scaled, so its quad is not its texture's size
    state_reset(0.0f, 1.932f);
    lay = layout_new(1920, 1080);
    p = child_new(lay, "P_Base_0", fn_draw, 2450, 1500, 0, 0);
    duo_calc((char *)p, st, fn_null);
    check(fabsf(getf(p, 0x70) - 1.391f) < 2e-3f && fabsf(getf(p, 0x84) - 1.391f) < 2e-3f,
          "the app-canvas background grows to the picture's height (S/C = 1391/1000)");
    check(getf(p, 0x7c) == 0.0f && getf(p, 0x8c) == 0.0f, "the canvas background keeps its centre");

    // A 1:1 full-screen backdrop (the phone's wallpaper, the title's base) is the draw-time hook's: its pane size is its texture's and the hook
    // expands it with the picture's UVs, so this rule leaves it alone
    state_reset(0.0f, 1.932f);
    lay = layout_new(1920, 1080);
    p = child_new(lay, "P_Tex_00", fn_draw, 1920, 1080, 0, 0);
    duo_calc((char *)p, st, fn_null);
    check(getf(p, 0x70) == 1.0f && getf(p, 0x84) == 1.0f, "a layout-wide backdrop stays with the draw-time hook");

    // A wide picture: the layout is shorter than 16:9's 720 units, so the canvas is cropped, never gapped; the cover stays off
    state_reset(0.0f, 0.822f);
    lay = layout_new(1920, 1080);
    p = child_new(lay, "P_Base_0", fn_draw, 2450, 1500, 0, 0);
    duo_calc((char *)p, st, fn_null);
    check(getf(p, 0x70) == 1.0f && getf(p, 0x84) == 1.0f, "a wide picture crops the canvas, never covers it");

    // UI text inside a container is not a background leaf and never scales, cover on or off
    state_reset(0.0f, 1.932f);
    lay = layout_new(1920, 1080);
    unsigned char *coverbox = child_new(lay, "Box", fn_null, 1920, 1080, 0, 0);
    p = child_new(coverbox, "T_Text", fn_draw, 300, 60, 0, 0);
    duo_calc((char *)p, st, fn_null);
    check(getf(p, 0x70) == 1.0f && getf(p, 0x84) == 1.0f, "UI text is never scaled by the canvas cover");

    // 16:9: the shift is 0, every matrix stays as the game computed it
    state_reset(0.0f, 1.0f);
    lay = layout_new(1920, 1080);
    p = child_new(lay, "P_BG", fn_draw, 1920, 1080, 0, 0);
    duo_calc((char *)p, st, fn_null);
    check(getf(p, 0x70) == 1.0f && getf(p, 0x84) == 1.0f, "16:9 (shift 0) is identity");

    // A full-screen pane off centre is a container, not an edge widget: the edge rule never moves it
    state_reset(335.5f, 1.932f);
    lay = layout_new(1920, 1080);
    p = child_new(lay, "P_Off", fn_draw, 1920, 1080, 0, 500);
    duo_calc((char *)p, st, fn_null);
    check(getf(p, 0x8c) == 500.0f, "a full-screen pane off centre stays where the layout put it");

    printf("== %d checks, %d failed ==\n", cases, fails);
    return fails != 0;
}
