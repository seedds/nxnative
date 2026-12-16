// SPDX-License-Identifier: MIT
// Static Apple platform runtime SDK. Calls use UTF-8. Serialize configuration and discovery
// on the application thread. Rendering can continue during provider selection.
#pragma once
#ifdef __APPLE__
#include <TargetConditionals.h>
#endif
#include <stddef.h>
#include <stdbool.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define MFXSWITCH_VERSION_MAJOR 2
#define MFXSWITCH_VERSION_MINOR 0
#define MFXSWITCH_VERSION_PATCH 0
#define MFXSWITCH_RUNTIME_ABI 4u

#define MFXSWITCH_MODEL_DEFAULT NULL
#define MFXSWITCH_MODEL_SYSTEM "system"

#pragma clang assume_nonnull begin

typedef struct MFXSwitchModel {
    const char *identifier;
    const char *name;
    const char * _Nullable derivedFrom; // optional, never an alias
} MFXSwitchModel;

// Initialization is synchronous. Only the first initializer takes effect.
// Initialize before creating MetalFX scalers or interpolators. macOS tries
// the default provider. iOS uses only the bundled implementation.
void MFXSwitchInitialize(void);

// One entry per exact ID, provider first. Enumerate again after loading a provider.
// Entries are borrowed for the lifetime of the process.
uint32_t MFXSwitchGetModelCount(void);
const MFXSwitchModel * _Nullable MFXSwitchGetModel(uint32_t index);
// NULL follows the provider (otherwise bundled default), "system" uses MetalFX.
// Rejected selections leave the active choice unchanged.
bool MFXSwitchSelectModel(const char * _Nullable identifier);

typedef enum MFXSwitchSource {
    MFXSwitchSourceAutomatic = 0, MFXSwitchSourceBundled = 1, MFXSwitchSourceProvider = 2
} MFXSwitchSource;

// Requested temporal upscaler, independent of per-frame fallback or manager changes.
// Default (NULL) and system use Automatic. Explicit choices keep their source
// across deferred loading. The returned string is borrowed for process lifetime.
const char * _Nullable MFXSwitchGetSelectedModel(void);
MFXSwitchSource MFXSwitchGetSelectedModelSource(void);

// Source of a combined catalog entry, or Automatic for an invalid index.
MFXSwitchSource MFXSwitchGetModelSource(uint32_t index);
// Provider and Bundled each expose their complete catalog, including duplicate IDs across sources.
uint32_t MFXSwitchGetModelCountEx(MFXSwitchSource source);
const MFXSwitchModel * _Nullable MFXSwitchGetModelEx(MFXSwitchSource source, uint32_t index);
// Pin an implementation for duplicate IDs. NULL and "system" require Automatic.
bool MFXSwitchSelectModelEx(MFXSwitchSource source, const char * _Nullable identifier);

#if !TARGET_OS_IOS
typedef struct MFXSwitchProviderInfo MFXSwitchProviderInfo;
typedef struct MFXSwitchProviderList MFXSwitchProviderList;
typedef bool (*MFXSwitchProviderSelector)(const MFXSwitchProviderInfo * _Nonnull, void * _Nullable context);

// Synchronous, default first. Returning true stops enumeration and attempts
// that provider once. Do not reenter initialization or loading from a selector.
void MFXSwitchInitializeWithSelector(MFXSwitchProviderSelector _Nullable selector, void * _Nullable context);
void MFXSwitchInitializeWithoutProvider(void);

// Metadata inspection never loads code. List entries and selector arguments
// are borrowed. InspectProvider accepts an absolute provider directory or
// its lib/libMFXSwitchProvider.dylib path and returns an owned result.
MFXSwitchProviderList *MFXSwitchListProviders(void);
uint32_t MFXSwitchGetProviderCount(const MFXSwitchProviderList *list);
const MFXSwitchProviderInfo * _Nullable MFXSwitchGetProvider(const MFXSwitchProviderList *list, uint32_t index);
void MFXSwitchReleaseProviderList(MFXSwitchProviderList * _Nullable list);
MFXSwitchProviderInfo * _Nullable MFXSwitchInspectProvider(const char *path);
void MFXSwitchReleaseProviderInfo(MFXSwitchProviderInfo * _Nullable info);

// NULL until a provider loads. Borrowed for process lifetime. Do not release.
const MFXSwitchProviderInfo * _Nullable MFXSwitchGetLoadedProvider(void);

// Strings live as long as the info. Manifest names and IDs are self-reported.
const char *MFXSwitchProviderID(const MFXSwitchProviderInfo *info);
const char *MFXSwitchProviderName(const MFXSwitchProviderInfo *info);
const char * _Nullable MFXSwitchProviderVersion(const MFXSwitchProviderInfo *info);
// Absolute path through the provider's lib directory. May be a symlink.
// Pass this path directly to MFXSwitchInspectProvider() to inspect again.
const char *MFXSwitchProviderPath(const MFXSwitchProviderInfo *info);
// NULL when no verified signing team is available.
const char * _Nullable MFXSwitchProviderTeamID(const MFXSwitchProviderInfo *info);

// After initialization, load at most one external provider for process lifetime.
// Without a bundled implementation, MetalFX stays unhooked until this succeeds.
// Finish loading before creating scalers or interpolators that should use the
// provider. Recreate any existing ones to opt them in.
// A stale inspection or incompatible provider fails without changing selection.
bool MFXSwitchLoadProvider(const MFXSwitchProviderInfo * _Nullable info);
#endif

#pragma clang assume_nonnull end

#ifdef __cplusplus
}
#endif
