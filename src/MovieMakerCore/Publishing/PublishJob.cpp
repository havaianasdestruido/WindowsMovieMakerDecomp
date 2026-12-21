#include "pch.h"

/*
 * PublishJob.cpp
 *
 * Implementation of PublishJob, PublishBackgroundJob, PublishBackgroundWorker,
 * and PublishProgressCallBack.
 *
 * Built with MSVC 11.0 (VS2012), targets Windows 6.2+ (Win8+).
 *
 * Copyright (c) Microsoft Corporation. All rights reserved.
 * Source recreation for research and interoperability purposes.
 */

#include "PublishJob.h"
#include "PublishClasses.h"
#include "../HMREngine/DXResources/EngineDX.h"
#include "../HMREngine/Engine.h"
#include "../StoryboardManager/StoryboardManager.h"
#include <algorithm>
#include <process.h>

// Bounds for the offline encode path. The project file is not a trusted
// input; cap dimensions and duration so a hostile project cannot force an
// unbounded render/encode pass.
static const DWORD    kMaxEncodeDimension   = 4096;
static const LONGLONG kMaxEncodeDurationHns = 4LL * 3600LL * 10000000LL; // 4 hours

// ============================================================================
// BGRA -> NV12 conversion (BT.601, 8-bit, 2x2 chroma average)
// ============================================================================
static void FillNv12FromBgra(const BYTE* pBgra, UINT cbRowPitch,
    DWORD dwWidth, DWORD dwHeight, BYTE* pYuv, size_t cbYuv)
{
    const DWORD cx2 = (dwWidth + 1) >> 1;
    const DWORD cy2 = (dwHeight + 1) >> 1;
    const size_t cbYPlane = static_cast<size_t>(dwWidth) * dwHeight;
    const size_t cbUVStride = static_cast<size_t>(cx2) * 2;

    if (cbYuv < cbYPlane + static_cast<size_t>(cy2) * cbUVStride)
        return;

    for (DWORD y = 0; y < dwHeight; ++y)
    {
        const BYTE* pRow = pBgra + static_cast<size_t>(y) * cbRowPitch;
        BYTE* pY = pYuv + static_cast<size_t>(y) * dwWidth;
        for (DWORD x = 0; x < dwWidth; ++x)
        {
            const BYTE B = pRow[x * 4 + 0];
            const BYTE G = pRow[x * 4 + 1];
            const BYTE R = pRow[x * 4 + 2];
            const int nY = ((66 * R + 129 * G + 25 * B + 128) >> 8) + 16;
            pY[x] = static_cast<BYTE>(nY > 255 ? 255 : (nY < 0 ? 0 : nY));
        }
    }

    for (DWORD cy = 0; cy < cy2; ++cy)
    {
        const DWORD y0 = (cy * 2 < dwHeight) ? cy * 2 : dwHeight - 1;
        const DWORD y1 = (cy * 2 + 1 < dwHeight) ? cy * 2 + 1 : y0;
        const BYTE* pRow0 = pBgra + static_cast<size_t>(y0) * cbRowPitch;
        const BYTE* pRow1 = pBgra + static_cast<size_t>(y1) * cbRowPitch;
        BYTE* pC = pYuv + cbYPlane + static_cast<size_t>(cy) * cbUVStride;

        for (DWORD cx = 0; cx < cx2; ++cx)
        {
            const DWORD x0 = (cx * 2 < dwWidth) ? cx * 2 : dwWidth - 1;
            const DWORD x1 = (cx * 2 + 1 < dwWidth) ? cx * 2 + 1 : x0;

            const BYTE B00 = pRow0[x0 * 4 + 0], G00 = pRow0[x0 * 4 + 1], R00 = pRow0[x0 * 4 + 2];
            const BYTE B01 = pRow0[x1 * 4 + 0], G01 = pRow0[x1 * 4 + 1], R01 = pRow0[x1 * 4 + 2];
            const BYTE B10 = pRow1[x0 * 4 + 0], G10 = pRow1[x0 * 4 + 1], R10 = pRow1[x0 * 4 + 2];
            const BYTE B11 = pRow1[x1 * 4 + 0], G11 = pRow1[x1 * 4 + 1], R11 = pRow1[x1 * 4 + 2];

            const int R = (R00 + R01 + R10 + R11 + 2) >> 2;
            const int G = (G00 + G01 + G10 + G11 + 2) >> 2;
            const int B = (B00 + B01 + B10 + B11 + 2) >> 2;

            const int nCb = ((-38 * R - 74 * G + 112 * B + 128) >> 8) + 128;
            const int nCr = ((112 * R - 94 * G - 18 * B + 128) >> 8) + 128;

            pC[cx * 2 + 0] = static_cast<BYTE>(nCb > 255 ? 255 : (nCb < 0 ? 0 : nCb));
            pC[cx * 2 + 1] = static_cast<BYTE>(nCr > 255 ? 255 : (nCr < 0 ? 0 : nCr));
        }
    }
}

// ============================================================================
// PublishProgressCallBack implementation
// ============================================================================

PublishProgressCallBack::PublishProgressCallBack()
{
}

PublishProgressCallBack::~PublishProgressCallBack()
{
}

// ============================================================================
// PublishJob implementation
// ============================================================================

PublishJob::PublishJob()
    : m_dwJobId(0)
    , m_dwProfileIndex(0)
    , m_dwWidth(1920)
    , m_dwHeight(1080)
    , m_dwQuality(80)
    , m_status(PublishJobStatusPending)
    , m_hrResult(S_OK)
    , m_flOverallProgress(0.0f)
    , m_flEncodeProgress(0.0f)
    , m_flUploadProgress(0.0f)
    , m_bCancelled(false)
    , m_bPaused(false)
    , m_bEncodeDXFailed(false)
    , m_pCallback(nullptr)
{
}

