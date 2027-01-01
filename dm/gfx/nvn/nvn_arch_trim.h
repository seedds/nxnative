// A pipeline archive without its shader bitcode (nvn_arch_trim.c)
#pragma once

// Writes into the new file dst what src holds without the shader bitcode (AIR): the GPU slice alone, every library's bitcode replaced by 16 zero bytes. Returns NULL, or what in
// src was not exactly as expected (or could not be written), and then there is no dst. src is mapped, not read into memory, and never changed
const char *arch_trim(const char *src, const char *dst);
