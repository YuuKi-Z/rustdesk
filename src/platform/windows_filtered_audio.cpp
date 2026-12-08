// Windows process-loopback includes a process and its descendants. Build the
// mix from permitted render sessions; never substitute the whole-device mix
// if an application exits, activation fails, or a device is disconnected.
#ifndef NOMINMAX
#define NOMINMAX
#endif
#ifndef _WIN32_WINNT
#define _WIN32_WINNT 0x0602
#endif
#include <windows.h>
#include <tlhelp32.h>
#include <winternl.h>
#include <audioclient.h>
#include <audiopolicy.h>
#include <mmdeviceapi.h>
#include <wrl/client.h>

#include <algorithm>
#include <array>
#include <cstdint>
#include <map>
#include <memory>
#include <set>
#include <string>
#include <vector>

namespace {
using Microsoft::WRL::ComPtr;
using Names = std::vector<std::wstring>;
using Pids = std::set<DWORD>;
enum class Mode : uint32_t { Exclude = 0, Include = 1 };
constexpr unsigned kRate = 48000;
constexpr unsigned kChannels = 2;
constexpr unsigned kFrames = kRate / 100;
using Packet = std::array<float, kFrames * kChannels>;
using Stopping = int(__cdecl *)(void*);
using Send = void(__cdecl *)(void*, const float*, uint32_t);

struct Close {
    void operator()(void* handle) const {
        if (handle && handle != INVALID_HANDLE_VALUE) CloseHandle(handle);
    }
};
using Handle = std::unique_ptr<void, Close>;

bool same_name(const std::wstring& left, const std::wstring& right) {
    return CompareStringOrdinal(left.c_str(), -1, right.c_str(), -1, TRUE) == CSTR_EQUAL;
}

struct Process {
    DWORD parent;
    std::wstring name;
    uint64_t identity;
};
using Processes = std::map<DWORD, Process>;

bool toolhelp_snapshot(Processes& processes) {
    Handle handle(CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0));
    PROCESSENTRY32W entry{};
    entry.dwSize = sizeof(entry);
    if (!Process32FirstW(handle.get(), &entry)) return false;
    do {
        processes.emplace(entry.th32ProcessID, Process{entry.th32ParentProcessID, entry.szExeFile, 0});
    } while (Process32NextW(handle.get(), &entry));
    return GetLastError() == ERROR_NO_MORE_FILES;
}

// Windows 11 26100.4770 introduced a documented, inexpensive process list
// including a sequence number that identifies an instance even if its PID is
// reused. Toolhelp remains available on the older process-loopback builds.
// https://learn.microsoft.com/windows/win32/api/winternl/nf-winternl-ntquerysysteminformation
class ProcessList {
    struct Basic {
        ULONG next;
        HANDLE pid;
        HANDLE parent;
        ULONGLONG sequence;
        UNICODE_STRING image;
    };
    using Query = NTSTATUS(NTAPI*)(ULONG, void*, ULONG, ULONG*);
    Query query_ = reinterpret_cast<Query>(
        GetProcAddress(GetModuleHandleW(L"ntdll.dll"), "NtQuerySystemInformation"));
    std::vector<BYTE> buffer_ = std::vector<BYTE>(128 * 1024);
public:
    unsigned check_interval_ms() const { return query_ ? 25 : 100; }

    bool snapshot(Processes& processes) {
        if (query_) {
            ULONG used = 0;
            auto status = query_(252 /* SystemBasicProcessInformation */, buffer_.data(),
                                 static_cast<ULONG>(buffer_.size()), &used);
            if (static_cast<ULONG>(status) == 0xc0000004 && used < 128 * 1024 * 1024) {
                buffer_.resize(used + 65536);
                status = query_(252, buffer_.data(), static_cast<ULONG>(buffer_.size()), &used);
            }
            if (status >= 0 && used >= sizeof(Basic)) {
                for (size_t offset = 0; offset + sizeof(Basic) <= used;) {
                    auto p = reinterpret_cast<const Basic*>(&buffer_[offset]);
                    auto id = static_cast<DWORD>(reinterpret_cast<ULONG_PTR>(p->pid));
                    auto parent = static_cast<DWORD>(reinterpret_cast<ULONG_PTR>(p->parent));
                    processes.emplace(id, Process{parent, p->image.Buffer
                        ? std::wstring(p->image.Buffer, p->image.Length / sizeof(wchar_t))
                        : std::wstring(), p->sequence});
                    if (!p->next) return true;
                    offset += p->next;
                }
                processes.clear();
            }
            query_ = nullptr;
        }
        return toolhelp_snapshot(processes);
    }
};

