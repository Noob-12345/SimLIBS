using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;

namespace SimLIBS.EnergyMeterBridge
{
    /// <summary>
    /// Thorlabs PM100USB + ES220C x86 bridge (pure .NET Framework 4.x, no third-party deps).
    /// --ping liveness check; --probe &lt;dll_path&gt; one-shot read-only JSON; --session &lt;dll_path&gt;
    /// persistent JSON-Lines session (open/set_params/measure/close).
    /// </summary>
    internal static class Program
    {
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        private static extern bool SetDllDirectoryW(string lpPathName);

        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        private static extern IntPtr LoadLibraryExW(string lpFileName, IntPtr hFile, uint dwFlags);

        [DllImport("kernel32.dll", CharSet = CharSet.Ansi, SetLastError = true)]
        private static extern IntPtr GetProcAddress(IntPtr hModule, string lpProcName);

        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern bool FreeLibrary(IntPtr hModule);

        [UnmanagedFunctionPointer(CallingConvention.StdCall)]
        private delegate int FindRsrcDelegate(uint session, ref uint count);

        [UnmanagedFunctionPointer(CallingConvention.StdCall)]
        private delegate int GetRsrcNameDelegate(uint session, uint index, IntPtr buffer);

        [UnmanagedFunctionPointer(CallingConvention.StdCall)]
        private delegate int GetRsrcInfoDelegate(uint session, uint index, IntPtr modelBuf, IntPtr serialBuf, IntPtr mfgBuf, ref short available);

        [UnmanagedFunctionPointer(CallingConvention.StdCall)]
        private delegate int InitDelegate(IntPtr resourceBuf, ushort idQuery, ushort resetDevice, ref uint session);

        [UnmanagedFunctionPointer(CallingConvention.StdCall)]
        private delegate int GetSensorInfoDelegate(uint session, IntPtr nameBuf, IntPtr serialBuf, IntPtr messageBuf, ref short type, ref short subtype, ref short flags);

        [UnmanagedFunctionPointer(CallingConvention.StdCall)]
        private delegate int CloseDelegate(uint session);

        [UnmanagedFunctionPointer(CallingConvention.StdCall)]
        private delegate int GetWavelengthDelegate(uint session, ushort attr, ref double value);

        [UnmanagedFunctionPointer(CallingConvention.StdCall)]
        private delegate int GetEnergyRangeDelegate(uint session, ushort attr, ref double value);

        [UnmanagedFunctionPointer(CallingConvention.StdCall)]
        private delegate int GetPowerRangeDelegate(uint session, ushort attr, ref double value);

        [UnmanagedFunctionPointer(CallingConvention.StdCall)]
        private delegate int GetPowerAutorangeDelegate(uint session, ref short autorerange);

        [UnmanagedFunctionPointer(CallingConvention.StdCall)]
        private delegate int GetPeakThresholdDelegate(uint session, ushort attr, ref double value);

        // TLPMX_ 导出带 channel 参数；TLPM_ 旧版无 channel
        // 官方顺序：get*(session, attribute, ref value, channel)——channel 在指针之后
        private delegate int GetDoubleAttrXDelegate(uint session, ushort attr, ref double value, ushort channel);
        private delegate int GetShortAttrXDelegate(uint session, ref short value, ushort channel);
        // TLPMX_ 写入带 channel（官方 TLPMX.py：setWavelength(session, double, channel)）；TLPM_ 旧版无 channel
        private delegate int SetDoubleAttrXDelegate(uint session, double value, ushort channel);
        private delegate int SetShortAttrXDelegate(uint session, short value, ushort channel);
        // TLPMX_ meas/avg 读写带 channel；TLPM_ 旧版无 channel
        private delegate int MeasEnergyXDelegate(uint session, ref double energy, ushort channel);
        private delegate int MeasPowerXDelegate(uint session, ref double power, ushort channel);
        private delegate int SetAvgTimeXDelegate(uint session, double avgTimeSec, ushort channel);
        private delegate int GetAvgTimeXDelegate(uint session, ushort attr, ref double avgTimeSec, ushort channel);
        private delegate int SetAvgCntXDelegate(uint session, short avgCount, ushort channel);
        private delegate int GetAvgCntXDelegate(uint session, ref short avgCount, ushort channel);

        [UnmanagedFunctionPointer(CallingConvention.StdCall)]
        private delegate int SetWavelengthDelegate(uint session, double wavelength);

        [UnmanagedFunctionPointer(CallingConvention.StdCall)]
        private delegate int SetEnergyRangeDelegate(uint session, double range);

        [UnmanagedFunctionPointer(CallingConvention.StdCall)]
        private delegate int SetPowerRangeDelegate(uint session, double range);

        [UnmanagedFunctionPointer(CallingConvention.StdCall)]
        private delegate int SetPowerAutoRangeDelegate(uint session, short autoRange);

        [UnmanagedFunctionPointer(CallingConvention.StdCall)]
        private delegate int SetPeakThresholdDelegate(uint session, double threshold);

        [UnmanagedFunctionPointer(CallingConvention.StdCall)]
        private delegate int MeasEnergyDelegate(uint session, ref double energy);

        [UnmanagedFunctionPointer(CallingConvention.StdCall)]
        private delegate int MeasPowerDelegate(uint session, ref double power);

        [UnmanagedFunctionPointer(CallingConvention.StdCall)]
        private delegate int SetTimeoutValueDelegate(uint session, uint timeoutMs);
        [UnmanagedFunctionPointer(CallingConvention.StdCall)]
        private delegate int SetAvgTimeDelegate(uint session, double avgTimeSec);
        [UnmanagedFunctionPointer(CallingConvention.StdCall)]
        private delegate int GetAvgTimeDelegate(uint session, ushort attr, ref double avgTimeSec);
        [UnmanagedFunctionPointer(CallingConvention.StdCall)]
        private delegate int SetAvgCntDelegate(uint session, short avgCount);
        [UnmanagedFunctionPointer(CallingConvention.StdCall)]
        private delegate int GetAvgCntDelegate(uint session, ref short avgCount);

        private const int ResourceBufSize = 512;
        private const int InfoBufSize = 256;
        private const int SessionTimeoutMs = 500;
        private const int VIsaTimeout = -1073807339; // 0xBFFF0015 VI_ERROR_TMO

        private static int Main(string[] args)
        {
            Console.OutputEncoding = new UTF8Encoding(false);
            if (args.Length == 1 && args[0] == "--ping")
            {
                Console.WriteLine("{\"pong\":true,\"arch\":\"x86\"}");
                return 0;
            }
            if (args.Length == 2 && args[0] == "--probe")
            {
                return Probe(args[1]);
            }
            if (args.Length == 2 && args[0] == "--session")
            {
                return RunSession(args[1]);
            }
            Console.Error.WriteLine("usage: SimLIBS.EnergyMeterBridge.exe --ping | --probe <dll_path> | --session <dll_path>");
            return 2;
        }

        private static string JsonEscape(string value)
        {
            if (string.IsNullOrEmpty(value)) return "";
            var sb = new StringBuilder(value.Length + 8);
            foreach (char c in value)
            {
                switch (c)
                {
                    case '"': sb.Append("\\\""); break;
                    case '\\': sb.Append("\\\\"); break;
                    case '\b': sb.Append("\\b"); break;
                    case '\f': sb.Append("\\f"); break;
                    case '\n': sb.Append("\\n"); break;
                    case '\r': sb.Append("\\r"); break;
                    case '\t': sb.Append("\\t"); break;
                    default:
                        if (c < 0x20) sb.AppendFormat("\\u{0:X4}", (int)c);
                        else sb.Append(c);
                        break;
                }
            }
            return sb.ToString();
        }

        private static string PtrToString(IntPtr ptr, int size)
        {
            if (ptr == IntPtr.Zero || size <= 0) return "";
            byte[] buf = new byte[size];
            Marshal.Copy(ptr, buf, 0, size);
            int end = 0;
            while (end < size && buf[end] != 0) end++;
            if (end == 0) return "";
            return Encoding.UTF8.GetString(buf, 0, end).Trim();
        }

        private static IntPtr AllocZeroed(int size)
        {
            IntPtr ptr = Marshal.AllocHGlobal(size);
            for (int i = 0; i < size; i++) Marshal.WriteByte(ptr, i, 0);
            return ptr;
        }