PublishJob::~PublishJob()
{
}

void PublishJob::SetJobId(DWORD dwJobId)
{
    m_dwJobId = dwJobId;
}

DWORD PublishJob::GetJobId() const throw()
{
    return m_dwJobId;
}

void PublishJob::SetJobName(LPCWSTR pszName)
{
    m_strJobName = pszName ? pszName : L"";
}

ATL::CString PublishJob::GetJobName() const
{
    return m_strJobName;
}

void PublishJob::SetInputPath(LPCWSTR pszPath)
{
    m_strInputPath = pszPath ? pszPath : L"";
}

ATL::CString PublishJob::GetInputPath() const
{
    return m_strInputPath;
}

void PublishJob::SetOutputPath(LPCWSTR pszPath)
{
    m_strOutputPath = pszPath ? pszPath : L"";
}

ATL::CString PublishJob::GetOutputPath() const
{
    return m_strOutputPath;
}

void PublishJob::SetServiceName(LPCWSTR pszService)
{
    m_strServiceName = pszService ? pszService : L"";
}

ATL::CString PublishJob::GetServiceName() const
{
    return m_strServiceName;
}

void PublishJob::SetProfileIndex(DWORD dwProfileIndex)
{
    m_dwProfileIndex = dwProfileIndex;
}

DWORD PublishJob::GetProfileIndex() const throw()
{
    return m_dwProfileIndex;
}

void PublishJob::SetWidth(DWORD dwWidth)
{
    m_dwWidth = (dwWidth > 0) ? dwWidth : 1920;
}

DWORD PublishJob::GetWidth() const throw()
{
    return m_dwWidth;
}

void PublishJob::SetHeight(DWORD dwHeight)
{
    m_dwHeight = (dwHeight > 0) ? dwHeight : 1080;
}

DWORD PublishJob::GetHeight() const throw()
{
    return m_dwHeight;
}

void PublishJob::SetQuality(DWORD dwQuality)
{
    m_dwQuality = (dwQuality > 100) ? 100 : dwQuality;
}

DWORD PublishJob::GetQuality() const throw()
{
    return m_dwQuality;
}

HRESULT PublishJob::Start(PublishProgressCallBack* pCallback)
{
    if (m_status != PublishJobStatusPending)
        return E_UNEXPECTED;

    m_pCallback = pCallback;
    m_bCancelled = false;
    m_status = PublishJobStatusEncoding;

    if (m_pCallback)
    {
        m_pCallback->OnStageChanged(1, L"Encoding");
        m_pCallback->OnProgressChanged(0.0f, L"Starting encode...");
    }

    // Encode the movie
    HRESULT hr = Encode();
    if (FAILED(hr))
    {
        m_status = PublishJobStatusFailed;
        m_hrResult = hr;
        m_strResultMessage = L"Encoding failed";

        if (m_pCallback)
            m_pCallback->OnCompleted(hr, L"Encoding failed");

        return hr;
    }

    if (m_bCancelled)
    {
        m_status = PublishJobStatusCancelled;
        return E_ABORT;
    }

    // Upload to service
    HRESULT hrUpload = Upload();
    if (FAILED(hrUpload) && hrUpload != E_ABORT)
    {
        m_status = PublishJobStatusFailed;
        m_hrResult = hrUpload;

        if (m_pCallback)
            m_pCallback->OnCompleted(hrUpload, m_strResultMessage);
    }
    else if (hrUpload == E_ABORT)
    {
        m_status = PublishJobStatusCancelled;
        m_hrResult = E_ABORT;
    }
    else
    {
        m_status = PublishJobStatusCompleted;
        m_hrResult = S_OK;
    }

    return hrUpload;
}

HRESULT PublishJob::Cancel()
{
    m_bCancelled = true;
    m_status = PublishJobStatusCancelled;
    m_hrResult = E_ABORT;

    if (m_pCallback)
        m_pCallback->OnCompleted(E_ABORT, L"Publish cancelled");

    return S_OK;
}

HRESULT PublishJob::Pause()
{
    if (m_status != PublishJobStatusEncoding && m_status != PublishJobStatusUploading)
        return E_UNEXPECTED;

    if (m_bPaused)
        return S_FALSE;

    m_bPaused = true;

    if (m_pCallback)
        m_pCallback->OnProgressChanged(m_flOverallProgress, L"Paused");

    return S_OK;
}

HRESULT PublishJob::Resume()
{
    if (!m_bPaused)
        return E_UNEXPECTED;

    m_bPaused = false;

    if (m_pCallback)
    {
        LPCWSTR pszStatus = (m_status == PublishJobStatusEncoding) ? L"Encoding..." : L"Uploading...";
        m_pCallback->OnProgressChanged(m_flOverallProgress, pszStatus);
    }

    return S_OK;
}

PublishJobStatus PublishJob::GetStatus() const throw()
{
    return m_status;
}

bool PublishJob::IsCompleted() const throw()
{
    return m_status == PublishJobStatusCompleted;
}

bool PublishJob::IsFailed() const throw()
{
    return m_status == PublishJobStatusFailed;
}

bool PublishJob::IsCancelled() const throw()
{
    return m_status == PublishJobStatusCancelled;
}

HRESULT PublishJob::GetResult() const throw()
{
    return m_hrResult;
}

ATL::CString PublishJob::GetResultMessage() const
{
    return m_strResultMessage;
}

ATL::CString PublishJob::GetResultUrl() const
{
    return m_strResultUrl;
}

float PublishJob::GetOverallProgress() const throw()
{
    return m_flOverallProgress;
}

float PublishJob::GetEncodeProgress() const throw()
{
    return m_flEncodeProgress;
}

float PublishJob::GetUploadProgress() const throw()
{
    return m_flUploadProgress;
}

