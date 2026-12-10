using System;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;

namespace SimLIBS.AvantesBridge
{
    /// <summary>
    /// Avantes AvaSpec x86 桥接进程（纯 .NET Framework 4.x，无第三方依赖）。
    /// --ping 存活检查（含 meas_config_bytes==41 校验）；
    /// --probe &lt;dll_path&gt; 只读枚举（兼容旧协议）；
    /// --session &lt;dll_path&gt; 持久采集会话：UTF-8 JSON-Lines，非阻塞
    /// start_scan / poll_scan / stop_scan，绝不死锁 stdin。
    /// </summary>
    internal class Program
    {
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        private static extern bool SetDllDirectoryW(string lpPathName);

        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        private static extern IntPtr LoadLibraryExW(string lpFileName, IntPtr hFile, uint dwFlags);

        [DllImport("kernel32.dll", CharSet = CharSet.Ansi, SetLastError = true)]
        private static extern IntPtr GetProcAddress(IntPtr hModule, string lpProcName);

        [UnmanagedFunctionPointer(CallingConvention.StdCall)]
        private delegate int AvsInitDelegate(short a_Port);

        [UnmanagedFunctionPointer(CallingConvention.StdCall)]
        private delegate int AvsUpdateUsbDevicesDelegate();

        [UnmanagedFunctionPointer(CallingConvention.StdCall)]
        private delegate int AvsGetListDelegate(uint a_ListSize, ref uint a_pRequiredSize, IntPtr a_pList);

        [UnmanagedFunctionPointer(CallingConvention.StdCall)]
        private delegate int AvsDoneDelegate();

        [UnmanagedFunctionPointer(CallingConvention.StdCall)]
        private delegate int AvsActivateDelegate(IntPtr pDeviceId);

        [UnmanagedFunctionPointer(CallingConvention.StdCall)]
        private delegate int AvsDeactivateDelegate(int handle);

        [UnmanagedFunctionPointer(CallingConvention.StdCall)]
        private delegate int AvsGetNumPixelsDelegate(int handle, ref ushort numPixels);

        [UnmanagedFunctionPointer(CallingConvention.StdCall)]
        private delegate int AvsGetLambdaDelegate(int handle, IntPtr pWaveLength);

        [UnmanagedFunctionPointer(CallingConvention.StdCall)]
        private delegate int AvsPrepareMeasureDelegate(int handle, IntPtr pMeasConfig);

        [UnmanagedFunctionPointer(CallingConvention.StdCall)]
        private delegate int AvsMeasureDelegate(int handle, IntPtr hWnd, short nMsr);

        [UnmanagedFunctionPointer(CallingConvention.StdCall)]
        private delegate int AvsPollScanDelegate(int handle);

        [UnmanagedFunctionPointer(CallingConvention.StdCall)]
        private delegate int AvsGetScopeDataDelegate(int handle, ref uint timeLabel, IntPtr pSpectrum);

        [UnmanagedFunctionPointer(CallingConvention.StdCall)]
        private delegate int AvsStopMeasureDelegate(int handle);

        private const int IdentitySize = 75;
        private const int SerialLen = 10;
        private const int UserNameLen = 64;

        // ---- 采集配置：严格 41 字节、1 字节对齐（Pack=1），与 AvaSpec DllStruct 一致 ----
        [StructLayout(LayoutKind.Sequential, Pack = 1)]
        private struct MeasConfigType
        {
            public ushort m_StartPixel;                  // 2B
            public ushort m_StopPixel;                   // 2B
            public float m_IntegrationTime;              // 4B (ms)
            public uint m_IntegrationDelay;              // 4B (FPGA ticks)
            public uint m_NrAverages;                     // 4B (>=1)
            public byte m_CorDynDark_Enable;             // 1B
            public byte m_CorDynDark_ForgetPercentage;   // 1B
            public ushort m_SmoothPix;                   // 2B
            public byte m_SmoothModel;                   // 1B
            public byte m_SaturationDetection;          // 1B
            public byte m_Trigger_Mode;                 // 1B: 0=软件内触发, 1=硬件外触发
            public byte m_Trigger_Source;               // 1B: 0=外部
            public byte m_Trigger_SourceType;           // 1B: 0=边沿, 1=电平
            public ushort m_StrobeControl;               // 2B
            public uint m_LaserDelay;                    // 4B
            public uint m_LaserWidth;                    // 4B
            public float m_LaserWaveLength;              // 4B
            public ushort m_StoreToRam;                  // 2B
        }

