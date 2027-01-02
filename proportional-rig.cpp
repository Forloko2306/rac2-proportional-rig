// Retarget the imported proportions after the native animation has been evaluated.
#include <algorithm>
#include <array>
#include <cmath>
#include <cstdint>
#include <memory>
#include <string>
#include <string_view>
#include <vector>
#include "openrac/games/rac2.hpp"
#include "openrac/mod.hpp"
#include "animation-keys.hpp"
#include "automatic-import.hpp"
#include "joint-chain.hpp"
#include "skin-motion.hpp"

using JointPositions = automatic_import::Pivots;
#if __has_include("local-looks.hpp")
#include "local-looks.hpp"
#else
// The looks of one's own that need more than the import gives: none here.
namespace local_looks {
constexpr int kPlainBoots = -1, kExpressions = -1;
constexpr bool fitsBoots(int) { return false; }
inline bool sandals(std::string_view) { return false; }
inline const JointPositions* rigOf(int) { return nullptr; }
struct Expressions {
    bool load(const std::filesystem::path&) { return false; }
    void apply(openrac::Mod&, openrac::gaddr, const openrac_play_status&) {}
    void clear(openrac::Mod&, unsigned) {}
};
}
#endif

namespace {
using openrac::gaddr;
constexpr gaddr kHero = 0x189E20;
constexpr gaddr kBootSlot = kHero + 0x1270;
constexpr gaddr kHeroMoby = 0x18C0B0;
constexpr gaddr kSelectedLook = 0x1A7290;
constexpr std::uint16_t kArmorBoot = 2675;
constexpr std::array<unsigned, 2> kAnkleJoints{94, 100};
constexpr std::array kVisibleFootScale{1.0f, 1.0f, 1.0f};
constexpr float kBootedShinLength = .82f;
constexpr float kLiftInsideBoot = .90f * 1024.0f;
constexpr int kListed = 64;  // The joints that JointChain moves stand before the game's own.
// The joints that Ratchet's animations may place themselves, whatever his skeleton says: back, neck and head, then
// shoulders, elbows, wrists and legs.
constexpr std::array<unsigned, 20> kPlaced{1, 2, 3, 4, 5, 6, 7, 8, 52, 54, 56, 72, 74, 76, 92, 93, 94, 98, 99, 100};

bool pointer(gaddr address) {
    return address >= 0x100000 && address < 0x1FF0000 && (address & 3) == 0;
}
// An entry of the game's list of joints. The ones JointChain adds are kept above the game's memory, and come first.
bool listed(gaddr node) {
    return (pointer(node) || node >= 0xE0000000u) && node % 16 == 0;
}
struct BindChange { gaddr address; float original, applied; };
struct PreviewBoot { gaddr moby, cls; std::uint16_t type; };
struct AnkleChange {
    gaddr modifier, offset;
    std::array<float, 3> original, applied;
};

// Space levels fly the ship (Feltzin, Hrugis, Gorn, Wupash Nebula): Ratchet is not on foot.
bool shipLevel(int level) {
    return level == 5 || level == 10 || level == 15 || level == 25;
}
// Ratchet's own class (111 joints). Anything else is not the on-foot hero.
bool ratchetMoby(openrac::Memory memory, gaddr moby) {
    if (!pointer(moby)) return false;
    const auto cls = memory.read<gaddr>(moby + 0x24);
    return pointer(cls) && memory.read<std::uint8_t>(cls + 8) == 111;
}

// Of each joint, the one it hangs from, as the model in the game has it.
bool parentsOf(openrac::Memory memory, gaddr table, std::array<std::uint8_t, 111>& parents) {
    parents[0] = 0;
    for (unsigned joint = 1; joint < parents.size(); ++joint) {
        const auto parent = (memory.read<std::uint32_t>(table + joint * 16 + 12) & 0xFFFF) / 0x40;
        if (parent >= joint) return false;
        parents[joint] = static_cast<std::uint8_t>(parent);
    }
    return true;
}
bool bootModel(std::uint16_t type) {
    return type == kArmorBoot || type == 3696 || type == 173 || type == 195;
}

bool footJoint(unsigned joint) {
    return (joint >= 94 && joint <= 97) || (joint >= 100 && joint <= 103);
}

// Hip, knee and ankle of both legs.
bool legJoint(unsigned joint) {
    return (joint >= 92 && joint <= 94) || (joint >= 98 && joint <= 100);
}

class ProportionalRig {
    openrac::Mod& mod;
    automatic_import::Looks automaticLooks;
    automatic_import::Rigs automaticRigs;
    automatic_import::Motions automaticMotions;
    JointChain chain, standby;
    SkinMotion moves;
    AnimationKeys keys;
    int keysLook = -1;
    gaddr keysClass = 0;
    std::vector<BindChange> bindChanges;
    std::vector<PreviewBoot> previewBoots;
    std::array<AnkleChange, 2> ankleChanges{};
    std::array<int, 2> sceneShoes{-1, -1};
    gaddr ankleHero = 0;
    unsigned loads = ~0u;
    bool offsetsApplied = false, bootsHidden = false;
    int actorRigSlot = -1;
    local_looks::Expressions expressions;

    bool importedFootwear(int look) const {
        return local_looks::fitsBoots(look) || (look >= 200 && look < static_cast<int>(automaticLooks.all.size())
                                      && automaticLooks.all[look]);
    }