// ============================================================================
// RenderTimelineFrame
// ============================================================================
// Renders a single timeline frame at dblTimeSec into a caller-provided NV12
// buffer through the HMREngine DX encode target. The GPU path is best-effort:
// when the device cannot be created or the frame cannot be read back, the
// buffer is zeroed (black) instead of failing the encode or emitting
// synthetic data.
//
HRESULT PublishJob::RenderTimelineFrame(double dblTimeSec, DWORD dwWidth,
    DWORD dwHeight, BYTE* pYuv, DWORD cbYuv)
{
    if (!pYuv)
        return E_POINTER;
    if (dwWidth == 0 || dwHeight == 0 ||
        dwWidth > kMaxEncodeDimension || dwHeight > kMaxEncodeDimension)
        return E_INVALIDARG;

    const size_t cbYPlane = static_cast<size_t>(dwWidth) * dwHeight;
    const size_t cbUVPlane = static_cast<size_t>((dwWidth + 1) / 2) *
                             static_cast<size_t>((dwHeight + 1) / 2) * 2;
    const size_t cbRequired = cbYPlane + cbUVPlane;

    if (cbYuv < cbRequired)
        return E_INVALIDARG;

    // Lazily create the headless DX encode target on the first frame. The
    // engine is created on this (worker) thread; RenderFrame needs no window.
    if (!m_spEncodeDX && !m_bEncodeDXFailed)
    {
        HMREngine::EngineDesc desc;
        desc.width = dwWidth;
        desc.height = dwHeight;
        desc.windowed = true;
        desc.vsync = false;

        std::unique_ptr<HMREngine::DX::EncodeDX> spDX(
            new (std::nothrow) HMREngine::DX::EncodeDX());
        if (spDX)
        {
            HRESULT hrInit = spDX->InitializeDevice(desc);
            if (SUCCEEDED(hrInit))
                hrInit = spDX->BeginEncode(dwWidth, dwHeight, 30);
            if (SUCCEEDED(hrInit))
                m_spEncodeDX = std::move(spDX);
            else
                m_bEncodeDXFailed = true;
        }
        else
        {
            m_bEncodeDXFailed = true;
        }
    }

    if (!m_spEncodeDX)
    {
        ZeroMemory(pYuv, cbRequired);
        return S_OK;
    }

    HRESULT hr = m_spEncodeDX->RenderFrame(dblTimeSec);
    if (SUCCEEDED(hr))
    {
        CComPtr<ID3D11Texture2D> spTex;
        hr = m_spEncodeDX->ReadBackBuffer(&spTex);
        if (SUCCEEDED(hr))
        {
            void* pData = nullptr;
            UINT cbRowPitch = 0;
            hr = m_spEncodeDX->MapBuffer(&pData, &cbRowPitch);
            if (SUCCEEDED(hr))
            {
                FillNv12FromBgra(static_cast<const BYTE*>(pData), cbRowPitch,
                                 dwWidth, dwHeight, pYuv, cbRequired);
                m_spEncodeDX->UnmapBuffer();
            }
        }
    }

    if (FAILED(hr))
    {
        ZeroMemory(pYuv, cbRequired);
        m_bEncodeDXFailed = true;
    }

    return S_OK;
}