        private static string SensorTypeLabel(int typeValue, short flags, string sensorName)
        {
            string label;
            switch (typeValue)
            {
                case 0x0: label = "未接探头"; break;
                case 0x1: label = "光电二极管功率探头"; break;
                case 0x2: label = "热电堆功率探头"; break;
                case 0x3: label = "热释电脉冲能量探头"; break;
                default: label = "未知传感器类型"; break;
            }
            return label;
        }

        private static bool IsEnergySensor(int typeValue, short flags, string sensorName)
        {
            return typeValue == 0x3 || (flags & 0x02) != 0 || sensorName.ToUpper().Contains("ES");
        }

        private static bool IsVisaBusyCode(int status)
        {
            uint code = (uint)status;
            return code == 0xBFFF0072 || code == 0xBFFF000F || code == 0xBFFF0011;
        }

        private static string SerializeObject(Dictionary<string, object> values)
        {
            var sb = new StringBuilder();
            sb.Append('{');
            bool first = true;
            foreach (var kv in values)
            {
                if (!first) sb.Append(',');
                first = false;
                sb.Append('"').Append(JsonEscape(kv.Key)).Append("\":");
                object value = kv.Value;
                if (value == null) sb.Append("null");
                else if (value is bool) sb.Append((bool)value ? "true" : "false");
                else if (value is int) sb.Append(((int)value).ToString(CultureInfo.InvariantCulture));
                else if (value is long) sb.Append(((long)value).ToString(CultureInfo.InvariantCulture));
                else if (value is double || value is float)
                {
                    double d = value is double ? (double)value : (double)(float)value;
                    if (double.IsNaN(d) || double.IsInfinity(d)) sb.Append("null");
                    else sb.Append(d.ToString("R", CultureInfo.InvariantCulture));
                }
                else if (value is string) sb.Append('"').Append(JsonEscape((string)value)).Append('"');
                else sb.Append('"').Append(JsonEscape(value.ToString())).Append('"');
            }
            sb.Append('}');
            return sb.ToString();
        }

        private static IntPtr GetProc(IntPtr hModule, string plain, string decorated)
        {
            IntPtr p = GetProcAddress(hModule, plain);
            if (p != IntPtr.Zero) return p;
            return GetProcAddress(hModule, decorated);
        }

        private static Delegate ResolveOptional(IntPtr hModule, string plain, string decorated, Type delegateType)
        {
            IntPtr p = GetProcAddress(hModule, plain);
            if (p == IntPtr.Zero) p = GetProcAddress(hModule, decorated);
            if (p == IntPtr.Zero) return null;
            try { return Marshal.GetDelegateForFunctionPointer(p, delegateType); }
            catch { return null; }  // 签名不匹配（如旧 TLPM_ 无 channel）时静默降级
        }

        // ---------------- persistent session state ----------------

        private sealed class SessionState
        {
            public IntPtr hModule;
            public string prefix;
            public FindRsrcDelegate findRsrc;
            public GetRsrcNameDelegate getRsrcName;
            public GetRsrcInfoDelegate getRsrcInfo;
            public InitDelegate init;
            public GetSensorInfoDelegate getSensorInfo;
            public CloseDelegate close;
            public GetDoubleAttrXDelegate getWavelength;
            public GetDoubleAttrXDelegate getEnergyRange;
            public GetDoubleAttrXDelegate getPowerRange;
            public GetShortAttrXDelegate getPowerAutorange;
            public GetDoubleAttrXDelegate getPeakThreshold;
            // TLPM_ 旧版回退（无 channel 签名），与 X 委托并存
            public GetWavelengthDelegate getWavelengthLegacy;
            public GetEnergyRangeDelegate getEnergyRangeLegacy;
            public GetPowerRangeDelegate getPowerRangeLegacy;
            public GetPowerAutorangeDelegate getPowerAutorangeLegacy;
            public GetPeakThresholdDelegate getPeakThresholdLegacy;
            public SetDoubleAttrXDelegate setWavelength;
            public SetWavelengthDelegate setWavelengthLegacy;
            public SetDoubleAttrXDelegate setEnergyRange;
            public SetEnergyRangeDelegate setEnergyRangeLegacy;
            public SetDoubleAttrXDelegate setPowerRange;
            public SetPowerRangeDelegate setPowerRangeLegacy;
            public SetDoubleAttrXDelegate setPeakThreshold;
            public SetPeakThresholdDelegate setPeakThresholdLegacy;
            public SetShortAttrXDelegate setPowerAutoRange;
            public SetPowerAutoRangeDelegate setPowerAutoRangeLegacy;
            public MeasEnergyDelegate measEnergy;
            public MeasEnergyXDelegate measEnergyX;
            public MeasPowerDelegate measPower;
            public MeasPowerXDelegate measPowerX;
            public SetTimeoutValueDelegate setTimeoutValue;
            public SetAvgTimeDelegate setAvgTime;
            public SetAvgTimeXDelegate setAvgTimeX;
            public GetAvgTimeDelegate getAvgTime;
            public GetAvgTimeXDelegate getAvgTimeX;
            public SetAvgCntDelegate setAvgCnt;
            public SetAvgCntXDelegate setAvgCntX;
            public GetAvgCntDelegate getAvgCnt;
            public GetAvgCntXDelegate getAvgCntX;
            public uint session;
            public bool sessionOpen;
            public Dictionary<string, object> hardware = new Dictionary<string, object>();
            public string resourceName;
            public string modelName;
            public string serialNumber;
            public string sensorName;
            public int sensorType;
            public string sensorTypeLabel;
            public bool isEnergySensor;
            public bool isAvailable;

            public void Close()
            {
                if (sessionOpen)
                {
                    try { close(session); } catch { }
                    sessionOpen = false;
                }
            }
        }

