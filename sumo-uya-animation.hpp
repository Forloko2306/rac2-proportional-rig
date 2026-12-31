#pragma once

#include <algorithm>
#include <array>
#include <cmath>
#include <filesystem>
#include <fstream>
#include <vector>

#include "openrac/mod.hpp"

class SumoUyaAnimation {
    static constexpr std::size_t kJoints = 111;
    // The head root, ears and body belong to Going Commando's animation.
    static constexpr std::array<unsigned, 37> kFace{
        9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24,
        25, 26, 27, 28, 29, 30, 31, 32, 33, 34, 35, 36, 37, 38, 39, 40,
        47, 48, 49, 50, 51
    };
    using Joint = std::array<float, 7>;
    using Key = std::array<Joint, kJoints>;
    std::array<std::vector<Key>, 128> sequences;
    std::array<openrac_joint_offset, kFace.size()> joints{};
    int activeSlot = -1;
    unsigned levelLoad = 0;
    bool applied = false;

public:
    bool load(const std::filesystem::path& path) {
        std::ifstream stream(path, std::ios::binary);
        std::array<char, 4> magic{};
        std::uint32_t count = 0;
        stream.read(magic.data(), magic.size());
        stream.read(reinterpret_cast<char*>(&count), sizeof count);
        if (!stream || magic != std::array{'U', 'Y', 'A', '1'} || count == 0 || count > sequences.size())
            return false;
        decltype(sequences) bank;
        for (std::uint32_t i = 0; i < count; ++i) {
            std::uint32_t seq = 0, frames = 0;
            stream.read(reinterpret_cast<char*>(&seq), sizeof seq);
            stream.read(reinterpret_cast<char*>(&frames), sizeof frames);
            if (!stream || seq >= bank.size() || frames == 0 || frames > 255 || !bank[seq].empty())
                return false;
            auto& keys = bank[seq];
            keys.resize(frames);
            stream.read(reinterpret_cast<char*>(keys.data()), frames * sizeof(Key));
            if (!stream) return false;
            for (const auto& key : keys)
                for (const auto& joint : key)
                    for (float component : joint)
                        if (!std::isfinite(component) || std::abs(component) > 64) return false;
        }
        if (stream.peek() != std::char_traits<char>::eof()) return false;
        sequences = std::move(bank);
        return true;
    }

    void clear(openrac::Mod& mod, unsigned loads) {
        if (activeSlot >= 0 && loads == levelLoad)
            mod.api().moby_set_joint_poses(mod.handle(), activeSlot, nullptr, 0);
        activeSlot = -1;
    }

    void apply(openrac::Mod& mod, openrac::gaddr hero, const openrac_play_status& play) {
        const auto& api = mod.api();
        if (api.size < offsetof(openrac_api, moby_set_joint_poses) + sizeof api.moby_set_joint_poses
            || !api.moby_set_joint_poses)
            return;

        openrac_pose pose{};
        const int slot = mod.moby_slot_of(hero);
        if (play.phase != OPENRAC_PLAY_PLAYING || slot < 0 || !mod.hero_pose(pose)
            || (pose.flags & OPENRAC_POSE_BLENDING) || pose.seq >= sequences.size()) {
            clear(mod, play.loads);
            return;
        }
        const auto& keys = sequences[pose.seq];
        if (pose.frame >= keys.size() || pose.next_frame >= keys.size() || !std::isfinite(pose.anim_time)) {
            clear(mod, play.loads);
            return;
        }

        const auto& a = keys[pose.frame];
        const auto& b = keys[pose.next_frame];
        const float t = std::clamp(pose.anim_time, 0.0f, 1.0f);
        for (std::size_t i = 0; i < joints.size(); ++i) {
            auto& poseJoint = joints[i];
            const unsigned joint = kFace[i];
            poseJoint.joint = joint;
            float dot = 0.0f;
            for (unsigned k = 0; k < 4; ++k) dot += a[joint][k] * b[joint][k];
            float norm = 0.0f;
            for (unsigned k = 0; k < 4; ++k) {
                const float q = std::lerp(a[joint][k], dot < 0 ? -b[joint][k] : b[joint][k], t);
                poseJoint.rotation[k] = q;
                norm += q * q;
            }
            norm = std::sqrt(norm);
            if (norm > 0.001f) {
                for (auto& component : poseJoint.rotation) component /= norm;
            } else {
                for (unsigned k = 0; k < 4; ++k) poseJoint.rotation[k] = a[joint][k];
            }
            for (unsigned k = 0; k < 3; ++k)
                poseJoint.translation[k] = std::lerp(a[joint][4 + k], b[joint][4 + k], t);
        }
        if (activeSlot != slot || levelLoad != play.loads) clear(mod, play.loads);
        if (api.moby_set_joint_poses(mod.handle(), slot, joints.data(), joints.size()) == OPENRAC_HOOK_OK) {
            activeSlot = slot;
            levelLoad = play.loads;
            if (!applied) {
                mod.info("Applied the UYA HD facial expressions to Sumo. Going Commando drives the body.");
                applied = true;
            }
        }
    }
};
