// Offline helper for vk_shaders.py. Keep the decoder in a separate process so a
// malformed shader fails the build without taking down the Python interpreter.
// smolv.cpp and smolv.h are from aras-p/smol-v, revision 6303e979b59153ee7007fd14e06d3fed8687b64c.
#include "smolv.h"

#include <cstdio>

int main() {
    // Requests and responses are byte strings preceded by little-endian lengths.
    constexpr uint32_t max_size = 16 * 1024 * 1024;
    smolv::ByteArray input;
    std::vector<uint32_t> output;
    uint32_t length;
    while (size_t header_size = std::fread(&length, 1, sizeof(length), stdin)) {
        if (header_size != sizeof(length) || length < 24 || length > max_size) return 1;
        input.resize(length);
        if (std::fread(input.data(), 1, length, stdin) != length) return 1;

        const size_t size = smolv::GetDecodedBufferSize(input.data(), input.size());
        if (size < 24 || size > max_size || size % sizeof(uint32_t)) return 1;
        output.resize(size / sizeof(uint32_t));
        if (!smolv::Decode(input.data(), input.size(), output.data(), size)) return 1;

        const uint32_t decoded_length = static_cast<uint32_t>(size);
        if (std::fwrite(&decoded_length, sizeof(decoded_length), 1, stdout) != 1 ||
            std::fwrite(output.data(), 1, size, stdout) != size || std::fflush(stdout) != 0) return 1;
    }
    return std::ferror(stdin) ? 1 : 0;
}