        private static SessionState LoadSession(string dllPath)
        {
            string dir = Path.GetDirectoryName(dllPath);
            if (!string.IsNullOrEmpty(dir))
            {
                SetDllDirectoryW(dir);
                try { Directory.SetCurrentDirectory(dir); } catch { }
            }
            IntPtr hModule = LoadLibraryExW(dllPath, IntPtr.Zero, 0x00000008);
            if (hModule == IntPtr.Zero)
            {
                int err = Marshal.GetLastWin32Error();
                throw new InvalidOperationException("LoadLibrary 失败（Win32 " + err + "）：" + dllPath);
            }
            var s = new SessionState { hModule = hModule };
            IntPtr pFind = GetProc(hModule, "TLPMX_findRsrc", "_TLPMX_findRsrc@8");
            if (pFind == IntPtr.Zero) pFind = GetProc(hModule, "TLPM_findRsrc", "_TLPM_findRsrc@8");
            if (pFind == IntPtr.Zero) throw new InvalidOperationException("findRsrc 导出未找到");
            s.findRsrc = (FindRsrcDelegate)Marshal.GetDelegateForFunctionPointer(pFind, typeof(FindRsrcDelegate));
            s.prefix = "TLPMX_";

            IntPtr pName = GetProc(hModule, "TLPMX_getRsrcName", "_TLPMX_getRsrcName@12");
            if (pName == IntPtr.Zero) { pName = GetProc(hModule, "TLPM_getRsrcName", "_TLPM_getRsrcName@12"); s.prefix = "TLPM_"; }
            if (pName == IntPtr.Zero) throw new InvalidOperationException("getRsrcName 导出未找到");
            s.getRsrcName = (GetRsrcNameDelegate)Marshal.GetDelegateForFunctionPointer(pName, typeof(GetRsrcNameDelegate));

            IntPtr pInfo = GetProc(hModule, "TLPMX_getRsrcInfo", "_TLPMX_getRsrcInfo@24");
            if (pInfo == IntPtr.Zero) pInfo = GetProc(hModule, "TLPM_getRsrcInfo", "_TLPM_getRsrcInfo@24");
            if (pInfo == IntPtr.Zero) throw new InvalidOperationException("getRsrcInfo 导出未找到");
            s.getRsrcInfo = (GetRsrcInfoDelegate)Marshal.GetDelegateForFunctionPointer(pInfo, typeof(GetRsrcInfoDelegate));

            IntPtr pInit = GetProc(hModule, "TLPMX_init", "_TLPMX_init@16");
            if (pInit == IntPtr.Zero) pInit = GetProc(hModule, "TLPM_init", "_TLPM_init@16");
            if (pInit == IntPtr.Zero) throw new InvalidOperationException("init 导出未找到");
            s.init = (InitDelegate)Marshal.GetDelegateForFunctionPointer(pInit, typeof(InitDelegate));

            IntPtr pSensor = GetProc(hModule, "TLPMX_getSensorInfo", "_TLPMX_getSensorInfo@28");
            if (pSensor == IntPtr.Zero) pSensor = GetProc(hModule, "TLPM_getSensorInfo", "_TLPM_getSensorInfo@28");
            if (pSensor == IntPtr.Zero) throw new InvalidOperationException("getSensorInfo 导出未找到");
            s.getSensorInfo = (GetSensorInfoDelegate)Marshal.GetDelegateForFunctionPointer(pSensor, typeof(GetSensorInfoDelegate));

            IntPtr pClose = GetProc(hModule, "TLPMX_close", "_TLPMX_close@4");
            if (pClose == IntPtr.Zero) pClose = GetProc(hModule, "TLPM_close", "_TLPM_close@4");
            if (pClose == IntPtr.Zero) throw new InvalidOperationException("close 导出未找到");
            s.close = (CloseDelegate)Marshal.GetDelegateForFunctionPointer(pClose, typeof(CloseDelegate));

            // TLPMX_ 导出带 channel（@16/@12）；旧 TLPM_ 无 channel（@12/@8）——两种都尝试
            s.getWavelength = ResolveOptional(hModule, "TLPMX_getWavelength", "_TLPMX_getWavelength@16", typeof(GetDoubleAttrXDelegate)) as GetDoubleAttrXDelegate;
            if (s.getWavelength == null) s.getWavelength = ResolveOptional(hModule, "TLPM_getWavelength", "_TLPM_getWavelength@12", typeof(GetDoubleAttrXDelegate)) as GetDoubleAttrXDelegate;
            s.getEnergyRange = ResolveOptional(hModule, "TLPMX_getEnergyRange", "_TLPMX_getEnergyRange@16", typeof(GetDoubleAttrXDelegate)) as GetDoubleAttrXDelegate;
            if (s.getEnergyRange == null) s.getEnergyRange = ResolveOptional(hModule, "TLPM_getEnergyRange", "_TLPM_getEnergyRange@12", typeof(GetDoubleAttrXDelegate)) as GetDoubleAttrXDelegate;
            s.getPowerRange = ResolveOptional(hModule, "TLPMX_getPowerRange", "_TLPMX_getPowerRange@16", typeof(GetDoubleAttrXDelegate)) as GetDoubleAttrXDelegate;
            if (s.getPowerRange == null) s.getPowerRange = ResolveOptional(hModule, "TLPM_getPowerRange", "_TLPM_getPowerRange@12", typeof(GetDoubleAttrXDelegate)) as GetDoubleAttrXDelegate;
            s.getPowerAutorange = ResolveOptional(hModule, "TLPMX_getPowerAutorange", "_TLPMX_getPowerAutorange@12", typeof(GetShortAttrXDelegate)) as GetShortAttrXDelegate;
            if (s.getPowerAutorange == null) s.getPowerAutorangeLegacy = ResolveOptional(hModule, "TLPM_getPowerAutorange", "_TLPM_getPowerAutorange@8", typeof(GetPowerAutorangeDelegate)) as GetPowerAutorangeDelegate;
            s.getPeakThreshold = ResolveOptional(hModule, "TLPMX_getPeakThreshold", "_TLPMX_getPeakThreshold@16", typeof(GetDoubleAttrXDelegate)) as GetDoubleAttrXDelegate;
            if (s.getPeakThreshold == null) s.getPeakThreshold = ResolveOptional(hModule, "TLPM_getPeakThreshold", "_TLPM_getPeakThreshold@12", typeof(GetDoubleAttrXDelegate)) as GetDoubleAttrXDelegate;
            // TLPMX_ 写入带 channel（与官方 TLPMX.py 一致：setWavelength(session, double, channel)）；旧 TLPM_ 无 channel 回退
            s.setWavelength = ResolveOptional(hModule, "TLPMX_setWavelength", "_TLPMX_setWavelength@16", typeof(SetDoubleAttrXDelegate)) as SetDoubleAttrXDelegate;
            if (s.setWavelength == null) s.setWavelengthLegacy = ResolveOptional(hModule, "TLPM_setWavelength", "_TLPM_setWavelength@12", typeof(SetWavelengthDelegate)) as SetWavelengthDelegate;
            s.setEnergyRange = ResolveOptional(hModule, "TLPMX_setEnergyRange", "_TLPMX_setEnergyRange@16", typeof(SetDoubleAttrXDelegate)) as SetDoubleAttrXDelegate;
            if (s.setEnergyRange == null) s.setEnergyRangeLegacy = ResolveOptional(hModule, "TLPM_setEnergyRange", "_TLPM_setEnergyRange@12", typeof(SetEnergyRangeDelegate)) as SetEnergyRangeDelegate;
            s.setPowerRange = ResolveOptional(hModule, "TLPMX_setPowerRange", "_TLPMX_setPowerRange@16", typeof(SetDoubleAttrXDelegate)) as SetDoubleAttrXDelegate;
            if (s.setPowerRange == null) s.setPowerRangeLegacy = ResolveOptional(hModule, "TLPM_setPowerRange", "_TLPM_setPowerRange@12", typeof(SetPowerRangeDelegate)) as SetPowerRangeDelegate;
            s.setPowerAutoRange = ResolveOptional(hModule, "TLPMX_setPowerAutoRange", "_TLPMX_setPowerAutoRange@12", typeof(SetShortAttrXDelegate)) as SetShortAttrXDelegate;
            if (s.setPowerAutoRange == null) s.setPowerAutoRange = ResolveOptional(hModule, "TLPMX_setPowerAutorange", "_TLPMX_setPowerAutorange@12", typeof(SetShortAttrXDelegate)) as SetShortAttrXDelegate;
            if (s.setPowerAutoRange == null) s.setPowerAutoRangeLegacy = ResolveOptional(hModule, "TLPM_setPowerAutoRange", "_TLPM_setPowerAutoRange@8", typeof(SetPowerAutoRangeDelegate)) as SetPowerAutoRangeDelegate;
            s.setPeakThreshold = ResolveOptional(hModule, "TLPMX_setPeakThreshold", "_TLPMX_setPeakThreshold@16", typeof(SetDoubleAttrXDelegate)) as SetDoubleAttrXDelegate;
            if (s.setPeakThreshold == null) s.setPeakThresholdLegacy = ResolveOptional(hModule, "TLPM_setPeakThreshold", "_TLPM_setPeakThreshold@12", typeof(SetPeakThresholdDelegate)) as SetPeakThresholdDelegate;
            // x86 stdcall 核算：measEnergy/measPower TLPMX @12、TLPM @8
            s.measEnergyX = ResolveOptional(hModule, "TLPMX_measEnergy", "_TLPMX_measEnergy@12", typeof(MeasEnergyXDelegate)) as MeasEnergyXDelegate;
            if (s.measEnergyX == null) s.measEnergy = ResolveOptional(hModule, "TLPM_measEnergy", "_TLPM_measEnergy@8", typeof(MeasEnergyDelegate)) as MeasEnergyDelegate;
            s.measPowerX = ResolveOptional(hModule, "TLPMX_measPower", "_TLPMX_measPower@12", typeof(MeasPowerXDelegate)) as MeasPowerXDelegate;
            if (s.measPowerX == null) s.measPower = ResolveOptional(hModule, "TLPM_measPower", "_TLPM_measPower@8", typeof(MeasPowerDelegate)) as MeasPowerDelegate;
            s.setTimeoutValue = ResolveOptional(hModule, "TLPMX_setTimeoutValue", "_TLPMX_setTimeoutValue@8", typeof(SetTimeoutValueDelegate)) as SetTimeoutValueDelegate;
            s.setAvgTimeX = ResolveOptional(hModule, "TLPMX_setAvgTime", "_TLPMX_setAvgTime@16", typeof(SetAvgTimeXDelegate)) as SetAvgTimeXDelegate;
            if (s.setAvgTimeX == null) s.setAvgTime = ResolveOptional(hModule, "TLPM_setAvgTime", "_TLPM_setAvgTime@12", typeof(SetAvgTimeDelegate)) as SetAvgTimeDelegate;
            s.getAvgTimeX = ResolveOptional(hModule, "TLPMX_getAvgTime", "_TLPMX_getAvgTime@16", typeof(GetAvgTimeXDelegate)) as GetAvgTimeXDelegate;
            if (s.getAvgTimeX == null) s.getAvgTime = ResolveOptional(hModule, "TLPM_getAvgTime", "_TLPM_getAvgTime@12", typeof(GetAvgTimeDelegate)) as GetAvgTimeDelegate;
            // setAvgCnt/getAvgCnt TLPMX @12、TLPM @8
            s.setAvgCntX = ResolveOptional(hModule, "TLPMX_setAvgCnt", "_TLPMX_setAvgCnt@12", typeof(SetAvgCntXDelegate)) as SetAvgCntXDelegate;
            if (s.setAvgCntX == null) s.setAvgCnt = ResolveOptional(hModule, "TLPM_setAvgCnt", "_TLPM_setAvgCnt@8", typeof(SetAvgCntDelegate)) as SetAvgCntDelegate;
            s.getAvgCntX = ResolveOptional(hModule, "TLPMX_getAvgCnt", "_TLPMX_getAvgCnt@12", typeof(GetAvgCntXDelegate)) as GetAvgCntXDelegate;
            if (s.getAvgCntX == null) s.getAvgCnt = ResolveOptional(hModule, "TLPM_getAvgCnt", "_TLPM_getAvgCnt@8", typeof(GetAvgCntDelegate)) as GetAvgCntDelegate;
            return s;
        }

