"""Compile production algorithms with inert platform shims, never copies of their logic.

Requires g++ (C++14), ASan/UBSan. These are not substitutes for Windows DLL tests.
WMMR_TEST_SOURCE_ROOT can point at an older checkout to demonstrate regressions.
"""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(os.environ.get('WMMR_TEST_SOURCE_ROOT', Path(__file__).resolve().parents[2]))


def source(path):
    return (ROOT / path).read_text(encoding='utf-8-sig')


def body(text, start, end):
    return text[text.index(start):text.index(end, text.index(start))]


def no_includes(text):
    return '\n'.join(line for line in text.splitlines() if not line.startswith(('#include', '#pragma once'))) + '\n'


COMMON = r'''
#include <cstdint>
#include <cstddef>
#include <cstring>
#include <cwchar>
#include <string>
#include <vector>
#include <functional>
#include <algorithm>
#include <atomic>
#include <mutex>
#include <thread>
#include <system_error>
#include <cassert>
#include <memory>
#include <limits>
#include <cctype>
using BYTE=unsigned char; using DWORD=uint32_t; using UINT=uint32_t;
using UINT16=uint16_t; using UINT32=uint32_t; using UINT64=uint64_t;
using HRESULT=int32_t; using BOOL=int; using WCHAR=wchar_t; using LONGLONG=int64_t;
constexpr HRESULT S_OK=0, S_FALSE=1, E_FAIL=-1, E_INVALIDARG=-2, E_POINTER=-3,
 E_ABORT=-4, E_OUTOFMEMORY=-5, E_UNEXPECTED=-6;
#define FAILED(hr) ((hr)<0)
#define SUCCEEDED(hr) ((hr)>=0)
#define TRUE 1
#define FALSE 0
#define UNREFERENCED_PARAMETER(x) (void)(x)
#define ZeroMemory(p,n) std::memset(p,0,n)
#define _TRUNCATE 0
inline void wcsncpy_s(wchar_t* p,size_t n,const wchar_t* s,int) {std::wcsncpy(p,s,n-1);p[n-1]=0;}
'''