    // Its feet in a scene are the scene's own shoes, given its sandals.
    bool sandalsLook(int look) const {
        return look >= 232 && look < static_cast<int>(automaticLooks.sandals.size()) && automaticLooks.sandals[look];
    }

    void clearSceneShoes() {
        for (auto& prop : sceneShoes) {
            if (prop >= 0) mod.prop_remove(prop);
            prop = -1;
        }
    }

    void showSceneShoes(openrac::Memory memory, const std::array<gaddr, 2>& boots) {
        // The landing renders shoes as separate objects. Give those same objects
        // the imported model's sandals so the scene still drives their movement.
        std::array<openrac_moby_visual, 2> hidden{};
        unsigned count = 0;
        for (unsigned side = 0; side < boots.size(); ++side) {
            const auto shoe = boots[side];
            auto& prop = sceneShoes[side];
            if (!shoe || memory.read<std::uint16_t>(shoe + 0xAA) != kArmorBoot) {
                if (prop >= 0) mod.prop_hide(prop);
                continue;
            }
            if (prop < 0) prop = mod.prop_create("nocturne-shoes/foot-" + std::to_string(side) + ".glb");
            if (prop < 0) continue;
            const float scale = memory.read<float>(shoe + 0x2C);
            float matrix[16]{};
            for (unsigned column = 0; column < 3; ++column) {
                for (unsigned row = 0; row < 3; ++row)
                    matrix[column * 4 + row] = memory.read<float>(shoe + 0xC0 + column * 16 + row * 4) * scale;
                matrix[12 + column] = memory.read<float>(shoe + 0x10 + column * 4);
            }
            matrix[15] = 1.0f;
            if (mod.prop_pose(prop, matrix) && mod.prop_hide(prop, false)) hidden[count++] = {shoe, -1, 0.0f};
        }
        mod.moby_visuals(hidden.data(), count);
    }

    void restorePreviewBoots(openrac::Memory memory) {
        for (const auto& boot : previewBoots) {
            if (memory.read<gaddr>(boot.moby + 0x24) == boot.cls &&
                memory.read<std::uint16_t>(boot.moby + 0xAA) == boot.type) {
                const auto flags = memory.read<std::uint16_t>(boot.moby + 0x34);
                if (flags & 1) memory.write<std::uint16_t>(boot.moby + 0x34, flags & ~1u);
            }
        }
        previewBoots.clear();
    }
    std::array<gaddr, 2> equippedBoots(openrac::Memory memory) const {
        std::array<gaddr, 2> result{};
        if (memory.read<std::uint8_t>(0x18C0D4) != 0) return result;
        if (memory.read<std::uint8_t>(kBootSlot + 0x1A)) return result;
        for (unsigned part = 0; part < result.size(); ++part) {
            const auto moby = memory.read<gaddr>(kBootSlot + part * 4);
            if (!pointer(moby) || memory.read<std::uint8_t>(moby + 0x20) >= 0x80 ||
                !bootModel(memory.read<std::uint16_t>(moby + 0xAA)) ||
                !(memory.read<float>(moby + 0x2C) > 0.0f)) continue;
            result[part] = moby;
        }
        return result;
    }
    static bool specialBoots(openrac::Memory memory, const std::array<gaddr, 2>& boots) {
        return std::all_of(boots.begin(), boots.end(), [&](gaddr boot) {
            return boot && memory.read<std::uint16_t>(boot + 0xAA) != kArmorBoot;
        });
    }

    static bool ankleModifier(openrac::Memory memory, gaddr node, unsigned part) {
        return pointer(node) && memory.read<std::uint8_t>(node + 3) == 0
            && memory.read<gaddr>(node + 4) == 0x70000000u + kAnkleJoints[part] * 0x40;
    }

    void restoreAnkles(openrac::Memory memory) {
        // Put the native values back wherever our values still sit, even when the
        // manipulator has left the hero's list since (a change of mode, the ship):
        // a 1.0 left behind there is later read by the game as an address.
        for (const auto& ankle : ankleChanges) {
            if (pointer(ankle.modifier)
                && memory.read<std::array<float, 3>>(ankle.modifier + ankle.offset) == ankle.applied) {
                memory.write(ankle.modifier + ankle.offset, ankle.original);
            }
        }
        ankleHero = 0;
        ankleChanges = {};
    }