// ============================================================================
// PublishJob::Encode
// ============================================================================
HRESULT PublishJob::Encode()
{
    if (m_pCallback)
        m_pCallback->OnProgressChanged(0.0f, L"Initializing encoder...");

    if (m_strOutputPath.IsEmpty())
        return E_INVALIDARG;

    LPCWSTR pszExt = PathFindExtension(m_strOutputPath);
    bool bWMV = (pszExt && _wcsicmp(pszExt, L".wmv") == 0);

    HRESULT hr = MFStartup(MF_VERSION, MFSTARTUP_LITE);
    if (FAILED(hr))
        return hr;

    CComPtr<IMFSinkWriter> spSinkWriter;
    hr = MFCreateSinkWriterFromURL(m_strOutputPath, NULL, NULL, &spSinkWriter);
    if (FAILED(hr))
    {
        MFShutdown();
        return hr;
    }

    const DWORD dwVideoBitrate = 1000000 + (m_dwQuality * 90000);
    DWORD dwVideoStreamIndex = 0;
    DWORD dwAudioStreamIndex = (DWORD)-1;

    if (!m_strInputPath.IsEmpty() && PathFileExists(m_strInputPath))
    {
        CComPtr<IMFSourceReader> spSourceReader;
        hr = MFCreateSourceReaderFromURL(m_strInputPath, NULL, &spSourceReader);
        if (FAILED(hr))
        {
            MFShutdown();
            return hr;
        }

        bool fHasVideo = false;
        bool fHasAudio = false;

        CComPtr<IMFMediaType> spNativeVideoType;
        hr = spSourceReader.p->GetNativeMediaType(
            MF_SOURCE_READER_FIRST_VIDEO_STREAM, 0, &spNativeVideoType);
        fHasVideo = SUCCEEDED(hr);

        if (fHasVideo)
        {
            CComPtr<IMFMediaType> spOutputVideoType;
            hr = MFCreateMediaType(&spOutputVideoType);
            if (SUCCEEDED(hr))
            {
                spNativeVideoType.p->CopyAllItems(spOutputVideoType);

                GUID guidVideoSubtype = bWMV ? MFVideoFormat_WMVVC1 : MFVideoFormat_H264;
                spOutputVideoType.p->SetGUID(MF_MT_SUBTYPE, guidVideoSubtype);
                spOutputVideoType.p->SetUINT32(MF_MT_AVG_BITRATE, dwVideoBitrate);
                MFSetAttributeSize(spOutputVideoType, MF_MT_FRAME_SIZE, m_dwWidth, m_dwHeight);
                spOutputVideoType.p->SetUINT32(MF_MT_INTERLACE_MODE, MFVideoInterlace_Progressive);
                MFSetAttributeRatio(spOutputVideoType, MF_MT_FRAME_RATE, 30, 1);

                hr = spSinkWriter.p->AddStream(spOutputVideoType, &dwVideoStreamIndex);
            }
        }

        CComPtr<IMFMediaType> spNativeAudioType;
        hr = spSourceReader.p->GetNativeMediaType(
            MF_SOURCE_READER_FIRST_AUDIO_STREAM, 0, &spNativeAudioType);
        fHasAudio = SUCCEEDED(hr);

        if (fHasAudio)
        {
            CComPtr<IMFMediaType> spOutputAudioType;
            hr = MFCreateMediaType(&spOutputAudioType);
            if (SUCCEEDED(hr))
            {
                spNativeAudioType.p->CopyAllItems(spOutputAudioType);

                GUID guidAudioSubtype = bWMV ? MFAudioFormat_WMAudioV9 : MFAudioFormat_AAC;
                spOutputAudioType.p->SetGUID(MF_MT_SUBTYPE, guidAudioSubtype);
                spOutputAudioType.p->SetUINT32(MF_MT_AUDIO_SAMPLES_PER_SECOND, 44100);
                spOutputAudioType.p->SetUINT32(MF_MT_AUDIO_NUM_CHANNELS, 2);
                spOutputAudioType.p->SetUINT32(MF_MT_AUDIO_BITS_PER_SAMPLE, 16);

                hr = spSinkWriter.p->AddStream(spOutputAudioType, &dwAudioStreamIndex);
            }
        }

        if (SUCCEEDED(hr))
            hr = spSinkWriter.p->BeginWriting();

        if (FAILED(hr))
        {
            MFShutdown();
            return hr;
        }

        LONGLONG llDuration = 0;
        PROPVARIANT var;
        PropVariantInit(&var);
        hr = spSourceReader.p->GetPresentationAttribute(
            (DWORD)MF_SOURCE_READER_MEDIASOURCE, MF_PD_DURATION, &var);
        if (SUCCEEDED(hr))
        {
            llDuration = var.uhVal.QuadPart;
            PropVariantClear(&var);
        }

        while (true)
        {
            if (m_bCancelled)
            {
                spSinkWriter.p->Finalize();
                MFShutdown();
                return E_ABORT;
            }

            while (m_bPaused)
                ::Sleep(100);

            if (m_bCancelled)
            {
                spSinkWriter.p->Finalize();
                MFShutdown();
                return E_ABORT;
            }

            DWORD dwFlags = 0;
            LONGLONG llPosition = 0;
            CComPtr<IMFSample> spVideoSample;
            hr = spSourceReader.p->ReadSample(
                MF_SOURCE_READER_FIRST_VIDEO_STREAM,
                0, NULL, &dwFlags, &llPosition, &spVideoSample);

            if (FAILED(hr))
                break;

            if (dwFlags & MF_SOURCE_READERF_ENDOFSTREAM)
                break;

            if (spVideoSample)
            {
                hr = spSinkWriter.p->WriteSample(dwVideoStreamIndex, spVideoSample);
                if (FAILED(hr))
                    break;

                if (llDuration > 0 && llPosition > 0)
                {
                    float flProgress = static_cast<float>(llPosition) /
                                      static_cast<float>(llDuration);
                    if (flProgress > 1.0f) flProgress = 1.0f;
                    m_flEncodeProgress = flProgress;
                    m_flOverallProgress = flProgress * 0.8f;

                    if (m_pCallback)
                    {
                        WCHAR szStatus[128];
                        StringCchPrintfW(szStatus, ARRAYSIZE(szStatus),
                            L"Encoding... %d%%", static_cast<int>(flProgress * 100.0f));
                        m_pCallback->OnProgressChanged(m_flOverallProgress, szStatus);
                    }
                }
            }

            if (fHasAudio && dwAudioStreamIndex != (DWORD)-1)
            {
                while (true)
                {
                    DWORD dwAudioFlags = 0;
                    LONGLONG llAudioPos = 0;
                    CComPtr<IMFSample> spAudioSample;
                    hr = spSourceReader.p->ReadSample(
                        MF_SOURCE_READER_FIRST_AUDIO_STREAM,
                        0, NULL, &dwAudioFlags, &llAudioPos, &spAudioSample);

                    if (FAILED(hr) || (dwAudioFlags & MF_SOURCE_READERF_ENDOFSTREAM))
                        break;

                    if (spAudioSample)
                        spSinkWriter.p->WriteSample(dwAudioStreamIndex, spAudioSample);
                    else
                        break;
                }
            }
        }

        if (SUCCEEDED(hr))
            hr = spSinkWriter.p->Finalize();
    }
    else
    {
        CComPtr<IMFMediaType> spVideoType;
        hr = MFCreateMediaType(&spVideoType);
        if (SUCCEEDED(hr))
        {
            spVideoType.p->SetGUID(MF_MT_MAJOR_TYPE, MFMediaType_Video);
            spVideoType.p->SetGUID(MF_MT_SUBTYPE, bWMV ? MFVideoFormat_WMVVC1 : MFVideoFormat_H264);
            spVideoType.p->SetUINT32(MF_MT_AVG_BITRATE, dwVideoBitrate);
            spVideoType.p->SetUINT32(MF_MT_INTERLACE_MODE, MFVideoInterlace_Progressive);
            MFSetAttributeRatio(spVideoType, MF_MT_FRAME_RATE, 30, 1);
            MFSetAttributeSize(spVideoType, MF_MT_FRAME_SIZE, m_dwWidth, m_dwHeight);

            hr = spSinkWriter.p->AddStream(spVideoType, &dwVideoStreamIndex);
        }

        CComPtr<IMFMediaType> spAudioType;
        if (SUCCEEDED(hr))
        {
            hr = MFCreateMediaType(&spAudioType);
            if (SUCCEEDED(hr))
            {
                spAudioType.p->SetGUID(MF_MT_MAJOR_TYPE, MFMediaType_Audio);
                spAudioType.p->SetGUID(MF_MT_SUBTYPE, bWMV ? MFAudioFormat_WMAudioV9 : MFAudioFormat_AAC);
                spAudioType.p->SetUINT32(MF_MT_AUDIO_SAMPLES_PER_SECOND, 44100);
                spAudioType.p->SetUINT32(MF_MT_AUDIO_NUM_CHANNELS, 2);
                spAudioType.p->SetUINT32(MF_MT_AUDIO_BITS_PER_SAMPLE, 16);

                hr = spSinkWriter.p->AddStream(spAudioType, &dwAudioStreamIndex);
            }
        }

        if (SUCCEEDED(hr))
            hr = spSinkWriter.p->BeginWriting();

        if (SUCCEEDED(hr))
        {
            const LONGLONG llFrameDuration = 10 * 1000 * 1000 / 30;

            // Frame count from the current project timeline when available;
            // falls back to the original fixed 90-frame default. Encode at
            // the fixed 30 fps cadence matching the SinkWriter media types
            // and the 1470-sample audio chunks.
            LONGLONG llDurationHns = 0;

            StoryboardManager::StoryboardManager& sm =
                StoryboardManager::StoryboardManager::GetInstance();
            StoryboardManager::MovieProject* pProject = sm.GetProject();
            if (pProject)
                llDurationHns = sm.GetTotalDurationHns();

            if (llDurationHns <= 0)
                llDurationHns = static_cast<LONGLONG>(90) * llFrameDuration;
            else if (llDurationHns > kMaxEncodeDurationHns)
                llDurationHns = kMaxEncodeDurationHns;

            const DWORD dwFrameCount = (llDurationHns <= 0)
                ? 90
                : static_cast<DWORD>(
                    (static_cast<UINT64>(llDurationHns) + llFrameDuration - 1) / llFrameDuration);

            const size_t cbYuvRequired = static_cast<size_t>(m_dwWidth) * m_dwHeight +
                static_cast<size_t>((m_dwWidth + 1) / 2) * static_cast<size_t>((m_dwHeight + 1) / 2) * 2;

            for (DWORD i = 0; i < dwFrameCount && SUCCEEDED(hr); ++i)
            {
                if (m_bCancelled)
                {
                spSinkWriter.p->Finalize();
                MFShutdown();
                return E_ABORT;
                }

                while (m_bPaused)
                    ::Sleep(100);

                if (m_bCancelled)
                {
                spSinkWriter.p->Finalize();
                MFShutdown();
                return E_ABORT;
                }

                const LONGLONG llTimeHns = i * llFrameDuration;
                const double dblTimeSec = static_cast<double>(llTimeHns) / 10000000.0;

                DWORD cbBuffer = static_cast<DWORD>(cbYuvRequired);
                CComPtr<IMFSample> spVideoSample;
                hr = MFCreateSample(&spVideoSample);
                if (SUCCEEDED(hr))
                {
                    CComPtr<IMFMediaBuffer> spBuffer;
                    hr = MFCreateMemoryBuffer(cbBuffer, &spBuffer);
                    if (SUCCEEDED(hr))
                        hr = spVideoSample.p->AddBuffer(spBuffer);
                    if (SUCCEEDED(hr))
                    {
                        BYTE* pData = nullptr;
                        DWORD cbMax = 0;
                        hr = spBuffer.p->Lock(&pData, &cbMax, nullptr);
                        if (SUCCEEDED(hr))
                        {
                            hr = RenderTimelineFrame(dblTimeSec, m_dwWidth, m_dwHeight,
                                                     pData, cbMax);
                            spBuffer.p->Unlock();
                            if (SUCCEEDED(hr))
                                spBuffer.p->SetCurrentLength(cbBuffer);
                        }
                    }

                    if (SUCCEEDED(hr))
                    {
                        spVideoSample.p->SetSampleTime(i * llFrameDuration);
                        spVideoSample.p->SetSampleDuration(llFrameDuration);
                        hr = spSinkWriter.p->WriteSample(dwVideoStreamIndex, spVideoSample);
                    }
                }

                if (SUCCEEDED(hr))
                {
                    const DWORD dwAudioSamplesPerFrame = 1470;
                    const DWORD cbAudioBuffer = dwAudioSamplesPerFrame * 2 * sizeof(INT16);
                    CComPtr<IMFSample> spAudioSample;
                    hr = MFCreateSample(&spAudioSample);
                    if (SUCCEEDED(hr))
                    {
                        CComPtr<IMFMediaBuffer> spAudioBuffer;
                        hr = MFCreateMemoryBuffer(cbAudioBuffer, &spAudioBuffer);
                        if (SUCCEEDED(hr))
                            hr = spAudioSample.p->AddBuffer(spAudioBuffer);
                        if (SUCCEEDED(hr))
                        {
                            BYTE* pAudioData = nullptr;
                            hr = spAudioBuffer.p->Lock(&pAudioData, nullptr, nullptr);
                            if (SUCCEEDED(hr))
                            {
                                ZeroMemory(pAudioData, cbAudioBuffer);
                                spAudioBuffer.p->Unlock();
                                spAudioBuffer.p->SetCurrentLength(cbAudioBuffer);
                            }
                        }

                        if (SUCCEEDED(hr))
                        {
                            spAudioSample.p->SetSampleTime(i * llFrameDuration);
                            spAudioSample.p->SetSampleDuration(llFrameDuration);
                            hr = spSinkWriter.p->WriteSample(dwAudioStreamIndex, spAudioSample);
                        }
                    }
                }

                if (SUCCEEDED(hr))
                {
                    m_flEncodeProgress = static_cast<float>(i + 1) / static_cast<float>(dwFrameCount);
                    m_flOverallProgress = m_flEncodeProgress * 0.8f;

                    if (m_pCallback)
                    {
                        WCHAR szStatus[128];
                        StringCchPrintfW(szStatus, ARRAYSIZE(szStatus),
                            L"Encoding... %d%%", static_cast<int>(m_flEncodeProgress * 100.0f));
                        m_pCallback->OnProgressChanged(m_flOverallProgress, szStatus);
                    }
                }
            }

            if (SUCCEEDED(hr))
                hr = spSinkWriter.p->Finalize();
        }
    }

    MFShutdown();

    if (FAILED(hr))
    {
        m_status = PublishJobStatusFailed;
        m_hrResult = hr;
        m_strResultMessage = L"Encoding failed";

        if (m_pCallback)
            m_pCallback->OnCompleted(hr, L"Encoding failed");

        return hr;
    }

    m_flEncodeProgress = 1.0f;
    m_flOverallProgress = 1.0f;
    m_strResultMessage = L"Encoding completed successfully";

    if (m_pCallback)
        m_pCallback->OnProgressChanged(1.0f, L"Encoding complete");

    return S_OK;
}

