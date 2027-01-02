// What moves by itself on an imported character, as model-import/skin_motion.py writes it.
#pragma once
#include <array>
#include <cmath>
#include <cstdint>
#include <filesystem>
#include <fstream>
#include <vector>

namespace skins {
namespace fs = std::filesystem;
using Vec = std::array<float, 3>;

// What moves by itself (skin-motion.hpp), in the units of Ratchet's model: where a joint is at rest, and the way its hair points or
// the way it slides once the eyes are shut or the mouth is open.
struct Part {
    enum : int { kStill, kLids, kMouth, kHair, kEyes };
    int joint = 0, kind = kStill, before = -1;
    Vec place{}, way{};
};
struct Motion {
    float softness = 1.0f;
    Vec head{};
    std::vector<Part> parts;  // Of a lock, the joints nearer to the head come first.

    bool drives(std::size_t joint) const {
        for (const auto& part : parts) if (part.joint == static_cast<int>(joint)) return true;
        return false;
    }
    const Vec& placeOf(int joint) const {
        for (const auto& part : parts) if (part.joint == joint) return part.place;
        return head;
    }
};

inline Motion motionOf(const fs::path& path) {
    Motion out;
    std::ifstream file(path, std::ios::binary);
    std::array<char, 4> tag{};
    std::int32_t count = 0;
    file.read(tag.data(), tag.size());
    file.read(reinterpret_cast<char*>(&count), sizeof count);
    file.read(reinterpret_cast<char*>(&out.softness), sizeof out.softness);
    file.read(reinterpret_cast<char*>(&out.head), sizeof out.head);
    if (!file || tag != std::array{'M', 'O', 'T', '1'} || count < 1 || count > 48) return {};
    const auto fine = [](const Vec& v) {
        for (const float x : v) if (!std::isfinite(x) || std::abs(x) > 128.0f) return false;
        return true;
    };
    for (std::int32_t i = 0; i < count; ++i) {
        std::array<std::int32_t, 3> which{};
        Part part;
        file.read(reinterpret_cast<char*>(&which), sizeof which);
        file.read(reinterpret_cast<char*>(&part.place), sizeof part.place);
        file.read(reinterpret_cast<char*>(&part.way), sizeof part.way);
        part.joint = which[0], part.kind = which[1], part.before = which[2];
        if (!file || part.joint < 9 || part.joint > 51 || part.before > 51 || part.kind < 0 || part.kind > Part::kEyes
            || out.drives(static_cast<std::size_t>(part.joint)) || (part.before >= 0 && !out.drives(static_cast<std::size_t>(part.before)))
            || !fine(part.place) || !fine(part.way)) return {};
        out.parts.push_back(part);
    }
    return std::isfinite(out.softness) && fine(out.head) ? out : Motion{};
}
}  // namespace skins