    // Who the frame draws as Ratchet. He is hidden himself while a scene plays him with a copy of his class
    // (made for the scene, or placed by the level for it). `waiting`, if any, is the one the next shot may show.
    struct Actors { gaddr drawn, waiting; };
    Actors sceneActors(openrac::Memory memory, gaddr hero) const {
        // Where one plays Clank, Ratchet is only what the level or the scene places: the prison of Aranos.
        const bool played = ratchetMoby(memory, hero);
        const int heroClass = played ? memory.read<std::uint16_t>(hero + 0xAA) : 0;
        const int heroSlot = mod.moby_slot_of(hero);
        if (heroSlot < 0) return {hero, 0};
        const auto at = [&](int slot) { return static_cast<gaddr>(static_cast<std::int64_t>(hero) + 0x100 * (slot - heroSlot)); };
        int drawn = -1, playing = -1, open = -1, any = -1;
        bool heroDrawn = false;
        for (const auto& moby : mod.moby_list()) {
            if (moby.slot == heroSlot) heroDrawn = (moby.flags & OPENRAC_MOBY_DRAWN) && !(moby.flags & OPENRAC_MOBY_HIDDEN);
            if (moby.slot < 0 || moby.slot == heroSlot || moby.oclass != heroClass || (moby.flags & OPENRAC_MOBY_DEAD)) continue;
            if (!ratchetMoby(memory, at(moby.slot))) continue;  // A free place has no class, which reads as his.
            if (any < 0) any = moby.slot;
            if (moby.flags & OPENRAC_MOBY_HIDDEN) continue;
            if (open < 0) open = moby.slot;
            if (moby.flags & OPENRAC_MOBY_DRAWN) { drawn = moby.slot; break; }
            if (moby.flags & OPENRAC_MOBY_SCENE) playing = moby.slot;
        }
        const int found = drawn >= 0 ? drawn : playing >= 0 ? playing : open >= 0 ? open : any;
        if (found < 0) return {played ? hero : 0, 0};
        const auto copy = at(found);
        // The level may keep another one, hidden, for another moment.
        if (!played) return {copy, any != found ? at(any) : 0};
        // Out of the shot, nobody is drawn: the copy keeps its shape for when the camera is back on it.
        return drawn < 0 && playing < 0 && heroDrawn ? Actors{hero, copy} : Actors{copy, hero};
    }
    gaddr sceneActor(openrac::Memory memory, gaddr hero) const { return sceneActors(memory, hero).drawn; }
    // Ratchet is there, but someone else is played.
    bool aside(openrac::Memory memory, const openrac_play_status& play, gaddr hero) const {
        return (play.phase == OPENRAC_PLAY_PLAYING || play.phase == OPENRAC_PLAY_SCENE) && pointer(hero) && !ratchetMoby(memory, hero)
            && mod.moby_slot_of(hero) >= 0 && sceneActor(memory, hero) != 0;
    }
    // His shoes are not among what the hero wears: the level has them by their class.
    void showFeetAside() {
        std::vector<openrac_moby_visual> hidden;
        bool special = false;
        const auto hero = mod.memory().read<gaddr>(kHeroMoby);
        const int slot = mod.moby_slot_of(hero);
        for (const auto& moby : mod.moby_list()) {
            if (moby.slot < 0 || (moby.flags & (OPENRAC_MOBY_DEAD | OPENRAC_MOBY_HIDDEN)) || !bootModel(static_cast<std::uint16_t>(moby.oclass))) continue;
            special |= moby.oclass != kArmorBoot;
            if (moby.oclass == kArmorBoot)
                hidden.push_back({static_cast<gaddr>(static_cast<std::int64_t>(hero) + 0x100 * (moby.slot - slot)), -1, 0.0f});
        }
        if (special) hidden.clear();
        bootsHidden = mod.moby_visuals(hidden.data(), static_cast<unsigned>(hidden.size())) && !special;
    }
    // How much smaller the feet are in a scene, whose ankles are as high as Ratchet's.
    float sceneFootSize(openrac::Memory memory, gaddr actor, int look) const {
        const auto index = static_cast<std::size_t>(look - 232);
        if (look < 232 || index >= automaticRigs.size() || !automaticRigs[index]) return 1.0f;
        const auto common = memory.read<gaddr>(memory.read<gaddr>(actor + 0x24) + 0x18);
        std::array<std::uint8_t, 111> parents{};
        if (!pointer(common) || !parentsOf(memory, common, parents)) return 1.0f;
        float height = 0.0f;
        for (unsigned joint = kAnkleJoints[0];; joint = parents[joint]) {
            height += memory.read<float>(common + joint * 16 + 8) / 1024.0f;
            if (joint == 0) break;
        }
        const float own = (*automaticRigs[index])[kAnkleJoints[0]][2];
        return height > 0.0f && own > 0.0f ? std::clamp(height / own, 0.5f, 1.0f) : 1.0f;
    }

    // Undoes, on the copy of Ratchet that a scene draws, the size the game gives to what its shoes cover.
    void sceneFeet(openrac::Memory memory, gaddr actor, int look, std::vector<JointChain::Move>& moves) const {
        if (!bootsHidden) return;
        const float size = sceneFootSize(memory, actor, look);
        auto node = memory.read<gaddr>(actor + 0x54);
        for (int count = 0; count < kListed && listed(node); ++count, node = memory.read<gaddr>(node + 8))
            for (unsigned part = 0; part < kAnkleJoints.size(); ++part)
                if (const float now = memory.read<float>(node + 0x20); ankleModifier(memory, node, part) && now > .009f && now < .011f)
                    moves.push_back({kAnkleJoints[part], {}, size / now});
    }

