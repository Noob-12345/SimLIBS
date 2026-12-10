# Native bridge tests (x86 stub SDK)

Reproduces the end-to-end protocol tests without real hardware:

1. Build bridge (outputs PE 0x014C x86, --ping meas_config_bytes=41):

       powershell -ExecutionPolicy Bypass -File ..\build.ps1

2. Build stub SDK + runner (x86):

       cmd /c '"C:\Program Files (x86)\Microsoft Visual Studio\2022\BuildTools\VC\Auxiliary\Build\vcvarsall.bat" x86 && cd /d <repo>\Vue\spectrometer-bridge-avantes\tests && cl /nologo /O1 /W3 /LD SdkStub.c stub.def /Fe:stub_avantes.dll && csc /nologo /target:exe /out:runner.exe Runner.cs'

3. Run (copies the freshly built bridge next to the stub):

       Copy-Item ..\..\backend\spectrometer_bridge\SimLIBS.AvantesBridge.exe . -Force; .\runner.exe .

Runner drives the real exe's --ping / --probe / --session protocol against the
scripted stub (stub_control.txt), verifies the SDK call sequence, the 41-byte
meas config byte layout (float integration time, 48MHz-tick delay, averages,
trigger mode/source/sourceType bytes), explicit rejection of trigger_edge=falling,
SDK parameter range rejection, and explicit AVS_StopMeasure cleanup. All checks
print PASS lines and end with ALL TESTS PASSED.

Generated artifacts (stub_avantes.dll, runner.exe, stub_log.txt,
stub_control.txt) are intentionally removed after a run; keep only sources.
