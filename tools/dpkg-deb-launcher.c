/* dpkg-deb.exe — 极薄启动器，把参数转交给同目录的 dpkg-deb.py。
 *
 * 为什么需要这个 exe：czdev 用 subprocess 调用 "dpkg-deb"，Windows 的
 * CreateProcess 只在 PATH 里按 .exe 查找，不会命中 .cmd / .bat，
 * 所以纯 .cmd 包装对 czdev 无效，必须有个真 exe。
 *
 * 编译（本机 mingw64）：
 *   gcc -O2 -s -o dpkg-deb.exe dpkg-deb-launcher.c
 */

#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <process.h>
#include <windows.h>

int main(int argc, char **argv)
{
    char exe[MAX_PATH];
    DWORD n = GetModuleFileNameA(NULL, exe, MAX_PATH);
    if (n == 0 || n >= MAX_PATH) {
        fprintf(stderr, "dpkg-deb: cannot resolve own path\n");
        return 2;
    }

    char *slash = strrchr(exe, '\\');
    if (slash) *slash = '\0';           /* exe -> 所在目录 */

    char script[MAX_PATH + 32];
    snprintf(script, sizeof(script), "%s\\dpkg-deb.py", exe);

    /* argv: <python> <script> <原始参数...> */
    char **nargv = (char **)calloc((size_t)argc + 2, sizeof(char *));
    if (!nargv) return 2;
    nargv[0] = "python";
    nargv[1] = script;
    for (int i = 1; i < argc; i++)
        nargv[i + 1] = argv[i];
    nargv[argc + 1] = NULL;

    intptr_t rc = _spawnvp(_P_WAIT, "python", (const char *const *)nargv);
    if (rc == -1) {                     /* 退到 py 启动器 */
        nargv[0] = "py";
        rc = _spawnvp(_P_WAIT, "py", (const char *const *)nargv);
    }
    free(nargv);

    if (rc == -1) {
        fprintf(stderr, "dpkg-deb: no python found on PATH (need Python 3)\n");
        return 2;
    }
    return (int)rc;
}
