// Runtime SPIR-V -> MSL fallback translator for dm/gfx/vk/hle_vk.m, built on vendored SPIRV-Cross (CompilerMSL).
// Matches dm/gfx/tools/vk_shaders.py's binding contract: discrete slots first (buffers 0-30, textures 0-30,
// samplers 0-15), argument buffers only when a stage's bindings exceed Metal limits, push constants in the next
// free buffer slot, flip_vert_y on vertex stages, 1D-as-2D textures, native texture buffers, precise:: min/max/clamp/normalize
// (NaN semantics matching NVIDIA Maxwell/Switch), and optional dual-source fragment variants.
#include "vk_spirv.h"
#include "spirv_msl.hpp"
#include <CommonCrypto/CommonDigest.h>

#include <algorithm>
#include <cctype>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <map>
#include <set>
#include <string>
#include <tuple>
#include <unordered_map>
#include <unordered_set>
#include <utility>
#include <vector>

namespace {

constexpr uint32_t SPIRV_MAGIC = 0x07230203u;
constexpr uint32_t OP_NAME = 5;
constexpr uint32_t OP_TYPE_ARRAY = 28;
constexpr uint32_t OP_TYPE_RTARRAY = 29;
constexpr uint32_t OP_TYPE_STRUCT = 30;
constexpr uint32_t OP_FUNCTION = 54;
constexpr uint32_t OP_DECORATE = 71;
constexpr uint32_t OP_MEMBER_DECORATE = 72;
constexpr uint32_t DEC_ARRAY_STRIDE = 6;

constexpr uint32_t LIMIT_BUFFER = 31;
constexpr uint32_t LIMIT_TEXTURE = 31;
constexpr uint32_t LIMIT_SAMPLER = 16;

void set_error(vk_spirv_result *out, const std::string &msg) {
    if (!out->error[0]) std::snprintf(out->error, sizeof(out->error), "%s", msg.c_str());
}

char *dup_string(const std::string &s) {
    char *p = static_cast<char *>(std::malloc(s.size() + 1));
    if (p) std::memcpy(p, s.data(), s.size() + 1);
    return p;
}

std::string sha256_prefix16(const std::string &data) {
    uint8_t digest[CC_SHA256_DIGEST_LENGTH];
    CC_SHA256(data.data(), static_cast<CC_LONG>(data.size()), digest);
    char hex[17];
    for (int i = 0; i < 8; i++) std::snprintf(hex + 2 * i, 3, "%02x", digest[i]);
    return std::string(hex, 16);
}

bool validate_spirv(const uint32_t *words, size_t nwords) {
    if (nwords < 6 || words[0] != SPIRV_MAGIC || words[4] != 0) return false;
    size_t pos = 5;
    while (pos < nwords) {
        uint32_t count = words[pos] >> 16;
        if (count == 0 || count > nwords - pos) return false;
        pos += count;
    }
    return pos == nwords;
}

// Copy ArrayStride from OpMemberDecorate onto the member's array type when missing (same as vk_shaders.py fix_strides).
std::vector<uint32_t> fix_strides(const uint32_t *raw, size_t nwords) {
    std::unordered_set<uint32_t> arrays, have;
    std::unordered_map<uint32_t, std::vector<uint32_t>> members;
    std::vector<std::tuple<uint32_t, uint32_t, uint32_t>> member_strides;
    size_t insert_at = 0;

    for (size_t i = 5; i < nwords;) {
        uint32_t op = raw[i] & 0xffffu;
        uint32_t n = raw[i] >> 16;
        if (op == OP_DECORATE && n >= 4 && raw[i + 2] == DEC_ARRAY_STRIDE) {
            have.insert(raw[i + 1]);
        } else if (op == OP_MEMBER_DECORATE && n >= 5 && raw[i + 3] == DEC_ARRAY_STRIDE) {
            member_strides.emplace_back(raw[i + 1], raw[i + 2], raw[i + 4]);
            insert_at = i + n;
        } else if ((op == OP_TYPE_ARRAY || op == OP_TYPE_RTARRAY) && n >= 2) {
            arrays.insert(raw[i + 1]);
        } else if (op == OP_TYPE_STRUCT && n >= 2) {
            members[raw[i + 1]].assign(raw + i + 2, raw + i + n);
        }
        i += n;
    }

    std::vector<std::pair<uint32_t, uint32_t>> to_add;
    std::unordered_set<uint32_t> queued;
    for (const auto &entry : member_strides) {
        uint32_t st = std::get<0>(entry);
        uint32_t m = std::get<1>(entry);
        uint32_t stride = std::get<2>(entry);
        auto it = members.find(st);
        if (it == members.end() || m >= it->second.size()) continue;
        uint32_t ty = it->second[m];
        if (arrays.count(ty) && !have.count(ty) && queued.insert(ty).second) {
            to_add.emplace_back(ty, stride);
        }
    }

    std::vector<uint32_t> words;
    if (to_add.empty()) {
        words.assign(raw, raw + nwords);
        return words;
    }
    words.reserve(nwords + to_add.size() * 4);
    words.insert(words.end(), raw, raw + insert_at);
    for (const auto &p : to_add) {
        words.push_back((4u << 16) | OP_DECORATE);
        words.push_back(p.first);
        words.push_back(DEC_ARRAY_STRIDE);
        words.push_back(p.second);
    }
    words.insert(words.end(), raw + insert_at, raw + nwords);
    return words;
}

// Drop OpName debug names on OpFunction IDs so SPIRV-Cross helper functions cannot collide with Metal stdlib names
// (e.g. metal::length_squared under using namespace metal; matches vk_shaders.py strip_fn_names).
void strip_fn_names(std::vector<uint32_t> &words) {
    std::unordered_set<uint32_t> fns;
    for (size_t i = 5; i < words.size();) {
        uint32_t op = words[i] & 0xffffu;
        uint32_t n = words[i] >> 16;
        if (op == OP_FUNCTION && n >= 3) fns.insert(words[i + 2]);
        i += n;
    }
    if (fns.empty()) return;
    std::vector<uint32_t> out;
    out.reserve(words.size());
    out.insert(out.end(), words.begin(), words.begin() + 5);
    bool changed = false;
    for (size_t i = 5; i < words.size();) {
        uint32_t op = words[i] & 0xffffu;
        uint32_t n = words[i] >> 16;
        if (op == OP_NAME && n >= 2 && fns.count(words[i + 1])) {
            changed = true;
        } else {
            out.insert(out.end(), words.begin() + i, words.begin() + i + n);
        }
        i += n;
    }
    if (changed) words.swap(out);
}

bool is_ident_char(char c) {
    unsigned char u = static_cast<unsigned char>(c);
    return std::isalnum(u) || u == '_';
}

// Replace fast::min/max/clamp/normalize( with precise:: equivalents (NaN and subnormal/underflow semantics, matching vk_shaders.py PRECISE).
std::string apply_precise(const std::string &src) {
    static const char *const kNames[] = {"fast::min(", "fast::max(", "fast::clamp(", "fast::normalize("};
    static const char *const kRepls[] = {"precise::min(", "precise::max(", "precise::clamp(", "precise::normalize("};
    std::string out;
    out.reserve(src.size() + 64);
    size_t i = 0;
    while (i < src.size()) {
        bool matched = false;
        if (src[i] == 'f' && (i == 0 || !is_ident_char(src[i - 1]))) {
            for (int k = 0; k < 4; k++) {
                size_t len = std::strlen(kNames[k]);
                if (src.compare(i, len, kNames[k]) == 0) {
                    out.append(kRepls[k]);
                    i += len;
                    matched = true;
                    break;
                }
            }
        }
        if (!matched) out.push_back(src[i++]);
    }
    return out;
}

void replace_all(std::string &s, const std::string &from, const std::string &to) {
    if (from.empty()) return;
    size_t pos = 0;
    while ((pos = s.find(from, pos)) != std::string::npos) {
        s.replace(pos, from.size(), to);
        pos += to.size();
    }
}

// Match vk_shaders.py's dual-source fragment variant check: exactly color(0) and color(1) of the same type.
std::string make_dual_source_variant(const std::string &src, const std::string &fn_name) {
    std::map<int, std::string> outs;
    size_t pos = 0;
    while ((pos = src.find("[[color(", pos)) != std::string::npos) {
        size_t num_start = pos + 8;
        size_t num_end = num_start;
        while (num_end < src.size() && std::isdigit(static_cast<unsigned char>(src[num_end]))) num_end++;
        if (num_end == num_start || src.compare(num_end, 3, ")]]") != 0) {
            pos = num_end;
            continue;
        }
        int idx = std::stoi(src.substr(num_start, num_end - num_start));
        // Scan backward for "<type> <name> [[color(N)]]"
        size_t p = pos;
        while (p > 0 && std::isspace(static_cast<unsigned char>(src[p - 1]))) p--;
        size_t name_end = p;
        while (p > 0 && is_ident_char(src[p - 1])) p--;
        if (p == name_end) { pos = num_end + 3; continue; }
        while (p > 0 && std::isspace(static_cast<unsigned char>(src[p - 1]))) p--;
        size_t type_end = p;
        while (p > 0 && is_ident_char(src[p - 1])) p--;
        if (p == type_end) { pos = num_end + 3; continue; }
        outs[idx] = src.substr(p, type_end - p);
        pos = num_end + 3;
    }
    if (outs.size() != 2 || !outs.count(0) || !outs.count(1) || outs[0] != outs[1]) return {};
    std::string dual = src;
    replace_all(dual, fn_name, fn_name + "_d");
    replace_all(dual, "[[color(1)]]", "[[color(0), index(1)]]");
    return dual;
}

struct ResSpec {
    char kind;       // 'u', 'b', 'c', 't', 's'
    uint32_t count;  // array length (>= 1)
};

bool collect_resources(const spirv_cross::CompilerMSL &comp,
                       const spirv_cross::SmallVector<spirv_cross::Resource> &list,
                       char kind,
                       std::map<std::pair<uint32_t, uint32_t>, ResSpec> &by_pair,
                       std::string &err) {
    for (const auto &r : list) {
        uint32_t set = comp.get_decoration(r.id, spv::DecorationDescriptorSet);
        uint32_t binding = comp.get_decoration(r.id, spv::DecorationBinding);
        if (set >= 8 || binding >= 128) {
            err = "descriptor binding out of host table bounds";
            return false;
        }
        const auto &type = comp.get_type(r.type_id);
        uint32_t count = 1;
        if (type.array.size() > 1) {
            err = "multidimensional resource arrays are not supported";
            return false;
        }
        if (type.array.size() == 1) {
            if (!type.array_size_literal[0] || type.array[0] == 0 || type.array[0] > 4096) {
                err = "unsupported resource array length";
                return false;
            }
            count = type.array[0];
        }
        by_pair[{set, binding}] = {kind, count};
    }
    return true;
}

bool translate_entry(const std::vector<uint32_t> &words,
                     const spirv_cross::EntryPoint &ep,
                     bool multi_entry,
                     const char *key,
                     vk_spirv_entry &out_entry,
                     std::string &err) {
    using namespace spirv_cross;

    int stage = -1;
    if (ep.execution_model == spv::ExecutionModelVertex) stage = 0;
    else if (ep.execution_model == spv::ExecutionModelFragment) stage = 1;
    else if (ep.execution_model == spv::ExecutionModelGLCompute) stage = 2;
    else {
        err = "unsupported shader stage";
        return false;
    }

    CompilerMSL comp(words);
    comp.set_entry_point(ep.name, ep.execution_model);

    auto active = comp.get_active_interface_variables();
    if (multi_entry) {
        std::string ekey = sha256_prefix16(ep.name);
        std::snprintf(out_entry.entry_key, sizeof(out_entry.entry_key), "%s", ekey.c_str());
        std::snprintf(out_entry.metal_key, sizeof(out_entry.metal_key), "%s_%u_%s",
                      key, static_cast<unsigned>(ep.execution_model), ekey.c_str());
        comp.set_enabled_interface_variables(active);
    } else {
        out_entry.entry_key[0] = '\0';
        std::snprintf(out_entry.metal_key, sizeof(out_entry.metal_key), "%s", key);
    }

    out_entry.stage = stage;
    std::string fn_name = std::string("vk_") + out_entry.metal_key;
    comp.rename_entry_point(ep.name, fn_name, ep.execution_model);

    if (stage == 2) {
        SpecializationConstant wg_x, wg_y, wg_z;
        comp.get_work_group_size_specialization_constants(wg_x, wg_y, wg_z);
        if (wg_x.id || wg_y.id || wg_z.id) {
            err = "compute local size uses specialization constants";
            return false;
        }
        uint32_t x = comp.get_execution_mode_argument(spv::ExecutionModeLocalSize, 0);
        uint32_t y = comp.get_execution_mode_argument(spv::ExecutionModeLocalSize, 1);
        uint32_t z = comp.get_execution_mode_argument(spv::ExecutionModeLocalSize, 2);
        if (!x || !y || !z || x > 65535 || y > 65535 || z > 65535) {
            err = "invalid compute workgroup size";
            return false;
        }
        out_entry.wg[0] = static_cast<uint16_t>(x);
        out_entry.wg[1] = static_cast<uint16_t>(y);
        out_entry.wg[2] = static_cast<uint16_t>(z);
    }

    // Gather active resources for this entry point; unused ones are also filtered after compile() via is_msl_resource_binding_used().
    ShaderResources sr = comp.get_shader_resources(active);
    if (sr.push_constant_buffers.size() > 1) {
        err = "multiple push constant blocks are not supported";
        return false;
    }
    bool has_pc = !sr.push_constant_buffers.empty();

    std::map<std::pair<uint32_t, uint32_t>, ResSpec> by_pair;
    if (!collect_resources(comp, sr.uniform_buffers, 'u', by_pair, err) ||
        !collect_resources(comp, sr.storage_buffers, 'b', by_pair, err) ||
        !collect_resources(comp, sr.separate_images, 't', by_pair, err) ||
        !collect_resources(comp, sr.storage_images, 't', by_pair, err) ||
        !collect_resources(comp, sr.separate_samplers, 's', by_pair, err) ||
        !collect_resources(comp, sr.sampled_images, 'c', by_pair, err)) {
        return false;
    }

    // Decide whether any descriptor sets must move to Metal argument buffers (same greedy heuristic as vk_shaders.py).
    struct Counts { uint32_t buffer = 0, texture = 0, sampler = 0; };
    std::map<uint32_t, Counts> set_counts;
    std::set<uint32_t> dynamic_sets;
    for (const auto &kv : by_pair) {
        uint32_t s = kv.first.first;
        char k = kv.second.kind;
        uint32_t n = kv.second.count;
        if (k == 'u' || k == 'b') { set_counts[s].buffer += n; dynamic_sets.insert(s); }
        if (k == 't' || k == 'c') set_counts[s].texture += n;
        if (k == 's' || k == 'c') set_counts[s].sampler += n;
    }

    std::set<uint32_t> argsets;
    auto binding_totals = [&]() {
        Counts t;
        t.buffer = has_pc ? 1u : 0u;
        bool any_dyn = false;
        for (const auto &kv : by_pair) {
            if (argsets.count(kv.first.first)) continue;
            char k = kv.second.kind;
            uint32_t n = kv.second.count;
            if (k == 'u' || k == 'b') t.buffer += n;
            if (k == 't' || k == 'c') t.texture += n;
            if (k == 's' || k == 'c') t.sampler += n;
        }
        for (uint32_t s : argsets) {
            if (dynamic_sets.count(s)) any_dyn = true;
        }
        t.buffer += static_cast<uint32_t>(argsets.size()) + (any_dyn ? 1u : 0u);
        return t;
    };

    while (true) {
        Counts totals = binding_totals();
        bool over_b = totals.buffer > LIMIT_BUFFER;
        bool over_t = totals.texture > LIMIT_TEXTURE;
        bool over_s = totals.sampler > LIMIT_SAMPLER;
        if (!over_b && !over_t && !over_s) break;

        bool any_dyn = false;
        for (uint32_t s : argsets) if (dynamic_sets.count(s)) any_dyn = true;

        int best_score = 0;
        uint32_t best_set = UINT32_MAX;
        for (const auto &kv : set_counts) {
            uint32_t s = kv.first;
            if (argsets.count(s)) continue;
            int score = 0;
            if (over_b) {
                int gain = static_cast<int>(kv.second.buffer) - 1;
                if (dynamic_sets.count(s) && !any_dyn) gain -= 1;
                if (gain > 0) score += gain;
            }
            if (over_t && kv.second.texture > 0) score += static_cast<int>(kv.second.texture);
            if (over_s && kv.second.sampler > 0) score += static_cast<int>(kv.second.sampler);
            if (score > best_score || (score == best_score && score > 0 && s < best_set)) {
                best_score = score;
                best_set = s;
            }
        }
        if (best_score <= 0 || best_set == UINT32_MAX) {
            err = "resource slots exceeded Metal limits";
            return false;
        }
        argsets.insert(best_set);
    }

    // Assign argument-buffer member IDs and discrete Metal slots.
    std::map<std::pair<uint32_t, uint32_t>, uint32_t> arg_ids;
    std::map<uint32_t, uint32_t> next_arg_id;
    for (uint32_t s : argsets) next_arg_id[s] = 0;
    for (const auto &kv : by_pair) {
        uint32_t s = kv.first.first;
        if (!argsets.count(s)) continue;
        if (kv.second.kind == 'c') {
            err = "combined image sampler in argument buffer not supported";
            return false;
        }
        arg_ids[kv.first] = next_arg_id[s];
        next_arg_id[s] += kv.second.count;
    }

    Counts nxt;
    std::map<std::pair<uint32_t, uint32_t>, uint32_t> discrete_slot;
    for (const auto &kv : by_pair) {
        if (arg_ids.count(kv.first)) continue;
        char k = kv.second.kind;
        uint32_t n = kv.second.count;
        uint32_t slot = 0;
        if (k == 'u' || k == 'b') {
            slot = nxt.buffer;
            nxt.buffer += n;
        } else if (k == 't') {
            slot = nxt.texture;
            nxt.texture += n;
        } else if (k == 's') {
            slot = nxt.sampler;
            nxt.sampler += n;
        } else if (k == 'c') {
            slot = std::max(nxt.texture, nxt.sampler);
            nxt.texture = slot + n;
            nxt.sampler = slot + n;
        }
        discrete_slot[kv.first] = slot;
    }

    uint32_t pc_slot = 0;
    if (has_pc) { pc_slot = nxt.buffer++; }

    std::map<uint32_t, uint32_t> ab_slot;
    for (uint32_t s : argsets) ab_slot[s] = nxt.buffer++;

    std::vector<std::pair<uint32_t, uint32_t>> dyn_bufs;
    for (const auto &kv : by_pair) {
        if (argsets.count(kv.first.first) && (kv.second.kind == 'u' || kv.second.kind == 'b') && kv.second.count == 1) {
            dyn_bufs.push_back(kv.first);
        }
    }
    if (dyn_bufs.size() > 32) {
        err = "too many dynamic argument-buffer entries";
        return false;
    }
    uint32_t dyn_slot = 0;
    bool has_dyn = !dyn_bufs.empty();
    if (has_dyn) dyn_slot = nxt.buffer++;

    if (nxt.buffer > LIMIT_BUFFER || nxt.texture > LIMIT_TEXTURE || nxt.sampler > LIMIT_SAMPLER) {
        err = "resource slots exceeded Metal limits";
        return false;
    }

    // Configure CompilerGLSL and CompilerMSL options (matching vk_shaders.py).
    CompilerGLSL::Options gopts = comp.get_common_options();
    gopts.vertex.flip_vert_y = (ep.execution_model == spv::ExecutionModelVertex);
    comp.set_common_options(gopts);

    CompilerMSL::Options mopts = comp.get_msl_options();
    mopts.platform = CompilerMSL::Options::macOS;   // matches offline vk_shaders.py for both macOS and iOS
    mopts.msl_version = CompilerMSL::Options::make_msl_version(2, 3);
    mopts.enable_decoration_binding = true;
    mopts.texture_1D_as_2D = true;
    mopts.texture_buffer_native = true;
    if (!argsets.empty()) {
        mopts.argument_buffers = true;
        mopts.argument_buffers_tier = CompilerMSL::Options::ArgumentBuffersTier::Tier1;
        if (has_dyn) mopts.dynamic_offsets_buffer_index = dyn_slot;
    }
    comp.set_msl_options(mopts);

    if (!argsets.empty()) {
        for (uint32_t s = 0; s < 8; s++) {
            if (!argsets.count(s)) comp.add_discrete_descriptor_set(s);
        }
        for (uint32_t s : argsets) {
            MSLResourceBinding rb = {};
            rb.stage = ep.execution_model;
            rb.desc_set = s;
            rb.binding = kArgumentBufferBinding;
            rb.msl_buffer = ab_slot[s];
            comp.add_msl_resource_binding(rb);
        }
        for (size_t i = 0; i < dyn_bufs.size(); i++) {
            comp.add_dynamic_buffer(dyn_bufs[i].first, dyn_bufs[i].second, static_cast<uint32_t>(i));
        }
    }

    for (const auto &kv : by_pair) {
        MSLResourceBinding rb = {};
        rb.stage = ep.execution_model;
        rb.desc_set = kv.first.first;
        rb.binding = kv.first.second;
        rb.count = kv.second.count;
        uint32_t slot = arg_ids.count(kv.first) ? arg_ids[kv.first] : discrete_slot[kv.first];
        rb.msl_buffer = slot;
        rb.msl_texture = slot;
        rb.msl_sampler = slot;
        comp.add_msl_resource_binding(rb);
    }

    if (has_pc) {
        MSLResourceBinding rb = {};
        rb.stage = ep.execution_model;
        rb.desc_set = kPushConstDescSet;
        rb.binding = kPushConstBinding;
        rb.msl_buffer = pc_slot;
        comp.add_msl_resource_binding(rb);
    }

    std::string msl = apply_precise(comp.compile());

    // Record only resources actually referenced by the compiled entry point.
    std::vector<vk_spirv_res> used_res;
    for (const auto &kv : by_pair) {
        if (arg_ids.count(kv.first)) continue;
        if (!comp.is_msl_resource_binding_used(ep.execution_model, kv.first.first, kv.first.second)) continue;
        vk_spirv_res r = {};
        r.kind = kv.second.kind;
        r.set = static_cast<uint8_t>(kv.first.first);
        r.binding = static_cast<uint16_t>(kv.first.second);
        r.slot = static_cast<uint8_t>(discrete_slot[kv.first]);
        r.count = static_cast<uint16_t>(kv.second.count);
        r.arg_id = r.binding;
        used_res.push_back(r);
    }

    if (has_pc && comp.is_msl_resource_binding_used(ep.execution_model, kPushConstDescSet, kPushConstBinding)) {
        vk_spirv_res r = {};
        r.kind = 'p';
        r.set = 0;
        r.binding = 0;
        r.slot = static_cast<uint8_t>(pc_slot);
        r.count = 1;
        r.arg_id = 0;
        used_res.push_back(r);
    }

    if (!argsets.empty()) {
        for (uint32_t s : argsets) {
            if (!comp.is_msl_resource_binding_used(ep.execution_model, s, kArgumentBufferBinding)) continue;
            for (const auto &kv : by_pair) {
                if (kv.first.first != s) continue;
                if (!comp.is_msl_resource_binding_used(ep.execution_model, s, kv.first.second)) continue;
                vk_spirv_res r = {};
                r.kind = static_cast<char>(std::toupper(static_cast<unsigned char>(kv.second.kind)));
                r.set = static_cast<uint8_t>(s);
                r.binding = static_cast<uint16_t>(kv.first.second);
                r.slot = static_cast<uint8_t>(ab_slot[s]);
                r.count = static_cast<uint16_t>(kv.second.count);
                r.arg_id = static_cast<uint16_t>(arg_ids[kv.first]);
                used_res.push_back(r);
            }
        }
        if (has_dyn && msl.find("spvDynamicOffsets") != std::string::npos) {
            vk_spirv_res q = {};
            q.kind = 'q';
            q.slot = static_cast<uint8_t>(dyn_slot);
            q.count = 1;
            used_res.push_back(q);
            for (size_t i = 0; i < dyn_bufs.size(); i++) {
                uint32_t s = dyn_bufs[i].first, b = dyn_bufs[i].second;
                if (!comp.is_msl_resource_binding_used(ep.execution_model, s, b)) continue;
                vk_spirv_res o = {};
                o.kind = 'o';
                o.set = static_cast<uint8_t>(s);
                o.binding = static_cast<uint16_t>(b);
                o.slot = static_cast<uint8_t>(i);
                o.count = 1;
                o.arg_id = o.binding;
                used_res.push_back(o);
            }
        }
    }

    out_entry.nres = static_cast<int>(used_res.size());
    if (out_entry.nres > 0) {
        out_entry.res = static_cast<vk_spirv_res *>(std::calloc(used_res.size(), sizeof(vk_spirv_res)));
        if (!out_entry.res) { err = "out of memory"; return false; }
        std::memcpy(out_entry.res, used_res.data(), used_res.size() * sizeof(vk_spirv_res));
    }

    out_entry.msl = dup_string(msl);
    if (!out_entry.msl) { err = "out of memory"; return false; }

    if (stage == 1) {
        std::string dual = make_dual_source_variant(msl, fn_name);
        if (!dual.empty()) {
            out_entry.msl_dual = dup_string(dual);
            if (!out_entry.msl_dual) { err = "out of memory"; return false; }
        }
    }
    return true;
}

} // namespace