        private static int RunSession(string dllPath)
        {
            SessionState state = null;
            var stdin = new StreamReader(Console.OpenStandardInput(), Encoding.UTF8);
            var stdout = new StreamWriter(Console.OpenStandardOutput(), new UTF8Encoding(false)) { AutoFlush = true };
            try
            {
                try
                {
                    state = LoadSession(dllPath);
                }
                catch (Exception ex)
                {
                    stdout.WriteLine(SessionResp(null, false, ex.Message));
                    return 1;
                }
                string line;
                while ((line = stdin.ReadLine()) != null)
                {
                    if (line.Trim().Length == 0) continue;
                    string resp;
                    try { resp = DispatchSession(state, line); }
                    catch (Exception ex) { resp = SessionResp(null, false, ex.Message); }
                    stdout.WriteLine(resp);
                }
            }
            finally
            {
                if (state != null) state.Close();
                try { stdout.Flush(); } catch { }
            }
            return 0;
        }

        private static string SessionResp(string id, bool ok, object dataOrError)
        {
            string idPart = id == null ? "null" : "\"" + JsonEscape(id) + "\"";
            if (ok) return "{\"id\":" + idPart + ",\"ok\":true,\"data\":" + SerializeObject(dataOrError as Dictionary<string, object>) + "}";
            return "{\"id\":" + idPart + ",\"ok\":false,\"error\":\"" + JsonEscape(Convert.ToString(dataOrError, CultureInfo.InvariantCulture)) + "\"}";
        }

        private static string SessionOk(string id, Dictionary<string, object> data)
        {
            return SessionResp(id, true, data);
        }

        private static string SessionErr(string id, string error)
        {
            return SessionResp(id, false, error);
        }

        private static string DispatchSession(SessionState s, string line)
        {
            object reqObj;
            try { reqObj = MiniJsonParseEntry(line); }
            catch { return SessionResp(null, false, "非法 JSON 请求"); }
            Dictionary<string, object> req = reqObj as Dictionary<string, object>;
            if (req == null) return SessionResp(null, false, "请求必须为对象");
            string id = AsStr(req, "id");
            string cmd = AsStr(req, "cmd");
            if (cmd == null) return SessionResp(id, false, "缺少 cmd 字段");
            Dictionary<string, object> args = null;
            object argsObj;
            if (req.TryGetValue("args", out argsObj)) args = argsObj as Dictionary<string, object>;
            switch (cmd)
            {
                case "ping":
                    return SessionOk(id, new Dictionary<string, object> { { "pong", true }, { "arch", "x86" } });
                case "open":
                    return CmdOpen(s, id, args);
                case "set_params":
                    return CmdSetParams(s, id, args);
                case "measure":
                    return CmdMeasure(s, id, args);
                case "close":
                    return CmdClose(s, id, args);
                default:
                    return SessionErr(id, "未知命令：" + cmd);
            }
        }

        private static string AsStr(Dictionary<string, object> dict, string key)
        {
            if (dict == null) return null;
            object v;
            if (!dict.TryGetValue(key, out v) || v == null) return null;
            return Convert.ToString(v, CultureInfo.InvariantCulture);
        }

        private static string CmdOpen(SessionState s, string id, Dictionary<string, object> args)
        {
            if (s.sessionOpen) s.Close();
            uint count = 0;
            int status = s.findRsrc(0, ref count);
            if (status < 0) return SessionErr(id, "findRsrc 返回错误码 " + status);
            string chosenName = null;
            for (uint i = 0; i < count; i++)
            {
                IntPtr resourceBuf = AllocZeroed(ResourceBufSize);
                try
                {
                    s.getRsrcName(0, i, resourceBuf);
                    string resourceName = PtrToString(resourceBuf, ResourceBufSize);
                    IntPtr modelBuf = AllocZeroed(InfoBufSize);
                    IntPtr serialBuf = AllocZeroed(InfoBufSize);
                    IntPtr mfgBuf = AllocZeroed(InfoBufSize);
                    try
                    {
                        short avail = 0;
                        s.getRsrcInfo(0, i, modelBuf, serialBuf, mfgBuf, ref avail);
                        string modelName = PtrToString(modelBuf, InfoBufSize);
                        string serialNumber = PtrToString(serialBuf, InfoBufSize);
                        uint testSess = 0;
                        int testInit = s.init(resourceBuf, 0, 0, ref testSess);
                        if (testInit >= 0)
                        {
                            try { s.close(testSess); } catch { }
                            chosenName = resourceName;
                            s.modelName = modelName;
                            s.serialNumber = serialNumber;
                            break;
                        }
                    }
                    finally { Marshal.FreeHGlobal(modelBuf); Marshal.FreeHGlobal(serialBuf); Marshal.FreeHGlobal(mfgBuf); }
                }
                finally { Marshal.FreeHGlobal(resourceBuf); }
            }
            if (chosenName == null) return SessionErr(id, "未找到可用设备（均被占用或初始化失败）");
            IntPtr openBuf = AllocZeroed(ResourceBufSize);
            byte[] bytes = Encoding.UTF8.GetBytes(chosenName);
            for (int k = 0; k < bytes.Length && k < ResourceBufSize; k++) Marshal.WriteByte(openBuf, k, bytes[k]);
            uint sess = 0;
            int initStatus = s.init(openBuf, 0, 0, ref sess);
            Marshal.FreeHGlobal(openBuf);
            if (initStatus < 0) return SessionErr(id, "打开设备失败（0x" + ((uint)initStatus).ToString("X8") + "）");
            s.session = sess;
            s.sessionOpen = true;
            if (s.setTimeoutValue != null) { try { s.setTimeoutValue(sess, SessionTimeoutMs); } catch { } }
            s.resourceName = chosenName;
            s.isAvailable = true;
            try
            {
                IntPtr nameBuf = AllocZeroed(InfoBufSize);
                IntPtr serialSBuf = AllocZeroed(InfoBufSize);
                IntPtr msgBuf = AllocZeroed(InfoBufSize);
                try
                {
                    short type = 0, subtype = 0, flags = 0;
                    s.getSensorInfo(sess, nameBuf, serialSBuf, msgBuf, ref type, ref subtype, ref flags);
                    s.sensorName = PtrToString(nameBuf, InfoBufSize);
                    string sensorSerial = PtrToString(serialSBuf, InfoBufSize);
                    s.sensorType = type;
                    s.sensorTypeLabel = SensorTypeLabel(type, flags, s.sensorName);
                    s.isEnergySensor = IsEnergySensor(type, flags, s.sensorName);
                }
                finally { Marshal.FreeHGlobal(nameBuf); Marshal.FreeHGlobal(serialSBuf); Marshal.FreeHGlobal(msgBuf); }
            }
            catch { }
            s.hardware = ReadHardware(s);
            return SessionOk(id, new Dictionary<string, object>
            {
                { "resource_name", s.resourceName },
                { "model_name", s.modelName },
                { "serial_number", s.serialNumber },
                { "sensor_name", s.sensorName },
                { "sensor_type", s.sensorType },
                { "sensor_type_label", s.sensorTypeLabel },
                { "is_energy_sensor", s.isEnergySensor },
                { "hardware", s.hardware },
                { "available", true },
                { "in_use_by_other", false },
            });
        }