uint64_t process_birth(DWORD pid) {
    Handle process(OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, FALSE, pid));
    FILETIME birth{}, exit{}, kernel{}, user{};
    if (!process || !GetProcessTimes(process.get(), &birth, &exit, &kernel, &user)) return 0;
    return (uint64_t(birth.dwHighDateTime) << 32) | birth.dwLowDateTime;
}

template<class Visit>
void visit_ancestors(DWORD pid, const Processes& processes, Visit visit) {
    // Parent IDs can be reused after termination. Guard against stale cycles.
    Pids visited;
    while (pid && visited.insert(pid).second) {
        auto p = processes.find(pid);
        if (p == processes.end() || !visit(pid, p->second)) break;
        auto parent = processes.find(p->second.parent);
        if (parent != processes.end() && p->second.identity && parent->second.identity > p->second.identity)
            break; // The original parent exited and its PID was recycled.
        pid = p->second.parent;
    }
}

bool is_system_root(const std::wstring& name) {
    // A tree rooted at a shell/service manager could encompass unrelated apps.
    static const Names system_roots = {
        L"explorer.exe", L"services.exe", L"svchost.exe", L"wininit.exe",
        L"winlogon.exe", L"System", L"cmd.exe", L"powershell.exe", L"pwsh.exe"
    };
    return std::any_of(system_roots.begin(), system_roots.end(),
        [&](const std::wstring& root) { return same_name(name, root); });
}

// On the Toolhelp path, only query birth times for relevant application trees.
// A matching PID by itself must never grant inclusion after the PID is reused.
uint64_t verified_instance(Processes& processes, DWORD id) {
    auto& instance = processes.at(id).identity;
    if (!instance) instance = process_birth(id);
    return instance;
}

Pids capture_roots(Processes& processes, const Pids& sessions,
                   const Names& names, std::map<DWORD, uint64_t>& previous_tree,
                   Mode mode = Mode::Exclude) {
    const bool include = mode == Mode::Include;
    Pids tree, unsafe_ancestors;
    std::map<DWORD, std::vector<DWORD>> children;
    for (const auto& entry : processes) {
        children[entry.second.parent].push_back(entry.first);
        auto previous = previous_tree.find(entry.first);
        uint64_t identity = entry.second.identity;
        if (previous != previous_tree.end() && !identity) identity = process_birth(entry.first);
        if ((previous != previous_tree.end() && previous->second == identity && (identity || !include)) ||
            std::any_of(names.begin(), names.end(), [&](const std::wstring& name) {
                return same_name(name, entry.second.name);
            })) {
            if (!include || (!is_system_root(entry.second.name) && verified_instance(processes, entry.first)))
                tree.insert(entry.first);
        }
    }
    std::vector<DWORD> pending(tree.begin(), tree.end());
    while (!pending.empty()) {
        DWORD parent = pending.back();
        pending.pop_back();
        auto list = children.find(parent);
        if (list == children.end()) continue;
        for (DWORD child : list->second) {
            if (include && (is_system_root(processes.at(child).name) || !verified_instance(processes, child)))
                continue;
            if (processes.at(child).identity &&
                processes.at(parent).identity > processes.at(child).identity) continue;
            if (tree.insert(child).second) pending.push_back(child);
        }
    }
    // Keep a matched helper classified after its launcher exits, but only
    // for the same process instance (never across PID reuse).
    previous_tree.clear();
    for (DWORD id : tree) {
        uint64_t identity = processes.at(id).identity;
        previous_tree[id] = identity ? identity : process_birth(id);
        if (include) continue;
        visit_ancestors(id, processes, [&](DWORD ancestor, const Process&) {
            return unsafe_ancestors.insert(ancestor).second;
        });
    }
    Pids eligible;
    for (DWORD id : sessions) {
        auto p = processes.find(id);
        if (p == processes.end() || unsafe_ancestors.count(id)) continue;
        if ((!include || tree.count(id)) && !is_system_root(p->second.name)) {
            eligible.insert(id);
        }
    }
    Pids roots = eligible;
    for (DWORD id : eligible) {
        visit_ancestors(id, processes, [&](DWORD parent, const Process&) {
            if (parent == id || !eligible.count(parent)) return true;
            roots.erase(id); // already included in the selected parent
            return false;
        });
    }
    return roots;
}