extern "C" int vk_spirv_translate(const void *code, size_t code_size, const char *key, vk_spirv_result *out) {
    if (!out) return 0;
    std::memset(out, 0, sizeof(*out));
    if (!code || !key || std::strlen(key) != 16 || (code_size & 3u) != 0) {
        set_error(out, "invalid SPIR-V buffer or key");
        return 0;
    }

    size_t nwords = code_size / 4;
    const auto *raw = static_cast<const uint32_t *>(code);
    if (!validate_spirv(raw, nwords)) {
        set_error(out, "malformed SPIR-V module");
        return 0;
    }

    try {
        std::vector<uint32_t> words = fix_strides(raw, nwords);
        strip_fn_names(words);
        spirv_cross::CompilerMSL probe(words);
        auto eps = probe.get_entry_points_and_stages();
        if (eps.empty()) {
            set_error(out, "SPIR-V module has no entry points");
            return 0;
        }

        bool multi = eps.size() > 1;
        out->entries = static_cast<vk_spirv_entry *>(std::calloc(eps.size(), sizeof(vk_spirv_entry)));
        if (!out->entries) {
            set_error(out, "out of memory");
            return 0;
        }

        std::string last_err;
        for (const auto &ep : eps) {
            vk_spirv_entry cur = {};
            std::string err;
            if (translate_entry(words, ep, multi, key, cur, err)) {
                out->entries[out->count++] = cur;
            } else {
                std::free(cur.res);
                std::free(cur.msl);
                std::free(cur.msl_dual);
                last_err = err;
            }
        }

        if (out->count == 0) {
            vk_spirv_free(out);
            set_error(out, last_err.empty() ? "no supported shader entry points" : last_err);
            return 0;
        }
        return 1;
    } catch (const spirv_cross::CompilerError &e) {
        vk_spirv_free(out);
        set_error(out, e.what());
        return 0;
    } catch (const std::exception &e) {
        vk_spirv_free(out);
        set_error(out, e.what());
        return 0;
    }
}

extern "C" void vk_spirv_free(vk_spirv_result *out) {
    if (!out) return;
    if (out->entries) {
        for (int i = 0; i < out->count; i++) {
            std::free(out->entries[i].res);
            std::free(out->entries[i].msl);
            std::free(out->entries[i].msl_dual);
        }
        std::free(out->entries);
    }
    out->entries = nullptr;
    out->count = 0;
}