        /// <summary>持久采集会话状态（单线程 JSON-Lines 主循环，无锁）。</summary>
        private sealed class Session
        {
            public IntPtr HModule = IntPtr.Zero;
            public string DllPath = "";
            public AvsInitDelegate Init;
            public AvsUpdateUsbDevicesDelegate UpdateUsb;
            public AvsGetListDelegate GetList;
            public AvsDoneDelegate Done;
            public AvsActivateDelegate Activate;
            public AvsDeactivateDelegate Deactivate;
            public AvsGetNumPixelsDelegate GetNumPixels;
            public AvsGetLambdaDelegate GetLambda;
            public AvsPrepareMeasureDelegate PrepareMeasure;
            public AvsMeasureDelegate MeasureFn;
            public AvsPollScanDelegate PollScanFn;
            public AvsGetScopeDataDelegate GetScopeDataFn;
            public AvsStopMeasureDelegate StopMeasure;

            public int Handle = -1;   // INVALID_AVS_HANDLE_VALUE == 1000 或 < 0 视为失败
            public ushort NumPixels = 0;
            public double[] Wavelengths;
            public string SerialNumber = "";
            public string UserName = "";
            public bool Measuring = false;
            public byte TriggerSource = 0;          // 0=外部触发, 1=内部(软件触发)
            public string TriggerEdge = "rising";  // rising / falling
            public double[] LastScopeData;        // 最近一次采集的 scope 缓存（read_latest 用）
            public uint LastTimeLabel;

        internal string HandleLine(string line)
        {
            string id = ExtractId(line);
            string cmd = ReadJsonValue(line, "cmd") ?? "";
            string data;
            bool ok;
            switch (cmd)
            {
                case "ping":
                    data = "{\"pong\":true,\"arch\":\"x86\",\"meas_config_bytes\":" + Marshal.SizeOf(typeof(MeasConfigType)) + "}";
                    ok = true;
                    break;
                case "connect":
                    data = Connect(line);
                    ok = data != null;
                    break;
                case "start_scan":
                    data = StartScan(line);
                    ok = data != null;
                    break;
                case "poll_scan":
                    data = PollScan();
                    ok = data != null;
                    break;
                case "read_latest":
                    data = ReadLatest();
                    ok = data != null;
                    break;
                case "set_trigger":
                    data = SetTrigger(line);
                    ok = data != null;
                    break;
                case "stop_scan":
                case "stop":
                    data = StopScan();
                    ok = data != null;
                    break;
                case "capture_dark":
                    data = CaptureDark(line);
                    ok = data != null;
                    break;
                case "disconnect":
                    data = Disconnect();
                    ok = data != null;
                    break;
                default:
                    return "{\"id\":\"" + JsonEscape(id) + "\",\"ok\":false,\"error\":\"未知命令：" + JsonEscape(cmd) + "\"}";
            }
            return "{\"id\":\"" + JsonEscape(id) + "\",\"ok\":" + (ok ? "true" : "false") + ",\"data\":" + data + "}";
        }