        private static Dictionary<string, object> ReadHardware(SessionState s)
        {
            var hw = new Dictionary<string, object>();
            uint sess = s.session;
            try
            {
                if (s.getWavelength != null)
                {
                    double cur = 0, mn = 0, mx = 0;
                    if (CallGetWavelength(s, sess, 0, ref cur) >= 0) hw["wavelength_nm"] = cur;
                    if (CallGetWavelength(s, sess, 1, ref mn) >= 0) hw["wavelength_min_nm"] = mn;
                    if (CallGetWavelength(s, sess, 2, ref mx) >= 0) hw["wavelength_max_nm"] = mx;
                }
                if (s.getEnergyRange != null)
                {
                    double cur = 0, mn = 0, mx = 0;
                    hw["measurement_mode"] = "energy";
                    hw["range_unit"] = "J";
                    if (CallGetEnergyRange(s, sess, 0, ref cur) >= 0) hw["range_current"] = cur;
                    if (CallGetEnergyRange(s, sess, 1, ref mn) >= 0) hw["range_min"] = mn;
                    if (CallGetEnergyRange(s, sess, 2, ref mx) >= 0) hw["range_max"] = mx;
                }
                else if (s.getPowerRange != null)
                {
                    double cur = 0, mn = 0, mx = 0;
                    hw["measurement_mode"] = "power";
                    hw["range_unit"] = "W";
                    if (CallGetPowerRange(s, sess, 0, ref cur) >= 0) hw["range_current"] = cur;
                    if (CallGetPowerRange(s, sess, 1, ref mn) >= 0) hw["range_min"] = mn;
                    if (CallGetPowerRange(s, sess, 2, ref mx) >= 0) hw["range_max"] = mx;
                }
                if (s.getPowerAutorange != null)
                {
                    short autoR = 0;
                    if (CallGetPowerAutorange(s, sess, ref autoR) >= 0) hw["autorange"] = autoR != 0;
                    else hw["autorange"] = null;
                }
                else hw["autorange"] = null;
                if (s.getPeakThreshold != null)
                {
                    double cur = 0, mn = 0, mx = 0;
                    if (CallGetPeakThreshold(s, sess, 0, ref cur) >= 0) hw["trigger_threshold"] = cur;
                    if (CallGetPeakThreshold(s, sess, 1, ref mn) >= 0) hw["trigger_threshold_min"] = mn;
                    if (CallGetPeakThreshold(s, sess, 2, ref mx) >= 0) hw["trigger_threshold_max"] = mx;
                }
            if (s.getAvgTime != null)
            {
                double tCur = 0, tMin = 0, tMax = 0;
                if (CallGetAvgTime(s, sess, 0, ref tCur) >= 0) hw["avg_time_ms"] = tCur * 1000.0;
                if (CallGetAvgTime(s, sess, 1, ref tMin) >= 0) hw["avg_time_min_ms"] = tMin * 1000.0;
                if (CallGetAvgTime(s, sess, 2, ref tMax) >= 0) hw["avg_time_max_ms"] = tMax * 1000.0;
            }
            if (s.getAvgCnt != null)
            {
                short cnt = 0;
                if (CallGetAvgCnt(s, sess, ref cnt) >= 0) hw["avg_count"] = cnt;
            }
            }
            catch { }
            hw["sensor_name"] = s.sensorName;
            hw["sensor_type"] = s.sensorType;
            hw["is_energy_sensor"] = s.isEnergySensor;
            return hw;
        }

        // TLPMX_ meas/avg 读写带 channel；TLPM_ 旧版无 channel——按解析结果分发
        private static int CallMeasEnergy(SessionState s, uint sess, ref double value)
        {
            if (s.measEnergyX != null) return s.measEnergyX(sess, ref value, 1);
            return s.measEnergy(sess, ref value);
        }

        private static int CallMeasPower(SessionState s, uint sess, ref double value)
        {
            if (s.measPowerX != null) return s.measPowerX(sess, ref value, 1);
            return s.measPower(sess, ref value);
        }

        private static int CallSetAvgTime(SessionState s, uint sess, double sec)
        {
            if (s.setAvgTimeX != null) return s.setAvgTimeX(sess, sec, 1);
            return s.setAvgTime(sess, sec);
        }

        private static int CallGetAvgTime(SessionState s, uint sess, ushort attr, ref double sec)
        {
            if (s.getAvgTimeX != null) return s.getAvgTimeX(sess, attr, ref sec, 1);
            return s.getAvgTime(sess, attr, ref sec);
        }

        private static int CallSetAvgCnt(SessionState s, uint sess, short cnt)
        {
            if (s.setAvgCntX != null) return s.setAvgCntX(sess, cnt, 1);
            return s.setAvgCnt(sess, cnt);
        }

        private static int CallGetAvgCnt(SessionState s, uint sess, ref short cnt)
        {
            if (s.getAvgCntX != null) return s.getAvgCntX(sess, ref cnt, 1);
            return s.getAvgCnt(sess, ref cnt);
        }

        // 官方顺序 get*(session, attribute, ref value, channel)：X 委托 channel 在指针之后；TLPM_ 回退无 channel
        private static int CallGetWavelength(SessionState s, uint sess, ushort attr, ref double value)
        {
            if (s.getWavelength != null) return s.getWavelength(sess, attr, ref value, 1);
            return s.getWavelengthLegacy(sess, attr, ref value);
        }

        private static int CallGetEnergyRange(SessionState s, uint sess, ushort attr, ref double value)
        {
            if (s.getEnergyRange != null) return s.getEnergyRange(sess, attr, ref value, 1);
            return s.getEnergyRangeLegacy(sess, attr, ref value);
        }

        private static int CallGetPowerRange(SessionState s, uint sess, ushort attr, ref double value)
        {
            if (s.getPowerRange != null) return s.getPowerRange(sess, attr, ref value, 1);
            return s.getPowerRangeLegacy(sess, attr, ref value);
        }

        private static int CallGetPeakThreshold(SessionState s, uint sess, ushort attr, ref double value)
        {
            if (s.getPeakThreshold != null) return s.getPeakThreshold(sess, attr, ref value, 1);
            return s.getPeakThresholdLegacy(sess, attr, ref value);
        }

        private static int CallGetPowerAutorange(SessionState s, uint sess, ref short mode)
        {
            if (s.getPowerAutorange != null) return s.getPowerAutorange(sess, ref mode, 1);
            return s.getPowerAutorangeLegacy(sess, ref mode);
        }

