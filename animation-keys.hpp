// What Ratchet's animations say beside the turns of his joints: the size of some, and for others the place itself, whatever
// the skeleton says. In the scenes his fingers and his face have both. On another character that is a hand as long as an
// arm, or eyes and teeth out of the head: the sizes are made even, and the places become the character's own.
#pragma once
#include <algorithm>
#include <array>
#include <cmath>
#include <cstdint>
#include <unordered_map>

#include "openrac/mod.hpp"

class AnimationKeys {
public:
    using Vec = std::array<float, 3>;
    struct Joint {
        bool even = false;   // Its size stays 1.
        bool moved = false;  // `by`, in 1024ths of the model's units, goes on top of the place an animation gives it.
        Vec by{};
    };
    using Joints = std::array<Joint, 111>;

private:
    using gaddr = openrac::gaddr;
    using Cell = std::array<std::int16_t, 4>;
    static constexpr gaddr kFrames = 0x58, kSequence = 0x42, kSequences = 0x48, kCount = 0x10, kList = 0x1C;
    static constexpr gaddr kTurnSize = 0x08, kSizes = 0x0A, kPlaces = 0x0C, kPlaceCount = 0x0E, kKeys = 0x10;
    static constexpr unsigned kJoints = 111, kTurnBytes = kJoints * 8;
    static constexpr std::int16_t kOne = 4096, kHidden = 200;  // A size of 1, and one that is there to hide.
    struct Put { Cell was, now; };
    std::unordered_map<gaddr, Put> puts;

    static bool pointer(gaddr a) { return a >= 0x100000 && a < 0x1FF0000 && a % 4 == 0; }

    void frame(openrac::Memory memory, gaddr at, const Joints& joints) {
        if (!pointer(at) || memory.read<std::uint16_t>(at + kTurnSize) != kTurnBytes) return;
        const unsigned sizes = memory.read<std::uint16_t>(at + kSizes), places = memory.read<std::uint16_t>(at + kPlaceCount);
        const unsigned from = memory.read<std::uint16_t>(at + kPlaces);
        if (sizes > kJoints || places > kJoints || from < kTurnBytes + 8 * sizes || from > 2 * kTurnBytes + 16) return;
        for (unsigned i = 0; i < sizes + places; ++i) {
            const bool place = i >= sizes;
            const gaddr key = at + kKeys + (place ? from + 8 * (i - sizes) : kTurnBytes + 8 * i);
            const auto there = memory.read<Cell>(key);
            const unsigned joint = static_cast<std::uint16_t>(there[3]) & 0xFF;
            if (joint >= kJoints || (place ? !joints[joint].moved : !joints[joint].even)) continue;
            const auto known = puts.find(key);
            const auto was = known != puts.end() && known->second.now == there ? known->second.was : there;
            auto now = was;
            for (std::size_t k = 0; k < 3; ++k) {
                if (place) now[k] = static_cast<std::int16_t>(std::lround(std::clamp(was[k] + joints[joint].by[k], -32767.0f, 32767.0f)));
                else if (std::abs(was[k]) > kHidden) now[k] = kOne;
            }
            if (now == was) continue;
            puts[key] = {was, now};
            if (now != there) memory.write(key, now);
        }
    }

public:
    // Another level: the animations went with the last one.
    void forget() { puts.clear(); }

    void off(openrac::Memory memory) {
        for (const auto& [at, put] : puts)
            if (memory.read<Cell>(at) == put.now) memory.write(at, put.was);
        forget();
    }

    // All the frames of what the moby plays: a scene reads its animations a part at a time, and goes on before the mods' turn.
    void fit(openrac::Memory memory, gaddr moby, const Joints& joints) {
        const auto model = memory.read<gaddr>(moby + 0x24);
        if (!pointer(model)) return;
        for (const gaddr which : {kFrames, kFrames + 4}) frame(memory, memory.read<gaddr>(moby + which) & 0x0FFFFFFF, joints);
        gaddr last = 0;
        for (const gaddr which : {kSequence, kSequence + 1}) {
            const unsigned number = memory.read<std::uint8_t>(moby + which);
            if (number == 0xFF) continue;
            const auto sequence = memory.read<gaddr>(model + kSequences + 4 * number);
            if (!pointer(sequence) || sequence == last) continue;
            last = sequence;
            const unsigned count = memory.read<std::uint8_t>(sequence + kCount);
            for (unsigned i = 0; i < count; ++i) frame(memory, memory.read<gaddr>(sequence + kList + 4 * i) & 0x0FFFFFFF, joints);
        }
    }
};
