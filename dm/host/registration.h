// Linker-collected registrations are walked as arrays of their entry type.
#pragma once
#include <mach-o/getsect.h>

// Every producer in a section uses the same type. Keep its natural alignment:
// stronger per-global alignment or ASan redzones would insert gaps in the array.
// Suppress only the entry's redzones; its functions and pointed-to data stay checked.
#define DM_REGISTER(sect, type, name, ...) \
    __attribute__((used, section("__DATA," sect), aligned(_Alignof(type)), no_sanitize("address"))) \
    static const type name = __VA_ARGS__

// The Mach-O header of the image that holds the host: the executable in a normal build,
// the framework or dylib when the host is linked into one. The linker defines __dso_handle
// privately at the start of every Mach-O image, executable and dylib alike, and
// getsectiondata() takes it as the mach_header_64 *.
extern const struct mach_header_64 __dso_handle;
#define DM_HOST_IMAGE (&__dso_handle)