        private static string CmdSetParams(SessionState s, string id, Dictionary<string, object> args)
        {
            if (!s.sessionOpen) return SessionErr(id, "尚未打开设备，请先 open");
            var applied = new Dictionary<string, object>();
            object wlRaw; double wl;
            if (args != null && args.TryGetValue("wavelength_nm", out wlRaw) && wlRaw != null &&
                double.TryParse(Convert.ToString(wlRaw, CultureInfo.InvariantCulture), out wl))
            {
                if (s.setWavelength == null && s.setWavelengthLegacy == null) return SessionErr(id, "当前 DLL 未导出 setWavelength，无法设置波长");
                int st = s.setWavelength != null ? s.setWavelength(s.session, wl, 1) : s.setWavelengthLegacy(s.session, wl);
                if (st < 0) return SessionErr(id, "设置波长失败（0x" + ((uint)st).ToString("X8") + "）");
                applied["wavelength_nm"] = wl;
            }
            object rangeRaw;
            if (args != null && args.TryGetValue("range_value", out rangeRaw) && rangeRaw != null)
            {
                string rangeStr = Convert.ToString(rangeRaw, CultureInfo.InvariantCulture);
                double rangeVal;
                if (rangeStr == "auto")
                {
                    if (s.setPowerAutoRange == null && s.setPowerAutoRangeLegacy == null) return SessionErr(id, "当前 DLL 未导出 setPowerAutoRange，无法切换自动量程");
                    int st = s.setPowerAutoRange != null ? s.setPowerAutoRange(s.session, 1, 1) : s.setPowerAutoRangeLegacy(s.session, 1);
                    if (st < 0) return SessionErr(id, "切换自动量程失败（0x" + ((uint)st).ToString("X8") + "）");
                    applied["range_value"] = "auto";
                }
                else if (double.TryParse(rangeStr, NumberStyles.Any, CultureInfo.InvariantCulture, out rangeVal))
                {
                    bool energy = s.isEnergySensor;
                    object modeRaw;
                    if (args.TryGetValue("mode", out modeRaw) && Convert.ToString(modeRaw, CultureInfo.InvariantCulture) == "power") energy = false;
                    if (energy)
                    {
                        if (s.setEnergyRange == null && s.setEnergyRangeLegacy == null) return SessionErr(id, "当前 DLL 未导出 setEnergyRange，无法设置能量量程");
                        int st = s.setEnergyRange != null ? s.setEnergyRange(s.session, rangeVal, 1) : s.setEnergyRangeLegacy(s.session, rangeVal);
                        if (st < 0) return SessionErr(id, "设置能量量程失败（0x" + ((uint)st).ToString("X8") + "）");
                    }
                    else
                    {
                        if (s.setPowerRange == null && s.setPowerRangeLegacy == null) return SessionErr(id, "当前 DLL 未导出 setPowerRange，无法设置功率量程");
                        int st = s.setPowerRange != null ? s.setPowerRange(s.session, rangeVal, 1) : s.setPowerRangeLegacy(s.session, rangeVal);
                        if (st < 0) return SessionErr(id, "设置功率量程失败（0x" + ((uint)st).ToString("X8") + "）");
                    }
                    applied["range_value"] = rangeVal;
                }
                else return SessionErr(id, "range_value 必须为 \"auto\" 或正数");
            }
            object thrRaw; double thr;
            if (args != null && args.TryGetValue("trigger_threshold", out thrRaw) && thrRaw != null &&
                double.TryParse(Convert.ToString(thrRaw, CultureInfo.InvariantCulture), out thr))
            {
                if (s.setPeakThreshold == null && s.setPeakThresholdLegacy == null) return SessionErr(id, "当前 DLL 未导出 setPeakThreshold，无法设置触发阈值");
                int st = s.setPeakThreshold != null ? s.setPeakThreshold(s.session, thr, 1) : s.setPeakThresholdLegacy(s.session, thr);
                if (st < 0) return SessionErr(id, "设置触发阈值失败（0x" + ((uint)st).ToString("X8") + "）");
                applied["trigger_threshold"] = thr;
            }
            object avgMsRaw;
            double avgMsVal;
            if (args != null && args.TryGetValue("avg_time_ms", out avgMsRaw) && avgMsRaw != null &&
                double.TryParse(Convert.ToString(avgMsRaw, CultureInfo.InvariantCulture), out avgMsVal))
            {
                if (avgMsVal <= 0) return SessionErr(id, "avg_time_ms 必须为正数");
                if (s.setAvgTime == null && s.setAvgTimeX == null) return SessionErr(id, "当前 DLL 未导出 setAvgTime，无法设置平均时间");
                double sec = avgMsVal / 1000.0;
                int st = CallSetAvgTime(s, s.session, sec);
                if (st < 0) return SessionErr(id, "设置平均时间失败（0x" + ((uint)st).ToString("X8") + "）");
                applied["avg_time_ms"] = avgMsVal;
            }
            object avgCntRaw;
            if (args != null && args.TryGetValue("avg_count", out avgCntRaw) && avgCntRaw != null)
            {
                int cntVal;
                if (int.TryParse(Convert.ToString(avgCntRaw, CultureInfo.InvariantCulture), out cntVal))
                {
                    if (cntVal < 1) return SessionErr(id, "avg_count 必须为正整数");
                    if (s.setAvgCnt == null && s.setAvgCntX == null) return SessionErr(id, "当前 DLL 未导出 setAvgCnt，无法设置平均次数");
                    short cnt = (short)cntVal;
                    int st = CallSetAvgCnt(s, s.session, cnt);
                    if (st < 0) return SessionErr(id, "设置平均次数失败（0x" + ((uint)st).ToString("X8") + "）");
                    applied["avg_count"] = cntVal;
                }
            }
            return SessionOk(id, applied);
        }

        private static string CmdMeasure(SessionState s, string id, Dictionary<string, object> args)
        {
            if (!s.sessionOpen) return SessionErr(id, "尚未打开设备，请先 open");
            bool energy = true;
            object modeRaw;
            if (args != null && args.TryGetValue("mode", out modeRaw) && Convert.ToString(modeRaw, CultureInfo.InvariantCulture) == "power") energy = false;
            string unit = energy ? "J" : "W";
            double value = 0;
            int status;
            if (energy)
            {
                if (s.measEnergy == null && s.measEnergyX == null) return SessionErr(id, "当前 DLL 未导出 measEnergy，无法测量能量");
                status = CallMeasEnergy(s, s.session, ref value);
            }
            else
            {
                if (s.measPower == null && s.measPowerX == null) return SessionErr(id, "当前 DLL 未导出 measPower，无法测量功率");
                status = CallMeasPower(s, s.session, ref value);
            }
            if (status == VIsaTimeout)
            {
                return SessionOk(id, new Dictionary<string, object> { { "value", null }, { "unit", unit }, { "timeout", true } });
            }
            if (status < 0 || double.IsNaN(value) || double.IsInfinity(value))
            {
                return SessionErr(id, "测量失败（0x" + ((uint)status).ToString("X8") + "）");
            }
            return SessionOk(id, new Dictionary<string, object> { { "value", value }, { "unit", unit }, { "timeout", false } });
        }

        private static string CmdClose(SessionState s, string id, Dictionary<string, object> args)
        {
            s.Close();
            return SessionOk(id, new Dictionary<string, object> { { "closed", true } });
        }

        // ---------------- one-shot probe (unchanged) ----------------

