// What moves on a skin by itself: it blinks and speaks with Ratchet, and its hair swings. The joints of Ratchet's face
// that it has no use for hold these parts (model-import/skin_motion.py says which); here each one gets its place.
#pragma once
#include <algorithm>
#include <array>
#include <cmath>
#include <cstdint>
#include <vector>

#include "openrac/mod.hpp"

#include "skin-parts.hpp"

class SkinMotion {
public:
    using Vec = std::array<float, 3>;
    struct Turn { std::array<Vec, 3> axis{{{1, 0, 0}, {0, 1, 0}, {0, 0, 1}}}; };  // Where the model's axes go.

private:
    static constexpr int kHead = 8;
    static constexpr std::array<int, 8> kSeen{kHead, 22, 24, 10, 6, 1, 19, 20};  // Head, eyelids, jaw, chest, hips and eyes.
    static constexpr float kStiff = 0.11f, kKeep = 0.88f, kHang = 0.035f, kBend = 0.65f, kCarry = 0.65f, kBody = 0.95f, kLegs = 3.5f;
    static constexpr float kFar = 1.0f;  // Moved further than this at once: he was put elsewhere.
    static constexpr float kShut = 0.60f, kClosed = 0.92f, kSpeak = 11.0f, kWide = 24.0f, kMouth = 1.8f, kGazeRest = -0.04f;

    struct State { Turn turn; Vec place{}, tip{}, before{}; float clear = 0.0f; bool known = false; };

    openrac::Mod& mod;
    const skins::Motion* worn = nullptr;
    int on = -1;
    std::vector<int> marks;
    std::array<State, 128> states{};
    Vec chest{}, hips{}, was{};

    static Vec plus(const Vec& a, const Vec& b, float k = 1.0f) { return {a[0] + k * b[0], a[1] + k * b[1], a[2] + k * b[2]}; }
    static float dot(const Vec& a, const Vec& b) { return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]; }
    static Vec cross(const Vec& a, const Vec& b) {
        return {a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]};
    }
    static float size(const Vec& a) { return std::sqrt(dot(a, a)); }
    static Vec sized(const Vec& a, float length) {
        const float now = size(a);
        return now > 1e-6f ? plus({}, a, length / now) : Vec{0, 0, -length};
    }
    static Vec turned(const Turn& t, const Vec& v) { return plus(plus(plus({}, t.axis[0], v[0]), t.axis[1], v[1]), t.axis[2], v[2]); }
    static Vec back(const Turn& t, const Vec& v) { return {dot(t.axis[0], v), dot(t.axis[1], v), dot(t.axis[2], v)}; }

    // Turned by what takes `from` to `to`, both of length 1.
    static Vec bent(const Vec& v, const Vec& from, const Vec& to) {
        const auto pivot = cross(from, to);
        const float c = dot(from, to);
        if (c < -0.999f) return v;
        return plus(plus(plus({}, v, c), cross(pivot, v)), pivot, dot(pivot, v) / (1.0f + c));
    }

    static float ramp(float v, float from, float to) {
        const float t = std::clamp((v - from) / (to - from), 0.0f, 1.0f);
        return t * t * (3.0f - 2.0f * t);
    }

    // As the game stores a turn: glTF's quaternion with x, y and z negated.
    static void store(const Turn& t, float out[4]) {
        const auto m = [&t](int row, int column) { return t.axis[static_cast<std::size_t>(column)][static_cast<std::size_t>(row)]; };
        float q[4];
        const float trace = m(0, 0) + m(1, 1) + m(2, 2);
        if (trace > 0.0f) {
            const float k = std::sqrt(trace + 1.0f) * 2.0f;
            q[3] = k / 4.0f, q[0] = (m(2, 1) - m(1, 2)) / k, q[1] = (m(0, 2) - m(2, 0)) / k, q[2] = (m(1, 0) - m(0, 1)) / k;
        } else {
            const int i = m(0, 0) > m(1, 1) && m(0, 0) > m(2, 2) ? 0 : m(1, 1) > m(2, 2) ? 1 : 2, j = (i + 1) % 3, l = (i + 2) % 3;
            const float k = std::sqrt(std::max(1e-8f, 1.0f + m(i, i) - m(j, j) - m(l, l))) * 2.0f;
            q[i] = k / 4.0f, q[3] = (m(l, j) - m(j, l)) / k, q[j] = (m(j, i) + m(i, j)) / k, q[l] = (m(l, i) + m(i, l)) / k;
        }
        const float n = std::sqrt(q[0] * q[0] + q[1] * q[1] + q[2] * q[2] + q[3] * q[3]);
        for (int k = 0; k < 4; ++k) out[k] = (k < 3 ? -q[k] : q[k]) / n;
    }

    bool seen(std::size_t which, Turn& turn, Vec& place) const {
        float out[16]{};
        if (which >= marks.size() || marks[which] < 0 || !mod.prop_frame(marks[which], out)) return false;
        for (std::size_t a = 0; a < 3; ++a) {
            const Vec axis{out[4 * a], out[4 * a + 1], out[4 * a + 2]};
            if (!(size(axis) > 1e-5f)) return false;
            turn.axis[a] = sized(axis, 1.0f);
        }
        place = {out[12], out[13], out[14]};
        return std::isfinite(place[0] + place[1] + place[2]);
    }

    // Out of the body, a tube from the chest down between the legs; never further than the hair is at rest.
    static Vec clearOf(const Vec& tip, const Vec& top, const Vec& bottom, float away) {
        const auto along = plus(bottom, top, -1.0f);
        const float length = dot(along, along);
        const float t = length > 1e-8f ? std::clamp(dot(plus(tip, top, -1.0f), along) / length, 0.0f, 1.0f) : 0.0f;
        const auto closest = plus(top, along, t), out = plus(tip, closest, -1.0f);
        return size(out) < away ? plus(closest, sized(out, away)) : tip;
    }

