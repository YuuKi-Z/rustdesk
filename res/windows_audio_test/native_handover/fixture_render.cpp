// Synthetic stereo WASAPI fixture. Open the exact multimedia endpoint that
// the tested product enumerates; do not change device settings or volume.
#include <windows.h>
#include <mmdeviceapi.h>
#include <audioclient.h>
#include <wrl/client.h>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstdint>

using Microsoft::WRL::ComPtr;
static HRESULT play(unsigned hz, bool burst) {
    ComPtr<IMMDeviceEnumerator> devices;
    HRESULT hr = CoCreateInstance(__uuidof(MMDeviceEnumerator), nullptr, CLSCTX_ALL, IID_PPV_ARGS(&devices));
    if (FAILED(hr)) return hr;
    ComPtr<IMMDevice> endpoint;
    if (FAILED(hr = devices->GetDefaultAudioEndpoint(eRender,eMultimedia,&endpoint))) return hr;
    ComPtr<IAudioClient> client;
    if (FAILED(hr = endpoint->Activate(__uuidof(IAudioClient),CLSCTX_ALL,nullptr,
        reinterpret_cast<void**>(client.GetAddressOf())))) return hr;
    WAVEFORMATEX fmt{};
    fmt.wFormatTag = WAVE_FORMAT_PCM; fmt.nSamplesPerSec = 48000; fmt.nChannels = 2;
    fmt.wBitsPerSample = 16; fmt.nBlockAlign = 4; fmt.nAvgBytesPerSec = 48000 * 4;
    if (FAILED(hr = client->Initialize(AUDCLNT_SHAREMODE_SHARED, AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM,
        400000,0,&fmt,nullptr))) return hr;
    ComPtr<IAudioRenderClient> sink;
    if (FAILED(hr = client->GetService(IID_PPV_ARGS(&sink)))) return hr;
    UINT32 capacity = 0;
    if (FAILED(hr = client->GetBufferSize(&capacity))) return hr;
    if (FAILED(hr = client->Start())) return hr;
    puts("ready"); fflush(stdout);
    HANDLE input = GetStdHandle(STD_INPUT_HANDLE);
    uint64_t t = 0;
    for (;;) {
        DWORD available = 0;
        if (!PeekNamedPipe(input,nullptr,0,nullptr,&available,nullptr) || available) break;
        UINT32 padded = 0;
        if (FAILED(hr = client->GetCurrentPadding(&padded))) return hr;
        const UINT32 count = capacity - padded;
        if (count) {
            BYTE* bytes = nullptr;
            if (FAILED(hr = sink->GetBuffer(count,&bytes))) return hr;
            auto out = reinterpret_cast<int16_t*>(bytes);
            for (UINT32 i = 0; i < count; ++i, ++t) {
                const bool on = !burst || (t % 12000 < 1680);
                int16_t value = on ? static_cast<int16_t>(std::lround(500 * std::sin(
                    6.283185307179586 * hz * (t % 48000) / 48000.))) : 0;
                *out++ = value;
                *out++ = value;
            }
            if (FAILED(hr = sink->ReleaseBuffer(count,0))) return hr;
        }
        Sleep(3);
    }
    return client->Stop();
}

int main(int argc, char** argv) {
    if (argc != 3) return 2;
    HRESULT hr = CoInitializeEx(nullptr,COINIT_MULTITHREADED);
    if (SUCCEEDED(hr)) {
        hr = play(static_cast<unsigned>(std::atoi(argv[1])),std::atoi(argv[2]) != 0);
        CoUninitialize();
    }
    return FAILED(hr) ? 1 : 0;
}