HRESULT PublishJob::Upload()
{
    if (m_strOutputPath.IsEmpty() && m_strServiceName.IsEmpty())
    {
        m_status = PublishJobStatusCompleted;
        m_flUploadProgress = 1.0f;
        m_flOverallProgress = 1.0f;
        m_strResultMessage = L"Published successfully";

        if (m_pCallback)
            m_pCallback->OnCompleted(S_OK, L"Published successfully");

        return S_OK;
    }

    m_status = PublishJobStatusUploading;

    if (m_pCallback)
    {
        m_pCallback->OnStageChanged(2, L"Uploading");
        m_pCallback->OnProgressChanged(m_flOverallProgress, L"Starting upload...");
    }

    if (m_bCancelled)
    {
        m_status = PublishJobStatusCancelled;
        m_hrResult = E_ABORT;
        if (m_pCallback)
            m_pCallback->OnCompleted(E_ABORT, L"Upload cancelled");
        return E_ABORT;
    }

    std::unique_ptr<PublishServiceBase> spService;
    PublishServiceType serviceType = PublishServiceTypeLocal;

    if (m_strServiceName.CompareNoCase(L"YouTube") == 0)
    {
        PublishServiceYouTube* pYouTube = new PublishServiceYouTube();
        spService.reset(pYouTube);
        serviceType = PublishServiceTypeYouTube;
    }
    else if (m_strServiceName.CompareNoCase(L"Facebook") == 0)
    {
        serviceType = PublishServiceTypeFacebook;
    }
    else if (m_strServiceName.CompareNoCase(L"SkyDrive") == 0 || m_strServiceName.CompareNoCase(L"OneDrive") == 0)
    {
        PublishServiceSkyDrive* pSkyDrive = new PublishServiceSkyDrive();
        spService.reset(pSkyDrive);
        serviceType = PublishServiceTypeSkyDrive;
    }

    if (spService)
    {
        PublishItemProperties* pProps = PublishItemPropertyStore::GetDefaultProperties(serviceType);
        if (pProps)
        {
            ATL::CString strToken = pProps->GetAuthToken();
            if (!strToken.IsEmpty())
                spService->Authenticate(strToken, pProps->GetAuthSecret());
            delete pProps;
        }
    }

    if (!m_strOutputPath.IsEmpty() && !PathFileExists(m_strOutputPath))
    {
        m_status = PublishJobStatusFailed;
        m_hrResult = HRESULT_FROM_WIN32(ERROR_FILE_NOT_FOUND);
        m_strResultMessage = L"Output file not found";

        if (m_pCallback)
            m_pCallback->OnCompleted(m_hrResult, m_strResultMessage);

        return m_hrResult;
    }

    if (spService && spService->IsAuthenticated())
    {
        PublishJobProgress jobProgress;
        jobProgress.SetJobId(m_dwJobId);
        jobProgress.SetCurrentStage(L"Uploading");

        ULONGLONG cbFileSize = 0;
        if (!m_strOutputPath.IsEmpty())
        {
            WIN32_FILE_ATTRIBUTE_DATA fad;
            if (GetFileAttributesExW(m_strOutputPath, GetFileExInfoStandard, &fad))
                cbFileSize = (static_cast<ULONGLONG>(fad.nFileSizeHigh) << 32) | fad.nFileSizeLow;
        }
        jobProgress.SetTotalBytesToUpload(cbFileSize);

        FILETIME ftNow;
        GetSystemTimeAsFileTime(&ftNow);
        jobProgress.SetStartTime(ftNow);

        if (m_pCallback)
            m_pCallback->OnProgressChanged(0.8f, L"Uploading to service...");

        HRESULT hr = spService->UploadFile(m_strOutputPath, &jobProgress);

        GetSystemTimeAsFileTime(&ftNow);
        jobProgress.SetEndTime(ftNow);

        if (FAILED(hr))
        {
            m_status = PublishJobStatusFailed;
            m_hrResult = hr;
            m_strResultMessage = L"Upload failed";

            if (m_pCallback)
                m_pCallback->OnCompleted(hr, L"Upload failed");

            return hr;
        }

        m_flUploadProgress = 1.0f;
        m_flOverallProgress = 1.0f;
        m_status = PublishJobStatusCompleted;
        m_strResultMessage = L"Published successfully";

        if (m_pCallback)
            m_pCallback->OnCompleted(S_OK, L"Published successfully");

        return S_OK;
    }

    DWORD dwChunkSize = 1024 * 1024;
    ULONGLONG cbTotal = 0;

    if (!m_strOutputPath.IsEmpty())
    {
        WIN32_FILE_ATTRIBUTE_DATA fad;
        if (GetFileAttributesExW(m_strOutputPath, GetFileExInfoStandard, &fad))
            cbTotal = (static_cast<ULONGLONG>(fad.nFileSizeHigh) << 32) | fad.nFileSizeLow;
    }

    HANDLE hFile = INVALID_HANDLE_VALUE;
    if (!m_strOutputPath.IsEmpty())
    {
        hFile = CreateFileW(m_strOutputPath, GENERIC_READ, FILE_SHARE_READ,
                            NULL, OPEN_EXISTING, FILE_FLAG_SEQUENTIAL_SCAN, NULL);
        if (hFile == INVALID_HANDLE_VALUE)
        {
            m_status = PublishJobStatusFailed;
            m_hrResult = HRESULT_FROM_WIN32(GetLastError());
            m_strResultMessage = L"Failed to open output file for upload";

            if (m_pCallback)
                m_pCallback->OnCompleted(m_hrResult, m_strResultMessage);

            return m_hrResult;
        }
    }

    ULONGLONG cbUploaded = 0;
    std::vector<BYTE> buffer(dwChunkSize);

    while (cbUploaded < cbTotal)
    {
        if (m_bCancelled)
        {
            if (hFile != INVALID_HANDLE_VALUE)
                CloseHandle(hFile);
            m_status = PublishJobStatusCancelled;
            m_hrResult = E_ABORT;
            if (m_pCallback)
                m_pCallback->OnCompleted(E_ABORT, L"Upload cancelled");
            return E_ABORT;
        }

        while (m_bPaused)
            ::Sleep(100);

        if (m_bCancelled)
        {
            if (hFile != INVALID_HANDLE_VALUE)
                CloseHandle(hFile);
            m_status = PublishJobStatusCancelled;
            m_hrResult = E_ABORT;
            if (m_pCallback)
                m_pCallback->OnCompleted(E_ABORT, L"Upload cancelled");
            return E_ABORT;
        }

        DWORD cbToRead = static_cast<DWORD>((std::min)(static_cast<ULONGLONG>(dwChunkSize), cbTotal - cbUploaded));
        DWORD cbRead = 0;

        if (hFile != INVALID_HANDLE_VALUE)
        {
            if (!ReadFile(hFile, buffer.data(), cbToRead, &cbRead, NULL) || cbRead == 0)
                break;
        }
        else
        {
            cbRead = cbToRead;
        }

        cbUploaded += cbRead;

        if (cbTotal > 0)
        {
            m_flUploadProgress = static_cast<float>(cbUploaded) / static_cast<float>(cbTotal);
            m_flOverallProgress = 0.8f + (m_flUploadProgress * 0.2f);

            if (m_pCallback)
            {
                WCHAR szStatus[128];
                StringCchPrintfW(szStatus, ARRAYSIZE(szStatus),
                    L"Uploading... %d%%", static_cast<int>(m_flUploadProgress * 100.0f));
                m_pCallback->OnProgressChanged(m_flOverallProgress, szStatus);
            }
        }

        ::Sleep(10);
    }

    if (hFile != INVALID_HANDLE_VALUE)
        CloseHandle(hFile);

    m_flUploadProgress = 1.0f;
    m_flOverallProgress = 1.0f;
    m_status = PublishJobStatusCompleted;
    m_strResultMessage = L"Published successfully";

    if (m_pCallback)
        m_pCallback->OnCompleted(S_OK, L"Published successfully");

    return S_OK;
}