        internal string Connect(string line)
        {
            if (Handle >= 0) return "{\"already_connected\":true}";
            string dir = Path.GetDirectoryName(DllPath);
            if (!string.IsNullOrEmpty(dir)) SetDllDirectoryW(dir);
            if (!string.IsNullOrEmpty(dir))
            {
                try { Directory.SetCurrentDirectory(dir); } catch { }
            }
            HModule = LoadLibraryExW(DllPath, IntPtr.Zero, 0x00000008);
            if (HModule == IntPtr.Zero)
            {
                int err = Marshal.GetLastWin32Error();
                return "{\"error\":\"LoadLibrary 失败（Win32 " + err + "）\"}";
            }
            Init = Resolve<AvsInitDelegate>(HModule, "AVS_Init", "_AVS_Init@4");
            UpdateUsb = Resolve<AvsUpdateUsbDevicesDelegate>(HModule, "AVS_UpdateUSBDevices", "_AVS_UpdateUSBDevices@0");
            GetList = Resolve<AvsGetListDelegate>(HModule, "AVS_GetList", "_AVS_GetList@12");
            Done = Resolve<AvsDoneDelegate>(HModule, "AVS_Done", "_AVS_Done@0");
            Activate = Resolve<AvsActivateDelegate>(HModule, "AVS_Activate", "_AVS_Activate@4");
            Deactivate = Resolve<AvsDeactivateDelegate>(HModule, "AVS_Deactivate", "_AVS_Deactivate@4");
            GetNumPixels = Resolve<AvsGetNumPixelsDelegate>(HModule, "AVS_GetNumPixels", "_AVS_GetNumPixels@8");
            GetLambda = Resolve<AvsGetLambdaDelegate>(HModule, "AVS_GetLambda", "_AVS_GetLambda@8");
            PrepareMeasure = Resolve<AvsPrepareMeasureDelegate>(HModule, "AVS_PrepareMeasure", "_AVS_PrepareMeasure@8");
            MeasureFn = Resolve<AvsMeasureDelegate>(HModule, "AVS_Measure", "_AVS_Measure@12");
            PollScanFn = Resolve<AvsPollScanDelegate>(HModule, "AVS_PollScan", "_AVS_PollScan@4");
            GetScopeDataFn = Resolve<AvsGetScopeDataDelegate>(HModule, "AVS_GetScopeData", "_AVS_GetScopeData@12");
            StopMeasure = Resolve<AvsStopMeasureDelegate>(HModule, "AVS_StopMeasure", "_AVS_StopMeasure@4");
            if (Init == null || GetList == null || Activate == null)
            {
                return "{\"error\":\"缺少 AVS_Init/AVS_GetList/AVS_Activate 导出符号\"}";
            }
            int initRet = Init(0);
            if (initRet < 0) return "{\"error\":\"AVS_Init 返回错误码 " + initRet + "\"}";
            if (UpdateUsb != null) { try { UpdateUsb(); } catch { } }

            uint reqSize = 0;
            GetList(0, ref reqSize, IntPtr.Zero);
            int count = Math.Max(1, (int)(reqSize / IdentitySize));
            IntPtr buf = Marshal.AllocHGlobal((IntPtr)(count * IdentitySize));
            try
            {
                uint bufSize = (uint)(count * IdentitySize);
                int got = GetList(bufSize, ref reqSize, buf);
                int n = got > 0 ? Math.Min(got, count) : Math.Min((int)(reqSize / IdentitySize), count);
                if (n < 0) n = 0;
                byte[] managed = new byte[n * IdentitySize];
                if (n > 0) Marshal.Copy(buf, managed, 0, n * IdentitySize);
                string want = ReadJsonValue(line, "serial_number") ?? "";
                IntPtr target = IntPtr.Zero;
                for (int i = 0; i < n; i++)
                {
                    int off = i * IdentitySize;
                    string serial = DecodeField(managed, off, SerialLen);
                    string name = DecodeField(managed, off + SerialLen, UserNameLen);
                    if (want.Length > 0 && serial != want) continue;
                    if (target == IntPtr.Zero)
                    {
                        target = new IntPtr(buf.ToInt64() + off);
                        SerialNumber = serial;
                        UserName = name;
                    }
                }
                if (target == IntPtr.Zero) return "{\"error\":\"未找到可用设备\"}";
                int handle = Activate(target);
                if (handle == 1000 || handle < 0)
                {
                    return "{\"error\":\"AVS_Activate 失败（handle=" + handle + "）\"}";
                }
                Handle = handle;
                ushort numPixels = 0;
                GetNumPixels(handle, ref numPixels);
                NumPixels = numPixels;
                IntPtr pWave = Marshal.AllocHGlobal((IntPtr)(numPixels * sizeof(double)));
                try
                {
                    GetLambda(handle, pWave);
                    Wavelengths = new double[numPixels];
                    if (numPixels > 0) Marshal.Copy(pWave, Wavelengths, 0, numPixels);
                }
                finally { Marshal.FreeHGlobal(pWave); }
                var wave = new StringBuilder();
                for (int i = 0; i < Wavelengths.Length; i++)
                {
                    if (i > 0) wave.Append(',');
                    wave.Append(JsonNum(Wavelengths[i]));
                }
                return "{\"serial_number\":\"" + JsonEscape(SerialNumber) + "\",\"user_friendly_name\":\"" + JsonEscape(UserName) + "\",\"num_pixels\":" + numPixels + ",\"wavelengths\":[" + wave.ToString() + "]}";
            }
            finally { Marshal.FreeHGlobal(buf); }
        }

