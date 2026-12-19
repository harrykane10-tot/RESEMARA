// 컴프야 리세 매크로 실행기: 같은 폴더의 compya_gui.py 를 파이썬으로 켜 줌 (자동 업데이트 그대로 됨)
#define UNICODE
#define _UNICODE
#include <windows.h>
#include <wchar.h>

static DWORD run(wchar_t *cmd, DWORD flags, int wait, int *ok) {
    STARTUPINFOW si = {sizeof(si)};
    PROCESS_INFORMATION pi;
    DWORD code = 1;
    *ok = CreateProcessW(NULL, cmd, NULL, NULL, FALSE, flags, NULL, NULL, &si, &pi);
    if (!*ok) return 1;
    if (wait) {
        WaitForSingleObject(pi.hProcess, INFINITE);
        GetExitCodeProcess(pi.hProcess, &code);
    } else code = 0;
    CloseHandle(pi.hProcess);
    CloseHandle(pi.hThread);
    return code;
}

int WINAPI wWinMain(HINSTANCE h, HINSTANCE p, PWSTR a, int s) {
    wchar_t dir[MAX_PATH], cmd[1024];
    int ok;
    GetModuleFileNameW(NULL, dir, MAX_PATH);
    wchar_t *slash = wcsrchr(dir, L'\\');
    if (slash) *slash = 0;
    SetCurrentDirectoryW(dir);

    if (GetFileAttributesW(L"compya_gui.py") == INVALID_FILE_ATTRIBUTES) {
        MessageBoxW(NULL, L"같은 폴더에 compya_gui.py 가 없어요.\n이 exe 는 리세 매크로 폴더 안에 두고 실행해 주세요.",
                    L"컴프야 리세 매크로", MB_ICONWARNING);
        return 1;
    }
    // 필요한 프로그램이 깔려 있는지 조용히 확인
    wcscpy(cmd, L"pythonw -c \"import cv2, numpy, easyocr\"");
    DWORD code = run(cmd, CREATE_NO_WINDOW, 1, &ok);
    if (!ok) {
        MessageBoxW(NULL, L"파이썬이 설치돼 있지 않아요.\npython.org 에서 설치할 때 \"Add python.exe to PATH\" 를 꼭 체크해 주세요.",
                    L"컴프야 리세 매크로", MB_ICONWARNING);
        return 1;
    }
    if (code != 0) {
        wcscpy(cmd, L"cmd /c \"title 컴프야 리세 매크로 - 처음 설치 && chcp 65001 >nul && "
                    L"echo 처음 실행이라 필요한 프로그램을 설치하고 있어요. 몇 분 걸릴 수 있어요... && "
                    L"python -m pip install --upgrade pip && python -m pip install opencv-python numpy easyocr "
                    L"|| (echo 설치 중 오류가 났어요. 위 메시지를 보여 주세요. && pause)\"");
        run(cmd, CREATE_NEW_CONSOLE, 1, &ok);
    }
    wcscpy(cmd, L"pythonw compya_gui.py");
    run(cmd, 0, 0, &ok);
    if (!ok) {
        MessageBoxW(NULL, L"프로그램을 켜지 못했어요.", L"컴프야 리세 매크로", MB_ICONWARNING);
        return 1;
    }
    return 0;
}