    void showImportedFeet(openrac::Memory memory, gaddr hero, const std::array<gaddr, 2>& boots,
                          bool tuckIntoBoots) {
        // Replace only the armor's shoe shells. Special boots keep their models,
        // with the hidden ankle geometry tucked inside before the frame is drawn.
        std::array<openrac_moby_visual, 2> hidden{};
        unsigned hiddenCount = 0;
        for (unsigned part = 0; part < boots.size(); ++part) {
            const auto moby = boots[part];
            if (moby && memory.read<std::uint16_t>(moby + 0xAA) == kArmorBoot)
                hidden[hiddenCount++] = {moby, -1, 0.0f};
        }
        const bool hideArmor = mod.moby_visuals(hidden.data(), hiddenCount) && hiddenCount != 0;
        bootsHidden = hideArmor;
        if (hero == 0 || (!hideArmor && !tuckIntoBoots)) return;

        ankleHero = hero;
        auto node = memory.read<gaddr>(hero + 0x54);
        for (int count = 0; count < kListed && listed(node); ++count, node = memory.read<gaddr>(node + 8)) {
            for (unsigned part = 0; part < boots.size(); ++part) {
                if (!boots[part] || !ankleModifier(memory, node, part)) continue;
                const bool armor = memory.read<std::uint16_t>(boots[part] + 0xAA) == kArmorBoot;
                if (armor ? !hideArmor : !tuckIntoBoots) continue;
                const auto scale = memory.read<std::array<float, 3>>(node + 0x20);
                if (!std::all_of(scale.begin(), scale.end(), [](float value) { return value > .009f && value < .011f; }))
                    continue;
                const gaddr offset = armor ? 0x20 : 0x30;
                const auto original = armor ? scale : memory.read<std::array<float, 3>>(node + offset);
                auto applied = armor ? kVisibleFootScale : original;
                if (!armor) applied[2] += kLiftInsideBoot;
                ankleChanges[part] = {node, offset, original, applied};
                memory.write(node + offset, applied);
            }
        }
    }
    void hidePreviewBoots(openrac::Memory memory) {
        // The armor vendor owns a separate, contiguous list of preview mobys.
        const auto vendor = mod.relocate(0x21F1C0);
        if (!pointer(vendor) || memory.read<int>(vendor + 0x50) != 3) return;
        const auto objects = memory.read<gaddr>(vendor + 0x2C);
        const auto count = memory.read<unsigned>(vendor + 0x34);
        if (!pointer(objects) || count == 0 || count > 8 || !pointer(objects + count * 0x100)) return;
        for (unsigned part = 0; part < count; ++part) {
            const auto moby = objects + part * 0x100;
            const auto type = memory.read<std::uint16_t>(moby + 0xAA);
            const auto flags = memory.read<std::uint16_t>(moby + 0x34);
            const auto cls = memory.read<gaddr>(moby + 0x24);
            if (!bootModel(type) || (flags & 1) || !pointer(cls)) continue;
            previewBoots.push_back({moby, cls, type});
            memory.write<std::uint16_t>(moby + 0x34, flags | 1);
        }
    }