        internal string StartScan(string line)
        {
            if (Handle < 0) return "{\"error\":\"未连接，请先 connect\"}";
            string triggerSourceRaw = ReadJsonValue(line, "trigger_source") ?? "";
            TriggerSource = triggerSourceRaw == "internal" ? (byte)1 : (byte)0;
            TriggerEdge = ReadJsonValue(line, "trigger_edge") ?? "rising";
            var cfg = BuildConfig(line);
            if (cfg == null) return "{\"error\":\"采集参数非法\"}";
            IntPtr pCfg = Marshal.AllocHGlobal(Marshal.SizeOf(typeof(MeasConfigType)));
            try
            {
                Marshal.StructureToPtr(cfg, pCfg, false);
                int ret = PrepareMeasure(Handle, pCfg);
                if (ret < 0) return "{\"error\":\"AVS_PrepareMeasure 返回 " + ret + "\"}";
                ret = MeasureFn(Handle, IntPtr.Zero, 1);
                if (ret < 0) return "{\"error\":\"AVS_Measure 返回 " + ret + "\"}";
                Measuring = true;
                return "{\"started\":true}";
            }
            finally { Marshal.FreeHGlobal(pCfg); }
        }

        /// <summary>构建 41 字节采集配置（校验参数，非法返回 null）。触发源按 TriggerSource 一致设置。</summary>
        internal MeasConfigType? BuildConfig(string line)
        {
            double integrationTime = ParseDouble(ReadJsonValue(line, "integration_time_ms"), 1.05);
            uint averages = Math.Max(1, ParseUint(ReadJsonValue(line, "averages"), 1));
            string triggerMode = ReadJsonValue(line, "trigger_mode") ?? "software";
            string triggerEdge = TriggerEdge;
            double delayUs = ParseDouble(ReadJsonValue(line, "delay_us"), 0);
            if (integrationTime <= 0 || delayUs < 0) return null;
            return new MeasConfigType
            {
                m_StartPixel = 0,
                m_StopPixel = NumPixels > 0 ? (ushort)(NumPixels - 1) : (ushort)0,
                m_IntegrationTime = (float)integrationTime,
                m_IntegrationDelay = (uint)Math.Round(delayUs * 48.0),
                m_NrAverages = averages,
                m_CorDynDark_Enable = 0,
                m_CorDynDark_ForgetPercentage = 100,
                m_SmoothPix = 0,
                m_SmoothModel = 0,
                m_SaturationDetection = 1,
                m_Trigger_Mode = triggerMode == "hardware" ? (byte)1 : (byte)0,
                m_Trigger_Source = TriggerSource,
                m_Trigger_SourceType = triggerEdge == "falling" ? (byte)1 : (byte)0,
                m_StrobeControl = 0,
                m_LaserDelay = 0,
                m_LaserWidth = 0,
                m_LaserWaveLength = 0f,
                m_StoreToRam = 0,
            };
        }

