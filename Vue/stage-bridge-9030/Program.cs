using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;

namespace SimLIBS.StageBridge
{
    /// <summary>
    /// 9030 位移平台 x86 桥接进程入口（纯 .NET Framework 4.x，无第三方依赖）。
    /// 协议：UTF-8 stdin/stdout 换行分隔 JSON-Lines。
    /// 请求：{"id":"...","cmd":"...","args":{...}}
    /// 响应：{"id":"...",\"ok\":true,\"data\":{...}} 或 {"id":"...",\"ok\":false,\"error\":"..."}
    /// </summary>
    internal static class Program
    {
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        private static extern bool SetDllDirectory(string lpPathName);

        private static TurntableController _controller;

        private static int Main(string[] args)
        {
            string dllDir = null;
            for (int i = 0; i < args.Length; i++)
            {
                if (args[i] == "--dll-dir" && i + 1 < args.Length) { dllDir = args[i + 1]; i++; }
            }
            if (dllDir != null)
            {
                if (!SetDllDirectory(dllDir))
                    Console.Error.WriteLine("SetDllDirectory 失败：" + Marshal.GetLastWin32Error());
            }

            _controller = new TurntableController();

            var stdin = new StreamReader(Console.OpenStandardInput(), Encoding.UTF8);
            var stdout = new StreamWriter(Console.OpenStandardOutput(), new UTF8Encoding(false)) { AutoFlush = true };

            string line;
            while ((line = stdin.ReadLine()) != null)
            {
                if (line.Trim().Length == 0) continue;
                string resp;
                try
                {
                    resp = Dispatch(line);
                }
                catch (Exception ex)
                {
                    resp = "{\"id\":null,\"ok\":false,\"error\":" + MiniJson.Serialize(ex.Message) + "}";
                }
                stdout.WriteLine(resp);
            }

            // stdin EOF（父进程退出/崩溃）：安全停机并释放控制卡。
            try { _controller.Exit(); } catch { }
            return 0;
        }