// ============================================================================
// PublishBackgroundJob implementation
// ============================================================================
// Static instance pointer for singleton
PublishBackgroundWorker* PublishBackgroundWorker::s_pInstance = nullptr;

PublishBackgroundJob::PublishBackgroundJob(PublishJob* pJob, PublishProgressCallBack* pCallback)
    : m_pJob(pJob)
    , m_pCallback(pCallback)
    , m_pWorker(nullptr)
    , m_pThread(nullptr)
    , m_bRunning(false)
{
}

PublishBackgroundJob::~PublishBackgroundJob()
{
    Cancel();
    delete m_pThread;
    delete m_pJob;
}

HRESULT PublishBackgroundJob::Start()
{
    if (m_bRunning)
        return S_FALSE;

    m_bRunning = true;
    m_pThread = new (std::nothrow) std::thread(ThreadProc, this);
    if (!m_pThread)
    {
        m_bRunning = false;
        return E_OUTOFMEMORY;
    }
    return S_OK;
}

HRESULT PublishBackgroundJob::Cancel()
{
    if (m_pJob)
        m_pJob->Cancel();
    return S_OK;
}

bool PublishBackgroundJob::IsRunning() const throw()
{
    return m_bRunning;
}

PublishJob* PublishBackgroundJob::GetJob() const throw()
{
    return m_pJob;
}