        /// <summary>暗谱：强制软件内触发单次采集，返回暗谱计数。</summary>
        internal string CaptureDark(string line)
        {
            if (Handle < 0) return "{\"error\":\"未连接，请先 connect\"}";
            string darkLine = line + ",\"trigger_mode\":\"software\",\"trigger_source\":\"internal\"";
            var cfg = BuildConfig(darkLine);
            if (cfg == null) return "{\"error\":\"暗谱采集参数非法\"}";
            IntPtr pCfg = Marshal.AllocHGlobal(Marshal.SizeOf(typeof(MeasConfigType)));
            try
            {
                Marshal.StructureToPtr(cfg, pCfg, false);
                int ret = PrepareMeasure(Handle, pCfg);
                if (ret < 0) return "{\"error\":\"AVS_PrepareMeasure 返回 " + ret + "\"}";
                ret = MeasureFn(Handle, IntPtr.Zero, 1);
                if (ret < 0) return "{\"error\":\"AVS_Measure 返回 " + ret + "\"}";
                string intensities = PollIntensities();
                if (intensities == null) return "{\"error\":\"暗谱采集失败：设备未返回数据\"}";
                return "{\"dark\":true,\"intensities\":[" + intensities + "]}";
            }
            finally { Marshal.FreeHGlobal(pCfg); }
        }

        /// <summary>读取最近一次采集的 scope 缓存（无需等待新帧）。</summary>
        internal string ReadLatest()
        {
            if (Handle < 0) return "{\"error\":\"未连接\"}";
            var data = LastScopeData;
            if (data == null || data.Length == 0) return "{\"ready\":false}";
            var sb = new StringBuilder();
            for (int i = 0; i < data.Length; i++)
            {
                if (i > 0) sb.Append(',');
                sb.Append(JsonNum(data[i]));
            }
            return "{\"ready\":true,\"source\":\"latest\",\"intensities\":[" + sb.ToString() + "],\"timestamp_label\":" + JsonNum(LastTimeLabel) + "}";
        }

        /// <summary>切换触发源（采集间隙调用，不重启采集）。</summary>
        internal string SetTrigger(string line)
        {
            if (Handle < 0) return "{\"error\":\"未连接，请先 connect\"}";
            string source = ReadJsonValue(line, "trigger_source") ?? "external";
            string edge = ReadJsonValue(line, "trigger_edge") ?? TriggerEdge;
            TriggerSource = source == "internal" ? (byte)1 : (byte)0;
            TriggerEdge = edge;
            return "{\"trigger_source\":\"" + (TriggerSource == 1 ? "internal" : "external") + "\",\"trigger_edge\":\"" + TriggerEdge + "\"}";
        }

        /// <summary>轮询一次并返回纯 intensities 数组字符串（未就绪返回 null）。</summary>
        internal string PollIntensities()
        {
            string data = PollScan();
            if (data == null) return null;
            int idx = data.IndexOf("\"intensities\":[");
            if (idx < 0) return null;
            int end = data.IndexOf(']', idx);
            if (end < 0) return null;
            return data.Substring(idx + "\"intensities\":[".Length, end - idx - "\"intensities\":[".Length);
        }

        internal string PollScan()
        {
            if (Handle < 0) return "{\"error\":\"未连接\"}";
            int code = PollScanFn(Handle);
            if (code == 0) return "{\"ready\":false}";
            if (code < 0) return "{\"error\":\"AVS_PollScan 返回 " + code + "\"}";
            uint timeLabel = 0;
            IntPtr pSpectrum = Marshal.AllocHGlobal((IntPtr)(NumPixels * sizeof(double)));
            try
            {
                int ret = GetScopeDataFn(Handle, ref timeLabel, pSpectrum);
                if (ret < 0) return "{\"error\":\"AVS_GetScopeData 返回 " + ret + "\"}";
                double[] data = new double[NumPixels];
                if (NumPixels > 0) Marshal.Copy(pSpectrum, data, 0, NumPixels);
                LastScopeData = data;
                LastTimeLabel = timeLabel;
                var sb = new StringBuilder();
                for (int i = 0; i < data.Length; i++)
                {
                    if (i > 0) sb.Append(',');
                    sb.Append(JsonNum(data[i]));
                }
                return "{\"ready\":true,\"intensities\":[" + sb.ToString() + "],\"timestamp_label\":" + JsonNum(timeLabel) + "}";
            }
            finally { Marshal.FreeHGlobal(pSpectrum); }
        }