public:
    explicit SkinMotion(openrac::Mod& owner) : mod(owner) {}

    // Another level: the marks went with the last one.
    void forget() {
        marks.clear();
        worn = nullptr;
        on = -1;
        states = {};
    }

    void off() {
        if (on >= 0 && mod.api().moby_set_joint_poses != nullptr) mod.api().moby_set_joint_poses(mod.handle(), on, nullptr, 0);
        for (const int prop : marks) if (prop >= 0) mod.prop_remove(prop);
        forget();
    }

    // `parents`: of each of Ratchet's joints; `binds`: where the skin has his chest and hips.
    void frame(const skins::Motion& motion, int slot, float scale, const Vec& down, const std::array<std::uint8_t, 111>& parents,
               const Vec& chestRest, const Vec& hipsRest) {
        if (mod.api().moby_set_joint_poses == nullptr || slot < 0) return;
        if (worn != &motion || on != slot) off();
        if (on < 0) {
            worn = &motion;
            on = slot;
            for (const int joint : kSeen) {
                const int prop = mod.prop_create("mark.glb");
                if (prop >= 0 && mod.prop_attach(prop, slot, joint)) mod.prop_hide(prop, false);
                marks.push_back(prop);
            }
        }
        Turn head, lids[2], jaw, other;
        Vec place{}, unused{};
        const bool live = scale > 1e-4f && seen(0, head, place) && seen(4, other, chest) && seen(5, other, hips);
        if (!live) head = {}, place = {}, scale = 1.0f;
        float shut = 0.0f, wide = 0.0f;
        if (live && seen(1, lids[0], unused) && seen(2, lids[1], unused))
            shut = ramp(0.5f * (dot(lids[0].axis[2], head.axis[2]) + dot(lids[1].axis[2], head.axis[2])), kShut, kClosed);
        if (live && seen(3, jaw, unused))
            wide = kMouth * ramp(57.2958f * std::atan2(-dot(jaw.axis[0], head.axis[2]), dot(jaw.axis[0], head.axis[0])), kSpeak, kWide);
        // Where both eyes look, aside and up from the head's own way.
        float aside = 0.0f, up = 0.0f;
        if (Turn eyes[2]; live && seen(6, eyes[0], unused) && seen(7, eyes[1], unused)) {
            const auto look = back(head, plus(eyes[0].axis[0], eyes[1].axis[0]));
            aside = std::atan2(look[1], look[0]);
            up = std::atan2(look[2], std::hypot(look[0], look[1])) - kGazeRest;
        }
        const bool jumped = !live || size(plus(place, was, -1.0f)) > kFar;
        const auto carried = plus({}, plus(place, was, -1.0f), jumped ? 0.0f : kCarry);  // The hair takes part of his run along.
        was = place;
        const auto legs = plus(hips, sized(plus(hips, chest, -1.0f), kLegs * scale));
        const auto legsRest = plus(hipsRest, sized(plus(hipsRest, chestRest, -1.0f), kLegs));
        const float soft = std::max(0.05f, motion.softness);
        const float most = kBend * std::clamp(soft, 0.3f, 1.6f);
        const auto pull = plus({}, plus(down, turned(head, {0, 0, 1})), kHang * scale * std::min(soft, 2.0f));

        std::vector<openrac_joint_offset> poses;
        poses.reserve(motion.parts.size());
        states[kHead].turn = head;
        states[kHead].place = place;
        for (const auto& part : motion.parts) {
            auto& now = states[static_cast<std::size_t>(part.joint)];
            const bool hangs = part.kind == skins::Part::kHair && part.before >= 0;
            const auto& from = states[static_cast<std::size_t>(hangs ? part.before : kHead)];
            const auto& rest = hangs ? motion.placeOf(part.before) : motion.head;
            now.turn = from.turn;
            now.place = plus(from.place, turned(from.turn, plus(part.place, rest, -1.0f)), scale);
            if (part.kind == skins::Part::kLids || part.kind == skins::Part::kMouth)
                now.place = plus(now.place, turned(head, part.way), scale * (part.kind == skins::Part::kLids ? shut : wide));
            if (part.kind == skins::Part::kEyes) {
                const float y = std::clamp(part.way[0] * aside, -part.way[1], part.way[1]), p = std::clamp(part.way[0] * up, -part.way[2], part.way[2]);
                const float cy = std::cos(y), sy = std::sin(y), cp = std::cos(p), sp = std::sin(p);
                now.turn.axis = {turned(head, {cy * cp, sy * cp, sp}), turned(head, {-sy, cy, 0}), turned(head, {-cy * sp, -sy * sp, cp})};
            }
            if (part.kind == skins::Part::kHair) {
                const float length = scale * size(part.way);
                const auto still = sized(turned(from.turn, part.way), length), target = plus(now.place, still);
                if (jumped || !now.known) {
                    now.tip = now.before = target;
                    now.known = live;
                    const auto tipRest = plus(part.place, part.way), cleared = clearOf(tipRest, chestRest, legsRest, kBody);
                    now.clear = cleared == tipRest ? kBody : [&] {
                        // Inside the tube at rest: it may stay there.
                        float low = 0.0f, high = kBody;
                        for (int k = 0; k < 12; ++k) {
                            const float middle = 0.5f * (low + high);
                            (clearOf(tipRest, chestRest, legsRest, middle) == tipRest ? low : high) = middle;
                        }
                        return low;
                    }();
                } else {
                    const auto speed = plus(now.tip, now.before, -1.0f);
                    now.before = plus(now.tip, carried);
                    now.tip = plus(plus(now.before, speed, kKeep), pull);
                    now.tip = plus(now.tip, plus(target, now.tip, -1.0f), std::min(1.0f, kStiff / soft));
                    now.tip = clearOf(now.tip, chest, legs, now.clear * scale);
                    auto way = sized(plus(now.tip, now.place, -1.0f), 1.0f);
                    const auto straight = sized(still, 1.0f);
                    const float bend = std::acos(std::clamp(dot(way, straight), -1.0f, 1.0f));
                    if (bend > most) way = sized(plus(plus({}, straight, std::sin(bend - most)), way, std::sin(most)), 1.0f);
                    now.tip = plus(now.place, way, length);
                    for (auto& axis : now.turn.axis) axis = bent(axis, straight, way);
                }
            }
        }
        for (const auto& part : motion.parts) {
            const auto& now = states[static_cast<std::size_t>(part.joint)];
            const auto& parent = states[parents[static_cast<std::size_t>(part.joint)]];
            openrac_joint_offset pose{};
            pose.joint = static_cast<std::uint32_t>(part.joint);
            Turn local;
            for (std::size_t a = 0; a < 3; ++a) local.axis[a] = back(parent.turn, now.turn.axis[a]);
            store(local, pose.rotation);
            const auto at = back(parent.turn, plus(now.place, parent.place, -1.0f));
            for (std::size_t k = 0; k < 3; ++k) pose.translation[k] = at[k] / scale;
            poses.push_back(pose);
        }
        mod.api().moby_set_joint_poses(mod.handle(), slot, poses.data(), static_cast<int>(poses.size()));
    }
};