        private static string Dispatch(string line)
        {
            Dictionary<string, object> req;
            try { req = MiniJson.Parse(line) as Dictionary<string, object>; }
            catch { return "{\"id\":null,\"ok\":false,\"error\":" + MiniJson.Serialize("非法 JSON 请求") + "}"; }
            if (req == null) return "{\"id\":null,\"ok\":false,\"error\":" + MiniJson.Serialize("请求必须为对象") + "}";

            string id = AsString(req, "id");
            string cmd = AsString(req, "cmd");
            if (cmd == null) return Err(id, "缺少 cmd 字段");

            object argsObj;
            Dictionary<string, object> args = null;
            if (req.TryGetValue("args", out argsObj)) args = argsObj as Dictionary<string, object>;

            try
            {
            switch (cmd)
            {
                case "ping":
                    {
                        return Ok(id, new Dictionary<string, object> { { "pong", true } });
                    }
                case "init":
                    {
                        string error = _controller.Init();
                        if (error != null) return Err(id, error);
                        return Ok(id, new Dictionary<string, object> { { "initialized", true } });
                    }
                case "move":
                    {
                        string axis = ArgString(args, "axis", null);
                        if (axis != "x" && axis != "y") return Err(id, "axis 必须为 x 或 y");
                        double pos = ArgDouble(args, "pos", double.NaN);
                        if (double.IsNaN(pos)) return Err(id, "pos 必须为数字");
                        _controller.MoveAxis((ushort)(axis == "x" ? 0 : 1), (float)pos);
                        return Ok(id, new Dictionary<string, object> { { "axis", axis }, { "pos", pos } });
                    }
                case "move_xy":
                    {
                        double x = ArgDouble(args, "x", double.NaN);
                        double y = ArgDouble(args, "y", double.NaN);
                        if (double.IsNaN(x) || double.IsNaN(y) || double.IsInfinity(x) || double.IsInfinity(y))
                            return Err(id, "x 与 y 均须为有效数字");
                        _controller.MoveXY((float)x, (float)y);
                        return Ok(id, new Dictionary<string, object> { { "x", x }, { "y", y } });
                    }
                case "stop":
                    {
                        _controller.Stop();
                        return Ok(id, new Dictionary<string, object> { { "stopped", true } });
                    }
                case "exit":
                    {
                        _controller.Exit();
                        return Ok(id, new Dictionary<string, object> { { "exited", true } });
                    }
                case "home":
                    {
                        string axis = ArgString(args, "axis", "both");
                        if (axis != "x" && axis != "y" && axis != "both")
                            return Err(id, "axis 必须为 x、y 或 both");
                        // 非阻塞回零：后台线程顺序执行 GoHomeX()/GoHomeY()，可被 stop() 取消
                        string error = _controller.Home(axis);
                        if (error != null) return Err(id, error);
                        return Ok(id, new Dictionary<string, object> { { "axis", axis } });
                    }
                case "zero":
                    {
                        string axis = ArgString(args, "axis", null);
                        if (axis != "x" && axis != "y") return Err(id, "axis 必须为 x 或 y");
                        _controller.ZeroAxis((ushort)(axis == "x" ? 0 : 1));
                        return Ok(id, new Dictionary<string, object> { { "axis", axis } });
                    }
                case "set_params":
                    {
                        float xSpeed = (float)ArgDouble(args, "x_speed", 2);
                        float ySpeed = (float)ArgDouble(args, "y_speed", 1);
                        float xAcc = (float)ArgDouble(args, "x_acc", 10);
                        float yAcc = (float)ArgDouble(args, "y_acc", 10);
                        _controller.SetParams(xSpeed, ySpeed, xAcc, yAcc);
                        return Ok(id, new Dictionary<string, object>
                            { { "x_speed", xSpeed }, { "y_speed", ySpeed }, { "x_acc", xAcc }, { "y_acc", yAcc } });
                    }
                case "set_limits":
                    {
                        bool enabled = ArgBool(args, "enabled", true);
                        _controller.SetLimits(enabled);
                        return Ok(id, new Dictionary<string, object> { { "limits_enabled", enabled } });
                    }
                case "exec":
                    {
                        List<object> rawLines = null;
                        object linesRaw;
                        if (args != null && args.TryGetValue("lines", out linesRaw)) rawLines = linesRaw as List<object>;
                        string text = AsString(args, "text");
                        if (rawLines == null && text == null) return Err(id, "exec 需要 lines 数组或 text 字符串");
                        var lines = new List<string>();
                        if (rawLines != null)
                        {
                            foreach (object o in rawLines) lines.Add(Convert.ToString(o, CultureInfo.InvariantCulture));
                        }
                        else
                        {
                            foreach (string l in text.Split((char)10)) lines.Add(l.Trim());
                        }
                        lines.RemoveAll(string.IsNullOrEmpty);
                        if (lines.Count == 0) return Err(id, "脚本不能为空");
                        string error = _controller.ExecScript(lines.ToArray());
                        if (error != null) return Err(id, error);
                        return Ok(id, new Dictionary<string, object> { { "started", true }, { "lines", lines.Count } });
                    }
                case "resume":
                    {
                        string error = _controller.ResumeScript();
                        if (error != null) return Err(id, error);
                        return Ok(id, new Dictionary<string, object> { { "resumed", true } });
                    }
                case "calibrate_limits":
                    {
                        string axes = ArgString(args, "axes", "both");
                        double maxSeekMm = ArgDouble(args, "max_seek_mm", 45.0);
                        string error = _controller.CalibrateLimits(axes, (float)maxSeekMm);
                        if (error != null) return Err(id, error);
                        return Ok(id, new Dictionary<string, object> { { "calibrating", true } });
                    }
                case "set_soft_limits":
                    {
                        bool enabled = ArgBool(args, "enabled", true);
                        float? xMin = null, xMax = null, yMin = null, yMax = null;
                        object raw;
                        double d;
                        if (args != null && args.TryGetValue("x_min", out raw) && raw != null && double.TryParse(Convert.ToString(raw, CultureInfo.InvariantCulture), out d) && !double.IsNaN(d)) xMin = (float)d;
                        if (args != null && args.TryGetValue("x_max", out raw) && raw != null && double.TryParse(Convert.ToString(raw, CultureInfo.InvariantCulture), out d) && !double.IsNaN(d)) xMax = (float)d;
                        if (args != null && args.TryGetValue("y_min", out raw) && raw != null && double.TryParse(Convert.ToString(raw, CultureInfo.InvariantCulture), out d) && !double.IsNaN(d)) yMin = (float)d;
                        if (args != null && args.TryGetValue("y_max", out raw) && raw != null && double.TryParse(Convert.ToString(raw, CultureInfo.InvariantCulture), out d) && !double.IsNaN(d)) yMax = (float)d;
                        _controller.SetSoftLimits(enabled, xMin, xMax, yMin, yMax);
                        return Ok(id, new Dictionary<string, object>
                        {
                            { "enabled", enabled },
                            { "x_min", xMin },
                            { "x_max", xMax },
                            { "y_min", yMin },
                            { "y_max", yMax },
                        });
                    }
                case "status":
                    return Ok(id, _controller.ReadStatus());
                default:
                    return Err(id, "未知命令：" + cmd);
            }
            }
            catch (Exception ex)
            {
                return Err(id, ex.Message);
            }
        }