        private static int Probe(string dllPath)
        {
            IntPtr hModule = IntPtr.Zero;
            FindRsrcDelegate findRsrc = null;
            GetRsrcNameDelegate getRsrcName = null;
            GetRsrcInfoDelegate getRsrcInfo = null;
            InitDelegate init = null;
            GetSensorInfoDelegate getSensorInfo = null;
            CloseDelegate close = null;
            var openSessions = new List<uint>();
            var watchdog = new Timer(_ =>
            {
                Console.WriteLine("{\"devices\":[],\"error\":\"probe watchdog timeout (6s) - forcing exit\"}");
                Console.Out.Flush();
                Environment.Exit(3);
            }, null, 6000, Timeout.Infinite);
            try
            {
                string dir = Path.GetDirectoryName(dllPath);
                if (!string.IsNullOrEmpty(dir))
                {
                    SetDllDirectoryW(dir);
                    try { Directory.SetCurrentDirectory(dir); } catch { }
                }
                hModule = LoadLibraryExW(dllPath, IntPtr.Zero, 0x00000008);
                if (hModule == IntPtr.Zero)
                {
                    int err = Marshal.GetLastWin32Error();
                    Console.WriteLine("{\"devices\":[],\"error\":\"LoadLibrary failed (Win32 " + err + "): " + JsonEscape(dllPath) + "\"}");
                    return 1;
                }
                IntPtr pFind = GetProc(hModule, "TLPMX_findRsrc", "_TLPMX_findRsrc@8");
                if (pFind == IntPtr.Zero) pFind = GetProc(hModule, "TLPM_findRsrc", "_TLPM_findRsrc@8");
                if (pFind == IntPtr.Zero) throw new InvalidOperationException("findRsrc export not found");
                findRsrc = (FindRsrcDelegate)Marshal.GetDelegateForFunctionPointer(pFind, typeof(FindRsrcDelegate));
                IntPtr pName = GetProc(hModule, "TLPMX_getRsrcName", "_TLPMX_getRsrcName@12");
                if (pName == IntPtr.Zero) pName = GetProc(hModule, "TLPM_getRsrcName", "_TLPM_getRsrcName@12");
                if (pName == IntPtr.Zero) throw new InvalidOperationException("getRsrcName export not found");
                getRsrcName = (GetRsrcNameDelegate)Marshal.GetDelegateForFunctionPointer(pName, typeof(GetRsrcNameDelegate));
                IntPtr pInfo = GetProc(hModule, "TLPMX_getRsrcInfo", "_TLPMX_getRsrcInfo@24");
                if (pInfo == IntPtr.Zero) pInfo = GetProc(hModule, "TLPM_getRsrcInfo", "_TLPM_getRsrcInfo@24");
                if (pInfo == IntPtr.Zero) throw new InvalidOperationException("getRsrcInfo export not found");
                getRsrcInfo = (GetRsrcInfoDelegate)Marshal.GetDelegateForFunctionPointer(pInfo, typeof(GetRsrcInfoDelegate));
                IntPtr pInit = GetProc(hModule, "TLPMX_init", "_TLPMX_init@16");
                if (pInit == IntPtr.Zero) pInit = GetProc(hModule, "TLPM_init", "_TLPM_init@16");
                if (pInit == IntPtr.Zero) throw new InvalidOperationException("init export not found");
                init = (InitDelegate)Marshal.GetDelegateForFunctionPointer(pInit, typeof(InitDelegate));
                IntPtr pSensor = GetProc(hModule, "TLPMX_getSensorInfo", "_TLPMX_getSensorInfo@28");
                if (pSensor == IntPtr.Zero) pSensor = GetProc(hModule, "TLPM_getSensorInfo", "_TLPM_getSensorInfo@28");
                if (pSensor == IntPtr.Zero) throw new InvalidOperationException("getSensorInfo export not found");
                getSensorInfo = (GetSensorInfoDelegate)Marshal.GetDelegateForFunctionPointer(pSensor, typeof(GetSensorInfoDelegate));
                IntPtr pClose = GetProc(hModule, "TLPMX_close", "_TLPMX_close@4");
                if (pClose == IntPtr.Zero) pClose = GetProc(hModule, "TLPM_close", "_TLPM_close@4");
                if (pClose == IntPtr.Zero) throw new InvalidOperationException("close export not found");
                close = (CloseDelegate)Marshal.GetDelegateForFunctionPointer(pClose, typeof(CloseDelegate));

                uint count = 0;
                int status = findRsrc(0, ref count);
                if (status < 0)
                {
                    Console.WriteLine("{\"devices\":[],\"error\":\"findRsrc returned error code " + status + "\"}");
                    return 1;
                }
                var devices = new StringBuilder();
                for (uint i = 0; i < count; i++)
                {
                    IntPtr resourceBuf = AllocZeroed(ResourceBufSize);
                    try
                    {
                        getRsrcName(0, i, resourceBuf);
                        string resourceName = PtrToString(resourceBuf, ResourceBufSize);
                        IntPtr modelBuf = AllocZeroed(InfoBufSize);
                        IntPtr serialBuf = AllocZeroed(InfoBufSize);
                        IntPtr mfgBuf = AllocZeroed(InfoBufSize);
                        try
                        {
                            short available = 0;
                            int infoStatus = getRsrcInfo(0, i, modelBuf, serialBuf, mfgBuf, ref available);
                            string modelName = PtrToString(modelBuf, InfoBufSize);
                            string serialNumber = PtrToString(serialBuf, InfoBufSize);
                            string manufacturer = PtrToString(mfgBuf, InfoBufSize);
                            bool rsrcInfoAvailable = infoStatus >= 0 && available != 0;
                            string sensorName = null, sensorSerial = null;
                            int sensorType = 0;
                            string sensorTypeLabel = null;
                            bool isEnergySensor = false;
                            Dictionary<string, object> sensorHw = null;
                            bool isAvailable = false;
                            bool inUseByOther = true;
                            string statusLabel;
                            int initStatus = -1;
                            string initStatusHex = null;
                            uint session = 0;
                            bool sessionOpen = false;
                            initStatus = init(resourceBuf, 0, 0, ref session);
                            if (initStatus >= 0)
                            {
                                sessionOpen = true;
                                openSessions.Add(session);
                                isAvailable = true;
                                inUseByOther = false;
                                statusLabel = "空闲可用";
                                try
                                {
                                    IntPtr nameBuf = AllocZeroed(InfoBufSize);
                                    IntPtr serialSBuf = AllocZeroed(InfoBufSize);
                                    IntPtr msgBuf = AllocZeroed(InfoBufSize);
                                    try
                                    {
                                        short type = 0, subtype = 0, flags = 0;
                                        getSensorInfo(session, nameBuf, serialSBuf, msgBuf, ref type, ref subtype, ref flags);
                                        sensorName = PtrToString(nameBuf, InfoBufSize);
                                        sensorSerial = PtrToString(serialSBuf, InfoBufSize);
                                        sensorType = type;
                                        sensorTypeLabel = SensorTypeLabel(type, flags, sensorName);
                                        isEnergySensor = IsEnergySensor(type, flags, sensorName);
                                    }
                                    finally { Marshal.FreeHGlobal(nameBuf); Marshal.FreeHGlobal(serialSBuf); Marshal.FreeHGlobal(msgBuf); }
                                }
                                finally
                                {
                                    var hw = new Dictionary<string, object>();
                                    try
                                    {
                                        IntPtr pWl = GetProc(hModule, "TLPMX_getWavelength", "_TLPMX_getWavelength@16");
                                        if (pWl == IntPtr.Zero) pWl = GetProc(hModule, "TLPM_getWavelength", "_TLPM_getWavelength@12");
                                        if (pWl != IntPtr.Zero)
                                        {
                                            var wl = (GetDoubleAttrXDelegate)Marshal.GetDelegateForFunctionPointer(pWl, typeof(GetDoubleAttrXDelegate));
                                            double cur = 0, mn = 0, mx = 0;
                                            if (wl(session, 0, ref cur, 1) >= 0) hw["wavelength_nm"] = cur;
                                            if (wl(session, 1, ref mn, 1) >= 0) hw["wavelength_min_nm"] = mn;
                                            if (wl(session, 2, ref mx, 1) >= 0) hw["wavelength_max_nm"] = mx;
                                        }
                                        IntPtr pEr = GetProc(hModule, "TLPMX_getEnergyRange", "_TLPMX_getEnergyRange@16");
                                        if (pEr == IntPtr.Zero) pEr = GetProc(hModule, "TLPM_getEnergyRange", "_TLPM_getEnergyRange@12");
                                        IntPtr pPr = GetProc(hModule, "TLPMX_getPowerRange", "_TLPMX_getPowerRange@16");
                                        if (pPr == IntPtr.Zero) pPr = GetProc(hModule, "TLPM_getPowerRange", "_TLPM_getPowerRange@12");
                                        if (pEr != IntPtr.Zero)
                                        {
                                            var er = (GetDoubleAttrXDelegate)Marshal.GetDelegateForFunctionPointer(pEr, typeof(GetDoubleAttrXDelegate));
                                            double cur = 0, mn = 0, mx = 0;
                                            hw["measurement_mode"] = "energy";
                                            hw["range_unit"] = "J";
                                            if (er(session, 0, ref cur, 1) >= 0) hw["range_current"] = cur;
                                            if (er(session, 1, ref mn, 1) >= 0) hw["range_min"] = mn;
                                            if (er(session, 2, ref mx, 1) >= 0) hw["range_max"] = mx;
                                        }
                                        else if (pPr != IntPtr.Zero)
                                        {
                                            var pr = (GetDoubleAttrXDelegate)Marshal.GetDelegateForFunctionPointer(pPr, typeof(GetDoubleAttrXDelegate));
                                            double cur = 0, mn = 0, mx = 0;
                                            hw["measurement_mode"] = "power";
                                            hw["range_unit"] = "W";
                                            if (pr(session, 0, ref cur, 1) >= 0) hw["range_current"] = cur;
                                            if (pr(session, 1, ref mn, 1) >= 0) hw["range_min"] = mn;
                                            if (pr(session, 2, ref mx, 1) >= 0) hw["range_max"] = mx;
                                        }
                                        IntPtr pAr = GetProc(hModule, "TLPMX_getPowerAutorange", "_TLPMX_getPowerAutorange@12");
                                        if (pAr == IntPtr.Zero) pAr = GetProc(hModule, "TLPM_getPowerAutorange", "_TLPM_getPowerAutorange@8");
                                        if (pAr != IntPtr.Zero)
                                        {
                                            var ar = (GetShortAttrXDelegate)Marshal.GetDelegateForFunctionPointer(pAr, typeof(GetShortAttrXDelegate));
                                            short autoR = 0;
                                            if (ar(session, ref autoR, 1) >= 0) hw["autorange"] = autoR != 0;
                                            else hw["autorange"] = null;
                                        }
                                        else hw["autorange"] = null;
                                        IntPtr pPt = GetProc(hModule, "TLPMX_getPeakThreshold", "_TLPMX_getPeakThreshold@16");
                                        if (pPt == IntPtr.Zero) pPt = GetProc(hModule, "TLPM_getPeakThreshold", "_TLPM_getPeakThreshold@12");
                                        if (pPt != IntPtr.Zero)
                                        {
                                            var pt = (GetDoubleAttrXDelegate)Marshal.GetDelegateForFunctionPointer(pPt, typeof(GetDoubleAttrXDelegate));
                                            double cur = 0, mn = 0, mx = 0;
                                            if (pt(session, 0, ref cur, 1) >= 0) hw["trigger_threshold"] = cur;
                                            if (pt(session, 1, ref mn, 1) >= 0) hw["trigger_threshold_min"] = mn;
                                            if (pt(session, 2, ref mx, 1) >= 0) hw["trigger_threshold_max"] = mx;
                                        }
                                    }
                                    catch { }
                                    hw["sensor_name"] = sensorName;
                                    hw["sensor_type"] = sensorType;
                                    hw["is_energy_sensor"] = isEnergySensor;
                                    sensorHw = hw;
                                }
                            }
                            else
                            {
                                isAvailable = false;
                                inUseByOther = !rsrcInfoAvailable || IsVisaBusyCode(initStatus);
                                initStatusHex = "0x" + ((uint)initStatus).ToString("X8");
                                statusLabel = inUseByOther
                                    ? "被其他程序占用（如 Thorlabs OPM，" + initStatusHex + "）"
                                    : "初始化失败（" + initStatusHex + "）";
                            }
                            if (sessionOpen) { try { close(session); } catch { } sessionOpen = false; openSessions.Remove(session); }
                            if (devices.Length > 0) devices.Append(',');
                            devices.Append("{\"resource_name\":\"" + JsonEscape(resourceName) + "\",");
                            devices.Append("\"model_name\":\"" + JsonEscape(modelName) + "\",");
                            devices.Append("\"serial_number\":\"" + JsonEscape(serialNumber) + "\",");
                            devices.Append("\"manufacturer\":\"" + JsonEscape(manufacturer) + "\",");
                            devices.Append("\"available\":" + (isAvailable ? "true" : "false") + ",");
                            devices.Append("\"in_use_by_other\":" + (inUseByOther ? "true" : "false") + ",");
                            devices.Append("\"sensor_name\":" + (sensorName == null ? "null" : "\"" + JsonEscape(sensorName) + "\"") + ",");
                            devices.Append("\"sensor_serial\":" + (sensorSerial == null ? "null" : "\"" + JsonEscape(sensorSerial) + "\"") + ",");
                            devices.Append("\"sensor_type\":" + sensorType + ",");
                            devices.Append("\"sensor_type_label\":" + (sensorTypeLabel == null ? "null" : "\"" + JsonEscape(sensorTypeLabel) + "\"") + ",");
                            devices.Append("\"is_energy_sensor\":" + (isEnergySensor ? "true" : "false") + ",");
                            devices.Append("\"hardware\":" + SerializeObject(sensorHw) + ",");
                            devices.Append("\"rsrc_info_status\":" + infoStatus + ",");
                            devices.Append("\"rsrc_info_available\":" + (rsrcInfoAvailable ? "true" : "false") + ",");
                            devices.Append("\"init_status\":" + initStatus + ",");
                            devices.Append("\"init_status_hex\":" + (initStatusHex == null ? "null" : "\"" + JsonEscape(initStatusHex) + "\"") + ",");
                            devices.Append("\"status_label\":\"" + JsonEscape(statusLabel) + "\"}");
                        }
                        finally { Marshal.FreeHGlobal(modelBuf); Marshal.FreeHGlobal(serialBuf); Marshal.FreeHGlobal(mfgBuf); }
                    }
                    finally { Marshal.FreeHGlobal(resourceBuf); }
                }
                Console.WriteLine("{\"devices\":[" + devices.ToString() + "],\"error\":null}");
                return 0;
            }
            catch (Exception ex)
            {
                Console.WriteLine("{\"devices\":[],\"error\":\"" + JsonEscape(ex.Message) + "\"}");
                return 1;
            }
            finally
            {
                watchdog.Dispose();
                foreach (uint sess in openSessions) { try { close(sess); } catch { } }
                Console.Out.Flush();
            }
        }

