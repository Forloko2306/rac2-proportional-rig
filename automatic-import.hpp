#pragma once

#include <array>
#include <charconv>
#include <cmath>
#include <cstdint>
#include <filesystem>
#include <fstream>
#include <optional>
#include <string>
#include <string_view>

#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>

#include "skin-parts.hpp"

namespace automatic_import {
using LookFlags = std::array<bool, 256>;
struct Looks {
    LookFlags all{}, sandals{};
};
using Pivots = std::array<std::array<float, 3>, 111>;
using Rigs = std::array<std::optional<Pivots>, 24>;
using Motions = std::array<skins::Motion, 24>;
namespace fs = std::filesystem;

inline fs::path pluginFolder() {
    HMODULE module = nullptr;
    if (!GetModuleHandleExW(GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS | GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT,
                            reinterpret_cast<LPCWSTR>(&pluginFolder), &module)) return {};
    std::wstring path(32768, L'\0');
    const auto length = GetModuleFileNameW(module, path.data(), static_cast<DWORD>(path.size()));
    if (!length || length == path.size()) return {};
    path.resize(length);
    return fs::path(path).parent_path().parent_path().parent_path();
}

inline Looks readLooks(const fs::path& framework, bool (*sandals)(std::string_view)) {
    Looks looks{};
    std::ifstream catalogue(framework / "imports/catalogue.txt");
    for (std::string line; std::getline(catalogue, line);) {
        // A look that is already made, from a folder with a .look file (model-import/ready_looks.py).
        if (line.starts_with("look|u") && !line.starts_with("look|uai")) {
            const auto at = line.find('|', 6);
            int ready = 0;
            if (at != std::string::npos && std::from_chars(line.data() + at + 1, line.data() + line.size(), ready).ec == std::errc{}
                && ready >= 200 && ready < 232) looks.all[ready] = true;
            continue;
        }
        constexpr std::string_view prefix = "look|uai";
        if (!line.starts_with(prefix)) continue;
        constexpr auto start = prefix.size();
        const auto middle = line.find('|', start);
        if (middle == std::string::npos) continue;
        const auto end = line.find('|', middle + 1);
        if (end == std::string::npos || line.substr(start, middle - start) != line.substr(middle + 1, end - middle - 1))
            continue;
        int slot = 0;
        const auto last = line.data() + middle;
        const auto parsed = std::from_chars(line.data() + start, last, slot);
        if (parsed.ec != std::errc{} || parsed.ptr != last || slot < 232 || slot >= static_cast<int>(looks.all.size()))
            continue;
        looks.all[slot] = true;
        const std::string_view name = std::string_view(line).substr(line.rfind('|') + 1);
        looks.sandals[slot] = sandals(name);
    }
    return looks;
}

inline Rigs readRigs(const fs::path& framework, const LookFlags& looks) {
    Rigs rigs{};
    for (unsigned i = 0; i < rigs.size(); ++i) {
        const unsigned look = 232 + i;
        if (!looks[look]) continue;
        const auto path = framework / "imports/mobys" / ("moby_" + std::to_string(6000 + look) + ".glb");
        std::ifstream file(path, std::ios::binary);
        if (!file) continue;
        constexpr auto bytes = static_cast<std::streamoff>(sizeof(Pivots) + 4);
        std::array<char, 4> tag{};
        file.seekg(-bytes, std::ios::end);
        file.read(tag.data(), tag.size());
        if (!file || tag != std::array{'O', 'R', 'P', '1'}) continue;
        Pivots data{};
        file.read(reinterpret_cast<char*>(data.data()), sizeof data);
        bool valid = bool(file);
        for (const auto& joint : data)
            for (float axis : joint)
                valid &= std::isfinite(axis) && std::abs(axis) < 128.0f;
        if (valid) rigs[i] = data;
    }
    return rigs;
}

// What moves on their faces and in their hair.
inline Motions readMotions(const fs::path& packs, const Rigs& rigs) {
    Motions motions;
    for (std::size_t i = 0; i < rigs.size(); ++i)
        if (rigs[i]) motions[i] = skins::motionOf(packs / "rac2-auto-import/Motion" / (std::to_string(232 + i) + ".mot"));
    return motions;
}

enum class Import { NotRun, Finished, StillRunning };

// Runs the model import and waits up to `wait_ms` for it, so the looks it adds or removes
// are in the catalogue before Model Swap reads it. A longer import goes on in the background.
inline Import launch(const fs::path& folder, const fs::path& framework, const fs::path& packs, DWORD wait_ms) {
    std::error_code error;
    const auto models = packs / "rac2-auto-import/Models";
    const fs::directory_iterator first(models, error);
    const bool hasModels = !error && first != fs::directory_iterator();
    if (!hasModels && !fs::is_regular_file(packs / "rac2-auto-import/imports.json", error)) return Import::NotRun;

    std::wstring executable(32768, L'\0');
    const auto length = GetModuleFileNameW(nullptr, executable.data(), static_cast<DWORD>(executable.size()));
    if (!length || length == executable.size()) return Import::NotRun;
    executable.resize(length);
    auto root = fs::path(executable).parent_path();
    fs::path python;
    while (!root.empty()) {
        const auto candidate = root / "python/python.exe";
        if (fs::is_regular_file(candidate, error)) {
            python = candidate;
            break;
        }
        const auto parent = root.parent_path();
        if (parent == root) break;
        root = parent;
    }
    if (python.empty()) return Import::NotRun;
    const auto script = folder / "model-import/auto-model-import.py";
    if (!fs::is_regular_file(script, error)) return Import::NotRun;
    std::wstring command = L"\"" + python.wstring() + L"\" \"" + script.wstring()
        + L"\" --framework \"" + framework.wstring()
        + L"\" --workdir \"" + (packs / "rac2-auto-import").wstring()
        + L"\" --archive \"" + (packs / "rac2-character-models").wstring() + L"\" --background";
    STARTUPINFOW startup{};
    startup.cb = sizeof(startup);
    PROCESS_INFORMATION process{};
    if (!CreateProcessW(python.c_str(), command.data(), nullptr, nullptr, FALSE, CREATE_NO_WINDOW,
                        nullptr, folder.c_str(), &startup, &process)) return Import::NotRun;
    CloseHandle(process.hThread);
    const auto waited = WaitForSingleObject(process.hProcess, wait_ms);
    CloseHandle(process.hProcess);
    return waited == WAIT_OBJECT_0 ? Import::Finished : Import::StillRunning;
}
}
