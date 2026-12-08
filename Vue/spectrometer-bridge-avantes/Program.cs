using System;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;

namespace SimLIBS.AvantesBridge
{
    /// <summary>
    /// Avantes AvaSpec x86 桥接进程（纯 .NET Framework 4.x，无第三方依赖）。
    /// 只读枚举 32 位 avaspec.dll：--ping 存活检查；--probe &lt;dll_path&gt; 输出 UTF-8 JSON。
    /// 输出格式与 Python 端探针完全一致：{"devices":[...],"error":null}。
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
        private delegate int AvsInitDelegate(short a_Port);

        [UnmanagedFunctionPointer(CallingConvention.StdCall)]
        private delegate int AvsUpdateUsbDevicesDelegate();

        [UnmanagedFunctionPointer(CallingConvention.StdCall)]
        private delegate int AvsGetListDelegate(uint a_ListSize, ref uint a_pRequiredSize, IntPtr a_pList);

        [UnmanagedFunctionPointer(CallingConvention.StdCall)]
        private delegate int AvsDoneDelegate();

        private const int IdentitySize = 75;
        private const int SerialLen = 10;
        private const int UserNameLen = 64;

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
            Console.Error.WriteLine("用法：SimLIBS.AvantesBridge.exe --ping | --probe <dll_path>");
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

        private static int Probe(string dllPath)
        {
            // 看门狗：AVS_Init / AVS_Done 若因底层驱动阻塞超过 6 秒，打印 JSON 错误并强制退出，
            // 彻底杜绝桥接进程变成孤儿驻留、独占占用 USB 设备。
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
                    catch { /* 工作目录对齐失败不阻断探测 */ }
                }
                hModule = LoadLibraryExW(dllPath, IntPtr.Zero, 0x00000008);
                if (hModule == IntPtr.Zero)
                {
                    int err = Marshal.GetLastWin32Error();
                    Console.WriteLine("{\"devices\":[],\"error\":\"LoadLibrary 失败（Win32 " + err + "）：" + JsonEscape(dllPath) + "\"}");
                    return 1;
                }

                IntPtr pInit = GetProcAddress(hModule, "AVS_Init");
                if (pInit == IntPtr.Zero) pInit = GetProcAddress(hModule, "_AVS_Init@4");
                if (pInit == IntPtr.Zero) throw new InvalidOperationException("未找到 AVS_Init 导出符号");
                avsInit = (AvsInitDelegate)Marshal.GetDelegateForFunctionPointer(pInit, typeof(AvsInitDelegate));

                IntPtr pUpdate = GetProcAddress(hModule, "AVS_UpdateUSBDevices");
                if (pUpdate == IntPtr.Zero) pUpdate = GetProcAddress(hModule, "_AVS_UpdateUSBDevices@0");
                if (pUpdate != IntPtr.Zero)
                    avsUpdate = (AvsUpdateUsbDevicesDelegate)Marshal.GetDelegateForFunctionPointer(pUpdate, typeof(AvsUpdateUsbDevicesDelegate));

                IntPtr pGetList = GetProcAddress(hModule, "AVS_GetList");
                if (pGetList == IntPtr.Zero) pGetList = GetProcAddress(hModule, "_AVS_GetList@12");
                if (pGetList == IntPtr.Zero) throw new InvalidOperationException("未找到 AVS_GetList 导出符号");
                avsGetList = (AvsGetListDelegate)Marshal.GetDelegateForFunctionPointer(pGetList, typeof(AvsGetListDelegate));

                IntPtr pDone = GetProcAddress(hModule, "AVS_Done");
                if (pDone == IntPtr.Zero) pDone = GetProcAddress(hModule, "_AVS_Done@0");
                if (pDone != IntPtr.Zero)
                    avsDone = (AvsDoneDelegate)Marshal.GetDelegateForFunctionPointer(pDone, typeof(AvsDoneDelegate));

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
                // 安全卸载：AVS_Done 后短暂等待驱动内部收尾，刷新标准输出后直接退出进程，
                // 不再调用易引发驱动后台线程死锁/僵尸退出的 FreeLibrary（OS 在进程退出时原子回收）。
                if (initCalled) { try { Thread.Sleep(50); } catch { } }
                try { Console.Out.Flush(); } catch { }
            }
        }
    }
}