// As with RustDesk's normal system-sound input, discover render sessions on
// the current default multimedia output, not the recording/microphone endpoint.
HRESULT render_sessions(IMMDeviceEnumerator* devices, DWORD desktop_session, Pids& result) {
    ComPtr<IMMDevice> device;
    HRESULT hr = devices->GetDefaultAudioEndpoint(eRender, eMultimedia, &device);
    if (FAILED(hr)) return hr;
    ComPtr<IAudioSessionManager2> manager;
    hr = device->Activate(__uuidof(IAudioSessionManager2), CLSCTX_ALL, nullptr,
                          reinterpret_cast<void**>(manager.GetAddressOf()));
    if (FAILED(hr)) return hr;
    ComPtr<IAudioSessionEnumerator> sessions;
    hr = manager->GetSessionEnumerator(&sessions);
    if (FAILED(hr)) return hr;
    int count = 0;
    hr = sessions->GetCount(&count);
    if (FAILED(hr)) return hr;
    for (int i = 0; i < count; ++i) {
        ComPtr<IAudioSessionControl> control;
        ComPtr<IAudioSessionControl2> session;
        DWORD pid = 0, session_id = 0;
        AudioSessionState state = AudioSessionStateExpired;
        if (SUCCEEDED(sessions->GetSession(i, &control)) && SUCCEEDED(control.As(&session)) &&
            SUCCEEDED(control->GetState(&state)) && state != AudioSessionStateExpired &&
            session->GetProcessId(&pid) == S_OK && pid != 0 &&
            ProcessIdToSessionId(pid, &session_id) && session_id == desktop_session) {
            result.insert(pid);
        }
    }
    return S_OK;
}

// ABI of AUDIOCLIENT_ACTIVATION_PARAMS for process loopback. Keeping this
// local lets older Windows SDKs build the normal RustDesk client. Resolve the
// Windows 8 export at runtime so startup on Windows 7 still works.
struct ProcessActivation {
    int type = 1; // AUDIOCLIENT_ACTIVATION_TYPE_PROCESS_LOOPBACK
    DWORD target;
    int mode = 0; // PROCESS_LOOPBACK_MODE_INCLUDE_TARGET_PROCESS_TREE
};
static_assert(sizeof(ProcessActivation) == 12, "invalid process loopback ABI");
using Activate = HRESULT(WINAPI*)(LPCWSTR, REFIID, PROPVARIANT*,
    IActivateAudioInterfaceCompletionHandler*, IActivateAudioInterfaceAsyncOperation**);

class Completion final : public IActivateAudioInterfaceCompletionHandler, public IAgileObject {
    LONG references_ = 1;
public:
    Handle ready{CreateEventW(nullptr, TRUE, FALSE, nullptr)};
    HRESULT result = E_PENDING;
    ComPtr<IAudioClient> client;

    HRESULT STDMETHODCALLTYPE QueryInterface(REFIID iid, void** out) override {
        if (!out) return E_POINTER;
        *out = nullptr;
        if (iid == __uuidof(IUnknown) || iid == __uuidof(IActivateAudioInterfaceCompletionHandler))
            *out = static_cast<IActivateAudioInterfaceCompletionHandler*>(this);
        else if (iid == __uuidof(IAgileObject))
            *out = static_cast<IAgileObject*>(this);
        else
            return E_NOINTERFACE;
        AddRef();
        return S_OK;
    }
    ULONG STDMETHODCALLTYPE AddRef() override { return InterlockedIncrement(&references_); }
    ULONG STDMETHODCALLTYPE Release() override {
        ULONG remaining = InterlockedDecrement(&references_);
        if (remaining == 0) delete this;
        return remaining;
    }
    HRESULT STDMETHODCALLTYPE ActivateCompleted(IActivateAudioInterfaceAsyncOperation* op) override {
        ComPtr<IUnknown> object;
        HRESULT activated = E_FAIL;
        result = op->GetActivateResult(&activated, &object);
        if (SUCCEEDED(result)) result = activated;
        if (SUCCEEDED(result)) result = object.As(&client);
        SetEvent(ready.get());
        return S_OK;
    }
};

