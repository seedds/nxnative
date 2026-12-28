// The texts the Mac and iOS front ends put together from C strings of the game or of a launcher (front_mac.m, front_ios.m).
// Kept in a small header so tests/t_user_select_mac.m can check them without a game.
#pragma once
#import <Foundation/Foundation.h>

// Two UTF-8 texts, one above the other, for a label: the software keyboard's subtitle and guide text, the controller prompt's hint and count. An empty or missing one takes no line.
// They go in as NSStrings: %s reads a C string in the system encoding, not UTF-8, so accented letters and Japanese came out garbled. One that is not UTF-8 is left out
static inline NSString *front_text_lines(const char *a, const char *b) {
    NSString *x = (a ? [NSString stringWithUTF8String:a] : nil) ?: @"", *y = (b ? [NSString stringWithUTF8String:b] : nil) ?: @"";
    return x.length && y.length ? [NSString stringWithFormat:@"%@\n%@", x, y] : [x stringByAppendingString:y];
}