        internal string StopScan()
        {
            if (Handle < 0) return "{\"stopped\":true}";
            try { StopMeasure(Handle); } catch { }
            Measuring = false;
            LastScopeData = null;
            return "{\"stopped\":true}";
        }

        internal string Disconnect()
        {
            if (Handle >= 0)
            {
                try { StopMeasure(Handle); } catch { }
                try { Deactivate(Handle); } catch { }
                Handle = -1;
            }
            if (Done != null) { try { Done(); } catch { } }
            // 不调 FreeLibrary：进程退出时由 OS 原子回收，避免驱动后台线程死锁
            return "{\"disconnected\":true}";
        }

        }

        private static int Main(string[] args)
        {
            Console.OutputEncoding = new UTF8Encoding(false);
            if (args.Length == 1 && args[0] == "--ping")
            {
                Console.WriteLine("{\"pong\":true,\"arch\":\"x86\",\"meas_config_bytes\":" + Marshal.SizeOf(typeof(MeasConfigType)) + "}");
                return 0;
            }
            if (args.Length == 2 && args[0] == "--probe")
            {
                return Probe(args[1]);
            }
            if (args.Length == 2 && args[0] == "--session")
            {
                return SessionLoop(args[1]);
            }
            Console.Error.WriteLine("用法：SimLIBS.AvantesBridge.exe --ping | --probe <dll_path> | --session <dll_path>");
            return 2;
        }

        // ---- JSON 辅助 ----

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

        private static string JsonNum(double value)
        {
            return value.ToString("R", System.Globalization.CultureInfo.InvariantCulture);
        }

        private static string JsonNum(uint value)
        {
            return value.ToString(System.Globalization.CultureInfo.InvariantCulture);
        }

        /// <summary>从 JSON 行中提取键值（字符串/数字/布尔/null），轻量参数解析。</summary>
        private static string ReadJsonValue(string line, string key)
        {
            string needle = "\"" + key + "\"";
            int idx = line.IndexOf(needle, StringComparison.Ordinal);
            if (idx < 0) return null;
            idx += needle.Length;
            while (idx < line.Length && (line[idx] == ' ' || line[idx] == ':')) idx++;
            if (idx >= line.Length) return null;
            if (line[idx] == '\"')
            {
                int end = line.IndexOf('\"', idx + 1);
                if (end < 0) return null;
                return line.Substring(idx + 1, end - idx - 1);
            }
            int start = idx;
            while (idx < line.Length && line[idx] != ',' && line[idx] != '}' && line[idx] != ']') idx++;
            string raw = line.Substring(start, idx - start).Trim();
            if (raw == "true") return "true";
            if (raw == "false") return "false";
            if (raw == "null") return null;
            return raw;
        }

        private static string ExtractId(string line)
        {
            return ReadJsonValue(line, "id") ?? "";
        }

        private static double ParseDouble(string raw, double fallback)
        {
            double v;
            if (double.TryParse(raw, System.Globalization.NumberStyles.Any,
                System.Globalization.CultureInfo.InvariantCulture, out v)) return v;
            return fallback;
        }

        private static uint ParseUint(string raw, uint fallback)
        {
            uint v;
            if (uint.TryParse(raw, System.Globalization.NumberStyles.Any,
                System.Globalization.CultureInfo.InvariantCulture, out v)) return v;
            return fallback;
        }

        private static IntPtr GetExport(IntPtr hModule, string plain, string decorated)
        {
            IntPtr p = GetProcAddress(hModule, plain);
            if (p == IntPtr.Zero) p = GetProcAddress(hModule, decorated);
            return p;
        }