int64_t frame_from_hns(UINT64 hns) {
    return static_cast<int64_t>((hns / 10000000) * kRate +
                                ((hns % 10000000) * kRate + 5000000) / 10000000);
}

int64_t current_frame() {
    LARGE_INTEGER counter, frequency;
    QueryPerformanceCounter(&counter);
    QueryPerformanceFrequency(&frequency);
    return (counter.QuadPart / frequency.QuadPart) * kRate +
           (counter.QuadPart % frequency.QuadPart) * kRate / frequency.QuadPart;
}

class Source {
    Handle process_;
    ComPtr<Completion> activation_;
    ComPtr<IActivateAudioInterfaceAsyncOperation> operation_;
    ComPtr<IAudioClient> client_;
    ComPtr<IAudioCaptureClient> capture_;
    Handle sample_event_;
    ULONGLONG activation_started_ = 0;
    int64_t next_frame_ = -1;
public:
    std::map<int64_t, Packet> packets;

    bool alive() const { return WaitForSingleObject(process_.get(), 0) == WAIT_TIMEOUT; }

    HRESULT open(Activate activate, DWORD id) {
        process_.reset(OpenProcess(SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION, FALSE, id));
        if (!process_) return HRESULT_FROM_WIN32(GetLastError());
        ProcessActivation params{1, id, 0};
        PROPVARIANT variant{};
        variant.vt = VT_BLOB;
        variant.blob.cbSize = sizeof(params);
        variant.blob.pBlobData = reinterpret_cast<BYTE*>(&params);
        activation_.Attach(new Completion());
        if (!activation_->ready) return HRESULT_FROM_WIN32(GetLastError());
        activation_started_ = GetTickCount64();
        return activate(L"VAD\\Process_Loopback", __uuidof(IAudioClient), &variant,
                        activation_.Get(), &operation_);
    }

    HRESULT start_when_ready() {
        if (WaitForSingleObject(activation_->ready.get(), 0) != WAIT_OBJECT_0)
            return GetTickCount64() - activation_started_ > 5000 ? HRESULT_FROM_WIN32(ERROR_TIMEOUT) : S_FALSE;
        if (FAILED(activation_->result)) return activation_->result;
        client_ = activation_->client;
        operation_.Reset();
        activation_.Reset();
        WAVEFORMATEX format{};
        format.wFormatTag = WAVE_FORMAT_PCM;
        format.nChannels = kChannels;
        format.nSamplesPerSec = kRate;
        format.wBitsPerSample = 16;
        format.nBlockAlign = kChannels * sizeof(int16_t);
        format.nAvgBytesPerSec = kRate * format.nBlockAlign;
        HRESULT hr = client_->Initialize(AUDCLNT_SHAREMODE_SHARED,
            AUDCLNT_STREAMFLAGS_LOOPBACK | AUDCLNT_STREAMFLAGS_EVENTCALLBACK |
            AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM, 0, 0, &format, nullptr);
        if (FAILED(hr)) return hr;
        sample_event_.reset(CreateEventW(nullptr, FALSE, FALSE, nullptr));
        if (!sample_event_) return HRESULT_FROM_WIN32(GetLastError());
        hr = client_->SetEventHandle(sample_event_.get());
        if (FAILED(hr)) return hr;
        hr = client_->GetService(IID_PPV_ARGS(&capture_));
        if (FAILED(hr)) return hr;
        return client_->Start();
    }