    void restoreBind(openrac::Memory memory) {
        for (const auto& change : bindChanges) {
            if (memory.read<float>(change.address) == change.applied)
                memory.write(change.address, change.original);
        }
        bindChanges.clear();
    }
    void changeBind(openrac::Memory memory, gaddr address, float applied) {
        const float original = memory.read<float>(address);
        if (original == applied) return;
        memory.write(address, applied);
        bindChanges.push_back({address, original, applied});
    }
    void clearOffsets() {
        if (offsetsApplied && mod.hero_set_joints({})) offsetsApplied = false;
        if (actorRigSlot >= 0) {
            mod.moby_set_joints(actorRigSlot, {});
            actorRigSlot = -1;
        }
    }
    // Neither the proportions nor the movements of an imported character.
    void release() {
        clearOffsets();
        moves.off();
        chain.off(mod.memory());
        standby.off(mod.memory());
        // While a level is read in, its memory is no longer theirs.
        if (mod.play_status().phase == OPENRAC_PLAY_LOADING) keys.forget();
        else keys.off(mod.memory());
    }
    // The sizes and places that the animations give themselves, for who is drawn and who waits.
    void fitKeys(openrac::Memory memory, int look, gaddr cls, gaddr moby, gaddr waiting, const AnimationKeys::Joints& joints) {
        if (keysLook != look || keysClass != cls) keys.off(memory);
        keysLook = look;
        keysClass = cls;
        keys.fit(memory, moby, joints);
        if (waiting != 0 && waiting != moby && ratchetMoby(memory, waiting)) keys.fit(memory, waiting, joints);
    }
    // Between two planets, and in the scene that follows Aranos: no level is there, so the port has no slots, and Ratchet
    // himself sits in the ship. While the next level is read in, what he was is written over.
    bool flight(openrac::Memory memory, const openrac_play_status& play, gaddr hero) const {
        const auto address = mod.relocate(0x1A8BB0);
        return play.phase == OPENRAC_PLAY_LOADING && pointer(address) && memory.read<int>(address) == 2
            && ratchetMoby(memory, hero) && mod.moby_slot_of(hero) < 0;
    }
    // Where nothing can hold the joints of an imported face, Ratchet's own talking would pull at it: in the frames of
    // his animation these joints are put at rest. The game reads them anew for each flight, a part at a time.
    static void restFace(openrac::Memory memory, gaddr moby, const JointPositions& at, const std::array<std::uint8_t, 111>& parents) {
        // His upper eyelids and what hangs from them are turned at rest, and no import uses them.
        const auto stays = [](unsigned joint) { return joint < 9 || joint > 51 || (joint >= 21 && joint <= 24); };
        const auto frame = [&](gaddr node) {
            if (!pointer(node) || memory.read<std::uint16_t>(node + 8) != 111 * 8) return;
            const unsigned sizes = memory.read<std::uint16_t>(node + 10), from = memory.read<std::uint16_t>(node + 12);
            const unsigned places = memory.read<std::uint16_t>(node + 14);
            if (from != 111 * 8 + sizes * 8 || sizes > 111 || places > 111) return;
            const gaddr turns = node + 16;
            for (unsigned joint = 9; joint <= 51; ++joint)
                if (!stays(joint)) memory.write(turns + joint * 8, std::array<std::int16_t, 4>{0, 0, 0, 0x7FFF});
            for (unsigned i = 0; i < sizes + places; ++i) {
                const gaddr entry = turns + 111 * 8 + i * 8;
                const unsigned joint = memory.read<std::uint8_t>(entry + 6);
                if (stays(joint)) continue;
                std::array<std::int16_t, 3> value{4096, 4096, 4096};
                if (i >= sizes)
                    for (unsigned axis = 0; axis < 3; ++axis)
                        value[axis] = static_cast<std::int16_t>(std::clamp((at[joint][axis] - at[parents[joint]][axis]) * 1024.0f, -32767.0f, 32767.0f));
                memory.write(entry, value);
            }
        };
        const auto cls = memory.read<gaddr>(moby + 0x24);
        for (const unsigned which : {0x42u, 0x43u}) {
            const auto sequence = memory.read<gaddr>(cls + 0x48 + 4 * memory.read<std::uint8_t>(moby + which));
            if (!pointer(sequence)) continue;
            const unsigned count = memory.read<std::uint8_t>(sequence + 0x10);
            for (unsigned i = 0; i < count; ++i) frame(memory.read<gaddr>(sequence + 0x1C + 4 * i) & 0x0FFFFFFFu);
        }
        for (const unsigned now : {0x58u, 0x5Cu}) frame(memory.read<gaddr>(moby + now) & 0x0FFFFFFFu);
    }
    bool armorVendor(openrac::Memory memory) {
        const auto address = mod.relocate(0x1A8BB0);
        int mode = pointer(address) ? memory.read<int>(address) : -1;
        if (mode < 0 || mode > 16) mode = memory.read<int>(0x1A8F00);
        return mode == 5;
    }
    void updateFootwear() {
        auto memory = mod.memory();
        const auto play = mod.play_status();
        const auto hero = memory.read<gaddr>(kHeroMoby);
        const auto look = memory.read<int>(kSelectedLook);
        if (loads == play.loads && importedFootwear(look) && aside(memory, play, hero)) {
            clearSceneShoes();
            return showFeetAside();
        }
        if (play.phase == OPENRAC_PLAY_SCENE && sandalsLook(look) && pointer(hero)) {
            if (loads == play.loads) showSceneShoes(memory, equippedBoots(memory));
            else mod.moby_visuals(nullptr, 0);
            return;
        }
        if (loads == play.loads) clearSceneShoes();
        if (play.level < 0 || play.phase == OPENRAC_PLAY_LOADING || !pointer(hero)
            || (shipLevel(play.level) && play.phase != OPENRAC_PLAY_SCENE) || !ratchetMoby(memory, hero)
            || !importedFootwear(look)
            || armorVendor(memory)) {
            mod.moby_visuals(nullptr, 0);
            bootsHidden = false;
            return;
        }
        const auto boots = equippedBoots(memory);
        const bool fitGadgetBoots = local_looks::fitsBoots(look) || sandalsLook(look);
        // A scene draws a copy of him, and the game hides the feet of that one again on each frame: sceneFeet().
        const bool copy = play.phase == OPENRAC_PLAY_SCENE && sceneActor(memory, hero) != hero;
        showImportedFeet(memory, copy ? 0 : hero, boots, fitGadgetBoots && specialBoots(memory, boots));
    }
public:
    ProportionalRig(openrac::Mod& owner, automatic_import::Looks looks, const std::filesystem::path& folder,
                    const std::filesystem::path& packs)
        : mod(owner), automaticLooks(looks),
          automaticRigs(automatic_import::readRigs(folder.parent_path() / "rac2-model-swap-framework", looks.all)),
          automaticMotions(automatic_import::readMotions(packs, automaticRigs)), chain(owner, 'g'), standby(owner, 'h'), moves(owner) {
        if (expressions.load(folder)) mod.info("Loaded an expression bank.");
        const auto imported = std::count_if(automaticRigs.begin(), automaticRigs.end(),
            [](const auto& rig) { return rig.has_value(); });
        if (imported)
            mod.info("Loaded original proportions for " + std::to_string(imported) + " imported looks.");
        const auto moving = std::count_if(automaticMotions.begin(), automaticMotions.end(),
            [](const auto& motion) { return !motion.parts.empty(); });
        if (moving)
            mod.info("Faces or hair that move: " + std::to_string(moving) + ".");
    }
    ~ProportionalRig() {
        clearOffsets();
        expressions.clear(mod, mod.play_status().loads);
        if (loads == mod.play_status().loads) {
            moves.off();
            chain.off(mod.memory());
            standby.off(mod.memory());
            keys.off(mod.memory());
            clearSceneShoes();
            restoreBind(mod.memory());
            restorePreviewBoots(mod.memory());
            restoreAnkles(mod.memory());
        }
    }
    void updateHero(openrac::Original<void()> original) {
        if (loads == mod.play_status().loads) restoreAnkles(mod.memory());
        original();
        // Hero_Update rewrites the native ankle modifiers before the frame is
        // captured. The frame callback runs after that capture.
        updateFootwear();
        if (loads == mod.play_status().loads) {
            auto memory = mod.memory();
            chain.keep({ankleChanges[0].modifier, ankleChanges[1].modifier});
            chain.settle(memory, memory.read<gaddr>(kHeroMoby), true);
        }
    }
    void tick() {
        auto memory = mod.memory();
        const auto play = mod.play_status();
        if (play.loads == loads) {
            restoreBind(memory);
            restorePreviewBoots(memory);
            restoreAnkles(memory);
        }
        else {
            bindChanges.clear();
            previewBoots.clear();
            ankleHero = 0;
            ankleChanges = {};
            sceneShoes = {-1, -1};
            actorRigSlot = -1;
            chain.forget();
            standby.forget();
            moves.forget();
            keys.forget();
            loads = play.loads;
        }
        updateFootwear();
        const auto look = memory.read<int>(kSelectedLook);
        const bool isAside = aside(memory, play, memory.read<gaddr>(kHeroMoby));
        const bool sandals = sandalsLook(look) && !isAside;
        const bool fitGadgetBoots = local_looks::fitsBoots(look) || sandals;
        const bool inVendor = play.level >= 0 && armorVendor(memory);
        if (inVendor && (look == local_looks::kPlainBoots || importedFootwear(look))) hidePreviewBoots(memory);
        const auto boots = play.level >= 0 && play.phase != OPENRAC_PLAY_LOADING
            && (look == local_looks::kPlainBoots || fitGadgetBoots)
            ? equippedBoots(memory) : std::array<gaddr, 2>{};
        const auto hero = memory.read<gaddr>(kHeroMoby);
        if (look == local_looks::kExpressions && pointer(hero) && !inVendor) {
            release();
            expressions.apply(mod, hero, play);
            return;
        }
        expressions.clear(mod, play.loads);
        const int rigIndex = look >= 232 ? look - 232 : -1;
        const bool importedRig = rigIndex >= 0 && rigIndex < static_cast<int>(automaticRigs.size())
                                 && automaticRigs[rigIndex].has_value();
        const JointPositions* authored = importedRig ? &*automaticRigs[rigIndex]
            : local_looks::rigOf(look);
        auto actor = isAside ? sceneActor(memory, hero) : hero;
        int previewSlot = -1;
        if (inVendor && importedRig) {
            const auto vendor = mod.relocate(0x21F1C0);
            const auto objects = pointer(vendor) ? memory.read<gaddr>(vendor + 0x2C) : 0;
            const auto count = pointer(vendor) ? memory.read<unsigned>(vendor + 0x34) : 0;
            if (pointer(objects) && count <= 8) {
                for (unsigned i = 0; i < count; ++i) {
                    const auto candidate = objects + i * 0x100;
                    if (memory.read<std::uint16_t>(candidate + 0xAA) == 6000 + look) {
                        previewSlot = mod.moby_slot_of(candidate);
                        if (previewSlot >= 0) actor = candidate;
                        break;
                    }
                }
            }
        }
        if (!authored || play.level < 0 || !pointer(actor) || (inVendor && previewSlot < 0)) {
            release();
            return;
        }
        const bool inFlight = flight(memory, play, hero);
        const auto cls = play.phase == OPENRAC_PLAY_LOADING && !inFlight ? 0 : memory.read<gaddr>(actor + 0x24);
        if (!pointer(cls) || memory.read<std::uint8_t>(cls + 8) != 111) {
            release();
            return;
        }
        const auto inverse = memory.read<gaddr>(cls + 0x14);
        const auto common = memory.read<gaddr>(cls + 0x18);
        std::array<std::uint8_t, 111> parents{};
        if (!pointer(inverse) || !pointer(common) || !parentsOf(memory, common, parents)) {
            release();
            return;
        }
        // The boot shells use stock ankle and toe pivots. Keep the authored
        // hips and knees when an imported model wears gadget boots.
        const bool fittedGadgets = fitGadgetBoots && specialBoots(memory, boots);
        // In a cutscene the joints go on the moby the scene draws, by slot (not through
        // Hero_Update). JaneDoeNocturne's feet stay in the scene's shoe objects, which carry
        // her sandals (updateFootwear).
        const bool inScene = (play.phase == OPENRAC_PLAY_SCENE || inFlight || isAside) && !inVendor;
        const bool sceneLegAnchors = sandals && inScene;
        const bool fittedBoots = fittedGadgets || ((look == local_looks::kPlainBoots || sceneLegAnchors)
            && std::all_of(boots.begin(), boots.end(), pointer));
        auto targets = *authored;
        if (fittedBoots || sceneLegAnchors) {
            std::array<std::array<float, 3>, 111> native{};
            for (unsigned joint = 0; joint <= 103; ++joint) {
                const int parent = joint ? parents[joint] : -1;
                for (unsigned axis = 0; axis < 3; ++axis) {
                    native[joint][axis] = memory.read<float>(common + joint * 16 + axis * 4) / 1024.0f
                        + (parent < 0 ? 0.0f : native[parent][axis]);
                }
            }
            const unsigned firstFittedJoint = fitGadgetBoots ? 2 : 0;
            for (unsigned leg : {92u, 98u}) {
                const unsigned from = leg + firstFittedJoint;
                std::copy_n(native.begin() + from, 6 - firstFittedJoint, targets.begin() + from);
            }
        }
        // The upper eyelids' joints are turned at rest. The place of what hangs from one, and the joint's own bind
        // translation, are in its frame. The hand-made rigs were measured without it, and hold nothing there.
        const auto turned = [&](int joint, const std::array<float, 3>& point) {
            if (!importedRig || joint < 0) return point;
            const auto matrix = inverse + joint * 64;
            std::array<float, 3> result{};
            for (unsigned k = 0; k < 3; ++k)
                for (unsigned axis = 0; axis < 3; ++axis)
                    result[k] += memory.read<float>(matrix + (4 * axis + k) * 4) * point[axis];
            return result;
        };
        std::vector<openrac_joint_offset> offsets;
        for (unsigned joint = 0; joint < 111; ++joint) {
            openrac_joint_offset offset{};
            offset.joint = joint;
            offset.rotation[3] = 1.0f;
            const int parent = joint ? parents[joint] : -1;
            bool moved = false;
            auto place = targets[joint];
            if (parent >= 0)
                for (unsigned axis = 0; axis < 3; ++axis) place[axis] -= targets[parent][axis];
            const auto local = turned(parent, place);
            for (unsigned axis = 0; axis < 3; ++axis) {
                offset.translation[axis] = local[axis] - memory.read<float>(common + joint * 16 + axis * 4) / 1024.0f;
                moved |= std::abs(offset.translation[axis]) > .00001f;
            }
            if (moved) offsets.push_back(offset);
        }
        int poseSlot = previewSlot;
        if (inScene) {
            poseSlot = mod.moby_slot_of(sceneActor(memory, hero));
            if (poseSlot < 0) poseSlot = mod.moby_slot_of(actor);
        }
        const bool fitLegs = inScene && importedRig && !fittedBoots && !sceneLegAnchors;
        // A scene places the drawn copy for Ratchet's own legs and the engine gives no way to
        // read its joints back: moving the root, pelvis or legs lifts the body off the ground.
        // In a scene those stay native, and the torso, arms and head take the authored shape. The legs are then fitted
        // to Ratchet's bones below; the toes only follow the foot and keep theirs.
        if (inScene)
            std::erase_if(offsets, [&](const openrac_joint_offset& o) {
                return o.joint <= 1 || (legJoint(o.joint) && (!fitLegs || (o.joint != 92 && o.joint != 98)))
                    || (!importedRig && footJoint(o.joint));
            });
        // The hips go where the pelvis has them, and the knees back by as much, which leaves the feet on the ground.
        std::array<std::array<float, 3>, 111> shinBy{};
        if (fitLegs)
            for (const unsigned hip : {92u, 98u})
                if (const auto at = std::find_if(offsets.begin(), offsets.end(), [&](const auto& o) { return o.joint == hip; }); at != offsets.end()) {
                    openrac_joint_offset knee = *at;
                    knee.joint = hip + 1;
                    for (unsigned axis = 0; axis < 3; ++axis) shinBy[hip + 1][axis] = knee.translation[axis] = -knee.translation[axis];
                    offsets.push_back(knee);
                }
        const auto* motion = importedRig && !automaticMotions[rigIndex].parts.empty() ? &automaticMotions[rigIndex] : nullptr;
        AnimationKeys::Joints fitted{};
        for (unsigned joint = 0; joint < fitted.size(); ++joint)
            fitted[joint].even = joint > 8 && joint < 52 ? motion != nullptr && motion->drives(joint) : !footJoint(joint);
        if (motion != nullptr || inFlight) {
            // The port keeps one list for each mod, which what moves by itself takes: the body then goes by the game's own
            // list, and by the skeleton for the joints that no animation places.
            clearOffsets();
            // Without a slot nothing can move by itself: face and hair then take their place at rest.
            const int slot = inFlight ? -1 : poseSlot >= 0 ? poseSlot : mod.moby_slot_of(actor);
            const auto moby = inFlight ? hero : poseSlot < 0 || poseSlot == previewSlot ? actor
                : static_cast<gaddr>(static_cast<std::int64_t>(actor) + 0x100 * (poseSlot - mod.moby_slot_of(actor)));
            std::vector<JointChain::Move> placed;
            for (const auto& offset : offsets) {
                if (slot >= 0 && motion->drives(offset.joint)) continue;
                const std::array<float, 3> by{offset.translation[0] * 1024.0f, offset.translation[1] * 1024.0f, offset.translation[2] * 1024.0f};
                if (std::find(kPlaced.begin(), kPlaced.end(), offset.joint) != kPlaced.end()) {
                    placed.push_back({offset.joint, by});
                    continue;
                }
                for (unsigned axis = 0; axis < 3; ++axis) {
                    const auto at = common + offset.joint * 16 + axis * 4;
                    changeBind(memory, at, memory.read<float>(at) + by[axis]);
                }
                if (!inFlight || offset.joint > 51) fitted[offset.joint].moved = true, fitted[offset.joint].by = by;
            }
            const auto length = [](const JointChain::Move& m) { return m.by[0] * m.by[0] + m.by[1] * m.by[1] + m.by[2] * m.by[2]; };
            std::stable_sort(placed.begin(), placed.end(), [&](const auto& a, const auto& b) { return length(a) > length(b); });
            standby.off(memory);
            // No longer on the one that now waits.
            const auto waiting = inScene ? sceneActors(memory, hero).waiting : 0;
            auto feet = placed;
            if (inScene && moby != hero) sceneFeet(memory, moby, look, placed);
            chain.keep({ankleChanges[0].modifier, ankleChanges[1].modifier});
            if ((slot < 0 && !inFlight) || !chain.hold(memory, moby, placed, true)) {
                restoreBind(memory);
                release();
                return;
            }
            if (waiting != 0 && waiting != moby && ratchetMoby(memory, waiting)) {
                if (waiting != hero) sceneFeet(memory, waiting, look, feet);
                standby.hold(memory, waiting, feet, true);
            }
            fitKeys(memory, look, cls, moby, waiting, fitted);
            if (slot < 0) {
                moves.off();
                if (motion != nullptr) restFace(memory, moby, *authored, parents);
            }
            else moves.frame(*motion, slot, memory.read<float>(moby + 0x2C), {0.0f, 0.0f, -1.0f}, parents, (*authored)[6], (*authored)[1]);
        } else {
            moves.off();
            standby.off(memory);
            std::vector<JointChain::Move> feet;
            if (inScene && importedRig && poseSlot >= 0) {
                const auto moby = sceneActor(memory, hero);
                if (moby != hero) sceneFeet(memory, moby, look, feet);
                if (!feet.empty()) chain.hold(memory, moby, feet, true);
            }
            if (feet.empty()) chain.off(memory);
            if ((poseSlot != actorRigSlot) || (poseSlot >= 0 && offsetsApplied)) clearOffsets();
            const bool applied = poseSlot >= 0
                ? mod.moby_set_joints(poseSlot, offsets) : mod.hero_set_joints(offsets);
            if (!applied) {
                clearOffsets();
                return;
            }
            actorRigSlot = poseSlot;
            offsetsApplied = poseSlot < 0;
            if (importedRig) fitKeys(memory, look, cls, inScene ? sceneActor(memory, hero) : actor, 0, fitted);
        }
        // Bind matrices affect rendering. Keeping the native keys, snapshots,
        // pose layers and common translations prevents animation feedback.
        for (unsigned joint = 0; joint < 111; ++joint) {
            const bool insideBoot = fittedBoots && footJoint(joint);
            const bool trimShin = fittedGadgets && (joint == 93 || joint == 99);
            const auto matrix = inverse + joint * 64;
            const auto bound = turned(static_cast<int>(joint), (*authored)[joint]);
            if (fitLegs && legJoint(joint) && legJoint(joint + 1)) {
                // The bones of the scene's legs are Ratchet's: what hangs from the hip has to end at his knee, and what
                // hangs from the knee at his ankle. Along the bone only, so that the leg stays as thick as it is.
                auto own = (*authored)[joint + 1];
                for (unsigned axis = 0; axis < 3; ++axis) own[axis] -= (*authored)[joint][axis];
                own = turned(static_cast<int>(joint), own);
                const float length = own[0] * own[0] + own[1] * own[1] + own[2] * own[2];
                std::array<float, 3> more{};
                for (unsigned axis = 0; axis < 3; ++axis)
                    more[axis] = length > 1e-4f ? (memory.read<float>(common + (joint + 1) * 16 + axis * 4) / 1024.0f + shinBy[joint + 1][axis] - own[axis]) / length : 0.0f;
                for (unsigned column = 0; column < 4; ++column) {
                    std::array<float, 3> at{};
                    for (unsigned axis = 0; axis < 3; ++axis)
                        at[axis] = column < 3 ? memory.read<float>(matrix + column * 16 + axis * 4) : -bound[axis] * 1024.0f;
                    const float along = at[0] * own[0] + at[1] * own[1] + at[2] * own[2];
                    for (unsigned axis = 0; axis < 3; ++axis)
                        changeBind(memory, matrix + column * 16 + axis * 4, at[axis] + more[axis] * along);
                }
                continue;
            }
            for (unsigned axis = 0; axis < 3; ++axis) {
                // Retract the shin around its own knee pivot, only along the leg.
                // The pelvis therefore keeps its source geometry and motion.
                const float fit = insideBoot ? .40f : trimShin && axis == 2 ? kBootedShinLength : 1.0f;
                if (fit != 1.0f) {
                    const auto diagonal = matrix + axis * 20;
                    changeBind(memory, diagonal, memory.read<float>(diagonal) * fit);
                }
                changeBind(memory, matrix + 48 + axis * 4, -bound[axis] * 1024.0f * fit);
            }
        }
    }
};
void load(openrac::Mod& mod) {
    const auto folder = automatic_import::pluginFolder();
    const auto framework = folder.parent_path() / "rac2-model-swap-framework";
    // This mod loads before Model Swap: models added to or removed from the Models folder
    // are imported first, so Model Swap reads an up-to-date catalogue in this same launch.
    std::filesystem::path packs;
    if (!folder.empty()) {
        auto root = folder;
        for (int i = 0; i < 5; ++i) root = root.parent_path();
        if (!root.empty()) {
            packs = root / "local-model-packs";
            switch (automatic_import::launch(folder, framework, packs, 120000)) {
            case automatic_import::Import::Finished:
                mod.info("Model import folder checked.");
                break;
            case automatic_import::Import::StillRunning:
                mod.info("The model import takes longer; its new looks are available after restarting the game.");
                break;
            default:
                break;
            }
        }
    }
    auto rig = std::make_shared<ProportionalRig>(mod, automatic_import::readLooks(framework, local_looks::sandals), folder, packs);
    mod.on_frame([rig] { rig->tick(); });
    mod.hook<openrac::rac2::Hero_Update>([rig](auto original) { rig->updateHero(original); });
}
}
OPENRAC_MOD_CPP("rac2-proportional-rig", "1.5.6", load)
