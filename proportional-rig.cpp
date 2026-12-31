// Retarget the imported proportions after the native animation has been evaluated.
#include <algorithm>
#include <array>
#include <cmath>
#include <cstdint>
#include <string>
#include <memory>
#include <vector>
#include "openrac/games/rac2.hpp"
#include "openrac/mod.hpp"
#include "automatic-import.hpp"
#include "proportional-rig-data.hpp"
#include "sumo-uya-animation.hpp"

namespace {
using openrac::gaddr;
constexpr gaddr kHero = 0x189E20;
constexpr gaddr kBootSlot = kHero + 0x1270;
constexpr gaddr kHeroMoby = 0x18C0B0;
constexpr gaddr kSelectedLook = 0x1A7290;
constexpr int kSumoLook = 204;
constexpr std::uint16_t kArmorBoot = 2675;
constexpr std::array<unsigned, 2> kAnkleJoints{94, 100};
constexpr std::array kVisibleFootScale{1.0f, 1.0f, 1.0f};
constexpr float kBootedShinLength = .82f;
constexpr float kLiftInsideBoot = .90f * 1024.0f;

bool pointer(gaddr address) {
    return address >= 0x100000 && address < 0x1FF0000 && (address & 3) == 0;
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

bool angelaFootwear(int look) {
    return look == 216 || look == 217 || look == 218 || look == 224;
}
bool bootModel(std::uint16_t type) {
    return type == kArmorBoot || type == 3696 || type == 173 || type == 195;
}

bool footJoint(unsigned joint) {
    return (joint >= 94 && joint <= 97) || (joint >= 100 && joint <= 103);
}

class ProportionalRig {
    openrac::Mod& mod;
    automatic_import::Looks automaticLooks;
    automatic_import::Rigs automaticRigs;
    std::vector<BindChange> bindChanges;
    std::vector<PreviewBoot> previewBoots;
    std::array<AnkleChange, 2> ankleChanges{};
    std::array<int, 2> sceneShoes{-1, -1};
    gaddr ankleHero = 0;
    unsigned loads = ~0u;
    bool offsetsApplied = false;
    int actorRigSlot = -1;
    SumoUyaAnimation sumo;

    bool importedFootwear(int look) const {
        return angelaFootwear(look) || (look >= 232 && look < static_cast<int>(automaticLooks.all.size())
                                      && automaticLooks.all[look]);
    }

    bool nocturneLook(int look) const {
        return look >= 232 && look < static_cast<int>(automaticLooks.nocturne.size()) && automaticLooks.nocturne[look];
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
        if (!hideArmor && !tuckIntoBoots) return;

        ankleHero = hero;
        auto node = memory.read<gaddr>(hero + 0x54);
        for (unsigned count = 0; count < 32 && pointer(node); ++count, node = memory.read<gaddr>(node + 8)) {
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
        if (play.phase == OPENRAC_PLAY_SCENE && nocturneLook(look) && pointer(hero)) {
            if (loads == play.loads) showSceneShoes(memory, equippedBoots(memory));
            else mod.moby_visuals(nullptr, 0);
            return;
        }
        if (loads == play.loads) clearSceneShoes();
        if (play.level < 0 || play.phase == OPENRAC_PLAY_LOADING || !pointer(hero)
            || shipLevel(play.level) || !ratchetMoby(memory, hero)
            || !importedFootwear(look)
            || armorVendor(memory)) {
            mod.moby_visuals(nullptr, 0);
            return;
        }
        const auto boots = equippedBoots(memory);
        const bool fitGadgetBoots = angelaFootwear(look) || nocturneLook(look);
        showImportedFeet(memory, hero, boots, fitGadgetBoots && specialBoots(memory, boots));
    }
public:
    ProportionalRig(openrac::Mod& owner, automatic_import::Looks looks, const std::filesystem::path& folder)
        : mod(owner), automaticLooks(looks),
          automaticRigs(automatic_import::readRigs(folder.parent_path() / "rac2-model-swap-framework", looks.all)) {
        if (sumo.load(folder / "sumo-uya-poses.bin"))
            mod.info("Loaded the Up Your Arsenal HD Sumo expression bank.");
        const auto imported = std::count_if(automaticRigs.begin(), automaticRigs.end(),
            [](const auto& rig) { return rig.has_value(); });
        if (imported)
            mod.info("Loaded original proportions for " + std::to_string(imported) + " imported looks.");
    }
    ~ProportionalRig() {
        clearOffsets();
        sumo.clear(mod, mod.play_status().loads);
        if (loads == mod.play_status().loads) {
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
            loads = play.loads;
        }
        updateFootwear();
        const auto look = memory.read<int>(kSelectedLook);
        const bool nocturne = nocturneLook(look);
        const bool fitGadgetBoots = angelaFootwear(look) || nocturne;
        const bool inVendor = play.level >= 0 && armorVendor(memory);
        if (inVendor && (look == 201 || importedFootwear(look))) hidePreviewBoots(memory);
        const auto boots = play.level >= 0 && play.phase != OPENRAC_PLAY_LOADING
            && (look == 201 || fitGadgetBoots)
            ? equippedBoots(memory) : std::array<gaddr, 2>{};
        const auto selected = std::find_if(sourceRigs.begin(), sourceRigs.end(),
            [look](const SourceRig& rig) { return rig.look == look; });
        const auto hero = memory.read<gaddr>(kHeroMoby);
        if (look == kSumoLook && pointer(hero) && !inVendor) {
            clearOffsets();
            sumo.apply(mod, hero, play);
            return;
        }
        sumo.clear(mod, play.loads);
        const int rigIndex = look >= 232 ? look - 232 : -1;
        const bool importedRig = rigIndex >= 0 && rigIndex < static_cast<int>(automaticRigs.size())
                                 && automaticRigs[rigIndex].has_value();
        const JointPositions* authored = importedRig ? &*automaticRigs[rigIndex]
            : selected != sourceRigs.end() && selected->retarget ? &selected->positions : nullptr;
        auto actor = hero;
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
            clearOffsets();
            return;
        }
        const auto cls = memory.read<gaddr>(actor + 0x24);
        if (!pointer(cls) || memory.read<std::uint8_t>(cls + 8) != 111) {
            clearOffsets();
            return;
        }
        const auto inverse = memory.read<gaddr>(cls + 0x14);
        const auto common = memory.read<gaddr>(cls + 0x18);
        if (!pointer(inverse) || !pointer(common)) {
            clearOffsets();
            return;
        }
        // The boot shells use stock ankle and toe pivots. Keep the authored
        // hips and knees when an imported model wears gadget boots.
        const bool fittedGadgets = fitGadgetBoots && specialBoots(memory, boots);
        // In a cutscene the joints go on the moby the scene draws, by slot (not through
        // Hero_Update). JaneDoeNocturne's feet stay in the scene's shoe objects, which carry
        // her sandals (updateFootwear).
        const bool inScene = play.phase == OPENRAC_PLAY_SCENE && !inVendor;
        const bool sceneLegAnchors = nocturne && inScene;
        const bool fittedBoots = fittedGadgets || ((look == 201 || sceneLegAnchors)
            && std::all_of(boots.begin(), boots.end(), pointer));
        auto targets = *authored;
        if (fittedBoots || sceneLegAnchors) {
            std::array<std::array<float, 3>, 111> native{};
            for (unsigned joint = 0; joint <= 103; ++joint) {
                const int parent = sourceParents[joint];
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
            const int parent = sourceParents[joint];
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
            // The hero himself is hidden while a scene plays him with a copy of his class
            // (made for the scene, or placed by the level for it): that copy is the one drawn.
            const int heroClass = memory.read<std::uint16_t>(actor + 0xAA);
            const int heroSlot = mod.moby_slot_of(actor);
            for (const auto& moby : mod.moby_list()) {
                if (moby.slot != heroSlot && moby.oclass == heroClass
                    && !(moby.flags & (OPENRAC_MOBY_DEAD | OPENRAC_MOBY_HIDDEN))
                    && (moby.flags & (OPENRAC_MOBY_SCENE | OPENRAC_MOBY_DRAWN))) {
                    poseSlot = moby.slot;
                    if (moby.flags & OPENRAC_MOBY_DRAWN) break;
                }
            }
            if (poseSlot < 0) poseSlot = mod.moby_slot_of(actor);
        }
        // A scene places the drawn copy for Ratchet's own legs and the engine gives no way to
        // read its joints back: moving the root, pelvis or legs lifts the body off the ground.
        // In a scene those stay native, and the torso, arms and head take the authored shape.
        if (inScene)
            std::erase_if(offsets, [](const openrac_joint_offset& o) { return o.joint <= 1 || (o.joint >= 92 && o.joint <= 103); });
        if ((poseSlot != actorRigSlot) || (poseSlot >= 0 && offsetsApplied)) clearOffsets();
        const bool applied = poseSlot >= 0
            ? mod.moby_set_joints(poseSlot, offsets) : mod.hero_set_joints(offsets);
        if (!applied) {
            clearOffsets();
            return;
        }
        actorRigSlot = poseSlot;
        offsetsApplied = poseSlot < 0;
        // Bind matrices affect rendering. Keeping the native keys, snapshots,
        // pose layers and common translations prevents animation feedback.
        for (unsigned joint = 0; joint < 111; ++joint) {
            const bool insideBoot = fittedBoots && footJoint(joint);
            const bool trimShin = fittedGadgets && (joint == 93 || joint == 99);
            const auto matrix = inverse + joint * 64;
            const auto bound = turned(static_cast<int>(joint), (*authored)[joint]);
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
    if (!folder.empty()) {
        auto root = folder;
        for (int i = 0; i < 5; ++i) root = root.parent_path();
        if (!root.empty()) {
            switch (automatic_import::launch(folder, framework, root / "local-model-packs", 120000)) {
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
    auto rig = std::make_shared<ProportionalRig>(mod, automatic_import::readLooks(framework), folder);
    mod.on_frame([rig] { rig->tick(); });
    mod.hook<openrac::rac2::Hero_Update>([rig](auto original) { rig->updateHero(original); });
}
}
OPENRAC_MOD_CPP("rac2-proportional-rig", "1.3.14", load)