DWORD PublishBackgroundJob::GetJobId() const throw()
{
    return m_pJob ? m_pJob->GetJobId() : 0;
}

void PublishBackgroundJob::SetWorker(PublishBackgroundWorker* pWorker)
{
    m_pWorker = pWorker;
}

unsigned int __stdcall PublishBackgroundJob::ThreadProc(void* pParam)
{
    PublishBackgroundJob* pThis = static_cast<PublishBackgroundJob*>(pParam);

    if (pThis->m_pJob)
        pThis->m_pJob->Start(pThis->m_pCallback);

    pThis->m_bRunning = false;

    if (pThis->m_pWorker)
        pThis->m_pWorker->OnJobCompleted(pThis);

    return 0;
}

// ============================================================================
// PublishBackgroundWorker implementation
// ============================================================================

PublishBackgroundWorker::PublishBackgroundWorker()
    : m_dwMaxJobs(2)
    , m_dwCompletedJobCount(0)
    , m_bInitialized(false)
{
    InitializeCriticalSection(&m_csQueue);
}

PublishBackgroundWorker::~PublishBackgroundWorker()
{
    Shutdown();
    DeleteCriticalSection(&m_csQueue);
}

HRESULT PublishBackgroundWorker::Initialize(DWORD dwMaxJobs)
{
    if (m_bInitialized)
        return S_FALSE;

    m_dwMaxJobs = (dwMaxJobs < 1) ? 1 : dwMaxJobs;
    m_bInitialized = true;
    s_pInstance = this;

    return S_OK;
}