        // ---------------- minimal JSON parser for session requests ----------------

        private static string _src;
        private static int _pos;

        private static object MiniJsonParse(string text)
        {
            _src = text; _pos = 0;
            SkipWs();
            object value = ParseValue();
            SkipWs();
            if (_pos < _src.Length) throw new FormatException("JSON 尾部有多余字符");
            return value;
        }

        private static void SkipWs()
        {
            while (_pos < _src.Length)
            {
                char c = _src[_pos];
                if (c == 32 || c == 9 || c == 13 || c == 10) _pos++; else break;
            }
        }

        private static object ParseValue()
        {
            SkipWs();
            if (_pos >= _src.Length) throw new FormatException("JSON 不完整");
            char c = _src[_pos];
            if (c == 123) { _pos++; return ParseObject(); }
            if (c == 91) { _pos++; return ParseArray(); }
            if (c == 34) return ParseString();
            if (_src.Length - _pos >= 4 && _src.Substring(_pos, 4) == "true") { _pos += 4; return true; }
            if (_src.Length - _pos >= 5 && _src.Substring(_pos, 5) == "false") { _pos += 5; return false; }
            if (_src.Length - _pos >= 4 && _src.Substring(_pos, 4) == "null") { _pos += 4; return null; }
            return ParseNumber();
        }

        private static Dictionary<string, object> ParseObject()
        {
            var dict = new Dictionary<string, object>();
            SkipWs();
            if (_pos < _src.Length && _src[_pos] == 125) { _pos++; return dict; }
            while (true)
            {
                SkipWs();
                if (_pos >= _src.Length || _src[_pos] != 34) throw new FormatException("对象键必须为字符串");
                string key = ParseString();
                SkipWs();
                if (_pos >= _src.Length || _src[_pos] != 58) throw new FormatException("缺少冒号");
                _pos++;
                object val = ParseValue();
                dict[key] = val;
                SkipWs();
                if (_pos >= _src.Length) throw new FormatException("对象未闭合");
                char c = _src[_pos];
                if (c == 44) { _pos++; continue; }
                if (c == 125) { _pos++; return dict; }
                throw new FormatException("对象语法错误");
            }
        }

        private static List<object> ParseArray()
        {
            var list = new List<object>();
            SkipWs();
            if (_pos < _src.Length && _src[_pos] == 93) { _pos++; return list; }
            while (true)
            {
                list.Add(ParseValue());
                SkipWs();
                if (_pos >= _src.Length) throw new FormatException("数组未闭合");
                char c = _src[_pos];
                if (c == 44) { _pos++; continue; }
                if (c == 93) { _pos++; return list; }
                throw new FormatException("数组语法错误");
            }
        }

        private static string ParseString()
        {
            if (_pos >= _src.Length || _src[_pos] != 34) throw new FormatException("字符串未以引号开始");
            _pos++;
            var sb = new StringBuilder();
            while (_pos < _src.Length)
            {
                char c = _src[_pos];
                if (c == 34) { _pos++; return sb.ToString(); }
                if (c == 92)
                {
                    _pos++;
                    if (_pos >= _src.Length) throw new FormatException("非法转义");
                    char e = _src[_pos];
                    if (e == 34) sb.Append((char)34);
                    else if (e == 92) sb.Append((char)92);
                    else if (e == 98) sb.Append((char)8);
                    else if (e == 102) sb.Append((char)12);
                    else if (e == 110) sb.Append((char)10);
                    else if (e == 114) sb.Append((char)13);
                    else if (e == 116) sb.Append((char)9);
                    else if (e == 117)
                    {
                        if (_pos + 4 >= _src.Length) throw new FormatException("\\u 转义不完整");
                        int code = Convert.ToInt32(_src.Substring(_pos + 1, 4), 16);
                        sb.Append((char)code);
                        _pos += 4;
                    }
                    else throw new FormatException("非法转义");
                    _pos++;
                    continue;
                }
                sb.Append(c);
                _pos++;
            }
            throw new FormatException("字符串未闭合");
        }

        private static object ParseNumber()
        {
            int start = _pos;
            while (_pos < _src.Length)
            {
                char c = _src[_pos];
                if ((c >= 48 && c <= 57) || c == 45 || c == 43 || c == 46 || c == 69 || c == 101 || c == 65 || c == 97) _pos++;
                else break;
            }
            if (_pos == start) throw new FormatException("JSON 语法错误");
            string num = _src.Substring(start, _pos - start);
            double d;
            if (double.TryParse(num, NumberStyles.Any, CultureInfo.InvariantCulture, out d)) return d;
            throw new FormatException("数字格式错误");
        }

        // expose parse for DispatchSession
        private static object MiniJsonParseEntry(string text) { return MiniJsonParse(text); }
    }
}