    HRESULT collect(int64_t first_packet, int64_t now) {
        if (!capture_) {
            HRESULT hr = start_when_ready();
            if (hr != S_OK) return hr;
        }
        UINT32 length = 0;
        HRESULT hr;
        while (SUCCEEDED(hr = capture_->GetNextPacketSize(&length)) && length) {
            BYTE* data = nullptr;
            DWORD flags = 0;
            UINT64 qpc = 0;
            hr = capture_->GetBuffer(&data, &length, &flags, nullptr, &qpc);
            if (hr == AUDCLNT_S_BUFFER_EMPTY) return S_OK;
            if (FAILED(hr)) return hr;
            int64_t first = frame_from_hns(qpc);
            if ((flags & AUDCLNT_BUFFERFLAGS_TIMESTAMP_ERROR) || first < now - kRate || first > now + kFrames) {
                first = next_frame_ >= now - kFrames * 12 && next_frame_ <= now + kFrames
                      ? next_frame_ : now - length;
            } else if (next_frame_ >= 0 && first >= next_frame_ - 4 && first <= next_frame_ + 4) {
                first = next_frame_;
            }
            if (!(flags & AUDCLNT_BUFFERFLAGS_SILENT) && data) {
                const auto* pcm = reinterpret_cast<const int16_t*>(data);
                for (UINT32 i = 0; i < length;) {
                    int64_t frame = first + i;
                    if (frame < 0) break;
                    int64_t packet = frame / kFrames;
                    unsigned offset = static_cast<unsigned>(frame % kFrames);
                    unsigned n = std::min<unsigned>(length - i, kFrames - offset);
                    if (packet >= first_packet && packet < first_packet + 100) {
                        auto& block = packets[packet];
                        for (unsigned j = 0; j < n * kChannels; ++j)
                            block[offset * kChannels + j] = pcm[i * kChannels + j] / 32768.0f;
                    }
                    i += n;
                }
            }
            next_frame_ = first + length;
            hr = capture_->ReleaseBuffer(length);
            if (FAILED(hr)) return hr;
        }
        return hr;
    }

    ~Source() {
        if (client_) client_->Stop();
    }
};

HRESULT run(Activate activate, Mode mode, const Names& names, void* context, Stopping stop, Send send) {
    ComPtr<IMMDeviceEnumerator> devices;
    HRESULT hr = CoCreateInstance(__uuidof(MMDeviceEnumerator), nullptr, CLSCTX_ALL,
                                  IID_PPV_ARGS(&devices));
    if (FAILED(hr)) return hr;
    DWORD desktop_session = 0;
    if (!ProcessIdToSessionId(GetCurrentProcessId(), &desktop_session))
        return HRESULT_FROM_WIN32(GetLastError());
    if (!desktop_session) desktop_session = WTSGetActiveConsoleSessionId();
    Pids sessions;
    std::map<DWORD, uint64_t> matched_tree;
    ProcessList process_list;
    std::map<DWORD, std::unique_ptr<Source>> sources;
    std::map<DWORD, ULONGLONG> retry_after;
    std::map<int64_t, Packet> validated;
    ULONGLONG next_discovery = 0, next_check = 0;
    HRESULT last_source_error = S_OK;
    int64_t next_packet = current_frame() / kFrames;
    while (!stop(context)) {
        int64_t frame = current_frame();
        ULONGLONG tick = GetTickCount64();
        if (tick >= next_discovery) {
            sessions.clear();
            hr = render_sessions(devices.Get(), desktop_session, sessions);
            if (FAILED(hr)) return hr;
            next_discovery = tick + 250;
        }
        // Read first and validate the topology afterwards. If a game launched
        // an excluded helper since the last observation, discard that game's
        // entire pending tree mix rather than publishing a mixed packet.
        for (auto it = sources.begin(); it != sources.end();) {
            const bool alive = it->second->alive();
            HRESULT status = alive ? it->second->collect(next_packet, frame) : S_FALSE;
            if (FAILED(status) || !alive) {
                if (FAILED(status)) {
                    retry_after[it->first] = tick + 1000;
                    last_source_error = status;
                }
                it = sources.erase(it);
            } else ++it;
        }
        if (tick >= next_check) {
            Processes processes;
            if (!process_list.snapshot(processes)) return E_FAIL;
            next_check = tick + process_list.check_interval_ms();
            Pids roots = capture_roots(processes, sessions, names, matched_tree, mode);
            for (auto it = sources.begin(); it != sources.end();) {
                if (!roots.count(it->first)) {
                    it = sources.erase(it);
                    continue;
                }
                // Only samples actually read *before* this check enter the
                // output queue. Samples arriving later wait for a new check.
                for (const auto& packet : it->second->packets) {
                    if (packet.first < next_packet) continue;
                    auto& sum = validated[packet.first];
                    for (size_t i = 0; i < sum.size(); ++i) sum[i] += packet.second[i];
                }
                it->second->packets.clear();
                ++it;
            }
            for (auto it = retry_after.begin(); it != retry_after.end();) {
                if (!roots.count(it->first) || it->second <= tick) it = retry_after.erase(it);
                else ++it;
            }
            for (DWORD root : roots) {
                if (sources.count(root) || retry_after.count(root)) continue;
                auto source = std::make_unique<Source>();
                HRESULT status = source->open(activate, root);
                if (SUCCEEDED(status)) {
                    sources.emplace(root, std::move(source));
                } else {
                    retry_after[root] = tick + 1000;
                    last_source_error = status;
                }
            }
            // Surface a backend-wide failure to the service's retry/log path.
            if (!roots.empty() && sources.empty() && FAILED(last_source_error)) return last_source_error;
        }
        // Packet QPC timestamps put renderers on the same timeline. The output
        // clock leaves room for one policy observation plus engine jitter.
        const int64_t ready = frame / kFrames - (process_list.check_interval_ms() + 9) / 10 - 4;
        next_packet = std::max(next_packet, ready - 8);
        validated.erase(validated.begin(), validated.lower_bound(next_packet));
        while (next_packet < ready && !stop(context)) {
            Packet mix{};
            auto packet = validated.find(next_packet);
            if (packet != validated.end()) {
                mix = packet->second;
                validated.erase(packet);
            }
            for (float& sample : mix) sample = std::clamp(sample, -1.f, 1.f);
            send(context, mix.data(), static_cast<uint32_t>(mix.size()));
            ++next_packet;
        }
        Sleep(15);
    }
    return S_OK;
}
} // namespace