        private static string Ok(string id, object data)
        {
            return "{\"id\":" + IdJson(id) + ",\"ok\":true,\"data\":" + MiniJson.Serialize(data) + "}";
        }

        private static string Err(string id, string error)
        {
            return "{\"id\":" + IdJson(id) + ",\"ok\":false,\"error\":" + MiniJson.Serialize(error) + "}";
        }

        private static string IdJson(string id)
        {
            return id == null ? "null" : "\"" + MiniJson.Escape(id) + "\"";
        }

        private static string AsString(Dictionary<string, object> dict, string key)
        {
            if (dict == null) return null;
            object v;
            if (!dict.TryGetValue(key, out v) || v == null) return null;
            return Convert.ToString(v, CultureInfo.InvariantCulture);
        }

        private static string ArgString(Dictionary<string, object> args, string key, string fallback)
        {
            string v = AsString(args, key);
            return v == null ? fallback : v;
        }

        private static double ArgDouble(Dictionary<string, object> args, string key, double fallback)
        {
            string v = AsString(args, key);
            if (v == null) return fallback;
            double d;
            if (double.TryParse(v, NumberStyles.Any, CultureInfo.InvariantCulture, out d)) return d;
            return fallback;
        }

        private static bool ArgBool(Dictionary<string, object> args, string key, bool fallback)
        {
            if (args == null) return fallback;
            object v;
            if (!args.TryGetValue(key, out v)) return fallback;
            if (v is bool) return (bool)v;
            return fallback;
        }
    }
    /// <summary>极简 JSON 解析与序列化（仅覆盖本协议所需子集，无第三方依赖）</summary>
    internal static class MiniJson
    {
        private static string _src;
        private static int _pos;

        public static string Escape(string s)
        {
            var sb = new StringBuilder();
            foreach (char c in s)
            {
                if (c == 34) sb.Append("\\\"");            // "
                else if (c == 92) sb.Append("\\\\");       // backslash
                else if (c == 8) sb.Append("\b");
                else if (c == 12) sb.Append("\f");
                else if (c == 10) sb.Append("\n");
                else if (c == 13) sb.Append("\r");
                else if (c == 9) sb.Append("\t");
                else if (c < 0x20) sb.Append("\\u" + ((int)c).ToString("x4", CultureInfo.InvariantCulture));
                else sb.Append(c);
            }
            return sb.ToString();
        }

        public static object Parse(string text)
        {
            _src = text; _pos = 0;
            SkipWhitespace();
            object value = ParseValue();
            SkipWhitespace();
            if (_pos < _src.Length) throw new FormatException("JSON 尾部有多余字符");
            return value;
        }

        public static string Serialize(object value)
        {
            var sb = new StringBuilder();
            WriteValue(sb, value);
            return sb.ToString();
        }

        private static void SkipWhitespace()
        {
            while (_pos < _src.Length)
            {
                char c = _src[_pos];
                if (c == 32 || c == 9 || c == 13 || c == 10) _pos++; else break;
            }
        }

        private static object ParseValue()
        {
            SkipWhitespace();
            if (_pos >= _src.Length) throw new FormatException("JSON 不完整");
            char c = _src[_pos];
            if (c == 123) { _pos++; return ParseObject(); }        // {
            if (c == 91) { _pos++; return ParseArray(); }         // [
            if (c == 34) return ParseString();                     // "
            if (c == 116) return ParseTrue();                      // t
            if (c == 102) return ParseFalse();                     // f
            if (c == 110) return ParseNull();                      // n
            return ParseNumber();
        }

        private static Dictionary<string, object> ParseObject()
        {
            var dict = new Dictionary<string, object>();
            SkipWhitespace();
            if (_pos < _src.Length && _src[_pos] == 125) { _pos++; return dict; }   // }
            while (true)
            {
                SkipWhitespace();
                if (_pos >= _src.Length || _src[_pos] != 34) throw new FormatException("对象键必须为字符串");  // "
                string key = ParseString();
                SkipWhitespace();
                if (_pos >= _src.Length || _src[_pos] != 58) throw new FormatException("缺少冒号");           // :
                _pos++;
                object val = ParseValue();
                dict[key] = val;
                SkipWhitespace();
                if (_pos >= _src.Length) throw new FormatException("对象未闭合");
                char c = _src[_pos];
                if (c == 44) { _pos++; continue; }   // ,
                if (c == 125) { _pos++; return dict; }                              // }
                throw new FormatException("对象语法错误");
            }
        }