        private static T Resolve<T>(IntPtr hModule, string plain, string decorated) where T : class
        {
            IntPtr p = GetExport(hModule, plain, decorated);
            if (p == IntPtr.Zero) return null;
            return (T)(object)Marshal.GetDelegateForFunctionPointer(p, typeof(T));
        }

        private static string DecodeField(byte[] buf, int offset, int length)
        {
            int end = offset + length;
            for (int i = offset; i < end; i++)
            {
                if (buf[i] == 0) { end = i; break; }
            }
            if (end <= offset) return "";
            return Encoding.UTF8.GetString(buf, offset, end - offset).Trim();
        }

        private static void MapStatus(int code, out string name, out string label, out string iface, out bool available, out bool inUseByOther)
        {
            switch (code)
            {
                case 1: name = "USB_AVAILABLE"; label = "USB 已连接，空闲可用"; iface = "usb"; available = true; inUseByOther = false; break;
                case 2: name = "USB_IN_USE_BY_APPLICATION"; label = "USB 已连接，本程序占用"; iface = "usb"; available = true; inUseByOther = false; break;
                case 3: name = "USB_IN_USE_BY_OTHER"; label = "USB 已连接，被其他程序占用（如 AvaSoft 8）"; iface = "usb"; available = false; inUseByOther = true; break;
                case 4: name = "ETH_AVAILABLE"; label = "网口已连接，空闲可用"; iface = "eth"; available = true; inUseByOther = false; break;
                case 5: name = "ETH_IN_USE_BY_APPLICATION"; label = "网口已连接，本程序占用"; iface = "eth"; available = true; inUseByOther = false; break;
                case 6: name = "ETH_IN_USE_BY_OTHER"; label = "网口已连接，被其他程序占用"; iface = "eth"; available = false; inUseByOther = true; break;
                case 7: name = "ETH_ALREADY_IN_USE_USB"; label = "已通过 USB 占用"; iface = "usb"; available = false; inUseByOther = true; break;
                default: name = "UNKNOWN_STATUS"; label = "未知状态码"; iface = "unknown"; available = false; inUseByOther = false; break;
            }
        }

        // ---- --probe（只读枚举，兼容旧协议）----

        private static int Probe(string dllPath)
        {
            using (var watchdog = new Timer(
                _ =>
                {
                    try
                    {
                        Console.WriteLine("{\"devices\":[],\"error\":\"探测超时（AVS_Init/AVS_Done 阻塞），已强制退出\"}");
                        Console.Out.Flush();
                    }
                    catch { }
                    Environment.Exit(3);
                },
                null, 6000, Timeout.Infinite))
            {
                return ProbeInner(dllPath);
            }
        }

