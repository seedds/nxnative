// Exercise the iOS launcher without a device, Metal hooks or any provider.
#include <assert.h>
#include "../Sources/MFXSwitch.m"

static int starts;
static const char *selected;
static const MFXSwitchModel models[] = {
    {"opaque", "Example", "parent"},
    {"rejected", "Unavailable", NULL},
};

void MFXSwitchInitialize(void) { ++starts; }
uint32_t MFXSwitchGetModelCount(void) { assert(starts == 1); return 2; }
const MFXSwitchModel *MFXSwitchGetModel(uint32_t i) { return &models[i]; }
bool MFXSwitchSelectModel(const char *identifier) {
    assert(identifier);
    if (!strcmp(identifier, "rejected")) return false;
    selected = identifier;
    return true;
}

int main(void) { @autoreleasepool {
    NSArray *choices = dm_mfx_choices();
    assert(choices.count == 3 && [choices[0][0] isEqual:@""]);
    assert([choices[1][0] isEqual:@"test.local/opaque"] && [choices[1][1] isEqual:@"Example"]);
    assert(!selected);
    unsetenv("DM_TEMPORAL_MODEL");
    dm_mfx_start();
    assert(!strcmp(selected, MFXSWITCH_MODEL_SYSTEM));
    for (NSString *key in @[@"", @"test.local/", @"other/opaque", @"test.local/parent", @"test.local/rejected"]) {
        setenv("DM_TEMPORAL_MODEL", "test.local/opaque", 1);
        dm_mfx_start();
        assert(!strcmp(selected, "opaque"));
        setenv("DM_TEMPORAL_MODEL", key.UTF8String, 1);
        dm_mfx_start();
        assert(!strcmp(selected, MFXSWITCH_MODEL_SYSTEM));
    }
    assert(starts == 1);
    return 0;
} }
