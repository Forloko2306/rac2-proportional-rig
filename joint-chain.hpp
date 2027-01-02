// Joints of a moby moved through the game's own list, the one that turns Ratchet's head: the port keeps one list for
// each mod, and the joints that move by themselves (skin-motion.hpp) take it.
#pragma once
#include <algorithm>
#include <array>
#include <cmath>
#include <cstddef>
#include <cstdint>
#include <string>
#include <vector>

#include "openrac/mod.hpp"

class JointChain {
public:
    using Vec = std::array<float, 3>;
    struct Move {
        std::size_t joint;
        Vec by;
        float size = 1.0f;  // Times what the game has there.
        bool operator==(const Move&) const = default;
    };  // In 1024ths of the model's units.

private:
    using gaddr = openrac::gaddr;
    static constexpr gaddr kList = 0x54, kNext = 0x08, kSize = 0x40, kCache = 0x70000000;
    static constexpr std::size_t kEach = 15;  // In a text of the game's memory, 1,023 letters at most.
    static constexpr int kMost = 256, kRoom = 30, kDrawn = 32;  // What is over 32 is left out by the game, wherever it stands.
    static constexpr float kUnseen = 0.02f, kSmall = 0.10f;  // Of a turn, two degrees and eleven.
    // As the game has it: the joint is known by its place in the cache the frame's joints are made in.
    struct Node {
        std::uint8_t part = 0xFF, on = 1, unused[2]{};
        gaddr cache = 0, next = 0, more = 0;
        std::array<float, 4> turn{0, 0, 0, 1}, scale{1, 1, 1, 0}, move{};
    };
    static_assert(sizeof(Node) == kSize);

    openrac::Mod& mod;
    char name;
    std::vector<gaddr> rooms;
    gaddr moby = 0, first = 0, last = 0;
    // The game's own, as they were the last time.
    struct Entry { gaddr node = 0; float much = 0.0f; bool grows = true; int nothing = 0; };
    std::vector<Entry> entries;
    std::vector<Move> held;
    std::array<gaddr, 2> kept{};
    static constexpr int kOver = 3;

    static bool pointer(gaddr a) { return a >= 0x100000 && a < 0x1FF0000 && a % 4 == 0; }

    gaddr room(std::size_t i) {
        while (rooms.size() <= i / kEach) {
            std::string text(1023, '+');
            text[0] = name;
            text[1] = static_cast<char>('A' + rooms.size());
            const auto at = mod.guest_text(text.c_str());
            if (at == 0) return 0;
            rooms.push_back((at + 15) & ~gaddr{15});
        }
        return rooms[i / kEach] + kSize * static_cast<gaddr>(i % kEach);
    }

    // Where the list has `node`: the place that points to it, or 0.
    static gaddr before(openrac::Memory memory, gaddr moby, gaddr node) {
        gaddr at = moby + kList;
        for (int i = 0; i < kMost; ++i) {
            const auto next = memory.read<gaddr>(at);
            if (next == node) return at;
            if (!pointer(next)) return 0;
            at = next + kNext;
        }
        return 0;
    }

    static std::size_t jointOf(openrac::Memory memory, gaddr node) { return (memory.read<gaddr>(node + 4) - kCache) / kSize; }

    // On another head, what moves Ratchet's face shows nothing, but for what skin-motion.hpp reads: eyelids, jaw, eyes.
    static bool face(std::size_t joint) { return joint > 8 && joint < 52; }
    static bool idle(std::size_t joint) { return face(joint) && joint != 10 && joint != 19 && joint != 20 && joint != 22 && joint != 24; }

    // How much an entry changes. An animation that starts or ends has many that change next to nothing.
    static float effect(openrac::Memory memory, gaddr at) {
        if (idle(jointOf(memory, at))) return 0.0f;
        const auto node = memory.read<Node>(at);
        float most = 0.0f;
        for (std::size_t k = 0; k < 3; ++k) {
            if (std::abs(node.scale[k] - 1.0f) > 0.002f) return 1.0f;  // A size always counts.
            most = std::max({most, std::abs(node.turn[k]), std::abs(node.move[k])});
        }
        return most;
    }

    bool mine(gaddr node) const {
        for (const gaddr at : rooms) if (node >= at && node < at + kSize * static_cast<gaddr>(kEach)) return true;
        return false;
    }