void PublishBackgroundWorker::Shutdown()
{
    if (!m_bInitialized)
        return;

    CancelAllJobs();
    m_bInitialized = false;
    s_pInstance = nullptr;
}

HRESULT PublishBackgroundWorker::EnqueueJob(PublishJob* pJob)
{
    if (!m_bInitialized)
        return E_UNEXPECTED;

    if (!pJob)
        return E_POINTER;

    PublishBackgroundJob* pBgJob = new (std::nothrow) PublishBackgroundJob(pJob, nullptr);
    if (!pBgJob)
        return E_OUTOFMEMORY;

    pBgJob->SetWorker(this);

    EnterCriticalSection(&m_csQueue);

    DWORD dwActiveCount = static_cast<DWORD>(m_activeJobs.size());
    if (dwActiveCount < m_dwMaxJobs)
    {
        m_activeJobs.push_back(pBgJob);
        LeaveCriticalSection(&m_csQueue);
        pBgJob->Start();
        return S_OK;
    }

    m_pendingJobs.push_back(pBgJob);
    LeaveCriticalSection(&m_csQueue);

    return S_OK;
}

HRESULT PublishBackgroundWorker::CancelJob(DWORD dwJobId)
{
    EnterCriticalSection(&m_csQueue);
    for (auto it = m_pendingJobs.begin(); it != m_pendingJobs.end(); ++it)
    {
        if ((*it)->GetJobId() == dwJobId)
        {
            (*it)->Cancel();
            delete *it;
            m_pendingJobs.erase(it);
            LeaveCriticalSection(&m_csQueue);
            return S_OK;
        }
    }
    for (auto it = m_activeJobs.begin(); it != m_activeJobs.end(); ++it)
    {
        if ((*it)->GetJobId() == dwJobId)
        {
            (*it)->Cancel();
            LeaveCriticalSection(&m_csQueue);
            return S_OK;
        }
    }
    LeaveCriticalSection(&m_csQueue);
    return HRESULT_FROM_WIN32(ERROR_NOT_FOUND);
}

HRESULT PublishBackgroundWorker::CancelAllJobs()
{
    EnterCriticalSection(&m_csQueue);
    while (!m_pendingJobs.empty())
    {
        delete m_pendingJobs.front();
        m_pendingJobs.pop_front();
    }
    for (auto pJob : m_activeJobs)
        pJob->Cancel();
    m_activeJobs.clear();
    for (auto pJob : m_completedJobs)
        delete pJob;
    m_completedJobs.clear();
    LeaveCriticalSection(&m_csQueue);
    return S_OK;
}

DWORD PublishBackgroundWorker::GetPendingJobCount() const throw()
{
    EnterCriticalSection(&m_csQueue);
    DWORD count = static_cast<DWORD>(m_pendingJobs.size());
    LeaveCriticalSection(&m_csQueue);
    return count;
}

DWORD PublishBackgroundWorker::GetActiveJobCount() const throw()
{
    EnterCriticalSection(&m_csQueue);
    DWORD count = static_cast<DWORD>(m_activeJobs.size());
    LeaveCriticalSection(&m_csQueue);
    return count;
}

DWORD PublishBackgroundWorker::GetCompletedJobCount() const throw()
{
    EnterCriticalSection(&m_csQueue);
    DWORD count = m_dwCompletedJobCount;
    LeaveCriticalSection(&m_csQueue);
    return count;
}

float PublishBackgroundWorker::GetOverallProgress() const throw()
{
    EnterCriticalSection(&m_csQueue);
    DWORD dwPending = static_cast<DWORD>(m_pendingJobs.size());
    DWORD dwActive = static_cast<DWORD>(m_activeJobs.size());
    DWORD dwTotal = dwPending + dwActive + m_dwCompletedJobCount;
    float flProgress = 0.0f;
    if (dwTotal > 0)
        flProgress = static_cast<float>(m_dwCompletedJobCount) /
                     static_cast<float>(dwTotal);
    LeaveCriticalSection(&m_csQueue);
    return flProgress;
}

void PublishBackgroundWorker::OnJobCompleted(PublishBackgroundJob* pJob)
{
    EnterCriticalSection(&m_csQueue);

    for (auto it = m_activeJobs.begin(); it != m_activeJobs.end(); ++it)
    {
        if (*it == pJob)
        {
            m_activeJobs.erase(it);
            m_completedJobs.push_back(pJob);
            m_dwCompletedJobCount++;
            break;
        }
    }

    while (!m_pendingJobs.empty() && m_activeJobs.size() < m_dwMaxJobs)
    {
        PublishBackgroundJob* pNext = m_pendingJobs.front();
        m_pendingJobs.pop_front();
        m_activeJobs.push_back(pNext);
        LeaveCriticalSection(&m_csQueue);
        pNext->Start();
        EnterCriticalSection(&m_csQueue);
    }

    LeaveCriticalSection(&m_csQueue);
}

PublishBackgroundWorker* PublishBackgroundWorker::GetInstance()
{
    return s_pInstance;
}