class NativeRegressions(unittest.TestCase):
    def compile_run(self, code):
        with tempfile.TemporaryDirectory() as tmp:
            cpp = Path(tmp) / 'regression.cpp'
            exe = Path(tmp) / 'regression'
            cpp.write_text(COMMON + code)
            compile = subprocess.run(['g++', '-std=c++14', '-g', '-O1', '-pthread',
                                      '-fsanitize=address,undefined', '-fno-omit-frame-pointer',
                                      '-fno-pie', '-no-pie', '-I', str(ROOT), str(cpp), '-o', str(exe)],
                                     capture_output=True, text=True)
            self.assertEqual(compile.returncode, 0, compile.stderr)
            result = subprocess.run([str(exe)], capture_output=True, text=True, timeout=30,
                                    env={**os.environ, 'ASAN_OPTIONS': 'detect_leaks=1'})
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def mp4(self):
        header = source('src/WLXMP4Parser/WLXMP4Parser.h')
        info = body(header, '    struct MP4TrackInfo', '    struct MP4ChapterInfo')
        cpp = source('src/WLXMP4Parser/WLXMP4Parser.cpp')
        algorithms = body(cpp, '// Big-endian read helpers', '// MP4File -- main parser object')
        # Publicize private parser entry points only in the harness.
        return info + algorithms.replace('private:', 'public:')

    def test_mp4_box_overflow_and_exact_remaining_15(self):
        self.compile_run(self.mp4() + r'''
int main() {
    const BYTE* payload=nullptr; UINT64 size=0;
    std::vector<BYTE> bytes(24, 0xff);
    BYTE prefix[]={0,0,0,8,'f','r','e','e', 0,0,0,1,'m','o','o','v'};
    std::memcpy(bytes.data(),prefix,16);
    BoxReader bad(bytes.data(),bytes.size());
    assert(bad.Next(nullptr,&payload,&size) && size==0);
    assert(!bad.Next(nullptr,&payload,&size));
    for(size_t n=0;n<16;++n) {
        std::vector<BYTE> truncated(n,0);
        if(n>=8) truncated[3]=1;
        BoxReader reader(truncated.data(),n);
        assert(!reader.Next(nullptr,&payload,&size));
    }
    BYTE exact[]={0,0,0,8,'f','r','e','e',0xaa};
    BoxReader reader(exact,9);
    assert(reader.Next(nullptr,&payload,&size) && size==0);
    assert(!reader.Next(nullptr,&payload,&size));
    exact[3]=0;
    BoxReader rest(exact,9);
    assert(rest.Next(nullptr,&payload,&size) && size==1);
}
''')

    def test_mp4_file_walker_overflow_15(self):
        cpp = body(source('src/WLXMP4Parser/WLXMP4Parser.cpp'), 'class MP4File\n{', '} // namespace MP4Parser')
        shim = r'''
using LPCWSTR=const wchar_t*; using HANDLE=void*;
struct LARGE_INTEGER {LONGLONG QuadPart;};
constexpr HANDLE INVALID_HANDLE_VALUE=nullptr;
constexpr int GENERIC_READ=1,FILE_SHARE_READ=1,OPEN_EXISTING=1,FILE_ATTRIBUTE_NORMAL=1,FILE_BEGIN=0;
#define HRESULT_FROM_WIN32(x) (-HRESULT(x))
static std::vector<BYTE> fileBytes; static size_t filePos=0;
HANDLE CreateFileW(LPCWSTR,int,int,void*,int,int,void*){filePos=0;return reinterpret_cast<void*>(1);}
DWORD GetLastError(){return 1;}
BOOL GetFileSizeEx(HANDLE,LARGE_INTEGER* size){size->QuadPart=fileBytes.size();return TRUE;}
BOOL SetFilePointerEx(HANDLE,LARGE_INTEGER pos,void*,int){assert(pos.QuadPart>=0);filePos=pos.QuadPart;return TRUE;}
BOOL ReadFile(HANDLE,BYTE* out,DWORD n,DWORD* read,void*){
 assert(filePos<=fileBytes.size());*read=std::min<size_t>(n,fileBytes.size()-filePos);
 if(*read)std::memcpy(out,fileBytes.data()+filePos,*read);filePos+=*read;return TRUE;
}
void CloseHandle(HANDLE){}
'''
        self.compile_run(self.mp4() + shim + cpp + r'''
int main(){
 MP4File file;
 fileBytes={0,0,0,8,'f','r','e','e',0,0,0,1,'m','o','o','v'};
 fileBytes.resize(24,0xff);
 assert(FAILED(file.Open(L"overflow.mp4")));
 UINT32 count=999;assert(file.GetTrackCount(&count)==E_UNEXPECTED);
 fileBytes={0,0,0,16,'m','o','o','v',0,0,0,8,'f','r','e','e'};
 assert(file.Open(L"valid.mp4")==S_OK);
 assert(file.GetTrackCount(&count)==S_OK && count==0);
}
''')

    def test_mp4_field_boundaries_16(self):
        self.compile_run(self.mp4() + r'''
int main() {
    for (unsigned version=0; version<=1; ++version) {
        for(size_t n=0;n<=100;++n) {
            std::vector<BYTE> bytes(n,0);
            if(n) bytes[0]=version;
            TrakBox trak; MoovBox moov; StblBox stbl;
            trak.ParseTkhd(bytes.data(),n);
            trak.ParseMdhd(bytes.data(),n);
            trak.ParseHdlr(bytes.data(),n);
            moov.ParseMvhd(bytes.data(),n);
            if(n>=8) bytes[7]=1;
            stbl.ParseStsd(bytes.data(),n,TRUE);
            stbl.ParseStts(bytes.data(),n);
            stbl.ParseStsz(bytes.data(),n);
        }
    }
    std::vector<BYTE> tkhd(84,0);
    tkhd[15]=7; tkhd[23]=9; tkhd[77]=2; tkhd[81]=1;
    TrakBox track; track.ParseTkhd(tkhd.data(),tkhd.size());
    assert(track.GetTrackInfo().uTrackId==7);
    assert(track.GetTrackInfo().uDuration==9);
    assert(track.GetTrackInfo().uWidth==2 && track.GetTrackInfo().uHeight==1);
}
''')

    def test_undo_redo_failure_retry_and_order_20(self):
        header = no_includes(source('src/MovieMakerCore/SundanceApp/UndoManager.h'))
        cpp = no_includes(source('src/MovieMakerCore/SundanceApp/UndoManager.cpp'))
        self.compile_run(header + cpp + r'''
int main() {
    UndoManager manager; bool failUndo=true,failRedo=true; int state=1;
    manager.Push([&] {if(failRedo) return E_FAIL; ++state; return S_OK;},
                 [&] {if(failUndo) return E_FAIL; --state; return S_OK;});
    assert(manager.Undo()==E_FAIL && manager.GetUndoCount()==1 && !manager.CanRedo());
    failUndo=false;
    assert(manager.Undo()==S_OK && state==0 && manager.GetRedoCount()==1);
    assert(manager.Redo()==E_FAIL && manager.GetRedoCount()==1 && !manager.CanUndo());
    failRedo=false;
    assert(manager.Redo()==S_OK && state==1 && manager.GetUndoCount()==1);
    manager.Push([]{return S_OK;},[]{return S_OK;});
    assert(manager.Undo()==S_OK && manager.Undo()==S_OK);
    assert(manager.Undo()==S_FALSE);
    assert(manager.Redo()==S_OK && manager.Redo()==S_OK && manager.Redo()==S_FALSE);
}
''')

    def test_reload_restart_cancel_destroy_18(self):
        header = body(source('src/MovieMakerCore/HMREngine/AsyncWorker.h'), '    class ReloadImage', '    // --- EnumerateNodes')
        cpp = body(source('src/MovieMakerCore/HMREngine/AsyncWorker.cpp'), 'ReloadImage::ReloadImage()', '// EnumerateNodes')
        shim = r'''
struct ID3D11Device {};
struct ID3D11Texture2D {void AddRef(){}};
struct ID3D11ShaderResourceView {void AddRef(){}};
template<class T> struct CComPtr {T* value=nullptr; operator T*()const{return value;}};
'''
        self.compile_run(shim + header + cpp + r'''
int main() {
    ID3D11Device device;
    for(int i=0;i<100;++i) {
        std::atomic<int> calls{0};
        ReloadImage worker;
        worker.SetCompleteCallback([&](const std::wstring&,HRESULT){++calls;});
        assert(worker.StartReload(L"first",&device)==S_OK);
        assert(worker.StartReload(L"second",&device)==S_OK);
        worker.Cancel();
    }
    ReloadImage worker;
    assert(worker.StartReload(L"",&device)==E_INVALIDARG);
}
''')

    def test_audio_queue_shrink_grow_wrap_fifo_19(self):
        header = no_includes(source('src/MovieMakerCore/HMRAVSource/Audio/AudioQueue.h')).replace('AVSOURCE_API ', '')
        cpp = no_includes(source('src/MovieMakerCore/HMRAVSource/Audio/AudioQueue.cpp'))
        cpp = cpp.replace(body(cpp, 'HRESULT AudioQueue::EnqueueSample', 'HRESULT AudioQueue::Dequeue'), '')
        shim = r'''
struct IMFSample; using HANDLE=void*; using CRITICAL_SECTION=int;
constexpr DWORD INFINITE=0xffffffff,WAIT_OBJECT_0=0,ERROR_NO_DATA=1,ERROR_TIMEOUT=2;
#define HRESULT_FROM_WIN32(x) (-HRESULT(x))
inline void InitializeCriticalSection(int*){} inline void DeleteCriticalSection(int*){}
inline void EnterCriticalSection(int*){} inline void LeaveCriticalSection(int*){}
inline HANDLE CreateEvent(void*,bool,bool,void*) {return reinterpret_cast<void*>(1);}
inline void CloseHandle(HANDLE){} inline void ResetEvent(HANDLE){} inline void SetEvent(HANDLE){}
inline DWORD WaitForMultipleObjects(int,HANDLE*,bool,DWORD){return 0;}
namespace ATL {template<class T> class CAtlArray {
    std::vector<T> data;
public:
    void SetCount(size_t n){data.resize(n);} void RemoveAll(){data.clear();}
    T& GetAt(size_t n){return data.at(n);} const T& GetAt(size_t n)const{return data.at(n);}
    T* GetData(){return data.data();} const T* GetData()const{return data.data();}
};}
'''
        self.compile_run(shim + header + cpp + r'''
using namespace HMRAVSource;
int main() {
    AudioQueue queue; assert(queue.Initialize(2)==S_OK);
    BYTE value=1; queue.Enqueue(&value,1,1); ++value; queue.Enqueue(&value,1,2);
    assert(queue.SetMaxItems(1)==S_OK);
    ++value; assert(queue.Enqueue(&value,1,3)==S_OK);
    AudioQueueItem item; assert(queue.Dequeue(&item)==S_OK && item.arrData.GetAt(0)==3);
    queue.SetMaxItems(4);
    for(int i=0;i<30;++i){value=i;queue.Enqueue(&value,1,i);}
    queue.SetMaxItems(2); queue.SetMaxItems(5);
    assert(queue.Dequeue(&item)==S_OK && item.llTimestampHns==28);
    assert(queue.Dequeue(&item)==S_OK && item.llTimestampHns==29);
    assert(queue.IsEmpty()); queue.Flush();
    assert(queue.SetMaxItems(0)==E_INVALIDARG);
}
''')

    def test_frame_copy_short_padded_inverted_and_overflow_24(self):
        self.compile_run(r'''
#include "src/Playback/FrameCopy.h"
int main() {
    BYTE input[24]; for(int i=0;i<24;++i)input[i]=i+1;
    BYTE output[32]={};
    for(size_t size=0;size<20;++size)
        assert(!DirectUI::CopyRGB32Rows(output,16,input,size,2,2,12));
    assert(DirectUI::CopyRGB32Rows(output,16,input,20,2,2,12));
    assert(output[0]==1 && output[16]==13 && output[8]==0);
    assert(DirectUI::CopyRGB32Rows(output,16,input,20,2,2,-12));
    assert(output[0]==13 && output[16]==1);
    assert(!DirectUI::CopyRGB32Rows(output,16,input,24,SIZE_MAX,2,12));
    assert(!DirectUI::CopyRGB32Rows(output,16,input,24,2,SIZE_MAX,12));
    assert(!DirectUI::CopyRGB32Rows(output,16,input,24,2,2,INT32_MIN));
    assert(!DirectUI::CopyRGB32Rows(output,4,input,24,2,2,12));
}
''')

    def test_playback_null_sample_cap_and_copy_failure_24(self):
        cpp = body(source('src/Playback/PlaybackEngine.cpp'), 'HRESULT PlaybackEngine::ReadNextSample()', 'HRESULT PlaybackEngine::CopySampleToTexture')
        self.compile_run(r'''
constexpr HRESULT MF_E_NOT_INITIALIZED=-10,MF_E_INVALIDMEDIATYPE=-11;
constexpr DWORD MF_SOURCE_READER_FIRST_VIDEO_STREAM=0,MF_SOURCE_READERF_ENDOFSTREAM=1,
 MF_SOURCE_READERF_ERROR=2,MF_SOURCE_READERF_CURRENTMEDIATYPECHANGED=4;
struct IMFSample {int refs=0;void Release(){--refs;}};
template<class T>void SafeReleasePlayback(T*& p){if(p){p->Release();p=nullptr;}}
struct Reader {
 int calls=0, mode=0;IMFSample sample;
 HRESULT ReadSample(DWORD,DWORD,DWORD*,DWORD* flags,LONGLONG* time,IMFSample** out){
   ++calls;*flags=0;*time=0;*out=nullptr;
   if(mode==1)*flags=MF_SOURCE_READERF_ENDOFSTREAM;
   if(mode==2){*out=&sample;++sample.refs;}
   if(mode==3){*out=&sample;++sample.refs;return E_FAIL;}
   if(mode==4)*flags=MF_SOURCE_READERF_CURRENTMEDIATYPECHANGED;
   return S_OK;
 }
};
struct PlaybackEngine {
 Reader* m_pReader=nullptr;bool m_eof=false;double m_currentTime=0;
 HRESULT ReadNextSample();HRESULT CopySampleToTexture(IMFSample*){return E_FAIL;}
};
''' + cpp + r'''
int main(){
 Reader reader;PlaybackEngine engine;engine.m_pReader=&reader;
 assert(engine.ReadNextSample()==E_FAIL && reader.calls==64);
 reader.mode=1;assert(engine.ReadNextSample()==S_FALSE && engine.m_eof);
 reader.mode=2;assert(engine.ReadNextSample()==E_FAIL && reader.sample.refs==0);
 reader.mode=3;assert(engine.ReadNextSample()==E_FAIL && reader.sample.refs==0);
 reader.mode=4;assert(engine.ReadNextSample()==MF_E_INVALIDMEDIATYPE);
}
''')

    def test_json_truncation_arrays_quotes_and_depth_17(self):
        cpp = body(source('src/MovieMakerCore/HMREngine/X3DReader.cpp'), '    HRESULT X3DReader::ParseJSON', '    bool X3DReader::ParseNodeLine')
        shim = r'''
struct Vec3{}; struct Rotation4f{}; struct Rgb{};
enum class FieldType { SFFloat,SFDouble,SFInt32,SFBool,SFVec3f,SFRotation,SFColor,SFString };
struct X3DFieldNode {FieldType GetFieldType(){return FieldType::SFFloat;} void Release(){}};
struct SFFloat:X3DFieldNode{float m_value;}; struct SFInt32:X3DFieldNode{int m_value;};
struct SFBool:X3DFieldNode{bool m_value;}; struct SFVec3f:X3DFieldNode{Vec3 m_value;};
struct SFRotation:X3DFieldNode{Rotation4f m_value;}; struct SFColor:X3DFieldNode{Rgb m_value;};
struct SFString:X3DFieldNode{std::string m_value;};
struct X3DChildNode {void AddChild(X3DChildNode*){} void SetField(const std::string&,X3DFieldNode*){}};
struct X3DParseContext {
 static constexpr size_t kMaxNestingDepth=512;
 X3DChildNode* GetCurrentNode(){return nullptr;} void PushNode(X3DChildNode*){} void PopNode(){}
};
struct X3DReader {
 HRESULT ParseJSON(const char*,size_t,X3DParseContext&);
 X3DChildNode* CreateNode(const std::string&){return nullptr;}
 X3DFieldNode* CreateField(const std::string&){return nullptr;}
 template<class T> bool ParseFloat(const std::string&,T&){return false;}
 template<class T> bool ParseInt(const std::string&,T&){return false;}
 template<class T> bool ParseBool(const std::string&,T&){return false;}
 template<class T> bool ParseVec3f(const std::string&,T&){return false;}
 template<class T> bool ParseRotation(const std::string&,T&){return false;}
 template<class T> bool ParseColor(const std::string&,T&){return false;}
};
'''
        self.compile_run(shim + cpp + r'''
int main() {
 X3DReader reader; X3DParseContext ctx;
 std::vector<std::string> invalid={"{\"a\":", "{\"a\":1", "{\"a\":[1,", "{ ", "{\"a\":\"x", "{\"a\":{", "{\"a\":1,}", "{\"a\":[1,]}", "[1,"};
 for(const auto& s:invalid) {
   std::unique_ptr<char[]> bytes(new char[s.size()]);std::memcpy(bytes.get(),s.data(),s.size());
   assert(FAILED(reader.ParseJSON(bytes.get(),s.size(),ctx)));
 }
 std::string valid="{\"a\":[1, {\"b\":\"quoted \\\" ]\"}], \"c\":{}}";
 assert(reader.ParseJSON(valid.data(),valid.size(),ctx)==S_OK);
 for(size_t n=1;n<valid.size();++n) {
   std::unique_ptr<char[]> bytes(new char[n]);std::memcpy(bytes.get(),valid.data(),n);
   assert(FAILED(reader.ParseJSON(bytes.get(),n,ctx)));
 }
 std::string deep="{\"a\":"+std::string(600,'[')+"0"+std::string(600,']')+"}";
 assert(FAILED(reader.ParseJSON(deep.data(),deep.size(),ctx)));
}
''')

    def test_autosave_worker_join_order_and_failed_wait_23(self):
        cpp = source('src/MovieMakerCore/SundanceApp/AutoSaveManager.cpp')
        methods = (body(cpp, 'void AutoSaveManager::Shutdown()', '// OnProjectOpened') +
                   body(cpp, 'void AutoSaveManager::OnProjectClosed()', '// OnProjectSaved') +
                   cpp[cpp.index('void AutoSaveManager::AutoSaveLoop()'):])
        self.compile_run(r'''
using HANDLE=int; constexpr DWORD INFINITE=0xffffffff, WAIT_TIMEOUT=258, WAIT_OBJECT_0=0;
static bool stopped=false, joined=false; static int waits=0;
void SetEvent(HANDLE){stopped=true;}
DWORD WaitForSingleObject(HANDLE h,DWORD timeout) {
    if(h==1){assert(stopped && timeout==INFINITE);joined=true;return WAIT_OBJECT_0;}
    ++waits;return 0xffffffff; // WAIT_FAILED must stop the worker, not spin.
}
void CloseHandle(HANDLE h){assert(joined);if(h==2)assert(stopped);}
void ResetEvent(HANDLE){assert(joined);stopped=false;}
struct AutoSaveManager {
 HANDLE m_hStopEvent=2,m_hTimerThread=1; void* m_pAppMain=nullptr;
 bool m_bEnabled=true,m_bSaving=false; DWORD m_dwIntervalMs=30;
 void Shutdown();void OnProjectClosed();void AutoSaveLoop();
 void DeleteRecoveryFile(){assert(joined);} void SaveNow(){assert(false);}
};
''' + methods + r'''
int main(){
 AutoSaveManager manager;manager.OnProjectClosed();assert(manager.m_hTimerThread==0);
 manager.m_hTimerThread=1;stopped=joined=false;manager.Shutdown();
 assert(manager.m_hStopEvent==0 && manager.m_hTimerThread==0);
 manager.AutoSaveLoop();assert(waits==1);
}
''')

    def test_autosave_open_close_cycles_real_threads_23(self):
        cpp = source('src/MovieMakerCore/SundanceApp/AutoSaveManager.cpp')
        methods = (body(cpp, 'void AutoSaveManager::Shutdown()', '// OnProjectOpened') +
                   body(cpp, 'void AutoSaveManager::OnProjectOpened()', '// OnProjectClosed') +
                   body(cpp, 'void AutoSaveManager::OnProjectClosed()', '// OnProjectSaved') +
                   cpp[cpp.index('DWORD WINAPI AutoSaveManager::AutoSaveThreadProc'):])
        self.compile_run(r'''
#include <condition_variable>
#include <chrono>
#define WINAPI
using LPVOID=void*;
struct TestHandle {bool isThread=false,signaled=false;std::mutex lock;std::condition_variable cv;std::thread thread;};
using HANDLE=TestHandle*;
constexpr DWORD INFINITE=0xffffffff,WAIT_TIMEOUT=258,WAIT_OBJECT_0=0;
static std::atomic<int> handles{0},workers{0};
DWORD GetTickCount(){return 1;}
HANDLE CreateThread(void*,size_t,DWORD(*proc)(LPVOID),LPVOID self,DWORD,void*){
 auto h=new TestHandle;h->isThread=true;++handles;
 h->thread=std::thread([=]{assert(workers.fetch_add(1)==0);proc(self);--workers;});return h;
}
void SetEvent(HANDLE h){std::lock_guard<std::mutex> lock(h->lock);h->signaled=true;h->cv.notify_all();}
void ResetEvent(HANDLE h){std::lock_guard<std::mutex> lock(h->lock);h->signaled=false;}
DWORD WaitForSingleObject(HANDLE h,DWORD timeout){
 if(h->isThread){assert(timeout==INFINITE);h->thread.join();return WAIT_OBJECT_0;}
 std::unique_lock<std::mutex> lock(h->lock);
 return h->cv.wait_for(lock,std::chrono::milliseconds(timeout),[=]{return h->signaled;})?WAIT_OBJECT_0:WAIT_TIMEOUT;
}
void CloseHandle(HANDLE h){if(h->isThread)assert(!h->thread.joinable());delete h;--handles;}
struct AutoSaveManager {
 HANDLE m_hStopEvent=nullptr,m_hTimerThread=nullptr;void* m_pAppMain=nullptr;
 bool m_bEnabled=true,m_bSaving=false;DWORD m_dwIntervalMs=1,m_dwLastSaveTick=0;
 void Shutdown();void OnProjectOpened();void OnProjectClosed();void AutoSaveLoop();
 static DWORD AutoSaveThreadProc(LPVOID);
 void DeleteRecoveryFile(){assert(workers==0);}
 void SaveNow(){std::this_thread::sleep_for(std::chrono::milliseconds(2));}
};
''' + methods + r'''
int main(){
 AutoSaveManager manager;manager.m_hStopEvent=new TestHandle;++handles;
 for(int i=0;i<100;++i){
   manager.OnProjectOpened();manager.OnProjectOpened(); // never create a second worker
   if(i%10==0)std::this_thread::sleep_for(std::chrono::milliseconds(3));
   manager.OnProjectClosed();assert(workers==0 && handles==1);
 }
 manager.OnProjectOpened();manager.Shutdown();assert(workers==0 && handles==0);
}
''')

    def test_recover_edit_save_retains_original_destination_22(self):
        cpp = source('src/MovieMakerCore/StoryboardManager/MovieProject.cpp')
        recovery = body(cpp, 'HRESULT MovieProject::RecoverAutoSave()', 'void MovieProject::DeleteAutoSaveFile()')
        self.compile_run(r'''
namespace ATL {struct CString:std::wstring {
 using std::wstring::wstring; CString(const std::wstring& s):std::wstring(s){}
};}
const wchar_t* kAutoSaveExtension=L".autosave";
constexpr DWORD ProjectDirtyFlagAll=0xffffffff;
struct MovieProject {
 ATL::CString m_strProjectPath=L"movie.wlmp"; bool hasAutoSave=true,fail=false;
 struct State{bool dirty=false;void SetDirty(DWORD){dirty=true;}}m_state;
 int content=1, originalContent=1, recoveryContent=2;
 bool HasAutoSaveFile(){return hasAutoSave;}
 HRESULT Load(const ATL::CString& path){
   m_strProjectPath=path;if(fail)return E_FAIL;content=recoveryContent;return S_OK;
 }
 HRESULT RecoverAutoSave();
 HRESULT Save(){assert(m_strProjectPath==L"movie.wlmp");originalContent=content;hasAutoSave=false;return S_OK;}
};
''' + recovery + r'''
int main(){
 MovieProject project;assert(project.RecoverAutoSave()==S_OK);
 assert(project.m_strProjectPath==L"movie.wlmp" && project.content==2 && project.m_state.dirty);
 project.content=3;assert(project.Save()==S_OK && project.originalContent==3 && !project.hasAutoSave);
 assert(project.RecoverAutoSave()==S_FALSE);
 project.hasAutoSave=true;project.fail=true;assert(project.RecoverAutoSave()==E_FAIL);
 assert(project.m_strProjectPath==L"movie.wlmp");
}
''')


    def test_movie_project_read_effects_index_equivalence(self):
        cpp = body(source('src/MovieMakerCore/StoryboardManager/MovieProject.cpp'),
                   'HRESULT MovieProject::ReadEffectsElement(IXmlReader* pReader)',
                   'HRESULT MovieProject::ReadTitlesElement(IXmlReader* pReader)')
        shim = r'''
#include <unordered_map>
#include <cwchar>
using LPCWSTR=const wchar_t*;
enum XmlNodeType { XmlNodeType_Element=1, XmlNodeType_EndElement=2 };
inline long _wtol(const wchar_t* s){ return std::wcstol(s,nullptr,10); }
struct FakeNode {
    XmlNodeType type; std::wstring name; std::wstring extentId; bool hasExtentId;
};
struct IXmlReader {
    std::vector<FakeNode> nodes; size_t pos=0;
    HRESULT Read(XmlNodeType* out){
        if (pos>=nodes.size()) return S_FALSE;
        *out=nodes[pos].type; ++pos; return S_OK;
    }
    HRESULT GetLocalName(LPCWSTR* name, UINT* len){
        if (pos==0||pos>nodes.size()) return E_FAIL;
        *name=nodes[pos-1].name.c_str();
        if (len) *len=static_cast<UINT>(nodes[pos-1].name.size());
        return S_OK;
    }
    const FakeNode* current() const {
        return (pos>0&&pos<=nodes.size())?&nodes[pos-1]:nullptr;
    }
};
inline HRESULT XmlReaderGetAttribute(IXmlReader* r, LPCWSTR name, LPCWSTR* value){
    const FakeNode* n=r?r->current():nullptr;
    *value=nullptr;
    if (!n) return E_FAIL;
    if (std::wcscmp(name,L"extentId")==0 && n->hasExtentId){
        *value=n->extentId.c_str(); return S_OK;
    }
    return S_FALSE;
}
struct ProjectTimeline {
    std::vector<DWORD> ids;
    size_t GetExtentCount() const { return ids.size(); }
    DWORD GetExtentIdAt(size_t i) const { return ids[i]; }
    size_t AddExtent(DWORD id){ ids.push_back(id); return ids.size()-1; }
    int FindExtent(DWORD id) const {
        for (size_t i=0;i<ids.size();++i) if (ids[i]==id) return static_cast<int>(i);
        return -1;
    }
};
struct MovieProject {
    ProjectTimeline m_arrTimelines[6];
    HRESULT ReadEffectsElement(IXmlReader* pReader);
};
'''
        self.compile_run(shim + cpp + r'''
static IXmlReader makeReader(const std::vector<FakeNode>& nodes){
    IXmlReader r; r.nodes=nodes; return r;
}
static FakeNode elem(const wchar_t* name, const wchar_t* extentId=nullptr){
    FakeNode n; n.type=XmlNodeType_Element; n.name=name;
    n.hasExtentId=(extentId!=nullptr); if (extentId) n.extentId=extentId;
    return n;
}
static FakeNode endElem(){ FakeNode n; n.type=XmlNodeType_EndElement; n.name=L"effects"; n.hasExtentId=false; return n; }
// Original nested-scan algorithm.
static void referenceReadEffects(MovieProject& proj, IXmlReader* pReader){
    XmlNodeType nodeType;
    while (pReader->Read(&nodeType)==S_OK){
        if (nodeType==XmlNodeType_EndElement) break;
        if (nodeType==XmlNodeType_Element){
            LPCWSTR name=nullptr;
            HRESULT hr=pReader->GetLocalName(&name,nullptr);
            if (FAILED(hr)||!name) continue;
            if (std::wcscmp(name,L"effect")==0){
                LPCWSTR value=nullptr;
                hr=XmlReaderGetAttribute(pReader,L"extentId",&value);
                if (SUCCEEDED(hr)&&value){
                    DWORD id=static_cast<DWORD>(_wtol(value));
                    for (int t=0;t<6;++t){
                        if (proj.m_arrTimelines[t].FindExtent(id)>=0){
                            proj.m_arrTimelines[t].AddExtent(id);
                            break;
                        }
                    }
                }
            }
        }
    }
}
static void check(const std::vector<DWORD> initial[6], const std::vector<FakeNode>& nodes){
    MovieProject a,b;
    for (int t=0;t<6;++t){ a.m_arrTimelines[t].ids=initial[t]; b.m_arrTimelines[t].ids=initial[t]; }
    IXmlReader ra=makeReader(nodes), rb=makeReader(nodes);
    HRESULT hr=a.ReadEffectsElement(&ra);
    assert(hr==S_OK);
    referenceReadEffects(b,&rb);
    for (int t=0;t<6;++t)
        assert(a.m_arrTimelines[t].ids==b.m_arrTimelines[t].ids);
}
int main(){
    std::vector<DWORD> empty[6];
    // No timelines, no effects.
    check(empty,{});
    // No timelines, effects are skipped.
    check(empty,{elem(L"effect",L"1"),endElem()});
    // Single extent, single effect appends a duplicate.
    std::vector<DWORD> one[6]; one[0]={1};
    check(one,{elem(L"effect",L"1"),endElem()});
    // Effect id owned by a later track.
    std::vector<DWORD> later[6]; later[2]={7};
    check(later,{elem(L"effect",L"7"),endElem()});
    // Duplicate id across tracks: first track wins.
    std::vector<DWORD> cross[6]; cross[0]={5}; cross[3]={5};
    check(cross,{elem(L"effect",L"5"),elem(L"effect",L"5"),endElem()});
    // Duplicate id within a track, missing ids, non-effect elements.
    std::vector<DWORD> dup[6]; dup[1]={9,9,2};
    check(dup,{elem(L"other",L"9"),elem(L"effect",L"9"),elem(L"effect",L"99"),
               elem(L"effect"),elem(L"effect",L"2"),endElem(),elem(L"effect",L"9")});
    // Boundary ids.
    std::vector<DWORD> bound[6]; bound[0]={0}; bound[5]={0xffffffffu};
    check(bound,{elem(L"effect",L"0"),elem(L"effect",L"4294967295"),endElem()});
    // Larger deterministic case.
    std::vector<DWORD> big[6];
    for (int t=0;t<6;++t)
        for (DWORD i=0;i<40;++i)
            big[t].push_back(static_cast<DWORD>(t*100+i));
    std::vector<FakeNode> nodes;
    for (DWORD i=0;i<200;++i){
        wchar_t buf[32]; std::swprintf(buf,32,L"%u",static_cast<unsigned>((i*13)%600));
        nodes.push_back(elem(L"effect",buf));
    }
    nodes.push_back(endElem());
    check(big,nodes);
    return 0;
}
''')

    def test_filmstrip_culls_offscreen_clips_equivalently(self):
        cpp = body(source('src/MovieMakerCore/UI/SundanceMainVisual.cpp'),
                   'void DrawFilmstrip(HDC hdc, const RECT& rc, ::SundanceAppMain* pApp)',
                   'void DrawStatusBar(HDC hdc, const RECT& rc, ::SundanceAppMain* pApp)')
        shim = r'''
#include <vector>
#include <string>
using LONG=int; using HDC=int; using HFONT=int; using COLORREF=DWORD; using LPCWSTR=const wchar_t*;
struct RECT { LONG left,top,right,bottom; };
struct POINT { LONG x,y; };
constexpr int kClipH=96, kClipGap=14;
constexpr UINT DT_LEFT=0, DT_VCENTER=4;
constexpr COLORREF kWhite=0xffffff, kChipBorder=0, kTransportBlue=0, kTabText=0;
struct { int nSelectedClip=-1; } g_vis;
HFONT g_fontGroup=1, g_fontTab=2;
struct DrawnClip { RECT rc; DWORD id; bool selected; };
static std::vector<DrawnClip> g_drawn;
inline void FillCr(HDC,const RECT&,COLORREF){}
inline void FrameCr(HDC,const RECT&,COLORREF){}
inline HFONT SelFont(HDC,HFONT){return 0;}
inline void DrawText1(HDC,LPCWSTR,const RECT&,COLORREF,UINT){}
inline void DrawClip(HDC,const RECT& rc,DWORD id,bool sel){ g_drawn.push_back({rc,id,sel}); }
namespace ATL {
struct CString {
    std::wstring s;
    CString(){} CString(const wchar_t* p):s(p?p:L""){}
    int ReverseFind(wchar_t c) const { size_t p=s.rfind(c); return p==std::wstring::npos?-1:static_cast<int>(p); }
    CString Mid(int i) const { CString r; r.s=s.substr(static_cast<size_t>(i)); return r; }
    operator LPCWSTR() const { return s.c_str(); }
};
}
namespace StoryboardManager {
struct ProjectMediaItem {
    DWORD id; std::wstring path;
    DWORD GetMediaId() const { return id; }
    LPCWSTR GetSourcePath() const { return path.c_str(); }
};
struct MovieProject {
    std::vector<ProjectMediaItem> items;
    size_t GetMediaItemCount() const { return items.size(); }
    ProjectMediaItem* GetMediaItem(size_t i){ return i<items.size()?&items[i]:nullptr; }
};
}
struct SundanceAppMain {
    bool open=true; StoryboardManager::MovieProject project;
    bool IsProjectOpen() const { return open; }
    StoryboardManager::MovieProject* GetProject(){ return &project; }
};
'''
        self.compile_run(shim + cpp + r'''
static bool visible(const RECT& rc, const RECT& view){
    return rc.bottom>view.top && rc.top<view.bottom;
}
static std::vector<DrawnClip> referenceVisible(SundanceAppMain& app, const RECT& rc){
    std::vector<DrawnClip> out;
    StoryboardManager::MovieProject* p=app.GetProject();
    size_t n=p->GetMediaItemCount();
    int x=rc.left+12, w=(rc.right-rc.left)-24-12, y=rc.top+10;
    for (size_t i=0;i<n;++i){
        StoryboardManager::ProjectMediaItem* item=p->GetMediaItem(i);
        if (!item) continue;
        RECT clip={x,y,x+w,y+kClipH};
        if (visible(clip,rc))
            out.push_back({clip,item->GetMediaId(),static_cast<int>(i)==g_vis.nSelectedClip});
        if (static_cast<int>(i)==g_vis.nSelectedClip) y+=22;
        y+=kClipH+kClipGap;
    }
    return out;
}
static void check(size_t n, int sel, RECT view){
    SundanceAppMain app;
    for (size_t i=0;i<n;++i)
        app.project.items.push_back({static_cast<DWORD>(i+1),L"clip.wmv"});
    g_vis.nSelectedClip=sel;
    g_drawn.clear();
    DrawFilmstrip(0,view,&app);
    auto expected=referenceVisible(app,view);
    // Every clip the new code draws must be visible, and the visible sequence
    // must match the original full-walk output exactly.
    std::vector<DrawnClip> actualVisible;
    for (const auto& d:g_drawn){
        assert(visible(d.rc,view));
        actualVisible.push_back(d);
    }
    assert(actualVisible.size()==expected.size());
    for (size_t i=0;i<expected.size();++i){
        assert(actualVisible[i].id==expected[i].id);
        assert(actualVisible[i].selected==expected[i].selected);
        assert(actualVisible[i].rc.left==expected[i].rc.left);
        assert(actualVisible[i].rc.top==expected[i].rc.top);
        assert(actualVisible[i].rc.right==expected[i].rc.right);
        assert(actualVisible[i].rc.bottom==expected[i].rc.bottom);
    }
}
int main(){
    RECT full={0,0,300,800};
    check(0,-1,full);
    check(1,-1,full);
    check(1,0,full);
    check(5,-1,full);
    check(5,2,full);
    check(5,4,full);
    check(5,99,full);
    // Scrolled views: only a window of clips is visible.
    check(100,-1,{0,500,300,900});
    check(100,0,{0,500,300,900});
    check(100,50,{0,500,300,900});
    check(100,99,{0,500,300,900});
    check(100,50,{0,5000,300,5400});
    check(100,50,{0,100000,300,100400});
    // Degenerate viewports.
    check(10,3,{0,0,300,0});
    check(10,3,{0,100,300,50});
    check(10,3,{0,-500,300,-100});
    // Larger project, selection before/inside/after the visible window.
    check(1000,-1,{0,20000,300,20800});
    check(1000,10,{0,20000,300,20800});
    check(1000,200,{0,20000,300,20800});
    check(1000,999,{0,20000,300,20800});
    return 0;
}
''')

    def test_clipboard_serialize_selection_index_equivalence(self):
        cpp = body(source('src/MovieMakerCore/SundanceApp/ClipboardManager.cpp'),
                   'HRESULT ClipboardManager::SerializeSelection()',
                   'HRESULT ClipboardManager::DeserializeAndPaste()')
        shim = r'''
#include <unordered_map>
#include <cstdarg>
#include <cstdio>
using LPCWSTR=const wchar_t*;
struct CStringA {
    std::string s;
    void Format(const char* fmt, ...) {
        // MSVC narrow-printf %S means a wide string; map it to glibc %ls.
        std::string f(fmt);
        for (size_t p=0; (p=f.find("%S",p))!=std::string::npos; p+=3)
            f.replace(p,2,"%ls");
        va_list ap; va_start(ap,fmt);
        char buf[4096]; vsnprintf(buf,sizeof(buf),f.c_str(),ap); va_end(ap);
        s.assign(buf);
    }
    const char* GetString() const { return s.c_str(); }
    int GetLength() const { return static_cast<int>(s.size()); }
};
struct CString {
    std::wstring s;
    CString() {}
    CString(const wchar_t* p): s(p?p:L"") {}
    CString& operator=(const wchar_t* p){ s=p?p:L""; return *this; }
    operator LPCWSTR() const { return s.c_str(); }
};
namespace StoryboardManager {
enum TimelineTrackType { TimelineTrackTypeVideo=0, TimelineTrackTypeAudio=1,
                         TimelineTrackTypeTitle=2, TimelineTrackTypeTransition=3 };
struct ProjectMediaItem {
    DWORD id; std::wstring path; LONGLONG dur;
    DWORD GetMediaId() const { return id; }
    LPCWSTR GetSourcePath() const { return path.c_str(); }
    LONGLONG GetDurationHns() const { return dur; }
};
struct ProjectTimeline {
    std::vector<DWORD> ids;
    size_t GetExtentCount() const { return ids.size(); }
    DWORD GetExtentIdAt(size_t i) const { return ids[i]; }
};
struct MovieProject {
    std::vector<ProjectMediaItem> media;
    ProjectTimeline tracks[4];
    size_t GetMediaItemCount() const { return media.size(); }
    const ProjectMediaItem* GetMediaItem(size_t i) const {
        return i<media.size()?&media[i]:nullptr;
    }
    const ProjectTimeline* GetTimeline(TimelineTrackType t) const {
        int k=static_cast<int>(t); return (k>=0&&k<4)?&tracks[k]:nullptr;
    }
    int FindMediaItemById(DWORD id) const {
        for (size_t i=0;i<media.size();++i) if (media[i].id==id) return static_cast<int>(i);
        return -1;
    }
};
}
namespace StoryboardManagerNamespace = StoryboardManager;
struct TimelineController { LONGLONG GetCurrentPosition() { return 0; } };
struct SundanceAppMain {
    bool open=true;
    StoryboardManager::MovieProject project;
    TimelineController* tc=nullptr;
    bool IsProjectOpen() const { return open; }
    StoryboardManager::MovieProject* GetProject() { return &project; }
    TimelineController* GetTimelineController() { return tc; }
};
struct ClipboardManager {
    struct ClipboardEntry {
        DWORD dwItemId; StoryboardManager::TimelineTrackType track; DWORD dwPosition;
        CString strSourceFile; DWORD dwDuration; std::vector<BYTE> serializedData;
    };
    SundanceAppMain* m_pAppMain=nullptr;
    std::vector<ClipboardEntry> m_clipboardData;
    HRESULT SerializeSelection();
};
'''
        self.compile_run(shim + cpp + r'''
static bool sameEntry(const ClipboardManager::ClipboardEntry& a,
                      const ClipboardManager::ClipboardEntry& b) {
    return a.dwItemId==b.dwItemId && a.track==b.track && a.dwPosition==b.dwPosition &&
           a.dwDuration==b.dwDuration &&
           std::wstring(a.strSourceFile)==std::wstring(b.strSourceFile) &&
           a.serializedData==b.serializedData;
}
// Reference implementation of the original linear-scan algorithm.
static std::vector<ClipboardManager::ClipboardEntry> reference(SundanceAppMain& app) {
    std::vector<ClipboardManager::ClipboardEntry> out;
    StoryboardManager::MovieProject* pProject=app.GetProject();
    for (int t=0;t<=static_cast<int>(StoryboardManager::TimelineTrackTypeTransition);++t) {
        StoryboardManager::TimelineTrackType track=static_cast<StoryboardManager::TimelineTrackType>(t);
        const StoryboardManager::ProjectTimeline* tl=pProject->GetTimeline(track);
        if (!tl) continue;
        for (size_t i=0;i<tl->GetExtentCount();++i) {
            DWORD id=tl->GetExtentIdAt(i);
            int mi=pProject->FindMediaItemById(id);
            if (mi<0) continue;
            const StoryboardManager::ProjectMediaItem* item=pProject->GetMediaItem(mi);
            if (!item) continue;
            ClipboardManager::ClipboardEntry e;
            e.dwItemId=id; e.track=track; e.dwPosition=static_cast<DWORD>(i);
            e.strSourceFile=item->GetSourcePath();
            e.dwDuration=static_cast<DWORD>(item->GetDurationHns()/10000);
            CStringA s;
            s.Format("id:%lu,track:%d,pos:%lu,dur:%lu,file:%S",
                     e.dwItemId,e.track,e.dwPosition,e.dwDuration,(LPCWSTR)e.strSourceFile);
            e.serializedData.assign(reinterpret_cast<const BYTE*>(s.GetString()),
                                    reinterpret_cast<const BYTE*>(s.GetString())+s.GetLength());
            out.push_back(e);
        }
    }
    return out;
}
static void check(SundanceAppMain& app) {
    ClipboardManager cm; cm.m_pAppMain=&app;
    HRESULT hr=cm.SerializeSelection();
    auto expected=reference(app);
    assert(hr==(expected.empty()?S_FALSE:S_OK));
    assert(cm.m_clipboardData.size()==expected.size());
    for (size_t i=0;i<expected.size();++i)
        assert(sameEntry(cm.m_clipboardData[i],expected[i]));
}
int main() {
    SundanceAppMain app;
    // Empty project.
    check(app);
    // Media with no extents.
    app.project.media.push_back({1,L"a.wmv",100000});
    check(app);
    // Single extent, single media.
    app.project.tracks[0].ids={1};
    check(app);
    // Missing extent id is skipped.
    app.project.tracks[0].ids={1,99};
    check(app);
    // Duplicate media ids: first occurrence wins.
    app.project.media.push_back({1,L"b.wmv",200000});
    app.project.tracks[0].ids={1,1,99};
    check(app);
    // Multiple tracks, boundary ids, duplicate extent ids.
    app.project.media.push_back({0,L"zero.wmv",300000});
    app.project.media.push_back({0xffffffffu,L"max.wmv",400000});
    app.project.tracks[0].ids={0,1,0xffffffffu,1};
    app.project.tracks[1].ids={1,0};
    app.project.tracks[2].ids={0xffffffffu};
    app.project.tracks[3].ids={99,1};
    check(app);
    // Larger deterministic case.
    app.project.media.clear();
    for (DWORD i=0;i<64;++i)
        app.project.media.push_back({i,L"m.wmv",static_cast<LONGLONG>(i)*10000});
    for (int t=0;t<4;++t) {
        app.project.tracks[t].ids.clear();
        for (DWORD i=0;i<128;++i)
            app.project.tracks[t].ids.push_back((i*7+t)%64);
    }
    check(app);
    return 0;
}
''')


if __name__ == '__main__':
    unittest.main()
