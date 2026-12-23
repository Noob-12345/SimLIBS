using System;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Text;

namespace SimLIBS.AvantesBridgeTests
{
    /// <summary>
    /// C# 测试运行器：以真实 exe 端到端验证 --ping / --probe / --session 协议，
    /// 并核对脚本化 stub SDK 的调用序列与 41 字节采集配置字节布局。
    /// </summary>
    internal static class Runner
    {
        private static int failures = 0;

        private static void Check(bool cond, string name)
        {
            if (cond) { Console.WriteLine("PASS " + name); }
            else { failures++; Console.WriteLine("FAIL " + name); }
        }

        private static string RunCapture(string exe, string args, string stdinLines)
        {
            var psi = new ProcessStartInfo(exe, args)
            {
                UseShellExecute = false,
                RedirectStandardOutput = true,
                RedirectStandardInput = true,
                CreateNoWindow = true,
            };
            var p = Process.Start(psi);
            if (!string.IsNullOrEmpty(stdinLines)) p.StandardInput.WriteLine(stdinLines);
            p.StandardInput.Close();
            string outText = p.StandardOutput.ReadToEnd();
            p.WaitForExit(10000);
            return outText;
        }

        private static void Main(string[] args)
        {
            string dir = args.Length > 0 ? args[0] : ".";
            string exe = Path.Combine(dir, "SimLIBS.AvantesBridge.exe");
            string stub = Path.Combine(dir, "stub_avantes.dll");
            string log = Path.Combine(dir, "stub_log.txt");
            string ctrl = Path.Combine(dir, "stub_control.txt");

            File.Delete(log);
            File.WriteAllText(ctrl, "PollScan=1,0,1,-3\r\n", new UTF8Encoding(false));

            // ---- --ping ----
            string ping = RunCapture(exe, "--ping", null);
            Check(ping.Contains("\"pong\":true") && ping.Contains("\"meas_config_bytes\":41"), "ping pong + meas_config_bytes=41");

            // ---- --probe ----
            string probe = RunCapture(exe, "--probe " + Quote(stub), null);
            Check(probe.Contains("\"serial_number\":\"SN12345678\""), "probe finds stub device");
            Check(probe.Contains("\"status_name\":\"USB_AVAILABLE\""), "probe reports USB_AVAILABLE");

            // ---- --session ----
            var psi = new ProcessStartInfo(exe, "--session " + Quote(stub))
            {
                UseShellExecute = false,
                RedirectStandardOutput = true,
                RedirectStandardInput = true,
                CreateNoWindow = true,
            };
            var proc = Process.Start(psi);
            var reader = proc.StandardOutput;
            var writer = proc.StandardInput;

            Func<string, string, string> Send = (id, body) =>
            {
                writer.WriteLine("{\"id\":\"" + id + "\",\"cmd\":\"" + body + "\"}");
                return reader.ReadLine();
            };

            Func<string, string, string> SendBody = (id, body) =>
            {
                writer.WriteLine("{\"id\":\"" + id + "\",\"cmd\":\"start_scan\"," + body + "}");
                return reader.ReadLine();
            };

            string r;

            r = Send("c1", "connect");
            Check(r != null && r.Contains("\"ok\":true") && r.Contains("\"serial_number\":\"SN12345678\"") && r.Contains("\"num_pixels\":2048") && r.Contains("\"high_res_adc\":true") && r.Contains("\"high_res_adc_error\":null"), "session connect + high_res_adc");

            r = SendBody("s1", "\"integration_time_ms\":1.05,\"averages\":2,\"trigger_mode\":\"hardware\",\"delay_us\":10,\"trigger_edge\":\"rising\"");
            Check(r != null && r.Contains("\"ok\":true") && r.Contains("\"armed\":true") && r.Contains("\"trigger_mode\":\"hardware\"") && r.Contains("\"delay_ticks\":480"), "start_scan hardware + delay ticks");

            r = SendBody("s2", "\"trigger_edge\":\"falling\"");
            Console.WriteLine("DBG s2=[" + r + "]");
            Check(r != null && r.Contains("\"ok\":false") && r.Contains("trigger_edge"), "start_scan rejects falling edge explicitly");

            r = SendBody("s3", "\"trigger_mode\":\"bogus\"");
            Check(r != null && r.Contains("\"ok\":false") && r.Contains("trigger_mode"), "start_scan rejects bad trigger_mode");

            r = SendBody("s4", "\"delay_us\":6000000");
            Check(r != null && r.Contains("\"ok\":false") && r.Contains("delay_us"), "start_scan rejects delay beyond SDK max");

            r = SendBody("s5", "\"delay_us\":-5");
            Check(r != null && r.Contains("\"ok\":false"), "start_scan rejects negative delay");

            r = SendBody("s6", "\"integration_time_ms\":-1");
            Check(r != null && r.Contains("\"ok\":false"), "start_scan rejects negative integration time");

            r = SendBody("s7", "\"averages\":0");
            Check(r != null && r.Contains("\"ok\":false"), "start_scan rejects averages=0");

            writer.WriteLine("{\"id\":\"t1\",\"cmd\":\"set_trigger\",\"trigger_source\":\"internal\"}");
            r = reader.ReadLine();
            Console.WriteLine("DBG t1=[" + r + "]");
            Check(r != null && r.Contains("\"ok\":true") && r.Contains("\"trigger_source\":\"internal\""), "set_trigger internal");

            r = SendBody("s8", "\"trigger_mode\":\"software\"");
            Console.WriteLine("DBG s8=[" + r + "]");
            Check(r != null && r.Contains("\"ok\":true") && r.Contains("\"sdk\":{\"trigger_mode\":0,\"trigger_source\":1,\"trigger_source_type\":0}"), "software mode maps to sdk mode=0 source=1");

            double[] times = { 0.03, 1.05, 50.5, 500.0 };
            double[] delays = { 0.0, 1.0, 10.0, 500000.0 };
            for (int i = 0; i < times.Length; i++)
            {
                r = SendBody("timing" + i, string.Format(CultureInfo.InvariantCulture,
                    "\"trigger_mode\":\"hardware\",\"integration_time_ms\":{0},\"delay_us\":{1}", times[i], delays[i]));
                Check(r != null && r.Contains("\"armed\":true"), "timing group armed " + i);
            }
            r = SendBody("sync", "\"trigger_mode\":\"hardware\",\"trigger_source\":\"internal\"");
            Check(r != null && r.Contains("\"armed\":true"), "explicit sync source armed");

            writer.WriteLine("{\"id\":\"d1\",\"cmd\":\"capture_dark\",\"trigger_mode\":\"hardware\",\"trigger_source\":\"external\",\"integration_time_ms\":1.05}");
            r = reader.ReadLine();
            Check(r != null && r.Contains("\"dark\":true") && r.Contains("\"stop_error\":null"), "capture_dark returns dark spectrum + stop cleanup");

            writer.WriteLine("{\"id\":\"p1\",\"cmd\":\"poll_scan\"}");
            r = reader.ReadLine();
            Check(r != null && r.Contains("\"ready\":false"), "poll_scan not ready (queued)");

            writer.WriteLine("{\"id\":\"rl1\",\"cmd\":\"read_latest\"}");
            r = reader.ReadLine();
            Check(r != null && r.Contains("\"ready\":true") && r.Contains("\"source\":\"latest\""), "read_latest returns cached frame");

            writer.WriteLine("{\"id\":\"st1\",\"cmd\":\"stop_scan\"}");
            r = reader.ReadLine();
            Check(r != null && r.Contains("\"stopped\":true") && r.Contains("\"stop_error\":null"), "stop_scan confirms AVS_StopMeasure");

            writer.WriteLine("{\"id\":\"dc1\",\"cmd\":\"disconnect\"}");
            r = reader.ReadLine();
            Check(r != null && r.Contains("\"disconnected\":true"), "disconnect");

            writer.Close();
            proc.WaitForExit(10000);

            // ---- 核对 stub 调用序列 ----
            string[] calls = File.ReadAllLines(log);
            string joined = string.Join("|", calls);
            string[] required = { "Init port=0", "UpdateUSBDevices", "GetList", "Activate", "UseHighResAdc handle=42 enable=1", "GetNumPixels", "GetLambda", "PrepareMeasure", "Measure", "PollScan", "GetScopeData", "StopMeasure", "Deactivate", "Done" };
            int pos = -1;
            bool inOrder = true;
            foreach (string req in required)
            {
                int found = joined.IndexOf(req, pos >= 0 ? pos + 1 : 0);
                if (found < 0) { inOrder = false; break; }
                pos = found;
            }
            Check(inOrder, "stub call sequence matches expected order");

            // ---- 核对 41 字节采集配置字节布局 ----
            const string prefix = "PrepareMeasure cfg=";
            var configs = calls.Where(s => s.StartsWith(prefix)).Select(s => s.Substring(prefix.Length)).ToArray();
            Check(configs.Length == 8 && configs.All(hex => hex.Length == 82), "eight 41-byte PrepareMeasure configs");
            if (configs.Length == 8 && configs.All(hex => hex.Length == 82))
            {
                byte[] cfg = Decode(configs[0]);
                float time = BitConverter.ToSingle(cfg, 4);
                uint delayTicks = BitConverter.ToUInt32(cfg, 8);
                uint averages = BitConverter.ToUInt32(cfg, 12);
                Check(Math.Abs(time - 1.05f) < 1e-5, "cfg integration_time float at offset 4");
                Check(delayTicks == 480, "cfg integration delay ticks at offset 8 (10us * 48)");
                Check(averages == 2, "cfg averages at offset 12");
                Check(cfg[22] == 1 && cfg[23] == 0 && cfg[24] == 0, "cfg trigger mode/source/sourceType bytes (hardware/external/edge)");
                Check(cfg[21] == 1, "cfg saturation detection enabled");
                Check(cfg[16] == 0 && cfg[17] == 100, "cfg dynamic dark off, forget 100");
                cfg = Decode(configs[1]);
                Check(cfg[22] == 0 && cfg[23] == 1, "software honors set_trigger internal");
                for (int i = 0; i < times.Length; i++)
                {
                    cfg = Decode(configs[i + 2]);
                    Check(BitConverter.ToSingle(cfg, 4) == (float)times[i], "cfg float32 ms=" + times[i]);
                    Check(BitConverter.ToUInt32(cfg, 8) == (uint)Math.Round(delays[i] * 48.0), "cfg uint32 delay us=" + delays[i]);
                    Check(cfg[22] == 1 && cfg[23] == 0, "hardware defaults to external after internal " + i);
                }
                cfg = Decode(configs[6]);
                Check(cfg[22] == 1 && cfg[23] == 1, "hardware honors explicit synchronized source");
                cfg = Decode(configs[7]);
                Check(cfg[22] == 0 && cfg[23] == 1, "capture_dark overrides conflicting trigger keys");
            }

            Console.WriteLine(failures == 0 ? "ALL TESTS PASSED" : failures + " TEST(S) FAILED");
            Environment.Exit(failures == 0 ? 0 : 1);
        }

        private static byte[] Decode(string hex)
        {
            return Enumerable.Range(0, 41).Select(i => Convert.ToByte(hex.Substring(i * 2, 2), 16)).ToArray();
        }

        private static string Quote(string path)
        {
            return "\"" + path + "\"";
        }
    }
}