    // Takes entries out of the game's list until `most` are left, if that many cannot be seen; says how many are left.
    int trim(openrac::Memory memory, gaddr moby, int most, bool otherHead, bool again) {
        const auto next = [&](gaddr at) { const auto node = memory.read<gaddr>(at); return pointer(node) || mine(node) ? node : 0; };
        const auto drop = [&](gaddr node) {
            gaddr at = moby + kList;
            for (int i = 0; i < kMost && next(at) != 0; ++i, at = next(at) + kNext)
                if (next(at) == node) return memory.write(at, memory.read<gaddr>(node + kNext));
        };
        std::vector<Entry> now;
        gaddr at = moby + kList;
        for (int i = 0; i < kMost && next(at) != 0; ++i, at = next(at) + kNext) {
            Entry entry{next(at)};
            if (mine(entry.node)) continue;
            entry.much = std::find(kept.begin(), kept.end(), entry.node) != kept.end() ? 1.0f : effect(memory, entry.node);
            const auto was = std::find_if(entries.begin(), entries.end(), [&](const Entry& e) { return e.node == entry.node; });
            entry.grows = was == entries.end() || entry.much > was->much || (again && was->grows);
            entry.nothing = entry.much < 1e-6f && was != entries.end() ? was->nothing + (again ? 0 : 1) : 0;
            now.push_back(entry);
        }
        // What an animation that is over left behind goes at once: the next one adds its own before the mods' turn.
        // His face's stay in it for the next blink.
        std::erase_if(now, [&](const Entry& e) {
            const auto joint = jointOf(memory, e.node);
            const bool over = face(joint) ? otherHead && idle(joint) : e.nothing >= kOver;
            if (over) drop(e.node);
            return over;
        });
        // The ones on their way out first.
        std::stable_sort(now.begin(), now.end(), [](const Entry& a, const Entry& b) { return a.grows != b.grows ? a.grows : a.much > b.much; });
        for (std::size_t i = now.size(); i-- > 0 && static_cast<int>(now.size()) > most;)
            if (now[i].much < kUnseen) drop(now[i].node), now.erase(now.begin() + static_cast<std::ptrdiff_t>(i));
        // Still too many: a small movement shows less than a body that changes shape for a frame.
        while (static_cast<int>(now.size()) > most) {
            const auto least = std::min_element(now.begin(), now.end(), [](const Entry& a, const Entry& b) { return a.much < b.much; });
            if (least == now.end() || least->much >= kSmall) break;
            drop(least->node), now.erase(least);
        }
        entries = now;
        return static_cast<int>(now.size());
    }

public:

    JointChain(openrac::Mod& owner, char letter) : mod(owner), name(letter) {}

    // Entries of the game's that stay in its list though they change nothing now: another part of the mod undoes them.
    void keep(const std::array<gaddr, 2>& nodes) { kept = nodes; }

    // Another level: the mobys went with the last one.
    void forget() { moby = first = last = 0, entries.clear(); }

    void off(openrac::Memory memory) {
        if (moby != 0)
            if (const auto at = before(memory, moby, first); at != 0) memory.write(at, memory.read<gaddr>(last + kNext));
        forget();
    }

    // Right before the frame is drawn: what the game added since comes first and may push others over its 32, such as the
    // size of his head under the helmet, which then shows larger for a frame.
    void settle(openrac::Memory memory, gaddr on, bool otherHead) {
        if (moby != 0 && moby == on && !held.empty()) order(memory, kDrawn, otherHead, true);
    }

    bool hold(openrac::Memory memory, gaddr on, const std::vector<Move>& moves, bool otherHead) {
        if (moby != 0 && (moby != on || moves != held)) off(memory);  // Other boots, other legs.
        if (moves.empty()) return true;
        if (moby == 0) {
            if (room(moves.size() - 1) == 0) return false;
            for (std::size_t i = 0; i < moves.size(); ++i) {
                Node node;
                node.cache = kCache + kSize * static_cast<gaddr>(moves[i].joint);
                node.next = i + 1 < moves.size() ? room(i + 1) : 0;
                node.move = {moves[i].by[0], moves[i].by[1], moves[i].by[2], 0.0f};
                node.scale = {moves[i].size, moves[i].size, moves[i].size, 0.0f};
                memory.write(room(i), node);
            }
            moby = on;
            held = moves;
            first = room(0);
            last = room(moves.size() - 1);
        }
        // The game adds its own before them, several at once when he starts to run or blinks: ours go back to the front,
        // so that what is over is of its oldest.
        return order(memory, kRoom, otherHead, false);
    }

private:
    bool order(openrac::Memory memory, int size, bool otherHead, bool again) {
        const auto& moves = held;
        const auto theirs = trim(memory, moby, size - static_cast<int>(moves.size()), otherHead, again);
        if (const auto at = before(memory, moby, first); at != 0) memory.write(at, memory.read<gaddr>(last + kNext));
        const auto rest = memory.read<gaddr>(moby + kList);
        if (rest != 0 && !pointer(rest)) return false;
        // Without room for all of them the last ones wait: the caller has the least important there.
        const auto ours = static_cast<std::size_t>(std::clamp(size - theirs, 1, static_cast<int>(moves.size())));
        for (std::size_t i = 0; i + 1 < ours; ++i) memory.write(room(i) + kNext, room(i + 1));
        last = room(ours - 1);
        memory.write(last + kNext, rest);
        memory.write(moby + kList, first);
        return true;
    }
};
