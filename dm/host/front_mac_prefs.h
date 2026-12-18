// Shared dm/launcher.json lookup and saved-choice persistence for Mac in-game toggles/menus (front_mac.m: Mute Sound, HDR).
#pragma once
#import <Foundation/Foundation.h>
#include <CoreFoundation/CoreFoundation.h>
#include <stdlib.h>
#include <string.h>

typedef enum {
    FRONT_MAC_SAVE_IGNORED = 0,     // DM_SAVED_CHOICES=0: apply for this run only, leave saved choices untouched
    FRONT_MAC_SAVE_UNLISTED = 1,    // no bundle domain or dm/launcher.json does not offer this env/value
    FRONT_MAC_SAVE_PERSISTED = 2,   // written (or removed when store_value is nil) in the app's preferences domain
} front_mac_save_result;

static inline NSDictionary *front_mac_launcher_row_at(NSURL *json_url, const char *env) {
    if (!json_url || !env || !*env) return nil;
    NSData *data = [NSData dataWithContentsOfURL:json_url];
    NSDictionary *root = data ? [NSJSONSerialization JSONObjectWithData:data options:0 error:nil] : nil;
    NSArray *rows = [root isKindOfClass:NSDictionary.class] ? root[@"settings"] : nil;
    if (![rows isKindOfClass:NSArray.class]) return nil;
    NSString *want = @(env);
    for (id row in rows) {
        if ([row isKindOfClass:NSDictionary.class] && [row[@"env"] isKindOfClass:NSString.class] && [row[@"env"] isEqualToString:want])
            return row;
    }
    return nil;
}

static inline int front_mac_launcher_row_offers_option(NSDictionary *row, NSString *value) {
    if (!row || !value) return 0;
    NSArray *opts = [row[@"options"] isKindOfClass:NSArray.class] ? row[@"options"] : nil;
    for (id opt in opts) {
        if ([opt isKindOfClass:NSArray.class] && [opt count] >= 1 &&
            [opt[0] isKindOfClass:NSString.class] && [opt[0] isEqualToString:value])
            return 1;
    }
    return 0;
}

// Persist launcher.<env> in `dom` when `json_url` lists `env` (and, if `check_option` is non-nil, offers it in `options`).
// Passing `store_value == nil` removes the key (the tested default). Honors DM_SAVED_CHOICES=0.
static inline front_mac_save_result front_mac_save_choice(
    NSURL *json_url, CFStringRef dom, const char *env,
    NSString *check_option, NSString *store_value
) {
    const char *ignore = getenv("DM_SAVED_CHOICES");
    if (ignore && !strcmp(ignore, "0")) return FRONT_MAC_SAVE_IGNORED;
    if (!dom) return FRONT_MAC_SAVE_UNLISTED;
    NSDictionary *row = front_mac_launcher_row_at(json_url, env);
    if (!row || (check_option && !front_mac_launcher_row_offers_option(row, check_option)))
        return FRONT_MAC_SAVE_UNLISTED;
    NSString *key = [NSString stringWithFormat:@"launcher.%s", env];
    CFPreferencesSetAppValue((__bridge CFStringRef)key, (__bridge CFPropertyListRef)store_value, dom);
    CFPreferencesAppSynchronize(dom);
    return FRONT_MAC_SAVE_PERSISTED;
}
