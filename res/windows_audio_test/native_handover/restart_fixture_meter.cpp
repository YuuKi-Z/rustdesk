// Local QA only. Compile beside the checkout, never link into RustDesk.
#include "windows_filtered_audio.cpp"

namespace {
thread_local std::wstring fixture_dir;
thread_local Activate sys_activate;
thread_local unsigned accepted, considered;

// Interpose at OS activation, after the original exclusion policy. Only these
// controlled, childless render executables can expose samples to this probe.
HRESULT WINAPI fixture_activate(LPCWSTR path, REFIID iid, PROPVARIANT* args,
        IActivateAudioInterfaceCompletionHandler* callback,
        IActivateAudioInterfaceAsyncOperation** operation) {
    if (!args || args->vt != VT_BLOB || args->blob.cbSize != sizeof(ProcessActivation))
        return E_INVALIDARG;
    DWORD pid = reinterpret_cast<const ProcessActivation*>(args->blob.pBlobData)->target;
    ++considered;
    Handle process(OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, FALSE, pid));
    wchar_t image[MAX_PATH]{};
    DWORD length = MAX_PATH;
    if (!process || !QueryFullProcessImageNameW(process.get(), 0, image, &length))
        return E_ACCESSDENIED;
    for (auto base : {L"rd-qa-chat.exe", L"rd-qa-game.exe", L"rd-qa-music.exe"}) {
        if (same_name(fixture_dir + L"\\" + base, image)) {
            ++accepted;
            return sys_activate(path, iid, args, callback, operation);
        }
    }
    return E_ACCESSDENIED;
}

// Measures the test Python process's tree (its only children are the synthetic
// players). This pre-opened stream sees each child's first packet directly,
// independently of capture_roots(), process discovery, and their refresh rate.
HRESULT source_reference(Activate activate, Stopping stop, Send send) {
    Source source;
    HRESULT status = source.open(activate, GetCurrentProcessId());
    if (FAILED(status)) return status;
    int64_t next = current_frame() / kFrames;
    while (!stop(nullptr)) {
        int64_t now = current_frame();
        status = source.collect(next, now);
        if (FAILED(status)) return status;
        while (next < now / kFrames - 8) {
            auto found = source.packets.find(next++);
            Packet empty{};
            const auto& packet = found == source.packets.end() ? empty : found->second;
            send(nullptr, packet.data(), static_cast<uint32_t>(packet.size()));
            if (found != source.packets.end()) source.packets.erase(found);
        }
        Sleep(10);
    }
    return S_OK;
}
} // namespace

extern "C" __declspec(dllexport) HRESULT rd_qa_run(int reference, const wchar_t* directory,
                                                  Stopping stop, Send send) {
    auto module = LoadLibraryExW(L"mmdevapi.dll", nullptr, LOAD_LIBRARY_SEARCH_SYSTEM32);
    if (!module) return HRESULT_FROM_WIN32(GetLastError());
    sys_activate = reinterpret_cast<Activate>(GetProcAddress(module, "ActivateAudioInterfaceAsync"));
    HRESULT hr = CoInitializeEx(nullptr, COINIT_MULTITHREADED);
    if (SUCCEEDED(hr)) {
        fixture_dir = directory;
        if (!sys_activate) hr = E_NOTIMPL;
        else if (reference == 1) hr = source_reference(sys_activate, stop, send);
        else {
            auto mode = reference == 2 ? Mode::Include : Mode::Exclude;
            Names names = reference == 2 ? Names{L"rd-qa-game.exe",L"rd-qa-chat.exe",L"rd-qa-music.exe"}
                                         : Names{L"rd-qa-chat.exe",L"rd-qa-music.exe"};
            hr = run(fixture_activate, mode, names, nullptr, stop, send);
            fprintf(stderr,"Scoped activation candidates=%u fixture grants=%u HRESULT=%08lx\n",
                    considered, accepted, static_cast<unsigned long>(hr));
        }
        CoUninitialize();
    }
    FreeLibrary(module);
    return hr;
}