        private static List<object> ParseArray()
        {
            var list = new List<object>();
            SkipWhitespace();
            if (_pos < _src.Length && _src[_pos] == 93) { _pos++; return list; }    // ]
            while (true)
            {
                list.Add(ParseValue());
                SkipWhitespace();
                if (_pos >= _src.Length) throw new FormatException("数组未闭合");
                char c = _src[_pos];
                if (c == 44) { _pos++; continue; }   // ,
                if (c == 93) { _pos++; return list; }                              // ]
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
                if (c == 92)                                                        // backslash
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
                    else if (e == 117) throw new FormatException("\\u 转义暂不支持");
                    else throw new FormatException("非法转义");
                    _pos++;
                    continue;
                }
                sb.Append(c);
                _pos++;
            }
            throw new FormatException("字符串未闭合");
        }

        private static object ParseTrue()
        {
            if (_src.Length - _pos >= 4 && _src.Substring(_pos, 4) == "true") { _pos += 4; return true; }
            throw new FormatException("JSON 语法错误");
        }

        private static object ParseFalse()
        {
            if (_src.Length - _pos >= 5 && _src.Substring(_pos, 5) == "false") { _pos += 5; return false; }
            throw new FormatException("JSON 语法错误");
        }

        private static object ParseNull()
        {
            if (_src.Length - _pos >= 4 && _src.Substring(_pos, 4) == "null") { _pos += 4; return null; }
            throw new FormatException("JSON 语法错误");
        }

        private static object ParseNumber()
        {
            int start = _pos;
            while (_pos < _src.Length)
            {
                char c = _src[_pos];
                if ((c >= 48 && c <= 57) || c == 45 || c == 43 || c == 46 || c == 69 || c == 101) _pos++;
                else break;
            }
            if (_pos == start) throw new FormatException("JSON 语法错误");
            string num = _src.Substring(start, _pos - start);
            double d;
            if (double.TryParse(num, NumberStyles.Any, CultureInfo.InvariantCulture, out d)) return d;
            throw new FormatException("数字格式错误");
        }

        private static void WriteValue(StringBuilder sb, object value)
        {
            if (value == null) { sb.Append("null"); return; }
            if (value is bool) { sb.Append(((bool)value).ToString().ToLowerInvariant()); return; }
            if (value is string) { string s = (string)value; sb.Append((char)34); sb.Append(Escape(s)); sb.Append((char)34); return; }
            if (value is int || value is long || value is short || value is ushort || value is uint || value is byte || value is sbyte)
            {
                sb.Append(Convert.ToInt64(value, CultureInfo.InvariantCulture).ToString(CultureInfo.InvariantCulture));
                return;
            }
            if (value is ulong) { sb.Append(((ulong)value).ToString(CultureInfo.InvariantCulture)); return; }
            if (value is float)
            {
                float f = (float)value;
                sb.Append(float.IsNaN(f) || float.IsInfinity(f) ? "null" : f.ToString("R", CultureInfo.InvariantCulture));
                return;
            }
            if (value is double)
            {
                double d = (double)value;
                sb.Append(double.IsNaN(d) || double.IsInfinity(d) ? "null" : d.ToString("R", CultureInfo.InvariantCulture));
                return;
            }
            if (value is Dictionary<string, object>) { WriteObject(sb, (Dictionary<string, object>)value); return; }
            if (value is List<object>) { WriteArray(sb, (List<object>)value); return; }
            sb.Append(Escape(Convert.ToString(value, CultureInfo.InvariantCulture)));
        }

        private static void WriteObject(StringBuilder sb, Dictionary<string, object> dict)
        {
            sb.Append('{');
            bool first = true;
            foreach (KeyValuePair<string, object> kv in dict)
            {
                if (!first) sb.Append(',');
                first = false;
                sb.Append((char)34); sb.Append(Escape(kv.Key)); sb.Append((char)34); sb.Append(':');
                WriteValue(sb, kv.Value);
            }
            sb.Append('}');
        }

        private static void WriteArray(StringBuilder sb, List<object> list)
        {
            sb.Append('[');
            bool first = true;
            foreach (object v in list)
            {
                if (!first) sb.Append(',');
                first = false;
                WriteValue(sb, v);
            }
            sb.Append(']');
        }
    }
}