#ifdef RD_AUDIO_TEST_DLL
#define RD_AUDIO_API __declspec(dllexport)
#else
#define RD_AUDIO_API
#endif
extern "C" RD_AUDIO_API HRESULT rd_filtered_audio_run_mode(
    uint32_t mode_value, const wchar_t* app_names, void* context, Stopping stopping, Send samples) {
    if (!app_names || !stopping || !samples || mode_value > uint32_t(Mode::Include)) return E_INVALIDARG;
    const auto mode = static_cast<Mode>(mode_value);
    if (!*app_names) {
        if (mode != Mode::Include) return E_INVALIDARG;
        const Packet silence{};
        while (!stopping(context)) {
            samples(context, silence.data(), static_cast<uint32_t>(silence.size()));
            Sleep(10);
        }
        return S_OK;
    }
    HMODULE mmdevapi = LoadLibraryExW(L"mmdevapi.dll", nullptr, LOAD_LIBRARY_SEARCH_SYSTEM32);
    if (!mmdevapi) return HRESULT_FROM_WIN32(GetLastError());
    auto activate = reinterpret_cast<Activate>(GetProcAddress(mmdevapi, "ActivateAudioInterfaceAsync"));
    HRESULT hr = E_NOTIMPL;
    if (activate && SUCCEEDED(hr = CoInitializeEx(nullptr, COINIT_MULTITHREADED))) {
        try {
            Names names;
            const std::wstring value(app_names);
            size_t start = 0;
            while (start < value.size()) {
                size_t end = value.find(L'\n', start);
                names.emplace_back(value.substr(start, end - start));
                if (end == std::wstring::npos) break;
                start = end + 1;
            }
            hr = run(activate, mode, names, context, stopping, samples);
        } catch (const std::bad_alloc&) {
            hr = E_OUTOFMEMORY;
        } catch (...) {
            hr = E_FAIL;
        }
        CoUninitialize();
    }
    // Pending OS activation operations own the callback until it completes.
    // mmdevapi itself is also held by the Windows audio COM service.
    FreeLibrary(mmdevapi);
    return hr;
}

#ifdef RD_AUDIO_TEST_DLL
// Backward compatibility with the first-stage standalone verification harness.
extern "C" RD_AUDIO_API HRESULT rd_filtered_audio_run(
    const wchar_t* excluded_names, void* context, Stopping stopping, Send samples) {
    return rd_filtered_audio_run_mode(uint32_t(Mode::Exclude), excluded_names, context, stopping, samples);
}
#endif