        private static int ProbeInner(string dllPath)
        {
            IntPtr hModule = IntPtr.Zero;
            bool initCalled = false;
            AvsInitDelegate avsInit = null;
            AvsUpdateUsbDevicesDelegate avsUpdate = null;
            AvsGetListDelegate avsGetList = null;
            AvsDoneDelegate avsDone = null;
            try
            {
                string dir = Path.GetDirectoryName(dllPath);
                if (!string.IsNullOrEmpty(dir)) SetDllDirectoryW(dir);
                if (!string.IsNullOrEmpty(dir))
                {
                    try { Directory.SetCurrentDirectory(dir); }
                    catch { }
                }
                hModule = LoadLibraryExW(dllPath, IntPtr.Zero, 0x00000008);
                if (hModule == IntPtr.Zero)
                {
                    int err = Marshal.GetLastWin32Error();
                    Console.WriteLine("{\"devices\":[],\"error\":\"LoadLibrary 失败（Win32 " + err + "）：" + JsonEscape(dllPath) + "\"}");
                    return 1;
                }

                avsInit = Resolve<AvsInitDelegate>(hModule, "AVS_Init", "_AVS_Init@4");
                if (avsInit == null) throw new InvalidOperationException("未找到 AVS_Init 导出符号");

                IntPtr pUpdate = GetExport(hModule, "AVS_UpdateUSBDevices", "_AVS_UpdateUSBDevices@0");
                if (pUpdate != IntPtr.Zero)
                    avsUpdate = Resolve<AvsUpdateUsbDevicesDelegate>(hModule, "AVS_UpdateUSBDevices", "_AVS_UpdateUSBDevices@0");

                avsGetList = Resolve<AvsGetListDelegate>(hModule, "AVS_GetList", "_AVS_GetList@12");
                if (avsGetList == null) throw new InvalidOperationException("未找到 AVS_GetList 导出符号");

                IntPtr pDone = GetExport(hModule, "AVS_Done", "_AVS_Done@0");
                if (pDone != IntPtr.Zero)
                    avsDone = Resolve<AvsDoneDelegate>(hModule, "AVS_Done", "_AVS_Done@0");

                int initRet = avsInit(0);
                if (initRet < 0)
                {
                    Console.WriteLine("{\"devices\":[],\"error\":\"AVS_Init 返回错误码 " + initRet + "\"}");
                    return 1;
                }
                initCalled = true;

                int usbCount = 0;
                if (avsUpdate != null)
                {
                    try { usbCount = avsUpdate(); } catch { usbCount = 0; }
                }

                uint reqSize = 0;
                int found = avsGetList(0, ref reqSize, IntPtr.Zero);
                int count = Math.Max(Math.Max(initRet, usbCount), Math.Max(found, (int)(reqSize / IdentitySize)));

                var devices = new StringBuilder();
                if (count > 0)
                {
                    IntPtr buf = Marshal.AllocHGlobal(count * IdentitySize);
                    try
                    {
                        uint bufSize = (uint)(count * IdentitySize);
                        int got = avsGetList(bufSize, ref reqSize, buf);
                        int n = got > 0 ? Math.Min(got, count) : Math.Min((int)(reqSize / IdentitySize), count);
                        if (n < 0) n = 0;
                        byte[] managed = new byte[n * IdentitySize];
                        if (n > 0) Marshal.Copy(buf, managed, 0, n * IdentitySize);
                        for (int i = 0; i < n; i++)
                        {
                            int off = i * IdentitySize;
                            string serial = DecodeField(managed, off, SerialLen);
                            string name = DecodeField(managed, off + SerialLen, UserNameLen);
                            int status = managed[off + 74];
                            string sname, slabel, siface;
                            bool avail, busy;
                            MapStatus(status, out sname, out slabel, out siface, out avail, out busy);
                            if (devices.Length > 0) devices.Append(',');
                            devices.Append("{\"serial_number\":\"" + JsonEscape(serial) + "\",\"user_friendly_name\":\"" + JsonEscape(name) + "\",\"status_code\":" + status + ",\"status_name\":\"" + JsonEscape(sname) + "\",\"status_label\":\"" + JsonEscape(slabel) + "\",\"interface\":\"" + siface + "\",\"available\":" + (avail ? "true" : "false") + ",\"in_use_by_other\":" + (busy ? "true" : "false") + "}");
                        }
                    }
                    finally { Marshal.FreeHGlobal(buf); }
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
                if (initCalled && avsDone != null) { try { avsDone(); } catch { } }
                if (initCalled) { try { Thread.Sleep(50); } catch { } }
                try { Console.Out.Flush(); } catch { }
            }
        }

        // ---- --session（持久采集会话，JSON-Lines）----

        private static int SessionLoop(string dllPath)
        {
            var session = new Session { DllPath = dllPath };
            string line;
            while ((line = Console.In.ReadLine()) != null)
            {
                string resp;
                try
                {
                    resp = session.HandleLine(line);
                }
                catch (Exception ex)
                {
                    resp = "{\"id\":\"" + JsonEscape(ExtractId(line)) + "\",\"ok\":false,\"error\":" + JsonEscape(ex.Message) + "}";
                }
                Console.WriteLine(resp);
                Console.Out.Flush();
            }
            return 0;
        }


    }
}
