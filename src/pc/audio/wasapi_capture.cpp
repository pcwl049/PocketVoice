#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif

#include "wasapi_capture.h"

#include "../pc_logger.h"
#include "sample_converter.h"

#include <audioclient.h>
#include <avrt.h>
#include <mmdeviceapi.h>
#include <functiondiscoverykeys_devpkey.h>
#include <propvarutil.h>
#include <windows.h>
#include <wrl/client.h>

#include <climits>
#include <memory>
#include <string>
#include <vector>

namespace stt {

namespace {

using Microsoft::WRL::ComPtr;

// Declare before COM references, so their destructors run before CoUninitialize.
struct ComApartment {
    const HRESULT result = CoInitializeEx(nullptr, COINIT_MULTITHREADED);
    ~ComApartment() { if (SUCCEEDED(result)) CoUninitialize(); }
    ComApartment() = default;
    ComApartment(const ComApartment&) = delete;
    ComApartment& operator=(const ComApartment&) = delete;
};

static std::string hresultText(const char* action, HRESULT hr) {
    char buffer[128];
    std::snprintf(buffer, sizeof(buffer), "%s failed: 0x%08lx", action, (unsigned long)hr);
    return buffer;
}

static bool audioFormatFromWaveFormat(const WAVEFORMATEX* wave, AudioFormat& format) {
    if (!wave || !wave->nSamplesPerSec || wave->nSamplesPerSec > INT_MAX) return false;
    bool pcm = wave->wFormatTag == WAVE_FORMAT_PCM;
    bool ieeeFloat = wave->wFormatTag == WAVE_FORMAT_IEEE_FLOAT;
    unsigned validBits = wave->wBitsPerSample;
    if (wave->wFormatTag == WAVE_FORMAT_EXTENSIBLE) {
        if (wave->cbSize < sizeof(WAVEFORMATEXTENSIBLE) - sizeof(WAVEFORMATEX)) return false;
        const auto* ext = reinterpret_cast<const WAVEFORMATEXTENSIBLE*>(wave);
        pcm = ext->SubFormat == KSDATAFORMAT_SUBTYPE_PCM;
        ieeeFloat = ext->SubFormat == KSDATAFORMAT_SUBTYPE_IEEE_FLOAT;
        validBits = ext->Samples.wValidBitsPerSample;
        if (!validBits) return false;
    }
    AudioSampleType type;
    if (ieeeFloat && wave->wBitsPerSample == 32) {
        type = AudioSampleType::Float32;
    } else if (pcm) {
        switch (wave->wBitsPerSample) {
        case 16: type = AudioSampleType::Pcm16; break;
        case 24: type = AudioSampleType::Pcm24; break;
        case 32: type = AudioSampleType::Pcm32; break;
        default: return false;
        }
    } else {
        return false;
    }
    format = {static_cast<int>(wave->nSamplesPerSec), wave->nChannels, type, validBits};
    const auto stride = format.bytesPerFrame();
    return stride && stride == wave->nBlockAlign;
}

static std::string wideToUtf8(const wchar_t* value) {
    if (!value || !*value) return "";
    int bytes = WideCharToMultiByte(CP_UTF8, 0, value, -1, nullptr, 0, nullptr, nullptr);
    if (bytes <= 1) return "";
    std::string out(static_cast<size_t>(bytes), '\0');
    WideCharToMultiByte(CP_UTF8, 0, value, -1, out.data(), bytes, nullptr, nullptr);
    out.pop_back(); // exclude the converted terminator
    return out;
}

static std::string deviceId(IMMDevice* device) {
    if (!device) return "";
    LPWSTR id = nullptr;
    std::string result;
    if (SUCCEEDED(device->GetId(&id))) {
        result = wideToUtf8(id);
    }
    if (id) CoTaskMemFree(id);
    return result;
}

static std::string deviceFriendlyName(IMMDevice* device) {
    if (!device) return "";
    ComPtr<IPropertyStore> store;
    PROPVARIANT value;
    PropVariantInit(&value);
    std::string result;
    if (SUCCEEDED(device->OpenPropertyStore(STGM_READ, &store)) &&
        SUCCEEDED(store->GetValue(PKEY_Device_FriendlyName, &value)) &&
        value.vt == VT_LPWSTR) {
        result = wideToUtf8(value.pwszVal);
    }
    PropVariantClear(&value);
    return result;
}

static std::wstring utf8ToWide(const std::string& value) {
    if (value.empty()) return L"";
    int chars = MultiByteToWideChar(CP_UTF8, 0, value.c_str(), -1, nullptr, 0);
    if (chars <= 1) return L"";
    std::wstring out(static_cast<size_t>(chars), L'\0');
    MultiByteToWideChar(CP_UTF8, 0, value.c_str(), -1, out.data(), chars);
    out.pop_back(); // exclude the converted terminator
    return out;
}

}  // namespace

WasapiCapture::~WasapiCapture() {
    stop();
}

bool WasapiCapture::start(SamplesCallback callback, Mode mode) {
    return start(std::move(callback), mode, "");
}

bool WasapiCapture::start(SamplesCallback callback, Mode mode, std::string deviceId) {
    return launch(std::move(callback), {}, {}, false, mode, std::move(deviceId));
}

bool WasapiCapture::startWithPacketInfo(TimedSamplesCallback callback, CaptureGeneration generation,
                                         bool collectClock, Mode mode, std::string deviceId) {
    if (!callback || !generation) return false;
    return launch({}, std::move(callback), std::move(generation), collectClock, mode, std::move(deviceId));
}

bool WasapiCapture::launch(SamplesCallback callback, TimedSamplesCallback timed, CaptureGeneration generation,
                            bool collectClock, Mode mode, std::string deviceId) {
    if (m_running || (!callback && !timed)) return false;
    setLastError("");
    m_running = true;
    m_thread = std::thread(&WasapiCapture::run, this, std::move(callback), std::move(timed),
                           std::move(generation), collectClock, mode, std::move(deviceId));
    return true;
}

void WasapiCapture::stop() {
    m_running = false;
    if (m_thread.joinable()) {
        m_thread.join();
    }
}

bool WasapiCapture::isRunning() const {
    return m_running;
}

std::string WasapiCapture::lastError() const {
    std::lock_guard<std::mutex> lock(m_mutex);
    return m_lastError;
}

void WasapiCapture::setLastError(const std::string& error) {
    std::lock_guard<std::mutex> lock(m_mutex);
    m_lastError = error;
}

std::vector<WasapiCapture::AudioInputDevice> WasapiCapture::listInputDevices() {
    std::vector<AudioInputDevice> devices;
    ComApartment apartment;
    HRESULT hr = apartment.result;
    if (FAILED(hr)) {
        return devices;
    }

    ComPtr<IMMDeviceEnumerator> enumerator;
    ComPtr<IMMDeviceCollection> collection;
    ComPtr<IMMDevice> defaultDevice;
    std::string defaultId;

    do {
        hr = CoCreateInstance(__uuidof(MMDeviceEnumerator), nullptr, CLSCTX_ALL,
                              __uuidof(IMMDeviceEnumerator), reinterpret_cast<void**>(enumerator.GetAddressOf()));
        if (FAILED(hr)) break;

        if (SUCCEEDED(enumerator->GetDefaultAudioEndpoint(eCapture, eConsole, &defaultDevice))) {
            defaultId = deviceId(defaultDevice.Get());
        }

        hr = enumerator->EnumAudioEndpoints(eCapture, DEVICE_STATE_ACTIVE, &collection);
        if (FAILED(hr)) break;

        UINT count = 0;
        if (FAILED(collection->GetCount(&count))) break;

        for (UINT i = 0; i < count; ++i) {
            ComPtr<IMMDevice> device;
            if (FAILED(collection->Item(i, &device))) continue;

            AudioInputDevice info;
            info.id = deviceId(device.Get());
            info.name = deviceFriendlyName(device.Get());
            if (info.name.empty()) info.name = "Audio input";
            info.is_default = !defaultId.empty() && info.id == defaultId;
            devices.push_back(std::move(info));
        }
    } while (false);

    return devices;
}

void WasapiCapture::run(SamplesCallback callback, TimedSamplesCallback timed, CaptureGeneration generation,
                        bool collectClock, Mode mode, std::string selectedDeviceId) {
    ComApartment apartment;
    HRESULT hr = apartment.result;
    if (FAILED(hr)) {
        setLastError(hresultText("CoInitializeEx", hr));
        m_running = false;
        return;
    }

    ComPtr<IMMDeviceEnumerator> enumerator;
    ComPtr<IMMDevice> device;
    ComPtr<IAudioClient> audioClient;
    ComPtr<IAudioCaptureClient> captureClient;
    WAVEFORMATEX* mixFormat = nullptr;
    HANDLE samplesReady = nullptr;
    HANDLE avrtHandle = nullptr;
    DWORD avrtTaskIndex = 0;

    do {
        hr = CoCreateInstance(__uuidof(MMDeviceEnumerator), nullptr, CLSCTX_ALL,
                              __uuidof(IMMDeviceEnumerator), reinterpret_cast<void**>(enumerator.GetAddressOf()));
        if (FAILED(hr)) {
            setLastError(hresultText("CoCreateInstance(MMDeviceEnumerator)", hr));
            break;
        }

        if (mode == Mode::DefaultInput && !selectedDeviceId.empty()) {
            std::wstring wideId = utf8ToWide(selectedDeviceId);
            hr = enumerator->GetDevice(wideId.c_str(), &device);
            if (FAILED(hr)) {
                setLastError(hresultText("GetDevice", hr));
                break;
            }
        } else {
            const EDataFlow dataFlow = mode == Mode::DefaultOutputLoopback ? eRender : eCapture;
            hr = enumerator->GetDefaultAudioEndpoint(dataFlow, eConsole, &device);
            if (FAILED(hr)) {
                setLastError(hresultText("GetDefaultAudioEndpoint", hr));
                break;
            }
        }

        hr = device->Activate(__uuidof(IAudioClient), CLSCTX_ALL, nullptr, reinterpret_cast<void**>(audioClient.GetAddressOf()));
        if (FAILED(hr)) {
            setLastError(hresultText("Activate(IAudioClient)", hr));
            break;
        }

        hr = audioClient->GetMixFormat(&mixFormat);
        if (FAILED(hr)) {
            setLastError(hresultText("GetMixFormat", hr));
            break;
        }

        AudioFormat sourceFormat;
        if (!audioFormatFromWaveFormat(mixFormat, sourceFormat)) {
            setLastError("Unsupported or invalid WASAPI mix format");
            break;
        }
        const size_t sourceFrameBytes = mixFormat->nBlockAlign;
        AudioStreamConverter converter(sourceFormat);
        uint64_t converterEpoch = 0;
        uint64_t sourceFrames = 0;
        uint64_t normalizedSamples = 0;
        uint64_t previousGeneration = generation ? generation() : 0;

        samplesReady = CreateEventW(nullptr, FALSE, FALSE, nullptr);
        if (!samplesReady) {
            setLastError("CreateEventW failed");
            break;
        }

        DWORD streamFlags = AUDCLNT_STREAMFLAGS_EVENTCALLBACK;
        if (mode == Mode::DefaultOutputLoopback) {
            streamFlags |= AUDCLNT_STREAMFLAGS_LOOPBACK;
        }

        hr = audioClient->Initialize(AUDCLNT_SHAREMODE_SHARED,
                                     streamFlags,
                                     10000000,
                                     0,
                                     mixFormat,
                                     nullptr);
        if (FAILED(hr)) {
            setLastError(hresultText("IAudioClient::Initialize", hr));
            break;
        }

        hr = audioClient->SetEventHandle(samplesReady);
        if (FAILED(hr)) {
            setLastError(hresultText("SetEventHandle", hr));
            break;
        }

        hr = audioClient->GetService(__uuidof(IAudioCaptureClient), reinterpret_cast<void**>(captureClient.GetAddressOf()));
        if (FAILED(hr)) {
            setLastError(hresultText("GetService(IAudioCaptureClient)", hr));
            break;
        }

        avrtHandle = AvSetMmThreadCharacteristicsW(L"Audio", &avrtTaskIndex);

        hr = audioClient->Start();
        if (FAILED(hr)) {
            setLastError(hresultText("IAudioClient::Start", hr));
            break;
        }

        std::string captureName = deviceFriendlyName(device.Get());
        pcLogf(PcLogLevel::Info,
               "Audio",
               "WASAPI %s started: %s, %d Hz, %d channel(s)",
               mode == Mode::DefaultOutputLoopback ? "loopback" : "capture",
               captureName.empty() ? "default device" : captureName.c_str(),
               sourceFormat.sample_rate,
               sourceFormat.channels);

        while (m_running) {
            DWORD waitResult = WaitForSingleObject(samplesReady, 200);
            if (waitResult != WAIT_OBJECT_0 && waitResult != WAIT_TIMEOUT) {
                setLastError("WaitForSingleObject failed");
                break;
            }

            UINT32 packetFrames = 0;
            hr = captureClient->GetNextPacketSize(&packetFrames);
            if (FAILED(hr)) {
                setLastError(hresultText("GetNextPacketSize", hr));
                break;
            }

            while (packetFrames > 0) {
                BYTE* data = nullptr;
                UINT32 frames = 0;
                DWORD flags = 0;
                UINT64 deviceFrame = 0;
                UINT64 qpc100ns = 0;
                const uint64_t generationAtRead = timed ? generation() : 0;
                LARGE_INTEGER qpcBefore{}, qpcAfter{};
                if (collectClock) QueryPerformanceCounter(&qpcBefore);
                hr = captureClient->GetBuffer(&data, &frames, &flags,
                                              collectClock ? &deviceFrame : nullptr, collectClock ? &qpc100ns : nullptr);
                if (collectClock) QueryPerformanceCounter(&qpcAfter);
                if (FAILED(hr)) {
                    setLastError(hresultText("GetBuffer", hr));
                    break;
                }

                const bool silent = (flags & AUDCLNT_BUFFERFLAGS_SILENT) != 0;
                const bool discontinuity = (flags & AUDCLNT_BUFFERFLAGS_DATA_DISCONTINUITY) != 0;
                if (discontinuity || generationAtRead != previousGeneration) {
                    converter = AudioStreamConverter(sourceFormat);
                    ++converterEpoch;
                    sourceFrames = 0;
                    normalizedSamples = 0;
                }
                previousGeneration = generationAtRead;
                auto samples = converter.append(silent ? nullptr : data, size_t(frames) * sourceFrameBytes);
                hr = captureClient->ReleaseBuffer(frames);
                if (FAILED(hr)) {
                    setLastError(hresultText("ReleaseBuffer", hr));
                    break;
                }
                if (timed && frames != 0) {
                    timed(samples.data(), samples.size(),
                          PacketTiming{converterEpoch, sourceFrames, normalizedSamples, deviceFrame, qpc100ns,
                                       generationAtRead, qpcBefore.QuadPart, qpcAfter.QuadPart,
                                       static_cast<uint32_t>(sourceFormat.sample_rate), frames,
                                       collectClock && (flags & AUDCLNT_BUFFERFLAGS_TIMESTAMP_ERROR) == 0,
                                       discontinuity, silent});
                    sourceFrames += frames;
                    normalizedSamples += samples.size();
                } else if (callback && !samples.empty()) {
                    callback(samples.data(), samples.size());
                }

                hr = captureClient->GetNextPacketSize(&packetFrames);
                if (FAILED(hr)) {
                    setLastError(hresultText("GetNextPacketSize", hr));
                    break;
                }
            }

            if (FAILED(hr)) break;
        }

        audioClient->Stop();
    } while (false);

    if (avrtHandle) AvRevertMmThreadCharacteristics(avrtHandle);
    if (samplesReady) CloseHandle(samplesReady);
    if (mixFormat) CoTaskMemFree(mixFormat);

    m_running = false;
}

}  // namespace stt
