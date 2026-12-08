// Build standalone with MSVC /std:c++17 /EHsc and ole32.lib.
#include "../../windows_filtered_audio.cpp"
#include <cstdio>

int main() {
    Processes processes = {
        {1, {0, L"explorer.exe", 1}}, {10, {1, L"game.exe", 2}},
        {11, {10, L"renderer.exe", 3}}, {12, {10, L"overlay.exe", 4}},
        {20, {1, L"OoPz.exe", 5}}, {21, {20, L"audio.exe", 6}},
        {30, {1, L"music.exe", 7}}, {31, {30, L"audio.exe", 8}},
    };
    const Pids sessions = {1, 10, 11, 12, 20, 21, 30, 31};
    const Names excluded = {L"oopz.exe", L"MuSic.exe"};
    std::map<DWORD, uint64_t> blocked;
    auto check = [&](Pids wanted, const char* test) {
        if (capture_roots(processes, sessions, excluded, blocked) == wanted) return true;
        std::fprintf(stderr, "Failed: %s\n", test);
        return false;
    };
    if (!check({10}, "independent exclusions, children, shell and overlapping permitted trees")) return 1;
    processes[22] = {10, L"OOPZ.EXE", 9};
    if (!check({11, 12}, "excluded application launched by a previously permitted renderer")) return 1;
    processes.erase(20);
    if (!check({11, 12}, "excluded child remains excluded after its parent exits")) return 1;
    processes[21] = {1, L"new-app.exe", 10};
    if (!check({11, 12, 21}, "recycled PID belongs to a new permitted instance")) return 1;
    processes.erase(22);
    processes[10] = {1, L"new-game.exe", 11};
    if (!check({10, 11, 12, 21}, "recycled parent PID does not absorb older children")) return 1;

    std::map<DWORD, uint64_t> selected_instances;
    auto check_selected = [&](const Names& selection, const Pids& rendering, Pids wanted,
                              const char* test) {
        if (capture_roots(processes, rendering, selection, selected_instances, Mode::Include) == wanted)
            return true;
        std::fprintf(stderr, "Failed: %s\n", test);
        return false;
    };
    // Each new configured selection creates a new capture worker with a fresh identity map.
    if (!check_selected({}, sessions, {}, "empty inclusion shares nothing")) return 1;
    if (!check_selected({L"absent.exe"}, sessions, {}, "missing selection shares nothing")) return 1;
    if (!check_selected({L"explorer.exe"}, sessions, {}, "shell cannot select all independent apps")) return 1;
    processes[40] = {1, L"game.exe", 12};
    processes[41] = {40, L"renderer.exe", 13};
    processes[42] = {1, L"stranger.exe", 14};
    const Names selection{L"GAME.EXE", L"music.exe"};
    const Pids playing{10, 11, 30, 31, 40, 41, 42};
    if (!check_selected(selection, playing, {30, 40}, "case-insensitive selection and distinct trees")) return 1;
    if (!check_selected(selection, {11, 31, 41, 42}, {31, 41}, "selected launcher renders through helper")) return 1;
    processes.erase(40);
    if (!check_selected(selection, playing, {30, 41}, "keep living helper when selected parent exits")) return 1;
    processes[41] = {1, L"other.exe", 15};
    if (!check_selected(selection, playing, {30}, "a reused helper PID gains no permission")) return 1;
    processes[42] = {1, L"Game.exe", 16};
    if (!check_selected(selection, playing, {30, 42}, "selected app resumes with a fresh PID")) return 1;
    return 0;
}
