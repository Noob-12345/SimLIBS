using System;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;

namespace SimLIBS.EnergyMeterBridge
{
    /// <summary>
    /// Thorlabs PM100USB + ES220C x86 bridge (pure .NET Framework 4.x, no third-party deps).
    /// Read-only enumeration of 32-bit TLPMX_32.dll / TLPM_32.dll: --ping liveness check;
    /// --probe &lt;dll_path&gt; outputs UTF-8 JSON {"devices":[...],"error":null}.
    /// Output format matches Python probe_thorlabs_dll_inprocess 100%.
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

        // IVI-C _VI_FUNC on Win32 = StdCall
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

        // Optional hardware capability queries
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

        private const int ResourceBufSize = 512;
        private const int InfoBufSize = 256;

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
            Console.Error.WriteLine("usage: SimLIBS.EnergyMeterBridge.exe --ping | --probe <dll_path>");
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
                case 0x0: label = "\u672a\u63a5\u63a2\u5934"; break;
                case 0x1: label = "\u5149\u7535\u4e8c\u6781\u7ba1\u529f\u7387\u63a2\u5934"; break;
                case 0x2: label = "\u70ed\u7535\u5806\u529f\u7387\u63a2\u5934"; break;
                case 0x3: label = "\u70ed\u91ca\u7535\u8109\u51b2\u80fd\u91cf\u63a2\u5934"; break;
                default: label = "\u672a\u77e5\u4f20\u611f\u5668\u7c7b\u578b"; break;
            }
            return label;
        }

        private static bool IsEnergySensor(int typeValue, short flags, string sensorName)
        {
            return typeValue == 0x3 || (flags & 0x02) != 0 || sensorName.ToUpper().Contains("ES");
        }

        private static IntPtr GetProc(IntPtr hModule, string plain, string decorated)
        {
            IntPtr p = GetProcAddress(hModule, plain);
            if (p != IntPtr.Zero) return p;
            return GetProcAddress(hModule, decorated);
        }

        private static IntPtr GetProcOptional(IntPtr hModule, string plain, string decorated)
        {
            IntPtr p = GetProcAddress(hModule, plain);
            if (p != IntPtr.Zero) return p;
            return GetProcAddress(hModule, decorated);
        }

        private static int Probe(string dllPath)
        {
            IntPtr hModule = IntPtr.Zero;
                        FindRsrcDelegate findRsrc = null;
            GetRsrcNameDelegate getRsrcName = null;
            GetRsrcInfoDelegate getRsrcInfo = null;
            InitDelegate init = null;
            GetSensorInfoDelegate getSensorInfo = null;
            CloseDelegate close = null;
            var openSessions = new System.Collections.Generic.List<uint>();
            var watchdog = new System.Threading.Timer(_ =>
            {
                Console.WriteLine("{\"devices\":[],\"error\":\"probe watchdog timeout (6s) - forcing exit\"}");
                Console.Out.Flush();
                Environment.Exit(3);
            }, null, 6000, System.Threading.Timeout.Infinite);
            try
            {
                string dir = Path.GetDirectoryName(dllPath);
                if (!string.IsNullOrEmpty(dir))
                {
                    SetDllDirectoryW(dir);
                    try { Directory.SetCurrentDirectory(dir); } catch { }
                }
                hModule = LoadLibraryExW(dllPath, IntPtr.Zero, 0x00000008); // LOAD_WITH_ALTERED_SEARCH_PATH
                if (hModule == IntPtr.Zero)
                {
                    int err = Marshal.GetLastWin32Error();
                    Console.WriteLine("{\"devices\":[],\"error\":\"LoadLibrary failed (Win32 " + err + "): " + JsonEscape(dllPath) + "\"}");
                    return 1;
                }

                // Try TLPMX_ prefix first, then TLPM_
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
                            bool isAvailable = available != 0;
                            bool inUseByOther = !isAvailable;
                            string statusLabel = inUseByOther
                                ? "\u88ab\u5176\u4ed6\u7a0b\u5e8f\u5360\u7528\uff08\u5982 Thorlabs OPM\uff09"
                                : "\u7a7a\u95f2\u53ef\u7528";

                            string sensorName = null;
                            string sensorSerial = null;
                            int sensorType = 0;
                            string sensorTypeLabel = null;
                            bool isEnergySensor = false;
                            System.Collections.Generic.Dictionary<string, object> sensorHw = null;

                            if (isAvailable)
                            {
                                uint session = 0;
                                int initStatus = init(resourceBuf, 0, 0, ref session);
                                if (initStatus >= 0)
                                {
                                    openSessions.Add(session);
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
                                            statusLabel = "\u7a7a\u95f2\u53ef\u7528";
                                        }
                                        finally
                                        {
                                            Marshal.FreeHGlobal(nameBuf);
                                            Marshal.FreeHGlobal(serialSBuf);
                                            Marshal.FreeHGlobal(msgBuf);
                                        }
                                    }
                                    finally
                                    {
                                        // Optional hardware capability queries (read-only, best-effort)
                                        var hw = new System.Collections.Generic.Dictionary<string, object>();
                                        try
                                        {
                                            IntPtr pWl = GetProcOptional(hModule, "TLPMX_getWavelength", "_TLPMX_getWavelength@12");
                                            if (pWl == IntPtr.Zero) pWl = GetProcOptional(hModule, "TLPM_getWavelength", "_TLPM_getWavelength@12");
                                            if (pWl != IntPtr.Zero)
                                            {
                                                var wl = (GetWavelengthDelegate)Marshal.GetDelegateForFunctionPointer(pWl, typeof(GetWavelengthDelegate));
                                                double cur = 0, mn = 0, mx = 0;
                                                wl(session, 0, ref cur);
                                                wl(session, 1, ref mn);
                                                wl(session, 2, ref mx);
                                                hw["wavelength_nm"] = cur;
                                                hw["wavelength_min_nm"] = mn;
                                                hw["wavelength_max_nm"] = mx;
                                            }

                                            IntPtr pEr = GetProcOptional(hModule, "TLPMX_getEnergyRange", "_TLPMX_getEnergyRange@12");
                                            if (pEr == IntPtr.Zero) pEr = GetProcOptional(hModule, "TLPM_getEnergyRange", "_TLPM_getEnergyRange@12");
                                            IntPtr pPr = GetProcOptional(hModule, "TLPMX_getPowerRange", "_TLPMX_getPowerRange@12");
                                            if (pPr == IntPtr.Zero) pPr = GetProcOptional(hModule, "TLPM_getPowerRange", "_TLPM_getPowerRange@12");
                                            bool energyOk = pEr != IntPtr.Zero;
                                            bool powerOk = pPr != IntPtr.Zero;
                                            if (energyOk || powerOk)
                                            {
                                                if (energyOk)
                                                {
                                                    var er = (GetEnergyRangeDelegate)Marshal.GetDelegateForFunctionPointer(pEr, typeof(GetEnergyRangeDelegate));
                                                    double cur = 0, mn = 0, mx = 0;
                                                    er(session, 0, ref cur);
                                                    er(session, 1, ref mn);
                                                    er(session, 2, ref mx);
                                                    hw["measurement_mode"] = "energy";
                                                    hw["range_unit"] = "J";
                                                    hw["range_current"] = cur;
                                                    hw["range_min"] = mn;
                                                    hw["range_max"] = mx;
                                                }
                                                else
                                                {
                                                    var pr = (GetPowerRangeDelegate)Marshal.GetDelegateForFunctionPointer(pPr, typeof(GetPowerRangeDelegate));
                                                    double cur = 0, mn = 0, mx = 0;
                                                    pr(session, 0, ref cur);
                                                    pr(session, 1, ref mn);
                                                    pr(session, 2, ref mx);
                                                    hw["measurement_mode"] = "power";
                                                    hw["range_unit"] = "W";
                                                    hw["range_current"] = cur;
                                                    hw["range_min"] = mn;
                                                    hw["range_max"] = mx;
                                                }
                                                // Try getPowerAutorange
                                                IntPtr pAr = GetProcOptional(hModule, "TLPMX_getPowerAutorange", "_TLPMX_getPowerAutorange@8");
                                                if (pAr == IntPtr.Zero) pAr = GetProcOptional(hModule, "TLPM_getPowerAutorange", "_TLPM_getPowerAutorange@8");
                                                if (pAr != IntPtr.Zero)
                                                {
                                                    var ar = (GetPowerAutorangeDelegate)Marshal.GetDelegateForFunctionPointer(pAr, typeof(GetPowerAutorangeDelegate));
                                                    short autoR = 0;
                                                    ar(session, ref autoR);
                                                    hw["autorange"] = autoR != 0;
                                                }
                                                else
                                                {
                                                    hw["autorange"] = null;
                                                }
                                            }

                                            IntPtr pPt = GetProcOptional(hModule, "TLPMX_getPeakThreshold", "_TLPMX_getPeakThreshold@12");
                                            if (pPt == IntPtr.Zero) pPt = GetProcOptional(hModule, "TLPM_getPeakThreshold", "_TLPM_getPeakThreshold@12");
                                            if (pPt != IntPtr.Zero)
                                            {
                                                var pt = (GetPeakThresholdDelegate)Marshal.GetDelegateForFunctionPointer(pPt, typeof(GetPeakThresholdDelegate));
                                                double cur = 0, mn = 0, mx = 0;
                                                pt(session, 0, ref cur);
                                                pt(session, 1, ref mn);
                                                pt(session, 2, ref mx);
                                                hw["trigger_threshold"] = cur;
                                                hw["trigger_threshold_min"] = mn;
                                                hw["trigger_threshold_max"] = mx;
                                            }
                                        }
                                        catch { }
                                        hw["sensor_name"] = sensorName;
                                        hw["sensor_type"] = sensorType;
                                        hw["is_energy_sensor"] = isEnergySensor;
                                        sensorHw = hw;
                                        close(session);
                                    }
                                }
                                else
                                {
                                    statusLabel = "\u521d\u59cb\u5316\u5931\u8d25\uff08" + initStatus + "\uff09";
                                }
                            }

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
                            devices.Append("\"status_label\":\"" + JsonEscape(statusLabel) + "\"}");
                        }
                        finally
                        {
                            Marshal.FreeHGlobal(modelBuf);
                            Marshal.FreeHGlobal(serialBuf);
                            Marshal.FreeHGlobal(mfgBuf);
                        }
                    }
                    finally
                    {
                        Marshal.FreeHGlobal(resourceBuf);
                    }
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
                foreach (uint s in openSessions)
                {
                    try { close(s); } catch { }
                }
                Console.Out.Flush();
            }
        }
    }
}
