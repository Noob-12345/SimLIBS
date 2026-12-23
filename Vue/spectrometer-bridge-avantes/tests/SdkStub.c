#include <windows.h>
#include <stdio.h>
#include <string.h>

/* Scripted AvaSpec SDK stub (x86, stdcall). Behavior driven by stub_control.txt
   next to the DLL: one line "Key=Value" per key (Init, UpdateUSBDevices, GetList,
   Activate, Deactivate, GetNumPixels, GetLambda, PrepareMeasure, Measure, PollScan,
   GetScopeData, StopMeasure, Done). PollScan supports a queue "PollScan=1,0,-3".
   Every call is appended to stub_log.txt (hex dump of the 41-byte meas config). */

static char g_logPath[MAX_PATH];
static char g_ctrlPath[MAX_PATH];

static void module_dir(char* out, size_t n)
{
    GetModuleFileNameA(NULL, out, (DWORD)n);
    char* p = strrchr(out, '\\');
    if (p) *p = 0;
}

static int ctrl_int(const char* key, int def)
{
    FILE* f = fopen(g_ctrlPath, "r");
    if (!f) return def;
    char line[256];
    int value = def;
    while (fgets(line, sizeof line, f))
    {
        char* nl = strpbrk(line, "\r\n");
        if (nl) *nl = 0;
        size_t kl = strlen(key);
        if (strncmp(line, key, kl) == 0 && line[kl] == '=')
        {
            value = atoi(line + kl + 1);
            break;
        }
    }
    fclose(f);
    return value;
}

static int poll_next(int def)
{
    FILE* f = fopen(g_ctrlPath, "r");
    if (!f) return def;
    char line[256];
    int value = def;
    while (fgets(line, sizeof line, f))
    {
        char* nl = strpbrk(line, "\r\n");
        if (nl) *nl = 0;
        if (strncmp(line, "PollScan=", 9) == 0)
        {
            char* p = line + 9;
            char* comma = strchr(p, ',');
            if (comma) *comma = 0;
            value = atoi(p);
            if (comma)
            {
                /* pop the used value: shift the queue left */
                char rest[256];
                snprintf(rest, sizeof rest, "PollScan=%s", comma + 1);
                FILE* o = fopen(g_ctrlPath, "w");
                if (o) { fputs(rest, o); fclose(o); }
            }
            break;
        }
    }
    fclose(f);
    return value;
}

static void log_line(const char* fmt, ...)
{
    FILE* f = fopen(g_logPath, "a");
    if (!f) return;
    va_list ap;
    va_start(ap, fmt);
    vfprintf(f, fmt, ap);
    va_end(ap);
    fputc('\n', f);
    fclose(f);
}

static void log_cfg_hex(const unsigned char* cfg)
{
    char hex[41 * 2 + 1];
    for (int i = 0; i < 41; i++) sprintf(hex + i * 2, "%02X", cfg[i]);
    log_line("PrepareMeasure cfg=%s", hex);
}

__declspec(dllexport) int __stdcall AVS_Init(short a_Port)
{
    (void)a_Port;
    log_line("Init port=%d", (int)a_Port);
    return ctrl_int("Init", 1);
}

__declspec(dllexport) int __stdcall AVS_UpdateUSBDevices(void)
{
    log_line("UpdateUSBDevices");
    return ctrl_int("UpdateUSBDevices", 1);
}

__declspec(dllexport) int __stdcall AVS_GetList(unsigned int a_ListSize,
                                              unsigned int* a_pRequiredSize,
                                              void* a_pList)
{
    log_line("GetList listSize=%u", a_ListSize);
    if (a_pRequiredSize) *a_pRequiredSize = 75;
    if (a_pList && a_ListSize >= 75)
    {
        unsigned char* id = (unsigned char*)a_pList;
        memset(id, 0, 75);
        memcpy(id, "SN12345678", 10);
        memcpy(id + 10, "Stub Spectrometer", 17);
        id[74] = 1; /* USB_AVAILABLE */
    }
    return 1;
}

__declspec(dllexport) int __stdcall AVS_Activate(void* pDeviceId)
{
    (void)pDeviceId;
    log_line("Activate");
    return ctrl_int("Activate", 42);
}

__declspec(dllexport) int __stdcall AVS_UseHighResAdc(int a_DeviceId, unsigned char a_Enable)
{
    log_line("UseHighResAdc handle=%d enable=%d", a_DeviceId, (int)a_Enable);
    return ctrl_int("UseHighResAdc", 0);
}

__declspec(dllexport) int __stdcall AVS_Deactivate(int a_DeviceId)
{
    log_line("Deactivate handle=%d", a_DeviceId);
    return ctrl_int("Deactivate", 1);
}

__declspec(dllexport) int __stdcall AVS_GetNumPixels(int a_DeviceId, unsigned short* a_pNumPixels)
{
    (void)a_DeviceId;
    log_line("GetNumPixels");
    if (a_pNumPixels) *a_pNumPixels = 2048;
    return ctrl_int("GetNumPixels", 0);
}

__declspec(dllexport) int __stdcall AVS_GetLambda(int a_DeviceId, double* a_pWaveLength)
{
    (void)a_DeviceId;
    log_line("GetLambda");
    if (a_pWaveLength)
        for (int i = 0; i < 2048; i++) a_pWaveLength[i] = 200.0 + i * 0.1;
    return ctrl_int("GetLambda", 0);
}

__declspec(dllexport) int __stdcall AVS_PrepareMeasure(int a_DeviceId, const void* pMeasConfig)
{
    log_line("PrepareMeasure handle=%d", a_DeviceId);
    if (pMeasConfig) log_cfg_hex((const unsigned char*)pMeasConfig);
    return ctrl_int("PrepareMeasure", 0);
}

__declspec(dllexport) int __stdcall AVS_Measure(int a_DeviceId, void* hWnd, short nMsr)
{
    log_line("Measure handle=%d hWnd=%p nMsr=%d", a_DeviceId, hWnd, (int)nMsr);
    return ctrl_int("Measure", 0);
}

__declspec(dllexport) int __stdcall AVS_PollScan(int a_DeviceId)
{
    log_line("PollScan handle=%d", a_DeviceId);
    (void)a_DeviceId;
    return poll_next(1);
}

__declspec(dllexport) int __stdcall AVS_GetScopeData(int a_DeviceId, unsigned int* timeLabel,
                                                      double* pSpectrum)
{
    log_line("GetScopeData handle=%d", a_DeviceId);
    if (timeLabel) *timeLabel = 777;
    if (pSpectrum)
        for (int i = 0; i < 2048; i++) pSpectrum[i] = 100.0 + i;
    return ctrl_int("GetScopeData", 0);
}

__declspec(dllexport) int __stdcall AVS_StopMeasure(int a_DeviceId)
{
    log_line("StopMeasure handle=%d", a_DeviceId);
    return ctrl_int("StopMeasure", 0);
}

__declspec(dllexport) int __stdcall AVS_Done(void)
{
    log_line("Done");
    return ctrl_int("Done", 0);
}

BOOL APIENTRY DllMain(HMODULE hModule, DWORD reason, LPVOID reserved)
{
    (void)reserved;
    if (reason == DLL_PROCESS_ATTACH)
    {
        module_dir(g_logPath, sizeof g_logPath);
        strcat_s(g_logPath, sizeof g_logPath, "\\stub_log.txt");
        module_dir(g_ctrlPath, sizeof g_ctrlPath);
        strcat_s(g_ctrlPath, sizeof g_ctrlPath, "\\stub_control.txt");
        DisableThreadLibraryCalls(hModule);
    }
    return TRUE;
}


